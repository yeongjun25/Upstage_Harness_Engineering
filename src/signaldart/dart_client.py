"""
OpenDART API client.

책임 (docs/spec.md 23.2):
- OpenDART HTTP 요청
- 상태 코드 처리
- 페이지네이션
- 재시도
- 원본 저장

계산·판정 로직은 여기 넣지 않는다. 이 파일은 원본 응답을 그대로 돌려주는 역할만 한다.
"""

import json
import os
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests
from dotenv import load_dotenv

load_dotenv()

_BASE_URL = "https://opendart.fss.or.kr/api"
_DISCLOSURE_LIST_URL = f"{_BASE_URL}/list.json"
_CB_ISSUANCE_URL = f"{_BASE_URL}/cvbdIsDecsn.json"
_FINANCIALS_URL = f"{_BASE_URL}/fnlttSinglAcntAll.json"
_DOCUMENT_URL = f"{_BASE_URL}/document.xml"

_RAW_DATA_ROOT = Path("data/raw")

# docs/spec.md 부록C open_dart 기본값
_TIMEOUT_SECONDS = 20
_RETRY_COUNT = 3
_RETRY_BACKOFF_SECONDS = (1, 3)  # 짧은 대기, 더 긴 대기 (docs/spec.md 20.6)

_OK_STATUS_CODE = "000"
_NO_DATA_STATUS_CODE = "013"  # 공시검색 등 목록 조회에서는 정상적인 "결과 없음"
_RETRYABLE_STATUS_CODES = {"020", "800"}
# 2026-07-28 실제 API로 확인: document.xml에서 014는 "파일이 존재하지 않습니다" —
# 013과 같은 성격의 정상적인 "결과 없음"이며 오류로 취급하면 안 된다.
_NO_DOCUMENT_STATUS_CODE = "014"


class DartConfigError(RuntimeError):
    """필수 설정(API 키 등)이 없을 때 발생한다."""


class DartAPIError(RuntimeError):
    """재시도 후에도 회복되지 않는 OpenDART 오류일 때 발생한다."""


def _get_api_key() -> str:
    api_key = os.environ.get("OPENDART_API_KEY")
    if not api_key:
        raise DartConfigError(
            "OPENDART_API_KEY가 설정되어 있지 않습니다. .env 파일에 OPENDART_API_KEY를 추가하세요."
        )
    return api_key


