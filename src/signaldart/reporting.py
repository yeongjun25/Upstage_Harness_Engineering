"""Deterministic, evidence-aware renderers for SignalDART outputs."""

from __future__ import annotations

import csv
import errno
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, DecimalException, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Sequence

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema import ValidationError as JsonSchemaValidationError

from signaldart.output_contracts import (
    EVIDENCE_HEADERS,
    OUTPUT_FILENAMES,
    PORTFOLIO_HEADERS,
    SIGNAL_HEADERS,
    OutputExistsError,
    OutputManifest,
    OutputValidationError,
    canonical_json,
    csv_scalar,
    pipe_join,
    validate_reporting_bundle,
    validate_safe_run_id,
)
from signaldart.schemas import (
    AnalysisResult,
    AnalysisScope,
    ChangeDimension,
    EvaluationStatus,
    EvidenceRecord,
    NarrativeResult,
    PortfolioAnalysis,
    PortfolioMetric,
    ReportingBundle,
    ReviewPriority,
    RunContext,
    RunLog,
)


ANALYSIS_HEADINGS = (
    "분석 범위",
    "파일럿에서 발견한 규칙 누락 유형",
    "관심기업 실행 관찰",
    "해석",
    "시스템 반영",
    "한계",
)

DISCLAIMER = "\n".join(
    (
        "본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며,",
        "투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤",
        "사람이 최종 판단해야 합니다.",
    )
)

DATA_MISSING = "데이터 없음"
OTHER_SCOPE_ABSENT = "이번 실행 범위 아님"
STATIC_CLAIM_ALLOWLIST = frozenset(
    {
        "replay",
        "F1",
        "F2",
        "F3",
        "F4",
        "F5",
        "없음",
        "8개 기업",
        OTHER_SCOPE_ABSENT,
        DISCLAIMER,
    }
)

REQUIRED_METRIC_CODES = (
    "submission_count",
    "event_count",
    "correction_submission_count",
    "events_with_correction",
    "submission_overcount_rate_pct",
    "dimension_count_amount",
    "dimension_count_schedule",
    "dimension_count_purpose",
    "dimension_count_maturity_options",
    "dimension_count_counterparty",
    "dimension_count_collateral",
    "compound_change_event_count",
    "repeated_cb_company_count",
    "signal_count_F1",
    "signal_count_F2",
    "signal_count_F3",
    "signal_count_F4",
    "signal_count_F5",
    "cross_dimension_priority_count",
    "data_complete_count",
    "data_partial_count",
    "data_failed_count",
)
_METRIC_ORDER = {
    metric_code: index
    for index, metric_code in enumerate(REQUIRED_METRIC_CODES)
}
_DIMENSION_ORDER = {
    dimension: index
    for index, dimension in enumerate(ChangeDimension)
}

_ASSET_ROOT = Path(__file__).resolve().parents[2] / "assets"
_DYNAMIC_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"\d{4}-\d{2}-\d{2}"
    r"(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?"
    r"|[+-]?0[xX][0-9A-Fa-f]+%?"
    r"|[+-]?(?:\d[\d,]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?"
    r")(?=(?:건|개|원|일|회|배)?(?:\s|[.,:;)\]}]|[가-힣]|$))"
)
_EVIDENCE_ID_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])(EV-[A-Za-z0-9][A-Za-z0-9._-]*)(?![A-Za-z0-9_])"
)
_RUNNER_RUN_ID_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(run-\d{8}T\d{12}[+-]\d{4}-[0-9A-Fa-f]{12})"
    r"(?![A-Za-z0-9_])"
)
_STATIC_SIGNAL_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])F[1-5](?![A-Za-z0-9_])"
)
_SUSPICIOUS_DIGIT_TOKEN = re.compile(
    r"[A-Za-z0-9_./+-]*\d[A-Za-z0-9_./+-]*"
)
_PRIORITY_RANK = {
    ReviewPriority.INFO: 0,
    ReviewPriority.WATCH: 1,
    ReviewPriority.REVIEW: 2,
    ReviewPriority.PRIORITY_REVIEW: 3,
}


def _display(value: Any) -> str:
    if value is None:
        return DATA_MISSING
    if isinstance(value, Enum):
        return _display(value.value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return pipe_join(list(value))
    return str(value)


def _value_key(value: Any) -> tuple[str, str]:
    if value is None:
        return ("none", "")
    if isinstance(value, Enum):
        return _value_key(value.value)
    if isinstance(value, datetime):
        return ("datetime", value.isoformat())
    if isinstance(value, date):
        return ("date", value.isoformat())
    if isinstance(value, Decimal):
        return ("number", format(value, "f"))
    if isinstance(value, bool):
        return ("bool", "true" if value else "false")
    if isinstance(value, int):
        return ("number", str(value))
    if isinstance(value, float):
        return ("number", str(value))
    if isinstance(value, str):
        return ("string", value)
    if isinstance(value, (list, tuple)):
        return ("list", pipe_join(list(value)))
    return (type(value).__name__, csv_scalar(value))


def _normalized_number(value: Decimal) -> str:
    return "0" if value == 0 else format(value.normalize(), "f")


def _dynamic_token_key(token: str) -> tuple[str, str]:
    normalized = unicodedata.normalize("NFKC", token)
    value_text = normalized.removesuffix("%")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value_text):
        try:
            return ("date", date.fromisoformat(value_text).isoformat())
        except ValueError:
            return ("unsupported", normalized.casefold())
    if "T" in value_text and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
        r"(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?",
        value_text,
    ):
        try:
            parsed = datetime.fromisoformat(value_text.replace("Z", "+00:00"))
        except ValueError:
            return ("unsupported", normalized.casefold())
        return ("datetime", parsed.isoformat())
    if re.fullmatch(r"[+-]?0[xX][0-9A-Fa-f]+", value_text):
        return ("unsupported", normalized.casefold())

    exponent_parts = re.split(r"[eE]", value_text, maxsplit=1)
    mantissa = exponent_parts[0].removeprefix("+").removeprefix("-")
    integer_part = mantissa.split(".", 1)[0]
    if "," in mantissa and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", integer_part):
        return ("unsupported", normalized.casefold())
    if "," in mantissa.split(".", 1)[-1] and "." in mantissa:
        return ("unsupported", normalized.casefold())
    try:
        number = Decimal(value_text.replace(",", ""))
    except InvalidOperation:
        return ("unsupported", normalized.casefold())
    if not number.is_finite():
        return ("unsupported", normalized.casefold())
    try:
        return ("number", _normalized_number(number))
    except DecimalException:
        return ("unsupported", normalized.casefold())


@dataclass(frozen=True)
class _DynamicToken:
    display: str
    key: tuple[str, str]


