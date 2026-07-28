# SignalDART

SignalDART는 저장된 전환사채권 발행결정과 정정공시를 T1/T2 시점으로
Replay하고, 공시 당시 이용 가능했던 재무정보와 결합해 F1~F5 검토 신호,
두 상태 축, evidence와 6개 결과물을 생성합니다. 계산과 판정은 Python이,
선택적인 Document AI와 Solar는 구조화 보강과 근거 기반 설명만 담당합니다.

> 현재 작업본에는 실제 8개 기업 watchlist와 사람이 검증한 8개 pilot
> Replay case 및 watchlist correction Replay case가 준비되어 있습니다.
> 원문·golden fixture는 재배포하지 않는 local ignored 데이터이므로 새
> checkout에서는 출처 문서에 따라 별도로 준비해야 합니다.
> `tests/fixtures/`의 Example 데이터는 자동 synthetic 테스트 전용이며
> 실제 제출 증거가 아닙니다.

## 고정 범위

- active 상장기업 정확히 8개
- 전환사채권 발행결정 1종과 관련 정정
- 수동 Replay-only 실행
- T1 최초 시점, T2 정정 시점, 같은 T2 멱등 재실행
- F1~F5 deterministic 신호
- `review_priority`와 `data_quality` 분리
- 사건·계산·집계 evidence
- `pilot_8_corrections`와 `watchlist_8_companies` scope 분리

OpenDART 실시간 감시, 예약 실행, 알림, 대시보드, 데이터베이스, 투자 추천,
주가·부도·신용등급 예측, 법률 판단은 지원하지 않습니다.

## 설치

Python 3.11 이상에서 프로젝트 루트 기준으로 실행합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install -e .
```

마지막 editable install은 `python scripts/collect_fixtures.py`를 raw source
checkout에서도 import 가능하게 합니다.

## 데이터 계약

Canonical 모델은 `signaldart.schemas`의 Pydantic v2 계약입니다. Replay
교환 경계의 배열은 tuple로 고정되고 secondary artifact는 checksum으로 검증된
immutable bytes로 유지됩니다. provenance path를 실행 중 다시 열거나 raw
OpenDART `rcept_no`를 canonical handoff에 통과시키지 않습니다. 필드와
직렬화 규칙은 [data dictionary](references/data-dictionary.md), 계산식은
[metrics and rules](references/metrics-and-rules.md)를 따릅니다.

## Fixture 수집

`OPENDART_API_KEY`는 collector 전용입니다. Replay Runner에는 필요하지 않습니다.
수집기는 raw archive와 metadata를 만들며, 그것만으로 golden case가 되는 것은
아닙니다. 직전 제출 확인, 정규화 파일, manifest checksum, `expected.yaml`,
출처·라이선스와 사람 검수가 추가로 필요합니다.

```powershell
$env:OPENDART_API_KEY="<secret>"
python scripts/collect_fixtures.py --case-id <case-id> --corp-code <8-digit-code> --start <YYYY-MM-DD> --end <YYYY-MM-DD> --first-receipt-start <YYYY-MM-DD> --first-receipt-end <YYYY-MM-DD> --output-root <collector-output>
```

secret은 `.env`나 fixture에 저장하지 않습니다. `.env.example`에는 값 없이
변수 이름만 둡니다.

## 팀 데이터 handoff 변환

친구가 수집한 데이터는 친구 코드의 D1~D4 객체를 그대로 병합하지 않습니다.
원본 OpenDART 응답, 파일별 checksum, 재무 요청 컨텍스트가 들어 있는
`handoff-manifest.yaml`을 전달받고, 우리 adapter가 canonical Replay case를
만듭니다. 정확한 전달 계약과 친구에게 줄 프롬프트는
[TEAMMATE_HANDOFF_PROMPT.md](docs/TEAMMATE_HANDOFF_PROMPT.md)에 있습니다.

T1/T2와 history seed는 수집자가 추론하지 않습니다. 사람이 확인한 stage plan을
별도로 작성하며 구조 예시는
[config/replay-stages/example.yaml](config/replay-stages/example.yaml)입니다.
예시의 접수번호와 날짜는 synthetic이므로 실제 case에 그대로 사용하지 않습니다.

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root handoff/team-raw-20260728 `
  --stage-plan config/replay-stages/example.yaml `
  --watchlist config/watchlist.csv `
  --output-root replay/cases
