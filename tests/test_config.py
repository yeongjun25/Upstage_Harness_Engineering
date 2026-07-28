from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest

from signaldart.config import (
    ConfigError,
    load_settings,
    load_settings_bytes,
    load_watchlist,
    load_watchlist_bytes,
)


def valid_watchlist_rows() -> list[dict[str, str]]:
    return [
        {
            "corp_code": f"00{index:06d}",
            "corp_name": f"Example {index}",
            "stock_code": f"{index:06d}",
            "market": "KOSPI",
            "test_role": "fixture",
            "active": "true",
            "note": "synthetic",
        }
        for index in range(1, 9)
    ]


def write_rows(tmp_path: Path, rows: list[dict[str, str]]) -> Path:
    path = tmp_path / "watchlist.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def write_watchlist(tmp_path: Path, active_count: int) -> Path:
    rows = valid_watchlist_rows()
    for row in rows[active_count:]:
        row["active"] = "false"
    return write_rows(tmp_path, rows)


def write_config(tmp_path: Path, *, execution: dict[str, object]) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        "project:\n  name: SignalDART\n  timezone: Asia/Seoul\n  schema_version: '1.0'\n"
        "execution:\n"
        + "".join(f"  {key}: {str(value).lower() if isinstance(value, bool) else value}\n" for key, value in execution.items()),
        encoding="utf-8",
    )
    return path


def test_watchlist_requires_exactly_eight_active_rows(tmp_path: Path) -> None:
    path = write_watchlist(tmp_path, active_count=7)
    with pytest.raises(ConfigError, match="exactly 8 active companies"):
        load_watchlist(path)


def test_watchlist_preserves_eight_digit_corp_code(tmp_path: Path) -> None:
    rows = valid_watchlist_rows()
    rows[0]["corp_code"] = "1234567"
    path = write_rows(tmp_path, rows)
    with pytest.raises(ConfigError, match="8 digits"):
        load_watchlist(path)


def test_watchlist_rejects_duplicate_active_corp_codes(tmp_path: Path) -> None:
    rows = valid_watchlist_rows()
    rows[1]["corp_code"] = rows[0]["corp_code"]
    with pytest.raises(ConfigError, match="duplicate corp_code"):
        load_watchlist(write_rows(tmp_path, rows))


@pytest.mark.parametrize("required_column", ["corp_code", "corp_name", "test_role", "active"])
def test_watchlist_rejects_missing_required_header(
    tmp_path: Path, required_column: str
) -> None:
    rows = valid_watchlist_rows()
    for row in rows:
        del row[required_column]
    with pytest.raises(ConfigError, match=required_column):
        load_watchlist(write_rows(tmp_path, rows))


@pytest.mark.parametrize("required_field", ["corp_code", "corp_name", "test_role", "active"])
def test_watchlist_rejects_blank_required_value(
    tmp_path: Path, required_field: str
) -> None:
    rows = valid_watchlist_rows()
    rows[0][required_field] = "   "
    with pytest.raises(ConfigError, match=required_field):
        load_watchlist(write_rows(tmp_path, rows))


def test_watchlist_rejects_duplicate_corp_code_in_inactive_row(tmp_path: Path) -> None:
    rows = valid_watchlist_rows()
    inactive_duplicate = rows[0].copy()
    inactive_duplicate["corp_name"] = "Inactive duplicate"
    inactive_duplicate["active"] = "false"
    rows.append(inactive_duplicate)
    with pytest.raises(ConfigError, match="duplicate corp_code"):
        load_watchlist(write_rows(tmp_path, rows))


def test_replay_settings_reject_live_mode(tmp_path: Path) -> None:
    path = write_config(tmp_path, execution={"mode": "live"})
    with pytest.raises(ConfigError, match="replay"):
        load_settings(path)


def test_settings_reject_unknown_keys(tmp_path: Path) -> None:
    path = write_config(tmp_path, execution={"mode": "replay", "unexpected": "value"})
    with pytest.raises(ConfigError, match="unexpected"):
        load_settings(path)


def test_settings_reject_user_supplied_config_path(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        Path("config/config.yaml").read_text(encoding="utf-8")
        + "\nconfig_path: untrusted-value\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="config_path"):
        load_settings(path)


def test_approved_config_loads_as_replay_only_contract() -> None:
    settings = load_settings(Path("config/config.yaml"))
    assert settings.execution.mode == "replay"
    assert settings.monitoring.required_active_company_count == 8
    assert settings.signals.f5_amount_change_krw == 500000000
    assert (
        settings.document_ai.adapter_version
        == "upstage-document-parse-v2"
    )
    assert settings.solar.model == "solar-pro3"
    assert settings.solar.adapter_version == "harness-solar-pro3-v1"


def test_settings_and_watchlist_parse_from_retained_bytes() -> None:
    config_bytes = Path("config/config.yaml").read_bytes()
    watchlist_bytes = Path("tests/fixtures/watchlist_valid.csv").read_bytes()

    assert load_settings_bytes(config_bytes) == load_settings(
        Path("config/config.yaml")
    )
    assert load_watchlist_bytes(watchlist_bytes) == load_watchlist(
        Path("tests/fixtures/watchlist_valid.csv")
    )


def test_settings_bytes_reject_duplicate_yaml_keys() -> None:
    payload = (
        Path("config/config.yaml").read_text("utf-8")
        + "\noutputs:\n  root_dir: changed\n"
    ).encode("utf-8")

    with pytest.raises(ConfigError, match="duplicate"):
        load_settings_bytes(payload)


def test_percentage_thresholds_are_decimal_safe() -> None:
    signals = load_settings(Path("config/config.yaml")).signals
    thresholds = (
        signals.f2_financing_to_assets_pct,
        signals.f4_debt_ratio_increase_pp,
        signals.f5_amount_change_pct,
        signals.f5_purpose_reallocation_pct,
    )
    assert thresholds == (
        Decimal("10.0"),
        Decimal("20.0"),
        Decimal("5.0"),
        Decimal("10.0"),
    )
    assert all(isinstance(value, Decimal) for value in thresholds)
    assert signals.f2_financing_to_assets_pct + Decimal("0.1") == Decimal("10.1")