def _dynamic_tokens(text: str) -> list[_DynamicToken]:
    """Lex every digit-bearing prose token without accepting substrings."""

    normalized = unicodedata.normalize("NFKC", text)
    covered_digits: set[int] = set()
    located: list[tuple[int, _DynamicToken]] = []

    for match in _RUNNER_RUN_ID_TOKEN.finditer(normalized):
        display = match.group(1)
        located.append(
            (
                match.start(1),
                _DynamicToken(display, ("identifier", display.casefold())),
            )
        )
        covered_digits.update(
            index
            for index in range(match.start(1), match.end(1))
            if normalized[index].isdigit()
        )

    for match in _EVIDENCE_ID_TOKEN.finditer(normalized):
        display = match.group(1)
        located.append(
            (match.start(1), _DynamicToken(display, ("identifier", display)))
        )
        covered_digits.update(
            index
            for index in range(match.start(1), match.end(1))
            if normalized[index].isdigit()
        )

    for match in _STATIC_SIGNAL_TOKEN.finditer(normalized):
        covered_digits.update(
            index
            for index in range(match.start(), match.end())
            if normalized[index].isdigit()
        )

    for match in _DYNAMIC_TOKEN.finditer(normalized):
        start, end = match.span(1)
        digit_positions = {
            index
            for index in range(start, end)
            if normalized[index].isdigit()
        }
        if digit_positions & covered_digits:
            continue
        display = match.group(1)
        located.append((start, _DynamicToken(display, _dynamic_token_key(display))))
        covered_digits.update(digit_positions)

    for match in _SUSPICIOUS_DIGIT_TOKEN.finditer(normalized):
        uncovered = [
            index
            for index in range(match.start(), match.end())
            if normalized[index].isdigit() and index not in covered_digits
        ]
        if not uncovered:
            continue
        display = match.group(0)
        located.append(
            (
                match.start(),
                _DynamicToken(
                    display,
                    ("unsupported", display.casefold()),
                ),
            )
        )
        covered_digits.update(uncovered)

    return [token for _, token in sorted(located, key=lambda item: item[0])]


def _atomic_values(value: Any) -> tuple[Any, ...]:
    if isinstance(value, dict):
        return tuple(
            item
            for key in sorted(value)
            for item in _atomic_values(value[key])
        )
    if isinstance(value, (list, tuple)):
        return tuple(item for value_item in value for item in _atomic_values(value_item))
    return () if value is None else (value,)


def _record_candidate_values(record: EvidenceRecord) -> tuple[Any, ...]:
    return (
        *_atomic_values(record.normalized_value),
        *_atomic_values(record.result),
        record.evidence_id,
        record.event_id,
        record.submission_id,
        record.source_submission_id,
    )


@dataclass(frozen=True)
class _RegisteredClaim:
    kind: str
    display: str
    expected_key: tuple[str, str] | None = None
    source: Any = None
    field: str | None = None
    evidence_ids: tuple[str, ...] = ()


