# SignalDART Presentation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create an editable Canva presentation for Agent.종필 that serves both submission screening and an eight-minute final presentation, then export the verified final deck as `2026_Upstage_BDAI_발표자료_Agent.종필.pdf`.

**Architecture:** The approved presentation design is the single source of truth for narrative and visual decisions. Slide copy and the 90-second demo script are maintained as local reviewable source files, while Canva holds the editable visual deck. Runtime claims are synchronized only from the final verified T1 → T2 → identical T2 outputs, and every slide is visually inspected before export.

**Tech Stack:** Canva presentation generation and editing tools, SignalDART Markdown/CSV/JSON artifacts, Canva PDF export, local Git documentation

## Global Constraints

- The deck contains 9 main slides and 3 appendix slides.
- The deck must work for both submission screening and an eight-minute presentation.
- The title is `SignalDART — 실제 CB 정정 데이터에서 발견한 규칙을 반복 가능한 Agent로`.
- The narrative order is data finding → rule improvement → Agent automation → Replay verification.
- The representative user is a corporate risk or procurement manager reviewing several listed partner companies.
- The visual direction is a white-and-blue financial disclosure report.
- Do not use repeated card grids, excessive gradients, decorative icons, emojis, generated people, or generic AI imagery.
- Use natural Korean copy that two team members can plausibly say aloud.
- Calculations and state decisions belong to Python; Document AI only enriches non-tabular correction fields; Solar only explains verified evidence.
- Keep `pilot_8_corrections` and `watchlist_8_companies` separate.
- Do not claim investment, default, price, credit-rating, legal, or market-wide conclusions.
- Runtime metrics and screenshots must come from the final verified T1 → T2 → identical T2 outputs.
- The 90-second demo is submitted separately and represented in the deck with T1, T2, and repeated-T2 evidence.
- Team: 유영준 — 데이터 수집·정규화; 곽태성 — Replay Agent·Document AI·Solar.

---

### Task 1: Freeze Audience-Facing Slide Copy

**Files:**
- Create: `docs/presentation/signaldart-slide-copy.md`
- Reference: `docs/superpowers/specs/2026-07-28-signaldart-presentation-design.md`
- Reference: `docs/spec.md`
- Reference: `PRD.md`

**Interfaces:**
- Consumes: the approved 12-slide design and claim boundary
- Produces: exact audience-facing copy for Canva generation and later edits

- [ ] **Step 1: Create the 12-slide copy source**

Write one section per slide with exactly these fields:

```markdown
## 01. 표지
Title: SignalDART — 실제 CB 정정 데이터에서 발견한 규칙을 반복 가능한 Agent로
Body: Agent.종필
Footer: 유영준 · 곽태성
Speaker notes: 저희는 DART를 읽어주는 챗봇이 아니라, 실제 정정공시에서 발견한 규칙을 반복 가능한 Agent로 만들었습니다.
```

Repeat the same four fields for slides 2–12. Keep slides 1–9 audience-facing and mark slides 10–12 as `Appendix` in the footer. Do not expose timings, production notes, or data-sync instructions in `Title` or `Body`.

- [ ] **Step 2: Check narrative and copy density**

Run:

```powershell
rg -n "^## |^Title:|^Body:|^Footer:|^Speaker notes:" docs/presentation/signaldart-slide-copy.md
```

Expected:

- 12 slide headings
- 12 titles
- 12 bodies
- 12 footers
- 12 speaker-note blocks

- [ ] **Step 3: Check prohibited claims and artificial copy patterns**

Run:

```powershell
rg -n "매수|매도|투자 추천|부도 예측|주가 예측|법률 위반 확정|시장 전체|혁신적|게임 체인저|한눈에" docs/presentation/signaldart-slide-copy.md
```

Expected: no audience-facing prohibited or generic promotional claims.

- [ ] **Step 4: Commit**

```powershell
git add docs/presentation/signaldart-slide-copy.md
git commit -m "docs: draft SignalDART slide copy"
```

### Task 2: Write the 90-Second Demo and Eight-Minute Talk Track

**Files:**
- Create: `docs/presentation/signaldart-demo-script.md`
- Reference: `docs/presentation/signaldart-slide-copy.md`
- Reference: `scripts/run_agent.py`

**Interfaces:**
- Consumes: final slide order and the Replay CLI contract
- Produces: a recording checklist, narration, and per-slide presenter script

- [ ] **Step 1: Write the recording sequence**

Use these six scenes:

```text
1. Show the eight-company watchlist and the T1 command.
2. Run T1 and show the first submission and event ID.
3. Run T2 and show corrections attached to the same event.
4. Show changed fields, F5, and linked evidence.
5. Show the six generated output files.
6. Run the same T2 again and show zero new processing.
```

Allocate 10, 18, 24, 14, 10, and 14 seconds respectively.

- [ ] **Step 2: Add exact commands**

Document the final case ID from the verified Replay manifest and these commands:

```powershell
python scripts/run_agent.py --case-id watchlist-8-correction-replay-20260728 --stage T1 --reset-state
python scripts/run_agent.py --case-id watchlist-8-correction-replay-20260728 --stage T2
python scripts/run_agent.py --case-id watchlist-8-correction-replay-20260728 --stage T2
```

Before delivery, confirm that `watchlist-8-correction-replay-20260728` is still
the case ID in the final validated manifest.

- [ ] **Step 3: Add the eight-minute talk track**

Write natural Korean presenter notes for slides 1–9 with these limits:

- slide 1: 20 seconds
- slide 2: 45 seconds
- slide 3: 40 seconds
- slide 4: 60 seconds
- slide 5: 50 seconds
- slide 6: 55 seconds
- slide 7: 90 seconds
- slide 8: 50 seconds
- slide 9: 50 seconds
- transition buffer: 20 seconds

- [ ] **Step 4: Verify total time and commands**

Run:

```powershell
rg -n "초|run_agent.py|--stage T1|--stage T2|신규 처리 0건" docs/presentation/signaldart-demo-script.md
```

Expected: all six demo scenes, three commands, and an eight-minute talk track are present.

- [ ] **Step 5: Commit**

```powershell
git add docs/presentation/signaldart-demo-script.md
git commit -m "docs: add SignalDART demo and talk track"
```

### Task 3: Synchronize Final Verified Runtime Evidence

**Files:**
- Read: `outputs/` run directories selected by the final-run criteria below
- Read: each selected directory's `run_log.json` and `signals.csv`
- Read: the selected T2 directory's `evidence.csv`
- Read: the selected T2 directory's `portfolio_summary.csv`
- Modify: `docs/presentation/signaldart-slide-copy.md`
- Modify: `docs/presentation/signaldart-demo-script.md`

**Interfaces:**
- Consumes: the final human-approved Replay case and its three final runs
- Produces: exact runtime values used by slides 7–8 and the demo narration

- [ ] **Step 1: Identify the final three runs**

Require:

```text
T1 stage with reset-state
T2 stage with correction processing
identical T2 stage with new_submissions_found = 0 and events_processed = 0
```

Reject development runs that predate the final case or final code revision.

- [ ] **Step 2: Verify the final run fields**

Read the three `run_log.json` files and confirm:

```text
case_id is identical
watchlist_count = 8
stage sequence = T1, T2, T2
the repeated T2 has new_submissions_found = 0
the repeated T2 has events_processed = 0
```

Read `signals.csv`, `evidence.csv`, and `portfolio_summary.csv` to confirm the event ID, correction count, material changes, F5 result, evidence linkage, and actual warning/fallback state.

- [ ] **Step 3: Update slides 7–8 and the demo narration**

Insert only values directly found in the final artifacts. If a value is partial or not evaluated, either present that limitation explicitly or remove the claim. Never turn a warning into a success claim.

- [ ] **Step 4: Run the submission verifier**

Run:

```powershell
python scripts/verify_submission.py --case-id watchlist-8-correction-replay-20260728
```

Expected: the final human-approved case passes every required submission gate. If it does not pass, do not label slides 7–8 as final verified results.

- [ ] **Step 5: Commit**

```powershell
git add docs/presentation/signaldart-slide-copy.md docs/presentation/signaldart-demo-script.md
git commit -m "docs: sync verified SignalDART presentation evidence"
```

### Task 4: Generate the Editable Canva Presentation

**Files:**
- Read: `docs/presentation/signaldart-slide-copy.md`
- Read: `docs/superpowers/specs/2026-07-28-signaldart-presentation-design.md`
- Create externally: Canva presentation named `2026_Upstage_BDAI_발표자료_Agent.종필`

**Interfaces:**
- Consumes: approved slide copy, speaker notes, and visual constraints
- Produces: a Canva `design_id` for a 12-page editable presentation

- [ ] **Step 1: Prepare Canva presentation generation**

Call Canva presentation preparation with:

```text
design_type: presentation
audience: professional BDAI and Upstage hackathon judges
length: 12 slides, 9 main and 3 appendix
visual direction: white-and-blue financial disclosure report
```

