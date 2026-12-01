from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest

from app.extensions import db
from app.models import Invoice, NotificationLog, User
from app.services import catalog, invoices, mail, notifications, orders, receiving, users
from app.timeutils import local_today, utcnow

D = Decimal
TODAY = local_today()


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def people(app, make_user):
    ids = {role: make_user(role) for role in ("purchasing", "accounting", "warehouse", "admin")}
    ids["inactive"] = make_user("purchasing", email="plecat@example.com")
    with app.app_context():
        users.set_active(None, ids["inactive"], False)
        # Toate bifate, ca testele să arate că rolul și starea contului contează în continuare.
        for user_id in ids.values():
            db.session.get(User, user_id).email_notifications = True
        db.session.commit()
    return ids


@pytest.fixture
def problems(app, people, bnr):
    """O comandă întârziată, surplus în așteptare și o factură blocată cu preț diferit."""
    with app.app_context():
        buyer = db.session.get(User, people["purchasing"])
        supplier = catalog.save_supplier(buyer, None, name="Alfa", tax_id="RO1", email="").id
        product = catalog.save_product(buyer, None, sku="P1", name="Surub", unit="buc").id
        order = orders.create_order(
            buyer, supplier_id=supplier, order_date=TODAY - timedelta(days=20),
            expected_date=TODAY - timedelta(days=1), currency="RON",
            lines=[
                orders.LineData(product, D("10"), D("1234.56")),
                orders.LineData(product, D("3"), D("1.00")),
            ],
        )
        order_id, first = order.id, order.lines[0].id
        receiving.create_receipt(
            db.session.get(User, people["warehouse"]), token=uuid4().hex, order_id=order_id,
            received_at=utcnow() - timedelta(minutes=1), order_quantities={first: D("12")},
        )
        invoices.create_invoice(
            db.session.get(User, people["accounting"]),
            invoices.InvoiceData(
                supplier, order_id, "FA-9", TODAY - timedelta(days=2), None, "RON",
                D("7777.77"), D("0"), D("7777.77"),
                [invoices.LineData("Surub", D("1"), D("7777.77"), D("0"), order_line_id=first)],
            ),
        )
    return {"supplier": supplier, "order": order_id}


def run(app, **kwargs):
    kwargs.setdefault("slot", 2)  # interval fix: testul nu depinde de ora la care rulează
    with app.app_context():
        return notifications.send_digests(**kwargs)


def entries(app):
    with app.app_context():
        return db.session.execute(db.select(NotificationLog).order_by(NotificationLog.id)).scalars().all()


def test_only_the_right_people_get_the_right_rows(app, problems, outbox):
    assert run(app) == {"sent": 2, "skipped": 0, "failed": 0}
    bodies = {to: body for to, _, body in outbox}
    assert set(bodies) == {"purchasing@example.com", "accounting@example.com"}

    purchasing, accounting = bodies["purchasing@example.com"], bodies["accounting@example.com"]
    assert "rest 3 buc" in purchasing and "cantitate 2\n" in purchasing
    assert "întârziate (1)" in purchasing and "Marfă în așteptare" in purchasing
    assert "FA-9" in purchasing and "FA-9" in accounting
    assert "preț diferit" in accounting
    assert "întârziate" not in accounting and "Marfă în așteptare" not in accounting
    for body in bodies.values():
        assert "1234" not in body and "7777" not in body  # fără prețuri


def test_no_empty_emails(app, people, outbox):
    assert run(app) == {"sent": 0, "skipped": 0, "failed": 0}
    assert outbox == [] and entries(app) == []


def test_second_run_the_same_day_sends_nothing(app, problems, outbox, audit_rows):
    run(app)
    assert run(app) == {"sent": 0, "skipped": 2, "failed": 0}
    assert len(outbox) == 2 and len(entries(app)) == 2
    assert len(audit_rows("digest_sent")) == 2


def test_rows_repeat_every_day_until_solved(app, problems, outbox):
    run(app)
    assert run(app, today=TODAY + timedelta(days=1))["sent"] == 2
    assert "FA-9" in outbox[-1][2]
    assert len(entries(app)) == 4


