"""Cutoff-safe financial selection and account mapping for Replay fixtures.

The module consumes saved OpenDART-style rows only.  It deliberately has no
network client and never converts a foreign currency or fills a missing amount
with zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping, Sequence

import yaml

from .schemas import (
    AccountMapping,
    DisclosureSummary,
    FinancialLineage,
    FinancialReportCandidate,
    FinancialSnapshot,
    SourceLocation,
    WarningCode,
)


_MAPPING_CONCEPTS = frozenset(
    {"assets", "liabilities", "equity", "operating_cash_flow", "cash_and_cash_equivalents"}
)
_REPORT_RANK = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
_REPORT_MONTH_DAY = {
    "11013": (3, 31), "11012": (6, 30), "11014": (9, 30), "11011": (12, 31)
}


@dataclass(frozen=True)
class FinancialSelection:
    """Private selector result; warnings cannot be attached to canonical input."""

    candidate: FinancialReportCandidate
    warnings: tuple[WarningCode, ...] = ()


def select_latest_financial_report(
    candidates: Sequence[FinancialReportCandidate], target: DisclosureSummary
) -> FinancialSelection | None:
    """Choose the newest cutoff-safe report and CFS only inside that report group."""
    eligible = [
        candidate for candidate in candidates
        if candidate.corp_code == target.corp_code
        and candidate.receipt_date <= target.receipt_date
    ]
    if not eligible:
        return None

    groups: dict[tuple[date, int, str, str], list[FinancialReportCandidate]] = {}
    for candidate in eligible:
        key = (
            candidate.receipt_date,
            candidate.business_year,
            candidate.report_code,
            candidate.financial_submission_id,
        )
        groups.setdefault(key, []).append(candidate)
    newest_key = max(
        groups,
        key=lambda key: (key[0], key[1], _REPORT_RANK[key[2]], key[3]),
    )
    group = groups[newest_key]
    by_division: dict[str, FinancialReportCandidate] = {}
    for candidate in group:
        if candidate.fs_div in by_division:
            raise ValueError("ambiguous duplicate financial candidates in report group")
        by_division[candidate.fs_div] = candidate
    if "CFS" in by_division:
        return FinancialSelection(by_division["CFS"])
    if "OFS" in by_division:
        return FinancialSelection(by_division["OFS"], (WarningCode.CFS_NOT_FOUND,))
    raise ValueError("financial report group has no supported statement division")


def load_account_mapping(path: Path) -> dict[str, AccountMapping]:
    """Translate the frozen YAML format into the one canonical AccountMapping model."""
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"could not load account mapping: {error}") from error
    if not isinstance(payload, dict) or set(payload) != _MAPPING_CONCEPTS:
        raise ValueError("account mapping must contain exactly the required concepts")
    mappings: dict[str, AccountMapping] = {}
    for concept, definition in payload.items():
        if not isinstance(definition, dict) or set(definition) != {
            "verified_account_ids", "fallback_names"
        }:
            raise ValueError(f"account mapping {concept} has unknown or missing keys")
        ids = definition["verified_account_ids"]
        names = definition["fallback_names"]
        if (
            not isinstance(ids, list)
            or not isinstance(names, list)
            or any(not isinstance(value, str) or not value for value in ids + names)
            or len(ids) != len(set(ids))
            or len(names) != len(set(names))
        ):
            raise ValueError(f"account mapping {concept} has invalid or duplicate values")
        mappings[concept] = AccountMapping(
            concept=concept, account_ids=ids, account_names=names
        )
    return mappings


def build_financial_snapshot(
    rows: Sequence[Mapping[str, object]],
    selection: FinancialSelection,
    target: DisclosureSummary,
    mapping: Mapping[str, AccountMapping],
) -> FinancialSnapshot:
    """Map exactly selected KRW rows into a partial, fully traceable snapshot."""
    candidate = selection.candidate
    if candidate.corp_code != target.corp_code:
        raise ValueError("financial candidate corporation must match target")
    if candidate.receipt_date > target.receipt_date:
        raise ValueError("financial candidate is after as-of target")
    if set(mapping) != _MAPPING_CONCEPTS:
        raise ValueError("mapping must contain exactly the required concepts")

    normalized_rows = [dict(row) for row in rows]
    for row in normalized_rows:
        explicit_division = row.get("fs_div", row.get("fs_division"))
        if explicit_division is not None and explicit_division != candidate.fs_div:
            raise ValueError("financial rows mix CFS and OFS divisions")

    values: dict[str, int | None] = {
        "assets_current": None, "liabilities_current": None, "equity_current": None,
        "liabilities_prior": None, "equity_prior": None,
        "operating_cash_flow_current_cumulative": None,
        "operating_cash_flow_prior_cumulative": None,
        "cash_and_cash_equivalents": None,
    }
    lineage: list[FinancialLineage] = []
    warnings = list(selection.warnings)

    for logical, canonical_concepts in {
        "assets": (("assets_current", "thstrm_amount"),),
        "liabilities": (("liabilities_current", "thstrm_amount"), ("liabilities_prior", "frmtrm_amount")),
        "equity": (("equity_current", "thstrm_amount"), ("equity_prior", "frmtrm_amount")),
        "operating_cash_flow": _ocf_fields(candidate.report_code),
        "cash_and_cash_equivalents": (("cash_and_cash_equivalents", "thstrm_amount"),),
    }.items():
        picked = _pick_row(normalized_rows, mapping[logical])
        if picked is None:
            _append_warning(warnings, WarningCode.REQUIRED_ACCOUNT_NOT_FOUND)
            continue
        index, row = picked
        currency = _row_value(row, "currency", "cur_cd")
        if currency != "KRW":
            _append_warning(warnings, WarningCode.UNSUPPORTED_CURRENCY)
            continue
        for concept, amount_field in canonical_concepts:
            raw_value = row.get(amount_field)
            amount = _parse_amount(raw_value)
            if amount is None:
                _append_warning(warnings, WarningCode.REQUIRED_ACCOUNT_NOT_FOUND)
                continue
            values[concept] = amount
            lineage.append(_lineage_for(
                concept=concept, amount_field=amount_field, raw_value=raw_value,
                amount=amount, row=row, index=index, candidate=candidate,
            ))

    return FinancialSnapshot(
        corp_code=candidate.corp_code,
        as_of_filing_date=target.receipt_date,
        financial_receipt_date=candidate.receipt_date,
        financial_submission_id=candidate.financial_submission_id,
        business_year=candidate.business_year,
        report_code=candidate.report_code,
        fs_div=candidate.fs_div,
        currency="KRW" if lineage else None,
        lineage=lineage,
        warnings=warnings,
        **values,
    )


def _ocf_fields(report_code: str) -> tuple[tuple[str, str], tuple[str, str]]:
    if report_code == "11011":
        return (
            ("operating_cash_flow_current_cumulative", "thstrm_amount"),
            ("operating_cash_flow_prior_cumulative", "frmtrm_amount"),
        )
    return (
        ("operating_cash_flow_current_cumulative", "thstrm_add_amount"),
        ("operating_cash_flow_prior_cumulative", "frmtrm_add_amount"),
    )


def _pick_row(rows: Sequence[dict[str, object]], mapping: AccountMapping) -> tuple[int, dict[str, object]] | None:
    id_matches = [
        (index, row) for index, row in enumerate(rows)
        if _row_value(row, "account_id", "accountid") in mapping.account_ids
    ]
    if id_matches:
        return id_matches[0] if len(id_matches) == 1 else None
    name_matches = [
        (index, row) for index, row in enumerate(rows)
        if _row_value(row, "account_nm", "account_name") in mapping.account_names
    ]
    return name_matches[0] if len(name_matches) == 1 else None


def _row_value(row: Mapping[str, object], *keys: str) -> str | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str):
            return value.strip()
    return None


def _parse_amount(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned or cleaned == "-":
            return None
        try:
            return int(cleaned)
        except ValueError:
            return None
    return None


def _lineage_for(
    *, concept: str, amount_field: str, raw_value: object, amount: int,
    row: Mapping[str, object], index: int, candidate: FinancialReportCandidate,
) -> FinancialLineage:
    prior = concept in {"liabilities_prior", "equity_prior", "operating_cash_flow_prior_cumulative"}
    cumulative = concept.startswith("operating_cash_flow_")
    year = candidate.business_year - 1 if prior else candidate.business_year
    month, day = _REPORT_MONTH_DAY[candidate.report_code]
    end = date(year, month, day)
    return FinancialLineage(
        concept=concept,
        account_id=_row_value(row, "account_id", "accountid"),
        account_nm=_row_value(row, "account_nm", "account_name"),
        amount_field=amount_field,
        raw_value=raw_value,
        normalized_value=amount,
        currency="KRW",
        source_submission_id=candidate.financial_submission_id,
        source_location=SourceLocation(
            source_type="dart_financial_row",
            source_submission_id=candidate.financial_submission_id,
            source_path=f"{candidate.raw_rows_path}#/list/{index}",
        ),
        report_code=candidate.report_code,
        fs_div=candidate.fs_div,
        period_role="prior" if prior else "current",
        period_type="cumulative" if cumulative else "instant",
        period_start_date=date(year, 1, 1) if cumulative else None,
        period_end_date=end,
    )


def _append_warning(warnings: list[WarningCode], warning: WarningCode) -> None:
    if warning not in warnings:
        warnings.append(warning)
