---
name: signaldart-cb-replay
description: Use when a user asks to replay the packaged SignalDART convertible-bond case at T1 or T2, compare an original filing with corrections, or inspect evidence-backed F1-F5 review results in Timely.
---

# SignalDART CB Replay

Run the packaged correction case offline. The Python Runner is copied from the
approved repository revision recorded in PACKAGE-MANIFEST.json. Timely Solar
Open2 may orchestrate commands and explain verified outputs, but it must not
recalculate or override Python results.

## Supported requests

- Run the initial filing snapshot at `T1`.
- Run the corrected snapshot at `T2`.
- Compare `T1` with `T2`.
- Rerun `T2` and confirm that the stored state prevents duplicate processing.
- Explain F1-F5, review priority, data quality, warnings, and evidence IDs.

Reject live monitoring, price/default prediction, investment advice, legal
conclusions, and claims about companies outside the packaged case.

## Workflow

Run commands from this Skill directory. Never add API keys or switch
`config/defaults.yaml` out of offline mode.

1. Validate the requested stage before analysis:

   ```powershell
   python scripts/clean_data.py --stage T1
   ```

   Replace `T1` with `T2` only when requested. Stop if validation fails.

2. For a full comparison, reset once at T1, then advance to T2:

   ```powershell
   python scripts/analyze.py --stage T1 --reset-state
   python scripts/analyze.py --stage T2
   ```

   For an idempotency check, run the same T2 command one more time. Do not reset
   before the rerun.

3. Read the absolute output path printed by `analyze.py`, then summarize that
   exact directory:

   ```powershell
   python scripts/plot.py --output-dir "<printed-output-path>"
   ```

4. Use `daily_review.md`, `analysis_findings.md`, `signals.csv`,
   `portfolio_summary.csv`, `evidence.csv`, and `run_log.json` from that output.
   Report observed before/after facts separately from interpretation. Cite
   receipt numbers and evidence IDs for material claims.

5. Keep `watchlist_8_companies` scoped to this packaged eight-company test.
   Never generalize the result to the whole market.

## Response contract

State the stage, case ID, company, latest receipt number, triggered F1-F5 codes,
review priority, data quality, and relevant evidence IDs. For T2 reruns, quote
the run log's new-submission and processed-event counts. Say `데이터 없음` when
the outputs do not support a value.

End every analysis with:

> 본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며, 투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤 사람이 최종 판단해야 합니다.

## References

- Read `reference/metrics-definition.md` for F1-F5 and the two result axes.
- Read `references/claim-boundary.md` before explaining findings.
- Read `references/sources-and-licenses.md` before sharing raw source documents.
- Use `templates/analysis-report.md` or `templates/summary-template.md` for the
  final response shape.
