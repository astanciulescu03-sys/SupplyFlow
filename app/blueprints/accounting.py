from flask import Blueprint, render_template

from ..security import role_required

bp = Blueprint("accounting", __name__, url_prefix="/contabilitate")


@bp.get("/")
@role_required("accounting")
def index():
    return render_template("placeholder.html", title="Contabilitate")
