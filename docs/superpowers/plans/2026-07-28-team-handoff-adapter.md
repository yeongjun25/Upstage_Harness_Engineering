# Team Handoff Adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert a checksum-bound teammate OpenDART source bundle and a human-authored stage plan into an immutable SignalDART Replay case that the existing loader can normalize into canonical D1~D4.

**Architecture:** Keep collection, adaptation, and Replay execution separate. A new `handoff_adapter` validates source provenance, consolidates raw OpenDART rows, builds financial request envelopes and history seeds, stages a case atomically, and proves every stage through the existing `load_replay_case`; the runtime remains network-free.

**Tech Stack:** Python 3.12, Pydantic 2, PyYAML, pytest, existing SignalDART Replay loader and event registry.

## Global Constraints

- Runtime is Replay-only; OpenDART network access remains collector-only.
- The adapter never mutates the source bundle, never overwrites an existing case, and never writes Replay state.
- Exactly eight active watchlist companies define the allowed corporation scope.
- Missing values remain `null`; no current value is copied backward into a historical version.
- CFS is preferred, OFS fallback is explicit, and request divisions are never mixed.
- T1/T2 visibility and history seed membership come only from the human-authored stage plan.
- Every promoted output file is checksum-listed and the promoted case passes the existing Replay loader.

---

### Task 1: Real OpenDART response compatibility

**Files:**
- Modify: `src/signaldart/disclosure_pipeline.py:80`
- Modify: `src/signaldart/financial_pipeline.py:266`
- Modify: `src/signaldart/schemas.py:55,628`
- Modify: `references/account-mapping.yaml`
- Modify: `tests/test_disclosure_filter.py`
- Modify: `tests/test_account_mapping.py`
- Modify: `tests/test_models.py`
- Modify: `tests/test_signal_engine.py`

**Interfaces:**
- Consumes: OpenDART report names and financial rows.
- Produces: `normalize_report_name(raw_name)`, actual nonannual OCF amount-field lineage, and verified account-ID priority.

- [ ] **Step 1: Add a failing wrapped-report regression**

```python
@pytest.mark.parametrize(
    "raw_name, correction",
    [
        ("주요사항보고서(전환사채권발행결정)", CorrectionKind.NONE),
        (
            "[기재정정]주요사항보고서(전환사채권발행결정)",
            CorrectionKind.CONTENT,
        ),
    ],
)
def test_real_opendart_report_envelope_is_recognized(raw_name, correction):
    normalized = normalize_report_name(raw_name)
    assert normalized is not None
    assert normalized.correction_kind is correction
```

- [ ] **Step 2: Run the report test and confirm it fails because the envelope is unrecognized**

Run: `pytest tests/test_disclosure_filter.py -k report_envelope -q`

Expected: assertions fail because `normalize_report_name` returns `None`.

- [ ] **Step 3: Strip only the exact `주요사항보고서(...)` envelope after correction-prefix normalization**

Implement an anchored regular expression that extracts the inner target name.
Do not accept arbitrary report names merely because they contain the target text.

- [ ] **Step 4: Run disclosure tests**

Run: `pytest tests/test_disclosure_filter.py -q`

Expected: all disclosure tests pass.

- [ ] **Step 5: Add a failing real-shaped OCF test**

```python
def test_nonannual_ocf_uses_actual_opendart_fields():
    snapshot = build_financial_snapshot(
        [
            row(
                "ifrs-full_CashFlowsFromUsedInOperatingActivities",
                "영업활동현금흐름",
                thstrm_amount="-10",
                frmtrm_q_amount="-9",
            )
        ],
        chosen("11012"),
        target(),
        load_account_mapping(ROOT / "references" / "account-mapping.yaml"),
    )
    assert snapshot.operating_cash_flow_current_cumulative == -10
    assert snapshot.operating_cash_flow_prior_cumulative == -9
    assert [item.amount_field for item in snapshot.lineage] == [
        "thstrm_amount",
        "frmtrm_q_amount",
    ]
```

- [ ] **Step 6: Run the OCF test and confirm it fails on the old `*_add_amount` fields**

Run: `pytest tests/test_account_mapping.py -k actual_opendart_fields -q`