def test_one_failure_does_not_stop_the_others_and_can_be_retried(app, problems, monkeypatch, audit_rows):
    sent = []

    def flaky(to, subject, body):
        if to.startswith("purchasing"):
            raise OSError("server indisponibil")
        sent.append(to)

    monkeypatch.setattr(mail, "send", flaky)
    assert run(app) == {"sent": 1, "skipped": 0, "failed": 1}
    assert sent == ["accounting@example.com"]
    failed = next(entry for entry in entries(app) if entry.status == "failed")
    assert "server indisponibil" in failed.error and failed.sent_at is None
    assert len(audit_rows("digest_failed")) == 1

    monkeypatch.setattr(mail, "send", lambda to, subject, body: sent.append(to))
    assert run(app) == {"sent": 1, "skipped": 1, "failed": 0}
    assert sent == ["accounting@example.com", "purchasing@example.com"]
    assert [entry.status for entry in entries(app)] == ["sent", "sent"]


def test_simultaneous_runs_do_not_duplicate(app, problems, outbox, monkeypatch):
    barrier = Barrier(2)
    original = notifications.sections_by_role

    def together(today):
        result = original(today)
        barrier.wait()
        return result

    monkeypatch.setattr(notifications, "sections_by_role", together)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: run(app), range(2)))
    assert sum(item["sent"] for item in results) == 2
    assert sorted(to for to, _, _ in outbox) == ["accounting@example.com", "purchasing@example.com"]


def test_dry_run_writes_nothing(app, problems, capsys):
    result = app.test_cli_runner().invoke(args=["send-digest", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "purchasing@example.com" in result.output and "Simulare: 2" in result.output
    assert entries(app) == []


def test_console_backend_command(app, problems):
    result = app.test_cli_runner().invoke(args=["send-digest"])
    assert result.exit_code == 0, result.output
    assert "Trimise: 2" in result.output


@pytest.mark.parametrize(
    "created, today, expected",
    [
        (date(2026, 11, 23), date(2026, 11, 24), False),  # luni -> marți: o zi lucrătoare
        (date(2026, 11, 23), date(2026, 11, 25), True),
        (date(2026, 11, 27), date(2026, 11, 30), False),  # vineri -> luni liber
        (date(2026, 11, 27), date(2026, 12, 2), False),   # 30.11 și 01.12 libere
        (date(2026, 11, 27), date(2026, 12, 3), True),
    ],
)
def test_more_than_one_working_day(created, today, expected):
    assert notifications.pending_rate_too_long(created, today) is expected


def test_waiting_for_rate_goes_to_accounting(app, problems, bnr, outbox):
    bnr.down = True
    with app.app_context():
        actor = db.session.execute(db.select(User).where(User.role == "accounting")).scalar_one()
        invoice_id = invoices.create_invoice(
            actor,
            invoices.InvoiceData(
                problems["supplier"], None, "EUR-1", date(2026, 11, 20), None, "EUR",
                D("1"), D("0"), D("1"), [invoices.LineData("x", D("1"), D("1"), D("0"))],
            ),
        ).id
        db.session.get(Invoice, invoice_id).created_at = datetime(2026, 11, 20, 10)
        db.session.commit()
    run(app)
    bodies = {to: body for to, _, body in outbox}
    assert "EUR-1" in bodies["accounting@example.com"]
    assert "EUR-1" not in bodies["purchasing@example.com"]


def test_smtp_backend_uses_tls_and_login(app, monkeypatch):
    events = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            events.append(("connect", host, port, bool(timeout)))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self, context):
            events.append(("tls",))

        def login(self, user, password):
            events.append(("login", user))

        def send_message(self, message):
            events.append(("send", message["To"], message["Subject"]))

    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    app.config.update(MAIL_BACKEND="smtp", SMTP_HOST="smtp.test", SMTP_PORT=2525,
                      SMTP_USER="u", SMTP_PASSWORD="p", SMTP_TLS=True)
    with app.app_context():
        mail.send("a@example.com", "Subiect", "Text cu diacritice: ș ț")
    assert events == [("connect", "smtp.test", 2525, True), ("tls",), ("login", "u"),
                      ("send", "a@example.com", "Subiect")]
