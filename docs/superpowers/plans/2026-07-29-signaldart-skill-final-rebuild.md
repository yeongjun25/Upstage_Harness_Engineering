# SignalDART Final Skill Rebuild Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the standalone Timely Skill from the latest approved SignalDART Python source, prove source-byte synchronization, and produce a verified deterministic `2026_Upstage_BDAI_Skill_Agent.종필.zip`.

**Architecture:** Keep the Timely-facing instructions and three small command wrappers as a tracked template, but never keep a hand-edited copy of `src/signaldart`. A fail-closed builder copies the current repository source, public contracts, approved private Replay case, and template into a temporary `skills/data-analysis/` tree, writes a hash manifest, validates it, and atomically creates a deterministic ZIP.

**Tech Stack:** Python 3.11+, `pathlib`, `hashlib`, `json`, `zipfile`, `tempfile`, PyYAML, pytest, existing SignalDART Pydantic schemas and Replay runner.

## Global Constraints

- The source of truth is the current Git checkout containing merged commit `0f97987` and later fix `3df903a`.
- Final ZIP name is exactly `2026_Upstage_BDAI_Skill_Agent.종필.zip`.
- ZIP root is exactly `skills/data-analysis/`.
- The packaged case ID is exactly `watchlist-8-correction-replay-20260728`.
- The five approved document receipts are `20260526000523`, `20260602000430`, `20260619000567`, `20260623000426`, and `20260629000396`.
- `config/defaults.yaml` keeps Document AI and Solar in `offline` mode; no credential or endpoint value is packaged.
- `SKILL.md` is canonical. The ZIP contains a distinct `skill.md` entry generated
  byte-for-byte from it; the Windows staging tree keeps only `SKILL.md` because
  the local filesystem is case-insensitive.
- `src/signaldart/*.py`, `scripts/run_agent.py`, tracked assets, and tracked references are copied from the current repository without manual edits.
- Raw/golden fixture is read from an explicitly supplied local path and is never committed.
- The builder rejects symlinks, `.env*`, credential files, private keys, `__pycache__`, `.pyc`, `.git`, `.pytest_cache`, `.venv`, `state`, and `outputs`.
- The same T2 run must finish with `new_submissions_found = 0` and `events_processed = 0`.
- All package creation happens in a temporary directory and the final ZIP is replaced atomically only after verification.

---

### Task 1: Define the source synchronization contract

**Files:**
- Create: `src/signaldart/skill_packaging.py`
- Create: `tests/test_skill_packaging.py`

**Interfaces:**
- Produces: `sha256_file(path: Path) -> str`
- Produces: `collect_source_files(repo_root: Path) -> tuple[Path, ...]`
- Produces: `assert_safe_relative_path(path: Path) -> None`
- Consumes: repository `src/signaldart/*.py`, `scripts/run_agent.py`, `assets/*`, `references/*`

- [ ] **Step 1: Write the failing source inventory tests**

```python
from pathlib import Path

import pytest

from signaldart.skill_packaging import (
    PackageBuildError,
    assert_safe_relative_path,
    collect_source_files,
    sha256_file,
)


ROOT = Path(__file__).resolve().parents[1]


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
```

- [ ] **Step 2: Run the tests and verify import failure**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py -q
```

Expected: collection fails because `signaldart.skill_packaging` does not exist.

- [ ] **Step 3: Implement the minimal inventory and safety functions**

```python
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
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def assert_safe_relative_path(path: Path) -> None:
    if path.is_absolute() or ".." in path.parts:
        raise PackageBuildError(f"unsafe relative path: {path}")
    if FORBIDDEN_PARTS.intersection(path.parts) or path.suffix == ".pyc":
        raise PackageBuildError(f"forbidden package path: {path}")


def collect_source_files(repo_root: Path) -> tuple[Path, ...]:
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
```

- [ ] **Step 4: Run focused and existing contract tests**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py tests/test_docs_contract.py -q
```

Expected: all tests pass.

- [ ] **Step 5: Commit the source synchronization contract**

