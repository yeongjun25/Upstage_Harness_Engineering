"""
CB 제출 필터링, 보고서명 정규화, CB 구조화 snapshot 생성.

책임 (docs/spec.md 23.3):
- CB 제출 필터링
- 보고서명 정규화
- CB 구조화 snapshot 생성
- 버전별 원문 확보 조건 판단

숫자 계산·날짜 비교 외의 신호 판정(F1~F5, review_priority 등)은 여기 넣지 않는다.
사건 연결·정정 diff는 event_registry.py의 책임이다.
"""

import re
from datetime import datetime
from typing import Optional

from signaldart.schemas import CBSubmissionSnapshot, DisclosureSummary

_CB_REPORT_KEYWORD = "전환사채권발행결정"
# 2026-07-28 실제 OpenDART 데이터로 확인: report_nm이 단독 "전환사채권발행결정"이 아니라
# "주요사항보고서(전환사채권발행결정)" 형태로 온다 (예: rcept_no 20221205000341, 이엔플러스).
# docs/spec.md 13.2의 예시는 단순화된 표기였다. 두 형태를 모두 인식한다.
_CB_REPORT_BASE_NAMES = {
    _CB_REPORT_KEYWORD,
    f"주요사항보고서({_CB_REPORT_KEYWORD})",
}

_BRACKET_PREFIX_PATTERN = re.compile(r"^\s*\[([^\]]+)\]\s*")
# docs/spec.md 13.2: 분리 대상 접두어
_CORRECTION_PREFIX_KEYWORDS = {"기재정정", "첨부정정", "정정", "철회"}

# docs/spec.md 9.2: MVP에서 우선 사용하는 자금 사용목적 필드
# (counterparty_entity 등 9.2 표에 없는 필드는 구조화 API로 채우지 않는다)
_USE_OF_PROCEEDS_FIELD_MAP = {
    "fdpp_fclt": "facility_krw",
    "fdpp_bsninh": "business_acquisition_krw",
    "fdpp_op": "operating_krw",
    "fdpp_dtrp": "debt_repayment_krw",
    "fdpp_ocsa": "other_securities_krw",
    "fdpp_etc": "other_krw",
}

# docs/spec.md 23.3 "버전별 원문 확보 조건 판단": 이 핵심 필드가 비어 있으면
# 구조화 API만으로는 부족하다고 본다 (18.2 Document AI 호출 조건과 연결).
_CRITICAL_CB_SNAPSHOT_FIELDS = (
    "amount_krw",
    "payment_date",
    "maturity_date",
    "conversion_price_krw",
    "board_decision_date",
)


def _extract_prefixes_and_base_name(raw_report_name: str) -> tuple[list[str], str]:
    prefixes: list[str] = []
    remaining = raw_report_name or ""
    while True:
        match = _BRACKET_PREFIX_PATTERN.match(remaining)
        if not match:
            break
        prefixes.append(match.group(1))
        remaining = remaining[match.end():]
    return prefixes, remaining