class ClaimLedger:
    """Registers each dynamic interpolation against a typed source.

    Regex is used only to *locate* dynamic tokens in externally supplied prose.
    Acceptance is based on exact typed values from the referenced evidence,
    metric, portfolio, result, or execution object.
    """

    def __init__(self, evidence: Sequence[EvidenceRecord] = ()) -> None:
        self._evidence_by_id = {record.evidence_id: record for record in evidence}
        if len(self._evidence_by_id) != len(evidence):
            raise OutputValidationError("claim ledger received duplicate evidence IDs")
        self._claims: list[_RegisteredClaim] = []

    @property
    def claims(self) -> tuple[_RegisteredClaim, ...]:
        return tuple(self._claims)

    def _field_claim(
        self,
        kind: str,
        source: Any,
        field: str,
        *,
        suffix: str = "",
    ) -> str:
        value = getattr(source, field)
        rendered = _display(value)
        if value is not None:
            rendered += suffix
        self._claims.append(
            _RegisteredClaim(
                kind=kind,
                display=rendered,
                expected_key=_value_key(value),
                source=source,
                field=field,
            )
        )
        return rendered

    def execution(
        self,
        source: RunContext | RunLog,
        field: str,
        *,
        suffix: str = "",
    ) -> str:
        return self._field_claim("execution", source, field, suffix=suffix)

    def portfolio(
        self,
        source: PortfolioAnalysis,
        field: str,
        *,
        suffix: str = "",
    ) -> str:
        return self._field_claim("portfolio", source, field, suffix=suffix)

    def metric(
        self,
        source: PortfolioMetric,
        field: str,
        *,
        suffix: str = "",
    ) -> str:
        if field not in {
            "metric_code",
            "count",
            "denominator",
            "rate_pct",
            "event_ids",
            "evidence_ids",
        }:
            raise OutputValidationError(f"unsupported metric claim field: {field}")
        return self._field_claim("metric", source, field, suffix=suffix)

    def result(
        self,
        source: AnalysisResult,
        field: str,
        *,
        suffix: str = "",
    ) -> str:
        return self._field_claim("result", source, field, suffix=suffix)

    def static(self, text: str) -> str:
        if text not in STATIC_CLAIM_ALLOWLIST:
            raise OutputValidationError(f"text is not in the static claim allowlist: {text}")
        self._claims.append(_RegisteredClaim(kind="static", display=text))
        return text

    def ordinal(self, index: int, total: int) -> str:
        """Register one position from a renderer-owned finite sequence."""

        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or isinstance(total, bool)
            or not isinstance(total, int)
            or total < 1
            or not 1 <= index <= total
        ):
            raise OutputValidationError(
                "ordinal requires integer values satisfying 1 <= index <= total"
            )
        rendered = str(index)
        self._claims.append(
            _RegisteredClaim(
                kind="ordinal",
                display=rendered,
                expected_key=_value_key(index),
                source=(index, total),
            )
        )
        return rendered

    def _direct_evidence(self, evidence_ids: Sequence[str]) -> list[EvidenceRecord]:
        if not evidence_ids:
            raise OutputValidationError("dynamic evidence claim has no evidence IDs")
        unknown = sorted(set(evidence_ids) - set(self._evidence_by_id))
        if unknown:
            raise OutputValidationError(
                f"claim references unknown evidence IDs: {', '.join(unknown)}"
            )
        return [self._evidence_by_id[evidence_id] for evidence_id in evidence_ids]

    def _known_evidence(self, evidence_ids: Sequence[str]) -> list[EvidenceRecord]:
        """Return the complete parent closure for calculation-root claims."""

        roots = self._direct_evidence(evidence_ids)
        seen: set[str] = set()
        records: list[EvidenceRecord] = []

        def visit(record: EvidenceRecord) -> None:
            if record.evidence_id in seen:
                return
            seen.add(record.evidence_id)
            records.append(record)
            for parent_id in record.parent_evidence_ids:
                parent = self._evidence_by_id.get(parent_id)
                if parent is None:
                    raise OutputValidationError(
                        f"claim evidence parent does not resolve: {parent_id}"
                    )
                visit(parent)

        for root in roots:
            visit(root)
        return records

    def evidence_value(
        self,
        value: Any,
        evidence_ids: Sequence[str],
        *,
        suffix: str = "",
    ) -> str:
        if value is None:
            self._claims.append(
                _RegisteredClaim(
                    kind="evidence",
                    display=DATA_MISSING,
                    expected_key=_value_key(None),
                    evidence_ids=tuple(sorted(set(evidence_ids))),
                )
            )
            return DATA_MISSING
        records = self._known_evidence(evidence_ids)
        expected_key = _value_key(value)
        matching = [
            record
            for record in records
            if any(_value_key(candidate) == expected_key for candidate in _record_candidate_values(record))
        ]
        if not matching:
            rendered = _display(value)
            raise OutputValidationError(
                f"dynamic value {rendered} is not present in referenced evidence"
            )
        rendered = _display(value) + suffix
        self._claims.append(
            _RegisteredClaim(
                kind="evidence",
                display=rendered,
                expected_key=expected_key,
                evidence_ids=tuple(sorted(record.evidence_id for record in matching)),
            )
        )
        return rendered

    def evidence_text(self, text: str, evidence_ids: Sequence[str]) -> str:
        records = self._known_evidence(evidence_ids)
        candidate_keys: dict[tuple[str, str], list[str]] = {}
        for record in records:
            for candidate in _record_candidate_values(record):
                if candidate is None:
                    continue
                for token in _dynamic_tokens(_display(candidate)):
                    candidate_keys.setdefault(token.key, []).append(record.evidence_id)

        for token in _dynamic_tokens(text):
            matches = candidate_keys.get(token.key, [])
            if not matches:
                raise OutputValidationError(
                    f"unregistered dynamic value in narrative: {token.display}"
                )
            self._claims.append(
                _RegisteredClaim(
                    kind="evidence_text",
                    display=token.display,
                    expected_key=token.key,
                    evidence_ids=tuple(sorted(set(matches))),
                )
            )
        return text

    def evidence_ids(self, evidence_ids: Sequence[str]) -> str:
        """Register displayed provenance identifiers as resolving references."""

        records = self._direct_evidence(evidence_ids)
        rendered = pipe_join([record.evidence_id for record in records])
        self._claims.append(
            _RegisteredClaim(
                kind="evidence_ids",
                display=rendered,
                evidence_ids=tuple(sorted(record.evidence_id for record in records)),
            )
        )
        return rendered

    def correction_change_lines(self, event_id: str) -> list[str]:
        """Render exact before/after pairs from F5 diff parent evidence."""

        lines: list[str] = []
        diffs = sorted(
            (
                record
                for record in self._evidence_by_id.values()
                if record.event_id == event_id
                and record.claim_code == "F5_DIFF"
                and record.field_or_account is not None
            ),
            key=lambda record: (
                record.field_or_account or "",
                record.submission_id or "",
                record.evidence_id,
            ),
        )
        for diff in diffs:
            parents = [
                self._evidence_by_id[parent_id]
                for parent_id in diff.parent_evidence_ids
                if parent_id in self._evidence_by_id
            ]
            before = next(
                (
                    record
                    for record in parents
                    if record.claim_code
                    == f"F5_BEFORE:{diff.field_or_account}"
                ),
                None,
            )
            after = next(
                (
                    record
                    for record in parents
                    if record.claim_code
                    == f"F5_AFTER:{diff.field_or_account}"
                ),
                None,
            )
            if before is None or after is None:
                continue
            before_value = self.evidence_value(
                before.normalized_value,
                [before.evidence_id],
            )
            after_value = self.evidence_value(
                after.normalized_value,
                [after.evidence_id],
            )
            before_submission = self.evidence_value(
                before.source_submission_id or before.submission_id,
                [before.evidence_id],
            )
            after_submission = self.evidence_value(
                after.source_submission_id or after.submission_id,
                [after.evidence_id],
            )
            provenance = self.evidence_ids(
                [before.evidence_id, after.evidence_id, diff.evidence_id]
            )
            lines.append(
                f"  - {diff.field_or_account}: {before_value} → {after_value} "
                f"(접수번호 {before_submission} → {after_submission}) "
                f"[{provenance}]"
            )
        return lines

    def portfolio_text(self, text: str, analysis: PortfolioAnalysis) -> str:
        """Validate dynamic text embedded in an input limitation.

        A limitation may repeat only a typed portfolio date/count/rate. It may
        not smuggle a new numeric conclusion into the report.
        """

        sources: list[tuple[Any, str]] = [
            (analysis, "scope"),
            (analysis, "company_count"),
            (analysis, "query_start_date"),
            (analysis, "query_end_date"),
        ]
        sources.extend(
            (metric, field)
            for metric in analysis.metrics
            for field in ("count", "denominator", "rate_pct")
        )
        key_to_sources: dict[tuple[str, str], list[tuple[Any, str]]] = {}
        for source, field in sources:
            value = getattr(source, field)
            if value is not None:
                for token in _dynamic_tokens(_display(value)):
                    key_to_sources.setdefault(token.key, []).append((source, field))

        for token in _dynamic_tokens(text):
            candidates = key_to_sources.get(token.key, [])
            if not candidates:
                raise OutputValidationError(
                    f"unregistered dynamic value in portfolio text: {token.display}"
                )
            source, field = candidates[0]
            self._claims.append(
                _RegisteredClaim(
                    kind="portfolio_text",
                    display=token.display,
                    expected_key=_value_key(getattr(source, field)),
                    source=source,
                    field=field,
                )
            )
        return text

    def validate(self) -> None:
        """Re-check every registered typed source before publication."""

        for claim in self._claims:
            if claim.kind in {
                "execution",
                "portfolio",
                "metric",
                "result",
                "portfolio_text",
            }:
                current = getattr(claim.source, claim.field)
                if _value_key(current) != claim.expected_key:
                    raise OutputValidationError(
                        f"claim source changed before validation: {claim.kind}.{claim.field}"
                    )
            elif claim.kind == "evidence":
                if claim.expected_key == _value_key(None):
                    continue
                records = self._known_evidence(claim.evidence_ids)
                if not any(
                    _value_key(candidate) == claim.expected_key
                    for record in records
                    for candidate in _record_candidate_values(record)
                ):
                    raise OutputValidationError(
                        f"evidence claim no longer resolves: {claim.display}"
                    )
            elif claim.kind == "evidence_text":
                records = self._known_evidence(claim.evidence_ids)
                expected = claim.expected_key
                candidates = {
                    token.key
                    for record in records
                    for candidate in _record_candidate_values(record)
                    if candidate is not None
                    for token in _dynamic_tokens(_display(candidate))
                }
                if expected not in candidates:
                    raise OutputValidationError(
                        f"narrative claim no longer resolves: {claim.display}"
                    )
            elif claim.kind == "evidence_ids":
                self._known_evidence(claim.evidence_ids)
            elif claim.kind == "ordinal":
                index, total = claim.source
                if (
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or isinstance(total, bool)
                    or not isinstance(total, int)
                    or total < 1
                    or not 1 <= index <= total
                    or claim.display != str(index)
                    or claim.expected_key != _value_key(index)
                ):
                    raise OutputValidationError(
                        "ordinal claim changed before validation"
                    )

    def validate_document(self, text: str) -> None:
        """Reject any numeric/date token not produced by a registered claim."""

        registered = Counter(
            token.key
            for claim in self._claims
            for token in _dynamic_tokens(claim.display)
        )
        observed_tokens = _dynamic_tokens(text)
        observed = Counter(token.key for token in observed_tokens)
        unregistered = observed - registered
        if unregistered:
            remaining = unregistered.copy()
            displays: list[str] = []
            for token in observed_tokens:
                if remaining[token.key] <= 0:
                    continue
                displays.append(token.display)
                remaining[token.key] -= 1
            rendered = ", ".join(displays)
            raise OutputValidationError(
                f"document contains unregistered dynamic values: {rendered}"
            )


