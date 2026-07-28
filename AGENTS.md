# SignalDART Agent Instructions

## Purpose and fixed scope

SignalDART는 저장된 실제 fixture로 상장 관심기업 정확히 8개의
전환사채권 발행결정 1종과 관련 정정을 Replay한다. 현재 runtime은 수동
Replay-only이며 F1~F5만 평가한다. OpenDART 실시간 감시, 예약 실행, 알림,
대시보드, 데이터베이스, 다른 공시 유형은 지원하지 않는다.

책임 경계는 `Agent → SignalDART Skill → Python Runner`이다.

- Agent: 자연어 요청의 범위 확인, 수동 trigger, 검증 결과와 파일 경로 전달
- SignalDART Skill: 입력, 순서, 규칙, 가드레일, 완료 조건
- Python Runner: fixture 검증, 정규화, 시점 선택, 계산, evidence, 출력, state
- Document AI: 구조화 데이터에 없는 버전별 정정 필드만 보강
- Solar: 검증된 evidence 안의 설명만 생성

Agent와 LLM은 Python의 계산, 기간 선택, 사건 연결, 신호 또는 상태를
덮어쓰지 않는다.

## Inputs and execution

- `config/config.yaml`
- 사람에게 검증된 `config/watchlist.csv`
- `replay/cases/<case_id>/manifest.yaml`과 checksum 고정 runtime 파일
- `state/replay/<case_id>/`
- 선택한 AI 모드의 credential 또는 검증 cache

`OPENDART_API_KEY`는 fixture collector에만 전달한다. Replay 실행에서
OpenDART 네트워크 탐색으로 빠진 파일을 보충하지 않는다. 현재 stage의
visibility는 manifest와 checksum으로만 결정한다.

Runner의 사용자 옵션은 `--config`, `--case-id`, `--stage`,
`--reset-state`뿐이다. T1은 최초 시점, T2는 정정 시점, 같은 T2의 반복은
멱등성 확인이다.

## Non-negotiable rules

1. config, watchlist, case, manifest, stage를 reset보다 먼저 검증한다.
2. manifest에 없는 파일이나 checksum이 다른 파일은 읽지 않는다.
3. provenance path를 다시 열지 않고 checksum으로 유지된 artifact bytes만 쓴다.
4. 정정은 신뢰 가능한 유일 후보에만 연결한다.
5. 직전 snapshot이 없으면 diff를 만들지 않는다.
6. 현재 버전 값을 과거 버전에 역전파하지 않는다.
7. 공시일 이후 접수된 재무정보로 미래정보 누출을 만들지 않는다.
8. CFS를 우선하고 OFS fallback에는 경고를 남기며 둘을 섞지 않는다.
9. 현금흐름은 동일 누적기간끼리 비교한다.
10. 결측은 `null`이며 0으로 바꾸지 않는다.
11. `review_priority`와 `data_quality`를 별도 축으로 유지한다.
12. 모든 triggered 신호는 evidence와 원본 부모 closure를 가진다.
13. `pilot_8_corrections`와 `watchlist_8_companies`의 분자·분모를 섞지 않는다.
14. 보고서의 사건 수치는 evidence, 집계 수치는 scope별 metric으로 추적한다.
15. 검증된 출력이 승격된 뒤 state marker를 마지막에 저장한다.

## AI modes

- `prefer_live`: 명시적 credential/endpoint가 있는 Upstage AI adapter만 시도
- `offline`: 검증된 Document AI/Solar cache만 사용
- `fake`: 네트워크 없는 adapter와 deterministic fallback 사용

`prefer_live`는 OpenDART Live runtime을 뜻하지 않는다. 외부 연동 검사는
`integration` marker를 명시적으로 선택한 경우에만 수행한다.

## Failure handling

- config/watchlist/case/manifest 오류: 명확히 실패하고 state를 변경하지 않음
- 신규 제출 없음: 정상 성공
- 한 기업 오류: 나머지를 계속하고 `partial_success`
- 원사건 없는 정정: before/after 추정 금지
- Document AI 실패: 결정적 필드 유지, `PARTIAL`과 경고
- Solar 실패 또는 비근거 문구: deterministic template
- 출력 실패: 이전 state 유지
- state commit 실패: 이전 state 복구, 승격된 출력은 진단용으로 보존
- collector의 OpenDART 오류: collector 단계에서 실패하고 불완전 fixture 미승격

## Claim and human decision boundary

허용되는 것은 공개 공시의 관찰 사실, 고정 계산식 결과, 확인 가능한 버전 차이,
추가 원문 확인 항목이다. 기업 위험 확정, 투자·거래 지시, 부도·주가·신용등급
예측, 법률 위반 확정, 정정 원인 추정, 전체 시장 일반화는 금지한다.

결과는 검토 보조자료이며 원공시와 추가 자료를 본 뒤 사람이 최종 판단한다.

## Verification before completion

- active 기업 정확히 8개와 고유한 ASCII 8자리 `corp_code`
- CB-only case와 실제 접수번호의 사람 검증
- T1→T2→T2와 마지막 실행 신규/사건 0
- fixture checksum과 실행 전후 hash 동일
- 대상 공시별 미래 재무 사용 0
- 출력 6종 schema와 고유 output path
- triggered evidence 연결률 100%
- 보고서 숫자 추적률 100%
- Replay state/registry hash 및 중복 제출 0
- pilot/watchlist scope 혼합 0
- 금지 주장과 secret 0
- 출처·라이선스 및 수동 Harness 상태의 정직한 기록
