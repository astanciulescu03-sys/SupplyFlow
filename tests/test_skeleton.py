import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app import create_app
from app.config import ConfigError, require_test_database
from app.extensions import db

BASE = "mysql+pymysql://user:parola@localhost:3306/"


def test_guard_accepts_test_database():
    url = BASE + "aprovizionare_test?charset=utf8mb4"
    assert require_test_database(url) == url


@pytest.mark.parametrize(
    "url",
    [
        BASE + "aprovizionare",
        BASE + "aprovizionare_test_2",
        BASE,
        "sqlite:///aprovizionare_test",
    ],
)
def test_guard_refuses_other_databases(url):
    with pytest.raises(ConfigError):
        require_test_database(url)


def test_testing_app_refuses_development_database(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", BASE + "aprovizionare")
    with pytest.raises(ConfigError):
        create_app("testing")


def test_connects_to_mysql_test_database(app):
    with app.app_context():
        assert db.session.execute(text("SELECT DATABASE()")).scalar_one() == "aprovizionare_test"


def test_home_page_ok(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "baza de date răspunde" in response.get_data(as_text=True)


def test_home_page_hides_database_errors(client, monkeypatch):
    def fail(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("detaliu-intern"))

    monkeypatch.setattr(db.session, "execute", fail)
    response = client.get("/")
    assert response.status_code == 503
    assert "detaliu-intern" not in response.get_data(as_text=True)
