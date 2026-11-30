from flask import Blueprint, render_template

from ..security import role_required

bp = Blueprint("purchasing", __name__, url_prefix="/achizitii")


@bp.get("/")
@role_required("purchasing")
def index():
    return render_template("placeholder.html", title="Achiziții")
