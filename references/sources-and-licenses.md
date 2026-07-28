# SignalDART sources and licenses

이 문서는 SignalDART Replay 입력의 출처, 수집 경계, 재배포 경계와 구현
의존성을 기록한다. 원본 데이터의 사실성과 이용 허용 범위는 별개이며,
checksum 검증은 출처 약관 검토를 대체하지 않는다.

## 2026-07-28 OpenDART handoff

- source: 금융감독원 전자공시시스템
  [OpenDART](https://opendart.fss.or.kr/)
- bundle_id: `20260728T093516Z-d82ba332`
- query range: `2020-01-01` through `2026-07-28`
- timezone: `Asia/Seoul`
- collected_at: `2026-07-28T18:35:59.118042+09:00` through
  `2026-07-28T18:46:09.900644+09:00`
- received ZIP SHA-256:
  `e8d56f9b446f9efbb7a88d67a32c9236871c344b2b4cc0ec54a39d441721e57d`
- received `collection-summary.csv` SHA-256:
  `5af87b5bead9c05fccf9434d67d8b28d100a6e92825b0b0cf4ee9a30942ae6e3`
- manifest companies: 8
- target CB rows: 173
- structured `cvbdIsDecsn` rows for the same receipt: 42
- document archives: 148
- document status `014` results: 25
- successful financial response files: 34
- financial status `013` files: 15

Manifest에 기록된 OpenDART endpoints:

- `https://opendart.fss.or.kr/api/list.json`
- `https://opendart.fss.or.kr/api/cvbdIsDecsn.json`
- `https://opendart.fss.or.kr/api/document.xml`
- `https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json`

`watchlist-8-snapshot-20260728`은 구조화 응답이 있는 아래 42개 접수번호만
포함한다.

```text
20200527000474 20210701000253 20210709000260 20220517000287
20220524000416 20220524000430 20220531002890 20221208000434
20230413000938 20230421000538 20231227000001 20240304000416
20240625000315 20240626000144 20240704000504 20240718000460
20250321000005 20250509000750 20250526000361 20250624000407
20250820000179 20250924000387 20251016000361 20251119000290
20251127001427 20260106000610 20260106000614 20260106000615
20260106000616 20260319001394 20260324000598 20260326000996
20260406004232 20260407003007 20260518000353 20260521000583
20260521000775 20260529002378 20260601000870 20260629000396
20260707000469 20260723000519
```

`watchlist-8-correction-replay-20260728`은 에이프로젠바이오로직스의
동일 사건으로 사람이 지정한 아래 5개 접수번호를 사용한다.

```text
20260526000523
20260602000430
20260619000567
20260623000426
20260629000396
```

위 5개 raw OpenDART document archive는 비공개 LMS/Timely Skill에만 포함하며
license status는 `license_review_required`이다. 사람의 재배포 약관 검토가
끝날 때까지 public Git과 공개 배포에서는 계속 제외한다. 이 상태 표시는
기존 OpenDART 출처, checksum provenance, 지정된 case 범위와 아래
이용·주장 경계를 변경하지 않는다.

첫 네 건은 구조화된 동일 접수 응답이 없어 checksum으로 묶인 OpenDART
document archive를 Document AI로 파싱해야 한다. 마지막 건의 구조화 응답도
같은 사건 연결과 최종 snapshot을 교차 확인하는 데 사용한다.

## 2026-07-29 파일럿 8개 정정 골든셋

아래 8개 Replay case는 같은 `20260728T093516Z-d82ba332` OpenDART handoff에서
선정한 실제 CB 원문 document archive를 사용한다. 각 파일은 case별
`manifest.yaml`의 SHA-256으로 고정되며, T1은 승인 대상 정정 직전까지의
누적 상태, T2는 지정된 정정 접수번호를 한 건 추가한 상태다.

- `pilot_date_advanced_20240124000510`:
  `20231201000005`, `20231201000066`, `20240124000510`
- `pilot_purpose_reallocation_20240326000996`:
  `20231201000004`, `20240124000508`, `20240326000996`
- `pilot_payment_delay_20230922000345`:
  `20210414001955`, `20230623000408`, `20230922000345`
- `pilot_maturity_change_20230726000521`:
  `20180927000287`, `20220830001232`, `20230726000521`
- `pilot_option_chain_20221205000341`:
  `20221006000595`, `20221205000341`
- `pilot_amount_dual_threshold_20221206000200`:
  `20221006000583`, `20221205000329`, `20221206000200`
- `pilot_collateral_20240517000384`:
  `20220830001586`, `20240215000984`, `20240517000384`
- `pilot_counterparty_metadata_20240110000572`:
  `20230926000620`, `20240104000388`, `20240110000572`

미래 재무 사용 여부를 실제 자료로 검증하기 위해 각 사건의 최초 T1 공시보다
앞서 접수된 사업보고서(`11011`, CFS)도 추가로 수집했다.

- `pilot_date_advanced_20240124000510`,
  `pilot_purpose_reallocation_20240326000996`:
  `20230321000755` (2022 사업연도,
  SHA-256 `2479048a26ca6d7e3677a31478025e3240e6690322ebbf9da14f1ffaefd75dd6`)
- `pilot_payment_delay_20230922000345`:
  `20210322000872` (2020 사업연도,
  SHA-256 `156e317eb1319e767229e9905532edd3691198b4dd93afb7ab27e8b9f839764a`)
- `pilot_maturity_change_20230726000521`:
  `20180503001615` (2017 사업연도,
  SHA-256 `f0ce62bbc504205fa5fb46d04bcbc0b32a6ac21d3704d6c8f58b6dacb94dbb84`)
- `pilot_option_chain_20221205000341`,
  `pilot_amount_dual_threshold_20221206000200`:
  `20220331003484` (2021 사업연도,
  SHA-256 `50554f6a091d5054b30ccf64af00123fb8acb33810aef4c4202f1d3eac7412b4`)
- `pilot_collateral_20240517000384`:
  `20220322000003` (2021 사업연도,
  SHA-256 `09ae87eb5b8aa0a7b21be308f7ffffd79c80c90a23adf5b855f0b2bd9e439e65`)
- `pilot_counterparty_metadata_20240110000572`:
  `20230317000873` (2022 사업연도,
  SHA-256 `3d5d65ac3648b68aca01be479c6c80304cc04491c074bd25f863ba7ac0fb4755`)

금융 응답은 2026-07-29T02:40:46+09:00부터
2026-07-29T02:41:00+09:00 사이에 OpenDART
`fnlttSinglAcntAll.json`에서 수집했다. 각 T1/T2/T2 실행에서 선택된 금융
evidence의 접수일이 대상 공시일 이하인지 별도 제출 게이트로 검증한다.

각 case의 `expected.yaml`은 2026-07-29T02:32:05+09:00에 사용자 `ss020`이
검토·승인한 T2 변경값을 `human_verified`로 고정한다. 승인 범위는 위
접수번호와 checksum으로 연결된 로컬 Replay fixture에 한정되며, 원문 bytes는
재배포 약관 검토 전까지 Git에서 제외한다.

OpenDART 원문의 “최초제출일”과 접수번호의 공시일이 같은 날인 경우를
원칙으로 한다. 검증된 pilot 원문 중 `20231201000005`처럼 최초제출일
`2023-11-30` 문서가 다음 날 `2023-12-01`에 접수된 경우만 하루의 공시
지연을 허용하며, 그보다 넓은 날짜 오차는 허용하지 않는다.

## 문서 처리 의존성

- [Upstage Document Parse 제품 설명](https://www.upstage.ai/products/document-parse)
- [Upstage Document Parse API 문서](https://console.upstage.ai/docs/capabilities/parse/document-parsing)
- [ReportLab 5.0.0](https://pypi.org/project/reportlab/5.0.0/):
  BSD license

SignalDART는 OpenDART XML source document의 선택된 텍스트를 ReportLab
5.0.0으로 메모리 내 PDF로 변환한 뒤 Document Parse의 PDF 입력 경로에
전달한다. ReportLab은 변환 구현 의존성일 뿐 OpenDART 원문의 이용 조건을
변경하지 않는다.

## 이용·주장 경계

- OpenDART source terms와 각 원문의 재배포 허용 범위는 대표 source document를
  Git에 commit하기 전에 사람이 별도로 검토해야 한다.
- 검토 전에는 원문 bytes를 commit하지 않고 manifest metadata, checksum,
  로컬 ignored archive만 유지한다.
- 이 handoff는 지정된 8개 기업과 수집 구간의 개발·검증 자료다. 시장 전체를
  대표한다는 주장이나 예측 성능 주장은 허용되지 않는다.
- SignalDART 결과는 공시 검토 보조 자료이며 투자 추천, 부도·주가·신용등급
  예측 또는 법률 판단이 아니다.
- OpenDART, Upstage 및 ReportLab의 명칭과 license/terms는 각 권리자에게
  귀속된다.
