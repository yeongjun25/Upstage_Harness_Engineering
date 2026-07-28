# SignalDART Replay 실행 예

대상은 `watchlist-8-correction-replay-20260728`의
에이프로젠바이오로직스 동일 CB 사건입니다.

## T1

`20260526000523`만 보이는 최초공시 시점입니다. `clean_data.py --stage T1`
검증 후 `analyze.py --stage T1 --reset-state`를 실행하고, 생성된
`daily_review.md`와 `evidence.csv`에서 관찰 사실과 근거 ID를 함께 인용합니다.

## T2

다음 접수번호가 보이는 정정 시점입니다.

```text
20260526000523
20260602000430
20260619000567
20260623000426
20260629000396
```

`analyze.py --stage T2`를 실행해 최초공시와 정정 버전을 하나의 사건으로
비교합니다. 출력의 실제 F1-F5 상태, 우선순위, 품질, warning, evidence ID만
사용하며 이 예시 문서에는 수치를 미리 쓰지 않습니다.

## T2 재실행

상태를 초기화하지 않고 동일 명령을 다시 실행합니다. `run_log.json`에서 신규
제출과 처리 사건이 없는지 확인해 중복 방지를 설명합니다.
