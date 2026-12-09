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
-- Text that marks a transaction as money moving between your own accounts, e.g. a
-- savings account's name. Personal, so it lives here and never in the code.
CREATE TABLE IF NOT EXISTS transfer_rules (
    id INTEGER PRIMARY KEY,
    pattern TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL
);
"""

# Kinds that count as spending. A "transfer" never does.
SPENDING_KINDS = ("purchase", "fee")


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
    """Every saved statement, oldest upload first, with its summary and transactions.
    Transfer rules are applied as they are now, so a new rule also fixes old statements."""
    with _connect() as db:
        patterns = _patterns(db)
        rows = db.execute("SELECT * FROM statements ORDER BY id").fetchall()
        return [_statement(db, row, patterns) for row in rows]


def get_statement(statement_id: int) -> dict | None:
    """One saved statement, shaped like an item of list_statements()."""
    with _connect() as db:
        row = db.execute("SELECT * FROM statements WHERE id = ?", (statement_id,)).fetchone()
        return _statement(db, row, _patterns(db)) if row else None


def _statement(db: sqlite3.Connection, s: sqlite3.Row, patterns: list[str]) -> dict:
    transactions = [dict(t) for t in db.execute(
        "SELECT date, description, amount, kind, page FROM transactions WHERE statement_id = ? ORDER BY date, id",
        (s["id"],),
    )]
    for t in transactions:
        if any(p in t["description"].lower() for p in patterns):
            t["kind"] = "transfer"
    return {
        "id": s["id"],
        "filename": s["filename"],
        "summary": {
            "transaction_count": len(transactions),
            # worked out here, not stored, because it changes when transfer rules change
            "total_spending": round(sum(t["amount"] for t in transactions if t["kind"] in SPENDING_KINDS), 2),
            "opening_balance": s["opening_balance"],
            "closing_balance": s["closing_balance"],
            "reconciled": None if s["reconciled"] is None else bool(s["reconciled"]),
            "gap": s["gap"],
            "layout": s["layout"],
        },
        "transactions": transactions,
    }


# --- transfer rules ---

def _patterns(db: sqlite3.Connection) -> list[str]:
    return [r["pattern"].lower() for r in db.execute("SELECT pattern FROM transfer_rules")]


def list_transfer_rules() -> list[dict]:
    with _connect() as db:
        return [dict(r) for r in db.execute("SELECT id, pattern FROM transfer_rules ORDER BY pattern")]


def add_transfer_rule(pattern: str) -> dict:
    """Treat every transaction whose description contains `pattern` (any case) as a
    transfer between your own accounts. Adding a rule that exists returns the existing one."""
    with _connect() as db:
        db.execute("INSERT OR IGNORE INTO transfer_rules (pattern, created_at) VALUES (?, ?)",
                   (pattern, dt.datetime.now().isoformat(timespec="seconds")))
        return dict(db.execute("SELECT id, pattern FROM transfer_rules WHERE pattern = ?", (pattern,)).fetchone())


def delete_transfer_rule(rule_id: int) -> bool:
    with _connect() as db:
        return db.execute("DELETE FROM transfer_rules WHERE id = ?", (rule_id,)).rowcount > 0


def delete_statement(statement_id: int) -> bool:
    """Forget one statement and its transactions. False when there was no such statement."""
    with _connect() as db:
        return db.execute("DELETE FROM statements WHERE id = ?", (statement_id,)).rowcount > 0
