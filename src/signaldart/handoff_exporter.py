"""
Handoff bundle exporter.

책임: 분석 트랙(팀원2)의 Handoff Import Adapter에 전달할 원본 OpenDART 응답과
provenance manifest를 만든다.

2026-07-28 팀 합의 (docs/questions-for-team2-2026-07-28.md 답변):
- 독립 검증은 두 번째 HTTP 클라이언트를 만드는 게 아니라, 수집 트랙이 원본+SHA-256+manifest를
  만들고 분석 트랙이 체크섬을 재계산·검증하는 방식으로 확보한다.
- dart_client.py의 재시도·페이지네이션·CFS/OFS 순서·API 키 비노출 로직을 그대로 재사용한다.
- 이 파일은 정규화(DisclosureSummary, CBSubmissionSnapshot, CBEvent, FinancialSnapshot,
  F1~F5)를 만들지 않는다. 원본 bytes를 그대로 보존하고 provenance만 기록한다.
- CB 여부 판별(disclosure_pipeline.is_cb_disclosure)은 "무엇을 추가로 수집할지" 결정하는
  용도로만 쓴다 — handoff의 authoritative output은 항상 원본 페이지 그 자체다.

2026-07-28 팀원2 2차 피드백 반영:
- manifest의 query 날짜는 ISO(YYYY-MM-DD)로 기록한다 (CLI 입력은 OpenDART용 YYYYMMDD 유지).
- collection-summary(csv)는 ZIP 밖에 별도로 전달한다 — event_id/D3/F1~F5는 만들지 않고,
  "무엇을 실제로 확보했는지"만 사실대로 기록한다.
"""

import csv
import json
import hashlib
import uuid
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from signaldart import dart_client, disclosure_pipeline as dp, financial_pipeline as fp

_SCHEMA_VERSION = "1.0"
_SOURCE = "OpenDART"
_TIMEZONE = "Asia/Seoul"

_DISCLOSURE_LIST_ENDPOINT = "https://opendart.fss.or.kr/api/list.json"
_CB_ISSUANCE_ENDPOINT = "https://opendart.fss.or.kr/api/cvbdIsDecsn.json"
_FINANCIALS_ENDPOINT = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
_DOCUMENT_ENDPOINT = "https://opendart.fss.or.kr/api/document.xml"

_COLLECTION_SUMMARY_FIELDNAMES = [
    "corp_code",
    "corp_name",
    "rcept_no",
    "rcept_dt",
    "report_nm",
    "is_correction",
    "cb_response_row_present",
    "document_zip_present",
    "document_status_014",
    "financial_cfs_present",
    "financial_cfs_status",
    "financial_ofs_present",
    "financial_ofs_status",
    "warnings",
]


class HandoffExportError(RuntimeError):
    """번들 생성 중 회복 불가능한 문제(예: API 키 유출 감지, 잘못된 날짜 범위)가 있을 때 발생한다."""


@dataclass
class HandoffBundleResult:
    """export_handoff_bundle의 결과. 팀원2에게 전달할 무결성 정보를 조립하는 데 쓴다."""

    bundle_id: str
    zip_path: Path
    manifest: Dict[str, Any]
    collection_summary_path: Path


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _collected_at() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _receipt_date_from_rcept_no(rcept_no: str) -> str:
    """rcept_no 앞 8자리(YYYYMMDD)를 접수일로 해석한다 (OpenDART rcept_no 관례).

    financial_pipeline.py의 ReportCandidate를 바꾸지 않고 manifest의 receipt_date 필드를
    채우기 위한 것이다.
    """
    date_part = rcept_no[:8]
    return f"{date_part[0:4]}-{date_part[4:6]}-{date_part[6:8]}"


def _validate_date_range(start_date: str, end_date: str) -> Tuple[str, str]:
    """YYYYMMDD 문자열을 검증하고 ISO(YYYY-MM-DD) 형식으로 변환한다.

    네트워크 호출 전에 다음을 거부한다: 존재하지 않는 날짜, 공백/길이가 잘못된 값,
    start_date가 end_date보다 뒤인 경우.
    """
    for label, value in (("start_date", start_date), ("end_date", end_date)):
        if not value or len(value) != 8 or not value.isdigit():
            raise HandoffExportError(
                f"{label}는 YYYYMMDD(8자리 숫자)여야 합니다: {value!r}"
            )

    try:
        start = datetime.strptime(start_date, "%Y%m%d").date()
        end = datetime.strptime(end_date, "%Y%m%d").date()
    except ValueError as exc:
        raise HandoffExportError(
            f"존재하지 않는 날짜입니다: start_date={start_date!r}, end_date={end_date!r}"
        ) from exc

    if start > end:
        raise HandoffExportError(
            f"start_date({start_date})가 end_date({end_date})보다 뒤입니다."
        )

    return start.isoformat(), end.isoformat()


