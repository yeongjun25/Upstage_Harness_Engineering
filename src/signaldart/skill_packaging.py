"""Source inventory helpers for building the standalone SignalDART Skill."""

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path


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


def _write_package_manifest(
    request: BuildRequest, skill_root: Path, source_file_count: int
) -> dict[str, object]:
    summary: dict[str, object] = {
        "case_id": request.case_id,
        "expected_documents": list(request.expected_documents),
        "source_file_count": source_file_count,
    }
    (skill_root / "PACKAGE-MANIFEST.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def stage_skill_tree(
    request: BuildRequest, skill_root: Path
) -> dict[str, object]:
    """Copy the approved inputs into one canonical on-disk Skill tree."""
    _assert_no_symlink_ancestors(request.repo_root, label="repository root")
    _assert_no_symlink_ancestors(request.template_root, label="template root")
    _assert_no_symlink_ancestors(request.case_root, label="case root")
    _assert_no_symlink_ancestors(skill_root, label="staging root")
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
