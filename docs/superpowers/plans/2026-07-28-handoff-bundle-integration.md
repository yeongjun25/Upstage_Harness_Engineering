# Handoff Bundle Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Integrate the teammate exporter and verified eight-company OpenDART bundle, build a 42-submission snapshot Replay case, and support one source-backed 에이프로젠바이오로직스 original-to-correction Replay chain through Document AI before deterministic event matching.

**Architecture:** Keep OpenDART collection outside the Replay runtime, import the received ZIP through an atomic checksum-verified boundary, and let the handoff adapter create immutable Replay inputs. Structured submissions retain the current strict path; explicitly declared document-backed submissions receive sparse D2 inputs, are enriched from checksum-bound documents before event matching, and may use a manifest-declared correction link only when Document AI corroborates the original filing date with a source locator.

**Tech Stack:** Python 3.11+, Pydantic v2 strict models, PyYAML, pytest, stdlib `zipfile`/`hashlib`/`tempfile`, ReportLab 5, injected HTTP sessions, Upstage Document AI, Upstage Solar, Git.

## Global Constraints

- Runtime mode remains Replay-only; no OpenDART network call is reachable from `run_agent.py`.
- The source bundle ID is `20260728T093516Z-d82ba332`.
- ZIP SHA-256 is `e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d`.
- CSV SHA-256 is `5af87b5bead9c05fccf9434d67d8b28d100a6e92825b0b0cf4ee9a30942ae6e3`.
- Raw source bytes, generated local cases, runtime AI caches, and credentials remain outside Git.
- Existing structured same-receipt closure remains the default.
- A document-backed sparse submission is allowed only when the stage plan names it and a checksum-verified same-receipt document exists.
- Document AI may populate canonical fields with page or section evidence; it may not invent a value.
- Solar receives canonical facts and deterministic results only; it does not compute D1-D5.
- T1/T2 financial selection remains cutoff-safe, with CFS `013` preserved so OFS fallback remains auditable.
- Existing case directories are never overwritten.
- Default tests are offline. Live Upstage calls require explicit credentials.
- Watchlist observations are limited to the named eight companies and the 2020-01-01 through 2026-07-28 query period.

## File Structure

### New files

- `src/signaldart/handoff_import.py` — atomic, safe, checksum-bound ZIP import.
- `scripts/import_handoff_bundle.py` — CLI for importing a received ZIP.
- `tests/test_handoff_import.py` — importer traversal, duplicate, checksum, atomicity, and idempotency tests.
- `src/signaldart/document_source.py` — safe OpenDART document-container validation and bounded XML-to-PDF preparation.
- `tests/test_document_source.py` — nested archive and PDF provenance tests.
- `src/signaldart/document_cache_prep.py` — credential-gated preparation of validated document cache records before final case construction.
- `scripts/prepare_document_cache.py` — CLI for the five-document correction-chain extraction pass.
- `tests/test_document_cache_prep.py` — exact extraction-set, cache, and corroboration tests.
- `config/replay-stages/watchlist-8-snapshot-20260728.yaml` — exact 42-row snapshot plan.
- `config/replay-stages/watchlist-8-correction-replay-20260728.yaml` — exact five-version 에이프로젠바이오로직스 chain.
- `tests/test_real_stage_plans.py` — static plan contract tests.
- `references/sources-and-licenses.md` — OpenDART source, bundle fingerprints, and claim boundary.
- `docs/handoff-20260728-verification.md` — reproducible verification record and limitations.

### Modified files

- `.gitignore` — ignore local raw handoffs, generated Replay cases, handoff ZIPs/summaries, and live AI caches.
- `src/signaldart/dart_client.py` — preserve raw `013`, financial responses, and document `014` without weakening existing strict APIs.
- `src/signaldart/handoff_exporter.py` — adapt teammate exporter to the injected `DartClient` and current financial contracts.
- `scripts/export_handoff_bundle.py` — construct the injected client and print the integrity report.
- `tests/test_dart_client.py` — raw-response and `014` regression coverage.
- `tests/test_handoff_exporter.py` — exporter tests against injected fakes and the receiver contract.
- `src/signaldart/schemas.py` — document snapshot fields, original-document reference, sparse-input warning, and Replay correction-link models.
- `config/config.yaml` — select the v2 Document AI adapter boundary.
- `requirements.txt` — pin ReportLab for the documented XML-to-PDF fallback required by the original plan.
- `assets/document-extract-schema.json` — provider schema for full snapshot fields and the source-backed original reference.
- `src/signaldart/document_ai.py` — parse, normalize, validate, and cache the extended extraction.
- `scripts/run_agent.py` — bind the unavailable/cache-only extractor to the configured v2 adapter version.
- `tests/test_document_extraction.py` — extended provider-response and cache tests.
- `tests/integration/test_upstage_document_ai.py` — opt-in v2 archive-to-PDF provider smoke contract.
- `tests/test_models.py` — strict model validation tests.
- `tests/test_config.py` — v2 adapter configuration contract.
- `tests/test_cli.py` — dependency construction preserves the configured Document AI cache namespace.
- `src/signaldart/disclosure_pipeline.py` — mark sparse snapshots without synthesizing financial terms.
- `src/signaldart/handoff_adapter.py` — stage-plan declarations, sparse row generation, document closure, and Replay manifest propagation.
- `scripts/adapt_team_handoff.py` — optional validated preseeded Document AI cache input for final case construction.
- `src/signaldart/replay_loader.py` — validate sparse/link declarations against verified artifacts.
- `src/signaldart/event_registry.py` — exact source-backed correction-link matcher.
- `src/signaldart/runner.py` — Document AI enrichment before matching for sparse inputs.
- `tests/test_handoff_adapter.py` — adapter sparse and link closure.
- `tests/test_replay_loader.py` — manifest/artifact closure for sparse inputs and links.
- `tests/test_correction_matching.py` — explicit link matcher behavior.
- `tests/test_idempotency.py` — T1/T2/T2 fake-AI acceptance path.
- `scripts/verify_submission.py` — admit the reviewed real correction case to the fail-closed golden inventory.
- `tests/test_submission_package.py` — golden-inventory and human-review gate coverage for the new real case.
- `README.md` — import, adapt, snapshot, correction, and credential-gated commands.

---

### Task 1: Integrate the Teammate Exporter with the Current Collector

**Files:**
- Modify: `.gitignore`
- Modify: `src/signaldart/dart_client.py`
- Add from `origin/main`: `src/signaldart/handoff_exporter.py`
- Add from `origin/main`: `scripts/export_handoff_bundle.py`
- Modify: `tests/test_dart_client.py`
- Add/modify from `origin/main`: `tests/test_handoff_exporter.py`

**Interfaces:**
- Consumes: `DartClient(api_key, session=...)`, `RawApiResponse`, `RawBinaryResponse`.
- Produces:
  - `DartClient.fetch_cb_response(corp_code: str, start: date, end: date) -> RawApiResponse`
  - `DartClient.fetch_financial_response(corp_code: str, business_year: int, report_code: str, fs_div: str) -> RawApiResponse`
  - `DartClient.fetch_document(submission_id: str) -> RawBinaryResponse | None`
  - `HandoffExporter.export(companies, start, end, output_root) -> HandoffBundleResult`

