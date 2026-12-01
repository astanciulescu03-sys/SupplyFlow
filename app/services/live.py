"""Amprenta datelor afișate pe o pagină, ca browserul să afle că s-au schimbat. Doar citire.

Pagina primește amprenta la afișare, apoi o cere periodic și o compară.
"""

import hashlib

from . import invoices, matching, receiving, stock


def _fingerprint(data):
    return hashlib.sha256(repr(data).encode("utf-8")).hexdigest()[:16]


def invoice_version(invoice):
    cancel_request = invoices.open_cancel_request(invoice.id)
    return _fingerprint((
        invoice.status, invoice.number, invoice.total, invoice.exchange_rate, invoice.decision_reason,
        [(issue.type, issue.details) for issue in matching.active_issues(invoice.id)],
        cancel_request.id if cancel_request else None,
        [(row["line"].id, row["accepted"], row["invoiced"], row["current"])
         for row in matching.comparison(invoice)],
    ))


def invoices_version():
    return _fingerprint([
        (invoice.id, invoice.number, invoice.status, invoice.total, invoice.total_ron)
        for invoice in invoices.list_invoices()
    ])


def stock_version(*, with_orders=False):
    """with_orders: Achizițiile văd și cât e comandat pentru produsele ajunse la limită."""
    data = [(product.id, quantity, product.min_stock) for product, quantity in receiving.stock_levels()]
    if with_orders:
        data.append([(product.id, ordered) for product, _, ordered in stock.low_stock()])
    return _fingerprint(data)


def purchasing_menu():
    """Ce linkuri din meniul Achizițiilor trebuie să clipească."""
    return {"pending": receiving.has_pending_lines(), "empty_stock": stock.has_unordered_low_stock()}
