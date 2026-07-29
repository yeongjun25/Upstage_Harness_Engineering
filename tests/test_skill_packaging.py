import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import zipfile

import pytest

from signaldart.skill_packaging import (
    BuildRequest,
    PackageBuildError,
    assert_safe_relative_path,
    build_skill_zip,
    collect_source_files,
    sha256_file,
    stage_skill_tree,
    verify_staged_tree,
)
from signaldart import skill_packaging


ROOT = Path(__file__).resolve().parents[1]


def _synthetic_request(
    tmp_path: Path,
    output_name: str,
    *,
    overwrite: bool = False,
) -> BuildRequest:
    return BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=ROOT / "tests" / "fixtures" / "replay_loader_case",
        output_zip=tmp_path / output_name,
        case_id="replay_loader_case",
        expected_documents=(),
        overwrite=overwrite,
    )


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


def test_timely_demo_requires_one_shot_downloadable_archive() -> None:
    template = ROOT / "submission" / "skill-template"
    prompt = (template / "sample-data" / "demo-prompts.md").read_text(
        encoding="utf-8"
    )
    skill = (template / "SKILL.md").read_text(encoding="utf-8")
    readme = (template / "README.md").read_text(encoding="utf-8")
    archive_name = "SignalDART_Timely_demo_result.zip"
    analysis_commands = [
        line.strip()
        for line in prompt.splitlines()
        if line.strip().startswith("python scripts/analyze.py")
    ]

    assert analysis_commands == [
        "python scripts/analyze.py --stage T1 --reset-state",
        "python scripts/analyze.py --stage T2",
        "python scripts/analyze.py --stage T2",
    ]
    assert prompt.count("--reset-state") == 1
    assert all(
        filename in prompt
        for filename in (
            "daily_review.md",
            "analysis_findings.md",
            "portfolio_summary.csv",
            "signals.csv",
            "evidence.csv",
            "run_log.json",
        )
    )
    assert all(archive_name in document for document in (prompt, skill, readme))
    assert "첨부파일" in prompt
    assert "경로만" in prompt
    assert "다시 실행하지" in prompt
    assert "T1, T2-first, T2-rerun" in prompt
    assert "첨부 기능을 사용할 수 없다면" in prompt
    assert "제공했다고 꾸며내지" in prompt
    assert "다운로드 가능한" in skill
    assert "다운로드 가능한" in readme
    assert "총 18개 결과 파일" in readme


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


def test_tracked_license_reference_marks_private_raw_archives_for_review() -> None:
    sources = (
        ROOT / "references" / "sources-and-licenses.md"
    ).read_text(encoding="utf-8")

    assert "license_review_required" in sources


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
        Path("assets/id_ed25519"),
        Path("assets/id_ecdsa"),
        Path("assets/id_dsa"),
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


def test_stage_skill_tree_copies_current_source_bytes(tmp_path: Path) -> None:
    case_root = ROOT / "tests" / "fixtures" / "replay_loader_case"
    request = BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=case_root,
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )
    skill_root = tmp_path / "skills" / "data-analysis"

    summary = stage_skill_tree(request, skill_root)

    assert (skill_root / "SKILL.md").is_file()
    assert "skill.md" not in {
        path.relative_to(skill_root).as_posix()
        for path in skill_root.rglob("*")
        if path.is_file()
    }
    for relative in (
        "src/signaldart/document_ai.py",
        "src/signaldart/solar.py",
        "src/signaldart/runner.py",
        "scripts/run_agent.py",
    ):
        assert (skill_root / relative).read_bytes() == (
            ROOT / relative
        ).read_bytes()
    assert summary["source_file_count"] > 20


def test_stage_skill_tree_rejects_dirty_authoritative_tracked_input(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--no-hardlinks",
            str(ROOT),
            str(repo_root),
        ],
        check=True,
    )
    dirty_source = repo_root / "src" / "signaldart" / "runner.py"
    dirty_source.write_text(
        dirty_source.read_text(encoding="utf-8") + "\n# dirty source\n",
        encoding="utf-8",
    )
    request = BuildRequest(
        repo_root=repo_root,
        template_root=repo_root / "submission" / "skill-template",
        case_root=repo_root / "tests" / "fixtures" / "replay_loader_case",
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )

    with pytest.raises(
        PackageBuildError,
        match="authoritative package inputs differ from HEAD",
    ):
        stage_skill_tree(
            request,
            tmp_path / "skills" / "data-analysis",
        )


