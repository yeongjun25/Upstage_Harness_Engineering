"""Canonical, versioned SignalDART collection and analysis data contract.

This module intentionally contains only immutable serialisation models.  Raw
OpenDART names (such as ``rcept_no``) belong at the ingestion boundary and are
never accepted by these records.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


CorpCode = Annotated[str, StringConstraints(pattern=r"^\d{8}$", strict=True)]
SubmissionId = Annotated[str, StringConstraints(min_length=1, strict=True)]
NonNegativeInt = Annotated[int, Field(ge=0, strict=True)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=0)]


class StrictModel(BaseModel):
    """Base for all externally exchanged records."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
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


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# D.1 collection records
class WatchlistEntry(StrictModel):
    corp_code: CorpCode
    corp_name: str
    stock_code: str | None = None
    market: str | None = None
    test_role: str | None = None
    active: bool = True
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
        if not self.source_path and self.page is None and not self.section:
            raise ValueError("source location requires source_path, page, or section")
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
    counterparty_metadata: dict[str, Any] = Field(default_factory=dict)
    repayment_method: str | None = None
    put_option: str | None = None
    call_option: str | None = None
    collateral: CollateralTerms | None = None
    status: EventStatus | None = None
    raw_values: dict[str, Any] = Field(default_factory=dict)
    field_presence: dict[str, bool]
    sources: dict[str, SourceLocation]

    @model_validator(mode="after")
    def validate_presence_and_sources(self) -> "CBSubmissionSnapshot":
        if set(self.field_presence) != F5_CANONICAL_PATHS:
            raise ValueError("field_presence must contain exactly the canonical F5 paths")
        for path, present in self.field_presence.items():
            value = _path_value(self, path)
            if not present and value not in (None, {}):
                raise ValueError(f"absent field {path} must retain its empty default value")
        present_paths = {path for path, present in self.field_presence.items() if present}
        if set(self.sources) != present_paths:
            raise ValueError("sources must contain exactly the present canonical F5 paths")
        for path, source in self.sources.items():
            if source.source_submission_id != self.submission_id:
                raise ValueError("D2 source_submission_id must match snapshot submission_id")
        return self


class CBEvent(StrictModel):
    event_id: str
    corp_code: CorpCode
    original_submission_id: SubmissionId
    latest_submission_id: SubmissionId
    submission_ids: list[SubmissionId] = Field(default_factory=list)
    correction_count: NonNegativeInt = 0
    status: EventStatus = EventStatus.ACTIVE
    latest_snapshot: CBSubmissionSnapshot
    snapshot_history: list[CBSubmissionSnapshot] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_history(self) -> "CBEvent":
        if not self.snapshot_history:
            raise ValueError("snapshot_history must contain the event versions")
        snapshots = [snapshot.submission_id for snapshot in self.snapshot_history]
        if len(snapshots) != len(set(snapshots)):
            raise ValueError("snapshot_history cannot contain duplicate submission_id values")
        if any(snapshot.corp_code != self.corp_code for snapshot in self.snapshot_history):
            raise ValueError("snapshot_history corp_code must match event")
        if self.latest_snapshot.submission_id != self.latest_submission_id:
            raise ValueError("latest_snapshot must match latest_submission_id")
        if self.latest_snapshot != self.snapshot_history[-1]:
            raise ValueError("latest_snapshot must be the final snapshot_history version")
        if self.original_submission_id != snapshots[0] or self.latest_submission_id != snapshots[-1]:
            raise ValueError("event submission IDs must match snapshot history")
        if self.submission_ids != snapshots:
            raise ValueError("submission_ids must match snapshot history")
        if self.correction_count != len(snapshots) - 1:
            raise ValueError("correction_count must equal snapshot_history versions minus one")
        ordering = [(snapshot.receipt_date, snapshot.submission_id) for snapshot in self.snapshot_history]
        if ordering != sorted(ordering) or len(ordering) != len(set(ordering)):
            raise ValueError("snapshot_history must be strictly chronological by receipt_date and submission_id")
        return self


class EventRegistry(StrictModel):
    events: list[CBEvent] = Field(default_factory=list)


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
    report_code: str
    fs_div: str
    raw_rows_path: str


class FinancialLineage(StrictModel):
    concept: str
    account_id: str | None = None
    account_nm: str | None = None
    amount_field: str
    raw_value: Any = None
    normalized_value: int | Decimal | str | None = None
    currency: str | None = None
    source_submission_id: SubmissionId


