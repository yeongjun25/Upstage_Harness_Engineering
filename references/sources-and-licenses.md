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

첫 네 건은 구조화된 동일 접수 응답이 없어 checksum으로 묶인 OpenDART
document archive를 Document AI로 파싱해야 한다. 마지막 건의 구조화 응답도
같은 사건 연결과 최종 snapshot을 교차 확인하는 데 사용한다.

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