def _strip_whitespace(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def is_cb_disclosure(raw_report_name: str) -> bool:
    """접두어를 뗀 뒤 전환사채권발행결정 1종인지 판별한다 (docs/spec.md 13.2).

    실제 데이터에서는 "전환사채권발행결정" 단독 표기와 "주요사항보고서(전환사채권발행결정)"
    표기가 둘 다 나타난다 (_CB_REPORT_BASE_NAMES 주석 참고).
    """
    _, base_name = _extract_prefixes_and_base_name(raw_report_name)
    return _strip_whitespace(base_name) in _CB_REPORT_BASE_NAMES


def is_correction_report(raw_report_name: str) -> bool:
    """보고서명 접두어로 정정·철회 공시인지 판별한다 (docs/spec.md 13.2, 13.4, 13.5).

    철회([철회])도 기존 사건에 대한 후속 제출로 취급되어 정정과 같은 매칭 경로를 타므로
    (docs/spec.md 13.5) is_correction=True로 함께 분류한다.
    """
    prefixes, _ = _extract_prefixes_and_base_name(raw_report_name)
    return any(prefix in _CORRECTION_PREFIX_KEYWORDS for prefix in prefixes)


def filter_cb_submissions(raw_disclosures: list[dict]) -> list[dict]:
    """공시검색 API 원본 목록에서 CB 발행결정 1종(정정 포함) 외 제출을 제거한다
    (docs/spec.md 24 Task 3 완료조건: "CB 1종 외 제출 0건 포함")."""
    return [raw for raw in raw_disclosures if is_cb_disclosure(raw.get("report_nm", ""))]


def _parse_receipt_date(rcept_dt: str) -> str:
    return datetime.strptime(rcept_dt, "%Y%m%d").strftime("%Y-%m-%d")


def normalize_disclosure(raw: dict) -> DisclosureSummary:
    """공시검색 API 원본 한 건을 DisclosureSummary로 정규화한다 (docs/spec.md 23.3, D.1).

    CB 발행결정이 아닌 항목이 들어오면 오용을 막기 위해 즉시 실패한다.
    호출 전에 filter_cb_submissions로 걸러야 한다.
    """
    report_name = raw.get("report_nm", "")
    if not is_cb_disclosure(report_name):
        raise ValueError(f"CB 발행결정 공시가 아닙니다: {report_name!r}")

    return DisclosureSummary(
        submission_id=raw["rcept_no"],
        corp_code=raw["corp_code"],
        corp_name=raw.get("corp_name", ""),
        receipt_date=_parse_receipt_date(raw["rcept_dt"]),
        raw_report_name=report_name,
        is_correction=is_correction_report(report_name),
    )


def _parse_amount_krw(raw_value) -> Optional[int]:
    """docs/spec.md 14.1: 쉼표·공백·-·빈 문자열은 결측(None)이며 0으로 바꾸지 않는다."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).replace(",", "").strip()
    if cleaned in ("", "-"):
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


# 2026-07-28 실제 OpenDART cvbdIsDecsn.json 응답으로 확인: bddd/pymd/bd_mtd/cvrqpd_bgd 등은
# "20220530"이 아니라 "2022년 05월 30일" 형식으로 온다 (예: 이엔플러스 rcept_no 20220603000364).
# docs/spec.md 14.2는 내부 형식(YYYY-MM-DD)만 규정하고 원본 형식은 명시하지 않았는데,
# 이 형식만 처리하도록 짜여 있으면 모든 날짜가 조용히 None이 되는 문제가 있었다.
_CB_DATE_FORMATS = ("%Y년 %m월 %d일", "%Y%m%d")


def _parse_cb_date(raw_value) -> Optional[str]:
    """docs/spec.md 14.2: 미정·-·빈 문자열은 결측(None), 나머지는 YYYY-MM-DD로 변환한다."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    if cleaned in ("", "-", "미정"):
        return None
    for date_format in _CB_DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, date_format).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _clean_optional_str(raw_value) -> Optional[str]:
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    return cleaned if cleaned not in ("", "-") else None


def build_cb_snapshot(raw: dict, submission: DisclosureSummary) -> CBSubmissionSnapshot:
    """전환사채권 발행결정 주요정보 API 원본 한 건을 CBSubmissionSnapshot으로 정규화한다
    (docs/spec.md 9.2, 14.1~14.3, D.2).

    counterparty_entity는 docs/spec.md 9.2 표(MVP 우선 사용 필드)에 없으므로 채우지 않는다.
    필요하면 팀원2의 Document AI 보완을 거친다 (docs/spec.md 18.2).
    """
    raw_rcept_no = raw.get("rcept_no")
    if raw_rcept_no is not None and raw_rcept_no != submission.submission_id:
        raise ValueError(
            "raw CB 레코드와 submission의 rcept_no가 일치하지 않습니다: "
            f"raw={raw_rcept_no!r}, submission={submission.submission_id!r}"
        )

    use_of_proceeds: dict[str, int] = {}
    for raw_field, normalized_key in _USE_OF_PROCEEDS_FIELD_MAP.items():
        amount = _parse_amount_krw(raw.get(raw_field))
        if amount is not None:
            use_of_proceeds[normalized_key] = amount

    return CBSubmissionSnapshot(
        submission_id=submission.submission_id,
        corp_code=submission.corp_code,
        bond_round=_clean_optional_str(raw.get("bd_tm")),
        amount_krw=_parse_amount_krw(raw.get("bd_fta")),
        payment_date=_parse_cb_date(raw.get("pymd")),
        maturity_date=_parse_cb_date(raw.get("bd_mtd")),
        conversion_price_krw=_parse_amount_krw(raw.get("cv_prc")),
        conversion_start_date=_parse_cb_date(raw.get("cvrqpd_bgd")),
        conversion_end_date=_parse_cb_date(raw.get("cvrqpd_edd")),
        board_decision_date=_parse_cb_date(raw.get("bddd")),
        use_of_proceeds=use_of_proceeds,
    )


def requires_original_document(snapshot: CBSubmissionSnapshot) -> bool:
    """구조화 API 핵심 필드가 비어 있어 원문 확보(Document AI)가 필요한지 판단한다
    (docs/spec.md 23.3 "버전별 원문 확보 조건 판단", 18.2 Document AI 호출 조건)."""
    return any(
        getattr(snapshot, field_name) is None for field_name in _CRITICAL_CB_SNAPSHOT_FIELDS
    )
