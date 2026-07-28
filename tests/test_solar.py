from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError
import pytest
import requests

from signaldart.ai_cache import ValidatedJsonCache, payload_sha256
from signaldart.schemas import (
    AiMode,
    ChangeDimension,
    DataQuality,
    FieldChange,
    NarrativeResult,
    ReviewPriority,
    SolarRequest,
    SolarResponse,
    SolarSignal,
    WarningCode,
)
from signaldart.solar import (
    SolarGenerationError,
    UpstageSolarGenerator,
    canonicalize_solar_request,
    generate_with_cache as generate_solar_with_cache,
    parse_upstage_solar_response,
    solar_cache_key,
    validate_solar_response,
)


ASSET_ROOT = Path(__file__).parents[1] / "assets"
CASE_ID = "solar-narrative"
PAYMENT_DATE_CHANGE_CLAIM = (
    "payment_date: 2026-08-01 → 2026-09-15 [EV-003|EV-004]"
)


def generate_with_cache(
    request: SolarRequest,
    generator: Any,
    cache: ValidatedJsonCache,
    *,
    mode: AiMode,
) -> NarrativeResult:
    return generate_solar_with_cache(
        request,
        generator,
        cache,
        case_id=CASE_ID,
        mode=mode,
    )


def request_factory() -> SolarRequest:
    return SolarRequest(
        company="A기업",
        event_id="CB-00126380-20260701-3",
        review_priority=ReviewPriority.PRIORITY_REVIEW,
        data_quality=DataQuality.COMPLETE,
        signals=[
            SolarSignal(
                code="F2",
                statement="조달액은 총자산의 15.0%입니다.",
                evidence_ids=["EV-002", "EV-001"],
            ),
            SolarSignal(
                code="F5",
                statement="납입일이 45일 변경됐습니다.",
                evidence_ids=["EV-004", "EV-003"],
            ),
        ],
        changes=[
            FieldChange(
                dimension=ChangeDimension.SCHEDULE,
                field="payment_date",
                before=date(2026, 8, 1),
                after=date(2026, 9, 15),
                direction="delayed",
                delta_days=45,
                material=True,
                evidence_ids=["EV-004", "EV-003"],
            )
        ],
        warnings=[WarningCode.REQUIRED_ACCOUNT_NOT_FOUND],
        allowed_claims=["공개 공시에서 관찰된 사실 설명"],
        forbidden_claims=["투자 추천", "부도 예측", "원인 확정"],
    )


def response_factory(**updates: Any) -> SolarResponse:
    payload: dict[str, Any] = {
        "headline": "A기업 CB 공시 추가 확인 권장",
        "what_changed": [PAYMENT_DATE_CHANGE_CLAIM],
        "why_review": ["조달액은 총자산의 15.0%입니다."],
        "next_checks": [
            "공시 원문과 구조화 필드의 일치 여부 확인",
            "변경 사유와 후속 공시 확인",
        ],
        "limitations": [
            "공개 공시와 사전 정의 규칙에 따른 검토 후보이며 "
            "투자·부도·법률 판단이 아닙니다."
        ],
        "evidence_ids": ["EV-001", "EV-002", "EV-003", "EV-004"],
    }
    payload.update(updates)
    return SolarResponse.model_validate(payload)


class FakeGenerator:
    adapter_version = "harness-solar-pro3-v1"
    network_capable = False

    def __init__(self, response: SolarResponse | dict[str, Any] | str | Exception):
        self.response = response
        self.call_count = 0

    def generate(self, request: SolarRequest) -> SolarResponse | dict[str, Any] | str:
        self.call_count += 1
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class LiveGenerator(FakeGenerator):
    network_capable = True


class NetworkSpy:
    adapter_version = "harness-solar-pro3-v1"
    network_capable = True

    def __init__(self) -> None:
        self.call_count = 0

    def generate(self, request: SolarRequest) -> SolarResponse:
        self.call_count += 1
        raise AssertionError("network-capable generator must not run")


def test_solar_response_requires_strict_list_contract() -> None:
    response = response_factory()

    assert response.what_changed == [PAYMENT_DATE_CHANGE_CLAIM]
    assert response.why_review == ["조달액은 총자산의 15.0%입니다."]

    payload = response.model_dump(mode="json")
    payload["what_changed"] = PAYMENT_DATE_CHANGE_CLAIM
    with pytest.raises(ValidationError):
        SolarResponse.model_validate_json(json.dumps(payload, ensure_ascii=False))

    payload = response.model_dump(mode="json")
    payload["why_review"] = "조달액은 총자산의 15.0%입니다."
    with pytest.raises(ValidationError):
        SolarResponse.model_validate_json(json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("headline", ""),
        ("headline", " \t\r\n"),
        ("what_changed", [""]),
        ("why_review", ["   "]),
        ("next_checks", ["\n"]),
        ("limitations", ["\t"]),
        ("evidence_ids", [""]),
    ],
)
def test_solar_response_rejects_blank_contract_strings(
    field: str, bad_value: object
) -> None:
    payload = response_factory().model_dump(mode="json")
    payload[field] = bad_value

    with pytest.raises(ValidationError):
        SolarResponse.model_validate_json(json.dumps(payload, ensure_ascii=False))


