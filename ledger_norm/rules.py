"""Deterministic, priority-ordered categorization rules.

Lower ``priority`` numbers are tried first, ties keep file order, and the first
match wins. Anything unmatched stays in the uncategorized queue.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ledger_norm import db
from ledger_norm.config import (
    load_json_object,
    reject_unknown_keys,
    require_object,
    require_text,
    text_list,
)
from ledger_norm.dedupe import normalize_description
from ledger_norm.errors import ConfigError

_MATCH_TYPES = ("contains", "regex")
_MATCH_FIELDS = ("description", "merchant")
_DIRECTIONS = ("any", "in", "out")


@dataclass(frozen=True)
class Rule:
    """One validated rule."""

    rule_id: str
    priority: int
    match_type: str
    field: str
    value: str
    direction: str
    category: str
    account: str
    tags: tuple[str, ...]

    def matches(self, description: str, merchant: str, amount_minor: int) -> bool:
        """Return whether this rule applies to a transaction."""
        if self.direction == "in" and amount_minor <= 0:
            return False
        if self.direction == "out" and amount_minor >= 0:
            return False
        text = merchant if self.field == "merchant" else description
        if self.match_type == "regex":
            return re.search(self.value, text, re.IGNORECASE) is not None
        return normalize_description(self.value) in normalize_description(text)


@dataclass(frozen=True)
class RuleSet:
    """Rules in evaluation order plus a hash identifying their content."""

    rules: tuple[Rule, ...]
    sha256: str

    def first_match(
        self, description: str, merchant: str, amount_minor: int
    ) -> Rule | None:
        """Return the winning rule, or ``None`` when nothing matches."""
        for rule in self.rules:
            if rule.matches(description, merchant, amount_minor):
                return rule
        return None


@dataclass(frozen=True)
class RuleSummary:
    """Result of one ``rules-apply`` run."""

    examined: int
    changed: int
    unmatched: int


def load_rules(path: Path) -> RuleSet:
    """Load and validate a rules file."""
    return build_rules(load_json_object(path, "rules file"), f"rules {path.name}")


def build_rules(data: Mapping[str, Any], where: str = "rules") -> RuleSet:
    """Validate raw rule data and sort it into evaluation order."""
    reject_unknown_keys(data, {"rules"}, where)
    entries = data.get("rules")
    if not isinstance(entries, list):
        raise ConfigError(f"{where}: 'rules' must be a list")
    rules = [_build_rule(entry, f"{where} #{n}") for n, entry in enumerate(entries, 1)]
    ids = [rule.rule_id for rule in rules]
    repeated = sorted({rule_id for rule_id in ids if ids.count(rule_id) > 1})
    if repeated:
        raise ConfigError(f"{where}: duplicate rule id(s): {', '.join(repeated)}")
    canonical = json.dumps(entries, sort_keys=True, ensure_ascii=True)
    return RuleSet(
        rules=tuple(sorted(rules, key=lambda rule: rule.priority)),
        sha256=hashlib.sha256(canonical.encode("ascii")).hexdigest(),
    )


def apply_rules(
    conn: sqlite3.Connection,
    rule_set: RuleSet,
    *,
    include_categorized: bool = False,
    dry_run: bool = False,
) -> RuleSummary:
    """Categorize transactions atomically, logging every change made."""
    rows = db.fetch_for_rules(conn, include_categorized)
    changed = unmatched = 0
    with conn:
        for row in rows:
            rule = rule_set.first_match(
                row["description"], row["merchant"], row["amount_minor"]
            )
            unmatched += rule is None
            assignment = _assignment(rule)
            if assignment == db.Assignment.from_row(row):
                continue
            changed += 1
            if not dry_run:
                db.save_assignment(conn, row, assignment, rule_set.sha256)
    return RuleSummary(examined=len(rows), changed=changed, unmatched=unmatched)


def _assignment(rule: Rule | None) -> db.Assignment:
    if rule is None:
        return db.Assignment(None, None, (), None)
    return db.Assignment(rule.category, rule.account, rule.tags, rule.rule_id)


def _build_rule(entry: Any, where: str) -> Rule:
    if not isinstance(entry, dict):
        raise ConfigError(f"{where}: each rule must be an object")
    reject_unknown_keys(entry, {"id", "priority", "match", "direction", "set"}, where)
    match = require_object(entry, "match", where)
    reject_unknown_keys(match, {"type", "field", "value"}, f"{where} match")
    target = require_object(entry, "set", where)
    reject_unknown_keys(target, {"category", "account", "tags"}, f"{where} set")
    priority = entry.get("priority")
    if type(priority) is not int:
        raise ConfigError(f"{where}: 'priority' must be an integer")
    match_type = _choice(match.get("type"), "type", _MATCH_TYPES, where)
    return Rule(
        rule_id=require_text(entry, "id", where),
        priority=priority,
        match_type=match_type,
        field=_choice(match.get("field", "description"), "field", _MATCH_FIELDS, where),
        value=_match_value(match, match_type, where),
        direction=_choice(
            entry.get("direction", "any"), "direction", _DIRECTIONS, where
        ),
        category=require_text(target, "category", where),
        account=require_text(target, "account", where),
        tags=text_list(target.get("tags", []), "tags", where),
    )


def _choice(value: Any, key: str, allowed: tuple[str, ...], where: str) -> str:
    if value not in allowed:
        raise ConfigError(f"{where}: '{key}' must be one of {', '.join(allowed)}")
    return str(value)


def _match_value(match: Mapping[str, Any], match_type: str, where: str) -> str:
    value = require_text(match, "value", where)
    if match_type == "regex":
        try:
            re.compile(value, re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"{where}: invalid regex {value!r}: {exc}") from exc
    return value