- [ ] **Step 1: Record the clean baseline and start the non-committing merge**

Run:

```powershell
git status --short --branch
python -m pytest -q tests/test_dart_client.py tests/test_handoff_adapter.py
git fetch origin
git merge --no-ff --no-commit origin/main
```

Expected: the baseline tests pass; the merge stops only on `.gitignore`,
`src/signaldart/dart_client.py`, and `tests/test_dart_client.py`.

- [ ] **Step 2: Resolve the merge without discarding either contract**

Keep the local class-based injected client as the base. Keep the remote exporter
files. Use a union `.gitignore` containing these exact local-data rules in
addition to existing entries:

```gitignore
handoff/
signaldart-handoff-*.zip
collection-summary-*.csv
data/raw/handoff/
replay/cases/*
!replay/cases/.gitkeep
```

Do not add module-global HTTP calls or a second client.

- [ ] **Step 3: Write failing raw-response tests**

Add these behaviors to `tests/test_dart_client.py`:

```python
def test_cb_raw_response_preserves_013_bytes() -> None:
    raw = b'{"status":"013","message":"none"}'
    client = DartClient(
        "secret",
        session=FakeSession(
            [FakeResponse({"status": "013", "message": "none"}, content=raw)]
        ),
    )

    response = client.fetch_cb_response(
        "00126380", date(2020, 1, 1), date(2026, 7, 28)
    )

    assert response.content == raw
    assert response.payload["status"] == "013"
    assert response.submission_ids == ()


def test_financial_raw_response_preserves_request_context_and_013() -> None:
    raw = b'{"status":"013","message":"none"}'
    client = DartClient(
        "secret",
        session=FakeSession(
            [FakeResponse({"status": "013", "message": "none"}, content=raw)]
        ),
    )

    response = client.fetch_financial_response(
        "00605522", 2024, "11011", "CFS"
    )

    assert response.content == raw
    assert response.request_params == {
        "corp_code": "00605522",
        "bsns_year": "2024",
        "reprt_code": "11011",
        "fs_div": "CFS",
    }


def test_document_014_is_an_explicit_absence_without_retry() -> None:
    session = FakeSession(
        [
            FakeResponse(
                {},
                content=b"<result><status>014</status><message>none</message></result>",
            )
        ]
    )

    assert DartClient("secret", session=session).fetch_document(
        "20260710000001"
    ) is None
    assert len(session.calls) == 1
```

- [ ] **Step 4: Run the tests and confirm the intended failures**

Run:

```powershell
python -m pytest -q tests/test_dart_client.py
```

Expected: failures report missing `fetch_cb_response`,
`fetch_financial_response`, and `014` handling.

- [ ] **Step 5: Implement raw `013`, financial, and document `014` handling**

In `src/signaldart/dart_client.py`, add:

```python
FINANCIAL_ENDPOINT = (
    "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
)
NO_DOCUMENT_DART_STATUS = "014"


def fetch_cb_response(
    self, corp_code: str, start: date, end: date
) -> RawApiResponse:
    return self._require_raw_json(
        CB_ENDPOINT,
        {
            "crtfc_key": self._api_key,
            "corp_code": corp_code,
            "bgn_de": start.strftime("%Y%m%d"),
            "end_de": end.strftime("%Y%m%d"),
        },
    )


def fetch_financial_response(
    self,
    corp_code: str,
    business_year: int,
    report_code: str,
    fs_div: str,
) -> RawApiResponse:
    return self._require_raw_json(
        FINANCIAL_ENDPOINT,
        {
            "crtfc_key": self._api_key,
            "corp_code": corp_code,
            "bsns_year": str(business_year),
            "reprt_code": report_code,
            "fs_div": fs_div,
        },
    )
```

Make `_request_json` return `RawApiResponse` for both `000` and `013`, and add
the small `_require_raw_json` wrapper used by the two raw-response methods.
`fetch_disclosure_pages` converts a first-page `013` to an empty tuple, while
`fetch_cb_records` retains its existing known-ID validation and raises when a
nonempty known set receives `013`.

Parse document error XML before accepting binary bytes. Return `None` only for
`014`; retry `020`/`800`; reject other status values without including the API
key in the exception.

- [ ] **Step 6: Rebase the exporter onto the injected client**

Define this constructor in `src/signaldart/handoff_exporter.py`:

```python
class HandoffExporter:
    def __init__(
        self,
        client: DartClient,
        *,
        forbidden_secret: str,
        clock: Callable[[], datetime],
        bundle_id_factory: Callable[[], str],
    ) -> None:
        self.client = client
        self.forbidden_secret = forbidden_secret
        self.clock = clock
        self.bundle_id_factory = bundle_id_factory
```

Replace calls to old module functions with the injected methods. Add a private
`PeriodicReportContext` dataclass and select the newest periodic disclosure row
at or before each target CB receipt date from the already-downloaded raw
disclosure pages:

```python
@dataclass(frozen=True)
class PeriodicReportContext:
    submission_id: str
    receipt_date: date
    business_year: int
    report_code: Literal["11011", "11012", "11013", "11014"]
```

For the selected context, fetch and save CFS first. If its status is `013`,
fetch and save OFS. Do not call `financial_pipeline.select_latest_financial_report`
because that function consumes canonical Replay candidates rather than making
network requests.

Before ZIP promotion, call `load_handoff_bundle(bundle_root)` and verify that its
bundle ID matches. Build the ZIP only from the validated directory.

- [ ] **Step 7: Rewrite exporter tests around an injected fake client**

Use a fake with recorded calls:

```python
class FakeHandoffClient:
    def __init__(
        self,
        *,
        pages: tuple[RawApiResponse, ...],
        cb: RawApiResponse,
        financials: dict[str, RawApiResponse],
        documents: dict[str, RawBinaryResponse | None],
    ) -> None:
        self.pages = pages
        self.cb = cb
        self.financials = financials
        self.documents = documents
        self.calls: list[tuple[str, ...]] = []
```

Retain the teammate tests for date validation, raw-byte preservation, CFS/OFS
fallback, `014`, summary CSV, API-key absence, ZIP contents, and no-CB controls.
Add an assertion that the generated bundle loads through
`load_handoff_bundle`.

- [ ] **Step 8: Verify the integrated exporter**

Run:

```powershell
python -m pytest -q tests/test_dart_client.py tests/test_handoff_exporter.py tests/test_handoff_adapter.py
python -m compileall -q src scripts
git diff --check
```

Expected: all selected tests pass and compilation exits 0.

- [ ] **Step 9: Complete the merge commit**

Run:

```powershell
git add .gitignore src/signaldart/dart_client.py `
  src/signaldart/handoff_exporter.py scripts/export_handoff_bundle.py `
  tests/test_dart_client.py tests/test_handoff_exporter.py
git commit
```

Use the merge message `Merge origin/main teammate handoff exporter`.

---

### Task 2: Add an Atomic Safe ZIP Import Boundary

