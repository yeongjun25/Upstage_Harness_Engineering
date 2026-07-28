"""SignalDART handoff bundle 생성 CLI.

사용 예:
    python scripts/export_handoff_bundle.py --start-date 20200101 --end-date 20260728

날짜는 OpenDART 요청용 YYYYMMDD로 입력한다 (임의 기본값 없음). manifest에는 ISO 형식으로
자동 변환되어 기록된다.
"""

import argparse
import csv
import hashlib
import sys
import zipfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_EXPECTED_ACTIVE_COMPANY_COUNT = 8

sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from signaldart import handoff_exporter  # noqa: E402


def _load_watchlist_companies(watchlist_path: str) -> list[tuple[str, str]]:
    with open(watchlist_path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    companies = [
        (row["corp_code"], row["corp_name"]) for row in rows if row["active"].strip().lower() == "true"
    ]

    if len(companies) != _EXPECTED_ACTIVE_COMPANY_COUNT:
        raise SystemExit(
            f"watchlist 활성 기업 수가 {_EXPECTED_ACTIVE_COMPANY_COUNT}개가 아닙니다 "
            f"(실제 {len(companies)}개, {watchlist_path}). handoff bundle은 관심기업 8개 "
            "범위로만 만든다."
        )
    return companies


def _sha256_of_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _print_integrity_report(result: "handoff_exporter.HandoffBundleResult") -> None:
    zip_path = result.zip_path.resolve()
    zip_sha256 = _sha256_of_file(zip_path)

    files = result.manifest["files"]
    role_counts: dict[str, int] = {}
    corp_counts: dict[str, int] = {}
    for entry in files:
        role_counts[entry["role"]] = role_counts.get(entry["role"], 0) + 1
        corp_code = entry.get("corp_code")
        if corp_code:
            corp_counts[corp_code] = corp_counts.get(corp_code, 0) + 1

    with zipfile.ZipFile(zip_path) as zf:
        manifest_name = next(n for n in zf.namelist() if n.endswith("handoff-manifest.yaml"))

    document_014_count = 0
    missing_cb_row = []
    with result.collection_summary_path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["document_status_014"] == "True":
                document_014_count += 1
            if row["cb_response_row_present"] == "False":
                missing_cb_row.append(row["rcept_no"])

    print("=== handoff bundle 무결성 정보 ===")
    print("bundle_id:", result.bundle_id)
    print("zip 파일명:", zip_path.name)
    print("zip 절대경로:", zip_path)
    print("zip sha256:", zip_sha256)
    print("압축 해제 후 manifest 경로:", manifest_name)
    print("manifest files 항목 수:", len(files))
    print("role별 파일 수:", role_counts)
    print("회사별 파일 수:", corp_counts)
    print("문서 status 014 건수:", document_014_count)
    print(f"cb_response row 없는 제출번호 ({len(missing_cb_row)}건):", missing_cb_row)
    print("collection-summary 경로:", result.collection_summary_path.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(description="SignalDART handoff bundle exporter")
    parser.add_argument("--start-date", required=True, help="YYYYMMDD")
    parser.add_argument("--end-date", required=True, help="YYYYMMDD")
    parser.add_argument("--watchlist", default=str(_PROJECT_ROOT / "config" / "watchlist.csv"))
    parser.add_argument("--output-dir", default=str(_PROJECT_ROOT))
    args = parser.parse_args()

    companies = _load_watchlist_companies(args.watchlist)
    result = handoff_exporter.export_handoff_bundle(
        companies, args.start_date, args.end_date, args.output_dir
    )
    _print_integrity_report(result)


if __name__ == "__main__":
    main()