```powershell
git add src/signaldart/skill_packaging.py tests/test_skill_packaging.py
git commit -m "feat: define Skill source synchronization contract"
```

### Task 2: Track the Timely-only template

**Files:**
- Create: `submission/skill-template/SKILL.md`
- Create: `submission/skill-template/README.md`
- Create: `submission/skill-template/config/defaults.yaml`
- Create: `submission/skill-template/reference/metrics-definition.md`
- Create: `submission/skill-template/scripts/clean_data.py`
- Create: `submission/skill-template/scripts/analyze.py`
- Create: `submission/skill-template/scripts/plot.py`
- Create: `submission/skill-template/scripts/verify_package.py`
- Create: `submission/skill-template/templates/analysis-report.md`
- Create: `submission/skill-template/templates/summary-template.md`
- Create: `submission/skill-template/examples/signaldart-replay-analysis.md`
- Create: `submission/skill-template/sample-data/demo-prompts.md`
- Modify: `tests/test_skill_packaging.py`

**Interfaces:**
- Consumes: `signaldart.skill_packaging.PackageBuildError`
- Produces: `validate_template(template_root: Path) -> None`
- Produces: Timely commands `clean_data.py`, `analyze.py`, `plot.py`
- Produces: package verifier command `verify_package.py --root <skill-root>`

- [ ] **Step 1: Add a failing template contract test**

```python
def test_validate_template_requires_timely_contract() -> None:
    template = ROOT / "submission" / "skill-template"
    validate_template(template)
    assert (template / "SKILL.md").read_bytes()
    assert "skill.md" not in {
        path.relative_to(template).as_posix()
        for path in template.rglob("*")
        if path.is_file()
    }
    assert "signaldart-cb-replay" in (
        template / "SKILL.md"
    ).read_text(encoding="utf-8")
```

- [ ] **Step 2: Run the focused test and verify failure**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py::test_validate_template_requires_timely_contract -q
```

Expected: FAIL because the template and `validate_template` do not exist.

- [ ] **Step 3: Add the template from the proven Timely package**

Copy the working Timely-specific content from the local
`BDAI_submission_Agent.종필/skills/data-analysis/` package for only the files
listed in this task. Update the text so that it states:

```markdown
Run the packaged correction case offline. The Python Runner is copied from the
approved repository revision recorded in PACKAGE-MANIFEST.json. Timely Solar
Open2 may orchestrate commands and explain verified outputs, but it must not
recalculate or override Python results.
```

The three wrappers keep these fixed interfaces:

```powershell
python scripts/clean_data.py --stage T1
python scripts/analyze.py --stage T1 --reset-state
python scripts/analyze.py --stage T2
python scripts/plot.py --output-dir "<absolute-output-path>"
```

The template must not contain `src/signaldart`, Replay fixture, `skill.md`,
`requirements.txt`, `pyproject.toml`, tracked assets, or tracked references;
the builder supplies those from their authoritative sources.

- [ ] **Step 4: Implement strict template validation**

```python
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


def validate_template(template_root: Path) -> None:
    actual = {
        path.relative_to(template_root).as_posix()
        for path in template_root.rglob("*")
        if path.is_file()
    }
    if actual != TEMPLATE_REQUIRED_FILES:
        raise PackageBuildError(
            f"template inventory mismatch: {sorted(actual)}"
        )
    if "skill.md" in actual:
        raise PackageBuildError("skill.md must be generated from SKILL.md")
```

- [ ] **Step 5: Run template and wrapper tests**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py -q
python submission/skill-template/scripts/clean_data.py --help
python submission/skill-template/scripts/analyze.py --help
python submission/skill-template/scripts/plot.py --help
python submission/skill-template/scripts/verify_package.py --help
```

Expected: tests pass and each command exits 0.

- [ ] **Step 6: Commit the Timely-only template**

```powershell
git add submission/skill-template src/signaldart/skill_packaging.py tests/test_skill_packaging.py
git commit -m "feat: add Timely Skill package template"
```