def test_solar_response_json_schema_matches_pydantic_and_forbids_status_fields() -> (
    None
):
    schema = json.loads(
        (ASSET_ROOT / "solar-summary-schema.json").read_text(encoding="utf-8")
    )
    payload = response_factory().model_dump(mode="json")
    validate_json_schema(payload, schema)

    for field, bad_value in (
        ("what_changed", "not-a-list"),
        ("why_review", "not-a-list"),
        ("headline", " "),
    ):
        invalid = dict(payload)
        invalid[field] = bad_value
        with pytest.raises(JsonSchemaValidationError):
            validate_json_schema(invalid, schema)
        with pytest.raises(ValidationError):
            SolarResponse.model_validate_json(json.dumps(invalid, ensure_ascii=False))

    for required_field in (
        "headline",
        "what_changed",
        "why_review",
        "next_checks",
        "limitations",
        "evidence_ids",
    ):
        invalid = dict(payload)
        invalid.pop(required_field)
        with pytest.raises(JsonSchemaValidationError):
            validate_json_schema(invalid, schema)
        with pytest.raises(ValidationError):
            SolarResponse.model_validate_json(json.dumps(invalid, ensure_ascii=False))

    for forbidden_field in (
        "review_priority",
        "data_quality",
        "signals",
        "evaluation_status",
    ):
        invalid = dict(payload)
        invalid[forbidden_field] = "changed"
        with pytest.raises(JsonSchemaValidationError):
            validate_json_schema(invalid, schema)
        with pytest.raises(ValidationError):
            SolarResponse.model_validate_json(json.dumps(invalid, ensure_ascii=False))


def test_solar_cache_key_canonicalizes_every_set_like_collection() -> None:
    left = request_factory()
    right = left.model_copy(
        update={
            "signals": [
                signal.model_copy(
                    update={"evidence_ids": list(reversed(signal.evidence_ids))}
                )
                for signal in reversed(left.signals)
            ],
            "changes": [
                change.model_copy(
                    update={"evidence_ids": list(reversed(change.evidence_ids))}
                )
                for change in reversed(left.changes)
            ],
            "warnings": list(reversed(left.warnings)),
            "allowed_claims": list(reversed(left.allowed_claims)),
            "forbidden_claims": list(reversed(left.forbidden_claims)),
        }
    )

    assert canonicalize_solar_request(left) == canonicalize_solar_request(right)
    assert solar_cache_key(left, "1.0", "harness-solar-pro3-v1") == (
        solar_cache_key(right, "1.0", "harness-solar-pro3-v1")
    )


@pytest.mark.parametrize(
    "mutation",
    ["statement", "evidence_id", "value", "prompt_version", "adapter_version"],
)
def test_solar_cache_key_changes_for_grounding_or_version_changes(
    mutation: str,
) -> None:
    request = request_factory()
    prompt_version = "1.0"
    adapter_version = "harness-solar-pro3-v1"
    changed = request
    if mutation == "statement":
        changed = request.model_copy(
            update={
                "signals": [
                    request.signals[0].model_copy(
                        update={"statement": "문구 자체가 달라졌습니다."}
                    ),
                    *request.signals[1:],
                ]
            }
        )
    elif mutation == "evidence_id":
        changed = request.model_copy(
            update={
                "signals": [
                    request.signals[0].model_copy(update={"evidence_ids": ["EV-999"]}),
                    *request.signals[1:],
                ]
            }
        )
    elif mutation == "value":
        changed = request.model_copy(
            update={
                "changes": [
                    request.changes[0].model_copy(
                        update={"after": date(2026, 9, 16), "delta_days": 46}
                    )
                ]
            }
        )
    elif mutation == "prompt_version":
        prompt_version = "2.0"
    else:
        adapter_version = "harness-solar-pro3-v2"

    assert solar_cache_key(
        request, "1.0", "harness-solar-pro3-v1"
    ) != solar_cache_key(changed, prompt_version, adapter_version)


def test_solar_cache_canonicalization_preserves_prose_bytes() -> None:
    request = request_factory()
    canonical = canonicalize_solar_request(request)

    assert canonical["signals"][0]["statement"] == request.signals[0].statement
    assert canonical["allowed_claims"] == sorted(request.allowed_claims)
    assert "  " not in request.signals[0].statement


@pytest.mark.parametrize(
    "response",
    [
        lambda: response_factory(why_review=["근거에 없는 99.9%"]),
        lambda: response_factory(what_changed=["2027-01-01 변경"]),
        lambda: response_factory(evidence_ids=["EV-unknown"]),
    ],
)
def test_solar_validation_rejects_unknown_tokens_or_evidence(
    response: Any,
) -> None:
    validation = validate_solar_response(response(), request_factory())

    assert validation.valid is False
    assert validation.response is None


@pytest.mark.parametrize(
    "unsupported_fact",
    [
        "근거 없는 값은 9e99입니다.",
        "근거 없는 값은 9E+99입니다.",
        "근거 없는 값은 +99.9입니다.",
        "근거 없는 값은 .999입니다.",
        "근거 없는 값은 99.입니다.",
        "검토 기준일은 2027/01/01입니다.",
        "검토 기준일은 2027.01.01입니다.",
        "검토 기준일은 2027년 1월 1일입니다.",
    ],
)
def test_solar_validation_rejects_unseen_numeric_and_date_syntax(
    unsupported_fact: str,
) -> None:
    validation = validate_solar_response(
        response_factory(why_review=[unsupported_fact]),
        request_factory(),
    )

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("grounding",)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("headline", "A기업 CB 공시 추가 확인 권장 EV-UNKNOWN"),
        ("what_changed", [f"{PAYMENT_DATE_CHANGE_CLAIM} EV-UNKNOWN"]),
        ("why_review", ["조달액은 총자산의 15.0%입니다. EV-UNKNOWN"]),
        (
            "next_checks",
            ["공시 원문과 구조화 필드의 일치 여부 확인 EV-UNKNOWN"],
        ),
        (
            "limitations",
            [
                "공개 공시와 사전 정의 규칙에 따른 검토 후보이며 "
                "투자·부도·법률 판단이 아닙니다. EV-UNKNOWN"
            ],
        ),
    ],
)
def test_solar_validation_rejects_unknown_evidence_ids_in_all_prose_fields(
    field: str,
    value: object,
) -> None:
    validation = validate_solar_response(
        response_factory(**{field: value}),
        request_factory(),
    )

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("evidence",)


