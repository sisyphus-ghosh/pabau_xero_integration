"""
Pabau -> Xero sync.

Modes:
    python3 main.py sample_invoices.json          # test against a JSON file
    python3 main.py --live                        # live Pabau, last ~20 invoices
    python3 main.py --live --since 2026-06-14      # live Pabau, date range
    add --write-to-xero to any of the above to also create invoices
    directly in Xero (requires xero_tokens.json, run xero_authorize.py first)

Without --write-to-xero, this only writes CSVs (Phase 1, safe/reviewable).
With --write-to-xero, finalised invoices are created live in Xero as
DRAFT (see config.XERO_INVOICE_STATUS) in addition to the CSVs, which
still get written as a local audit trail either way.

Deposits (Money on Account) are NEVER written to Xero yet, regardless
of mode, that needs a confirmed bank/account code for prepayments from
the accountant first, guessing would risk a real bad posting. They're
tracked safely in sync_state.db either way.
"""

import json
import sys
from datetime import datetime, timezone

import sync_state
from classifier import classify
from csv_exporter import invoice_to_rows, invoice_to_xero_payload, write_wallet_csvs, write_needs_review_csv


def run(invoices_file: str | None = None, output_dir: str = ".",
        live: bool = False, since: str | None = None,
        write_to_xero: bool = False):
    sync_state.init_db()

    xero_client = None
    if write_to_xero:
        from xero_client import XeroClient
        xero_client = XeroClient()

    if live:
        from pabau_client import PabauClient
        client = PabauClient()
        if since:
            print(f"Fetching invoices from Pabau API since {since}...")
            invoices = client.get_invoices_since(since)
        else:
            print("Fetching invoices from Pabau API...")
            invoices = client.get_all_invoices()
        print(f"Using {len(invoices)} invoices.\n")
    else:
        with open(invoices_file, encoding="utf-8") as f:
            data = json.load(f)
        invoices = data["invoices"]
        # Same ordering fix as live mode: process oldest-first so a
        # deposit is always recorded before its matching final invoice
        # is processed, even though Pabau normally returns newest-first.
        invoices.sort(key=lambda inv: datetime.strptime(
            inv["details"]["invoice_date"], "%d/%m/%Y %H:%M"
        ))

    rows_by_wallet = {"medical": [], "aesthetics": [], "pharmacy": []}
    unroutable_detail = []
    summary = {
        "skipped_unchanged": 0,
        "deposits_recorded": 0,
        "invoices_synced": 0,
        "deposits_allocated": 0,
        "xero_created": 0,
        "xero_failed": 0,
        "unroutable": [],
    }

    with sync_state.get_conn() as conn:
        for invoice in invoices:
            d = invoice["details"]
            decision = classify(invoice, conn)
            now = datetime.now(timezone.utc).isoformat()

            if decision["action"] == "skip_unchanged":
                summary["skipped_unchanged"] += 1
                continue

            if decision["action"] == "record_deposit":
                client_info = invoice["client"][0] if invoice.get("client") else {}
                sync_state.record_deposit(
                    conn,
                    booking_id=decision["booking_id"],
                    pabau_invoice_id=d["id"],
                    pabau_invoice_no=d["invoice_no"],
                    amount=d["inv_total"],
                    client_name=client_info.get("client_name", ""),
                    created_at=now,
                )
                sync_state.upsert_synced_invoice(
                    conn,
                    pabau_invoice_id=d["id"],
                    pabau_invoice_no=d["invoice_no"],
                    wallet="unassigned",
                    booking_id=decision["booking_id"],
                    invoice_hash=decision["hash"],
                    status="synced",
                    synced_at=now,
                )
                summary["deposits_recorded"] += 1
                print(f"  [deposit]   {d['invoice_no']:<16} £{d['inv_total']:>8}  "
                      f"booking_id={decision['booking_id']} -> held, no Xero invoice yet")
                continue

            if decision["action"] == "unroutable":
                summary["unroutable"].append((d["invoice_no"], decision["reason"]))
                items = invoice.get("items", [])
                item_summary = ", ".join(
                    f"{i.get('item_name')!r} (category={i.get('item_category')!r})"
                    for i in items
                ) or "(no items)"
                client_info = invoice["client"][0] if invoice.get("client") else {}
                unroutable_detail.append({
                    "invoice_no": d["invoice_no"],
                    "invoice_date": d["invoice_date"],
                    "status": d["status"],
                    "client_name": client_info.get("client_name", d.get("issued_to", "")),
                    "total": d["inv_total"],
                    "invoice_type": d.get("invoice_type"),
                    "issuing_company": d.get("issuing_company"),
                    "items": item_summary,
                    "reason": decision["reason"],
                })
                print(f"  [SKIPPED]   {d['invoice_no']:<16} {decision['reason']}")
                print(f"              invoice_type={d.get('invoice_type')!r} "
                      f"status={d.get('status')!r} type={d.get('type')!r} "
                      f"insurer_id={d.get('insurer_id')!r}")
                print(f"              items: {item_summary}")
                continue

            # action == "sync_invoice"
            wallet = decision["wallet"]
            rows = invoice_to_rows(invoice, wallet)
            rows_by_wallet[wallet].extend(rows)

            note = ""
            if decision["deposit_to_allocate"]:
                dep = decision["deposit_to_allocate"]
                sync_state.mark_deposit_allocated(conn, decision["booking_id"])
                summary["deposits_allocated"] += 1
                note = (f" (allocating deposit {dep['pabau_invoice_no']} "
                        f"£{dep['amount']} against this invoice, in Pabau "
                        f"terms only, deposit allocation isn't written to "
                        f"Xero yet, see module docstring)")

            xero_invoice_id = None
            xero_status_note = ""
            if xero_client is not None:
                try:
                    payload = invoice_to_xero_payload(invoice, wallet)
                    xero_invoice_id = xero_client.create_invoice(wallet, **payload)
                    summary["xero_created"] += 1
                    xero_status_note = f" [Xero: {xero_invoice_id}]"
                except Exception as e:
                    summary["xero_failed"] += 1
                    xero_status_note = f" [XERO WRITE FAILED: {e}]"
                    print(f"  XERO ERROR on {d['invoice_no']}: {e}")

            sync_state.upsert_synced_invoice(
                conn,
                pabau_invoice_id=d["id"],
                pabau_invoice_no=d["invoice_no"],
                wallet=wallet,
                booking_id=decision["booking_id"],
                invoice_hash=decision["hash"],
                xero_invoice_id=xero_invoice_id,
                status="synced",
                synced_at=now,
            )
            summary["invoices_synced"] += 1
            print(f"  [{wallet:<10}] {d['invoice_no']:<16} £{d['inv_total']:>8}"
                  f"{note}{xero_status_note}")

    written = write_wallet_csvs(rows_by_wallet, output_dir)
    review_path = write_needs_review_csv(unroutable_detail, output_dir)

    print("\n--- Summary ---")
    print(f"Invoices synced to CSV:   {summary['invoices_synced']}")
    if write_to_xero:
        print(f"Created in Xero:          {summary['xero_created']}")
        print(f"Failed to write to Xero:  {summary['xero_failed']}")
    print(f"Deposits recorded (held): {summary['deposits_recorded']}")
    print(f"Deposits allocated:       {summary['deposits_allocated']}")
    print(f"Skipped (unchanged):      {summary['skipped_unchanged']}")
    print(f"Unroutable:               {len(summary['unroutable'])}")
    for inv_no, reason in summary["unroutable"]:
        print(f"  - {inv_no}: {reason}")
    print(f"\nCSV files written: {written}")
    if review_path:
        print(f"\n*** {len(unroutable_detail)} PAID invoice(s) could not be "
              f"routed and need a human decision. See {review_path} ***")


if __name__ == "__main__":
    if "--live" in sys.argv:
        since = None
        if "--since" in sys.argv:
            idx = sys.argv.index("--since")
            since = sys.argv[idx + 1]
        run(live=True, since=since, write_to_xero="--write-to-xero" in sys.argv)
    else:
        invoices_file = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "sample_invoices.json"
        run(invoices_file, write_to_xero="--write-to-xero" in sys.argv)
