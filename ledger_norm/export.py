"""Double-entry export with an explicit balance check."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from ledger_norm.errors import LedgerError
from ledger_norm.money import format_minor

UNCATEGORIZED = "Uncategorized"
SUSPENSE_ACCOUNT = "Suspense:Uncategorized"
CSV_COLUMNS = (
    "entry_id", "date", "description", "account", "debit", "credit",
    "currency", "category", "tags",
)  # fmt: skip

_FORMULA_PREFIXES = ("=", "+", "-", "@")


@dataclass(frozen=True)
class Posting:
    """One side of an entry. Positive is a debit, negative is a credit."""

    account: str
    amount_minor: int


@dataclass(frozen=True)
class JournalEntry:
    """A balanced double-entry record of one bank transaction."""

    entry_id: int
    booked_on: str
    description: str
    currency: str
    minor_units: int
    category: str
    tags: tuple[str, ...]
    postings: tuple[Posting, ...]


def build_entries(rows: Iterable[sqlite3.Row]) -> list[JournalEntry]:
    """Turn transactions into entries and verify that they balance."""
    entries = [_build_entry(row) for row in rows]
    check_balanced(entries)
    return entries


def check_balanced(entries: Iterable[JournalEntry]) -> None:
    """Raise if any entry's debits and credits differ."""
    for entry in entries:
        difference = sum(posting.amount_minor for posting in entry.postings)
        if difference != 0:
            raise LedgerError(
                f"entry {entry.entry_id} is out of balance by {difference} minor units"
            )


def debit_credit_totals(
    entries: Iterable[JournalEntry],
) -> dict[str, tuple[int, int]]:
    """Return ``{currency: (total_debits, total_credits)}`` in minor units."""
    totals: defaultdict[str, list[int]] = defaultdict(lambda: [0, 0])
    for entry in entries:
        for posting in entry.postings:
            side = 0 if posting.amount_minor >= 0 else 1
            totals[entry.currency][side] += abs(posting.amount_minor)
    return {currency: (sides[0], sides[1]) for currency, sides in totals.items()}


def write_csv(
    entries: Sequence[JournalEntry], stream: TextIO, *, escape_formulas: bool = True
) -> None:
    """Write one line per posting."""
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for entry in entries:
        text = entry.description
        if escape_formulas and text.startswith(_FORMULA_PREFIXES):
            text = f"'{text}"
        for posting in entry.postings:
            writer.writerow(_csv_row(entry, posting, text))


def write_json(entries: Sequence[JournalEntry], stream: TextIO) -> None:
    """Write entries as JSON with amounts as strings and integer minor units."""
    document = {"format_version": 1, "entries": [_json_entry(e) for e in entries]}
    json.dump(document, stream, ensure_ascii=False, indent=2)
    stream.write("\n")


def render(
    entries: Sequence[JournalEntry], fmt: str, *, escape_formulas: bool = True
) -> str:
    """Return the export as text in ``csv`` or ``json`` format."""
    buffer = io.StringIO()
    if fmt == "json":
        write_json(entries, buffer)
    else:
        write_csv(entries, buffer, escape_formulas=escape_formulas)
    return buffer.getvalue()


def write_file(path: Path, content: str) -> None:
    """Write export text as UTF-8 without changing its line endings."""
    try:
        path.write_text(content, encoding="utf-8", newline="")
    except OSError as exc:
        raise LedgerError(f"cannot write {path}: {exc.strerror}") from exc


def describe_totals(entries: Sequence[JournalEntry]) -> list[str]:
    """Return one line per currency showing that debits equal credits."""
    units = {entry.currency: entry.minor_units for entry in entries}
    return [
        f"{currency}: debits {format_minor(debits, units[currency])} = "
        f"credits {format_minor(credits, units[currency])}"
        for currency, (debits, credits) in debit_credit_totals(entries).items()
    ]


def _build_entry(row: sqlite3.Row) -> JournalEntry:
    amount = row["amount_minor"]
    bank = Posting(row["bank_account"], amount)
    contra = Posting(row["contra_account"] or SUSPENSE_ACCOUNT, -amount)
    return JournalEntry(
        entry_id=row["id"],
        booked_on=row["booked_on"],
        description=row["description"],
        currency=row["currency"],
        minor_units=row["minor_units"],
        category=row["category"] or UNCATEGORIZED,
        tags=tuple(json.loads(row["tags_json"])),
        # Journals conventionally list the debit line first.
        postings=(bank, contra) if amount >= 0 else (contra, bank),
    )


def _csv_row(entry: JournalEntry, posting: Posting, description: str) -> list[object]:
    amount = format_minor(abs(posting.amount_minor), entry.minor_units)
    is_debit = posting.amount_minor >= 0
    return [
        entry.entry_id,
        entry.booked_on,
        description,
        posting.account,
        amount if is_debit else "",
        "" if is_debit else amount,
        entry.currency,
        entry.category,
        ";".join(entry.tags),
    ]


def _json_entry(entry: JournalEntry) -> dict[str, object]:
    return {
        "entry_id": entry.entry_id,
        "date": entry.booked_on,
        "description": entry.description,
        "currency": entry.currency,
        "minor_units": entry.minor_units,
        "category": entry.category,
        "tags": list(entry.tags),
        "postings": [
            {
                "account": posting.account,
                "amount": format_minor(posting.amount_minor, entry.minor_units),
                "amount_minor": posting.amount_minor,
            }
            for posting in entry.postings
        ],
    }
