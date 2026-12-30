"""Config-driven bank statement parsing.

A bank profile is a JSON file describing one bank's CSV layout, so supporting a
new bank needs configuration rather than code.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ledger_norm.config import (
    load_json_object,
    optional_bool,
    optional_int,
    reject_unknown_keys,
    require_object,
    require_text,
    text_list,
)
from ledger_norm.errors import AmountError, ConfigError, StatementError
from ledger_norm.money import AmountFormat, parse_amount

NO_DESCRIPTION = "(no description)"

_PROFILE_KEYS = {
    "name", "account", "currency", "minor_units", "encoding", "delimiter",
    "skip_rows", "skip_footer_rows", "date_format", "decimal_separator",
    "thousands_separator", "currency_symbols", "invert_sign",
    "absolute_debit_credit", "columns",
}  # fmt: skip
_COLUMN_KEYS = {"date", "description", "merchant", "amount", "debit", "credit"}


@dataclass(frozen=True)
class BankProfile:
    """Validated description of one bank's CSV export."""

    name: str
    account: str
    currency: str
    date_format: str
    date_column: str
    description_columns: tuple[str, ...]
    merchant_column: str | None
    amount_column: str | None
    debit_column: str | None
    credit_column: str | None
    amount_format: AmountFormat
    encoding: str = "utf-8-sig"
    delimiter: str = ","
    skip_rows: int = 0
    skip_footer_rows: int = 0
    invert_sign: bool = False
    absolute_debit_credit: bool = False

    @property
    def mapped_columns(self) -> tuple[str, ...]:
        """Every column that must exist in the statement header."""
        optional = (
            self.merchant_column,
            self.amount_column,
            self.debit_column,
            self.credit_column,
        )
        present = tuple(column for column in optional if column is not None)
        return (self.date_column, *self.description_columns, *present)


@dataclass(frozen=True)
class ParsedTransaction:
    """One valid row. Positive amounts are money into the bank account."""

    line_number: int
    raw: dict[str, str]
    booked_on: date
    description: str
    merchant: str
    amount_minor: int


@dataclass(frozen=True)
class RowError:
    """One row that could not be interpreted."""

    line_number: int
    raw: dict[str, str]
    message: str


@dataclass(frozen=True)
class ParsedStatement:
    """Everything read from one statement file."""

    source_name: str
    sha256: str
    transactions: tuple[ParsedTransaction, ...]
    errors: tuple[RowError, ...]


def load_profile(path: Path) -> BankProfile:
    """Load and validate a bank profile file."""
    return build_profile(load_json_object(path, "profile"), f"profile {path.name}")


def build_profile(data: Mapping[str, Any], where: str = "profile") -> BankProfile:
    """Validate raw profile data."""
    reject_unknown_keys(data, _PROFILE_KEYS, where)
    columns = require_object(data, "columns", where)
    reject_unknown_keys(columns, _COLUMN_KEYS, f"{where} columns")
    amount, debit, credit = _money_columns(columns, where)
    return BankProfile(
        name=require_text(data, "name", where),
        account=require_text(data, "account", where),
        currency=require_text(data, "currency", where).upper(),
        date_format=require_text(data, "date_format", where),
        date_column=require_text(columns, "date", where),
        description_columns=_description_columns(columns, where),
        merchant_column=_optional_column(columns, "merchant", where),
        amount_column=amount,
        debit_column=debit,
        credit_column=credit,
        amount_format=_amount_format(data, where),
        encoding=_encoding(data, where),
        delimiter=_delimiter(data, where),
        skip_rows=optional_int(data, "skip_rows", 0, 1000, where),
        skip_footer_rows=optional_int(data, "skip_footer_rows", 0, 1000, where),
        invert_sign=optional_bool(data, "invert_sign", False, where),
        absolute_debit_credit=optional_bool(
            data, "absolute_debit_credit", False, where
        ),
    )


