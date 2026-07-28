"""Create checksum-bound OpenDART handoff bundles.

The exporter deliberately stops at raw source collection.  Normalization and
Replay case generation belong to :mod:`signaldart.handoff_adapter`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import yaml

from .dart_client import RawApiResponse, RawBinaryResponse
from .disclosure_pipeline import normalize_report_name
from .handoff_adapter import load_handoff_bundle


_SCHEMA_VERSION = "1.0"
_SOURCE = "OpenDART"
_TIMEZONE = "Asia/Seoul"
_PERIODIC_REPORT = re.compile(
    r"^(사업보고서|반기보고서|분기보고서)\s*\((\d{4})\.(03|06|09|12)\)"
)
_REPORT_CODE = {
    ("사업보고서", "12"): "11011",
    ("반기보고서", "06"): "11012",
    ("분기보고서", "03"): "11013",
    ("분기보고서", "09"): "11014",
}
_SUMMARY_FIELDS = [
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
    """The source collection cannot be promoted into a valid handoff bundle."""


class HandoffClient(Protocol):
    def fetch_disclosure_pages(
        self, corp_code: str, start: date, end: date
    ) -> tuple[RawApiResponse, ...]: ...

    def fetch_cb_response(
        self, corp_code: str, start: date, end: date
    ) -> RawApiResponse: ...

    def fetch_financial_response(
        self,
        corp_code: str,
        business_year: int,
        report_code: str,
        fs_div: str,
    ) -> RawApiResponse: ...

    def fetch_document(self, submission_id: str) -> RawBinaryResponse | None: ...


@dataclass(frozen=True, slots=True)
class PeriodicReportContext:
    submission_id: str
    receipt_date: date
    business_year: int
    report_code: str


@dataclass(frozen=True, slots=True)
class HandoffBundleResult:
    bundle_id: str
    bundle_root: Path
    zip_path: Path
    manifest: dict[str, Any]
    collection_summary_path: Path


class HandoffExporter:
    """Collect raw bytes, validate their manifest, then publish atomically."""

    def __init__(
        self,
        client: HandoffClient,
        *,
        forbidden_secret: str,
        clock: Callable[[], datetime] | None = None,
        bundle_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if not forbidden_secret:
            raise ValueError("forbidden_secret is required")
        self.client = client
        self.forbidden_secret = forbidden_secret
        self.clock = clock or (lambda: datetime.now(UTC))
        self.bundle_id_factory = bundle_id_factory or (
            lambda: datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        )

    def export(
        self,
        companies: Sequence[tuple[str, str]],
        start: date,
        end: date,
        output_root: Path,
    ) -> HandoffBundleResult:
        if start > end:
            raise HandoffExportError("start date must not be after end date")
        if not companies:
            raise HandoffExportError("at least one company is required")

        bundle_id = self.bundle_id_factory()
        output_root = output_root.resolve()
        handoff_root = output_root / "handoff"
        bundle_root = handoff_root / bundle_id
        zip_path = output_root / f"signaldart-handoff-{bundle_id}.zip"
        summary_path = output_root / f"collection-summary-{bundle_id}.csv"
        if bundle_root.exists() or zip_path.exists() or summary_path.exists():
            raise HandoffExportError(f"handoff output already exists: {bundle_id}")

        handoff_root.mkdir(parents=True, exist_ok=True)
        staging_root = Path(
            tempfile.mkdtemp(prefix=f".{bundle_id}.staging-", dir=handoff_root)
        )
        promoted = False
        try:
            entries: list[dict[str, Any]] = []
            summaries: list[dict[str, Any]] = []
            for corp_code, corp_name in companies:
                company_entries, company_summaries = self._export_company(
                    corp_code,
                    corp_name,
                    start,
                    end,
                    staging_root,
                )
                entries.extend(company_entries)
                summaries.extend(company_summaries)

            manifest = {
                "schema_version": _SCHEMA_VERSION,
                "bundle_id": bundle_id,
                "source": _SOURCE,
                "timezone": _TIMEZONE,
                "query": {
                    "start_date": start.isoformat(),
                    "end_date": end.isoformat(),
                },
                "files": entries,
            }
            (staging_root / "handoff-manifest.yaml").write_text(
                yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            self._reject_secret(staging_root)

            loaded = load_handoff_bundle(staging_root)
            if loaded.manifest.bundle_id != bundle_id:
                raise HandoffExportError("validated bundle identity changed")

            staging_root.replace(bundle_root)
            promoted = True
            _write_zip(bundle_root, zip_path)
            _write_summary(summaries, summary_path)
            return HandoffBundleResult(
                bundle_id=bundle_id,
                bundle_root=bundle_root,
                zip_path=zip_path,
                manifest=manifest,
                collection_summary_path=summary_path,
            )
        except Exception:
            if promoted:
                shutil.rmtree(bundle_root, ignore_errors=True)
                zip_path.unlink(missing_ok=True)
                summary_path.unlink(missing_ok=True)
            raise
        finally:
            if staging_root.exists():
                shutil.rmtree(staging_root)

    def _export_company(
        self,
        corp_code: str,
        corp_name: str,
        start: date,
        end: date,
        root: Path,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        pages = self.client.fetch_disclosure_pages(corp_code, start, end)
        cb_response = self.client.fetch_cb_response(corp_code, start, end)
        entries: list[dict[str, Any]] = []

        for index, response in enumerate(pages, start=1):
            entries.append(
                self._save_response(
                    response,
                    root,
                    f"disclosures/{corp_code}-page-{index:03d}.json",
                    "disclosure_page",
                    corp_code,
                )
            )
        entries.append(
            self._save_response(
                cb_response,
                root,
                f"cb/{corp_code}-cvbdIsDecsn.json",
                "cb_response",
                corp_code,
            )
        )

        disclosure_rows = [
            row for response in pages for row in _response_rows(response)
        ]
        cb_receipts = {
            str(row["rcept_no"])
            for row in _response_rows(cb_response)
            if row.get("rcept_no")
        }
        target_rows = _target_rows(disclosure_rows)
        periodic_reports = _periodic_reports(disclosure_rows)
        saved_financials: set[tuple[str, str]] = set()
        summaries: list[dict[str, Any]] = []

        for row in target_rows:
            submission_id = str(row["rcept_no"])
            receipt_date = _parse_receipt_date(row.get("rcept_dt"))
            normalized = normalize_report_name(str(row.get("report_nm", "")))
            assert normalized is not None
            summary = _summary_row(
                corp_code,
                corp_name,
                row,
                normalized.is_correction,
                submission_id in cb_receipts,
            )

            candidates = [
                report
                for report in periodic_reports
                if report.receipt_date <= receipt_date
            ]
            if not candidates:
                summary["warnings"].append("NO_FINANCIAL_CANDIDATE")
            else:
                selected = max(
                    candidates,
                    key=lambda item: (item.receipt_date, item.submission_id),
                )
                cfs = self.client.fetch_financial_response(
                    corp_code,
                    selected.business_year,
                    selected.report_code,
                    "CFS",
                )
                self._record_financial(
                    cfs,
                    selected,
                    "CFS",
                    corp_code,
                    root,
                    entries,
                    saved_financials,
                )
                cfs_status = str(cfs.payload.get("status", ""))
                summary["financial_cfs_status"] = cfs_status
                summary["financial_cfs_present"] = cfs_status == "000"
                if cfs_status == "013":
                    ofs = self.client.fetch_financial_response(
                        corp_code,
                        selected.business_year,
                        selected.report_code,
                        "OFS",
                    )
                    self._record_financial(
                        ofs,
                        selected,
                        "OFS",
                        corp_code,
                        root,
                        entries,
                        saved_financials,
                    )
                    ofs_status = str(ofs.payload.get("status", ""))
                    summary["financial_ofs_status"] = ofs_status
                    summary["financial_ofs_present"] = ofs_status == "000"

            document = self.client.fetch_document(submission_id)
            if document is None:
                summary["document_status_014"] = True
            else:
                entries.append(
                    self._save_response(
                        document,
                        root,
                        f"documents/{submission_id}.zip",
                        "document",
                        corp_code,
                    )
                )
                summary["document_zip_present"] = True
            summary["warnings"] = ";".join(summary["warnings"])
            summaries.append(summary)

        return entries, summaries

    def _record_financial(
        self,
        response: RawApiResponse,
        report: PeriodicReportContext,
        fs_div: str,
        corp_code: str,
        root: Path,
        entries: list[dict[str, Any]],
        saved: set[tuple[str, str]],
    ) -> None:
        key = (report.submission_id, fs_div)
        if key in saved:
            return
        saved.add(key)
        entries.append(
            self._save_response(
                response,
                root,
                f"financials/{report.submission_id}-{fs_div}.json",
                "financial_rows",
                corp_code,
                financial_context={
                    "financial_submission_id": report.submission_id,
                    "receipt_date": report.receipt_date.isoformat(),
                    "business_year": report.business_year,
                    "report_code": report.report_code,
                    "fs_div": fs_div,
                },
            )
        )

    def _save_response(
        self,
        response: RawApiResponse | RawBinaryResponse,
        root: Path,
        relative_path: str,
        role: str,
        corp_code: str,
        *,
        financial_context: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        destination = root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(response.content)
        collected_at = self.clock()
        if collected_at.tzinfo is None or collected_at.utcoffset() is None:
            raise HandoffExportError("clock must return a timezone-aware datetime")
        entry: dict[str, Any] = {
            "path": relative_path,
            "role": role,
            "corp_code": corp_code,
            "sha256": hashlib.sha256(response.content).hexdigest(),
            "endpoint": response.endpoint,
            "collected_at": collected_at.astimezone(UTC).isoformat(),
            "submission_ids": list(response.submission_ids),
        }
        if financial_context is not None:
            entry.update(financial_context)
        return entry

    def _reject_secret(self, root: Path) -> None:
        forbidden = self.forbidden_secret.encode("utf-8")
        for path in root.rglob("*"):
            if path.is_file() and forbidden in path.read_bytes():
                raise HandoffExportError(
                    f"forbidden secret found in bundle file: {path.name}"
                )


def _response_rows(response: RawApiResponse) -> list[dict[str, Any]]:
    status = response.payload.get("status")
    if status == "013":
        return []
    if status != "000":
        raise HandoffExportError("OpenDART response has a non-success status")
    rows = response.payload.get("list")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HandoffExportError("OpenDART response list is malformed")
    return [dict(row) for row in rows]


def _target_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    targets: dict[str, dict[str, Any]] = {}
    for row in rows:
        submission_id = row.get("rcept_no")
        report_name = row.get("report_nm")
        if (
            isinstance(submission_id, str)
            and submission_id
            and isinstance(report_name, str)
            and normalize_report_name(report_name) is not None
        ):
            candidate = dict(row)
            existing = targets.get(submission_id)
            if existing is not None and existing != candidate:
                raise HandoffExportError(
                    f"contradictory disclosure row: {submission_id}"
                )
            targets.setdefault(submission_id, candidate)
    return list(targets.values())


def _periodic_reports(
    rows: Sequence[Mapping[str, Any]],
) -> list[PeriodicReportContext]:
    reports: dict[str, PeriodicReportContext] = {}
    for row in rows:
        report_name = row.get("report_nm")
        submission_id = row.get("rcept_no")
        if not isinstance(report_name, str) or not isinstance(submission_id, str):
            continue
        match = _PERIODIC_REPORT.match(report_name)
        if match is None:
            continue
        kind, year, month = match.groups()
        report_code = _REPORT_CODE.get((kind, month))
        if report_code is None:
            continue
        report = PeriodicReportContext(
            submission_id=submission_id,
            receipt_date=_parse_receipt_date(row.get("rcept_dt")),
            business_year=int(year),
            report_code=report_code,
        )
        existing = reports.get(submission_id)
        if existing is not None and existing != report:
            raise HandoffExportError(
                f"contradictory periodic report row: {submission_id}"
            )
        reports.setdefault(submission_id, report)
    return list(reports.values())


def _parse_receipt_date(value: object) -> date:
    if not isinstance(value, str):
        raise HandoffExportError("rcept_dt must be an YYYYMMDD string")
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError as error:
        raise HandoffExportError(f"invalid rcept_dt: {value!r}") from error


def _summary_row(
    corp_code: str,
    corp_name: str,
    row: Mapping[str, Any],
    is_correction: bool,
    cb_present: bool,
) -> dict[str, Any]:
    return {
        "corp_code": corp_code,
        "corp_name": corp_name,
        "rcept_no": row["rcept_no"],
        "rcept_dt": row.get("rcept_dt", ""),
        "report_nm": row.get("report_nm", ""),
        "is_correction": is_correction,
        "cb_response_row_present": cb_present,
        "document_zip_present": False,
        "document_status_014": False,
        "financial_cfs_present": False,
        "financial_cfs_status": "",
        "financial_ofs_present": False,
        "financial_ofs_status": "",
        "warnings": [],
    }


def _write_summary(rows: Sequence[Mapping[str, Any]], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=_SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _write_zip(bundle_root: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "x", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(bundle_root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(bundle_root.parent))
