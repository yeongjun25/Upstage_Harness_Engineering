"""Grounded Solar Open 2 narratives with validated Replay cache fallback.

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
    NarrativeResult,
    SolarRequest,
    SolarResponse,
    WarningCode,
)


_SOLAR_NAMESPACE = "solar"
_SOLAR_MODEL = "solar-open-2"
_DEFAULT_SCHEMA_VERSION = "1.0"
_DEFAULT_PROMPT_VERSION = "1.0"
_DATE_TOKEN = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_NUMBER_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:%|％)?"
    r"(?![A-Za-z0-9_])"
)
_BASE_FORBIDDEN = (
    "투자",
    "매수",
    "매도",
    "거래",
    "부도",
    "파산",
    "디폴트",
    "신용등급",
    "법률위반",
    "법위반",
    "법률판단",
    "불법",
    "위법",
    "원인은",
    "원인확정",
    "때문에",
    "자금난",
    "invest",
    "investment",
    "buy",
    "sell",
    "trade",
    "trading",
    "default",
    "bankruptcy",
    "creditrating",
    "legalviolation",
    "legaljudgment",
    "illegal",
    "unlawful",
    "because",
    "causedby",
    "dueto",
)
_FIXED_NEXT_CHECKS = (
    "공시 원문과 구조화 필드의 일치 여부 확인",
    "변경 사유와 후속 공시 확인",
)
_FIXED_DISCLAIMER = (
    "공개 공시와 사전 정의 규칙에 따른 검토 후보이며 투자·부도·법률 판단이 아닙니다."
)


class SolarGenerationError(ValueError):
    """A Solar provider or response cannot cross the grounded boundary."""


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
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in normalized if character.isalnum())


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
    try:
        parsed = Decimal(raw.replace(",", ""))
    except InvalidOperation as error:
        raise SolarGenerationError("invalid numeric token") from error
    if not parsed.is_finite():
        raise SolarGenerationError("numeric token must be finite")
    if parsed == 0:
        canonical = "0"
    else:
        canonical = format(parsed.normalize(), "f")
    return canonical, "%" if percent else ""


def _tokens_in_text(value: str) -> tuple[set[str], set[tuple[str, str]]]:
    dates = set(_DATE_TOKEN.findall(value))
    without_dates = _DATE_TOKEN.sub(" ", value)
    numbers = {
        _numeric_token(match.group(0))
        for match in _NUMBER_TOKEN.finditer(without_dates)
    }
    return dates, numbers


def _collect_change_claim_texts(value: Any, *, key: str | None = None) -> list[str]:
    if key in {"schema_version", "evidence_ids"}:
        return []
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, date):
        return [value.isoformat()]
    if isinstance(value, Decimal):
        return [format(value, "f")]
    if isinstance(value, (int, float, str)):
        return [str(value)]
    if isinstance(value, Mapping):
        collected: list[str] = []
        for nested_key, nested_value in value.items():
            collected.extend(
                _collect_change_claim_texts(
                    nested_value,
                    key=str(nested_key),
                )
            )
        return collected
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        collected = []
        for item in value:
            collected.extend(_collect_change_claim_texts(item))
        return collected
    return []


def _allowed_grounding_tokens(
    request: SolarRequest,
) -> tuple[set[str], set[tuple[str, str]]]:
    texts = [
        request.company,
        *(signal.statement for signal in request.signals),
        *request.allowed_claims,
    ]
    for change in request.changes:
        texts.extend(_collect_change_claim_texts(change.model_dump(mode="json")))
    allowed_dates: set[str] = set()
    allowed_numbers: set[tuple[str, str]] = set()
    for text in texts:
        dates, numbers = _tokens_in_text(text)
        allowed_dates.update(dates)
        allowed_numbers.update(numbers)
    return allowed_dates, allowed_numbers


def _evidence_universe(request: SolarRequest) -> set[str]:
    return {
        evidence_id
        for item in (*request.signals, *request.changes)
        for evidence_id in item.evidence_ids
    }


def validate_solar_response(
    response: SolarResponse | Mapping[str, Any] | str,
    request: SolarRequest,
) -> SolarValidationResult:
    """Validate one provider response as an indivisible grounded unit."""
    try:
        normalized = _normalise_response(response)
    except SolarGenerationError:
        return SolarValidationResult(False, reasons=("contract",))

    response_ids = set(normalized.evidence_ids)
    if not response_ids.issubset(_evidence_universe(request)):
        return SolarValidationResult(False, reasons=("evidence",))

    allowed_dates, allowed_numbers = _allowed_grounding_tokens(request)
    for text in _response_prose(normalized):
        dates, numbers = _tokens_in_text(text)
        if not dates.issubset(allowed_dates) or not numbers.issubset(allowed_numbers):
            return SolarValidationResult(False, reasons=("grounding",))

    forbidden = {
        normalized_phrase
        for phrase in (*_BASE_FORBIDDEN, *request.forbidden_claims)
        if (normalized_phrase := _normalise_forbidden_text(phrase))
    }
    for text in _response_prose(normalized):
        if text == _FIXED_DISCLAIMER:
            continue
        candidate = _normalise_forbidden_text(text)
        if any(phrase in candidate for phrase in forbidden):
            return SolarValidationResult(False, reasons=("forbidden_claim",))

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


def _fallback_response(request: SolarRequest) -> SolarResponse:
    ordered_signals = sorted(
        request.signals,
        key=lambda item: (
            item.code,
            item.statement,
            tuple(sorted(set(item.evidence_ids))),
        ),
    )
    ordered_changes = sorted(
        request.changes,
        key=lambda item: (
            item.field,
            canonical_json_bytes(item.model_dump(mode="json")),
        ),
    )
    what_changed = [
        (
            f"{change.field}: {_format_change_value(change.before)}"
            f" → {_format_change_value(change.after)}"
            f"{_id_suffix(change.evidence_ids)}"
        )
        for change in ordered_changes
    ]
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
        headline=f"{request.company} CB 공시 추가 확인 권장",
        what_changed=what_changed,
        why_review=why_review,
        next_checks=list(_FIXED_NEXT_CHECKS),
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
    validate_json_schema(
        response.model_dump(mode="json"),
        _solar_schema(),
    )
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
    if mode is AiMode.FAKE and getattr(generator, "network_capable", None) is not False:
        return _fallback(request, (WarningCode.SOLAR_VALIDATION_FAILED,))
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
            source="live",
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


def parse_upstage_solar_response(payload: Mapping[str, Any]) -> SolarResponse:
    """Parse one strict OpenAI-compatible message containing plain JSON."""
    try:
        if not isinstance(payload, Mapping):
            raise SolarGenerationError("Solar provider response must be an object")
        reported_model = payload.get("model")
        if reported_model is not None and reported_model != _SOLAR_MODEL:
            raise SolarGenerationError(
                "Solar provider model must be exactly solar-open-2"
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
        return _normalise_response(decoded)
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
    """Injected OpenAI-compatible Solar Open 2 adapter and sole HTTP boundary."""

    adapter_version = "harness-solar-open-2-v1"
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
            raise SolarGenerationError("Solar model must be exactly solar-open-2")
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
                        f"Response JSON Schema: {response_schema}"
                    ),
                },
                {
                    "role": "user",
                    "content": canonical_json_bytes(provider_request).decode("utf-8"),
                },
            ],
        }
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
                return parse_upstage_solar_response(provider_payload)
            except (
                requests.RequestException,
                SolarGenerationError,
                json.JSONDecodeError,
                TypeError,
                ValueError,
            ):
                continue
        raise SolarGenerationError("Solar request failed") from None