class FinancialSnapshot(StrictModel):
    corp_code: CorpCode
    as_of_filing_date: date
    financial_receipt_date: date
    financial_submission_id: SubmissionId
    business_year: int
    report_code: str
    fs_div: str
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
            matching = [lineage for lineage in self.lineage if lineage.concept == concept]
            if len(matching) != 1:
                raise ValueError(f"financial value {concept} requires exactly one matching lineage")
            lineage = matching[0]
            if (
                lineage.source_submission_id != self.financial_submission_id
                or lineage.normalized_value != value
            ):
                raise ValueError(f"financial lineage for {concept} must match submission and value")
        return self


# D.6 correction vector
class FieldChange(StrictModel):
    dimension: ChangeDimension
    field: str
    before: Any = None
    after: Any = None
    direction: str | None = None
    delta_days: int | None = None
    absolute_change_krw: NonNegativeInt | None = None
    relative_change_pct: Decimal | None = None
    material: bool = False
    evidence_ids: list[str] = Field(default_factory=list)


class DimensionFlags(StrictModel):
    amount: bool = False
    schedule: bool = False
    purpose: bool = False
    maturity_and_options: bool = False
    counterparty: bool = False
    collateral: bool = False

    def active_dimensions(self) -> set[ChangeDimension]:
        return {dimension for dimension in ChangeDimension if getattr(self, dimension.value)}


class CorrectionChangeVector(StrictModel):
    event_id: str
    from_submission_id: SubmissionId
    to_submission_id: SubmissionId
    changes: list[FieldChange] = Field(default_factory=list)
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
                field == "counterparty_metadata" or field.startswith("counterparty_metadata.")
            )
            metadata_changed = metadata_changed or is_metadata
            if not is_metadata:
                dimensions.add(dimension)
        result = dict(value)
        if "dimension_flags" not in result:
            result["dimension_flags"] = {
                dimension.value: dimension.value in dimensions for dimension in ChangeDimension
            }
        if "changed_dimension_count" not in result:
            result["changed_dimension_count"] = len(dimensions)
        if "counterparty_metadata_changed" not in result:
            result["counterparty_metadata_changed"] = metadata_changed
        return result

    @model_validator(mode="after")
    def validate_derived_flags(self) -> "CorrectionChangeVector":
        metadata_changes = [
            change
            for change in self.changes
            if change.dimension is ChangeDimension.COUNTERPARTY
            and (change.field == "counterparty_metadata" or change.field.startswith("counterparty_metadata."))
        ]
        dimensions = {
            change.dimension
            for change in self.changes
            if not (
                change.dimension is ChangeDimension.COUNTERPARTY
                and (change.field == "counterparty_metadata" or change.field.startswith("counterparty_metadata."))
            )
        }
        if self.dimension_flags.active_dimensions() != dimensions:
            raise ValueError("dimension_flags must be derived from changes")
        if self.changed_dimension_count != len(dimensions):
            raise ValueError("changed_dimension_count must equal active dimensions")
        if self.counterparty_metadata_changed != bool(metadata_changes):
            raise ValueError("counterparty_metadata_changed must match metadata-only changes")
        return self


# D.5 analysis records
class SignalEvaluation(StrictModel):
    code: Literal["F1", "F2", "F3", "F4", "F5"]
    name: str | None = None
    evaluation_status: EvaluationStatus
    value: Any = None
    threshold: Any = None
    formula: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class AnalysisContext(StrictModel):
    event: CBEvent
    current_snapshot: CBSubmissionSnapshot
    previous_snapshot: CBSubmissionSnapshot | None = None
    financial_snapshot: FinancialSnapshot | None = None
    recent_event_count: NonNegativeInt = 0
    change_vector: CorrectionChangeVector | None = None
    warning_codes: list[WarningCode] = Field(default_factory=list)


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


# D.7/D.8 portfolio records
class EvidenceRecord(StrictModel):
    evidence_id: str
    run_id: str
    corp_code: CorpCode | None = None
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    claim_code: str
    stage: str
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    raw_value: Any = None
    normalized_value: Any = None
    unit: str | None = None
    formula: str | None = None
    result: Any = None
    source_location: SourceLocation | None = None
    confidence: ConfidenceLevel | None = None
    parent_evidence_ids: list[str] = Field(default_factory=list)


class PortfolioMetric(StrictModel):
    run_id: str
    scope: AnalysisScope
    metric_code: str
    dimension: str | None = None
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
    output_path: str | None = None


