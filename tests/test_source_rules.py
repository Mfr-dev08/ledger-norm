"""Project-wide rules, checked by reading the source code."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCES = sorted(
    path for pattern in ("*.py", "ledger_norm/*.py") for path in ROOT.glob(pattern)
)


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.name)
def test_no_floating_point(path: Path) -> None:
    """Forbid float literals, ``float``, and division (``Path / "name"`` is fine)."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Constant):
            assert not isinstance(node.value, float), f"float at line {node.lineno}"
        elif isinstance(node, ast.Name):
            assert node.id != "float", f"float at line {node.lineno}"
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            is_path = _is_text(node.right) or node.right.__class__ is ast.Name
            in_money_code = path.name in {"money.py", "engine.py", "export.py"}
            assert is_path and not in_money_code, f"division at line {node.lineno}"
