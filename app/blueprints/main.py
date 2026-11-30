from flask import Blueprint, redirect
from flask_login import current_user, login_required

from ..security import home_url

bp = Blueprint("main", __name__)


@bp.get("/")
@login_required
def index():
    return redirect(home_url(current_user))
