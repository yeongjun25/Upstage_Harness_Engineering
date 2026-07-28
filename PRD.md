# SignalDART Replay-only PRD

## 문제와 사용자

상장 협력사 담당자는 CB 최초공시, 여러 정정 버전과 당시 재무정보를 매번
수작업으로 연결하기 어렵습니다. SignalDART는 오늘 먼저 원문을 확인할 사건과
항목을 일관된 규칙과 근거로 정리합니다. 투자나 기업 위험을 대신 판단하지
않습니다.

## 고정 제품 범위

- 사람에게 검증된 active 상장기업 정확히 8개
- 전환사채권 발행결정 1종과 관련 정정
- 저장 fixture를 사용하는 수동 Replay-only runtime
- T1 최초 시점, T2 정정 시점, 동일 T2 멱등 재실행
- 최근 이력·공시 당시 재무와 F1~F5
- `review_priority`와 `data_quality`의 독립 판정
- `pilot_8_corrections`와 `watchlist_8_companies`의 분리된 분석
- Document AI 보강과 Solar 근거 설명의 `prefer_live`/`offline`/`fake`

OpenDART API는 fixture collector에만 사용하며 Replay runtime에서는 호출하지
않습니다.

## 사용자 산출물

각 실행은 정확히 다음 여섯 파일을 생성합니다.

- `daily_review.md`
- `analysis_findings.md`
- `portfolio_summary.csv`
- `signals.csv`
- `evidence.csv`
- `run_log.json`

사건 수치는 evidence, 집계 수치는 scope별 분자·분모로 역추적할 수 있어야
합니다.
부분 실패는 `run_log.json.failures`에 기업, 제출, 처리 단계, 정제된 오류
코드로 남아야 하며 원본 예외 문자열이나 credential은 기록하지 않습니다.

## 비목표

- OpenDART 실시간 감시
- 예약 실행과 알림
- 대시보드와 데이터베이스
- CB 외 공시
- 동종기업 비교나 3년 기준선
- 주가·부도·신용등급 예측
- 매수·매도, 거래·계약 중단, 법률 위반 결정

## 인간 결정 경계

시스템은 공개 공시의 관찰 사실, 사전에 정의한 계산 결과, 확인 가능한 정정
차이와 추가 확인 항목만 제시합니다. 원공시와 추가 자료를 확인한 뒤
사람이 최종 판단합니다.

## 수용 지표

- 실제 8개 기업 watchlist 및 접수번호 사람 검증
- T1→T2→T2 Replay 성공률 100%
- triggered evidence 연결률 100%
- 보고서 숫자 추적률 100%
- 미래 재무 사용 0건
- 동일 입력 재실행 중복률 0%
- pilot/watchlist scope 혼합 0건
- 금지 주장과 secret 0건
- 출력 6종 및 state schema 검증
- Document AI/Solar 실패 시 deterministic 또는 부분 결과

Task 15 실데이터가 없으면 실제 데이터 항목은 통과로 간주하지 않고
`PENDING` 실패로 남깁니다.

## 기준 문서

새로운 계산 규칙을 이 문서에 복제하지 않습니다. 충돌 시 승인된 Replay
설계가 명시적으로 변경한 폐쇄 목록만 우선하고 나머지는 원기획서를 따릅니다.

- 원기획서:
  [`SignalDART_최종본_데이터분석인사이트반영_8개기업_CB1종_2인개발.md`](../SignalDART_최종본_데이터분석인사이트반영_8개기업_CB1종_2인개발.md)
- 승인 설계:
  [`2026-07-28-signaldart-replay-ai-design.md`](../docs/superpowers/specs/2026-07-28-signaldart-replay-ai-design.md)
- 구현 계산식: [`references/metrics-and-rules.md`](references/metrics-and-rules.md)
- 데이터 계약: [`references/data-dictionary.md`](references/data-dictionary.md)
- 주장 경계: [`references/claim-boundary.md`](references/claim-boundary.md)