```

adapter는 네트워크나 API key를 사용하지 않습니다. 입력 bundle을 수정하지 않고,
기존 case를 덮어쓰지 않으며, 생성된 모든 T1/T2 stage가 기존 Replay loader를
통과한 경우에만 `replay/cases/<case_id>/`로 승격합니다.

### 2026-07-28 검증 handoff 재현

수신 ZIP은 전달받은 SHA-256과 일치할 때만 원자적으로 import합니다.

```powershell
python scripts/import_handoff_bundle.py `
  --archive "C:\Users\ss020\OneDrive\ドキュメント\카카오톡 받은 파일\signaldart-handoff (1).zip" `
  --destination-root data/raw/handoff `
  --sha256 e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d
```

구조화된 동일 접수 응답 42건은 별도 AI 호출 없이 snapshot case로 변환할 수
있습니다.

```powershell
python scripts/adapt_team_handoff.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-snapshot-20260728.yaml `
  --watchlist config/watchlist.csv `
  --output-root replay/cases
```

`watchlist-8-snapshot-20260728`은 42개 구조화 제출을 보존하는 수집 snapshot이며,
정정 원문·원사건 연결이 모두 제공된 golden chain은 아닙니다. 따라서 정정
접수 일부가 unmatched correction으로 보고될 수 있습니다.

에이프로젠바이오로직스 5단계 정정 case는 최초 제출을 포함한 sparse 원문을
사건으로 만들기 전에 Document AI cache 준비가 필요합니다. API key는 환경
변수에서만 읽고, endpoint override는 설정된 경우에만 전달합니다.

```powershell
$documentEndpointArgs = @()
if ($env:UPSTAGE_DOCUMENT_AI_URL) {
  $documentEndpointArgs = @("--endpoint", $env:UPSTAGE_DOCUMENT_AI_URL)
}

python scripts/prepare_document_cache.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-correction-replay-20260728.yaml `
  --cache-root state/cache `
  @documentEndpointArgs

python scripts/adapt_team_handoff.py `
  --handoff-root data/raw/handoff/20260728T093516Z-d82ba332 `
  --stage-plan config/replay-stages/watchlist-8-correction-replay-20260728.yaml `
  --watchlist config/watchlist.csv `
  --preseeded-document-cache-root state/cache `
  --output-root replay/cases
```

최종 correction case는 먼저 T1을 reset하여 실행하고, T2와 동일 T2를 reset 없이
연속 실행합니다. 마지막 실행의 신규 작업 0건으로 idempotency를 검증합니다.

```powershell
python scripts/run_agent.py `
  --case-id watchlist-8-correction-replay-20260728 `
  --stage T1 `
  --reset-state

python scripts/run_agent.py `
  --case-id watchlist-8-correction-replay-20260728 `
  --stage T2

python scripts/run_agent.py `
  --case-id watchlist-8-correction-replay-20260728 `
  --stage T2
```

Solar 호출 또는 응답 검증이 실패하면 보고 문구는 검증된 결정적 template로
fallback됩니다. 어떤 경우에도 OpenDART 원공시와 evidence 확인을 생략하지
않습니다. bundle fingerprint와 재배포 경계는
[sources and licenses](references/sources-and-licenses.md)에 고정합니다.

## AI 실행 모드

`config/config.yaml`에서 Document AI와 Solar를 각각 설정합니다.

- `prefer_live`: 명시적으로 검증된 Upstage credential/endpoint가 있을 때만
  해당 AI adapter를 시도합니다.
- `offline`: 저장 fixture의 검증된 cache만 사용합니다.
- `fake`: 네트워크 없는 adapter와 deterministic fallback을 사용합니다.

저장 fixture와 `offline`/`fake` 모드는 네트워크 없이 실행됩니다.
`prefer_live`는 AI adapter 선택이며 OpenDART Live 감시 기능이 아닙니다.

## Replay 실행

전제: Task 15에서 실제 8개 기업, 접수번호, 직전 버전, source/license,
`expected.yaml`을 사람이 검증한 `<verified-case-id>`여야 합니다.

T1:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T1 --reset-state
```

T2:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T2
```

동일 T2 재실행:

```powershell
python scripts/run_agent.py --case-id <verified-case-id> --stage T2
```

