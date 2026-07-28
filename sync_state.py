"""
Persistent state for the sync.

Two jobs:
1. Idempotency - never create the same Xero invoice twice, even if this
   script runs on the same Pabau data multiple times.
2. Deposit matching - remember open "Money on Account" deposits by
   booking_id so that when the real service invoice shows up (which may
   be a brand new invoice, or the SAME invoice edited in place - both
   happen at reception) we recognise it and allocate the deposit instead
   of double-counting revenue.
"""

import sqlite3
from contextlib import contextmanager

DB_PATH = "sync_state.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS synced_invoices (
    pabau_invoice_id   INTEGER PRIMARY KEY,
    pabau_invoice_no   TEXT NOT NULL,
    wallet              TEXT NOT NULL,
    booking_id          INTEGER,
    invoice_hash        TEXT NOT NULL,
    xero_invoice_id     TEXT,
    status               TEXT NOT NULL,  -- 'pending' | 'synced' | 'failed'
    last_synced_at       TEXT
);

CREATE TABLE IF NOT EXISTS open_deposits (
    booking_id          INTEGER PRIMARY KEY,
    pabau_invoice_id    INTEGER NOT NULL,
    pabau_invoice_no    TEXT NOT NULL,
    amount               TEXT NOT NULL,
    client_name          TEXT,
    xero_prepayment_id   TEXT,           -- filled in once deposit->Xero sync exists
    status                TEXT NOT NULL, -- 'open' | 'allocated'
    created_at            TEXT NOT NULL
);
"""


@contextmanager
def get_conn(db_path: str = DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: str = DB_PATH):
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA)


def get_synced_invoice(conn, pabau_invoice_id: int):
    row = conn.execute(
        "SELECT * FROM synced_invoices WHERE pabau_invoice_id = ?",
        (pabau_invoice_id,),
    ).fetchone()
    return dict(row) if row else None


def upsert_synced_invoice(conn, *, pabau_invoice_id, pabau_invoice_no,
                           wallet, booking_id, invoice_hash,
                           xero_invoice_id=None, status="pending",
                           synced_at=None):
    conn.execute(
        """
        INSERT INTO synced_invoices
            (pabau_invoice_id, pabau_invoice_no, wallet, booking_id,
             invoice_hash, xero_invoice_id, status, last_synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(pabau_invoice_id) DO UPDATE SET
            pabau_invoice_no = excluded.pabau_invoice_no,
            wallet = excluded.wallet,
            booking_id = excluded.booking_id,
            invoice_hash = excluded.invoice_hash,
            xero_invoice_id = excluded.xero_invoice_id,
            status = excluded.status,
            last_synced_at = excluded.last_synced_at
        """,
        (pabau_invoice_id, pabau_invoice_no, wallet, booking_id,
         invoice_hash, xero_invoice_id, status, synced_at),
    )


def find_open_deposit(conn, booking_id: int):
    if booking_id is None:
        return None
    row = conn.execute(
        "SELECT * FROM open_deposits WHERE booking_id = ? AND status = 'open'",
        (booking_id,),
    ).fetchone()
    return dict(row) if row else None


def record_deposit(conn, *, booking_id, pabau_invoice_id, pabau_invoice_no,
                    amount, client_name, created_at):
    conn.execute(
        """
        INSERT INTO open_deposits
            (booking_id, pabau_invoice_id, pabau_invoice_no, amount,
             client_name, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'open', ?)
        ON CONFLICT(booking_id) DO NOTHING
        """,
        (booking_id, pabau_invoice_id, pabau_invoice_no, amount,
         client_name, created_at),
    )


def mark_deposit_allocated(conn, booking_id: int):
    conn.execute(
        "UPDATE open_deposits SET status = 'allocated' WHERE booking_id = ?",
        (booking_id,),
    )
