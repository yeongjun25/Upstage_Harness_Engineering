"""Strict boundary contracts for the six public SignalDART outputs.

The canonical Pydantic models deliberately validate records in isolation.
This module owns the stronger publication boundary: cross-record provenance,
scope coherence, safe manifest paths, and stable scalar serialization.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, model_validator

from signaldart.disclosure_pipeline import normalize_report_name
from signaldart.evidence import make_evidence_id
from signaldart.schemas import (
    AnalysisScope,
    EvidenceCanonicalKey,
    EvaluationStatus,
    OutputManifest as SchemaOutputManifest,
    PortfolioSubmissionAnchor,
    ReportingBundle,
)


OUTPUT_FILENAMES = (
    "daily_review.md",
    "analysis_findings.md",
    "portfolio_summary.csv",
    "signals.csv",
    "evidence.csv",
    "run_log.json",
)

PORTFOLIO_HEADERS = (
    "run_id",
    "scope",
    "metric_code",
    "dimension",
    "count",
    "denominator",
    "rate_pct",
    "event_ids",
    "evidence_ids",
    "notes",
)

SIGNAL_HEADERS = (
    "run_id",
    "corp_code",
    "corp_name",
    "event_id",
    "latest_rcept_no",
    "filing_date",
    "review_priority",
    "data_quality",
    "triggered_signals",
    "not_evaluated_signals",
    "warning_codes",
    "financing_amount_krw",
    "financing_to_assets_pct",
    "cb_events_365d",
    "ocf_status",
    "debt_ratio_change_pp",
    "correction_count",
    "evidence_count",
    "not_applicable_signals",
)

EVIDENCE_HEADERS = (
    "evidence_id",
    "run_id",
    "corp_code",
    "event_id",
    "claim_code",
    "source_type",
    "source_rcept_no",
    "field_or_account",
    "raw_value",
    "normalized_value",
    "unit",
    "formula",
    "result",
    "source_location",
    "confidence",
    "parent_evidence_ids",
)

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SAFE_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_PORTFOLIO_SUMMARY_FIELDS = (
    "submission_count",
    "event_count",
    "correction_submission_count",
    "events_with_correction",
    "compound_change_event_count",
)
_PORTFOLIO_SUBMISSION_CLAIMS = frozenset(
    {
        "PORTFOLIO_SUBMISSION",
        "PORTFOLIO_CORRECTION_SUBMISSION",
    }
)
_F1_EVIDENCE_CLAIMS = frozenset(
    {"F1_WINDOW", "F1_EVENT", "F1_COUNT"}
)
_F1_FORMULA = "count(distinct original event_id)"


class OutputContractError(ValueError):
    """Base class for output-boundary failures."""


class OutputValidationError(OutputContractError):
    """A validated carrier cannot safely be published as a report bundle."""


class OutputExistsError(OutputContractError):
    """A run output already exists and must never be overwritten."""


def validate_safe_run_id(run_id: str) -> str:
    """Return a safe, single-component run ID or raise.

    The check is intentionally portable because a Replay bundle may be built on
    one OS and published on another.
    """

    if not _SAFE_RUN_ID_PATTERN.fullmatch(run_id) or run_id.endswith("."):
        raise OutputValidationError(
            "run_id must be 1-128 portable ASCII letters, digits, dots, "
            "underscores, plus signs, or hyphens and start with a letter or digit"
        )
    if run_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise OutputValidationError("run_id uses a reserved directory name")
    return run_id


class OutputManifest(SchemaOutputManifest):
    """Validated manifest with path helpers needed by the publication API."""

    @model_validator(mode="after")
    def validate_exact_files_and_hashes(self) -> "OutputManifest":
        if tuple(self.files) != OUTPUT_FILENAMES:
            raise ValueError("manifest files must be the exact six output names in order")
        if set(self.sha256_by_name) != set(OUTPUT_FILENAMES):
            raise ValueError("manifest hashes must cover the exact six output names")
        for name, digest in self.sha256_by_name.items():
            if Path(name).name != name or "/" in name or "\\" in name:
                raise ValueError("manifest names must be safe relative file names")
            if not _SHA256_PATTERN.fullmatch(digest):
                raise ValueError(f"manifest SHA-256 is invalid for {name}")
        if not self.root or "\0" in self.root:
            raise ValueError("manifest root must be non-blank")
        return self

    def path(self, name: str) -> Path:
        """Resolve one declared output without accepting an arbitrary path."""

        if name not in OUTPUT_FILENAMES:
            raise OutputValidationError(f"undeclared output name: {name}")
        return Path(self.root) / name

    def with_root(self, root: str | Path) -> "OutputManifest":
        """Return the same immutable manifest rooted at its promoted directory."""

        return OutputManifest(
            root=str(root),
            files=list(self.files),
            sha256_by_name=dict(self.sha256_by_name),
        )


def _plain_decimal(value: Decimal) -> str:
    if not value.is_finite():
        raise OutputValidationError("non-finite Decimal cannot be serialized")
    return format(value, "f")


def _json_ready(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise OutputValidationError("non-finite float cannot be serialized")
        return value
    if isinstance(value, Decimal):
        return _plain_decimal(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return _json_ready(value.value)
    if isinstance(value, BaseModel):
        return _json_ready(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {
            str(key): _json_ready(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    raise OutputValidationError(
        f"unsupported output value type: {type(value).__name__}"
    )


def canonical_json(value: Any, *, indent: int | None = None) -> str:
    """Serialize supported values without lossy float/Decimal coercion."""

    return json.dumps(
        _json_ready(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":") if indent is None else None,
        indent=indent,
        allow_nan=False,
    )


def portfolio_submission_anchor_sha256(
    anchor: PortfolioSubmissionAnchor,
) -> str:
    payload = canonical_json(anchor.model_dump(mode="json")).encode(
        "utf-8"
    )
    return hashlib.sha256(payload).hexdigest()


def csv_scalar(value: Any) -> str:
    """Serialize one CSV cell while preserving null as an empty cell."""

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return _plain_decimal(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return csv_scalar(value.value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise OutputValidationError("non-finite float cannot be serialized")
        return json.dumps(value, allow_nan=False)
    if isinstance(value, (dict, list, tuple, BaseModel)):
        return canonical_json(value)
    raise OutputValidationError(
        f"unsupported CSV value type: {type(value).__name__}"
    )


def pipe_join(values: list[Any] | tuple[Any, ...]) -> str:
    """Serialize a set-like output list in deterministic order."""

    rendered = {csv_scalar(value) for value in values}
    rendered.discard("")
    return "|".join(sorted(rendered))


def _require_references(
    *,
    owner: str,
    references: list[str],
    known_evidence_ids: set[str],
) -> None:
    missing = sorted(set(references) - known_evidence_ids)
    if missing:
        raise OutputValidationError(
            f"{owner} references unknown evidence IDs: {', '.join(missing)}"
        )


def _validate_parent_graph(bundle: ReportingBundle) -> None:
    evidence_by_id = {record.evidence_id: record for record in bundle.evidence}
    known = set(evidence_by_id)
    for record in bundle.evidence:
        _require_references(
            owner=f"evidence {record.evidence_id}",
            references=record.parent_evidence_ids,
            known_evidence_ids=known,
        )
        if len(record.parent_evidence_ids) != len(set(record.parent_evidence_ids)):
            raise OutputValidationError(
                f"evidence {record.evidence_id} has duplicate parent evidence IDs"
            )

    state: dict[str, int] = {}

    def visit(evidence_id: str, trail: tuple[str, ...]) -> None:
        status = state.get(evidence_id, 0)
        if status == 1:
            cycle = " -> ".join((*trail, evidence_id))
            raise OutputValidationError(f"evidence parent cycle detected: {cycle}")
        if status == 2:
            return
        state[evidence_id] = 1
        for parent_id in evidence_by_id[evidence_id].parent_evidence_ids:
            visit(parent_id, (*trail, evidence_id))
        state[evidence_id] = 2

    for evidence_id in sorted(evidence_by_id):
        visit(evidence_id, ())


def _evidence_closure_ids(
    references: list[str],
    evidence_by_id: dict[str, Any],
) -> set[str]:
    closure: set[str] = set()

    def visit(evidence_id: str) -> None:
        if evidence_id in closure:
            return
        closure.add(evidence_id)
        for parent_id in evidence_by_id[evidence_id].parent_evidence_ids:
            visit(parent_id)

    for evidence_id in references:
        visit(evidence_id)
    return closure


def _validate_evidence_owner_graph(
    evidence_by_id: dict[str, Any],
) -> dict[str, str]:
    event_corps: dict[str, str] = {}
    for record in evidence_by_id.values():
        if (record.event_id is None) != (record.corp_code is None):
            if not _is_portfolio_submission_evidence(record):
                raise OutputValidationError(
                    f"evidence {record.evidence_id} has an incomplete "
                    "event/company owner"
                )
        if record.event_id is not None:
            previous = event_corps.setdefault(record.event_id, record.corp_code)
            if previous != record.corp_code:
                raise OutputValidationError(
                    f"event {record.event_id} has inconsistent company ownership"
                )
        if record.evidence_phase != "calculation":
            continue
        for parent_id in record.parent_evidence_ids:
            parent = evidence_by_id[parent_id]
            if record.event_id is None:
                continue
            same_owner = (
                parent.event_id == record.event_id
                and parent.corp_code == record.corp_code
            )
            valid_f1_history = (
                record.claim_code == "F1_COUNT"
                and parent.claim_code == "F1_EVENT"
                and parent.event_id is not None
                and parent.corp_code == record.corp_code
            )
            if not same_owner and not valid_f1_history:
                raise OutputValidationError(
                    f"evidence {record.evidence_id} parent {parent_id} "
                    "does not preserve its event/company owner"
                )
    return event_corps


def _is_submission_metric_evidence(record: Any) -> bool:
    return (
        record.corp_code is not None
        and record.evidence_phase == "source"
        and record.claim_code in _PORTFOLIO_SUBMISSION_CLAIMS
        and record.submission_id is not None
        and record.source_type == "disclosure_registry"
        and record.source_submission_id == record.submission_id
        and record.field_or_account == "submission_id"
        and record.normalized_value == record.submission_id
        and record.raw_value is None
        and record.unit is None
        and record.formula is None
        and record.result is None
        and record.source_location is None
        and record.confidence is None
        and not record.parent_evidence_ids
    )


def _looks_like_submission_metric_evidence(record: Any) -> bool:
    return (
        record.claim_code in _PORTFOLIO_SUBMISSION_CLAIMS
        or (
            record.evidence_phase == "source"
            and record.source_type == "disclosure_registry"
            and record.field_or_account == "submission_id"
        )
    )


def _is_portfolio_submission_evidence(record: Any) -> bool:
    return (
        record.event_id is None
        and record.corp_code is not None
        and _is_submission_metric_evidence(record)
    )


def _allowed_submission_metric_codes(record: Any) -> set[str]:
    allowed = {
        "submission_count",
        "submission_overcount_rate_pct",
    }
    if record.claim_code == "PORTFOLIO_CORRECTION_SUBMISSION":
        allowed.add("correction_submission_count")
    return allowed


def _expected_evidence_id(record: Any) -> str:
    return make_evidence_id(
        EvidenceCanonicalKey(
            claim_code=record.claim_code,
            event_id=record.event_id,
            submission_id=record.submission_id,
            source_type=record.source_type,
            source_submission_id=record.source_submission_id,
            field_or_account=record.field_or_account,
            normalized_value=record.normalized_value,
            unit=record.unit,
            formula=record.formula,
            result=record.result,
        )
    )


def _validate_result_f1(
    result: Any,
    evidence_by_id: dict[str, Any],
) -> tuple[set[str], set[str], set[str]]:
    f1_signals = [
        signal for signal in result.signals if signal.code == "F1"
    ]
    if len(f1_signals) != 1:
        raise OutputValidationError(
            f"result {result.event_id} must contain exactly one F1 signal"
        )
    signal = f1_signals[0]
    if signal.evaluation_status is EvaluationStatus.NOT_EVALUATED:
        if (
            signal.value is not None
            or signal.evidence_ids
            or result.cb_events_365d is not None
            or (
                signal.threshold is not None
                and signal.threshold != 2
            )
            or signal.formula not in {None, _F1_FORMULA}
        ):
            raise OutputValidationError(
                f"result {result.event_id} unevaluated F1 has public values "
                "or evidence"
            )
        return set(), set(), set()
    if signal.evaluation_status not in {
        EvaluationStatus.TRIGGERED,
        EvaluationStatus.NOT_TRIGGERED,
    }:
        raise OutputValidationError(
            f"result {result.event_id} F1 has an invalid evaluation status"
        )
    if len(signal.evidence_ids) != 1:
        raise OutputValidationError(
            f"result {result.event_id} evaluated F1 requires one count "
            "evidence record"
        )

    count_record = evidence_by_id[signal.evidence_ids[0]]
    if (
        count_record.claim_code != "F1_COUNT"
        or count_record.evidence_phase != "calculation"
        or count_record.source_type != "deterministic_rule"
        or count_record.corp_code != result.corp_code
        or count_record.event_id != result.event_id
        or count_record.submission_id != result.latest_submission_id
        or count_record.source_submission_id
        != result.latest_submission_id
        or count_record.field_or_account != "recent_event_count"
        or count_record.raw_value is not None
        or count_record.normalized_value is not None
        or count_record.unit is not None
        or count_record.formula != _F1_FORMULA
        or isinstance(count_record.result, bool)
        or not isinstance(count_record.result, int)
        or count_record.result < 0
        or count_record.source_location is not None
        or count_record.confidence is not None
    ):
        raise OutputValidationError(
            f"result {result.event_id} has malformed F1_COUNT evidence"
        )

    parents = [
        evidence_by_id[evidence_id]
        for evidence_id in count_record.parent_evidence_ids
    ]
    windows = [
        record for record in parents if record.claim_code == "F1_WINDOW"
    ]
    events = [
        record for record in parents if record.claim_code == "F1_EVENT"
    ]
    if (
        len(windows) != 1
        or len(parents) != len(windows) + len(events)
    ):
        raise OutputValidationError(
            f"result {result.event_id} F1_COUNT parents are incomplete"
        )

    window = windows[0]
    if (
        window.evidence_phase != "source"
        or window.source_type != "monitoring_config"
        or window.corp_code != result.corp_code
        or window.event_id != result.event_id
        or window.submission_id != result.latest_submission_id
        or window.source_submission_id != result.latest_submission_id
        or window.field_or_account != "recent_event_lookback_days"
        or window.raw_value is not None
        or window.normalized_value != 365
        or isinstance(window.normalized_value, bool)
        or window.unit != "days"
        or window.formula is not None
        or window.result is not None
        or window.source_location is not None
        or window.confidence is not None
        or window.parent_evidence_ids
    ):
        raise OutputValidationError(
            f"result {result.event_id} has malformed F1_WINDOW evidence"
        )

    window_start = date.fromordinal(
        max(
            date.min.toordinal(),
            result.filing_date.toordinal() - 364,
        )
    )
    event_ids: set[str] = set()
    for event_record in events:
        if (
            event_record.evidence_phase != "source"
            or event_record.source_type != "event_registry"
            or event_record.corp_code != result.corp_code
            or event_record.event_id is None
            or event_record.submission_id is None
            or event_record.source_submission_id
            != event_record.submission_id
            or event_record.field_or_account != "original_receipt_date"
            or event_record.raw_value is not None
            or type(event_record.normalized_value) is not date
            or not (
                window_start
                <= event_record.normalized_value
                <= result.filing_date
            )
            or event_record.unit != "date"
            or event_record.formula is not None
            or event_record.result is not None
            or event_record.source_location is not None
            or event_record.confidence is not None
            or event_record.parent_evidence_ids
            or event_record.event_id in event_ids
        ):
            raise OutputValidationError(
                f"result {result.event_id} has malformed F1_EVENT evidence"
            )
        event_ids.add(event_record.event_id)

    eligible_event_evidence_ids = {
        record.evidence_id
        for record in evidence_by_id.values()
        if (
            record.claim_code == "F1_EVENT"
            and record.corp_code == result.corp_code
            and type(record.normalized_value) is date
            and window_start
            <= record.normalized_value
            <= result.filing_date
        )
    }
    event_evidence_ids = {record.evidence_id for record in events}
    count = len(event_ids)
    expected_status = (
        EvaluationStatus.TRIGGERED
        if count >= 2
        else EvaluationStatus.NOT_TRIGGERED
    )
    if (
        event_evidence_ids != eligible_event_evidence_ids
        or count_record.result != count
        or isinstance(signal.value, bool)
        or not isinstance(signal.value, int)
        or signal.value != count
        or isinstance(signal.threshold, bool)
        or not isinstance(signal.threshold, int)
        or signal.threshold != 2
        or signal.formula != _F1_FORMULA
        or signal.evaluation_status is not expected_status
        or isinstance(result.cb_events_365d, bool)
        or not isinstance(result.cb_events_365d, int)
        or result.cb_events_365d != count
    ):
        raise OutputValidationError(
            f"result {result.event_id} F1 count, status, or public value "
            "does not match its 365-day evidence"
        )
    return (
        {count_record.evidence_id},
        {window.evidence_id},
        event_evidence_ids,
    )


def _require_owned_references(
    *,
    owner: str,
    references: list[str],
    evidence_by_id: dict[str, Any],
    event_id: str,
    corp_code: str,
) -> None:
    for evidence_id in references:
        record = evidence_by_id[evidence_id]
        if record.event_id != event_id or record.corp_code != corp_code:
            raise OutputValidationError(
                f"{owner} evidence {evidence_id} does not match event/company owner"
            )


def validate_reporting_bundle(bundle: ReportingBundle) -> ReportingBundle:
    """Validate cross-record invariants required before any rendering."""

    context = bundle.run_context
    run_log = bundle.run_log
    validate_safe_run_id(context.run_id)

    for field in ("run_id", "case_id", "stage", "watchlist_count", "new_submissions_found"):
        if getattr(context, field) != getattr(run_log, field):
            raise OutputValidationError(
                f"run_context and run_log {field} must match"
            )
    if (
        context.as_of_datetime.tzinfo is None
        or context.as_of_datetime.utcoffset() is None
    ):
        raise OutputValidationError("run_context as_of_datetime must be timezone-aware")
    if run_log.started_at.tzinfo is None or run_log.started_at.utcoffset() is None:
        raise OutputValidationError("run_log started_at must be timezone-aware")
    if run_log.finished_at is not None:
        if (
            run_log.finished_at.tzinfo is None
            or run_log.finished_at.utcoffset() is None
        ):
            raise OutputValidationError("run_log finished_at must be timezone-aware")
        if run_log.finished_at < run_log.started_at:
            raise OutputValidationError("run_log finished_at cannot precede started_at")

    evidence_ids = [record.evidence_id for record in bundle.evidence]
    if len(evidence_ids) != len(set(evidence_ids)):
        raise OutputValidationError("duplicate evidence_id in reporting bundle")
    known_evidence_ids = set(evidence_ids)
    typed_submission_ids = [
        anchor.disclosure.submission_id for anchor in bundle.submissions
    ]
    if len(typed_submission_ids) != len(set(typed_submission_ids)):
        raise OutputValidationError(
            "reporting bundle contains duplicate typed submissions"
        )
    typed_submissions = {
        anchor.disclosure.submission_id: anchor
        for anchor in bundle.submissions
    }
    new_submission_count = sum(
        anchor.is_new for anchor in bundle.submissions
    )
    typed_new_submission_ids = {
        anchor.disclosure.submission_id
        for anchor in bundle.submissions
        if anchor.is_new
    }
    if (
        len(context.new_submission_ids)
        != context.new_submissions_found
        or len(context.new_submission_ids)
        != len(set(context.new_submission_ids))
        or new_submission_count != context.new_submissions_found
        or typed_new_submission_ids != set(context.new_submission_ids)
    ):
        raise OutputValidationError(
            "typed submission anchors do not match the run's new submissions"
        )
    expected_anchor_digests = {
        anchor.disclosure.submission_id:
        portfolio_submission_anchor_sha256(anchor)
        for anchor in bundle.submissions
    }
    if (
        context.submission_anchor_sha256_by_id
        != expected_anchor_digests
    ):
        raise OutputValidationError(
            "malformed portfolio submission provenance: typed submission "
            "anchors do not match the run context identity root"
        )
    for anchor in bundle.submissions:
        disclosure = anchor.disclosure
        normalized_report = normalize_report_name(
            disclosure.raw_report_name
        )
        if (
            normalized_report is None
            or normalized_report.normalized_type
            != disclosure.normalized_type
            or normalized_report.is_correction
            != disclosure.is_correction
            or normalized_report.correction_kind
            is not disclosure.correction_kind
        ):
            raise OutputValidationError(
                "malformed portfolio submission provenance: typed "
                f"submission {disclosure.submission_id} classification "
                "does not match its report name"
            )

    evidence_by_id = {record.evidence_id: record for record in bundle.evidence}
    for record in bundle.evidence:
        if record.run_id != context.run_id:
            raise OutputValidationError(
                f"evidence {record.evidence_id} run_id does not match run context"
            )
        if (
            not isinstance(record.stage, str)
            or not record.stage.strip()
            or record.stage != context.stage
        ):
            raise OutputValidationError(
                f"evidence {record.evidence_id} stage does not match run context"
            )
        if record.evidence_id != _expected_evidence_id(record):
            raise OutputValidationError(
                f"evidence {record.evidence_id} does not match its "
                "canonical identity"
            )
        if (
            _looks_like_submission_metric_evidence(record)
            and not _is_submission_metric_evidence(record)
        ):
            raise OutputValidationError(
                f"evidence {record.evidence_id} has malformed portfolio "
                "submission provenance"
            )
    for submission_id, anchor in typed_submissions.items():
        submission = anchor.disclosure
        records = [
            record
            for record in bundle.evidence
            if (
                record.submission_id == submission_id
                and _is_submission_metric_evidence(record)
            )
        ]
        expected_claim = (
            "PORTFOLIO_CORRECTION_SUBMISSION"
            if submission.is_correction
            else "PORTFOLIO_SUBMISSION"
        )
        if (
            len(records) != 1
            or records[0].corp_code != submission.corp_code
            or records[0].claim_code != expected_claim
            or records[0].event_id != anchor.event_id
        ):
            raise OutputValidationError(
                "malformed portfolio submission provenance: typed "
                f"submission {submission_id} is not bound to exactly "
                "one portfolio source evidence record"
            )
    for record in bundle.evidence:
        if not _is_submission_metric_evidence(record):
            continue
        anchor = typed_submissions.get(record.submission_id)
        if (
            anchor is None
            or anchor.disclosure.corp_code != record.corp_code
            or anchor.event_id != record.event_id
            or record.claim_code
            != (
                "PORTFOLIO_CORRECTION_SUBMISSION"
                if anchor.disclosure.is_correction
                else "PORTFOLIO_SUBMISSION"
            )
        ):
            raise OutputValidationError(
                "malformed portfolio submission provenance: portfolio "
                f"source evidence {record.evidence_id} is not bound to "
                "exactly one typed submission anchor"
            )
    _validate_parent_graph(bundle)
    evidence_event_corps = _validate_evidence_owner_graph(evidence_by_id)

    result_event_ids = [result.event_id for result in bundle.results]
    if len(result_event_ids) != len(set(result_event_ids)):
        raise OutputValidationError("duplicate event_id in analysis results")
    used_f1_count_ids: set[str] = set()
    used_f1_window_ids: set[str] = set()
    used_f1_event_ids: set[str] = set()
    for result in bundle.results:
        if result.scope is not context.scope:
            raise OutputValidationError(
                f"result {result.event_id} scope does not match run context"
            )
        _require_references(
            owner=f"result {result.event_id}",
            references=result.evidence_ids,
            known_evidence_ids=known_evidence_ids,
        )
        if len(result.evidence_ids) != len(set(result.evidence_ids)):
            raise OutputValidationError(
                f"result {result.event_id} has duplicate evidence IDs"
            )
        _require_owned_references(
            owner=f"result {result.event_id}",
            references=result.evidence_ids,
            evidence_by_id=evidence_by_id,
            event_id=result.event_id,
            corp_code=result.corp_code,
        )
        for signal in result.signals:
            signal_owner = f"result {result.event_id} signal {signal.code}"
            if (
                signal.evaluation_status is EvaluationStatus.TRIGGERED
                and not signal.evidence_ids
            ):
                raise OutputValidationError(
                    f"result {result.event_id} triggered signal {signal.code} "
                    "requires direct evidence"
                )
            _require_references(
                owner=signal_owner,
                references=signal.evidence_ids,
                known_evidence_ids=known_evidence_ids,
            )
            if not set(signal.evidence_ids).issubset(result.evidence_ids):
                raise OutputValidationError(
                    f"{signal_owner} evidence coverage is absent from result evidence"
                )
            _require_owned_references(
                owner=signal_owner,
                references=signal.evidence_ids,
                evidence_by_id=evidence_by_id,
                event_id=result.event_id,
                corp_code=result.corp_code,
            )
        f1_count_ids, f1_window_ids, f1_event_ids = (
            _validate_result_f1(result, evidence_by_id)
        )
        used_f1_count_ids.update(f1_count_ids)
        used_f1_window_ids.update(f1_window_ids)
        used_f1_event_ids.update(f1_event_ids)

    expected_f1_evidence_ids = {
        record.evidence_id
        for record in bundle.evidence
        if record.claim_code in _F1_EVIDENCE_CLAIMS
    }
    if expected_f1_evidence_ids != (
        used_f1_count_ids | used_f1_window_ids | used_f1_event_ids
    ):
        raise OutputValidationError(
            "F1 evidence must be fully consumed by validated result chains"
        )

    result_event_corps = {result.event_id: result.corp_code for result in bundle.results}
    for event_id, corp_code in evidence_event_corps.items():
        previous = result_event_corps.get(event_id)
        if previous is not None and previous != corp_code:
            raise OutputValidationError(
                f"event {event_id} has inconsistent result/evidence company ownership"
            )

    if not bundle.portfolio_analyses:
        raise OutputValidationError("at least one portfolio analysis is required")
    if len(bundle.portfolio_analyses) > len(AnalysisScope):
        raise OutputValidationError("at most one analysis per scope is allowed")
    scopes = [analysis.scope for analysis in bundle.portfolio_analyses]
    if len(scopes) != len(set(scopes)):
        raise OutputValidationError("portfolio analyses contain duplicate scope")
    if context.scope not in scopes:
        raise OutputValidationError(
            "portfolio analyses must include the current run scope"
        )
    unknown_anchor_scopes = sorted(
        {
            anchor.scope.value
            for anchor in bundle.submissions
            if anchor.scope not in scopes
        }
    )
    if unknown_anchor_scopes:
        raise OutputValidationError(
            "typed submission anchors contain scopes without portfolio "
            "analyses: " + ", ".join(unknown_anchor_scopes)
        )
    known_event_ids = set(result_event_ids) | {
        record.event_id
        for record in bundle.evidence
        if record.event_id is not None
    }
    scope_by_event_id: dict[str, AnalysisScope] = {}
    scope_by_evidence_id: dict[str, AnalysisScope] = {}
    for analysis in bundle.portfolio_analyses:
        if analysis.run_id != context.run_id:
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} run_id does not match"
            )
        if (
            len(analysis.representative_event_ids) > 3
            or len(analysis.representative_event_ids)
            != len(set(analysis.representative_event_ids))
        ):
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} must have at most "
                "three unique representative events"
            )
        analysis_event_ids = set(analysis.representative_event_ids) | {
            event_id
            for metric in analysis.metrics
            for event_id in metric.event_ids
        }
        analysis_corp_codes = {
            corp_code
            for event_id in analysis_event_ids
            if (
                corp_code := result_event_corps.get(
                    event_id,
                    evidence_event_corps.get(event_id),
                )
            )
            is not None
        }
        for event_id in sorted(analysis_event_ids):
            previous_scope = scope_by_event_id.setdefault(event_id, analysis.scope)
            if previous_scope is not analysis.scope:
                raise OutputValidationError(
                    f"event {event_id} is shared across portfolio scopes"
                )
        known_analysis_events = known_event_ids
        unknown_representatives = sorted(
            set(analysis.representative_event_ids) - known_analysis_events
        )
        if unknown_representatives:
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} has unknown "
                "representative events: "
                + ", ".join(unknown_representatives)
            )
        metric_by_code = {
            metric.metric_code: metric for metric in analysis.metrics
        }
        for field in _PORTFOLIO_SUMMARY_FIELDS:
            summary_value = getattr(analysis, field)
            if summary_value is None:
                continue
            metric = metric_by_code.get(field)
            if metric is None or metric.count != summary_value:
                raise OutputValidationError(
                    f"portfolio analysis {analysis.scope.value} field {field} "
                    "must match its metric count"
                )
        for metric in analysis.metrics:
            unknown_events = sorted(set(metric.event_ids) - known_event_ids)
            if unknown_events:
                raise OutputValidationError(
                    f"portfolio metric {analysis.scope.value}/"
                    f"{metric.metric_code} references unknown events: "
                    + ", ".join(unknown_events)
                )
            _require_references(
                owner=f"portfolio metric {analysis.scope.value}/{metric.metric_code}",
                references=metric.evidence_ids,
                known_evidence_ids=known_evidence_ids,
            )
            metric_event_ids = set(metric.event_ids)
            closure_ids = _evidence_closure_ids(
                metric.evidence_ids,
                evidence_by_id,
            )
            for closure_id in closure_ids:
                closure_record = evidence_by_id[closure_id]
                if closure_record.corp_code is not None:
                    analysis_corp_codes.add(closure_record.corp_code)
                if (
                    _is_submission_metric_evidence(closure_record)
                    and metric.metric_code
                    not in _allowed_submission_metric_codes(
                        closure_record
                    )
                ):
                    raise OutputValidationError(
                        f"portfolio metric {analysis.scope.value}/"
                        f"{metric.metric_code} cannot use submission "
                        f"evidence {closure_id}"
                    )
            for evidence_id in sorted(closure_ids):
                previous_scope = scope_by_evidence_id.setdefault(
                    evidence_id,
                    analysis.scope,
                )
                if previous_scope is not analysis.scope:
                    raise OutputValidationError(
                        f"evidence {evidence_id} is shared across portfolio scopes"
                    )
            for evidence_id in metric.evidence_ids:
                record = evidence_by_id[evidence_id]
                if (
                    record.evidence_phase == "source"
                    and record.claim_code.startswith("PORTFOLIO_")
                    and not _is_submission_metric_evidence(record)
                ):
                    raise OutputValidationError(
                        f"portfolio metric {analysis.scope.value}/"
                        f"{metric.metric_code} has malformed portfolio "
                        f"source evidence {evidence_id}"
                    )
                if record.event_id is not None:
                    if (
                        analysis.scope is context.scope
                        and not _is_submission_metric_evidence(record)
                        and not any(
                            evidence_id in result.evidence_ids
                            for result in bundle.results
                        )
                    ):
                        raise OutputValidationError(
                            f"portfolio metric {analysis.scope.value}/"
                            f"{metric.metric_code} evidence {evidence_id} "
                            "is not part of a validated result"
                        )
                    if record.event_id not in metric_event_ids:
                        raise OutputValidationError(
                            f"portfolio metric {analysis.scope.value}/"
                            f"{metric.metric_code} evidence {evidence_id} "
                            "belongs to another event"
                        )
                    expected_corp = result_event_corps.get(
                        record.event_id,
                        evidence_event_corps.get(record.event_id),
                    )
                    if expected_corp is None or record.corp_code != expected_corp:
                        raise OutputValidationError(
                            f"portfolio metric {analysis.scope.value}/"
                            f"{metric.metric_code} evidence {evidence_id} "
                            "has inconsistent company ownership"
                        )
                    continue
                if _is_portfolio_submission_evidence(record):
                    continue
                closure_event_ids = {
                    evidence_by_id[closure_id].event_id
                    for closure_id in closure_ids
                    if evidence_by_id[closure_id].event_id is not None
                }
                if not closure_event_ids or not closure_event_ids.issubset(
                    metric_event_ids
                ):
                    raise OutputValidationError(
                        f"portfolio metric {analysis.scope.value}/"
                        f"{metric.metric_code} portfolio calculation "
                        "does not belong to its event IDs"
                    )

        if len(analysis_corp_codes) > analysis.company_count:
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} company_count "
                "is smaller than its evidence-backed company scope"
            )

        submission_metric = metric_by_code["submission_count"]
        event_metric = metric_by_code["event_count"]
        correction_metric = metric_by_code[
            "correction_submission_count"
        ]
        overcount_metric = metric_by_code[
            "submission_overcount_rate_pct"
        ]

        def submission_records(metric: Any) -> dict[str, Any]:
            records = [
                evidence_by_id[evidence_id]
                for evidence_id in _evidence_closure_ids(
                    metric.evidence_ids,
                    evidence_by_id,
                )
                if _is_submission_metric_evidence(
                    evidence_by_id[evidence_id]
                )
            ]
            by_submission = {
                record.submission_id: record for record in records
            }
            if len(records) != len(by_submission):
                raise OutputValidationError(
                    f"portfolio metric {analysis.scope.value}/"
                    f"{metric.metric_code} has duplicate submission "
                    "provenance"
                )
            return by_submission

        submissions = submission_records(submission_metric)
        scoped_typed_submission_ids = {
            anchor.disclosure.submission_id
            for anchor in bundle.submissions
            if anchor.scope is analysis.scope
        }
        if set(submissions) != scoped_typed_submission_ids:
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} submission "
                "metric does not cover the typed submission scope"
            )
        corrections = {
            submission_id: record
            for submission_id, record in submissions.items()
            if record.claim_code
            == "PORTFOLIO_CORRECTION_SUBMISSION"
        }
        if analysis.scope is context.scope:
            for result in bundle.results:
                event_submission_records = [
                    record
                    for record in submissions.values()
                    if record.event_id == result.event_id
                ]
                original_records = [
                    record
                    for record in event_submission_records
                    if record.claim_code == "PORTFOLIO_SUBMISSION"
                ]
                correction_records_for_event = [
                    record
                    for record in event_submission_records
                    if record.claim_code
                    == "PORTFOLIO_CORRECTION_SUBMISSION"
                ]
                latest_record = submissions.get(
                    result.latest_submission_id
                )
                expected_latest_claim = (
                    "PORTFOLIO_CORRECTION_SUBMISSION"
                    if result.correction_count
                    else "PORTFOLIO_SUBMISSION"
                )
                if (
                    len(event_submission_records)
                    != result.correction_count + 1
                    or len(original_records) != 1
                    or len(correction_records_for_event)
                    != result.correction_count
                    or latest_record is None
                    or latest_record.event_id != result.event_id
                    or latest_record.claim_code != expected_latest_claim
                ):
                    raise OutputValidationError(
                        f"portfolio analysis {analysis.scope.value} has "
                        "malformed portfolio submission provenance for "
                        f"result {result.event_id}"
                    )
        correction_records = submission_records(correction_metric)
        overcount_records = submission_records(overcount_metric)
        corrected_event_ids = {
            record.event_id
            for record in corrections.values()
            if record.event_id is not None
        }
        events_with_correction_metric = metric_by_code[
            "events_with_correction"
        ]
        if (
            submission_metric.count != len(submissions)
            or correction_metric.count != len(corrections)
            or set(correction_records) != set(corrections)
            or set(overcount_records) != set(submissions)
            or set(correction_metric.event_ids)
            != corrected_event_ids
            or set(events_with_correction_metric.event_ids)
            != corrected_event_ids
            or events_with_correction_metric.count
            != len(corrected_event_ids)
        ):
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} submission "
                "metrics do not match their source evidence"
            )

        event_ids = set(submission_metric.event_ids)
        if (
            set(event_metric.event_ids) != event_ids
            or event_metric.count != len(event_ids)
            or (
                analysis.scope is context.scope
                and event_ids != set(result_event_ids)
            )
        ):
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} event_count "
                "does not match its event IDs"
            )
        expected_overcount = len(submissions) - len(event_ids)
        expected_rate = (
            (
                Decimal(expected_overcount)
                / Decimal(len(submissions))
                * Decimal("100")
            ).quantize(
                Decimal("0.0000000001"),
                rounding=ROUND_HALF_UP,
            )
            if submissions
            else None
        )
        if (
            overcount_metric.count != expected_overcount
            or overcount_metric.denominator != len(submissions)
            or overcount_metric.rate_pct != expected_rate
        ):
            raise OutputValidationError(
                f"portfolio analysis {analysis.scope.value} submission "
                "overcount metric is inconsistent"
            )

    fallback_count = sum(
        narrative.llm_fallback_count_increment for narrative in bundle.narratives
    )
    if fallback_count != run_log.llm_fallback_count:
        raise OutputValidationError(
            "run_log llm_fallback_count must equal narrative fallback increments"
        )
    current_event_ids = set(result_event_ids)
    for index, narrative in enumerate(bundle.narratives):
        _require_references(
            owner=f"narrative {index}",
            references=narrative.response.evidence_ids,
            known_evidence_ids=known_evidence_ids,
        )
        narrative_event_ids = {
            record.event_id
            for record in bundle.evidence
            if record.evidence_id in narrative.response.evidence_ids
            and record.event_id is not None
        }
        if not narrative_event_ids.issubset(current_event_ids):
            raise OutputValidationError(
                f"narrative {index} references an event outside the current scope"
            )

    return bundle


__all__ = [
    "EVIDENCE_HEADERS",
    "OUTPUT_FILENAMES",
    "PORTFOLIO_HEADERS",
    "SIGNAL_HEADERS",
    "OutputContractError",
    "OutputExistsError",
    "OutputManifest",
    "OutputValidationError",
    "canonical_json",
    "csv_scalar",
    "pipe_join",
    "validate_reporting_bundle",
    "validate_safe_run_id",
]