@pytest.mark.parametrize(
    "unsupported_fact",
    [
        "근거 없는 비율은 99.9%입니다.",
        "검토 기준일은 2027-01-01입니다.",
        "The chief executive resigned.",
    ],
)
def test_allowed_claims_cannot_launder_unsupported_facts(
    unsupported_fact: str,
) -> None:
    request = request_factory().model_copy(
        update={"allowed_claims": [unsupported_fact]}
    )

    validation = validate_solar_response(
        response_factory(why_review=[unsupported_fact]),
        request,
    )

    assert validation.valid is False
    assert validation.response is None


def test_allowed_claims_may_repeat_an_evidence_linked_exact_fact() -> None:
    request = request_factory()
    request = request.model_copy(
        update={"allowed_claims": [request.signals[0].statement]}
    )

    validation = validate_solar_response(response_factory(), request)

    assert validation.valid is True
    assert validation.response == response_factory()


@pytest.mark.parametrize(
    "allowed_claims",
    [
        ["관찰된 사실 설명", "추가 확인 항목 제안"],
        [
            "공개 공시와 검증된 계산에서 관찰된 사실만 설명합니다.",
            "검토 기준일은 2026-07-01입니다.",
        ],
    ],
)
def test_permission_claims_do_not_block_grounded_generation(
    tmp_path: Path,
    allowed_claims: list[str],
) -> None:
    request = request_factory().model_copy(
        update={"allowed_claims": allowed_claims}
    )
    generator = FakeGenerator(response_factory())

    result = generate_with_cache(
        request,
        generator,
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "fake"
    assert result.fallback_used is False
    assert generator.call_count == 1


def test_allowed_claims_cannot_become_ungrounded_provider_facts(
    tmp_path: Path,
) -> None:
    unsupported_fact = "근거 없는 비율은 99.9%입니다."
    request = request_factory().model_copy(update={"allowed_claims": [unsupported_fact]})
    generator = FakeGenerator(response_factory(why_review=[unsupported_fact]))

    result = generate_with_cache(
        request,
        generator,
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "deterministic_template"
    assert result.warning_codes == [WarningCode.SOLAR_VALIDATION_FAILED]
    assert generator.call_count == 1
    assert list(tmp_path.rglob("*.json")) == []


def test_fact_bearing_prose_must_exactly_match_evidence_linked_inputs() -> None:
    request = request_factory()

    unsupported = validate_solar_response(
        response_factory(
            what_changed=["대표이사가 사임했습니다."],
            why_review=["담보가 충분합니다."],
        ),
        request,
    )
    paraphrase = validate_solar_response(
        response_factory(
            what_changed=["납입일이 크게 변경됐습니다."],
            why_review=["조달 규모가 중요합니다."],
        ),
        request,
    )

    assert unsupported.valid is False
    assert unsupported.response is None
    assert unsupported.reasons == ("grounding",)
    assert paraphrase.valid is False
    assert paraphrase.response is None
    assert paraphrase.reasons == ("grounding",)


def test_what_changed_rejects_an_evidence_linked_signal_fact() -> None:
    request = request_factory()

    validation = validate_solar_response(
        response_factory(what_changed=[request.signals[0].statement]),
        request,
    )

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("grounding",)


def test_why_review_rejects_an_evidence_linked_change_fact() -> None:
    validation = validate_solar_response(
        response_factory(why_review=[PAYMENT_DATE_CHANGE_CLAIM]),
        request_factory(),
    )

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("grounding",)


def test_grounding_facts_require_source_evidence_ids() -> None:
    request = request_factory()
    ungrounded_signal = request.signals[0].model_copy(update={"evidence_ids": []})
    ungrounded_change = request.changes[0].model_copy(update={"evidence_ids": []})
    request = request.model_copy(
        update={
            "signals": [ungrounded_signal, *request.signals[1:]],
            "changes": [ungrounded_change],
        }
    )

    signal_validation = validate_solar_response(
        response_factory(
            why_review=[ungrounded_signal.statement],
            evidence_ids=["EV-003", "EV-004"],
        ),
        request,
    )
    change_validation = validate_solar_response(
        response_factory(
            what_changed=["payment_date: 2026-08-01 → 2026-09-15"],
            evidence_ids=["EV-001", "EV-002", "EV-003", "EV-004"],
        ),
        request_factory().model_copy(update={"changes": [ungrounded_change]}),
    )

    assert signal_validation.valid is False
    assert signal_validation.reasons == ("grounding",)
    assert change_validation.valid is False
    assert change_validation.reasons == ("grounding",)


def test_grounded_fact_claims_require_response_evidence_attribution() -> None:
    validation = validate_solar_response(
        response_factory(evidence_ids=[]),
        request_factory(),
    )

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("evidence",)


def test_exact_change_claim_without_inline_suffix_is_canonicalized() -> None:
    claim_without_suffix = PAYMENT_DATE_CHANGE_CLAIM.rsplit(" [", maxsplit=1)[0]

    validation = validate_solar_response(
        response_factory(what_changed=[claim_without_suffix]),
        request_factory(),
    )

    assert validation.valid is True
    assert validation.response == response_factory()


def test_change_field_selection_is_rebuilt_from_grounded_request() -> None:
    validation = validate_solar_response(
        response_factory(
            what_changed=[
                "payment_date: provider text is discarded",
            ]
        ),
        request_factory(),
    )

    assert validation.valid is True
    assert validation.response == response_factory()


def test_nested_evidence_linked_change_claim_is_valid() -> None:
    nested_change = FieldChange(
        dimension=ChangeDimension.MATURITY_AND_OPTIONS,
        field="call_option",
        before={
            "exercise_price": 1000,
            "start_date": "2026-08-01",
        },
        after={
            "exercise_price": 1500,
            "start_date": "2026-09-15",
        },
        direction="changed",
        material=True,
        evidence_ids=["EV-011", "EV-010"],
    )
    request = request_factory().model_copy(
        update={"changes": [*request_factory().changes, nested_change]}
    )
    response = response_factory(
        what_changed=[
            "call_option: "
            '{"exercise_price":1000,"start_date":"2026-08-01"}'
            " → "
            '{"exercise_price":1500,"start_date":"2026-09-15"}'
            " [EV-010|EV-011]"
        ],
        evidence_ids=[
            "EV-001",
            "EV-002",
            "EV-010",
            "EV-011",
        ],
    )

    validation = validate_solar_response(response, request)

    assert validation.valid is True
    assert validation.response == response


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("headline", "A기업 CB 공시 추가 확인 권장 — 추가 해석"),
        ("next_checks", ["변경 사유와 후속 공시 확인이 필요합니다."]),
        (
            "limitations",
            [
                "주의: 공개 공시와 사전 정의 규칙에 따른 검토 후보이며 "
                "투자·부도·법률 판단이 아닙니다."
            ],
        ),
    ],
)
def test_fixed_prose_fields_accept_only_exact_deterministic_templates(
    field: str,
    value: object,
) -> None:
    validation = validate_solar_response(
        response_factory(**{field: value}),
        request_factory(),
    )

    assert validation.valid is False
    assert validation.response is None


