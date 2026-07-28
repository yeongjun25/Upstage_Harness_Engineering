"""Canonical, versioned SignalDART collection and analysis data contract.

This module intentionally contains assignment-frozen serialisation models.
Replay closure arrays are additionally canonicalized to tuples so their
validated membership cannot change after loading; other nested containers
remain exchange values rather than deeply immutable object graphs. Raw OpenDART
names (such as ``rcept_no``) belong at the ingestion boundary and are never
accepted by these records.
"""

from __future__ import annotations

import base64
import hashlib
import re
import unicodedata
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Sequence, TypeAlias, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationInfo,
    model_validator,
)


CorpCode = Annotated[str, StringConstraints(pattern=r"^\d{8}$", strict=True)]
SubmissionId = Annotated[str, StringConstraints(min_length=1, strict=True)]
NonBlankString = Annotated[
    str, StringConstraints(min_length=1, pattern=r".*\S.*", strict=True)
]
NonNegativeInt = Annotated[int, Field(ge=0, strict=True)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=0)]
ReportCode = Literal["11011", "11012", "11013", "11014"]
FinancialStatementDivision = Literal["CFS", "OFS"]
FinancialConcept = Literal[
    "assets_current",
    "liabilities_current",
    "equity_current",
    "liabilities_prior",
    "equity_prior",
    "operating_cash_flow_current_cumulative",
    "operating_cash_flow_prior_cumulative",
    "cash_and_cash_equivalents",
]
FinancialAmountField = Literal[
    "thstrm_amount",
    "frmtrm_amount",
    "frmtrm_q_amount",
]
FinancialPeriodRole = Literal["current", "prior"]
FinancialPeriodType = Literal["instant", "cumulative"]
ChangeDirection = Literal[
    "increase",
    "decrease",
    "delayed",
    "advanced",
    "changed",
    "appeared",
    "disappeared",
    "withdrawn",
    "cancelled",
]
ExchangeValue = JsonValue | Decimal | date

_T = TypeVar("_T")


def _freeze_array(
    value: tuple[_T, ...] | list[_T],
) -> tuple[_T, ...]:
    return tuple(value)


_ImmutableArray: TypeAlias = Annotated[
    tuple[_T, ...] | list[_T],
    AfterValidator(_freeze_array),
]


