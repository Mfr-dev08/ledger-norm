"""Workflow steps shared by the command line and the desktop app."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ledger_norm import db
from ledger_norm.export import build_entries, describe_totals, render, write_file
from ledger_norm.importer import ImportSummary, import_statement
from ledger_norm.money import format_minor
from ledger_norm.parser import (
    BankProfile,
    ParsedStatement,
    load_profile,
    parse_statement,
)
from ledger_norm.rules import RuleSummary, apply_rules, load_rules

PREVIEW_ROWS = 10


@dataclass(frozen=True)
class ProcessReport:
    """Result of importing and categorizing one statement."""

    imported: ImportSummary
    rules: RuleSummary
    review: tuple[str, ...]


@dataclass(frozen=True)
class ExportReport:
    """Result of writing an export file."""

    entries: int
    uncategorized: int
    totals: tuple[str, ...]


def process_statement(
    ledger: Path, statement_path: Path, profile_path: Path, rules_path: Path
) -> ProcessReport:
    """Import a statement and categorize it, creating the ledger if needed.

    The profile, rules, and statement are all read before anything is saved.
    """
    profile = load_profile(profile_path)
    rules = load_rules(rules_path)
    statement = parse_statement(statement_path, profile)
    if not ledger.exists():
        ledger.parent.mkdir(parents=True, exist_ok=True)
        db.initialize(ledger)
    with db.open_ledger(ledger) as conn:
        imported = import_statement(conn, statement, profile)
        applied = apply_rules(conn, rules)
        review = tuple(review_line(row) for row in db.fetch_uncategorized(conn))
    return ProcessReport(imported, applied, review)


def export_ledger(ledger: Path, output: Path) -> ExportReport:
    """Write every transaction. A ``.json`` name selects JSON, otherwise CSV."""
    with db.open_ledger(ledger) as conn:
        rows = db.fetch_transactions(conn, db.Filters())
    entries = build_entries(rows)
    fmt = "json" if output.suffix.lower() == ".json" else "csv"
    write_file(output, render(entries, fmt))
    return ExportReport(
        entries=len(entries),
        uncategorized=sum(row["category"] is None for row in rows),
        totals=tuple(describe_totals(entries)),
    )


def preview_lines(statement: ParsedStatement, profile: BankProfile) -> list[str]:
    """Describe a parsed statement without saving it."""
    units = profile.amount_format.minor_units
    lines = [
        f"{item.booked_on}  {format_minor(item.amount_minor, units):>14} "
        f"{profile.currency}  {item.description}"
        for item in statement.transactions[:PREVIEW_ROWS]
    ]
    lines.append(
        f"Preview: {len(statement.transactions)} valid, "
        f"{len(statement.errors)} invalid; nothing saved"
    )
    return lines


def review_line(row: sqlite3.Row) -> str:
    """Format one uncategorized transaction."""
    amount = format_minor(row["amount_minor"], row["minor_units"])
    merchant = f"  [{row['merchant']}]" if row["merchant"] else ""
    return (
        f"#{row['id']:<5} {row['booked_on']}  {amount:>14} {row['currency']}  "
        f"{row['description']}{merchant}"
    )