@dataclass(frozen=True)
class RenderedDocument:
    text: str
    ledger: ClaimLedger
    template_name: str

    def validate_reopened(self, reopened_text: str) -> None:
        if reopened_text != self.text:
            raise OutputValidationError(
                f"{self.template_name} changed between rendering and validation"
            )
        self.ledger.validate()
        self.ledger.validate_document(reopened_text)


def _read_template(name: str) -> str:
    path = _ASSET_ROOT / name
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise OutputValidationError(f"cannot read UTF-8 template {name}") from exc


def _as_analysis_sequence(
    analyses: PortfolioAnalysis | Sequence[PortfolioAnalysis],
) -> tuple[PortfolioAnalysis, ...]:
    if isinstance(analyses, PortfolioAnalysis):
        return (analyses,)
    return tuple(analyses)


def _metric_line(metric: PortfolioMetric, ledger: ClaimLedger) -> str:
    rate_suffix = "%" if metric.rate_pct is not None else ""
    return (
        f"- `{ledger.metric(metric, 'metric_code')}`: "
        f"count={ledger.metric(metric, 'count')}; "
        f"denominator={ledger.metric(metric, 'denominator')}; "
        f"rate_pct={ledger.metric(metric, 'rate_pct', suffix=rate_suffix)}; "
        f"event_ids={ledger.metric(metric, 'event_ids')}; "
        f"evidence_ids={ledger.metric(metric, 'evidence_ids')}"
    )


def _render_scope_observations(
    analysis: PortfolioAnalysis | None,
    ledger: ClaimLedger,
    *,
    pilot: bool,
    strict_evidence: bool,
) -> str:
    if analysis is None:
        return f"- {ledger.static(OTHER_SCOPE_ABSENT)}"

    lines = [
        f"- scope: {ledger.portfolio(analysis, 'scope')}",
        f"- 관찰 기업 수: {ledger.portfolio(analysis, 'company_count')}개",
        (
            "- 조회기간: "
            f"{ledger.portfolio(analysis, 'query_start_date')} ~ "
            f"{ledger.portfolio(analysis, 'query_end_date')}"
        ),
    ]
    if pilot:
        lines.extend(
            (
                "- 규칙 누락 관찰: 날짜 방향, 목적 구성, 담보, 상대방 entity/metadata를 분리합니다.",
                "- 파일럿은 규칙 설계·회귀 검증용이며 정확도 표본으로 사용하지 않습니다.",
            )
        )
    lines.append("- 관찰 사실:")
    metric_by_code = {metric.metric_code: metric for metric in analysis.metrics}
    for code in REQUIRED_METRIC_CODES:
        metric = metric_by_code.get(code)
        lines.append(
            _metric_line(metric, ledger)
            if metric is not None
            else f"- `{code}`: {DATA_MISSING}"
        )
    if analysis.representative_event_ids:
        lines.append(
            "- 대표 사건: "
            + ledger.portfolio(analysis, "representative_event_ids")
        )
    else:
        lines.append(f"- 대표 사건: {DATA_MISSING}")
    evidence_ids = sorted(
        {
            evidence_id
            for metric in analysis.metrics
            for evidence_id in metric.evidence_ids
        }
    )
    lines.append(
        "- 집계 evidence: "
        + (
            ledger.evidence_ids(evidence_ids)
            if evidence_ids and strict_evidence
            else pipe_join(evidence_ids) or DATA_MISSING
        )
    )
    return "\n".join(lines)


def _render_analysis_findings(
    analyses: PortfolioAnalysis | Sequence[PortfolioAnalysis],
    run_context: RunContext,
    *,
    evidence: Sequence[EvidenceRecord] = (),
) -> RenderedDocument:
    items = _as_analysis_sequence(analyses)
    if not items:
        raise OutputValidationError("analysis_findings requires at least one scope")
    if len({analysis.scope for analysis in items}) != len(items):
        raise OutputValidationError("analysis_findings received duplicate scopes")
    if any(analysis.run_id != run_context.run_id for analysis in items):
        raise OutputValidationError("analysis_findings run_id mismatch")

    ledger = ClaimLedger(evidence)
    by_scope = {analysis.scope: analysis for analysis in items}
    scope_lines = [
        f"- 실행 ID: {ledger.execution(run_context, 'run_id')}",
        f"- 현재 scope: {ledger.execution(run_context, 'scope')}",
        f"- Replay case/stage: {ledger.execution(run_context, 'case_id')} / "
        f"{ledger.execution(run_context, 'stage')}",
        "- 대상 공시: 전환사채권 발행결정 및 그 정정공시",
        "- 단위: 제출 버전과 실제 사건을 분리하며 scope별 분모를 합치지 않습니다.",
    ]
    pilot = by_scope.get(AnalysisScope.PILOT)
    watchlist = by_scope.get(AnalysisScope.WATCHLIST)
    strict_evidence = bool(evidence)
    pilot_text = _render_scope_observations(
        pilot,
        ledger,
        pilot=True,
        strict_evidence=strict_evidence,
    )
    watchlist_text = _render_scope_observations(
        watchlist,
        ledger,
        pilot=False,
        strict_evidence=strict_evidence,
    )

    limitation_lines: list[str] = []
    for analysis in sorted(items, key=lambda item: item.scope.value):
        if not analysis.limitations:
            limitation_lines.append(
                f"- {ledger.portfolio(analysis, 'scope')}: {DATA_MISSING}"
            )
            continue
        for limitation in analysis.limitations:
            limitation_lines.append(
                f"- {ledger.portfolio(analysis, 'scope')}: "
                f"{ledger.portfolio_text(limitation, analysis)}"
            )

    text = _read_template("analysis-findings-template.md").format(
        analysis_scope="\n".join(scope_lines),
        pilot_observations=pilot_text,
        watchlist_observations=watchlist_text,
        interpretation=(
            "관찰된 제출 버전 수와 실제 사건 수의 차이는 정정 제출을 별도 사건으로 "
            "세면 빈도가 부풀려질 수 있음을 뜻합니다. 이 문서는 검토 우선순위를 "
            "돕는 관찰 결과이며 기업 위험을 확정하지 않습니다."
        ),
        system_reflection=(
            "- F1은 submission_id가 아니라 event_id 기준으로 계산\n"
            "- F5는 정정 전후 변경 차원과 중요도를 분리\n"
            "- 금액·날짜·비율은 evidence 또는 scope별 metric에 연결\n"
            "- 파일럿과 관심기업 집계의 분자·분모를 결합하지 않음"
        ),
        limitations="\n".join(limitation_lines),
    )
    if not text.endswith("\n"):
        text += "\n"
    return RenderedDocument(
        text=text,
        ledger=ledger,
        template_name="analysis_findings.md",
    )


