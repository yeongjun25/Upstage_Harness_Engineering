# SignalDART canonical data dictionary

`signaldart.schemas` is the only collection-to-analysis contract. All records
are immutable Pydantic v2 models, reject unknown fields, and serialise with
`schema_version: "1.0"`. Generate D1–D4 with those public names; adapt raw
OpenDART payloads at the ingestion boundary before constructing a model.

Use [valid_analysis_input.json](../tests/fixtures/valid_analysis_input.json) as
a complete D1 + D3/D2-history handoff example. The contract test suite validates
that fixture; run `python -m pytest tests/test_models.py -q` from the repository
root (or install the project with `python -m pip install -e .` before importing
the package in a separate script).

For D2 CB terms, monetary fields are non-negative integers or `null`.
`field_presence` must contain every supported F5 canonical dotted path and is
authoritative: `false` means absent, while `true` plus `null` means explicitly
present-but-null. `sources` must contain exactly the `true` paths and every
source's `source_submission_id` must equal the snapshot's `submission_id`.
Dates are ISO `YYYY-MM-DD` strings and decimals are JSON strings.

`AnalysisInputBundle.f1_history_complete` makes F1 history availability
explicit. When it is `true`, `recent_events` must include the current event
exactly once and only unique event IDs whose latest filings are within the
trailing 365-day window. Set it to `false` when the historical search is not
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
