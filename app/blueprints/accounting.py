from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..extensions import db
from ..models import CURRENCIES, EDITABLE_STATUSES, Invoice, PurchaseOrder, Receipt, Supplier
from ..security import role_required
from ..services import catalog, invoices, live, matching, orders, receiving
from ..services.errors import BusinessError
from ..services.numbers import (
    format_money,
    parse_money,
    parse_price,
    parse_quantity,
    parse_vat_rate,
)
from ..timeutils import local_today
from .common import get_or_404, to_date, to_int

bp = Blueprint("accounting", __name__, url_prefix="/contabilitate")

LINE_FIELDS = ("order_line_id", "description", "quantity", "unit_price", "vat_rate")


@bp.get("/")
@role_required("accounting")
def index():
    return render_template("accounting/invoices.html", invoices=invoices.list_invoices(),
                           version=live.invoices_version())


@bp.get("/facturi/versiune")
@role_required("accounting")
def invoices_version():
    return {"version": live.invoices_version()}


@bp.get("/facturi/<int:invoice_id>/versiune")
@role_required("accounting")
def invoice_version(invoice_id):
    return {"version": live.invoice_version(get_or_404(Invoice, invoice_id))}


def _form_rows():
    """Rândurile trimise. Un rând fără cantitate și fără preț nu face parte din factură."""
    columns = [request.form.getlist(name) for name in LINE_FIELDS]
    if len({len(column) for column in columns}) != 1:
        abort(400)
    rows = [dict(zip(LINE_FIELDS, values)) for values in zip(*columns)]
    return [row for row in rows if row["quantity"].strip() or row["unit_price"].strip()]


def _data(rows):
    return invoices.InvoiceData(
        supplier_id=to_int(request.form.get("supplier_id")),
        order_id=to_int(request.form.get("order_id")),
        number=request.form.get("number"),
        invoice_date=to_date(request.form.get("invoice_date")),
        due_date=to_date(request.form.get("due_date")),
        currency=request.form.get("currency"),
        net_total=parse_money(request.form.get("net_total"), "Total net"),
        vat_total=parse_money(request.form.get("vat_total"), "Total TVA"),
        total=parse_money(request.form.get("total"), "Total de plată"),
        lines=[
            invoices.LineData(
                order_line_id=to_int(row["order_line_id"]),
                description=row["description"],
                quantity=parse_quantity(row["quantity"]),
                unit_price=parse_price(row["unit_price"]),
                vat_rate=parse_vat_rate(row["vat_rate"]),
            )
            for row in rows
        ],
    )


def _blank_row(order_line=None):
    return {
        "order_line_id": str(order_line.id) if order_line else "",
        "description": order_line.product.name if order_line else "",
        "quantity": "", "unit_price": "", "vat_rate": "",
    }


def _form(invoice, supplier_id, order_id, values, rows):
    supplier = get_or_404(Supplier, supplier_id)
    order = db.session.get(PurchaseOrder, order_id) if order_id else None
    if order is not None and order.supplier_id != supplier.id:
        if request.method == "GET":
            abort(404)
        order = None  # formular trimis cu o comandă străină: se reafișează cu mesajul de eroare
    if not rows:
        rows = [_blank_row(line) for line in order.lines] if order else [_blank_row()]
    return render_template(
        "accounting/invoice_form.html",
        invoice=invoice, supplier=supplier, order=order, values=values, rows=rows,
        currencies=CURRENCIES, today=local_today(),
    )


@bp.route("/facturi/noua", methods=["GET", "POST"])
@role_required("accounting")
def new_invoice():
    if request.method == "POST":
        rows = _form_rows()
        try:
            invoice = invoices.create_invoice(current_user, _data(rows))
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
            supplier_id = to_int(request.form.get("supplier_id")) or abort(400)
            return _form(None, supplier_id, to_int(request.form.get("order_id")), request.form, rows)
        flash("Factura a fost salvată.", "success")
        return redirect(url_for("accounting.invoice_detail", invoice_id=invoice.id))

    supplier_id = to_int(request.args.get("supplier_id"))
    order_choice = request.args.get("order_id")
    if supplier_id is None or order_choice is None:
        # Întâi furnizorul și comanda, ca formularul să ofere liniile comenzii.
        return render_template(
            "accounting/invoice_start.html",
            suppliers=catalog.all_suppliers(),
            supplier_id=supplier_id,
            orders=invoices.supplier_orders(supplier_id) if supplier_id else [],
        )
    order_id = to_int(order_choice)
    order = db.session.get(PurchaseOrder, order_id) if order_id else None
    values = {"invoice_date": local_today().isoformat(), "currency": order.currency if order else "RON"}
    return _form(None, supplier_id, order_id, values, [])


@bp.get("/facturi/totaluri")
@role_required("accounting")
def invoice_totals():
    """Totalurile calculate din linii, pentru formular. Nu salvează nimic."""
    columns = [request.args.getlist(name) for name in ("quantity", "unit_price", "vat_rate")]
    if len({len(column) for column in columns}) != 1:
        abort(400)
    try:
        lines = [
            invoices.LineData("", parse_quantity(quantity), parse_price(price), parse_vat_rate(vat))
            for quantity, price, vat in zip(*columns)
            if quantity.strip() or price.strip()  # aceleași rânduri ca la salvare
        ]
    except BusinessError as error:
        return {"error": str(error)}
    if not lines:
        return {"error": "Completați cel puțin un rând."}
    net, vat, total = invoices.computed_totals(lines)
    return {"net_total": format_money(net), "vat_total": format_money(vat), "total": format_money(total)}


