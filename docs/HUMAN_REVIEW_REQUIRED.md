# Human review required

This repository contains schema contracts and synthetic test fixtures. It does
not claim that any live OpenDART, Document AI, or Solar result has been
collected or manually verified. Do not place API keys, credentials, or other
secrets in this file or in fixture data.

## Required inputs and confirmations

- The provisional eight-company watchlist was fixed in
  `config/watchlist.csv` on 2026-07-28 from the team-provided list. Before
  accepting real Replay fixtures, manually confirm every company name,
  stock code, and eight-digit `corp_code` against the current OpenDART company
  registry; no live lookup was performed while recording this list.
- Obtain `OPENDART_API_KEY` through the approved secret/environment mechanism
  for fixture collection only. Replay must continue to run from stored fixtures
  without requiring that key.
- For every correction case, manually identify and preserve the prior original
  filing `submission_id`/OpenDART `rcept_no`; do not infer an original ID from
  a later correction.
- Confirm the XBRL `account_id` values for assets, liabilities, equity, and
  operating cash flow for each company/report. Account-name fallback must not
  become an unreviewed mapping.
- Manually compare each preserved raw OpenDART response/document with its
  `expected.yaml` result, including receipt date, report code, statement
  division, selected amount field, source location, and expected signal
  evidence. Record the reviewer and date outside source control or in an
  approved review record.
- Before a live demonstration, run Document AI and Solar preflight with the
  approved credentials: validate access, model/adapter versions, cache write
  permissions, response-schema validation, and deterministic cache/template
  fallback. This repository has not performed that preflight.

## Replay fixture and cache boundary

- Manifest-listed `financial_rows/`, `documents/`, and pre-seeded `ai_cache/`
  files are immutable fixture inputs. Consume them only through
  `ReplayBundle.artifact_bytes()` (and the artifact role/namespace metadata);
  never reopen `raw_rows_path`, `documents_dir`, or `ai_cache_dir` during
  analysis.
- Treat fixture `ai_cache/` records as read-only seeds. Revalidate the retained
  seed bytes before use and never write, replace, quarantine, or repair a file
  below the Replay case directory.
- Replay orchestration must construct `ValidatedJsonCache` with a dedicated
  writable root outside the fixture tree, such as `state/cache`. Runtime cache
  reset/retention policy applies only to that writable root and must preserve
  the fixture case and all manifest-verified seed bytes.

## Financial-calendar assumption

Schema validation currently assumes a standard calendar fiscal year. Current
instant balances use `11013` = March 31, `11012` = June 30, `11014` = September
30, and `11011` = December 31. Prior `frmtrm_amount` balances use the preceding
fiscal year-end (December 31), while prior cumulative cash flow uses January 1
through the same report end in `business_year - 1`. Confirm each company's
actual fiscal calendar and saved statement period labels before accepting
fixture or production data;
companies with non-calendar fiscal years require an explicitly reviewed
contract change rather than silently changing dates.

## Defaults requiring approval

- `prefer_live` is the demonstration default so that approved services are
  attempted first; a validated cache is used only after a live failure.
- `offline` uses validated cache only, and `fake` is the automated-test
  default, to keep regressions deterministic and prevent accidental service
  spend.
- Missing or unverified raw data remains `null`/not evaluated or is marked as
  a structured-document conflict. No default may invent financial values,
  original IDs, account IDs, companies, or AI conclusions.

## Return checks

The default test command excludes every test marked `integration`, even when
live credentials happen to exist in the environment. Only a human performing
the Document AI preflight should opt in explicitly:

```powershell
python -m pytest -q -m integration tests/integration/test_upstage_document_ai.py
```

The Solar preflight additionally requires `UPSTAGE_SOLAR_URL`,
`UPSTAGE_API_KEY`, `UPSTAGE_SOLAR_MODEL=solar-pro3`, and
`UPSTAGE_SOLAR_REQUEST_PATH` pointing to a manually reviewed canonical request.
The Harness endpoint must expose that model alias and may attest a dated
`solar-pro3-NNNNNN` provider revision. Run it only as an explicit human
network check:

```powershell
python -m pytest -q -m integration tests/integration/test_upstage_solar.py
```

Run these commands from the repository root before returning the work for
review:

```powershell
python -m pytest tests/test_models.py -q
python -m pytest -q
python -m compileall -q src
git diff --check
```
