"""SignalDART handoff bundle 생성 CLI.

사용 예:
    python scripts/export_handoff_bundle.py --start-date 20200101 --end-date 20260728

날짜는 명시적으로 지정해야 한다 (임의 기본값 없음, 2026-07-28 팀 합의).
"""

import argparse
import csv
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_EXPECTED_ACTIVE_COMPANY_COUNT = 8

sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from signaldart import handoff_exporter  # noqa: E402


def _load_watchlist_corp_codes(watchlist_path: str) -> list[str]:
    with open(watchlist_path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    corp_codes = [row["corp_code"] for row in rows if row["active"].strip().lower() == "true"]

    if len(corp_codes) != _EXPECTED_ACTIVE_COMPANY_COUNT:
        raise SystemExit(
            f"watchlist 활성 기업 수가 {_EXPECTED_ACTIVE_COMPANY_COUNT}개가 아닙니다 "
            f"(실제 {len(corp_codes)}개, {watchlist_path}). handoff bundle은 관심기업 8개 "
            "범위로만 만든다."
        )
    return corp_codes


def main() -> None:
    parser = argparse.ArgumentParser(description="SignalDART handoff bundle exporter")
    parser.add_argument("--start-date", required=True, help="YYYYMMDD")
    parser.add_argument("--end-date", required=True, help="YYYYMMDD")
    parser.add_argument("--watchlist", default=str(_PROJECT_ROOT / "config" / "watchlist.csv"))
    parser.add_argument("--output-dir", default=str(_PROJECT_ROOT))
    args = parser.parse_args()

    corp_codes = _load_watchlist_corp_codes(args.watchlist)
    zip_path = handoff_exporter.export_handoff_bundle(
        corp_codes, args.start_date, args.end_date, args.output_dir
    )
    print(f"bundle created: {zip_path}")


if __name__ == "__main__":
    main()
