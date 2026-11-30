import re
from datetime import datetime

import pytest

from app.extensions import db
from app.models import AuditLog, PasswordResetRequest
from app.security import is_safe_next
from app.services import audit, users
from app.timeutils import local_day_range_utc

from .conftest import PASSWORD

PAGES = {
    "purchasing": "/achizitii/",
    "warehouse": "/depozit/",
    "accounting": "/contabilitate/",
    "admin": "/admin/utilizatori",
}
ADMIN_PAGES = ["/admin/utilizatori", "/admin/utilizatori/nou", "/admin/audit"]


# --- drepturi ---------------------------------------------------------------


@pytest.mark.parametrize("role", PAGES)
def test_each_role_sees_only_its_pages(role, make_user, login):
    make_user(role)
    client = login(f"{role}@example.com")
    for page_role, url in PAGES.items():
        assert client.get(url).status_code == (200 if page_role == role else 403), url


@pytest.mark.parametrize("role", ["purchasing", "warehouse", "accounting"])
def test_other_roles_cannot_use_admin_actions(role, make_user, login, get_user):
    target = make_user("admin")
    make_user(role)
    client = login(f"{role}@example.com")
    for url in ADMIN_PAGES + [f"/admin/utilizatori/{target}/parola"]:
        assert client.get(url).status_code == 403, url
    for action in ("dezactiveaza", "reactiveaza", "parola"):
        response = client.post(
            f"/admin/utilizatori/{target}/{action}", data={"password": "alta12", "confirm": "alta12"}
        )
        assert response.status_code == 403, action
    assert get_user(target).active
    assert get_user(target).session_version == 1


@pytest.mark.parametrize("url", list(PAGES.values()) + ADMIN_PAGES + ["/"])
def test_anonymous_is_sent_to_login(url, client):
    response = client.get(url)
    assert response.status_code == 302
    assert response.location.startswith("/login")


# --- login, logout ----------------------------------------------------------


def test_login_success_and_logout_are_audited(make_user, login, audit_rows):
    user_id = make_user("warehouse")
    client = login("WAREHOUSE@example.com ")
    assert client.post("/logout").status_code == 302
    assert client.get("/depozit/").status_code == 302

    assert audit_rows("login_success")[0].user_id == user_id
    assert audit_rows("logout")[0].user_id == user_id


@pytest.mark.parametrize("email", ["warehouse@example.com", "nimeni@example.com"])
def test_failed_login_is_audited_without_password(email, make_user, client, audit_rows):
    user_id = make_user("warehouse")
    response = client.post("/login", data={"email": email, "password": "gresita-secret"})
    assert response.status_code == 200
    assert "Email sau parolă greșite." in response.get_data(as_text=True)

    entry = audit_rows("login_failed")[0]
    assert entry.user_id is None
    assert entry.entity_id == (user_id if email.startswith("warehouse") else None)
    assert entry.new_values == {"email": email}
    assert "gresita-secret" not in str(entry.new_values)


@pytest.mark.parametrize(
    "target",
    ["https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "evil", ""],
)
def test_unsafe_next_is_rejected(target):
    assert not is_safe_next(target)


def test_redirect_after_login(make_user, app):
    make_user("admin")
    data = {"email": "admin@example.com", "password": PASSWORD}
    safe = app.test_client().post("/login?next=/admin/audit", data=data)
    assert safe.location == "/admin/audit"
    unsafe = app.test_client().post("/login?next=https://evil.example/", data=data)
    assert unsafe.location == "/admin/utilizatori"


def test_csrf_is_required(app, make_user):
    app.config["WTF_CSRF_ENABLED"] = True
    make_user("admin")
    response = app.test_client().post(
        "/login", data={"email": "admin@example.com", "password": PASSWORD}
    )
    assert response.status_code == 400
    assert "Formularul a expirat" in response.get_data(as_text=True)


def test_real_forms_carry_csrf_token(app, make_user, get_user):
    app.config["WTF_CSRF_ENABLED"] = True
    make_user("admin")
    user_id = make_user("purchasing")
    client = app.test_client()

    def token(url):
        html = client.get(url).get_data(as_text=True)
        return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html).group(1)

    response = client.post("/login", data={
        "csrf_token": token("/login"), "email": "admin@example.com", "password": PASSWORD,
    })
    assert response.status_code == 302

    url = f"/admin/utilizatori/{user_id}/dezactiveaza"
    assert client.post(url).status_code == 400
    assert get_user(user_id).active
    assert client.post(url, data={"csrf_token": token("/admin/utilizatori")}).status_code == 302
    assert not get_user(user_id).active

    assert client.post("/logout", data={"csrf_token": token("/admin/audit")}).status_code == 302


# --- administrare -----------------------------------------------------------


def _new_user(**changes):
    data = {"name": "Ion", "email": "ion@example.com", "role": "accounting", "password": "abcde"}
    return data | changes


def test_admin_creates_user(make_user, login, audit_rows):
    admin_id = make_user("admin")
    client = login("admin@example.com")
    assert client.post("/admin/utilizatori/nou", data=_new_user()).status_code == 302
    login("ion@example.com", "abcde")

    entry = audit_rows("user_created")[-1]
    assert entry.user_id == admin_id
    assert entry.new_values == {
        "name": "Ion", "email": "ion@example.com", "role": "accounting", "active": True
    }


@pytest.mark.parametrize(
    "changes", [{"password": "abcd"}, {"role": "sef"}, {"email": "fara-arond"}, {"email": "ADMIN@example.com"}]
)
def test_invalid_user_is_refused(changes, make_user, login, audit_rows):
    make_user("admin")
    client = login("admin@example.com")
    assert client.post("/admin/utilizatori/nou", data=_new_user(**changes)).status_code == 200
    assert len(audit_rows("user_created")) == 1  # doar adminul