def export_disclosure_pages(
    corp_code: str, start_date: str, end_date: str, bundle_root: Path
) -> Tuple[List[Dict[str, Any]], List[bytes]]:
    """공시목록 원본 페이지를 그대로 저장한다. CB 필터링·병합은 하지 않는다 (분석 트랙 몫).

    반환값의 두 번째 항목(raw_pages)은 이후 CB 후보를 뽑아내는 용도로만 재사용하고,
    다시 API를 호출하지 않기 위한 것이다.
    """
    raw_pages = dart_client.fetch_disclosure_pages_raw(corp_code, start_date, end_date)
    entries: List[Dict[str, Any]] = []

    for index, raw_page in enumerate(raw_pages, start=1):
        relative_path = f"disclosures/{corp_code}-page-{index:03d}.json"
        _write_bytes(bundle_root / relative_path, raw_page)

        payload = json.loads(raw_page)
        submission_ids = [
            item.get("rcept_no") for item in payload.get("list") or [] if item.get("rcept_no")
        ]

        entries.append(
            {
                "path": relative_path,
                "role": "disclosure_page",
                "corp_code": corp_code,
                "sha256": _sha256_hex(raw_page),
                "endpoint": _DISCLOSURE_LIST_ENDPOINT,
                "collected_at": _collected_at(),
                "submission_ids": submission_ids,
            }
        )

    return entries, raw_pages


def _extract_cb_items_from_raw_pages(raw_pages: List[bytes]) -> List[dict]:
    """이미 받은 원본 페이지에서 CB 관련 항목만 중복 없이 골라낸다.

    disclosure_pipeline.is_cb_disclosure를 재사용하되, 여기서 나온 목록은 "이후 무엇을
    추가로 수집할지" 결정하는 내부용일 뿐, handoff bundle에 정규화된 형태로 담기지 않는다.
    """
    seen_rcept_no: set[str] = set()
    cb_items: List[dict] = []
    for raw_page in raw_pages:
        payload = json.loads(raw_page)
        for item in payload.get("list") or []:
            rcept_no = item.get("rcept_no")
            if not rcept_no or rcept_no in seen_rcept_no:
                continue
            if not dp.is_cb_disclosure(item.get("report_nm", "")):
                continue
            seen_rcept_no.add(rcept_no)
            cb_items.append(item)
    return cb_items


def export_cb_records(corp_code: str, start_date: str, end_date: str, bundle_root: Path) -> Dict[str, Any]:
    """회사별 cvbdIsDecsn.json 원본 응답을 저장한다 (docs/spec.md 9.2).

    이 API는 정정이 여러 번 있으면 최신 상태만 돌려준다 — 과거 버전을 복제·추정하지 않는다
    (2026-07-28 실 데이터로 확인, docs/progress-2026-07-28.md 참고).
    """
    raw_bytes = dart_client.fetch_cb_records_raw(corp_code, start_date, end_date)
    relative_path = f"cb/{corp_code}-cvbdIsDecsn.json"
    _write_bytes(bundle_root / relative_path, raw_bytes)

    payload = json.loads(raw_bytes)
    submission_ids = [item.get("rcept_no") for item in payload.get("list") or [] if item.get("rcept_no")]

    return {
        "path": relative_path,
        "role": "cb_response",
        "corp_code": corp_code,
        "sha256": _sha256_hex(raw_bytes),
        "endpoint": _CB_ISSUANCE_ENDPOINT,
        "collected_at": _collected_at(),
        "submission_ids": submission_ids,
    }


def _build_financial_entry(
    corp_code: str, candidate: "fp.ReportCandidate", fs_div: str, raw_bytes: bytes, bundle_root: Path
) -> Dict[str, Any]:
    relative_path = f"financials/{candidate.financial_rcept_no}-{fs_div}.json"
    _write_bytes(bundle_root / relative_path, raw_bytes)

    return {
        "path": relative_path,
        "role": "financial_rows",
        "corp_code": corp_code,
        "sha256": _sha256_hex(raw_bytes),
        "endpoint": _FINANCIALS_ENDPOINT,
        "collected_at": _collected_at(),
        "submission_ids": [candidate.financial_rcept_no],
        "financial_submission_id": candidate.financial_rcept_no,
        "receipt_date": _receipt_date_from_rcept_no(candidate.financial_rcept_no),
        "business_year": int(candidate.business_year),
        "report_code": candidate.report_code,
        "fs_div": fs_div,
    }