def generate_analysis_findings(
    analysis: PortfolioAnalysis | Sequence[PortfolioAnalysis],
    run_context: RunContext,
    *,
    evidence: Sequence[EvidenceRecord] = (),
) -> str:
    """Generate deterministic findings while keeping the original public API."""

    return _render_analysis_findings(
        analysis,
        run_context,
        evidence=evidence,
    ).text


def sort_daily_results(
    results: Sequence[AnalysisResult],
) -> list[AnalysisResult]:
    """Return the frozen presentation order required by the output contract."""

    def key(result: AnalysisResult) -> tuple[int, int, int, str, str]:
        triggered = {
            signal.code
            for signal in result.signals
            if signal.evaluation_status is EvaluationStatus.TRIGGERED
        }
        return (
            _PRIORITY_RANK[result.review_priority],
            len(triggered),
            int("F5" in triggered),
            result.latest_submission_id,
            result.event_id,
        )

    return sorted(results, key=key, reverse=True)


def _result_claim(
    ledger: ClaimLedger,
    result: AnalysisResult,
    field: str,
    *,
    strict_evidence: bool,
    suffix: str = "",
) -> str:
    value = getattr(result, field)
    if strict_evidence and value is not None:
        return ledger.evidence_value(
            value,
            result.evidence_ids,
            suffix=suffix,
        )
    return ledger.result(result, field, suffix=suffix)


def _render_event(
    result: AnalysisResult,
    ledger: ClaimLedger,
    *,
    strict_evidence: bool,
) -> str:
    triggered = sorted(
        signal.code
        for signal in result.signals
        if signal.evaluation_status is EvaluationStatus.TRIGGERED
    )
    not_evaluated = sorted(
        signal.code
        for signal in result.signals
        if signal.evaluation_status is EvaluationStatus.NOT_EVALUATED
    )
    warnings = sorted(warning.value for warning in result.warning_codes)
    rendered_triggered = pipe_join(
        [ledger.static(code) for code in triggered]
    ) or ledger.static("없음")
    rendered_not_evaluated = pipe_join(
        [ledger.static(code) for code in not_evaluated]
    ) or ledger.static("없음")
    evidence_ids = (
        ledger.evidence_ids(result.evidence_ids)
        if strict_evidence and result.evidence_ids
        else pipe_join(result.evidence_ids) or DATA_MISSING
    )
    if result.correction_count == 0:
        correction_lines = ["- 정정 전후 변경: 최초 제출 — 비교 대상 없음"]
    elif strict_evidence:
        traced_changes = ledger.correction_change_lines(result.event_id)
        correction_lines = (
            ["- 정정 전후 변경:", *traced_changes]
            if traced_changes
            else ["- 정정 전후 변경: 데이터 없음 (연결된 before/after evidence 없음)"]
        )
    else:
        correction_lines = ["- 정정 전후 변경: evidence.csv에서 확인"]
    return "\n".join(
        (
            (
                f"### {ledger.result(result, 'corp_name')} — "
                f"{ledger.result(result, 'review_priority')} / "
                f"{ledger.result(result, 'data_quality')}"
            ),
            "",
            (
                "- 사건 ID: "
                + _result_claim(
                    ledger,
                    result,
                    "event_id",
                    strict_evidence=strict_evidence,
                )
            ),
            (
                "- 최신 접수번호: "
                + _result_claim(
                    ledger,
                    result,
                    "latest_submission_id",
                    strict_evidence=strict_evidence,
                )
            ),
            (
                "- 접수일: "
                + _result_claim(
                    ledger,
                    result,
                    "filing_date",
                    strict_evidence=strict_evidence,
                )
            ),
            f"- 관찰 신호: {rendered_triggered}",
            f"- 평가 불가 신호: {rendered_not_evaluated}",
            (
                "- 권면총액(KRW): "
                + _result_claim(
                    ledger,
                    result,
                    "financing_amount_krw",
                    strict_evidence=strict_evidence,
                )
            ),
            (
                "- 총자산 대비 조달 비율: "
                + _result_claim(
                    ledger,
                    result,
                    "financing_to_assets_pct",
                    strict_evidence=strict_evidence,
                    suffix="%",
                )
            ),
            (
                "- 최근 CB 사건 수: "
                + _result_claim(
                    ledger,
                    result,
                    "cb_events_365d",
                    strict_evidence=strict_evidence,
                )
            ),
            *correction_lines,
            f"- warning: {pipe_join(warnings) or '없음'}",
            f"- evidence IDs: {evidence_ids}",
        )
    )


