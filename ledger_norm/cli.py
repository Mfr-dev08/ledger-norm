"""Command-line interface."""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from ledger_norm import __version__, db
from ledger_norm.errors import LedgerError
from ledger_norm.export import (
    JournalEntry,
    build_entries,
    describe_totals,
    render,
    write_file,
)
from ledger_norm.importer import format_row_errors, import_statement
from ledger_norm.parser import (
    BankProfile,
    ParsedStatement,
    load_profile,
    parse_statement,
)
from ledger_norm.rules import apply_rules, load_rules
from ledger_norm.service import preview_lines, review_line


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    _use_utf8_output()
    args = build_parser().parse_args(argv)
    try:
        exit_code: int = args.handler(args)
    except LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        prog="ledger-norm",
        description="Normalize bank CSV files into a local double-entry ledger.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db", type=Path, default=Path("ledger.db"), help="ledger file (%(default)s)"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", parents=[common], help="create the ledger")
    init.set_defaults(handler=cmd_init)
    _add_import(commands, common)
    _add_rules_apply(commands, common)

    review = commands.add_parser(
        "review", parents=[common], help="list uncategorized transactions"
    )
    review.add_argument("--limit", type=_positive_int, help="show at most N rows")
    review.set_defaults(handler=cmd_review)
    _add_export(commands, common)
    return parser


def cmd_init(args: argparse.Namespace) -> int:
    """Create the database if needed."""
    created = db.initialize(args.db)
    print(f"{'Created' if created else 'Already initialized:'} {args.db}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    """Import one statement, or preview it with ``--dry-run``."""
    profile = load_profile(args.profile)
    statement = parse_statement(args.statement, profile)
    if args.dry_run:
        return _preview(statement, profile)
    with db.open_ledger(args.db) as conn:
        summary = import_statement(
            conn,
            statement,
            profile,
            bank_account=args.account,
            skip_invalid=args.skip_invalid,
        )
    print(
        f"Batch {summary.batch_id}: {summary.imported} imported, "
        f"{summary.duplicates} already present, {summary.invalid} invalid"
    )
    if summary.repeated_in_file:
        print(
            f"Note: kept {summary.repeated_in_file} row(s) identical to another row "
            "in this file, treating them as separate transactions"
        )
    if statement.errors:
        print(format_row_errors(statement.errors), file=sys.stderr)
    return 0


def cmd_rules_apply(args: argparse.Namespace) -> int:
    """Categorize transactions."""
    rule_set = load_rules(args.rules)
    with db.open_ledger(args.db) as conn:
        summary = apply_rules(
            conn, rule_set, include_categorized=args.all, dry_run=args.dry_run
        )
    verb = "would change" if args.dry_run else "changed"
    print(
        f"Examined {summary.examined}, {verb} {summary.changed}, "
        f"unmatched {summary.unmatched}"
    )
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """Print the uncategorized queue."""
    with db.open_ledger(args.db) as conn:
        rows = db.fetch_uncategorized(conn, args.limit)
        total = db.count_uncategorized(conn)
    if not total:
        print("Nothing to review: every transaction is categorized")
        return 0
    for row in rows:
        print(review_line(row))
    print(f"{len(rows)} of {total} uncategorized transaction(s) shown")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Write balanced journal entries to a file or standard output."""
    filters = db.Filters(args.account, args.date_from, args.date_to)
    with db.open_ledger(args.db) as conn:
        rows = db.fetch_transactions(conn, filters)
    entries = build_entries(rows)
    content = render(entries, args.format, escape_formulas=not args.no_formula_escape)
    if args.output is None:
        sys.stdout.write(content)
    else:
        write_file(args.output, content)
    _report_export(entries, sum(row["category"] is None for row in rows))
    return 0


# --- Argument definitions ---------------------------------------------------


def _add_import(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    common: argparse.ArgumentParser,
) -> None:
    command = commands.add_parser(
        "import", parents=[common], help="import a bank CSV statement"
    )
    command.add_argument("statement", type=Path, help="CSV file from the bank")
    command.add_argument(
        "--profile", type=Path, required=True, help="bank profile JSON"
    )
    command.add_argument("--account", help="override the profile's ledger account")
    command.add_argument(
        "--skip-invalid",
        action="store_true",
        help="import valid rows and log invalid ones",
    )
    command.add_argument(
        "--dry-run", action="store_true", help="show parsed rows without saving"
    )
    command.set_defaults(handler=cmd_import)


def _add_rules_apply(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    common: argparse.ArgumentParser,
) -> None:
    command = commands.add_parser(
        "rules-apply", parents=[common], help="categorize transactions"
    )
    command.add_argument("--rules", type=Path, required=True, help="rules JSON")
    command.add_argument(
        "--all", action="store_true", help="re-evaluate categorized rows too"
    )
    command.add_argument(
        "--dry-run", action="store_true", help="count changes without saving"
    )
    command.set_defaults(handler=cmd_rules_apply)


def _add_export(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    common: argparse.ArgumentParser,
) -> None:
    command = commands.add_parser(
        "export", parents=[common], help="export double-entry CSV or JSON"
    )
    command.add_argument("--format", choices=("csv", "json"), default="csv")
    command.add_argument("--output", type=Path, help="file to write (default: stdout)")
    command.add_argument("--account", help="only this bank ledger account")
    command.add_argument(
        "--from", dest="date_from", type=_iso_date, help="first date, YYYY-MM-DD"
    )
    command.add_argument(
        "--to", dest="date_to", type=_iso_date, help="last date, YYYY-MM-DD"
    )
    command.add_argument(
        "--no-formula-escape",
        action="store_true",
        help="do not prefix CSV descriptions that spreadsheets run as formulas",
    )
    command.set_defaults(handler=cmd_export)


def _positive_int(text: str) -> int:
    if not text.isdecimal() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive integer")
    return int(text)


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{text!r} is not a YYYY-MM-DD date") from exc


# --- Output -----------------------------------------------------------------


def _preview(statement: ParsedStatement, profile: BankProfile) -> int:
    print("\n".join(preview_lines(statement, profile)))
    if statement.errors:
        print(format_row_errors(statement.errors), file=sys.stderr)
        return 1
    return 0


def _report_export(entries: list[JournalEntry], uncategorized: int) -> None:
    """Report on stderr so that piped exports stay clean."""
    print(f"Exported {len(entries)} entries", file=sys.stderr)
    for line in describe_totals(entries):
        print(f"  {line}", file=sys.stderr)
    if uncategorized:
        print(
            f"Warning: {uncategorized} uncategorized, posted to a suspense account",
            file=sys.stderr,
        )


def _use_utf8_output() -> None:
    """Avoid encoding crashes on Windows consoles and pipes."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