사용자 CLI는 `--config`, `--case-id`, `--stage`, `--reset-state`뿐입니다.
마지막 실행은 신규 제출과 처리 사건이 0이어야 하며, 별도의 새 output path는
생성합니다. reset은 해당 case state만 제거하고 fixture와 cache를 보존합니다.

## 출력, state, cache

각 실행은 다음 파일만 `outputs/<run_id>/`에 원자적으로 승격합니다.

```text
outputs/<run_id>/daily_review.md
outputs/<run_id>/analysis_findings.md
outputs/<run_id>/portfolio_summary.csv
outputs/<run_id>/signals.csv
outputs/<run_id>/evidence.csv
outputs/<run_id>/run_log.json
```

`run_log.json`의 `failures`에는 실패 기업·제출·파이프라인 단계와
민감한 예외 원문을 제외한 `error_code`를 구조화해 기록합니다.

영속 상태:

```text
state/replay/<case_id>/agent_state.json
state/replay/<case_id>/events.jsonl
```

쓰기 가능한 AI cache는 fixture 밖 `state/cache/`에 있습니다.

## 오프라인 테스트

현재 synthetic 계약과 전체 비연동 테스트:

```powershell
python -m pytest tests/test_docs_contract.py tests/test_submission_package.py -q
python -m pytest -q -m "not integration"
```

현재 실제 데이터 준비 상태를 포함한 제출 gate:

```powershell
python scripts/verify_submission.py --case-id <verified-case-id>
```

현재 작업본의 승인된 8개 pilot case는 각각 14개 제출 검사를 통과합니다.
승인 내역과 실제 case ID는
`docs/pilot-8-human-review-20260729.md`에서 확인합니다.

## 외부 연동 테스트

Document AI와 Solar 실연동은 credential과 endpoint를 준비한 사용자가
명시적 opt-in으로만 실행합니다.

```powershell
python -m pytest -q -m integration
```

이 명령만 외부 서비스에 연결될 수 있습니다. 누락된 권한을 다른 모델이나
네트워크 호출로 대체하지 않습니다.

## 출처와 라이선스

실데이터 제출 전 Task 15의 `references/sources-and-licenses.md`에 OpenDART
endpoint, 요청 조건, 수집시각, 원본/가공 구분, checksum, 재배포 가능 여부를
기록합니다. 제한된 원문은 bytes 대신 허용되는 metadata와 hash만 제출합니다.
각 실제 case의 `expected.yaml`에는 승인 설계 7.3의 golden 계약과 사람 검증
표식을 함께 기록합니다. T1/T2의 동일 `event_id`, 정정 횟수, 신호 상태,
예상 evidence claim, 중요 변경, 변경 차원과 선택적인 portfolio count를 실제
출력과 대조합니다. 출처 문서에는 case ID와 manifest의 **모든** 접수번호를
연결합니다.

```yaml
schema_version: "1.0"
case_id: "<verified-case-id>"
verification:
  status: human_verified
  reviewer: "<reviewer>"
  verified_at: "<ISO-8601 datetime>"
stages:
  T1:
    event_id: "<verified-event-id>"
    correction_count: 0
    signals:
      F5: not_applicable
    expected_evidence_claims: [FILING_DATE]
    material_changes: []
    expected_changed_dimensions: []
    expected_warnings: []
    portfolio_counts:
      event_count: 1
  T2:
    event_id: "<same-verified-event-id>"
    correction_count: 1
    signals:
      F5: triggered
    expected_evidence_claims: [F5_DIFF]
    material_changes:
      - field: payment_date
        before: "2026-08-01"
        after: "2026-09-15"
        direction: delayed
        delta_days: 45
        material: true
    expected_changed_dimensions: [schedule]
    expected_warnings: []
    portfolio_counts:
      event_count: 1
```

## 실패 동작

- config/watchlist/case/manifest/stage 오류: exit 2, state 미변경
- 처리 중 runtime 오류: exit 1
- 성공 또는 일부 기업 실패 격리: exit 0과 `success`/`partial_success`
- 신규 제출 없음: 정상 성공
- Document AI 실패: 결정적 데이터와 `PARTIAL`
- Solar 검증 실패: deterministic template
- 출력 실패: 이전 state 유지
- state 저장 실패: 이전 state 유지, 승격 출력은 진단용으로 남음

최종 문구와 허용 주장은
[claim boundary](references/claim-boundary.md)를 따르며, 원공시와 추가
자료를 확인한 뒤 사람이 최종 판단합니다.