class StrictModel(BaseModel):
    """Base for all externally exchanged records."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
    )
    schema_version: Literal["1.0"] = "1.0"


class EvaluationStatus(StrEnum):
    TRIGGERED = "triggered"
    NOT_TRIGGERED = "not_triggered"
    NOT_EVALUATED = "not_evaluated"
    NOT_APPLICABLE = "not_applicable"


class ReviewPriority(StrEnum):
    INFO = "INFO"
    WATCH = "WATCH"
    REVIEW = "REVIEW"
    PRIORITY_REVIEW = "PRIORITY_REVIEW"


class DataQuality(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class EventStatus(StrEnum):
    ACTIVE = "ACTIVE"
    WITHDRAWN = "WITHDRAWN"
    CANCELLED = "CANCELLED"


class AnalysisScope(StrEnum):
    PILOT = "pilot_8_corrections"
    WATCHLIST = "watchlist_8_companies"


class AiMode(StrEnum):
    PREFER_LIVE = "prefer_live"
    OFFLINE = "offline"
    FAKE = "fake"


class CorrectionKind(StrEnum):
    NONE = "none"
    CONTENT = "content_correction"
    ATTACHMENT = "attachment_correction"
    CORRECTION = "correction"
    WITHDRAWAL = "withdrawal"


class ChangeDimension(StrEnum):
    AMOUNT = "amount"
    SCHEDULE = "schedule"
    PURPOSE = "purpose"
    MATURITY_AND_OPTIONS = "maturity_and_options"
    COUNTERPARTY = "counterparty"
    COLLATERAL = "collateral"


class RunStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"


class OcfStatus(StrEnum):
    BOTH_NEGATIVE = "both_negative"
    NOT_BOTH_NEGATIVE = "not_both_negative"
    NOT_EVALUATED = "not_evaluated"


class WarningCode(StrEnum):
    CFS_NOT_FOUND = "CFS_NOT_FOUND"
    REQUIRED_ACCOUNT_NOT_FOUND = "REQUIRED_ACCOUNT_NOT_FOUND"
    UNMATCHED_CORRECTION = "UNMATCHED_CORRECTION"
    STRUCTURED_DOCUMENT_CONFLICT = "STRUCTURED_DOCUMENT_CONFLICT"
    DOCUMENT_EXTRACTION_UNAVAILABLE = "DOCUMENT_EXTRACTION_UNAVAILABLE"
    AS_OF_FINANCIAL_NOT_FOUND = "AS_OF_FINANCIAL_NOT_FOUND"
    EQUITY_NON_POSITIVE = "EQUITY_NON_POSITIVE"
    ASSETS_NON_POSITIVE = "ASSETS_NON_POSITIVE"
    PURPOSE_SUM_MISMATCH = "PURPOSE_SUM_MISMATCH"
    UNSUPPORTED_CURRENCY = "UNSUPPORTED_CURRENCY"
    EVIDENCE_COVERAGE_MISSING = "EVIDENCE_COVERAGE_MISSING"
    AI_CACHE_INVALID = "AI_CACHE_INVALID"
    SOLAR_VALIDATION_FAILED = "SOLAR_VALIDATION_FAILED"
    DOCUMENT_BACKED_SPARSE_INPUT = "DOCUMENT_BACKED_SPARSE_INPUT"


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# D.1 collection records
class WatchlistEntry(StrictModel):
    corp_code: CorpCode
    corp_name: NonBlankString
    stock_code: str | None = None
    market: str | None = None
    test_role: NonBlankString
    active: bool
    note: str | None = None


class DisclosureSummary(StrictModel):
    submission_id: SubmissionId
    corp_code: CorpCode
    corp_name: str
    receipt_date: date
    raw_report_name: str
    normalized_type: Literal["convertible_bond_issuance_decision"]
    is_correction: bool
    correction_kind: CorrectionKind

    @model_validator(mode="after")
    def validate_correction_kind(self) -> "DisclosureSummary":
        if self.is_correction != (self.correction_kind is not CorrectionKind.NONE):
            raise ValueError(
                "is_correction must be false exactly when correction_kind is none"
            )
        return self


class PortfolioSubmissionAnchor(StrictModel):
    scope: AnalysisScope
    disclosure: DisclosureSummary
    event_id: str | None = None
    is_new: bool


class SourceLocation(StrictModel):
    source_type: str
    source_submission_id: SubmissionId | None = None
    source_path: str | None = None
    source_url: str | None = None
    raw_sha256: str | None = None
    page: NonNegativeInt | None = None
    section: str | None = None

    @model_validator(mode="after")
    def require_precise_locator(self) -> "SourceLocation":
        has_path = bool(self.source_path and self.source_path.strip())
        has_section = bool(self.section and self.section.strip())
        if not has_path and self.page is None and not has_section:
            raise ValueError("source location requires source_path, page, or section")
        return self


class ConflictCandidate(StrictModel):
    value: JsonValue
    source: SourceLocation


class StructuredDocumentConflict(StrictModel):
    field_path: str
    structured_candidate: ConflictCandidate
    document_candidate: ConflictCandidate
    status: Literal["unresolved"] = "unresolved"

    @model_validator(mode="after")
    def require_distinct_candidates(self) -> "StructuredDocumentConflict":
        if self.structured_candidate.value == self.document_candidate.value:
            raise ValueError("structured and document conflict candidates must differ")
        return self


class UseOfProceeds(StrictModel):
    facility_krw: NonNegativeInt | None = None
    business_acquisition_krw: NonNegativeInt | None = None
    operating_krw: NonNegativeInt | None = None
    debt_repayment_krw: NonNegativeInt | None = None
    other_securities_acquisition_krw: NonNegativeInt | None = None
    other_krw: NonNegativeInt | None = None


class CollateralTerms(StrictModel):
    exists: bool
    collateral_type: str | None = None
    amount_krw: NonNegativeInt | None = None
    provider: str | None = None
    beneficiary: str | None = None
    release_condition: str | None = None
    change_reason: str | None = None


F5_CANONICAL_PATHS = frozenset(
    {
        "bond_round",
        "bond_kind",
        "board_decision_date",
        "amount_krw",
        "coupon_rate_pct",
        "maturity_rate_pct",
        "payment_date",
        "maturity_date",
        "conversion_start_date",
        "conversion_end_date",
        "conversion_price_krw",
        "use_of_proceeds.facility_krw",
        "use_of_proceeds.business_acquisition_krw",
        "use_of_proceeds.operating_krw",
        "use_of_proceeds.debt_repayment_krw",
        "use_of_proceeds.other_securities_acquisition_krw",
        "use_of_proceeds.other_krw",
        "counterparty_entity",
        "counterparty_metadata",
        "repayment_method",
        "put_option",
        "call_option",
        "collateral.exists",
        "collateral.collateral_type",
        "collateral.amount_krw",
        "collateral.provider",
        "collateral.beneficiary",
        "collateral.release_condition",
        "collateral.change_reason",
        "status",
    }
)


def _path_value(snapshot: "CBSubmissionSnapshot", path: str) -> Any:
    value: Any = snapshot
    for component in path.split("."):
        if value is None:
            return None
        value = getattr(value, component)
    return value


class CBSubmissionSnapshot(StrictModel):
    submission_id: SubmissionId
    corp_code: CorpCode
    receipt_date: date
    bond_round: str | None = None
    bond_kind: str | None = None
    board_decision_date: date | None = None
    amount_krw: NonNegativeInt | None = None
    coupon_rate_pct: NonNegativeDecimal | None = None
    maturity_rate_pct: NonNegativeDecimal | None = None
    payment_date: date | None = None
    maturity_date: date | None = None
    conversion_start_date: date | None = None
    conversion_end_date: date | None = None
    conversion_price_krw: NonNegativeInt | None = None
    use_of_proceeds: UseOfProceeds = Field(default_factory=UseOfProceeds)
    counterparty_entity: str | None = None
    counterparty_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    repayment_method: str | None = None
    put_option: str | None = None
    call_option: str | None = None
    collateral: CollateralTerms | None = None
    status: EventStatus | None = None
    raw_values: dict[str, JsonValue] = Field(default_factory=dict)
    field_presence: dict[str, bool]
    sources: dict[str, SourceLocation]
    conflicts: list[StructuredDocumentConflict] = Field(default_factory=list)
    warning_codes: list[WarningCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_presence_and_sources(self) -> "CBSubmissionSnapshot":
        if set(self.field_presence) != F5_CANONICAL_PATHS:
            raise ValueError(
                "field_presence must contain exactly the canonical F5 paths"
            )
        for path, present in self.field_presence.items():
            value = _path_value(self, path)
            if not present and value not in (None, {}):
                raise ValueError(
                    f"absent field {path} must retain its empty default value"
                )
        present_paths = {
            path for path, present in self.field_presence.items() if present
        }
        conflict_paths = [conflict.field_path for conflict in self.conflicts]
        if len(conflict_paths) != len(set(conflict_paths)):
            raise ValueError(
                "a snapshot can carry at most one conflict per canonical field"
            )
        if any(path not in F5_CANONICAL_PATHS for path in conflict_paths):
            raise ValueError("conflicts must use canonical F5 field paths")
        for conflict in self.conflicts:
            path = conflict.field_path
            if not self.field_presence[path]:
                raise ValueError("a conflicted field must be present")
            if _path_value(self, path) not in (None, {}):
                raise ValueError("a conflicted field cannot carry an adopted value")
            for candidate in (
                conflict.structured_candidate,
                conflict.document_candidate,
            ):
                if (
                    candidate.source.source_submission_id != self.submission_id
                    and candidate.source.source_type != "document_ai"
                ):
                    raise ValueError(
                        "conflict candidate source_submission_id must match snapshot"
                    )
        expected_sources = present_paths - set(conflict_paths)
        if set(self.sources) != expected_sources:
            raise ValueError(
                "sources must contain exactly the adopted present canonical F5 paths"
            )
        for path, source in self.sources.items():
            if (
                source.source_submission_id != self.submission_id
                and source.source_type != "document_ai"
            ):
                raise ValueError(
                    "D2 source_submission_id must match snapshot submission_id"
                )
        if len(self.warning_codes) != len(set(self.warning_codes)):
            raise ValueError("warning_codes cannot contain duplicates")
        conflict_warning_count = self.warning_codes.count(
            WarningCode.STRUCTURED_DOCUMENT_CONFLICT
        )
        if conflict_warning_count != int(bool(self.conflicts)):
            raise ValueError(
                "STRUCTURED_DOCUMENT_CONFLICT must appear exactly when conflicts exist"
            )
        return self


class CBEvent(StrictModel):
    event_id: str
    corp_code: CorpCode
    original_submission_id: SubmissionId
    latest_submission_id: SubmissionId
    submission_ids: _ImmutableArray[SubmissionId] = Field(default_factory=tuple)
    correction_count: NonNegativeInt = 0
    status: EventStatus = EventStatus.ACTIVE
    latest_snapshot: CBSubmissionSnapshot
    snapshot_history: _ImmutableArray[CBSubmissionSnapshot] = Field(
        default_factory=tuple
    )

    @model_validator(mode="after")
    def validate_history(self) -> "CBEvent":
        if not self.snapshot_history:
            raise ValueError("snapshot_history must contain the event versions")
        snapshots = tuple(
            snapshot.submission_id for snapshot in self.snapshot_history
        )
        if len(snapshots) != len(set(snapshots)):
            raise ValueError(
                "snapshot_history cannot contain duplicate submission_id values"
            )
        if any(
            snapshot.corp_code != self.corp_code for snapshot in self.snapshot_history
        ):
            raise ValueError("snapshot_history corp_code must match event")
        if self.latest_snapshot.submission_id != self.latest_submission_id:
            raise ValueError("latest_snapshot must match latest_submission_id")
        if self.latest_snapshot != self.snapshot_history[-1]:
            raise ValueError(
                "latest_snapshot must be the final snapshot_history version"
            )
        if (
            self.original_submission_id != snapshots[0]
            or self.latest_submission_id != snapshots[-1]
        ):
            raise ValueError("event submission IDs must match snapshot history")
        if self.submission_ids != snapshots:
            raise ValueError("submission_ids must match snapshot history")
        if self.correction_count != len(snapshots) - 1:
            raise ValueError(
                "correction_count must equal snapshot_history versions minus one"
            )
        ordering = [
            (snapshot.receipt_date, snapshot.submission_id)
            for snapshot in self.snapshot_history
        ]
        if ordering != sorted(ordering) or len(ordering) != len(set(ordering)):
            raise ValueError(
                "snapshot_history must be strictly chronological by receipt_date and submission_id"
            )
        if (
            "status" in self.latest_snapshot.sources
            and self.latest_snapshot.status is not self.status
        ):
            raise ValueError("explicit latest snapshot status must match event status")
        event_submission_ids = set(self.submission_ids)
        for snapshot in self.snapshot_history:
            source_locations = [
                *snapshot.sources.values(),
                *(
                    candidate.source
                    for conflict in snapshot.conflicts
                    for candidate in (
                        conflict.structured_candidate,
                        conflict.document_candidate,
                    )
                ),
            ]
            if any(
                source.source_type == "document_ai"
                and source.source_submission_id not in event_submission_ids
                for source in source_locations
            ):
                raise ValueError(
                    "document_ai source must identify a submission in the event"
                )
        return self


def _validate_disjoint_event_membership(events: list[CBEvent], context: str) -> None:
    event_ids = [event.event_id for event in events]
    if len(event_ids) != len(set(event_ids)):
        raise ValueError(f"{context} requires unique event_id values")
    seen_submission_ids: set[str] = set()
    for event in events:
        overlap = seen_submission_ids.intersection(event.submission_ids)
        if overlap:
            raise ValueError(f"{context} requires disjoint submission_id membership")
        seen_submission_ids.update(event.submission_ids)


def _lookback_window_start(as_of: date, lookback_days: int) -> date:
    return date.fromordinal(
        max(
            date.min.toordinal(),
            as_of.toordinal() - max(1, lookback_days) + 1,
        )
    )


class EventRegistry(StrictModel):
    events: list[CBEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_events(self) -> "EventRegistry":
        _validate_disjoint_event_membership(self.events, "event registry")
        return self


class MatchResult(StrictModel):
    matched: bool
    event: CBEvent | None = None
    warning_codes: list[WarningCode] = Field(default_factory=list)
    reason: str | None = None


# D.4 financial records
class FinancialReportCandidate(StrictModel):
    corp_code: CorpCode
    receipt_date: date
    financial_submission_id: SubmissionId
    business_year: int
    report_code: ReportCode
    fs_div: FinancialStatementDivision
    raw_rows_path: str


class FinancialLineage(StrictModel):
    concept: FinancialConcept
    account_id: str | None = None
    account_nm: str | None = None
    amount_field: FinancialAmountField
    raw_value: JsonValue = None
    normalized_value: int | Decimal | str | None = None
    currency: str
    source_submission_id: SubmissionId
    source_location: SourceLocation
    report_code: ReportCode
    fs_div: FinancialStatementDivision
    period_role: FinancialPeriodRole
    period_type: FinancialPeriodType
    period_start_date: date | None
    period_end_date: date

    @model_validator(mode="after")
    def validate_concept_period_and_amount_field(self) -> "FinancialLineage":
        prior = self.concept in {
            "liabilities_prior",
            "equity_prior",
            "operating_cash_flow_prior_cumulative",
        }
        expected_role = "prior" if prior else "current"
        if self.period_role != expected_role:
            raise ValueError("financial period_role must match the canonical concept")
        cumulative = self.concept.startswith("operating_cash_flow_")
        expected_period_type = "cumulative" if cumulative else "instant"
        if self.period_type != expected_period_type:
            raise ValueError("financial period_type must match the canonical concept")
        if cumulative:
            if (
                self.period_start_date is None
                or self.period_start_date > self.period_end_date
            ):
                raise ValueError("cumulative lineage requires an ordered period range")
            expected_months = {
                "11013": 3,
                "11012": 6,
                "11014": 9,
                "11011": 12,
            }[self.report_code]
            start = self.period_start_date
            shifted_month_index = start.month - 1 + expected_months
            shifted_year = start.year + shifted_month_index // 12
            shifted_month = shifted_month_index % 12 + 1
            shifted_day = min(
                start.day,
                monthrange(shifted_year, shifted_month)[1],
            )
            expected_end = date(shifted_year, shifted_month, shifted_day) - timedelta(
                days=1
            )
            if self.period_end_date != expected_end:
                raise ValueError(
                    "cumulative period duration must match the report_code"
                )
        else:
            if self.period_start_date is not None:
                raise ValueError("instant lineage cannot carry period_start_date")
            expected_month_day = (
                (12, 31)
                if prior
                else {
                    "11013": (3, 31),
                    "11012": (6, 30),
                    "11014": (9, 30),
                    "11011": (12, 31),
                }[self.report_code]
            )
            if (
                self.period_end_date.month,
                self.period_end_date.day,
            ) != expected_month_day:
                raise ValueError(
                    "instant period end must match current report end or prior fiscal year-end"
                )

        if cumulative:
            current_field = "thstrm_amount"
            prior_field = (
                "frmtrm_amount" if self.report_code == "11011" else "frmtrm_q_amount"
            )
            expected_amount_field = prior_field if prior else current_field
        else:
            expected_amount_field = "frmtrm_amount" if prior else "thstrm_amount"
        if self.amount_field != expected_amount_field:
            raise ValueError(
                "amount_field does not match concept, role, and report_code"
            )
        return self


class FinancialSnapshot(StrictModel):
    corp_code: CorpCode
    as_of_filing_date: date
    financial_receipt_date: date
    financial_submission_id: SubmissionId
    business_year: int
    report_code: ReportCode
    fs_div: FinancialStatementDivision
    currency: str | None = None
    assets_current: int | None = None
    liabilities_current: int | None = None
    equity_current: int | None = None
    liabilities_prior: int | None = None
    equity_prior: int | None = None
    operating_cash_flow_current_cumulative: int | None = None
    operating_cash_flow_prior_cumulative: int | None = None
    cash_and_cash_equivalents: int | None = None
    lineage: list[FinancialLineage] = Field(default_factory=list)
    warnings: list[WarningCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def prevent_future_financial_data(self) -> "FinancialSnapshot":
        if self.financial_receipt_date > self.as_of_filing_date:
            raise ValueError("financial_receipt_date cannot be after as_of_filing_date")
        if self.lineage and self.currency is None:
            raise ValueError(
                "financial snapshot currency is required when lineage exists"
            )
        lineage_concepts = [lineage.concept for lineage in self.lineage]
        if len(lineage_concepts) != len(set(lineage_concepts)):
            raise ValueError("financial lineage cannot duplicate canonical concepts")
        for lineage in self.lineage:
            if lineage.source_submission_id != self.financial_submission_id:
                raise ValueError("financial lineage submission must match snapshot")
            if (
                lineage.source_location.source_submission_id
                != self.financial_submission_id
            ):
                raise ValueError(
                    "financial source location must match snapshot submission"
                )
            if lineage.report_code != self.report_code or lineage.fs_div != self.fs_div:
                raise ValueError(
                    "financial lineage report_code and fs_div must match snapshot"
                )
            if lineage.currency != self.currency:
                raise ValueError("financial lineage currency must match snapshot")
            if lineage.period_end_date > self.financial_receipt_date:
                raise ValueError(
                    "financial lineage period_end_date cannot be after financial_receipt_date"
                )
            expected_year = (
                self.business_year - 1
                if lineage.period_role == "prior"
                else self.business_year
            )
            if lineage.period_end_date.year != expected_year:
                raise ValueError(
                    "financial lineage period year must match business_year role"
                )
        financial_values = {
            "assets_current": self.assets_current,
            "liabilities_current": self.liabilities_current,
            "equity_current": self.equity_current,
            "liabilities_prior": self.liabilities_prior,
            "equity_prior": self.equity_prior,
            "operating_cash_flow_current_cumulative": self.operating_cash_flow_current_cumulative,
            "operating_cash_flow_prior_cumulative": self.operating_cash_flow_prior_cumulative,
            "cash_and_cash_equivalents": self.cash_and_cash_equivalents,
        }
        for concept, value in financial_values.items():
            if value is None:
                continue
            matching = [
                lineage for lineage in self.lineage if lineage.concept == concept
            ]
            if len(matching) != 1:
                raise ValueError(
                    f"financial value {concept} requires exactly one matching lineage"
                )
            lineage = matching[0]
            if (
                lineage.source_submission_id != self.financial_submission_id
                or lineage.normalized_value != value
            ):
                raise ValueError(
                    f"financial lineage for {concept} must match submission and value"
                )
        current_ocf = next(
            (
                lineage
                for lineage in self.lineage
                if lineage.concept == "operating_cash_flow_current_cumulative"
            ),
            None,
        )
        prior_ocf = next(
            (
                lineage
                for lineage in self.lineage
                if lineage.concept == "operating_cash_flow_prior_cumulative"
            ),
            None,
        )
        if (
            self.operating_cash_flow_current_cumulative is not None
            and self.operating_cash_flow_prior_cumulative is not None
            and current_ocf is not None
            and prior_ocf is not None
        ):
            assert current_ocf.period_start_date is not None
            assert prior_ocf.period_start_date is not None
            current_boundaries = (
                current_ocf.period_start_date.month,
                current_ocf.period_start_date.day,
                current_ocf.period_end_date.month,
                current_ocf.period_end_date.day,
                current_ocf.period_end_date.year - current_ocf.period_start_date.year,
                current_ocf.period_type,
            )
            prior_boundaries = (
                prior_ocf.period_start_date.month,
                prior_ocf.period_start_date.day,
                prior_ocf.period_end_date.month,
                prior_ocf.period_end_date.day,
                prior_ocf.period_end_date.year - prior_ocf.period_start_date.year,
                prior_ocf.period_type,
            )
            if current_boundaries != prior_boundaries:
                raise ValueError(
                    "current and prior OCF must use matching cumulative periods"
                )
        return self


# D.6 correction vector
CANONICAL_CHANGE_DIMENSIONS: dict[str, ChangeDimension] = {
    "amount_krw": ChangeDimension.AMOUNT,
    "payment_date": ChangeDimension.SCHEDULE,
    "board_decision_date": ChangeDimension.SCHEDULE,
    "use_of_proceeds.facility_krw": ChangeDimension.PURPOSE,
    "use_of_proceeds.business_acquisition_krw": ChangeDimension.PURPOSE,
    "use_of_proceeds.operating_krw": ChangeDimension.PURPOSE,
    "use_of_proceeds.debt_repayment_krw": ChangeDimension.PURPOSE,
    "use_of_proceeds.other_securities_acquisition_krw": ChangeDimension.PURPOSE,
    "use_of_proceeds.other_krw": ChangeDimension.PURPOSE,
    "bond_kind": ChangeDimension.MATURITY_AND_OPTIONS,
    "coupon_rate_pct": ChangeDimension.MATURITY_AND_OPTIONS,
    "maturity_rate_pct": ChangeDimension.MATURITY_AND_OPTIONS,
    "maturity_date": ChangeDimension.MATURITY_AND_OPTIONS,
    "conversion_start_date": ChangeDimension.MATURITY_AND_OPTIONS,
    "conversion_end_date": ChangeDimension.MATURITY_AND_OPTIONS,
    "conversion_price_krw": ChangeDimension.MATURITY_AND_OPTIONS,
    "repayment_method": ChangeDimension.MATURITY_AND_OPTIONS,
    "put_option": ChangeDimension.MATURITY_AND_OPTIONS,
    "call_option": ChangeDimension.MATURITY_AND_OPTIONS,
    "status": ChangeDimension.MATURITY_AND_OPTIONS,
    "counterparty_entity": ChangeDimension.COUNTERPARTY,
    "counterparty_metadata": ChangeDimension.COUNTERPARTY,
    "collateral.exists": ChangeDimension.COLLATERAL,
    "collateral.collateral_type": ChangeDimension.COLLATERAL,
    "collateral.amount_krw": ChangeDimension.COLLATERAL,
    "collateral.provider": ChangeDimension.COLLATERAL,
    "collateral.beneficiary": ChangeDimension.COLLATERAL,
    "collateral.release_condition": ChangeDimension.COLLATERAL,
    "collateral.change_reason": ChangeDimension.COLLATERAL,
}
DATE_CHANGE_FIELDS = frozenset(
    {
        "payment_date",
        "board_decision_date",
        "maturity_date",
        "conversion_start_date",
        "conversion_end_date",
    }
)
NUMERIC_CHANGE_FIELDS = frozenset(
    {
        "amount_krw",
        "coupon_rate_pct",
        "maturity_rate_pct",
        "conversion_price_krw",
        "use_of_proceeds.facility_krw",
        "use_of_proceeds.business_acquisition_krw",
        "use_of_proceeds.operating_krw",
        "use_of_proceeds.debt_repayment_krw",
        "use_of_proceeds.other_securities_acquisition_krw",
        "use_of_proceeds.other_krw",
        "collateral.amount_krw",
    }
)


def _change_dimension_for_field(field: str) -> ChangeDimension | None:
    if field.startswith("counterparty_metadata."):
        return ChangeDimension.COUNTERPARTY
    return CANONICAL_CHANGE_DIMENSIONS.get(field)


class FieldChange(StrictModel):
    dimension: ChangeDimension
    field: str
    before: ExchangeValue = None
    after: ExchangeValue = None
    direction: ChangeDirection | None = None
    delta_days: int | None = None
    absolute_change_krw: NonNegativeInt | None = None
    relative_change_pct: Decimal | None = None
    material: bool = False
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_canonical_change(self) -> "FieldChange":
        expected_dimension = _change_dimension_for_field(self.field)
        if expected_dimension is None:
            raise ValueError("FieldChange.field must be a canonical change path")
        if self.dimension is not expected_dimension:
            raise ValueError(
                "FieldChange.dimension must match the canonical field path"
            )
        if self.before == self.after:
            raise ValueError("FieldChange requires different before and after values")

        before_date = self.before if isinstance(self.before, date) else None
        after_date = self.after if isinstance(self.after, date) else None
        if self.field in DATE_CHANGE_FIELDS:
            if before_date is None and isinstance(self.before, str):
                try:
                    before_date = date.fromisoformat(self.before)
                except ValueError:
                    pass
            if after_date is None and isinstance(self.after, str):
                try:
                    after_date = date.fromisoformat(self.after)
                except ValueError:
                    pass
            if before_date is not None and after_date is not None:
                delta_days = (after_date - before_date).days
                expected_direction = "delayed" if delta_days > 0 else "advanced"
                if self.direction is not None and self.direction != expected_direction:
                    raise ValueError(
                        "date change direction contradicts before and after"
                    )
                if self.delta_days is not None and self.delta_days != delta_days:
                    raise ValueError("delta_days must equal after minus before")
            elif self.before is None and after_date is not None:
                if self.direction is not None and self.direction != "appeared":
                    raise ValueError("one-sided date appearance requires appeared")
            elif before_date is not None and self.after is None:
                if self.direction is not None and self.direction != "disappeared":
                    raise ValueError("one-sided date removal requires disappeared")
            return self

        before_number = (
            self.before
            if isinstance(self.before, (int, float, Decimal))
            and not isinstance(self.before, bool)
            else None
        )
        after_number = (
            self.after
            if isinstance(self.after, (int, float, Decimal))
            and not isinstance(self.after, bool)
            else None
        )
        if self.field in NUMERIC_CHANGE_FIELDS:
            if before_number is None and isinstance(self.before, str):
                try:
                    before_number = Decimal(self.before)
                except ArithmeticError:
                    pass
            if after_number is None and isinstance(self.after, str):
                try:
                    after_number = Decimal(self.after)
                except ArithmeticError:
                    pass
            if isinstance(before_number, Decimal) and not before_number.is_finite():
                raise ValueError("numeric change values must be finite")
            if isinstance(after_number, Decimal) and not after_number.is_finite():
                raise ValueError("numeric change values must be finite")
            if self.before is None and after_number is not None:
                if self.direction is not None and self.direction != "appeared":
                    raise ValueError("one-sided numeric appearance requires appeared")
                return self
            if before_number is not None and self.after is None:
                if self.direction is not None and self.direction != "disappeared":
                    raise ValueError("one-sided numeric removal requires disappeared")
                return self
        if before_number is None or after_number is None:
            return self
        if before_number == after_number:
            raise ValueError("FieldChange requires different numeric values")
        expected_direction = "increase" if after_number > before_number else "decrease"
        if self.direction is not None and self.direction != expected_direction:
            raise ValueError("numeric change direction contradicts before and after")
        return self


class DimensionFlags(StrictModel):
    amount: bool = False
    schedule: bool = False
    purpose: bool = False
    maturity_and_options: bool = False
    counterparty: bool = False
    collateral: bool = False

    def active_dimensions(self) -> set[ChangeDimension]:
        return {
            dimension for dimension in ChangeDimension if getattr(self, dimension.value)
        }


class CorrectionChangeVector(StrictModel):
    event_id: str
    from_submission_id: SubmissionId
    to_submission_id: SubmissionId
    changes: list[FieldChange] = Field(default_factory=list)
    incomplete_comparison_fields: list[str] = Field(default_factory=list)
    dimension_flags: DimensionFlags = Field(default_factory=DimensionFlags)
    counterparty_metadata_changed: bool = False
    changed_dimension_count: NonNegativeInt = 0
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def derive_missing_flags(cls, value: Any) -> Any:
        """Derive convenience fields when a producer provides detailed changes only."""
        if not isinstance(value, dict):
            return value
        changes = value.get("changes", [])
        dimensions = set()
        metadata_changed = False
        for change in changes:
            if isinstance(change, FieldChange):
                dimension, field = change.dimension.value, change.field
            elif isinstance(change, dict) and change.get("dimension") is not None:
                dimension, field = change["dimension"], change.get("field", "")
            else:
                continue
            is_metadata = dimension == ChangeDimension.COUNTERPARTY.value and (
                field == "counterparty_metadata"
                or field.startswith("counterparty_metadata.")
            )
            metadata_changed = metadata_changed or is_metadata
            if not is_metadata:
                dimensions.add(dimension)
        result = dict(value)
        if "dimension_flags" not in result:
            result["dimension_flags"] = {
                dimension.value: dimension.value in dimensions
                for dimension in ChangeDimension
            }
        if "changed_dimension_count" not in result:
            result["changed_dimension_count"] = len(dimensions)
        if "counterparty_metadata_changed" not in result:
            result["counterparty_metadata_changed"] = metadata_changed
        return result

    @model_validator(mode="after")
    def validate_derived_flags(self) -> "CorrectionChangeVector":
        if self.incomplete_comparison_fields != sorted(
            set(self.incomplete_comparison_fields)
        ):
            raise ValueError("incomplete_comparison_fields must be sorted and unique")
        if any(
            field not in CANONICAL_CHANGE_DIMENSIONS
            for field in self.incomplete_comparison_fields
        ):
            raise ValueError(
                "incomplete_comparison_fields must use canonical comparison paths"
            )
        metadata_changes = [
            change
            for change in self.changes
            if change.dimension is ChangeDimension.COUNTERPARTY
            and (
                change.field == "counterparty_metadata"
                or change.field.startswith("counterparty_metadata.")
            )
        ]
        dimensions = {
            change.dimension
            for change in self.changes
            if not (
                change.dimension is ChangeDimension.COUNTERPARTY
                and (
                    change.field == "counterparty_metadata"
                    or change.field.startswith("counterparty_metadata.")
                )
            )
        }
        if self.dimension_flags.active_dimensions() != dimensions:
            raise ValueError("dimension_flags must be derived from changes")
        if self.changed_dimension_count != len(dimensions):
            raise ValueError("changed_dimension_count must equal active dimensions")
        if self.counterparty_metadata_changed != bool(metadata_changes):
            raise ValueError(
                "counterparty_metadata_changed must match metadata-only changes"
            )
        return self


# D.5 analysis records
class SignalEvaluation(StrictModel):
    code: Literal["F1", "F2", "F3", "F4", "F5"]
    name: str | None = None
    evaluation_status: EvaluationStatus
    value: ExchangeValue = None
    threshold: ExchangeValue = None
    formula: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class AnalysisContext(StrictModel):
    run_id: str
    scope: AnalysisScope
    corp_name: NonBlankString
    event: CBEvent
    current_snapshot: CBSubmissionSnapshot
    previous_snapshot: CBSubmissionSnapshot | None = None
    financial_snapshot: FinancialSnapshot | None = None
    recent_event_count: NonNegativeInt = 0
    recent_events: list[CBEvent] = Field(default_factory=list)
    recent_event_lookback_days: Literal[365] = 365
    f1_history_complete: bool = False
    change_vector: CorrectionChangeVector | None = None
    warning_codes: list[WarningCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_event_versions(self) -> "AnalysisContext":
        if self.current_snapshot != self.event.latest_snapshot:
            raise ValueError("current_snapshot must equal the event latest snapshot")
        if (
            self.financial_snapshot is not None
            and self.financial_snapshot.corp_code != self.event.corp_code
        ):
            raise ValueError("financial_snapshot corp_code must match event")
        if (
            self.financial_snapshot is not None
            and self.financial_snapshot.as_of_filing_date
            != self.current_snapshot.receipt_date
        ):
            raise ValueError(
                "financial_snapshot as_of_filing_date must match current filing"
            )
        if any(event.corp_code != self.event.corp_code for event in self.recent_events):
            raise ValueError("recent_events corp_code must match event")
        if self.f1_history_complete:
            window_start = _lookback_window_start(
                self.current_snapshot.receipt_date,
                self.recent_event_lookback_days,
            )
            current_events = [
                event
                for event in self.recent_events
                if event.event_id == self.event.event_id
            ]
            current_in_window = (
                self.event.snapshot_history[0].receipt_date
                >= window_start
            )
            if (
                len(current_events) != int(current_in_window)
                or current_events
                and current_events[0] != self.event
            ):
                raise ValueError(
                    "complete F1 history must include the current event "
                    "exactly when its original filing is in-window"
                )
            _validate_disjoint_event_membership(
                self.recent_events, "complete F1 history"
            )
            if any(
                event.snapshot_history[0].receipt_date < window_start
                or event.snapshot_history[0].receipt_date
                > self.current_snapshot.receipt_date
                for event in self.recent_events
            ):
                raise ValueError(
                    "complete F1 history must contain only in-window events"
                )
            if self.recent_event_count != len(self.recent_events):
                raise ValueError("complete F1 history count must match recent_events")
        if self.event.correction_count == 0:
            if self.previous_snapshot is not None or self.change_vector is not None:
                raise ValueError(
                    "original filings cannot have previous snapshot or vector"
                )
            return self
        expected_previous = self.event.snapshot_history[-2]
        if self.previous_snapshot != expected_previous:
            raise ValueError(
                "previous_snapshot must be the immediately preceding version"
            )
        if self.change_vector is None:
            raise ValueError("corrected events require a change_vector")
        if (
            self.change_vector.event_id != self.event.event_id
            or self.change_vector.from_submission_id != expected_previous.submission_id
            or self.change_vector.to_submission_id
            != self.current_snapshot.submission_id
        ):
            raise ValueError(
                "change_vector IDs must match event, previous, and current"
            )
        return self


class AnalysisResult(StrictModel):
    event_id: str
    scope: AnalysisScope
    corp_code: CorpCode
    corp_name: str
    latest_submission_id: SubmissionId
    filing_date: date
    review_priority: ReviewPriority
    data_quality: DataQuality
    signals: list[SignalEvaluation] = Field(default_factory=list)
    warning_codes: list[WarningCode] = Field(default_factory=list)
    financing_amount_krw: NonNegativeInt | None = None
    financing_to_assets_pct: Decimal | None = None
    cb_events_365d: NonNegativeInt | None = None
    ocf_status: OcfStatus = OcfStatus.NOT_EVALUATED
    debt_ratio_change_pp: Decimal | None = None
    correction_count: NonNegativeInt = 0
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_signal_identity_and_f5_applicability(self) -> "AnalysisResult":
        signal_codes = [signal.code for signal in self.signals]
        if len(signal_codes) != len(set(signal_codes)):
            raise ValueError("signals cannot contain duplicate codes")
        f5 = next((signal for signal in self.signals if signal.code == "F5"), None)
        if f5 is not None:
            if (
                self.correction_count == 0
                and f5.evaluation_status is not EvaluationStatus.NOT_APPLICABLE
            ):
                raise ValueError("original filing F5 must be not_applicable")
            if (
                self.correction_count > 0
                and f5.evaluation_status is EvaluationStatus.NOT_APPLICABLE
            ):
                raise ValueError("corrected filing F5 cannot be not_applicable")
        return self


# D.7/D.8 portfolio records
class EvidenceRecord(StrictModel):
    evidence_id: str
    run_id: str
    corp_code: CorpCode | None = None
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    claim_code: str
    stage: str | None = None
    evidence_phase: Literal["source", "calculation"]
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    raw_value: ExchangeValue = None
    normalized_value: ExchangeValue = None
    unit: str | None = None
    formula: str | None = None
    result: ExchangeValue = None
    source_location: SourceLocation | None = None
    confidence: ConfidenceLevel | None = None
    parent_evidence_ids: list[str] = Field(default_factory=list)


class PortfolioMetric(StrictModel):
    run_id: str
    scope: AnalysisScope
    metric_code: str
    dimension: ChangeDimension | None = None
    count: NonNegativeInt | None = None
    denominator: NonNegativeInt | None = None
    rate_pct: Decimal | None = None
    event_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    notes: str | None = None


class PortfolioAnalysis(StrictModel):
    run_id: str
    scope: AnalysisScope
    company_count: NonNegativeInt
    query_start_date: date
    query_end_date: date
    submission_count: NonNegativeInt | None = None
    event_count: NonNegativeInt | None = None
    correction_submission_count: NonNegativeInt | None = None
    events_with_correction: NonNegativeInt | None = None
    compound_change_event_count: NonNegativeInt | None = None
    metrics: list[PortfolioMetric] = Field(default_factory=list)
    representative_event_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_scope_dates_and_metrics(self) -> "PortfolioAnalysis":
        if self.query_start_date > self.query_end_date:
            raise ValueError("query_start_date cannot be after query_end_date")
        metric_identities: list[tuple[str, ChangeDimension | None]] = []
        for metric in self.metrics:
            if metric.run_id != self.run_id or metric.scope is not self.scope:
                raise ValueError("nested metrics must match parent run_id and scope")
            metric_identities.append((metric.metric_code, metric.dimension))
        if len(metric_identities) != len(set(metric_identities)):
            raise ValueError("portfolio metric code/dimension identity must be unique")
        return self


class RunFailure(StrictModel):
    corp_code: CorpCode
    submission_id: SubmissionId
    pipeline_step: Literal[
        "submission_processing",
        "dependency_resolution",
        "final_analysis",
    ]
    error_code: Annotated[
        str,
        StringConstraints(
            min_length=1,
            max_length=64,
            pattern=r"^[A-Z][A-Z0-9_]*$",
            strict=True,
        ),
    ]


class RunLog(StrictModel):
    run_id: str
    mode: Literal["replay"]
    case_id: str
    stage: str
    started_at: datetime
    finished_at: datetime | None = None
    run_status: RunStatus
    watchlist_count: NonNegativeInt = 0
    new_submissions_found: NonNegativeInt = 0
    events_processed: NonNegativeInt = 0
    duplicate_submissions_skipped: NonNegativeInt = 0
    companies_succeeded: NonNegativeInt = 0
    companies_partial: NonNegativeInt = 0
    companies_failed: NonNegativeInt = 0
    document_ai_fallback_count: NonNegativeInt = 0
    llm_fallback_count: NonNegativeInt = 0
    portfolio_metrics_generated: bool = False
    analysis_findings_generated: bool = False
    warnings: list[WarningCode] = Field(default_factory=list)
    failures: list[RunFailure] = Field(default_factory=list)
    output_path: str | None = None


# Assignment-frozen handoff validation boundary: D.1 + D.3/D.2 history + optional D.4.
class AnalysisInputBundle(StrictModel):
    disclosure: DisclosureSummary
    event: CBEvent
    financial_snapshot: FinancialSnapshot | None = None
    recent_events: list[CBEvent] = Field(default_factory=list)
    recent_event_lookback_days: Literal[365] = 365
    f1_history_complete: bool

    @model_validator(mode="after")
    def validate_corporation_and_submission_identity(self) -> "AnalysisInputBundle":
        corp_code = self.disclosure.corp_code
        if self.event.corp_code != corp_code:
            raise ValueError("event corp_code must match disclosure")
        if self.disclosure.submission_id != self.event.latest_submission_id:
            raise ValueError(
                "disclosure submission_id must match latest event submission"
            )
        if self.disclosure.receipt_date != self.event.latest_snapshot.receipt_date:
            raise ValueError(
                "disclosure receipt_date must match latest snapshot receipt_date"
            )
        event_is_correction = self.event.correction_count > 0
        if self.disclosure.is_correction != event_is_correction:
            raise ValueError("disclosure correction metadata must match event history")
        if self.disclosure.correction_kind is CorrectionKind.WITHDRAWAL:
            if self.event.status is not EventStatus.WITHDRAWN:
                raise ValueError(
                    "withdrawal disclosure requires WITHDRAWN event status"
                )
            if (
                "status" in self.event.latest_snapshot.sources
                and self.event.latest_snapshot.status is not self.event.status
            ):
                raise ValueError(
                    "explicit withdrawal snapshot status must match event status"
                )
        if (
            self.financial_snapshot is not None
            and self.financial_snapshot.corp_code != corp_code
        ):
            raise ValueError("financial_snapshot corp_code must match disclosure")
        if (
            self.financial_snapshot is not None
            and self.financial_snapshot.as_of_filing_date
            != self.disclosure.receipt_date
        ):
            raise ValueError(
                "financial_snapshot as_of_filing_date must match disclosure receipt_date"
            )
        if any(event.corp_code != corp_code for event in self.recent_events):
            raise ValueError("recent_events corp_code must match disclosure")
        if self.f1_history_complete:
            window_start = _lookback_window_start(
                self.disclosure.receipt_date,
                self.recent_event_lookback_days,
            )
            current_events = [
                event
                for event in self.recent_events
                if event.event_id == self.event.event_id
            ]
            current_in_window = (
                self.event.snapshot_history[0].receipt_date
                >= window_start
            )
            if (
                len(current_events) != int(current_in_window)
                or current_events
                and current_events[0] != self.event
            ):
                raise ValueError(
                    "complete F1 history must include the current event "
                    "exactly when its original filing is in-window"
                )
            _validate_disjoint_event_membership(
                self.recent_events, "complete F1 history"
            )
            if any(
                event.snapshot_history[0].receipt_date < window_start
                or event.snapshot_history[0].receipt_date > self.disclosure.receipt_date
                for event in self.recent_events
            ):
                raise ValueError(
                    "complete F1 history must contain only in-window events"
                )
        return self


# Task-local interface records.  They live here so every stage imports one contract.
class ProjectSettings(StrictModel):
    name: Literal["SignalDART"]
    timezone: Literal["Asia/Seoul"]


class ExecutionSettings(StrictModel):
    mode: Literal["replay"]
    continue_on_company_error: bool
    save_state_only_after_output_validation: bool


class MonitoringSettings(StrictModel):
    watchlist_path: str
    required_active_company_count: NonNegativeInt
    target_filing_type: Literal["convertible_bond_issuance_decision"]
    target_report_keyword: Literal["전환사채권발행결정"]
    recent_event_lookback_days: Literal[365]
    correction_candidate_lookback_days: NonNegativeInt


class FinancialSettings(StrictModel):
    prefer_consolidated: bool
    allow_separate_fallback: bool
    require_same_fs_div_for_comparison: bool
    prevent_future_information_leakage: bool


class SignalConfig(StrictModel):
    f1_repeated_cb_event_count: Literal[2]
    f2_financing_to_assets_pct: NonNegativeDecimal
    f4_debt_ratio_increase_pp: NonNegativeDecimal
    f5_payment_date_abs_change_days: NonNegativeInt
    f5_amount_change_pct: NonNegativeDecimal
    f5_amount_change_krw: NonNegativeInt
    f5_purpose_reallocation_pct: NonNegativeDecimal
    f5_detect_maturity_change: bool
    f5_detect_conversion_period_change: bool
    f5_detect_option_change: bool
    f5_detect_collateral_change: bool
    f5_detect_counterparty_entity_change: bool
    f5_detect_withdrawal_or_cancellation: bool


class OpenDartSettings(StrictModel):
    retry_count: NonNegativeInt
    timeout_seconds: NonNegativeInt
    save_raw_responses: bool


class DocumentAiSettings(StrictModel):
    mode: Literal["prefer_live", "offline", "fake"]
    extraction_schema_version: Literal["1.0"]
    adapter_version: Literal["upstage-document-parse-v2"]
    require_source_location: bool
    fail_open_with_warning: bool


class SolarSettings(StrictModel):
    mode: Literal["prefer_live", "offline", "fake"]
    model: Literal["solar-open-2"]
    prompt_version: Literal["1.0"]
    adapter_version: Literal["harness-solar-open-2-v1"]
    grounded_only: bool
    fallback_to_deterministic_template: bool


class AnalysisSettings(StrictModel):
    keep_pilot_and_watchlist_scopes_separate: bool
    zero_denominator_rate_as_null: bool


class OutputSettings(StrictModel):
    root_dir: str


class ReplaySettings(StrictModel):
    cases_root: str
    state_root: str
    allow_state_reset: bool


class AppSettings(StrictModel):
    project: ProjectSettings
    execution: ExecutionSettings
    monitoring: MonitoringSettings
    financials: FinancialSettings
    signals: SignalConfig
    open_dart: OpenDartSettings
    document_ai: DocumentAiSettings
    solar: SolarSettings
    analysis: AnalysisSettings
    outputs: OutputSettings
    replay: ReplaySettings


class AccountMapping(StrictModel):
    concept: str
    account_ids: list[str] = Field(default_factory=list)
    account_names: list[str] = Field(default_factory=list)


class ManifestFile(StrictModel):
    path: str
    sha256: str


class ReplayRuntimeArtifact(StrictModel):
    """Immutable secondary Replay input retained after checksum verification."""

    model_config = ConfigDict(
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )

    relative_path: str
    sha256: str
    data: bytes
    role: Literal["financial_row", "document", "preseeded_ai_cache"]
    namespace: Literal["document_ai", "solar"] | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_canonical_base64url_json(
        cls,
        value: Any,
        info: ValidationInfo,
    ) -> Any:
        """Reject alternate byte spellings before Pydantic decodes JSON.

        The exchange contract has one canonical representation: padded,
        URL-safe Base64 exactly as emitted by ``urlsafe_b64encode``.  Accepting
        standard Base64 or non-canonical padding would let identical bytes have
        multiple signed/checksummed JSON identities.
        """
        if info.mode != "json":
            return value
        if not isinstance(value, dict):
            return value
        encoded = value.get("data")
        if not isinstance(encoded, str):
            return value
        try:
            decoded = base64.b64decode(
                encoded.encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except (UnicodeEncodeError, ValueError) as exc:
            raise ValueError("runtime artifact data must be canonical base64url") from exc
        canonical = base64.urlsafe_b64encode(decoded).decode("ascii")
        if encoded != canonical:
            raise ValueError("runtime artifact data must be canonical base64url")
        decoded_value = dict(value)
        decoded_value["data"] = decoded
        return decoded_value

    @model_validator(mode="after")
    def validate_path_digest_and_role(self) -> "ReplayRuntimeArtifact":
        raw = self.relative_path
        raw_parts = raw.split("/")
        if (
            not raw
            or "\x00" in raw
            or "\\" in raw
            or raw.startswith("/")
            or re.match(r"^[A-Za-z]:", raw)
            or any(part in {"", ".", ".."} for part in raw_parts)
            or any(
                unicodedata.normalize("NFKC", part).strip(" .").casefold()
                == "expected.yaml"
                for part in raw_parts
            )
        ):
            raise ValueError("runtime artifact path must be a safe relative POSIX path")
        relative = PurePosixPath(raw)
        if relative.is_absolute() or relative.as_posix() != raw:
            raise ValueError("runtime artifact path must be canonical and relative")
        if re.fullmatch(r"[0-9a-f]{64}", self.sha256) is None:
            raise ValueError("runtime artifact sha256 must be lowercase 64-hex")
        if hashlib.sha256(self.data).hexdigest() != self.sha256:
            raise ValueError("runtime artifact bytes do not match sha256")

        parts = relative.parts
        if self.role == "financial_row":
            valid_role_path = len(parts) >= 2 and parts[0] == "financial_rows"
            valid_namespace = self.namespace is None
        elif self.role == "document":
            valid_role_path = len(parts) >= 2 and parts[0] == "documents"
            valid_namespace = self.namespace is None
        else:
            valid_role_path = (
                len(parts) == 3
                and parts[0] == "ai_cache"
                and parts[1] == self.namespace
                and parts[2].endswith(".json")
                and re.fullmatch(r"[0-9a-f]{64}", parts[2][:-5]) is not None
            )
            valid_namespace = self.namespace in {"document_ai", "solar"}
        if not valid_role_path or not valid_namespace:
            raise ValueError("runtime artifact role/namespace does not match its path")
        return self


class ReplayCorrectionLink(StrictModel):
    original_submission_id: SubmissionId
    correction_submission_ids: _ImmutableArray[SubmissionId]

    @model_validator(mode="after")
    def validate_link_identity(self) -> "ReplayCorrectionLink":
        if not self.correction_submission_ids:
            raise ValueError("correction link requires at least one correction")
        if len(self.correction_submission_ids) != len(
            set(self.correction_submission_ids)
        ):
            raise ValueError(
                "correction link submission IDs cannot contain duplicates"
            )
        if self.original_submission_id in self.correction_submission_ids:
            raise ValueError(
                "correction link original cannot also be a correction"
            )
        return self


class ReplayStage(StrictModel):
    name: str
    as_of_datetime: datetime
    visible_submission_ids: _ImmutableArray[SubmissionId] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_stage_visibility(self) -> "ReplayStage":
        if (
            self.as_of_datetime.tzinfo is None
            or self.as_of_datetime.utcoffset() is None
        ):
            raise ValueError("ReplayStage.as_of_datetime must be timezone-aware")
        if len(self.visible_submission_ids) != len(set(self.visible_submission_ids)):
            raise ValueError("visible_submission_ids cannot contain duplicates")
        return self


class ReplayManifest(StrictModel):
    case_id: str
    timezone: str
    scope: AnalysisScope
    watchlist_path: str
    document_backed_submission_ids: _ImmutableArray[SubmissionId] = Field(
        default_factory=tuple
    )
    correction_links: _ImmutableArray[ReplayCorrectionLink] = Field(
        default_factory=tuple
    )
    stages: _ImmutableArray[ReplayStage] = Field(default_factory=tuple)
    files: _ImmutableArray[ManifestFile] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_ordered_cumulative_stages(self) -> "ReplayManifest":
        names = [stage.name for stage in self.stages]
        if len(names) != len(set(names)):
            raise ValueError("Replay stage names must be unique")
        for previous, current in zip(self.stages, self.stages[1:]):
            if current.as_of_datetime <= previous.as_of_datetime:
                raise ValueError("Replay stages must be strictly chronological")
            if not set(previous.visible_submission_ids).issubset(
                current.visible_submission_ids
            ):
                raise ValueError("Replay visible submission IDs must be cumulative")
        _validate_replay_declarations(
            self.document_backed_submission_ids,
            self.correction_links,
            self.stages,
        )
        return self


def _validate_replay_declarations(
    document_backed_submission_ids: Sequence[str],
    correction_links: Sequence[ReplayCorrectionLink],
    stages: Sequence[ReplayStage],
) -> None:
    if len(document_backed_submission_ids) != len(
        set(document_backed_submission_ids)
    ):
        raise ValueError(
            "document-backed submission IDs cannot contain duplicates"
        )
    final_visible = (
        set(stages[-1].visible_submission_ids) if stages else set()
    )
    if not set(document_backed_submission_ids).issubset(final_visible):
        raise ValueError(
            "document-backed submissions must be final-stage visible"
        )
    originals = [link.original_submission_id for link in correction_links]
    corrections = [
        submission_id
        for link in correction_links
        for submission_id in link.correction_submission_ids
    ]
    if len(originals) != len(set(originals)):
        raise ValueError("one original can have only one correction link")
    if len(corrections) != len(set(corrections)):
        raise ValueError("one correction cannot appear in two links")
    if set(originals).intersection(corrections):
        raise ValueError("linked originals cannot be used as corrections")
    if not set(originals).union(corrections).issubset(final_visible):
        raise ValueError("correction links must be final-stage visible")

    first_visible: dict[str, int] = {}
    for index, stage in enumerate(stages):
        for submission_id in stage.visible_submission_ids:
            first_visible.setdefault(submission_id, index)
    for link in correction_links:
        original_stage = first_visible[link.original_submission_id]
        if any(
            first_visible[correction] < original_stage
            for correction in link.correction_submission_ids
        ):
            raise ValueError(
                "linked original must appear no later than its corrections"
            )


class ReplayBundle(StrictModel):
    case_id: str
    scope: AnalysisScope
    manifest: ReplayManifest
    stage: ReplayStage
    disclosures: _ImmutableArray[DisclosureSummary] = Field(default_factory=tuple)
    cb_records: _ImmutableArray[CBSubmissionSnapshot] = Field(default_factory=tuple)
    financial_candidates: _ImmutableArray[FinancialReportCandidate] = Field(
        default_factory=tuple
    )
    history_events: _ImmutableArray[CBEvent] = Field(default_factory=tuple)
    documents_dir: str
    ai_cache_dir: str
    runtime_artifacts: _ImmutableArray[ReplayRuntimeArtifact] = Field(
        default_factory=tuple
    )

    def runtime_artifact(self, relative_path: str) -> ReplayRuntimeArtifact:
        """Return one exact manifest-keyed immutable artifact without path lookup."""
        for artifact in self.runtime_artifacts:
            if artifact.relative_path == relative_path:
                return artifact
        raise KeyError(f"runtime artifact is not loaded: {relative_path}")

    def artifact_bytes(self, relative_path: str) -> bytes:
        """Return checksum-verified bytes for one exact secondary artifact key."""
        return self.runtime_artifact(relative_path).data

    @model_validator(mode="after")
    def validate_manifest_context_and_visibility(self) -> "ReplayBundle":
        if self.case_id != self.manifest.case_id:
            raise ValueError("ReplayBundle case_id must match manifest")
        if self.scope is not self.manifest.scope:
            raise ValueError("ReplayBundle scope must match manifest")
        manifest_stages = {
            manifest_stage.name: manifest_stage
            for manifest_stage in self.manifest.stages
        }
        if (
            self.stage.name not in manifest_stages
            or self.stage != manifest_stages[self.stage.name]
        ):
            raise ValueError("ReplayBundle stage must exactly match a manifest stage")
        visible = set(self.stage.visible_submission_ids)
        disclosure_ids = [disclosure.submission_id for disclosure in self.disclosures]
        snapshot_ids = [snapshot.submission_id for snapshot in self.cb_records]
        if (
            len(disclosure_ids) != len(set(disclosure_ids))
            or set(disclosure_ids) != visible
        ):
            raise ValueError(
                "Replay disclosures must exactly match stage-visible submissions"
            )
        if len(snapshot_ids) != len(set(snapshot_ids)) or set(snapshot_ids) != visible:
            raise ValueError(
                "Replay CB records must exactly match stage-visible submissions"
            )
        disclosure_by_id = {
            disclosure.submission_id: disclosure for disclosure in self.disclosures
        }
        for snapshot in self.cb_records:
            disclosure = disclosure_by_id[snapshot.submission_id]
            if (
                snapshot.corp_code != disclosure.corp_code
                or snapshot.receipt_date != disclosure.receipt_date
            ):
                raise ValueError(
                    "Replay CB records must be version-bound to their disclosures"
                )
        sparse_ids = {
            snapshot.submission_id
            for snapshot in self.cb_records
            if WarningCode.DOCUMENT_BACKED_SPARSE_INPUT
            in snapshot.warning_codes
        }
        if not sparse_ids.issubset(
            self.manifest.document_backed_submission_ids
        ):
            raise ValueError(
                "sparse snapshots require manifest document-backed declarations"
            )
        stage_date = self.stage.as_of_datetime.date()
        if any(
            disclosure.receipt_date > stage_date for disclosure in self.disclosures
        ) or any(snapshot.receipt_date > stage_date for snapshot in self.cb_records):
            raise ValueError(
                "Replay stage-visible submissions cannot exceed the stage cutoff"
            )
        if any(
            snapshot.receipt_date > stage_date
            for event in self.history_events
            for snapshot in event.snapshot_history
        ):
            raise ValueError("Replay history events cannot contain future snapshots")
        if any(
            candidate.receipt_date > stage_date
            for candidate in self.financial_candidates
        ):
            raise ValueError("Replay financial candidates cannot be future records")

        artifact_paths = [artifact.relative_path for artifact in self.runtime_artifacts]
        if len(artifact_paths) != len(set(artifact_paths)):
            raise ValueError("Replay runtime artifact paths must be unique")
        manifest_artifact_files = [
            item
            for item in self.manifest.files
            if PurePosixPath(item.path).parts
            and PurePosixPath(item.path).parts[0]
            in {"financial_rows", "documents", "ai_cache"}
        ]
        manifest_artifact_paths = [item.path for item in manifest_artifact_files]
        if len(manifest_artifact_paths) != len(set(manifest_artifact_paths)):
            raise ValueError("Replay manifest runtime artifact paths must be unique")
        if set(artifact_paths) != set(manifest_artifact_paths):
            raise ValueError(
                "Replay runtime artifacts must exactly match manifest secondary files"
            )
        manifest_sha256 = {item.path: item.sha256 for item in manifest_artifact_files}
        artifacts_by_path = {
            artifact.relative_path: artifact for artifact in self.runtime_artifacts
        }
        if any(
            artifact.sha256 != manifest_sha256[artifact.relative_path]
            for artifact in self.runtime_artifacts
        ):
            raise ValueError(
                "Replay runtime artifact digest must match its manifest entry"
            )
        for candidate in self.financial_candidates:
            artifact = artifacts_by_path.get(candidate.raw_rows_path)
            if artifact is None or artifact.role != "financial_row":
                raise ValueError(
                    "Replay financial candidates require retained financial-row bytes"
                )
        return self


class NormalizedReportName(StrictModel):
    normalized_type: Literal["convertible_bond_issuance_decision"]
    is_correction: bool
    correction_kind: CorrectionKind

    @model_validator(mode="after")
    def validate_correction_kind(self) -> "NormalizedReportName":
        if self.is_correction != (self.correction_kind is not CorrectionKind.NONE):
            raise ValueError(
                "is_correction must be false exactly when correction_kind is none"
            )
        return self


class DocumentChangedField(StrictModel):
    field: NonBlankString
    before: ExchangeValue
    after: ExchangeValue
    evidence_text: str | None = None
    source_page: NonNegativeInt | None
    source_section: str | None

    @model_validator(mode="after")
    def validate_optional_text(self) -> "DocumentChangedField":
        if self.evidence_text is not None and not self.evidence_text.strip():
            raise ValueError("evidence_text cannot be blank when supplied")
        if self.source_section is not None and not self.source_section.strip():
            raise ValueError("source_section cannot be blank when supplied")
        if self.source_page is None and self.source_section is None:
            raise ValueError("document change requires a page or section locator")
        return self


class DocumentSnapshotField(StrictModel):
    field: NonBlankString
    value: ExchangeValue
    evidence_text: NonBlankString
    source_page: NonNegativeInt | None
    source_section: str | None

    @model_validator(mode="after")
    def validate_snapshot_field(self) -> "DocumentSnapshotField":
        if self.field not in F5_CANONICAL_PATHS:
            raise ValueError(
                "document snapshot field must use a canonical F5 path"
            )
        if self.value is None:
            raise ValueError("document snapshot field value cannot be null")
        if self.source_section is not None and not self.source_section.strip():
            raise ValueError("source_section cannot be blank when supplied")
        if self.source_page is None and self.source_section is None:
            raise ValueError(
                "document snapshot field requires a page or section locator"
            )
        return self


class DocumentOriginalReference(StrictModel):
    first_submission_date: date
    evidence_text: NonBlankString
    source_page: NonNegativeInt | None
    source_section: str | None

    @model_validator(mode="after")
    def validate_original_reference(self) -> "DocumentOriginalReference":
        if self.source_section is not None and not self.source_section.strip():
            raise ValueError("source_section cannot be blank when supplied")
        if self.source_page is None and self.source_section is None:
            raise ValueError(
                "document original reference requires a page or section locator"
            )
        return self


class DocumentExtractionRequest(StrictModel):
    case_id: str
    mode: AiMode
    submission_id: SubmissionId
    document_path: str | None = None
    document_bytes: bytes | None = None
    call_required: bool
    structured_snapshot: CBSubmissionSnapshot | None = None


class DocumentExtraction(StrictModel):
    submission_id: SubmissionId
    correction_reason: str | None = None
    changed_fields: list[DocumentChangedField] = Field(default_factory=list)
    snapshot_fields: tuple[DocumentSnapshotField, ...] = ()
    original_reference: DocumentOriginalReference | None = None
    collateral_change: bool | None = None
    put_option_change: bool | None = None
    call_option_change: bool | None = None
    extraction_confidence: ConfidenceLevel | None = None

    @model_validator(mode="after")
    def validate_unique_snapshot_fields(self) -> "DocumentExtraction":
        field_paths = [item.field for item in self.snapshot_fields]
        if len(field_paths) != len(set(field_paths)):
            raise ValueError(
                "document snapshot fields must use unique canonical paths"
            )
        return self


class DocumentExtractionResult(StrictModel):
    extraction: DocumentExtraction | None = None
    usable_changes: bool
    warning_codes: list[WarningCode] = Field(default_factory=list)
    source: Literal["live", "cache", "unavailable", "not_required"]
    conflicts: list[StructuredDocumentConflict] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_document_result(self) -> "DocumentExtractionResult":
        if len(self.warning_codes) != len(set(self.warning_codes)):
            raise ValueError("warning_codes cannot contain duplicates")
        has_conflict = bool(self.conflicts)
        marked_conflict = WarningCode.STRUCTURED_DOCUMENT_CONFLICT in self.warning_codes
        if has_conflict != marked_conflict:
            raise ValueError("document conflicts require STRUCTURED_DOCUMENT_CONFLICT")
        if has_conflict and self.usable_changes:
            raise ValueError("conflicted document changes cannot be usable")
        return self


class EvidenceCanonicalKey(StrictModel):
    claim_code: str
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    normalized_value: ExchangeValue = None
    unit: str | None = None
    formula: str | None = None
    result: ExchangeValue = None


class EvidenceDraft(StrictModel):
    run_id: str
    corp_code: CorpCode | None = None
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    claim_code: str
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    raw_value: ExchangeValue = None
    normalized_value: ExchangeValue = None
    unit: str | None = None
    formula: str | None = None
    result: ExchangeValue = None
    source_location: SourceLocation | None = None
    confidence: ConfidenceLevel | None = None

    def canonical_key(self) -> EvidenceCanonicalKey:
        """Return only the fact-bearing fields used for deterministic identity."""
        return EvidenceCanonicalKey(
            claim_code=self.claim_code,
            event_id=self.event_id,
            submission_id=self.submission_id,
            source_type=self.source_type,
            source_submission_id=self.source_submission_id,
            field_or_account=self.field_or_account,
            normalized_value=self.normalized_value,
            unit=self.unit,
            formula=self.formula,
            result=self.result,
        )


class SolarSignal(StrictModel):
    code: str
    statement: str
    evidence_ids: list[str] = Field(default_factory=list)


class SolarRequest(StrictModel):
    company: str
    event_id: str
    review_priority: ReviewPriority
    data_quality: DataQuality
    signals: list[SolarSignal] = Field(default_factory=list)
    changes: list[FieldChange] = Field(default_factory=list)
    warnings: list[WarningCode] = Field(default_factory=list)
    allowed_claims: list[str] = Field(default_factory=list)
    forbidden_claims: list[str] = Field(default_factory=list)


class SolarResponse(StrictModel):
    headline: NonBlankString
    what_changed: list[NonBlankString]
    why_review: list[NonBlankString]
    next_checks: list[NonBlankString]
    limitations: list[NonBlankString]
    evidence_ids: list[NonBlankString]


class NarrativeResult(StrictModel):
    response: SolarResponse
    rendered_text: str
    source: Literal["fake", "live", "cache", "deterministic_template"]
    fallback_used: bool
    warning_codes: list[WarningCode] = Field(default_factory=list)
    llm_fallback_count_increment: Literal[0, 1] = 0

    @model_validator(mode="after")
    def validate_narrative_provenance(self) -> "NarrativeResult":
        expected_fallback = self.source == "deterministic_template"
        if self.fallback_used != expected_fallback:
            raise ValueError(
                "fallback_used must identify deterministic_template output"
            )
        if self.llm_fallback_count_increment != int(expected_fallback):
            raise ValueError(
                "llm_fallback_count_increment must be one exactly for fallback"
            )
        if len(self.warning_codes) != len(set(self.warning_codes)):
            raise ValueError("narrative warning_codes cannot contain duplicates")
        return self


class RunContext(StrictModel):
    run_id: str
    as_of_datetime: datetime
    case_id: str
    stage: str
    scope: AnalysisScope
    watchlist_count: NonNegativeInt
    new_submissions_found: NonNegativeInt
    new_submission_ids: list[SubmissionId]
    submission_anchor_sha256_by_id: dict[SubmissionId, str]

    @model_validator(mode="after")
    def validate_new_submission_ids(self) -> "RunContext":
        if len(self.new_submission_ids) != len(
            set(self.new_submission_ids)
        ):
            raise ValueError("new_submission_ids cannot contain duplicates")
        if len(self.new_submission_ids) != self.new_submissions_found:
            raise ValueError(
                "new_submission_ids must match new_submissions_found"
            )
        if not set(self.new_submission_ids).issubset(
            self.submission_anchor_sha256_by_id
        ):
            raise ValueError(
                "new_submission_ids must have submission anchor digests"
            )
        if any(
            re.fullmatch(r"[0-9a-f]{64}", digest) is None
            for digest in self.submission_anchor_sha256_by_id.values()
        ):
            raise ValueError(
                "submission anchor digests must be lowercase 64-hex"
            )
        return self


class ReportingBundle(StrictModel):
    run_context: RunContext
    submissions: list[PortfolioSubmissionAnchor]
    results: list[AnalysisResult] = Field(default_factory=list)
    portfolio_analyses: list[PortfolioAnalysis] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    narratives: list[NarrativeResult] = Field(default_factory=list)
    run_log: RunLog


class OutputManifest(StrictModel):
    root: str
    files: list[str] = Field(default_factory=list)
    sha256_by_name: dict[str, str] = Field(default_factory=dict)


class ReplayState(StrictModel):
    case_id: str
    last_completed_stage: str | None = None
    last_successful_run_at: datetime | None = None
    processed_submission_ids: list[SubmissionId] = Field(default_factory=list)
    event_registry_path: str | None = None
    event_registry_sha256: str | None = None
    config_hash: str | None = None
    manifest_hash: str | None = None
    last_run_id: str | None = None


class ReplayRunRequest(StrictModel):
    config_path: str
    case_id: str
    stage: str
    reset_state: bool = False


class RunnerDependencies(StrictModel):
    """Runtime dependency container; deliberately outside the JSON exchange contract."""

    config_snapshot: bytes | None = None
    replay_loader: Any
    state_store: Any
    document_extractor: Any
    narrative_generator: Any
    reporter: Any
    clock: Any
