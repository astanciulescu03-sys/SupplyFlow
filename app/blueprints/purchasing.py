from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import (
    CURRENCIES,
    Invoice,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    Receipt,
    ReceiptLine,
    Supplier,
)
from ..security import role_required
from ..services import catalog, invoices, live, matching, orders, receiving, stock as stocks
from ..services.errors import BusinessError
from ..services.numbers import parse_price, parse_quantity
from ..timeutils import local_today
from .common import get_or_404, to_date, to_int

bp = Blueprint("purchasing", __name__, url_prefix="/achizitii")


@bp.app_context_processor
def menu_alerts():
    """Pentru meniul din base.html. Interogarea rulează doar când meniul Achizițiilor o cere."""
    return {
        "has_pending_goods": receiving.has_pending_lines,
        "has_empty_stock": stocks.has_unordered_out_of_stock,
    }


# --- comenzi ------------------------------------------------------------------


@bp.get("/")
@role_required("purchasing")
def index():
    today = local_today()
    overdue = orders.overdue_lines(today)
    return render_template(
        "purchasing/orders.html",
        orders=orders.list_orders(),
        overdue_ids={line.order_id for line, _ in overdue},
    )


@bp.get("/intarziate")
@role_required("purchasing")
def overdue():
    today = local_today()
    return render_template("purchasing/overdue.html", rows=orders.overdue_lines(today), today=today)


def _form_rows():
    """Liniile trimise din formular; rândurile complet goale se ignoră."""
    columns = [request.form.getlist(name) for name in ("line_id", "product_id", "quantity", "unit_price")]
    if len({len(column) for column in columns}) != 1:
        abort(400)
    rows = [dict(zip(("id", "product_id", "quantity", "unit_price"), values)) for values in zip(*columns)]
    return [row for row in rows if any(row[key].strip() for key in ("product_id", "quantity", "unit_price"))]


def _order_data(rows):
    lines = [
        orders.LineData(
            id=to_int(row["id"]),
            product_id=to_int(row["product_id"]),
            quantity=parse_quantity(row["quantity"]),
            unit_price=parse_price(row["unit_price"]),
        )
        for row in rows
    ]
    return {
        "supplier_id": to_int(request.form.get("supplier_id")),
        "order_date": to_date(request.form.get("order_date")),
        "expected_date": to_date(request.form.get("expected_date")),
        "currency": request.form.get("currency"),
        "lines": lines,
    }


def _order_form(order, values, rows):
    return render_template(
        "purchasing/order_form.html",
        order=order,
        values=values,
        rows=rows or [{"id": "", "product_id": "", "quantity": "", "unit_price": ""}],
        suppliers=catalog.all_suppliers(),
        products=catalog.all_products(),
        currencies=CURRENCIES,
    )


@bp.route("/comenzi/noua", methods=["GET", "POST"])
@role_required("purchasing")
def new_order():
    if request.method == "POST":
        rows = _form_rows()
        try:
            order = orders.create_order(current_user, **_order_data(rows))
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
            return _order_form(None, request.form, rows)
        flash(f"Comanda {order.number} a fost creată.", "success")
        return redirect(url_for("purchasing.order_detail", order_id=order.id))
    return _order_form(None, {"order_date": local_today().isoformat(), "currency": "RON"}, [])


@bp.get("/comenzi/<int:order_id>")
@role_required("purchasing")
def order_detail(order_id):
    order = get_or_404(PurchaseOrder, order_id)
    accepted = orders.accepted_quantities([line.id for line in order.lines])
    return render_template(
        "purchasing/order_detail.html",
        order=order,
        accepted=accepted,
        remaining={line.id: orders.remaining_quantity(line, accepted) for line in order.lines},
        has_receipts=orders.has_receipts(order),
        receipts=receiving.list_receipts(order.id),
        today=local_today(),
        overdue=any(line.order_id == order.id for line, _ in orders.overdue_lines()),
    )