**Files:**
- Create: `src/signaldart/handoff_import.py`
- Create: `scripts/import_handoff_bundle.py`
- Create: `tests/test_handoff_import.py`

**Interfaces:**
- Consumes: a received ZIP, an expected lowercase SHA-256, and a destination root.
- Produces:
  - `ImportedHandoff(bundle_id: str, root: Path, archive_sha256: str)`
  - `import_handoff_zip(archive: Path, destination_root: Path, expected_sha256: str) -> ImportedHandoff`

- [ ] **Step 1: Write failing import tests**

Cover these exact cases:

```python
def test_import_verifies_and_promotes_one_bundle(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    digest = hashlib.sha256(valid_handoff_zip.read_bytes()).hexdigest()

    result = import_handoff_zip(
        valid_handoff_zip, tmp_path / "raw", digest
    )

    assert result.bundle_id == "team-source"
    assert result.root == (tmp_path / "raw" / "team-source").resolve()
    assert load_handoff_bundle(result.root).manifest.bundle_id == "team-source"


def test_import_is_idempotent_only_for_identical_existing_tree(
    valid_handoff_zip: Path, tmp_path: Path
) -> None:
    digest = hashlib.sha256(valid_handoff_zip.read_bytes()).hexdigest()
    first = import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)
    second = import_handoff_zip(valid_handoff_zip, tmp_path / "raw", digest)
    assert second == first


@pytest.mark.parametrize(
    "member_name",
    ["../escape.txt", "/absolute.txt", "C:/drive.txt"],
)
def test_import_rejects_unsafe_member_names(
    member_name: str, tmp_path: Path
) -> None:
    archive = _zip_with_member(tmp_path, member_name)
    with pytest.raises(HandoffImportError, match="unsafe ZIP member"):
        import_handoff_zip(
            archive,
            tmp_path / "raw",
            hashlib.sha256(archive.read_bytes()).hexdigest(),
        )
```

Also reject a checksum mismatch, duplicate normalized member, symlink member,
more than 10,000 entries, more than 64 MiB uncompressed bytes, multiple top-level
directories, a missing manifest, and a different existing destination. Assert
that none of these failures leaves a promoted bundle.

- [ ] **Step 2: Run tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_handoff_import.py
```

Expected: import module not found.

- [ ] **Step 3: Implement extraction and atomic promotion**

Use these fixed safety limits:

```python
MAX_ENTRY_COUNT = 10_000
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ImportedHandoff:
    bundle_id: str
    root: Path
    archive_sha256: str
```

Validate the archive itself as one real regular file. Calculate its SHA-256
before extraction. Normalize every member with `PurePosixPath`; reject absolute,
drive-qualified, `..`, duplicate, and symlink entries. Extract into
`tempfile.mkdtemp(dir=destination_root, prefix=".handoff-import-")`, then call
`load_handoff_bundle` on the single top-level directory.

Compare an existing final tree by relative path and SHA-256. Return it only when
the trees are identical. Otherwise raise `HandoffImportError`. Promote a new
tree with one directory rename and remove staging on every exception.

- [ ] **Step 4: Add the CLI**

`scripts/import_handoff_bundle.py` accepts:

```text
--archive
--destination-root
--sha256
```

It prints these three values with one `key=value` line each:

```python
print(f"bundle_id={result.bundle_id}")
print(f"root={result.root}")
print(f"archive_sha256={result.archive_sha256}")
```

It returns exit 2 for validation or filesystem errors.

- [ ] **Step 5: Verify and commit**

Run:

```powershell
python -m pytest -q tests/test_handoff_import.py tests/test_handoff_adapter.py
python -m compileall -q src/signaldart/handoff_import.py scripts/import_handoff_bundle.py
git diff --check
git add src/signaldart/handoff_import.py scripts/import_handoff_bundle.py tests/test_handoff_import.py
git commit -m "feat: import verified handoff archives atomically"
```

Expected: all tests pass.

---

### Task 3: Extend Document AI to Return Full Snapshot Fields and Original References

**Files:**
- Modify: `requirements.txt`
- Modify: `config/config.yaml`
- Create: `src/signaldart/document_source.py`
- Create: `tests/test_document_source.py`
- Modify: `src/signaldart/schemas.py`
- Modify: `assets/document-extract-schema.json`
- Modify: `src/signaldart/document_ai.py`
- Modify: `scripts/run_agent.py`
- Modify: `tests/test_models.py`
- Modify: `tests/test_config.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_document_extraction.py`
- Modify: `tests/integration/test_upstage_document_ai.py`

**Interfaces:**
- Produces:
  - `PreparedDocument(filename, media_type, content, source_archive_sha256, source_member)`
  - `prepare_opendart_document(archive_bytes: bytes, submission_id: str) -> PreparedDocument`
  - `DocumentSnapshotField(field, value, evidence_text, source_page, source_section)`
  - `DocumentOriginalReference(first_submission_date, evidence_text, source_page, source_section)`
  - `DocumentExtraction.snapshot_fields`
  - `DocumentExtraction.original_reference`

- [ ] **Step 1: Write failing OpenDART document-container tests**

In `tests/test_document_source.py`, build in-memory archives and cover:

```python
def test_prepares_one_same_receipt_xml_as_pdf() -> None:
    archive = _document_zip(
        "20260526000523.xml",
        """<?xml version="1.0" encoding="utf-8"?>
        <DOCUMENT><TABLE><TR><TD>회차</TD><TD>20</TD></TR>
        <TR><TD>이사회결의일(결정일)</TD><TD>2026년 05월 26일</TD></TR>
        </TABLE></DOCUMENT>""",
    )

    prepared = prepare_opendart_document(
        archive, "20260526000523"
    )

    assert prepared.filename == "20260526000523.pdf"
    assert prepared.media_type == "application/pdf"
    assert prepared.content.startswith(b"%PDF")
    assert prepared.source_member == "20260526000523.xml"
    assert prepared.source_archive_sha256 == hashlib.sha256(archive).hexdigest()
```

Also reject an outer non-ZIP payload, encrypted entries, symlink entries,
absolute/drive/`..` names, duplicate normalized names, more than one file, a
member not named `{submission_id}.xml`, a member over 4 MiB, invalid UTF-8, and
XML text that contains none of the supported CB section anchors. Assert that
only source text within merged context windows around these anchors is rendered:

```text
최초제출일
정정 전
정정 후
정정사유
사채의 종류
회차
이사회결의일
납입일
사채만기일
전환청구기간
```

- [ ] **Step 2: Run document-source tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_document_source.py
```

Expected: import fails because `signaldart.document_source` does not exist.

- [ ] **Step 3: Implement bounded XML-to-PDF preparation**

Add `reportlab==5.0.0` to `requirements.txt`, install the pinned requirements,
and implement `src/signaldart/document_source.py`.

Use `zipfile.ZipFile(BytesIO(archive_bytes))` without extracting to disk. Require
one regular, unencrypted member named exactly `{submission_id}.xml`, with a
maximum uncompressed size of 4 MiB and a compression ratio no greater than
200:1. Decode only strict UTF-8. Use a non-networking `HTMLParser` subclass to
preserve table-cell and line boundaries; do not resolve XML entities or fetch a
DTD. Select and merge fixed context windows around the anchors listed in Step 1.

