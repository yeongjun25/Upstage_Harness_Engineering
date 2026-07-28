"""Fail-closed verification for the standalone SignalDART Timely Skill."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import yaml


SKILL_ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "watchlist-8-correction-replay-20260728"
EXPECTED_DOCUMENTS = frozenset(
    {
        "20260526000523.zip",
        "20260602000430.zip",
        "20260619000567.zip",
        "20260623000426.zip",
        "20260629000396.zip",
    }
)
REQUIRED_FILES = (
    "PACKAGE-MANIFEST.json",
    "SKILL.md",
    "README.md",
    "requirements.txt",
    "pyproject.toml",
    "assets/analysis-findings-template.md",
    "assets/daily-review-template.md",
    "assets/deterministic-summary-template.md",
    "assets/document-extract-schema.json",
    "assets/run-log-schema.json",
    "assets/solar-summary-schema.json",
    "config/defaults.yaml",
    "config/watchlist.csv",
    "reference/metrics-definition.md",
    "references/account-mapping.yaml",
    "templates/analysis-report.md",
    "templates/summary-template.md",
    "examples/signaldart-replay-analysis.md",
    "sample-data/demo-prompts.md",
    "scripts/clean_data.py",
    "scripts/analyze.py",
    "scripts/plot.py",
    "scripts/run_agent.py",
    "scripts/verify_package.py",
    f"replay/cases/{CASE_ID}/manifest.yaml",
)
MANIFEST_SCHEMA_VERSION = "1.0"
ARCHIVE_ALIASES = {"skill.md": "SKILL.md"}
FORBIDDEN_DIRECTORIES = frozenset(
    {"state", "outputs", "__pycache__", ".pytest_cache", ".git", ".venv"}
)
TEXT_SUFFIXES = frozenset(
    {".md", ".txt", ".yaml", ".yml", ".json", ".csv", ".py", ".toml"}
)
SECRET_ASSIGNMENT = re.compile(
    r"(?im)^\s*(?:UPSTAGE_API_KEY|OPENDART_API_KEY|DART_API_KEY)"
    r"\s*=\s*[\"']?[^\"'\s#]{8,}"
)
BEARER_VALUE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b")


class PackageVerificationError(ValueError):
    """Raised when a Skill tree is unsafe or incomplete."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_manifest_path(relative: str) -> PurePosixPath:
    path = PurePosixPath(relative)
    if (
        path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or path.as_posix() != relative
    ):
        raise PackageVerificationError(
            f"manifest contains unsafe path: {relative}"
        )
    return path


