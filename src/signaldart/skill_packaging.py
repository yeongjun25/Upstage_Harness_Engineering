"""Source inventory helpers for building the standalone SignalDART Skill."""

import hashlib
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
FORBIDDEN_KEY_NAMES = frozenset({"id_rsa"})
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
        FORBIDDEN_PARTS.intersection(path.parts)
        or path.suffix.casefold() == ".pyc"
        or name.startswith(".env")
        or "credential" in name
        or ("private" in name and "key" in name)
        or name in FORBIDDEN_KEY_NAMES
        or path.suffix.casefold() in FORBIDDEN_KEY_SUFFIXES
    ):
        raise PackageBuildError(f"forbidden package path: {path}")


def collect_source_files(repo_root: Path) -> tuple[Path, ...]:
    """Collect the deterministic set of source files used by the Skill."""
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
