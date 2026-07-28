# 2026-07-28 handoff verification record

검증 대상은 `bundle_id=20260728T093516Z-d82ba332`인 OpenDART handoff와
SignalDART Replay-only adapter다. 이 기록은 2026-07-28 KST에
`codex/handoff-bundle-integration` worktree에서 작성했다.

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

기존 8개 pilot case와 `watchlist_8_companies_20260728` inventory 검사는
제거하거나 완화하지 않았다. 한 단계뿐인 42건 snapshot case는 현재 T1/T2
golden contract에 추가하지 않았다.

## 전체 오프라인 검증

```powershell
python -m pytest -q
```

- exit code: `0`
- result: `1021 passed, 7 skipped, 2 deselected`
- integration marker는 기본 test selection에서 의도대로 deselected

```powershell
python -m compileall -q src scripts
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

## 아직 통과로 표시하지 않는 항목

실제 5단계 correction acceptance는 `UPSTAGE_API_KEY`와
`UPSTAGE_SOLAR_URL`이 필요한 외부 credential gate다. Document AI endpoint는
환경 변수가 없으면 client default를 사용한다. credential 확인, 5건 cache
준비, correction case 생성, T1/T2/T2 실행, 사람의 원문 검토와
`expected.yaml` 작성, 최종 submission gate가 모두 끝나기 전에는 실제
correction acceptance를 통과로 표시하지 않는다.

특히 agent가 원문 검토자를 대신해 `human_verified`를 생성하지 않는다.
대표 source document의 commit 또한 OpenDART source terms/reuse 검토 후에만
별도로 결정한다.
