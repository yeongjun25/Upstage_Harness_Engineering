# BDAI Skill final build record

- Repository revision: `098eddddb55a5da39404168bb2fe98724de56c15`
- ZIP filename: `2026_Upstage_BDAI_Skill_Agent.종필.zip`
- ZIP size: `568330` bytes
- ZIP SHA-256:
  `474c89fcc594997a5150824bf4bd80c8af1565c8b029cb5a7346c6170b4e4739`
- Packaged files: `117`
- Packaged source files: `37`
- Private Replay case ID: `watchlist-8-correction-replay-20260728`

The extracted package passed its required-file, manifest-hash, secret,
offline-configuration, watchlist, fixture-checksum, source-synchronization,
document-inventory, and license-review-gate checks.

## Replay regression

| Run | Status | New submissions | Events processed |
| --- | --- | ---: | ---: |
| T1 reset | `partial_success` | 1 | 1 |
| T2 first run | `partial_success` | 4 | 1 |
| Identical T2 rerun | `partial_success` | 0 | 0 |

Each run produced exactly the six required files:
`daily_review.md`, `analysis_findings.md`, `portfolio_summary.csv`,
`signals.csv`, `evidence.csv`, and `run_log.json`.

The final identical T2 rerun satisfies the idempotency contract with zero new
submissions, zero processed events, and five duplicate submissions skipped.

The packaged Timely prompt now runs the three-stage demo from one request and
requires `SignalDART_Timely_demo_result.zip` to be exposed as a downloadable
chat attachment. Packaging reuses the three recorded output directories and
must not rerun analysis.

## Repository verification

`python -m pytest -q` completed with `1127 passed`, `9 skipped`, and
`2 deselected`.

The raw and golden Replay fixtures, generated state, generated outputs,
extracted verification tree, and final private ZIP are not tracked by Git.