def _save_raw_response(
    category: str, params: dict[str, Any], content: bytes, *, extension: str
) -> Path:
    """요청 조건과 수집시각을 원본 응답 옆 metadata 파일에 저장한다 (docs/spec.md 23.2, 21.3)."""
    directory = _RAW_DATA_ROOT / category
    directory.mkdir(parents=True, exist_ok=True)

    identifier = params.get("corp_code") or params.get("rcept_no") or "unknown"
    timestamp_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "Z"
    unique_suffix = uuid.uuid4().hex[:8]
    base_name = f"{identifier}_{timestamp_tag}_{unique_suffix}"

    raw_path = directory / f"{base_name}.{extension}"
    raw_path.write_bytes(content)

    meta_path = directory / f"{base_name}.meta.json"
    meta_payload = {
        "request_params": {k: v for k, v in params.items() if k != "crtfc_key"},
        "fetched_at": datetime.now(timezone.utc).astimezone().isoformat(),
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return raw_path


def _request_json_with_retry(url: str, params: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """JSON 응답 API를 호출한다. 네트워크 오류와 status 020/800은 재시도하고,
    013(결과 없음)과 000(정상)은 그대로 반환하며, 그 외 status는 즉시 실패로 처리한다.

    원본 bytes와 파싱된 payload를 함께 반환한다 — handoff_exporter.py처럼 원본을 그대로
    보존해야 하는 호출자를 위한 것이다 (2026-07-28 팀 합의: 새 HTTP 클라이언트를 만들지
    않고 이 함수를 재사용). 이 함수는 모듈 내부 전용이며, 기존 공개 함수
    (fetch_disclosures 등)의 반환 타입은 바뀌지 않는다.
    """
    last_error: Optional[Exception] = None

    for attempt in range(1, _RETRY_COUNT + 1):
        try:
            response = requests.get(url, params=params, timeout=_TIMEOUT_SECONDS)
            response.raise_for_status()
            raw_bytes = response.content
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
        else:
            status = payload.get("status")
            if status in (_OK_STATUS_CODE, _NO_DATA_STATUS_CODE):
                return raw_bytes, payload
            if status not in _RETRYABLE_STATUS_CODES:
                raise DartAPIError(
                    f"OpenDART API 오류 (status={status}, message={payload.get('message')})"
                )
            last_error = DartAPIError(
                f"OpenDART 일시 오류 (status={status}, message={payload.get('message')})"
            )

        if attempt < _RETRY_COUNT:
            time.sleep(_RETRY_BACKOFF_SECONDS[attempt - 1])

    raise DartAPIError(
        f"OpenDART 요청이 {_RETRY_COUNT}회 재시도 후에도 실패했습니다: {last_error}"
    ) from last_error


def fetch_disclosures(corp_code: str, start_date: str, end_date: str) -> list[dict]:
    """공시검색 API로 corp_code 하나의 공시 목록을 조회한다 (docs/spec.md 9.1, 13.1).

    last_reprt_at="N"으로 정정보고서를 포함한 제출 전체를 가져온 뒤 rcept_no로 중복을 제거하고,
    페이지네이션을 끝까지 따라간다.
    """
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bgn_de": start_date,
        "end_de": end_date,
        "last_reprt_at": "N",
        "page_no": 1,
        "page_count": 100,
    }

    seen_rcept_no: set[str] = set()
    disclosures: list[dict] = []
    page_no = 1

    while True:
        params["page_no"] = page_no
        _raw_bytes, payload = _request_json_with_retry(_DISCLOSURE_LIST_URL, params)
        _save_raw_response(
            "disclosures",
            params,
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
            extension="json",
        )

        for item in payload.get("list") or []:
            rcept_no = item.get("rcept_no")
            if rcept_no in seen_rcept_no:
                continue
            seen_rcept_no.add(rcept_no)
            disclosures.append(item)

        total_page = payload.get("total_page", 0)
        if page_no >= total_page:
            break
        page_no += 1

    return disclosures


def fetch_cb_records(
    corp_code: str, first_receipt_start: str, first_receipt_end: str
) -> list[dict]:
    """전환사채권 발행결정 주요정보 API를 조회한다 (docs/spec.md 9.2).

    bgn_de/end_de는 최초접수일 기준이므로, 신규 정정공시 탐지는 이 함수가 아니라
    fetch_disclosures에서 시작해야 한다.
    """
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bgn_de": first_receipt_start,
        "end_de": first_receipt_end,
    }

    _raw_bytes, payload = _request_json_with_retry(_CB_ISSUANCE_URL, params)
    _save_raw_response(
        "cb_records",
        params,
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        extension="json",
    )

    return payload.get("list") or []


def fetch_financials(
    corp_code: str, business_year: str, report_code: str, fs_div: str
) -> list[dict]:
    """단일회사 전체 재무제표 API를 조회한다 (docs/spec.md 9.4)."""
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bsns_year": business_year,
        "reprt_code": report_code,
        "fs_div": fs_div,
    }

    _raw_bytes, payload = _request_json_with_retry(_FINANCIALS_URL, params)
    _save_raw_response(
        "financials",
        params,
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        extension="json",
    )

    return payload.get("list") or []


# --- 원본 bytes 그대로가 필요한 호출자를 위한 함수 (handoff_exporter.py 전용) ---
# 2026-07-28 팀 합의: 별도 HTTP 클라이언트를 새로 만들지 않고 이 파일의 재시도·페이지네이션·
# CFS/OFS 순서·API 키 비노출 로직을 그대로 재사용한다. 위 fetch_* 함수들은 정규화 파이프라인이
# 쓰는 파싱된 dict를 반환하고, 아래 함수들은 handoff bundle이 요구하는 원본 bytes를 그대로
# 반환한다. 계산·정규화는 절대 하지 않는다.