@bp.route("/comenzi/<int:order_id>/editare", methods=["GET", "POST"])
@role_required("purchasing")
def edit_order(order_id):
    order = get_or_404(PurchaseOrder, order_id)
    if order.status == "cancelled":
        flash("Comanda este anulată.", "danger")
        return redirect(url_for("purchasing.order_detail", order_id=order_id))
    if orders.has_receipts(order) or order.status == "received":
        flash("Pentru această comandă se poate schimba doar data așteptată.", "info")
        return redirect(url_for("purchasing.order_detail", order_id=order_id))

    if request.method == "POST":
        rows = _form_rows()
        try:
            orders.update_order(current_user, order_id, **_order_data(rows))
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
            return _order_form(db.session.get(PurchaseOrder, order_id), request.form, rows)
        flash("Comanda a fost modificată.", "success")
        return redirect(url_for("purchasing.order_detail", order_id=order_id))

    values = {
        "supplier_id": str(order.supplier_id),
        "order_date": order.order_date.isoformat(),
        "expected_date": order.expected_date.isoformat(),
        "currency": order.currency,
    }
    rows = [
        {
            "id": str(line.id),
            "product_id": str(line.product_id),
            "quantity": f"{line.quantity:.3f}",
            "unit_price": f"{line.unit_price:.2f}",
        }
        for line in order.lines
    ]
    return _order_form(order, values, rows)


def _run(order_id, action, success):
    """Rulează o acțiune din pagina comenzii și revine la ea cu un mesaj."""
    try:
        action()
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash(success, "success")
    return redirect(url_for("purchasing.order_detail", order_id=order_id))


@bp.post("/comenzi/<int:order_id>/data")
@role_required("purchasing")
def change_expected_date(order_id):
    get_or_404(PurchaseOrder, order_id)
    expected = to_date(request.form.get("expected_date"))
    return _run(order_id, lambda: orders.change_expected_date(current_user, order_id, expected),
                "Data așteptată a fost modificată.")


@bp.post("/comenzi/<int:order_id>/anulare")
@role_required("purchasing")
def cancel_order(order_id):
    get_or_404(PurchaseOrder, order_id)
    reason = request.form.get("reason")
    return _run(order_id, lambda: orders.cancel_order(current_user, order_id, reason),
                "Comanda a fost anulată.")


@bp.post("/linii/<int:line_id>/inchide")
@role_required("purchasing")
def close_line(line_id):
    order_id = get_or_404(PurchaseOrderLine, line_id).order_id
    reason = request.form.get("reason")
    return _run(order_id, lambda: orders.close_line(current_user, line_id, reason),
                "Linia a fost închisă.")


@bp.post("/linii/<int:line_id>/redeschide")
@role_required("purchasing")
def reopen_line(line_id):
    order_id = get_or_404(PurchaseOrderLine, line_id).order_id
    return _run(order_id, lambda: orders.reopen_line(current_user, line_id),
                "Linia a fost redeschisă.")


# --- marfă primită ------------------------------------------------------------


@bp.get("/in-asteptare")
@role_required("purchasing")
def pending():
    return render_template(
        "purchasing/pending.html", lines=receiving.pending_lines(), products=catalog.all_products()
    )


@bp.post("/in-asteptare/<int:line_id>")
@role_required("purchasing")
def decide(line_id):
    get_or_404(ReceiptLine, line_id)
    decision = request.form.get("decision")
    if decision not in ("accept", "reject"):
        abort(400)
    try:
        receiving.decide_line(
            current_user, line_id, accept=decision == "accept",
            reason=request.form.get("reason"), product_id=to_int(request.form.get("product_id")),
        )
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Marfa a fost acceptată." if decision == "accept" else "Marfa a fost respinsă.", "success")
    return redirect(url_for("purchasing.pending"))


@bp.route("/regularizare", methods=["GET", "POST"])
@role_required("purchasing")
def regularization():
    if request.method == "POST":
        try:
            prices = {
                line_id: parse_price(request.form.get(f"price_{line_id}"))
                for value in request.form.getlist("line_id")
                if (line_id := to_int(value)) is not None
            }
            order = receiving.create_regularization(
                current_user, prices=prices, currency=request.form.get("currency")
            )
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
        else:
            flash(f"Comanda de regularizare {order.number} a fost creată.", "success")
            return redirect(url_for("purchasing.order_detail", order_id=order.id))
    return render_template(
        "purchasing/regularization.html",
        lines=receiving.unordered_accepted_lines(),
        currencies=CURRENCIES,
        selected=set(request.form.getlist("line_id")),
        values=request.form,
    )