Expected: current/prior OCF values are missing.

- [ ] **Step 7: Migrate the canonical amount-field contract**

For report codes `11012`, `11013`, and `11014`, use:

```python
(
    ("operating_cash_flow_current_cumulative", "thstrm_amount"),
    ("operating_cash_flow_prior_cumulative", "frmtrm_q_amount"),
)
```

Update `FinancialAmountField`, `FinancialLineage` validation, and existing test
fixtures from `thstrm_add_amount`/`frmtrm_add_amount` to the actual fields.
Retain annual `thstrm_amount`/`frmtrm_amount`.

- [ ] **Step 8: Add and pass the account-mapping provenance assertion**

Assert that the repository mapping contains exactly these verified IDs for the
four core concepts:

```python
{
    "assets": "ifrs-full_Assets",
    "liabilities": "ifrs-full_Liabilities",
    "equity": "ifrs-full_Equity",
    "operating_cash_flow":
        "ifrs-full_CashFlowsFromUsedInOperatingActivities",
}
```

Run: `pytest tests/test_account_mapping.py tests/test_models.py tests/test_signal_engine.py -q`

Expected: all selected tests pass.

- [ ] **Step 9: Commit the compatibility slice**

```bash
git add src/signaldart/disclosure_pipeline.py src/signaldart/financial_pipeline.py \
  src/signaldart/schemas.py references/account-mapping.yaml \
  tests/test_disclosure_filter.py tests/test_account_mapping.py \
  tests/test_models.py tests/test_signal_engine.py
git commit -m "fix: accept verified OpenDART response shapes"
```

---

### Task 2: Strict source handoff loader

**Files:**
- Create: `src/signaldart/handoff_adapter.py`
- Create: `tests/test_handoff_adapter.py`

**Interfaces:**
- Consumes: `handoff-manifest.yaml` and its source files.
- Produces:
  - `load_handoff_bundle(root: Path) -> HandoffBundle`
  - `load_stage_plan(path: Path) -> HandoffStagePlan`
  - immutable source records carrying exact verified bytes.

- [ ] **Step 1: Write failing happy-path loader test**

Create an eight-company temporary source bundle with one `disclosure_page`
per company, exact literal SHA-256 values computed in the fixture setup, and:

```python
bundle = load_handoff_bundle(root)
assert bundle.manifest.bundle_id == "team-source"
assert len(bundle.files) == 8
assert bundle.file("disclosures/00126380-page-001.json").data == expected_bytes
```

The test must exercise real filesystem reads and YAML parsing.

- [ ] **Step 2: Run and confirm import failure**

Run: `pytest tests/test_handoff_adapter.py::test_loads_checksum_bound_eight_company_bundle -q`

Expected: collection fails because `signaldart.handoff_adapter` does not exist.

- [ ] **Step 3: Implement strict manifest and verified-byte models**

Define strict Pydantic models:

```python
class HandoffFileSpec(StrictModel):
    path: str
    role: Literal[
        "disclosure_page", "cb_response", "financial_rows", "document"
    ]
    corp_code: CorpCode
    sha256: str
    endpoint: str
    collected_at: datetime
    submission_ids: tuple[SubmissionId, ...] = ()
    financial_submission_id: SubmissionId | None = None
    receipt_date: date | None = None
    business_year: int | None = None
    report_code: ReportCode | None = None
    fs_div: FinancialStatementDivision | None = None
```

Require all five financial-only fields exactly for `financial_rows` and forbid
them for every other role. Add `HandoffManifest`, `VerifiedHandoffFile`, and
`HandoffBundle.file(relative_path)`.

- [ ] **Step 4: Implement safe bundle loading**

`load_handoff_bundle` must reject duplicate YAML keys, unsafe paths, duplicate
paths, symlinks, hard links, checksum mismatches, unlisted files, missing files,
non-HTTPS/non-OpenDART endpoints, unsupported corp codes, and textual source
files containing credential-key names such as `crtfc_key` or `authorization`.

- [ ] **Step 5: Add table-driven failing integrity tests**

Add independent tests whose production break is the missing validation:

