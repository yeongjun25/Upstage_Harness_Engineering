---
name: signaldart-cb-monitor
description: Use when a user asks to Replay a verified SignalDART convertible-bond case at T1 or T2, compare an original filing with its correction, or produce the six evidence-backed review artifacts.
---

# SignalDART CB Replay Skill

## 목적

저장된 실제 공시 fixture를 시점순으로 Replay하여 상장 관심기업 정확히 8개의
전환사채권 발행결정과 관련 정정을 사건 단위로 검토한다. Python Runner가
F1~F5, `review_priority`, `data_quality`, evidence와 결과 파일을 결정하며,
Agent는 실행을 시작하고 검증된 파일 경로를 전달한다.

## 사용할 때

- 검증된 `<case_id>`를 T1 또는 T2 시점으로 재현할 때
- 최초공시와 정정공시의 확인 가능한 차이를 비교할 때
- 공시 당시 이용 가능했던 재무정보로 F1~F5를 평가할 때
- 근거가 포함된 CB 검토 결과 6종을 요청받았을 때

## 사용하지 않을 때

- OpenDART 신규 공시를 실시간 감시하는 요청
- 미지원 범위인 예약 실행, 외부 알림, 대시보드 또는 데이터베이스 운영 요청
- CB 외 공시 유형 분석
- 주가·부도·신용등급 예측
- 매수·매도, 거래·계약 중단 또는 법률 위반 확정

지원하지 않는 요청에는 현재 범위를 설명한다. 투자 행동 결론을 만들기 위해
다른 일반 분석으로 우회하지 않는다.

## 입력과 신뢰 경계

필수 입력:

1. `config/config.yaml`
2. 사람에게 검증된 active 기업 정확히 8개의 `config/watchlist.csv`
3. checksum과 manifest가 고정된 `replay/cases/<case_id>/`
4. `state/replay/<case_id>/agent_state.json` 및 `events.jsonl`, 또는 최초 상태
5. 선택한 AI 모드에 필요한 secret

`OPENDART_API_KEY`는 `scripts/collect_fixtures.py` collector 전용이다. Replay
Runner의 입력이 아니며, 저장 fixture 수집이 끝난 뒤에는 OpenDART 네트워크를
호출하지 않는다.

Document AI와 Solar의 `prefer_live`는 해당 Upstage AI adapter만 뜻한다.
credential과 endpoint가 검증된 명시적 integration 실행에서만 외부 호출을
허용한다. `offline`은 검증된 cache, `fake`는 비네트워크 adapter를 사용한다.

## 실행

T1 최초공시:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T1 --reset-state
```

T2 정정공시:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T2
```

