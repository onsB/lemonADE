"""Remember every statement that was read, so the history grows with each upload.

Stored in data/lemonade.db, which is git-ignored: it holds all your transactions.
"""

import datetime as dt
import hashlib
import json
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parents[1] / "data" / "lemonade.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS statements (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,  -- the same statement can only be saved once
    layout TEXT,
    opening_balance REAL,
    closing_balance REAL,
    reconciled INTEGER,
    gap REAL,
    total_spending REAL NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    statement_id INTEGER NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    amount REAL NOT NULL,
    kind TEXT NOT NULL,
    page INTEGER NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def fingerprint(summary: dict, transactions: list[dict]) -> str:
    """The same statement gives the same fingerprint, whatever its file name:
    same bank, same balances, same transactions."""
    key = [summary.get("layout"), summary.get("opening_balance"), summary.get("closing_balance"),
           [[str(t["date"]), t["amount"], t["description"]] for t in transactions]]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def save_statement(filename: str, summary: dict, transactions: list[dict]) -> tuple[int, str | None]:
    """Save a statement and its transactions. Returns (its id, None), or, when the same
    statement was saved before, (the saved one's id, the saved one's file name)."""
    key = fingerprint(summary, transactions)
    with _connect() as db:
        existing = db.execute("SELECT id, filename FROM statements WHERE fingerprint = ?", (key,)).fetchone()
        if existing:
            return existing["id"], existing["filename"]
        try:
            cursor = db.execute(
                "INSERT INTO statements (filename, fingerprint, layout, opening_balance, closing_balance,"
                " reconciled, gap, total_spending, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (filename, key, summary.get("layout"), summary.get("opening_balance"), summary.get("closing_balance"),
                 summary.get("reconciled"), summary.get("gap"), summary["total_spending"],
                 dt.datetime.now().isoformat(timespec="seconds")),
            )
        except sqlite3.IntegrityError:  # the same statement arrived twice at the same moment
            existing = db.execute("SELECT id, filename FROM statements WHERE fingerprint = ?", (key,)).fetchone()
            return existing["id"], existing["filename"]
        db.executemany(
            "INSERT INTO transactions (statement_id, date, description, amount, kind, page) VALUES (?, ?, ?, ?, ?, ?)",
            [(cursor.lastrowid, str(t["date"]), t["description"], t["amount"], t["kind"], t["page"]) for t in transactions],
        )
        return cursor.lastrowid, None


def list_statements() -> list[dict]:
    """Every saved statement, oldest upload first, with its summary and transactions."""
    with _connect() as db:
        statements = db.execute("SELECT * FROM statements ORDER BY id").fetchall()
        result = []
        for s in statements:
            transactions = db.execute(
                "SELECT date, description, amount, kind, page FROM transactions WHERE statement_id = ? ORDER BY date, id",
                (s["id"],),
            ).fetchall()
            result.append({
                "id": s["id"],
                "filename": s["filename"],
                "summary": {
                    "transaction_count": len(transactions),
                    "total_spending": s["total_spending"],
                    "opening_balance": s["opening_balance"],
                    "closing_balance": s["closing_balance"],
                    "reconciled": None if s["reconciled"] is None else bool(s["reconciled"]),
                    "gap": s["gap"],
                    "layout": s["layout"],
                },
                "transactions": [dict(t) for t in transactions],
            })
        return result


def delete_statement(statement_id: int) -> bool:
    """Forget one statement and its transactions. False when there was no such statement."""
    with _connect() as db:
        return db.execute("DELETE FROM statements WHERE id = ?", (statement_id,)).rowcount > 0
