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
from pydantic import ValidationError

from .disclosure_pipeline import NormalizationError, parse_date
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


class FinancialNormalizationError(ValueError):
    """Raw financial metadata cannot be promoted to the canonical contract."""


def build_financial_report_candidate(
    raw: Mapping[str, object],
) -> FinancialReportCandidate:
    """Promote one saved OpenDART report descriptor to canonical D.4 metadata."""
    try:
        receipt_date = parse_date(_required_raw(raw, "rcept_dt"))
        if receipt_date is None:
            raise FinancialNormalizationError("rcept_dt cannot be blank")
        raw_year = _required_raw(raw, "bsns_year")
        if isinstance(raw_year, bool):
            raise FinancialNormalizationError("bsns_year must be a four-digit year")
        if isinstance(raw_year, int):
            business_year = raw_year
        elif isinstance(raw_year, str) and raw_year.strip().isdigit():
            business_year = int(raw_year.strip())
        else:
            raise FinancialNormalizationError("bsns_year must be a four-digit year")
        if not 1000 <= business_year <= 9999:
            raise FinancialNormalizationError("bsns_year must be a four-digit year")
        return FinancialReportCandidate(
            corp_code=_required_raw_text(raw, "corp_code"),
            receipt_date=receipt_date,
            financial_submission_id=_required_raw_text(raw, "rcept_no"),
            business_year=business_year,
            report_code=_required_raw_text(raw, "reprt_code"),
            fs_div=_required_raw_text(raw, "fs_div"),
            raw_rows_path=_required_raw_text(raw, "raw_rows_path"),
        )
    except FinancialNormalizationError:
        raise
    except (NormalizationError, ValidationError) as error:
        raise FinancialNormalizationError(
            f"invalid raw financial candidate: {error}"
        ) from error


def _required_raw(raw: Mapping[str, object], key: str) -> object:
    if key not in raw:
        raise FinancialNormalizationError(f"missing raw financial field: {key}")
    return raw[key]


def _required_raw_text(raw: Mapping[str, object], key: str) -> str:
    value = _required_raw(raw, key)
    if not isinstance(value, str) or not value.strip():
        raise FinancialNormalizationError(
            f"raw financial field must be non-blank text: {key}"
        )
    return value.strip()


@dataclass(frozen=True)
class FinancialSelection:
    """Private selector result; warnings cannot be attached to canonical input."""

    candidate: FinancialReportCandidate | None
    warnings: tuple[WarningCode, ...] = ()

    def __post_init__(self) -> None:
        missing_warning = (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,)
        if self.candidate is None and self.warnings != missing_warning:
            raise ValueError("missing financial candidate requires exactly AS_OF_FINANCIAL_NOT_FOUND")
        if self.candidate is not None and WarningCode.AS_OF_FINANCIAL_NOT_FOUND in self.warnings:
            raise ValueError("selected financial candidate cannot be marked as not found")


def select_latest_financial_report(
    candidates: Sequence[FinancialReportCandidate], target: DisclosureSummary
) -> FinancialSelection:
    """Choose the newest cutoff-safe report and CFS only inside that report group."""
    eligible = [
        candidate for candidate in candidates
        if candidate.corp_code == target.corp_code
        and candidate.receipt_date <= target.receipt_date
    ]
    if not eligible:
        return FinancialSelection(None, (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,))

    groups: dict[tuple[date, int, str], list[FinancialReportCandidate]] = {}
    for candidate in eligible:
        key = (
            candidate.receipt_date,
            candidate.business_year,
            candidate.report_code,
        )
        groups.setdefault(key, []).append(candidate)
    newest_key = max(
        groups,
        key=lambda key: (key[0], key[1], _REPORT_RANK[key[2]]),
    )
    group = groups[newest_key]
    if len({item.financial_submission_id for item in group}) != 1:
        raise ValueError("ambiguous financial submissions share a date and report")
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
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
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
        if seen_ids.intersection(ids) or seen_names.intersection(names):
            raise ValueError("account identifier or name is reused across concepts")
        seen_ids.update(ids)
        seen_names.update(names)
        mappings[concept] = AccountMapping(
            concept=concept, account_ids=ids, account_names=names
        )
    return mappings


def build_financial_snapshot(
    rows: Sequence[Mapping[str, object]],
    selection: FinancialSelection,
    target: DisclosureSummary,
    mapping: Mapping[str, AccountMapping],
) -> FinancialSnapshot | None:
    """Map exactly selected KRW rows into a partial, fully traceable snapshot."""
    candidate = selection.candidate
    if candidate is None:
        if selection.warnings != (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,):
            raise ValueError("missing financial selection has invalid warning provenance")
        return None
    if candidate.corp_code != target.corp_code:
        raise ValueError("financial candidate corporation must match target")
    if candidate.receipt_date > target.receipt_date:
        raise ValueError("financial candidate is after as-of target")
    if set(mapping) != _MAPPING_CONCEPTS:
        raise ValueError("mapping must contain exactly the required concepts")

    normalized_rows = [dict(row) for row in rows]
    for row in normalized_rows:
        markers = [row[key] for key in ("fs_div", "fs_division") if key in row]
        if not markers:
            raise ValueError("every financial row requires an explicit statement division")
        if any(marker not in {"CFS", "OFS"} for marker in markers):
            raise ValueError("financial row has an invalid statement division")
        if len(set(markers)) != 1 or markers[0] != candidate.fs_div:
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
    month, day = (
        (12, 31)
        if prior and not cumulative
        else _REPORT_MONTH_DAY[candidate.report_code]
    )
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
