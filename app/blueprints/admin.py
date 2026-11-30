from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..forms import NewPasswordForm, UserForm
from ..models import AuditLog, User
from ..security import role_required
from ..services import audit, invoices, users
from ..services.errors import BusinessError
from ..timeutils import local_day_range_utc

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.get("/utilizatori")
@role_required("admin")
def users_list():
    all_users = db.session.execute(db.select(User).order_by(User.name)).scalars().all()
    return render_template(
        "admin/users.html", users=all_users, reset_requests=users.pending_reset_requests()
    )


@bp.route("/utilizatori/nou", methods=["GET", "POST"])
@role_required("admin")
def create_user():
    form = UserForm()
    if form.validate_on_submit():
        try:
            users.create_user(
                current_user, name=form.name.data, email=form.email.data,
                password=form.password.data, role=form.role.data,
            )
        except users.UserError as error:
            flash(str(error), "danger")
        else:
            flash("Contul a fost creat.", "success")
            return redirect(url_for("admin.users_list"))
    return render_template("admin/user_form.html", form=form)


def _set_active(user_id, active):
    try:
        users.set_active(current_user, user_id, active)
    except users.UserError as error:
        flash(str(error), "danger")
    else:
        flash("Contul a fost reactivat." if active else "Contul a fost dezactivat.", "success")
    return redirect(url_for("admin.users_list"))


@bp.post("/utilizatori/<int:user_id>/dezactiveaza")
@role_required("admin")
def deactivate_user(user_id):
    return _set_active(user_id, False)


@bp.post("/utilizatori/<int:user_id>/reactiveaza")
@role_required("admin")
def activate_user(user_id):
    return _set_active(user_id, True)


@bp.route("/utilizatori/<int:user_id>/parola", methods=["GET", "POST"])
@role_required("admin")
def reset_password(user_id):
    user = db.session.get(User, user_id) or abort(404)
    form = NewPasswordForm()
    if form.validate_on_submit():
        try:
            users.reset_password(current_user, user_id, form.password.data)
        except users.UserError as error:
            flash(str(error), "danger")
        else:
            flash("Parola a fost resetată.", "success")
            return redirect(url_for("admin.users_list"))
    return render_template("admin/reset_password.html", form=form, user=user)


@bp.get("/cereri-facturi")
@role_required("admin")
def invoice_requests():
    return render_template("admin/invoice_requests.html", requests=invoices.pending_cancel_requests())


@bp.post("/cereri-facturi/<int:request_id>")
@role_required("admin")
def decide_invoice_request(request_id):
    decision = request.form.get("decision")
    if decision not in ("approve", "refuse"):
        abort(400)
    try:
        invoices.decide_cancel(current_user, request_id, decision == "approve")
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Factura a fost ștearsă." if decision == "approve" else "Cererea a fost refuzată.", "success")
    return redirect(url_for("admin.invoice_requests"))


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@bp.get("/audit")
@role_required("admin")
def audit_log():
    filters = {key: request.args.get(key, "") for key in ("user_id", "action", "date_from", "date_to")}
    query = db.select(AuditLog).order_by(AuditLog.id.desc())

    if filters["user_id"] == "none":
        query = query.where(AuditLog.user_id.is_(None))
    elif filters["user_id"].isdecimal():
        query = query.where(AuditLog.user_id == int(filters["user_id"]))
    if filters["action"]:
        query = query.where(AuditLog.action == filters["action"])

    date_from, date_to = _parse_date(filters["date_from"]), _parse_date(filters["date_to"])
    try:
        if date_from:
            query = query.where(AuditLog.created_at >= local_day_range_utc(date_from)[0])
        if date_to:
            query = query.where(AuditLog.created_at < local_day_range_utc(date_to)[1])
    except OverflowError:
        flash("Dată în afara intervalului permis.", "danger")

    page = db.paginate(query, per_page=50, error_out=False)
    return render_template(
        "admin/audit.html",
        page=page,
        filters=filters,
        users=db.session.execute(db.select(User).order_by(User.name)).scalars().all(),
        action_labels=audit.ACTION_LABELS,
        anonymous_actions=audit.ANONYMOUS_ACTIONS,
    )
