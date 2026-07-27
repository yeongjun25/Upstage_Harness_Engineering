from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
import yaml

from signaldart.replay_loader import (
    FixtureIntegrityError,
    ReplayCaseError,
    load_replay_case,
)


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "replay_loader_case"
RUNTIME_FILES = {
    "disclosures.json",
    "cb_snapshots.json",
    "financials.json",
    "history_events.json",
    "financial_rows/20260515000003-CFS.json",
    "financial_rows/20260705000004-CFS.json",
}


@pytest.fixture
def case_root(tmp_path: Path) -> Path:
    destination = tmp_path / "cases" / "replay_loader_case"
    shutil.copytree(FIXTURE_ROOT, destination)
    return destination


def _manifest(case_root: Path) -> dict[str, Any]:
    payload = yaml.safe_load((case_root / "manifest.yaml").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _write_manifest(case_root: Path, payload: dict[str, Any]) -> None:
    (case_root / "manifest.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _rows(case_root: Path, name: str) -> list[dict[str, Any]]:
    payload = json.loads((case_root / name).read_text(encoding="utf-8"))
    rows = payload["list"] if isinstance(payload, dict) else payload
    assert isinstance(rows, list)
    return rows


def _write_rows(case_root: Path, name: str, rows: list[dict[str, Any]]) -> None:
    original = json.loads((case_root / name).read_text(encoding="utf-8"))
    payload: Any = {**original, "list": rows} if isinstance(original, dict) else rows
    (case_root / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _refresh_checksums(case_root: Path) -> None:
    payload = _manifest(case_root)
    for entry in payload["files"]:
        relative = PurePosixPath(entry["path"])
        target = case_root.joinpath(*relative.parts)
        if target.is_file():
            entry["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
    _write_manifest(case_root, payload)


def test_t1_cannot_see_t2_submission(case_root: Path) -> None:
    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    assert {item.submission_id for item in bundle.disclosures} == {
        "20260701000001"
    }
    assert {item.submission_id for item in bundle.cb_records} == {
        "20260701000001"
    }


def test_t2_visibility_is_cumulative(case_root: Path) -> None:
    bundle = load_replay_case(case_root.parent, case_root.name, "T2")

    assert [item.submission_id for item in bundle.disclosures] == [
        "20260701000001",
        "20260710000002",
    ]
    assert [item.submission_id for item in bundle.cb_records] == [
        "20260701000001",
        "20260710000002",
    ]


def test_visible_submission_after_stage_date_is_rejected(case_root: Path) -> None:
    rows = _rows(case_root, "disclosures.json")
    rows[0]["rcept_dt"] = "20260702"
    _write_rows(case_root, "disclosures.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="stage cutoff"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_visible_submission_received_at_after_stage_instant_is_rejected(
    case_root: Path,
) -> None:
    rows = _rows(case_root, "disclosures.json")
    rows[0]["received_at"] = "2026-07-01T18:00:01+09:00"
    _write_rows(case_root, "disclosures.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="received_at.*stage cutoff"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_expected_yaml_is_not_loaded_as_runtime_input(case_root: Path) -> None:
    (case_root / "expected.yaml").write_text("invalid: [", encoding="utf-8")

    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    assert bundle.stage.name == "T1"
    assert "expected.yaml" not in {
        item.path for item in bundle.manifest.files
    }


def test_expected_yaml_cannot_become_a_runtime_manifest_file(case_root: Path) -> None:
    expected = case_root / "expected.yaml"
    expected.write_text("invalid: [", encoding="utf-8")
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": "expected.yaml",
            "sha256": hashlib.sha256(expected.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="expected.yaml"):
        load_replay_case(case_root.parent, case_root.name, "T1")


@pytest.mark.parametrize(
    "alias",
    [
        "EXPECTED.YAML",
        "documents/EXPECTED.YAML",
        "documents/goldens/Expected.Yaml",
        "ai_cache/solar/expected.yaml.",
    ],
)
def test_expected_yaml_alias_is_rejected_without_reading_golden(
    case_root: Path,
    alias: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relative = PurePosixPath(alias)
    alias_path = case_root.joinpath(*relative.parts)
    alias_path.parent.mkdir(parents=True, exist_ok=True)
    alias_path.write_text("invalid: [", encoding="utf-8")
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": alias,
            "sha256": hashlib.sha256(alias_path.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    original_read_bytes = Path.read_bytes
    paths_read: list[Path] = []

    def track_reads(path: Path) -> bytes:
        paths_read.append(path)
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", track_reads)

    with pytest.raises(
        FixtureIntegrityError,
        match="golden expected.yaml alias",
    ):
        load_replay_case(case_root.parent, case_root.name, "T1")
    assert alias_path.resolve() not in {path.resolve() for path in paths_read}


def test_expected_yaml_hardlink_alias_is_rejected_without_reading_golden(
    case_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = case_root / "expected.yaml"
    expected.write_text("invalid: [", encoding="utf-8")
    alias = case_root / "documents" / "golden.yaml"
    alias.parent.mkdir()
    os.link(expected, alias)
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": "documents/golden.yaml",
            "sha256": hashlib.sha256(expected.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    original_read_bytes = Path.read_bytes
    paths_read: list[Path] = []

    def track_reads(path: Path) -> bytes:
        paths_read.append(path)
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", track_reads)

    with pytest.raises(
        FixtureIntegrityError,
        match="golden expected.yaml alias",
    ):
        load_replay_case(case_root.parent, case_root.name, "T1")
    assert alias.resolve() not in {path.resolve() for path in paths_read}


def test_checksum_mismatch_fails_before_analysis(case_root: Path) -> None:
    disclosures = case_root / "disclosures.json"
    disclosures.write_bytes(disclosures.read_bytes() + b"\n")

    with pytest.raises(FixtureIntegrityError, match="checksum"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_loader_parses_the_exact_bytes_that_passed_checksum(
    case_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_read_bytes = Path.read_bytes
    disclosure_path = case_root / "disclosures.json"
    changed = False

    def read_then_replace(path: Path) -> bytes:
        nonlocal changed
        verified_bytes = original_read_bytes(path)
        if path == disclosure_path and not changed:
            payload = json.loads(verified_bytes.decode("utf-8"))
            payload["list"][0]["corp_name"] = "UNVERIFIED REPLACEMENT"
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            changed = True
        return verified_bytes

    monkeypatch.setattr(Path, "read_bytes", read_then_replace)

    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    assert changed is True
    assert bundle.disclosures[0].corp_name == "Example Corp"
    assert _rows(case_root, "disclosures.json")[0]["corp_name"] == (
        "UNVERIFIED REPLACEMENT"
    )


def test_runtime_read_failure_is_an_integrity_error(
    case_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_read_bytes = Path.read_bytes
    blocked_path = case_root / "financials.json"

    def fail_one_read(path: Path) -> bytes:
        if path == blocked_path:
            raise PermissionError("denied by test")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fail_one_read)

    with pytest.raises(FixtureIntegrityError, match="could not read.*financials"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_loader_normalizes_raw_identifiers_only_at_boundary(case_root: Path) -> None:
    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    disclosure = bundle.disclosures[0]
    snapshot = bundle.cb_records[0]
    financial = bundle.financial_candidates[0]
    assert disclosure.submission_id == "20260701000001"
    assert snapshot.submission_id == disclosure.submission_id
    assert financial.financial_submission_id == "20260515000003"
    assert not hasattr(disclosure, "rcept_no")
    assert not hasattr(snapshot, "rcept_no")
    assert not hasattr(financial, "rcept_no")


def test_visible_id_requires_exactly_one_disclosure(case_root: Path) -> None:
    rows = _rows(case_root, "disclosures.json")
    rows.append(dict(rows[0]))
    _write_rows(case_root, "disclosures.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="exactly one disclosure"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_visible_id_requires_a_matching_cb_snapshot(case_root: Path) -> None:
    rows = _rows(case_root, "cb_snapshots.json")
    rows[0]["rcept_no"] = "20260701000099"
    _write_rows(case_root, "cb_snapshots.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="exactly one CB snapshot"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_history_is_cutoff_safe_but_not_in_stage_visible_ids(case_root: Path) -> None:
    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    assert bundle.history_events[0].submission_ids == ["20251201000009"]
    assert "20251201000009" not in bundle.stage.visible_submission_ids


def test_future_history_snapshot_is_rejected(case_root: Path) -> None:
    path = case_root / "history_events.json"
    events = json.loads(path.read_text(encoding="utf-8"))
    events[0]["latest_snapshot"]["receipt_date"] = "2026-07-02"
    events[0]["snapshot_history"][0]["receipt_date"] = "2026-07-02"
    path.write_text(
        json.dumps(events, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="history.*future"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_financial_candidates_are_stage_bounded_not_target_bounded(
    case_root: Path,
) -> None:
    t1 = load_replay_case(case_root.parent, case_root.name, "T1")
    t2 = load_replay_case(case_root.parent, case_root.name, "T2")

    assert [item.financial_submission_id for item in t1.financial_candidates] == [
        "20260515000003"
    ]
    assert [item.financial_submission_id for item in t2.financial_candidates] == [
        "20260515000003",
        "20260705000004",
    ]
    original = next(
        item for item in t2.disclosures
        if item.submission_id == "20260701000001"
    )
    later_candidate = next(
        item for item in t2.financial_candidates
        if item.financial_submission_id == "20260705000004"
    )
    assert later_candidate.receipt_date > original.receipt_date


def test_raw_financial_rows_path_must_be_manifest_listed(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["files"] = [
        item for item in payload["files"]
        if item["path"] != "financial_rows/20260515000003-CFS.json"
    ]
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="raw_rows_path.*manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_raw_financial_rows_path_cannot_escape_case(case_root: Path) -> None:
    rows = _rows(case_root, "financials.json")
    rows[0]["raw_rows_path"] = "../outside-financial.json"
    _write_rows(case_root, "financials.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(FixtureIntegrityError, match="raw_rows_path.*safe"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_missing_raw_financial_rows_file_is_rejected(case_root: Path) -> None:
    rows = _rows(case_root, "financials.json")
    rows[0]["raw_rows_path"] = "financial_rows/missing.json"
    _write_rows(case_root, "financials.json", rows)
    _refresh_checksums(case_root)

    with pytest.raises(FixtureIntegrityError, match="raw_rows_path.*manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_unlisted_document_artifact_is_rejected(case_root: Path) -> None:
    documents = case_root / "documents"
    documents.mkdir()
    (documents / "20260701000001.pdf").write_bytes(b"%PDF-fixture")

    with pytest.raises(FixtureIntegrityError, match="unlisted.*documents"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_unlisted_preseeded_ai_cache_artifact_is_rejected(
    case_root: Path,
) -> None:
    cache = case_root / "ai_cache" / "document_ai"
    cache.mkdir(parents=True)
    (cache / f"{'a' * 64}.json").write_text("{}", encoding="utf-8")

    with pytest.raises(FixtureIntegrityError, match="unlisted.*ai_cache"):
        load_replay_case(case_root.parent, case_root.name, "T1")


@pytest.mark.parametrize(
    "relative_path",
    [
        "documents/20260701000001.pdf",
        f"ai_cache/document_ai/{'a' * 64}.json",
        f"ai_cache/solar/{'b' * 64}.json",
    ],
)
def test_manifest_listed_case_artifact_is_allowed(
    case_root: Path,
    relative_path: str,
) -> None:
    relative = PurePosixPath(relative_path)
    artifact = case_root.joinpath(*relative.parts)
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"verified fixture artifact")
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": relative_path,
            "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    bundle = load_replay_case(case_root.parent, case_root.name, "T1")

    assert artifact.is_file()
    assert Path(bundle.documents_dir).is_absolute()
    assert Path(bundle.ai_cache_dir).is_absolute()


def test_manifest_rejects_arbitrary_runtime_extra(case_root: Path) -> None:
    extra = case_root / "misc.json"
    extra.write_text("{}", encoding="utf-8")
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": "misc.json",
            "sha256": hashlib.sha256(extra.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="unsupported runtime"):
        load_replay_case(case_root.parent, case_root.name, "T1")


@pytest.mark.parametrize(
    "relative_path",
    [
        "ai_cache/document_ai/not-a-cache-key.json",
        f"ai_cache/solar/nested/{'a' * 64}.json",
        f"ai_cache/solar/{'A' * 64}.json",
    ],
)
def test_manifest_rejects_noncanonical_preseeded_cache_artifact(
    case_root: Path,
    relative_path: str,
) -> None:
    relative = PurePosixPath(relative_path)
    artifact = case_root.joinpath(*relative.parts)
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("{}", encoding="utf-8")
    payload = _manifest(case_root)
    payload["files"].append(
        {
            "path": relative_path,
            "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        }
    )
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="unsupported runtime"):
        load_replay_case(case_root.parent, case_root.name, "T1")


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.json",
        "/tmp/outside.json",
        "a/../../outside.json",
        "a\\..\\outside.json",
        "C:/outside.json",
        "./disclosures.json",
        "a//b.json",
    ],
)
def test_manifest_path_escape_or_noncanonical_path_is_rejected(
    case_root: Path, bad_path: str
) -> None:
    payload = _manifest(case_root)
    payload["files"][0]["path"] = bad_path
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="path"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_manifest_requires_all_runtime_files(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["files"] = [
        item for item in payload["files"]
        if item["path"] != "history_events.json"
    ]
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="required runtime"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_manifest_rejects_duplicate_paths(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["files"].append(dict(payload["files"][0]))
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="duplicate"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_manifest_rejects_invalid_sha256(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["files"][0]["sha256"] = "ABC"
    _write_manifest(case_root, payload)

    with pytest.raises(FixtureIntegrityError, match="sha256"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_missing_runtime_file_is_an_integrity_error(case_root: Path) -> None:
    (case_root / "financials.json").unlink()

    with pytest.raises(FixtureIntegrityError, match="missing"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_runtime_file_symlink_is_rejected(case_root: Path) -> None:
    target = case_root / "disclosures.json"
    outside = case_root.parent.parent / "outside.json"
    outside.write_bytes(target.read_bytes())
    target.unlink()
    try:
        os.symlink(outside, target)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {error}")

    with pytest.raises(FixtureIntegrityError, match="symlink"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_documents_directory_symlink_cannot_escape_case(case_root: Path) -> None:
    outside = case_root.parent.parent / "outside-documents"
    outside.mkdir()
    try:
        os.symlink(outside, case_root / "documents", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink creation unavailable: {error}")

    with pytest.raises(ReplayCaseError, match="documents"):
        load_replay_case(case_root.parent, case_root.name, "T1")


@pytest.mark.parametrize(
    "bad_case_id",
    [
        "../replay_loader_case",
        "..\\replay_loader_case",
        "nested/replay_loader_case",
        "",
        ".",
        "..",
        "C:/replay_loader_case",
    ],
)
def test_case_id_must_be_one_safe_component(
    case_root: Path, bad_case_id: str
) -> None:
    with pytest.raises(ReplayCaseError, match="case_id"):
        load_replay_case(case_root.parent, bad_case_id, "T1")


def test_manifest_case_id_must_match_request(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["case_id"] = "another_case"
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="case_id"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_unknown_scope_is_rejected(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["scope"] = "all_companies"
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_unknown_stage_is_rejected(case_root: Path) -> None:
    with pytest.raises(ReplayCaseError, match="unknown stage"):
        load_replay_case(case_root.parent, case_root.name, "T9")


def test_duplicate_stage_name_is_rejected(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["stages"].append(dict(payload["stages"][0]))
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_duplicate_visible_submission_id_is_rejected(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["stages"][0]["visible_submission_ids"].append("20260701000001")
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_stage_visibility_must_be_cumulative(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["stages"][1]["visible_submission_ids"] = ["20260710000002"]
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_manifest_timezone_must_be_valid_and_match_stage_offsets(
    case_root: Path,
) -> None:
    payload = _manifest(case_root)
    payload["timezone"] = "Mars/Olympus"
    _write_manifest(case_root, payload)
    with pytest.raises(ReplayCaseError, match="timezone"):
        load_replay_case(case_root.parent, case_root.name, "T1")

    payload["timezone"] = "Asia/Seoul"
    payload["stages"][0]["as_of_datetime"] = "2026-07-01T09:00:00+00:00"
    _write_manifest(case_root, payload)
    with pytest.raises(ReplayCaseError, match="timezone"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_stage_datetime_must_be_timezone_aware(case_root: Path) -> None:
    payload = _manifest(case_root)
    payload["stages"][0]["as_of_datetime"] = "2026-07-01T18:00:00"
    _write_manifest(case_root, payload)

    with pytest.raises(ReplayCaseError, match="manifest"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_runtime_json_must_be_valid_after_checksum_verification(
    case_root: Path,
) -> None:
    (case_root / "financials.json").write_text("{", encoding="utf-8")
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="JSON"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_history_events_must_be_canonical(case_root: Path) -> None:
    path = case_root / "history_events.json"
    path.write_text(
        json.dumps([{"rcept_no": "20251201000009"}]) + "\n",
        encoding="utf-8",
    )
    _refresh_checksums(case_root)

    with pytest.raises(ReplayCaseError, match="history_events"):
        load_replay_case(case_root.parent, case_root.name, "T1")


def test_bundle_directories_are_absolute_and_case_local(case_root: Path) -> None:
    bundle = load_replay_case(case_root.parent, case_root.name, "T1")
    resolved_case = case_root.resolve()

    for raw_path in (bundle.documents_dir, bundle.ai_cache_dir):
        path = Path(raw_path)
        assert path.is_absolute()
        assert resolved_case in path.parents


def test_committed_fixture_manifest_has_exact_runtime_file_set() -> None:
    payload = yaml.safe_load(
        (FIXTURE_ROOT / "manifest.yaml").read_text(encoding="utf-8")
    )

    assert {entry["path"] for entry in payload["files"]} == RUNTIME_FILES