def _render_daily_review(
    results: Sequence[AnalysisResult],
    run_context: RunContext,
    *,
    evidence: Sequence[EvidenceRecord] | None = None,
    run_log: RunLog | None = None,
    narratives: Sequence[NarrativeResult] = (),
) -> RenderedDocument:
    strict_evidence = evidence is not None
    ledger = ClaimLedger(evidence or ())
    facts = [
        f"- 실행 ID: {ledger.execution(run_context, 'run_id')}",
        f"- 모드: {ledger.static('replay')}",
        f"- 기준시각: {ledger.execution(run_context, 'as_of_datetime')}",
        f"- case/stage: {ledger.execution(run_context, 'case_id')} / "
        f"{ledger.execution(run_context, 'stage')}",
        f"- 관심기업: {ledger.execution(run_context, 'watchlist_count')}개",
        f"- 신규 제출: {ledger.execution(run_context, 'new_submissions_found')}건",
    ]
    ordered_results = sort_daily_results(results)
    event_sections = (
        "\n\n".join(
            _render_event(
                result,
                ledger,
                strict_evidence=strict_evidence,
            )
            for result in ordered_results
        )
        if ordered_results
        else "- 신규 검토 사건 없음"
    )

    narrative_lines: list[str] = []
    narrative_count = len(narratives)
    for index, narrative in enumerate(narratives, start=1):
        rendered = ledger.evidence_text(
            narrative.rendered_text,
            narrative.response.evidence_ids,
        )
        ordinal = ledger.ordinal(index, narrative_count)
        narrative_lines.append(f"- 보조 설명 {ordinal}: {rendered}")
    if narrative_lines:
        event_sections += "\n\n### 검증된 보조 설명\n\n" + "\n".join(narrative_lines)

    if run_log is None:
        summary_lines = (
            f"- 처리 사건: {len(results)}",
            f"- 전체 상태: {DATA_MISSING}",
            f"- duplicate submissions skipped: {DATA_MISSING}",
            f"- Document AI fallback: {DATA_MISSING}",
            f"- LLM fallback: {DATA_MISSING}",
        )
    else:
        summary_lines = (
            f"- 처리 사건: {ledger.execution(run_log, 'events_processed')}",
            f"- 전체 상태: {ledger.execution(run_log, 'run_status')}",
            (
                "- duplicate submissions skipped: "
                f"{ledger.execution(run_log, 'duplicate_submissions_skipped')}"
            ),
            (
                "- Document AI fallback: "
                f"{ledger.execution(run_log, 'document_ai_fallback_count')}"
            ),
            f"- LLM fallback: {ledger.execution(run_log, 'llm_fallback_count')}",
        )

    quality_lines = [
        (
            "- 사건별 품질: "
            + (
                pipe_join(
                    (
                        f"{ledger.evidence_value(result.event_id, result.evidence_ids)}:"
                        f"{ledger.result(result, 'data_quality')}"
                    )
                    if strict_evidence
                    else (
                        f"{ledger.result(result, 'event_id')}:"
                        f"{ledger.result(result, 'data_quality')}"
                    )
                    for result in ordered_results
                )
                or DATA_MISSING
            )
        ),
        "- 수치와 날짜는 evidence.csv, 집계는 portfolio_summary.csv에서 확인합니다.",
        "- 이 결과는 예측·추천·자동 의사결정이 아닙니다.",
    ]
    text = _read_template("daily-review-template.md").format(
        execution_facts="\n".join(facts),
        event_sections=event_sections,
        execution_summary="\n".join(summary_lines),
        quality_and_limitations="\n".join(quality_lines),
        disclaimer=ledger.static(DISCLAIMER),
    )
    if not text.endswith("\n"):
        text += "\n"
    return RenderedDocument(
        text=text,
        ledger=ledger,
        template_name="daily_review.md",
    )


def generate_daily_review(
    results: list[AnalysisResult] | Sequence[AnalysisResult],
    run_context: RunContext,
    *,
    evidence: Sequence[EvidenceRecord] | None = None,
    run_log: RunLog | None = None,
    narratives: Sequence[NarrativeResult] = (),
) -> str:
    """Generate the human-first deterministic daily review."""

    return _render_daily_review(
        results,
        run_context,
        evidence=evidence,
        run_log=run_log,
        narratives=narratives,
    ).text


def _csv_text(
    headers: tuple[str, ...],
    rows: Iterable[dict[str, str]],
) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=list(headers),
        extrasaction="raise",
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def render_portfolio_csv(
    analyses: Sequence[PortfolioAnalysis],
) -> str:
    rows: list[dict[str, str]] = []
    for analysis in sorted(analyses, key=lambda item: item.scope.value):
        for metric in sorted(
            analysis.metrics,
            key=lambda item: (
                _METRIC_ORDER.get(item.metric_code, len(_METRIC_ORDER)),
                item.metric_code,
                _DIMENSION_ORDER.get(
                    item.dimension,
                    len(_DIMENSION_ORDER),
                ),
                item.dimension.value if item.dimension is not None else "",
            ),
        ):
            dimension = metric.dimension.value if metric.dimension is not None else None
            if metric.dimension is ChangeDimension.MATURITY_AND_OPTIONS:
                dimension = "maturity_options"
            rows.append(
                {
                    "run_id": csv_scalar(metric.run_id),
                    "scope": csv_scalar(metric.scope),
                    "metric_code": csv_scalar(metric.metric_code),
                    "dimension": csv_scalar(dimension),
                    "count": csv_scalar(metric.count),
                    "denominator": csv_scalar(metric.denominator),
                    "rate_pct": csv_scalar(metric.rate_pct),
                    "event_ids": pipe_join(metric.event_ids),
                    "evidence_ids": pipe_join(metric.evidence_ids),
                    "notes": csv_scalar(metric.notes),
                }
            )
    return _csv_text(PORTFOLIO_HEADERS, rows)


def render_signals_csv(
    results: Sequence[AnalysisResult],
    run_id: str,
) -> str:
    rows: list[dict[str, str]] = []
    for result in sorted(results, key=lambda item: item.event_id):
        by_status = {
            status: sorted(
                signal.code
                for signal in result.signals
                if signal.evaluation_status is status
            )
            for status in EvaluationStatus
        }
        rows.append(
            {
                "run_id": csv_scalar(run_id),
                "corp_code": csv_scalar(result.corp_code),
                "corp_name": csv_scalar(result.corp_name),
                "event_id": csv_scalar(result.event_id),
                "latest_rcept_no": csv_scalar(result.latest_submission_id),
                "filing_date": csv_scalar(result.filing_date),
                "review_priority": csv_scalar(result.review_priority),
                "data_quality": csv_scalar(result.data_quality),
                "triggered_signals": pipe_join(
                    by_status[EvaluationStatus.TRIGGERED]
                ),
                "not_evaluated_signals": pipe_join(
                    by_status[EvaluationStatus.NOT_EVALUATED]
                ),
                "warning_codes": pipe_join(
                    [warning.value for warning in result.warning_codes]
                ),
                "financing_amount_krw": csv_scalar(result.financing_amount_krw),
                "financing_to_assets_pct": csv_scalar(
                    result.financing_to_assets_pct
                ),
                "cb_events_365d": csv_scalar(result.cb_events_365d),
                "ocf_status": csv_scalar(result.ocf_status),
                "debt_ratio_change_pp": csv_scalar(result.debt_ratio_change_pp),
                "correction_count": csv_scalar(result.correction_count),
                "evidence_count": str(len(set(result.evidence_ids))),
                "not_applicable_signals": pipe_join(
                    by_status[EvaluationStatus.NOT_APPLICABLE]
                ),
            }
        )
    return _csv_text(SIGNAL_HEADERS, rows)


