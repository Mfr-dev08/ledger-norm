"""SQLite storage. Every amount is an INTEGER count of minor units."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from ledger_norm.dedupe import FingerprintedTransaction
from ledger_norm.errors import DatabaseError
from ledger_norm.parser import BankProfile, ParsedStatement

SCHEMA_VERSION = 1

SCHEMA = f"""
BEGIN;
CREATE TABLE import_batches (
    id            INTEGER PRIMARY KEY,
    source_name   TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    profile_name  TEXT NOT NULL,
    bank_account  TEXT NOT NULL,
    imported_at   TEXT NOT NULL
);
CREATE TABLE raw_imports (
    id          INTEGER PRIMARY KEY,
    batch_id    INTEGER NOT NULL REFERENCES import_batches(id),
    line_number INTEGER NOT NULL,
    raw_json    TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('imported', 'duplicate', 'error')),
    error       TEXT,
    CHECK ((status = 'error') = (error IS NOT NULL))
);
CREATE INDEX raw_imports_batch ON raw_imports(batch_id);
CREATE TABLE transactions (
    id                     INTEGER PRIMARY KEY,
    raw_import_id          INTEGER NOT NULL UNIQUE REFERENCES raw_imports(id),
    bank_account           TEXT NOT NULL,
    booked_on              TEXT NOT NULL,
    description            TEXT NOT NULL,
    normalized_description TEXT NOT NULL,
    merchant               TEXT NOT NULL,
    amount_minor           INTEGER NOT NULL CHECK (typeof(amount_minor) = 'integer'),
    currency               TEXT NOT NULL,
    minor_units            INTEGER NOT NULL CHECK (minor_units BETWEEN 0 AND 4),
    occurrence_index       INTEGER NOT NULL CHECK (occurrence_index >= 0),
    fingerprint            TEXT NOT NULL CHECK (length(fingerprint) = 64),
    category               TEXT,
    contra_account         TEXT,
    tags_json              TEXT NOT NULL DEFAULT '[]',
    rule_id                TEXT,
    UNIQUE (bank_account, currency, fingerprint),
    CHECK ((category IS NULL) = (contra_account IS NULL))
);
CREATE INDEX transactions_date ON transactions(booked_on, id);
CREATE VIEW uncategorized_queue AS
    SELECT * FROM transactions WHERE category IS NULL;
