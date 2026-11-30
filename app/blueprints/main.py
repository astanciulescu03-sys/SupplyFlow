"""Pagina de test: arată că aplicația rulează și că baza de date răspunde."""

from flask import Blueprint, current_app, render_template
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db

bp = Blueprint("main", __name__)


@bp.get("/")
def index():
    try:
        db.session.execute(text("SELECT 1"))
        database_ok = True
    except (SQLAlchemyError, RuntimeError):
        # Detaliile rămân în log; utilizatorul nu primește mesaje interne.
        current_app.logger.exception("Conexiunea la baza de date a eșuat")
        database_ok = False
    return render_template("index.html", database_ok=database_ok), 200 if database_ok else 503
