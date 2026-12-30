"""Shared helpers for loading and validating JSON configuration files."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from ledger_norm.errors import ConfigError


def load_json_object(path: Path, kind: str) -> dict[str, Any]:
    """Read ``path`` and return its top-level JSON object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ConfigError(f"cannot read {kind} {path}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{kind} {path} is not UTF-8 text") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{kind} {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{kind} {path} must contain a JSON object")
    return data


def reject_unknown_keys(
    data: Mapping[str, Any], allowed: Collection[str], where: str
) -> None:
    """Fail on misspelled keys instead of silently ignoring them."""
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")


def require_object(data: Mapping[str, Any], key: str, where: str) -> dict[str, Any]:
    """Return a required nested JSON object."""
    value = data.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: '{key}' must be an object")
    return value


def require_text(data: Mapping[str, Any], key: str, where: str) -> str:
    """Return a required, non-blank string."""
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: '{key}' must be a non-empty string")
    return value


def optional_int(
    data: Mapping[str, Any], key: str, default: int, maximum: int, where: str
) -> int:
    """Return an integer between 0 and ``maximum``."""
    value = data.get(key, default)
    if type(value) is not int or not 0 <= value <= maximum:
        raise ConfigError(f"{where}: '{key}' must be an integer from 0 to {maximum}")
    return value


def optional_bool(data: Mapping[str, Any], key: str, default: bool, where: str) -> bool:
    """Return an optional boolean."""
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: '{key}' must be true or false")
    return value


def text_list(value: Any, key: str, where: str) -> tuple[str, ...]:
    """Validate a JSON list of non-blank strings."""
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ConfigError(f"{where}: '{key}' must be a list of non-empty strings")
    return tuple(value)
