"""Source inventory helpers for building the standalone SignalDART Skill."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


FORBIDDEN_PARTS = frozenset(
    {
        ".git",
        ".pytest_cache",
        ".venv",
        "__pycache__",
        "outputs",
        "state",
    }
)
FORBIDDEN_KEY_SUFFIXES = frozenset({".key", ".pem", ".p12", ".pfx"})
FORBIDDEN_KEY_NAMES = frozenset(
    {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
)
TEMPLATE_REQUIRED_FILES = frozenset(
    {
        "SKILL.md",
        "README.md",
        "config/defaults.yaml",
        "reference/metrics-definition.md",
        "scripts/clean_data.py",
        "scripts/analyze.py",
        "scripts/plot.py",
        "scripts/verify_package.py",
        "templates/analysis-report.md",
        "templates/summary-template.md",
        "examples/signaldart-replay-analysis.md",
        "sample-data/demo-prompts.md",
    }
)
MANIFEST_NAME = "PACKAGE-MANIFEST.json"
MANIFEST_SCHEMA_VERSION = "1.0"
ARCHIVE_ROOT = "skills/data-analysis"
ARCHIVE_ALIASES = {"skill.md": "SKILL.md"}
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
ZIP_FILE_MODE = 0o100644 << 16
AUTHORITATIVE_GIT_PATHS = (
    Path("src/signaldart"),
    Path("scripts/run_agent.py"),
    Path("assets"),
    Path("references"),
    Path("config/watchlist.csv"),
    Path("requirements.txt"),
    Path("pyproject.toml"),
)


class PackageBuildError(ValueError):
    """Raised when a standalone Skill cannot be built safely."""


@dataclass(frozen=True)
class BuildRequest:
    """Inputs used to stage one standalone SignalDART Skill tree."""

    repo_root: Path
    template_root: Path
    case_root: Path
    output_zip: Path
    case_id: str
    expected_documents: tuple[str, ...]
    overwrite: bool = False


def validate_template(template_root: Path) -> None:
    """Require the exact source-controlled Timely template inventory."""
    actual = {
        path.relative_to(template_root).as_posix()
        for path in template_root.rglob("*")
        if path.is_file()
    }
    if "skill.md" in actual:
        raise PackageBuildError("skill.md must be generated from SKILL.md")
    if actual != TEMPLATE_REQUIRED_FILES:
        raise PackageBuildError(
            f"template inventory mismatch: {sorted(actual)}"
        )


def sha256_file(path: Path) -> str:
    """Return the SHA-256 checksum for the contents of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def assert_safe_relative_path(path: Path) -> None:
    """Raise when a path is unsuitable for a standalone Skill package."""
    if path.is_absolute() or path.anchor or ".." in path.parts:
        raise PackageBuildError(f"unsafe relative path: {path}")
    name = path.name.casefold()
    if (
        FORBIDDEN_PARTS.intersection(part.casefold() for part in path.parts)
        or path.suffix.casefold() == ".pyc"
        or name.startswith(".env")
        or "credential" in name
        or ("private" in name and "key" in name)
        or name in FORBIDDEN_KEY_NAMES
        or path.suffix.casefold() in FORBIDDEN_KEY_SUFFIXES
    ):
        raise PackageBuildError(f"forbidden package path: {path}")


def _assert_no_symlink_ancestors(path: Path, *, label: str) -> None:
    absolute_path = path.absolute()
    for candidate in (absolute_path, *absolute_path.parents):
        if candidate.is_symlink():
            raise PackageBuildError(
                f"symlink {label} path is forbidden: {candidate}"
            )