@pytest.mark.parametrize(
    "headline",
    [
        "즉시 투 자 추천",
        "매-수 권장",
        "매 도 필요",
        "거.래 권고",
        "부-도 가능",
        "파 산 예상",
        "디 폴 트 가능",
        "신용 등급 하락",
        "법률 위반 확정",
        "법적 위반이 확인됩니다.",
        "불 법 행위",
        "정정 원인은 자금난임",
        "정정 원인이 자금 부족으로 확인됩니다.",
        "변경 때문에 문제가 발생",
        "자금 조달 문제로 인해 정정됐습니다.",
        "채무불이행 가능성이 높습니다.",
        "투자를 권고합니다.",
        "주식을 사야 합니다.",
        "주식을 팔아야 합니다.",
        "주식 거래를 해야 합니다.",
        "주식을 취득해야 합니다.",
        "지 급 불 능이 예상됩니다.",
        "규정-위반이 확인됩니다.",
        "정정은 유동성 부족에서 비롯됐습니다.",
        "buy now",
        "sell recommendation",
        "ＰＵＲＣＨＡＳＥ ＳＨＡＲＥＳ ＮＯＷ",
        "default risk is elevated",
        "in.solvency is likely",
        "bank-ruptcy expected",
        "credit rating will fall",
        "legal violation confirmed",
        "REGULATORY-BREACH confirmed",
        "caused by liquidity",
        "due to a funding shortage",
        "the correction STEMS FROM funding pressure",
    ],
)
def test_solar_validation_rejects_normalized_forbidden_language(
    headline: str,
) -> None:
    validation = validate_solar_response(
        response_factory(headline=headline), request_factory()
    )

    assert validation.valid is False
    assert validation.reasons == ("forbidden_claim",)


def test_solar_validation_applies_request_specific_forbidden_claims() -> None:
    request = request_factory().model_copy(
        update={"forbidden_claims": ["시장 전체 일반화"]}
    )

    validation = validate_solar_response(
        response_factory(headline="시장-전체 일반화"), request
    )

    assert validation.valid is False


def test_fixed_fallback_disclaimer_is_the_only_forbidden_language_exception() -> None:
    response = response_factory(
        limitations=[
            "공개 공시와 사전 정의 규칙에 따른 검토 후보이며 "
            "투자·부도·법률 판단이 아닙니다."
        ]
    )

    validation = validate_solar_response(response, request_factory())

    assert validation.valid is True

    surrounding_sentence = response_factory(
        limitations=[
            "주의: 공개 공시와 사전 정의 규칙에 따른 검토 후보이며 "
            "투자·부도·법률 판단이 아닙니다."
        ]
    )
    rejected = validate_solar_response(
        surrounding_sentence,
        request_factory(),
    )
    assert rejected.valid is False
    assert rejected.reasons == ("forbidden_claim",)


def test_solar_validation_rejects_forbidden_evidence_linked_change() -> None:
    unsafe_change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.name",
        before="확인 전",
        after="REGULATORY-BREACH confirmed",
        direction="changed",
        material=True,
        evidence_ids=["EV-010"],
    )
    request = request_factory().model_copy(update={"changes": [unsafe_change]})
    response = response_factory(
        what_changed=[
            "counterparty_metadata.name: 확인 전 → REGULATORY-BREACH confirmed "
            "[EV-010]"
        ],
        evidence_ids=["EV-001", "EV-002", "EV-010"],
    )

    validation = validate_solar_response(response, request)

    assert validation.valid is False
    assert validation.response is None
    assert validation.reasons == ("forbidden_claim",)


def test_solar_validation_rejects_malformed_or_status_changing_provider_objects() -> (
    None
):
    payload = response_factory().model_dump(mode="json")
    payload["review_priority"] = "INFO"

    validation = validate_solar_response(payload, request_factory())

    assert validation.valid is False
    assert validation.response is None


def test_fake_valid_response_is_validated_cached_and_returned(
    tmp_path: Path,
) -> None:
    request = request_factory()
    generator = FakeGenerator(response_factory())
    cache = ValidatedJsonCache(tmp_path)

    result = generate_with_cache(request, generator, cache, mode=AiMode.FAKE)

    assert isinstance(result, NarrativeResult)
    assert result.response == response_factory()
    assert result.source == "fake"
    assert result.fallback_used is False
    assert result.llm_fallback_count_increment == 0
    assert result.warning_codes == []
    assert generator.call_count == 1
    cache_path = cache.cache_path(
        "solar-narrative",
        "solar",
        solar_cache_key(request, "1.0", generator.adapter_version),
    )
    assert cache_path.is_file()