def _hash_mapping(value: object, *, label: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise PackageVerificationError(f"{label} must be a hash mapping")
    hashes: dict[str, str] = {}
    for relative, checksum in value.items():
        if (
            not isinstance(relative, str)
            or not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        ):
            raise PackageVerificationError(
                f"{label} must map paths to SHA-256 hashes"
            )
        _safe_manifest_path(relative)
        hashes[relative] = checksum
    return hashes


def verify_manifest(
    root: Path,
    *,
    expected_case_id: str | None = None,
    expected_documents: frozenset[str] | None = None,
    require_archive_alias: bool = False,
) -> dict[str, Any]:
    """Verify the self-contained package inventory and archive alias contract."""
    manifest_path = root / "PACKAGE-MANIFEST.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PackageVerificationError(
            "PACKAGE-MANIFEST.json is missing or unsafe"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PackageVerificationError(
            "PACKAGE-MANIFEST.json is invalid"
        ) from error
    required_fields = {
        "schema_version",
        "case_id",
        "expected_documents",
        "source_revision",
        "source_files",
        "package_files",
        "archive_aliases",
    }
    if not isinstance(manifest, dict) or set(manifest) != required_fields:
        raise PackageVerificationError("package manifest fields mismatch")
    if manifest["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise PackageVerificationError("package manifest schema mismatch")
    if not isinstance(manifest["source_revision"], str) or not re.fullmatch(
        r"[0-9a-f]{40}", manifest["source_revision"]
    ):
        raise PackageVerificationError("package source revision is invalid")
    if expected_case_id is not None and manifest["case_id"] != expected_case_id:
        raise PackageVerificationError("package case ID mismatch")
    documents = manifest["expected_documents"]
    if (
        not isinstance(documents, list)
        or any(
            not isinstance(document, str)
            or PurePosixPath(document).name != document
            or not document.endswith(".zip")
            for document in documents
        )
        or len(documents) != len(set(documents))
    ):
        raise PackageVerificationError("package document inventory is invalid")
    if expected_documents is not None and (
        frozenset(documents) != expected_documents
        or len(documents) != len(expected_documents)
    ):
        raise PackageVerificationError("package document inventory mismatch")
    if manifest["archive_aliases"] != ARCHIVE_ALIASES:
        raise PackageVerificationError(
            "package must declare skill.md -> SKILL.md archive alias"
        )

    source_hashes = _hash_mapping(
        manifest["source_files"], label="source_files"
    )
    package_hashes = _hash_mapping(
        manifest["package_files"], label="package_files"
    )
    if not set(source_hashes).issubset(package_hashes) or any(
        package_hashes[relative] != checksum
        for relative, checksum in source_hashes.items()
    ):
        raise PackageVerificationError(
            "source_files must match packaged source hashes"
        )

    inventory: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PackageVerificationError(f"symlink is forbidden: {path}")
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            inventory[relative] = path
        elif not path.is_dir():
            raise PackageVerificationError(
                f"unsafe package path: {path.relative_to(root)}"
            )
    inventory.pop("PACKAGE-MANIFEST.json", None)

    canonical = root / ARCHIVE_ALIASES["skill.md"]
    alias = root / "skill.md"
    if canonical.is_symlink() or not canonical.is_file():
        raise PackageVerificationError("SKILL.md alias target is missing")
    try:
        collapsed_alias = alias.is_file() and alias.samefile(canonical)
    except OSError:
        collapsed_alias = False
    if (
        require_archive_alias
        and "skill.md" not in inventory
        and not collapsed_alias
    ):
        raise PackageVerificationError("skill.md archive alias is missing")
    if alias.is_file() and alias.read_bytes() != canonical.read_bytes():
        raise PackageVerificationError("skill.md archive alias differs")
    if "skill.md" in inventory:
        if collapsed_alias and "SKILL.md" not in inventory:
            inventory["SKILL.md"] = inventory.pop("skill.md")
        else:
            inventory.pop("skill.md")
    if set(inventory) != set(package_hashes):
        raise PackageVerificationError("unlisted or missing package files")
    for relative, expected_hash in package_hashes.items():
        if _sha256_file(inventory[relative]) != expected_hash:
            raise PackageVerificationError(
                f"package file hash mismatch: {relative}"
            )
    return manifest


def _require_regular_files(root: Path) -> None:
    missing = [
        relative
        for relative in REQUIRED_FILES
        if not (root / relative).is_file() or (root / relative).is_symlink()
    ]
    if missing:
        raise PackageVerificationError(
            "required files missing or unsafe: " + ", ".join(missing)
        )


def _parse_skill_frontmatter(root: Path) -> None:
    text = (root / "SKILL.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise PackageVerificationError("SKILL.md frontmatter is missing")
    try:
        closing = lines.index("---", 1)
        metadata = yaml.safe_load("\n".join(lines[1:closing]))
    except (ValueError, yaml.YAMLError) as error:
        raise PackageVerificationError("SKILL.md frontmatter is invalid") from error
    if not isinstance(metadata, dict):
        raise PackageVerificationError("SKILL.md frontmatter must be a mapping")
    if metadata.get("name") != "signaldart-cb-replay":
        raise PackageVerificationError("SKILL.md name is unexpected")
    description = metadata.get("description")
    if not isinstance(description, str) or not description.strip():
        raise PackageVerificationError("SKILL.md description is missing")


def _require_offline_config(root: Path) -> None:
    try:
        settings = yaml.safe_load(
            (root / "config" / "defaults.yaml").read_text(encoding="utf-8")
        )
    except yaml.YAMLError as error:
        raise PackageVerificationError("defaults.yaml is invalid") from error
    if not isinstance(settings, dict):
        raise PackageVerificationError("defaults.yaml must be a mapping")
    document_ai = settings.get("document_ai")
    solar = settings.get("solar")
    if (
        not isinstance(document_ai, dict)
        or document_ai.get("mode") != "offline"
        or not isinstance(solar, dict)
        or solar.get("mode") != "offline"
    ):
        raise PackageVerificationError(
            "Document AI and Solar modes must both be offline"
        )


def _check_tree_safety(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PackageVerificationError(f"symlink is forbidden: {path}")
        if path.is_dir() and path.name in FORBIDDEN_DIRECTORIES:
            raise PackageVerificationError(
                f"runtime directory is forbidden: {path.name}"
            )


def _scan_for_secrets(root: Path) -> None:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        lowered = path.name.lower()
        if (
            lowered == ".env"
            or lowered.startswith(".env.")
            or lowered == "credentials.json"
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
        ):
            raise PackageVerificationError(
                f"secret-bearing or environment file is forbidden: {path.name}"
            )
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise PackageVerificationError(
                f"text file is not UTF-8: {path.relative_to(root)}"
            ) from error
        if SECRET_ASSIGNMENT.search(text) or BEARER_VALUE.search(text):
            raise PackageVerificationError(
                f"possible secret value found: {path.relative_to(root)}"
            )


def verify_document_inventory(
    root: Path,
    case_id: str,
    expected_documents: frozenset[str],
) -> int:
    """Require exactly the approved direct document files."""
    documents = root / "replay" / "cases" / case_id / "documents"
    if documents.is_symlink() or not documents.is_dir():
        raise PackageVerificationError(
            "Replay must contain exactly the approved raw documents"
        )
    entries = list(documents.iterdir())
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        raise PackageVerificationError(
            "Replay must contain exactly the approved raw documents"
        )
    document_names = frozenset(entry.name for entry in entries)
    if (
        document_names != expected_documents
        or len(entries) != len(expected_documents)
    ):
        raise PackageVerificationError(
            "Replay must contain exactly the approved raw documents"
        )
    return len(document_names)


def _verify_fixture(root: Path) -> int:
    raw_document_count = verify_document_inventory(
        root,
        CASE_ID,
        EXPECTED_DOCUMENTS,
    )

    source_root = root / "src"
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))
    try:
        from signaldart.replay_loader import load_replay_case

        t1 = load_replay_case(root / "replay" / "cases", CASE_ID, "T1")
        t2 = load_replay_case(root / "replay" / "cases", CASE_ID, "T2")
    except Exception as error:
        raise PackageVerificationError(
            f"fixture checksum or loader validation failed: {error}"
        ) from error
    if len(t1.stage.visible_submission_ids) != 1:
        raise PackageVerificationError("T1 must expose one submission")
    if frozenset(t2.stage.visible_submission_ids) != frozenset(
        name.removesuffix(".zip") for name in EXPECTED_DOCUMENTS
    ):
        raise PackageVerificationError("T2 must expose the five approved submissions")
    return raw_document_count


def _require_license_gate(root: Path) -> None:
    sources = (
        root / "references" / "sources-and-licenses.md"
    ).read_text(encoding="utf-8")
    if "license_review_required" not in sources:
        raise PackageVerificationError("license review status is missing")


def verify(root: Path = SKILL_ROOT) -> dict[str, Any]:
    """Verify one Skill directory and return its fixed safety summary."""

    resolved = root.resolve(strict=True)
    if not resolved.is_dir() or resolved.is_symlink():
        raise PackageVerificationError("Skill root must be one real directory")
    _require_regular_files(resolved)
    manifest = verify_manifest(
        resolved,
        expected_case_id=CASE_ID,
        expected_documents=EXPECTED_DOCUMENTS,
        require_archive_alias=True,
    )
    _parse_skill_frontmatter(resolved)
    _require_offline_config(resolved)
    _check_tree_safety(resolved)
    _scan_for_secrets(resolved)
    raw_document_count = _verify_fixture(resolved)
    _require_license_gate(resolved)
    return {
        "required_files": "pass",
        "secret_scan": "pass",
        "fixture_checksums": "pass",
        "raw_document_count": raw_document_count,
        "license_review_status": "required",
        "source_revision": manifest["source_revision"],
        "manifest_hashes": "pass",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify the standalone SignalDART Timely Skill package"
    )
    parser.add_argument("--root", type=Path, default=SKILL_ROOT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        result = verify(args.root)
    except SystemExit as error:
        return int(error.code)
    except (OSError, PackageVerificationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
