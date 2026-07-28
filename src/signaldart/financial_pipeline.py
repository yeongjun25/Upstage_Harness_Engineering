"""
공시일 기준 재무 snapshot 선택과 계정 매핑.

책임 (docs/spec.md 23.5):
- 공시일 기준 보고서 후보 선택
- CFS 우선·OFS 폴백
- 계정 매핑
- 동일 기간 금액 선택
- 미래정보 누출 방지

F1~F5 판정(예: 부채비율 계산 자체)은 signal_engine.py의 책임이다. 이 파일은 "그 시점에
쓸 수 있었던 재무 숫자가 무엇인지"만 정하고 채운다.
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from signaldart import dart_client
from signaldart.schemas import FinancialSnapshot

_ACCOUNT_MAPPING_PATH = Path("references/account-mapping.yaml")

# 사업보고서~다음 정기보고서 사이 최장 간극(연간보고서 발표 지연 등)을 넉넉히 덮는 조회 기간.
# docs/spec.md 15.3 step1에서 "정기보고서 후보를 찾는다"고만 하고 구체적 lookback은 정하지
# 않아, 분기~사업보고서 간 최대 공백을 여유 있게 덮도록 잡았다.
_PERIODIC_REPORT_LOOKBACK_DAYS = 450

_ANNUAL_REPORT_CODE = "11011"

# docs/spec.md 15.2
_REPORT_NAME_TO_CODE: List[Tuple[str, str]] = [
    ("사업보고서", "11011"),
    ("반기보고서", "11012"),
    ("1분기보고서", "11013"),
    ("3분기보고서", "11014"),
]

_PERIOD_SUFFIX_PATTERN = re.compile(r"\((\d{4})\.\d{2}\)")


class FinancialDataUnavailableError(RuntimeError):
    """공시일 이전에 조회 가능한 정기보고서 후보가 하나도 없을 때 발생한다."""


@dataclass
class ReportCandidate:
    """select_latest_financial_report의 결과.

    schemas.py(D.1~D.8)에는 없는 타입이라 event_registry.py의 EventRegistry/MatchResult와
    같은 이유로 이 파일 안에서만 정의한다 (docs/spec.md 23.1 models.py 목록에는 있으나
    팀원2 파일이 직접 참조하지 않는 내부 작업 상태).
    """

    corp_code: str
    financial_rcept_no: str
    business_year: str
    report_code: str
    as_of_date: date
    fs_div: str
    warnings: List[str] = field(default_factory=list)


def _classify_periodic_report(report_nm: str) -> Optional[str]:
    for keyword, code in _REPORT_NAME_TO_CODE:
        if keyword in report_nm:
            return code
    return None


def _extract_business_year(report_nm: str) -> Optional[str]:
    match = _PERIOD_SUFFIX_PATTERN.search(report_nm)
    if not match:
        return None
    return match.group(1)


def select_latest_financial_report(corp_code: str, as_of_date: date) -> ReportCandidate:
    """공시일 이전(포함)에 접수된 가장 최신 정기보고서를 고르고 CFS/OFS를 확정한다
    (docs/spec.md 15.3, 10.6 미래정보 누출 방지).
    """
    end_date_str = as_of_date.strftime("%Y%m%d")
    start_date_str = (as_of_date - timedelta(days=_PERIODIC_REPORT_LOOKBACK_DAYS)).strftime(
        "%Y%m%d"
    )

    raw_disclosures = dart_client.fetch_disclosures(corp_code, start_date_str, end_date_str)

    candidates: List[Tuple[str, str, str, str]] = []
    for raw in raw_disclosures:
        report_nm = raw.get("report_nm", "")
        report_code = _classify_periodic_report(report_nm)
        business_year = _extract_business_year(report_nm)
        if report_code is None or business_year is None:
            continue

        rcept_dt = raw.get("rcept_dt", "")
        if not rcept_dt or rcept_dt > end_date_str:
            # docs/spec.md 10.6: 공시일 이후 보고서는 절대 쓰지 않는다.
            continue

        candidates.append((rcept_dt, raw["rcept_no"], business_year, report_code))

    if not candidates:
        raise FinancialDataUnavailableError(
            f"{corp_code}의 {as_of_date} 이전 정기보고서 후보를 찾지 못했습니다."
        )

    candidates.sort(key=lambda item: item[0])
    _latest_rcept_dt, latest_rcept_no, business_year, report_code = candidates[-1]

    fs_div, warnings = _resolve_fs_div(corp_code, business_year, report_code)

    return ReportCandidate(
        corp_code=corp_code,
        financial_rcept_no=latest_rcept_no,
        business_year=business_year,
        report_code=report_code,
        as_of_date=as_of_date,
        fs_div=fs_div,
        warnings=warnings,
    )


def _resolve_fs_div(corp_code: str, business_year: str, report_code: str) -> Tuple[str, List[str]]:
    """docs/spec.md 15.4: CFS를 먼저 조회하고, 없으면 OFS + CFS_NOT_FOUND 경고."""
    cfs_rows = dart_client.fetch_financials(corp_code, business_year, report_code, "CFS")
    if cfs_rows:
        return "CFS", []
    return "OFS", ["CFS_NOT_FOUND"]


def _load_account_mapping() -> dict:
    with _ACCOUNT_MAPPING_PATH.open(encoding="utf-8") as mapping_file:
        return yaml.safe_load(mapping_file)


def _strip_whitespace(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _account_matches_concept(row: dict, concept_mapping: dict) -> bool:
    account_id = row.get("account_id")
    if account_id and account_id in concept_mapping.get("verified_account_ids", []):
        return True
    account_nm = _strip_whitespace(row.get("account_nm", ""))
    fallback_names = {_strip_whitespace(name) for name in concept_mapping.get("fallback_names", [])}
    return bool(account_nm) and account_nm in fallback_names


def _parse_amount_krw(raw_value) -> Optional[int]:
    """docs/spec.md 15.7: 결측은 None이며 0으로 바꾸지 않는다."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).replace(",", "").strip()
    if cleaned in ("", "-"):
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _find_account_amount(
    rows: List[dict], concept_mapping: dict, statement_type: str, amount_field: str
) -> Optional[int]:
    for row in rows:
        if row.get("sj_div") != statement_type:
            continue
        if _account_matches_concept(row, concept_mapping):
            return _parse_amount_krw(row.get(amount_field))
    return None


