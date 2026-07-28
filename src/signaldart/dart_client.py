"""OpenDART fixture collection primitives.

This module is deliberately outside the Replay runtime.  Its HTTP dependency is
injected so unit tests and Replay never open a network connection.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence
from urllib.parse import urlsplit, urlunsplit


LIST_ENDPOINT = "https://opendart.fss.or.kr/api/list.json"
CB_ENDPOINT = "https://opendart.fss.or.kr/api/cvbdIsDecsn.json"
FINANCIAL_ENDPOINT = "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
DOCUMENT_ENDPOINT = "https://opendart.fss.or.kr/api/document.xml"
RETRYABLE_DART_STATUS = frozenset({"020", "800"})
NO_DATA_DART_STATUS = frozenset({"013"})
NO_DOCUMENT_DART_STATUS = "014"
_SECRET_PARAM_NAMES = frozenset({"crtfc_key", "api_key", "apikey", "authorization"})


class HttpResponse(Protocol):
    content: bytes

    def raise_for_status(self) -> None: ...

    def json(self) -> object: ...


class HttpSession(Protocol):
    def get(self, endpoint: str, *, params: dict[str, str], timeout: int) -> HttpResponse: ...


class DartResponseError(RuntimeError):
    """A non-retryable or malformed OpenDART response."""


class DartTemporaryError(RuntimeError):
    """A retried transport or temporary OpenDART error."""


@dataclass(frozen=True)
class RawApiResponse:
    endpoint: str
    request_params: Mapping[str, str]
    content: bytes
    payload: Mapping[str, Any]
    submission_ids: tuple[str, ...]


@dataclass(frozen=True)
class RawBinaryResponse:
    endpoint: str
    request_params: Mapping[str, str]
    content: bytes
    submission_ids: tuple[str, ...]


@dataclass(frozen=True)
class ArchiveEntry:
    path: str
    sha256: str
    metadata_path: str
    metadata_sha256: str


class DartClient:
    """Small, injected-session OpenDART adapter used only for fixture capture."""

    def __init__(
        self,
        api_key: str,
        *,
        session: HttpSession,
        retry_count: int = 3,
        timeout_seconds: int = 20,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError("OpenDART API key is required")
        if retry_count < 1:
            raise ValueError("retry_count must be positive")
        self._api_key = api_key
        self.session = session
        self.retry_count = retry_count
        self.timeout_seconds = timeout_seconds
        self.sleeper = sleeper

    def fetch_disclosure_pages(
        self, corp_code: str, start: date, end: date
    ) -> tuple[RawApiResponse, ...]:
        page_no = 1
        pages: list[RawApiResponse] = []
        expected_total: int | None = None
        while expected_total is None or page_no <= expected_total:
            params = {
                "crtfc_key": self._api_key,
                "corp_code": corp_code,
                "bgn_de": start.strftime("%Y%m%d"),
                "end_de": end.strftime("%Y%m%d"),
                "last_reprt_at": "N",
                "page_no": str(page_no),
                "page_count": "100",
            }
            response = self._request_json(LIST_ENDPOINT, params)
            if response.payload.get("status") in NO_DATA_DART_STATUS:
                return tuple(pages)
            payload = response.payload
            try:
                total_page = int(payload.get("total_page", "1"))
            except (TypeError, ValueError):
                raise DartResponseError("invalid total_page") from None
            if total_page < 1:
                raise DartResponseError("invalid total_page")
            if expected_total is None:
                expected_total = total_page
            elif total_page != expected_total:
                raise DartResponseError("inconsistent total_page")
            page_rows = _rows(payload)
            pages.append(
                RawApiResponse(
                    endpoint=response.endpoint,
                    request_params=response.request_params,
                    content=response.content,
                    payload=payload,
                    submission_ids=_submission_ids(page_rows),
                )
            )
            page_no += 1
        return tuple(pages)

    def fetch_disclosures(self, corp_code: str, start: date, end: date) -> list[dict[str, Any]]:
        pages = self.fetch_disclosure_pages(corp_code, start, end)
        target_ids = set(target_submission_ids(pages))
        collected: dict[str, dict[str, Any]] = {}
        for page in pages:
            for row in _rows(page.payload):
                receipt = _receipt_number(row)
                if receipt not in target_ids:
                    continue
                collected.setdefault(receipt, row)
        return list(collected.values())

    def fetch_cb_records(
        self,
        corp_code: str,
        first_receipt_start: date,
        first_receipt_end: date,
        known_submission_ids: Sequence[str],
    ) -> RawApiResponse:
        known = _validated_known_ids(known_submission_ids)
        if first_receipt_start > first_receipt_end:
            raise ValueError("first receipt start must not be after end")
        response = self._request_json(
            CB_ENDPOINT,
            {
                "crtfc_key": self._api_key,
                "corp_code": corp_code,
                "bgn_de": first_receipt_start.strftime("%Y%m%d"),
                "end_de": first_receipt_end.strftime("%Y%m%d"),
            },
        )
        validated_ids = validate_structured_cb_payload(response.payload, known)
        return RawApiResponse(
            endpoint=response.endpoint,
            request_params=response.request_params,
            content=response.content,
            payload=response.payload,
            submission_ids=validated_ids,
        )

    def fetch_cb_response(
        self,
        corp_code: str,
        start: date,
        end: date,
    ) -> RawApiResponse:
        if start > end:
            raise ValueError("CB response start must not be after end")
        response = self._request_json(
            CB_ENDPOINT,
            {
                "crtfc_key": self._api_key,
                "corp_code": corp_code,
                "bgn_de": start.strftime("%Y%m%d"),
                "end_de": end.strftime("%Y%m%d"),
            },
        )
        return RawApiResponse(
            endpoint=response.endpoint,
            request_params=response.request_params,
            content=response.content,
            payload=response.payload,
            submission_ids=_submission_ids(_rows(response.payload)),
        )

    def fetch_financial_response(
        self,
        corp_code: str,
        business_year: int,
        report_code: str,
        fs_div: str,
    ) -> RawApiResponse:
        return self._request_json(
            FINANCIAL_ENDPOINT,
            {
                "crtfc_key": self._api_key,
                "corp_code": corp_code,
                "bsns_year": str(business_year),
                "reprt_code": report_code,
                "fs_div": fs_div,
            },
        )

    def fetch_document(self, submission_id: str) -> RawBinaryResponse | None:
        if not submission_id:
            raise ValueError("submission_id is required")
        params = {"crtfc_key": self._api_key, "rcept_no": submission_id}
        for attempt in range(1, self.retry_count + 1):
            try:
                response = self.session.get(DOCUMENT_ENDPOINT, params=params, timeout=self.timeout_seconds)
                response.raise_for_status()
            except Exception:
                if attempt == self.retry_count:
                    raise DartTemporaryError(
                        "OpenDART document request failed"
                    ) from None
                self.sleeper(2 ** (attempt - 1))
                continue

            status = _document_status(response.content)
            if status == NO_DOCUMENT_DART_STATUS:
                return None
            if status in RETRYABLE_DART_STATUS:
                if attempt == self.retry_count:
                    raise DartResponseError(
                        "OpenDART document request exhausted retries"
                    )
                self.sleeper(2 ** (attempt - 1))
                continue
            if status not in {None, "000"}:
                raise DartResponseError(
                    "OpenDART document returned a non-success status"
                )
            return RawBinaryResponse(
                endpoint=DOCUMENT_ENDPOINT,
                request_params=_redacted(params),
                content=response.content,
                submission_ids=(submission_id,),
            )
        raise AssertionError("retry loop exhausted")

    def _request_json(
        self, endpoint: str, params: dict[str, str]
    ) -> RawApiResponse:
        for attempt in range(1, self.retry_count + 1):
            failed = False
            parsed: Mapping[str, Any] | None = None
            try:
                response = self.session.get(endpoint, params=params, timeout=self.timeout_seconds)
                response.raise_for_status()
                candidate = response.json()
                if not isinstance(candidate, Mapping):
                    raise ValueError("JSON response is not an object")
                parsed = candidate
            except Exception:
                if attempt == self.retry_count:
                    failed = True
            if failed:
                raise DartTemporaryError("OpenDART request failed") from None
            if parsed is None:
                self.sleeper(2 ** (attempt - 1))
                continue

            status = parsed.get("status")
            if status == "000" or status in NO_DATA_DART_STATUS:
                return RawApiResponse(
                    endpoint=endpoint,
                    request_params=_redacted(params),
                    content=response.content,
                    payload=dict(parsed),
                    submission_ids=(),
                )
            if status not in RETRYABLE_DART_STATUS or attempt == self.retry_count:
                raise DartResponseError("OpenDART returned a non-success status")
            self.sleeper(2 ** (attempt - 1))
        raise AssertionError("retry loop exhausted")


class FixtureCollector:
    """Persist response bytes and a validated sidecar without serializing them again."""

    def __init__(
        self,
        *,
        archive_root: Path | None = None,
        clock: Callable[[], datetime] | None = None,
        replacer: Callable[[Path, Path], None] | None = None,
    ) -> None:
        self.archive_root = archive_root.resolve() if archive_root is not None else None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.replacer = replacer or (lambda source, target: source.replace(target))

    def archive_json(self, response: RawApiResponse, destination: Path) -> ArchiveEntry:
        # Parsing is intentionally retained only as a validation guard; the exact bytes win.
        if not isinstance(response.payload, Mapping):
            raise DartResponseError("cannot archive a non-object JSON payload")
        return self._archive(response.endpoint, response.request_params, response.content, response.submission_ids, destination)

    def archive_bytes(self, response: RawBinaryResponse, destination: Path) -> ArchiveEntry:
        return self._archive(response.endpoint, response.request_params, response.content, response.submission_ids, destination)

    def _archive(
        self,
        endpoint: str,
        request_params: Mapping[str, str],
        content: bytes,
        submission_ids: tuple[str, ...],
        destination: Path,
    ) -> ArchiveEntry:
        self._ensure_within_root(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        metadata_path = destination.with_name(destination.name + ".metadata.json")
        if destination.exists() or metadata_path.exists():
            raise FileExistsError(f"archive pair already exists: {destination.name}")
        digest = hashlib.sha256(content).hexdigest()
        metadata = {
            "source": "OpenDART",
            "endpoint": Path(urlsplit(endpoint).path).name,
            "request_params_redacted": _redacted(dict(request_params)),
            "collected_at": self.clock().astimezone(timezone.utc).isoformat(),
            "source_url": _official_url(endpoint),
            "submission_ids": list(submission_ids),
            "sha256": digest,
        }
        transaction_id = uuid.uuid4().hex
        payload_tmp = destination.with_name(f".{destination.name}.{transaction_id}.tmp")
        metadata_tmp = metadata_path.with_name(f".{metadata_path.name}.{transaction_id}.tmp")
        payload_promoted = False
        try:
            payload_tmp.write_bytes(content)
            metadata_bytes = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            metadata_tmp.write_bytes(metadata_bytes)
            if hashlib.sha256(payload_tmp.read_bytes()).hexdigest() != digest:
                raise DartResponseError("archive checksum validation failed")
            if json.loads(metadata_tmp.read_text(encoding="utf-8"))["sha256"] != digest:
                raise DartResponseError("archive metadata validation failed")
            self.replacer(payload_tmp, destination)
            payload_promoted = True
            self.replacer(metadata_tmp, metadata_path)
        except Exception:
            if payload_promoted:
                destination.unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)
            payload_tmp.unlink(missing_ok=True)
            metadata_tmp.unlink(missing_ok=True)
            raise
        metadata_digest = hashlib.sha256(metadata_path.read_bytes()).hexdigest()
        return ArchiveEntry(
            path=self._relative_path(destination),
            sha256=digest,
            metadata_path=self._relative_path(metadata_path),
            metadata_sha256=metadata_digest,
        )

    @staticmethod
    def manifest_entries(entries: Sequence[ArchiveEntry]) -> list[dict[str, str]]:
        files = [
            item
            for entry in entries
            for item in (
                {"path": entry.path.replace(os.sep, "/"), "sha256": entry.sha256},
                {
                    "path": entry.metadata_path.replace(os.sep, "/"),
                    "sha256": entry.metadata_sha256,
                },
            )
        ]
        return sorted(files, key=lambda item: item["path"])

    def _relative_path(self, path: Path) -> str:
        if self.archive_root is None:
            return path.name
        try:
            return path.resolve().relative_to(self.archive_root).as_posix()
        except ValueError as error:
            raise ValueError("archive destination escapes archive root") from error

    def _ensure_within_root(self, path: Path) -> None:
        if self.archive_root is None:
            return
        try:
            path.resolve().relative_to(self.archive_root)
        except ValueError as error:
            raise ValueError("archive destination escapes archive root") from error


def _document_status(content: bytes) -> str | None:
    stripped = content.lstrip()
    if not stripped.startswith(b"<"):
        return None
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError:
        return None
    status = root.findtext(".//status")
    return status.strip() if isinstance(status, str) and status.strip() else None


def _redacted(params: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in params.items() if key.lower() not in _SECRET_PARAM_NAMES}


def _official_url(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_rows = payload.get("list", [])
    if not isinstance(raw_rows, list):
        raise DartResponseError("invalid list payload")
    if not all(isinstance(row, Mapping) for row in raw_rows):
        raise DartResponseError("invalid disclosure row")
    return [dict(row) for row in raw_rows]


def _receipt_number(row: Mapping[str, Any]) -> str | None:
    value = row.get("rcept_no")
    return value if isinstance(value, str) and value else None


def _submission_ids(rows: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    return tuple(receipt for row in rows if (receipt := _receipt_number(row)) is not None)


def _is_cb_report(value: object) -> bool:
    return isinstance(value, str) and "전환사채권발행결정" in "".join(value.split())


def target_submission_ids(pages: Sequence[RawApiResponse]) -> tuple[str, ...]:
    """Return target CB receipts discovered by list.json, in first-seen order."""
    discovered: dict[str, None] = {}
    for page in pages:
        for row in _rows(page.payload):
            receipt = _receipt_number(row)
            if receipt is not None and _is_cb_report(row.get("report_nm")):
                discovered.setdefault(receipt, None)
    return tuple(discovered)


def validate_structured_cb_payload(
    payload: Mapping[str, Any], known_submission_ids: Sequence[str]
) -> tuple[str, ...]:
    """Require the range response rows to equal the discovered submission set."""
    known = _validated_known_ids(known_submission_ids)
    if payload.get("status") != "000":
        raise DartResponseError("structured CB response is missing known submissions")

    seen: set[str] = set()
    for row in _rows(payload):
        receipt = _receipt_number(row)
        if receipt is None:
            raise DartResponseError("structured CB row has no submission ID")
        if receipt in seen:
            raise DartResponseError("structured CB response has duplicate submission IDs")
        seen.add(receipt)

    known_set = set(known)
    if seen - known_set:
        raise DartResponseError("structured CB response has unknown submission IDs")
    if known_set - seen:
        raise DartResponseError("structured CB response is missing known submissions")
    return known


def _validated_known_ids(submission_ids: Sequence[str]) -> tuple[str, ...]:
    known = tuple(submission_ids)
    if not known or any(not value for value in known):
        raise ValueError("known submission_ids are required")
    if len(known) != len(set(known)):
        raise ValueError("duplicate known submission_ids")
    return known