def test_fake_mode_rejects_network_capable_or_unspecified_adapters(
    tmp_path: Path,
) -> None:
    request = request_factory()
    network = NetworkSpy()

    result = generate_with_cache(
        request, network, ValidatedJsonCache(tmp_path), mode=AiMode.FAKE
    )

    assert result.source == "deterministic_template"
    assert result.fallback_used is True
    assert result.llm_fallback_count_increment == 1
    assert result.warning_codes == [WarningCode.SOLAR_VALIDATION_FAILED]
    assert network.call_count == 0

    class UnknownGenerator:
        adapter_version = "harness-solar-pro3-v1"

        def generate(self, request: SolarRequest) -> SolarResponse:
            raise AssertionError("unknown adapter must not run")

    unknown = generate_with_cache(
        request,
        UnknownGenerator(),
        ValidatedJsonCache(tmp_path / "unknown"),
        mode=AiMode.FAKE,
    )
    assert unknown.source == "deterministic_template"


def test_prefer_live_rejects_non_network_adapter_without_calling_it(
    tmp_path: Path,
) -> None:
    generator = FakeGenerator(response_factory())

    result = generate_with_cache(
        request_factory(),
        generator,
        ValidatedJsonCache(tmp_path),
        mode=AiMode.PREFER_LIVE,
    )

    assert result.source == "deterministic_template"
    assert result.fallback_used is True
    assert result.warning_codes == [WarningCode.SOLAR_VALIDATION_FAILED]
    assert generator.call_count == 0
    assert list(tmp_path.rglob("*.json")) == []