### Task 3: Build an atomic source-synchronized Skill tree

**Files:**
- Modify: `src/signaldart/skill_packaging.py`
- Create: `scripts/build_skill_package.py`
- Modify: `tests/test_skill_packaging.py`

**Interfaces:**
- Produces: `BuildRequest(repo_root: Path, template_root: Path, case_root: Path, output_zip: Path, case_id: str, expected_documents: tuple[str, ...])`
- Produces: `stage_skill_tree(request: BuildRequest, staging_root: Path) -> dict[str, object]`
- Produces: CLI `python scripts/build_skill_package.py --case-root ... --output ...`
- Consumes: Task 1 inventory, Task 2 template, one approved private case directory

- [ ] **Step 1: Add failing staging tests**

```python
def test_stage_skill_tree_copies_current_source_bytes(
    tmp_path: Path,
) -> None:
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
```

- [ ] **Step 2: Run the test and verify failure**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py::test_stage_skill_tree_copies_current_source_bytes -q
```

Expected: FAIL because `BuildRequest` and `stage_skill_tree` do not exist.

- [ ] **Step 3: Implement `BuildRequest` and staged copy**

```python
@dataclass(frozen=True)
class BuildRequest:
    repo_root: Path
    template_root: Path
    case_root: Path
    output_zip: Path
    case_id: str
    expected_documents: tuple[str, ...]


def _copy_regular_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise PackageBuildError(f"unsafe source file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def stage_skill_tree(
    request: BuildRequest,
    skill_root: Path,
) -> dict[str, object]:
    validate_template(request.template_root)
    _copy_tree_allowlisted(request.template_root, skill_root)
    _copy_authoritative_source(request.repo_root, skill_root)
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
    return _write_package_manifest(request, skill_root)
```

`_copy_private_case` rejects any symlink and forbidden path before copying. It
copies only the supplied case directory into
`replay/cases/<request.case_id>/`; it does not copy neighboring cases.

- [ ] **Step 4: Add the CLI with production defaults**

```python
CASE_ID = "watchlist-8-correction-replay-20260728"
EXPECTED_DOCUMENTS = (
    "20260526000523.zip",
    "20260602000430.zip",
    "20260619000567.zip",
    "20260623000426.zip",
    "20260629000396.zip",
)
```

The CLI requires `--case-root` and `--output`. It accepts `--overwrite`; without
that flag, an existing output is an error.

- [ ] **Step 5: Run focused tests and CLI help**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py -q
python scripts/build_skill_package.py --help
```

Expected: all tests pass and help exits 0.

- [ ] **Step 6: Commit atomic staging**

```powershell
git add src/signaldart/skill_packaging.py scripts/build_skill_package.py tests/test_skill_packaging.py
git commit -m "feat: build source-synchronized Timely Skill tree"
```

### Task 4: Add tamper-evident deterministic ZIP verification

**Files:**
- Modify: `src/signaldart/skill_packaging.py`
- Modify: `scripts/build_skill_package.py`
- Modify: `submission/skill-template/scripts/verify_package.py`
- Modify: `references/sources-and-licenses.md`
- Modify: `tests/test_skill_packaging.py`

**Interfaces:**
- Produces: `build_skill_zip(request: BuildRequest) -> dict[str, object]`
- Produces: `verify_staged_tree(request: BuildRequest, skill_root: Path) -> dict[str, object]`
- Produces: `PACKAGE-MANIFEST.json`
- Produces: CLI publication through `scripts/build_skill_package.py`
- Consumes: staged tree from Task 3

- [ ] **Step 1: Add deterministic and tamper tests**

```python
def test_build_skill_zip_is_deterministic(tmp_path: Path) -> None:
    request_one = _synthetic_request(tmp_path, "one.zip")
    request_two = _synthetic_request(tmp_path, "two.zip")
    first = build_skill_zip(request_one)
    second = build_skill_zip(request_two)
    assert sha256_file(request_one.output_zip) == sha256_file(
        request_two.output_zip
    )
    assert first["zip_sha256"] == second["zip_sha256"]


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
```

