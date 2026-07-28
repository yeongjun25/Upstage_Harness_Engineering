# BDAI competition submission record

This directory contains only the public-safe evidence for the SignalDART
Replay-only submission.

## Public assets

- `assets/2026_Upstage_BDAI_TimelyAgent_스크린샷_Agent.종필.png`
- `assets/2026_Upstage_BDAI_TimelyAgent_데모영상_Agent.종필.mp4`
- `assets/2026_Upstage_BDAI_발표자료_Agent.종필.pdf`
- `assets/2026_Upstage_BDAI_포스터_Agent.종필.pdf`

The screenshot and demo show the final Timely run with the Skill enabled.
The presentation contains 9 main slides and 3 appendix slides. The narrated
demo is 90 seconds, 1280×720, H.264 video with an AAC audio stream.
The verified replay sequence was:

- T1 reset: 1 new disclosure, 1 event
- T2 first run: 4 new disclosures, 1 event
- T2 rerun: 0 new disclosures, 0 events, 5 skipped
- Document AI fallback: 0
- Solar fallback: 0
- Failed companies: 0

All runs completed as `partial_success` because the approved fixtures retain
sparse document fields and unavailable financial accounts as explicit
data-quality warnings. The Replay pipeline continued all unaffected companies
and recorded those bounded gaps instead of inventing values.

## Private submission artifacts

The following files are intentionally not tracked by Git:

- `2026_Upstage_BDAI_Skill_Agent.종필.zip`
- `2026_Upstage_BDAI_참가신청서_Agent.종필.pdf`
- `Upstage_BDAI_Agent.종필.zip`
- raw disclosures, golden fixtures, local replay cases, and environment files

The participant form and final submission archive contain personal
information. The Skill archive also remains private until the production
license review is completed.

## Reproducibility

- Skill source revision: `613612cc92262ff8bbb20080dac0fedb02416576`
- Skill ZIP SHA-256:
  `c3b453994591d3e13d2cf1384795508b0d615a53d6471d11a9030b075b30366c`
- Final submission ZIP SHA-256:
  `a7b3de88c803c81acf8ecf50b88155221c5dc5483fd4b69f72a270598d3d9f53`

The final archive contains exactly the six files required by the competition:
the Skill ZIP, Timely screenshot, demo video, presentation PDF, poster PDF,
and participant application PDF.

## Boundary

본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며,
투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤
사람이 최종 판단해야 합니다.