def render_evidence_csv(
    evidence: Sequence[EvidenceRecord],
) -> str:
    rows = [
        {
            "evidence_id": csv_scalar(record.evidence_id),
            "run_id": csv_scalar(record.run_id),
            "corp_code": csv_scalar(record.corp_code),
            "event_id": csv_scalar(record.event_id),
            "claim_code": csv_scalar(record.claim_code),
            "source_type": csv_scalar(record.source_type),
            "source_rcept_no": csv_scalar(record.source_submission_id),
            "field_or_account": csv_scalar(record.field_or_account),
            "raw_value": csv_scalar(record.raw_value),
            "normalized_value": csv_scalar(record.normalized_value),
            "unit": csv_scalar(record.unit),
            "formula": csv_scalar(record.formula),
            "result": csv_scalar(record.result),
            "source_location": csv_scalar(record.source_location),
            "confidence": csv_scalar(record.confidence),
            "parent_evidence_ids": pipe_join(record.parent_evidence_ids),
        }
        for record in sorted(evidence, key=lambda item: item.evidence_id)
    ]
    return _csv_text(EVIDENCE_HEADERS, rows)


@dataclass(frozen=True)
class _RenderedOutputs:
    text_by_name: dict[str, str]
    daily_review: RenderedDocument
    analysis_findings: RenderedDocument


def _bundle_with_output_path(
    bundle: ReportingBundle,
    final_directory: Path,
) -> ReportingBundle:
    final_path = str(final_directory.absolute())
    run_log = bundle.run_log.model_copy(
        update={
            "output_path": final_path,
            "portfolio_metrics_generated": True,
            "analysis_findings_generated": True,
        }
    )
    return bundle.model_copy(update={"run_log": run_log})


def _render_run_log_json(run_log: RunLog) -> str:
    payload = run_log.model_dump(mode="python")
    payload["warnings"] = sorted(
        warning.value if isinstance(warning, Enum) else str(warning)
        for warning in run_log.warnings
    )
    return canonical_json(payload, indent=2) + "\n"


