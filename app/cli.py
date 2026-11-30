"""Comenzi flask pentru primul administrator și pentru o parolă uitată."""

import click
from flask.cli import with_appcontext

from .services import invoices, users


@click.command("create-admin")
@click.option("--name", prompt="Nume")
@click.option("--email", prompt="Email")
@click.password_option("--password", prompt="Parola", confirmation_prompt="Repetați parola")
@with_appcontext
def create_admin(name, email, password):
    """Creează un cont de administrator."""
    try:
        user = users.create_user(None, name=name, email=email, password=password, role="admin")
    except users.UserError as error:
        raise click.ClickException(str(error)) from None
    click.echo(f"Administrator creat: {user.email}")


@click.command("reset-password")
@click.option("--email", prompt="Email")
@click.password_option("--password", prompt="Parola nouă", confirmation_prompt="Repetați parola")
@with_appcontext
def reset_password(email, password):
    """Setează o parolă nouă pentru un cont (de exemplu, al administratorului)."""
    user = users.find_by_email(email)
    if user is None:
        raise click.ClickException("Nu există un cont cu acest email.")
    try:
        users.reset_password(None, user.id, password)
    except users.UserError as error:
        raise click.ClickException(str(error)) from None
    click.echo(f"Parola a fost resetată pentru {user.email}")


@click.command("retry-rates")
@with_appcontext
def retry_rates():
    """Ia cursul BNR pentru facturile care îl așteaptă."""
    solved, left = invoices.retry_rates()
    click.echo(f"Facturi cu curs adăugat: {solved}. Rămase în așteptare: {left}.")


def register_commands(app):
    app.cli.add_command(create_admin)
    app.cli.add_command(reset_password)
    app.cli.add_command(retry_rates)
