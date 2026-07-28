"""Normalize raw OpenDART CB records into version-bound canonical D1/D2 data.

ORIGINAL:9.2,13.2,14 · DESIGN:4.1,6.3-6.4,6.10

``rcept_no`` is deliberately confined to this ingestion boundary.  Callers get
canonical ``submission_id`` records and cannot use an older CB version to fill
an absent field in a newer version.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Callable, Mapping

from pydantic import ValidationError

from .schemas import (
    CBSubmissionSnapshot,
    CorrectionKind,
    DisclosureSummary,
    F5_CANONICAL_PATHS,
    SourceLocation,
    UseOfProceeds,
    WarningCode,
)


class NormalizationError(ValueError):
    """A raw OpenDART value cannot be promoted to the canonical contract."""


class SourceVersionError(NormalizationError):
    """A structured CB row does not belong to the D1 disclosure version."""


@dataclass(frozen=True)
class NormalizedReportName:
    normalized_type: str
    is_correction: bool
    correction_kind: CorrectionKind


TARGET_COMPACT_NAME = "전환사채권발행결정"
CORRECTION_PREFIXES: dict[str, CorrectionKind] = {
    "기재정정": CorrectionKind.CONTENT,
    "첨부정정": CorrectionKind.ATTACHMENT,
    "정정": CorrectionKind.CORRECTION,
    "철회": CorrectionKind.WITHDRAWAL,
}
NON_CORRECTION_PREFIXES = frozenset({"첨부추가"})

_REPORT_PREFIX = re.compile(r"^\[([^\]]+)\]")
_DATE_WITH_SEPARATORS = re.compile(r"^(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*$")
_PURPOSE_RAW_TO_PATH = {
    "fdpp_fclt": "use_of_proceeds.facility_krw",
    "fdpp_bsninh": "use_of_proceeds.business_acquisition_krw",
    "fdpp_op": "use_of_proceeds.operating_krw",
    "fdpp_dtrp": "use_of_proceeds.debt_repayment_krw",
    "fdpp_ocsa": "use_of_proceeds.other_securities_acquisition_krw",
    "fdpp_etc": "use_of_proceeds.other_krw",
}


def _normalize_text(raw: object) -> str:
    if not isinstance(raw, str):
        raise NormalizationError("text value must be a string")
    return " ".join(unicodedata.normalize("NFKC", raw).split())


def _optional_text(raw: object) -> str | None:
    if raw is None:
        return None
    normalized = _normalize_text(raw)
    return normalized or None


def normalize_report_name(raw_name: str) -> NormalizedReportName | None:
    """Recognize the exact CB report type after harmless Unicode formatting."""
    name = _normalize_text(raw_name)
    correction_kind = CorrectionKind.NONE
    prefix = _REPORT_PREFIX.match(name)
    if prefix is not None:
        prefix_name = prefix.group(1)
        correction_kind = CORRECTION_PREFIXES.get(
            prefix_name,
            CorrectionKind.NONE,
        )
        if (
            correction_kind is CorrectionKind.NONE
            and prefix_name not in NON_CORRECTION_PREFIXES
        ):
            return None
        name = name[prefix.end() :].strip()
    compact_name = re.sub(r"\s+", "", name)
    if compact_name == f"주요사항보고서({TARGET_COMPACT_NAME})":
        name = TARGET_COMPACT_NAME
    while name.startswith("(") and name.endswith(")"):
        name = name[1:-1].strip()
    if re.sub(r"\s+", "", name) != TARGET_COMPACT_NAME:
        return None
    return NormalizedReportName(
        normalized_type="convertible_bond_issuance_decision",
        is_correction=correction_kind is not CorrectionKind.NONE,
        correction_kind=correction_kind,
    )


def parse_krw(raw: object) -> int | None:
    """Parse a non-negative integer KRW value without making blanks into zero."""
    decimal_value = _parse_decimal_value(raw, percent=False)
    if decimal_value is None:
        return None
    if decimal_value != decimal_value.to_integral_value():
        raise NormalizationError("KRW amount must be an integer")
    value = int(decimal_value)
    if value < 0:
        raise NormalizationError("KRW amount cannot be negative")
    return value


def parse_decimal(raw: object) -> Decimal | None:
    """Parse a non-negative percentage or decimal while retaining exact precision."""
    value = _parse_decimal_value(raw, percent=True)
    if value is not None and value < 0:
        raise NormalizationError("decimal value cannot be negative")
    return value


def _parse_decimal_value(raw: object, *, percent: bool) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise NormalizationError("boolean is not a numeric value")
    if isinstance(raw, (int, Decimal)):
        candidate = str(raw)
    elif isinstance(raw, str):
        candidate = raw
    else:
        raise NormalizationError("numeric value must be a string, int, or Decimal")
    cleaned = candidate.replace(",", "").strip()
    if percent:
        cleaned = cleaned.removesuffix("%").strip()
    if cleaned in {"", "-"}:
        return None
    try:
        value = Decimal(cleaned)
    except (InvalidOperation, ValueError) as error:
        raise NormalizationError(f"invalid numeric value: {candidate!r}") from error
    if not value.is_finite():
        raise NormalizationError("numeric value must be finite")
    return value


def parse_date(raw: object) -> date | None:
    """Parse supported OpenDART date shapes without inventing a date for '미정'."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str):
        raise NormalizationError("date value must be a string or date")
    cleaned = unicodedata.normalize("NFKC", raw).strip()
    if cleaned in {"", "-", "미정"}:
        return None
    try:
        if re.fullmatch(r"\d{8}", cleaned):
            return datetime.strptime(cleaned, "%Y%m%d").date()
        match = _DATE_WITH_SEPARATORS.fullmatch(cleaned)
        if match is None:
            raise NormalizationError(f"unsupported date: {cleaned}")
        year, month, day = (int(part) for part in match.groups())
        return date(year, month, day)
    except ValueError as error:
        raise NormalizationError(f"invalid date: {cleaned}") from error