def test_offline_mode_never_calls_generator_and_uses_valid_cache(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    seeded = generate_with_cache(
        request,
        FakeGenerator(response_factory()),
        cache,
        mode=AiMode.FAKE,
    )
    assert seeded.source == "fake"
    network = NetworkSpy()

    result = generate_with_cache(request, network, cache, mode=AiMode.OFFLINE)

    assert result.source == "cache"
    assert result.fallback_used is False
    assert result.llm_fallback_count_increment == 0
    assert network.call_count == 0


def test_offline_cache_miss_uses_template_without_lowering_quality(
    tmp_path: Path,
) -> None:
    request = request_factory()
    network = NetworkSpy()

    result = generate_with_cache(
        request, network, ValidatedJsonCache(tmp_path), mode=AiMode.OFFLINE
    )

    assert request.data_quality is DataQuality.COMPLETE
    assert not hasattr(result, "data_quality")
    assert result.source == "deterministic_template"
    assert result.fallback_used is True
    assert result.llm_fallback_count_increment == 1
    assert network.call_count == 0


def test_invalid_live_response_is_not_cached_and_falls_back(
    tmp_path: Path,
) -> None:
    request = request_factory()
    generator = LiveGenerator(response_factory(why_review=["근거에 없는 99.9%"]))
    cache = ValidatedJsonCache(tmp_path)

    result = generate_with_cache(request, generator, cache, mode=AiMode.PREFER_LIVE)

    assert result.source == "deterministic_template"
    assert result.warning_codes == [WarningCode.SOLAR_VALIDATION_FAILED]
    assert list(tmp_path.rglob("*.json")) == []


def test_prefer_live_failure_uses_same_key_valid_cache(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    generate_with_cache(
        request,
        FakeGenerator(response_factory()),
        cache,
        mode=AiMode.FAKE,
    )
    failed = LiveGenerator(SolarGenerationError("provider unavailable"))

    result = generate_with_cache(request, failed, cache, mode=AiMode.PREFER_LIVE)

    assert result.source == "cache"
    assert result.fallback_used is False
    assert WarningCode.SOLAR_VALIDATION_FAILED in result.warning_codes


def test_corrupt_cache_is_a_warning_and_template_miss(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    generator = FakeGenerator(response_factory())
    generate_with_cache(request, generator, cache, mode=AiMode.FAKE)
    key = solar_cache_key(request, "1.0", generator.adapter_version)
    path = cache.cache_path("solar-narrative", "solar", key)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["payload"]["headline"] = "bytes changed without digest"
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    result = generate_with_cache(request, NetworkSpy(), cache, mode=AiMode.OFFLINE)

    assert result.source == "deterministic_template"
    assert result.warning_codes == [WarningCode.AI_CACHE_INVALID]


def test_cache_payload_is_grounded_again_after_generic_cache_validation(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    generator = FakeGenerator(response_factory())
    generate_with_cache(request, generator, cache, mode=AiMode.FAKE)
    key = solar_cache_key(request, "1.0", generator.adapter_version)
    path = cache.cache_path("solar-narrative", "solar", key)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["payload"]["evidence_ids"] = ["EV-unknown"]
    record["payload_sha256"] = payload_sha256(record["payload"])
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    result = generate_with_cache(request, NetworkSpy(), cache, mode=AiMode.OFFLINE)

    assert result.source == "deterministic_template"
    assert result.warning_codes == [WarningCode.AI_CACHE_INVALID]


def test_valid_live_result_survives_rejected_corrupt_cache_write(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    generator = LiveGenerator(response_factory())
    key = solar_cache_key(request, "1.0", generator.adapter_version)
    path = cache.cache_path("solar-narrative", "solar", key)
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")

    result = generate_with_cache(request, generator, cache, mode=AiMode.PREFER_LIVE)

    assert result.source == "live"
    assert result.fallback_used is False
    assert result.warning_codes == [WarningCode.AI_CACHE_INVALID]
    assert path.read_text(encoding="utf-8") == "{"


def test_deterministic_fallback_uses_only_request_facts_and_sorted_ids(
    tmp_path: Path,
) -> None:
    request = request_factory()

    result = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "deterministic_template"
    assert result.fallback_used is True
    assert result.llm_fallback_count_increment == 1
    assert "조달액은 총자산의 15.0%입니다." in result.rendered_text
    assert "납입일이 45일 변경됐습니다." in result.rendered_text
    assert "2026-08-01" in result.rendered_text
    assert "2026-09-15" in result.rendered_text
    assert "EV-001|EV-002" in result.rendered_text
    assert "EV-003|EV-004" in result.rendered_text
    assert "투자·부도·법률 판단이 아닙니다." in result.rendered_text
    assert "99.9" not in result.rendered_text
    assert result.response.evidence_ids == [
        "EV-001",
        "EV-002",
        "EV-003",
        "EV-004",
    ]


def test_deterministic_fallback_omits_facts_without_source_evidence(
    tmp_path: Path,
) -> None:
    request = request_factory()
    request = request.model_copy(
        update={
            "signals": [
                signal.model_copy(update={"evidence_ids": []})
                for signal in request.signals
            ],
            "changes": [
                change.model_copy(update={"evidence_ids": []})
                for change in request.changes
            ],
        }
    )

    result = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "deterministic_template"
    assert result.response.what_changed == []
    assert result.response.why_review == []
    assert result.response.evidence_ids == []
    assert "조달액은 총자산의 15.0%입니다." not in result.rendered_text
    assert "납입일이 45일 변경됐습니다." not in result.rendered_text
    assert "2026-08-01" not in result.rendered_text
    assert "2026-09-15" not in result.rendered_text


@pytest.mark.parametrize(
    "unsafe_statement",
    [
        "주식을 취득해야 합니다.",
        "in.solvency is likely",
        "REGULATORY-BREACH confirmed",
        "the correction STEMS FROM funding pressure",
    ],
)
def test_deterministic_fallback_omits_forbidden_signal_statements(
    tmp_path: Path,
    unsafe_statement: str,
) -> None:
    request = request_factory()
    unsafe_signal = request.signals[0].model_copy(
        update={"statement": unsafe_statement}
    )
    request = request.model_copy(
        update={"signals": [unsafe_signal, *request.signals[1:]]}
    )

    result = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "deterministic_template"
    assert unsafe_statement not in result.response.why_review
    assert unsafe_statement not in result.rendered_text
    assert "EV-001" not in result.response.evidence_ids
    assert "EV-002" not in result.response.evidence_ids


def test_deterministic_fallback_omits_forbidden_change_values(
    tmp_path: Path,
) -> None:
    unsafe_change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.name",
        before="확인 전",
        after="REGULATORY-BREACH confirmed",
        direction="changed",
        material=True,
        evidence_ids=["EV-010"],
    )
    request = request_factory().model_copy(update={"changes": [unsafe_change]})

    result = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert result.source == "deterministic_template"
    assert result.response.what_changed == []
    assert "REGULATORY-BREACH" not in result.rendered_text
    assert "EV-010" not in result.response.evidence_ids


@pytest.mark.parametrize(
    "solar_request",
    (
        request_factory().model_copy(update={"company": "buy shares now"}),
        request_factory().model_copy(
            update={
                "forbidden_claims": [
                    *request_factory().forbidden_claims,
                    "변경 사유와 후속 공시 확인",
                ]
            }
        ),
    ),
)
def test_deterministic_fallback_always_passes_public_validation(
    tmp_path: Path,
    solar_request: SolarRequest,
) -> None:
    result = generate_with_cache(
        solar_request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    validation = validate_solar_response(result.response, solar_request)
    assert result.source == "deterministic_template"
    assert validation.valid is True
    assert validation.response == result.response


@pytest.mark.parametrize(
    "unsafe_statement",
    (
        "hold this stock",
        "go long on this stock",
        "we recommend this company",
        "the correction was driven by funding pressure",
        "regulations were breached",
        "failure to service debt is likely",
        "bуy shares now",
    ),
)
def test_semantic_and_mixed_script_prohibited_claims_are_rejected_everywhere(
    tmp_path: Path,
    unsafe_statement: str,
) -> None:
    request = request_factory()
    unsafe_signal = request.signals[0].model_copy(
        update={"statement": unsafe_statement}
    )
    request = request.model_copy(
        update={"signals": [unsafe_signal, *request.signals[1:]]}
    )
    provider_response = response_factory(
        why_review=[unsafe_statement],
    )

    validation = validate_solar_response(provider_response, request)
    fallback = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert validation.valid is False
    assert validation.reasons == ("forbidden_claim",)
    assert unsafe_statement not in fallback.response.why_review
    assert unsafe_statement not in fallback.rendered_text


def test_prefer_live_capability_rejection_uses_same_key_valid_cache(
    tmp_path: Path,
) -> None:
    request = request_factory()
    cache = ValidatedJsonCache(tmp_path)
    generate_with_cache(
        request,
        FakeGenerator(response_factory()),
        cache,
        mode=AiMode.FAKE,
    )
    unavailable = FakeGenerator(
        SolarGenerationError("non-network adapter must not run")
    )

    result = generate_with_cache(
        request,
        unavailable,
        cache,
        mode=AiMode.PREFER_LIVE,
    )

    assert result.source == "cache"
    assert result.fallback_used is False
    assert unavailable.call_count == 0


def test_inline_evidence_must_belong_to_its_selected_fact() -> None:
    unsafe_change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.name",
        before="확인 전",
        after="Subscriber [EV-001]",
        direction="changed",
        material=True,
        evidence_ids=["EV-010"],
    )
    request = request_factory().model_copy(update={"changes": [unsafe_change]})
    response = response_factory(
        what_changed=[
            "counterparty_metadata.name: 확인 전 → Subscriber [EV-001] [EV-010]"
        ],
        why_review=[],
        evidence_ids=["EV-010"],
    )

    validation = validate_solar_response(response, request)

    assert validation.valid is False
    assert validation.reasons == ("evidence",)


def test_response_evidence_ids_must_exactly_support_selected_facts() -> None:
    response = response_factory(
        what_changed=[],
        why_review=[],
        evidence_ids=["EV-001"],
    )

    validation = validate_solar_response(response, request_factory())

    assert validation.valid is False
    assert validation.reasons == ("evidence",)


def test_investment_securities_proper_noun_is_not_treated_as_advice(
    tmp_path: Path,
) -> None:
    change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.name",
        before="확인 전",
        after="Korea Investment Securities",
        direction="changed",
        material=True,
        evidence_ids=["EV-010"],
    )
    request = request_factory().model_copy(update={"changes": [change]})
    claim = (
        "counterparty_metadata.name: 확인 전 → Korea Investment Securities "
        "[EV-010]"
    )
    provider = response_factory(
        what_changed=[claim],
        why_review=[],
        evidence_ids=["EV-010"],
    )

    validation = validate_solar_response(provider, request)
    fallback = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert validation.valid is True
    assert claim in fallback.response.what_changed
    assert "EV-010" in fallback.response.evidence_ids


def test_korean_investment_entity_name_is_not_treated_as_advice(
    tmp_path: Path,
) -> None:
    change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.max_shareholder_name",
        before="조은희",
        after="엑셀시아캔디엑스사모투자합자회사",
        direction="changed",
        material=True,
        evidence_ids=["EV-010"],
    )
    request = request_factory().model_copy(update={"changes": [change]})
    claim = (
        "counterparty_metadata.max_shareholder_name: 조은희 → "
        "엑셀시아캔디엑스사모투자합자회사 [EV-010]"
    )
    provider = response_factory(
        what_changed=[claim],
        why_review=[],
        evidence_ids=["EV-010"],
    )

    validation = validate_solar_response(provider, request)
    fallback = generate_with_cache(
        request,
        FakeGenerator(SolarGenerationError("no provider")),
        ValidatedJsonCache(tmp_path),
        mode=AiMode.FAKE,
    )

    assert validation.valid is True
    assert claim in fallback.response.what_changed
    assert "EV-010" in fallback.response.evidence_ids


def test_strict_provider_parser_accepts_only_plain_json_message_content() -> None:
    response = response_factory()
    payload = {
        "model": "solar-pro3",
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        response.model_dump(mode="json"), ensure_ascii=False
                    )
                }
            }
        ]
    }

    assert parse_upstage_solar_response(payload) == response

    fenced = {
        "model": "solar-pro3",
        "choices": [
            {
                "message": {
                    "content": "```json\n"
                    + json.dumps(response.model_dump(mode="json"))
                    + "\n```"
                }
            }
        ]
    }
    with pytest.raises(SolarGenerationError):
        parse_upstage_solar_response(fenced)