@bp.get("/facturi/<int:invoice_id>")
@role_required("accounting")
def invoice_detail(invoice_id):
    invoice = get_or_404(Invoice, invoice_id)
    return render_template(
        "accounting/invoice_detail.html",
        invoice=invoice,
        amounts={line.id: invoices.line_amounts(line) for line in invoice.lines},
        computed=invoices.computed_totals(invoice.lines),
        computed_ron=invoices.computed_totals_ron(invoice),
        version=live.invoice_version(invoice),
        editable=invoice.status in EDITABLE_STATUSES,
        cancel_request=invoices.open_cancel_request(invoice_id),
        decidable=invoice.status in matching.OPEN_STATUSES,
        issues=matching.active_issues(invoice_id),
        issue_labels=matching.ISSUE_LABELS,
        rows=matching.comparison(invoice),
    )


def _decide(invoice_id, action, success):
    get_or_404(Invoice, invoice_id)
    try:
        action()
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash(success, "success")
    return redirect(url_for("accounting.invoice_detail", invoice_id=invoice_id))


@bp.post("/facturi/<int:invoice_id>/aprobare")
@role_required("accounting")
def approve_invoice(invoice_id):
    reason = request.form.get("reason")
    return _decide(invoice_id, lambda: invoices.approve(current_user, invoice_id, reason),
                   "Factura a fost aprobată.")


@bp.post("/facturi/<int:invoice_id>/respingere")
@role_required("accounting")
def reject_invoice(invoice_id):
    reason = request.form.get("reason")
    return _decide(invoice_id, lambda: invoices.reject(current_user, invoice_id, reason),
                   "Factura a fost respinsă.")


@bp.route("/facturi/<int:invoice_id>/editare", methods=["GET", "POST"])
@role_required("accounting")
def edit_invoice(invoice_id):
    invoice = get_or_404(Invoice, invoice_id)
    if invoice.status not in EDITABLE_STATUSES:
        flash("Doar facturile neaprobate și nerespinse pot fi editate.", "danger")
        return redirect(url_for("accounting.invoice_detail", invoice_id=invoice_id))

    if request.method == "POST":
        rows = _form_rows()
        try:
            invoices.update_invoice(current_user, invoice_id, _data(rows))
        except BusinessError as error:
            db.session.rollback()
            flash(str(error), "danger")
            invoice = db.session.get(Invoice, invoice_id)
            return _form(invoice, invoice.supplier_id, invoice.order_id, request.form, rows)
        flash("Factura a fost modificată.", "success")
        return redirect(url_for("accounting.invoice_detail", invoice_id=invoice_id))

    # ?order_id= permite legarea la altă comandă a aceluiași furnizor.
    chosen = request.args.get("order_id")
    order_id = invoice.order_id if chosen is None else to_int(chosen)
    values = {
        "number": invoice.number,
        "invoice_date": invoice.invoice_date.isoformat(),
        "due_date": invoice.due_date.isoformat() if invoice.due_date else "",
        "currency": invoice.currency,
        "net_total": f"{invoice.net_total:.2f}",
        "vat_total": f"{invoice.vat_total:.2f}",
        "total": f"{invoice.total:.2f}",
    }
    rows = [
        {
            "order_line_id": str(line.order_line_id or "") if order_id == invoice.order_id else "",
            "description": line.description,
            "quantity": f"{line.quantity:.3f}",
            "unit_price": f"{line.unit_price:.2f}",
            "vat_rate": f"{line.vat_rate:.2f}",
        }
        for line in invoice.lines
    ]
    return render_template(
        "accounting/invoice_form.html",
        invoice=invoice, supplier=invoice.supplier,
        order=db.session.get(PurchaseOrder, order_id) if order_id in
        {item.id for item in invoices.supplier_orders(invoice.supplier_id)} else None,
        values=values, rows=rows, currencies=CURRENCIES, today=local_today(),
        supplier_orders=invoices.supplier_orders(invoice.supplier_id),
    )


@bp.post("/facturi/<int:invoice_id>/cerere-stergere")
@role_required("accounting")
def request_cancel(invoice_id):
    get_or_404(Invoice, invoice_id)
    try:
        invoices.request_cancel(current_user, invoice_id, request.form.get("reason"))
    except BusinessError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Cererea a fost trimisă administratorului.", "success")
    return redirect(url_for("accounting.invoice_detail", invoice_id=invoice_id))


# --- comenzi și recepții legate de facturi (doar citire) ----------------------


@bp.get("/comenzi/<int:order_id>")
@role_required("accounting")
def order_detail(order_id):
    order = get_or_404(PurchaseOrder, order_id)
    if not invoices.order_has_invoices(order_id):
        abort(404)
    accepted = orders.accepted_quantities([line.id for line in order.lines])
    return render_template(
        "accounting/order_detail.html",
        order=order, accepted=accepted, receipts=receiving.receipts_for_order(order_id),
    )


@bp.get("/receptii/<int:receipt_id>")
@role_required("accounting")
def receipt_detail(receipt_id):
    receipt = get_or_404(Receipt, receipt_id)
    order_ids = {line.order_line.order_id for line in receipt.lines if line.order_line}
    if receipt.order_id:
        order_ids.add(receipt.order_id)
    if not any(invoices.order_has_invoices(order_id) for order_id in order_ids):
        abort(404)
    return render_template("receipts/detail.html", receipt=receipt, can_cancel=False)