Render the selected exact source text to an in-memory PDF with ReportLab's
`UnicodeCIDFont("HYSMyeongJoStd-Medium")`, line wrapping, deterministic section
headers, and page numbers. Do not infer, translate, or normalize values during
rendering. The raw ZIP remains the cache and provenance input; the PDF is only a
bounded provider transport derived from it.

- [ ] **Step 4: Write strict model failures**

Add tests equivalent to:

```python
def test_document_snapshot_field_requires_a_locator() -> None:
    with pytest.raises(ValidationError, match="page or section"):
        DocumentSnapshotField(
            field="bond_round",
            value="20",
            evidence_text="회차 20",
            source_page=None,
            source_section=None,
        )


def test_original_reference_requires_nonblank_evidence_and_locator() -> None:
    reference = DocumentOriginalReference(
        first_submission_date=date(2026, 5, 26),
        evidence_text="최초제출일 2026년 05월 26일",
        source_page=None,
        source_section="정정신고 2번",
    )
    assert reference.first_submission_date == date(2026, 5, 26)
```

Reject duplicate snapshot field paths in one extraction, empty evidence text,
unsupported canonical paths, and an original reference without a locator.

- [ ] **Step 5: Run model tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_models.py -k "document_snapshot or original_reference"
```

Expected: imports fail because the new models do not exist.

- [ ] **Step 6: Add the strict models and warning**

Add `WarningCode.DOCUMENT_BACKED_SPARSE_INPUT`.

Define:

```python
class DocumentSnapshotField(StrictModel):
    field: str
    value: ExchangeValue
    evidence_text: NonBlankString
    source_page: NonNegativeInt | None
    source_section: str | None


class DocumentOriginalReference(StrictModel):
    first_submission_date: date
    evidence_text: NonBlankString
    source_page: NonNegativeInt | None
    source_section: str | None
```

Use the same nonblank and page-or-section validation as
`DocumentChangedField`. Require `field` membership in `F5_CANONICAL_PATHS` and
reject a `None` value. Extend `DocumentExtraction` with immutable default-empty
`snapshot_fields` and optional `original_reference`. Validate unique field paths.

- [ ] **Step 7: Extend the provider JSON schema, parser, and upload boundary**

In `assets/document-extract-schema.json`, add:

```json
{
  "snapshot_fields": [
    {
      "schema_version": "1.0",
      "field": "bond_round",
      "value": "20",
      "evidence_text": "1. 사채의 종류 / 회차 20",
      "source_page": null,
      "source_section": "사채 발행결정 본문"
    }
  ],
  "original_reference": {
    "schema_version": "1.0",
    "first_submission_date": "2026-05-26",
    "evidence_text": "정정대상 공시서류의 최초제출일",
    "source_page": null,
    "source_section": "정정신고 2번"
  }
}
```

Update `normalise_document_extraction` and
`parse_upstage_document_response` to parse canonical dates/numbers for snapshot
fields with the existing `_parse_date` and `_parse_number` rules. Invalid fields
must produce `DocumentExtractionError`; they must not be silently dropped.
Extend the deterministic HTML/Markdown parser aliases for the supported Korean
CB labels and the renderer's `label | value` lines. The Document Parse response
is parsed locally into the internal schema; Document Parse is not asked to
calculate D1-D5 and Solar is not called from this boundary.

Change `DocumentAiSettings.adapter_version`,
`config/config.yaml`, and `UpstageDocumentExtractor.adapter_version` to
`"upstage-document-parse-v2"`. When `document_bytes` starts with a ZIP
signature, call `prepare_opendart_document` and upload its PDF as:

```python
files={
    "document": (
        prepared.filename,
        prepared.content,
        prepared.media_type,
    )
}
```

Keep the cache key bound to the original ZIP bytes plus schema and adapter
versions, not the derived PDF. A malformed nested archive fails through the
existing unavailable-result boundary and is never sent to the provider.
Check a fully validated cache record first in `offline`, `fake`, and
`prefer_live` modes. `prefer_live` calls the provider only on a miss;
`offline`/`fake` never do. A corrupt cache remains preserved, triggers
`AI_CACHE_INVALID`, and may not be overwritten.
Keep parser compatibility for explicit legacy v1 unit fixtures, but make v2 the
default parser. In `scripts/run_agent.py`, construct the unavailable/cache-only
extractor with `settings.document_ai.adapter_version`; otherwise fake/offline
verification would miss the v2 preseeded records.

- [ ] **Step 8: Add parser, upload, and cache tests**

Test realistic `content.html` and `content.markdown` provider responses
containing:

- `bond_round = "20"`;
- `board_decision_date = "2026-05-26"`;
- `payment_date = "2026-06-04"`;
- an original reference date `2026-05-26`;
- section locators for every item.

Assert round-trip equality through `ValidatedJsonCache`. Assert that a changed
source document checksum creates a different cache key. In the injected-session
adapter test, pass an OpenDART ZIP and assert that the multipart file is named
`{submission_id}.pdf`, has `application/pdf`, begins with `%PDF`, and does not
contain the original `PK` archive bytes. Also assert that a second
`prefer_live` call with the same valid cache record makes zero adapter calls.
Update the opt-in integration test to accept an OpenDART document ZIP through
`UPSTAGE_DOCUMENT_PATH` and validate the v2 canonical extraction; keep it
deselected from default pytest.

- [ ] **Step 9: Verify and commit**

Run:

```powershell
python -m pytest -q tests/test_document_source.py tests/test_models.py tests/test_config.py tests/test_cli.py tests/test_document_extraction.py tests/test_ai_cache.py
python -m compileall -q src/signaldart/document_source.py src/signaldart/document_ai.py src/signaldart/schemas.py
git diff --check
git add requirements.txt config/config.yaml src/signaldart/document_source.py `
  src/signaldart/schemas.py assets/document-extract-schema.json `
  src/signaldart/document_ai.py scripts/run_agent.py `
  tests/test_document_source.py tests/test_models.py tests/test_config.py `
  tests/test_cli.py tests/test_document_extraction.py `
  tests/integration/test_upstage_document_ai.py
git commit -m "feat: extract document-backed CB snapshot fields"
```

Expected: all selected tests pass.

---

### Task 4: Declare and Build Sparse Document-Backed Replay Inputs

**Files:**
- Modify: `src/signaldart/schemas.py`
- Modify: `src/signaldart/disclosure_pipeline.py`
- Modify: `src/signaldart/handoff_adapter.py`
- Modify: `scripts/adapt_team_handoff.py`
- Modify: `src/signaldart/replay_loader.py`
- Create: `src/signaldart/document_cache_prep.py`
- Create: `scripts/prepare_document_cache.py`
- Modify: `tests/test_handoff_adapter.py`
- Modify: `tests/test_replay_loader.py`
- Create: `tests/test_document_cache_prep.py`