def test_deactivation_ends_session_and_can_be_reverted(make_user, login, client, audit_rows):
    make_user("admin")
    user_id = make_user("purchasing")
    admin = login("admin@example.com")
    victim = login("purchasing@example.com")

    admin.post(f"/admin/utilizatori/{user_id}/dezactiveaza")
    assert victim.get("/achizitii/").status_code == 302
    data = {"email": "purchasing@example.com", "password": PASSWORD}
    assert client.post("/login", data=data).status_code == 200

    admin.post(f"/admin/utilizatori/{user_id}/reactiveaza")
    login("purchasing@example.com")

    assert audit_rows("user_deactivated")[0].old_values == {"active": True}
    assert audit_rows("user_activated")[0].new_values == {"active": True}


def test_admin_cannot_deactivate_self(make_user, login, get_user, audit_rows):
    admin_id = make_user("admin")
    client = login("admin@example.com")
    client.post(f"/admin/utilizatori/{admin_id}/dezactiveaza")
    assert get_user(admin_id).active
    assert audit_rows("user_deactivated") == []


# --- resetarea parolei ------------------------------------------------------


def _requests(app):
    with app.app_context():
        return db.session.execute(db.select(PasswordResetRequest)).scalars().all()


def test_request_then_admin_reset(app, make_user, login, client, audit_rows):
    admin_id = make_user("admin")
    user_id = make_user("warehouse")
    old_session = login("warehouse@example.com")

    data = {"email": "warehouse@example.com", "message": "Am uitat parola"}
    assert client.post("/parola-uitata", data=data).status_code == 302
    client.post("/parola-uitata", data=data)  # a doua cerere deschisă se ignoră
    assert len(_requests(app)) == 1
    requested = audit_rows("password_reset_requested")
    assert len(requested) == 1 and requested[0].user_id is None

    admin = login("admin@example.com")
    assert "Am uitat parola" in admin.get("/admin/utilizatori").get_data(as_text=True)
    response = admin.post(
        f"/admin/utilizatori/{user_id}/parola", data={"password": "noua1", "confirm": "noua1"}
    )
    assert response.status_code == 302

    assert old_session.get("/depozit/").status_code == 302
    login("warehouse@example.com", "noua1")
    [item] = _requests(app)
    assert item.resolved_by_id == admin_id and item.resolved_at is not None
    entry = audit_rows("password_reset")[0]
    assert entry.user_id == admin_id and "noua1" not in str(entry.new_values)


def test_request_answer_does_not_reveal_accounts(app, make_user, client):
    make_user("warehouse")
    pages = []
    for email in ("warehouse@example.com", "nimeni@example.com"):
        response = client.post(
            "/parola-uitata", data={"email": email, "message": "ajutor"}, follow_redirects=True
        )
        pages.append(response.get_data(as_text=True))
    assert pages[0] == pages[1]
    assert len(_requests(app)) == 1


def test_cli_creates_admin_and_resets_password(app, login, audit_rows):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["create-admin", "--name", "Ana", "--email", "ana@example.com"], input="abcde\nabcde\n"
    )
    assert result.exit_code == 0, result.output
    assert "abcde" not in result.output
    login("ana@example.com", "abcde")

    result = runner.invoke(args=["reset-password", "--email", "ana@example.com"], input="fghij\nfghij\n")
    assert result.exit_code == 0, result.output
    login("ana@example.com", "fghij")
    assert audit_rows("password_reset")[0].user_id is None


# --- audit ------------------------------------------------------------------


def test_audit_refuses_secrets(app):
    with app.app_context():
        with pytest.raises(ValueError):
            audit.record("x", "user", new={"password_hash": "abc"})
        with pytest.raises(ValueError):
            audit.record("x", "user", old={"detalii": [{"parola": "abc"}]})


def test_audit_cannot_be_changed_or_deleted(app, make_user):
    make_user("admin")
    with app.app_context():
        entry = db.session.execute(db.select(AuditLog)).scalars().first()
        entry.action = "altceva"
        with pytest.raises(RuntimeError):
            db.session.commit()
        db.session.rollback()
        db.session.delete(db.session.get(AuditLog, entry.id))
        with pytest.raises(RuntimeError):
            db.session.commit()


def test_change_and_audit_share_the_transaction(app, make_user, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("audit indisponibil")

    monkeypatch.setattr(audit, "record", fail)
    with app.app_context():
        with pytest.raises(RuntimeError):
            users.create_user(None, name="X", email="x@example.com", password="abcde", role="admin")
        db.session.rollback()
        assert users.find_by_email("x@example.com") is None


def test_audit_page_filters(make_user, login, client):
    admin_id = make_user("admin")
    client.post("/login", data={"email": "nimeni@example.com", "password": "x"})
    admin = login("admin@example.com")

    def table(query):
        html = admin.get("/admin/audit" + query).get_data(as_text=True)
        return html.split("<tbody>")[1].split("</tbody>")[0]

    failed = table("?action=login_failed")
    assert "neautentificat" in failed and "autentificare reușită" not in failed
    own = table(f"?user_id={admin_id}")
    assert "autentificare reușită" in own and "autentificare eșuată" not in own
    assert "sistem" in table("?user_id=none&action=user_created")
    assert "Nicio înregistrare." in table("?date_to=2000-01-01")
    assert "Nicio înregistrare." not in table("?date_from=2000-01-01&date_to=gresit")


def test_local_day_boundaries_follow_bucharest():
    from datetime import date

    assert local_day_range_utc(date(2026, 1, 15)) == (
        datetime(2026, 1, 14, 22), datetime(2026, 1, 15, 22)
    )
    assert local_day_range_utc(date(2026, 7, 15))[0] == datetime(2026, 7, 14, 21)
