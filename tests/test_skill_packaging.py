from pathlib import Path

import pytest

from signaldart.skill_packaging import (
    PackageBuildError,
    assert_safe_relative_path,
    collect_source_files,
    sha256_file,
)
from signaldart import skill_packaging


ROOT = Path(__file__).resolve().parents[1]


def test_validate_template_requires_timely_contract() -> None:
    template = ROOT / "submission" / "skill-template"
    skill_packaging.validate_template(template)
    inventory = {
        path.relative_to(template).as_posix()
        for path in template.rglob("*")
        if path.is_file()
    }
    assert inventory == {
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
    assert "signaldart-cb-replay" in (
        template / "SKILL.md"
    ).read_text(encoding="utf-8")


def test_validate_template_rejects_exact_lowercase_skill_md(tmp_path: Path) -> None:
    (tmp_path / "skill.md").write_text("invalid", encoding="utf-8")

    with pytest.raises(PackageBuildError, match="skill.md"):
        skill_packaging.validate_template(tmp_path)


def test_collect_source_files_includes_latest_runtime_contracts() -> None:
    relative = {
        path.relative_to(ROOT).as_posix()
        for path in collect_source_files(ROOT)
    }
    assert "src/signaldart/document_ai.py" in relative
    assert "src/signaldart/solar.py" in relative
    assert "src/signaldart/runner.py" in relative
    assert "src/signaldart/disclosure_pipeline.py" in relative
    assert "scripts/run_agent.py" in relative
    assert all("__pycache__" not in item for item in relative)
    assert all(not item.endswith(".pyc") for item in relative)


def test_sha256_file_matches_known_bytes(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.txt"
    artifact.write_bytes(b"SignalDART\n")
    assert sha256_file(artifact) == (
        "ac0f92989824416b5bc563af10e1a00d"
        "c81c2aa83bf2e3624b5dfbec8aec9a2b"
    )


@pytest.mark.parametrize(
    "unsafe",
    [Path("../escape"), Path("/absolute"), Path("cache/__pycache__/x.pyc")],
)
def test_assert_safe_relative_path_rejects_escape_and_cache(unsafe: Path) -> None:
    with pytest.raises(PackageBuildError):
        assert_safe_relative_path(unsafe)


@pytest.mark.parametrize(
    "unsafe",
    [
        Path(".env"),
        Path("assets/.env.production"),
        Path("credentials.json"),
        Path("private_key.pem"),
        Path("assets/id_rsa"),
    ],
)
def test_assert_safe_relative_path_rejects_sensitive_files(unsafe: Path) -> None:
    with pytest.raises(PackageBuildError):
        assert_safe_relative_path(unsafe)


def test_collect_source_files_rejects_symlink_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    assets = repo_root / "assets"
    assets.mkdir(parents=True)
    linked = assets / "linked.txt"
    linked.write_text("not package content")

    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == linked or original_is_symlink(path),
    )

    with pytest.raises(PackageBuildError, match="symlink"):
        collect_source_files(repo_root)
