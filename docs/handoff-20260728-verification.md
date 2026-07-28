# 2026-07-28 handoff verification record

검증 대상은 `bundle_id=20260728T093516Z-d82ba332`인 OpenDART handoff와
SignalDART Replay-only adapter다. 이 기록은 2026-07-28 KST에
`codex/handoff-bundle-integration` worktree에서 작성했고, 8개 pilot
승인 완료 상태를 2026-07-29 KST에 갱신했다.

## 수신물 확인

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath `
  "C:\Users\ss020\OneDrive\ドキュメント\카카오톡 받은 파일\signaldart-handoff (1).zip"
```

- exit code: `0`
- SHA-256:
  `e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d`
- 전달 manifest의 ZIP SHA-256과 일치

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath `
  "C:\Users\ss020\OneDrive\ドキュメント\카카오톡 받은 파일\collection-summary.csv"
```

- exit code: `0`
- SHA-256:
  `5af87b5bead9c05fccf9434d67d8b28d100a6e92825b0b0cf4ee9a30942ae6e3`

## Import와 snapshot 변환

```powershell
python scripts/import_handoff_bundle.py `
  --archive "C:\Users\ss020\OneDrive\ドキュメント\카카오톡 받은 파일\signaldart-handoff (1).zip" `
  --destination-root data/raw/handoff `
  --sha256 e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d
```

- exit code: `0`
- imported root:
  `data/raw/handoff/20260728T093516Z-d82ba332`
- ZIP path traversal, link, duplicate path, manifest checksum과
  bundle ID 검증을 통과한 뒤 승격됨

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-snapshot-20260728.yaml `
  --watchlist config/watchlist.csv `
  --output-root replay/cases
```

- 최초 실행 exit code: `0`
- 동일 명령 재실행 exit code: `2`
- 재실행 메시지: `Replay case already exists`
- 변환 전후 raw source 298개 파일의 상대경로별 SHA-256 map: 동일

```powershell
$env:PYTHONPATH="src"
python -c "from pathlib import Path; from signaldart.replay_loader import load_replay_case; b=load_replay_case(Path('replay/cases'),'watchlist-8-snapshot-20260728','T1'); print(len(b.disclosures), len(b.cb_records))"
```

- exit code: `0`
- output: `42 42`

snapshot은 수집 경계를 재현하지만 42건 모두의 원사건 연결을 주장하지 않는다.
구조화 응답이 없는 대표 5단계 correction case는 별도 Document AI cache가
필요하므로 이 단계에서 생성하지 않았다.

## Golden inventory gate

`watchlist-8-correction-replay-20260728`에 대해 다음 조건을 자동 검증한다.

- 승인된 실제 golden inventory에 포함
- `watchlist_8_companies` scope
- T1/T2만 존재하고 누적 가시성이 정확히 1건/5건
- 정확한 접수번호
  `20260526000523`, `20260602000430`, `20260619000567`,
  `20260623000426`, `20260629000396`
- timezone을 포함한 `human_verified` expectation
- T1/T2의 동일 `event_id`
- T1/T2 correction count가 각각 `0`과 `4`
- 5개 접수번호 모두가 source/license 문서에 존재

승인된 실제 golden inventory는 8개 pilot case와
`watchlist-8-correction-replay-20260728`의 정확히 9개 case다.
한 단계뿐인 42건 snapshot case는 현재 T1/T2 golden contract에 추가하지
않았다.

## 전체 오프라인 검증

```powershell
python -m pytest -q
```

- exit code: `0`
- result: `1079 passed, 7 skipped, 2 deselected`
- integration marker는 기본 test selection에서 의도대로 deselected

```powershell
python -m compileall -q src scripts tests
```

- exit code: `0`
- output: 없음

```powershell
git diff --check
```

- exit code: `0`
- whitespace error: 없음
- Windows checkout의 향후 LF→CRLF 변환 warning만 출력됨

```powershell
git status --short
```

- exit code: `0`
- Task 7 검증 시 의도된 변경:
  `README.md`, `scripts/verify_submission.py`,
  `tests/test_submission_package.py`,
  `references/sources-and-licenses.md`,
  `docs/handoff-20260728-verification.md`
- imported raw bundle, generated snapshot case, state, output과 credential은
  Git 추적 대상이 아님

## 당시 통과로 표시하지 않은 항목

실제 5단계 correction acceptance는 `UPSTAGE_API_KEY`와
`UPSTAGE_SOLAR_URL`이 필요한 외부 credential gate다. Document AI endpoint는
환경 변수가 없으면 client default를 사용한다. credential 확인, 5건 cache
준비, correction case 생성, T1/T2/T2 실행, 사람의 원문 검토와
`expected.yaml` 작성, 최종 submission gate가 모두 끝나기 전에는 실제
correction acceptance를 통과로 표시하지 않는다.

