# BDAI Skill final build record

- Repository revision: `613612cc92262ff8bbb20080dac0fedb02416576`
- ZIP filename: `2026_Upstage_BDAI_Skill_Agent.종필.zip`
- ZIP size: `565791` bytes
- ZIP SHA-256:
  `c3b453994591d3e13d2cf1384795508b0d615a53d6471d11a9030b075b30366c`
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
submissions and zero processed events.

## Repository verification

`python -m pytest -q` completed with `1124 passed`, `9 skipped`, and
`2 deselected`.

The raw and golden Replay fixtures, generated state, generated outputs,
extracted verification tree, and final private ZIP are not tracked by Git.