def _assert_authoritative_inputs_match_head(request: BuildRequest) -> None:
    """Reject package inputs that cannot be attributed to ``HEAD``."""
    repo_root = request.repo_root.resolve()
    try:
        template_relative = request.template_root.resolve().relative_to(
            repo_root
        )
    except ValueError as error:
        raise PackageBuildError(
            "template root must be inside the repository"
        ) from error
    paths = (*AUTHORITATIVE_GIT_PATHS, template_relative)
    try:
        result = subprocess.run(
            [
                "git",
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                "--",
                *(path.as_posix() for path in paths),
            ],
            cwd=repo_root,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise PackageBuildError(
            "could not verify authoritative package inputs against HEAD"
        ) from error
    if result.stdout:
        raise PackageBuildError(
            "authoritative package inputs differ from HEAD"
        )


def collect_source_files(repo_root: Path) -> tuple[Path, ...]:
    """Collect the deterministic set of source files used by the Skill."""
    _assert_no_symlink_ancestors(repo_root, label="repository root")
    candidates = [
        *sorted((repo_root / "src" / "signaldart").glob("*.py")),
        repo_root / "scripts" / "run_agent.py",
        *sorted((repo_root / "assets").glob("*")),
        *sorted((repo_root / "references").glob("*")),
    ]
    for path in candidates:
        if path.is_symlink():
            raise PackageBuildError(f"symlink package path: {path}")
    files = tuple(path for path in candidates if path.is_file())
    if not files:
        raise PackageBuildError("source inventory is empty")
    for path in files:
        assert_safe_relative_path(path.relative_to(repo_root))
    return files


def _copy_regular_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise PackageBuildError(f"unsafe source file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def _copy_tree_allowlisted(source_root: Path, destination_root: Path) -> None:
    for relative in sorted(TEMPLATE_REQUIRED_FILES):
        assert_safe_relative_path(Path(relative))
        _copy_regular_file(source_root / relative, destination_root / relative)


def _copy_authoritative_source(repo_root: Path, skill_root: Path) -> int:
    source_files = collect_source_files(repo_root)
    for source in source_files:
        relative = source.relative_to(repo_root)
        _copy_regular_file(source, skill_root / relative)
    return len(source_files)


def _copy_private_case(case_root: Path, skill_root: Path, case_id: str) -> None:
    case_relative = Path(case_id)
    if len(case_relative.parts) != 1:
        raise PackageBuildError(f"case_id must be one path component: {case_id}")
    assert_safe_relative_path(case_relative)
    if case_root.is_symlink() or not case_root.is_dir():
        raise PackageBuildError(f"unsafe case directory: {case_root}")

    files: list[tuple[Path, Path]] = []
    for source in sorted(case_root.rglob("*")):
        relative = source.relative_to(case_root)
        assert_safe_relative_path(relative)
        if source.is_symlink():
            raise PackageBuildError(f"symlink package path: {source}")
        if source.is_file():
            files.append((source, relative))
        elif not source.is_dir():
            raise PackageBuildError(f"unsafe case path: {source}")

    destination_root = skill_root / "replay" / "cases" / case_id
    for source, relative in files:
        _copy_regular_file(source, destination_root / relative)


def _source_revision(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise PackageBuildError(
            "could not determine repository source revision"
        ) from error
    revision = result.stdout.strip()
    if len(revision) != 40 or any(
        character not in "0123456789abcdef" for character in revision
    ):
        raise PackageBuildError("repository source revision is invalid")
    return revision


def _regular_file_inventory(root: Path) -> dict[str, Path]:
    inventory: dict[str, Path] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise PackageBuildError(f"symlink package path: {path}")
        if path.is_file():
            relative = path.relative_to(root)
            assert_safe_relative_path(relative)
            inventory[relative.as_posix()] = path
        elif not path.is_dir():
            raise PackageBuildError(f"unsafe package path: {path}")
    return inventory


def _write_package_manifest(
    request: BuildRequest, skill_root: Path, source_file_count: int
) -> dict[str, object]:
    source_files = {
        path.relative_to(request.repo_root).as_posix(): sha256_file(path)
        for path in collect_source_files(request.repo_root)
    }
    package_files = {
        relative: sha256_file(path)
        for relative, path in _regular_file_inventory(skill_root).items()
        if relative != MANIFEST_NAME
    }
    manifest: dict[str, object] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "case_id": request.case_id,
        "expected_documents": list(request.expected_documents),
        "source_revision": _source_revision(request.repo_root),
        "source_files": source_files,
        "package_files": package_files,
        "archive_aliases": ARCHIVE_ALIASES,
    }
    (skill_root / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {**manifest, "source_file_count": source_file_count}


def stage_skill_tree(
    request: BuildRequest, skill_root: Path
) -> dict[str, object]:
    """Copy the approved inputs into one canonical on-disk Skill tree."""
    _assert_no_symlink_ancestors(request.repo_root, label="repository root")
    _assert_no_symlink_ancestors(request.template_root, label="template root")
    _assert_no_symlink_ancestors(request.case_root, label="case root")
    _assert_no_symlink_ancestors(skill_root, label="staging root")
    _assert_authoritative_inputs_match_head(request)
    if skill_root.exists() and (
        skill_root.is_symlink()
        or not skill_root.is_dir()
        or any(skill_root.iterdir())
    ):
        raise PackageBuildError("staging root must be empty real directory")
    validate_template(request.template_root)
    _copy_tree_allowlisted(request.template_root, skill_root)
    source_file_count = _copy_authoritative_source(request.repo_root, skill_root)
    _copy_private_case(request.case_root, skill_root, request.case_id)
    _copy_regular_file(
        request.repo_root / "config" / "watchlist.csv",
        skill_root / "config" / "watchlist.csv",
    )
    _copy_regular_file(
        request.repo_root / "requirements.txt",
        skill_root / "requirements.txt",
    )
    _copy_regular_file(
        request.repo_root / "pyproject.toml",
        skill_root / "pyproject.toml",
    )
    return _write_package_manifest(request, skill_root, source_file_count)


def _load_manifest(skill_root: Path) -> dict[str, Any]:
    manifest_path = skill_root / MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PackageBuildError(f"{MANIFEST_NAME} is missing or unsafe")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PackageBuildError(f"{MANIFEST_NAME} is invalid") from error
    if not isinstance(manifest, dict):
        raise PackageBuildError(f"{MANIFEST_NAME} must be a JSON object")
    required_keys = {
        "schema_version",
        "case_id",
        "expected_documents",
        "source_revision",
        "source_files",
        "package_files",
        "archive_aliases",
    }
    if set(manifest) != required_keys:
        raise PackageBuildError("package manifest fields mismatch")
    return manifest


def _require_hash_mapping(value: object, *, label: str) -> dict[str, str]:
    if not isinstance(value, dict) or any(
        not isinstance(relative, str)
        or not isinstance(checksum, str)
        or len(checksum) != 64
        or any(character not in "0123456789abcdef" for character in checksum)
        for relative, checksum in value.items()
    ):
        raise PackageBuildError(f"{label} must map paths to SHA-256 hashes")
    result = dict(value)
    for relative in result:
        assert_safe_relative_path(Path(relative))
        if Path(relative).as_posix() != relative:
            raise PackageBuildError(f"{label} path is not canonical: {relative}")
    return result


def _verify_manifest_contract(
    request: BuildRequest,
    skill_root: Path,
    manifest: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    if manifest["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise PackageBuildError("package manifest schema version mismatch")
    if manifest["case_id"] != request.case_id:
        raise PackageBuildError("package manifest case ID mismatch")
    if manifest["expected_documents"] != list(request.expected_documents):
        raise PackageBuildError("package manifest expected documents mismatch")
    if manifest["source_revision"] != _source_revision(request.repo_root):
        raise PackageBuildError("package manifest source revision mismatch")
    if manifest["archive_aliases"] != ARCHIVE_ALIASES:
        raise PackageBuildError(
            "package manifest must declare skill.md -> SKILL.md archive alias"
        )

    source_hashes = _require_hash_mapping(
        manifest["source_files"], label="source_files"
    )
    package_hashes = _require_hash_mapping(
        manifest["package_files"], label="package_files"
    )
    authoritative = {
        path.relative_to(request.repo_root).as_posix(): path
        for path in collect_source_files(request.repo_root)
    }
    if set(source_hashes) != set(authoritative):
        raise PackageBuildError("source_files inventory mismatch")

    inventory = _regular_file_inventory(skill_root)
    inventory.pop(MANIFEST_NAME, None)
    if set(package_hashes) != set(inventory):
        raise PackageBuildError("unlisted or missing package files")

    for relative, path in inventory.items():
        actual = sha256_file(path)
        if actual != package_hashes[relative]:
            raise PackageBuildError(f"package file hash mismatch: {relative}")
    for relative, source in authoritative.items():
        actual = sha256_file(source)
        if actual != source_hashes[relative]:
            raise PackageBuildError(f"repository source hash mismatch: {relative}")
        if package_hashes.get(relative) != actual:
            raise PackageBuildError(f"staged source hash mismatch: {relative}")

    canonical = skill_root / ARCHIVE_ALIASES["skill.md"]
    if canonical.is_symlink() or not canonical.is_file():
        raise PackageBuildError("SKILL.md archive alias target is missing")
    if any(relative.casefold() == "skill.md" and relative != "SKILL.md"
           for relative in inventory):
        raise PackageBuildError("skill.md must exist only as an archive alias")
    return source_hashes, package_hashes


def _verify_offline_configuration(skill_root: Path) -> None:
    try:
        settings = yaml.safe_load(
            (skill_root / "config" / "defaults.yaml").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise PackageBuildError("offline configuration is invalid") from error
    if not isinstance(settings, dict):
        raise PackageBuildError("offline configuration must be a mapping")
    document_ai = settings.get("document_ai")
    solar = settings.get("solar")
    if (
        not isinstance(document_ai, dict)
        or document_ai.get("mode") != "offline"
        or not isinstance(solar, dict)
        or solar.get("mode") != "offline"
    ):
        raise PackageBuildError(
            "Document AI and Solar configuration must be offline"
        )


def _verify_expected_documents(
    request: BuildRequest, skill_root: Path
) -> None:
    documents_root = (
        skill_root
        / "replay"
        / "cases"
        / request.case_id
        / "documents"
    )
    if not documents_root.exists():
        if request.expected_documents:
            raise PackageBuildError(
                "approved Replay document inventory mismatch"
            )
        return
    if documents_root.is_symlink() or not documents_root.is_dir():
        raise PackageBuildError("approved Replay document inventory mismatch")
    entries = list(documents_root.iterdir())
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        raise PackageBuildError("approved Replay document inventory mismatch")
    actual = sorted(entry.name for entry in entries)
    if actual != sorted(request.expected_documents):
        raise PackageBuildError("approved Replay document inventory mismatch")


def _verify_runtime_contract(
    request: BuildRequest, skill_root: Path
) -> tuple[int, int]:
    try:
        from signaldart.config import load_watchlist
        from signaldart.replay_loader import load_replay_case

        watchlist = load_watchlist(
            skill_root / "config" / "watchlist.csv",
            required_active_count=8,
        )
        cases_root = skill_root / "replay" / "cases"
        t1 = load_replay_case(cases_root, request.case_id, "T1")
        t2 = load_replay_case(cases_root, request.case_id, "T2")
    except Exception as error:
        raise PackageBuildError(
            f"packaged runtime validation failed: {error}"
        ) from error
    if len(watchlist) != 8:
        raise PackageBuildError("active company count must be exactly 8")
    return (
        len(t1.stage.visible_submission_ids),
        len(t2.stage.visible_submission_ids),
    )


def verify_staged_tree(
    request: BuildRequest, skill_root: Path
) -> dict[str, object]:
    """Verify one staged Skill against its manifest and repository inputs."""
    _assert_no_symlink_ancestors(skill_root, label="staging root")
    if skill_root.is_symlink() or not skill_root.is_dir():
        raise PackageBuildError("staging root must be one real directory")
    manifest = _load_manifest(skill_root)
    source_hashes, package_hashes = _verify_manifest_contract(
        request, skill_root, manifest
    )
    _verify_offline_configuration(skill_root)
    _verify_expected_documents(request, skill_root)
    t1_count, t2_count = _verify_runtime_contract(request, skill_root)
    return {
        **manifest,
        "source_file_count": len(source_hashes),
        "package_file_count": len(package_hashes),
        "active_company_count": 8,
        "t1_submission_count": t1_count,
        "t2_submission_count": t2_count,
    }


class _Utf8ZipInfo(zipfile.ZipInfo):
    def _encodeFilenameFlags(self) -> tuple[bytes, int]:
        return self.filename.encode("utf-8"), self.flag_bits | 0x800


def _write_zip_entry(
    archive: zipfile.ZipFile, member_name: str, payload: bytes
) -> None:
    info = _Utf8ZipInfo(member_name, date_time=ZIP_TIMESTAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = ZIP_FILE_MODE
    archive.writestr(info, payload)


def _write_verified_archive(skill_root: Path, archive_path: Path) -> None:
    inventory = _regular_file_inventory(skill_root)
    members = [
        f"{ARCHIVE_ROOT}/{relative}" for relative in sorted(inventory)
    ]
    alias_name = f"{ARCHIVE_ROOT}/skill.md"
    with zipfile.ZipFile(
        archive_path, mode="w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for relative, member in zip(sorted(inventory), members, strict=True):
            _write_zip_entry(archive, member, inventory[relative].read_bytes())
        _write_zip_entry(
            archive,
            alias_name,
            (skill_root / ARCHIVE_ALIASES["skill.md"]).read_bytes(),
        )

    expected_members = [*members, alias_name]
    canonical_name = f"{ARCHIVE_ROOT}/SKILL.md"
    with zipfile.ZipFile(archive_path, mode="r") as archive:
        if archive.namelist() != expected_members:
            raise PackageBuildError("deterministic ZIP member inventory mismatch")
        if canonical_name not in archive.namelist() or alias_name not in archive.namelist():
            raise PackageBuildError("case-distinct Skill aliases are missing")
        if archive.read(canonical_name) != archive.read(alias_name):
            raise PackageBuildError("case-distinct Skill aliases differ")
        for info in archive.infolist():
            if (
                info.date_time != ZIP_TIMESTAMP
                or info.compress_type != zipfile.ZIP_DEFLATED
                or info.external_attr != ZIP_FILE_MODE
                or not info.flag_bits & 0x800
            ):
                raise PackageBuildError(
                    f"deterministic ZIP metadata mismatch: {info.filename}"
                )


def _publish_archive(
    temporary_archive: Path,
    output_zip: Path,
    *,
    overwrite: bool,
) -> None:
    if overwrite:
        os.replace(temporary_archive, output_zip)
        return
    try:
        os.link(temporary_archive, output_zip)
    except FileExistsError as error:
        raise PackageBuildError(
            f"output already exists (overwrite not authorized): {output_zip}"
        ) from error


def build_skill_zip(request: BuildRequest) -> dict[str, object]:
    """Build, verify, and atomically publish one deterministic Skill ZIP."""
    output_parent = request.output_zip.parent
    output_parent.mkdir(parents=True, exist_ok=True)
    _assert_no_symlink_ancestors(output_parent, label="output parent")
    if request.output_zip.is_symlink() or request.output_zip.is_dir():
        raise PackageBuildError("output ZIP path is unsafe")

    temporary_archive: Path | None = None
    with tempfile.TemporaryDirectory(
        prefix=".signaldart-skill-", dir=output_parent
    ) as temporary:
        skill_root = Path(temporary) / "skills" / "data-analysis"
        stage_skill_tree(request, skill_root)
        summary = verify_staged_tree(request, skill_root)
        temporary_handle = tempfile.NamedTemporaryFile(
            prefix=f".{request.output_zip.name}.",
            suffix=".tmp",
            dir=output_parent,
            delete=False,
        )
        temporary_archive = Path(temporary_handle.name)
        temporary_handle.close()
        try:
            _write_verified_archive(skill_root, temporary_archive)
            zip_sha256 = sha256_file(temporary_archive)
            _publish_archive(
                temporary_archive,
                request.output_zip,
                overwrite=request.overwrite,
            )
        finally:
            if temporary_archive is not None:
                temporary_archive.unlink(missing_ok=True)
    return {
        **summary,
        "zip_size": request.output_zip.stat().st_size,
        "zip_sha256": zip_sha256,
    }
