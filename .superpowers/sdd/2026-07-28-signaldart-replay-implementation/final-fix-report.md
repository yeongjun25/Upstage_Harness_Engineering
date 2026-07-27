# Final schema-contract fix report

## Result

Completed the single final fix wave for the SignalDART canonical schema
contract. The Critical future-financial cutoff issue, all eight Important
findings, and both Minor documentation-truthfulness findings are covered by
regression tests and schema/documentation changes.

## Contract changes

- D1 receipt date and correction metadata now bind to latest D2/D3 identity;
  D4 remains tied to the same cutoff.
- D2 carries unresolved structured/document conflicts without silently
  selecting a value and propagates the canonical conflict warning.
- D4 report/division, concept, amount field, currency, period, and raw source
  lineage are explicit and cross-validated, including report-code-specific
  cumulative duration and annual/interim OCF rules.
- D6 accepts only canonical path/dimension pairs, rejects unchanged,
  misdirected, or incorrectly classified one-sided changes, and binds
  context/vector versions to D3 history.
- Correction flags, event status, withdrawals, F5 applicability, and signal
  identity cannot contradict one another.
- Event registries and complete F1 histories reject overlapping submission
  membership.
- Replay manifests include `watchlist_path`; stages and bundles enforce
  timezone-aware cumulative visibility and future-record cutoffs.
- Portfolio metrics cannot mix runs/scopes and use canonical dimensions.
- Exchange-facing raw/value fields reject non-JSON objects and non-finite
  numbers during validation.
- Documentation now says assignment-frozen and states the original-filing F1
  interval exactly.

The implementation remains confined to the canonical schema, its tests,
fixture, factories, and handoff documentation. `models.py` is still a re-export;
no calculations, external services, reporting, state, or runner logic were
added.

## TDD evidence

Initial focused RED:

```text
python -m pytest tests/test_models.py -q
28 failed, 59 passed
```

Additional focused RED checks caught mismatched OCF duration semantics and
wrong JSON-serialized date/Decimal direction validation before those fixes.
The independent pre-completion review then drove a final focused RED run:

```text
python -m pytest tests/test_models.py -q
14 failed, 88 passed
```

Those failures covered report-code duration semantics, whitespace-only
provenance, one-sided date/numeric directions, and non-finite exchange values.

Current verification:

```text
python -m pytest tests/test_models.py -q  # 105 passed
python -m pytest -q                       # 105 passed
python -m compileall -q src               # exit 0
git diff --check                          # exit 0
```

## Self-review

The complete `main`-to-working-tree contract was checked line by line against
the final review and binding brief. Public names not superseded by the brief
remain available, all definitions remain in `schemas.py`, and representative
changed models generate JSON Schema and serialize through the compatibility
re-export. Stable record graphs retain their dedicated JSON round-trip tests;
per the approved contract, generic `Decimal` and `date` exchange scalars have
deterministic JSON string representations.

The final review follow-up identified a numeric-string variant of the
non-finite case. Its focused test failed before the `Decimal.is_finite()`
guard and now passes for `NaN` and positive/negative infinity.

## Concerns

None.
