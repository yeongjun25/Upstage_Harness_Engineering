"""config/watchlist.csv 검증 (docs/spec.md 8.3, 21.1, 24 Task 1)."""

import csv
from pathlib import Path

import pytest

_WATCHLIST_PATH = Path("config/watchlist.csv")
_REQUIRED_TEST_ROLES = {"control", "repeat", "correction", "document", "data_edge"}


def _load_watchlist_rows() -> list[dict]:
    with _WATCHLIST_PATH.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_watchlist_file_exists():
    assert _WATCHLIST_PATH.exists()


def test_active_company_count_is_exactly_eight():
    rows = _load_watchlist_rows()
    active_rows = [r for r in rows if r["active"].strip().lower() == "true"]
    assert len(active_rows) == 8


def test_corp_code_has_no_duplicates():
    rows = _load_watchlist_rows()
    codes = [r["corp_code"] for r in rows]
    assert len(codes) == len(set(codes))


def test_corp_code_is_eight_digit_string():
    rows = _load_watchlist_rows()
    for row in rows:
        code = row["corp_code"]
        assert len(code) == 8 and code.isdigit(), f"invalid corp_code: {code!r}"


def test_test_role_values_are_recognized():
    rows = _load_watchlist_rows()
    for row in rows:
        assert row["test_role"] in _REQUIRED_TEST_ROLES, f"unknown test_role: {row['test_role']!r}"


def test_all_five_test_role_categories_are_covered():
    rows = _load_watchlist_rows()
    roles_present = {row["test_role"] for row in rows}
    assert roles_present == _REQUIRED_TEST_ROLES
