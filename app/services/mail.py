"""Trimiterea emailurilor: în consolă (implicit) sau prin SMTP."""

import smtplib
import ssl
import sys
from email.message import EmailMessage

from flask import current_app


def _build(to, subject, body):
    message = EmailMessage()
    message["From"] = current_app.config["MAIL_FROM"]
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return message


def _print(text):
    # O consolă Windows fără UTF-8 nu trebuie să transforme afișarea într-o eroare.
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "replace").decode(encoding))


def preview(to, subject, body):
    _print(f"{'=' * 60}\nCătre: {to}\nSubiect: {subject}\n\n{body}")


def send(to, subject, body):
    config = current_app.config
    if config["MAIL_BACKEND"] == "console":
        preview(to, subject, body)
        return
    message = _build(to, subject, body)
    with smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=20) as server:
        if config["SMTP_TLS"]:
            server.starttls(context=ssl.create_default_context())
        if config["SMTP_USER"]:
            server.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
        server.send_message(message)
