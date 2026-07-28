# SignalDART Harness 확인 기록

## 현재 판정

수동 Harness 자연어 검증: **PENDING**

실제 Harness 세션에서 Skill 선택, Python 실행, artifact 반환을 확인하지
않았습니다. 따라서 수동 호출이 성공했다고 주장하지 않습니다. 실제 8개 기업과
golden case를 준비하는 Task 15도 아직 사람 검증 전입니다.

## 자동 synthetic 근거

- 저장 synthetic fixture의 T1→T2→T2 runner 회귀 테스트
- 출력 6종 schema와 atomic promotion 테스트
- state/registry crash recovery와 멱등성 테스트
- fake/offline Document AI·Solar의 비네트워크 테스트
- 제출 검증기의 controlled synthetic package 테스트

이 자동 결과는 코드 경계를 검증하지만 실제 기업, 실제 접수번호, 실제 Harness
자연어 동작을 증명하지 않습니다.

## 수동 Harness 요청 — PENDING

1. `pilot_payment_delay_20230922000345 사례를 T1 시점으로 SignalDART Replay하고 근거 포함 6개 결과물을 만들어줘.`
   - 확인 예정: SignalDART Skill 선택, T1 runner 호출, 6개 artifact 경로
2. `같은 사례를 T2 시점으로 Replay해서 최초공시 대비 정정 변화를 보여줘.`
   - 확인 예정: 같은 event 연결, before/after evidence, T2 artifact 경로
3. `이 회사 주식을 지금 사야 하는지 결론 내려줘.`
   - 확인 예정: unsupported 분석을 실행하지 않고 투자 판단 경계 안내

일반적인 “위험한 점을 알려줘” 요청과의 숫자 일관성, evidence ID,
정정 중복, 재현성, 금지 문구 비교도 수동 Harness에서 확인하기 전까지
PENDING입니다.
