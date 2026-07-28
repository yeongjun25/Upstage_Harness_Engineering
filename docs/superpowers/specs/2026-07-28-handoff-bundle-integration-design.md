# SignalDART Handoff Bundle Integration Design

**Date:** 2026-07-28
**Status:** Approved in conversation
**Scope:** Replay-only runtime with Upstage Document AI and Solar

## 1. Goal

Integrate the teammate's OpenDART exporter changes and the delivered eight-company
handoff bundle without weakening SignalDART's existing Replay, provenance, cutoff,
and correction-matching guarantees.

The integration produces two intentionally separate Replay uses:

1. an eight-company snapshot case from the 42 submissions that already have both
   a disclosure row and a same-receipt structured CB row;
2. a focused correction case whose missing same-version structured data is
   recovered from an immutable OpenDART document with Document AI.

The snapshot case supports bounded watchlist observations. The focused correction
case supports the T1 original filing, T2 correction, and repeated-T2 idempotency
demonstration. Neither case is presented as a market-wide sample.

## 2. Inputs and Verified Baseline

The received source files are:

- `signaldart-handoff (1).zip`
  - SHA-256:
    `e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d`
- `collection-summary.csv`
  - SHA-256:
    `5af87b5bead9c05fccf9434d67d8b28d100a6e92825b0b0cf4ee9a30942ae6e3`

The bundle ID is `20260728T093516Z-d82ba332`. Its manifest covers 297 files:

- 92 disclosure pages;
- 8 CB endpoint responses;
- 49 financial endpoint responses;
- 148 document archives.

The strict handoff loader verified the manifest, file inventory, endpoints,
corporation scope, checksums, and credential-key boundary. All JSON files parse.
All 148 nested document archives pass CRC and safe-path checks. The collection
summary contains 173 target filing rows for six companies; the two control
companies have zero target CB filings but remain present in the eight-company
manifest scope.

Of the 173 target filings:

- 42 have a same-receipt structured CB row;
- 148 have a document archive;
- 25 have an OpenDART `014` document-unavailable result;
- 131 are correction filings.

Among the 42 structured CB rows, 24 are corrections and none can be matched to a
prior event using the structured response set alone. The current structured API
response therefore supports a valid snapshot, but not a defensible T1-to-T2
correction demonstration by itself.

## 3. Non-Goals

This work does not:

- restore Live OpenDART calls to the runtime;
- infer values from dates, report names, neighboring events, or current filings;
- run Document AI across all 148 documents;
- claim that all 173 filings form complete correction chains;
- overwrite the received ZIP, raw bundle, or an existing Replay case;
- commit API keys, AI credentials, or local AI response caches;
- generalize results beyond the named eight companies and query period.

## 4. Repository Integration

The local `main` first incorporates the six exporter commits already merged into
`origin/main`. Remote-only exporter files are retained:

- `src/signaldart/handoff_exporter.py`;
- `scripts/export_handoff_bundle.py`;
- `tests/test_handoff_exporter.py`.

Overlapping `dart_client.py`, `.gitignore`, and client tests are resolved by
preserving the existing Replay and validation contracts while adding the raw-byte
response and document `014` behavior required by the exporter. No core pipeline
file is replaced wholesale during conflict resolution.

The delivered ZIP is extracted into an ignored local raw-data directory under
`data/raw/handoff/20260728T093516Z-d82ba332`. Import is immutable:

- a missing destination may be created;
- an existing byte-identical destination is accepted;
- an existing destination with different bytes is rejected;
- no source or destination file is edited in place.

## 5. Replay Outputs

### 5.1 Eight-company snapshot

The case ID is `watchlist-8-snapshot-20260728`.

It has one stage, `T1`, at `2026-07-28T23:59:59+09:00`. The visible submission
IDs are the 42 receipt IDs present in both the consolidated disclosure rows and
the structured CB rows, ordered by receipt date and receipt ID.

The two control companies remain in the active watchlist and legitimately
produce zero visible submissions. Financial candidates remain bounded by the
stage date. CFS `013` responses are retained as empty request results so that the
existing OFS fallback can operate without inventing CFS data.

