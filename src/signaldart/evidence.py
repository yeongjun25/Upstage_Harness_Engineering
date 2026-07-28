"""Deterministic, two-phase provenance records for SignalDART calculations."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import date
from typing import Any

from .schemas import (
    AnalysisContext,
    AnalysisResult,
    CorrectionChangeVector,
    EvidenceCanonicalKey,
    EvidenceDraft,
    EvidenceRecord,
    EvaluationStatus,
    FinancialLineage,
    PortfolioMetric,
    WarningCode,
)


class DeterministicIdCollision(ValueError):
    """A shortened evidence hash maps to more than one canonical fact."""


class EvidenceReferenceError(ValueError):
    """A calculation refers to evidence that is absent or not source-phase."""

    def __init__(self, missing_ids: Iterable[str]) -> None:
        self.missing_ids = tuple(missing_ids)
        super().__init__("invalid evidence parent IDs: " + ", ".join(self.missing_ids))


def _short_hash(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()[:16]


def _canonical_payload(key: EvidenceCanonicalKey) -> bytes:
    return json.dumps(
        key.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def make_evidence_id(key: EvidenceCanonicalKey) -> str:
    return f"EV-{_short_hash(_canonical_payload(key))}"


class EvidenceBuilder:
    """Issue collision-safe records while preserving source-before-calculation order."""

    def __init__(self, run_id: str, replay_stage: str | None = None) -> None:
        self.run_id = run_id
        self.replay_stage = replay_stage
        self._records: list[EvidenceRecord] = []
        self._records_by_id: dict[str, EvidenceRecord] = {}
        self._payloads_by_id: dict[str, bytes] = {}

    @property
    def records(self) -> tuple[EvidenceRecord, ...]:
        return tuple(self._records)

    def add_source(self, draft: EvidenceDraft) -> EvidenceRecord:
        if any(record.evidence_phase == "calculation" for record in self._records):
            raise EvidenceReferenceError(("source evidence must be registered before calculations",))
        return self._register(draft, evidence_phase="source", parent_evidence_ids=())

    def add_calculation(
        self, draft: EvidenceDraft, source_ids: tuple[str, ...]
    ) -> EvidenceRecord:
        source_ids = tuple(sorted(set(source_ids)))
        if not source_ids:
            raise EvidenceReferenceError(())
        invalid = tuple(
            evidence_id
            for evidence_id in source_ids
            if evidence_id not in self._records_by_id
            or self._records_by_id[evidence_id].evidence_phase != "source"
        )
        if invalid:
            raise EvidenceReferenceError(invalid)
        return self._register(
            draft,
            evidence_phase="calculation",
            parent_evidence_ids=source_ids,
        )

    def _register(
        self,
        draft: EvidenceDraft,
        *,
        evidence_phase: str,
        parent_evidence_ids: tuple[str, ...],
    ) -> EvidenceRecord:
        if draft.run_id != self.run_id:
            raise ValueError(
                f"EvidenceDraft run_id {draft.run_id!r} does not match builder run_id {self.run_id!r}"
            )
        key = draft.canonical_key()
        payload = _canonical_payload(key)
        evidence_id = make_evidence_id(key)
        existing_payload = self._payloads_by_id.get(evidence_id)
        if existing_payload is not None:
            if existing_payload != payload:
                raise DeterministicIdCollision(
                    f"{evidence_id} maps to distinct canonical evidence payloads"
                )
            existing = self._records_by_id[evidence_id]
            if (
                existing.evidence_phase != evidence_phase
                or existing.parent_evidence_ids != list(parent_evidence_ids)
            ):
                raise DeterministicIdCollision(
                    f"{evidence_id} cannot be registered in two evidence phases"
                )
            return existing
        record = EvidenceRecord(
            evidence_id=evidence_id,
            run_id=self.run_id,
            corp_code=draft.corp_code,
            event_id=draft.event_id,
            submission_id=draft.submission_id,
            claim_code=draft.claim_code,
            stage=self.replay_stage,
            evidence_phase=evidence_phase,
            source_type=draft.source_type,
            source_submission_id=draft.source_submission_id,
            field_or_account=draft.field_or_account,
            raw_value=draft.raw_value,
            normalized_value=draft.normalized_value,
            unit=draft.unit,
            formula=draft.formula,
            result=draft.result,
            source_location=draft.source_location,
            confidence=draft.confidence,
            parent_evidence_ids=list(parent_evidence_ids),
        )
        self._payloads_by_id[evidence_id] = payload
        self._records_by_id[evidence_id] = record
        self._records.append(record)
        return record


def _nested_value(value: Any, dotted_path: str) -> Any:
    for segment in dotted_path.split("."):
        value = getattr(value, segment) if value is not None else None
    return value


def _snapshot_drafts(context: AnalysisContext) -> list[EvidenceDraft]:
    drafts: list[EvidenceDraft] = []
    versions = (("AFTER", context.current_snapshot),)
    if context.previous_snapshot is not None:
        versions = (("BEFORE", context.previous_snapshot),) + versions
    for side, snapshot in versions:
        for field_path in sorted(snapshot.sources):
            source_location = snapshot.sources[field_path]
            normalized_value = _nested_value(snapshot, field_path)
            if normalized_value in (None, {}) or (
                isinstance(normalized_value, str) and not normalized_value.strip()
            ):
                continue
            draft = EvidenceDraft(
                run_id=context.run_id,
                corp_code=snapshot.corp_code,
                event_id=context.event.event_id,
                submission_id=snapshot.submission_id,
                claim_code=f"F5_{side}:{field_path}",
                source_type=source_location.source_type,
                source_submission_id=source_location.source_submission_id,
                field_or_account=field_path,
                raw_value=snapshot.raw_values.get(field_path),
                normalized_value=normalized_value,
                unit="KRW" if field_path.endswith("_krw") else None,
                source_location=source_location,
            )
            drafts.append(draft)
            if side == "AFTER" and field_path == "amount_krw":
                drafts.append(draft.model_copy(update={"claim_code": "F2_NUMERATOR"}))
    return drafts


_FINANCIAL_CLAIMS = {
    "assets_current": "F2_DENOMINATOR",
    "operating_cash_flow_current_cumulative": "F3_CURRENT",
    "operating_cash_flow_prior_cumulative": "F3_PRIOR",
    "liabilities_current": "F4_CURRENT_LIABILITIES",
    "equity_current": "F4_CURRENT_EQUITY",
    "liabilities_prior": "F4_PRIOR_LIABILITIES",
    "equity_prior": "F4_PRIOR_EQUITY",
}


def _financial_drafts(context: AnalysisContext) -> list[EvidenceDraft]:
    if context.financial_snapshot is None:
        return []
    drafts: list[EvidenceDraft] = []
    for lineage in sorted(context.financial_snapshot.lineage, key=lambda item: item.concept):
        claim_code = _FINANCIAL_CLAIMS.get(lineage.concept)
        if claim_code is None:
            continue
        drafts.append(_lineage_draft(context, lineage, claim_code))
    return drafts


def _lineage_draft(
    context: AnalysisContext, lineage: FinancialLineage, claim_code: str
) -> EvidenceDraft:
    return EvidenceDraft(
        run_id=context.run_id,
        corp_code=context.event.corp_code,
        event_id=context.event.event_id,
        submission_id=context.current_snapshot.submission_id,
        claim_code=claim_code,
        source_type=lineage.source_location.source_type,
        source_submission_id=lineage.source_submission_id,
        field_or_account=lineage.account_id or lineage.concept,
        raw_value=lineage.raw_value,
        normalized_value=lineage.normalized_value,
        unit=lineage.currency,
        source_location=lineage.source_location,
    )


def _f1_history_drafts(context: AnalysisContext) -> list[EvidenceDraft]:
    if not context.f1_history_complete:
        return []
    window = EvidenceDraft(
        run_id=context.run_id,
        corp_code=context.event.corp_code,
        event_id=context.event.event_id,
        submission_id=context.current_snapshot.submission_id,
        claim_code="F1_WINDOW",
        source_type="monitoring_config",
        source_submission_id=context.current_snapshot.submission_id,
        field_or_account="recent_event_lookback_days",
        normalized_value=context.recent_event_lookback_days,
        unit="days",
    )
    events = [
        EvidenceDraft(
            run_id=context.run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.original_submission_id,
            claim_code="F1_EVENT",
            source_type="event_registry",
            source_submission_id=event.original_submission_id,
            field_or_account="original_receipt_date",
            normalized_value=event.snapshot_history[0].receipt_date,
            unit="date",
        )
        for event in sorted(context.recent_events, key=lambda item: item.event_id)
    ]
    return [window, *events]


def build_source_evidence_builder(context: AnalysisContext) -> EvidenceBuilder:
    """Build all deterministic input facts before signal calculations begin."""
    builder = EvidenceBuilder(run_id=context.run_id)
    drafts = _f1_history_drafts(context) + _snapshot_drafts(context) + _financial_drafts(context)
    for draft in drafts:
        builder.add_source(draft)
    return builder


def build_evidence(context: AnalysisContext) -> list[EvidenceRecord]:
    """Original §23.9-compatible source-evidence entry point."""
    return list(build_source_evidence_builder(context).records)


def _record_closure(
    evidence_ids: Iterable[str], records_by_id: dict[str, EvidenceRecord]
) -> list[EvidenceRecord]:
    seen: set[str] = set()
    ordered: list[EvidenceRecord] = []

    def visit(evidence_id: str) -> None:
        if evidence_id in seen or evidence_id not in records_by_id:
            return
        seen.add(evidence_id)
        record = records_by_id[evidence_id]
        ordered.append(record)
        for parent_id in record.parent_evidence_ids:
            visit(parent_id)

    for evidence_id in evidence_ids:
        visit(evidence_id)
    return ordered


def _has_calculation(
    records: list[EvidenceRecord], claim_code: str, required_parent_claims: set[str]
) -> bool:
    records_by_id = {record.evidence_id: record for record in records}
    for record in records:
        if record.evidence_phase != "calculation" or record.claim_code != claim_code:
            continue
        parents = _direct_source_parents(record, records_by_id)
        if parents is None:
            continue
        parent_claims = {parent.claim_code for parent in parents}
        if (
            required_parent_claims.issubset(parent_claims)
            and record.formula is not None
            and record.result is not None
        ):
            return True
    return False


def _direct_source_parents(
    record: EvidenceRecord, records_by_id: dict[str, EvidenceRecord]
) -> list[EvidenceRecord] | None:
    if not record.parent_evidence_ids:
        return None
    parents: list[EvidenceRecord] = []
    for evidence_id in record.parent_evidence_ids:
        parent = records_by_id.get(evidence_id)
        if parent is None or parent.evidence_phase != "source":
            return None
        parents.append(parent)
    return parents


def _f1_complete(records: list[EvidenceRecord]) -> bool:
    events = [
        record
        for record in records
        if record.evidence_phase == "source" and record.claim_code == "F1_EVENT"
    ]
    if len({record.event_id for record in events}) != len(events):
        return False
    if any(not isinstance(record.normalized_value, date) for record in events):
        return False
    windows = [
        record
        for record in records
        if record.evidence_phase == "source"
        and record.claim_code == "F1_WINDOW"
    ]
    if (
        len(windows) != 1
        or isinstance(windows[0].normalized_value, bool)
        or not isinstance(windows[0].normalized_value, int)
        or windows[0].normalized_value != 365
    ):
        return False
    records_by_id = {record.evidence_id: record for record in records}
    source_ids = {
        record.evidence_id for record in [*events, *windows]
    }
    for record in records:
        if record.evidence_phase != "calculation" or record.claim_code != "F1_COUNT":
            continue
        parents = _direct_source_parents(record, records_by_id)
        if parents is None:
            continue
        if (
            {parent.evidence_id for parent in parents} == source_ids
            and sum(
                parent.claim_code == "F1_WINDOW"
                for parent in parents
            )
            == 1
            and all(
                parent.claim_code in {"F1_EVENT", "F1_WINDOW"}
                for parent in parents
            )
            and record.formula is not None
            and record.result == len(events)
        ):
            return True
    return False


def _signal_has_coverage(signal_code: str, records: list[EvidenceRecord]) -> bool:
    if signal_code == "F1":
        return _f1_complete(records)
    if signal_code == "F2":
        return _has_calculation(records, "F2_RATIO", {"F2_NUMERATOR", "F2_DENOMINATOR"})
    if signal_code == "F3":
        return _has_calculation(records, "F3_RESULT", {"F3_CURRENT", "F3_PRIOR"})
    if signal_code == "F4":
        sources = {
            "F4_CURRENT_LIABILITIES",
            "F4_CURRENT_EQUITY",
            "F4_PRIOR_LIABILITIES",
            "F4_PRIOR_EQUITY",
        }
        return (
            _has_calculation(records, "F4_CURRENT_RATIO", {"F4_CURRENT_LIABILITIES", "F4_CURRENT_EQUITY"})
            and _has_calculation(records, "F4_PRIOR_RATIO", {"F4_PRIOR_LIABILITIES", "F4_PRIOR_EQUITY"})
            and _has_calculation(records, "F4_DELTA_PP", sources)
        )
    if signal_code == "F5":
        records_by_id = {record.evidence_id: record for record in records}
        diffs = [
            record
            for record in records
            if record.evidence_phase == "calculation"
            and record.claim_code == "F5_DIFF"
        ]
        if not diffs:
            return False
        diff_fields = [record.field_or_account for record in diffs]
        if None in diff_fields or len(diff_fields) != len(set(diff_fields)):
            return False
        source_fields = {
            record.field_or_account
            for record in records
            if record.evidence_phase == "source"
            and (
                record.claim_code.startswith("F5_BEFORE:")
                or record.claim_code.startswith("F5_AFTER:")
            )
        }
        if source_fields != set(diff_fields):
            return False
        return all(
            _f5_diff_has_coverage(record, records_by_id)
            for record in diffs
        )
    return False


def _f5_diff_has_coverage(
    record: EvidenceRecord, records_by_id: dict[str, EvidenceRecord]
) -> bool:
    field = record.field_or_account
    if (
        record.evidence_phase != "calculation"
        or record.claim_code != "F5_DIFF"
        or field is None
        or record.formula is None
        or not isinstance(record.result, dict)
        or record.result.get("material") is not True
    ):
        return False
    parents = _direct_source_parents(record, records_by_id)
    if parents is None or len(parents) != 2:
        return False
    before_claim = f"F5_BEFORE:{field}"
    after_claim = f"F5_AFTER:{field}"
    before = [
        parent
        for parent in parents
        if parent.claim_code == before_claim
        and parent.field_or_account == field
    ]
    after = [
        parent
        for parent in parents
        if parent.claim_code == after_claim
        and parent.field_or_account == field
    ]
    return (
        len(before) == 1
        and len(after) == 1
        and all(
            parent.run_id == record.run_id
            and parent.event_id == record.event_id
            and parent.corp_code == record.corp_code
            and parent.normalized_value is not None
            for parent in parents
        )
    )


def validate_f5_change_evidence_coverage(
    change_vector: CorrectionChangeVector,
    evidence: list[EvidenceRecord],
) -> list[WarningCode]:
    """Require one exact before/after/diff chain for every material F5 change."""
    records_by_id = {record.evidence_id: record for record in evidence}
    for change in change_vector.changes:
        if not change.material:
            continue
        evidence_ids = set(change.evidence_ids)
        if (
            not evidence_ids
            or any(evidence_id not in records_by_id for evidence_id in evidence_ids)
        ):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        diffs = [
            records_by_id[evidence_id]
            for evidence_id in evidence_ids
            if records_by_id[evidence_id].evidence_phase == "calculation"
            and records_by_id[evidence_id].claim_code == "F5_DIFF"
            and records_by_id[evidence_id].field_or_account == change.field
        ]
        if len(diffs) != 1:
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        diff = diffs[0]
        parents = _direct_source_parents(diff, records_by_id)
        if (
            parents is None
            or not _f5_diff_has_coverage(diff, records_by_id)
            or evidence_ids
            != {diff.evidence_id, *diff.parent_evidence_ids}
            or diff.event_id != change_vector.event_id
            or diff.submission_id != change_vector.to_submission_id
        ):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        before = next(
            parent
            for parent in parents
            if parent.claim_code == f"F5_BEFORE:{change.field}"
        )
        after = next(
            parent
            for parent in parents
            if parent.claim_code == f"F5_AFTER:{change.field}"
        )
        before_source_is_bound = (
            before.source_submission_id
            == change_vector.from_submission_id
            or (
                before.source_type == "document_ai"
                and before.source_submission_id
                == change_vector.to_submission_id
            )
        )
        if (
            before.submission_id != change_vector.from_submission_id
            or not before_source_is_bound
            or after.submission_id != change_vector.to_submission_id
            or after.source_submission_id != change_vector.to_submission_id
            or before.normalized_value != change.before
            or after.normalized_value != change.after
        ):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    return []


def validate_evidence_coverage(
    analysis_result: AnalysisResult, evidence: list[EvidenceRecord]
) -> list[WarningCode]:
    """Return the one promotion-gate warning when any triggered signal lacks a chain."""
    records_by_id = {record.evidence_id: record for record in evidence}
    for signal in analysis_result.signals:
        if signal.evaluation_status is not EvaluationStatus.TRIGGERED:
            continue
        if any(evidence_id not in records_by_id for evidence_id in signal.evidence_ids):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        closure = _record_closure(signal.evidence_ids, records_by_id)
        if not _signal_has_coverage(signal.code, closure):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    return []


def validate_portfolio_metric_evidence_coverage(
    metric: PortfolioMetric, evidence: list[EvidenceRecord]
) -> list[WarningCode]:
    """Validate scope-level provenance without mutating the metric's reported order."""
    records_by_id = {record.evidence_id: record for record in evidence}
    event_ids = metric.event_ids
    if event_ids != sorted(set(event_ids)):
        return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    if event_ids and not metric.evidence_ids:
        return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    if any(evidence_id not in records_by_id for evidence_id in metric.evidence_ids):
        return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    closure = _record_closure(metric.evidence_ids, records_by_id)
    if metric.evidence_ids and not closure:
        return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    if event_ids:
        if any(record.run_id != metric.run_id for record in closure):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        calculations = [
            record for record in closure if record.evidence_phase == "calculation"
        ]
        if not calculations:
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
        supported_events: set[str] = set()
        for calculation in calculations:
            parents = _direct_source_parents(calculation, records_by_id)
            if (
                parents is None
                or calculation.formula is None
                or calculation.result is None
            ):
                return [WarningCode.EVIDENCE_COVERAGE_MISSING]
            supported_events.update(
                parent.event_id for parent in parents if parent.event_id is not None
            )
        if not set(event_ids).issubset(supported_events):
            return [WarningCode.EVIDENCE_COVERAGE_MISSING]
    return []
