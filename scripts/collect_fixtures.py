"""Explicit OpenDART collection command with case-level atomic publication."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Callable

import requests

from signaldart.dart_client import (
    ArchiveEntry,
    DartClient,
    DartResponseError,
    FixtureCollector,
    target_submission_ids,
    validate_structured_cb_payload,
)


_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CORP_CODE = re.compile(r"^\d{8}$")
_SUBMISSION_ID = re.compile(r"^\d{14}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _case_id(value: str) -> str:
    if not _CASE_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("case-id must be a path-safe ASCII identifier")
    return value


def _corp_code(value: str) -> str:
    if not _CORP_CODE.fullmatch(value):
        raise argparse.ArgumentTypeError("corp-code must be exactly eight digits")
    return value


def _env_name(value: str) -> str:
    if not _ENV_NAME.fullmatch(value):
        raise argparse.ArgumentTypeError("api-key-env must be an uppercase environment name")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capture immutable OpenDART Replay fixtures"
    )
    parser.add_argument("--case-id", required=True, type=_case_id)
    parser.add_argument("--corp-code", required=True, type=_corp_code)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--first-receipt-start", required=True, type=date.fromisoformat)
    parser.add_argument("--first-receipt-end", required=True, type=date.fromisoformat)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--api-key-env", default="OPENDART_API_KEY", type=_env_name)
    return parser


def build_live_client(
    api_key: str,
    *,
    session_factory: Callable[[], object] = requests.Session,
) -> DartClient:
    """Construct the only production HTTP transport, after explicit CLI opt-in."""
    return DartClient(api_key, session=session_factory())


def main(
    args: argparse.Namespace,
    *,
    client_factory: Callable[[str], DartClient | None] | None = None,
) -> int:
    if args.start > args.end:
        raise ValueError("start date must not be after end date")
    if args.first_receipt_start > args.first_receipt_end:
        raise ValueError("first receipt start must not be after end")

    api_key = os.environ.get(args.api_key_env)
    if not api_key:
        return 2

    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    final_case = output_root / args.case_id
    if final_case.exists():
        raise FileExistsError(f"fixture case already exists: {args.case_id}")

    factory = client_factory or build_live_client
    client = factory(api_key)
    if client is None:
        return 2

    staging = Path(
        tempfile.mkdtemp(prefix=f".{args.case_id}.staging-", dir=output_root)
    )
    try:
        collector = FixtureCollector(archive_root=staging)
        entries: list[ArchiveEntry] = []
        pages = client.fetch_disclosure_pages(args.corp_code, args.start, args.end)
        for index, response in enumerate(pages, start=1):
            entries.append(
                collector.archive_json(
                    response,
                    staging / "disclosures" / f"list_page_{index:03d}.json",
                )
            )

        submission_ids = target_submission_ids(pages)
        _validate_submission_ids(submission_ids)
        if submission_ids:
            structured_response = client.fetch_cb_records(
                args.corp_code,
                args.first_receipt_start,
                args.first_receipt_end,
                submission_ids,
            )
            validated_ids = validate_structured_cb_payload(
                structured_response.payload, submission_ids
            )
            if tuple(structured_response.submission_ids) != validated_ids:
                raise DartResponseError(
                    "structured CB response metadata does not match known submissions"
                )
            entries.append(
                collector.archive_json(
                    structured_response, staging / "cb" / "cvbdIsDecsn.json"
                )
            )
            for submission_id in submission_ids:
                entries.append(
                    collector.archive_bytes(
                        client.fetch_document(submission_id),
                        staging / "documents" / f"{submission_id}.zip",
                    )
                )

        manifest = {
            "schema_version": "1.0",
            "case_id": args.case_id,
            "source": "OpenDART",
            "corp_code": args.corp_code,
            "query_start_date": args.start.isoformat(),
            "query_end_date": args.end.isoformat(),
            "first_receipt_start_date": args.first_receipt_start.isoformat(),
            "first_receipt_end_date": args.first_receipt_end.isoformat(),
            "submission_ids": list(submission_ids),
            "entries": collector.manifest_entries(entries),
        }
        _write_and_validate_manifest(staging, manifest, forbidden_value=api_key)
        staging.replace(final_case)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return 0


def _validate_submission_ids(submission_ids: tuple[str, ...]) -> None:
    if any(not _SUBMISSION_ID.fullmatch(value) for value in submission_ids):
        raise ValueError("OpenDART returned a path-unsafe submission ID")


def _write_and_validate_manifest(
    staging: Path, manifest: dict[str, object], *, forbidden_value: str
) -> None:
    manifest_path = staging / "manifest.json"
    manifest_tmp = staging / ".manifest.json.tmp"
    encoded = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    if forbidden_value.encode("utf-8") in encoded:
        raise ValueError("secret found in fixture manifest")
    manifest_tmp.write_bytes(encoded)
    decoded = json.loads(manifest_tmp.read_text(encoding="utf-8"))
    entries = decoded.get("entries")
    if not isinstance(entries, list):
        raise ValueError("manifest entries must be a list")

    recorded_paths: set[str] = set()
    recorded_checksums: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid manifest entry")
        relative = entry.get("path")
        expected_sha = entry.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected_sha, str):
            raise ValueError("invalid manifest path or checksum")
        path = _safe_child(staging, relative)
        if relative in recorded_paths or not path.is_file():
            raise ValueError("duplicate or missing manifest file")
        recorded_paths.add(relative)
        recorded_checksums[relative] = expected_sha
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
            raise ValueError("manifest checksum validation failed")
        if forbidden_value.encode("utf-8") in path.read_bytes():
            raise ValueError("secret found in staged fixture")
        if path.name.endswith(".metadata.json"):
            metadata = json.loads(path.read_text(encoding="utf-8"))
            if metadata.get("sha256") is None:
                raise ValueError("invalid archive metadata")
            if forbidden_value in path.read_text(encoding="utf-8"):
                raise ValueError("secret found in archive metadata")

    for relative in recorded_paths:
        if relative.endswith(".metadata.json"):
            payload_relative = relative.removesuffix(".metadata.json")
            if payload_relative not in recorded_paths:
                raise ValueError("archive sidecar has no payload")
            metadata = json.loads(_safe_child(staging, relative).read_text(encoding="utf-8"))
            if metadata.get("sha256") != recorded_checksums[payload_relative]:
                raise ValueError("archive sidecar payload checksum mismatch")
        elif f"{relative}.metadata.json" not in recorded_paths:
            raise ValueError("archive payload has no sidecar")

    actual_paths = {
        path.relative_to(staging).as_posix()
        for path in staging.rglob("*")
        if path.is_file() and path != manifest_tmp
    }
    if actual_paths != recorded_paths:
        raise ValueError("manifest does not cover every staged archive file")
    manifest_tmp.replace(manifest_path)
    if json.loads(manifest_path.read_text(encoding="utf-8")) != decoded:
        raise ValueError("published manifest validation failed")


def _safe_child(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as error:
        raise ValueError("manifest path escapes case directory") from error
    return candidate


if __name__ == "__main__":
    raise SystemExit(main(build_parser().parse_args()))
