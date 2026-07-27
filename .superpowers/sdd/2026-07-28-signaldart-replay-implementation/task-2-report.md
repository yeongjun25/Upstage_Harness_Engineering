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
