"""Local SQLite state for the bridge.

The store exists for one reason above all: idempotency. Before the bridge
writes an expense entry to Clio it records (and later checks) the mapping

    melio payment id  ->  clio activity id

so a payment can never be expensed twice, no matter how many times /sync
runs. It also remembers vendor -> Melio external account mappings and the
billable/memo choices made at /pay time, which the Melio payment object
itself does not carry.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments (
    melio_payment_id TEXT PRIMARY KEY,
    matter_id        TEXT,
    vendor_name      TEXT,
    amount_cents     INTEGER NOT NULL,
    status           TEXT,
    memo             TEXT,
    billable         INTEGER NOT NULL DEFAULT 1,
    clio_activity_id INTEGER,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vendors (
    vendor_key       TEXT PRIMARY KEY,
    vendor_name      TEXT NOT NULL,
    melio_account_id TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # -- vendors ---------------------------------------------------------

    def get_vendor_account(self, vendor_key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT melio_account_id FROM vendors WHERE vendor_key = ?",
                (vendor_key,),
            ).fetchone()
        return row["melio_account_id"] if row else None

    def save_vendor_account(
        self, vendor_key: str, vendor_name: str, melio_account_id: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO vendors (vendor_key, vendor_name, melio_account_id)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(vendor_key) DO UPDATE SET"
                "   vendor_name = excluded.vendor_name,"
                "   melio_account_id = excluded.melio_account_id",
                (vendor_key, vendor_name, melio_account_id),
            )
            self._conn.commit()

    # -- payments --------------------------------------------------------

    def upsert_payment(
        self,
        melio_payment_id: str,
        *,
        amount_cents: int,
        status: str | None = None,
        matter_id: str | None = None,
        vendor_name: str | None = None,
        memo: str | None = None,
        billable: bool | None = None,
    ) -> dict[str, Any]:
        """Insert or update a payment row, preserving fields already known.

        Fields passed as None never overwrite an existing value -- /sync
        learns status from Melio but must not clobber the billable flag or
        memo captured at /pay time, and nothing may ever clear a recorded
        clio_activity_id.
        """
        now = _now()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM payments WHERE melio_payment_id = ?",
                (melio_payment_id,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO payments (melio_payment_id, matter_id,"
                    " vendor_name, amount_cents, status, memo, billable,"
                    " clio_activity_id, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                    (
                        melio_payment_id,
                        matter_id,
                        vendor_name,
                        amount_cents,
                        status,
                        memo,
                        1 if billable is None else int(billable),
                        now,
                        now,
                    ),
                )
            else:
                merged = {
                    "matter_id": matter_id
                    if matter_id is not None
                    else existing["matter_id"],
                    "vendor_name": vendor_name
                    if vendor_name is not None
                    else existing["vendor_name"],
                    "status": status if status is not None else existing["status"],
                    "memo": memo if memo is not None else existing["memo"],
                    "billable": existing["billable"]
                    if billable is None
                    else int(billable),
                }
                self._conn.execute(
                    "UPDATE payments SET matter_id = ?, vendor_name = ?,"
                    " amount_cents = ?, status = ?, memo = ?, billable = ?,"
                    " updated_at = ? WHERE melio_payment_id = ?",
                    (
                        merged["matter_id"],
                        merged["vendor_name"],
                        amount_cents,
                        merged["status"],
                        merged["memo"],
                        merged["billable"],
                        now,
                        melio_payment_id,
                    ),
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM payments WHERE melio_payment_id = ?",
                (melio_payment_id,),
            ).fetchone()
        return dict(row)

    def get_payment(self, melio_payment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM payments WHERE melio_payment_id = ?",
                (melio_payment_id,),
            ).fetchone()
        return dict(row) if row else None

    def mark_activity(self, melio_payment_id: str, clio_activity_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE payments SET clio_activity_id = ?, updated_at = ?"
                " WHERE melio_payment_id = ?",
                (clio_activity_id, _now(), melio_payment_id),
            )
            self._conn.commit()

    def list_payments(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM payments ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
