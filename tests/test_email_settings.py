"""Panoul de notificări din Admin, adresa de email și trimiterea la câteva ore."""

import pytest

from app.extensions import db
from app.models import NotificationLog, User
from app.services import mail, notifications

from .test_notifications import outbox, people, problems  # noqa: F401


def flags(app):
    with app.app_context():
        query = db.select(User).order_by(User.id)
        return {user.email: user.email_notifications for user in db.session.execute(query).scalars()}


def send(app, slot):
    with app.app_context():
        return notifications.send_digests(slot=slot)


def test_new_accounts_start_without_notifications(app, make_user, outbox):
    make_user("purchasing")
    assert flags(app) == {"purchasing@example.com": False}
    assert send(app, 0) == {"sent": 0, "skipped": 0, "failed": 0}


def test_admin_chooses_who_receives(app, make_user, login, audit_rows):
    ids = {role: make_user(role) for role in ("admin", "purchasing", "accounting", "warehouse")}
    client = login("admin@example.com")
    page = client.get("/admin/notificari").get_data(as_text=True)
    assert "checked" not in page and "Pe ce se primește email" in page and "nu se trimit" in page

    # Depozitul și adminul nu pot fi bifați, nici printr-o cerere modificată.
    client.post("/admin/notificari", data={
        "user_id": [str(ids["purchasing"]), str(ids["warehouse"]), str(ids["admin"]), "abc"]
    })
    assert flags(app) == {
        "admin@example.com": False, "purchasing@example.com": True,
        "accounting@example.com": False, "warehouse@example.com": False,
    }
    assert [entry.entity_id for entry in audit_rows("email_notifications_on")] == [ids["purchasing"]]
    assert "checked" in client.get("/admin/notificari").get_data(as_text=True)

    client.post("/admin/notificari", data={})
    assert not any(flags(app).values())
    assert audit_rows("email_notifications_off")[0].user_id == ids["admin"]


def test_admin_changes_an_email_address(app, make_user, login, audit_rows):
    make_user("admin")
    user_id = make_user("purchasing")
    client = login("admin@example.com")
    url = f"/admin/utilizatori/{user_id}/email"
    assert "purchasing@example.com" in client.get(url).get_data(as_text=True)

    for bad in ("fara-arond", "ADMIN@example.com", ""):
        assert client.post(url, data={"email": bad}).status_code == 200, bad
    assert audit_rows("user_email_changed") == []

    assert client.post(url, data={"email": " Nou+Ana@Example.com "}).status_code == 302
    entry = audit_rows("user_email_changed")[0]
    assert entry.old_values == {"email": "purchasing@example.com"}
    assert entry.new_values == {"email": "nou+ana@example.com"}
    login("nou+ana@example.com")


def test_repeats_once_per_interval(app, problems, outbox):
    assert send(app, 2)["sent"] == 2
    assert send(app, 2) == {"sent": 0, "skipped": 2, "failed": 0}
    assert send(app, 3)["sent"] == 2
    assert len(outbox) == 4


@pytest.mark.parametrize("hour, slot", [(0, 0), (3, 0), (4, 1), (23, 5)])
def test_slot_follows_the_interval(app, monkeypatch, hour, slot):
    class Now:
        def __init__(self):
            self.hour = hour

    monkeypatch.setattr(notifications, "to_local", lambda value: Now())
    with app.app_context():
        assert notifications.current_slot() == slot


def test_send_now_ignores_the_interval(app, problems, login, outbox, audit_rows):
    client = login("admin@example.com")
    for expected in (2, 4):  # a doua apăsare trimite din nou
        response = client.post("/admin/notificari/trimite", follow_redirects=True)
        body = response.get_data(as_text=True)
        assert "Emailuri afișate în terminal: 2" in body and len(outbox) == expected
        assert "1234" not in body and "7777" not in body
    assert audit_rows("digest_sent")[-1].user_id is not None
    with app.app_context():
        count = db.session.execute(db.select(db.func.count()).select_from(NotificationLog)).scalar_one()
    assert count == 2


def test_send_now_shows_the_error(app, problems, login, monkeypatch):
    def refuse(to, subject, body):
        raise OSError("autentificare respinsa")

    monkeypatch.setattr(mail, "send", refuse)
    client = login("admin@example.com")
    body = client.post("/admin/notificari/trimite", follow_redirects=True).get_data(as_text=True)
    assert "eșuate: 2" in body and "autentificare respinsa" in body