- checksum mismatch
- `../escape.json`
- unlisted file
- symlink or hard link
- credential key in textual payload
- financial role without `fs_div`
- non-financial role carrying `fs_div`
- no disclosure page for one of the eight watchlist companies

Run each new test before its validation exists, then add only that validation.

- [ ] **Step 6: Implement and test strict stage-plan loading**

`load_stage_plan` consumes:

```yaml
case_id: watchlist-8-cb
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: []
stages:
  - name: T1
    as_of_datetime: "2026-07-01T18:00:00+09:00"
    visible_submission_ids: ["20260701000001"]
```

Reuse `ReplayStage` for chronology and cumulative visibility. Reject overlap
between history seeds and visible IDs and reject duplicate history IDs.

Run: `pytest tests/test_handoff_adapter.py -k "load or integrity or stage_plan" -q`

Expected: all source-loader tests pass.

- [ ] **Step 7: Commit the loader slice**

```bash
git add src/signaldart/handoff_adapter.py tests/test_handoff_adapter.py
git commit -m "feat: validate teammate source handoff bundles"
```

---

### Task 3: Atomic Replay case builder and financial request context

**Files:**
- Modify: `src/signaldart/handoff_adapter.py`
- Modify: `src/signaldart/runner.py:1739,1948`
- Modify: `tests/test_handoff_adapter.py`
- Modify: `tests/test_replay_integration.py`

**Interfaces:**
- Consumes: `HandoffBundle`, `HandoffStagePlan`, eight `WatchlistEntry` records.
- Produces:
  - `build_replay_case(bundle, stage_plan, watchlist, output_root) -> Path`
  - `_financial_rows(payload: bytes, expected_fs_div: str)`.

- [ ] **Step 1: Write a failing minimal round-trip test**

Build a literal source bundle containing:

- eight disclosure pages, seven empty and one with an original/correction
- one CB response containing matching original/correction rows
- one financial response without row-level `fs_div`
- manifest-level CFS request context
- one document ZIP
- a T1/T2 stage plan

Then assert:

```python
case_path = build_replay_case(bundle, plan, watchlist, output_root)
t1 = load_replay_case(output_root, plan.case_id, "T1")
t2 = load_replay_case(output_root, plan.case_id, "T2")
assert [item.submission_id for item in t1.disclosures] == ["20260701000001"]
assert [item.submission_id for item in t2.disclosures] == [
    "20260701000001",
    "20260710000002",
]
```

- [ ] **Step 2: Run and confirm missing builder failure**

Run: `pytest tests/test_handoff_adapter.py::test_builds_loader_valid_t1_t2_case -q`

Expected: import or attribute failure for `build_replay_case`.

- [ ] **Step 3: Consolidate source rows deterministically**

Parse each verified JSON object, require `status == "000"` or OpenDART no-data
`status == "013"`, merge `list` rows, deduplicate only byte-equivalent canonical
JSON rows with the same receipt number, and reject contradictory duplicates.
Filter only target CB report names for Replay disclosures.

- [ ] **Step 4: Build CB closure and financial index**

Require exactly one CB row per stage-visible and history-seed receipt number.
Create `financials.json` only from manifest financial context. Wrap every
financial source payload as:

```json
{
  "request_context": {
    "corp_code": "00126380",
    "business_year": 2025,
    "report_code": "11011",
    "fs_div": "CFS",
    "raw_sha256": "<source sha256>"
  },
  "list": []
}
```

Copy document bytes without decoding.

- [ ] **Step 5: Build canonical history seeds**

Sort history-seed disclosures by receipt date and submission ID. Normalize with
`build_disclosure_summary` and `build_cb_snapshot`, then apply
`match_or_create_event` and `replace_event`. Reject unmatched seed corrections
instead of creating or guessing an event. Serialize the validated
`EventRegistry.events` into `history_events.json`.

- [ ] **Step 6: Write manifest and validate before promotion**

Generate checksums for all required and secondary runtime files. Write
`manifest.yaml`, load every declared stage using `load_replay_case`, and only
then atomically rename the staged `<case_id>` directory to its final path.
Refuse an existing final path and clean the staging parent on all failures.

- [ ] **Step 7: Add failing request-context runtime tests**

Assert these behaviors through real Replay execution:

