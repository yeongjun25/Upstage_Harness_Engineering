# 팀원2 handoff fixture (docs/spec.md 25.4)

`team2_handoff_example.json`은 spec.md 25.4가 정의한 형태(event / current_cb_snapshot /
previous_cb_snapshot / financial_snapshot / signal_results / change_vector /
portfolio_summary / warnings)를 그대로 따른 예시 한 건이다. 실제 API가 다 붙기 전에
`reporting.py`, Solar 입력, `runner.py`를 이 fixture로 먼저 개발할 수 있다.

전부 `signaldart.schemas`의 데이터클래스(`CBEvent`, `CBSubmissionSnapshot`,
`FinancialSnapshot`, `AnalysisResult`/`SignalResult`, `CorrectionChangeVector`,
`PortfolioMetric`)로 그대로 생성되는지 확인했다 (필드명·타입 불일치 없음).

## 무엇이 실제 데이터이고 무엇이 예시인가

| 구간 | 출처 |
|---|---|
| `event`, `current_cb_snapshot` | **실제 OpenDART 데이터.** 이엔플러스(corp_code `00469799`) rcept_no `20220603000364`, `dart_client`/`disclosure_pipeline`으로 직접 조회·정규화한 값 |
| `financial_snapshot` | **실제 OpenDART 데이터.** `financial_pipeline.select_latest_financial_report` + `build_financial_snapshot`을 as_of_date=2022-06-03으로 실행한 결과 (2021 사업보고서 CFS 기준) |
| `previous_cb_snapshot` | **예시로 재구성한 값.** 실제 정정 전 원본 스냅샷이 아니다 — 아래 "왜 previous가 실제 데이터가 아닌가" 참고. `payment_date`만 `2022-05-30`으로 바꾸고 나머지는 `current_cb_snapshot`과 동일하게 둬서, 일정만 바뀐 가장 단순한 정정 사례를 보여준다 |
| `signal_results`, `change_vector` | **예시.** F1~F5 신호 계산(`signal_engine.py`)과 정정 diff 계산은 이번 트랙(Task 2~5) 범위 밖이라 아직 구현되지 않았다. 다만 spec.md 16장(F1~F5 정의)·17.3(분류 의사코드)을 그대로 적용해서 실제 재무 숫자 기준으로는 계산이 맞다: F3(OCF 2기간 연속 음수, -25,746,107,349 / -7,827,641,487)만 triggered → `review_priority=WATCH`, F4는 비교할 이전 재무 snapshot이 없어 `not_evaluated` → `data_quality=PARTIAL` |
| `portfolio_summary` | **예시.** `portfolio_analysis.py` 미구현. 제출 2건(원본+정정)이 실제 사건 1건이라는, 19.14/21.2가 말하는 "과대계상" 개념을 보여주는 형태로만 채움 |
| `evidence_ids` (전부) | **가짜 placeholder.** `EV-EXAMPLE-00N` 형식으로, evidence.py가 실제로 만드는 ID 규칙을 따르지 않는다 |

## 왜 previous_cb_snapshot이 실제 데이터가 아닌가

`fetch_cb_records`(cvbdIsDecsn.json)는 **정정이 있으면 최신 상태 하나만** 돌려주고 중간/이전
버전은 조회가 안 된다 (2026-07-28 이엔플러스 실 데이터로 확인, `docs/progress-2026-07-28.md`
참고). 그래서 지금 시점에 옛날 정정 이전 값을 다시 구할 방법이 없다 — Live 모드로 그 날 바로
처리했다면 얻을 수 있었겠지만, 지금은 이미 최신 상태로 덮어써진 뒤다. 그래서 previous는
"정정으로 무엇이 바뀔 수 있는지" 형태만 보여주는 재구성 값이다.

## 사용 시 주의

- `signal_results`/`change_vector`/`portfolio_summary`는 실제 `signal_engine.py`/
  `event_registry.py`의 diff 계산/`portfolio_analysis.py`가 나오면 값이 바뀔 수 있다.
  보고서·Solar 템플릿의 **필드 이름과 구조**를 잡는 용도로만 쓸 것.
- `event`/`current_cb_snapshot`/`financial_snapshot`은 실제 API 응답 기반이라 그대로
  신뢰해도 된다.
