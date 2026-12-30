"""The desktop app, its workflow, and bundled files."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from ledger_norm.errors import LedgerError
from ledger_norm.service import export_ledger, process_statement

ROOT = Path(__file__).resolve().parent.parent

tk = pytest.importorskip("tkinter", reason="tkinter is not installed")

import gui_common  # noqa: E402
import ledger_norm_gui  # noqa: E402


@pytest.fixture
def display() -> None:
    try:
        tk.Tk().destroy()
    except tk.TclError:
        pytest.skip("no display available")


def test_resource_path_in_source_and_in_a_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (
        ledger_norm_gui.SAMPLE,
        ledger_norm_gui.PROFILE,
        ledger_norm_gui.RULES,
    ):
        assert gui_common.resource_path(name).is_file()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert gui_common.resource_path("profiles/x.json") == tmp_path / "profiles/x.json"


def test_app_passes_its_self_test() -> None:
    assert ledger_norm_gui.self_test() == 0


def test_nothing_is_created_when_an_input_is_wrong(tmp_path: Path) -> None:
    ledger = tmp_path / "new" / "ledger.db"
    rules = tmp_path / "rules.json"
    rules.write_text("{", encoding="utf-8")
    sample = ROOT / ledger_norm_gui.SAMPLE
    with pytest.raises(LedgerError, match="not valid JSON"):
        process_statement(ledger, sample, ROOT / ledger_norm_gui.PROFILE, rules)
    assert not ledger.parent.exists()


def test_export_format_follows_the_file_name(tmp_path: Path) -> None:
    names = (ledger_norm_gui.SAMPLE, ledger_norm_gui.PROFILE, ledger_norm_gui.RULES)
    ledger = tmp_path / "ledger.db"
    process_statement(ledger, *(ROOT / name for name in names))
    report = export_ledger(ledger, tmp_path / "out.JSON")
    assert report.totals == ("PKR: debits 347144.50 = credits 347144.50",)
    data = json.loads((tmp_path / "out.JSON").read_text(encoding="utf-8"))
    assert len(data["entries"]) == report.entries == 15
    export_ledger(ledger, tmp_path / "out.csv")
    assert (tmp_path / "out.csv").read_text(encoding="utf-8").startswith("entry_id,")


def test_examples_are_never_overwritten(tmp_path: Path) -> None:
    profile, _ = ledger_norm_gui.copy_examples(tmp_path)
    profile.write_text("edited", encoding="utf-8")
    with pytest.raises(LedgerError, match="already exists"):
        ledger_norm_gui.copy_examples(tmp_path)
    assert profile.read_text(encoding="utf-8") == "edited"


@pytest.mark.usefixtures("display")
def test_normalizer_window(tmp_path: Path) -> None:
    app = ledger_norm_gui.NormalizerApp()
    try:
        app.try_sample()
        assert "15 valid, 0 invalid" in app.output.text()
        app.ledger.set(str(tmp_path / "ledger.db"))
        app.process()
        assert "15 new transactions imported" in app.output.text()
        assert "CHQ 000413 CLEARING" in app.output.text()
        app.process()
        assert "15 already in the ledger, skipped" in app.output.text()
    finally:
        app.destroy()