def _render_all(bundle: ReportingBundle) -> _RenderedOutputs:
    daily = _render_daily_review(
        bundle.results,
        bundle.run_context,
        evidence=bundle.evidence,
        run_log=bundle.run_log,
        narratives=bundle.narratives,
    )
    analysis = _render_analysis_findings(
        bundle.portfolio_analyses,
        bundle.run_context,
        evidence=bundle.evidence,
    )
    text_by_name = {
        "daily_review.md": daily.text,
        "analysis_findings.md": analysis.text,
        "portfolio_summary.csv": render_portfolio_csv(
            bundle.portfolio_analyses
        ),
        "signals.csv": render_signals_csv(
            bundle.results,
            bundle.run_context.run_id,
        ),
        "evidence.csv": render_evidence_csv(bundle.evidence),
        "run_log.json": _render_run_log_json(bundle.run_log),
    }
    if tuple(text_by_name) != OUTPUT_FILENAMES:
        raise OutputValidationError("renderer did not produce the exact six outputs")
    return _RenderedOutputs(
        text_by_name=text_by_name,
        daily_review=daily,
        analysis_findings=analysis,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _build_output_manifest(directory: Path) -> OutputManifest:
    entries = list(directory.iterdir())
    names = {entry.name for entry in entries}
    if names != set(OUTPUT_FILENAMES) or len(entries) != len(OUTPUT_FILENAMES):
        raise OutputValidationError(
            "output directory must contain exactly six immediate files"
        )
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            raise OutputValidationError(
                f"output must be an immediate regular file: {entry.name}"
            )
    return OutputManifest(
        root=str(directory.resolve()),
        files=list(OUTPUT_FILENAMES),
        sha256_by_name={
            name: _sha256(directory / name) for name in OUTPUT_FILENAMES
        },
    )


def _read_utf8(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise OutputValidationError(f"{path.name} is not readable UTF-8") from exc


def _validate_csv_header(
    text: str,
    expected: tuple[str, ...],
    *,
    name: str,
) -> None:
    try:
        header = tuple(next(csv.reader(io.StringIO(text))))
    except (StopIteration, csv.Error) as exc:
        raise OutputValidationError(f"{name} has no valid CSV header") from exc
    if header != expected:
        raise OutputValidationError(f"{name} header does not match its contract")


def _load_run_log_schema() -> dict[str, Any]:
    path = _ASSET_ROOT / "run-log-schema.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise OutputValidationError("run-log-schema.json is unavailable") from exc
    if not isinstance(payload, dict):
        raise OutputValidationError("run-log-schema.json must contain an object")
    return payload


def _markdown_h2(text: str) -> tuple[str, ...]:
    return tuple(
        line.removeprefix("## ").strip()
        for line in text.splitlines()
        if line.startswith("## ")
    )


def _section(text: str, heading: str, next_heading: str | None) -> str:
    marker = f"## {heading}"
    if marker not in text:
        raise OutputValidationError(f"missing Markdown heading: {heading}")
    remainder = text.split(marker, 1)[1]
    if next_heading is None:
        return remainder
    return remainder.split(f"\n## {next_heading}", 1)[0]


def _validate_reopened_outputs(
    manifest: OutputManifest,
    bundle: ReportingBundle,
    rendered: _RenderedOutputs,
) -> None:
    validate_reporting_bundle(bundle)
    directory = Path(manifest.root)
    rebuilt = _build_output_manifest(directory)
    if rebuilt.sha256_by_name != manifest.sha256_by_name:
        raise OutputValidationError("output manifest hashes do not match reopened files")

    reopened = {
        name: _read_utf8(manifest.path(name)) for name in OUTPUT_FILENAMES
    }
    for name in OUTPUT_FILENAMES:
        if reopened[name] != rendered.text_by_name[name]:
            raise OutputValidationError(
                f"{name} differs from its deterministic rendered payload"
            )

    _validate_csv_header(
        reopened["portfolio_summary.csv"],
        PORTFOLIO_HEADERS,
        name="portfolio_summary.csv",
    )
    _validate_csv_header(
        reopened["signals.csv"],
        SIGNAL_HEADERS,
        name="signals.csv",
    )
    _validate_csv_header(
        reopened["evidence.csv"],
        EVIDENCE_HEADERS,
        name="evidence.csv",
    )

    try:
        run_log_payload = json.loads(reopened["run_log.json"])
        validator = Draft202012Validator(
            _load_run_log_schema(),
            format_checker=FormatChecker(),
        )
        first_error = next(iter(validator.iter_errors(run_log_payload)), None)
        if first_error is not None:
            raise first_error
    except (json.JSONDecodeError, JsonSchemaValidationError) as exc:
        raise OutputValidationError("run_log.json failed JSON Schema") from exc
    if run_log_payload.get("output_path") != bundle.run_log.output_path:
        raise OutputValidationError("run_log.json output_path is not the final path")

    daily_text = reopened["daily_review.md"]
    if daily_text.count(DISCLAIMER) != 1:
        raise OutputValidationError(
            "daily_review.md must contain the exact disclaimer once"
        )
    analysis_text = reopened["analysis_findings.md"]
    if _markdown_h2(analysis_text) != ANALYSIS_HEADINGS:
        raise OutputValidationError(
            "analysis_findings.md headings do not match the required order"
        )
    analyses_by_scope = {
        analysis.scope: analysis for analysis in bundle.portfolio_analyses
    }
    if len(analyses_by_scope) == 1:
        absent_heading = (
            "파일럿에서 발견한 규칙 누락 유형"
            if AnalysisScope.PILOT not in analyses_by_scope
            else "관심기업 실행 관찰"
        )
        next_heading = (
            "관심기업 실행 관찰"
            if absent_heading == "파일럿에서 발견한 규칙 누락 유형"
            else "해석"
        )
        if OTHER_SCOPE_ABSENT not in _section(
            analysis_text,
            absent_heading,
            next_heading,
        ):
            raise OutputValidationError(
                "analysis_findings.md does not label the absent scope"
            )

    rendered.daily_review.validate_reopened(daily_text)
    rendered.analysis_findings.validate_reopened(analysis_text)


def validate_outputs(
    manifest: OutputManifest,
    bundle: ReportingBundle,
) -> None:
    """Re-render and validate an already published output bundle, read-only."""

    rooted_bundle = _bundle_with_output_path(bundle, Path(manifest.root))
    validate_reporting_bundle(rooted_bundle)
    rendered = _render_all(rooted_bundle)
    _validate_reopened_outputs(manifest, rooted_bundle, rendered)


def _write_utf8(path: Path, text: str) -> None:
    try:
        with path.open("x", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, UnicodeError) as exc:
        raise OutputValidationError(f"failed to write output {path.name}") from exc


def _remove_staging(
    staging: Path,
    *,
    output_root: Path,
    run_id: str,
) -> None:
    if not staging.exists():
        return
    resolved = staging.resolve()
    resolved_root = output_root.resolve()
    if (
        resolved.parent != resolved_root
        or not resolved.name.startswith(f".{run_id}-")
        or resolved == resolved_root
    ):
        raise OutputValidationError("refusing to remove an unsafe staging path")
    shutil.rmtree(resolved)


@dataclass(frozen=True)
class _PublishReservation:
    path: Path
    device: int
    inode: int


def _path_entry_exists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def _acquire_publish_reservation(root: Path, run_id: str) -> _PublishReservation:
    path = root / f".{run_id}.publish.lock"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise OutputExistsError(str(path)) from exc
    except OSError as exc:
        raise OutputValidationError("cannot reserve output promotion") from exc
    try:
        identity = os.fstat(descriptor)
        os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
        os.fsync(descriptor)
    except OSError as exc:
        try:
            os.close(descriptor)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise OutputValidationError("cannot initialize output reservation") from exc
    os.close(descriptor)
    return _PublishReservation(path, identity.st_dev, identity.st_ino)


def _release_publish_reservation(reservation: _PublishReservation) -> None:
    try:
        current = os.stat(reservation.path, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        return
    if (
        current.st_dev != reservation.device
        or current.st_ino != reservation.inode
    ):
        return
    try:
        os.unlink(reservation.path)
    except FileNotFoundError:
        return


def _promote_noreplace(staging: Path, final_directory: Path) -> None:
    """Atomically rename a directory only when the destination is absent."""

    if os.name == "nt":
        os.rename(staging, final_directory)
        return

    import ctypes

    library = ctypes.CDLL(None, use_errno=True)
    source = os.fsencode(staging)
    destination = os.fsencode(final_directory)
    if sys.platform.startswith("linux"):
        renameat2 = getattr(library, "renameat2", None)
        if renameat2 is None:
            raise OSError(errno.ENOSYS, "renameat2 is unavailable")
        renameat2.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renameat2.restype = ctypes.c_int
        result = renameat2(-100, source, -100, destination, 1)
    elif sys.platform == "darwin":
        renamex_np = getattr(library, "renamex_np", None)
        if renamex_np is None:
            raise OSError(errno.ENOSYS, "renamex_np is unavailable")
        renamex_np.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renamex_np.restype = ctypes.c_int
        result = renamex_np(source, destination, 0x00000004)
    else:
        raise OSError(
            errno.ENOTSUP,
            "atomic no-clobber directory promotion is unavailable",
        )
    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(
            error_number,
            os.strerror(error_number),
            os.fspath(final_directory),
        )


def write_outputs(
    bundle: ReportingBundle,
    output_root: str | Path,
    *,
    _fault_after_file: int | None = None,
) -> OutputManifest:
    """Render, reopen-validate, and atomically promote the exact six outputs."""

    validate_reporting_bundle(bundle)
    run_id = validate_safe_run_id(bundle.run_context.run_id)
    if _fault_after_file is not None and _fault_after_file not in range(1, 6):
        raise OutputValidationError("_fault_after_file must be between 1 and 5")

    root = Path(output_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OutputValidationError("cannot create output root") from exc
    if not root.is_dir():
        raise OutputValidationError("output_root must be a directory")
    root = root.resolve()
    final_directory = root / run_id
    if _path_entry_exists(final_directory):
        raise OutputExistsError(str(final_directory))

    reservation = _acquire_publish_reservation(root, run_id)
    staging: Path | None = None
    try:
        if _path_entry_exists(final_directory):
            raise OutputExistsError(str(final_directory))
        output_bundle = _bundle_with_output_path(bundle, final_directory)
        validate_reporting_bundle(output_bundle)
        try:
            staging = Path(tempfile.mkdtemp(prefix=f".{run_id}-", dir=root))
        except OSError as exc:
            raise OutputValidationError(
                "cannot create output staging directory"
            ) from exc
        rendered = _render_all(output_bundle)
        for index, name in enumerate(OUTPUT_FILENAMES, start=1):
            _write_utf8(staging / name, rendered.text_by_name[name])
            if _fault_after_file == index:
                raise OutputValidationError(
                    f"injected output fault after file {index}"
                )
        manifest = _build_output_manifest(staging)
        _validate_reopened_outputs(manifest, output_bundle, rendered)
        if _path_entry_exists(final_directory):
            raise OutputExistsError(str(final_directory))
        promoted_manifest = manifest.with_root(final_directory)
        try:
            _promote_noreplace(staging, final_directory)
        except FileExistsError as exc:
            raise OutputExistsError(str(final_directory)) from exc
        except OSError as exc:
            if exc.errno in {errno.EEXIST, errno.ENOTEMPTY}:
                raise OutputExistsError(str(final_directory)) from exc
            raise OutputValidationError("atomic output promotion failed") from exc
        return promoted_manifest
    except Exception:
        if staging is not None:
            _remove_staging(staging, output_root=root, run_id=run_id)
        raise
    finally:
        _release_publish_reservation(reservation)


__all__ = [
    "ANALYSIS_HEADINGS",
    "DATA_MISSING",
    "DISCLAIMER",
    "ClaimLedger",
    "RenderedDocument",
    "generate_analysis_findings",
    "generate_daily_review",
    "render_evidence_csv",
    "render_portfolio_csv",
    "render_signals_csv",
    "sort_daily_results",
    "validate_outputs",
    "write_outputs",
]
