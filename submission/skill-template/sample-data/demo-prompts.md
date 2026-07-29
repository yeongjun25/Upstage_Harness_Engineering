# Timely 전체 데모 프롬프트

아래 코드 블록 전체를 Timely Agent에 한 번만 입력합니다.

```text
업로드된 signaldart-cb-replay Skill을 사용해서 전체 데모를 한 번에 실행해줘.

먼저 SKILL.md와 README.md를 읽고, 설명만 하지 말고 Python/코드 실행 도구를
실제로 사용해. Live OpenDART 수집이나 외부 네트워크 호출은 하지 말고,
패키지에 포함된 watchlist-8-correction-replay-20260728 Replay fixture와
offline cache만 사용해.

동일한 작업 폴더와 상태를 유지하면서 아래 순서대로 실행해.

1. T1을 검증하고 상태를 정확히 한 번만 초기화해서 실행
   python scripts/clean_data.py --stage T1
   python scripts/analyze.py --stage T1 --reset-state

2. 같은 사건의 T2를 검증하고 실행
   python scripts/clean_data.py --stage T2
   python scripts/analyze.py --stage T2

3. 상태를 초기화하지 말고 동일 T2를 한 번 더 실행
   python scripts/analyze.py --stage T2

각 분석 실행 직후 출력 경로를 따로 기록하고 그 폴더의 run_log.json을 직접
읽어. stage, run_status, new_submissions_found, events_processed,
duplicate_submissions_skipped, companies_failed, document_ai_fallback_count,
llm_fallback_count를 추측하거나 재계산하지 말고 파일에 기록된 값 그대로
확인해.

최종적으로 다음을 수행해.

- T1, 첫 T2, 동일 T2 재실행 결과를 표로 비교
- 동일 T2 재실행에서 신규 제출 0, 처리 사건 0, 중복 건너뜀 5인지 확인
- 각 실행 폴더에 daily_review.md, analysis_findings.md,
  portfolio_summary.csv, signals.csv, evidence.csv, run_log.json 여섯 파일이
  정확히 존재하는지 확인
- 접수번호, 중요 변경 필드, F1~F5, review_priority, data_quality,
  evidence ID를 근거와 함께 요약
- 이미 생성된 세 실행 폴더만 사용해서 T1, T2-first, T2-rerun 폴더로
  정리하고 SignalDART_Timely_demo_result.zip 하나를 생성
- ZIP 포장 중에는 analyze.py를 다시 실행하지 말 것
- 로컬 경로만 말하고 끝내지 말고, Timely의 파일 공유 또는 첨부 기능을
  사용해 채팅에서 실제로 다운로드 가능한 첨부파일로 제공
- 첨부 기능을 사용할 수 없다면 제공했다고 꾸며내지 말고, 실제 ZIP 경로와
  첨부 불가 사유를 정확히 보고
- 실행이 실패하면 결과를 꾸며내지 말고 실패한 단계와 실제 오류를 보고

마지막에는 반드시 아래 문구를 그대로 넣어줘.

본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며, 투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤 사람이 최종 판단해야 합니다.
```