**Interfaces:**
- Produces:
  - `ReplayCorrectionLink(original_submission_id, correction_submission_ids)`
  - `HandoffStagePlan.document_backed_submission_ids`
  - `HandoffStagePlan.correction_links`
  - matching optional fields on `ReplayManifest`
  - `build_cb_snapshot(..., document_backed_sparse: bool = False)`
  - `prepare_document_cache(bundle, stage_plan, cache_root, extractor) -> tuple[str, ...]`
  - `build_replay_case(..., preseeded_document_cache_root: Path | None = None)`

- [ ] **Step 1: Write failing stage-plan validation tests**

Add:

```python
def test_stage_plan_accepts_explicit_document_backed_chain() -> None:
    plan = HandoffStagePlan(
        case_id="correction-case",
        scope=AnalysisScope.WATCHLIST,
        watchlist_path="config/watchlist.csv",
        document_backed_submission_ids=(
            "20260526000523",
            "20260602000430",
        ),
        correction_links=(
            ReplayCorrectionLink(
                original_submission_id="20260526000523",
                correction_submission_ids=("20260602000430",),
            ),
        ),
        stages=(
            ReplayStage(
                name="T1",
                as_of_datetime=datetime.fromisoformat(
                    "2026-05-26T23:59:59+09:00"
                ),
                visible_submission_ids=("20260526000523",),
            ),
            ReplayStage(
                name="T2",
                as_of_datetime=datetime.fromisoformat(
                    "2026-06-02T23:59:59+09:00"
                ),
                visible_submission_ids=(
                    "20260526000523",
                    "20260602000430",
                ),
            ),
        ),
    )
    assert plan.correction_links[0].original_submission_id == "20260526000523"
```

Reject document-backed IDs outside final visibility, linked corrections outside
visibility, one correction in two links, original IDs used as corrections, and
links whose original first appears after a correction.

- [ ] **Step 2: Run tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_handoff_adapter.py -k "document_backed or correction_link"
```

Expected: the new fields and model are absent.

- [ ] **Step 3: Add sparse closure to the adapter**

Build maps of verified document IDs and consolidated target disclosures.
For every required stage ID:

```python
if submission_id in cb_by_id:
    continue
if submission_id not in plan.document_backed_submission_ids:
    missing_cb.append(submission_id)
elif submission_id not in document_ids:
    missing_documents.append(submission_id)
else:
    disclosure = disclosures_by_id[submission_id]
    cb_by_id[submission_id] = {
        "rcept_no": submission_id,
        "corp_code": disclosure["corp_code"],
    }
```

Do not synthesize any CB term. Serialize
`document_backed_submission_ids` and `correction_links` into `ReplayManifest`.

- [ ] **Step 4: Mark sparse snapshots at normalization**

Extend:

```python
def build_cb_snapshot(
    row: Mapping[str, object],
    submission: DisclosureSummary,
    *,
    document_backed_sparse: bool = False,
) -> CBSubmissionSnapshot:
```

When true, append `DOCUMENT_BACKED_SPARSE_INPUT` and leave every missing
canonical field absent with no source.

- [ ] **Step 5: Validate artifact closure in the Replay Loader**

For every document-backed ID, require:

- membership in the final stage visibility;
- a normalized target CB disclosure;
- a `documents/{submission_id}.zip` manifest artifact;
- a sparse or structured CB row with matching corporation context.

For every correction link, require one original disclosure, correction report
flags on every correction, same corporation, chronological order, and cumulative
visibility.

- [ ] **Step 6: Add adapter and loader tests**

Use the existing handoff fixture writer to prove:

1. explicit document-backed missing CB succeeds;
2. missing CB without declaration fails;
3. declaration without a document fails;
4. an `014` omission cannot be declared document-backed;
5. emitted sparse snapshots contain only identity, empty F5 fields, and the
   sparse warning;
6. a linked correction from another corporation fails;
7. existing synthetic and structured fixtures load unchanged.

- [ ] **Step 7: Write failing preseeded-cache preparation tests**

In `tests/test_document_cache_prep.py`, use an injected fake extractor and prove
that the extraction set is exactly the union of the declared sparse IDs and all
correction IDs in `correction_links`. For the real chain shape this is:

```python
assert prepared_ids == (
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
)
```

Require both stable keys for every sparse ID. Require each linked correction's
`original_reference.first_submission_date` to match the original disclosure's
receipt date. Assert one validated `document_ai` cache record per ID and no
provider call on an idempotent rerun.

Extend `tests/test_handoff_adapter.py` to prove that
`preseeded_document_cache_root` copies only those exact validated records into
`ai_cache/document_ai/`, lists them in the Replay manifest, and rejects a
missing, corrupt, symlinked, wrong-submission, wrong-schema, or wrong-adapter
record. The adapter must still work without a cache for cases that have no
document-backed input.

- [ ] **Step 8: Implement cache preparation and final-case seeding**

`src/signaldart/document_cache_prep.py` must:

1. use verified document bytes from `HandoffBundle`;
2. calculate each key with the original ZIP bytes, schema `1.0`, and adapter
   version `upstage-document-parse-v2`;
3. call `extract_with_cache` in `prefer_live` mode through an injected
   extractor;
4. enforce the sparse stable-key and correction-reference rules before
   returning success;
5. be idempotent through `ValidatedJsonCache`.

The CLI reads `UPSTAGE_API_KEY`, accepts `--handoff-root`, `--stage-plan`,
`--cache-root`, and optional `--endpoint`, and never prints the credential.

Extend `build_replay_case` and `scripts/adapt_team_handoff.py` with optional
`--preseeded-document-cache-root`. Reopen each exact cache record as a real,
unlinked regular file, revalidate it with `ValidatedJsonCache.read`, then add
its unchanged bytes to the generated case and manifest. Never copy an entire
cache directory by enumeration. A plan with document-backed IDs must fail
closed when this root is absent; plans with no document-backed IDs retain the
current cache-free path.

- [ ] **Step 9: Verify and commit**

Run:

```powershell
python -m pytest -q tests/test_handoff_adapter.py tests/test_replay_loader.py tests/test_document_cache_prep.py tests/test_cb_normalization.py tests/test_models.py
python -m compileall -q src/signaldart/handoff_adapter.py src/signaldart/replay_loader.py src/signaldart/document_cache_prep.py scripts/prepare_document_cache.py
git diff --check
git add src/signaldart/schemas.py src/signaldart/disclosure_pipeline.py `
  src/signaldart/handoff_adapter.py scripts/adapt_team_handoff.py `
  src/signaldart/replay_loader.py src/signaldart/document_cache_prep.py `
  scripts/prepare_document_cache.py tests/test_handoff_adapter.py `
  tests/test_replay_loader.py tests/test_document_cache_prep.py
