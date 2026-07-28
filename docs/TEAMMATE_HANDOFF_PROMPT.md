# 친구에게 전달할 SignalDART 데이터 수집 프롬프트

아래 코드 블록 전체를 친구가 사용하는 Codex/Claude 등의 코딩 Agent에게
그대로 전달하면 된다.

```text
SignalDART 팀 데이터 수집 부분을 수정해줘.

목표는 D1~D4나 신호를 최종 계산하는 것이 아니라, 우리 팀의 Replay-only
분석기가 검증해서 사용할 수 있는 OpenDART 원본 handoff bundle을 만드는
것이다. 네 코드의 기존 정규화 모델을 최종 계약으로 사용하지 말고 원본
응답과 provenance를 전달하는 데 집중해라.

[고정 관심기업]
corp_code,corp_name,stock_code,market,test_role
00126380,삼성전자,005930,KOSPI,control
00164779,SK하이닉스,000660,KOSPI,control
00199252,HLB,028300,KOSDAQ,repeat
00453929,메디포스트,078160,KOSDAQ,repeat
00101044,에이프로젠바이오로직스,003060,KOSPI,correction
00111111,대양금속,009190,KOSPI,correction
00961774,유티아이,179900,KOSDAQ,document
00605522,아리바이오홀딩스,290690,KOSDAQ,data_edge

[네 책임]
1. CLI에서 받은 조회 시작일과 종료일로 각 회사의 공시목록 전체 페이지를
   OpenDART list.json에서 수집한다. 날짜를 임의로 정하지 않는다.
2. report_nm에서 공백을 제거했을 때 `전환사채권발행결정`이 포함된 모든
   원본·정정·철회 접수번호를 보존한다. 다음 실제 형식도 포함해야 한다.
   - 주요사항보고서(전환사채권발행결정)
   - [기재정정]주요사항보고서(전환사채권발행결정)
3. 회사별 cvbdIsDecsn.json 원본 응답을 보존한다. 이 API가 과거 버전을
   반환하지 않는 경우 현재 값을 과거 접수번호 값이라고 복제하거나 추정하지
   않는다. 누락 사실을 manifest warning으로 기록한다.
4. 각 CB 공시일 이전에 접수된 사업보고서/분기보고서/반기보고서 중 재무 조회
   후보를 수집한다.
5. fnlttSinglAcntAll.json은 CFS를 먼저 조회하고 정상 무자료일 때만 OFS를
   조회한다. 서로 다른 요청 결과를 합치지 않는다.
6. 재무 API 응답 행에는 fs_div가 없으므로, 각 원본 파일의 manifest 항목에
   요청 파라미터인 corp_code, business_year, report_code, fs_div를 반드시
   기록한다.
7. 대상 CB 접수번호별 document.xml 원문 ZIP을 저장한다.
8. 모든 HTTP 원본 bytes를 재직렬화하지 말고 그대로 저장한다.
9. 각 파일에 SHA-256, 공식 endpoint, 수집시각, corp_code, 관련 접수번호를
   기록한다.
10. API key, Authorization, 환경변수 값은 파일·로그·예외·manifest 어디에도
    기록하지 않는다.

[handoff 출력 구조]
handoff/<bundle_id>/
├── handoff-manifest.yaml
├── disclosures/
│   └── <corp_code>-page-<3자리 번호>.json
├── cb/
│   └── <corp_code>-cvbdIsDecsn.json
├── financials/
│   └── <financial_rcept_no>-<CFS 또는 OFS>.json
└── documents/
    └── <cb_rcept_no>.zip

[manifest 공통 필드]
- schema_version: "1.0"
- bundle_id
- source: "OpenDART"
- timezone: "Asia/Seoul"
- query.start_date / query.end_date
- files 배열

[files 배열의 필수 필드]
- path: bundle 기준 POSIX 상대경로
- role: disclosure_page | cb_response | financial_rows | document
- corp_code
- sha256: 64자리 소문자 hex
- endpoint: 공식 OpenDART HTTPS endpoint
- collected_at: timezone이 포함된 ISO 8601
- submission_ids: 관련 접수번호 배열

disclosure_page와 cb_response의 submission_ids는 해당 파일 list 행의
rcept_no와 정확히 일치해야 한다. 정상 무자료(status=013)는 빈 배열이다.
각 관심기업은 무자료여도 disclosure_page 파일이 최소 하나 있어야 한다.

[financial_rows에만 추가할 필드]
- financial_submission_id
- receipt_date: YYYY-MM-DD
- business_year: 정수
- report_code: 11011 | 11012 | 11013 | 11014
- fs_div: CFS | OFS

[하지 말아야 할 것]
- SignalDART의 schemas.py를 네 모델에 맞게 수정하지 마라.
- event_id, correction_count, D3 사건 연결을 만들지 마라.
- F1~F5, change_vector, priority, data_quality를 계산하지 마라.
- Solar 설명이나 evidence ID를 만들지 마라.
- 누락값을 0으로 바꾸지 마라.
- 과거 버전을 현재 최신 CB 값으로 채우지 마라.
- CFS와 OFS 응답을 한 파일로 합치지 마라.
- 기존 파일이나 bundle을 덮어쓰지 마라.

[검증 테스트]
- 8개 corp_code가 정확히 처리된다.
- 페이지가 2개 이상일 때 모든 페이지가 저장된다.
- 정상 무자료는 빈 결과로 처리되고 전체 실행은 계속된다.
- 실제 공시명 `주요사항보고서(전환사채권발행결정)`이 누락되지 않는다.
- 재무 원본 행에 fs_div가 없어도 manifest에 요청 fs_div가 남는다.
- CFS가 있으면 OFS를 섞지 않고, CFS가 없을 때만 OFS가 생성된다.
- 모든 파일 checksum이 다시 계산한 값과 같다.
- manifest 밖 파일, 중복 경로, 절대경로, `..`, symlink를 거부한다.
- API key 문자열이 산출물과 테스트 로그에 한 번도 나타나지 않는다.
- 같은 입력으로 다시 실행할 때 기존 bundle을 덮어쓰지 않는다.

[완료 결과]
1. 수정한 파일 목록
2. handoff-manifest.yaml 예시
3. 실행 명령 예시
4. 테스트 명령과 실제 통과 결과
5. 실제 API로 확인한 사실과 아직 합성 fixture인 부분을 구분한 문서
6. 생성된 bundle 경로

우리 쪽에서는 다음 명령으로 bundle을 검증하고 Replay case로 변환한다. 너는
이 명령을 실행하거나 T1/T2를 결정할 필요는 없지만, 네 산출물이 이 계약을
통과해야 한다.

python scripts/adapt_team_handoff.py \
  --handoff-root <생성한 bundle 경로> \
  --stage-plan <우리 팀이 작성한 stage plan> \
  --watchlist config/watchlist.csv \
  --output-root replay/cases

코드를 작성하기 전에 현재 저장소 구조와 기존 테스트를 읽고, 테스트를 먼저
추가해서 실패를 확인한 다음 최소 구현을 작성해라. 라이브 API 테스트는
integration marker로 분리하고 기본 테스트에서는 네트워크를 사용하지 마라.
```