def fetch_disclosure_pages_raw(corp_code: str, start_date: str, end_date: str) -> list[bytes]:
    """fetch_disclosures와 동일한 요청·재시도·페이지네이션이지만, 페이지를 병합·중복제거하지
    않고 원본 응답 bytes를 페이지 순서대로 그대로 반환한다."""
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bgn_de": start_date,
        "end_de": end_date,
        "last_reprt_at": "N",
        "page_no": 1,
        "page_count": 100,
    }

    raw_pages: list[bytes] = []
    page_no = 1

    while True:
        params["page_no"] = page_no
        raw_bytes, payload = _request_json_with_retry(_DISCLOSURE_LIST_URL, params)
        raw_pages.append(raw_bytes)

        total_page = payload.get("total_page", 0)
        if page_no >= total_page:
            break
        page_no += 1

    return raw_pages


def fetch_cb_records_raw(corp_code: str, first_receipt_start: str, first_receipt_end: str) -> bytes:
    """fetch_cb_records와 동일한 요청이지만, 파싱하지 않은 원본 응답 bytes를 반환한다."""
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bgn_de": first_receipt_start,
        "end_de": first_receipt_end,
    }
    raw_bytes, _payload = _request_json_with_retry(_CB_ISSUANCE_URL, params)
    return raw_bytes


def fetch_financials_raw(
    corp_code: str, business_year: str, report_code: str, fs_div: str
) -> bytes:
    """fetch_financials와 동일한 요청이지만, 파싱하지 않은 원본 응답 bytes를 반환한다."""
    params: dict[str, Any] = {
        "crtfc_key": _get_api_key(),
        "corp_code": corp_code,
        "bsns_year": business_year,
        "reprt_code": report_code,
        "fs_div": fs_div,
    }
    raw_bytes, _payload = _request_json_with_retry(_FINANCIALS_URL, params)
    return raw_bytes


def _read_xml_error_status(content: bytes) -> Optional[str]:
    """content가 OpenDART 오류 XML이면 status를 반환하고, 정상 바이너리(zip)면 None을 반환한다."""
    if not content.lstrip()[:1] == b"<":
        return None
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    return root.findtext("status")


def download_document(rcept_no: str, destination: str) -> Optional[str]:
    """공시서류 원본파일 API로 특정 rcept_no의 zip 파일을 destination 디렉터리에 저장한다
    (docs/spec.md 9.3). 저장된 파일의 경로를 반환한다.

    해당 rcept_no에 원본파일이 없으면(status 014) None을 반환한다 — 오류가 아니라
    013과 같은 성격의 정상적인 "결과 없음"이다 (2026-07-28 실제 API로 확인).
    """
    params: dict[str, Any] = {"crtfc_key": _get_api_key(), "rcept_no": rcept_no}

    last_error: Optional[Exception] = None
    content: Optional[bytes] = None

    for attempt in range(1, _RETRY_COUNT + 1):
        try:
            response = requests.get(_DOCUMENT_URL, params=params, timeout=_TIMEOUT_SECONDS)
            response.raise_for_status()
            candidate = response.content
        except requests.RequestException as exc:
            last_error = exc
        else:
            error_status = _read_xml_error_status(candidate)
            if error_status is None:
                content = candidate
                break
            if error_status == _NO_DOCUMENT_STATUS_CODE:
                return None
            if error_status not in _RETRYABLE_STATUS_CODES:
                raise DartAPIError(f"공시서류 원본파일 다운로드 실패 (status={error_status})")
            last_error = DartAPIError(f"공시서류 원본파일 일시 오류 (status={error_status})")

        if attempt < _RETRY_COUNT:
            time.sleep(_RETRY_BACKOFF_SECONDS[attempt - 1])

    if content is None:
        raise DartAPIError(
            f"공시서류 원본파일 요청이 {_RETRY_COUNT}회 재시도 후에도 실패했습니다: {last_error}"
        ) from last_error

    _save_raw_response("documents", params, content, extension="zip")

    destination_dir = Path(destination)
    destination_dir.mkdir(parents=True, exist_ok=True)
    saved_path = destination_dir / f"{rcept_no}.zip"
    saved_path.write_bytes(content)
    return str(saved_path)
