"""Collect exact historical OpenDART receipts for one pilot correction pair."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

import requests
import yaml


if __package__ in {None, ""}:
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root / "src"))

from signaldart.dart_client import DartClient, target_submission_ids  # noqa: E402
from signaldart.handoff_adapter import load_handoff_bundle  # noqa: E402


_BUNDLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CORP_CODE = re.compile(r"^\d{8}$")
_SUBMISSION_ID = re.compile(r"^\d{14}$")
_LIST_ENDPOINT = "https://opendart.fss.or.kr/api/list.json"
_DOCUMENT_ENDPOINT = "https://opendart.fss.or.kr/api/document.xml"
_FINANCIAL_ENDPOINT = (
    "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
)
_REPORT_CODES = frozenset({"11011", "11012", "11013", "11014"})
_FINANCIAL_DIVISIONS = frozenset({"CFS", "OFS"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect one exact OpenDART pilot correction handoff"
    )
    parser.add_argument("--bundle-id", required=True)
    parser.add_argument("--corp-code", required=True)
    parser.add_argument(
        "--submission-id",
        required=True,
        action="append",
        dest="submission_ids",
    )
    parser.add_argument(
        "--receipt-date",
        action="append",
        default=[],
        dest="receipt_dates",
        metavar="SUBMISSION_ID=YYYY-MM-DD",
    )
    parser.add_argument(
        "--financial-query",
        action="append",
        default=[],
        dest="financial_queries",
        metavar="BUSINESS_YEAR:REPORT_CODE:FS_DIV",
    )
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--api-key-env", default="OPENDART_API_KEY")
    return parser


def build_live_client(api_key: str) -> DartClient:
    return DartClient(api_key, session=requests.Session())


def main(
    args: argparse.Namespace,
    *,
    client_factory: Callable[[str], DartClient | None] | None = None,
) -> int:
    _validate_args(args)
    receipt_date_overrides = _receipt_date_overrides(args)
    financial_queries = _financial_queries(args)
    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        return 2
    client = (client_factory or build_live_client)(api_key)
    if client is None:
        return 2

    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    final_bundle = output_root / args.bundle_id
    if final_bundle.exists():
        raise FileExistsError(f"pilot handoff already exists: {args.bundle_id}")

    staging_parent = Path(
        tempfile.mkdtemp(prefix=".s-", dir=output_root)
    )
    staging_bundle = staging_parent / args.bundle_id
    staging_bundle.mkdir()
    try:
        collected_at = datetime.now(timezone.utc).isoformat()
        files: list[dict[str, object]] = []
        receipt_dates: list[date] = []
        for submission_id in args.submission_ids:
            receipt_date = receipt_date_overrides.get(
                submission_id,
                _receipt_date(submission_id),
            )
            receipt_dates.append(receipt_date)
            pages = client.fetch_disclosure_pages(
                args.corp_code,
                receipt_date,
                receipt_date,
            )
            page = next(
                (
                    candidate
                    for candidate in pages
                    if submission_id in target_submission_ids((candidate,))
                ),
                None,
            )
            if page is None:
                raise ValueError(
                    f"declared CB submission is absent from its receipt day: "
                    f"{submission_id}"
                )
            disclosure_path = f"disclosures/{submission_id}.json"
            _write_exact(
                staging_bundle / disclosure_path,
                page.content,
                forbidden_value=api_key,
            )
            files.append(
                _manifest_file(
                    disclosure_path,
                    "disclosure_page",
                    args.corp_code,
                    page.content,
                    _LIST_ENDPOINT,
                    collected_at,
                    page.submission_ids,
                )
            )

            document = client.fetch_document(submission_id)
            if document is None:
                raise ValueError(
                    f"OpenDART document is unavailable: {submission_id}"
                )
            document_path = f"documents/{submission_id}.zip"
            _write_exact(
                staging_bundle / document_path,
                document.content,
                forbidden_value=api_key,
            )
            files.append(
                _manifest_file(
                    document_path,
                    "document",
                    args.corp_code,
                    document.content,
                    _DOCUMENT_ENDPOINT,
                    collected_at,
                    document.submission_ids,
                )
            )

        for business_year, report_code, fs_div in financial_queries:
            response = client.fetch_financial_response(
                args.corp_code,
                business_year,
                report_code,
                fs_div,
            )
            financial_submission_id = _financial_submission_id(
                response.payload,
                corp_code=args.corp_code,
                business_year=business_year,
                report_code=report_code,
            )
            financial_path = (
                f"financials/{financial_submission_id}-{fs_div}.json"
            )
            _write_exact(
                staging_bundle / financial_path,
                response.content,
                forbidden_value=api_key,
            )
            files.append(
                _financial_manifest_file(
                    financial_path,
                    args.corp_code,
                    response.content,
                    collected_at,
                    financial_submission_id=financial_submission_id,
                    business_year=business_year,
                    report_code=report_code,
                    fs_div=fs_div,
                )
            )

        manifest = {
            "bundle_id": args.bundle_id,
            "source": "OpenDART",
            "timezone": "Asia/Seoul",
            "query": {
                "start_date": min(receipt_dates).isoformat(),
                "end_date": max(receipt_dates).isoformat(),
            },
            "files": sorted(files, key=lambda item: str(item["path"])),
        }
        manifest_bytes = yaml.safe_dump(
            manifest,
            allow_unicode=True,
            sort_keys=False,
        ).encode("utf-8")
        _write_exact(
            staging_bundle / "handoff-manifest.yaml",
            manifest_bytes,
            forbidden_value=api_key,
        )
        load_handoff_bundle(staging_bundle)
        staging_bundle.replace(final_bundle)
    except Exception:
        if staging_parent.exists():
            shutil.rmtree(staging_parent)
        raise
    if staging_parent.exists():
        staging_parent.rmdir()
    return 0


def _validate_args(args: argparse.Namespace) -> None:
    if not _BUNDLE_ID.fullmatch(args.bundle_id):
        raise ValueError("bundle-id must be a path-safe ASCII identifier")
    if not _CORP_CODE.fullmatch(args.corp_code):
        raise ValueError("corp-code must be exactly eight digits")
    submission_ids = tuple(args.submission_ids)
    if (
        len(submission_ids) < 2
        or len(set(submission_ids)) != len(submission_ids)
        or any(not _SUBMISSION_ID.fullmatch(value) for value in submission_ids)
    ):
        raise ValueError(
            "at least two unique fourteen-digit submission IDs are required"
        )
    chronological = tuple(
        (_receipt_date(submission_id), submission_id)
        for submission_id in submission_ids
    )
    if any(current <= previous for previous, current in zip(
        chronological,
        chronological[1:],
    )):
        raise ValueError(
            "submission IDs must be ordered original, previous, then correction"
        )
    _receipt_date_overrides(args)


def _receipt_date(submission_id: str) -> date:
    return date.fromisoformat(
        f"{submission_id[:4]}-{submission_id[4:6]}-{submission_id[6:8]}"
    )


def _receipt_date_overrides(args: argparse.Namespace) -> dict[str, date]:
    declared = set(args.submission_ids)
    overrides: dict[str, date] = {}
    for raw in args.receipt_dates:
        submission_id, separator, raw_date = raw.partition("=")
        if (
            separator != "="
            or submission_id not in declared
            or submission_id in overrides
        ):
            raise ValueError(
                "receipt-date must uniquely name a declared submission ID"
            )
        try:
            overrides[submission_id] = date.fromisoformat(raw_date)
        except ValueError as error:
            raise ValueError(
                "receipt-date must use SUBMISSION_ID=YYYY-MM-DD"
            ) from error
    return overrides


def _financial_queries(
    args: argparse.Namespace,
) -> tuple[tuple[int, str, str], ...]:
    parsed: list[tuple[int, str, str]] = []
    for raw in args.financial_queries:
        parts = raw.split(":")
        try:
            business_year = int(parts[0])
        except (IndexError, ValueError):
            business_year = 0
        report_code = parts[1] if len(parts) > 1 else ""
        fs_div = parts[2] if len(parts) > 2 else ""
        query = (business_year, report_code, fs_div)
        if (
            len(parts) != 3
            or business_year < 1900
            or report_code not in _REPORT_CODES
            or fs_div not in _FINANCIAL_DIVISIONS
            or query in parsed
        ):
            raise ValueError(
                "financial-query must be a unique "
                "BUSINESS_YEAR:REPORT_CODE:CFS|OFS value"
            )
        parsed.append(query)
    return tuple(parsed)


def _financial_submission_id(
    payload: object,
    *,
    corp_code: str,
    business_year: int,
    report_code: str,
) -> str:
    if not isinstance(payload, dict) or payload.get("status") != "000":
        raise ValueError("financial query returned no usable rows")
    rows = payload.get("list")
    if not isinstance(rows, list) or not rows:
        raise ValueError("financial query returned no usable rows")
    submission_ids: set[str] = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("corp_code") != corp_code
            or str(row.get("bsns_year")) != str(business_year)
            or row.get("reprt_code") != report_code
        ):
            raise ValueError("financial query response context does not match")
        submission_id = row.get("rcept_no")
        if (
            not isinstance(submission_id, str)
            or not _SUBMISSION_ID.fullmatch(submission_id)
        ):
            raise ValueError("financial query has an invalid submission ID")
        submission_ids.add(submission_id)
    if len(submission_ids) != 1:
        raise ValueError("financial query spans multiple submission IDs")
    return submission_ids.pop()


def _write_exact(path: Path, data: bytes, *, forbidden_value: str) -> None:
    if forbidden_value.encode("utf-8") in data:
        raise ValueError("secret found in collected pilot artifact")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _manifest_file(
    path: str,
    role: str,
    corp_code: str,
    data: bytes,
    endpoint: str,
    collected_at: str,
    submission_ids: Sequence[str],
) -> dict[str, object]:
    return {
        "path": path,
        "role": role,
        "corp_code": corp_code,
        "sha256": hashlib.sha256(data).hexdigest(),
        "endpoint": endpoint,
        "collected_at": collected_at,
        "submission_ids": list(submission_ids),
    }


def _financial_manifest_file(
    path: str,
    corp_code: str,
    data: bytes,
    collected_at: str,
    *,
    financial_submission_id: str,
    business_year: int,
    report_code: str,
    fs_div: str,
) -> dict[str, object]:
    receipt_date = _receipt_date(financial_submission_id)
    return {
        "path": path,
        "role": "financial_rows",
        "corp_code": corp_code,
        "sha256": hashlib.sha256(data).hexdigest(),
        "endpoint": _FINANCIAL_ENDPOINT,
        "collected_at": collected_at,
        "submission_ids": [financial_submission_id],
        "financial_submission_id": financial_submission_id,
        "receipt_date": receipt_date.isoformat(),
        "business_year": business_year,
        "report_code": report_code,
        "fs_div": fs_div,
    }


def cli(argv: Sequence[str] | None = None) -> int:
    try:
        return main(build_parser().parse_args(argv))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