def test_provider_parser_accepts_dated_solar_pro3_attestation() -> None:
    response = response_factory()
    payload = {
        "model": "solar-pro3-260323",
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        response.model_dump(mode="json"),
                        ensure_ascii=False,
                    )
                }
            }
        ],
    }

    assert parse_upstage_solar_response(payload) == response


def test_provider_parser_defaults_omitted_fixed_schema_version() -> None:
    response = response_factory()
    content = response.model_dump(mode="json")
    content.pop("schema_version")

    parsed = parse_upstage_solar_response(
        {
            "model": "solar-pro3-260323",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(content, ensure_ascii=False),
                    }
                }
            ],
        }
    )

    assert parsed == response


def test_provider_parser_deduplicates_top_level_evidence_ids() -> None:
    response = response_factory()
    content = response.model_dump(mode="json")
    content["evidence_ids"] = [
        "EV-001",
        "EV-002",
        "EV-003",
        "EV-003",
        "EV-004",
        "EV-004",
    ]

    parsed = parse_upstage_solar_response(
        {
            "model": "solar-pro3-260323",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(content, ensure_ascii=False),
                    }
                }
            ],
        }
    )

    assert parsed == response


def test_provider_parser_rejects_duplicate_response_keys() -> None:
    content = json.dumps(
        response_factory().model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    duplicated = content.replace(
        '"headline":',
        '"headline":"duplicate","headline":',
        1,
    )

    with pytest.raises(SolarGenerationError):
        parse_upstage_solar_response(
            {
                "model": "solar-pro3",
                "choices": [{"message": {"content": duplicated}}],
            }
        )


def test_provider_parser_rejects_reported_model_substitution() -> None:
    response = response_factory()
    payload = {
        "model": "solar-pro",
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        response.model_dump(mode="json"),
                        ensure_ascii=False,
                    )
                }
            }
        ],
    }

    with pytest.raises(SolarGenerationError, match="solar-pro3"):
        parse_upstage_solar_response(payload)


def test_provider_parser_requires_explicit_solar_pro3_model_before_content() -> None:
    with pytest.raises(SolarGenerationError, match="model.*solar-pro3"):
        parse_upstage_solar_response(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                response_factory().model_dump(mode="json"),
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
        )

    with pytest.raises(SolarGenerationError, match="model.*solar-pro3"):
        parse_upstage_solar_response({"choices": []})


@pytest.mark.parametrize(
    "payload",
    [
        {"model": "solar-pro3"},
        {"model": "solar-pro3", "choices": []},
        {"model": "solar-pro3", "choices": [{"message": {}}]},
        {
            "model": "solar-pro3",
            "choices": [{"message": {"content": []}}],
        },
        {
            "model": "solar-pro3",
            "choices": [{"message": {"content": "[]"}}],
        },
        {
            "model": "solar-pro3",
            "choices": [{"message": {"content": '{"headline":"partial"}'}}],
        },
    ],
)
def test_provider_parser_rejects_malformed_envelopes(payload: dict[str, Any]) -> None:
    with pytest.raises(SolarGenerationError):
        parse_upstage_solar_response(payload)


