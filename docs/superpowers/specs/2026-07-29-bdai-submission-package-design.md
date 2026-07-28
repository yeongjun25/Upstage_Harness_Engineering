# SignalDART BDAI 제출 패키지 설계

## 1. 목적

최종 승인된 SignalDART Replay-only 구현을 2026 Upstage X BDAI
Skillthon 제출 형식과 Timely Agent 실행 환경에 맞게 패키징한다.

이번 작업은 분석 규칙이나 SignalDART 엔진을 새로 개발하는 작업이 아니다.
`main`에 병합된 8개 파일럿 승인 버전을 단일 소스로 사용하고, 제출 Skill
내부 코드가 그 버전과 일치하도록 동기화한 뒤 전체 산출물을 검증하는 작업이다.

최종 제출의 목표는 다음 세 가지다.

1. 심사자가 표준 폴더 구조의 Skill ZIP을 열어 구성과 실행 방법을 이해할 수 있다.
2. Timely Agent에서 T1 → T2 → 동일 T2를 실행하고 근거 기반 결과를 내려받을 수 있다.
3. 참가신청서, Skill, Timely 증거, 발표자료와 포스터가 정해진 파일명으로 하나의
   최종 ZIP에 포함된다.

## 2. 확정된 현재 상태

- 팀명: `Agent.종필`
- 최종 기준 브랜치: `main`
- 최종 승인 구현 커밋: `0f97987 feat: finalize approved pilot replay acceptance`
- `main` 병합 커밋: `2c97c12`
- 현재 `main` HEAD: `3df903a`
- 8개 파일럿 제출 게이트: 각 `14/14 PASS`
- 전체 테스트 기준: 약 1,080개 통과
- 최근 승인 실행:
  - Document AI 폴백 0
  - Solar 폴백 0
  - 동일 T2 재실행 신규 처리 0
- 원문과 golden fixture: Git 제외, 승인된 로컬 원본으로 보존
- Timely:
  - `signaldart-cb-replay` Skill 업로드와 실행 성공
  - T1 → T2 → 동일 T2 실행 성공
  - 결과 ZIP 생성과 다운로드 성공

## 3. 해결해야 할 불일치

현재 로컬 제출 폴더의 Skill은 Timely 실행용으로 별도 생성된 자체 코드 복사본을
포함한다.

```text
BDAI_submission_Agent.종필/
└── skills/data-analysis/
    ├── SKILL.md
    ├── scripts/
    └── src/signaldart/
```

해시 비교 결과 이 복사본의 `document_ai.py`, `solar.py`, `runner.py`,
`disclosure_pipeline.py`, `handoff_adapter.py` 등은 현재 `main`과 일치하지
않는다. 기존 패키지는 정상 실행됐지만 최종 승인 직전의 안정 버전이므로,
대회 최종본에는 그대로 사용하지 않는다.

해결 원칙은 다음과 같다.

- Python 구현의 단일 소스는 Git의 최종 승인 커밋이다.
- Timely 전용 지침과 진입 스크립트만 패키지 전용 파일로 유지한다.
- 제출 Skill은 수동으로 소스 파일을 고치지 않고 allowlist 기반으로 다시 만든다.
- 패키지 검증 시 복사된 Python 소스의 SHA-256을 원본 저장소와 비교한다.

## 4. 선택한 접근법

### 4.1 하이브리드 제출 패키지

GitHub와 LMS 제출물을 분리한다.

**GitHub 공개 범위**

- SignalDART 소스코드
- 테스트와 검증 도구
- Skill 패키징 정의와 Timely 진입 스크립트
- 공개 가능한 설명서, 발표자료와 포스터
- 출처와 라이선스 기록

**LMS 전용 비공개 범위**

- 연락처와 서명이 포함된 참가신청서
- 참가신청서를 포함한 최종 ZIP
- 재배포하지 않기로 한 raw/golden fixture
- Timely 실행에 필요한 승인 fixture가 포함된 제출 Skill ZIP

GitHub 저장소에 비공개 제출물을 넣지 않는다.

### 4.2 제출 Skill의 역할

제출 Skill은 다음 두 계층으로 나뉜다.

1. Timely Agent 계층
   - 요청 범위 확인
   - T1/T2 실행 명령 선택
   - 생성된 결과 파일 읽기
   - 검증된 evidence 안에서 결과 설명
   - 면책문구와 주장 경계 적용
2. Python Runner 계층
   - fixture와 checksum 검증
   - 제출 중복 제거와 사건 연결
   - 시점 기준 재무 선택
   - F1~F5와 두 상태 축 계산
   - evidence, 결과 파일과 state 생성

