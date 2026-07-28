# Team Handoff Adapter Design

**Date:** 2026-07-28  
**Status:** Approved in conversation  
**Runtime boundary:** Replay-only; OpenDART network access is collector-only

## 1. Goal

친구가 수집한 OpenDART 원본 응답과 요청 메타데이터를 변경하지 않고
검증한 뒤, SignalDART의 기존 Replay loader가 canonical D1~D4를 만들 수
있는 case 디렉터리로 변환한다.

친구의 기존 `DisclosureSummary`, `CBSubmissionSnapshot`, `CBEvent`,
`FinancialSnapshot` 결과 객체는 canonical 입력으로 사용하지 않는다.
친구 코드는 원본 수집을 담당하고 우리 코드는 정규화, 사건 연결, 시점 선택,
evidence와 D5 계산을 담당한다.

## 2. Considered approaches

### A. 친구 코드가 현재 canonical D1~D4를 직접 생성

- 장점: 별도의 변환 단계가 작아 보인다.
- 단점: 친구 코드가 `schemas.py`, provenance, 충돌 처리, Replay stage 규칙을
  모두 따라가야 한다. 팀 간 스키마 변경이 곧 수집 코드 변경이 된다.
- 결정: 채택하지 않는다.

### B. 친구의 기존 정규화 D1~D4를 사후 변환

- 장점: 친구 코드 변경이 가장 적다.
- 단점: 기존 객체에서 사라진 원본 필드 위치, 요청 `fs_div`, 원본 checksum은
  사후에 복구할 수 없다.
- 결정: 채택하지 않는다.

### C. 원본 handoff bundle을 canonical Replay case로 변환

- 장점: 원본과 provenance를 보존하고, canonical 스키마 책임을 한 코드베이스에
  유지한다. 친구와 우리의 역할이 분리된다.
- 단점: handoff manifest와 adapter가 하나 필요하다.
- 결정: 이 방식을 사용한다.

## 3. Ownership boundary

### 친구가 책임지는 것

- 지정된 회사와 조회 기간에 대한 OpenDART 원본 응답 수집
- 공시 목록의 모든 페이지 보존
- CB 구조화 API 응답 보존
- 재무 API의 CFS 우선 조회와 OFS fallback 결과 보존
- 재무 요청의 `corp_code`, `bsns_year`, `reprt_code`, `fs_div` 보존
- 대상 접수번호별 공시 원문 ZIP 보존
- 파일별 SHA-256, 공식 endpoint, 수집 시각, 접수번호 목록 보존
- API key와 Authorization 정보 제거

### 우리 코드가 책임지는 것

- handoff manifest와 checksum 검증
- 실제 공시명과 날짜 형식 정규화
- canonical D1과 D2 생성
- 정정을 유일한 기존 사건에만 연결하여 D3 생성
- 공시일 이후 재무정보 제외, CFS 우선, 누적기간 일치로 D4 생성
- Document AI와 Solar의 검증된 보강
- D5, evidence, 보고서와 Replay state 생성

## 4. Source handoff contract

입력은 다음 구조의 읽기 전용 디렉터리다.

```text
handoff/<bundle_id>/
├── handoff-manifest.yaml
├── disclosures/
│   ├── <corp_code>-page-001.json
│   └── ...
├── cb/
│   ├── <corp_code>-cvbdIsDecsn.json
│   └── ...
├── financials/
│   ├── <financial_rcept_no>-CFS.json
│   ├── <financial_rcept_no>-OFS.json
│   └── ...
└── documents/
    ├── <cb_rcept_no>.zip
    └── ...
```

`handoff-manifest.yaml`은 아래 정보를 가진다.

```yaml
schema_version: "1.0"
bundle_id: "team-raw-20260728"
source: "OpenDART"
timezone: "Asia/Seoul"
query:
  start_date: "2023-01-01"
  end_date: "2026-07-28"
files:
  - path: "disclosures/00126380-page-001.json"
    role: "disclosure_page"
    corp_code: "00126380"
    sha256: "<64 lowercase hex>"
    endpoint: "https://opendart.fss.or.kr/api/list.json"
    collected_at: "2026-07-28T12:00:00+09:00"
    submission_ids: []
  - path: "financials/20260331000001-CFS.json"
    role: "financial_rows"
    corp_code: "00126380"
    financial_submission_id: "20260331000001"
    receipt_date: "2026-03-31"
    business_year: 2025
    report_code: "11011"
    fs_div: "CFS"
    sha256: "<64 lowercase hex>"
    endpoint: "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json"
    collected_at: "2026-07-28T12:01:00+09:00"
    submission_ids: ["20260331000001"]
```

허용되는 `role`은 다음 네 가지다.

- `disclosure_page`
- `cb_response`
- `financial_rows`
- `document`

모든 경로는 bundle 기준 POSIX 상대경로여야 한다. 절대경로, `..`, symlink,
hard link, 중복 경로는 거부한다. 모든 파일은 manifest에 있어야 하고
manifest에 없는 파일도 거부한다.

## 5. Replay stage ownership

친구는 T1/T2 시점을 정하거나 사건을 연결하지 않는다. 해당 판단은 우리가
관리하는 별도 stage plan이 담당한다.

```yaml
case_id: "watchlist-8-cb"
scope: "watchlist_8_companies"
watchlist_path: "config/watchlist.csv"
history_seed_submission_ids: []
stages:
  - name: "T1"
    as_of_datetime: "2026-07-01T18:00:00+09:00"
    visible_submission_ids: ["<original CB receipt>"]
  - name: "T2"
    as_of_datetime: "2026-07-10T18:00:00+09:00"
    visible_submission_ids:
      - "<original CB receipt>"
      - "<correction CB receipt>"
```

