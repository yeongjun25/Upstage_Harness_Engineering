# Task 2 report — Canonical Models and Serialization

## Result

Implemented the canonical, frozen Pydantic v2 SignalDART contract in
`src/signaldart/schemas.py`. `src/signaldart/models.py` is only a compatibility
re-export, so definitions cannot diverge. The scoped work includes minimal
packaging, public contract tests, a validated JSON handoff fixture, and
collection guidance.

## RED verification

Command run before changing production code:

```text
python -m pytest tests/test_models.py -q
```

Result: RED (`1 error during collection`): `ModuleNotFoundError: No module
named 'signaldart'`. The skeleton had no package initialiser or pytest `src`
path setup. This established the requested pre-implementation failing run; the
minimal setup was then added alongside the Pydantic implementation.

## GREEN verification

Focused command:

```text
python -m pytest tests/test_models.py -q
16 passed in 0.30s
```

Full command:

```text
python -m pytest -q
16 passed in 0.44s
```

`git diff --check` was also run with no whitespace errors.

## Files changed

- `src/signaldart/schemas.py` — canonical strict/frozen models, enums,
  source/version history validation, D6 derivation/validation, and handoff
  validation.
- `src/signaldart/models.py` — compatibility re-export only.
- `src/signaldart/__init__.py`, `pyproject.toml`, `requirements.txt` — minimal
  package/test setup.
- `tests/test_models.py`, `tests/factories.py`, `tests/__init__.py` — public
  contract tests and factories.
- `tests/fixtures/valid_analysis_input.json` — valid D1 + D3/D2-history
  handoff fixture.
- `references/data-dictionary.md`, `README.md` — generation and name-mapping
  guidance.

## Decisions

- Dates use `date`; JSON decimal values round-trip as `Decimal`.
- CB monetary terms use non-negative integer validation; financial cash-flow
  fields remain signed integers.
- `field_presence` retains the authoritative present/null distinction and
  `sources` maps canonical dotted paths to `SourceLocation` records.
- A `CorrectionChangeVector` derives dimension flags/count from detailed
  changes if omitted, and rejects supplied inconsistent flags/count.
- `AnalysisInputBundle` rejects corp-code and latest-submission mismatches
  across the D1/D3/D4 handoff.

## Self-review

Checked the field inventory against the task brief, confirmed legacy raw
`rcept_no` names are not accepted by strict public models, verified the
compatibility module has no duplicate definitions, and inspected the final
diff for whitespace errors. No signal calculations, OpenDART calls, Document
AI calls, Solar calls, reporting, or runner behavior were added.

## Review fix round 1/5

### RED verification

Before production changes for this round:

```text
python -m pytest tests/test_models.py -q
ERROR: cannot import name 'ConfidenceLevel' from 'signaldart.schemas'
```

The new regression suite was intentionally added first; collection failed
because the new confidence contract did not yet exist.

### Changes and decisions

- `StrictModel` now enables Pydantic strict validation. Python coercions such
  as `is_correction=1` are rejected, while JSON ISO dates and Decimal strings
  still round-trip.
- D2 defines the complete canonical F5 path set. `field_presence` is required
  to contain exactly that set; `false` means absent and `true` plus `null`
  means explicitly present-null. `sources` must contain exactly the present
  paths and each source must identify the same D2 submission version.
- D3 histories are strictly ordered by `(receipt_date, submission_id)` and
  reject duplicates/reversals.
- D6 keeps metadata-only counterparty changes out of material dimensions and
  derives/validates the separate `counterparty_metadata_changed` flag.
- F1 handoffs declare `f1_history_complete`. Complete history includes the
  actual current event exactly once plus unique events in the trailing 365-day
  window; incomplete history remains representable.
- Added normalized-report and F1–F5 literals, lossless text option terms,
  D4 financial receipt/as-of guards, replay-only run mode and boolean output
  flags, and `ConfidenceLevel` for extraction/evidence confidence.
- The fixture now supplies D2 path-level provenance/version metadata, a
  current and prior F1 event, and a dated non-null D4 lineage.

### GREEN verification

```text
python -m pytest tests/test_models.py -q
31 passed in 0.30s

python -m pytest -q
31 passed in 0.43s
```

`git diff --check` and `python -m compileall -q src` both completed with exit
code 0. A final self-review confirmed every open Important reviewer finding
and all controller-confirmed contract gaps above have dedicated coverage; no
signal or external-service behavior was added.

## Review fix round 2/5

### RED verification

Before production changes for this round:

```text
python -m pytest tests/test_models.py -q
6 failed, 31 passed
```

The failures covered duplicate D3 IDs, inactive D2 status semantics, missing
source locators, the F1 day-365/original-filing boundary, and missing D4
lineage validation.

### Changes and decisions

- D3 rejects duplicate `submission_id` values directly, independently of the
  chronological `(receipt_date, submission_id)` order check.
- Complete F1 history is the inclusive calendar interval
  `[as_of_date - 364 days, as_of_date]`, measured from each event's original
  snapshot receipt date rather than its latest correction.
- D2 `status` is now nullable, canonical, presence-tracked, and sourced. An
  absent status remains distinct from an explicitly present `ACTIVE` status.
- `SourceLocation` now requires a usable field locator: `source_path`, `page`,
  or `section`.
- Each non-null financial fact requires exactly one same-concept lineage with
  the snapshot's financial submission ID and identical normalized value.
- The published handoff fixture now explicitly marks and sources active D2
  statuses for every supplied snapshot.

### GREEN verification

```text
python -m pytest tests/test_models.py -q
37 passed in 0.43s

python -m pytest -q
37 passed in 0.42s
```

`git diff --check` and `python -m compileall -q src` both completed with exit
code 0. Self-review confirmed the fixture has explicit status provenance and
one matching lineage for its populated `assets_current` fact.
