# SignalDART Timely Skill

SignalDART는 전환사채(CB) 발행 결정의 최초공시와 정정공시를 하나의 사건으로
연결하고, 사전에 고정한 F1-F5 규칙과 근거 ID를 함께 출력하는 Replay 전용
데이터 분석 Skill입니다.

## 실행 조건

- Python 3.11 이상
- `requirements.txt`의 패키지
- Timely 사용자 지정 Agent의 모델: Solar Open 2
- Python 또는 코드 실행 도구 사용 권한

가상환경은 이 Skill 폴더 바깥에 만들고 다음과 같이 의존성을 설치합니다.

```powershell
python -m pip install -r requirements.txt
```

이 패키지는 `config/defaults.yaml`에서 Document AI와 Solar를 모두
`offline`으로 고정합니다. OpenDART·Upstage API 키나 네트워크 호출은
필요하지 않습니다. Document AI 추출 결과는 Replay 캐시에 포함되어 있고,
설명문은 결정론적 템플릿으로 생성됩니다. Timely의 Solar Open 2는 명령
오케스트레이션과 사용자 설명에 사용합니다.

## 로컬 실행

현재 폴더가 `skills/data-analysis`인 상태에서 실행합니다.

```powershell
python scripts/clean_data.py --stage T1
python scripts/analyze.py --stage T1 --reset-state
python scripts/analyze.py --stage T2
python scripts/analyze.py --stage T2
```

첫 T1은 상태를 초기화하고 최초공시 1건을 처리합니다. 이어지는 T2는 동일
사건의 정정공시를 포함한 총 5개 제출을 보며, 마지막 T2 재실행은 이미 처리한
제출과 사건이 다시 생성되지 않는지 확인합니다.

`analyze.py`가 출력한 경로로 요약을 만듭니다.

```powershell
python scripts/plot.py --output-dir "<출력 경로>"
```

각 실행 폴더에는 다음 여섯 파일이 생성됩니다.

- `daily_review.md`
- `analysis_findings.md`
- `portfolio_summary.csv`
- `signals.csv`
- `evidence.csv`
- `run_log.json`

## Timely 구성

1. 사용자 지정 Agent를 생성하고 모델을 Solar Open 2로 선택합니다.
2. 이 Skill ZIP을 업로드하고 Python/코드 실행 도구를 활성화합니다.
3. `sample-data/demo-prompts.md`의 전체 데모 프롬프트를 한 번만 입력합니다.
4. 결과에서 실행 단계, 접수번호, F1-F5, 근거 ID, 우선순위, 데이터 품질,
   T2 재실행의 신규 처리 수를 확인합니다.
5. 채팅에 `SignalDART_Timely_demo_result.zip`이 다운로드 가능한 첨부파일로
   표시되는지 확인합니다. 로컬 파일 경로만 출력되었다면 완료가 아닙니다.
6. ZIP 안의 `T1`, `T2-first`, `T2-rerun` 폴더마다 앞서 명시한 여섯 결과
   파일이 있어야 하므로 총 18개 결과 파일을 확인합니다.
7. Skill 업로드 화면과 실행 결과를 캡처하고 데모 영상을 녹화합니다.

## 문제 해결

- `ModuleNotFoundError`: 사용 중인 Python 환경에
  `python -m pip install -r requirements.txt`를 실행합니다.
- `stage must be T1 or T2`: 단계는 대문자 `T1` 또는 `T2`만 사용합니다.
- fixture checksum 오류: Replay 파일을 수정하지 말고 원본 ZIP에서 다시
  압축 해제합니다.
- 결과 폴더가 이미 존재함: 같은 이름을 덮어쓰지 않습니다. 새 실행은 고유한
  run ID로 별도 폴더를 만듭니다.
- T2 재실행 전에 상태를 초기화하면 중복 방지 데모가 성립하지 않습니다.
- 분석 요약만 나오고 ZIP이 보이지 않음: 같은 분석을 다시 실행하지 말고,
  이미 생성된 세 출력 폴더를 `SignalDART_Timely_demo_result.zip`으로 묶어
  채팅에 다운로드 가능한 첨부파일로 제공하도록 요청합니다. Timely에 첨부
  기능이 없다면 Agent는 실제 ZIP 경로와 제한 사항을 정직하게 보고해야
  합니다.

## 데이터·라이선스 주의

이 패키지에는 검증용 OpenDART 원문 문서 5개가 들어 있습니다. 현재 상태는
`license_review_required`이며, 원문 재배포 범위에 대한 사람의 최종 검토
전에는 대회 비공개 LMS와 Timely 검증 외의 공개 배포를 하지 않습니다.
