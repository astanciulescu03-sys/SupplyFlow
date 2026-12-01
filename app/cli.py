"""Comenzi flask pentru primul administrator și pentru o parolă uitată."""

import click
from flask.cli import with_appcontext

from .services import demo, invoices, notifications, users
from .services.errors import BusinessError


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


@click.command("send-digest")
@click.option("--dry-run", is_flag=True, help="Afișează emailurile fără să le trimită sau să le noteze.")
@with_appcontext
def send_digest(dry_run):
    """Trimite sumarul zilnic: ce întârzie și ce e blocat."""
    counts = notifications.send_digests(dry_run=dry_run)
    if dry_run:
        click.echo(f"Simulare: {counts['skipped']} emailuri ar fi fost pregătite.")
    else:
        click.echo(f"Trimise: {counts['sent']}, deja trimise în acest interval: {counts['skipped']}, eșuate: {counts['failed']}.")
    if counts["failed"]:
        raise SystemExit(1)


@click.command("seed-demo")
@click.password_option("--password", prompt="Parola pentru conturile demo", confirmation_prompt="Repetați parola")
@with_appcontext
def seed_demo(password):
    """Conturi și date demonstrative. Doar pentru mediu demo, într-o bază goală."""
    try:
        demo.seed(password)
    except (BusinessError, users.UserError) as error:
        raise click.ClickException(str(error)) from None
    click.echo("Date demo create. Conturi: " + ", ".join(email for _, email, _ in demo.ACCOUNTS))


def register_commands(app):
    app.cli.add_command(create_admin)
    app.cli.add_command(reset_password)
    app.cli.add_command(retry_rates)
    app.cli.add_command(send_digest)
    app.cli.add_command(seed_demo)