- [ ] **Step 2: Run the two tests and verify failure**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py -k "deterministic or changed_runtime" -q
```

Expected: FAIL because ZIP and manifest verification are not implemented.

- [ ] **Step 3: Implement the manifest and staged verification**

`PACKAGE-MANIFEST.json` contains:

```json
{
  "schema_version": "1.0",
  "case_id": "watchlist-8-correction-replay-20260728",
  "expected_documents": ["20260526000523.zip"],
  "source_revision": "<git rev-parse HEAD>",
  "source_files": {
    "src/signaldart/document_ai.py": "<sha256>"
  },
  "package_files": {
    "SKILL.md": "<sha256>"
  },
  "archive_aliases": {
    "skill.md": "SKILL.md"
  }
}
```

`package_files` contains every regular file except
`PACKAGE-MANIFEST.json`. `verify_staged_tree` recomputes each hash, rejects
unlisted files, verifies current repository bytes for every `source_files`
entry, verifies the declared `skill.md → SKILL.md` archive alias, confirms
offline configuration, checks exact active company count 8, and loads T1/T2
using the existing Replay loader. The authoritative
`references/sources-and-licenses.md` must explicitly mark the packaged raw
archive boundary as `license_review_required`; a test reads the real tracked
document so a synthetic fixture cannot hide a missing production marker.

- [ ] **Step 4: Implement deterministic ZIP creation**

Write staged entries in sorted POSIX path order under `skills/data-analysis/`,
then write a distinct `skills/data-analysis/skill.md` archive entry using the
exact bytes of staged `SKILL.md`. Reopen the ZIP and assert both case-distinct
member names exist and their bytes are identical. Use
`ZipInfo(..., date_time=(1980, 1, 1, 0, 0, 0))`, UTF-8 filename flags,
`ZIP_DEFLATED`, and fixed file mode `0o100644 << 16`. Create the archive in a
temporary sibling path, reopen it to verify the member list, then use
`os.replace` to publish the requested output.

- [ ] **Step 5: Run package tests and core tests**

Run:

```powershell
python -m pytest tests/test_skill_packaging.py tests/test_replay_integration.py tests/test_idempotency.py -q
```

Expected: all tests pass.

- [ ] **Step 6: Commit deterministic verification**

```powershell
git add src/signaldart/skill_packaging.py scripts/build_skill_package.py submission/skill-template/scripts/verify_package.py tests/test_skill_packaging.py
git commit -m "feat: verify deterministic Skill packages"
```

### Task 5: Build and regression-test the private final Skill

**Files:**
- Create: `docs/submission/bdai-skill-build-record.md`
- Do not commit: `BDAI_submission_Agent.종필/2026_Upstage_BDAI_Skill_Agent.종필.zip`
- Do not commit: private Replay case, generated `state/`, generated `outputs/`

**Interfaces:**
- Consumes: current local approved case directory
- Produces: final Skill ZIP and a public hash/build record
- Produces: three output paths `T1_OUTPUT_DIR`, `T2_FIRST_OUTPUT_DIR`, `T2_RERUN_OUTPUT_DIR`

- [ ] **Step 1: Build from the explicit approved case path**

Run:

```powershell
$caseRoot = "C:\Users\ss020\바탕 화면\upstage_harness\BDAI_submission_Agent.종필\skills\data-analysis\replay\cases\watchlist-8-correction-replay-20260728"
$skillZip = "C:\Users\ss020\바탕 화면\upstage_harness\BDAI_submission_Agent.종필\2026_Upstage_BDAI_Skill_Agent.종필.zip"
python scripts/build_skill_package.py `
  --case-root $caseRoot `
  --output $skillZip `
  --overwrite
```

Expected: builder prints JSON with `source_revision`, file counts, ZIP size, and
ZIP SHA-256.

- [ ] **Step 2: Extract to a new temporary verification directory**

Run:

```powershell
$verifyRoot = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("signaldart-skill-" + [guid]::NewGuid()))
python -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" $skillZip $verifyRoot
$skillRoot = Join-Path $verifyRoot "skills\data-analysis"
python (Join-Path $skillRoot "scripts\verify_package.py") --root $skillRoot
```

Expected: required files, manifest hashes, secret scan, offline config, watchlist
count, fixture checksums, and source synchronization all pass.

- [ ] **Step 3: Run T1 → T2 → identical T2**

Run from `$skillRoot`:

```powershell
python scripts/clean_data.py --stage T1
python scripts/analyze.py --stage T1 --reset-state
python scripts/analyze.py --stage T2
python scripts/analyze.py --stage T2
```

Record each absolute output path printed by `analyze.py`.

- [ ] **Step 4: Assert the final T2 idempotency contract**

Read the last `run_log.json` and assert:

```python
assert run_log["new_submissions_found"] == 0
assert run_log["events_processed"] == 0
assert run_log["run_status"] in {"success", "partial_success"}
```

Assert each run directory contains exactly:

```text
daily_review.md
analysis_findings.md
portfolio_summary.csv
signals.csv
evidence.csv
run_log.json
```

- [ ] **Step 5: Run the final repository verification suite**

Run:

```powershell
python -m pytest -q
```

Expected: no failures; skipped integration tests remain explicitly reported.

- [ ] **Step 6: Record only non-private build evidence**

Write `docs/submission/bdai-skill-build-record.md` containing:

- repository revision
- ZIP filename, byte size, SHA-256
- packaged source file count
- private case ID but no raw content
- T1/T2/T2 run status and final zero counts
- test totals
- statement that raw/golden fixture and final private ZIP are not tracked

- [ ] **Step 7: Commit the final build record**

```powershell
git add docs/submission/bdai-skill-build-record.md
git commit -m "docs: record final BDAI Skill verification"
```

### Task 6: Replace and verify the Timely Skill

**Files:**
- Do not commit: Timely account state
- Do not commit yet: final screenshot and recording

**Interfaces:**
- Consumes: final verified Skill ZIP from Task 5
- Produces: updated `signaldart-cb-replay` Timely Skill and one successful final conversation

- [ ] **Step 1: Open Timely Agent and preserve the existing successful conversation**

Keep the existing conversation as a reference. Do not delete it and do not
overwrite its downloadable result.

- [ ] **Step 2: Upload the rebuilt final Skill ZIP**

Replace or version the existing `signaldart-cb-replay` Skill using the final
`2026_Upstage_BDAI_Skill_Agent.종필.zip`. Confirm the uploaded Skill displays the
same name and its source revision from `PACKAGE-MANIFEST.json`.

- [ ] **Step 3: Run the fixed final demonstration prompt**

Request:

```text
업로드된 signaldart-cb-replay Skill의 SKILL.md와 README.md를 먼저 읽고,
T1을 reset하여 실행한 뒤 T2, 동일 T2를 순서대로 실행해줘. 각 실행의
run_log.json과 결과 6종을 읽고, 마지막 T2의 신규 제출과 처리 사건이 0인지
확인해. 확인된 사실과 해석을 분리하고 evidence ID를 표시한 뒤 결과 폴더를
SignalDART_Timely_demo_result.zip으로 만들어 이 채팅에서 다운로드할 수 있게
해줘. Python 계산이나 신호를 다시 계산하거나 변경하지 마.
```

- [ ] **Step 4: Verify the visible Timely result**

Confirm:

- Skill tool reads `SKILL.md` and `README.md`
- terminal executes T1, T2, T2
- final T2 shows new submissions 0 and processed events 0
- result ZIP is visible as a downloadable chat file
- the mandatory investment/credit/legal disclaimer is present
- no credential, local private path, contact information, or signature is visible

- [ ] **Step 5: Save the final conversation for the asset phase**

Keep the verified Timely tab as a handoff state. The screenshot and 90-second
recording are produced only from this final conversation in the next submission
assets plan.
