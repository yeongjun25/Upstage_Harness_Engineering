from __future__ import annotations

import hashlib
import stat
import zipfile
from pathlib import Path

import pytest
import yaml

from signaldart.handoff_adapter import load_handoff_bundle
from signaldart.handoff_import import (
    HandoffImportError,
    import_handoff_zip,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def valid_handoff_zip(tmp_path: Path) -> Path:
    archive = tmp_path / "valid.zip"
    raw = b'{"status":"013","message":"none"}'
    manifest = {
        "schema_version": "1.0",
        "bundle_id": "team-source",
        "source": "OpenDART",
        "timezone": "Asia/Seoul",
        "query": {"start_date": "2020-01-01", "end_date": "2026-07-28"},
        "files": [
            {
                "schema_version": "1.0",
                "path": "disclosures/00126380-page-001.json",
                "role": "disclosure_page",
                "corp_code": "00126380",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "endpoint": "https://opendart.fss.or.kr/api/list.json",
                "collected_at": "2026-07-28T09:35:16+00:00",
                "submission_ids": [],
            },
            {
                "schema_version": "1.0",
                "path": "cb/00126380-cvbdIsDecsn.json",
                "role": "cb_response",
                "corp_code": "00126380",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "endpoint": "https://opendart.fss.or.kr/api/cvbdIsDecsn.json",
                "collected_at": "2026-07-28T09:35:16+00:00",
                "submission_ids": [],
            }
        ],
    }
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            "team-source/handoff-manifest.yaml",
            yaml.safe_dump(manifest, sort_keys=False),
        )
        bundle.writestr("team-source/disclosures/00126380-page-001.json", raw)
        bundle.writestr("team-source/cb/00126380-cvbdIsDecsn.json", raw)
    return archive


def _zip_with_member(tmp_path: Path, member_name: str) -> Path:
    archive = tmp_path / f"unsafe-{hash(member_name)}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(member_name, b"x")
    return archive


def _assert_not_promoted(destination: Path) -> None:
    if destination.exists():
        assert [
            path
            for path in destination.iterdir()
            if not path.name.startswith(".handoff-import-")
        ] == []


def test_import_verifies_and_promotes_one_bundle(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    digest = _sha256(valid_handoff_zip)

    result = import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)

    assert result.bundle_id == "team-source"
    assert result.root == (tmp_path / "raw" / "team-source").resolve()
    assert result.archive_sha256 == digest
    assert load_handoff_bundle(result.root).manifest.bundle_id == "team-source"


def test_import_is_idempotent_only_for_identical_existing_tree(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    digest = _sha256(valid_handoff_zip)
    first = import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)
    second = import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)
    assert second == first

    (first.root / "cb" / "00126380-cvbdIsDecsn.json").write_bytes(b"changed")
    with pytest.raises(HandoffImportError, match="different"):
        import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)


@pytest.mark.parametrize(
    "member_name",
    ["../escape.txt", "/absolute.txt", "C:/drive.txt"],
)
def test_import_rejects_unsafe_member_names(
    member_name: str, tmp_path: Path
) -> None:
    archive = _zip_with_member(tmp_path, member_name)
    destination = tmp_path / "raw"
    with pytest.raises(HandoffImportError, match="unsafe ZIP member"):
        import_handoff_zip(archive, destination, _sha256(archive))
    _assert_not_promoted(destination)


def test_import_rejects_checksum_mismatch_and_non_file(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    with pytest.raises(HandoffImportError, match="checksum"):
        import_handoff_zip(valid_handoff_zip, tmp_path / "raw", "0" * 64)
    with pytest.raises(HandoffImportError, match="regular file"):
        import_handoff_zip(tmp_path, tmp_path / "raw", _sha256(valid_handoff_zip))


def test_import_rejects_duplicate_and_symlink_members(tmp_path: Path) -> None:
    duplicate = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(duplicate, "w") as bundle:
        bundle.writestr("team/file.txt", b"one")
        with pytest.warns(UserWarning):
            bundle.writestr("team/file.txt", b"two")
    with pytest.raises(HandoffImportError, match="duplicate"):
        import_handoff_zip(duplicate, tmp_path / "raw-duplicate", _sha256(duplicate))

    symlink = tmp_path / "symlink.zip"
    info = zipfile.ZipInfo("team/link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(symlink, "w") as bundle:
        bundle.writestr(info, b"target")
    with pytest.raises(HandoffImportError, match="symlink"):
        import_handoff_zip(symlink, tmp_path / "raw-symlink", _sha256(symlink))


def test_import_rejects_entry_count_and_uncompressed_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signaldart.handoff_import as subject

    monkeypatch.setattr(subject, "MAX_ENTRY_COUNT", 2)
    too_many = tmp_path / "too-many.zip"
    with zipfile.ZipFile(too_many, "w") as bundle:
        for index in range(3):
            bundle.writestr(f"team/{index}.txt", b"")
    with pytest.raises(HandoffImportError, match="too many"):
        import_handoff_zip(too_many, tmp_path / "raw-count", _sha256(too_many))

    monkeypatch.setattr(subject, "MAX_ENTRY_COUNT", 10_000)
    monkeypatch.setattr(subject, "MAX_UNCOMPRESSED_BYTES", 4)
    too_large = tmp_path / "too-large.zip"
    with zipfile.ZipFile(too_large, "w") as bundle:
        bundle.writestr("team/file.txt", b"12345")
    with pytest.raises(HandoffImportError, match="uncompressed"):
        import_handoff_zip(too_large, tmp_path / "raw-size", _sha256(too_large))


def test_import_rejects_topology_and_invalid_bundle(tmp_path: Path) -> None:
    multiple = tmp_path / "multiple.zip"
    with zipfile.ZipFile(multiple, "w") as bundle:
        bundle.writestr("one/file.txt", b"1")
        bundle.writestr("two/file.txt", b"2")
    with pytest.raises(HandoffImportError, match="top-level"):
        import_handoff_zip(multiple, tmp_path / "raw-multiple", _sha256(multiple))

    missing = tmp_path / "missing-manifest.zip"
    with zipfile.ZipFile(missing, "w") as bundle:
        bundle.writestr("team/file.txt", b"x")
    with pytest.raises(HandoffImportError, match="manifest"):
        import_handoff_zip(missing, tmp_path / "raw-missing", _sha256(missing))


def test_invalid_expected_digest_is_rejected_before_reading(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    with pytest.raises(HandoffImportError, match="64 lowercase"):
        import_handoff_zip(valid_handoff_zip, tmp_path / "raw", "NOT-A-DIGEST")
