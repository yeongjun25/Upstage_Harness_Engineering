# SignalDART canonical data dictionary

`signaldart.schemas` is the only collection-to-analysis contract. All records
are assignment-frozen Pydantic v2 models, reject unknown fields, and serialise
with `schema_version: "1.0"`. Nested lists and dictionaries are not deeply
immutable, so producers and consumers must not mutate a validated object graph.
Generate D1–D4 with those public names; adapt raw OpenDART payloads at the
ingestion boundary before constructing a model.

Use [valid_analysis_input.json](../tests/fixtures/valid_analysis_input.json) as
a complete D1 + D3/D2-history handoff example. The contract test suite validates
that fixture; run `python -m pytest tests/test_models.py -q` from the repository
root (or install the project with `python -m pip install -e .` before importing
the package in a separate script).

For D2 CB terms, monetary fields are non-negative integers or `null`.
`field_presence` must contain every supported F5 canonical dotted path and is
authoritative: `false` means absent, while `true` plus `null` means explicitly
present-but-null. Normally `sources` contains exactly the `true` paths and every
source's `source_submission_id` equals the snapshot's `submission_id`. A usable
source locator must contain a nonblank `source_path` or `section`, or a `page`.
An
unresolved structured/document conflict is the one exception: the path remains
present, has no adopted value or source, retains both located candidates in
`conflicts`, and requires `STRUCTURED_DOCUMENT_CONFLICT` in `warning_codes`.
Dates are ISO `YYYY-MM-DD` strings and decimals are JSON strings. Numeric
exchange values must be finite; `NaN` and positive/negative infinity are
rejected rather than being serialized as JSON `null`.

D4 lineages identify the canonical concept, OpenDART report code, CFS/OFS
division, currency, period role and boundaries, selected amount field, and raw
source location. Interim cumulative OCF uses `thstrm_add_amount` and
`frmtrm_add_amount`; annual OCF uses `thstrm_amount` and `frmtrm_amount`.
Cumulative periods must span 3, 6, 9, or 12 months for report codes `11013`,
`11012`, `11014`, or `11011`, respectively.

`AnalysisInputBundle.f1_history_complete` makes F1 history availability
explicit. When it is `true`, `recent_events` must include the current event
exactly once and contain disjoint submission histories. Event inclusion uses
the **original** filing date and the exact inclusive interval
`[as_of_date - 364 days, as_of_date]`; a recent correction never moves an old
event into the window. Set it to `false` when the historical search is not
complete so downstream analysis can emit `not_evaluated` rather than treating
unavailable history as zero.

## Legacy/output name compatibility

| Canonical field | Compatibility meaning |
| --- | --- |
| `submission_id` | raw OpenDART `rcept_no` |
| `latest_submission_id` | `signals.csv` `latest_rcept_no` |
| `source_submission_id` | `evidence.csv` `source_rcept_no` |
| `financial_submission_id` | original `financial_rcept_no` concept |
| `processed_submission_ids` | original `processed_rcept_nos` concept |
| `status` | original `current_status` concept |
| `maturity_and_options` | original `maturity_or_option` dimension |