def test_build_skill_zip_is_deterministic(tmp_path: Path) -> None:
    request_one = _synthetic_request(tmp_path, "one.zip")
    request_two = _synthetic_request(tmp_path, "two.zip")

    first = build_skill_zip(request_one)
    second = build_skill_zip(request_two)

    assert sha256_file(request_one.output_zip) == sha256_file(
        request_two.output_zip
    )
    assert first["zip_sha256"] == second["zip_sha256"]
    assert first["zip_size"] == request_one.output_zip.stat().st_size
    assert second["zip_size"] == request_two.output_zip.stat().st_size


def test_build_skill_zip_preserves_existing_output_without_overwrite(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    request.output_zip.write_bytes(b"existing archive")

    with pytest.raises(PackageBuildError, match="output already exists"):
        build_skill_zip(request)

    assert request.output_zip.read_bytes() == b"existing archive"


def test_build_skill_zip_overwrites_only_when_authorized(tmp_path: Path) -> None:
    request = _synthetic_request(tmp_path, "skill.zip", overwrite=True)
    request.output_zip.write_bytes(b"existing archive")

    summary = build_skill_zip(request)

    assert request.output_zip.read_bytes() != b"existing archive"
    assert summary["zip_size"] == request.output_zip.stat().st_size


def test_build_skill_zip_loses_publication_race_without_clobbering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    original_link = os.link

    def racing_link(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        *args: object,
        **kwargs: object,
    ) -> None:
        Path(destination).write_bytes(b"racing publisher")
        original_link(source, destination, *args, **kwargs)

    monkeypatch.setattr(skill_packaging.os, "link", racing_link)

    with pytest.raises(PackageBuildError, match="output already exists"):
        build_skill_zip(request)

    assert request.output_zip.read_bytes() == b"racing publisher"


def test_build_skill_zip_writes_manifested_case_distinct_alias(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")

    build_skill_zip(request)

    with zipfile.ZipFile(request.output_zip) as archive:
        canonical = "skills/data-analysis/SKILL.md"
        alias = "skills/data-analysis/skill.md"
        assert canonical in archive.namelist()
        assert alias in archive.namelist()
        assert archive.read(canonical) == archive.read(alias)
        manifest = json.loads(
            archive.read(
                "skills/data-analysis/PACKAGE-MANIFEST.json"
            ).decode("utf-8")
        )
        assert manifest["archive_aliases"] == {"skill.md": "SKILL.md"}
        for info in archive.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.compress_type == zipfile.ZIP_DEFLATED
            assert info.external_attr == 0o100644 << 16
            assert info.flag_bits & 0x800


def test_verify_staged_tree_rejects_changed_runtime(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    target = skill_root / "src" / "signaldart" / "solar.py"
    target.write_text("# tampered\n", encoding="utf-8")

    with pytest.raises(PackageBuildError, match="hash mismatch"):
        verify_staged_tree(request, skill_root)


@pytest.mark.parametrize(
    "extra_document",
    (
        Path("unapproved.pdf"),
        Path("foo.ZIP"),
        Path("nested") / "unapproved.zip",
    ),
)
def test_verify_staged_tree_rejects_any_extra_document_entry(
    tmp_path: Path,
    extra_document: Path,
) -> None:
    case_root = tmp_path / "case"
    shutil.copytree(
        ROOT / "tests" / "fixtures" / "replay_loader_case",
        case_root,
    )
    extra = case_root / "documents" / extra_document
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(b"unapproved")
    request = BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=case_root,
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)

    with pytest.raises(
        PackageBuildError,
        match="approved Replay document inventory mismatch",
    ):
        verify_staged_tree(request, skill_root)


@pytest.mark.parametrize(
    "extra_document",
    (
        Path("unapproved.pdf"),
        Path("foo.ZIP"),
        Path("nested") / "unapproved.zip",
    ),
)
def test_packaged_verifier_rejects_any_extra_document_entry(
    tmp_path: Path,
    extra_document: Path,
) -> None:
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )
    case_id = verifier["CASE_ID"]
    expected_documents = verifier["EXPECTED_DOCUMENTS"]
    documents = tmp_path / "replay" / "cases" / case_id / "documents"
    documents.mkdir(parents=True)
    for document in expected_documents:
        (documents / document).write_bytes(b"approved")
    extra = documents / extra_document
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(b"unapproved")

    with pytest.raises(
        verifier["PackageVerificationError"],
        match="exactly the approved raw documents",
    ):
        verifier["verify_document_inventory"](
            tmp_path,
            case_id,
            expected_documents,
        )


def test_packaged_verifier_rejects_manifested_file_tamper(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )
    verify_manifest = verifier["verify_manifest"]
    verification_error = verifier["PackageVerificationError"]
    (skill_root / "README.md").write_text("# tampered\n", encoding="utf-8")

    with pytest.raises(verification_error, match="hash mismatch"):
        verify_manifest(skill_root)


def test_packaged_verifier_rejects_malformed_document_inventory(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )
    verify_manifest = verifier["verify_manifest"]
    verification_error = verifier["PackageVerificationError"]
    manifest_path = skill_root / "PACKAGE-MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["expected_documents"] = [{}]
    manifest_path.write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    with pytest.raises(verification_error, match="document inventory"):
        verify_manifest(skill_root, expected_documents=frozenset())


def test_packaged_verifier_requires_archive_alias_for_extracted_tree(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )
    verify_manifest = verifier["verify_manifest"]
    verification_error = verifier["PackageVerificationError"]
    if (skill_root / "skill.md").is_file():
        pytest.skip("filesystem collapses case-distinct aliases")

    with pytest.raises(verification_error, match="archive alias is missing"):
        verify_manifest(skill_root, require_archive_alias=True)


def test_packaged_verifier_accepts_case_insensitive_alias_collapse(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    inventory = {
        path.relative_to(skill_root).as_posix()
        for path in skill_root.rglob("*")
        if path.is_file()
    }
    if (
        "skill.md" in inventory
        or not (skill_root / "skill.md").is_file()
    ):
        pytest.skip("filesystem preserves case-distinct aliases")
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )

    verifier["verify_manifest"](skill_root, require_archive_alias=True)


def test_packaged_verifier_accepts_built_zip_after_extraction(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    build_skill_zip(request)
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(request.output_zip) as archive:
        archive.extractall(extracted)
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )

    verifier["verify_manifest"](
        extracted / "skills" / "data-analysis",
        require_archive_alias=True,
    )


def test_packaged_verifier_normalizes_lowercase_alias_collapse(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    canonical = skill_root / "SKILL.md"
    temporary = skill_root / "skill-name.tmp"
    canonical.rename(temporary)
    temporary.rename(skill_root / "skill.md")
    inventory = {
        path.relative_to(skill_root).as_posix()
        for path in skill_root.rglob("*")
        if path.is_file()
    }
    if "skill.md" not in inventory or (skill_root / "SKILL.md").is_file() is False:
        pytest.skip("filesystem does not expose a lowercase alias collapse")
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )

    verifier["verify_manifest"](skill_root, require_archive_alias=True)


def test_packaged_verifier_rejects_non_string_source_revision(
    tmp_path: Path,
) -> None:
    request = _synthetic_request(tmp_path, "skill.zip")
    skill_root = tmp_path / "staged"
    stage_skill_tree(request, skill_root)
    verifier = runpy.run_path(
        str(
            ROOT
            / "submission"
            / "skill-template"
            / "scripts"
            / "verify_package.py"
        )
    )
    verify_manifest = verifier["verify_manifest"]
    verification_error = verifier["PackageVerificationError"]
    manifest_path = skill_root / "PACKAGE-MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_revision"] = int("1" * 40)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(verification_error, match="source revision"):
        verify_manifest(skill_root)


