# Agent Guide

이 저장소는 **EBS 딸깍 다운로더 2.0**으로, EBSi(기출문제·풀서비스)와 평가원 공식 홈페이지의 시험 자료를 사용자가 직접 내려받고 마크다운·그림·표 에셋으로 추출하도록 돕는 도구입니다. AI Agent 환경에서 폴더를 마운트해 작업할 때는 이 문서를 우선 컨텍스트로 사용하세요.

## Must Respect

- 실제 시험 문제, 빠른 정답 이미지, 해설 PDF, 영어 듣기 MP3, 대본 PDF, 추출된 시험 텍스트/에셋(`downloads/`, `app/reports/`, `*_assets/`, `*.pdf`, `*.mp3`, `*.zip`)을 저장소에 커밋하지 마세요.
- 대한민국 평가원, 대한민국 교육청, EBSi의 저작권을 존중한다는 루트 `README.md`의 Disclaimer를 유지하세요.
- 사용자가 명시하지 않는 한 GitHub 릴리스 생성이나 원격 푸시는 임의로 실행하지 마세요.

## Main User Workflow

1. 사용자는 루트의 `EBS_딸깍_다운로더_2.0.vbs`를 실행합니다.
2. 필요 시 우측 상단 `필수 프로그램 다운로드` 버튼으로 Python 안내 및 `pip install -r requirements.txt` 원클릭 설치를 진행합니다.
3. `시험 구분`(평가원/교육청), `학년`(고3/고2/고1), `과목`, `연도 범위`(2014~2028), `출처`를 선택합니다.
4. `목록 조회`로 EBSi 기출·EBSi 풀서비스·평가원 홈페이지 자료를 확인합니다.
5. `선택 다운로드`로 `downloads/`에 원본을 저장합니다. (`다운로드 중...` → `다운로드 완료!` / `다운로드 실패` 표시, ZIP은 안전하게 자동 압축 해제)
6. `에셋 추출`로 PDF에서 `.md`, `images/*.png`, `tables/*.png + .csv + .md`를 추출합니다. (스캔본은 OCR 시도 없이 `추출 불가 (스캔본/OCR 필요)`로 처리)
7. 추출된 마크다운(`.md`) 파일을 AI에게 분석용으로 제공합니다.

## Important Files

- 루트: `EBS_딸깍_다운로더_2.0.vbs`, `README.md`, `requirements.txt`, `.gitignore`
- `app/kice_archive_gui.py`: GUI 본체 (EBS 딸깍 다운로더 2.0, 파우스트 썸네일/아이콘, 필수 프로그램 설치 창 포함)
- `app/official_exam_sources.py`: EBSi 기출·EBSi 풀서비스 통합 조회, 다운로드, 안전 ZIP 압축 해제
- `app/kice_homepage_source.py`: 평가원 공식 홈페이지(`www.suneung.re.kr`) 어댑터
- `app/asset_extractor.py`: PDF → 마크다운(`.md`), 그림(`images/`), 표(`tables/` PNG·CSV·MD) 추출기 (OCR 불가 시 추출 불가 처리)
- `app/exam_routes.json`: 연도 범위(2014~2028), EBSi 엔드포인트, 풀서비스 `irecord`, 평가원 홈페이지 게시판 설정
- `app/subjects.json`: 평가원 고3(2028 포함) 및 교육청 고1·고2·고3 전 과목 프로필
- `app/archive_config.py` / `app/archive_config.json`: 앱 기본 설정
- `app/app_env_check.py`: Python 패키지 및 EBSi/평가원 접속 점검
- `app/assets/`: 파우스트 썸네일 및 아이콘(`faust_thumbnail.jpg`, `faust_icon.png`, `faust_icon.ico`)

## Agent Expectations

- DOCX 재조립, HTML 재조립, 스캔본 강제 전사(스크린샷 폴백)는 2.0에서 의도적으로 제거되었으므로 다시 추가하지 마세요.
- 영어 듣기 MP3는 저장만 하고 음성 전사를 시도하지 마세요. 제공 대본 PDF를 사용하세요.
- 평가원 시험 식별은 공식 제목의 `6월 모의평가/모평`, `9월 모의평가/모평`, `대학수학능력시험/수능` 기준을 유지하세요.
- 새 시험이나 2028학년도 과목 경로 추가 시 코드 하드코딩 대신 `app/exam_routes.json`과 `app/subjects.json` 확장을 우선하세요.

## Validation Commands

변경 후 루트 디렉토리에서 아래를 확인하세요.

```powershell
python -m json.tool app/subjects.json > $null
python -m json.tool app/archive_config.json > $null
python -m json.tool app/exam_routes.json > $null
python -m py_compile app/archive_config.py app/official_exam_sources.py app/kice_homepage_source.py app/asset_extractor.py app/kice_archive_gui.py app/app_env_check.py
python app/app_env_check.py
```

실조회 스모크 테스트 (임시 출력은 테스트 후 반드시 삭제):

```powershell
python app/official_exam_sources.py --academic-years 2027 --sessions 수능 --subject-id=63002 --subject-name "생활과 윤리" --area-ord 5 --target-cd D300 --exam-family kice --kice-area "사회탐구" --fullservice-area "사회" --source-mode all --out app/reports/smoke_2027.csv --timeout 12
```