@bp.get("/receptii")
@role_required("purchasing")
def receipts():
    return render_template("receipts/list.html", receipts=receiving.list_receipts(),
                           detail_endpoint="purchasing.receipt_detail")


@bp.get("/receptii/<int:receipt_id>")
@role_required("purchasing")
def receipt_detail(receipt_id):
    return render_template("receipts/detail.html", receipt=get_or_404(Receipt, receipt_id),
                           can_cancel=False)


@bp.get("/stoc")
@role_required("purchasing")
def stock():
    return render_template("receipts/stock.html", levels=receiving.stock_levels(),
                           empty={product.id: ordered for product, ordered in stocks.out_of_stock()},
                           watched=(url_for("purchasing.stock_version"), url_for("purchasing.stock"),
                                    live.stock_version(with_orders=True)))


@bp.get("/stoc/versiune")
@role_required("purchasing")
def stock_version():
    return {"version": live.stock_version(with_orders=True)}


@bp.get("/meniu/stare")
@role_required("purchasing")
def menu_state():
    return live.purchasing_menu()


@bp.get("/consumuri")
@role_required("purchasing")
def consumptions():
    return render_template("receipts/consumptions.html", consumptions=stocks.list_consumptions(),
                           can_cancel=False)


# --- facturi blocate (doar citire) --------------------------------------------


@bp.get("/facturi-blocate")
@role_required("purchasing")
def blocked_invoices():
    return render_template("purchasing/blocked_invoices.html", rows=invoices.blocked_invoices())


@bp.get("/facturi-blocate/<int:invoice_id>")
@role_required("purchasing")
def blocked_invoice(invoice_id):
    invoice = get_or_404(Invoice, invoice_id)
    if invoice.status != "blocked":
        abort(404)
    return render_template(
        "purchasing/blocked_invoice.html",
        invoice=invoice,
        issues=matching.active_issues(invoice_id),
        issue_labels=matching.ISSUE_LABELS,
        rows=matching.comparison(invoice),
    )


# --- furnizori și produse -----------------------------------------------------


@bp.get("/furnizori")
@role_required("purchasing")
def suppliers():
    return render_template("purchasing/suppliers.html", suppliers=catalog.all_suppliers())


@bp.get("/produse")
@role_required("purchasing")
def products():
    return render_template("purchasing/products.html", products=catalog.all_products())


def _catalog_form(model, item_id, fields, title, save, back):
    item = get_or_404(model, item_id) if item_id is not None else None
    values = {name: (getattr(item, name) or "") if item else "" for name, *_ in fields}
    if request.method == "POST":
        values = {name: request.form.get(name, "") for name, *_ in fields}
        try:
            save(current_user, item_id, **values)
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
        else:
            flash("Salvat.", "success")
            return redirect(url_for(back))
    return render_template(
        "purchasing/catalog_form.html", title=title, fields=fields, values=values, back=url_for(back)
    )


# (nume câmp, etichetă, obligatoriu)
SUPPLIER_FIELDS = [("name", "Nume", True), ("tax_id", "Cod fiscal", True), ("email", "Email", False)]
PRODUCT_FIELDS = [("sku", "Cod produs", True), ("name", "Denumire", True), ("unit", "Unitate de măsură", True)]


@bp.route("/furnizori/nou", methods=["GET", "POST"], defaults={"supplier_id": None})
@bp.route("/furnizori/<int:supplier_id>", methods=["GET", "POST"])
@role_required("purchasing")
def supplier_form(supplier_id):
    title = "Furnizor nou" if supplier_id is None else "Editare furnizor"
    return _catalog_form(Supplier, supplier_id, SUPPLIER_FIELDS, title,
                         catalog.save_supplier, "purchasing.suppliers")


@bp.route("/produse/nou", methods=["GET", "POST"], defaults={"product_id": None})
@bp.route("/produse/<int:product_id>", methods=["GET", "POST"])
@role_required("purchasing")
def product_form(product_id):
    title = "Produs nou" if product_id is None else "Editare produs"
    return _catalog_form(Product, product_id, PRODUCT_FIELDS, title,
                         catalog.save_product, "purchasing.products")