# Frozen handoff validation boundary: D.1 + D.3/D.2 history + optional D.4.
class AnalysisInputBundle(StrictModel):
    disclosure: DisclosureSummary
    event: CBEvent
    financial_snapshot: FinancialSnapshot | None = None
    recent_events: list[CBEvent] = Field(default_factory=list)
    f1_history_complete: bool

    @model_validator(mode="after")
    def validate_corporation_and_submission_identity(self) -> "AnalysisInputBundle":
        corp_code = self.disclosure.corp_code
        if self.event.corp_code != corp_code:
            raise ValueError("event corp_code must match disclosure")
        if self.disclosure.submission_id != self.event.latest_submission_id:
            raise ValueError("disclosure submission_id must match latest event submission")
        if self.financial_snapshot is not None and self.financial_snapshot.corp_code != corp_code:
            raise ValueError("financial_snapshot corp_code must match disclosure")
        if self.financial_snapshot is not None and self.financial_snapshot.as_of_filing_date != self.disclosure.receipt_date:
            raise ValueError("financial_snapshot as_of_filing_date must match disclosure receipt_date")
        if any(event.corp_code != corp_code for event in self.recent_events):
            raise ValueError("recent_events corp_code must match disclosure")
        if self.f1_history_complete:
            current_events = [event for event in self.recent_events if event.event_id == self.event.event_id]
            event_ids = [event.event_id for event in self.recent_events]
            if len(current_events) != 1 or current_events[0] != self.event or len(event_ids) != len(set(event_ids)):
                raise ValueError("complete F1 history must include current event exactly once")
            window_start = self.disclosure.receipt_date - timedelta(days=364)
            if any(
                event.snapshot_history[0].receipt_date < window_start
                or event.snapshot_history[0].receipt_date > self.disclosure.receipt_date
                for event in self.recent_events
            ):
                raise ValueError("complete F1 history must contain only in-window events")
        return self


# Task-local interface records.  They live here so every stage imports one contract.
class AppSettings(StrictModel):
    config_path: str | None = None
    mode: AiMode = AiMode.PREFER_LIVE


class SignalConfig(StrictModel):
    scope: AnalysisScope
    thresholds: dict[str, Decimal] = Field(default_factory=dict)


class AccountMapping(StrictModel):
    concept: str
    account_ids: list[str] = Field(default_factory=list)
    account_names: list[str] = Field(default_factory=list)


class ManifestFile(StrictModel):
    path: str
    sha256: str


class ReplayStage(StrictModel):
    name: str
    as_of_datetime: datetime
    visible_submission_ids: list[SubmissionId] = Field(default_factory=list)


class ReplayManifest(StrictModel):
    case_id: str
    timezone: str
    scope: AnalysisScope
    stages: list[ReplayStage] = Field(default_factory=list)
    files: list[ManifestFile] = Field(default_factory=list)


class ReplayBundle(StrictModel):
    case_id: str
    scope: AnalysisScope
    stage: ReplayStage
    disclosures: list[DisclosureSummary] = Field(default_factory=list)
    cb_records: list[CBSubmissionSnapshot] = Field(default_factory=list)
    financial_candidates: list[FinancialReportCandidate] = Field(default_factory=list)
    history_events: list[CBEvent] = Field(default_factory=list)
    documents_dir: str
    ai_cache_dir: str


class NormalizedReportName(StrictModel):
    normalized_type: Literal["convertible_bond_issuance_decision"]
    is_correction: bool
    correction_kind: CorrectionKind


class DocumentChangedField(StrictModel):
    field: str
    before: Any = None
    after: Any = None
    evidence_text: str | None = None
    source_page: NonNegativeInt | None = None
    source_section: str | None = None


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
    collateral_change: bool | None = None
    put_option_change: bool | None = None
    call_option_change: bool | None = None
    extraction_confidence: ConfidenceLevel | None = None


class DocumentExtractionResult(StrictModel):
    extraction: DocumentExtraction | None = None
    usable_changes: bool
    warning_codes: list[WarningCode] = Field(default_factory=list)
    source: str


class EvidenceCanonicalKey(StrictModel):
    claim_code: str
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    normalized_value: Any = None
    unit: str | None = None
    formula: str | None = None
    result: Any = None


class EvidenceDraft(StrictModel):
    run_id: str
    corp_code: CorpCode | None = None
    event_id: str | None = None
    submission_id: SubmissionId | None = None
    claim_code: str
    source_type: str
    source_submission_id: SubmissionId | None = None
    field_or_account: str | None = None
    raw_value: Any = None
    normalized_value: Any = None
    unit: str | None = None
    formula: str | None = None
    result: Any = None
    source_location: SourceLocation | None = None
    confidence: ConfidenceLevel | None = None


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
    headline: str
    what_changed: str
    why_review: str
    next_checks: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class NarrativeResult(StrictModel):
    response: SolarResponse
    rendered_text: str
    source: str
    fallback_used: bool


class RunContext(StrictModel):
    run_id: str
    as_of_datetime: datetime
    case_id: str
    stage: str
    scope: AnalysisScope
    watchlist_count: NonNegativeInt
    new_submissions_found: NonNegativeInt


class ReportingBundle(StrictModel):
    run_context: RunContext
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
    replay_loader: Any
    state_store: Any
    document_extractor: Any
    narrative_generator: Any
    reporter: Any
    clock: Any
