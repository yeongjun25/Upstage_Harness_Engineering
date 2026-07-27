# Task 2 residual schema report

## Scope

Implemented only the two remaining load-bearing schema invariants and the
required human-review checklist.

- An unresolved D2 `status` conflict is now distinguishable from an adopted
  status during D3 event validation. Event-status equality still applies when
  the latest status has an adopted source; existing adopted-status mismatch and
  withdrawal-consistency tests remain in place.
- Instant lineage now requires the standard calendar report end for each
  report code, and every instant or cumulative lineage period end must be no
  later than `financial_receipt_date`.
- `docs/HUMAN_REVIEW_REQUIRED.md` records pending human confirmations without
  secrets or a claim of completed live-data verification, including the
  standard-calendar fiscal-year assumption.

## TDD evidence

Added the D2-to-D3-to-bundle conflict regression and the financial instant-end
and post-receipt regressions before production changes. The first focused RED
run produced the expected failures:

```text
7 failed, 105 deselected
```

The annual regression fixture then required its valid receipt/as-of dates to
cover its December reporting period; no production behavior was added for that
fixture adjustment. After the minimal validators, the focused regressions
passed:

```text
7 passed, 105 deselected
```

## Final verification

```text
python -m pytest tests/test_models.py -q  # 112 passed
python -m pytest -q                       # 112 passed
python -m compileall -q src               # exit 0
git diff --check                          # exit 0
```

## Review notes

The fiscal calendar mapping is deliberately a standard-calendar assumption:
`11013` March 31, `11012` June 30, `11014` September 30, and `11011` December
31. The new human-review document requires confirmation of actual company
fiscal calendars before live fixture acceptance.
