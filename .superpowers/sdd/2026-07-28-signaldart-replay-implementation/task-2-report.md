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

## Final schema-contract fix wave

### RED verification

The complete adversarial regression wave was added before production edits:

```text
python -m pytest tests/test_models.py -q
28 failed, 59 passed
```

The failures exercised the missing D1/D2 cutoff identity, conflict transport,
financial lineage detail, D6/context binding, correction/F5 consistency,
event-history disjointness, replay visibility, portfolio isolation, and
JSON-safety boundaries. Two implementation-time edge cases also received their
own RED runs before fixes: mismatched OCF duration semantics and wrong
date/Decimal direction after JSON serialization each failed one focused test.

### Changes and decisions

- Bound D1 receipt date and correction metadata to the latest D2 snapshot and
  D3 history before accepting the D4 handoff. Withdrawal disclosures now
  require an explicitly sourced `WITHDRAWN` latest/event status.
- Added per-field unresolved structured/document conflicts with two distinct
  JSON-safe candidates and current-submission source locations. Conflicted
  paths remain present but have no adopted value/source, and the conflict
  warning is present exactly when conflicts exist.
- Constrained OpenDART report codes and CFS/OFS divisions. Financial lineage
  now records report/division, canonical concept and amount field, currency,
  current/prior role, instant/cumulative period boundaries, and precise source
  location. Snapshot validation enforces canonical amount fields and
  same-boundary/same-duration OCF comparisons.
- Added one canonical D2 path-to-dimension map. Noncanonical, mislabelled,
  unchanged, and `bond_round` changes are rejected; metadata-only counterparty
  changes remain non-material. Numeric/date directions are checked for Python
  values and their JSON representations.
- Bound `AnalysisContext` to the event's latest and immediately previous
  snapshots and to matching change-vector IDs. Original filings cannot carry a
  previous snapshot/vector.
- Enforced correction-kind pairing, unique signal codes, and original versus
  corrected F5 applicability.
- Enforced unique event IDs and disjoint submission histories in registries and
  complete F1 handoffs.
- Added the approved replay `watchlist_path`, ordered timezone-aware cumulative
  stages, manifest/bundle context identity, stage-visible CB records, and
  stage-date-bounded financial candidates.
- Isolated D7/D8 metrics by parent run/scope, date order, canonical dimension,
  and unique metric identity.
- Replaced exchange-facing `Any` values with recursive JSON values plus
  serializable domain scalars where required, and rejected non-finite numbers
  before they can be serialized as JSON `null`. Runtime-only dependency
  objects remain explicitly outside the exchange contract.
- Corrected the data dictionary to describe assignment freezing accurately and
  to use original filing dates in the exact inclusive
  `[as_of_date - 364 days, as_of_date]` F1 interval.

`src/signaldart/schemas.py` remains the sole definition surface and
`src/signaldart/models.py` remains an unchanged compatibility re-export. No
signal calculations, external services, reporting, state, or runner behavior
were added.

### GREEN verification

```text
python -m pytest tests/test_models.py -q
105 passed

python -m pytest -q
105 passed

python -m compileall -q src
exit 0

git diff --check
exit 0
```

### Final self-review

Reviewed the full `main`-to-working-tree contract against the Critical, all
eight Important, and both Minor findings. Confirmed every class definition
remains in `schemas.py`, the approved JSON fixture validates with full D4
lineage, and schema generation plus `models.py` re-export identity succeed for
the changed public records. No out-of-scope implementation was found.

An independent pre-completion review found four additional edge cases. A
focused RED run produced `14 failed, 88 passed`; the follow-up validators now
enforce report-code-specific cumulative durations, reject whitespace-only
source locators and non-finite exchange numbers, and require
`appeared`/`disappeared` for one-sided numeric/date changes. A final one-test
RED check also caught non-finite numeric strings in canonical numeric changes;
parsed `Decimal` endpoints must now be finite.
