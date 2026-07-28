"""
Turns a raw Pabau invoice payload into a decision: what should happen to
it in Xero, if anything, this run.
"""

import hashlib
import json

from config import (
    ISSUING_COMPANY_TO_WALLET,
    DEPOSIT_INVOICE_NO_PREFIX,
    DEPOSIT_ITEM_CATEGORY,
)


def invoice_hash(invoice: dict) -> str:
    """Stable hash of the fields that matter for change detection.
    If this changes between runs for the same invoice ID, something
    was edited in Pabau (amount, items, issuing_company) and we should
    re-sync rather than skip."""
    d = invoice["details"]
    relevant = {
        "invoice_no": d["invoice_no"],
        "inv_total": d["inv_total"],
        "issuing_company": d.get("issuing_company"),
        "status": d["status"],
        "items": [
            {
                "name": i["item_name"],
                "qty": i["quantity"],
                "price": i["unit_price"],
                "discount": i.get("dicount_amount", 0),
            }
            for i in invoice.get("items", [])
        ],
    }
    return hashlib.sha256(
        json.dumps(relevant, sort_keys=True).encode()
    ).hexdigest()


def get_booking_id(invoice: dict):
    """An invoice's items can carry different booking_ids (e.g. a
    service item linked to an appointment plus a retail item that
    isn't). For deposits there's exactly one item ('On Account') so its
    booking_id is what we key on. For final invoices we return the
    first non-null booking_id found."""
    for item in invoice.get("items", []):
        bid = item.get("booking_id")
        if bid:
            return bid
    return None


def is_deposit(invoice: dict) -> bool:
    d = invoice["details"]
    if d["invoice_no"].startswith(DEPOSIT_INVOICE_NO_PREFIX):
        return True
    items = invoice.get("items", [])
    if len(items) == 1 and items[0].get("item_category") == DEPOSIT_ITEM_CATEGORY:
        return True
    return False


def get_wallet(invoice: dict):
    """Returns the internal wallet key ('medical' / 'aesthetics' /
    'pharmacy'), or None if this invoice doesn't have a company
    assigned yet (deposits before checkout, or auto-generated
    membership/package invoices that never went through reception)."""
    issuing_company = invoice["details"].get("issuing_company")
    if not issuing_company:
        return None
    return ISSUING_COMPANY_TO_WALLET.get(issuing_company)


def classify(invoice: dict, conn) -> dict:
    """Returns a dict describing the action to take:
        {"action": "skip_unchanged"}
        {"action": "record_deposit", ...}
        {"action": "sync_invoice", "wallet": ..., "deposit_to_allocate": dict|None}
        {"action": "unroutable", "reason": ...}
    """
    from sync_state import get_synced_invoice, find_open_deposit

    d = invoice["details"]
    pabau_id = d["id"]
    h = invoice_hash(invoice)

    existing = get_synced_invoice(conn, pabau_id)
    if existing and existing["invoice_hash"] == h and existing["status"] == "synced":
        return {"action": "skip_unchanged"}

    booking_id = get_booking_id(invoice)

    if is_deposit(invoice):
        return {
            "action": "record_deposit",
            "booking_id": booking_id,
            "hash": h,
        }

    wallet = get_wallet(invoice)
    if wallet is None:
        return {
            "action": "unroutable",
            "reason": f"No issuing_company mapping for invoice {d['invoice_no']!r} "
                      f"(issuing_company={d.get('issuing_company')!r})",
        }

    deposit = find_open_deposit(conn, booking_id) if booking_id else None

    return {
        "action": "sync_invoice",
        "wallet": wallet,
        "hash": h,
        "booking_id": booking_id,
        "deposit_to_allocate": deposit,
    }