CREATE TABLE rule_audit_log (
    id             INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id),
    rules_sha256   TEXT NOT NULL,
    old_rule_id    TEXT,
    new_rule_id    TEXT,
    old_category   TEXT,
    new_category   TEXT,
    old_account    TEXT,
    new_account    TEXT,
    old_tags_json  TEXT NOT NULL,
    new_tags_json  TEXT NOT NULL,
    changed_at     TEXT NOT NULL
);
CREATE INDEX rule_audit_transaction ON rule_audit_log(transaction_id);
PRAGMA user_version = {SCHEMA_VERSION};
COMMIT;
"""


@dataclass(frozen=True)
class Assignment:
    """The categorization currently attached to a transaction."""

    category: str | None
    account: str | None
    tags: tuple[str, ...]
    rule_id: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Assignment:
        """Read the assignment stored on a transaction row."""
        return cls(
            category=row["category"],
            account=row["contra_account"],
            tags=tuple(json.loads(row["tags_json"])),
            rule_id=row["rule_id"],
        )


@dataclass(frozen=True)
class Filters:
    """Optional limits for reading transactions."""

    bank_account: str | None = None
    date_from: date | None = None
    date_to: date | None = None


def initialize(path: Path) -> bool:
    """Create the ledger. Return ``False`` if it was already initialized."""
    with _translate_errors(path), closing(_open(path)) as conn:
        version = _version(conn)
        if version == SCHEMA_VERSION:
            return False
        tables = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version != 0 or tables:
            raise DatabaseError(f"{path} already contains a different database")
        conn.executescript(SCHEMA)
    if os.name == "posix":
        path.chmod(0o600)
    return True


@contextmanager
def open_ledger(path: Path) -> Iterator[sqlite3.Connection]:
    """Open an initialized ledger and always close it afterwards."""
    if not path.is_file():
        raise DatabaseError(f"{path} does not exist; run 'init' first")
    with _translate_errors(path), closing(_open(path)) as conn:
        version = _version(conn)
        if version != SCHEMA_VERSION:
            raise DatabaseError(
                f"{path} has schema version {version}, expected {SCHEMA_VERSION}"
            )
        yield conn


def insert_batch(
    conn: sqlite3.Connection,
    statement: ParsedStatement,
    profile: BankProfile,
    bank_account: str,
) -> int:
    """Record one import run and return its id."""
    cursor = conn.execute(
        "INSERT INTO import_batches (source_name, source_sha256, profile_name,"
        " bank_account, imported_at) VALUES (?, ?, ?, ?, ?)",
        (
            statement.source_name,
            statement.sha256,
            profile.name,
            bank_account,
            _utc_now(),
        ),
    )
    return _last_id(cursor)


def insert_raw(
    conn: sqlite3.Connection,
    batch_id: int,
    line_number: int,
    raw: dict[str, str],
    error: str | None = None,
) -> int:
    """Store the original cells of one statement row."""
    cursor = conn.execute(
        "INSERT INTO raw_imports (batch_id, line_number, raw_json, status, error)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            batch_id,
            line_number,
            json.dumps(raw, ensure_ascii=False),
            "error" if error else "imported",
            error,
        ),
    )
    return _last_id(cursor)


def insert_transaction(
    conn: sqlite3.Connection,
    raw_id: int,
    item: FingerprintedTransaction,
    profile: BankProfile,
    bank_account: str,
) -> bool:
    """Insert a transaction, or mark its raw row duplicate and return ``False``."""
    parsed = item.transaction
    cursor = conn.execute(
        "INSERT INTO transactions (raw_import_id, bank_account, booked_on,"
        " description, normalized_description, merchant, amount_minor, currency,"
        " minor_units, occurrence_index, fingerprint)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (bank_account, currency, fingerprint) DO NOTHING",
        (
            raw_id,
            bank_account,
            parsed.booked_on.isoformat(),
            parsed.description,
            item.normalized_description,
            parsed.merchant,
            parsed.amount_minor,
            profile.currency,
            profile.amount_format.minor_units,
            item.occurrence_index,
            item.fingerprint,
        ),
    )
    if cursor.rowcount == 1:
        return True
    conn.execute("UPDATE raw_imports SET status = 'duplicate' WHERE id = ?", (raw_id,))
    return False


def currency_scale(conn: sqlite3.Connection, currency: str) -> int | None:
    """Return the minor units already used for a currency, if any."""
    row = conn.execute(
        "SELECT minor_units FROM transactions WHERE currency = ? LIMIT 1", (currency,)
    ).fetchone()
    return None if row is None else row["minor_units"]


def fetch_for_rules(
    conn: sqlite3.Connection, include_categorized: bool
) -> list[sqlite3.Row]:
    """Return transactions that a rules run should examine."""
    source = "transactions" if include_categorized else "uncategorized_queue"
    return conn.execute(f"SELECT * FROM {source} ORDER BY booked_on, id").fetchall()


def fetch_uncategorized(
    conn: sqlite3.Connection, limit: int | None = None
) -> list[sqlite3.Row]:
    """Return the review queue, oldest first."""
    return conn.execute(
        "SELECT * FROM uncategorized_queue ORDER BY booked_on, id LIMIT ?",
        (-1 if limit is None else limit,),
    ).fetchall()


def count_uncategorized(conn: sqlite3.Connection) -> int:
    """Return the full size of the review queue."""
    row = conn.execute("SELECT count(*) FROM uncategorized_queue").fetchone()
    return int(row[0])


def fetch_transactions(conn: sqlite3.Connection, filters: Filters) -> list[sqlite3.Row]:
    """Return transactions in date order; date limits are inclusive."""
    clauses: list[str] = []
    values: list[str] = []
    if filters.bank_account is not None:
        clauses.append("bank_account = ?")
        values.append(filters.bank_account)
    if filters.date_from is not None:
        clauses.append("booked_on >= ?")
        values.append(filters.date_from.isoformat())
    if filters.date_to is not None:
        clauses.append("booked_on <= ?")
        values.append(filters.date_to.isoformat())
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return conn.execute(
        f"SELECT * FROM transactions{where} ORDER BY booked_on, id", values
    ).fetchall()


def save_assignment(
    conn: sqlite3.Connection, row: sqlite3.Row, new: Assignment, rules_sha256: str
) -> None:
    """Update a transaction's categorization and append an audit entry."""
    tags_json = json.dumps(new.tags, ensure_ascii=False)
    conn.execute(
        "UPDATE transactions SET category = ?, contra_account = ?, tags_json = ?,"
        " rule_id = ? WHERE id = ?",
        (new.category, new.account, tags_json, new.rule_id, row["id"]),
    )
    conn.execute(
        "INSERT INTO rule_audit_log (transaction_id, rules_sha256, old_rule_id,"
        " new_rule_id, old_category, new_category, old_account, new_account,"
        " old_tags_json, new_tags_json, changed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["id"],
            rules_sha256,
            row["rule_id"],
            new.rule_id,
            row["category"],
            new.category,
            row["contra_account"],
            new.account,
            row["tags_json"],
            tags_json,
            _utc_now(),
        ),
    )


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def _translate_errors(path: Path) -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:
        raise DatabaseError(f"database {path}: {exc}") from exc


def _version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _last_id(cursor: sqlite3.Cursor) -> int:
    if cursor.lastrowid is None:
        raise DatabaseError("insert did not return a row id")
    return cursor.lastrowid


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
