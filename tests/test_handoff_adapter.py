from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from signaldart.handoff_adapter import (
    HandoffIntegrityError,
    HandoffValidationError,
    load_handoff_bundle,
    load_stage_plan,
)


CORP_CODES = (
    "00126380",
    "00164779",
    "00199252",
    "00453929",
    "00101044",
    "00111111",
    "00961774",
    "00605522",
)
LIST_ENDPOINT = "https://opendart.fss.or.kr/api/list.json"
FINANCIAL_ENDPOINT = (
    "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
)


def _json_bytes(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _source_entry(
    relative_path: str,
    data: bytes,
    corp_code: str,
    *,
    role: str = "disclosure_page",
    **extra: object,
) -> dict[str, object]:
    return {
        "path": relative_path,
        "role": role,
        "corp_code": corp_code,
        "sha256": hashlib.sha256(data).hexdigest(),
        "endpoint": (
            FINANCIAL_ENDPOINT if role == "financial_rows" else LIST_ENDPOINT
        ),
        "collected_at": "2026-07-28T12:00:00+09:00",
        "submission_ids": [],
        **extra,
    }


def _write_handoff(
    root: Path,
    *,
    entries: list[tuple[dict[str, object], bytes]] | None = None,
    manifest_mutation: object | None = None,
) -> tuple[dict[str, object], dict[str, bytes]]:
    if entries is None:
        entries = []
        for corp_code in CORP_CODES:
            data = _json_bytes({"status": "013", "message": "조회된 데이타가 없습니다."})
            relative_path = f"disclosures/{corp_code}-page-001.json"
            entries.append((_source_entry(relative_path, data, corp_code), data))

    files: dict[str, bytes] = {}
    manifest: dict[str, object] = {
        "schema_version": "1.0",
        "bundle_id": "team-source",
        "source": "OpenDART",
        "timezone": "Asia/Seoul",
        "query": {
            "start_date": "2023-01-01",
            "end_date": "2026-07-28",
        },
        "files": [entry for entry, _ in entries],
    }
    if manifest_mutation is not None:
        manifest_mutation(manifest)
    root.mkdir(parents=True)
    for entry, data in entries:
        relative_path = str(entry["path"])
        destination = root / Path(*relative_path.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        files[relative_path] = data
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return manifest, files


def test_loads_checksum_bound_eight_company_bundle(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    _, source_files = _write_handoff(root)

    bundle = load_handoff_bundle(root)

    assert bundle.manifest.bundle_id == "team-source"
    assert len(bundle.files) == 8
    expected_path = "disclosures/00126380-page-001.json"
    assert bundle.file(expected_path).data == source_files[expected_path]


def test_rejects_checksum_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    manifest, _ = _write_handoff(root)
    manifest["files"][0]["sha256"] = "0" * 64
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(HandoffIntegrityError, match="checksum"):
        load_handoff_bundle(root)


def test_rejects_path_escape_before_reading(tmp_path: Path) -> None:
    root = tmp_path / "handoff"

    def escape(manifest: dict[str, object]) -> None:
        manifest["files"][0]["path"] = "../outside.json"

    _write_handoff(root, manifest_mutation=escape)

    with pytest.raises(HandoffIntegrityError, match="safe relative path"):
        load_handoff_bundle(root)


def test_rejects_unlisted_regular_file(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    _write_handoff(root)
    (root / "unlisted.json").write_bytes(b"{}")

    with pytest.raises(HandoffIntegrityError, match="unlisted"):
        load_handoff_bundle(root)


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_rejects_linked_source_file(tmp_path: Path, link_kind: str) -> None:
    root = tmp_path / "handoff"
    manifest, _ = _write_handoff(root)
    first = manifest["files"][0]
    original = root / Path(*str(first["path"]).split("/"))
    linked = original.with_name("linked.json")
    if link_kind == "symlink":
        try:
            linked.symlink_to(original)
        except OSError:
            pytest.skip("symlinks are unavailable")
    else:
        os.link(original, linked)
    manifest["files"].append(
        _source_entry(
            linked.relative_to(root).as_posix(),
            linked.read_bytes(),
            str(first["corp_code"]),
        )
    )
    (root / "handoff-manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(HandoffIntegrityError, match="link"):
        load_handoff_bundle(root)


def test_rejects_credential_key_in_text_payload(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    secret_shaped = _json_bytes(
        {"status": "000", "crtfc_key": "must-not-be-retained", "list": []}
    )
    entries = [
        (
            _source_entry(
                "disclosures/00126380-page-001.json",
                secret_shaped,
                "00126380",
            ),
            secret_shaped,
        )
    ]
    _write_handoff(root, entries=entries)

    with pytest.raises(HandoffIntegrityError, match="credential"):
        load_handoff_bundle(root)


def test_financial_role_requires_complete_request_context(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    data = _json_bytes({"status": "000", "list": []})
    entries = [
        (
            _source_entry(
                "financials/20260331000001-CFS.json",
                data,
                "00126380",
                role="financial_rows",
            ),
            data,
        )
    ]
    _write_handoff(root, entries=entries)

    with pytest.raises(HandoffValidationError, match="financial request context"):
        load_handoff_bundle(root)


def test_nonfinancial_role_forbids_financial_request_context(tmp_path: Path) -> None:
    root = tmp_path / "handoff"
    data = _json_bytes({"status": "013"})
    entry = _source_entry(
        "disclosures/00126380-page-001.json",
        data,
        "00126380",
        fs_div="CFS",
    )
    _write_handoff(root, entries=[(entry, data)])

    with pytest.raises(HandoffValidationError, match="financial request context"):
        load_handoff_bundle(root)


def test_load_stage_plan_rejects_history_visibility_overlap(
    tmp_path: Path,
) -> None:
    plan_path = tmp_path / "stage-plan.yaml"
    plan_path.write_text(
        """
case_id: watchlist-8-cb
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: ["20260701000001"]
stages:
  - name: T1
    as_of_datetime: "2026-07-01T18:00:00+09:00"
    visible_submission_ids: ["20260701000001"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(HandoffValidationError, match="history.*visible"):
        load_stage_plan(plan_path)

