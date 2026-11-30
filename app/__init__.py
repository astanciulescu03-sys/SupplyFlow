from flask import Flask

from .config import load_config
from .extensions import csrf, db, migrate


def create_app(config_name="development"):
    app = Flask(__name__)
    app.config.update(load_config(config_name))

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    from .blueprints.main import bp as main_bp

    app.register_blueprint(main_bp)

    return app