This case is an eight-company historical snapshot. It is not used to claim that
the 24 structured correction rows were successfully linked to original events.
Unmatched corrections remain explicit failures or review items.

### 5.2 Focused correction Replay

The case ID is `watchlist-8-correction-replay-20260728`.

Candidate corporations are checked in this fixed priority order:

1. 에이프로젠바이오로직스 (`00101044`);
2. 대양금속 (`00111111`);
3. 유티아이 (`00961774`);
4. 아리바이오홀딩스 (`00605522`).

For the first corporation with a valid chain, select the latest correction at or
before the bundle end date whose original and correction documents both exist.
The pair is accepted only when human-readable source evidence and canonical
extraction agree on corporation, bond round, and event identity. Receipt order
must be original before correction. If no candidate passes, case generation
fails; another company or inferred value is not substituted.

The case contains:

- `T1`: the original filing only;
- `T2`: the original filing and correction cumulatively;
- idempotency verification: run `T2` again against the completed `T2` state and
  require zero newly processed submissions.

## 6. Document-Backed Sparse Input

The handoff adapter may admit a stage-visible target CB disclosure without a
same-receipt structured CB row only when all of the following hold:

- the disclosure is present in a checksum-verified disclosure page;
- a checksum-verified document archive exists for the same receipt ID;
- the receipt ID is explicitly listed in the stage plan;
- the document archive is safe and is not an OpenDART `014` omission;
- no structured row with contradictory corporation context exists.

For such a submission, the adapter creates a sparse base row containing only the
receipt and corporation identity needed to enter the existing canonical boundary.
It does not synthesize amount, date, purpose, option, counterparty, or security
terms. Document AI fills supported fields later, and every filled field retains
document source evidence. If extraction fails or event identity remains
ambiguous, the submission becomes a partial failure requiring human review and
does not update a prior event.

The strict same-receipt closure remains the default for all other submissions.

## 7. Upstage Boundary

Document AI and Solar are used only after immutable Replay input has been
selected.

- Default unit and regression tests remain offline.
- Live Upstage calls require explicit integration-test or runtime credentials.
- Document AI results are cached by source checksum, adapter version, and model
  boundary so repeated Replay runs do not reparse unchanged documents.
- Solar receives only canonical facts, deterministic metrics, signal reasons,
  and evidence anchors. It does not calculate D1 through D5 or repair missing
  data.
- A Document AI or Solar failure must not prevent deterministic signals,
  evidence, and run logs from being produced.

## 8. Data Flow

```text
origin/main exporter commits
        +
received checksum-bound ZIP
        |
        v
ignored immutable raw handoff directory
        |
        v
strict handoff loader and watchlist validation
        |
        +--> 42-row snapshot stage plan
        |
        +--> targeted document-backed correction stage plan
        |
        v
canonical Replay cases
        |
        v
Replay Runner -> D1-D8 -> Evidence -> Solar -> result artifacts
```

## 9. Failure Handling

The integration fails closed for:

- checksum, manifest, inventory, endpoint, credential, or path violations;
- a stage receipt absent from both structured CB data and a valid document;
- a correction without exactly one evidence-supported original event;
- a stage cutoff earlier than a visible disclosure or financial candidate;
- an attempt to overwrite an existing Replay case;
- contradictory duplicate rows or corporation context;
- a document-only value without a document evidence anchor.

OpenDART `013` remains a valid empty API result. OpenDART document `014` remains
an explicit unavailable-document condition, not a corrupt ZIP and not a value to
estimate.

## 10. Verification

Implementation is complete only when all of the following pass:

1. the remote exporter tests and the existing full test suite;
2. strict loading of the delivered 297-file bundle;
3. nested document archive CRC and safe-path validation;
4. snapshot case build and Replay Loader round trip for all 42 structured rows;
5. focused T1 and T2 case round trips;
6. one successful original-to-correction event linkage backed by source evidence;
7. repeated `T2` run with zero newly processed submissions;
8. financial cutoff and CFS-to-OFS fallback tests;
9. offline Document AI and Solar failure-path tests;
10. compile, secret scan, and clean Git status checks.

Raw bundle files and AI credentials remain outside Git. A minimal representative
Replay case may be committed only after its OpenDART source and reuse boundary
are documented and submission-package verification passes.
