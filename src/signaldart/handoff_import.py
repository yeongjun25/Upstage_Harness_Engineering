"""Safe, checksum-bound import of teammate handoff ZIP archives."""

from __future__ import annotations

import hashlib
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .handoff_adapter import HandoffError, load_handoff_bundle


MAX_ENTRY_COUNT = 10_000
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")


class HandoffImportError(RuntimeError):
    """A handoff archive cannot be imported without weakening its boundary."""


@dataclass(frozen=True, slots=True)
class ImportedHandoff:
    bundle_id: str
    root: Path
    archive_sha256: str


def import_handoff_zip(
    archive: Path,
    destination_root: Path,
    expected_sha256: str,
) -> ImportedHandoff:
    """Verify, validate, and atomically promote exactly one handoff bundle."""
    if _SHA256.fullmatch(expected_sha256) is None:
        raise HandoffImportError(
            "expected checksum must be 64 lowercase hexadecimal characters"
        )
    archive_path = _regular_archive(archive)
    archive_sha256 = _file_sha256(archive_path)
    if archive_sha256 != expected_sha256:
        raise HandoffImportError("handoff archive checksum mismatch")

    root = _destination_root(destination_root)
    staging = Path(tempfile.mkdtemp(prefix=".handoff-import-", dir=root))
    try:
        extracted_bundle = _extract_one_bundle(archive_path, staging)
        manifest_path = extracted_bundle / "handoff-manifest.yaml"
        if not manifest_path.is_file():
            raise HandoffImportError("handoff archive is missing its manifest")
        try:
            loaded = load_handoff_bundle(extracted_bundle)
        except HandoffError as error:
            raise HandoffImportError(
                f"handoff bundle validation failed: {error}"
            ) from error

        bundle_id = loaded.manifest.bundle_id
        if extracted_bundle.name != bundle_id:
            raise HandoffImportError(
                "top-level directory must equal the manifest bundle_id"
            )
        final_root = root / bundle_id
        if final_root.exists():
            if not final_root.is_dir() or _tree_inventory(final_root) != _tree_inventory(
                extracted_bundle
            ):
                raise HandoffImportError(
                    f"existing destination contains a different bundle: {bundle_id}"
                )
            return ImportedHandoff(
                bundle_id=bundle_id,
                root=final_root.resolve(),
                archive_sha256=archive_sha256,
            )

        extracted_bundle.replace(final_root)
        return ImportedHandoff(
            bundle_id=bundle_id,
            root=final_root.resolve(),
            archive_sha256=archive_sha256,
        )
    except HandoffImportError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise HandoffImportError(f"handoff import failed: {error}") from error
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _regular_archive(archive: Path) -> Path:
    try:
        if archive.is_symlink():
            raise HandoffImportError("archive must be one real regular file")
        resolved = archive.resolve(strict=True)
        metadata = resolved.stat()
    except HandoffImportError:
        raise
    except OSError as error:
        raise HandoffImportError("archive must be one real regular file") from error
    if not stat.S_ISREG(metadata.st_mode):
        raise HandoffImportError("archive must be one real regular file")
    return resolved


def _destination_root(destination_root: Path) -> Path:
    try:
        if destination_root.is_symlink():
            raise HandoffImportError("destination root cannot be a symlink")
        destination_root.mkdir(parents=True, exist_ok=True)
        resolved = destination_root.resolve(strict=True)
    except HandoffImportError:
        raise
    except OSError as error:
        raise HandoffImportError(
            f"could not prepare destination root: {error}"
        ) from error
    if not resolved.is_dir():
        raise HandoffImportError("destination root must be a directory")
    return resolved


def _extract_one_bundle(archive: Path, staging: Path) -> Path:
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        if len(members) > MAX_ENTRY_COUNT:
            raise HandoffImportError("handoff archive has too many entries")
        if sum(member.file_size for member in members) > MAX_UNCOMPRESSED_BYTES:
            raise HandoffImportError(
                "handoff archive exceeds the uncompressed size limit"
            )

        safe_members: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
        seen: set[str] = set()
        for member in members:
            relative = _safe_member(member)
            normalized = relative.as_posix()
            if normalized in seen:
                raise HandoffImportError(
                    f"duplicate normalized ZIP member: {normalized}"
                )
            seen.add(normalized)
            safe_members.append((member, relative))

        top_levels = {relative.parts[0] for _, relative in safe_members}
        if len(top_levels) != 1:
            raise HandoffImportError(
                "handoff archive must contain one top-level directory"
            )

        for member, relative in safe_members:
            target = staging.joinpath(*relative.parts)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=False)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("xb") as destination:
                copied = shutil.copyfileobj(source, destination)
                if copied is not None:
                    raise AssertionError("unexpected copy result")

    top_level = staging / next(iter(top_levels))
    if not top_level.is_dir():
        raise HandoffImportError(
            "handoff archive top-level entry must be a directory"
        )
    return top_level


def _safe_member(member: zipfile.ZipInfo) -> PurePosixPath:
    name = member.filename
    relative = PurePosixPath(name)
    unix_mode = member.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)
    if (
        not name
        or "\\" in name
        or name.startswith("/")
        or _DRIVE_PATH.match(name)
        or relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or relative.as_posix() in {".", ""}
    ):
        raise HandoffImportError(f"unsafe ZIP member: {name!r}")
    if stat.S_ISLNK(unix_mode):
        raise HandoffImportError(f"ZIP member cannot be a symlink: {name!r}")
    if member.flag_bits & 0x1:
        raise HandoffImportError(f"ZIP member cannot be encrypted: {name!r}")
    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
        raise HandoffImportError(f"ZIP member is not regular: {name!r}")
    return relative


def _tree_inventory(root: Path) -> dict[str, str | None]:
    inventory: dict[str, str | None] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise HandoffImportError("bundle tree cannot contain symlinks")
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            inventory[relative + "/"] = None
        elif path.is_file():
            inventory[relative] = _file_sha256(path)
        else:
            raise HandoffImportError("bundle tree contains a special file")
    return inventory


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
