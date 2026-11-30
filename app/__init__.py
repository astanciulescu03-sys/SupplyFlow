from flask import Flask, render_template
from flask_wtf.csrf import CSRFError

from . import models  # noqa: F401  (înregistrează tabelele pentru migrări)
from .cli import register_commands
from .config import load_config
from .extensions import csrf, db, login_manager, migrate
from .timeutils import to_local


def create_app(config_name="development"):
    app = Flask(__name__)
    app.config.update(load_config(config_name))

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    login_manager.init_app(app)

    from .blueprints import accounting, admin, auth, main, purchasing, warehouse

    for module in (main, auth, purchasing, warehouse, accounting, admin):
        app.register_blueprint(module.bp)

    register_commands(app)

    @app.template_filter("local_time")
    def local_time(value):
        return to_local(value).strftime("%d.%m.%Y %H:%M:%S") if value else ""

    @app.template_filter("qty")
    def qty(value):
        text = f"{value:.3f}".rstrip("0").rstrip(".")
        return text.replace(".", ",")

    @app.template_filter("money")
    def money(value):
        return f"{value:.2f}".replace(".", ",")

    @app.template_filter("rate")
    def rate(value):
        return f"{value:.4f}".replace(".", ",")

    @app.template_filter("ro_date")
    def ro_date(value):
        return value.strftime("%d.%m.%Y")

    def error_page(code, message):
        return render_template("error.html", code=code, message=message), code

    app.register_error_handler(403, lambda e: error_page(403, "Nu aveți acces la această pagină."))
    app.register_error_handler(404, lambda e: error_page(404, "Pagina nu există."))
    app.register_error_handler(
        CSRFError,
        lambda e: error_page(400, "Formularul a expirat. Reîncărcați pagina și încercați din nou."),
    )

    @app.errorhandler(500)
    def server_error(error):
        db.session.rollback()
        return error_page(500, "A apărut o eroare. Încercați din nou.")

    return app