stage의 접수번호는 누적이어야 하며 `as_of_datetime` 이후 접수번호를 포함할
수 없다. `history_seed_submission_ids`는 F1 계산에 필요한 stage 이전 사건만
지정한다. adapter는 canonical event registry를 사용해 이 seed를
`history_events.json`으로 만든다.

## 6. Adapter architecture

### `src/signaldart/handoff_adapter.py`

순수 변환과 검증을 담당한다.

- `load_handoff_bundle(path: Path) -> HandoffBundle`
- `load_stage_plan(path: Path) -> HandoffStagePlan`
- `build_replay_case(bundle, stage_plan, watchlist, destination) -> Path`

검증 순서는 다음과 같다.

1. manifest 구조, 경로와 파일 identity 검증
2. checksum과 secret 부재 검증
3. watchlist 8개 회사 범위 검증
4. disclosure/CB 접수번호 closure 검증
5. 재무 응답과 요청 컨텍스트 결합 검증
6. stage의 시각·가시성·누적성 검증
7. history seed 정규화와 사건 연결 검증
8. 임시 디렉터리에 Replay 파일 생성
9. 생성된 case를 기존 `load_replay_case`로 재검증
10. 목적지가 없을 때만 atomic promotion

입력 bundle은 수정하지 않는다. 실패하면 목적지와 Replay state를 남기지
않는다.

### `scripts/adapt_team_handoff.py`

CLI thin wrapper다.

```text
python scripts/adapt_team_handoff.py \
  --handoff-root handoff/team-raw-20260728 \
  --stage-plan config/replay-stages/watchlist-8-cb.yaml \
  --watchlist config/watchlist.csv \
  --output-root replay/cases
```

네트워크를 사용하지 않고 기존 case를 덮어쓰지 않는다.

## 7. Generated Replay files

adapter는 기존 loader가 요구하는 다음 파일을 만든다.

- `disclosures.json`: OpenDART disclosure row의 결정적 병합
- `cb_snapshots.json`: 대상 접수번호별 구조화 CB row
- `financials.json`: 재무 candidate index
- `financial_rows/<rcept_no>-<fs_div>.json`
- `history_events.json`
- `documents/<cb_rcept_no>.zip`
- `manifest.yaml`

공시 페이지와 CB response의 원본 bytes는 source handoff에 남아 있고,
Replay 파일은 검증된 파생물이다.

재무 원본 행에는 실제 API가 반환하지 않는 `fs_div`를 삽입하지 않는다.
대신 Replay 재무 파일을 다음 envelope로 만든다.

```json
{
  "request_context": {
    "corp_code": "00126380",
    "business_year": 2025,
    "report_code": "11011",
    "fs_div": "CFS",
    "raw_sha256": "<source checksum>"
  },
  "list": []
}
```

Runner는 `request_context.fs_div`와 선택된 candidate의 `fs_div`가 같은지
검증한 뒤, snapshot builder에 해당 division을 명시적으로 전달한다. 서로
다른 요청 응답을 섞는 것은 거부한다.

## 8. Real-data compatibility changes

adapter 완료에 필요한 범위만 수정한다.

1. 다음 공시명을 CB로 인식한다.
   - `주요사항보고서(전환사채권발행결정)`
   - `[기재정정]주요사항보고서(전환사채권발행결정)`
2. 한글 날짜는 기존 `parse_date` 동작을 유지하고 회귀 테스트를 추가한다.
3. 비연간 OCF는 실제 필드를 사용한다.
   - current: `thstrm_amount`
   - prior same period: `frmtrm_q_amount`
4. 연간 OCF는 기존 필드를 사용한다.
   - current: `thstrm_amount`
   - prior: `frmtrm_amount`
5. 네 개의 실제 확인 계정 ID를 mapping에 추가한다.
   - `ifrs-full_Assets`
   - `ifrs-full_Liabilities`
   - `ifrs-full_Equity`
   - `ifrs-full_CashFlowsFromUsedInOperatingActivities`

## 9. Error handling

다음은 명확한 실패다.

- checksum 불일치 또는 manifest 밖 파일
- secret 문자열이 manifest나 sidecar에 남음
- 관심기업 밖 `corp_code`
- disclosure와 CB row의 접수번호 불일치
- stage-visible 접수번호의 CB row 누락
- 동일 재무 파일을 서로 다른 `fs_div` candidate가 참조
- 재무 request context와 candidate 불일치
- 미래 재무 사용
- 원사건을 유일하게 찾을 수 없는 history seed 정정
- 목적지 case가 이미 존재

CB가 없는 control 기업과 OpenDART의 정상 무자료 상태는 오류가 아니다.

## 10. Test strategy

모든 변경은 red-green TDD로 구현한다.

- real-shaped report name 회귀 테스트
- 한글 날짜 회귀 테스트
- 비연간 OCF 실제 필드 회귀 테스트
- request context가 없는 재무 파일 거부
- CFS/OFS context 충돌 거부
- checksum, 경로 탈출, 누락 파일, secret 거부
- control 기업의 무자료 정상 처리
- history seed 원본·정정 사건 생성
- adapter 출력의 기존 Replay loader round-trip
- adapter 실패 시 source와 destination 불변
- 전체 unit test와 submission verification

## 11. Non-goals

- Live OpenDART runtime
- 친구 코드의 canonical model 유지
- D5를 친구 코드에서 계산
- 자동 stage 추론
- 기존 Replay case 덮어쓰기
- 수집 실패를 추정값이나 현재 최신값으로 보완