Timely Agent나 Solar가 Python의 계산, 신호, 사건 연결 또는 state를 덮어쓰지
않는다.

## 5. AI 역할과 실행 모드

두 Solar 사용처를 구분한다.

- SignalDART Python 파이프라인: 승인된 Upstage Solar Pro 3 adapter
- Timely Agent 대화와 명령 조정: Timely가 제공하는 Solar Open2

Document AI는 구조화 데이터에 없는 정정 버전별 필드를 보강한다. 최종 LMS
Skill은 Timely에서 외부 credential 없이 재현할 수 있도록 승인된 offline
fixture와 검증 cache를 사용한다. 실제 API key와 endpoint 값은 포함하지 않는다.

`prefer_live` 검증 결과는 발표자료의 개발·검증 근거로 사용하되, 제출 Skill의
반복 실행은 네트워크 변동과 크레딧에 영향을 받지 않는 offline 모드로 고정한다.

## 6. Skill ZIP 구조

최종 파일명:

```text
2026_Upstage_BDAI_Skill_Agent.종필.zip
```

내부 구조:

```text
skills/
└── data-analysis/
    ├── SKILL.md
    ├── skill.md
    ├── README.md
    ├── pyproject.toml
    ├── requirements.txt
    ├── reference/
    │   └── metrics-definition.md
    ├── references/
    │   ├── account-mapping.yaml
    │   ├── claim-boundary.md
    │   ├── data-dictionary.md
    │   ├── metrics-and-rules.md
    │   └── sources-and-licenses.md
    ├── scripts/
    │   ├── clean_data.py
    │   ├── analyze.py
    │   ├── plot.py
    │   ├── run_agent.py
    │   └── verify_package.py
    ├── templates/
    ├── examples/
    ├── sample-data/
    ├── config/
    ├── assets/
    ├── src/signaldart/
    └── replay/cases/<approved-case-id>/
```

`SKILL.md`가 Timely의 정식 지침이다. 운영진 안내문의 소문자 예시와의 호환을
위해 `skill.md`도 포함하되, 동일 내용을 수동으로 이중 관리하지 않는다.
패키징 과정에서 `SKILL.md`로부터 생성하고 동일 해시 또는 동일 내용 검사를 한다.

## 7. 실행 흐름

```text
승인된 Replay fixture 및 검증 cache
→ clean_data.py로 구조·checksum·stage 검증
→ analyze.py --stage T1 --reset-state
→ analyze.py --stage T2
→ analyze.py --stage T2
→ plot.py로 결과 요약
→ Timely가 6개 결과 파일과 evidence를 해석
→ SignalDART_Timely_demo_result.zip 생성
```

동일 T2 재실행은 다음 조건을 만족해야 한다.

- `new_submissions_found = 0`
- `events_processed = 0`
- 기존 제출이 중복 사건이나 중복 행으로 추가되지 않음
- 별도 실행 로그와 고유 출력 디렉터리는 생성됨

## 8. 제출 산출물

최종 로컬 제출 폴더:

```text
Upstage_BDAI_Agent.종필/
├── 2026_Upstage_BDAI_참가신청서_Agent.종필.pdf
├── 2026_Upstage_BDAI_Skill_Agent.종필.zip
├── 2026_Upstage_BDAI_TimelyAgent_스크린샷_Agent.종필.png
├── 2026_Upstage_BDAI_TimelyAgent_데모영상_Agent.종필.mp4
├── 2026_Upstage_BDAI_발표자료_Agent.종필.pdf
└── 2026_Upstage_BDAI_포스터_Agent.종필.pdf
```

최종 압축 파일:

```text
Upstage_BDAI_Agent.종필.zip
```

참가신청서는 현재 작성된 DOCX의 팀장·팀원 정보와 두 서명을 유지한 채 PDF로
변환한다. 내용과 서명 위치를 렌더링 결과로 확인한다.

## 9. Timely 증거 제작

### 9.1 최종 스크린샷

다음 정보가 한 화면에서 확인되는 시점을 사용한다.

- Agent 화면임을 알 수 있는 UI
- `signaldart-cb-replay` Skill
- T2 재실행 결과
- 신규 처리 0 또는 결과 ZIP 다운로드
- 민감정보와 API key가 보이지 않음

### 9.2 90초 데모 영상

영상은 실제 최종 Skill을 사용한 실행 화면으로 제작한다.

1. Skill과 실행 요청 확인
2. T1 최초공시 처리
3. T2 정정 연결
4. 중요 결과와 evidence 확인
5. 동일 T2 재실행의 신규 처리 0 확인
6. 결과 ZIP 다운로드 확인
7. 판단 보조자료라는 면책문구로 종료