def build_disclosure_summary(raw: Mapping[str, object]) -> DisclosureSummary | None:
    """Convert one raw list row to D1, returning ``None`` for non-CB filings."""
    report = normalize_report_name(_required_text(raw, "report_nm"))
    if report is None:
        return None
    try:
        return DisclosureSummary(
            submission_id=_required_text(raw, "rcept_no"),
            corp_code=_validate_corp_code(_required_text(raw, "corp_code")),
            corp_name=_required_text(raw, "corp_name"),
            receipt_date=parse_date(_required(raw, "rcept_dt")) or _raise_missing("rcept_dt"),
            raw_report_name=_required_text(raw, "report_nm"),
            normalized_type=report.normalized_type,
            is_correction=report.is_correction,
            correction_kind=report.correction_kind,
        )
    except ValidationError as error:
        raise NormalizationError(f"invalid disclosure summary: {error}") from error


def build_cb_snapshot(
    row: Mapping[str, object],
    submission: DisclosureSummary,
    *,
    document_backed_sparse: bool = False,
) -> CBSubmissionSnapshot:
    """Build a D2 snapshot from exactly one same-version structured CB row."""
    raw_submission_id = _required_text(row, "rcept_no")
    if raw_submission_id != submission.submission_id:
        raise SourceVersionError("structured row rcept_no does not match disclosure submission")
    if "corp_code" in row and _validate_corp_code(_required_text(row, "corp_code")) != submission.corp_code:
        raise SourceVersionError("structured row corp_code does not match disclosure corp_code")

    raw_values: dict[str, object] = {}
    presence = {path: False for path in F5_CANONICAL_PATHS}
    sources: dict[str, SourceLocation] = {}

    def mapped(
        raw_key: str, path: str, parser: Callable[[object], object | None]
    ) -> object | None:
        if raw_key not in row:
            return None
        raw_value = row[raw_key]
        raw_values[path] = raw_value
        value = parser(raw_value)
        if value is not None:
            presence[path] = True
            sources[path] = SourceLocation(
                source_type="dart_api",
                source_submission_id=submission.submission_id,
                source_path=f"cvbdIsDecsn.{raw_key}",
            )
        return value

    bond_round = mapped("bd_tm", "bond_round", _optional_text)
    bond_kind = mapped("bd_knd", "bond_kind", _optional_text)
    amount_krw = mapped("bd_fta", "amount_krw", parse_krw)
    purpose_values = {
        path: mapped(raw_key, path, parse_krw)
        for raw_key, path in _PURPOSE_RAW_TO_PATH.items()
    }
    coupon_rate_pct = mapped("bd_intr_ex", "coupon_rate_pct", parse_decimal)
    maturity_rate_pct = mapped("bd_intr_sf", "maturity_rate_pct", parse_decimal)
    maturity_date = mapped("bd_mtd", "maturity_date", parse_date)
    conversion_price_krw = mapped("cv_prc", "conversion_price_krw", parse_krw)
    conversion_start_date = mapped("cvrqpd_bgd", "conversion_start_date", parse_date)
    conversion_end_date = mapped("cvrqpd_edd", "conversion_end_date", parse_date)
    payment_date = mapped("pymd", "payment_date", parse_date)
    board_decision_date = mapped("bddd", "board_decision_date", parse_date)

    warnings: list[WarningCode] = []
    if document_backed_sparse:
        warnings.append(WarningCode.DOCUMENT_BACKED_SPARSE_INPUT)
    if (
        amount_krw is not None
        and all(presence[path] for path in _PURPOSE_RAW_TO_PATH.values())
        and sum(int(value) for value in purpose_values.values() if value is not None) != amount_krw
    ):
        warnings.append(WarningCode.PURPOSE_SUM_MISMATCH)

    try:
        return CBSubmissionSnapshot(
            submission_id=submission.submission_id,
            corp_code=submission.corp_code,
            receipt_date=submission.receipt_date,
            bond_round=bond_round,
            bond_kind=bond_kind,
            board_decision_date=board_decision_date,
            amount_krw=amount_krw,
            coupon_rate_pct=coupon_rate_pct,
            maturity_rate_pct=maturity_rate_pct,
            payment_date=payment_date,
            maturity_date=maturity_date,
            conversion_start_date=conversion_start_date,
            conversion_end_date=conversion_end_date,
            conversion_price_krw=conversion_price_krw,
            use_of_proceeds=UseOfProceeds(
                facility_krw=purpose_values["use_of_proceeds.facility_krw"],
                business_acquisition_krw=purpose_values[
                    "use_of_proceeds.business_acquisition_krw"
                ],
                operating_krw=purpose_values["use_of_proceeds.operating_krw"],
                debt_repayment_krw=purpose_values[
                    "use_of_proceeds.debt_repayment_krw"
                ],
                other_securities_acquisition_krw=purpose_values[
                    "use_of_proceeds.other_securities_acquisition_krw"
                ],
                other_krw=purpose_values["use_of_proceeds.other_krw"],
            ),
            raw_values=raw_values,
            field_presence=presence,
            sources=sources,
            warning_codes=warnings,
        )
    except ValidationError as error:
        raise NormalizationError(f"invalid CB snapshot: {error}") from error


def _required(raw: Mapping[str, object], key: str) -> object:
    if key not in raw:
        raise NormalizationError(f"missing required raw field: {key}")
    return raw[key]


def _required_text(raw: Mapping[str, object], key: str) -> str:
    value = _optional_text(_required(raw, key))
    if value is None:
        raise NormalizationError(f"raw field cannot be blank: {key}")
    return value


def _validate_corp_code(value: str) -> str:
    if re.fullmatch(r"\d{8}", value) is None:
        raise NormalizationError("corp_code must be exactly 8 digits")
    return value


def _raise_missing(key: str) -> None:
    raise NormalizationError(f"raw field cannot be blank: {key}")
