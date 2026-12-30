"""Exact money parsing and formatting using Decimal and integer minor units."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from ledger_norm.errors import AmountError

MAX_DIGITS = 18  # Always fits SQLite's signed 64-bit INTEGER.

_SUFFIX = re.compile(r"\s*(?<![A-Za-z])(CR|DR)\.?$", re.IGNORECASE)
_PARENTHESES = re.compile(r"^\((.*)\)$")
_LEADING_SIGN = re.compile(r"^([+-])\s*")
_TRAILING_SIGN = re.compile(r"\s*([+-])$")


@dataclass(frozen=True)
class AmountFormat:
    """How a bank writes numbers."""

    minor_units: int = 2
    decimal_separator: str = "."
    thousands_separator: str = ","
    currency_symbols: tuple[str, ...] = ()


def parse_amount(text: str, fmt: AmountFormat) -> int:
    """Convert statement text to signed minor units, or raise ``AmountError``.

    Accepts ``-5.00``, ``5.00-``, ``(5.00)``, ``5.00 DR`` and ``5.00 CR``.
    Precision beyond ``fmt.minor_units`` is rejected, never rounded.
    """
    body = unicodedata.normalize("NFKC", text).replace("\u2212", "-")
    body = _remove_symbols(body, fmt.currency_symbols)
    sign, body = _extract_sign(body, text)
    whole, fraction = _split_number(body, fmt, text)
    if len(whole) + fmt.minor_units > MAX_DIGITS:
        raise AmountError(f"amount is too large: {text!r}")
    value = Decimal(f"{whole or '0'}.{fraction or '0'}")
    return sign * int(value.scaleb(fmt.minor_units))


def format_minor(amount_minor: int, minor_units: int) -> str:
    """Render minor units as a plain decimal string, for example ``-12.50``."""
    return format(Decimal(amount_minor).scaleb(-minor_units), "f")


def _remove_symbols(text: str, symbols: tuple[str, ...]) -> str:
    for symbol in sorted(symbols, key=len, reverse=True):
        pattern = rf"(?<![A-Za-z]){re.escape(symbol)}(?![A-Za-z])"
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return text.strip()


def _extract_sign(body: str, original: str) -> tuple[int, str]:
    signs: list[int] = []
    if match := _SUFFIX.search(body):
        signs.append(1 if match.group(1).upper() == "CR" else -1)
        body = body[: match.start()]
    if match := _PARENTHESES.match(body):
        signs.append(-1)
        body = match.group(1).strip()
    if match := _LEADING_SIGN.match(body):
        signs.append(-1 if match.group(1) == "-" else 1)
        body = body[match.end() :]
    if match := _TRAILING_SIGN.search(body):
        signs.append(-1 if match.group(1) == "-" else 1)
        body = body[: match.start()]
    if len(signs) > 1:
        raise AmountError(f"amount has more than one sign marker: {original!r}")
    return (signs[0] if signs else 1), body


def _split_number(body: str, fmt: AmountFormat, original: str) -> tuple[str, str]:
    whole, _, fraction = body.partition(fmt.decimal_separator)
    if not whole and not fraction:
        raise AmountError(f"amount is empty or not a number: {original!r}")
    if whole and not _valid_whole_part(whole, fmt.thousands_separator):
        raise AmountError(f"amount is not a valid number: {original!r}")
    if fraction and not re.fullmatch(r"[0-9]+", fraction):
        raise AmountError(f"amount is not a valid number: {original!r}")
    if len(fraction) > fmt.minor_units:
        raise AmountError(
            f"amount has more than {fmt.minor_units} decimal places: {original!r}"
        )
    if fmt.thousands_separator:
        whole = whole.replace(fmt.thousands_separator, "")
    return whole, fraction


def _valid_whole_part(whole: str, separator: str) -> bool:
    if re.fullmatch(r"[0-9]+", whole):
        return True
    if not separator:
        return False
    sep = re.escape(separator)
    # Groups of 2 or 3 digits ending in 3 cover 1,250,000 and 12,50,000.
    grouped = rf"[0-9]{{1,3}}(?:{sep}[0-9]{{2,3}})*{sep}[0-9]{{3}}"
    return re.fullmatch(grouped, whole) is not None
