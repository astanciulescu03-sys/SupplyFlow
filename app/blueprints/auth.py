from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..forms import LoginForm, ResetRequestForm
from ..security import home_url, is_safe_next
from ..services import users

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(home_url(current_user))

    form = LoginForm()
    if form.validate_on_submit():
        user = users.authenticate(form.email.data, form.password.data)
        if user is not None:
            session.clear()
            login_user(user)
            target = request.args.get("next")
            return redirect(target if is_safe_next(target) else home_url(user))
        flash("Email sau parolă greșite.", "danger")
    return render_template("auth/login.html", form=form)


@bp.post("/logout")
@login_required
def logout():
    users.record_logout(current_user)
    logout_user()
    session.clear()
    flash("V-ați delogat.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/parola-uitata", methods=["GET", "POST"])
def forgot_password():
    form = ResetRequestForm()
    if form.validate_on_submit():
        users.request_password_reset(form.email.data, form.message.data)
        # Același mesaj indiferent dacă există contul.
        flash("Dacă există un cont activ cu acest email, administratorul va vedea cererea.", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot_password.html", form=form)