def test_stage_skill_tree_rejects_case_insensitive_forbidden_paths(
    tmp_path: Path,
) -> None:
    case_root = tmp_path / "case"
    forbidden = case_root / "STATE" / "private.json"
    forbidden.parent.mkdir(parents=True)
    forbidden.write_text("not package content", encoding="utf-8")
    request = BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=case_root,
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )

    with pytest.raises(PackageBuildError, match="forbidden package path"):
        stage_skill_tree(request, tmp_path / "skills" / "data-analysis")


def test_stage_skill_tree_rejects_existing_staging_files(tmp_path: Path) -> None:
    skill_root = tmp_path / "skills" / "data-analysis"
    skill_root.mkdir(parents=True)
    (skill_root / "skill.md").write_text("stale alias", encoding="utf-8")
    request = BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=ROOT / "tests" / "fixtures" / "replay_loader_case",
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )

    with pytest.raises(PackageBuildError, match="staging root must be empty"):
        stage_skill_tree(request, skill_root)


@pytest.mark.parametrize(
    "symlinked_root",
    ("template", "repository", "case", "staging_ancestor"),
)
def test_stage_skill_tree_rejects_symlinked_roots_and_ancestors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    symlinked_root: str,
) -> None:
    skill_root = tmp_path / "skills" / "data-analysis"
    case_root = ROOT / "tests" / "fixtures" / "replay_loader_case"
    request = BuildRequest(
        repo_root=ROOT,
        template_root=ROOT / "submission" / "skill-template",
        case_root=case_root,
        output_zip=tmp_path / "skill.zip",
        case_id="replay_loader_case",
        expected_documents=(),
    )
    symlinked_path = {
        "template": request.template_root,
        "repository": request.repo_root,
        "case": request.case_root,
        "staging_ancestor": skill_root.parent,
    }[symlinked_root]
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == symlinked_path or original_is_symlink(path),
    )

    with pytest.raises(PackageBuildError, match="symlink"):
        stage_skill_tree(request, skill_root)


