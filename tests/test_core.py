"""Behavioural tests for parsing, deduplication, rules, and export."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ledger_norm import db
from ledger_norm.cli import main
from ledger_norm.errors import (
    AmountError,
    ConfigError,
    DatabaseError,
    LedgerError,
    StatementError,
)
from ledger_norm.export import (
    Posting,
    build_entries,
    check_balanced,
    debit_credit_totals,
    write_csv,
)
from ledger_norm.importer import ImportSummary, import_statement
from ledger_norm.money import AmountFormat, format_minor, parse_amount
from ledger_norm.parser import (
    NO_DESCRIPTION,
    BankProfile,
    build_profile,
    load_profile,
    parse_statement,
)
from ledger_norm.rules import RuleSet, apply_rules, build_rules, load_rules

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "samples" / "sample_statement.csv"
BANK_PROFILE = ROOT / "profiles" / "example_bank.json"
RULES = ROOT / "profiles" / "example_rules.json"

RUPEES = AmountFormat(currency_symbols=("Rs.", "PKR", "$"))


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "ledger.db"
    db.initialize(path)
    with db.open_ledger(path) as conn:
        yield conn


def signed_profile(**changes: Any) -> BankProfile:
    data: dict[str, Any] = {
        "name": "Signed test bank",
        "account": "Assets:Bank:Test",
        "currency": "USD",
        "date_format": "%Y-%m-%d",
        "columns": {"date": "Date", "description": "Text", "amount": "Amount"},
    }
    return build_profile(data | changes)


def split_profile(**changes: Any) -> BankProfile:
    columns = {"date": "Date", "description": "Text", "debit": "Out", "credit": "In"}
    return signed_profile(columns=columns, **changes)


def write_statement(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "statement.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def import_rows(
    conn: sqlite3.Connection, tmp_path: Path, *rows: str, **options: Any
) -> ImportSummary:
    profile = signed_profile()
    path = write_statement(tmp_path, "Date,Text,Amount", *rows)
    return import_statement(conn, parse_statement(path, profile), profile, **options)


def import_sample(conn: sqlite3.Connection) -> ImportSummary:
    profile = load_profile(BANK_PROFILE)
    return import_statement(conn, parse_statement(SAMPLE, profile), profile)


def rule(rule_id: str, priority: int, value: str, **changes: Any) -> dict[str, Any]:
    base = {
        "id": rule_id,
        "priority": priority,
        "match": {"type": "contains", "value": value},
        "set": {"category": rule_id, "account": f"Expenses:{rule_id}"},
    }
    return base | changes


def rule_set(*rules: dict[str, Any]) -> RuleSet:
    return build_rules({"rules": list(rules)})


# --- Money ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.10", 10),
        ("1,234.56", 123456),
        ("12,34,567.89", 123456789),
        ("Rs. 1,250.00", 125000),
        ("PKR500", 50000),
        ("-$5", -500),
        ("$ -5.5", -550),
        ("(42.00)", -4200),
        ("42.00-", -4200),
        ("\u221242.00", -4200),
        ("42.00 DR", -4200),
        ("42.00CR", 4200),
        (".05", 5),
        ("9,007,199,254,740,993.01", 900719925474099301),
    ],
)
def test_amounts_are_parsed_exactly(text: str, expected: int) -> None:
    assert parse_amount(text, RUPEES) == expected


@pytest.mark.parametrize(
    "text",
    ["", "abc", "1,25", "1.234", "1 2", "1.2.3", "-5 DR", "(-5)", "NaN", "1e5",
     "12345678901234567890", "\u20ac5"],
)  # fmt: skip
def test_ambiguous_amounts_are_rejected(text: str) -> None:
    with pytest.raises(AmountError):
        parse_amount(text, RUPEES)


def test_european_and_zero_decimal_formats() -> None:
    euro = AmountFormat(decimal_separator=",", thousands_separator=".")
    assert parse_amount("1.234,56", euro) == 123456
    spaced = AmountFormat(decimal_separator=",", thousands_separator=" ")
    assert parse_amount("1\u00a0234,56", spaced) == 123456
    assert parse_amount("1,500", AmountFormat(minor_units=0)) == 1500


def test_minor_units_format_round_trip() -> None:
    assert [format_minor(n, 2) for n in (0, 5, -5, 123456)] == [
        "0.00", "0.05", "-0.05", "1234.56",
    ]  # fmt: skip
    assert format_minor(1500, 0) == "1500"
    assert format_minor(1234, 3) == "1.234"


def test_ten_dimes_make_exactly_one_dollar() -> None:
    assert sum(parse_amount("0.10", RUPEES) for _ in range(10)) == 100


def test_database_rejects_non_integer_amounts(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    import_rows(ledger, tmp_path, "2026-01-01,Tea,-1.00")
    with pytest.raises(sqlite3.IntegrityError):
        ledger.execute("UPDATE transactions SET amount_minor = 10.5")


# --- Parsing ----------------------------------------------------------------


def test_sample_statement_parses_and_matches_bank_balance() -> None:
    parsed = parse_statement(SAMPLE, load_profile(BANK_PROFILE))
    assert (len(parsed.transactions), parsed.errors) == (15, ())
    balances = [
        parse_amount(item.raw["Balance"], RUPEES) for item in parsed.transactions
    ]
    running = balances[0]
    for item, balance in zip(parsed.transactions[1:], balances[1:], strict=True):
        running += item.amount_minor
        assert running == balance


def test_sample_messy_text_is_cleaned_and_raw_is_kept() -> None:
    items = parse_statement(SAMPLE, load_profile(BANK_PROFILE)).transactions
    assert items[1].description == "POS PURCHASE 4471"
    assert items[1].raw["Description"] == "  POS   PURCHASE 4471  "
    assert (
        items[5].description == "ONLINE PURCHASE ORDER 1182 ITEM: DESK LAMP REF 77120"
    )
    assert (items[5].line_number, items[6].line_number) == (10, 13)
    assert items[7].amount_minor == 499900


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_bom_is_optional(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "bom.csv"
    path.write_text("Date,Text,Amount\n2026-01-01,Café,-3\n", encoding=encoding)
    assert parse_statement(path, signed_profile()).transactions[0].description == "Café"


def test_other_encodings_need_configuration(tmp_path: Path) -> None:
    path = tmp_path / "latin.csv"
    path.write_text("Date;Text;Amount\n2026-01-01;Café;-3,50\n", encoding="cp1252")
    with pytest.raises(StatementError, match="encoding"):
        parse_statement(path, signed_profile())
    profile = signed_profile(
        encoding="cp1252", delimiter=";", decimal_separator=",", thousands_separator="."
    )
    item = parse_statement(path, profile).transactions[0]
    assert (item.description, item.amount_minor) == ("Café", -350)


def test_preamble_footer_header_case_and_joined_description(tmp_path: Path) -> None:
    path = write_statement(
        tmp_path, "My bank", " DATE ,text,Ref,AMOUNT", "2026-01-01,Tea,77,-1",
        "2026-01-02,,,2", "Closing,,,1",
    )  # fmt: skip
    columns = {"date": "Date", "description": ["Text", "Ref"], "amount": "Amount"}
    profile = signed_profile(skip_rows=1, skip_footer_rows=1, columns=columns)
    parsed = parse_statement(path, profile)
    assert [t.description for t in parsed.transactions] == ["Tea 77", NO_DESCRIPTION]
    assert parsed.errors == ()


def test_debit_credit_columns(tmp_path: Path) -> None:
    path = write_statement(
        tmp_path, "Date,Text,Out,In", "2026-01-01,a,5.00,", "2026-01-01,b,0.00,7.00",
        "2026-01-01,c,,", "2026-01-01,d,1,2", "2026-01-01,e,-5,",
    )  # fmt: skip
    parsed = parse_statement(path, split_profile())
    assert [t.amount_minor for t in parsed.transactions] == [-500, 700]
    assert [e.line_number for e in parsed.errors] == [4, 5, 6]
    absolute = parse_statement(path, split_profile(absolute_debit_credit=True))
    assert [t.amount_minor for t in absolute.transactions] == [-500, 700, -500]


def test_invert_sign_for_credit_cards(tmp_path: Path) -> None:
    path = write_statement(tmp_path, "Date,Text,Amount", "2026-01-01,Tea,4.00")
    parsed = parse_statement(path, signed_profile(invert_sign=True))
    assert parsed.transactions[0].amount_minor == -400


def test_shifted_and_misdated_rows_are_errors(tmp_path: Path) -> None:
    path = write_statement(
        tmp_path, "Date,Text,Amount", "2026-01-01,Tea, milk,-1", "01/02/2026,Tea,-1"
    )
    parsed = parse_statement(path, signed_profile())
    assert parsed.transactions == ()
    assert "more cells" in parsed.errors[0].message
    assert "does not match format" in parsed.errors[1].message


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("Date,Text\n2026-01-01,Tea\n", "is missing"),
        ("Date,Text,Amount,Amount\n", "more than once"),
        ('Date,Text,Amount\n2026-01-01,"Tea,-1\n', "malformed CSV"),
        ("", "no header"),
    ],
)
def test_broken_files_are_rejected(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "broken.csv"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(StatementError, match=message):
        parse_statement(path, signed_profile())


@pytest.mark.parametrize(
    "changes",
    [
        {"skip_row": 1},
        {"encoding": "no-such-codec"},
        {"minor_units": True},
        {"delimiter": "||"},
        {"thousands_separator": "."},
        {"columns": {"date": "D", "description": "T"}},
        {"columns": {"date": "D", "description": "T", "debit": "Out"}},
        {"columns": {"date": "D", "description": [], "amount": "A"}},
    ],
)
def test_invalid_profiles_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        signed_profile(**changes)


# --- Deduplication ----------------------------------------------------------


def test_reimport_adds_nothing_but_keeps_genuine_repeats(
    ledger: sqlite3.Connection,
) -> None:
    first, second = import_sample(ledger), import_sample(ledger)
    assert (first.imported, first.duplicates, first.repeated_in_file) == (15, 0, 1)
    assert (second.imported, second.duplicates) == (0, 15)
    assert len(db.fetch_transactions(ledger, db.Filters())) == 15


def test_overlapping_statement_adds_only_new_rows(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    coffee = "2026-01-02,Coffee,-3.00"
    import_rows(ledger, tmp_path, "2026-01-01,Rent,-900.00", coffee)
    summary = import_rows(
        ledger, tmp_path, "2026-01-02,  COFFEE ,-3", coffee, "2026-01-03,Pay,1000"
    )
    assert (summary.imported, summary.duplicates) == (2, 1)
    statuses = ledger.execute(
        "SELECT status, count(*) FROM raw_imports GROUP BY status ORDER BY status"
    )
    assert [tuple(row) for row in statuses] == [("duplicate", 1), ("imported", 4)]


def test_same_row_in_two_accounts_is_not_a_duplicate(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    row = "2026-01-01,Fee,-1.00"
    import_rows(ledger, tmp_path, row)
    other = import_rows(ledger, tmp_path, row, bank_account="Assets:Bank:Other")
    assert other.imported == 1


def test_invalid_rows_reject_the_file_unless_skipped(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    rows = ("2026-01-01,Tea,-1.00", "2026-01-01,Bad,oops")
    with pytest.raises(StatementError, match="line 3"):
        import_rows(ledger, tmp_path, *rows)
    assert ledger.execute("SELECT count(*) FROM import_batches").fetchone()[0] == 0
    summary = import_rows(ledger, tmp_path, *rows, skip_invalid=True)
    assert (summary.imported, summary.invalid) == (1, 1)
    row = ledger.execute("SELECT * FROM raw_imports WHERE status = 'error'").fetchone()
    assert json.loads(row["raw_json"])["Amount"] == "oops"


def test_one_currency_cannot_mix_scales(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    import_rows(ledger, tmp_path, "2026-01-01,Tea,-1")
    profile = signed_profile(minor_units=0)
    statement = parse_statement(tmp_path / "statement.csv", profile)
    with pytest.raises(StatementError, match="minor unit"):
        import_statement(ledger, statement, profile)


# --- Rules ------------------------------------------------------------------


def test_lowest_priority_number_wins_and_ties_keep_file_order() -> None:
    rules = rule_set(
        rule("general", 50, "shop"), rule("special", 10, "book shop"),
        rule("tie", 50, "shop"),
    )  # fmt: skip
    special = rules.first_match("BOOK   SHOP 12", "", -100)
    general = rules.first_match("Corner shop", "", -100)
    assert special is not None and special.rule_id == "special"
    assert general is not None and general.rule_id == "general"
    assert rules.first_match("Bakery", "", -100) is None


def test_regex_direction_and_merchant_matching() -> None:
    rules = rule_set(
        rule(
            "pay", 1, "x", match={"type": "regex", "value": r"^pay\b"}, direction="in"
        ),
        rule(
            "cafe",
            2,
            "x",
            match={"type": "contains", "field": "merchant", "value": "Cafe"},
        ),
    )
    assert rules.first_match("PAY January", "", 100) is not None
    assert rules.first_match("PAY January", "", -100) is None
    assert rules.first_match("payment", "", 100) is None
    assert rules.first_match("Card", "corner CAFE", -100) is not None


def test_sample_rules_leave_an_explicit_review_queue(
    ledger: sqlite3.Connection,
) -> None:
    import_sample(ledger)
    summary = apply_rules(ledger, load_rules(RULES))
    assert (summary.examined, summary.changed, summary.unmatched) == (15, 13, 2)
    assert [row["description"] for row in db.fetch_uncategorized(ledger)] == [
        "CHQ 000413 CLEARING", "INWARD REMITTANCE REF 5589",
    ]  # fmt: skip


def test_rule_changes_are_audited(ledger: sqlite3.Connection, tmp_path: Path) -> None:
    import_rows(ledger, tmp_path, "2026-01-01,Tea,-1")
    first, second = rule_set(rule("a", 1, "tea")), rule_set(rule("b", 1, "tea"))
    assert apply_rules(ledger, first, dry_run=True).changed == 1
    assert db.count_uncategorized(ledger) == 1
    assert apply_rules(ledger, first).changed == 1
    assert apply_rules(ledger, second).examined == 0
    assert apply_rules(ledger, second, include_categorized=True).changed == 1
    assert apply_rules(ledger, second, include_categorized=True).changed == 0
    log = ledger.execute("SELECT * FROM rule_audit_log ORDER BY id").fetchall()
    assert [(row["old_rule_id"], row["new_rule_id"]) for row in log] == [
        (None, "a"), ("a", "b"),
    ]  # fmt: skip
    assert log[1]["rules_sha256"] == second.sha256


@pytest.mark.parametrize(
    "rules",
    [
        [rule("a", 1, "x"), rule("a", 2, "y")],
        [rule("a", 1, "x", match={"type": "regex", "value": "("})],
        [rule("a", 1, "x", match={"type": "glob", "value": "x"})],
        [rule("a", 1, "x", direction="sideways")],
        [rule("a", 1, "x", prioritty=2)],
    ],
)
def test_invalid_rules_are_rejected(rules: list[dict[str, Any]]) -> None:
    with pytest.raises(ConfigError):
        rule_set(*rules)


# --- Export and database ----------------------------------------------------


def test_export_balances_debits_and_credits(ledger: sqlite3.Connection) -> None:
    import_sample(ledger)
    apply_rules(ledger, load_rules(RULES))
    entries = build_entries(db.fetch_transactions(ledger, db.Filters()))
    assert debit_credit_totals(entries) == {"PKR": (34714450, 34714450)}
    refund = entries[7]
    assert refund.postings == (
        Posting("Assets:Bank:Example-Current", 499900),
        Posting("Expenses:Shopping", -499900),
    )


def test_unbalanced_entry_is_detected(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    import_rows(ledger, tmp_path, "2026-01-01,Tea,-1")
    entry = build_entries(db.fetch_transactions(ledger, db.Filters()))[0]
    broken = replace(entry, postings=(entry.postings[0], Posting("Assets:Other", -99)))
    with pytest.raises(LedgerError, match="out of balance by 1"):
        check_balanced([broken])


def test_spreadsheet_formulas_are_escaped(
    ledger: sqlite3.Connection, tmp_path: Path
) -> None:
    import_rows(ledger, tmp_path, "2026-01-01,=1+1,-1")
    entries = build_entries(db.fetch_transactions(ledger, db.Filters()))
    safe, exact = io.StringIO(), io.StringIO()
    write_csv(entries, safe)
    write_csv(entries, exact, escape_formulas=False)
    assert "'=1+1" in safe.getvalue()
    assert "'" not in exact.getvalue()


def test_foreign_databases_are_never_modified(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE notes (body TEXT)")
    conn.close()
    with pytest.raises(DatabaseError, match="different database"):
        db.initialize(path)
    text = tmp_path / "text.db"
    text.write_text("this is not a database, just some ordinary text")
    with pytest.raises(DatabaseError):
        db.initialize(text)


# --- Command line -----------------------------------------------------------


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ledger_path = str(tmp_path / "cli.db")
    output = tmp_path / "journal.csv"
    statement = ["import", str(SAMPLE), "--profile", str(BANK_PROFILE)]

    assert main([*statement, "--db", ledger_path]) == 1
    assert "run 'init' first" in capsys.readouterr().err
    assert main(["init", "--db", ledger_path]) == 0
    assert main(["init", "--db", ledger_path]) == 0
    assert main([*statement, "--dry-run", "--db", ledger_path]) == 0
    assert "nothing saved" in capsys.readouterr().out
    assert main([*statement, "--db", ledger_path]) == 0
    assert main(["rules-apply", "--rules", str(RULES), "--db", ledger_path]) == 0
    assert main(["review", "--limit", "1", "--db", ledger_path]) == 0
    assert "1 of 2 uncategorized" in capsys.readouterr().out

    assert main(["export", "--output", str(output), "--db", ledger_path]) == 0
    with output.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    debits = sum(parse_amount(r["debit"], RUPEES) for r in rows if r["debit"])
    credits = sum(parse_amount(r["credit"], RUPEES) for r in rows if r["credit"])
    assert len(rows) == 30
    assert debits == credits == 34714450


def test_cli_json_export_with_date_filter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = str(tmp_path / "cli.db")
    main(["init", "--db", ledger_path])
    main(["import", str(SAMPLE), "--profile", str(BANK_PROFILE), "--db", ledger_path])
    capsys.readouterr()
    code = main(
        ["export", "--format", "json", "--from", "2026-11-03", "--to", "2026-11-03",
         "--db", ledger_path]
    )  # fmt: skip
    document = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [e["date"] for e in document["entries"]] == ["2026-11-03"] * 2
    assert document["entries"][0]["postings"][0]["amount"] == "650.00"
