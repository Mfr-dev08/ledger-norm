"""Atomic, idempotent statement import."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ledger_norm import db
from ledger_norm.dedupe import fingerprint_all
from ledger_norm.errors import StatementError
from ledger_norm.parser import BankProfile, ParsedStatement, RowError

MAX_ERRORS_SHOWN = 10


@dataclass(frozen=True)
class ImportSummary:
    """Counts describing one import run."""

    batch_id: int
    imported: int
    duplicates: int
    invalid: int
    repeated_in_file: int


def import_statement(
    conn: sqlite3.Connection,
    statement: ParsedStatement,
    profile: BankProfile,
    *,
    bank_account: str | None = None,
    skip_invalid: bool = False,
) -> ImportSummary:
    """Store a parsed statement in one database transaction.

    Invalid rows reject the whole file unless ``skip_invalid`` is set, in which
    case they are kept in ``raw_imports`` with their error message.
    """
    if statement.errors and not skip_invalid:
        raise StatementError(_describe_errors(statement))
    _check_currency_scale(conn, profile)
    account = bank_account or profile.account
    imported = duplicates = repeated = 0
    with conn:
        batch_id = db.insert_batch(conn, statement, profile, account)
        for item in fingerprint_all(statement.transactions):
            parsed = item.transaction
            raw_id = db.insert_raw(conn, batch_id, parsed.line_number, parsed.raw)
            is_new = db.insert_transaction(conn, raw_id, item, profile, account)
            imported += is_new
            duplicates += not is_new
            repeated += is_new and item.occurrence_index > 0
        for error in statement.errors:
            db.insert_raw(conn, batch_id, error.line_number, error.raw, error.message)
    return ImportSummary(
        batch_id, imported, duplicates, len(statement.errors), repeated
    )


def format_row_errors(errors: tuple[RowError, ...]) -> str:
    """List row problems, capped so that a wrong profile stays readable."""
    lines = [f"  line {e.line_number}: {e.message}" for e in errors[:MAX_ERRORS_SHOWN]]
    hidden = len(errors) - len(lines)
    if hidden > 0:
        lines.append(f"  ... and {hidden} more")
    return "\n".join(lines)


def _describe_errors(statement: ParsedStatement) -> str:
    return (
        f"{statement.source_name} has {len(statement.errors)} invalid row(s); "
        f"nothing was imported\n{format_row_errors(statement.errors)}"
    )


def _check_currency_scale(conn: sqlite3.Connection, profile: BankProfile) -> None:
    existing = db.currency_scale(conn, profile.currency)
    if existing is not None and existing != profile.amount_format.minor_units:
        raise StatementError(
            f"{profile.currency} is already stored with {existing} minor unit "
            f"digits, but profile {profile.name!r} uses "
            f"{profile.amount_format.minor_units}"
        )
