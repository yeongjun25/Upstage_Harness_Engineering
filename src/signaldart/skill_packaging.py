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


class PackageBuildError(ValueError):
    """Raised when a standalone Skill cannot be built safely."""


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
    if FORBIDDEN_PARTS.intersection(path.parts) or path.suffix == ".pyc":
        raise PackageBuildError(f"forbidden package path: {path}")


def collect_source_files(repo_root: Path) -> tuple[Path, ...]:
    """Collect the deterministic set of source files used by the Skill."""
    candidates = [
        *sorted((repo_root / "src" / "signaldart").glob("*.py")),
        repo_root / "scripts" / "run_agent.py",
        *sorted((repo_root / "assets").glob("*")),
        *sorted((repo_root / "references").glob("*")),
    ]
    files = tuple(path for path in candidates if path.is_file())
    if not files:
        raise PackageBuildError("source inventory is empty")
    for path in files:
        assert_safe_relative_path(path.relative_to(repo_root))
    return files
