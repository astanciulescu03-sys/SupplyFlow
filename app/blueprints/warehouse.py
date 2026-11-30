from flask import Blueprint, render_template

from ..security import role_required

bp = Blueprint("warehouse", __name__, url_prefix="/depozit")


@bp.get("/")
@role_required("warehouse")
def index():
    return render_template("placeholder.html", title="Depozit")