git commit -m "feat: admit explicit document-backed Replay submissions"
```

Expected: all selected tests pass.

---

### Task 5: Enrich Sparse Inputs Before Source-Backed Event Matching

**Files:**
- Modify: `src/signaldart/event_registry.py`
- Modify: `src/signaldart/runner.py`
- Modify: `tests/test_correction_matching.py`
- Modify: `tests/test_idempotency.py`

**Interfaces:**
- Consumes: Task 3 document snapshot fields and Task 4 correction links.
- Produces:
  - `match_linked_correction(disclosure, snapshot, registry, original_submission_id) -> MatchResult`
  - `_apply_document_snapshot_fields(snapshot, extraction) -> CBSubmissionSnapshot`
  - an internal `_DocumentBackedInputError` marker for recoverable sparse-input
    partial output

- [ ] **Step 1: Write the explicit-link matcher test**

Add:

```python
def test_document_link_matches_exact_original_even_when_board_date_changed() -> None:
    registry = EventRegistry(events=[_event(
        original_submission_id="20260526000523",
        corp_code="00101044",
        bond_round="20",
        board_decision_date=date(2026, 5, 26),
    )])
    correction = _disclosure(
        submission_id="20260623000426",
        corp_code="00101044",
        is_correction=True,
        receipt_date=date(2026, 6, 24),
    )
    snapshot = _snapshot(
        submission_id="20260623000426",
        corp_code="00101044",
        bond_round="20",
        board_decision_date=date(2026, 6, 23),
        receipt_date=date(2026, 6, 24),
    )

    result = match_linked_correction(
        correction,
        snapshot,
        registry,
        "20260526000523",
    )

    assert result.matched is True
    assert result.event is not None
    assert result.event.original_submission_id == "20260526000523"
```

Reject missing original IDs, non-correction disclosures, cross-corporation links,
and nonchronological corrections.

- [ ] **Step 2: Run matcher tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_correction_matching.py -k linked
```

Expected: `match_linked_correction` is missing.

- [ ] **Step 3: Implement exact linked matching**

Select exactly one registry event by `original_submission_id`. Validate version
identity, corporation, correction flag, and chronology. Apply the snapshot with
`apply_snapshot`. Never fall back to date/name similarity inside this function.

- [ ] **Step 4: Write the pre-match fake-Document-AI acceptance test**

Create a two-stage case with:

- original `20260526000523`;
- corrections `20260602000430`, `20260619000567`,
  `20260623000426`, and `20260629000396`;
- all but the latest represented by sparse rows;
- a fake extractor returning snapshot fields, original reference
  `2026-05-26`, and page/section locators.

Assert:

```python
assert t1.run_status is RunStatus.SUCCESS
assert t1.new_submissions_found == 1
assert t2.run_status is RunStatus.SUCCESS
assert t2.new_submissions_found == 4
state, registry = harness.state_store.load("document-backed-chain")
assert state.processed_submission_ids == [
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
]
assert registry.events[0].event_id == "CB-00101044-20260526-20"
assert registry.events[0].correction_count == 4
assert rerun.new_submissions_found == 0
assert fake_extractor.calls == [
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
]
```

Add a failure-path test in which the sparse T1 extraction is unavailable.
Require `PARTIAL_SUCCESS`, six schema-valid output files, an empty registry,
unchanged processed IDs, one `submission_processing` failure, and
`DOCUMENT_EXTRACTION_UNAVAILABLE`; no event or canonical field may be invented.
Add a T2 failure test in which the first linked correction fails and all later
members of that declared chain are deferred rather than applied out of order.

- [ ] **Step 5: Run the acceptance test to verify RED**

Run:

```powershell
python -m pytest -q tests/test_idempotency.py -k document_backed_chain
```

Expected: the original sparse submission cannot be enriched before matching.

- [ ] **Step 6: Move sparse Document AI enrichment before matching**

In `_process_new_submission`:

1. detect `DOCUMENT_BACKED_SPARSE_INPUT`;
2. make `_extract_document.call_required` true for that sparse input even when
   it is an original rather than a correction;
3. call `_extract_document` before `match_or_create_event`;
4. require a usable extraction containing both `bond_round` and
   `board_decision_date`;
5. apply `snapshot_fields` with a
   `SourceLocation` whose type is `document_ai`, whose path is the exact
   `documents/{submission_id}.zip`, whose SHA-256 equals that manifest entry,
   and whose page or section comes from the extraction;
6. for a linked sparse correction, require
   `original_reference.first_submission_date` to equal the linked original
   disclosure date and require its locator;
7. call `match_linked_correction`;
8. reuse the same `DocumentExtractionResult` for changed-field and prior
   before-value enrichment after matching.

If AI is unavailable, snapshot fields lack a stable key, or the original
reference contradicts the manifest link, raise the internal
`_DocumentBackedInputError`. The runner records a partial failure and does not
create or mutate an event.
Permit the normal reporting path to publish a zero-event portfolio and run log
when every failure is one of these explicitly declared sparse-input failures;
retain the existing fail-closed all-analysis-failed behavior for structured
inputs and unrelated exceptions.

Structured submissions not named in
`document_backed_submission_ids` retain the existing call order and matching
behavior. In particular, the final structured `20260629000396` correction uses
the normal stable-key matcher after the prior sparse correction has established
the changed board-decision date; its manifest link remains a validated
provenance declaration, not a matching override.

Extend `_should_defer_correction` with the manifest's ordered correction link:
once one linked predecessor fails in the current stage, every later member of
that same chain receives a `dependency_resolution` failure. Do not rely on
stable-key comparison for sparse rows whose keys are intentionally absent before
Document AI enrichment.

- [ ] **Step 7: Verify regression and commit**

Run:

```powershell
python -m pytest -q tests/test_correction_matching.py tests/test_idempotency.py tests/test_replay_integration.py tests/test_document_extraction.py
python -m compileall -q src/signaldart/event_registry.py src/signaldart/runner.py
git diff --check
git add src/signaldart/event_registry.py src/signaldart/runner.py `
  tests/test_correction_matching.py tests/test_idempotency.py
git commit -m "feat: match document-backed correction chains"
```

Expected: all selected tests pass, including T1/T2/T2.

---

### Task 6: Add the Two Real Stage Plans and Build Local Cases

**Files:**
- Create: `config/replay-stages/watchlist-8-snapshot-20260728.yaml`
- Create: `config/replay-stages/watchlist-8-correction-replay-20260728.yaml`
- Create: `tests/test_real_stage_plans.py`
- Local ignored input: `data/raw/handoff/20260728T093516Z-d82ba332`
- Local ignored outputs:
  - `replay/cases/watchlist-8-snapshot-20260728`
  - `replay/cases/watchlist-8-correction-replay-20260728`

**Interfaces:**
- Consumes: Tasks 2, 4, and 5.
- Produces: two checksum-bound Replay cases without modifying the source bundle.

- [ ] **Step 1: Add the exact snapshot plan**

Write:

```yaml
case_id: watchlist-8-snapshot-20260728
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: []
document_backed_submission_ids: []
correction_links: []
stages:
  - name: T1
    as_of_datetime: "2026-07-28T23:59:59+09:00"
    visible_submission_ids:
      - "20200527000474"
      - "20210701000253"
      - "20210709000260"
      - "20220517000287"
      - "20220524000416"
      - "20220524000430"
      - "20220531002890"
      - "20221208000434"
      - "20230413000938"
      - "20230421000538"
      - "20231227000001"
      - "20240304000416"
      - "20240625000315"
      - "20240626000144"
      - "20240704000504"
      - "20240718000460"
      - "20250321000005"
      - "20250509000750"
      - "20250526000361"
      - "20250624000407"
      - "20250820000179"
      - "20250924000387"
      - "20251016000361"
      - "20251119000290"
      - "20251127001427"
      - "20260106000610"
      - "20260106000614"
      - "20260106000615"
      - "20260106000616"
      - "20260319001394"
      - "20260324000598"
      - "20260326000996"
      - "20260406004232"
      - "20260407003007"
      - "20260518000353"
      - "20260521000583"
      - "20260521000775"
      - "20260529002378"
      - "20260601000870"
      - "20260629000396"
      - "20260707000469"
      - "20260723000519"
