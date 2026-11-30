# Antigravity Guide

Antigravity에서 이 프로젝트를 열 때의 짧은 안내입니다. 자세한 공통 지침은 `app/docs/AGENTS.md`를 따르세요.

## Recommended Context

- `README.md`: EBS 딸깍 다운로더 2.0 사용법 및 Disclaimer
- `app/docs/AGENTS.md`: 에이전트 공통 작업 규칙 및 검증 명령
- `app/exam_routes.json`: EBSi 기출·풀서비스·평가원 홈페이지 경로 레지스트리
- `app/subjects.json`: 평가원/교육청 고1·고2·고3 과목 프로필

## Safe Task Shape

- 코드, 설정 스키마, 문서만 수정합니다.
- 실제 시험 파일, 다운로드 결과, 추출된 에셋(`downloads/`, `app/reports/`, `*_assets/`)은 커밋하지 않습니다.
- 네트워크 스모크 테스트 후 생성한 임시 파일은 반드시 정리합니다.
