from pathlib import Path

import pytest
import requests
from flask_migrate import upgrade
from sqlalchemy import MetaData, text

from app import create_app
from app.extensions import db
from app.models import User
from app.services import users

MIGRATIONS = str(Path(__file__).resolve().parent.parent / "migrations")
PASSWORD = "parola-test"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="session")
def schema():
    """Golește baza de test și creează schema doar din migrări."""
    app = create_app("testing")  # refuză orice altă bază decât aprovizionare_test
    with app.app_context():
        metadata = MetaData()
        metadata.reflect(db.engine)
        metadata.drop_all(db.engine)
        upgrade(directory=MIGRATIONS)
        db.engine.dispose()


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """Niciun test nu ajunge la BNR; testele de curs înlocuiesc funcția cu fișiere locale."""

    def blocked(url, **kwargs):
        raise requests.ConnectionError("internet blocat în teste")

    monkeypatch.setattr(requests, "get", blocked)


class FakeBnr:
    """Răspunde în locul BNR cu fișierele din tests/fixtures."""

    def __init__(self):
        self.calls = []
        self.down = False
        self.override = {}  # nume fișier -> conținut (bytes) sau cod HTTP (int)

    def get(self, url, timeout=None):
        assert timeout, "apel fără timeout"
        name = url.rsplit("/", 1)[1]
        self.calls.append(name)
        if self.down:
            raise requests.ConnectionError("BNR indisponibil")
        content = self.override.get(name)
        response = requests.Response()
        response.status_code = 200
        if isinstance(content, int):
            response.status_code, content = content, b""
        elif content is None:
            path = FIXTURES / name
            response.status_code = 200 if path.exists() else 404
            content = path.read_bytes() if path.exists() else b""
        response._content = content
        return response


@pytest.fixture
def bnr(monkeypatch, no_internet):
    fake = FakeBnr()
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


@pytest.fixture
def app(schema):
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False  # CSRF are teste separate
    yield app
    with app.app_context():
        with db.engine.begin() as connection:
            connection.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            for table in db.metadata.sorted_tables:
                connection.execute(text(f"TRUNCATE TABLE `{table.name}`"))
            connection.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def make_user(app):
    def make(role="purchasing", email=None, password=PASSWORD):
        email = email or f"{role}@example.com"
        with app.app_context():
            return users.create_user(None, name=role.title(), email=email, password=password, role=role).id

    return make


@pytest.fixture
def login(app):
    """Întoarce un client nou, autentificat prin formularul de login."""

    def do_login(email, password=PASSWORD):
        client = app.test_client()
        response = client.post("/login", data={"email": email, "password": password})
        assert response.status_code == 302, "autentificare eșuată"
        return client

    return do_login


@pytest.fixture
def audit_rows(app):
    def rows(action=None):
        from app.models import AuditLog

        with app.app_context():
            query = db.select(AuditLog).order_by(AuditLog.id)
            if action:
                query = query.where(AuditLog.action == action)
            return db.session.execute(query).scalars().all()

    return rows


@pytest.fixture
def get_user(app):
    def get(user_id):
        with app.app_context():
            return db.session.get(User, user_id)

    return get