```

- [ ] **Step 2: Add the exact correction plan**

Write:

```yaml
case_id: watchlist-8-correction-replay-20260728
scope: watchlist_8_companies
watchlist_path: config/watchlist.csv
history_seed_submission_ids: []
document_backed_submission_ids:
  - "20260526000523"
  - "20260602000430"
  - "20260619000567"
  - "20260623000426"
correction_links:
  - original_submission_id: "20260526000523"
    correction_submission_ids:
      - "20260602000430"
      - "20260619000567"
      - "20260623000426"
      - "20260629000396"
stages:
  - name: T1
    as_of_datetime: "2026-05-26T23:59:59+09:00"
    visible_submission_ids:
      - "20260526000523"
  - name: T2
    as_of_datetime: "2026-06-29T23:59:59+09:00"
    visible_submission_ids:
      - "20260526000523"
      - "20260602000430"
      - "20260619000567"
      - "20260623000426"
      - "20260629000396"
```

- [ ] **Step 3: Add static plan tests**

Assert:

```python
def test_real_snapshot_plan_has_exactly_42_structured_submissions() -> None:
    plan = load_stage_plan(
        ROOT / "config/replay-stages/watchlist-8-snapshot-20260728.yaml"
    )
    assert len(plan.stages) == 1
    assert len(plan.stages[0].visible_submission_ids) == 42
    assert plan.document_backed_submission_ids == ()


def test_real_correction_plan_is_cumulative_and_source_linked() -> None:
    plan = load_stage_plan(
        ROOT
        / "config/replay-stages/watchlist-8-correction-replay-20260728.yaml"
    )
    assert [stage.name for stage in plan.stages] == ["T1", "T2"]
    assert len(plan.stages[0].visible_submission_ids) == 1
    assert len(plan.stages[1].visible_submission_ids) == 5
    assert plan.correction_links[0].original_submission_id == "20260526000523"
```

- [ ] **Step 4: Verify plan tests and commit tracked files**

Run:

```powershell
python -m pytest -q tests/test_real_stage_plans.py tests/test_handoff_adapter.py
git diff --check
git add config/replay-stages/watchlist-8-snapshot-20260728.yaml `
  config/replay-stages/watchlist-8-correction-replay-20260728.yaml `
  tests/test_real_stage_plans.py
git commit -m "data: define verified handoff Replay stages"
```

- [ ] **Step 5: Import the received source ZIP**

Run:

```powershell
python scripts/import_handoff_bundle.py `
  --archive "C:\Users\ss020\OneDrive\ドキュメント\카카오톡 받은 파일\signaldart-handoff (1).zip" `
  --destination-root data/raw/handoff `
  --sha256 e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d
```

Expected:

```text
bundle_id=20260728T093516Z-d82ba332
root=C:\Users\ss020\바탕 화면\upstage_harness\Upstage_Harness_Engineering\data\raw\handoff\20260728T093516Z-d82ba332
archive_sha256=e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d
```

- [ ] **Step 6: Build the cache-free snapshot case**

Run:

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-snapshot-20260728.yaml `
  --watchlist config/watchlist.csv `
  --output-root replay/cases
```

Expected: the command prints one new case path. Repeating it exits 2 with
`Replay case already exists`. Do not build the correction case yet: its final
immutable construction is intentionally deferred until Task 8 has produced and
validated the five preseeded Document AI cache records.

- [ ] **Step 7: Verify immutable source and the snapshot loader round trip**

Calculate the raw tree hashes before and after case generation and require
equality. Then run:

```powershell
python -c "from pathlib import Path; from signaldart.replay_loader import load_replay_case; b=load_replay_case(Path('replay/cases'),'watchlist-8-snapshot-20260728','T1'); print(len(b.disclosures), len(b.cb_records))"
```

Expected:

```text
42 42
```

---

### Task 7: Document the Source Boundary and Run Offline Verification

**Files:**
- Create: `references/sources-and-licenses.md`
- Create: `docs/handoff-20260728-verification.md`
- Modify: `README.md`
- Modify: `scripts/verify_submission.py`
- Modify: `tests/test_submission_package.py`

**Interfaces:**
- Consumes: verified outputs from Tasks 1-6.
- Produces: reproducible commands, bounded claims, and a fail-closed real golden
  inventory entry for `watchlist-8-correction-replay-20260728`.

- [ ] **Step 1: Write failing golden-inventory gate tests**

In `tests/test_submission_package.py`, prove:

1. `watchlist-8-correction-replay-20260728` is recognized as a real
   watchlist-scope golden case rather than as synthetic input;
2. it fails closed without a valid `human_verified` T1/T2 expectation;
3. it fails when any of its five submission IDs is absent from
   `references/sources-and-licenses.md`;
4. it fails when T1/T2 use different event IDs or counts other than `0` and
   `4`;
5. the existing eight pilot cases remain required and unchanged.

Execution note (2026-07-29): the planned
`watchlist_8_companies_20260728` golden case was never produced in the
handoff or local Replay inventory. The approved watchlist-scope golden case is
`watchlist-8-correction-replay-20260728`; the one-stage
`watchlist-8-snapshot-20260728` remains outside the T1/T2 golden contract.

- [ ] **Step 2: Run gate tests to verify RED**

Run:

```powershell
python -m pytest -q tests/test_submission_package.py -k "golden_inventory or human_review"
```

Expected: the new correction case is rejected as absent from the approved real
golden inventory.

- [ ] **Step 3: Extend the fail-closed real inventory**

Add:

```python
_CORRECTION_REPLAY_CASE_ID = "watchlist-8-correction-replay-20260728"
_APPROVED_REAL_GOLDEN_CASE_IDS = frozenset(
    {
        *_PILOT_CASE_IDS,
        _CORRECTION_REPLAY_CASE_ID,
    }
)
```

Use that set in `_validate_source_and_expectation_gate`. Extend
`_validate_real_scope_inventory` to load the correction-case manifest, require
watchlist scope, exact cumulative T1/T2 visibility `{1, 5}`, and the exact five
submission IDs from Task 6. Keep the existing pilot inventory checks. Do not
add the one-stage 42-row snapshot case to the golden inventory because the
current submission gate requires human-reviewed T1/T2 expectations.

- [ ] **Step 4: Write source and claim-boundary documentation**

Record:

- official source: `https://opendart.fss.or.kr/`;
- official Upstage Document Parse product/API documentation used for the
  PDF input path;
- ReportLab 5.0.0 and its BSD license as the XML-to-PDF implementation
  dependency;
