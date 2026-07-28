"""Fail-closed verification for the standalone SignalDART Timely Skill."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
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


def _verify_fixture(root: Path) -> int:
    documents = root / "replay" / "cases" / CASE_ID / "documents"
    document_names = frozenset(path.name for path in documents.glob("*.zip"))
    if document_names != EXPECTED_DOCUMENTS:
        raise PackageVerificationError(
            "Replay must contain exactly the five approved raw documents"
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
    return len(document_names)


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