class FakeHttpResponse:
    def __init__(self, payload: dict[str, Any]):
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class CapturingSession:
    def __init__(self, response: FakeHttpResponse | Exception):
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, endpoint: str, **kwargs: Any) -> FakeHttpResponse:
        self.calls.append({"endpoint": endpoint, **kwargs})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SequenceSession:
    def __init__(self, responses: list[FakeHttpResponse]):
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    def post(self, endpoint: str, **kwargs: Any) -> FakeHttpResponse:
        self.calls.append({"endpoint": endpoint, **kwargs})
        return self.responses.pop(0)


def test_upstage_generator_uses_solar_pro3_endpoint_and_token() -> None:
    response = response_factory()
    session = CapturingSession(
        FakeHttpResponse(
            {
                "model": "solar-pro3",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                response.model_dump(mode="json"),
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
        )
    )
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid/v1/chat/completions",
        api_key="secret-token",
        model="solar-pro3",
        session=session,
    )

    assert generator.generate(request_factory()) == response
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["endpoint"] == "https://harness.invalid/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer secret-token"
    assert call["json"]["model"] == "solar-pro3"
    assert call["json"]["temperature"] == 0
    assert call["json"]["response_format"] == {"type": "json_object"}
    system_prompt = call["json"]["messages"][0]["content"]
    assert '"schema_version"' in system_prompt
    assert '"what_changed"' in system_prompt
    assert '"why_review"' in system_prompt
    assert "A기업 CB 공시 추가 확인 권장" in system_prompt
    assert PAYMENT_DATE_CHANGE_CLAIM in system_prompt
    assert "조달액은 총자산의 15.0%입니다." in system_prompt
    assert "공시 원문과 구조화 필드의 일치 여부 확인" in system_prompt
    assert "변경 사유와 후속 공시 확인" in system_prompt
    assert "투자·부도·법률 판단이 아닙니다." in system_prompt
    assert "secret-token" not in json.dumps(call["json"], ensure_ascii=False)


def test_upstage_generator_retries_a_grounding_invalid_response() -> None:
    invalid = response_factory(
        what_changed=["unknown_field: unsupported ETF"],
    )
    valid = response_factory()
    session = SequenceSession(
        [
            FakeHttpResponse(
                {
                    "model": "solar-pro3",
                    "choices": [
                        {
                            "message": {
                                "content": invalid.model_dump_json(),
                            }
                        }
                    ],
                }
            ),
            FakeHttpResponse(
                {
                    "model": "solar-pro3",
                    "choices": [
                        {
                            "message": {
                                "content": valid.model_dump_json(),
                            }
                        }
                    ],
                }
            ),
        ]
    )
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid/v1/chat/completions",
        api_key="secret-token",
        model="solar-pro3",
        session=session,
    )

    assert generator.generate(request_factory()) == valid
    assert len(session.calls) == 2


def test_upstage_generator_normalizes_mapping_claim_selection() -> None:
    request = request_factory()
    selected_signal = request.signals[0]
    claim_with_ids = (
        f"{selected_signal.statement} "
        f"[{'|'.join(sorted(selected_signal.evidence_ids))}]"
    )
    content = response_factory().model_dump(mode="json")
    content["why_review"] = {
        selected_signal.statement: sorted(selected_signal.evidence_ids),
        claim_with_ids: sorted(selected_signal.evidence_ids),
    }
    session = CapturingSession(
        FakeHttpResponse(
            {
                "model": "solar-pro3",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                content,
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            }
        )
    )
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid/v1/chat/completions",
        api_key="secret-token",
        model="solar-pro3",
        session=session,
        max_attempts=1,
    )

    assert generator.generate(request) == response_factory()


def test_upstage_generator_restores_selected_claim_evidence_union() -> None:
    content = response_factory().model_dump(mode="json")
    content["evidence_ids"] = ["EV-003", "EV-004"]
    session = CapturingSession(
        FakeHttpResponse(
            {
                "model": "solar-pro3",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                content,
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            }
        )
    )
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid/v1/chat/completions",
        api_key="secret-token",
        model="solar-pro3",
        session=session,
        max_attempts=1,
    )

    assert generator.generate(request_factory()) == response_factory()


@pytest.mark.parametrize(
    "reported_model",
    [None, "solar-pro", "solar-pro3-latest", "solar-pro3-260323-extra"],
)
def test_upstage_generator_preserves_explicit_provider_model_error(
    reported_model: str | None,
) -> None:
    payload: dict[str, Any] = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        response_factory().model_dump(mode="json"),
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }
    if reported_model is not None:
        payload["model"] = reported_model
    session = CapturingSession(FakeHttpResponse(payload))
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid/v1/chat/completions",
        api_key="secret-token",
        model="solar-pro3",
        session=session,
    )

    with pytest.raises(SolarGenerationError, match="model.*solar-pro3"):
        generator.generate(request_factory())

    assert len(session.calls) == 3


def test_upstage_generator_rejects_model_substitution() -> None:
    with pytest.raises(SolarGenerationError, match="solar-pro3"):
        UpstageSolarGenerator(
            endpoint="https://harness.invalid",
            api_key="secret",
            model="solar-pro",
        )


def test_upstage_generator_bounds_attempts_and_never_leaks_token() -> None:
    session = CapturingSession(requests.ConnectionError("provider body secret"))
    generator = UpstageSolarGenerator(
        endpoint="https://harness.invalid",
        api_key="do-not-leak",
        model="solar-pro3",
        session=session,
        max_attempts=99,
    )

    with pytest.raises(SolarGenerationError) as captured:
        generator.generate(request_factory())

    assert len(session.calls) == 3
    assert "do-not-leak" not in str(captured.value)
    assert "provider body secret" not in str(captured.value)