같은 T2 재실행:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T2
```

T1은 최초 시점에 보이는 제출을 처리한다. T2는 새 정정을 기존 `event_id`에
연결하고 직전 유효 snapshot과 비교한다. 같은 T2를 다시 실행하면 새 제출과
처리 사건은 0건이어야 하지만 고유한 새 실행 로그와 출력 디렉터리는 생성한다.
`--reset-state`는 선택한 case state만 초기화하고 fixture와 `state/cache/`를
보존한다.

## 절차

1. config, watchlist, 안전한 case ID와 stage를 state 변경 전에 검증한다.
2. manifest의 모든 runtime 파일 경로와 SHA-256을 검증한다.
3. T1/T2 누적 visibility와 미래정보 차단 시점을 확인한다.
4. 이미 처리한 `submission_id`를 제외한다.
5. 원공시와 정정을 하나의 사건으로 연결한다.
6. 직전 snapshot이 없으면 before/after diff를 만들지 않는다.
7. 구조화 값에 없는 버전별 필드만 Document AI로 보강한다.
8. 각 대상 공시일 이전에 접수된 최신 재무보고서를 선택한다.
9. CFS 우선, OFS fallback 경고, 동일 누적기간 비교를 적용한다.
10. 결측은 `null`로 유지하고 0으로 바꾸지 않는다.
11. Python으로 F1~F5와 두 상태 축을 계산한다.
12. triggered 신호와 보고서 수치를 evidence에 연결한다.
13. Solar는 허용된 evidence만 설명하며 실패 시 결정적 문구로 대체한다.
14. pilot과 watchlist 집계를 별도 scope와 분모로 작성한다.
15. 출력 6종 검증·승격 뒤에만 case state를 원자적으로 저장한다.

## F1~F5

- F1: 최근 365일 서로 다른 CB 사건이 설정 개수 이상
- F2: CB 금액 ÷ 공시 당시 최신 총자산이 설정 비율 이상
- F3: 당기와 전기 동일 누적기간 영업활동현금흐름이 모두 음수
- F4: 동일 `fs_div`의 부채비율이 설정 %p 이상 상승
- F5: 금액·일정·목적·만기/옵션·발행대상·담보·철회 중 중요 정정

최초공시의 F5는 `not_applicable`이다. 임계값과 계산식의 단일 소스는
`references/metrics-and-rules.md`이며 Agent나 LLM이 바꾸지 않는다.

## 두 상태 축

- `review_priority`: `INFO`, `WATCH`, `REVIEW`, `PRIORITY_REVIEW`
- `data_quality`: `COMPLETE`, `PARTIAL`, `FAILED`

데이터 부족은 이미 관찰된 신호를 숨기지 않는다. 높은 검토 우선순위와 낮은
데이터 품질은 동시에 존재할 수 있다.

## Evidence와 scope

- 모든 triggered 신호는 동일 run/stage의 evidence ID를 가진다.
- 계산 evidence는 원본 금액·날짜·계정 evidence까지 부모 그래프로 연결한다.
- 보고서 사건 수치는 `evidence.csv`, 집계 수치는 scope별
  `portfolio_summary.csv`의 분자·분모로 역추적한다.
- `pilot_8_corrections`와 `watchlist_8_companies`를 한 비율이나 시장 통계로
  합치지 않는다.

## 출력과 상태

각 `outputs/<run_id>/`에는 정확히 다음 6개 파일만 둔다.

- `daily_review.md`
- `analysis_findings.md`
- `portfolio_summary.csv`
- `signals.csv`
- `evidence.csv`
- `run_log.json`

case state는 `state/replay/<case_id>/agent_state.json`과
`state/replay/<case_id>/events.jsonl`에 저장한다. Document AI와 Solar의 쓰기
가능한 검증 cache는 fixture 밖 `state/cache/`에 둔다.

## 실패 처리

- config/watchlist/case/manifest/stage 오류: state를 변경하지 않고 실패
- 한 기업 오류: 다른 기업을 처리하고 `partial_success`
- 원사건 없는 정정: before/after를 추정하지 않고 경고
- Document AI 실패: 결정적 데이터 유지 및 `PARTIAL`
- Solar 검증 실패: deterministic template
- 새 제출 없음: 성공, 새 사건 0건
- 출력 실패: state 미변경
- state 저장 실패: 이전 state 유지, 이미 승격된 진단 출력 보존

## 완료 조건

- T1→T2→T2가 저장 fixture만으로 재현된다.
- 마지막 T2 재실행의 신규 제출·처리 사건·중복 행이 0이다.
- 출력 6종과 case state schema가 유효하다.
- triggered evidence 연결률과 보고서 숫자 추적률이 100%다.
- 미래 재무 사용, scope 혼합, 금지 주장이 0건이다.
- secret이 없고 출처·라이선스가 기록되어 있다.
- 실제 8개 기업과 golden case는 Task 15 인간 검증을 통과해야 한다.

## 주장 경계

금지 문구의 예:

- 이 기업은 위험하다.
- 부도 가능성이 높다.
- 이 주식을 매도해야 한다.
- CB 발행 때문에 주가가 하락한다.
- 거래를 중단해야 한다.

권장 문구:

> 공개 공시에서 사전에 정의한 검토 조건이 관찰되어 담당자의 추가 원문 확인이 권장됩니다.

면책:

본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며,
투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤
사람이 최종 판단해야 합니다.
