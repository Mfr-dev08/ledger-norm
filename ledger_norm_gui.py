"""Desktop app: turn a bank CSV into a categorized double-entry ledger.

Run ``ledger_norm_gui --self-test`` to check a build without opening a window.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from gui_common import AppWindow, OutputBox, add_note, resource_path
from ledger_norm.errors import LedgerError
from ledger_norm.importer import format_row_errors
from ledger_norm.parser import load_profile, parse_statement
from ledger_norm.service import (
    ProcessReport,
    export_ledger,
    preview_lines,
    process_statement,
)

SAMPLE = "samples/sample_statement.csv"
PROFILE = "profiles/example_bank.json"
RULES = "profiles/example_rules.json"
DEFAULT_LEDGER = Path.home() / "LedgerNorm" / "ledger.db"

DISCLAIMER = (
    "Your files stay on this computer. This app organizes data and does not give tax, "
    "legal, or accounting advice. Check results against your bank statements."
)

FileTypes = list[tuple[str, str]]
CSV_FILES: FileTypes = [("CSV files", "*.csv"), ("All files", "*.*")]
JSON_FILES: FileTypes = [("JSON files", "*.json"), ("All files", "*.*")]


class NormalizerApp(AppWindow):
    """Pick files, import, review, and export."""

    def __init__(self) -> None:
        super().__init__("Ledger Normalizer")
        self.statement = tk.StringVar(self)
        self.profile = tk.StringVar(self, str(resource_path(PROFILE)))
        self.rules = tk.StringVar(self, str(resource_path(RULES)))
        self.ledger = tk.StringVar(self, str(DEFAULT_LEDGER))
        self._build_files()
        self._build_actions()
        self.output = OutputBox(self, height=18)
        self.output.grid(row=2, column=0, sticky="nsew", padx=12)
        self.rowconfigure(2, weight=1)
        add_note(self, DISCLAIMER).grid(row=3, column=0, sticky="w", padx=12, pady=10)
        self.output.show(
            "Choose a bank CSV, or select 'Try the sample' to see how it works."
        )

    def preview(self) -> None:
        """Show how the statement will be read, without saving."""
        profile = load_profile(self._path(self.profile, "bank profile"))
        statement = parse_statement(self._path(self.statement, "bank CSV"), profile)
        lines = preview_lines(statement, profile)
        if statement.errors:
            lines += ["", "Rows with problems:", format_row_errors(statement.errors)]
        self.output.show("\n".join(lines))

    def process(self) -> None:
        """Import the statement and apply the rules."""
        report = process_statement(
            self._path(self.ledger, "ledger file"),
            self._path(self.statement, "bank CSV"),
            self._path(self.profile, "bank profile"),
            self._path(self.rules, "rules file"),
        )
        self.output.show(describe_report(report))

    def export(self) -> None:
        """Ask for a destination and write the export."""
        ledger = self._path(self.ledger, "ledger file")
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="Export the whole ledger",
            initialfile="journal.csv",
            defaultextension=".csv",
            filetypes=[("CSV spreadsheet", "*.csv"), ("JSON", "*.json")],
        )
        if not chosen:
            return
        report = export_ledger(ledger, Path(chosen))
        lines = [f"Exported {report.entries} entries to {chosen}", *report.totals]
        if report.uncategorized:
            lines.append(
                f"{report.uncategorized} uncategorized, posted to Suspense:Uncategorized"
            )
        self.output.show("\n".join(lines))

    def try_sample(self) -> None:
        """Select the bundled example and a separate ledger for it."""
        self.statement.set(str(resource_path(SAMPLE)))
        self.profile.set(str(resource_path(PROFILE)))
        self.rules.set(str(resource_path(RULES)))
        self.ledger.set(str(DEFAULT_LEDGER.with_name("sample-ledger.db")))
        self.preview()

    def save_examples(self) -> None:
        """Copy the bundled profile and rules somewhere they can be edited."""
        folder = filedialog.askdirectory(parent=self, title="Folder for example files")
        if not folder:
            return
        copied = copy_examples(Path(folder))
        self.profile.set(str(copied[0]))
        self.rules.set(str(copied[1]))
        names = "\n".join(str(path) for path in copied)
        self.output.show(f"Edit these files to match your bank:\n{names}")

    def _build_files(self) -> None:
        frame = ttk.LabelFrame(self, text="Files", padding=10)
        frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        frame.columnconfigure(1, weight=1)
        self._file_row(frame, 0, "Bank CSV", self.statement, CSV_FILES)
        self._file_row(frame, 1, "Bank profile", self.profile, JSON_FILES)
        self._file_row(frame, 2, "Rules", self.rules, JSON_FILES)
        ttk.Label(frame, text="Ledger file").grid(row=3, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.ledger).grid(
            row=3, column=1, sticky="ew", padx=8, pady=3
        )
        ttk.Button(frame, text="Browse...", command=self._choose_ledger).grid(
            row=3, column=2
        )

    def _file_row(
        self,
        frame: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
        filetypes: FileTypes,
    ) -> None:
        def browse() -> None:
            chosen = filedialog.askopenfilename(
                parent=self, title=label, filetypes=filetypes
            )
            if chosen:
                variable.set(chosen)

        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w")
        ttk.Entry(frame, textvariable=variable).grid(
            row=row, column=1, sticky="ew", padx=8, pady=3
        )
        ttk.Button(frame, text="Browse...", command=browse).grid(row=row, column=2)

    def _build_actions(self) -> None:
        frame = ttk.Frame(self)
        frame.grid(row=1, column=0, sticky="w", padx=12, pady=6)
        actions: tuple[tuple[str, Callable[[], None]], ...] = (
            ("Try the sample", self.try_sample),
            ("Save editable examples...", self.save_examples),
            ("Preview", self.preview),
            ("Import and categorize", self.process),
            ("Export...", self.export),
        )
        for column, (label, action) in enumerate(actions):
            button = ttk.Button(frame, text=label, command=self._guard(action))
            button.grid(row=0, column=column, padx=(0, 8))

    def _guard(self, action: Callable[[], None]) -> Callable[[], None]:
        """Show expected failures as a message."""

        def run() -> None:
            try:
                action()
            except (LedgerError, OSError) as exc:
                self.output.show(f"Nothing was saved.\n\n{exc}")
                messagebox.showerror("Cannot continue", str(exc), parent=self)

        return run

    def _choose_ledger(self) -> None:
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="Choose an existing ledger or name a new one",
            defaultextension=".db",
            filetypes=[("Ledger files", "*.db")],
            confirmoverwrite=False,
        )
        if chosen:
            self.ledger.set(chosen)

    @staticmethod
    def _path(variable: tk.StringVar, label: str) -> Path:
        text = variable.get().strip()
        if not text:
            raise LedgerError(f"Choose a {label} first.")
        return Path(text)


def copy_examples(folder: Path) -> tuple[Path, Path]:
    """Copy the example profile and rules without replacing existing files."""
    targets = (folder / "my_bank.json", folder / "my_rules.json")
    for target in targets:
        if target.exists():
            raise LedgerError(f"{target} already exists; choose another folder")
    for source, target in zip((PROFILE, RULES), targets, strict=True):
        shutil.copyfile(resource_path(source), target)
    return targets


def describe_report(report: ProcessReport) -> str:
    """Summarize an import for a non-technical reader."""
    imported = report.imported
    lines = [
        f"{imported.imported} new transactions imported",
        f"{imported.duplicates} already in the ledger, skipped",
    ]
    if imported.repeated_in_file:
        lines.append(
            f"{imported.repeated_in_file} identical to another row in this file; "
            "kept as separate transactions"
        )
    if not report.review:
        return "\n".join(
            [*lines, "", "Every transaction in the ledger has a category."]
        )
    heading = (
        f"{len(report.review)} need a category. Add rules for them, then import again:"
    )
    return "\n".join([*lines, "", heading, *report.review])


def self_test() -> int:
    """Process the bundled sample twice in a temporary folder."""
    with tempfile.TemporaryDirectory() as folder:
        ledger, output = Path(folder, "ledger.db"), Path(folder, "journal.csv")
        files = [resource_path(name) for name in (SAMPLE, PROFILE, RULES)]
        first = process_statement(ledger, *files)
        second = process_statement(ledger, *files)
        exported = export_ledger(ledger, output)
        passed = (
            (first.imported.imported, second.imported.duplicates) == (15, 15)
            and exported.entries == 15
            and output.stat().st_size > 0
        )
    tk.Tcl().eval("info patchlevel")
    return 0 if passed else 1


def main() -> int:
    """Open the app, or run the self-test."""
    if "--self-test" in sys.argv[1:]:
        return self_test()
    NormalizerApp().mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
