"""Paginile Depozitului. Nicio pagină de aici nu primește și nu afișează prețuri."""

from uuid import uuid4

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import Consumption, Product, Receipt
from ..security import role_required
from ..services import catalog, live, receiving, stock as stocks
from ..services.errors import BusinessError
from ..services.numbers import parse_quantity, parse_threshold
from ..timeutils import local_to_utc, to_local, utcnow
from .common import get_or_404, to_datetime, to_int

bp = Blueprint("warehouse", __name__, url_prefix="/depozit")


@bp.get("/")
@role_required("warehouse")
def index():
    return render_template("warehouse/orders.html", orders=receiving.warehouse_orders())


def _extra_rows():
    columns = [request.form.getlist(f"extra_{name}") for name in ("product_id", "description", "quantity")]
    if len({len(column) for column in columns}) != 1:
        abort(400)
    rows = [dict(zip(("product_id", "description", "quantity"), values)) for values in zip(*columns)]
    return [row for row in rows if any(value.strip() for value in row.values())]


def _submit(order):
    received_at = to_datetime(request.form.get("received_at"))
    quantities = {
        line.id: parse_quantity(value)
        for line in (order.lines if order else [])
        if (value := request.form.get(f"qty_{line.id}", "").strip())
    }
    extras = [
        receiving.ExtraLine(
            quantity=parse_quantity(row["quantity"]),
            product_id=to_int(row["product_id"]),
            description=row["description"],
        )
        for row in _extra_rows()
    ]
    return receiving.create_receipt(
        current_user,
        token=request.form.get("token"),
        received_at=local_to_utc(received_at) if received_at else None,
        supplier_id=to_int(request.form.get("supplier_id")),
        order_id=order.id if order else None,
        delivery_note=request.form.get("delivery_note"),
        notes=request.form.get("notes"),
        order_quantities=quantities,
        extras=extras,
    )


def _receipt_form(order):
    if request.method == "POST":
        values, extras = request.form, _extra_rows()
    else:
        values = {"token": uuid4().hex, "received_at": to_local(utcnow()).strftime("%Y-%m-%dT%H:%M")}
        extras = []
    if order is None and not extras:
        extras = [{"product_id": "", "description": "", "quantity": ""}]
    return render_template(
        "warehouse/receipt_form.html",
        order=order,
        values=values,
        extras=extras,
        suppliers=catalog.all_suppliers(),
        products=catalog.all_products(),
    )


@bp.route("/receptii/noua", methods=["GET", "POST"], defaults={"order_id": None})
@bp.route("/comenzi/<int:order_id>/receptie", methods=["GET", "POST"])
@role_required("warehouse")
def new_receipt(order_id):
    order = None
    if order_id is not None:
        # La trimitere, comanda poate fi deja completă (alt coleg); serviciul tratează surplusul.
        found = receiving.warehouse_orders(order_id)
        if not found and request.method == "POST":
            found = receiving.warehouse_orders(order_id, statuses=("received",))
        if not found:
            abort(404)
        order = found[0]

    if request.method == "POST":
        try:
            receipt, created = _submit(order)
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
        else:
            flash("Recepția a fost înregistrată." if created else "Recepția era deja înregistrată.",
                  "success" if created else "warning")
            return redirect(url_for("warehouse.receipt_detail", receipt_id=receipt.id))
    return _receipt_form(order)


@bp.get("/receptii")
@role_required("warehouse")
def receipts():
    return render_template("receipts/list.html", receipts=receiving.list_receipts(),
                           detail_endpoint="warehouse.receipt_detail")


@bp.get("/receptii/<int:receipt_id>")
@role_required("warehouse")
def receipt_detail(receipt_id):
    return render_template("receipts/detail.html", receipt=get_or_404(Receipt, receipt_id),
                           can_cancel=True)


@bp.post("/receptii/<int:receipt_id>/anulare")
@role_required("warehouse")
def cancel_receipt(receipt_id):
    get_or_404(Receipt, receipt_id)
    try:
        receiving.cancel_receipt(current_user, receipt_id, request.form.get("reason"))
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Recepția a fost anulată.", "success")
    return redirect(url_for("warehouse.receipt_detail", receipt_id=receipt_id))


def _stock_page(values):
    watched = (url_for("warehouse.stock_version"), url_for("warehouse.stock"), live.stock_version())
    return render_template("receipts/stock.html", levels=receiving.stock_levels(), consume_form=values,
                           watched=watched)


@bp.get("/stoc/versiune")
@role_required("warehouse")
def stock_version():
    return {"version": live.stock_version()}


@bp.get("/stoc")
@role_required("warehouse")
def stock():
    return _stock_page({"token": uuid4().hex})


@bp.post("/produse/<int:product_id>/prag")
@role_required("warehouse")
def set_threshold(product_id):
    get_or_404(Product, product_id)
    try:
        changed = stocks.set_threshold(current_user, product_id, parse_threshold(request.form.get("threshold")))
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Pragul a fost salvat." if changed else "Pragul a rămas același.", "success")
    return redirect(url_for("warehouse.stock"))


@bp.post("/consum")
@role_required("warehouse")
def consume():
    try:
        _, created = stocks.consume(
            current_user,
            token=request.form.get("token"),
            product_id=to_int(request.form.get("product_id")),
            quantity=parse_quantity(request.form.get("quantity")),
            reason=request.form.get("reason"),
        )
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
        return _stock_page(request.form)
    flash("Consumul a fost înregistrat." if created else "Consumul era deja înregistrat.",
          "success" if created else "warning")
    return redirect(url_for("warehouse.stock"))


@bp.get("/consumuri")
@role_required("warehouse")
def consumptions():
    return render_template("receipts/consumptions.html", consumptions=stocks.list_consumptions(),
                           can_cancel=True)


@bp.post("/consumuri/<int:consumption_id>/anulare")
@role_required("warehouse")
def cancel_consumption(consumption_id):
    get_or_404(Consumption, consumption_id)
    try:
        stocks.cancel_consumption(current_user, consumption_id, request.form.get("reason"))
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Consumul a fost anulat.", "success")
    return redirect(url_for("warehouse.consumptions"))