기존 Timely 성공 대화는 검증 참고자료로만 사용한다. 최종 캡처와 영상은
동기화된 Skill을 다시 업로드한 뒤 생성한다.

## 10. 발표자료와 포스터

기존 승인 발표 설계를 재사용한다.

- 발표자료: 본문 9장과 부록 3장
- 발표 시간: 8분
- 데모: 90초
- 디자인: 화이트·블루 중심의 금융·공시 리포트
- 핵심 서사:

```text
수작업 검토 문제
→ 실제 CB 정정 8건 분석
→ 기존 규칙이 놓치던 변화 발견
→ 변경지도와 F1~F5
→ Skill과 Replay Agent
→ T1 → T2 → T2 검증
→ 근거와 사람의 최종 판단
```

One Pager는 발표자료의 축약본이 아니라 문제, 데이터 발견, 실행 흐름,
검증 결과와 QR/저장소 정보를 한 장에서 읽을 수 있는 독립 포스터로 만든다.

## 11. 검증 게이트

### 11.1 Skill 패키지

- Python 소스 allowlist와 최종 저장소 SHA-256 일치
- `SKILL.md`와 `skill.md` 내용 일치
- 필수 폴더와 파일 존재
- ZIP 내부 최상위 경로가 `skills/data-analysis/`
- secret, `.env`, 개인 연락처와 서명 없음
- `__pycache__`, `.pyc`, 테스트 cache와 임시 출력 없음
- raw/golden fixture의 포함 범위가 출처·라이선스 문서와 일치
- `verify_package.py` 통과

### 11.2 Replay

- active 관심기업 정확히 8개
- T1 → T2 → 동일 T2 실행 성공
- fixture 실행 전후 hash 불변
- 마지막 T2 신규 제출·처리 사건 0
- 출력 6종과 schema 유효
- triggered evidence 연결률 100%
- 보고서 수치 추적률 100%
- 미래정보 사용 0
- pilot/watchlist scope 혼합 0
- 금지 주장과 secret 0

### 11.3 전체 제출

- 여섯 개 필수 산출물 존재
- 파일명이 `Agent.종필`로 통일
- PDF와 PNG를 실제 렌더링해 육안 확인
- MP4 재생, 길이, 화면 크기와 오디오 확인
- 내부 Skill ZIP과 최종 ZIP 무결성 검사
- 최종 ZIP 목록과 SHA-256 기록
- 참가신청서와 최종 ZIP이 Git 추적 대상이 아님을 확인

## 12. 실패 처리

- 저장소와 패키지 소스 hash 불일치: ZIP 생성 중단
- fixture 또는 cache checksum 불일치: 실행 중단
- T2 재실행 신규 처리 발생: 데모·제출 중단 후 원인 분석
- Timely 실행 실패: 기존 성공 화면으로 대체하지 않고 최종 Skill 문제를 수정
- PDF 글꼴·서명 렌더링 오류: 원본 DOCX를 유지하고 변환 방식을 교체
- 영상에 민감정보 노출: 해당 녹화 폐기 후 다시 제작
- 최종 ZIP 누락: LMS 업로드 전 제출 중단

## 13. Git 전략

작업 브랜치:

```text
codex/bdai-submission-package
```

Git에는 다음을 커밋한다.

- 본 설계와 구현 계획
- 재현 가능한 Skill 패키징 도구와 패키지 전용 소스
- 공개 가능한 발표자료·포스터 소스 및 최종 공개본
- 검증 기록과 체크리스트

다음은 커밋하지 않는다.

- 참가신청서
- 참가신청서를 포함한 최종 ZIP
- raw/golden fixture
- API key와 endpoint 값
- 임시 렌더링, 녹화 원본과 실행 state

최종 푸시 전에 Git 추적 파일 전체에 대한 secret·개인정보 검사를 수행한다.

## 14. 완료 조건

다음을 모두 만족하면 작업을 완료한다.

1. 제출 Skill의 Python 코드가 최종 승인 저장소와 일치한다.
2. 로컬과 Timely에서 T1 → T2 → 동일 T2가 성공한다.
3. 동기화된 Skill로 Timely 스크린샷과 데모 영상이 생성된다.
4. 참가신청서 PDF, 발표자료와 One Pager가 렌더링 검증을 통과한다.
5. 여섯 개 산출물이 `Upstage_BDAI_Agent.종필.zip`에 포함된다.
6. 개인정보와 재배포 제한 자료가 GitHub에 포함되지 않는다.
7. 공개 범위의 변경사항이 GitHub에 푸시된다.
