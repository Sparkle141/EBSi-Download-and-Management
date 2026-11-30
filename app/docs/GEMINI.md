# Gemini / Google Agent Guide

Google Antigravity 또는 Gemini 계열 에이전트에서 이 폴더를 마운트했다면 `app/docs/AGENTS.md`를 프로젝트 지침으로 사용하세요.

## Antigravity 사용 흐름

1. 이 저장소 폴더를 workspace로 엽니다.
2. 루트의 `README.md`와 `app/docs/AGENTS.md`를 컨텍스트로 지정합니다.
3. 조회/다운로드 작업은 `app/official_exam_sources.py`, `app/kice_homepage_source.py`, `app/exam_routes.json`을 기준으로 진행합니다.
4. 에셋 추출 작업은 `app/asset_extractor.py`를 기준으로 진행합니다. (텍스트 `.md`, 그림 `images/`, 표 `tables/` PNG+CSV+MD, 스캔본은 추출 불가 처리)
5. 실제 시험 자료와 로컬 산출물은 커밋하지 않습니다.

## Agent Guardrails

- 저작권 자료 재배포 금지 원칙을 유지하세요.
- `downloads/`, `app/reports/`, `*_assets/`, `*.pdf`, `*.mp3`, `*.zip` 등 로컬 산출물은 검토만 하고 커밋하지 마세요.
- 영어 듣기 MP3는 저장 전용입니다. 음성 전사 대신 제공 대본 PDF를 사용하세요.