- endpoints from the manifest;
- bundle ID and both received SHA-256 values;
- query range `2020-01-01` through `2026-07-28`;
- 8 manifest companies, 173 target rows, 42 structured same-receipt rows,
  148 document archives, 25 document `014` results, 34 successful financial
  response files, and 15 financial `013` files;
- OpenDART source terms must be reviewed before committing a representative
  source document;
- no market-wide or predictive-performance claim is permitted.

- [ ] **Step 5: Add README commands**

Document the exact import and snapshot-adapt commands from Task 6 and the
credential-gated cache-prepare/final-correction-adapt commands from Task 8.
State:

- snapshot case contains 42 structured submissions and may report unmatched
  corrections;
- correction case requires Document AI before the sparse original can become an
  event;
- Solar failure falls back to deterministic text;
- `T2` is rerun without resetting state to test idempotency.

- [ ] **Step 6: Write the verification record**

Include the commands and actual exit codes for:

```powershell
python -m pytest -q
python -m compileall -q src scripts
git diff --check
git status --short
```

Also record that the real correction acceptance remains credential-gated until
Task 8. Do not label that gate as passed before the live commands succeed.

- [ ] **Step 7: Run full offline verification**

Run:

```powershell
python -m pytest -q
python -m compileall -q src scripts
git diff --check
git status --short
```

Expected: test exit 0, compile exit 0, no diff-check errors, and only the
intended documentation changes before commit.

- [ ] **Step 8: Commit documentation and gate changes**

Run:

```powershell
git add README.md references/sources-and-licenses.md `
  docs/handoff-20260728-verification.md scripts/verify_submission.py `
  tests/test_submission_package.py
git commit -m "docs: record verified handoff source boundary"
```

---

### Task 8: Run Credential-Gated Document AI and Solar Acceptance

**Files:**
- Runtime-only: environment variables, `state/replay`, `outputs`, AI cache.
- Generated immutable case:
  `replay/cases/watchlist-8-correction-replay-20260728`.
- Generated after human review: `replay/cases/watchlist-8-correction-replay-20260728/expected.yaml`

**Interfaces:**
- Consumes: `UPSTAGE_API_KEY`, `UPSTAGE_DOCUMENT_AI_URL` when overriding the
  Document AI default, and `UPSTAGE_SOLAR_URL`.
- Produces: five validated preseeded Document AI records, successful T1,
  successful T2, zero-new-work T2 rerun, evidence, deterministic signals, and
  grounded/fallback narrative outputs.

- [ ] **Step 1: Check credentials without printing values**

Run:

```powershell
[pscustomobject]@{
  UpstageApiKeySet = [bool](Get-Item Env:UPSTAGE_API_KEY -ErrorAction SilentlyContinue)
  DocumentAiUrlSet = [bool](Get-Item Env:UPSTAGE_DOCUMENT_AI_URL -ErrorAction SilentlyContinue)
  SolarUrlSet = [bool](Get-Item Env:UPSTAGE_SOLAR_URL -ErrorAction SilentlyContinue)
}
```

Required: `UpstageApiKeySet=True` and `SolarUrlSet=True`. A missing optional
Document AI URL uses the client default. If either required value is absent,
stop this task and report the external credential gate without changing code or
claiming live acceptance.

- [ ] **Step 2: Prepare the five source-bound Document AI cache records**

Run:

```powershell
python scripts/prepare_document_cache.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-correction-replay-20260728.yaml `
  --cache-root state/cache
```

Add `--endpoint $env:UPSTAGE_DOCUMENT_AI_URL` only when that variable is set.
Expected: the command reports exactly the five submission IDs from Task 4 as
`source=live`, each record validates, every sparse input has bond round and
board decision date, and all four corrections corroborate first submission
date `2026-05-26`.

Run the same command again. Expected: the same five IDs report `source=cache`
and the injected HTTP session records zero additional provider calls.

- [ ] **Step 3: Build and round-trip the final correction case**

Run:

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-correction-replay-20260728.yaml `
  --watchlist config/watchlist.csv `
  --preseeded-document-cache-root state/cache `
  --output-root replay/cases

python -c "from pathlib import Path; from signaldart.replay_loader import load_replay_case; r=Path('replay/cases'); print([len(load_replay_case(r,'watchlist-8-correction-replay-20260728',s).disclosures) for s in ('T1','T2')])"
```

Expected: one new immutable case, loader counts `[1, 5]`, and its manifest
contains five checksum-bound `ai_cache/document_ai/*.json` records. Repeating
the adapter command exits 2 with `Replay case already exists`.

- [ ] **Step 4: Run T1 from a clean case state**

Run:

```powershell
python scripts/run_agent.py `
  --case-id watchlist-8-correction-replay-20260728 `
  --stage T1 `
  --reset-state
```

Expected: `SUCCESS`, one processed submission, event ID
`CB-00101044-20260526-20`, and a preseeded Document AI cache source for the
sparse original. No OpenDART network request is made.

- [ ] **Step 5: Run T2**

Run:

```powershell
python scripts/run_agent.py `
  --case-id watchlist-8-correction-replay-20260728 `
  --stage T2
```

Expected: `SUCCESS`, four newly processed corrections, the same event ID,
`correction_count=4`, and source-backed schedule/conversion changes. The final
snapshot uses bond round `20`, payment date `2026-07-01`, maturity date
`2029-07-01`, conversion start `2027-07-01`, and conversion end `2029-06-01`.

- [ ] **Step 6: Rerun T2 without resetting**

Run the same T2 command again.

Expected: `SUCCESS` with zero newly processed submissions, no duplicate event,
and no Document AI or second Solar provider call for unchanged cached inputs.

- [ ] **Step 7: Perform human source review and create the golden expectation**

The user reviews the five OpenDART XML documents and the Document AI evidence
anchors. After the user confirms the values in Steps 2-3, write
`expected.yaml` with:

- `verification.status: human_verified`;
- the user's reviewer name and the current timezone-aware verification time;
- event ID `CB-00101044-20260526-20`;
- T1 correction count `0`;
- T2 correction count `4`;
- the source-confirmed signal states, evidence claim codes, material changes,
  changed dimensions, warnings, and portfolio counts from the validated output.

No agent may set `human_verified` before this review occurs.

- [ ] **Step 8: Run submission verification**

Run:

```powershell
python scripts/verify_submission.py `
  --case-id watchlist-8-correction-replay-20260728
```

Expected: every verification line is `PASS`, including checksum, cutoff,
evidence coverage, numeric traceability, rerun duplicate rate, scope separation,
secret scan, and no-Live-claim checks.

- [ ] **Step 9: Final repository verification**

Run:

```powershell
python -m pytest -q
python -m compileall -q src scripts
git diff --check
git status --short --branch
```

Expected: tests and compilation exit 0. Raw data, generated runtime state,
outputs, and credentials remain untracked. Keep the generated correction case
and `expected.yaml` local and ignored unless the user separately confirms that
the OpenDART source/reuse review permits committing the complete representative
case; never commit an orphan `expected.yaml` without its checksum-bound case.