def export_financials_for_disclosure(
    corp_code: str, as_of_date: date, bundle_root: Path
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """docs/spec.md 15.3 선택 로직(공시일 이전 정기보고서, CFS 우선/OFS 폴백)을 재사용해
    후보를 정하고, 실제 요청에 쓴 응답을 원본 그대로 저장한다.

    CFS가 비어 OFS로 폴백한 경우, "CFS가 비어 있었다"는 사실도 provenance이므로 두 응답을
    모두 저장한다 (financial_pipeline.py의 canonical 모델은 바꾸지 않음).

    반환값의 두 번째 항목은 {"CFS": status, "OFS": status} 형태로, collection-summary가
    각 fs_div의 실제 응답 status를 기록할 수 있게 한다.
    """
    candidate = fp.select_latest_financial_report(corp_code, as_of_date)
    entries = []
    statuses: Dict[str, str] = {}

    cfs_raw = dart_client.fetch_financials_raw(
        corp_code, candidate.business_year, candidate.report_code, "CFS"
    )
    statuses["CFS"] = json.loads(cfs_raw).get("status")
    entries.append(_build_financial_entry(corp_code, candidate, "CFS", cfs_raw, bundle_root))

    if candidate.fs_div == "OFS":
        ofs_raw = dart_client.fetch_financials_raw(
            corp_code, candidate.business_year, candidate.report_code, "OFS"
        )
        statuses["OFS"] = json.loads(ofs_raw).get("status")
        entries.append(_build_financial_entry(corp_code, candidate, "OFS", ofs_raw, bundle_root))

    return entries, statuses


def export_document(rcept_no: str, corp_code: str, bundle_root: Path) -> Optional[Dict[str, Any]]:
    """공시서류 원본파일 zip을 저장한다. dart_client.download_document를 그대로 재사용한다
    (이미 response.content를 그대로 저장하므로 추가 수정이 필요 없다).

    해당 rcept_no에 원본파일이 없으면(download_document가 None을 반환) None을 반환한다 —
    manifest에 그 항목을 아예 만들지 않는다."""
    documents_dir = bundle_root / "documents"
    saved_path_str = dart_client.download_document(rcept_no, str(documents_dir))
    if saved_path_str is None:
        return None

    raw_bytes = Path(saved_path_str).read_bytes()

    return {
        "path": f"documents/{rcept_no}.zip",
        "role": "document",
        "corp_code": corp_code,
        "sha256": _sha256_hex(raw_bytes),
        "endpoint": _DOCUMENT_ENDPOINT,
        "collected_at": _collected_at(),
        "submission_ids": [rcept_no],
    }


def export_company_bundle(
    corp_code: str, corp_name: str, start_date: str, end_date: str, bundle_root: Path
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """기업 하나에 대한 handoff 파일 전체(공시 원본 페이지, CB 원본, 재무 원본, 문서 zip)를
    만들고 (manifest 항목 리스트, collection-summary 행 리스트)를 반환한다.

    event_id나 최초·정정 사건 연결은 만들지 않는다 — 각 CB 관련 제출번호에 대해 "무엇을
    실제로 확보했는지"만 사실대로 기록한다.
    """
    entries: List[Dict[str, Any]] = []
    summary_rows: List[Dict[str, Any]] = []

    disclosure_entries, raw_pages = export_disclosure_pages(corp_code, start_date, end_date, bundle_root)
    entries.extend(disclosure_entries)

    cb_entry = export_cb_records(corp_code, start_date, end_date, bundle_root)
    entries.append(cb_entry)
    cb_response_rcept_nos = set(cb_entry["submission_ids"])

    cb_items = _extract_cb_items_from_raw_pages(raw_pages)

    seen_financial_keys: set[tuple[str, str]] = set()
    for raw_item in cb_items:
        rcept_dt = raw_item.get("rcept_dt", "")
        rcept_no = raw_item.get("rcept_no")
        report_nm = raw_item.get("report_nm", "")
        if not rcept_dt or not rcept_no:
            continue

        summary_row: Dict[str, Any] = {
            "corp_code": corp_code,
            "corp_name": corp_name,
            "rcept_no": rcept_no,
            "rcept_dt": rcept_dt,
            "report_nm": report_nm,
            "is_correction": dp.is_correction_report(report_nm),
            "cb_response_row_present": rcept_no in cb_response_rcept_nos,
            "document_zip_present": False,
            "document_status_014": False,
            "financial_cfs_present": False,
            "financial_cfs_status": None,
            "financial_ofs_present": False,
            "financial_ofs_status": None,
            "warnings": [],
        }

        as_of_date = datetime.strptime(rcept_dt, "%Y%m%d").date()
        try:
            financial_entries, statuses = export_financials_for_disclosure(
                corp_code, as_of_date, bundle_root
            )
        except fp.FinancialDataUnavailableError:
            financial_entries, statuses = [], {}
            summary_row["warnings"].append("NO_FINANCIAL_CANDIDATE")

        if "CFS" in statuses:
            summary_row["financial_cfs_status"] = statuses["CFS"]
            summary_row["financial_cfs_present"] = statuses["CFS"] == "000"
        if "OFS" in statuses:
            summary_row["financial_ofs_status"] = statuses["OFS"]
            summary_row["financial_ofs_present"] = statuses["OFS"] == "000"

        for entry in financial_entries:
            key = (entry["financial_submission_id"], entry["fs_div"])
            if key in seen_financial_keys:
                continue
            seen_financial_keys.add(key)
            entries.append(entry)

        document_entry = export_document(rcept_no, corp_code, bundle_root)
        if document_entry is not None:
            entries.append(document_entry)
            summary_row["document_zip_present"] = True
        else:
            summary_row["document_status_014"] = True

        summary_row["warnings"] = ";".join(summary_row["warnings"])
        summary_rows.append(summary_row)

    return entries, summary_rows


def write_collection_summary_csv(rows: List[Dict[str, Any]], path: Path) -> None:
    """CB 관련 제출번호별 수집 가용성 요약을 CSV로 저장한다. ZIP 안에는 넣지 않는다 —
    현재 수신 Adapter가 manifest에 없는 추가 파일을 거부하기 때문이다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_COLLECTION_SUMMARY_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _verify_no_api_key_leak(bundle_root: Path, api_key: str) -> None:
    """번들 안 어떤 파일에도 API 키 문자열이 없는지 확인한다."""
    key_bytes = api_key.encode("utf-8")
    for path in bundle_root.rglob("*"):
        if path.is_file() and key_bytes in path.read_bytes():
            raise HandoffExportError(f"API 키가 파일에 남아있습니다: {path}")


def build_manifest(
    bundle_id: str, start_date_iso: str, end_date_iso: str, files: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """start_date_iso/end_date_iso는 반드시 YYYY-MM-DD 형식이어야 한다 (_validate_date_range 참고)."""
    return {
        "schema_version": _SCHEMA_VERSION,
        "bundle_id": bundle_id,
        "source": _SOURCE,
        "timezone": _TIMEZONE,
        "query": {"start_date": start_date_iso, "end_date": end_date_iso},
        "files": files,
    }


def _zip_bundle(bundle_root: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(bundle_root.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, file_path.relative_to(bundle_root.parent))


def export_handoff_bundle(
    companies: List[Tuple[str, str]], start_date: str, end_date: str, output_dir: str
) -> HandoffBundleResult:
    """companies(각 항목은 (corp_code, corp_name)) 각각의 handoff 파일을 만들고
    signaldart-handoff-<bundle_id>.zip으로 압축한다.

    CLI 입력 날짜는 OpenDART 요청용 YYYYMMDD를 그대로 받되, manifest에는 ISO(YYYY-MM-DD)로
    기록한다. 날짜는 반드시 호출자가 지정해야 한다 (임의 기본값 없음, 2026-07-28 팀 합의).

    collection-summary.csv는 ZIP 밖에 별도 파일로 만든다 (2026-07-28 팀원2 요청).
    """
    start_date_iso, end_date_iso = _validate_date_range(start_date, end_date)

    bundle_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    output_root = Path(output_dir)
    bundle_root = output_root / "handoff" / bundle_id
    bundle_root.mkdir(parents=True, exist_ok=True)

    all_files: List[Dict[str, Any]] = []
    all_summary_rows: List[Dict[str, Any]] = []
    for corp_code, corp_name in companies:
        entries, summary_rows = export_company_bundle(
            corp_code, corp_name, start_date, end_date, bundle_root
        )
        all_files.extend(entries)
        all_summary_rows.extend(summary_rows)

    manifest = build_manifest(bundle_id, start_date_iso, end_date_iso, all_files)
    manifest_path = bundle_root / "handoff-manifest.yaml"
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    api_key = dart_client._get_api_key()
    _verify_no_api_key_leak(bundle_root, api_key)

    zip_path = output_root / f"signaldart-handoff-{bundle_id}.zip"
    _zip_bundle(bundle_root, zip_path)

    collection_summary_path = output_root / f"collection-summary-{bundle_id}.csv"
    write_collection_summary_csv(all_summary_rows, collection_summary_path)

    return HandoffBundleResult(
        bundle_id=bundle_id,
        zip_path=zip_path,
        manifest=manifest,
        collection_summary_path=collection_summary_path,
    )
