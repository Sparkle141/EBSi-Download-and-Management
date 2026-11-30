# 경로 및 유지보수 안내 (`app/exam_routes.json` / `app/subjects.json`)

**EBS 딸깍 다운로더 2.0**은 시험 출처 경로와 과목 정보를 코드에서 분리해 `app/` 안의 JSON 파일로 관리합니다.

## 1. 3개 출처 구조

1. **EBSi 기출문제 (`previousPaperListAjax.ajax`)**
   - `targetCd`: `D300`(고3), `D200`(고2), `D100`(고1)
   - `exam_family`:
     - 평가원(`kice`): 공식 제목이 `6월 모의평가/모평`, `9월 모의평가/모평`, `대학수학능력시험/수능`인 항목만 식별 (`시행연도 = 학년도 - 1`, 예외 월은 `special_execution_months` 참조)
     - 교육청(`office`): 공식 제목에 `학평` 또는 `학력평가`가 포함된 항목 식별 (`시행연도 = 표시 연도`)
2. **EBSi 풀서비스 (`RetrieveSCVMainTop.ajax`)**
   - 갓 시행된 시험은 EBSi 기출문제 탭으로 이동하기 전 `풀서비스` 메뉴(`irecord`)에 먼저 올라옵니다.
   - 앱은 기출 페이지 HTML에서 현재 활성 풀서비스 `irecord`를 자동 탐색하며, `app/exam_routes.json`의 `ebsi_fullservice_exams`에 직접 등록된 `irecord`도 함께 조회합니다.
   - 새 시험이 막 치러졌는데 자동 탐색에 안 보이면 `app/exam_routes.json`의 `ebsi_fullservice_exams`에 항목을 추가하세요.
3. **평가원 공식 홈페이지 (`www.suneung.re.kr`)**
   - `boardID=1500234` (수능), `boardID=1500236` (모의평가) 게시판을 조회합니다.
   - 탐구·제2외국어 등 영역 통합 ZIP으로 올라오는 첨부파일은 다운로드 시 CP949 파일명을 깨짐 없이 복원해 자동 압축 해제합니다.

## 2. 2028학년도 개편 과목 대응

- `app/subjects.json`에 `국어 (공통/2028)`, `수학 (공통/2028)`, `통합사회 (2028)`, `통합과학 (2028)`이 미리 등록되어 있습니다.
- 고3 평가원 시험에서 EBSi 기출 `subject_id`가 새로 부여되면 해당 항목의 `subject_id` 필드만 채워 넣으면 즉시 EBSi 기출 조회까지 동작합니다. (그전에도 평가원 홈페이지와 풀서비스 조회는 정상 동작합니다.)

## 3. 에셋 추출 정책 (`app/asset_extractor.py`)

- PDF 1개당 `<파일명>_assets/` 폴더를 생성합니다:
  - `<파일명>.md`: 2단 편집 읽기 순서 기준 텍스트 + 그림/표 마크다운 링크
  - `images/`: 그림 PNG 크롭 (`180 DPI`)
  - `tables/`: 표 PNG 크롭 + CSV(`utf-8-sig`) + Markdown 표(`.md`)
- 페이지에 텍스트 레이어가 없거나 스캔 이미지 비율이 임계치를 넘는 경우 강제 OCR을 수행하지 않고 **`추출 불가 (스캔본/OCR 필요)`**로 처리합니다.