def _ocf_field_names(report_code: str) -> Tuple[str, str]:
    """docs/spec.md 15.6 취지(당기 누적 vs 전기 동일기간 누적)를 실제 API 필드명으로 구현한다.

    2026-07-28 실제 응답으로 확인 (이엔플러스 반기·3분기·사업보고서 모두): 당기 누적은
    사업보고서·분기·반기 전부 thstrm_amount를 쓴다("thstrm_add_amount" 필드는 존재하지
    않았다). 전기 비교값 필드명만 다르다 — 사업보고서는 frmtrm_amount("전기"),
    분기·반기는 frmtrm_q_amount("전기 동일 분기/반기"). spec.md 15.6의 thstrm_add_amount/
    frmtrm_add_amount 표기는 실제 응답과 달랐다.
    """
    if report_code == _ANNUAL_REPORT_CODE:
        return "thstrm_amount", "frmtrm_amount"
    return "thstrm_amount", "frmtrm_q_amount"


def build_financial_snapshot(raw_rows: List[dict], candidate: ReportCandidate) -> FinancialSnapshot:
    """전체 재무제표 API 원본 행들을 FinancialSnapshot으로 정규화한다
    (docs/spec.md 15.1, 15.5~15.7, D.4).

    2026-07-28 실제 응답으로 확인: fnlttSinglAcntAll.json의 각 행에는 fs_div 필드가 없다
    (fs_div는 요청 파라미터일 뿐 응답에 echo되지 않는다). 그래서 CFS/OFS 혼합을 행 단위로
    걸러낼 수 없고, docs/spec.md 15.4 "CFS와 OFS를 섞는 비교는 거부한다"는 이 함수 안이
    아니라 호출 규약으로 지킨다: raw_rows는 반드시 fetch_financials(..., candidate.fs_div)
    "한 번"의 결과여야 하고(select_latest_financial_report가 고른 fs_div 그대로), 서로 다른
    fs_div 응답을 섞어 넘기면 안 된다. 당기·전기 비교값도 이 한 번의 호출 결과 안에서만
    꺼내므로(thstrm_amount/frmtrm_amount) 자연히 같은 fs_div끼리만 비교된다.
    """
    mapping = _load_account_mapping()
    warnings = list(candidate.warnings)

    total_assets = _find_account_amount(raw_rows, mapping["assets"], "BS", "thstrm_amount")
    if total_assets is None:
        warnings.append("MISSING_ACCOUNT_assets")

    total_liabilities = _find_account_amount(
        raw_rows, mapping["liabilities"], "BS", "thstrm_amount"
    )
    if total_liabilities is None:
        warnings.append("MISSING_ACCOUNT_liabilities")

    total_equity = _find_account_amount(raw_rows, mapping["equity"], "BS", "thstrm_amount")
    if total_equity is None:
        warnings.append("MISSING_ACCOUNT_equity")
    elif total_equity <= 0:
        # docs/spec.md 24 Task5 완료조건 "자본총계 0 이하 처리": 부채비율이 무의미해지므로
        # 값은 그대로 두되(0으로 바꾸지 않음, 15.7) signal_engine이 판단할 수 있게 경고만 남긴다.
        warnings.append("NON_POSITIVE_EQUITY")

    current_field, prior_field = _ocf_field_names(candidate.report_code)
    ocf_current = _find_account_amount(
        raw_rows, mapping["operating_cash_flow"], "CF", current_field
    )
    ocf_prior = _find_account_amount(
        raw_rows, mapping["operating_cash_flow"], "CF", prior_field
    )
    if ocf_current is None:
        warnings.append("MISSING_ACCOUNT_operating_cash_flow_current")
    if ocf_prior is None:
        warnings.append("MISSING_ACCOUNT_operating_cash_flow_prior")

    return FinancialSnapshot(
        corp_code=candidate.corp_code,
        as_of_filing_date=candidate.as_of_date.strftime("%Y-%m-%d"),
        financial_rcept_no=candidate.financial_rcept_no,
        fs_div=candidate.fs_div,
        total_assets=total_assets,
        total_liabilities=total_liabilities,
        total_equity=total_equity,
        operating_cash_flow_current=ocf_current,
        operating_cash_flow_prior=ocf_prior,
        warnings=warnings,
    )