def test_build_skill_package_cli_describes_required_arguments() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/build_skill_package.py", "--help"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "--case-root" in result.stdout
    assert "--output" in result.stdout
    assert "--overwrite" in result.stdout


def test_build_skill_package_cli_publishes_zip_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = runpy.run_path(str(ROOT / "scripts" / "build_skill_package.py"))
    observed: dict[str, BuildRequest] = {}

    def fake_build_skill_zip(request: BuildRequest) -> dict[str, object]:
        observed["request"] = request
        return {
            "source_revision": "a" * 40,
            "source_file_count": 31,
            "package_file_count": 52,
            "zip_size": 1234,
            "zip_sha256": "b" * 64,
        }

    def fail_if_staging_only(*args: object, **kwargs: object) -> None:
        raise AssertionError("CLI must publish the ZIP instead of only staging")

    cli["main"].__globals__["build_skill_zip"] = fake_build_skill_zip
    cli["main"].__globals__["stage_skill_tree"] = fail_if_staging_only
    output = tmp_path / "skill.zip"

    exit_code = cli["main"](
        [
            "--case-root",
            str(tmp_path / "private-case"),
            "--output",
            str(output),
            "--overwrite",
        ]
    )

    assert exit_code == 0
    assert observed["request"].output_zip == output
    assert observed["request"].overwrite is True
    assert json.loads(capsys.readouterr().out) == {
        "package_file_count": 52,
        "source_file_count": 31,
        "source_revision": "a" * 40,
        "zip_sha256": "b" * 64,
        "zip_size": 1234,
    }


def test_build_skill_package_cli_preserves_existing_output_without_overwrite(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = runpy.run_path(str(ROOT / "scripts" / "build_skill_package.py"))
    output = tmp_path / "skill.zip"
    output.write_bytes(b"existing archive")

    def fail_if_called(request: BuildRequest) -> dict[str, object]:
        raise AssertionError(f"builder unexpectedly called for {request}")

    cli["main"].__globals__["build_skill_zip"] = fail_if_called

    exit_code = cli["main"](
        [
            "--case-root",
            str(tmp_path / "private-case"),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 2
    assert output.read_bytes() == b"existing archive"
    assert "use --overwrite" in capsys.readouterr().err