def parse_statement(path: Path, profile: BankProfile) -> ParsedStatement:
    """Read a statement, separating valid transactions from invalid rows."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise StatementError(f"cannot read statement {path}: {exc.strerror}") from exc
    transactions: list[ParsedTransaction] = []
    errors: list[RowError] = []
    for line_number, raw, problem in _read_records(content, profile, path.name):
        try:
            if problem:
                raise StatementError(problem)
            transactions.append(_parse_row(line_number, raw, profile))
        except (AmountError, StatementError) as exc:
            errors.append(RowError(line_number, raw, str(exc)))
    return ParsedStatement(
        source_name=path.name,
        sha256=hashlib.sha256(content).hexdigest(),
        transactions=tuple(transactions),
        errors=tuple(errors),
    )


# --- Profile validation -----------------------------------------------------


def _money_columns(
    columns: Mapping[str, Any], where: str
) -> tuple[str | None, str | None, str | None]:
    amount = _optional_column(columns, "amount", where)
    debit = _optional_column(columns, "debit", where)
    credit = _optional_column(columns, "credit", where)
    signed = amount is not None and debit is None and credit is None
    split = amount is None and debit is not None and credit is not None
    if not signed and not split:
        raise ConfigError(f"{where}: map either 'amount', or both 'debit' and 'credit'")
    return amount, debit, credit


def _optional_column(columns: Mapping[str, Any], key: str, where: str) -> str | None:
    return require_text(columns, key, where) if key in columns else None


def _description_columns(columns: Mapping[str, Any], where: str) -> tuple[str, ...]:
    value = columns.get("description")
    names = text_list(
        [value] if isinstance(value, str) else value, "description", where
    )
    if not names:
        raise ConfigError(f"{where}: 'description' needs at least one column")
    return names


def _amount_format(data: Mapping[str, Any], where: str) -> AmountFormat:
    decimal_separator = _single_character(data, "decimal_separator", ".", where)
    thousands = data.get("thousands_separator", ",")
    if not isinstance(thousands, str) or len(thousands) > 1:
        raise ConfigError(
            f"{where}: 'thousands_separator' must be one character or empty"
        )
    if thousands == decimal_separator:
        raise ConfigError(f"{where}: decimal and thousands separators must differ")
    return AmountFormat(
        minor_units=optional_int(data, "minor_units", 2, 4, where),
        decimal_separator=decimal_separator,
        thousands_separator=thousands,
        currency_symbols=text_list(
            data.get("currency_symbols", []), "currency_symbols", where
        ),
    )


def _single_character(
    data: Mapping[str, Any], key: str, default: str, where: str
) -> str:
    value = data.get(key, default)
    if not isinstance(value, str) or len(value) != 1:
        raise ConfigError(f"{where}: '{key}' must be exactly one character")
    return value


def _delimiter(data: Mapping[str, Any], where: str) -> str:
    value = _single_character(data, "delimiter", ",", where)
    if value in ' "\r\n':
        raise ConfigError(f"{where}: {value!r} cannot be used as a delimiter")
    return value


def _encoding(data: Mapping[str, Any], where: str) -> str:
    value = data.get("encoding", "utf-8")
    try:
        name = codecs.lookup(value).name
    except (LookupError, TypeError) as exc:
        raise ConfigError(f"{where}: unknown encoding {value!r}") from exc
    # utf-8-sig reads files both with and without a byte-order mark.
    return "utf-8-sig" if name == "utf-8" else name


# --- CSV reading ------------------------------------------------------------


def _read_records(
    content: bytes, profile: BankProfile, source: str
) -> Iterator[tuple[int, dict[str, str], str | None]]:
    """Yield ``(line_number, raw_row, structural_problem)`` for each data row."""
    try:
        stream = io.StringIO(content.decode(profile.encoding), newline="")
    except (UnicodeError, LookupError) as exc:
        raise StatementError(
            f"{source} is not valid {profile.encoding}; set 'encoding' in the profile"
        ) from exc
    for _ in range(profile.skip_rows):
        stream.readline()
    records = _numbered_records(stream, profile, source)
    if not records:
        raise StatementError(f"{source} has no header row after skipped rows")
    header = _resolve_header(records[0][1], profile, source)
    end = max(1, len(records) - profile.skip_footer_rows)
    for line_number, cells in records[1:end]:
        yield line_number, _to_mapping(header, cells), _shape_problem(header, cells)


def _numbered_records(
    stream: io.StringIO, profile: BankProfile, source: str
) -> list[tuple[int, list[str]]]:
    """Return non-blank CSV records with the file line each one starts on."""
    reader = csv.reader(stream, delimiter=profile.delimiter, strict=True)
    records: list[tuple[int, list[str]]] = []
    start = profile.skip_rows + 1
    try:
        for cells in reader:
            if any(cell.strip() for cell in cells):
                records.append((start, cells))
            start = profile.skip_rows + reader.line_num + 1
    except csv.Error as exc:
        raise StatementError(
            f"{source} has malformed CSV near line {start}: {exc}"
        ) from exc
    return records


def _resolve_header(cells: list[str], profile: BankProfile, source: str) -> list[str]:
    """Match header cells to profile names, ignoring case and extra spaces."""
    wanted = {_header_key(name): name for name in profile.mapped_columns}
    keys = [_header_key(cell) for cell in cells]
    for key, name in wanted.items():
        if keys.count(key) != 1:
            problem = "is missing" if key not in keys else "appears more than once"
            raise StatementError(
                f"{source}: column {name!r} {problem}; header row is {cells}"
            )
    return [
        wanted.get(key, clean_text(cell)) for key, cell in zip(keys, cells, strict=True)
    ]


def _header_key(text: str) -> str:
    return clean_text(text).casefold()


def _to_mapping(header: list[str], cells: list[str]) -> dict[str, str]:
    padded = cells + [""] * (len(header) - len(cells))
    raw: dict[str, str] = {}
    for index, cell in enumerate(padded):
        name = header[index] if index < len(header) else ""
        key = name if name and name not in raw else f"{name or 'column'}#{index + 1}"
        raw[key] = cell
    return raw


def _shape_problem(header: list[str], cells: list[str]) -> str | None:
    if any(cell.strip() for cell in cells[len(header) :]):
        return "row has more cells than the header (unquoted delimiter in the text?)"
    return None


# --- Row interpretation -----------------------------------------------------


def clean_text(text: str) -> str:
    """Collapse newlines, tabs, and repeated spaces into single spaces."""
    return " ".join(text.split())


def _parse_row(
    line_number: int, raw: dict[str, str], profile: BankProfile
) -> ParsedTransaction:
    parts = (clean_text(raw[column]) for column in profile.description_columns)
    merchant = raw[profile.merchant_column] if profile.merchant_column else ""
    return ParsedTransaction(
        line_number=line_number,
        raw=raw,
        booked_on=_parse_date(raw[profile.date_column], profile.date_format),
        description=" ".join(part for part in parts if part) or NO_DESCRIPTION,
        merchant=clean_text(merchant),
        amount_minor=_row_amount(raw, profile),
    )


def _parse_date(text: str, date_format: str) -> date:
    try:
        return datetime.strptime(clean_text(text), date_format).date()
    except ValueError as exc:
        raise StatementError(
            f"date {text!r} does not match format {date_format!r}"
        ) from exc


def _row_amount(raw: dict[str, str], profile: BankProfile) -> int:
    if profile.amount_column is not None:
        amount = parse_amount(raw[profile.amount_column], profile.amount_format)
    else:
        amount = _split_amount(raw, profile)
    return -amount if profile.invert_sign else amount


def _split_amount(raw: dict[str, str], profile: BankProfile) -> int:
    debit = _side_amount(raw, profile.debit_column, profile)
    credit = _side_amount(raw, profile.credit_column, profile)
    if debit is None and credit is None:
        raise StatementError("both debit and credit are empty")
    if debit and credit:
        raise StatementError("both debit and credit have a value")
    return (credit or 0) - (debit or 0)


def _side_amount(
    raw: dict[str, str], column: str | None, profile: BankProfile
) -> int | None:
    text = raw[column].strip() if column else ""
    if text in {"", "-", "--"}:
        return None
    amount = parse_amount(text, profile.amount_format)
    if profile.absolute_debit_credit:
        return abs(amount)
    if amount < 0:
        raise StatementError(
            f"negative value {text!r} in column {column!r}; if this bank always "
            "writes it that way, set 'absolute_debit_credit' to true"
        )
    return amount