- source row has no `fs_div`, but matching envelope CFS succeeds
- envelope context missing fails
- envelope CFS with selected OFS candidate fails
- `raw_sha256` not 64 lowercase hex fails
- list rows are not mutated by decoding

- [ ] **Step 8: Bind request context in the runner**

Change:

```python
rows = _financial_rows(
    bundle.artifact_bytes(selection.candidate.raw_rows_path),
    selection.candidate.fs_div,
)
```

`_financial_rows` validates the envelope keys and returns copied rows carrying a
transient `fs_div` marker for the strict snapshot builder. Legacy bare-list
fixtures remain accepted only when every row already contains an explicit,
matching `fs_div`.

- [ ] **Step 9: Add failure atomicity and source immutability tests**

Hash the complete source bundle before and after success and failure. Assert no
destination exists after malformed CB closure, invalid stage, or loader
round-trip failure. Assert a second build raises `FileExistsError`.

Run: `pytest tests/test_handoff_adapter.py tests/test_replay_integration.py -q`

Expected: all adapter and Replay integration tests pass.

- [ ] **Step 10: Commit the builder slice**

```bash
git add src/signaldart/handoff_adapter.py src/signaldart/runner.py \
  tests/test_handoff_adapter.py tests/test_replay_integration.py
git commit -m "feat: build Replay cases from team handoffs"
```

---

### Task 4: CLI, examples, and full verification

**Files:**
- Create: `scripts/adapt_team_handoff.py`
- Create: `config/replay-stages/example.yaml`
- Modify: `README.md`
- Modify: `docs/TEAMMATE_HANDOFF_PROMPT.md`
- Create: `tests/test_adapt_team_handoff_cli.py`

**Interfaces:**
- Consumes: `--handoff-root`, `--stage-plan`, `--watchlist`, `--output-root`.
- Produces: one promoted Replay case path and exit code `0`.

- [ ] **Step 1: Write failing CLI behavior tests**

Invoke `main(args)` with a real temporary source bundle. Assert:

- valid input prints only the promoted case path and returns `0`
- an existing destination is not overwritten
- no network client is imported or called
- missing files return a nonzero process result without a partial case

- [ ] **Step 2: Run and confirm script import failure**

Run: `pytest tests/test_adapt_team_handoff_cli.py -q`

Expected: the script or `main` does not exist.

- [ ] **Step 3: Implement thin CLI**

Parse four required path options, load the existing strict watchlist with
`required_active_count=8`, call the adapter, and print the absolute promoted
path. Do not read API credentials or import `requests`.

- [ ] **Step 4: Add exact usage documentation**

Document:

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root handoff/team-raw-20260728 `
  --stage-plan config/replay-stages/example.yaml `
  --watchlist config/watchlist.csv `
  --output-root replay/cases
```

Keep the teammate prompt aligned with the implemented manifest fields.

- [ ] **Step 5: Run focused verification**

Run:

```powershell
pytest tests/test_disclosure_filter.py tests/test_account_mapping.py `
  tests/test_handoff_adapter.py tests/test_adapt_team_handoff_cli.py `
  tests/test_replay_integration.py -q
```

Expected: zero failures.

- [ ] **Step 6: Run full verification**

Run:

```powershell
pytest -q
python scripts/verify_submission.py `
  --config config/config.yaml `
  --case-id replay_loader_case `
  --stage-sequence T1,T2,T2
```

Expected: all tests pass and submission verification exits `0`. If the
verification script's actual CLI differs, use `--help`, run its supported
equivalent, and record the exact command and result.

- [ ] **Step 7: Check repository hygiene**

Run:

```powershell
git diff --check
git status --short
rg -n "crtfc_key|OPENDART_API_KEY=.+" replay handoff outputs
```

Expected: no whitespace errors, no unintentional generated cases, and no secret
values.

- [ ] **Step 8: Commit the CLI and documentation slice**

```bash
git add scripts/adapt_team_handoff.py config/replay-stages/example.yaml \
  README.md docs/TEAMMATE_HANDOFF_PROMPT.md \
  tests/test_adapt_team_handoff_cli.py
git commit -m "docs: add team handoff adaptation workflow"
```

