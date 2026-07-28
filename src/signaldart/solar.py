"""Grounded Solar Pro 3 narratives with validated Replay cache fallback.

Only :class:`UpstageSolarGenerator` performs Solar HTTP. Provider prose is
discarded unless its canonical response passes Pydantic, JSON Schema, evidence,
numeric/date grounding, and prohibited-language validation as one unit.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

import requests
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from .ai_cache import ValidatedJsonCache, canonical_json_bytes
from .schemas import (
    AiMode,
    FieldChange,
    NarrativeResult,
    SolarRequest,
    SolarResponse,
    WarningCode,
)


_SOLAR_NAMESPACE = "solar"
_SOLAR_MODEL = "solar-pro3"
_SOLAR_REPORTED_MODEL = re.compile(r"solar-pro3(?:-[0-9]{6})?\Z")
_DEFAULT_SCHEMA_VERSION = "1.0"
_DEFAULT_PROMPT_VERSION = "1.0"
_DATE_TOKENS = (
    re.compile(
        r"(?<!\d)(?P<year>\d{4})(?P<separator>[-/.])"
        r"(?P<month>\d{1,2})(?P=separator)(?P<day>\d{1,2})(?!\d)"
    ),
    re.compile(
        r"(?<!\d)(?P<year>\d{4})\s*년\s*"
        r"(?P<month>\d{1,2})\s*월\s*(?P<day>\d{1,2})\s*일(?!\d)"
    ),
    re.compile(
        r"(?<!\d)(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})(?!\d)"
    ),
)
_NUMBER_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"[+\-−﹣]?"
    r"(?:"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?"
    r"|\.\d+"
    r")"
    r"(?:[eE][+\-−﹣]?\d+)?"
    r"(?:%|％)?"
    r"(?![A-Za-z0-9_])"
)
_EVIDENCE_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])EV-[A-Za-z0-9][A-Za-z0-9_-]*",
    re.IGNORECASE,
)
_RESIDUAL_DIGIT_TOKEN = re.compile(r"\S*\d\S*")
_BASE_FORBIDDEN_PATTERNS = (
    re.compile(
        r"(?:투자(?:를)?(?:추천|권고|해야|하라)|매수|매도|거래|매입|"
        r"주식(?:을|를)?(?:사(?:야|야만|야할|는|기)|"
        r"팔(?:아야|아야만|아야할|는|기)|취득|구매)|"
        r"(?:보유비중|포지션)(?:을|를)?(?:늘리|줄이|확대|축소))"
    ),
    re.compile(
        r"(?:채무불이행|상환불능|지급불능|변제불능|부도|파산|디폴트|"
        r"회생절차|지급정지|채무(?:를)?갚지못)"
    ),
    re.compile(r"(?:신용등급)"),
    re.compile(
        r"(?:법적(?:인)?위반|법률위반|법위반|법률판단|법규위반|"
        r"법령위반|규정위반|법(?:을)?어겼|규정(?:을)?어겼|불법|위법)"
    ),
    re.compile(
        r"(?:원인|때문|인해|자금난|자금부족|기인|비롯|촉발|초래|"
        r"(?:정정|변경)(?:의)?사유(?:는|가))"
    ),
    re.compile(
        r"(?:investin|investing|investment(?:advice|recommendation)|"
        r"buy|sell|trad(?:e|ing)|purchas(?:e|ing)|"
        r"acquir(?:e|ing)|default|bankrupt(?:cy)?|insolv(?:ency|ent)|"
        r"paymentfailure|failuretopay|unabletopay|creditrating|"
        r"failuretoservicedebt|debtservicefailure|"
        r"legal(?:violation|judgment|breach)|"
        r"regulatory(?:violation|breach)|lawviolation|violateslaw|"
        r"regulations?(?:were)?breached|regulations?contravention|"
        r"illegal|unlawful|hold(?:this|the)?stock|"
        r"golong(?:on)?(?:this|the)?stock|"
        r"recommend(?:this|the)?company|"
        r"because|causedby|drivenby|dueto|stems?from|results?from|"
        r"attributableto|arisingfrom)"
    ),
)
_FIXED_NEXT_CHECKS = (
    "공시 원문과 구조화 필드의 일치 여부 확인",
    "변경 사유와 후속 공시 확인",
)
_NEXT_CHECK_ALTERNATIVES = (
    (
        "공시 원문과 구조화 필드의 일치 여부 확인",
        "공시 원문 대조 확인",
    ),
    (
        "변경 사유와 후속 공시 확인",
        "후속 공시 존재 여부 확인",
    ),
)
_FIXED_DISCLAIMER = (
    "공개 공시와 사전 정의 규칙에 따른 검토 후보이며 투자·부도·법률 판단이 아닙니다."
)
_CONFUSABLE_ASCII = str.maketrans(
    {
        "а": "a",
        "е": "e",
        "і": "i",
        "ј": "j",
        "к": "k",
        "м": "m",
        "н": "h",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "u",
        "х": "x",
        "ѕ": "s",
        "α": "a",
        "ε": "e",
        "ι": "i",
        "κ": "k",
        "μ": "m",
        "ν": "v",
        "ο": "o",
        "ρ": "p",
        "τ": "t",
        "υ": "u",
        "χ": "x",
    }
)


class SolarGenerationError(ValueError):
    """A Solar provider or response cannot cross the grounded boundary."""


class SolarModelError(SolarGenerationError):
    """The provider did not attest the required Solar Pro 3 model."""


class SolarGenerator(Protocol):
    adapter_version: str
    network_capable: bool

    def generate(
        self, request: SolarRequest
    ) -> SolarResponse | dict[str, Any] | str: ...


@dataclass(frozen=True)
class SolarValidationResult:
    """Whole-response grounding decision; invalid prose is never partially used."""

    valid: bool
    response: SolarResponse | None = None
    reasons: tuple[str, ...] = ()


def _solar_schema() -> dict[str, Any]:
    path = Path(__file__).resolve().parents[2] / "assets" / "solar-summary-schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def canonicalize_solar_request(request: SolarRequest) -> dict[str, Any]:
    """Canonicalize set-like collections without rewriting narrative prose."""
    signals: list[dict[str, Any]] = []
    for signal in request.signals:
        item = signal.model_dump(mode="json")
        item["evidence_ids"] = sorted(set(signal.evidence_ids))
        signals.append(item)
    signals.sort(
        key=lambda item: (
            item["code"],
            item["statement"],
            canonical_json_bytes(item).decode("utf-8"),
        )
    )

    changes: list[dict[str, Any]] = []
    for change in request.changes:
        item = change.model_dump(mode="json")
        item["evidence_ids"] = sorted(set(change.evidence_ids))
        changes.append(item)
    changes.sort(
        key=lambda item: (
            item["field"],
            canonical_json_bytes(item).decode("utf-8"),
        )
    )

    return {
        "schema_version": request.schema_version,
        "company": request.company,
        "event_id": request.event_id,
        "review_priority": request.review_priority.value,
        "data_quality": request.data_quality.value,
        "signals": signals,
        "changes": changes,
        "warnings": sorted({warning.value for warning in request.warnings}),
        "allowed_claims": sorted(set(request.allowed_claims)),
        "forbidden_claims": sorted(set(request.forbidden_claims)),
    }


def solar_cache_key(
    request: SolarRequest, prompt_version: str, adapter_version: str
) -> str:
    """Hash the canonical grounded request and both invalidating versions."""
    digest = hashlib.sha256()
    digest.update(canonical_json_bytes(canonicalize_solar_request(request)))
    digest.update(prompt_version.encode("utf-8"))
    digest.update(adapter_version.encode("utf-8"))
    return digest.hexdigest()


def _reject_duplicate_json_keys(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SolarGenerationError("Solar response has duplicate JSON keys")
        result[key] = value
    return result


def _strict_json_loads(value: str) -> Any:
    return json.loads(value, object_pairs_hook=_reject_duplicate_json_keys)


def _normalise_response(
    value: SolarResponse | Mapping[str, Any] | str,
) -> SolarResponse:
    try:
        if isinstance(value, SolarResponse):
            serialized = value.model_dump(mode="json")
        elif isinstance(value, str):
            decoded = _strict_json_loads(value)
            if not isinstance(decoded, dict):
                raise SolarGenerationError("Solar response JSON must be an object")
            serialized = decoded
        elif isinstance(value, Mapping):
            serialized = dict(value)
        else:
            raise SolarGenerationError("unsupported Solar response type")
        validate_json_schema(
            serialized,
            _solar_schema(),
        )
        response = SolarResponse.model_validate_json(canonical_json_bytes(serialized))
        return response
    except (
        json.JSONDecodeError,
        TypeError,
        ValueError,
        ValidationError,
        JsonSchemaValidationError,
    ) as error:
        if isinstance(error, SolarGenerationError):
            raise
        raise SolarGenerationError(
            "Solar response violates the canonical contract"
        ) from error


def _normalise_forbidden_text(value: str) -> str:
    normalized = (
        unicodedata.normalize("NFKC", value)
        .casefold()
        .translate(_CONFUSABLE_ASCII)
    )
    return "".join(character for character in normalized if character.isalnum())


def _contains_prohibited_language(value: str, request: SolarRequest) -> bool:
    if value == _FIXED_DISCLAIMER:
        return False
    candidate = _normalise_forbidden_text(value)
    request_forbidden = {
        normalized_phrase
        for phrase in request.forbidden_claims
        if (normalized_phrase := _normalise_forbidden_text(phrase))
    }
    return any(
        pattern.search(candidate) for pattern in _BASE_FORBIDDEN_PATTERNS
    ) or any(phrase in candidate for phrase in request_forbidden)


def _response_prose(response: SolarResponse) -> tuple[str, ...]:
    return (
        response.headline,
        *response.what_changed,
        *response.why_review,
        *response.next_checks,
        *response.limitations,
    )


def _numeric_token(value: str) -> tuple[str, str]:
    percent = value.endswith(("%", "％"))
    raw = value[:-1] if percent else value
    raw = raw.replace("−", "-").replace("﹣", "-")
    try:
        parsed = Decimal(raw.replace(",", ""))
    except InvalidOperation as error:
        raise SolarGenerationError("invalid numeric token") from error
    if not parsed.is_finite():
        raise SolarGenerationError("numeric token must be finite")
    if parsed == 0:
        canonical = "0"
    else:
        canonical = str(parsed.normalize()).upper()
    return canonical, "%" if percent else ""


def _mask_span(characters: list[str], start: int, end: int) -> None:
    characters[start:end] = " " * (end - start)


def _evidence_tokens_in_text(value: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", value)
    return {match.group(0) for match in _EVIDENCE_TOKEN.finditer(normalized)}


def _tokens_in_text(
    value: str,
) -> tuple[set[str], set[tuple[str, str]], set[str]]:
    normalized = unicodedata.normalize("NFKC", value)
    masked = list(normalized)
    for match in _EVIDENCE_TOKEN.finditer(normalized):
        _mask_span(masked, match.start(), match.end())

    dates: set[str] = set()
    for pattern in _DATE_TOKENS:
        current = "".join(masked)
        for match in pattern.finditer(current):
            try:
                canonical = date(
                    int(match.group("year")),
                    int(match.group("month")),
                    int(match.group("day")),
                ).isoformat()
            except ValueError:
                continue
            dates.add(canonical)
            _mask_span(masked, match.start(), match.end())

    without_dates = "".join(masked)
    numbers = {
        _numeric_token(match.group(0))
        for match in _NUMBER_TOKEN.finditer(without_dates)
    }
    for match in _NUMBER_TOKEN.finditer(without_dates):
        _mask_span(masked, match.start(), match.end())
    residual_digit_tokens = set(
        _RESIDUAL_DIGIT_TOKEN.findall("".join(masked))
    )
    return dates, numbers, residual_digit_tokens


def _allowed_grounding_tokens(
    request: SolarRequest,
) -> tuple[set[str], set[tuple[str, str]], set[str]]:
    texts = [
        _permitted_headline(request),
        *_permitted_next_checks(request),
        _FIXED_DISCLAIMER,
        *_grounded_fact_claims(request),
    ]
    allowed_dates: set[str] = set()
    allowed_numbers: set[tuple[str, str]] = set()
    allowed_residual_tokens: set[str] = set()
    for text in texts:
        dates, numbers, residual_tokens = _tokens_in_text(text)
        allowed_dates.update(dates)
        allowed_numbers.update(numbers)
        allowed_residual_tokens.update(residual_tokens)
    return allowed_dates, allowed_numbers, allowed_residual_tokens


def _evidence_universe(request: SolarRequest) -> set[str]:
    return {
        evidence_id
        for item in (*request.signals, *request.changes)
        for evidence_id in item.evidence_ids
    }


def _fixed_headline(request: SolarRequest) -> str:
    return f"{request.company} CB 공시 추가 확인 권장"


def _permitted_headline(request: SolarRequest) -> str:
    for candidate in (
        _fixed_headline(request),
        "CB 공시 추가 확인 권장",
        "공시 검토 항목",
    ):
        if not _contains_prohibited_language(candidate, request):
            return candidate
    return "—"


def _permitted_next_checks(request: SolarRequest) -> tuple[str, ...]:
    selected: list[str] = []
    for alternatives in _NEXT_CHECK_ALTERNATIVES:
        for candidate in alternatives:
            if not _contains_prohibited_language(candidate, request):
                selected.append(candidate)
                break
    return tuple(selected)


def _grounded_fact_claims(request: SolarRequest) -> set[str]:
    return set(_grounded_fact_evidence(request))


def _signal_fact_evidence(request: SolarRequest) -> dict[str, set[str]]:
    claims: dict[str, set[str]] = {}

    def register(claim: str, evidence_ids: Sequence[str]) -> None:
        claims.setdefault(claim, set()).update(evidence_ids)

    for signal in request.signals:
        if signal.evidence_ids:
            register(signal.statement, signal.evidence_ids)
            register(
                f"{signal.statement}{_id_suffix(signal.evidence_ids)}",
                signal.evidence_ids,
            )
    return claims


def _change_fact_evidence(request: SolarRequest) -> dict[str, set[str]]:
    claims: dict[str, set[str]] = {}
    for change in request.changes:
        if change.evidence_ids:
            claims.setdefault(_canonical_change_claim(change), set()).update(
                change.evidence_ids
            )
    return claims


def _grounded_fact_evidence(
    request: SolarRequest,
) -> dict[str, set[str]]:
    claims = _signal_fact_evidence(request)
    for claim, evidence_ids in _change_fact_evidence(request).items():
        claims.setdefault(claim, set()).update(evidence_ids)
    return claims


def _canonicalize_omitted_change_evidence(
    response: SolarResponse,
    request: SolarRequest,
) -> SolarResponse:
    canonical_claims = _change_fact_evidence(request)
    claims_by_unattributed_text: dict[str, set[str]] = {}
    for claim, evidence_ids in canonical_claims.items():
        suffix = _id_suffix(tuple(evidence_ids))
        if not suffix or not claim.endswith(suffix):
            continue
        unattributed = claim[: -len(suffix)]
        claims_by_unattributed_text.setdefault(unattributed, set()).add(claim)
    claim_by_unattributed_text = {
        unattributed: next(iter(claims))
        for unattributed, claims in claims_by_unattributed_text.items()
        if len(claims) == 1
    }
    claims_by_field: dict[str, set[str]] = {}
    for change in request.changes:
        if not change.evidence_ids:
            continue
        claims_by_field.setdefault(change.field, set()).add(
            _canonical_change_claim(change)
        )
    claim_by_field = {
        field: next(iter(claims))
        for field, claims in claims_by_field.items()
        if len(claims) == 1
    }
    normalized: list[str] = []
    for claim in response.what_changed:
        if claim in canonical_claims:
            normalized.append(claim)
            continue
        unattributed = claim_by_unattributed_text.get(claim)
        if unattributed is not None:
            normalized.append(unattributed)
            continue
        field, separator, _ = claim.partition(":")
        selected = claim_by_field.get(field) if separator else None
        normalized.append(selected or claim)
    if normalized == response.what_changed:
        return response
    return response.model_copy(update={"what_changed": normalized})


def _canonicalize_provider_signal_selection(
    response: SolarResponse,
    request: SolarRequest,
) -> SolarResponse:
    claims_by_alias: dict[str, set[str]] = {}
    for signal in request.signals:
        if not signal.evidence_ids:
            continue
        canonical = signal.statement
        for alias in (
            signal.statement,
            f"{signal.statement}{_id_suffix(signal.evidence_ids)}",
        ):
            claims_by_alias.setdefault(alias, set()).add(canonical)
    canonical_by_alias = {
        alias: next(iter(claims))
        for alias, claims in claims_by_alias.items()
        if len(claims) == 1
    }
    normalized = list(
        dict.fromkeys(
            canonical_by_alias.get(claim, claim)
            for claim in response.why_review
        )
    )
    if normalized == response.why_review:
        return response
    return response.model_copy(update={"why_review": normalized})


def _normalize_provider_response(
    response: SolarResponse,
    request: SolarRequest,
) -> SolarResponse:
    normalized = _canonicalize_omitted_change_evidence(response, request)
    normalized = _canonicalize_provider_signal_selection(normalized, request)
    signal_claims = _signal_fact_evidence(request)
    change_claims = _change_fact_evidence(request)
    if (
        any(claim not in change_claims for claim in normalized.what_changed)
        or any(claim not in signal_claims for claim in normalized.why_review)
    ):
        return normalized
    required_ids = {
        evidence_id
        for claim in normalized.what_changed
        for evidence_id in change_claims[claim]
    } | {
        evidence_id
        for claim in normalized.why_review
        for evidence_id in signal_claims[claim]
    }
    if not set(normalized.evidence_ids).issubset(required_ids):
        return normalized
    evidence_ids = sorted(required_ids)
    if evidence_ids == normalized.evidence_ids:
        return normalized
    return normalized.model_copy(update={"evidence_ids": evidence_ids})


def validate_solar_response(
    response: SolarResponse | Mapping[str, Any] | str,
    request: SolarRequest,
) -> SolarValidationResult:
    """Validate one provider response as an indivisible grounded unit."""
    try:
        normalized = _normalise_response(response)
    except SolarGenerationError:
        return SolarValidationResult(False, reasons=("contract",))
    evidence_universe = _evidence_universe(request)
    raw_prose_evidence_ids = {
        evidence_id
        for text in _response_prose(normalized)
        for evidence_id in _evidence_tokens_in_text(text)
    }
    if (
        not set(normalized.evidence_ids).issubset(evidence_universe)
        or not raw_prose_evidence_ids.issubset(evidence_universe)
    ):
        return SolarValidationResult(False, reasons=("evidence",))
    normalized = _canonicalize_omitted_change_evidence(normalized, request)

    response_ids = set(normalized.evidence_ids)
    prose_evidence_ids = {
        evidence_id
        for text in _response_prose(normalized)
        for evidence_id in _evidence_tokens_in_text(text)
    }
    if (
        not response_ids.issubset(evidence_universe)
        or not prose_evidence_ids.issubset(evidence_universe)
    ):
        return SolarValidationResult(False, reasons=("evidence",))

    signal_fact_evidence = _signal_fact_evidence(request)
    change_fact_evidence = _change_fact_evidence(request)

    (
        allowed_dates,
        allowed_numbers,
        allowed_residual_tokens,
    ) = _allowed_grounding_tokens(request)
    for text in _response_prose(normalized):
        dates, numbers, residual_tokens = _tokens_in_text(text)
        if (
            not dates.issubset(allowed_dates)
            or not numbers.issubset(allowed_numbers)
            or not residual_tokens.issubset(allowed_residual_tokens)
        ):
            return SolarValidationResult(False, reasons=("grounding",))

    for text in _response_prose(normalized):
        if _contains_prohibited_language(text, request):
            return SolarValidationResult(False, reasons=("forbidden_claim",))

    if (
        normalized.headline != _permitted_headline(request)
        or tuple(normalized.next_checks) != _permitted_next_checks(request)
        or normalized.limitations != [_FIXED_DISCLAIMER]
        or any(claim not in change_fact_evidence for claim in normalized.what_changed)
        or any(claim not in signal_fact_evidence for claim in normalized.why_review)
    ):
        return SolarValidationResult(False, reasons=("grounding",))

    for claim in normalized.what_changed:
        if not _evidence_tokens_in_text(claim).issubset(
            change_fact_evidence[claim]
        ):
            return SolarValidationResult(False, reasons=("evidence",))
    for claim in normalized.why_review:
        if not _evidence_tokens_in_text(claim).issubset(
            signal_fact_evidence[claim]
        ):
            return SolarValidationResult(False, reasons=("evidence",))

    required_fact_evidence = {
        evidence_id
        for claim in normalized.what_changed
        for evidence_id in change_fact_evidence[claim]
    } | {
        evidence_id
        for claim in normalized.why_review
        for evidence_id in signal_fact_evidence[claim]
    }
    if (
        response_ids != required_fact_evidence
        or len(normalized.evidence_ids) != len(response_ids)
    ):
        return SolarValidationResult(False, reasons=("evidence",))

    return SolarValidationResult(True, response=normalized)


def _format_change_value(value: Any) -> str:
    if value is None:
        return "미확인"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str):
        return value
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _id_suffix(evidence_ids: Sequence[str]) -> str:
    ordered = sorted(set(evidence_ids))
    return f" [{'|'.join(ordered)}]" if ordered else ""


def _canonical_change_claim(change: FieldChange) -> str:
    return (
        f"{change.field}: {_format_change_value(change.before)}"
        f" → {_format_change_value(change.after)}"
        f"{_id_suffix(change.evidence_ids)}"
    )


def _fallback_response(request: SolarRequest) -> SolarResponse:
    ordered_signals = sorted(
        (
            signal
            for signal in request.signals
            if signal.evidence_ids
            and not _contains_prohibited_language(signal.statement, request)
        ),
        key=lambda item: (
            item.code,
            item.statement,
            tuple(sorted(set(item.evidence_ids))),
        ),
    )
    ordered_changes = sorted(
        (
            change
            for change in request.changes
            if change.evidence_ids
            and not _contains_prohibited_language(
                _canonical_change_claim(change),
                request,
            )
        ),
        key=lambda item: (
            item.field,
            canonical_json_bytes(item.model_dump(mode="json")),
        ),
    )
    what_changed = [_canonical_change_claim(change) for change in ordered_changes]
    why_review = [
        f"{signal.statement}{_id_suffix(signal.evidence_ids)}"
        for signal in ordered_signals
    ]
    evidence_ids = sorted(
        {
            evidence_id
            for item in (*ordered_signals, *ordered_changes)
            for evidence_id in item.evidence_ids
        }
    )
    return SolarResponse(
        headline=_permitted_headline(request),
        what_changed=what_changed,
        why_review=why_review,
        next_checks=list(_permitted_next_checks(request)),
        limitations=[_FIXED_DISCLAIMER],
        evidence_ids=evidence_ids,
    )


def _fallback_text(request: SolarRequest, response: SolarResponse) -> str:
    template_path = (
        Path(__file__).resolve().parents[2]
        / "assets"
        / "deterministic-summary-template.md"
    )
    template = template_path.read_text(encoding="utf-8")
    signal_lines = (
        "\n".join(f"- {item}" for item in response.why_review)
        if response.why_review
        else "- 확인된 신호 없음"
    )
    change_lines = (
        "\n".join(f"- {item}" for item in response.what_changed)
        if response.what_changed
        else "- 확인된 정정 전후 변화 없음"
    )
    return template.format(
        company=request.company,
        review_priority=request.review_priority.value,
        data_quality=request.data_quality.value,
        signal_lines=signal_lines,
        change_lines=change_lines,
    )


def _render_provider_response(response: SolarResponse) -> str:
    def section(title: str, values: Sequence[str]) -> str:
        body = "\n".join(f"- {value}" for value in values) or "- 없음"
        return f"{title}:\n{body}"

    return "\n\n".join(
        (
            f"### {response.headline}",
            section("관찰된 변화", response.what_changed),
            section("추가 검토 이유", response.why_review),
            section("추가 확인 권장", response.next_checks),
            section("해석 한계", response.limitations),
        )
    )


def _deduplicate_warnings(
    warnings: Sequence[WarningCode],
) -> list[WarningCode]:
    return list(dict.fromkeys(warnings))


def _narrative(
    response: SolarResponse,
    *,
    source: str,
    warnings: Sequence[WarningCode] = (),
    rendered_text: str | None = None,
) -> NarrativeResult:
    fallback = source == "deterministic_template"
    return NarrativeResult(
        response=response,
        rendered_text=rendered_text or _render_provider_response(response),
        source=source,
        fallback_used=fallback,
        warning_codes=_deduplicate_warnings(warnings),
        llm_fallback_count_increment=1 if fallback else 0,
    )


def _fallback(
    request: SolarRequest,
    warnings: Sequence[WarningCode] = (),
) -> NarrativeResult:
    response = _fallback_response(request)
    validation = validate_solar_response(response, request)
    if not validation.valid or validation.response is None:
        raise SolarGenerationError(
            "deterministic Solar fallback violated its grounded contract"
        )
    response = validation.response
    return _narrative(
        response,
        source="deterministic_template",
        warnings=warnings,
        rendered_text=_fallback_text(request, response),
    )


def generate_with_cache(
    request: SolarRequest,
    generator: SolarGenerator,
    cache: ValidatedJsonCache,
    *,
    case_id: str,
    mode: AiMode,
    prompt_version: str = _DEFAULT_PROMPT_VERSION,
    response_schema_version: str = _DEFAULT_SCHEMA_VERSION,
) -> NarrativeResult:
    """Apply exact AI mode policy and return a grounded or template narrative."""
    if not isinstance(mode, AiMode):
        raise SolarGenerationError("Solar mode must be an AiMode")
    network_capable = getattr(generator, "network_capable", None)
    adapter_version = getattr(generator, "adapter_version", None)
    if not isinstance(adapter_version, str) or not adapter_version:
        return _fallback(request, (WarningCode.SOLAR_VALIDATION_FAILED,))
    key = solar_cache_key(request, prompt_version, adapter_version)
    schema = _solar_schema()

    def cached() -> tuple[SolarResponse | None, list[WarningCode]]:
        lookup = cache.read(
            case_id,
            _SOLAR_NAMESPACE,
            key,
            response_schema_version,
            adapter_version,
            SolarResponse,
            json_schema=schema,
        )
        warnings = list(lookup.warning_codes)
        if lookup.payload is None:
            return None, warnings
        validation = validate_solar_response(lookup.payload, request)
        if not validation.valid or validation.response is None:
            return None, _deduplicate_warnings(
                [*warnings, WarningCode.AI_CACHE_INVALID]
            )
        return validation.response, warnings

    if mode is AiMode.OFFLINE:
        hit, warnings = cached()
        if hit is not None:
            return _narrative(hit, source="cache", warnings=warnings)
        return _fallback(request, warnings)

    if mode is AiMode.FAKE and network_capable is not False:
        return _fallback(request, (WarningCode.SOLAR_VALIDATION_FAILED,))
    if mode is AiMode.PREFER_LIVE and network_capable is not True:
        hit, warnings = cached()
        if hit is not None:
            return _narrative(
                hit,
                source="cache",
                warnings=warnings,
            )
        return _fallback(
            request,
            [WarningCode.SOLAR_VALIDATION_FAILED, *warnings],
        )

    provider_warnings: list[WarningCode] = []
    try:
        validation = validate_solar_response(
            generator.generate(request),
            request,
        )
        if not validation.valid or validation.response is None:
            raise SolarGenerationError("Solar response failed grounding validation")
        response = validation.response
        try:
            cache_written = cache.write(
                case_id,
                _SOLAR_NAMESPACE,
                key,
                response_schema_version,
                adapter_version,
                response,
                json_schema=schema,
            )
        except (
            OSError,
            ValueError,
            TypeError,
            ValidationError,
            JsonSchemaValidationError,
        ):
            cache_written = False
        if not cache_written:
            provider_warnings.append(WarningCode.AI_CACHE_INVALID)
        return _narrative(
            response,
            source="fake" if mode is AiMode.FAKE else "live",
            warnings=provider_warnings,
        )
    except (
        SolarGenerationError,
        OSError,
        TypeError,
        ValueError,
        ValidationError,
        JsonSchemaValidationError,
        requests.RequestException,
    ):
        provider_warnings.append(WarningCode.SOLAR_VALIDATION_FAILED)

    if mode is AiMode.PREFER_LIVE:
        hit, cache_warnings = cached()
        if hit is not None:
            return _narrative(
                hit,
                source="cache",
                warnings=[*provider_warnings, *cache_warnings],
            )
        provider_warnings.extend(cache_warnings)
    return _fallback(request, provider_warnings)


def parse_upstage_solar_response(
    payload: Mapping[str, Any],
    request: SolarRequest | None = None,
) -> SolarResponse:
    """Parse one strict OpenAI-compatible message containing plain JSON."""
    try:
        if not isinstance(payload, Mapping):
            raise SolarGenerationError("Solar provider response must be an object")
        reported_model = payload.get("model")
        if (
            not isinstance(reported_model, str)
            or _SOLAR_REPORTED_MODEL.fullmatch(reported_model) is None
        ):
            raise SolarModelError(
                "Solar provider model must attest solar-pro3"
            )
        choices = payload.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise SolarGenerationError("Solar provider response requires one choice")
        choice = choices[0]
        if not isinstance(choice, Mapping):
            raise SolarGenerationError("Solar provider choice must be an object")
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise SolarGenerationError("Solar provider choice requires a message")
        content = message.get("content")
        if not isinstance(content, str):
            raise SolarGenerationError(
                "Solar provider message content must be JSON text"
            )
        decoded = _strict_json_loads(content)
        if not isinstance(decoded, dict):
            raise SolarGenerationError("Solar provider message JSON must be an object")
        if request is not None:
            declared_ids = decoded.get("evidence_ids")
            if not isinstance(declared_ids, list) or any(
                not isinstance(evidence_id, str)
                for evidence_id in declared_ids
            ):
                raise SolarGenerationError(
                    "Solar provider evidence_ids must be a string list"
                )
            merged_ids = list(declared_ids)
            for field in ("what_changed", "why_review"):
                selection = decoded.get(field)
                if not isinstance(selection, Mapping):
                    continue
                claims: list[str] = []
                for claim, evidence_ids in selection.items():
                    if (
                        not isinstance(claim, str)
                        or not claim.strip()
                        or not isinstance(evidence_ids, list)
                        or any(
                            not isinstance(evidence_id, str)
                            for evidence_id in evidence_ids
                        )
                    ):
                        raise SolarGenerationError(
                            "Solar provider claim selection is invalid"
                        )
                    claims.append(claim)
                    merged_ids.extend(evidence_ids)
                decoded[field] = claims
            decoded["evidence_ids"] = merged_ids
        if "schema_version" not in decoded:
            decoded = {"schema_version": _DEFAULT_SCHEMA_VERSION, **decoded}
        normalized = _normalise_response(decoded)
        evidence_ids = sorted(set(normalized.evidence_ids))
        if evidence_ids != normalized.evidence_ids:
            normalized = normalized.model_copy(
                update={"evidence_ids": evidence_ids}
            )
        if request is not None:
            normalized = _normalize_provider_response(
                normalized,
                request,
            )
        return normalized
    except (
        json.JSONDecodeError,
        TypeError,
        ValueError,
        ValidationError,
        JsonSchemaValidationError,
    ) as error:
        if isinstance(error, SolarGenerationError):
            raise
        raise SolarGenerationError(
            "Solar provider response violates the contract"
        ) from error


class UpstageSolarGenerator:
    """Injected OpenAI-compatible Solar Pro 3 adapter and sole HTTP boundary."""

    adapter_version = "harness-solar-pro3-v1"
    network_capable = True

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str | None,
        model: str = _SOLAR_MODEL,
        session: requests.Session | Any | None = None,
        timeout_seconds: int = 30,
        max_attempts: int = 3,
    ) -> None:
        if model != _SOLAR_MODEL:
            raise SolarGenerationError("Solar model must be exactly solar-pro3")
        self.endpoint = endpoint
        self.api_key = api_key
        self.model = model
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max(1, min(max_attempts, 3))

    def generate(self, request: SolarRequest) -> SolarResponse:
        if not self.api_key:
            raise SolarGenerationError("Solar credential is unavailable")
        provider_request = canonicalize_solar_request(request)
        response_schema = canonical_json_bytes(_solar_schema()).decode("utf-8")
        permitted_contract = canonical_json_bytes(
            {
                "headline": _permitted_headline(request),
                "what_changed_claims": {
                    claim: sorted(evidence_ids)
                    for claim, evidence_ids in sorted(
                        _change_fact_evidence(request).items()
                    )
                    if not _contains_prohibited_language(claim, request)
                },
                "why_review_claims": {
                    claim: sorted(evidence_ids)
                    for claim, evidence_ids in sorted(
                        _signal_fact_evidence(request).items()
                    )
                    if not _contains_prohibited_language(claim, request)
                },
                "next_checks": list(_permitted_next_checks(request)),
                "limitations": [_FIXED_DISCLAIMER],
                "evidence_ids_rule": (
                    "Use the sorted exact union of evidence IDs owned by the "
                    "selected what_changed and why_review claims; no extras."
                ),
            }
        ).decode("utf-8")
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Return exactly one JSON object matching the supplied "
                        "SignalDART SolarResponse contract. Use only supplied "
                        "facts and evidence IDs; do not alter analytical status. "
                        "Copy headline, selected claim strings, next_checks, and "
                        "limitations exactly from the permitted response contract. "
                        f"Permitted response contract: {permitted_contract}. "
                        f"Response JSON Schema: {response_schema}"
                    ),
                },
                {
                    "role": "user",
                    "content": canonical_json_bytes(provider_request).decode("utf-8"),
                },
            ],
        }
        model_error: SolarModelError | None = None
        for _ in range(self.max_attempts):
            try:
                response = self.session.post(
                    self.endpoint,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                provider_payload = response.json()
                if not isinstance(provider_payload, dict):
                    raise SolarGenerationError(
                        "Solar provider response must be an object"
                    )
                parsed = parse_upstage_solar_response(
                    provider_payload,
                    request,
                )
                validation = validate_solar_response(parsed, request)
                if not validation.valid or validation.response is None:
                    continue
                return validation.response
            except SolarModelError as error:
                model_error = error
                continue
            except (
                requests.RequestException,
                SolarGenerationError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
            ):
                continue
        if model_error is not None:
            raise SolarGenerationError(str(model_error)) from None
        raise SolarGenerationError("Solar request failed") from None