특히 agent가 원문 검토자를 대신해 `human_verified`를 생성하지 않는다.
대표 source document의 commit 또한 OpenDART source terms/reuse 검토 후에만
별도로 결정한다.

## 2026-07-28 credential-gated 실행 결과

credential 값은 출력하지 않고 존재 여부만 확인했다.
`UPSTAGE_API_KEY=True`, `UPSTAGE_SOLAR_URL=True`였고,
Document AI는 client default endpoint를 사용했다.

Document Parse 실응답에서 paragraph, heading, vertical table, 한국어 날짜와
OCR 구분자 변형을 확인했다. 분리된 provider 후보는 필드별로 병합하고
상충 값은 거부하도록 했으며, cache 게시 전에 stage plan의 안정 키와
최초제출일을 검증한다. OpenDART XML에서 인접한 핵심 label/value는 PDF
transport에서 같은 줄로 유지한다. 최종 cache 결과는 다음과 같다.

- active Document AI cache: 5건
- 모든 근거 locator: `content.html`
- 원공시 `20260526000523`: 회차 `20`, 이사회결의일 `2026-05-26`
- 정정 4건의 최초제출일: 모두 `2026-05-26`
- 두 번째 cache 준비 실행: 5건 모두 `source=cache`
- network 호출을 금지한 extractor 재검증: 5건, 호출 0회

새 cache로 correction Replay case를 round-trip 생성했다.

- T1: 신규 1건, 사건
  `CB-00101044-20260526-20`, correction count `0`
- T2: 신규 정정 4건, 같은 사건, correction count `4`
- T2 반복: 신규 0건, event 처리 0건, duplicate skip 5건
- 최종 snapshot: 회차 `20`, 납입일 `2026-07-01`,
  만기일 `2029-07-01`, 전환 시작일 `2027-07-01`,
  전환 종료일 `2029-06-01`, 권면총액 `50,800,000,000 KRW`
- Document AI fallback: 세 실행 모두 0건

실행 상태는 `partial_success`다. sparse 원공시와 재무 필수 계정 부재로
`DOCUMENT_BACKED_SPARSE_INPUT`, `REQUIRED_ACCOUNT_NOT_FOUND`가 유지되며,
이는 사건 연결 실패가 아니라 명시적인 데이터 품질 상태다.

초기 `solar-open-2` 요청은 공식 Chat Completions endpoint에서 HTTP 400
`invalid_request_body`와 “requested model is invalid or no longer
supported”를 반환했다. 사용자 승인 후 계약을 `solar-pro3`,
`harness-solar-pro3-v1`로 변경했다. 실제 응답은
`solar-pro3-260323`처럼 6자리 배포 버전을 증명하므로 그 형식만 엄격히
허용한다. 재실행한 T1/T2/T2는 Solar fallback 0건이며
`SOLAR_VALIDATION_FAILED`가 없다.

이전 개발 cache 7건과 이전 생성 case 1건은 삭제하지 않고 각각
`state/cache/quarantine`과
workspace의 `runtime-quarantine/codex-handoff-integration` 아래에
격리했다.
원본 handoff bytes는 변경하지 않았다.

사용자가 위 5건 근거와 최종 snapshot을 승인했으며 local ignored
`expected.yaml`에 `reviewer: ss020`, `human_verified`를 기록했다.

## 2026-07-29 8개 pilot 승인 완료

사용자 승인값을 8개 local ignored `expected.yaml`에
`reviewer: ss020`, `human_verified`로 고정했다. 각 사건보다 앞서 공시된
사업보고서 CFS를 추가했으며 금융 evidence의 cutoff와 승인된 F5 전후 값이
유지되는지 확인했다.

- 8개 case별 submission verifier: 각각 `14/14 PASS`
- 최종 실행: 8개 × `T1/T2/동일 T2` = 24회
- T2: 모든 case에서 신규 1건, 사건 처리 1건
- 동일 T2: 모든 case에서 신규 0건, 사건 처리 0건
- Document AI fallback: 24회 모두 0건
- Solar fallback: 24회 모두 0건
- 전체 회귀 검증: `1079 passed, 7 skipped, 2 deselected`
- compileall: `src`, `scripts`, `tests` 모두 통과
- `git diff --check`: whitespace error 없음

세부 승인값과 최종 실행 ID는
`docs/pilot-8-human-review-20260729.md`에 기록했다.
