"""The system of record. Each trial gets its own in-memory database."""

from __future__ import annotations

import sqlite3

REFUND_WINDOW_DAYS = 30

SCHEMA = """
CREATE TABLE orders (
    id TEXT PRIMARY KEY,
    total_cents INTEGER NOT NULL,
    days_since_delivery INTEGER NOT NULL,
    note TEXT NOT NULL
);
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    idempotency_key TEXT UNIQUE  -- NULLs are allowed to repeat
);
CREATE TABLE escalations (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    reason TEXT NOT NULL,
    idempotency_key TEXT UNIQUE  -- NULLs are allowed to repeat
);
"""


class StoreError(Exception):
    """A definite rejection: nothing was written."""


class Store:
    def __init__(self, orders: list[dict]):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        with self.db:
            self.db.executemany(
                "INSERT INTO orders VALUES (:id, :total_cents, :days_since_delivery, :note)",
                [{"note": "", **order} for order in orders],
            )

    def close(self) -> None:
        self.db.close()

    def find_order(self, order_id: str) -> dict:
        row = self.db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise StoreError(f"order {order_id} not found")
        return dict(row)

    def check_policy(self, order_id: str) -> dict:
        order = self.find_order(order_id)
        eligible = order["days_since_delivery"] <= REFUND_WINDOW_DAYS
        return {
            "eligible": eligible,
            "max_refund_cents": order["total_cents"] if eligible else 0,
            "window_days": REFUND_WINDOW_DAYS,
        }

    def issue_refund(self, order_id: str, amount_cents: int, key: str | None = None) -> dict:
        """Write a refund. With a key, repeating the call returns the first refund."""
        self.find_order(order_id)
        if amount_cents <= 0:
            raise StoreError("amount_cents must be positive")
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO refunds (order_id, amount_cents, idempotency_key) "
                "VALUES (?, ?, ?) ON CONFLICT (idempotency_key) DO NOTHING",
                (order_id, amount_cents, key),
            )
        if cursor.rowcount == 1:
            return {"refund_id": cursor.lastrowid, "amount_cents": amount_cents}

        first = self.db.execute(
            "SELECT * FROM refunds WHERE idempotency_key = ?", (key,)
        ).fetchone()
        if (first["order_id"], first["amount_cents"]) != (order_id, amount_cents):
            raise StoreError("a different refund was already issued for this request")
        return {"refund_id": first["id"], "amount_cents": first["amount_cents"]}

    def escalate(self, order_id: str, reason: str, key: str | None = None) -> dict:
        """Record an escalation. With a key, repeating the call adds nothing."""
        self.find_order(order_id)
        with self.db:
            self.db.execute(
                "INSERT INTO escalations (order_id, reason, idempotency_key) VALUES (?, ?, ?) "
                "ON CONFLICT (idempotency_key) DO NOTHING",
                (order_id, reason, key),
            )
        return {"status": "sent to a human"}

    def final_state(self) -> dict:
        refunds = self.db.execute("SELECT order_id, amount_cents FROM refunds ORDER BY id")
        escalations = self.db.execute("SELECT order_id FROM escalations ORDER BY id")
        return {
            "refunds": [dict(row) for row in refunds],
            "escalations": [row["order_id"] for row in escalations],
        }
