"""Replay-only configuration and watchlist loaders."""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .schemas import AppSettings, WatchlistEntry


class ConfigError(ValueError):
    """Raised when a local Replay configuration violates its fixed contract."""


_CORP_CODE = re.compile(r"^\d{8}$")
_TRUE_VALUES = {"true", "1", "yes"}
_FALSE_VALUES = {"false", "0", "no"}
_REQUIRED_WATCHLIST_COLUMNS = frozenset(
    {"corp_code", "corp_name", "test_role", "active"}
)
_DECIMAL_SIGNAL_FIELDS = frozenset(
    {
        "f2_financing_to_assets_pct",
        "f4_debt_ratio_increase_pp",
        "f5_amount_change_pct",
        "f5_purpose_reallocation_pct",
    }
)


def load_settings(path: Path) -> AppSettings:
    """Load one strict, Replay-only YAML settings document."""
    try:
        payload = path.read_bytes()
    except OSError as error:
        raise ConfigError(f"could not read settings: {error}") from error
    return load_settings_bytes(payload)


def load_settings_bytes(data: bytes) -> AppSettings:
    """Parse settings from bytes retained by the caller."""

    try:
        text = data.decode("utf-8")
        payload = yaml.load(text, Loader=_UniqueKeySafeLoader)
    except (UnicodeDecodeError, yaml.YAMLError) as error:
        raise ConfigError(f"could not parse settings: {error}") from error
    if not isinstance(payload, dict):
        raise ConfigError("settings must be a YAML mapping")
    try:
        return AppSettings.model_validate(_decimalize_signal_thresholds(payload))
    except ValidationError as error:
        raise ConfigError(f"invalid replay settings: {error}") from error


def load_watchlist(
    path: Path, required_active_count: int = 8
) -> tuple[WatchlistEntry, ...]:
    """Load active companies while preserving eight-digit corporation codes."""
    try:
        payload = path.read_bytes()
    except OSError as error:
        raise ConfigError(f"could not read watchlist: {error}") from error
    return load_watchlist_bytes(payload, required_active_count)


def load_watchlist_bytes(
    data: bytes, required_active_count: int = 8
) -> tuple[WatchlistEntry, ...]:
    """Parse a watchlist from the exact bytes bound to Replay state."""

    try:
        stream = io.StringIO(data.decode("utf-8-sig"), newline="")
    except UnicodeDecodeError as error:
        raise ConfigError(f"could not decode watchlist: {error}") from error
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise ConfigError("watchlist must include a header row")
    missing = _REQUIRED_WATCHLIST_COLUMNS.difference(reader.fieldnames)
    if missing:
        raise ConfigError(
            "missing required watchlist columns: " + ", ".join(sorted(missing))
        )
    rows = tuple(_validate_watchlist_row(row) for row in reader)

    codes = [row.corp_code for row in rows]
    if len(codes) != len(set(codes)):
        raise ConfigError("duplicate corp_code")
    active = tuple(row for row in rows if row.active)
    if len(active) != required_active_count:
        raise ConfigError(f"expected exactly {required_active_count} active companies")
    return active


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses ambiguous duplicate mappings."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError as error:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found an unhashable mapping key",
                key_node.start_mark,
            ) from error
        if duplicate:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key: {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _validate_watchlist_row(row: dict[str | None, str | None]) -> WatchlistEntry:
    for field in _REQUIRED_WATCHLIST_COLUMNS:
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"watchlist {field} cannot be blank")
    raw_code = row.get("corp_code")
    if not isinstance(raw_code, str) or not _CORP_CODE.fullmatch(raw_code):
        raise ConfigError("watchlist corp_code must be exactly 8 digits")
    payload: dict[str, Any] = dict(row)
    payload["active"] = _parse_csv_bool(payload["active"])
    try:
        return WatchlistEntry.model_validate(payload)
    except ValidationError as error:
        raise ConfigError(f"invalid watchlist row: {error}") from error


def _parse_csv_bool(value: Any) -> bool:
    if not isinstance(value, str):
        raise ConfigError("watchlist active must be true or false")
    normalized = value.lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ConfigError("watchlist active must be true or false")


def _decimalize_signal_thresholds(payload: dict[Any, Any]) -> dict[Any, Any]:
    normalized = dict(payload)
    signals = normalized.get("signals")
    if not isinstance(signals, dict):
        return normalized
    normalized_signals = dict(signals)
    for field in _DECIMAL_SIGNAL_FIELDS:
        value = normalized_signals.get(field)
        if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            normalized_signals[field] = Decimal(str(value))
    normalized["signals"] = normalized_signals
    return normalized
