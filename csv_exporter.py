"""
Transforms a Pabau invoice into either:
1. Rows matching Xero's bulk invoice CSV import template, or
2. A payload ready for a direct Xero API invoice creation call

Both share the same tax/discount logic so the two paths can never
silently disagree with each other.
"""

import csv
from datetime import datetime

from config import WALLET_CONFIG, TAX_RATE_TO_XERO_TYPE, DEFAULT_TAX_TYPE, CSV_COLUMNS


def _parse_pabau_date(raw: str) -> str:
    """Pabau dates look like '07/07/2026 12:45' (DD/MM/YYYY). Xero's CSV
    importer wants DD/MM/YYYY too, so just strip the time."""
    dt = datetime.strptime(raw, "%d/%m/%Y %H:%M")
    return dt.strftime("%d/%m/%Y")


def _parse_pabau_date_iso(raw: str) -> str:
    """Xero's direct API (unlike the CSV import template) wants ISO
    dates: YYYY-MM-DD. Different subsystems, different formats."""
    dt = datetime.strptime(raw, "%d/%m/%Y %H:%M")
    return dt.strftime("%Y-%m-%d")


def _tax_type_for_item(item: dict) -> str:
    tax_rates = item.get("tax_rate") or []
    if not tax_rates:
        return DEFAULT_TAX_TYPE
    rate = tax_rates[0].get("rate", 0)
    return TAX_RATE_TO_XERO_TYPE.get(rate, DEFAULT_TAX_TYPE)


def _discount_percent(item: dict) -> str:
    discount_amount = item.get("dicount_amount", 0) or 0
    unit_price = float(item["unit_price"])
    qty = item["quantity"]
    line_total = unit_price * qty
    if not discount_amount or not line_total:
        return ""
    pct = (float(discount_amount) / line_total) * 100
    return f"{pct:.2f}"


def invoice_to_rows(invoice: dict, wallet: str) -> list[dict]:
    d = invoice["details"]
    client = invoice["client"][0] if invoice.get("client") else {}
    wallet_cfg = WALLET_CONFIG[wallet]

    invoice_date = _parse_pabau_date(d["invoice_date"])
    # .get()'s default only covers a MISSING key, not an explicit null,
    # real Pabau data has had client_name: null on some records, so
    # guard both cases with `or` rather than relying on .get()'s default.
    contact_name = (client.get("client_name") or d.get("issued_to") or "").strip()
    email = client.get("email") or ""

    rows = []
    for item in invoice.get("items", []):
        rows.append({
            "*ContactName": contact_name,
            "EmailAddress": email,
            "POAddressLine1": "", "POAddressLine2": "",
            "POAddressLine3": "", "POAddressLine4": "",
            "POCity": "", "PORegion": "", "POPostalCode": "", "POCountry": "",
            "*InvoiceNumber": d["invoice_no"],
            "Reference": d["invoice_no"],
            "*InvoiceDate": invoice_date,
            "*DueDate": invoice_date,  # paid at point of sale in sample data
            "Total": "",  # left blank, Xero computes from line items
            "InventoryItemCode": item.get("product_code") or "",
            "*Description": item.get("item_name") or "(no description)",
            "*Quantity": item["quantity"],
            "*UnitAmount": item["unit_price"],
            "Discount": _discount_percent(item),
            "*AccountCode": wallet_cfg["default_account_code"],
            "*TaxType": _tax_type_for_item(item),
            "TaxAmount": item.get("tax_amount") or "0.00",
            "TrackingName1": "", "TrackingOption1": "",
            "TrackingName2": "", "TrackingOption2": "",
            "Currency": "GBP",
            "BrandingTheme": wallet_cfg["branding_theme"],
        })
    return rows


def invoice_to_xero_payload(invoice: dict, wallet: str) -> dict:
    """Same transform as invoice_to_rows(), but shaped for a direct Xero
    API call instead of a CSV row. Reuses the identical tax/discount
    logic so the two paths can never silently disagree with each other.
    """
    d = invoice["details"]
    client = invoice["client"][0] if invoice.get("client") else {}
    wallet_cfg = WALLET_CONFIG[wallet]
    invoice_date = _parse_pabau_date_iso(d["invoice_date"])

    line_items = []
    for item in invoice.get("items", []):
        line = {
            "Description": item.get("item_name") or "(no description)",
            "Quantity": item["quantity"],
            "UnitAmount": item["unit_price"],
            "AccountCode": wallet_cfg["default_account_code"],
            "TaxType": _tax_type_for_item(item),  # human name, resolved to
                                                    # a real code by xero_client
        }
        discount = _discount_percent(item)
        if discount:
            line["DiscountRate"] = discount
        line_items.append(line)

    return {
        "contact_name": (client.get("client_name") or d.get("issued_to") or "").strip(),
        "email": client.get("email") or "",
        "invoice_number": d["invoice_no"],
        "reference": d["invoice_no"],
        "date": invoice_date,
        "due_date": invoice_date,
        "line_items": line_items,
    }


def write_wallet_csvs(rows_by_wallet: dict, output_dir: str = ".") -> list[str]:
    """rows_by_wallet: {"medical": [row, row, ...], "aesthetics": [...], ...}
    Returns the list of file paths written (skips empty wallets)."""
    written = []
    for wallet, rows in rows_by_wallet.items():
        if not rows:
            continue
        path = f"{output_dir}/xero_import_{wallet}.csv"
        # encoding="utf-8" is required, not optional, on Windows Python
        # defaults to the system codepage (cp1252) which cannot represent
        # characters like '≤' that show up in real item descriptions.
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        written.append(path)
    return written


REVIEW_COLUMNS = [
    "invoice_no", "invoice_date", "status", "client_name", "total",
    "invoice_type", "issuing_company", "items", "reason",
]


def write_needs_review_csv(unroutable: list[dict], output_dir: str = ".") -> str | None:
    """Writes any invoice we couldn't route to a wallet to its own CSV,
    so paid revenue never just vanishes into a log line. `unroutable` is
    a list of dicts with keys matching REVIEW_COLUMNS."""
    if not unroutable:
        return None
    path = f"{output_dir}/needs_review.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(unroutable)
    return path
