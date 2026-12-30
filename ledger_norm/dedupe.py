"""Deterministic fingerprints that make statement imports idempotent."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

from ledger_norm.parser import ParsedTransaction


@dataclass(frozen=True)
class FingerprintedTransaction:
    """A parsed transaction plus its identity within a bank account."""

    transaction: ParsedTransaction
    normalized_description: str
    occurrence_index: int
    fingerprint: str


def normalize_description(text: str) -> str:
    """Fold case, Unicode variants, and whitespace so cosmetic edits match."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def compute_fingerprint(
    booked_on: date,
    amount_minor: int,
    normalized_description: str,
    occurrence_index: int,
) -> str:
    """Return the SHA-256 identity of one transaction.

    JSON encoding keeps field boundaries unambiguous.
    """
    payload = json.dumps(
        [
            booked_on.isoformat(),
            amount_minor,
            normalized_description,
            occurrence_index,
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def fingerprint_all(
    transactions: Iterable[ParsedTransaction],
) -> Iterator[FingerprintedTransaction]:
    """Fingerprint one statement, numbering identical rows 0, 1, 2, ...

    Two identical coffees on one day therefore both survive, while the same two
    rows in an overlapping statement produce the same two fingerprints.
    """
    seen: Counter[tuple[date, int, str]] = Counter()
    for transaction in transactions:
        description = normalize_description(transaction.description)
        key = (transaction.booked_on, transaction.amount_minor, description)
        occurrence = seen[key]
        seen[key] += 1
        yield FingerprintedTransaction(
            transaction=transaction,
            normalized_description=description,
            occurrence_index=occurrence,
            fingerprint=compute_fingerprint(*key, occurrence),
        )