The outline must contain all 12 approved slide titles and bodies. Explicitly request:

```text
No stock people, no generated people, no decorative AI imagery, no neon gradients,
no repeated card grids, no emoji, no generic dashboard UI. Use typography, restrained
rules, timelines, sparse tables, one architecture flow, and actual-result text.
```

- [ ] **Step 2: Review the Canva visual recommendation**

Accept only a restrained white-and-blue reference with strong Korean typography and varied slide silhouettes. Reject recommendations dominated by gradients, stock photography, rounded UI cards, or decorative technology imagery.

- [ ] **Step 3: Generate the presentation**

Use the confirmed Canva recommendation and create the presentation. Record the resulting `design_id` and edit URL in the task handoff.

- [ ] **Step 4: Inspect all 12 generated pages**

Use Canva page inspection for pages 1–12. Confirm:

- exactly 12 pages
- slide order matches the approved outline
- no missing or duplicated title
- no invented runtime metric
- no prohibited investment or market-wide claim
- no audience-facing production note or unresolved draft marker

### Task 5: Edit Canva for Natural Human Design

**Files:**
- Edit externally: Canva design from Task 4
- Read: `docs/presentation/signaldart-slide-copy.md`

**Interfaces:**
- Consumes: generated Canva `design_id`
- Produces: a polished, editable final Canva deck

- [ ] **Step 1: Correct copy and hierarchy**

Replace generated paraphrases with the approved Korean copy where accuracy changed. Keep one claim per slide. Ensure titles are visually dominant and do not wrap awkwardly.

- [ ] **Step 2: Remove generic AI design patterns**

Remove:

```text
repeated same-size cards
glowing or neon gradients
generic robot, brain, circuit, or person imagery
decorative icons without information value
excessive pill labels and badges
```

Use flat editorial compositions, thin blue rules, restrained gray dividers, and actual tables or timelines.

- [ ] **Step 3: Apply slide-specific compositions**

Use:

```text
slide 2: first filing → corrections → point-in-time financials timeline
slide 3: two clearly separated scopes
slide 4: large numeral 5 plus a single structured list
slide 5: observation → blind spot → rule change mapping
slide 6: one left-to-right responsibility flow
slide 7: T1 → T2 → repeated T2 sequence
slide 8: final verified values and evidence paths
slide 9: practical effect, boundary, and extension in one editorial layout
```

- [ ] **Step 4: Add presenter notes**

Attach the approved speaker notes for slides 1–9. Slides 10–12 receive concise Q&A notes rather than presentation timing.

- [ ] **Step 5: Inspect every page again**

Use Canva page inspection for pages 1–12 and visually review each thumbnail at full size. Correct clipping, awkward line breaks, low contrast, tiny footnotes, inconsistent margins, repeated silhouettes, and accidental overlaps.

### Task 6: Export and Final QA

**Files:**
- Export externally: `2026_Upstage_BDAI_발표자료_Agent.종필.pdf`
- Optional export: `2026_Upstage_BDAI_발표자료_Agent.종필.pptx`
- Read: final Canva presenter notes

**Interfaces:**
- Consumes: polished Canva `design_id`
- Produces: submission-ready PDF, optional PPTX, Canva edit link, and verified demo script

- [ ] **Step 1: Export PDF**

Export the final Canva design as PDF using the exact required filename:

```text
2026_Upstage_BDAI_발표자료_Agent.종필.pdf
```

- [ ] **Step 2: Verify exported page count and visible text**

Require:

```text
12 pages
all Korean text rendered
no clipped title or body
no unresolved draft marker
no unintended blank page
```

- [ ] **Step 3: Verify sources and licenses**

Confirm the deck or appendix identifies OpenDART and Upstage services, and that externally sourced non-trivial claims and assets have a human-readable source note.

- [ ] **Step 4: Verify file naming**

Confirm:

```text
2026_Upstage_BDAI_발표자료_Agent.종필.pdf
2026_Upstage_BDAI_TimelyAgent_데모영상_Agent.종필.mp4
```

- [ ] **Step 5: Final handoff**

Provide:

```text
Canva edit link
final PDF
optional PPTX
demo script and recording checklist
the exact runtime output directories used for slide claims
```

- [ ] **Step 6: Commit local presentation sources**

```powershell
git add docs/presentation/signaldart-slide-copy.md docs/presentation/signaldart-demo-script.md
git commit -m "docs: finalize SignalDART presentation sources"
```
