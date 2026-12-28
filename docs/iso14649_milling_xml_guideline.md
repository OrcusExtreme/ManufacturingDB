# ISO 14649 (STEP-NC) 밀링 XML 기반 공구 · Workplan · Workingstep 구현 수정 가이드라인

> **기준 시스템**: 공작기계지능화실험실 ManufacturingDB (계획의 출발점 `V3.3.4`, 이 계획을 담은 릴리즈 `V3.3.6`, 지금 판 `V3.3.8`, MySQL `8.0.46`, SQLAlchemy `2.0+`, FastAPI, Streamlit)  
> **1차 구현 범위**: **밀링(ISO 14649-10 / 11 / 111)** 도메인의 `Tool` · `Workplan` · `Workingstep` XML 기반 저장·검증·파싱·조회·내보내기  
> **확장 목표**: 현재 MySQL 8.0 아키텍처와 기존 NC+TDMS 파이프라인을 100% 하위 호환으로 유지하면서, 추후 **선반(ISO 14649-12 / 121)** 확장 및 필요 시 **PostgreSQL 네이티브 XML 전환**까지 매끄럽게 이어지도록 설계한다.  
> **개정 반영 (리뷰 보완판 + 방식 A 적용)**: 실제 코드베이스(`V3.3.4`) 대조 리뷰에서 발견된 스키마 이원화, `Workplan.nc_hash` 승격·병합 충돌, `TOOL_MASTER` 오투입 위험, `STEPNC_Plans/` Watchdog 오이동·스캔 순서, `master_tree` `INNER JOIN job`, `data_upload` `CORE_INPUTS`, `restore_from_vault`/`integrity_monitor`/`sync_column_comments`/`lxml` Python 3.14 호환성 이슈를 반영하였고, **ISO 14649-111 공구 클래스별 XSD 1.0 다형성(`xs:choice` 상속) 및 빈 XML 템플릿(`docs/schemas/templates/`) 설계(방식 A)**를 확정 반영하였다.  
> **2차 개정 (2026-12-24, `V3.3.4` 코드 재대조)**: 1차 개정판을 실제 코드와 다시 대조해 발견한 결함을 고쳤다. 핵심은 ① STEP-NC Workplan 신원을 `nc_hash='XML:<plan_xml_hash>'`로 **영구 고정**(NC MD5 승격 폐지), ② Job 없는 선등록 계획이 삭제되지 않게 하는 `is_protected_plan()` 단일 가드, ③ Job ↔ 계획 연결을 **Job `XML/` 폴더의 계획 XML 사본**이라는 명시적 근거로만 수행, ④ 해시 정의 분리(원본 바이트 SHA-256 / 정규형 SHA-256), ⑤ `TOOL_COLUMNS` 21개 고정 + 공구 마스터 루트 위치 검사 + 기존 공구 `spec_xml` 백필이다. 전체 변경 목록은 [0.3](#03-2차-개정-변경-요약)에 있다.  
> **3차 개정 (2026-12-24, P0·P1 구현)**: P0(사전 검증)과 P1(XSD·템플릿·예제)을 구현하고 시험까지 마쳤다. 결과는 [P0](#p0-사전-기술-검증-spike)과 [1.6](#16-p1-구현-결과-2026-12-24)에 있고, 그 과정에서 정해지거나 바뀐 규칙은 [0.4](#04-3차-개정-변경-요약)에 모았다.  
> **4차 개정 (2026-12-24, P2 구현)**: P2(새 컬럼 26개, 기동 시 스키마 보정, 기존 공구 XML 채우기)를 구현하고 실제 MySQL로 시험했다. 결과는 [2.6](#26-p2-구현-결과-2026-12-24)에 있고, 정해지거나 바뀐 규칙은 [0.5](#05-4차-개정-변경-요약)에 모았다.  
> **5차 개정 (2026-12-24, P3 구현)**: P3(공구 XML 올리기·내려받기, 보관소 정본, 인서트·홀더 승계, 계획 공구 비교)을 구현하고 실제 MySQL과 수집기로 시험했다. 실험실 DB에는 백업한 뒤 새 컬럼 26개를 붙이고 공구 50건의 XML을 채웠다. 결과는 [3.7](#37-p3-구현-결과-2026-12-24)에 있고, 정해지거나 바뀐 규칙은 [0.6](#06-5차-개정-변경-요약)에 모았다.  
> **6차 개정 (2026-12-27, P6 공구 마스터 화면 구현)**: Wave 1에 남아 있던 대시보드 공구 마스터 화면(XML 올리기·내려받기, 공구 하나 추가, 빈 템플릿, 공구별 XML 보기)을 구현하고 브라우저와 실제 MySQL로 시험했다. 이로써 Wave 1이 끝났다. 결과는 [6.3](#63-공구-마스터-화면-구현-결과-2026-12-27)에 있고, 정해지거나 바뀐 규칙은 [0.7](#07-6차-개정-변경-요약)에 모았다.   
> **7차 개정 (2026-12-27, P4 구현)**: P4(공정계획 XML의 검사·적재·Job 연결·보호·내보내기)를 구현하고 실제 MySQL로 시험했다. `STEPNC_Plans/` 폴더를 수집기가 알아보게 하는 일은 P5에서 앞당겼다. 결과는 [4.8](#48-p4-구현-결과-2026-12-27)에 있고, 정해지거나 바뀐 규칙은 [0.8](#08-7차-개정-변경-요약)에 모았다.  
> **8차 개정 (2026-12-27, P5 구현)**: P5(지워진 계획의 자동 복원, 복구 ZIP, 원문 무결성 검사, 가공 구간의 계획 절삭 거리)를 구현하고 실제 MySQL과 수집기 프로세스로 시험했다. 결과는 [5.6](#56-p5-구현-결과-2026-12-27)에 있고, 정해지거나 바뀐 규칙은 [0.9](#09-8차-개정-변경-요약)에 모았다.  
> **9차 개정 (2026-12-27, P6 나머지 구현)**: P6에서 남아 있던 REST API, 공정계획을 올리고 고르는 화면, 계층 화면과 툴패스 그림, 다운로드 센터, `DB 테이블`의 원문 제외를 구현하고 실제 MySQL과 브라우저로 시험했다. 이로써 Wave 2가 끝났다. 결과는 [6.4](#64-p6-나머지-구현-결과-2026-12-27)에 있고, 정해지거나 바뀐 규칙은 [0.10](#010-9차-개정-변경-요약)에 모았다.  
> **10차 개정 (2026-12-27, P7 구현)**: P7(설치본에서 도는 E2E 시험, 문서, 동봉 파이썬을 새로 만든 인스톨러, V3.3.4에서 올리는 업그레이드 시험)을 끝냈다. **P0부터 P7까지 모두 끝났고 `V3.3.6`으로 낸다.** 결과는 [7.4](#74-p7-구현-결과-2026-12-27)에 있고, 정해지거나 바뀐 규칙은 [0.11](#011-10차-개정-변경-요약)에 모았다.  
> **11차 개정 (2026-12-28, 재점검)**: 끝난 구현을 이 문서와 한 줄씩 다시 대조해 결함 7가지와 문서의 틀린 설명을 찾아 고쳤다. `V3.3.7`로 낸다. 결과는 [7.5](#75-재점검-결과-2026-12-28)에 있고, 바뀐 규칙은 [0.12](#012-11차-개정-변경-요약)에 모았다. 코드의 자리는 줄 번호 대신 함수 이름으로 적는다. 줄 번호는 고칠 때마다 어긋난다.  
> **12차 개정 (2026-12-28, 표준 적합성)**: 파일로 주고받는 XML을 ISO 14649-10·11·111의 정의와 ISO 10303-28의 XML 표현에 맞췄다. `V3.3.8`로 낸다. DB에 저장하는 형식과 신원·보호·연결 규칙은 그대로다. 바뀐 규칙은 [0.13](#013-12차-개정-변경-요약)에 모았고, 결과는 [적합성 보고서](iso14649_conformance_report.md)에 있다.  

---

### 0.13 12차 개정 변경 요약

파일로 주고받는 XML을 국제 표준 형식으로 바꾸면서 달라진 것이다. **이 문서의 P1.4·P1.5·P4.4가 설명하는 태그(`<tool_catalog>`, `<step_nc_plan>`)는 이제 DB에 저장하는 형식이자 V3.3.7까지의 파일 형식이다.** 새 형식의 대응표는 [설계안](iso14649_conformance_stage1_design.md) 3장, 검증 결과는 [적합성 보고서](iso14649_conformance_report.md)에 있다.

| 영역 | 11차 개정 | 12차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 내보내는 파일의 형식 | `<tool_catalog>`, `<step_nc_plan>` | ISO 10303-28의 `<iso_10303_28>`. 앞의 형식은 `fmt="v1"`(API는 `?format=v1`)로 계속 준다 | P3.3, P4.6 |
| 읽는 파일의 형식 | 위 두 가지 | 표준 형식까지 세 가지. 표준 파일은 맨 바깥 태그가 같아 작업 계획이 있는지로 공정계획과 공구 마스터를 가른다 | P4.3 |
| DB에 저장하는 형식 | `spec_xml`은 공구 태그 | 같다. 표준에만 있는 값은 확장 영역 `<standard_attributes>`에 둔다. 새 컬럼은 없다 | P2.3, P3.3 |
| 표준에 자리가 없는 값 | 표준 태그 사이에 섞임 | 파일 끝의 `mdb:extension` 한 곳. 지워도 표준에 맞는다 | P1.3 |
| 공구의 위치 | 공정마다 통째로 적음 | 한 번 적고 `ref`로 가리킴 | P1.5 |
| 단위 | mm/min, RPM | 파일에는 m/s, 1/s(M3는 음수). DB는 그대로 | P4.4 |
| 표준이 요구하는 값이 없을 때 | 해당 없음 | 지어내지 않는다. 공구는 `mdb:extension`에만 적고, 공정계획은 모자란 값을 알리고 거부한다 | P3.3, P4.6 |
| 치수 공차 | 적지 않음 | 모르면 0. `plus_minus_value`는 0을 받지 않아 `limits_and_fits`의 편차 0으로 적는다 | P4.6 |
| 공구 하나만 든 파일 | 태그가 달라 공구 마스터로 읽히지 않음 | 표준 형식은 태그가 같으므로 `kind="tool"`로 가려 거부한다 | P3.4 |
| 빈 템플릿 | `docs/schemas/templates/` | 표준 형식으로 바꿈. 기존 형식은 `docs/schemas/templates_v1/` | P1.2 |

---

## 목차

- [0. 현황 진단 및 설계 원칙](#0-현황-진단-및-설계-원칙)
- [전체 구현 로드맵 (P0 ~ P7) 및 3단계(MVP) 분할](#전체-구현-로드맵-p0--p7-및-3단계mvp-분할)
- [P0. 사전 기술 검증 (Spike)](#p0-사전-기술-검증-spike)
- [P1. ISO 14649 밀링 XML 표준 규격 및 XSD 확정](#p1-iso-14649-밀링-xml-표준-규격-및-xsd-확정)
- [P2. 데이터베이스 스키마 확장 및 무중단 보정](#p2-데이터베이스-스키마-확장-및-무중단-보정)
- [P3. 공구(Tool) XML 검증·파싱 엔진 및 마스터 양방향 연동](#p3-공구tool-xml-검증파싱-엔진-및-마스터-양방향-연동)
- [P4. 밀링 Workplan · Workingstep STEP-NC XML 파서 및 역직렬화기](#p4-밀링-workplan--workingstep-step-nc-xml-파서-및-역직렬화기)
- [P5. 수집 파이프라인 · 파일 레이아웃 · TDMS 연계 · 복구 · 무결성](#p5-수집-파이프라인--파일-레이아웃--tdms-연계--복구--무결성)
- [P6. REST API 및 Streamlit 웹 대시보드 UI 통합](#p6-rest-api-및-streamlit-웹-대시보드-ui-통합)
- [P7. 테스트 스위트 · 기존 데이터 검증 · 배포 인스톨러 반영](#p7-테스트-스위트--기존-데이터-검증--배포-인스톨러-반영)
- [부록 A. 선반(ISO 14649-12/121) 확장 브리지 (P8+)](#부록-a-선반iso-14649-12121-확장-브리지-p8)
- [부록 B. 향후 PostgreSQL 전환 대비 체크리스트](#부록-b-향후-postgresql-전환-대비-체크리스트)

---

## 0. 현황 진단 및 설계 원칙

### 0.1 현재 시스템의 4가지 XML/데이터 경계 정리

현재 시스템에는 성격이 서로 다른 데이터가 섞여 있으므로, 수정 전 경계를 명확히 분리해야 한다.

| 데이터 종류 | 성격 | 현재 처리 위치 | 변경 후 역할 |
| :--- | :--- | :--- | :--- |
| **장비 실행 XML (`<WorkModel>`)** | 과거 CNC 장비가 가공 후 출력하던 실행 요약 로그 | `backend/parsers/xml_parser.py` → `job_file_archive` 보관, 빈 칸 보충 | **기존 유지** (장비 실행 메타 전용, 공정계획 XML과 분리) |
| **공구 마스터 XML (`<tool_catalog>`)** | ISO 14649-111 기반 공구 제원(바디·인서트·홀더·절삭 가이드) | *(신규)* — 현재는 `docs/tool_iso14649.csv` 평면 테이블만 지원 | **`tool.spec_xml` + 핵심 컬럼 동기화** (CSV/XLSX와 양방향 호환) |
| **STEP-NC 공정계획 XML (`<step_nc_plan>`)** | ISO 14649-10/11 기반 정적 공정계획(`workpiece`, `features`, `operations`, `work_plans`, `toolpath`) | *(신규)* — 현재는 `.nc`를 `nc_parser.py` + `nc_geometry.py`로 역산 추정 | **`part` · `workplan` · `workingstep`의 최상위 정적 계획 원천** + `workplan_file_archive` 원문 보관 |
| **TDMS (+ 선택 NC/Log/조도)** | 동적 가공 실행 실측(가공 시작·종료, 절삭시간, 12.8kHz 센서, 조도) | `tdms_visualizer.py`, `tdms_alignment.py`, `roughness_parser.py` | **기존 유지** (`job` · `machine_log` · `surface_roughness` 담당 → 계획 대 실측 비교 기반) |

### 0.2 핵심 아키텍처 불변 원칙 (Design Invariants)

1. **MySQL 8.0 하이브리드 저장 원칙 (관계형 핵심 컬럼 + XML 원문)**
   - 자주 검색·조인·정렬·제약 검사하는 핵심 속성(`tool_code`, `iso14649_class`, `cutter_diameter`, `number_of_teeth`, `spindle_speed`, `feed_rate`, `depth_of_cut`, `feature_type`, `operation_type` 등)은 기존 관계형 컬럼을 그대로 유지한다.
   - CSV나 평면 컬럼에 담기 어려운 계층·중첩 제원(다수 `<cutting_component>` 인서트, 홀더/게이지 어셈블리, 명시적 `<its_toolpath>`, CAPP `<note>`, `<setup>` 정보 등)은 `MEDIUMTEXT`/`LONGBLOB` XML 컬럼에 보존한다. 바이트까지 원문 그대로인 것은 공정계획 파일(`stepnc_xml_content`)뿐이다. 공구의 `spec_xml`은 DB 값에서 다시 적고 확장 영역만 원문을 옮긴다(원칙 6).
   - **XML 문법(Well-formed) + XSD 규격 + 비즈니스 규칙 검증**은 Python 백엔드(`lxml`, P0 검증 통과 기준)를 단일 출처(Single Source of Truth)로 삼는다. (PostgreSQL을 쓰더라도 XSD 검증은 어차피 Python 계층에서 수행해야 한다.)
   - **XML 파서 단일화 (전 경로 외부 엔티티 차단)**: XML은 모두 `backend/xml_safe.py`로 읽는다(`resolve_entities=False, no_network=True, dtd_validation=False, huge_tree=False`). 우리가 규격을 정한 XML은 `read_xml()`(`DOCTYPE` 거부), 장비가 만든 `<WorkModel>`은 `read_machine_xml()`을 쓴다. 기존 `ElementTree` 파싱 4곳(`xml_parser.py`, `tool_assignment.py`, `tdms_alignment.py`, `compare_xml_tdms.py`)은 P3에서 바꿨다. 표준 라이브러리 파서를 다시 쓰는 코드가 생기면 `test_xml_safe.py`가 실패한다.
     - *참고*: 표준 라이브러리 `ElementTree`도 외부 엔티티를 만나면 `ParseError: undefined entity`로 거부한다(실측). 즉 그전에도 XXE에 노출된 상태는 아니었고, 이 항목의 목적은 긴급 보안 수정이 아니라 **파서·오류 메시지·크기 제한의 단일화**다. 실제 `<WorkModel>` 파일들을 두 파서로 읽어 결과가 같은 것을 확인했다.
   - **중복 대용량 저장 방지**: 전체 `<its_toolpath>` `<moves>` 원문은 `workplan_file_archive.stepnc_xml_content`(`LONGBLOB`) 한 곳에만 보존한다. `workingstep.spec_xml`과 `workingstep.toolpaths`(JSON)에는 `<moves>` 좌표 목록을 넣지 않는다(`toolpaths`는 기존 NC 파서와 같은 9개 요약 키만 — P4.4 C).
   - **대용량 컬럼 지연 로딩**: 신규 `MEDIUMTEXT`/`LONGBLOB` 컬럼은 `models.py`에서 `deferred()`로 선언한다. 행을 통째로 읽는 기존 조회(`db.query(Tool)...`, `query(Workingstep)...`, `query(WorkplanFileArchive)...`)가 XML 원문까지 함께 끌어오지 않게 하기 위해서다. 원문이 필요한 곳만 세션 안에서 `undefer()` 또는 컬럼 지정 조회를 쓴다(세션이 닫힌 뒤 접근하면 `DetachedInstanceError`).
     - **`deferred()`만 넣으면 오히려 느려진다** (P0-2 실측). REST API의 `model_to_dict()`가 모든 컬럼을 `getattr`로 읽기 때문에 미뤄 둔 원문을 행마다 따로 `SELECT`한다(`/export/all`: 16번 → 2,166번). 그래서 **`model_to_dict()`가 그 컬럼을 이름으로 먼저 거른다**(P2에서 `deferred()` 선언과 함께 넣었다). `deferred()` 컬럼을 새로 더할 때는 `api/serializers.py`의 제외 이름에도 넣는다. 빠뜨리면 `test_api_serializers.py`가 실패한다.
2. **기존 NC 전용 밀링 파이프라인과 100% 하위 호환**
   - `workplan.plan_source` 컬럼은 **`'NC'` | `'STEPNC_XML'` 두 값만** 쓴다(`server_default='NC'`). 장비 XML(`<WorkModel>`)만 있는 Workplan도 워킹스텝은 NC 파서가 만들므로 `'NC'`다. 값이 늘면 보호 판정 분기만 늘어난다.
   - `plan_source = 'NC'`인 기존 Workplan은 현행 `nc_parser.py` + `nc_geometry.py`(Z-map 추정) 경로를 그대로 사용한다.
   - `plan_source = 'STEPNC_XML'`인 Workplan은 STEP-NC XML이 진실 원천이므로, 뒤늦게 `.nc` 파일이 도착하거나 `resync_workingsteps.py` / `resync_part_workingsteps()`가 실행되어도 **XML로 생성된 Workingstep을 NC 파서가 덮어쓰지 못하게 보호**한다.
   - 보호 판정은 `job_manager.is_protected_plan(wp)`(= `wp.plan_source == 'STEPNC_XML'`) **한 함수**로 한다. Workplan을 바꾸거나 지우는 7곳(`adopt_workplan_identity`, `discard_orphan_workplan`, `xml_parser`의 Job 이동, `_adopt_tdms_program`, `sync_workplan_nc_cutting_conditions`, `resync_workingsteps`, `clean_dummy_data`)이 모두 이 함수를 호출한다(P4.2). 곳마다 조건식을 따로 쓰지 않는다.
   - **Job이 0건인 STEPNC Workplan은 정상 상태**(선등록 계획)다. 현행 `discard_orphan_workplan()`(`job_manager.py`)은 Job이 없는 Workplan을 삭제 대상으로 보므로, 가드 없이 구현하면 선등록 계획이 수집 도중 사라진다.
3. **공구 마스터 보호 원칙 유지 (오투입 자동 교체 차단 포함)**
   - 현행 원칙(수집·업로드로 `tool` 테이블을 수정·교체하는 것은 `tool_inserter.py`뿐)을 유지한다. 그 밖에 `tool`을 고치는 것은 관리 작업이다: `DB 테이블`의 인증된 편집, 초기화, 기동 시 스키마 보정(XML 채우기), 옛 구조 옮기기.
   - STEP-NC 공정계획 XML 안에 공구 요소(`<endmill>`, `<twist_drill>` 등)가 들어 있어도 `stepnc_xml_parser.py`는 `tool` 테이블에 임의로 행을 INSERT/UPDATE하지 않는다. 대신 T번호(`tool_number`)로 장착 공구와 연결(`tool_id`)하고 — 기존 `relink_workingsteps()`와 같은 규칙 — XML 원문의 `<tool_reference>` 조각은 `workingstep.planned_tool_spec`에 스냅샷으로 보존한다.
   - **`{JobID}/XML/`에 잘못 들어온 `TOOL_MASTER` XML은 절대 자동 적재하지 않는다.** 공구 마스터 교체는 감시 폴더 **루트 바로 아래** 파일 또는 대시보드 `공구 마스터` 화면에서만 허용한다.
     - V3.3.5까지는 이름과 확장자만 보아서, 깊은 폴더에 있는 `공구 마스터.csv`도 공구 마스터로 적재됐다. P3에서 `.xml`을 받기 시작하면서 폴더 위치도 보게 고쳤다(P3.4-1).
   - `tool_inserter.TOOL_COLUMNS`(21개)는 **그대로 고정**한다. 이 목록 하나가 CSV 헤더 검증, CSV 내보내기 바이트 동일성, `INSERT` 열 목록, `tool_assignment`의 스냅샷·재연결 키를 모두 결정하기 때문이다. XML 관련 4개 컬럼은 별도 `TOOL_DB_COLUMNS`로 다룬다(P3.4-2).
4. **무중단 스키마 보정 및 인스톨러 업그레이드 호환**
   - 모든 신규 컬럼은 `backend/DB/schema_patch.py`의 `PENDING_COLUMNS`에 등록한다. **신규 인덱스는 만들지 않는다** — STEPNC 계획 조회는 `nc_hash = 'XML:' + plan_xml_hash`이므로 기존 `uq_workplan_identity`가 그대로 인덱스 역할을 한다.
   - `tool` 테이블 신규 컬럼은 **`AFTER`로 위치를 지정**해 추가한다. `verify_tool_csv.py`의 [10]이 실제 테이블과 DDL의 컬럼 **순서**까지 비교하므로, 기본 동작대로 맨 끝(`updated_at` 뒤)에 붙으면 검증이 깨진다.
   - 컬럼을 더할 때는 `models.py`와 `PENDING_COLUMNS`를 함께 고친다(`tool`이면 `docs/tool_iso14649_schema.sql`까지). 한쪽을 빠뜨리거나 형식·기본값·설명·순서가 다르면 `test_schema_patch.py`가 실패한다.
   - V3.3.4까지 `ensure_schema()`는 첫 실패에서 나머지 컬럼을 모두 건너뛰었다. P2에서 **컬럼별 독립 실행·개별 보고**로 고쳤다(P2.4).
   - `models.py` 주석은 최초 `ADD COLUMN` 시 DB에 반영되며, 이후 주석 변경 시에는 `sync_column_comments.py`의 제약(`DEFAULT`/`EXTRA` 컬럼 건너뜀)을 감안해 검증한다.
   - 기존 `DROP TABLE` 없는 점진적 `ALTER TABLE ADD COLUMN` 원칙을 지켜 현장 배포 PC의 인플레이스 업그레이드(`Setup_ManufacturingDB_v*.exe`)가 끊기지 않게 한다.
5. **선반 확장 및 표준화 대비 규약**
   - 첨부 선반 XML(`TOOLPATH_RIGHT_MACHINING_p1c1t1.xml`)에서 발견된 4가지 문제(동적 루트명 `<TOOLPATH_RIGHT>`, Python 문자열 `"None"`·`"[]"`, 공구 재질/코팅 누락, 좌표계 기준 미명시)를 밀링 XML 규격 정의 단계(P1)부터 원천 제거한다.
6. **해시 정의 (원본 바이트 / 정규형 분리)**
   - **파일 무결성용** (`stepnc_xml_sha256`, `nc_file_sha256`): 저장한 **원본 바이트 그대로**의 SHA-256. `integrity_monitor.py` → `integrity.verify_content()`가 BLOB 원본 바이트를 다시 해시해 대조하므로, 정규화한 값을 넣으면 30분마다 '손상'으로 오탐한다.
   - **내용 동일성용** (`workplan.plan_xml_hash`, `tool.spec_xml_sha256`): `xml_safe.canonical_sha256()` 한 함수의 결과. 절차는 ① `remove_blank_text=True`로 파싱 → ② `etree.tostring(method="c14n2", strip_text=True)` → ③ SHA-256.
     - 실측(lxml 6.2.1): `c14n`/`c14n2`만으로는 들여쓴 XML과 한 줄 XML의 해시가 **다르다**(C14N은 공백 텍스트 노드를 지우지 않는다). `strip_text=True`를 주어야 같아진다.
     - `12.000`과 `12`는 어떤 옵션으로도 해시가 다르다. 그래서 공구 `spec_xml`은 업로드된 파일 조각을 그대로 저장하지 않고, **DB 값에서 `_cell_out()` 숫자 표기로 다시 직렬화한 결과**(확장 노드는 원문 유지)를 저장·해시한다. CSV로 넣든 XML로 넣든 같은 공구는 같은 해시가 된다.
     - 주석과 처리 명령도 내용으로 센다(루트 앞의 주석 포함). `DOCTYPE`이 있는 파일은 해시를 내지 않고 `ValueError`로 거부한다.
     - 공정계획 XML은 다시 직렬화하지 않는다(원문 보존이 우선). 따라서 숫자 표기만 바꾼 계획 파일은 다른 계획(새 버전)으로 취급된다 — 의도된 동작이다.
   - `plan_xml_hash` = 정규형 SHA-256 앞 16자리(16hex). `nc_hash = 'XML:' + plan_xml_hash`(총 20자, `VARCHAR(32)`에 수납). 기존 NC `nc_hash`(MD5 8자리)는 변경하지 않는다.
7. **STEPNC 계획 신원은 영구, Job 연결은 명시적 근거로만**
   - STEPNC Workplan의 신원은 `(part_code, program_code, 'XML:<plan_xml_hash>')`로 고정이며, NC·TDMS·장비 XML 어느 것이 와도 바뀌지 않는다. **NC는 계획의 첨부물**이다(`workplan_file_archive.nc_*`가 비어 있을 때만 채움).
     - 1차 개정판의 "NC 도착 시 `nc_hash`를 NC MD5로 승격"은 **폐지**한다. 같은 Part에 같은 프로그램의 NC Workplan이 이미 있으면(실제 DB의 `O0911`·`O1110`이 그렇다) 승격값이 `uq_workplan_identity`와 충돌하고, 그때 `adopt_workplan_identity()`는 두 행을 병합한 뒤 한쪽을 삭제한다. STEPNC 계획과 그 워킹스텝이 사라지는 경로다.
   - Job을 STEPNC 계획에 연결하는 근거는 **그 Job 폴더 `XML/` 안의 `<step_nc_plan>` 파일** 하나뿐이다. 프로그램 이름이 같다는 이유로 자동 연결하지 않는다(같은 이름의 NC Workplan과 구분할 수 없고, 파일 도착 순서에 따라 결과가 달라진다).
     - 대시보드에서 선등록 계획을 골라 Job을 만들면, 시스템이 그 계획 XML을 Job `XML/` 폴더에 **복사**한다. 이후 처리 경로는 사용자가 파일을 직접 넣은 경우와 같다.
     - 연결 근거가 원본 폴더와 보관소에 파일로 남으므로, 보관소 복원(폴더 복사 + 재수집) 뒤에도 같은 연결이 재현되고 파일 도착 순서와도 무관하다.

### 0.3 2차 개정 변경 요약

1차 개정판을 읽고 작업을 준비하던 사람을 위한 차이 목록이다. 처음 읽는 사람은 건너뛰어도 된다.

| 영역 | 1차 개정판 | 2차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| STEPNC Workplan 신원 | NC 도착 시 `nc_hash`를 NC MD5로 승격 | `'XML:<plan_xml_hash>'` 영구, NC는 첨부물 | 0.2-7, P2.3 ④, P4.5 |
| 계획 보호 | 곳마다 `plan_source`/`nc_hash LIKE` 조건 | `is_protected_plan()` 한 함수, 6곳 공용 (7차 개정에서 `clean_dummy_data`를 더해 7곳) | 0.2-2, P4.2 |
| Job ↔ 계획 연결 | 규칙 없음(투입 위치에 따라 암묵 연결) | Job `XML/`의 계획 XML 사본으로만 연결 | 0.2-7, P4.2, P5.3 |
| 해시 | "C14N SHA-256" 하나 | 원본 바이트용 / 정규형용 분리, `strip_text=True` | 0.2-6, P0-3 |
| `plan_source` 값 | `NC` / `STEPNC_XML` / `XML_LEGACY` | `NC` / `STEPNC_XML` | 0.2-2, P2.3 ④ |
| 인덱스 | `idx_workplan_plan_xml_hash` + `PENDING_INDEXES` | 만들지 않음 | 0.2-4, P2.4 |
| `tool` 컬럼 위치 | 지정 없음(맨 끝) | `AFTER memo …` | P2.3 ① |
| `TOOL_COLUMNS` | 언급 없음 | 21개 고정 + `TOOL_DB_COLUMNS` 분리 | 0.2-3, P3.4-2 |
| 공구 마스터 판별 | 파일명 힌트에 `"tool_catalog"` 추가 | 힌트 추가 없음, 루트 위치 검사 선행 | P3.4-1 |
| 기존 공구 `spec_xml` | 다음 업로드 때 채워짐 | 스키마 보정 직후 1회 백필 | P2.4 |
| CSV 재업로드 | 확장 노드 있으면 교체 거부 | 확장 노드를 새 행으로 승계, 승계 불가일 때만 거부 | P3.3 |
| 프로브 자동 매핑 | 항상 `teeth=0`·`NEUTRAL` | 장착 공구이고 값이 비었을 때만 | P1.4, P3.3 |
| `workingstep.tool_id` | 1순위 `tool_code`+`model_code` | T번호만(기존 `relink_workingsteps`와 동일) | P4.4 C |
| `toolpaths` JSON | `moves_count`, `moves` 포함 | 기존 9개 키, 좌표 목록 없음 | P4.4 C |
| 파일당 `<work_plan>` | 제한 없음 | v1은 1개 | P1.5 |
| CHECK 제약 | 일반화 선택지 | 그대로 유지(확정) | P2.3 ① |
| 절삭 이동거리 | 계획값을 `cutting_moving_distance`에 기록 | `machining_window`에만 기록 | P5.4 |
| NC 역생성 XML | 표시 없음 | `generated_from="NC"`, 재투입 거부 | P4.6 |
| `lxml` | P0에서 확인 예정 | 확인 완료(6.2.1, cp314) | P0-1, P7.2 |

### 0.4 3차 개정 변경 요약

P0·P1을 구현하면서 정해지거나 바뀐 것이다. 2차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 2차 개정 | 3차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| `deferred()` 적용 | P2에서 선언, 직렬화기 수정은 P6(Wave 3) | 직렬화기의 XML 이름 제외를 **P2의 같은 커밋**으로 앞당김 | 0.2-1, P2.2, P6.1 |
| `lxml` 배포 파일 | P7(Wave 3) | **P3을 담은 첫 릴리즈**에 함께 넣음 | 로드맵, P7.2 |
| 루트 태그 검사 | XSD가 본다고 가정 | 공구 태그도 단독 루트로 유효하므로 파이썬이 본다 | P1.2, P3.3, P4.3 |
| 태그 순서 | 정하지 않음 | 자유. 정해진 곳은 `<tool_reference>`·`<circular_move>` 둘뿐 | P1.3-6 |
| 숫자 타입 | 정하지 않음 | 공구 제원 `xs:decimal`, 공정계획 `xs:double` | P1.3-7 |
| 빈 태그 | `<memo/>`·`<note/>`만 | 자유 문구 칸 10개 | P1.3-3 |
| 형상 치수 | `width` ~ `ends` | NC 파서가 만드는 형상 키 전부 | P1.5, P4.4 C |
| 사람이 적은 공정 이름 | 담을 곳 없음 | `<unclassified_operation>`의 `<operation_label>` | P1.5, P4.4 C, P4.6 |
| 계획값 계산 | 툴패스 `<moves>`에서 계산 | 적힌 값이 먼저, 없으면 계산 | P1.5, P4.4 C |
| 값이 하나도 없는 공구 | 언급 없음 | 거부 (CSV에서 빈 줄이 되어 사라진다) | P3.3 |
| 제어 문자가 든 글자 | 언급 없음 | 거부 (XML 1.0에 적을 수 없다) | P3.3 |

### 0.5 4차 개정 변경 요약

P2를 구현하면서 정해지거나 바뀐 것이다. 3차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 3차 개정 | 4차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 공구를 XML로 적는 코드 | P3에서 만듦 | P2에서 만들었다(`tool_xml.py`의 쓰는 쪽). P3은 읽기·검증·확장 영역을 더한다 | P2.2, P3.2, P3.3 |
| 기존 공구의 XML 채우기 | 컬럼을 붙인 직후, 남으면 다음에 다시 | XML이 빈 공구가 있으면 서비스를 켤 때마다 | P2.4 |
| 공구 도메인 채우기 | 컬럼을 붙인 직후 SQL로 한 번 | XML과 함께 채운다. 이미 정해 둔 값은 바꾸지 않는다 | P2.4 |
| 채운 뒤 보관소 저장 | `archive_tool_master()`를 한 번 호출 | 호출하지 않는다. 보관소의 `공구 마스터.xml`은 P3이 만든다 | P2.4, P3.4-3 |
| 다른 작업이 쓰고 있는 표 | 언급 없음 | 표마다 10초만 기다리고 다음 기동에 맡긴다 | P2.4 |
| 함께 켜지는 서비스 | 언급 없음 | 한 번에 한 서비스만 보정하고 나머지는 차례를 기다린다 | P2.4 |
| 옛 구조의 공구 테이블 | 건너뛰고 안내 | 같다. 안내하는 도구(`migrate_tool_iso14649.py`)가 오류로 멈추던 것도 고쳤다 | P2.4 |
| 제원만 고친 공구의 XML | 언급 없음 | 옛 값으로 남는다. P3에서 다시 적게 한다 | P3.4-6, P6.2-5 |
| `DB 테이블` 화면 | 언급 없음 | `SELECT *`로 읽어 XML 원문까지 가져온다. P6에서 고친다 | P6.2-5 |

### 0.6 5차 개정 변경 요약

P3을 구현하면서 정해지거나 바뀐 것이다. 4차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 4차 개정 | 5차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 보관소 복원에서 CSV 빼기 | P5 | P3에서 했다. 보관소에 두 파일이 함께 생기는 순간부터 필요하다 | P3.4-3, P5.2-6 |
| 켤 때 `.xml`과 `.csv`가 함께 있으면 XML만 | P5 | P3에서 했다. 같은 이유다 | P3.4-1, P5.2-3 |
| 보관소에 쓰는 순서 | 정하지 않음 | XML이 먼저. XML을 못 쓰면 CSV도 바꾸지 않는다 | P3.4-3 |
| 보관소의 `공구 마스터.xml` 만들기 | 기동 때 한 번 | 수집기가 시작할 때와 설치할 때. DB와 보관본 CSV가 다르면 CSV의 내용으로 만든다 | P3.4-3 |
| 확장 영역을 버려도 된다는 확인 | `allow_drop_extensions` | 같다. XML로 올릴 때는 승계 자체를 하지 않는다(`keep_extensions=False`) | P3.3, P3.4-3 |
| 승계하는 것 | 확장 영역 | 확장 영역, 사람이 정한 `tool_domain`, 분류가 없는 재고의 태그 이름 | P3.3 |
| 제원과 어긋난 XML | 다시 적는다 | 같다. 적을 수 없게 된 공구는 XML을 비우고, 인서트·홀더 정보도 지웠으면 그 사실을 알린다 | P3.4-6 |
| 채우기의 행 잠금 | 읽을 때마다 | 고칠 것이 있을 때만 잠그고 다시 읽는다. 켤 때마다 공구 테이블을 잠그지 않는다 | P2.4, P3.4-6 |
| 계획 공구 비교에서 모르는 값 | 계획 쪽에 없으면 넘긴다 | 실제 공구 쪽에 없어도 넘긴다. 비교할 칸이 없으면 `None` | P3.5 |
| 한 T번호에 계획 공구가 여럿 | 언급 없음 | 하나라도 다르면 `False` | P3.5 |
| 빈 템플릿 | 12개는 파일, 나머지는 실행 중에 생성 | 31종 모두 파일(`docs/schemas/templates/`) | P1.2, P3.3 |
| 공구 XML의 주석 | 언급 없음 | 확장 영역 안의 주석만 남는다. 나머지는 저장하지 않는다 | P3.3 |
| `tool_id` 같은 칸에만 값이 있는 CSV 행 | 언급 없음 | 거부한다. 제원이 하나도 없는 공구는 XML로 적을 것이 없다 | P3.3 |
| 준비되지 않은 공구 마스터 파일 | 언급 없음 | 처리한 것으로 표시하지 않는다. 저장이 끝나면 다시 본다 | P3.4-1 |
| 공구 마스터 전체를 다루는 시험 | `test_tool_xml.py`에 추가 | 따로 둔다: `test_tool_master_xml.py`, `verify_tool_master_xml.py` | P7.1 |

### 0.7 6차 개정 변경 요약

P6의 공구 마스터 화면(P6.2-1)을 구현하면서 정해지거나 바뀐 것이다. 5차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 5차 개정 | 6차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 입력 폼이 하는 일 | 정하지 않음 | 공구 마스터의 맨 뒤에 공구 하나를 더한다(`add_tool()`). 나머지 공구와 `tool_id`는 그대로다 | P3.4-7, P6.2-1 |
| 채운 템플릿을 올릴 곳 | 언급 없음(카탈로그 루트가 아니라 교체로는 거부) | `공구 추가` 탭에서 받는다. 인서트·홀더까지 들어간다 | P6.2-1 |
| 폼에 보일 칸 | 무관한 치수 칸을 숨긴다 | 그 종류의 템플릿 파일에서 읽는다(`template_cells()`). 허용표를 화면에 따로 두지 않는다 | P3.3, P6.2-1 |
| 공구를 더한 뒤의 이력 연결 | 언급 없음 | 연결할 공구가 없던 워킹스텝과 Job 지정만 다시 본다. 이미 이어진 것은 건드리지 않는다 | P3.4-7 |
| 단추를 두 번 누름 | 언급 없음 | 같은 T번호나 모든 칸이 똑같은 재고는 거부한다 | P3.4-7 |
| 유실 대상 목록 | `problems`에 섞여 있음 | `ImportResult.lost`로 따로 준다. 화면은 이것이 있을 때만 확인란을 띄운다 | P3.4-3 |
| 볼 엔드밀 코너 R 경고 | XML로 읽을 때 서버 로그에만 | CSV로 바꿀 때도 보고, 화면에 보인다(`ImportResult.doubts`) | P3.4-3 |
| `DB 테이블`에서 고친 공구의 XML | Wave 2 | 앞당겼다. 고친 뒤 바로 내려받은 XML에 옛 제원이 들어 있으면, 그것을 다시 올릴 때 고친 값이 되돌아간다 | P6.2-5 |

### 0.8 7차 개정 변경 요약

P4를 구현하면서 정해지거나 바뀐 것이다. 6차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 6차 개정 | 7차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| `STEPNC_Plans/` 수집 | P5에서 | P4로 앞당겼다. 이 분기가 없으면 수집기가 계획 파일을 `STEPNC_Plans/XML/`로 옮기고 `STEPNC_Plans`라는 Job을 만든다 | P4.2-8, P5.2-3 |
| `clean_dummy_data.py` | 고치지 않고 시험만 더한다 | 보호 가드를 넣었다. 프로그램 이름이 `Unknown`이거나 `UNKNOWN_WORKPLAN_…`인 계획은 이름만 보고 지워질 수 있었다 | P4.2-7 |
| 건너뛴 계획의 수 | `resync_part_workingsteps()`가 함께 반환 | 반환값은 그대로 두고 `count_stepnc_plans()`로 따로 센다. 기존 시험을 고치지 않기 위해서다 | P4.2-3 |
| 수정본의 제자리 교체 | Job 0건이면 교체 | 같은 내용의 파일이 그 폴더에 따로 남아 있으면 교체하지 않는다. 교체하면 남은 파일이 켤 때마다 계획을 다시 만든다 | P4.5 |
| Job 폴더의 계획 파일을 다른 계획으로 바꿈 | 정하지 않음 | Job의 연결도 새 계획으로 옮긴다. 예전 계획은 지우지 않는다 | P4.5 |
| `machining_window`의 새 키 | `program_mismatch`만 | `plan_program`(계획의 프로그램)과 `nc_sha256`(구간을 판별한 NC)을 더했다. 계획에 붙은 다른 Job의 NC로 판별한 뒤 자기 NC가 오면 한 번 다시 판별한다. `nc_sha256`은 그 뒤 계획이 없는 Job에도 적게 됐다(4.8의 "Job과 NC의 짝") | P4.2-5, P4.5 |
| 틀린 계획의 안내 | 원인 한 줄 | 고칠 곳마다 줄 번호와 까닭을 한국어로 적는다(20곳까지) | P4.3 |
| 이어지는 이동의 시작점 | 앞 패스의 마지막 이동 | 공구를 바꾸면 잇지 않는다. 시작점을 모르는 패스는 시작점과 길이를 비워 둔다 | P4.4 C |
| 같은 계획을 동시에 넣음 | 언급 없음 | 늦은 쪽이 유일 키에 걸리면 한 번 다시 시도해 먼저 들어간 계획을 쓴다 | P4.3 |
| 설치 확인의 "예전 규칙으로 나눈 워킹스텝" | 언급 없음 | 계획은 세지 않는다. 계획에는 패스 수가 없어도 정상이다 | P4.2-9 |

### 0.9 8차 개정 변경 요약

P5를 구현하면서 정해지거나 바뀐 것이다. 7차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 7차 개정 | 8차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 되돌릴 원문 고르기 | 원본 경로 → 보관소 → DB BLOB | 순서는 같다. 다만 **내용이 그 계획과 같은 것만** 쓴다(`plan_xml_hash` 비교). 이름이 같은 수정본이나 깨진 파일을 되돌리면 다시 수집할 때 다른 계획이 된다 | P5.5 |
| 보관소의 Job `XML/` | 원본과 같은 파일이 모두 있음 | **그 Job이 따르는 계획만** 둔다. 다른 계획은 보관소의 `STEPNC_Plans/`로 옮긴다. 계획을 다른 이름의 파일로 바꿔 넣은 Job은 보관소에 계획이 둘이 되고, 복원하면 이름이 앞선 쪽(따르지 않는 계획)에 연결됐다 | P5.3 |
| 계획에 연결된 Job의 NC 복원 | 계획에 붙은 NC를 넣음 | 그 NC가 이 Job의 것일 때만 넣는다. 계획에 붙은 NC는 하나뿐이라 다른 Job의 것일 수 있다 | P5.5 |
| 계획 절삭 거리의 합 | 합계를 적음 | 거리를 모르는 스텝이 하나라도 있으면 적지 않는다. 아는 것만 더하면 계획이 실제보다 짧아 보인다. NC가 있는 Job에도 적는다 | P5.4 |
| 복구 ZIP의 계획 | `STEPNC_Plans/`의 계획 | Job이 없고 Job 폴더로만 들어왔던 계획도 `STEPNC_Plans/`에 넣는다. 그러지 않으면 ZIP 어디에도 없다 | P5.5 |
| 프로젝트 폴더를 지웠을 때 | 언급 없음 | 되돌린다. 탐색기로 지우면 Windows가 폴더 이름 하나만 알려서, 지금까지는 Job도 되돌아오지 않았다 | P5.2-3 |
| 지운 직후 변환기가 산출물을 다시 만든 Job 폴더 | 언급 없음 | `processed_parquet/`만 있는 폴더는 지워진 것으로 보고 원본을 되돌린다. 지금까지는 "남아 있는 폴더"로 봐서 되돌리지 않았다 | P5.2-3 |

### 0.10 9차 개정 변경 요약

P6의 나머지를 구현하면서 정해지거나 바뀐 것이다. 8차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 8차 개정 | 9차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 선등록의 처리 결과 예고 | 네 가지 문장 | 저장할 때와 같은 판정을 쓰는 함수(`foresee_plan()`)를 두었다. 네 가지에 더해, 아직 가공하지 않은 다른 계획이 지워지는 것, 폴더에 있는 미등록 파일을 덮어쓰는 것, 프로그램 이름이 같은 다른 계획의 수도 알린다 | P6.2-2 |
| Job에 계획 놓기 | Job의 `XML/`에 놓는다 | 다른 파일보다 **먼저** 놓는다. 다른 계획의 파일이 있으면 보관소에 넣은 뒤 지운다(`put_plan_in_job()`). 두 파일이 있으면 먼저 연결된 계획이 남아 바뀌지 않는다 | P6.2-2 |
| 계획을 따르던 Job의 계획 바꾸기 | 언급 없음 | 확인란을 눌러야 바뀐다. 확인은 고른 그 계획에만 쓴다 | P6.2-2 |
| 계획과 실제의 비교 | 공구만 | TDMS에 기록된 프로그램 이름도 계획과 비교한다. NC를 함께 올리면 NC의 프로그램과 공구 번호도 비교한다. 다르면 알리기만 하고 막지 않는다 | P6.2-2 |
| 워킹스텝 하나 자세히 보기 | 익스팬더 | 선택 상자. Streamlit의 익스팬더는 접혀 있어도 안을 모두 그려서, 스텝마다 원문(최대 15MB)을 읽게 된다 | P6.2-3 |
| 툴패스 그림 | 2D/3D | 깎는 이동에만 색을 쓴다. 원호는 5도마다 나눈 직선으로 그리고, 점이 20,000개를 넘으면 앞에서부터 그릴 수 있는 만큼만 그린다. 소재 외곽을 함께 그린다 | P6.2-3 |
| 셋업 정보를 보이는 순서 | 언급 없음 | 화면에서 순서를 정한다(`SETUP_FIELDS`). MySQL의 `JSON`은 넣은 순서를 지키지 않는다 | P6.2-3 |
| ZIP에 넣을 것 | `STEPNC_Plans/`와 공구 마스터를 옵션으로 | 확인란 세 개. 올린 계획은 처음부터 켜져 있고, NC로 만든 XML과 공구 마스터는 꺼져 있다. Job이 없는 부품도 계획이 있으면 고를 수 있다 | P6.2-4 |
| Job 하나를 고른 다운로드 화면 | 언급 없음 | 계획 XML과 장비 XML을 다른 종류로 나눈다. 확장자가 같아 루트 태그로 가린다 | P6.2-4 |
| `DB 테이블`에서 뺄 칸 | XML 원문과 바이너리 | 비밀번호와 로그인 토큰의 해시도 뺀다. 지금까지는 로그인한 사람 누구에게나 보였다. 원문은 한 행씩 골라 내려받는다 | P6.2-5 |
| Job 화면의 `NC 데이터 원본 조회` | 언급 없음 | 그 Job 폴더의 NC를 먼저 보인다. 계획에 붙은 NC는 하나뿐이라 다른 Job의 것일 수 있다 | P6.2-6 |
| XML로 만들 수 없는 공구·Workplan의 API 응답 | 언급 없음 | `409`와 까닭. 빈 XML이나 틀린 XML을 주지 않는다 | P6.1 |

### 0.11 10차 개정 변경 요약

P7을 구현하면서 정해지거나 바뀐 것이다. 9차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 9차 개정 | 10차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| E2E를 운영 DB에서 돌리지 않게 하기 | 주의 문구 | 스크립트가 스스로 막는다. 시험용 설치본(`install_state.ini`의 `no_service=1`)이 아니거나, 응답하는 MySQL의 `@@datadir`이 그 설치본의 것이 아니거나, 그 설치본의 프로그램이 이미 돌고 있으면 시작하지 않는다 | P7.1 |
| E2E가 쓰는 파이썬 | 언급 없음 | 시험 파일은 개발 PC의 파이썬이 만들고, 검사는 **설치본의 동봉 파이썬**이 한다. 동봉 파이썬에는 `pytest`가 없다 | P7.1 |
| E2E가 켜는 것 | 언급 없음 | 수집기·TDMS 변환기·API 서버는 설치본의 실제 프로세스, 화면은 `AppTest` | P7.1 |
| E2E의 새 Job 폴더 번호 | `1`, `2`로 가정 | DB에서 읽는다. 이미 Job이 있는 DB에서는 번호가 이어진다 | P7.1 |
| 보관소로 되살린 뒤 같아야 하는 것 | 계획과 Job의 연결 | 워킹스텝의 값까지. 화면에서 고른 Job 공구 지정은 DB에만 있으므로, 되살린 NC Job은 지름을 공구 마스터에서 얻는다. 그 출처를 적은 문구(`feature_geometry.basis`)만 다를 수 있다 | P7.1 |
| 업그레이드 시험의 자료 | 언급 없음 | V3.3.4의 수집기로 실제 시료(NC·장비 XML·로그·조도·CAD)를 넣은 설치본을 올린다. 올리기 전후의 모든 행과 파일을 비교한다 | P7.4 |
| 동봉 파이썬 다시 만들기 | `--rebuild-runtime`을 꼭 준다 | `requirements-runtime.txt`가 바뀌면 저절로 다시 만든다. 옵션은 바뀌지 않았어도 다시 만들 때 쓴다 | P7.2 |
| 릴리즈의 판 번호 | 언급 없음 | `V3.3.6`. 앞 판 `V3.3.5`에 이어지는 번호를 쓴다. 동작 변경은 [7.3](#73-문서-동기화)대로 릴리즈 노트에 적는다 | P7.3 |

### 0.12 11차 개정 변경 요약

끝난 구현을 다시 점검하면서 바뀐 것이다. 10차 개정판을 읽은 사람은 이 표만 보면 된다.

| 영역 | 10차 개정 | 11차 개정 | 위치 |
| :--- | :--- | :--- | :--- |
| 원본 폴더에 NC가 없는 Job | 켤 때마다 장비 XML이 Workplan을 새로 만들고 워킹스텝을 공구당 한 행으로 줄임 | 보관소의 NC를 쓴다. 어디에도 없으면 지금 Workplan을 그대로 둔다. 백업 이름의 NC만 남은 폴더도 같다 | P4.2-5 |
| 감시 폴더에서 파일 이름을 바꿈 | 언급 없음(다시 켤 때까지 모름) | 바로 알아챈다. 임시 파일에 적고 이름을 바꿔 덮는 저장 방식도 이렇게 온다 | P5.2-3 |
| Job 폴더의 계획을 바꿔 넣는 순서 | 옛 파일을 먼저 지워야 옮겨짐 | 순서와 관계없다 | P4.5, P5.2-3 |
| 공구 마스터 글자 칸의 `None`·`[]` | 숫자 칸만 거부 | 글자 칸과 인서트·홀더 칸도 거부. 코팅이 없으면 `Uncoated`로 적는다 | P1.3-3 |
| 공구 번호 `T00` | 받음 | 거부. NC에서 "공구 없음"을 뜻한다 | P1.3-5 |
| 좌표 방식과 소재 원점이 없는 계획 | 말없이 기본값으로 읽음 | 기본값으로 읽고 알린다. 내보내는 XML에는 늘 적는다 | P1.3-5 |
| 네임스페이스가 붙은 태그 | 검사가 오류로 멈춤 | 줄 번호와 까닭으로 안내 | P4.3 |
| 공정계획과 사용 공구의 비교 | Workplan에 저장된 NC의 공구 번호 | 그 Job의 NC. 저장된 NC는 다른 Job의 것일 수 있다 | P6.2-2 |
| 올리면서 소재 정보를 함께 바꿈 | 결과를 알리지 않음 | `소재 정보만 저장`과 같은 문장으로 알린다 | P6.2-2 |
| 다운로드 화면에서 만들지 못한 계획 XML | 요약 한 줄 | 틀린 곳의 줄과 까닭까지 | P6.2-4 |
| `/tools/by-code/{tool_code}` | `T01`만 찾음 | `T1`·`t1`·`1`도 같은 공구 | P6.1 |

---

## 전체 구현 로드맵 (P0 ~ P7) 및 3단계(MVP) 분할

```mermaid
flowchart LR
    P0["P0. 사전 검증 (Spike)"] --> P1["P1. XML 규격 · XSD 통일"]
    P1 --> P2["P2. DB 스키마 · schema_patch"]
    P2 --> P3["P3. 공구(Tool) XML 엔진"]
    P2 --> P4["P4. Workplan/Workingstep XML 파서"]
    P3 --> P4
    P3 --> P5["P5. 파이프라인 · Vault · TDMS · 무결성"]
    P4 --> P5
    P5 --> P6["P6. REST API · Streamlit UI"]
    P6 --> P7["P7. 테스트 · E2E · 인스톨러 · 문서"]
```

| 단계 | 핵심 산출물 | 영향 범위 | 선행 조건 | 배포 웨이브 |
| :--- | :--- | :--- | :--- | :--- |
| **P0** ✅ 완료 | Python 3.14 `lxml` wheel 검증(6.2.1), 정규형 해시(`backend/xml_safe.py`), XML 크기/메모리 벤치마크 | `backend/`, 테스트 스크립트 | 없음 | **Wave 1 (MVP)** |
| **P1** ✅ 완료 | `docs/schemas/*.xsd` (`CuttingToolBaseType` 상속 + 클래스별 `xs:choice` 다형성), `docs/schemas/templates/` 빈 XML 템플릿, 밀링 샘플 및 매핑 명세 | `docs/` | P0 | **Wave 1 (MVP)** |
| **P2** ✅ 완료 | `tool`/`part`/`workplan`/`workingstep`/`workplan_file_archive`/`job_tool_assignment`에 컬럼 26개(`tool`은 `AFTER` 위치 지정, 대용량 컬럼 `deferred()`), 스키마 보정의 컬럼별 독립 실행, 기존 공구 `spec_xml` 채우기(`tool_xml.py`의 쓰는 쪽), `model_to_dict()` 원문 컬럼 이름 제외 | `backend/DB/`, `backend/`, `docs/` | P1 | **Wave 1 (MVP)** |
| **P3** ✅ 완료 | `backend/xml_safe.py`(`peek_root_tag()` 추가·기존 파서 교체), `backend/tool_xml.py`(읽기·검증·확장 노드), `tool_inserter.py` XML 양방향·정본·확장 노드 승계, `tool_assignment.py`, **수집기 공구 마스터 루트 위치 검사**(`data_insert_recognization.py`), 보관소 복원의 정본 규칙(`restore_from_vault.py`), 빈 템플릿 31종, **`lxml` 배포 파일**(P7.2) | `backend/`, `installer/`, `docs/` | P2 | **Wave 1 (MVP)** |
| **P4** ✅ 완료 | `backend/parsers/stepnc_xml_parser.py`, `xml_parser.py` 안전 분기, `job_manager.py`(`is_protected_plan`·`bind_job_to_stepnc_plan`)/`nc_parser.py`/`resync_workingsteps.py`/`tdms_visualizer.py` 보호 가드, **`STEPNC_Plans/` 수집**(`job_layout.py`, `data_insert_recognization.py`) | `backend/parsers/`, `backend/` | P2, P3 | **Wave 2 (핵심 파이프라인)** |
| **P5** ✅ 완료 | `job_layout.py`, `vault_layout.py`, `data_insert_recognization.py`, `tdms_visualizer.py`, `recovery_engine.py`, `integrity_monitor.py`, `stepnc_xml_parser.py`(보관소의 Job `XML/` 정리) | `backend/` | P3, P4 | **Wave 2 (핵심 파이프라인)** |
| **P6** ✅ 완료 | REST API (`tools.py`, `parts.py`, `export.py`, `serializers.py`) + 대시보드 (`tool_master`, `data_upload`, `master_tree`, `db_explorer`, `download_center`, `erd_component`, 새로 만든 `plan_upload`·`toolpath_view`) | `backend/api/`, `frontend/` | P5 | **Wave 1(`tool_master`) / Wave 2(`master_tree`·`data_upload`·`db_explorer`) / Wave 3(API·툴패스·다운로드)** |
| **P7** ✅ 완료 | 단위/통합/API/E2E 테스트, 업그레이드 시험, `README.md`/`docs/gemini.md` 갱신 | `backend/tests/`, `installer/`, `docs/` | P6 | **Wave 3 (마무리·배포)** |

> **단계 분할 운영 원칙 (범위 팽창 방지)**  
>
> - **Wave 1 (MVP)**: P0 → P1 → P2 → P3 + `tool_master.py` XML 입출력·뷰어. **모두 끝났다.** 이 상태로 릴리즈할 수 있다. P3의 코드가 `lxml`을 import하므로 동봉 파이썬도 새로 만들어야 한다(P7.2).  
> - **Wave 2 (핵심 파이프라인)**: P4, P5 + `master_tree.py`(`LEFT JOIN job`) + `data_upload.py`(선등록 및 `CORE_INPUTS` 완화) + `db_explorer.py`(원문 컬럼 제외). **모두 끝났다.**  
> - **Wave 3 (외부 연동 · 고도화 · 배포)**: REST API, 2D/3D 툴패스 그림, 다운로드 센터·ERD, P7(E2E · 인스톨러 · 문서). **모두 끝났다.**

---

## P0. 사전 기술 검증 (Spike)

본격 구현 전에 리스크가 큰 환경·용량 제약을 먼저 검증한다.

1. **Python 3.14 `win_amd64` `lxml` wheel 호환성 검증**
   - `installer/requirements-runtime.txt` L1 제약은 **`Python 3.14, win_amd64 wheels only`**이다.
   - 개발 PC 및 빌드 파이프라인의 Python 3.14 환경에서 아래가 **소스 컴파일 없이** wheel 설치 및 동작하는지 확인한다:
     - `pip install --only-binary=:all: lxml`
     - `etree.XMLSchema` (XSD 1.0 검증), `etree.tostring(..., method="c14n2", strip_text=True)`, `XMLParser(resolve_entities=False, no_network=True, dtd_validation=False, huge_tree=False)` 스모크 테스트
   - **검증 결과 (2026-12-24, 개발 PC Python 3.14.6)**: `lxml-6.2.1-cp314-cp314-win_amd64.whl`이 PyPI에 있고(`pip download --only-binary=:all:` 성공), wheel을 풀어 위 세 가지를 실행해 모두 통과했다(libxml2 2.11.9). XSD 1.0 검증에서 `xs:decimal` 요소는 `1.5` 통과 / 빈 태그 실패 / `None` 실패 / 태그 생략 통과로 동작한다. **따라서 `lxml`로 확정하고 대체안(`defusedxml` + `xmlschema`)은 쓰지 않는다.**
   - **빌드 런타임 확인 (2026-12-24, 완료)**: 스테이징된 런타임(Python 3.14.8)의 **사본**에 같은 wheel을 설치해 `pip check`, 현행 `RUNTIME_SMOKE`, `etree.XMLSchema`, `c14n2`+`strip_text=True`가 모두 통과했다. 배포 파일은 P3에서 고쳤고 P7에서 빌드했다(P7.2).
2. **XML 크기 및 MySQL 버퍼·메모리 영향 측정**
   - 실측 `O0911` 및 대용량 툴패스(수천~수만 `<moves>`) 샘플을 기준으로 `stepnc_xml_content`(`LONGBLOB`), `workingstep.toolpaths`(`JSON`), `workingstep.spec_xml`(경량 조각 vs 전체 원문) 크기를 비교한다.
   - 배포 MySQL 기본 `innodb_buffer_pool_size=256M`(`installer/setup_target.py`) 환경에서 100개 Workplan 규모를 가정해 `integrity_monitor.py` 조회 메모리와 `/export/all` 응답 크기를 점검한다.
   - `deferred()` 적용 전후로 `master_tree` 첫 화면과 `GET /api/v1/tools` 응답 시간을 비교해, 원문 컬럼이 목록 조회에 끌려 나오지 않는지 확인한다.
   - **측정 결과 ① 파일 크기 (2026-12-24)**: 20스텝 × 10패스 계획에서 `<moves>` 수만 바꿔 쟀다.

     | 이동 수 | 파일 크기 (들여쓰기 / 한 줄) | 파싱 | XSD 검증 | 정규형 해시 | 트리 메모리 |
     | ---: | ---: | ---: | ---: | ---: | ---: |
     | 1,000 | 0.47 / 0.25 MB | 0.01초 | 0.01초 | 0.06초 | 4 MB |
     | 10,000 | 3.9 / 1.9 MB | 0.05초 | 0.09초 | 0.6초 | 32 MB |
     | 20,000 | 7.7 / 3.8 MB | 0.10초 | 0.22초 | 0.9초 | 64 MB |
     | 50,000 | 19.0 / 9.4 MB | 0.28초 | 0.49초 | 3.0초 | 159 MB |

     - 이동 하나가 들여쓴 파일에서 약 378바이트, 한 줄 파일에서 약 188바이트다. 15MB 상한은 이동 약 4만 개(한 줄이면 약 8만 개)에 해당한다. 더 큰 계획은 셋업을 나눠 파일을 여러 개로 만든다.
     - `toolpaths` JSON은 스텝당 약 2KB, `<moves>`를 뺀 `spec_xml`은 약 4KB로 이동 수와 관계없이 일정하다. 좌표 목록을 원문 한 곳에만 두는 규칙(원칙 1)이 맞게 동작한다.
     - 실측 `O0911`(이동 10개) 예제는 12KB다.
   - **측정 결과 ② DB (2026-12-24)**: 임시 MySQL 8.0.46(`innodb_buffer_pool_size=256M`)에 Workplan 100개 × 10스텝, NC 100KB와 계획 XML 2MB씩, 공구 50개를 넣고 쟀다.

     | 조회 | 지금 | XML 컬럼을 그냥 추가 | `deferred()`만 | `deferred()` + 이름 제외 |
     | :--- | :--- | :--- | :--- | :--- |
     | `GET /tools` (시간 / 크기 / `SELECT` 수) | 5ms / 35KB / 1 | 5ms / 104KB / 1 | **34ms / 104KB / 51** | 4ms / 42KB / 1 |
     | `/export/all` | 0.31초 / 3.0MB / 16 | 1.43초 / 8.5MB / 16 | **2.45초 / 8.5MB / 2,166** | 0.29초 / 3.3MB / 16 |
     | `query(Workingstep).all()` 1,000행 | 103ms | 136ms | 110ms | — |
     | `master_tree` 첫 화면 SQL | 143ms | 143ms | — | — |

     - **`deferred()` 단독 적용은 API를 느리게 만든다.** 이름 제외를 함께 넣어야 지금 수준으로 돌아온다 → P2에서 한 커밋으로(원칙 1).
     - `integrity_monitor.py`의 `.all()`은 계획 XML이 더해지면 메모리를 **217MB** 더 쓴다. 한 행씩 읽으면 같은 200건 검증에 6.5MB다 → P5.2-7의 방식으로 확정한다.
     - `master_tree`는 컬럼을 지정해 읽으므로 영향이 없다.
3. **정규형 해시 규칙 확정 (원칙 6의 근거 실험)**
   - 같은 공구·같은 계획을 ① 들여쓰기 2칸, ② 한 줄, ③ 속성 순서 변경, ④ CRLF 줄바꿈으로 만든 네 파일이 `xml_safe.canonical_sha256()`에서 **같은 값**을 내는지 테스트로 고정한다(`test_xml_safe.py`).
   - 실측으로 이미 확인한 사실: `c14n`·`c14n2` 기본 옵션은 ①과 ②의 해시가 다르다 / `c14n2` + `strip_text=True`는 같다 / `<d>12.000</d>`과 `<d>12</d>`은 항상 다르다.
   - **결과 (2026-12-24)**: `backend/xml_safe.py`에 `safe_xml_parser()`와 `canonical_sha256()`을 만들고 `test_xml_safe.py`로 고정했다(그때 32건). 네 가지 배치의 해시가 공구 하나·카탈로그 예제·계획 예제 모두에서 같다. 구현하면서 정한 것은 두 가지다.
     - 주석과 처리 명령도 내용이다. 주석만 고친 계획 파일도 다른 계획(수정본)이 된다.
     - `DOCTYPE`이 있으면 `ValueError`로 거부한다. 풀지 않은 엔티티 참조가 남은 트리는 `c14n2`가 처리하지 못하고, 이 시스템의 XML에는 `DOCTYPE`이 필요 없다.
   - `strip_text=True`는 텍스트 앞뒤 공백을 지운다. `<memo>`·`<note>`의 앞뒤 공백이 의미를 갖지 않는다는 전제를 P1.3 규약에 적는다(가운데 공백과 줄바꿈은 유지된다).

---

## P1. ISO 14649 밀링 XML 표준 규격 및 XSD 확정

### 1.1 목표 및 완료 기준 (DoD)

- 밀링 공구 카탈로그 XML과 밀링 STEP-NC 공정계획 XML의 **공식 스키마(XSD 1.0)**와 **예제 XML 파일**을 확정한다.
- 기존 `docs/tool_iso14649.csv`(21개 열)와 `workingstep`(현행 23개 컬럼)이 단 하나의 정보 손실도 없이 XML과 왕복(Round-trip) 변환됨을 문서로 검증한다.
- `tool_inserter.ALLOWED_CLASSES` **29개 전부**(ISO 밀링 24 + 선반 4 + `REFERENCE_TOOL`)에 대응하는 태그가 XSD에 있다. 없는 클래스가 있으면 그 클래스의 공구는 CSV로는 들어가는데 XML로는 내보낼 수 없게 된다. 테스트로 고정한다(`set(TOOL_CLASS_TO_TAG.values())` ⊆ XSD 정의 요소).
- 이 문서에서 `docs/tool_iso14649.csv`의 "N행"은 **파일 줄 번호**(헤더가 1행)다. 예: 5행 = `T04`, 6행 = `T05`(프로브), 17·18행 = `T22`·`T23`, 20행 = 정체 불명 Ø9.7, 21행 = 직경 미상 볼엔드밀, 24행 = `GROOVING_TOOL`, 35행 = Sandvik 인서트.

### 1.2 신규 생성 파일

- `docs/schemas/iso14649_tool_v1.xsd` — 공구 카탈로그(`tool_catalog`), 공통 추상 베이스 `CuttingToolBaseType`, **클래스별 상속 타입(`endmill`, `ballnose_endmill`, `facemill`, `shouldermill`, `twist_drill`, `touch_probe` 등)** 및 `MillingToolChoiceGroup` (`<xs:include>`/`<xs:import>`로 공정계획 XSD에서 재사용)
- `docs/schemas/iso14649_milling_plan_v1.xsd` — 밀링 STEP-NC 공정계획(`workpiece` + `features` + `operations` + `work_plans`) XSD (`iso14649_tool_v1.xsd`의 `MillingToolChoiceGroup` 참조)
- `docs/schemas/templates/*.xml` — **공구 클래스별 빈 XML 템플릿** 31종. 이름은 태그와 같다(`endmill.xml`, `twist_drill.xml`, `touch_probe.xml`, `cutting_component.xml`, `unknown_tool.xml` …). P1에서 12종, P3에서 나머지 19종을 만들었다
- `docs/schemas/examples/tool_catalog_milling_sample.xml` — 엔드밀·페이스밀/숄더밀(인서트 포함)·드릴·터치프로브·인서트 단품·미확인 재고 예시
- `docs/schemas/examples/milling_plan_O0911_sample.xml` — 실측 `O0911` 가공(슬롯 2개)을 표현한 표준 밀링 STEP-NC XML 예시. NC 파서 결과와 대조해 값을 맞췄다
- `docs/schemas/.gitattributes` — `*.xsd`·`*.xml`을 LF로 고정. Windows의 `core.autocrlf=true`가 체크아웃 때 CRLF로 바꾸는 것을 막는다(P1.3-1)
- `backend/tests/test_iso14649_tool_schema.py`, `backend/tests/test_iso14649_plan_schema.py` — 이 규격을 고정하는 시험(1.6)
- `backend/tests/fixtures/milling_plan_every_field.xml` — 공정계획 XSD의 태그와 속성을 모두 한 번 이상 쓴 시험용 계획. XSD에 태그를 더하면 여기에도 더한다

파일 이름과 배포에 관한 주의 두 가지:

- **파일 이름**: 예제·템플릿 파일 이름에 수집기의 공구 마스터 이름 힌트(`tool_inserter._TOOL_MASTER_NAME_HINTS` = `"공구 마스터"`, `"tool_iso14649"`, `"실험실 공구 정리"`)가 들어가지 않게 한다. 위 이름들은 해당 없음(`iso14649_tool_v1`은 `tool_iso14649`를 포함하지 않는다). 예제를 감시 폴더에 복사해 시험할 때 의도치 않게 공구 마스터가 교체되는 일을 막기 위해서다.
- **XSD는 런타임 의존 파일이다**: 검증기가 실행 중에 `docs/schemas/*.xsd`를 읽는다. 인스톨러 스테이징은 `git ls-files` 기준이므로 커밋되면 함께 배포되지만, `docs/`를 문서 폴더로 보고 배포에서 빼는 변경이 생기면 검증이 통째로 멈춘다. `setup_target.py verify`에 XSD 존재·로드 검사를 넣는다(P7.2).

> **방식 A — 공구 클래스별 XSD 1.0 다형성 및 단일화 원칙**  
> `lxml`(`libxml2`)은 **XSD 1.0만 지원**(조건부 `<xs:assert>`는 XSD 1.1)하므로, `iso14649_class`를 단순 속성으로 두면 *"드릴에는 `point_angle`만 허용하고 `corner_radius`·`approach_angle`은 금지"* 같은 규칙을 XSD에서 강제할 수 없다.  
> 따라서 실제 **ISO 14649-111 EXPRESS 상속 구조**에 맞춰:
> 1. **공구별 전용 태그 + 상속 타입**(`CuttingToolBaseType` → `<endmill>`, `<twist_drill>`, `<touch_probe>` 등)으로 정의해 **해당 공구에 필요한 속성만 스키마에 존재**하게 한다. 허용 태그가 같은 클래스는 타입 하나를 함께 쓴다(31개 태그, 타입 10개).
> 2. `<tool_catalog>`는 `<xs:choice>`로 모든 클래스 태그(`MillingToolChoiceGroup` + `<cutting_component>` + `<unknown_tool>` + 1차 CSV 호환용 **선반 4종 스텁** `<general_turning_tool>`·`<grooving_tool>`·`<knurling_tool>`·`<turning_threading_tool>`)를 담고, `<step_nc_plan>` 공정의 `<tool_reference>`는 **동일한 `MillingToolChoiceGroup`**을 그대로 참조한다. 선반 스텁은 현재 CSV에 `GROOVING_TOOL` 1건뿐이지만, `ALLOWED_CLASSES`가 네 클래스를 모두 받으므로 넷 다 정의한다.
> 3. `<shopfloor>` 요소는 공정계획 내부에서 선택(`minOccurs="0"`)으로 두며, 매거진 슬롯/오프셋 정보(`tool_num`, `offset_num`, `its_id`)는 `<tool_reference>` 컨테이너에 분리한다.
> 4. **XSD 1.0과 Python 비즈니스 검증의 역할 분담**: `docs/tool_iso14649.csv`의 미장착·부분 기재 행(예: 21행 직경 미상 볼엔드밀, 5행 날장·전장 미상 `T04`)을 허용해야 하고 XSD 1.0은 형제 태그(`tool_code`) 유무에 따른 조건부 필수를 표현할 수 없으므로, **XSD 1.0은 클래스별 허용/금지 태그와 데이터 타입을 강제**하고 **`tool_xml.py` 비즈니스 검증(및 DB `CHECK`)이 장착 공구(`tool_code` 있음)의 필수값(`cutter_diameter`, `number_of_teeth`)을 강제**한다.
> 5. **루트 태그는 파이썬이 확인한다**: `tool.spec_xml`이 공구 하나짜리 XML이라 클래스별 태그를 단독 루트로도 유효하게 두었다. 공정계획 XSD도 공구 XSD를 `include`하므로 마찬가지다. 따라서 XSD만으로는 `<endmill>` 하나뿐인 파일이 공구 마스터나 공정계획으로 통과한다. 루트가 `tool_catalog` / `step_nc_plan`인지는 부르는 쪽이 먼저 본다(P3.3, P4.3).

### 1.3 공통 XML 직렬화 규약 (반드시 준수)

1. **인코딩**: `<?xml version="1.0" encoding="UTF-8"?>`, 줄바꿈 LF(`\n`), 들여쓰기 2스페이스.
2. **고정 루트 태그 + 버전 속성**:
   - 공구 카탈로그: `<tool_catalog schema_version="1.0" standard="ISO-14649-111">`
   - 단일 공구 스펙(`tool.spec_xml` 저장 단위): **클래스별 태그** (예: `<endmill schema_version="1.0" domain="MILLING">`, `<twist_drill schema_version="1.0" domain="MILLING">`, `<touch_probe schema_version="1.0" domain="MILLING">`) — 태그명 소문자 snake_case = DB `iso14649_class` 대문자 (`TAG_TO_TOOL_CLASS` 단일 매핑표)
   - 공정계획: `<step_nc_plan schema_version="1.0" standard="ISO-14649-11" process_type="milling" side="TOP">`
     - *(주의)* `<TOOLPATH_RIGHT>`처럼 방향/셋업을 루트 태그명에 넣지 않는다. 셋업/방향은 속성 또는 `<setup>` 요소로 표현한다.
   - XML 편집기가 루트에 붙이는 `xsi:noNamespaceSchemaLocation`은 있어도 된다. 검증은 늘 시스템이 가진 XSD로 하고, 거기 적힌 주소는 읽지 않는다(실측). 다만 이것도 내용이라 정규형 해시는 달라진다.
3. **결측값(NULL) 및 빈 리스트 표현**:
   - **절대 금지**: `<feed_rate>None</feed_rate>`, `<corner_transitions>"[]"</corner_transitions>`
   - **표준 규칙**: 값이 없으면 **해당 태그를 생략**한다. 빈 태그는 자유 문구 칸에서만 받고 `NULL`로 읽는다 — 공구의 `manufacturer`·`model_code`·`tool_material`·`coating_type`·`memo`·`insert_code`·`holder_type`, 계획의 `note`·`clamp_note`·`basis`. 숫자·불리언·T번호·정해진 값 목록·이름·id 태그는 빈 태그도 XSD 오류다.
   - **빈 리스트**: 자식 없는 컨테이너(`<cutting_components/>`)도 받지만, 시스템이 만드는 `spec_xml`에서는 태그를 뺀다. 둘을 섞어 쓰면 같은 공구의 해시가 둘이 된다.
   - **`"None"`/`"[]"` 처리는 XML 종류별로 다르게 한다** (1차 개정판은 "방어적으로 정규화"와 "XSD에서 오류로 잡음"을 함께 적어 서로 모순이었다):
     - **공구 마스터 XML**: 어댑터 없음. **거부**하고 줄 번호와 함께 알린다. 숫자 칸은 XSD가, 무엇이든 적을 수 있는 글자 칸과 인서트·홀더 칸은 파이썬(`tool_inserter.is_python_literal()`)이 본다. CSV·XLSX도 같다. 코팅이 없는 공구는 `Uncoated`로 적는다(사람이 직접 쓰는 파일이고, 조용히 `NULL`로 바꾸면 오타가 제원 누락으로 둔갑한다).
     - **외부 CAPP가 만든 공정계획 XML**: XSD 검증 **앞**에 `normalize_capp_literals()` 어댑터를 두어 `"None"`·`"[]"`만 담긴 요소를 제거한 뒤 검증한다. 원문 바이트는 그대로 아카이브하고, 어댑터가 고친 요소 수를 경고로 남긴다.
   - **텍스트 앞뒤 공백은 의미가 없다**: 정규형 해시가 앞뒤 공백을 지우고 계산한다(원칙 6). 가운데 공백과 줄바꿈은 그대로 유지된다.
4. **물리 단위 고정**: 길이 `mm`, 각도 `deg`, 회전수 `rpm`, 직선 이송 `mm/min`, 회전당 이송 `mm/rev`, 절삭속도 `m/min`, 체적 `mm3`, 밀도 `kg/m3`, 표면조도 `um`. 단위 속성은 공구 `<geometry>`의 `unit="mm"`·`angle_unit="deg"`만 정의했다(생략 가능, 다른 값은 오류).
5. **좌표계 명시**: `<workpiece>` 또는 `<setup>`에 `<coordinate_mode>cartesian</coordinate_mode>` (추후 선반은 `radius` / `diameter`) 및 `<stock_origin>corner</stock_origin>` (`corner` | `center`) 명시. XSD에서는 둘 다 선택 태그다. 어디에도 없으면 직교좌표와 `corner`로 읽고, 그렇게 봤다고 화면과 로그에 알린다. NC에서 만들어 내보내는 XML에는 늘 적는다.
   - **T번호**: `T01`~`T99`만 쓴다. `T00`은 NC에서 "공구 없음"을 뜻하므로 공구 마스터에서 받지 않는다.
6. **태그 순서**: 묶음 안의 순서는 자유다(`xs:all`). 순서가 정해진 곳은 `<tool_reference>`(`its_id` → `tool_num` → `offset_num` → 공구 요소)와 `<circular_move>`(`end_point` → `its_type` → `feed_rate` → `center` 또는 `radius` → `rotation`) 둘뿐이다. XSD 1.0의 `xs:all`에는 "이 중 하나"를 넣을 수 없기 때문이다.
   - 시스템은 늘 같은 순서로 내보낸다. 공구는 예제 카탈로그와 순서가 같고, 공정계획의 형상 태그는 예제와 순서가 다를 수 있다. 정규형 해시는 순서가 다르면 달라진다.
   - 두 곳이 아닌 자리에서 나온 XSD 오류 `This element is not expected`는 순서 문제가 아니라 **그 자리에 없는 태그이거나 두 번 적었다**는 뜻이다. 사용자에게 보여 줄 때 이렇게 풀어 쓴다.
7. **값 표기**:
   - 공구 제원은 `xs:decimal`이다(DB 열이 `DECIMAL`이고 자릿수까지 CSV 검사와 같다). 공정계획의 숫자는 `xs:double`이다 — 외부 CAPP가 `10.000000000000002`·`1e-16`처럼 적기 때문이다. `NaN`·`INF`는 둘 다 오류다.
   - 불리언은 `true`·`false`·`1`·`0`만 받는다. 파이썬 `str(True)`의 `True`는 오류이므로 직렬화 코드에서 소문자로 쓴다.
   - XML은 CSV보다 표기에 엄격하다. `t6`, `6`(T번호), `right`, `3.0`(날 수), `1e2`, `Y`는 엑셀이 바꿔 놓은 표기를 봐주는 CSV에서만 받는다.

### 1.4 밀링 공구 XML 표준 구조 (ISO 14649-111 상속 · 클래스별 전용 태그)

```xml
<?xml version="1.0" encoding="UTF-8"?>
<tool_catalog schema_version="1.0" standard="ISO-14649-111">
  <!-- 예시 1: 솔리드 초경 엔드밀 (point_angle · approach_angle 태그 자체가 스키마에 없음) -->
  <endmill schema_version="1.0" domain="MILLING">
    <identification>
      <tool_code>T06</tool_code>
      <manufacturer>WIDIN</manufacturer>
      <model_code>WAR503120</model_code>
      <hand_of_cut>RIGHT</hand_of_cut>
    </identification>
    <geometry unit="mm" angle_unit="deg">
      <cutter_diameter>12.000</cutter_diameter>
      <shank_diameter>12.000</shank_diameter>
      <cutting_edge_length>32.00</cutting_edge_length>
      <overall_length>80.00</overall_length>
      <usable_length>32.00</usable_length>
      <corner_radius>0.000</corner_radius>
      <helix_angle>45.00</helix_angle>
      <number_of_teeth>3</number_of_teeth>
    </geometry>
    <technology>
      <tool_material>CARBIDE</tool_material>
      <coating_type>DLC</coating_type>
      <coolant_through>false</coolant_through>
    </technology>
    <shopfloor>
      <stock_count>5</stock_count>
      <gauge_length>112.500</gauge_length>
      <memo>플랫 엔드밀, 실측 확정</memo>
    </shopfloor>
    <!-- XML 전용 확장 영역: CSV 평면 컬럼에 없는 ISO 14649-111 계층 제원 -->
    <assembly>
      <holder_type>BT40-ER32-70</holder_type>
      <projection_length>42.50</projection_length>
    </assembly>
    <recommended_cutting_data>
      <material_group code="AL6061" vc_min="200" vc_max="450" fz_min="0.04" fz_max="0.10" ap_max="12.0"/>
    </recommended_cutting_data>
  </endmill>

  <!-- 예시 2: 인서트형 숄더밀 (point_angle · helix_angle 없음, cutting_components 허용) -->
  <shouldermill schema_version="1.0" domain="MILLING">
    <identification>
      <tool_code>T07</tool_code>
      <manufacturer>Sandvik Coromant</manufacturer>
      <model_code>R390-016A16-11L</model_code>
      <hand_of_cut>RIGHT</hand_of_cut>
    </identification>
    <geometry unit="mm" angle_unit="deg">
      <cutter_diameter>16.000</cutter_diameter>
      <shank_diameter>16.000</shank_diameter>
      <cutting_edge_length>10.00</cutting_edge_length>
      <overall_length>100.00</overall_length>
      <usable_length>25.00</usable_length>
      <corner_radius>0.800</corner_radius>
      <approach_angle>90.00</approach_angle>
      <number_of_teeth>2</number_of_teeth>
    </geometry>
    <technology>
      <coolant_through>true</coolant_through>
    </technology>
    <cutting_components>
      <cutting_component id="INS1">
        <insert_code>R390-11T308M-PM</insert_code>
        <corner_radius>0.800</corner_radius>
        <cutting_edge_length>10.00</cutting_edge_length>
        <thickness>3.59</thickness>
        <edges_per_insert>2</edges_per_insert>
      </cutting_component>
    </cutting_components>
    <shopfloor>
      <stock_count>1</stock_count>
      <memo>CoroMill 390 인서트형</memo>
    </shopfloor>
  </shouldermill>

  <!-- 예시 3: 트위스트 드릴 (corner_radius · approach_angle 태그 자체가 없음) -->
  <twist_drill schema_version="1.0" domain="MILLING">
    <identification>
      <tool_code>T16</tool_code>
      <manufacturer>OSG</manufacturer>
      <model_code>GP3D1068K</model_code>
      <hand_of_cut>RIGHT</hand_of_cut>
    </identification>
    <geometry unit="mm" angle_unit="deg">
      <cutter_diameter>6.800</cutter_diameter>
      <shank_diameter>7.000</shank_diameter>
      <cutting_edge_length>34.00</cutting_edge_length>
      <overall_length>74.00</overall_length>
      <usable_length>22.00</usable_length>
      <point_angle>140.00</point_angle>
      <helix_angle>30.00</helix_angle>
      <number_of_teeth>2</number_of_teeth>
    </geometry>
    <technology>
      <tool_material>CARBIDE</tool_material>
      <coating_type>WDI</coating_type>
    </technology>
    <shopfloor>
      <stock_count>2</stock_count>
    </shopfloor>
  </twist_drill>

  <!-- 예시 4: 터치 프로브 (재질 · 코팅 · 추천 절삭조건 태그 자체가 없음.
       number_of_teeth · hand_of_cut 은 선택 태그이며, 장착 공구(tool_code 있음)에서 생략하면 0 · 'NEUTRAL' 로 적재) -->
  <touch_probe schema_version="1.0" domain="MILLING">
    <identification>
      <tool_code>T05</tool_code>
      <manufacturer>Renishaw</manufacturer>
    </identification>
    <geometry unit="mm">
      <cutter_diameter>6.000</cutter_diameter>
    </geometry>
    <shopfloor>
      <stock_count>1</stock_count>
      <memo>스핀들 터치 프로브, 스타일러스 볼 직경 Ø6</memo>
    </shopfloor>
  </touch_probe>

  <!-- 예시 5: 특수 재고(CSV 35행 독립 인서트 · 20행 정체 불명 재고) -->
  <cutting_component schema_version="1.0" domain="UNKNOWN">
    <identification>
      <manufacturer>Sandvik Coromant</manufacturer>
      <model_code>R390-11T308M-PM</model_code>
      <hand_of_cut>RIGHT</hand_of_cut>
    </identification>
    <geometry unit="mm" angle_unit="deg">
      <cutting_edge_length>10.00</cutting_edge_length>
      <corner_radius>0.800</corner_radius>
      <approach_angle>90.00</approach_angle>
    </geometry>
    <shopfloor>
      <stock_count>88</stock_count>
    </shopfloor>
  </cutting_component>
</tool_catalog>
```

#### 공구 클래스별 허용 / 금지 / 장착 필수 속성 매트릭스 (XSD 1.0 정의 기준)

`●` = XSD 허용 + **장착 시 필수**(비즈니스 검증) · `○` = XSD 허용(선택) · `—` = **XSD 스키마에서 제외(입력 시 검증 오류)** · `○†` = XSD 허용(선택), **장착 공구에서 생략하면 기본값으로 적재**(미장착이면 `NULL` 유지)

현재 CSV 50행을 이 표에 하나씩 대조한 결과 금지 칸(`—`)에 값이 있는 행은 없다. 이 대조와 표의 칸 하나하나는 `test_iso14649_tool_schema.py`가 계속 확인한다.

표에 없는 칸은 이렇다. `manufacturer`·`model_code`와 `<shopfloor>`(재고·게이지 길이·메모)는 모든 태그에서 허용한다. `<tool_code>`와 `<assembly>`는 `<cutting_component>`·`<unknown_tool>`에서만 금지다(분류가 `NULL`인 행은 DB CHECK 때문에 T번호를 가질 수 없고, 홀더에 조립되지도 않는다).

| XML 태그 (`iso14649_class`) | `hand_of_cut` | `cutter_diameter` | `shank_diameter` | `cutting_edge_length` | `overall_length` / `usable_length` | `corner_radius` | `point_angle` | `approach_angle` | `helix_angle` | `number_of_teeth` | `technology`* | `cutting_components` | `recommended_cutting_data` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `<endmill>` (`ENDMILL`) | ○ | ● | ○ | ○ | ○ | ○ | — | — | ○ | ● | ○ | — | ○ |
| `<ballnose_endmill>` (`BALLNOSE_ENDMILL`) | ○ | ● | ○ | ○ | ○ | ○** | — | — | ○ | ● | ○ | — | ○ |
| `<bullnose_endmill>` (`BULLNOSE_ENDMILL`) | ○ | ● | ○ | ○ | ○ | ○ | — | — | ○ | ● | ○ | — | ○ |
| `<facemill>` (`FACEMILL`) | ○ | ● | ○ | ○ | ○ | ○ | — | ○ | — | ● | ○ | ○ | ○ |
| `<shouldermill>` (`SHOULDERMILL`) | ○ | ● | ○ | ○ | ○ | ○ | — | ○ | — | ● | ○ | ○ | ○ |
| `<side_mill>` / `<t_slot_mill>` / `<dovetail_mill>` / `<thread_mill>` / `<profiled_end_mill>` | ○ | ● | ○ | ○ | ○ | ○ | — | ○ | ○ | ● | ○ | ○ | ○ |
| `<twist_drill>` / `<tapered_drill>` / `<step_drill>` | ○ | ● | ○ | ○ | ○ | — | ○ | — | ○ | ● | ○ | — | ○ |
| `<spade_drill>` (`SPADE_DRILL`) | ○ | ● | ○ | ○ | ○ | — | ○ | — | — | ● | ○ | ○ | ○ |
| `<spotdrill>` / `<counterbore>` / `<countersink>` | ○ | ● | ○ | ○ | ○ | — | ○ | — | ○ | ● | ○ | — | ○ |
| `<reaming_cutting_tool>` / `<tapered_reamer>` / `<combined_drill_and_reamer>` / `<tapping_cutting_tool>` / `<combined_drill_and_tap>` | ○ | ● | ○ | ○ | ○ | — | ○ | ○ | ○ | ● | ○ | — | ○ |
| `<rotating_boring_cutting_tool>` (`ROTATING_BORING_CUTTING_TOOL`) | ○ | ● | ○ | ○ | ○ | ○ | — | ○ | — | ● | ○ | ○ | ○ |
| `<touch_probe>` (`TOUCH_PROBE`, ISO 14649-10) | ○† (`NEUTRAL`) | ●(볼 직경) | ○ | — | ○ | — | — | — | — | ○† (`0`) | `coolant_through`만 ○ (생략 = `NULL`) | — | — |
| `<reference_tool>` (`REFERENCE_TOOL`, 자체 분류) | ○† (`NEUTRAL`) | ● | ○ | — | ○ | — | — | — | — | ○† (`0`) | `coolant_through`만 ○ (생략 = `NULL`) | — | — |
| `<cutting_component>` (DB `NULL`, 독립 인서트) | ○ | — | — | ○ | — | ○ | — | ○ | — | — | ○ | — | — |
| `<unknown_tool>` (DB `NULL`, 정체 불명 재고) | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | — | — |
| `<general_turning_tool>` / `<grooving_tool>` / `<knurling_tool>` / `<turning_threading_tool>` (선반 P8 스텁, CSV 24행 호환) | ○ | ● | ○ | ○ | ○ | ○ | — | ○ | — | ● | ○ | ○ | ○ |

*\* `technology` = `<tool_material>`, `<coating_type>`, `<coolant_through>`.  \*\* `ballnose_endmill`은 값이 있을 경우 비즈니스 검증에서 `corner_radius ≈ cutter_diameter / 2` 경고 점검.*

> **프로브 행을 `자동`에서 `○†`로 바꾼 이유 (2차 개정)**  
> 1차 개정판은 프로브·기준 공구의 `number_of_teeth`·`hand_of_cut` 태그를 XSD에서 빼고 적재 때 항상 `0`·`NEUTRAL`을 넣게 했다. 이 방식은 지금 CSV의 프로브 두 행(6·17행)과 기준 공구 한 행(18행)이 **우연히** `NEUTRAL`/`0`/`0`이라 통과할 뿐이다. 누군가 CSV에 프로브를 `hand_of_cut` 빈칸으로 적으면 `CSV → XML → CSV` 왕복에서 빈칸이 `NEUTRAL`로 바뀌어 바이트 동일성이 깨지고, 미장착 프로브는 없던 값이 생긴다.  
> 그래서 ① 두 태그를 선택 태그로 스키마에 **두고**(DB 값이 있으면 그대로 내보내고 그대로 읽는다), ② 태그가 없고 **장착 공구일 때만** 기본값을 넣는다(DB `chk_tool_mounted_complete`가 장착 공구의 `number_of_teeth IS NOT NULL`을 요구하기 때문). `coolant_through`는 기본값을 넣지 않는다.
>
> **`<cutting_component>` / `<unknown_tool>` 선택 규칙**: DB `iso14649_class`가 `NULL`인 행을 어느 태그로 내보낼지는 `memo`·`model_code` 문구로 추측하지 않는다. ① 그 행의 저장된 `spec_xml` 루트 태그가 있으면 그것을 따르고(XML로 들어온 행은 태그가 보존된다), ② 없으면(CSV로 들어온 행) **`<cutting_component>`가 금지하는 칸(`cutter_diameter`, `shank_diameter`, `overall_length`, `usable_length`, `point_angle`, `helix_angle`, `number_of_teeth`)이 모두 비어 있고 `cutting_edge_length`가 있으면 `<cutting_component>`, 그 외는 `<unknown_tool>`**로 한다. 금지 칸에 값이 있는 행은 항상 모든 치수 태그를 허용하는 `<unknown_tool>`로 가므로, 어느 쪽이 선택돼도 값은 잃지 않는다. 현재 CSV에서는 35행이 `<cutting_component>`, 20행이 `<unknown_tool>`이 된다.

#### 공구 XML ↔ `tool` 테이블 1:1 매핑 규칙

| XML 경로 (클래스별 단일 공구 태그 기준) | DB 컬럼 (`tool`) | 타입/제약 |
| :--- | :--- | :--- |
| `@domain` | `tool_domain` | `MILLING` / `TURNING` / `COMMON` / `UNKNOWN` (기본: 미분류·인서트) |
| **요소 태그명** (`TAG_TO_TOOL_CLASS`) | `iso14649_class` | `endmill` → `'ENDMILL'`, `twist_drill` → `'TWIST_DRILL'`, `cutting_component`/`unknown_tool` → `NULL` (반대 방향 `NULL` → 태그 선택은 위 선택 규칙) |
| `identification/tool_code` | `tool_code` | `canonical_tool_code()` (`T01`~`T99`, 미장착 시 생략→`NULL`) |
| `identification/manufacturer` | `manufacturer` | `VARCHAR(50)` |
| `identification/model_code` | `model_code` | `VARCHAR(100)` |
| `identification/hand_of_cut` | `hand_of_cut` | `RIGHT` / `LEFT` / `NEUTRAL` (`touch_probe`/`reference_tool`은 **장착 공구에서 생략했을 때만** `'NEUTRAL'`, 미장착이면 `NULL`) |
| `geometry/cutter_diameter` | `cutter_diameter` | `DECIMAL(6,3)` (장착 공구 시 필수) |
| `geometry/shank_diameter` | `shank_diameter` | `DECIMAL(6,3)` |
| `geometry/cutting_edge_length` | `cutting_edge_length` | `DECIMAL(6,2)` |
| `geometry/overall_length` | `overall_length` | `DECIMAL(6,2)` |
| `geometry/usable_length` | `usable_length` | `DECIMAL(6,2)` |
| `geometry/corner_radius` | `corner_radius` | `DECIMAL(5,3)` (생략 시 `NULL`, 0 강제 금지) |
| `geometry/point_angle` | `point_angle` | `DECIMAL(5,2)` |
| `geometry/approach_angle` | `approach_angle` | `DECIMAL(5,2)` |
| `geometry/helix_angle` | `helix_angle` | `DECIMAL(4,2)` |
| `geometry/number_of_teeth` | `number_of_teeth` | `INT` (장착 절삭공구 필수; `touch_probe`/`reference_tool`은 **장착 공구에서 생략했을 때만** `0`, 미장착이면 `NULL`) |
| `technology/tool_material` | `tool_material` | `VARCHAR(30)` |
| `technology/coating_type` | `coating_type` | `VARCHAR(50)` |
| `technology/coolant_through` | `coolant_through` | `BOOLEAN` (`true`/`false`). **생략 = `NULL`, 기본값을 넣지 않는다** — CSV의 `0`과 빈칸은 다른 값이며 왕복에서 구분돼야 한다. CSV 6·17·18행(프로브)은 `0`이므로 XML에 `<coolant_through>false</coolant_through>`로 명시된다 |
| `shopfloor/stock_count` | `stock_count` | `INT` |
| `shopfloor/gauge_length` | `gauge_length` | `DECIMAL(6,3)` |
| `shopfloor/memo` | `memo` | `TEXT` |
| 클래스별 단일 요소 (`<endmill>...</endmill>` 등) | `spec_xml` | `MEDIUMTEXT`. **업로드 원문 그대로가 아니라 DB 값에서 다시 직렬화한 정규 형태**(숫자는 `_cell_out()` 표기: `12.000` → `12`) + 원문에서 가져온 확장 영역(`cutting_components`, `assembly`, `recommended_cutting_data`). 원칙 6 참고 |

**예시 값에 관해**: 위 예시는 구조를 보이기 위한 것이라 일부 값이 실제 공구와 다르다. 실제 공구 마스터와 값을 맞춘 예제는 `docs/schemas/examples/tool_catalog_milling_sample.xml`이다.

**숫자 표기와 왕복**: 위 1.4 예시 XML은 읽기 쉽게 `12.000`처럼 썼지만, 시스템이 **내보내는** XML과 `spec_xml`은 CSV와 같은 표기(`12`, `6.8`, `152.21`)를 쓴다. 입력은 두 표기 모두 받는다(`xs:decimal`). 왕복 보증 범위는 "DB 값이 같으면 내보낸 CSV·XML이 바이트 단위로 같다"이며, 사람이 쓴 입력 파일과 내보낸 파일의 바이트 동일성은 보증하지 않는다.

> **빈 XML 템플릿 예시 (`docs/schemas/templates/twist_drill.xml`)**  
> 신규 공구 추가·수정 시 해당 공구 클래스에 허용되는 태그만 빈 형태로 제공해 오기입을 막는다.  
> *(주의)* 빈 태그 `<cutter_diameter/>`는 편집용 템플릿이므로, 검증·적재 전에 값을 채우거나 미상 선택 태그는 삭제해야 한다 (`decimal` XSD 타입 오류 방지).
> ```xml
> <?xml version="1.0" encoding="UTF-8"?>
> <twist_drill schema_version="1.0" domain="MILLING">
>   <identification>
>     <!-- 미장착 재고면 tool_code 태그 삭제 -->
>     <tool_code></tool_code>
>     <manufacturer></manufacturer>
>     <model_code></model_code>
>     <hand_of_cut>RIGHT</hand_of_cut>
>   </identification>
>   <geometry unit="mm" angle_unit="deg">
>     <cutter_diameter></cutter_diameter>   <!-- 장착 시 필수 (mm) -->
>     <shank_diameter></shank_diameter>
>     <cutting_edge_length></cutting_edge_length>
>     <overall_length></overall_length>
>     <usable_length></usable_length>
>     <point_angle></point_angle>           <!-- 드릴 전용 (deg, 예: 118, 140) -->
>     <helix_angle></helix_angle>           <!-- deg -->
>     <number_of_teeth></number_of_teeth>   <!-- 장착 시 필수 -->
>   </geometry>
>   <technology>
>     <tool_material></tool_material>
>     <coating_type></coating_type>
>     <coolant_through></coolant_through>   <!-- true / false -->
>   </technology>
>   <shopfloor>
>     <stock_count></stock_count>
>     <gauge_length></gauge_length>
>     <memo></memo>
>   </shopfloor>
> </twist_drill>
> ```

### 1.5 밀링 공정계획(Workplan · Workingstep) XML 표준 구조 (ISO 14649-10/11)

선반 STEP-NC XML(`TOOLPATH_RIGHT_MACHINING_p1c1t1.xml`)과 동일한 4-섹션 골격(`<workpiece>` → `<features>` → `<operations>` → `<work_plans>`)을 채택해, 향후 선반 확장 시 파서 뼈대를 그대로 공유할 수 있게 한다.

v1에서는 구조에 다음 네 가지 제약을 둔다(2차 개정에서 추가).

- **파일 하나에 `<work_plan>` 하나** (XSD `maxOccurs="1"`). `Workplan` 한 행 = 파일 하나 = `plan_xml_hash` 하나여야 신원·아카이브·Job 연결 규칙이 성립한다. 셋업이 여러 개면 파일을 나눈다. 둘 이상 들어 있으면 XSD 검증에서 거부한다.
- **루트 속성 `generated_from`** (선택, 값은 `"NC"`만 정의): 시스템이 NC 기반 Workplan에서 역생성해 내보낸 XML임을 표시한다. 이 속성이 있는 파일은 계획으로 다시 적재하지 않는다(P4.6).
- **`<unclassified_feature>` / `<unclassified_operation>`**: 형상·공정 종류를 정할 수 없는 스텝을 담는 태그. NC 역생성에서 필요하다(소재 크기가 없어 `feature_type`이 `NULL`인 스텝, 절삭 없이 호출만 된 공구). 사람이 쓴 계획 XML에 있으면 받되 경고를 남긴다.
- **`<tool_reference>` 안의 공구 요소(`<endmill>` 등)는 선택**이다. `tool_num`만 있어도 유효하다(제원은 공구 마스터에서 온다). 공구 요소가 있으면 `planned_tool_spec`으로 보존하고 `matches_plan` 비교에 쓴다(P3.5).

**구현하면서 더한 요소 (3차 개정)**: 아래 예시만으로는 NC 파서가 만드는 값을 다 담을 수 없어 왕복에서 값을 잃는다. 그래서 다음 요소를 더했다. 모두 선택 요소라 아래 예시는 그대로 유효하다.

| 위치 | 더한 요소 | 담는 값 |
| :--- | :--- | :--- |
| 형상 공통 | `x_range`·`y_range`(`@min`·`@max`), `area`, `axis_deg`, `walls`(`@left`·`@right`·`@start`·`@end` = `wall`/`open`), `basis` | `feature_geometry`의 같은 뜻 키 |
| `<round_hole>` | `diameter`, `hole_count`, `positions/position`(`@x`·`@y`), `bottom`(`through`/`blind`) | 드릴링·탭·보링 구멍. 밀링으로 판 원형 포켓도 같은 태그를 쓴다 |
| `<unclassified_operation>` | `operation_label` | ISO 14649에 없는, 사람이 적은 공정 이름(예: `PROBE`) |
| `<working_step>` | `pass_count`, `start_position`, `end_position`, `cutting_distance` | 같은 이름의 `workingstep` 열 |
| `<toolpath>` | `nc_reference`, `start_position`, `end_position`, `z`, `length`, `volume` | `toolpaths` JSON의 9개 키 중 나머지 |

- **적힌 값이 먼저다.** `<working_step>`과 `<toolpath>`의 요약 값은 적혀 있으면 그대로 쓰고, 없을 때만 `<moves>`에서 계산한다(P4.4 C).
- **슬롯 `ends`**: 시스템은 두 낱말(`open wall`: 시작 끝은 열림, 마침 끝은 벽)로 내보낸다. `through`(= `open open`), `blind`(= `open wall`), `closed`(= `wall wall`)는 사람이 쓰는 줄임말이다.
- **이동 종류 `its_type`**: `approach`, `lift`, `connect`, `non_contact`, `contact`. 절삭 이동은 `contact`이고 `<rapid_move>`에는 쓸 수 없다.
- **원호 `<circular_move>`**: XY 평면(G17)만 다룬다. 끝점의 Z가 시작점과 다르면 헬리컬이다. `radius`는 180도 이하의 호로 읽으므로, 그보다 긴 호와 한 바퀴는 `center`로 적는다.
- 아래 예시도 구조를 보이기 위한 것이다. 실제 `O0911` NC와 값을 맞춘 예제는 `docs/schemas/examples/milling_plan_O0911_sample.xml`이다.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<step_nc_plan schema_version="1.0" standard="ISO-14649-11" process_type="milling">
  <workpiece type="workpiece">
    <its_id>WP_DB_TEST_01</its_id>
    <project_code>Alchemist</project_code>
    <part_name>DB_Test</part_name>
    <coordinate_mode>cartesian</coordinate_mode>
    <its_boundary_geometry type="block">
      <stock_origin>corner</stock_origin>
      <x>121.0</x>
      <y>101.0</y>
      <z>28.0</z>
    </its_boundary_geometry>
    <its_material type="material">
      <standard_identifier>KS_D6701</standard_identifier>
      <material_identifier>AL6061</material_identifier>
      <density>2700.0</density>
    </its_material>
    <global_tolerance>0.01</global_tolerance>
  </workpiece>

  <features>
    <slot type="slot">
      <its_id>F_slot_1</its_id>
      <feature_no>1</feature_no>
      <feature_placement type="axis2_placement_3d">
        <location type="cartesian_point"><x>20.0</x><y>0.0</y><z>0.0</z></location>
        <axis type="direction"><x>0.0</x><y>0.0</y><z>1.0</z></axis>
        <ref_direction type="direction"><x>1.0</x><y>0.0</y><z>0.0</z></ref_direction>
      </feature_placement>
      <width>20.0</width>
      <length>101.0</length>
      <depth>2.0</depth>
      <floor_z>-2.0</floor_z>
      <ends>through</ends>
    </slot>
  </features>

  <operations>
    <bottom_and_side_rough_milling type="bottom_and_side_rough_milling">
      <its_id>OP01_SLOT1_ROUGH</its_id>
      <retract_plane>50.0</retract_plane>
      <!-- 매거진 슬롯/오프셋 참조는 <tool_reference> 로 분리하고, 내부 공구 요소(<endmill> 등)는 iso14649_tool_v1.xsd 의 MillingToolChoiceGroup 을 100% 그대로 재사용 -->
      <tool_reference type="milling_tool_reference">
        <its_id>T06_WAR503120</its_id>
        <tool_num>6</tool_num>
        <offset_num>6</offset_num>
        <endmill schema_version="1.0" domain="MILLING">
          <identification>
            <tool_code>T06</tool_code>
            <manufacturer>WIDIN</manufacturer>
            <model_code>WAR503120</model_code>
            <hand_of_cut>RIGHT</hand_of_cut>
          </identification>
          <geometry unit="mm" angle_unit="deg">
            <cutter_diameter>12.000</cutter_diameter>
            <cutting_edge_length>32.00</cutting_edge_length>
            <overall_length>80.00</overall_length>
            <corner_radius>0.000</corner_radius>
            <number_of_teeth>3</number_of_teeth>
          </geometry>
          <technology>
            <tool_material>CARBIDE</tool_material>
            <coating_type>DLC</coating_type>
            <coolant_through>false</coolant_through>
          </technology>
        </endmill>
      </tool_reference>
      <technology type="milling_technology">
        <spindle_speed type="const_spindle_speed">
          <rot_speed>3800.0</rot_speed>
        </spindle_speed>
        <feed_rate>710.0</feed_rate>
        <feedrate_reference>tcp</feedrate_reference>
      </technology>
      <machine_functions type="milling_machine_function">
        <coolant>true</coolant>
        <through_spindle_coolant>false</through_spindle_coolant>
      </machine_functions>
      <its_machining_strategy type="bidirectional">
        <axial_cutting_depth>2.0</axial_cutting_depth>
        <radial_cutting_depth>12.0</radial_cutting_depth>
        <overlap>0.33</overlap>
      </its_machining_strategy>
      <allowance_side>0.0</allowance_side>
      <allowance_bottom>0.0</allowance_bottom>
    </bottom_and_side_rough_milling>
  </operations>

  <work_plans>
    <work_plan type="work_plan">
      <its_id>WP_O0911_TOP</its_id>
      <program_code>O0911</program_code>
      <plan_name>SETUP_TOP</plan_name>
      <plan_type>MAIN</plan_type>
      <setup_number>1</setup_number>
      <version>v1.0</version>
      <workingsteps>
        <working_step type="working_step">
          <its_id>WS01</its_id>
          <order>1</order>
          <step_name>SLOT1 - F_slot_1</step_name>
          <feature_refs><str>F_slot_1</str></feature_refs>
          <operation_ref>OP01_SLOT1_ROUGH</operation_ref>
          <setup type="setup_spec">
            <name>SETUP_TOP</name>
            <work_offset>G54</work_offset>
            <safe_z>50.0</safe_z>
            <approach_dir>+Z</approach_dir>
            <setup_number>1</setup_number>
            <clamp_note>바이스 클램프, 소재 윗면 Z=0</clamp_note>
          </setup>
          <note>Ø12 3날 엔드밀 양방향 2패스 슬롯 가공 (폭 20mm)</note>
          <!-- NC 파일이 함께 생성된 경우 선택적 줄 번호 연계 -->
          <nc_reference line_start="11" line_end="14"/>
          <removed_volume>4040.0</removed_volume>
          <its_toolpath type="toolpath_list">
            <its_list>
              <toolpath type="toolpath">
                <its_id>slot1_pass_1</its_id>
                <stage>rough</stage>
                <ap>2.0</ap>
                <ae>12.0</ae>
                <moves>
                  <rapid_move type="rapid_move">
                    <end_point type="cartesian_point"><x>26.0</x><y>-10.0</y><z>50.0</z></end_point>
                    <its_type>approach</its_type>
                  </rapid_move>
                  <linear_move type="linear_move">
                    <end_point type="cartesian_point"><x>26.0</x><y>111.0</y><z>-2.0</z></end_point>
                    <its_type>contact</its_type>
                    <feed_rate>710.0</feed_rate>
                  </linear_move>
                </moves>
              </toolpath>
            </its_list>
          </its_toolpath>
        </working_step>
      </workingsteps>
    </work_plan>
  </work_plans>
</step_nc_plan>
```

### 1.6 P1 구현 결과 (2026-12-24)

1.1의 완료 기준을 모두 시험으로 확인했다. 이때는 변환 코드(`tool_xml.py`, `stepnc_xml_parser.py`)가 없어서, 왕복 시험은 P1.4와 P4.4의 매핑표를 그대로 옮긴 짧은 변환 함수로 했다.

| 완료 기준 | 확인한 방법 | 결과 |
| :--- | :--- | :--- |
| XSD와 예제 확정 | 예제 2개와 이 문서 1.4·1.5의 예시 XML을 XSD에 통과시킴 | 모두 유효 |
| CSV 21개 열 무손실 | `docs/tool_iso14649.csv` 50행을 CSV → XML → CSV로 돌려 비교 | 바이트까지 같음 |
| 〃 | 공구 태그 31종마다 허용된 칸을 최대 길이·최대값으로 채워 왕복 | 값이 같음 |
| `workingstep` 23개 열 무손실 | DB가 매기는 `step_id`·`workplan_id`·`tool_id`를 뺀 20개 열을 왕복. 실측 NC 3개와 시험용 NC 12개를 소재 크기가 있을 때와 없을 때로, 예전 판·사람이 남긴 행까지 | 값이 같음 |
| `ALLOWED_CLASSES` 29개 전부에 태그 | XSD의 전역 요소와 비교 | 29개 + `cutting_component`·`unknown_tool` |
| 허용/금지 표 | 31종 × 23칸을 한 칸씩 적어 봄 | 표와 같음 |
| 값의 범위 = CSV 검사 | 열마다 경계값을 CSV 검사와 XSD에 함께 넣음 | 판정이 같음 |
| 구조 규칙 (P1.3·P1.5) | 태그와 속성을 모두 쓴 시험용 계획에서 하나씩 빼고, 겹쳐 적고, 값을 바꿔 봄 | 정한 표와 같음 |

- **시험이 규칙을 놓치지 않는지**: XSD를 한 군데씩 바꾼 사본 1,477개(태그·속성 삭제, 필수 ↔ 선택, 반복 허용 여부, 타입을 넓히거나 좁히기, 길이·한계값 ±1)로 같은 시험을 돌렸다. 1,474개를 잡았고(그중 35개는 XSD 자체가 읽히지 않는다), 남은 3개는 바꿔도 받아들이는 문서가 똑같은 경우다.
- **DB 열이 없는 계획 값**: `step_name`, `retract_plane`, `machine_functions`, `overlap`, `feedrate_reference`, `density`, `plan_type`, `offset_num`은 대응하는 열이 없다. 원문(`stepnc_xml_content`)에는 모두 있고, 스텝의 XML 조각에는 `step_name`이 `workingstep.spec_xml`에, `offset_num`이 `planned_tool_spec`에 남는다. 검색이나 비교에 필요해지면 그때 열을 더한다.
- **시험 실행**: `python -m pytest backend/tests/test_xml_safe.py backend/tests/test_iso14649_tool_schema.py backend/tests/test_iso14649_plan_schema.py -q`. `lxml`이 필요하다(`python -m pip install lxml`). 실제 MySQL은 쓰지 않는다.
- **P3·P4에서 이어 쓰기**: 두 시험 파일의 변환 함수를 실제 구현으로 바꾸면 같은 왕복 시험이 그대로 실제 코드의 시험이 된다. 공구 쪽은 P2(적기)와 P3(읽기)에서, 공정계획 쪽은 P4에서 바꿨다.

---

## P2. 데이터베이스 스키마 확장 및 무중단 보정

### 2.1 목표 및 완료 기준 (DoD)

- 기존 MySQL 8.0 운영 DB와 신규 설치 DB 모두에서 **데이터 손실 없이** XML 저장·추적용 컬럼을 추가한다.
- `schema_patch.py` → `sync_column_comments.py` → `setup_target.py verify`까지 전 구간 오류 없이 통과한다.

### 2.2 수정 파일 목록

1. `backend/DB/models.py` — 컬럼 26개와 주석. `tool`의 새 컬럼은 `memo`와 `created_at` **사이**에 선언하고, 원문 컬럼 5개(`tool.spec_xml`, `job_tool_assignment.tool_spec_xml`, `workingstep.planned_tool_spec`·`spec_xml`, `workplan_file_archive.stepnc_xml_content`)는 `deferred()`로 선언한다
2. `backend/DB/schema_patch.py` — `PENDING_COLUMNS` 26개, 컬럼별 독립 실행과 실패 보고, 잠금 대기 한도, 한 번에 한 서비스, 공구 XML 채우기(2.4)
3. `backend/api/serializers.py` — `model_to_dict()`가 원문 컬럼을 이름으로 먼저 거른다. `models.py`의 `deferred()` 선언과 **같은 커밋**에 넣는다. 따로 넣으면 그 사이 `/tools`·`/export/all`이 행마다 추가 조회를 한다(P0-2)
4. `backend/tool_xml.py` **[신규]** — 공구 한 행을 ISO 14649 XML로 적는 쪽만 만든다(`tool_dict_to_xml_element()`, `spec_xml_columns()`). 읽는 쪽은 P3에서 더한다
5. `backend/tool_inserter.py` — `TOOL_XML_COLUMNS`·`TOOL_DB_COLUMNS`, `tool_domain_of()`, `backfill_spec_xml()`. 공구 마스터를 교체하는 코드는 P3에서 바꾼다
6. `docs/tool_iso14649_schema.sql` — `tool` 테이블 DDL 동기화 (컬럼 순서 포함)
7. `backend/tests/verify_tool_csv.py` — [1]의 열 목록 비교에서 `TOOL_XML_COLUMNS` 4개를 뺀다. 빼지 않으면 DDL에 컬럼을 더하는 순간 [1]이 실패한다
8. `backend/migrate_tool_iso14649.py` — 옛 구조의 공구 테이블을 옮기는 도구가 외래키 오류로 멈추던 것을 고친다(2.4)
9. 시험 — `test_schema_patch.py`, `test_tool_xml.py`, `test_api_serializers.py`, `verify_schema_patch.py`, `fixtures/schema_v3.3.4.sql` (2.6)

`backend/DB/sync_column_comments.py`는 고치지 않는다. **주의**: `column_definition()`이 `DEFAULT` 또는 `EXTRA`가 있는 컬럼을 건너뛰므로, `tool_domain`·`process_type`·`plan_source`·`stock_shape`의 주석은 최초 `ADD COLUMN` 때 들어가고 이후 주석만 고치면 자동으로 맞춰지지 않는다.

### 2.3 테이블별 정확한 추가 컬럼 DDL 명세

아래 정의가 그대로 구현에 들어갔다. 실행할 때는 컬럼 하나마다 `ALTER` 한 번이다(2.4).

#### ① `tool` 테이블 (`models.Tool`, `docs/tool_iso14649_schema.sql`)

```sql
ALTER TABLE tool
  ADD COLUMN tool_domain      VARCHAR(20) NULL DEFAULT 'UNKNOWN'
      COMMENT '공구 적용 도메인 (MILLING / TURNING / COMMON / UNKNOWN: 정체불명·인서트 등 미분류)'
      AFTER memo,
  ADD COLUMN spec_xml         MEDIUMTEXT NULL
      COMMENT 'ISO 14649 공구 클래스별 스펙 XML (DB 값에서 다시 직렬화한 정규 형태 + 확장 노드)'
      AFTER tool_domain,
  ADD COLUMN spec_xml_version VARCHAR(20) NULL
      COMMENT 'spec_xml 스키마 버전 (예: 1.0)'
      AFTER spec_xml,
  ADD COLUMN spec_xml_sha256  VARCHAR(64) NULL
      COMMENT 'spec_xml 정규형(c14n2 + strip_text)의 SHA-256'
      AFTER spec_xml_version;
```

- **컬럼 위치 (`AFTER`)가 필수인 이유**: `ADD COLUMN`은 기본적으로 맨 끝(`updated_at` 뒤)에 붙는다. 그러면 실제 테이블 순서는 `… memo, created_at, updated_at, tool_domain, …`이 되고, `verify_tool_csv.py` [10]의 `zip(live_cols, ddl_cols_full)` 순서 비교가 실패한다. 신규 설치(`create_all`)와 업그레이드(`ALTER`)의 컬럼 순서가 같아야 하므로 `models.py`·`docs/tool_iso14649_schema.sql`·`PENDING_COLUMNS` 세 곳 모두 `memo` 다음, `created_at` 앞에 둔다.
  - `PENDING_COLUMNS`는 한 항목에 컬럼 하나이므로 실제로는 위 DDL을 4개 항목으로 나누어 등록한다(각 항목 DDL 끝에 `AFTER …`).
- **SQLAlchemy (`models.py`)**:
  - `spec_xml = deferred(Column(XML_TEXT, ...))`, `XML_TEXT = Text().with_variant(MEDIUMTEXT(), "mysql")` (SQLite 단위 테스트에서도 `Text`로 호환되도록 `with_variant` 사용, 목록 조회에 끌려 나오지 않도록 `deferred`)
  - `tool_domain`은 `server_default`로 선언한다(Python `default=`만 쓰면 `CreateTable` DDL에 `DEFAULT`가 빠져 [9] 대조가 어긋난다).
  - `verify_tool_csv.py`의 [9]가 `CreateTable(Tool.__table__).compile(dialect=mysql.dialect())` 결과와 `docs/tool_iso14649_schema.sql` 및 실제 테이블을 타입·NULL·기본값·CHECK 식까지 엄격하게 대조하므로 세 곳을 반드시 일치시킨다.
- **`tool_inserter.TOOL_COLUMNS`는 바꾸지 않는다** (원칙 3). 신규 컬럼은 별도 상수로 둔다:

  ```python
  TOOL_XML_COLUMNS = ("tool_domain", "spec_xml", "spec_xml_version", "spec_xml_sha256")
  TOOL_DB_COLUMNS = TOOL_COLUMNS + TOOL_XML_COLUMNS      # INSERT 전용
  ```

- **기존 `chk_tool_mounted_complete` 제약은 그대로 유지한다 (확정)**. 1차 개정판의 도메인 분기 일반화안은 채택하지 않는다. MySQL은 CHECK 식을 `ALTER … MODIFY`로 바꿀 수 없어 `DROP CHECK` + `ADD CONSTRAINT`가 필요한데, 현행 `schema_patch.py`에는 제약을 교체하는 수단이 없고(컬럼 추가만 지원), 밀링 범위에서는 바꿀 이유도 없다. 선반 확장 때 필요한 절차는 부록 A에 적는다.

#### ② `job_tool_assignment` 테이블 (`models.JobToolAssignment`)

```sql
ALTER TABLE job_tool_assignment
  ADD COLUMN tool_spec_xml MEDIUMTEXT NULL
      COMMENT '지정 시점 공구의 ISO 14649 XML 스냅샷 (공구 마스터 교체 시 불변 근거)';
```

#### ③ `part` 테이블 (`models.Part`)

```sql
ALTER TABLE part
  ADD COLUMN stock_shape       VARCHAR(20) DEFAULT 'block'
      COMMENT '소재 형상 (block: 밀링 직육면체 / cylinder: 선반 원통)',
  ADD COLUMN stock_geometry    JSON NULL
      COMMENT '소재 상세 기하 (원통 radius·height·z_offset 또는 확장 원점 정보)',
  ADD COLUMN material_standard VARCHAR(50) NULL
      COMMENT '소재 규격 코드 (예: KS_D6701, JIS_G4053)',
  ADD COLUMN global_tolerance  FLOAT NULL
      COMMENT '부품 전역 공차 (mm, ISO 14649 global_tolerance)';
```

#### ④ `workplan` 테이블 (`models.Workplan`)

```sql
ALTER TABLE workplan
  ADD COLUMN process_type  VARCHAR(20) NOT NULL DEFAULT 'milling'
      COMMENT '가공 도메인 (milling / turning / mill_turn)',
  ADD COLUMN plan_source   VARCHAR(20) NOT NULL DEFAULT 'NC'
      COMMENT '워킹스텝 출처: NC(NC 파싱, 기본) / STEPNC_XML(공정계획 XML 기준, NC 가 덮어쓰지 않음)',
  ADD COLUMN plan_xml_hash VARCHAR(32) NULL
      COMMENT 'STEP-NC 공정계획 XML 정규형 SHA-256 앞 16자리 (nc_hash = XML:<이 값>)',
  ADD COLUMN setup_name    VARCHAR(50) NULL
      COMMENT '셋업 이름 (예: SETUP_TOP, SETUP_B_RIGHT)',
  ADD COLUMN setup_number  INT NULL
      COMMENT '셋업 순번 (1부터)',
  ADD COLUMN plan_version  VARCHAR(20) NULL
      COMMENT '공정계획 XML 버전 (예: v1.0)';
```

- `models.py`에서 `process_type`·`plan_source`(및 `part.stock_shape`)는 **`server_default`**로 선언한다. Python `default=`만 쓰면 신규 설치 DB(`create_all`)의 컬럼에는 DB 기본값이 없고 업그레이드 DB(`ALTER … DEFAULT`)에는 있어 두 DB의 구조가 갈라지며, 신규 설치 DB에서는 원시 SQL(`text("INSERT …")`)로 넣는 행이 `NOT NULL` 위반으로 실패한다.
- 인덱스는 추가하지 않는다. 계획 조회 키 `(part_code, program_code, nc_hash='XML:…')`는 기존 `uq_workplan_identity`가 이미 인덱싱한다.

> **중요: `uq_workplan_identity(part_code, program_code, nc_hash)`와 STEPNC 계획의 신원 (2차 개정 — 승격 폐지)**
>
> - `plan_xml_hash = canonical_sha256(xml)[:16]` (원칙 6의 정규형 해시. 파일 무결성 정본은 `workplan_file_archive.stepnc_xml_sha256` — 원본 바이트 SHA-256 64자)
> - `nc_hash = f"XML:{plan_xml_hash}"` — 총 20자, `VARCHAR(32)`에 수납, 기존 `'NOHASH'`·MD5 8자리와 겹치지 않는다.
> - 이 값은 **생성 후 바뀌지 않는다.** `.nc`가 나중에 와도 `nc_hash`는 그대로이고, NC 파일은 `workplan_file_archive.nc_*`에 첨부될 뿐이다.
> - 같은 XML이 다시 들어오면 `(part_code, program_code, 'XML:'+plan_xml_hash)`로 기존 행을 찾아 **아무것도 만들지 않는다**(멱등).
> - 같은 Part에 같은 `program_code`의 **NC Workplan과 STEPNC Workplan이 나란히 존재할 수 있다**(`nc_hash`가 다르므로 유일 제약과 충돌하지 않는다). 이것이 "기존 NC Workplan을 자동으로 덮어쓰지 않는다"의 구현이다.
>
> *1차 개정판의 승격안을 버린 이유*: 승격은 `nc_hash`를 `XML:…`에서 NC MD5로 **바꾸는** 동작이다. 그 Part에 같은 NC로 만든 NC Workplan이 이미 있으면(현재 운영 DB의 `O0911`·`O1110`이 정확히 이 경우) 바꾼 값이 유일 제약과 충돌한다. `adopt_workplan_identity()`는 이 충돌을 "같은 Workplan이 둘로 갈라진 것"으로 보고 Job을 한쪽으로 옮긴 뒤 다른 쪽을 삭제한다. 승격 대상이던 STEPNC 계획이 지워지는 쪽이 될 수 있고, V3.3.4 `parse_nc()`의 무조건 아카이브 덮어쓰기까지 겹치면 계획 XML 원문과 NC 원문의 대응도 깨진다.

#### ⑤ `workplan_file_archive` 테이블 (`models.WorkplanFileArchive`)

```sql
ALTER TABLE workplan_file_archive
  ADD COLUMN stepnc_xml_raw_path VARCHAR(1000) NULL
      COMMENT 'STEP-NC 공정계획 XML 원본 경로 (RAW_DATA_ROOT 기준 상대경로)',
  ADD COLUMN stepnc_xml_content  LONGBLOB NULL
      COMMENT 'STEP-NC 공정계획 XML 원본 바이너리 (최대 15MB DB 이중화)',
  ADD COLUMN stepnc_xml_sha256   VARCHAR(64) NULL
      COMMENT 'stepnc_xml_content 원본 바이트의 SHA-256 (정규화하지 않음 — 무결성 검사가 원본 바이트를 다시 해시한다)';
```

- `stepnc_xml_content`는 `deferred()`로 선언한다. `stepnc_xml_sha256`은 `integrity.sha256_bytes(원본 바이트)`로 채운다(`nc_file_sha256`와 같은 함수). 검사 쪽 `integrity.verify_content()`와 계산 방법이 갈라지지 않게 하기 위해서다.
- 수정본을 새 Workplan 버전으로 만들 때(P4.5) 예전 행의 `stepnc_xml_raw_path`는 그 계획에 연결된 Job의 `XML/` 사본 경로로 옮긴다. `STEPNC_Plans/`의 같은 이름 파일은 이제 새 버전의 내용이므로, 옮기지 않으면 예전 행의 경로가 다른 내용의 파일을 가리켜 무결성·복구 판단이 틀어진다.

#### ⑥ `workingstep` 테이블 (`models.Workingstep`)

```sql
ALTER TABLE workingstep
  ADD COLUMN plan_step_id      VARCHAR(50) NULL
      COMMENT 'STEP-NC XML working_step 의 its_id (예: WS01)',
  ADD COLUMN feature_id_ref    VARCHAR(50) NULL
      COMMENT 'STEP-NC XML feature 의 its_id (예: F_slot_1)',
  ADD COLUMN operation_id_ref  VARCHAR(50) NULL
      COMMENT 'STEP-NC XML operation 의 its_id (예: OP01_SLOT1_ROUGH)',
  ADD COLUMN allowance         FLOAT NULL
      COMMENT '가공 여유량 (mm, 황삭 후 정삭 잔여량)',
  ADD COLUMN setup_info        JSON NULL
      COMMENT '셋업 정보 (work_offset, safe_z, approach_dir, clamp_note)',
  ADD COLUMN plan_note         TEXT NULL
      COMMENT '공정계획 근거 메모 (순서 이유, 공구 선정 근거, 예상 Ra 등)',
  ADD COLUMN planned_tool_spec MEDIUMTEXT NULL
      COMMENT 'STEP-NC XML 에 명시된 계획 공구 스펙 XML 조각 (<tool_reference> ... </tool_reference>)',
  ADD COLUMN spec_xml          MEDIUMTEXT NULL
      COMMENT '이 워킹스텝의 경량 ISO 14649 XML 조각 (대용량 <its_toolpath><moves> 본문 제외; 전체 원문은 workplan_file_archive.stepnc_xml_content)';
```

- `planned_tool_spec`·`spec_xml`은 `deferred()`로 선언한다. `relink_workingsteps()`(`tool_inserter.py`의 `db.query(Workingstep)`)처럼 전체 워킹스텝을 읽는 기존 코드가 XML 조각까지 끌어오지 않게 하기 위해서다.
- `workingstep.tool_number`는 현행 `NOT NULL`이다. 계획 XML의 `tool_num`이 없는 스텝은 `0`으로 적재한다(P4.4 C) — 컬럼을 `NULL` 허용으로 바꾸지 않는다.

### 2.4 `schema_patch.py` 실행 방식 및 백필(Backfill) 규칙

API·대시보드·수집기·변환기와 인스톨러는 시작할 때 `ensure_schema()`를 부른다. 그 안에서 하는 일은 다음과 같다.

- **컬럼마다 따로 붙인다.** 하나가 실패해도 나머지는 붙는다. 실패한 컬럼은 이름·이유와 함께 끝에 모아 알리고, 다음에 켤 때 빠진 것만 다시 시도한다. 예외를 올리지 않으므로 서비스는 그대로 뜬다.
  - `ensure_schema()`는 지금까지처럼 추가한 목록만 돌려준다. 못 붙인 것까지 필요하면 `patch_schema()`를 쓴다. 명령으로 돌리면 못 붙인 것이 있을 때 종료 코드가 1이다.
  - `tool`의 네 컬럼은 `AFTER`로 이어져 있어, 앞 컬럼이 실패하면 뒤 컬럼도 함께 실패한다. 순서가 틀어지는 것보다 낫다. 원인을 없애고 다시 돌리면 제자리에 붙는다. 다른 표에서 늦게 붙은 컬럼은 맨 끝으로 가지만, 순서를 쓰는 곳이 없어 문제되지 않는다.
- **다른 작업이 쓰고 있는 표는 10초만 기다린다**(`LOCK_WAIT_SECONDS`). MySQL의 기본 한도는 1년이라, 그대로 두면 서비스가 뜨지 않고 그 표를 읽는 조회까지 뒤에 줄을 선다. MySQL은 외래키로 이어진 표도 함께 잠근다. 그래서 `workingstep`을 오래 읽는 작업이 있으면 `tool`과 `workplan`도 이번에는 건너뛴다.
- **한 번에 한 서비스만 보정한다**(MySQL 이름 잠금 `GET_LOCK`, 최대 60초 대기). 서비스 여러 개가 동시에 표를 고치면 교착(오류 1213)이 나서 한쪽이 실패한다. 이름 잠금 없이 네 개를 함께 켜 보면 여섯 번 중 여섯 번 났다.
- **옛 구조의 `tool` 테이블은 건드리지 않는다.** `iso14649_class`가 없는 DB에서는 `tool`의 네 컬럼만 건너뛰고 옮기는 도구를 안내한다: `python backend/migrate_tool_iso14649.py --apply`.
  - 이 도구는 `job_tool_assignment`가 생긴 V3.2.0부터 끝까지 돌지 못했다. 그 표도 `tool`을 가리키는데 `workingstep`의 외래키만 풀어, `DROP TABLE tool`이 오류 3730으로 막혔다. `tool`을 가리키는 외래키를 모두 풀었다가 같은 이름으로 다시 걸게 고쳤다.
- **기존 Workplan과 부품은 따로 채우지 않는다.** `plan_source`의 `'NC'`, `process_type`의 `'milling'`, `stock_shape`의 `'block'`은 `DEFAULT`로 들어가며, 그것이 맞는 값이다(이 컬럼이 생기기 전에 STEPNC 계획은 존재할 수 없다).
- **기존 공구의 `spec_xml`과 `tool_domain`은 `tool_inserter.backfill_spec_xml(conn)`이 채운다.**
  - `spec_xml`이 빈 공구가 하나라도 있으면 켤 때마다 채운다. `lxml`이 없는 파이썬으로 먼저 켰거나, 그 사이 이 컬럼을 모르는 코드가 공구 마스터를 교체했어도 다음 기동 때 채워진다.
  - `tool_id`, 제원 21개, `updated_at`은 바꾸지 않는다. 그래서 가공 이력을 다시 연결할 필요가 없다.
  - 도메인은 분류로 정한다. 선반 네 종류(`GENERAL_TURNING_TOOL`, `GROOVING_TOOL`, `KNURLING_TOOL`, `TURNING_THREADING_TOOL`)는 `TURNING`, 분류가 비어 있으면 `UNKNOWN`, 나머지는 `MILLING`이다. 정체 불명 재고(20행)와 인서트(35행)를 밀링으로 적지 않기 위해서다. 이미 `UNKNOWN`이 아닌 값이 있으면 그대로 둔다.
  - XML로 적을 수 없는 공구(제어 문자가 든 메모, 그 종류에 없는 치수)는 도메인만 채우고 T번호·형번·이유를 알린다. 나머지 공구는 그대로 채운다.
  - `lxml`이나 XSD 파일을 쓸 수 없으면 도메인만 채우고 안내한다. `schema_patch.py`는 `lxml`을 직접 import하지 않으므로 컬럼 보정은 막히지 않는다.
  - 고칠 것이 있으면 행을 잠그고 다시 읽는다(`FOR UPDATE`). 잠그지 않으면 그 사이 교체된 공구에 옛 제원의 XML이 붙을 수 있다. 커밋은 부르는 쪽이 한다.
- **채운 뒤 `archive_tool_master()`를 부르지 않는다.** 부르면 보관본의 수정 시각이 지금으로 바뀐다. 감시 폴더에서 기다리던 공구 마스터 파일이 있으면 수집기가 그것을 '보관본보다 오래된 파일'로 보고 버린다. 보관소의 `공구 마스터.xml`은 `ensure_vault_tool_master_xml()`이 만든다(P3.4-3).
- **P3부터**는 공구 마스터를 올리는 순간 XML과 도메인이 함께 들어간다. 켤 때의 채우기는 이 컬럼을 모르는 코드가 넣은 공구와, `DB 테이블` 화면이나 SQL로 제원만 고친 공구를 맞추는 일을 한다(P3.4-6).

### 2.5 P2 검증 체크리스트

괄호 안은 확인한 시험이다. `[n]`은 `verify_schema_patch.py`의 항목 번호다.

- [x] `python backend/DB/schema_patch.py` 실행 시 신규 컬럼 전부 추가되고 재실행 시 `없음 (이미 최신)` 반환 ([1])
- [x] 한 컬럼의 `ALTER`를 일부러 실패시켰을 때(테스트) 나머지 컬럼은 추가되고, 실패한 컬럼이 이름과 함께 보고됨 ([4], `test_schema_patch.py`)
- [x] 업그레이드한 DB와 신규 설치한 DB의 `SHOW CREATE TABLE`이 같음. `tool`만이 아니라 18개 테이블 모두 ([3])
- [x] 스키마 보정 직후 기존 공구 50건 모두 `spec_xml IS NOT NULL`, `tool_id`·제원 컬럼은 보정 전과 동일, `export_tool_master_csv()`가 보정 전과 바이트 동일 ([2])
- [x] 기존 Workplan 전부 `plan_source = 'NC'`, `process_type = 'milling'` ([2])
- [x] `python backend/DB/sync_column_comments.py` 미리보기 정상 동작: 올린 DB에서 바꿀 주석 없음 ([3])
- [x] `python backend/tests/verify_tool_csv.py` 통과 (`models.Tool` = `docs/tool_iso14649_schema.sql` = 실제 `tool` 테이블)
- [x] 기존 SQLite 기반 테스트(`test_nc_workingstep_sync.py`, `test_tool_assignment.py`) 전부 통과 (고치지 않음)
- [x] `GET /tools`와 `/export/all`의 `SELECT` 횟수가 보정 전과 같음: 1번, 16번 (`test_api_serializers.py`)

### 2.6 P2 구현 결과 (2026-12-24)

아래 시험은 임시로 띄운 MySQL 8.0.46에서 했다. 이 코드로 서비스를 처음 켜는 순간 그 PC의 DB에 컬럼 26개가 붙으므로, **그 전에 DB를 백업한다.** 실험실 DB에는 같은 날 백업한 뒤 적용했다(3.7).

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 기존 자료 | 실험실 자료의 11월 백업을 올리고, 전후로 18개 테이블의 모든 칸을 비교 | 같음 (`updated_at` 포함) |
| REST API | 같은 자료에 V3.3.4 코드와 새 코드로 53개 요청 | 기존 키와 값이 같고 새 키 21개만 늘어남. XML 원문과 바이너리는 나오지 않음 |
| `SELECT` 횟수 | 실제 MySQL에서 V3.3.4 코드와 비교 | 같음 (`/tools` 1, `/export/all` 16, Workplan 상세 2, `/jobs/{id}/full` 12) |
| 대시보드 | 25개 화면을 V3.3.4 코드와 비교 | 오류 없음. `DB 테이블`에 새 컬럼이 보이는 것 말고는 같음 |
| 워킹스텝 재동기화 | `resync_workingsteps.py --apply`의 결과를 V3.3.4 코드와 비교 | 34행의 기존 컬럼이 모두 같고, 새 컬럼은 비어 있음 |
| 서비스 동시 기동 | 네 서비스를 함께 켜기를 여섯 번 | 오류 없음. 컬럼마다 한 서비스가 한 번만 붙임 |
| 판 되돌리기 | 올린 DB를 V3.3.4 코드로 사용 | 전과 같이 동작. 그 사이 교체한 공구 마스터도 새 판을 켜면 XML이 채워짐 |
| 인스톨러 | 배포용 파이썬으로 새 설치와 V3.3.4 업그레이드의 `schema`·`verify` 단계 실행 | 통과. 이 파이썬에는 `lxml`이 없어 공구 XML은 비고 안내가 나옴 (P7.2) |
| 시험이 규칙을 놓치지 않는지 | 코드를 한 군데씩 틀리게 고친 사본 41개로 단위 시험 실행 | 모두 잡음 |

- **시험 실행**: `python -m pytest backend/tests/test_schema_patch.py backend/tests/test_tool_xml.py backend/tests/test_api_serializers.py -q` (DB를 쓰지 않는다). `pytest`와 `lxml`이 있는 파이썬으로 돌린다. 실험실 PC에서는 `python` 대신 `py -3.13`이다.
- **실제 MySQL 시험**: `python backend/tests/verify_schema_patch.py` (약 20초). `.env`의 서버에 시험용 DB 둘(`orcus_patch_selftest`, `orcus_patch_selftest_new`)을 만들었다 지운다. 원래 DB는 컬럼 목록만 읽는다. DB를 만들고 지울 권한이 필요하다.
- **시험의 출발점** `fixtures/schema_v3.3.4.sql`은 고치지 않는다. 이 파일에 `PENDING_COLUMNS`를 더한 것이 지금의 `models.py`와 같은지를 시험이 본다.
- **`verify_tool_csv.py`의 [10]**에는 DB의 공구 목록이 `docs/tool_iso14649.csv`와 바이트까지 같은지 보는 항목이 있다. 그 뒤 공구 마스터를 고친 DB에서는 이 항목만 실패한다. 구조 문제가 아니다.

---

## P3. 공구(Tool) XML 검증·파싱 엔진 및 마스터 양방향 연동

### 3.1 목표 및 완료 기준 (DoD)

- 공구 마스터를 **XML 파일(`.xml`)로 업로드하여 교체**할 수 있고, **현재 DB 공구 마스터를 ISO 14649 XML로 내보내기**할 수 있다.
- 기존 CSV/XLSX 업로드 시에도 모든 공구 행에 표준 `spec_xml`·`spec_xml_sha256`이 자동 생성되어 채워진다.
- `CSV → DB → XML → DB → CSV` 왕복 변환 시 **`ORDER BY tool_id` 행 순서를 포함해** 50개 공구 제원이 바이트 단위까지 동일하게 보존된다.
- DB에 XML 전용 확장 노드(`cutting_components`, `assembly`, `recommended_cutting_data`)가 있을 때 CSV/XLSX를 다시 올려도 **같은 공구로 식별되는 행에는 확장 노드가 승계**된다. 승계할 수 없는 확장 노드가 있을 때만 차단·경고한다.
- 수집기는 **감시 폴더 루트 바로 아래** 파일만 공구 마스터로 반영한다. 하위 폴더의 같은 이름 파일은 공구 마스터로 취급하지 않는다.
- `tool_inserter.TOOL_COLUMNS`는 21개 그대로이고, 기존 `test_tool_master_parse.py`·`test_tool_assignment.py`·`verify_tool_csv.py`가 수정 없이 통과한다.

### 3.2 신규 및 수정 파일 목록

1. `backend/xml_safe.py` — `read_limited()`(크기 상한), `read_xml()`(우리 규격, `DOCTYPE` 거부), `read_machine_xml()`(장비 XML), `peek_root_tag()`. 기존 `ElementTree` 네 곳(`parsers/xml_parser.py`, `tool_assignment.py`, `tdms_alignment.py`, `compare_xml_tdms.py`)을 이것으로 바꿨다
2. `backend/tool_xml.py` — 공구를 XML로 적는 쪽(P2)에 검증, 파싱, 카탈로그 내보내기, 빈 템플릿, 확장 영역 승계, `identity_hash()`, `planned_tool()`을 더했다
3. `backend/tool_inserter.py` — `.xml` 올리기, `export_tool_master_xml()`, `INSERT`를 `TOOL_DB_COLUMNS`로(`TOOL_COLUMNS` 불변), 확장 영역 승계와 유실 거부, `sync_from_watch_folder()` 비교 보강, 보관소 정본(`archive_tool_master()`, `ensure_vault_tool_master_xml()`), 어긋난 XML 다시 적기(`backfill_spec_xml()`)
4. `backend/tool_assignment.py` — 공구를 지정할 때 `tool_spec_xml`도 저장, 제원이 같은 공구를 `identity_hash()`로 가려 재연결, `matches_plan`·`plan_mismatch_reason`
5. `backend/vault_layout.py` — `TOOL_MASTER_XML_FILENAME`, `tool_master_xml_rel()`
6. `backend/data_insert_recognization.py` — 루트 위치 검사, 루트 태그 검사, 켤 때 훑을 파일 고르기(`files_at_startup()`), 시작할 때 보관소 정본 만들기
7. `backend/restore_from_vault.py` — 보관소에 XML이 있으면 CSV는 되돌리지 않는다 (P5에서 앞당김)
8. `backend/DB/schema_patch.py`, `backend/migrate_tool_iso14649.py` — 못 채운 공구의 안내 문구, 올릴 수 없는 파일을 줬을 때의 종료 코드
9. `backend/reset_database_and_storage.py`, `backend/reset_manager.py` — 동작은 그대로다. 공구 마스터를 비우기로 고르면 감시 폴더 루트의 `공구 마스터.xml`도 함께 지운다. 남겨 두면 다음 기동 때 공구 마스터가 되살아난다. 안내 문구에 XML을 적었다
10. `docs/schemas/templates/` — 빈 템플릿 19종 추가 (모두 31종)
11. `installer/requirements-runtime.txt`, `installer/build_installer.py`, `installer/setup_target.py`, `tools/requirements.txt` — `lxml` 배포 (P7.2)
12. 시험 — `test_tool_master_xml.py`·`verify_tool_master_xml.py`(신규), `test_tool_xml.py`, `test_xml_safe.py`, `test_iso14649_tool_schema.py`, `test_schema_patch.py`, `test_setup_target.py`, `test_reset_options.py`, `verify_schema_patch.py`

### 3.3 `backend/tool_xml.py` 상세 설계

#### 핵심 함수 시그니처 및 책임

`tool_schema()`는 XSD를 한 번만 읽고, `spec_xml_columns(row, extensions_from)`은 `spec_xml`·`spec_xml_version`·`spec_xml_sha256`의 값을 만든다. 이 둘과 `tool_dict_to_xml_element()`는 P2에서, 나머지는 P3에서 만들었다.

```python
TOOL_XSD_PATH = os.path.join(PROJECT_ROOT, "docs", "schemas", "iso14649_tool_v1.xsd")
TOOL_TEMPLATE_DIR = os.path.join(PROJECT_ROOT, "docs", "schemas", "templates")
SCHEMA_VERSION = "1.0"

# DB iso14649_class <-> XML 요소 태그명 단일 양방향 매핑 (방식 A: XSD 1.0 다형성)
#   - None(독립 인서트/정체 불명 재고)은 별도 <cutting_component> / <unknown_tool> 로 구분
TOOL_CLASS_TO_TAG: dict[str, str] = {cls: cls.lower() for cls in ALLOWED_CLASSES}
TAG_TO_TOOL_CLASS: dict[str, str | None] = {
    **{tag: cls for cls, tag in TOOL_CLASS_TO_TAG.items()},
    "cutting_component": None,
    "unknown_tool": None,
}
# 비절삭 공구가 **장착 공구(tool_code 있음)인데 태그를 생략했을 때만** 넣는 기본값.
# 태그가 있으면 그 값을 그대로 쓰고, 미장착이면 NULL 로 둔다 (P1.4 매트릭스의 ○†).
NON_CUTTING_DEFAULTS = {
    "TOUCH_PROBE": {"hand_of_cut": "NEUTRAL", "number_of_teeth": 0},
    "REFERENCE_TOOL": {"hand_of_cut": "NEUTRAL", "number_of_teeth": 0},
}
# XML 에만 있는 확장 영역 (CSV 21개 열에 대응하는 칸이 없다)
EXTENSION_TAGS = ("cutting_components", "assembly", "recommended_cutting_data")

# 정규형 해시는 xml_safe.canonical_sha256() 하나만 쓴다 (원칙 6):
#   remove_blank_text=True 로 파싱 -> etree.tostring(method="c14n2", strip_text=True) -> SHA-256
# c14n / c14n2 기본 옵션은 들여쓰기 차이를 지우지 못한다. 이 모듈에 별도 정규화 함수를 두지 않는다.

def identity_hash(spec_xml: str | bytes) -> str:
    """'같은 공구' 판정용 해시. spec_xml 에서 수시로 바뀌는 관리 값(<tool_code>, <shopfloor> 전체)을
    뺀 나머지의 canonical_sha256. 재고 수량·메모·포트 번호가 바뀌어도 값이 같고,
    인서트·홀더(확장 영역)가 다르면 값이 다르다. DB 에 저장하지 않고 필요할 때 계산한다."""

def validate_tool_xml(xml_bytes: bytes, allow_single: bool = False) -> tuple[bool, list[str]]:
    """
    1) 파일 크기 상한 검사 후 XML Well-formed 검사 (xml_safe.safe_xml_parser() 만 사용),
       루트 태그 확인: tool_catalog (allow_single=True 면 클래스별 단일 태그도). XSD 는 이것을 가리지 못한다 (P1.2)
    2) XSD 1.0 스키마 검증 (클래스별 허용/금지 태그 및 데이터 타입 강제: docs/schemas/iso14649_tool_v1.xsd)
    3) 도메인 비즈니스 규칙 검증 (장착 공구 필수값, T번호 중복, 값이 하나도 없는 공구 거부. DECIMAL 자릿수 · 글자
       길이는 XSD 가 본다). ballnose_endmill 의 corner_radius 가 cutter_diameter/2 와 0.05 넘게 다르면 경고만 한다
    반환: (통과 여부, 메시지 목록 [줄 번호 포함]). 통과하면 메시지는 경고다
    """

def parse_tool_catalog_xml(file_path_or_bytes) -> list[dict]:
    """
    <tool_catalog> 안의 클래스별 단일 공구 요소(<endmill>, <twist_drill>, <touch_probe>,
    <cutting_component>, <unknown_tool> 등)를 DB 적재용 dict 로 변환.
    비절삭 공구(TOUCH_PROBE, REFERENCE_TOOL)는 장착 공구이고 태그가 없을 때만 NON_CUTTING_DEFAULTS 를 적용한다.
    각 dict 는 TOOL_DB_COLUMNS 의 키(= TOOL_COLUMNS 21개 + TOOL_XML_COLUMNS 4개)를 모두 가진다.
    'spec_xml' 은 파일의 요소 원문이 아니라 tool_dict_to_xml_element() 로 다시 직렬화한 결과이며
    (숫자 표기 통일), 파일 요소의 확장 영역(EXTENSION_TAGS)만 원문 그대로 옮겨 붙인다.
    확장 영역 밖의 주석은 남지 않는다. 내용이 없는 확장 영역(<assembly/>)은 없는 것과 같다.
    틀린 곳이 있으면 ToolMasterError. 틀린 줄을 모두 모아서 알린다.
    """

def tool_dict_to_xml_element(row: dict, extensions_from: str | None = None) -> etree._Element:
    """
    DB row / CSV dict 1건을 TOOL_CLASS_TO_TAG[iso14649_class] 태그 요소로 직렬화.
    - 숫자는 tool_inserter._cell_out() 표기(12.000 -> 12), 불리언은 true/false (파이썬 str(True) 는 XSD 오류).
    - 태그 순서는 docs/schemas/examples/ 와 같게, 값이 없는 태그와 빈 묶음은 만들지 않는다 (해시가 하나로 모이게).
    - iso14649_class 가 None 인 행의 태그: extensions_from(기존 spec_xml)의 루트 태그가
      cutting_component / unknown_tool 이면 그것을 따르고, 없으면 P1.4 의 선택 규칙.
      memo·model_code 문구로 추측하지 않는다.
    - 해당 클래스 XSD 에 없는 칸(예: TWIST_DRILL 의 corner_radius)에 값이 있으면 **조용히 빼지 않고
      ToolMasterError 로 거부**한다 (조용히 빼면 CSV -> XML -> CSV 왕복에서 값이 사라진다).
      현재 CSV 50행에는 해당 행이 없다.
    - extensions_from 에 확장 영역(EXTENSION_TAGS)이 있으면 그 노드를 그대로 옮겨 붙인다.
    """

def template_cells(name: str) -> tuple[tuple[str, str], ...]:
    """공구 종류 하나에 적을 수 있는 칸과 템플릿에 미리 적힌 값. 대시보드 입력 폼이 이 목록으로 칸을 그린다."""

def parse_single_tool_xml(source: bytes) -> dict:
    """공구 하나만 든 XML(채운 템플릿, 또는 공구가 하나인 카탈로그) -> 행 하나. 여럿이면 ToolMasterError."""

def new_tool_row(kind: str, cells: dict[str, str]) -> dict:
    """대시보드 입력 폼의 글자 -> 행 하나. 검사는 CSV · XML 과 같고, 문제는 '열 이름: 이유' 로 돌려준다.
    템플릿에 미리 적힌 값(절삭 방향 RIGHT 등)밖에 없으면 거부한다. 분류가 없는 재고는 고른 종류의 태그를 쓴다."""

def extension_records(spec_xml: str | None) -> dict[str, list[dict]]:
    """확장 영역을 화면에 보일 표로. 인서트와 소재는 하나가 한 줄이다."""

def doubtful_cells(row: dict) -> list[tuple[str, str]]:
    """규격에는 맞지만 잘못 적은 것 같은 칸 (볼 엔드밀의 코너 R)."""

def carry_over_extensions(new_rows: list[dict], old_rows: list[dict]) -> list[dict]:
    """
    CSV/XLSX 로 마스터를 교체할 때, 확장 영역을 가진 기존 공구(old_rows)를 새 행과 짝지어
    확장 영역을 새 spec_xml 로 옮긴다. 짝짓기 규칙은 tool_assignment 의 재연결과 같다:
    MATCH_COLUMNS 제원이 같은 새 행이 정확히 하나 -> 승계 / 여럿이면 tool_code 까지 같은 한 행 -> 승계.
    기존 공구 여럿이 새 행 하나와 짝이 되면 tool_code 가 같은 쪽, 그다음은 확장 영역이 있는 쪽이 잇는다.
    사람이 정한 tool_domain 과, 분류가 없는 재고의 태그 이름도 함께 옮긴다.
    new_rows 의 XML 칸을 그 자리에서 고치고, 짝을 찾지 못한 기존 공구 목록(유실 대상)을 돌려준다.
    """

def planned_tool(planned_tool_spec: str | None) -> dict | None:
    """workingstep.planned_tool_spec(<tool_reference> 조각)에 적힌 계획 공구의 칸. 공구 태그가 없으면 None.
    matches_plan 이 쓴다 (3.5)."""

def export_blank_template_xml(name: str | None) -> bytes:
    """공구 종류 하나의 빈 XML 템플릿 바이트 (docs/schemas/templates/ 의 파일 그대로).
    name 은 iso14649_class 나 태그 이름, None 이면 unknown_tool. 정해 둔 이름이 아니면 ValueError."""

def export_tool_catalog_xml(rows: list[dict]) -> bytes:
    """공구 목록 전체를 UTF-8 <tool_catalog> XML 바이트로 직렬화."""
```

#### 보안 및 안전장치 (필수)

- **전 경로 외부 엔티티 차단**: 모든 XML을 `backend/xml_safe.py`로 읽는다(원칙 1). `huge_tree=False`는 libxml2의 기본 크기 제한을 유지한다는 뜻이며, 그와 별개로 **파일 크기 상한(공구 마스터 5MB, 공정계획 15MB — `LONGBLOB` 이중화 상한과 동일)**을 파싱 전에 `read_limited()`로 검사한다.
- **불량 문자열은 거부한다**: `<cutter_diameter>None</cutter_diameter>`나 빈 숫자 태그는 XSD 검증에서 오류로 잡고 **DB 변경 0건**으로 끝낸다. `NULL`로 바꿔 통과시키지 않는다(P1.3-3).
- **값이 하나도 없는 공구는 거부한다**: `<unknown_tool/>`처럼 21개 열이 모두 빈 공구는 XSD를 통과한다(아는 값이 없는 재고도 태그는 유효하다). 그대로 적재하면 CSV로 내보낼 때 빈 줄이 되고, 그 CSV를 다시 올리면 행이 조용히 사라진다(CSV 파서는 빈 줄을 건너뛴다). CSV에서도 `tool_id` 같은 칸에만 값이 있는 행은 같은 이유로 거부한다.
- **XML에 적을 수 없는 제어 문자는 거부한다**: XML 1.0은 탭·줄바꿈을 뺀 제어 문자(U+0000~U+001F)를 허용하지 않고, `lxml`은 이런 글자를 넣으면 `ValueError`를 낸다. 그런데 V3.3.5까지의 CSV 검사는 이 글자가 든 메모를 받았다(실측). 워드나 엑셀에서 붙여 넣은 줄바꿈(`U+000B`)이 흔한 출처다.
  - CSV/XLSX 검사에 이 규칙을 더했다. 적재 전에 행 번호와 열 이름으로 알린다.
  - 이미 DB에 들어 있는 행은 `backfill_spec_xml()`이 그 행만 건너뛰고 T번호·형번과 함께 켤 때마다 알린다.
- **정수 칸의 `INF`**: V3.3.5까지는 안내가 `cannot convert Infinity to integer`뿐이라 어느 행인지 알 수 없었다. 이제 다른 오류처럼 행과 열을 알린다.
- **확장 영역 보존 (XML 업로드)**: XML로 수정·재업로드할 때는 파일에 적힌 확장 영역(`EXTENSION_TAGS`)을 그대로 `spec_xml`에 옮긴다. 파일에서 확장 영역을 지웠으면 DB에서도 지워진다(XML은 확장 영역의 정본이므로 사람의 편집을 그대로 따른다).
- **확장 영역 승계 (CSV/XLSX 업로드)**:
  - CSV에는 확장 영역을 적을 칸이 없다. 1차 개정판처럼 "DB에 확장 노드가 하나라도 있으면 CSV 교체를 거부"하면, 인서트 정보를 한 번 넣은 뒤로는 재고 수량 하나 고치는 CSV 업로드도 매번 막힌다 — 현장의 주 작업 흐름(CSV/XLSX 편집)이 사실상 닫힌다.
  - 그래서 `carry_over_extensions()`로 **같은 공구로 식별되는 새 행에 확장 영역을 옮겨 붙인다.** 식별 규칙은 `relink_job_tool_assignments()`와 같다(`MATCH_COLUMNS` 제원 일치 → 동률이면 `tool_code`).
  - 짝을 찾지 못한 기존 공구가 있을 때만(그 공구를 CSV에서 지웠거나, 제원을 고쳤거나, 제원이 같은 공구가 여럿이라 가릴 수 없을 때) **교체를 거부**하고 유실 대상 목록을 돌려준다. 대시보드에서 명시적 확인(`allow_drop_extensions=True`)을 켠 경우에만 진행한다. 감시 폴더 자동 수집에서는 교체를 건너뛰고 경고만 남긴다.

### 3.4 `backend/tool_inserter.py`와 수집기의 규칙

1. **공구 마스터 판별 — 이름 힌트는 그대로 두고 위치 조건을 추가한다**:
   - `is_tool_master_file(file_name)` ([tool_inserter.py](../backend/tool_inserter.py))는 시그니처와 이름 힌트(`_TOOL_MASTER_NAME_HINTS`)를 유지하고 확장자만 `(".csv", ".xlsx", ".xml")`로 넓혔다. **힌트에 `"tool_catalog"`를 추가하지 않는다.** 추가하면 `docs/schemas/examples/tool_catalog_milling_sample.xml` 같은 예제를 감시 폴더에 복사하는 순간 운영 공구 마스터가 예제 몇 건으로 통째로 교체된다.
   - **루트 위치 조건 (`data_insert_recognization.py`의 `handle_file()`)**: 파일의 부모 폴더가 감시 폴더 루트와 같을 때만 `sync_from_watch_folder()`로 넘긴다. 하위 폴더에서 이름이 걸린 파일은 **아무 처리도 하지 않고 경고만 남긴다**(일반 분류 흐름으로 보내면 `.csv`가 다른 종류의 데이터로 오인될 수 있다). Windows 경로라 대소문자는 가리지 않는다.
   - 루트의 `.xml`은 이름 힌트가 맞더라도 `wait_for_file_ready()` 뒤 `xml_safe.peek_root_tag()`로 루트 태그가 `tool_catalog`인지 확인한 뒤에만 반영한다. 이름 힌트 없이 루트에 놓인 `.xml`은 루트 태그가 `tool_catalog`여도 **반영하지 않는다** — CSV와 같은 규칙(이름으로 의도를 밝힌 파일만)을 유지한다.
   - **켤 때 루트에 `.xml`과 `.csv`·`.xlsx`가 함께 있으면 XML만 넘긴다**(`files_at_startup()`). 이름순으로는 CSV가 먼저라, 둘 다 넘기면 CSV를 반영하면서 보관본이 새로 쓰이고 뒤따르는 XML은 '보관본보다 오래된 파일'로 버려진다. 실행 중에 새로 놓은 파일은 종류와 관계없이 본다.
   - 저장이 덜 끝난 파일은 처리한 것으로 표시하지 않는다. 표시하면 저장이 끝난 뒤에도 다시 보지 않는다.
   - 기존 `test_tool_master_parse.py`의 단정은 그대로 통과한다.
2. `parse_tool_master(file_path)` 및 **`TOOL_COLUMNS` 처리**:
   - `.xml`이면 `tool_xml.parse_tool_catalog_xml(file_path)` 호출.
   - `.csv`/`.xlsx`이면 기존 검증·파싱 수행 후 각 행에 대해 `tool_domain_of()`로 `tool_domain`을, `tool_xml.spec_xml_columns(row)`로 `spec_xml`, `spec_xml_version`, `spec_xml_sha256`을 자동 채움 (두 함수 모두 P2에서 만들었다).
   - 어느 쪽이든 각 행 dict는 `TOOL_DB_COLUMNS`(P2.3 ①)의 키를 모두 갖는다.
   - `replace_tool_master()`의 `INSERT`는 `TOOL_DB_COLUMNS`를 쓴다. `TOOL_COLUMNS`를 쓰면 신규 4개 컬럼이 빠져 `spec_xml`은 `NULL`, `tool_domain`은 전부 `DEFAULT 'UNKNOWN'`이 된다(같은 함수 주석이 경고하는 "열을 빼면 DB가 DEFAULT로 채운다" 그대로다).
   - 그 밖에 `TOOL_COLUMNS`를 쓰는 곳 — CSV 헤더 검증, `rows_to_csv()`, `export_tool_master_csv()`, `tool_assignment.SNAPSHOT_COLUMNS`/`MATCH_COLUMNS` — 은 **바꾸지 않는다.** CSV 형식과 스냅샷 형식은 21개 열 그대로다.
   - **새 검사 규칙**: 클래스의 XSD에 없는 칸에 값이 있는 행(예: `TWIST_DRILL`인데 `corner_radius`가 채워진 행)은 CSV/XLSX에서도 거부한다. 지금까지는 받던 입력이므로 릴리즈 노트에 적는다(현재 CSV 50행에는 해당 없음).
3. `parse_and_insert_tools(file_path, allow_drop_extensions=False)`:
   - 기존 단일 트랜잭션 교체(`DELETE` → `INSERT` → `relink_workingsteps` → `relink_job_tool_assignments` → `resequence`) 흐름을 유지한다. CSV/XLSX 입력이면 `replace_tool_master()`가 `DELETE` 전에 기존 행을 잠가 읽고 `carry_over_extensions()`를 적용하며, 유실 대상이 있으면 3.3의 규칙대로 거부한다. XML 입력이면 승계하지 않는다(`keep_extensions=False`). 파일에서 지운 것은 DB에서도 지워져야 하기 때문이다.
   - 결과(`ImportResult`)는 거부한 까닭(`problems`) 말고도 사라질 확장 영역의 공구(`lost`)와, 반영은 했지만 다시 볼 칸(`doubts`)을 준다.
   - **보관소 정본 규칙**: `archive_tool_master()`는 교체할 때마다 **`공구 마스터.xml`(정본)과 `공구 마스터.csv`(파생본)를 둘 다** 임시 파일 → `os.replace`로 저장한다. **XML을 먼저 쓰고, 쓰지 못하면 CSV도 그대로 둔다.** CSV만 새것이면 복원할 때 옛 공구 마스터가 돌아온다. CSV가 엑셀에서 열려 있어 못 바꾼 경우에는 XML만 새로 남고 경고가 나온다. CSV는 사람이 열어 보거나 이전 판(V3.3.5 이하)으로 되돌릴 때 쓴다. 인스톨러의 초기 공구 시드는 지금처럼 CSV를 쓴다(`installer/seed/공구 마스터.csv`. 빌드할 때 DB에서 내보내고, 못 하면 `docs/tool_iso14649.csv`).
   - **보관소에 `공구 마스터.xml`이 없으면 만든다**(`ensure_vault_tool_master_xml()`). 수집기가 감시 폴더를 훑기 전과 인스톨러의 `schema` 단계에서 부른다. P2까지의 판에서 올라온 PC에는 CSV만 있다. 보관본 CSV가 DB와 같으면 DB에서, 다르면(공구를 비웠거나 DB를 직접 고쳤거나) 그 CSV에서 만든다. 이때 **수정 시각은 함께 있는 `공구 마스터.csv`의 것을 그대로 준다**(`os.utime`). 지금 시각으로 만들면, 감시 폴더에서 기다리던 공구 마스터 파일을 아래 4의 시각 비교가 '보관본보다 오래된 파일'로 보고 버린다.
   - 보관소에서 원본을 복원할 때는 **`.xml`만 복원**한다(`restore_from_vault.py`. XML이 없는 옛 보관소는 CSV를 복원한다). 두 파일을 다 감시 폴더에 놓으면 처리 순서에 따라 CSV가 먼저 반영되면서 보관본이 새로 쓰이고, 뒤따르는 XML이 "보관본보다 오래된 파일"로 거부되어 확장 영역을 잃는다.
4. **`sync_from_watch_folder()` 변경 감지 보강** ([tool_inserter.py](../backend/tool_inserter.py)):
   - `rows_to_csv(rows) == export_tool_master_csv()` 비교만으로는 21개 열만 보므로 **확장 영역만 바뀐 XML 변경을 놓친다.**
   - **XML 파일**: 기존 CSV 비교 **그리고** `[r["spec_xml_sha256"] for r in rows] == [DB의 spec_xml_sha256, ORDER BY tool_id]`가 모두 같을 때만 "이미 반영됨"으로 건너뛴다.
   - **CSV/XLSX 파일**: 기존 CSV 비교 그대로 둔다. CSV에는 확장 영역 정보가 없으므로 21개 열이 같으면 바꿀 것이 없다(여기에 해시 비교를 넣으면 확장 영역이 있는 DB에서 같은 CSV가 매 기동마다 "다름"으로 판정된다).
   - mtime 비교는 정본 보관본(`공구 마스터.xml`, 없으면 `공구 마스터.csv`)을 기준으로 수행한다.
5. `export_tool_master_xml(natural_order=False)`:
   - **기본값은 `ORDER BY tool_id`(업로드 행 순서 보존)**로 두어 `CSV → DB → XML → DB → CSV` 왕복 시 행 순서와 `verify_tool_csv.py` [10]의 바이트 동일성 검사가 깨지지 않게 한다.
   - 화면 표시나 외부 조회용 자연 정렬(T번호 순 → 미장착, `backend/natural_sort.py`)은 `natural_order=True` 옵션으로 분리 제공한다.
   - 각 공구 요소는 저장된 `spec_xml`을 그대로 이어 붙인다(다시 직렬화하지 않는다). `spec_xml`이 `NULL`인 행이 있으면(백필 실패) 그 자리에서 직렬화해 내보내고 경고를 남긴다.
6. `backfill_spec_xml()` (P2에서 만든 함수, 규칙은 P2.4):
   - `spec_xml`이 빈 행뿐 아니라 **제원과 XML이 어긋난 행도 다시 적는다.** 대시보드 `DB 테이블`의 편집 모드나 SQL로 공구 제원을 고치면 `spec_xml`은 옛 값으로 남는데, 내보내기·스냅샷·해시 비교가 모두 이 값을 쓴다.
   - 공구마다 지금 제원으로 XML을 새로 만들어 저장된 것과 비교한다. 확장 영역은 저장된 XML에서 옮긴다. 분류가 바뀌었는데 도메인은 XML에 적힌 그대로면 도메인도 새 분류로 정한다. XML과 다르면 사람이 정한 값이므로 둔다.
   - 새로 적을 수 없는 제원으로 바뀐 행은 옛 XML을 남기지 않고 비운다. 틀린 XML보다 빈 칸이 낫다. 인서트·홀더 정보가 함께 지워졌으면 이름을 알리고 보관소의 `공구 마스터.xml`을 안내한다.
7. `add_tool(row)` (6차 개정, 대시보드 `공구 추가`):
   - 공구 하나를 맨 뒤에 `INSERT`하고 보관소의 두 파일을 다시 쓴다. 나머지 공구는 `tool_id`와 수정 시각까지 그대로다.
   - 같은 T번호가 있거나, T번호 없이 모든 칸이 똑같은 재고가 있으면 거부한다. 행을 잠그고 보므로 단추를 두 번 누르거나 두 사람이 동시에 눌러도 하나만 들어간다.
   - 연결할 공구가 없던 워킹스텝과 Job 지정만 새 공구와 맞는지 본다(`relink_*(only_unlinked=True)`). 전부 다시 이으면, 제원이 같은 공구가 둘이 되는 순간 이미 이어진 지정이 끊길 수 있다.

### 3.5 `backend/tool_assignment.py`의 규칙

- `save_assignments()`는 공구를 지정할 때 `tool_spec_xml`을 함께 저장한다. 스키마 보정이 컬럼을 붙이지 못한 DB에서는 XML만 빼고 지금처럼 동작한다. `SNAPSHOT_COLUMNS`·`MATCH_COLUMNS`·`tool_snapshot` JSON 형식은 바꾸지 않는다 — 기존 지정 기록과 비교가 이어져야 한다.
- 마스터 교체 시 재연결(`relink_job_tool_assignments()`)은 기존 규칙을 유지하고 **동률 해소 한 단계만 사이에 넣었다**:
  1. `MATCH_COLUMNS` 제원이 같은 공구가 정확히 하나 → 연결 (기존)
  2. 여럿이고 그 지정에 `tool_spec_xml`이 있으면 → `tool_xml.identity_hash()`가 같은 후보로 좁힌다. 좁힌 결과가 0건이면 좁히지 않은 후보로 되돌린다 **(신규)**
  3. 아직 여럿이면 → `tool_code`까지 같은 한 행일 때만 연결 (기존)
  - `spec_xml_sha256`은 동률 해소에 쓰지 않는다. 재고 수량이나 메모만 바뀌어도 값이 달라져, 지정 시점 스냅샷과 현재 마스터가 같은 공구인데도 어긋난다. `identity_hash()`는 `<tool_code>`·`<shopfloor>`를 빼고 계산하므로 이 문제가 없고, 같은 바디에 다른 인서트를 끼운 두 공구는 구분한다.
  - `tool_spec_xml`이 없는 기존 지정(이번 변경 전에 저장된 행)은 2단계를 건너뛰어 지금과 똑같이 동작한다.
- `job_tool_rows()` 반환 항목에 `plan_source == 'STEPNC_XML'`일 때의 계획 공구(`workingstep.planned_tool_spec`) 대 실사용 공구 비교 결과(`matches_plan`: `True` | `False` | `None`, `plan_mismatch_reason`)를 넣는다.
  - 비교 항목은 **`iso14649_class`(= 요소 태그), `cutter_diameter`, `number_of_teeth`, `corner_radius`** 네 가지로 고정한다. **어느 한쪽이라도 모르는 항목은 비교하지 않고**, 숫자는 CSV 표기로 맞춰 비교한다(`12.000` = `12`). 비교할 항목이 하나도 없으면 `None`이다. 한 T번호에 서로 다른 계획 공구가 적혀 있으면 하나라도 다를 때 `False`다.
  - `planned_tool_spec`에 공구 요소가 없으면(`tool_num`만 있는 계획) `None`.
  - `workingstep.tool_id`는 T번호로만 연결하므로(P4.4 C), "계획에는 Ø12 엔드밀인데 그 포트에 Ø10이 꽂혀 있다"는 사실은 `tool_id`가 아니라 이 `matches_plan = False`로 드러난다.

### 3.6 P3 검증 체크리스트

괄호 안은 확인한 시험이다. `[n]`은 `verify_tool_master_xml.py`(실제 MySQL)의 항목 번호이고, 파일 이름만 적은 것은 단위 시험이다.

- [x] 현재 DB의 50개 공구를 `export_tool_master_xml()`(`ORDER BY tool_id`)로 내보낸 뒤 XSD 검증 통과 ([1])
- [x] 내보낸 XML을 `parse_and_insert_tools()`로 다시 넣었을 때 50건 전부 적재, `export_tool_master_csv()` 결과가 원본 `docs/tool_iso14649.csv`와 **바이트 동일**, `workingstep`/`job_tool_assignment` 재연결 일치 ([1], `test_tool_master_xml.py`)
- [x] XML에서 `<cutting_components>`만 수정해 감시 폴더에 투입했을 때 `sync_from_watch_folder()`가 변경을 감지·반영 ([2])
- [x] DB에 확장 노드가 있는 상태에서 **재고 수량만 고친 CSV**를 올리면 교체가 진행되고, 확장 노드가 같은 공구에 그대로 남음 ([3])
- [x] 확장 노드를 가진 공구를 CSV에서 지우거나 제원을 고쳐 올리면 `allow_drop_extensions=False`일 때 **DB 변경 0건** + 유실 대상 목록 반환 ([3])
- [x] 잘못된 XML(태그 미닫힘, 허용되지 않은 `iso14649_class`, 장착 공구 `cutter_diameter` 누락, 중복 `T06`, 외부 엔티티 페이로드, `<cutter_diameter>None</cutter_diameter>`) 입력 시 **DB 변경 0건** + 줄 번호 포함 오류 보고 ([4], `test_tool_xml.py`)
- [x] 같은 공구 목록을 들여쓴 XML·한 줄 XML·`12.000`/`12` 표기 혼용 XML로 각각 넣었을 때 `spec_xml_sha256`이 전부 같고, 두 번째부터는 `sync_from_watch_folder()`가 "이미 반영됨"으로 건너뜀 (`test_tool_xml.py`, `test_tool_master_xml.py`)
- [x] `{Project}/{Part}/{JobID}/XML/공구 마스터.xml`·`…/NC/공구 마스터.csv`를 놓아도 `tool` 테이블 변경 0건 (`test_tool_master_xml.py`, 실제 수집기)
- [x] `docs/schemas/examples/tool_catalog_milling_sample.xml`을 감시 폴더 루트에 그대로 복사해도 `tool` 테이블 변경 0건 (`test_tool_master_xml.py`, 실제 수집기)
- [x] `TOOL_COLUMNS` 길이 21, `rows_to_csv()` 헤더가 기존과 바이트 동일, 공구 마스터를 올린 직후(서비스를 다시 켜지 않고) `spec_xml`이 채워지고 `tool_domain`이 P2.4 규칙대로 들어감 (`test_tool_xml.py`, `test_tool_master_xml.py`)
- [x] `DB 테이블` 화면이나 SQL로 `cutter_diameter`만 고친 공구가 다음 기동 때 새 제원의 `spec_xml`을 갖고, 확장 노드는 그대로 남음 ([5])
- [x] 보관소에 CSV만 있는 PC에서 처음 켜면 `공구 마스터.xml`이 생기고, 감시 폴더에서 기다리던 더 새로운 공구 마스터 파일은 그대로 반영됨 (`test_tool_master_xml.py`)
- [x] 루트가 `<endmill>`인 파일, 값이 하나도 없는 공구, 메모에 `U+000B`가 든 CSV는 **DB 변경 0건**으로 거부되고 원인이 안내됨 ([4], `test_tool_master_xml.py`)
- [x] `test_iso14649_tool_schema.py`의 읽는 함수를 `tool_xml.py`의 실제 함수로 바꿔도 전부 통과
- [x] 프로브 왕복: `hand_of_cut` 빈칸인 미장착 프로브 행이 `CSV → XML → CSV`에서 빈칸으로 유지됨 (`test_tool_xml.py`)
- [x] 기존 `test_tool_master_parse.py`·`test_tool_assignment.py`·`verify_tool_csv.py`를 한 줄도 고치지 않고 통과

### 3.7 P3 구현 결과 (2026-12-24)

**실험실 DB에 적용한 것**: 백업(`backups/before_iso14649_xml_columns_20261224_152531.sql`)을 임시 서버에 되살려 원본과 같은 것을 확인한 뒤, 새 컬럼 26개를 붙이고 공구 50건의 XML을 채웠다(밀링 47, 선반 1, 미상 2). 기존 칸은 백업과 모두 같고, 다시 실행하면 바꿀 것이 없다. P3의 시험은 이 DB를 옮긴 임시 MySQL 8.0.46에서 했다. 실험실의 보관소에는 아직 손대지 않았다. `공구 마스터.xml`은 수집기를 처음 켤 때 생긴다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 공구 50건 왕복 | 실험실 DB의 공구와 `docs/tool_iso14649.csv`를 각각 CSV → DB → XML → DB → CSV로 | 바이트까지 같음. 워킹스텝 34개와 시험용으로 만든 Job 지정 4건이 같은 공구에 이어짐 |
| 실제 수집기 | 배포용 파이썬으로 수집기를 띄우고 파일을 넣어 봄 | 하위 폴더의 공구 마스터와 예제 카탈로그는 무시, 루트의 XML은 반영, 홀더를 잃는 CSV는 거부 |
| 공구를 비운 뒤 보관소에서 복원 | 같은 수집기로 | XML만 되돌아오고, 공구 50건과 홀더 정보, 이력 연결이 살아남 |
| 동시에 바꾸기 | 채우는 도중 다른 연결에서 공구를 고침 | 기다렸다가 처리됨. 옛 제원의 XML이 붙지 않음 |
| REST API | 같은 자료로 V3.3.5 코드와 19개 요청 비교 | 기존 키와 값이 같고 `/jobs/{id}/tools`·`/jobs/{id}/full`에 `matches_plan`·`plan_mismatch_reason`만 늘어남 |
| 장비 XML 읽기 | DB와 폴더에 있는 `<WorkModel>` 등 실제 파일을 옛 파서와 새 파서로 읽어 비교 | 같음 |
| 인스톨러 | 동봉 파이썬 사본에 `lxml`을 넣고 새 설치와 V3.3.4 업그레이드의 `schema`·`verify` 단계 실행 | 통과. 컬럼 26개, XML 50건, 보관소의 `공구 마스터.xml`(수정 시각은 CSV와 같음) |
| 시험이 규칙을 놓치지 않는지 | 코드를 한 군데씩 틀리게 고친 사본 70개로 시험 실행 | 모두 잡음(69개는 단위 시험, MySQL에서만 드러나는 1개는 `verify_tool_master_xml.py`) |

- **시험 실행**: `python -m pytest backend/tests/test_tool_master_xml.py backend/tests/test_tool_xml.py backend/tests/test_xml_safe.py backend/tests/test_iso14649_tool_schema.py -q` (DB를 쓰지 않는다)
- **실제 MySQL 시험**: `python backend/tests/verify_tool_master_xml.py`. `.env`의 서버에 시험용 DB `orcus_tool_xml_selftest`를 만들었다 지운다. 원래 DB는 읽기만 한다.
- **화면**: XML을 올리고 내려받는 버튼과 확장 영역을 버리겠다는 확인란은 6차 개정에서 만들었다(6.3). 계획 공구가 다르다는 표시(`matches_plan`)는 9차 개정에서 `데이터 삽입`과 Job 화면에 넣었다(P6.2-2).
- **실험실 DB의 메모**: 지금 실험실 DB의 공구 50건은 `memo`가 모두 비어 있고 `docs/tool_iso14649.csv`에는 적혀 있다. 백업에서도 비어 있어 이번 작업과는 관계없다. 그래서 `verify_tool_csv.py`를 실험실 DB에서 돌리면 [10]의 "CSV와 바이트까지 같음" 한 항목만 실패한다.

---

## P4. 밀링 Workplan · Workingstep STEP-NC XML 파서 및 역직렬화기

### 4.1 목표 및 완료 기준 (DoD)

- 밀링 STEP-NC 공정계획 XML(`<step_nc_plan process_type="milling">`)을 파싱하여 `Part` → `Workplan` → `Workingstep` 및 `WorkplanFileArchive`에 원자적으로 적재한다.
- 기존 장비 XML(`<WorkModel>`)과 STEP-NC 공정계획 XML을 **자동 판별하여 충돌 없이 분기**한다.
- 기존 NC 기반으로 파싱된 밀링 `Workplan`을 표준 `<step_nc_plan>` XML로 **역직렬화(Export)**할 수 있다.
- STEP-NC XML 기반 Workplan이 후속 NC 도착이나 `resync_workingsteps.py`에 의해 덮어씌워지지 않도록 보호한다.
- STEPNC Workplan의 `nc_hash`는 생성 후 변하지 않고, Job이 0건이어도 삭제되지 않는다.
- Job ↔ 계획 연결 결과가 **파일 도착 순서와 무관**하다(계획 XML·NC·TDMS·장비 XML을 어떤 순서로 처리해도 최종 DB 상태가 같다). 보관소에서 원본을 복원해 다시 수집해도 같은 상태가 재현된다.

### 4.2 신규 및 수정 파일 목록

1. **[신규] `backend/parsers/stepnc_xml_parser.py`** — 아래 함수를 다른 코드가 쓴다.

   | 함수 | 하는 일 |
   | :--- | :--- |
   | `detect_xml_kind(source)` | XML 종류 판별(4.3) |
   | `read_plan(source)` | 검사하고 읽어 `StepNcPlan`으로 준다. **DB를 보지 않는다.** 선등록 미리보기(P6.2-2)가 이것을 쓴다 |
   | `load_plan(file_path, job_id=, project_code=, part_name=, db=)` | DB에 넣고 `PlanResult`(`created`·`existing`·`replaced`, 연결 여부, 경고)를 준다. 받을 수 없으면 `StepNcPlanError` |
   | `parse_stepnc_xml(...)` | 수집기용. `load_plan()`을 부르고 결과나 오류를 콘솔에 적는다 |
   | `export_workplan_to_stepnc_xml(db, workplan_id)` | Workplan → XML(4.6) |
2. **[수정] `backend/parsers/xml_parser.py`**:
   - 안전 파서(`read_machine_xml()`)로는 P3에서 바꿨다.
   - 초입에서 `detect_xml_kind()`를 호출해 `STEPNC_PLAN`이면 `stepnc_xml_parser`로 위임, `WorkModel`이면 기존 로직 유지.
   - **`TOOL_MASTER` 감지 시 자동 적재 금지**: `{JobID}/XML/`에 실수로 들어온 공구 마스터 XML이 전체 `tool` 테이블을 `DELETE → INSERT` 교체하는 사고를 막기 위해, 경고만 남기고 건너뛴다. 이때 Job도 만들지 않는다.
   - **보호 계획에 연결된 Job은 옮기지 않는다**: `<WorkModel>` 처리(`_upsert_workplan()`)는 장비 XML의 프로그램 정보로 Workplan을 찾아 Job을 그쪽으로 옮기고, Job이 떠난 Workplan을 `discard_orphan_workplan()`에 넘긴다. `is_protected_plan(job.workplan)`이면 이 이동을 건너뛰고, `<WorkModel>`은 그 Job의 실행 요약 빈칸만 채운다.
3. **[수정] `backend/job_manager.py`**:
   - **`is_protected_plan(wp)` 신규**: `wp is not None and wp.plan_source == 'STEPNC_XML'`. 보호 판정의 단일 출처(원칙 2). `nc_hash LIKE 'XML:%'` 같은 다른 표현을 코드 어디에도 쓰지 않는다.
   - `adopt_workplan_identity()`: 첫머리에서 보호 계획이면 **아무것도 바꾸지 않고 그 Workplan을 그대로 돌려준다**(신원 변경·쌍둥이 병합·삭제 없음). 1차 개정판의 `NOHASH → XML: → NC MD5` 승격 로직은 넣지 않는다.
   - `discard_orphan_workplan()`: 보호 계획이면 Job이 0건이어도 삭제하지 않는다.
   - **`bind_job_to_stepnc_plan(db, job, workplan)` 신규** — Job을 STEPNC 계획에 연결하는 **유일한** 함수:
     1. `job.workplan_id`를 계획으로 바꾼다(이미 같으면 아무것도 하지 않는다).
     2. Job이 떠난 예전 Workplan은 기존 규칙대로 `discard_orphan_workplan()`에 넘긴다(임시 `NOHASH` Workplan, Job이 없어진 NC Workplan 정리).
     3. 그 Job 폴더 `NC/`에 파일이 이미 있고 계획 아카이브 `nc_*`가 비어 있으면 그 NC를 첨부한다. NC가 계획 XML보다 먼저 처리된 경우에도 최종 상태가 같아지게 하는 단계다.
     4. 이미 판별해 둔 가공 구간(`machining_window`)에 계획의 프로그램 이름과 비교 결과를 더한다. TDMS를 다시 변환하지 않는다.
   - 옛 Workplan을 지우기 전에 그 `jobs` 목록을 세션에서 비운다. 이 관계는 `delete-orphan`이라, 방금 옮긴 Job이 목록에 남아 있으면 Job까지 함께 지워진다.
   - `attach_job_nc(db, job)`: NC를 빈 칸에만 붙이는 한 함수. 연결할 때와 NC가 도착했을 때(4)가 함께 쓴다. `NC/`에 파일이 여럿이면 계획의 프로그램 이름이 든 파일을 고른다(프로브 매크로를 붙이지 않게).
   - `resync_part_workingsteps()`: 보호 계획은 건너뛴다. 반환값(다시 맞춘 수)은 그대로 두고, 그대로 둔 계획의 수는 `count_stepnc_plans(db, part)`로 센다.
4. **[수정] `backend/parsers/nc_parser.py`**:
   - `sync_workplan_nc_cutting_conditions()`: 보호 계획이면 워킹스텝을 건드리지 않고 `False` 반환.
   - `parse_nc()` — Job이 보호 계획에 연결돼 있을 때:
     - **신원 단계(`link_job_nc()`)를 건너뛴다.** `nc_hash`를 바꾸지 않고 NC Workplan을 새로 만들지도 않는다. 1차 개정판의 `startswith("XML:")` 조건 확장은 **넣지 않는다.**
     - **아카이브 저장**: NC Workplan은 새 NC로 덮어쓴다. 보호 계획에서는 `nc_file_content`가 비어 있을 때만 채운다. 이미 다른 내용의 NC가 있으면(SHA-256 불일치) 덮어쓰지 않고 경고를 남긴다 — 한 계획을 여러 Job이 공유하므로, 뒤에 온 Job의 NC가 계획의 첨부 NC를 바꿔 버리면 안 된다.
     - 워킹스텝 재구성(`_apply_nc_steps`)은 하지 않는다.
     - 보호 계획이 아닌 Workplan의 동작은 한 줄도 바꾸지 않는다.
5. **[수정] `backend/tdms_visualizer.py`**:
   - `_adopt_tdms_program()`: 보호 계획이면 `program_code`를 바꾸지 않고 다른 Workplan으로 Job을 옮기지도 않는다. 표기 차이는 경고로만 남긴다.
   - **`find_nc_source()`**: **그 Job 폴더의 NC를 먼저** 쓴다(없으면 보관소의 같은 폴더, 그다음 아카이브). P4에서는 보호 계획만 이렇게 했고, 그 뒤 NC Workplan에도 같은 순서를 쓴다. 계획 아카이브의 NC는 여러 Job 중 처음 온 하나일 뿐이므로, 각 Job은 자기가 실제로 돌린 NC로 TDMS 블록 정렬을 해야 한다.
   - 판별에 쓴 NC의 SHA-256을 `machining_window["nc_sha256"]`에 적는다. 자기 NC가 아직 없어 계획에 붙은 NC로 판별한 Job은, 자기 NC가 오면 이 값이 달라 **한 번만** 다시 판별한다.
6. **[수정] `backend/resync_workingsteps.py`** — `STEPNC_XML = "stepnc_xml"` 판정 상태 추가 (`is_protected_plan()`인 Workplan 건너뛰기)
7. **[수정] `backend/clean_dummy_data.py`** — `tools/run_system.py`가 기동할 때마다 실행한다. 정리 대상을 프로그램 이름으로도 고르므로, 이름이 `Unknown`이나 `UNKNOWN_WORKPLAN_…`인 계획이 Job 없이 있으면 지워질 수 있었다. `is_protected_plan()`이면 건너뛴다.
8. **[수정] `backend/job_layout.py`, `backend/data_insert_recognization.py`, `backend/migrate_job_folder_layout.py`** — 부품 폴더의 `STEPNC_Plans/`를 Job으로 읽지 않고 계획으로 넣는다(P5.2-3에서 앞당김). 폴더 이름의 대소문자는 가리지 않는다. XML이 아닌 파일은 안내만 남긴다. 수집 설정에서 XML 파서를 끄면 계획도 받지 않는다.
9. **[수정] `installer/setup_target.py`** — 설치 확인에서 예전 규칙으로 나눈 워킹스텝을 셀 때 계획을 뺀다.
10. **[수정] 화면** — `job_workspace.py`는 계획의 프로그램이 실제로 깎은 프로그램과 다르면 그 사실을 알린다. `data_upload.py`는 소재 크기를 바꾼 뒤 그대로 둔 계획의 수를 알린다.

### 4.3 XML 종류 자동 판별 규칙 (`detect_xml_kind`)

```python
def detect_xml_kind(file_path_or_bytes) -> str:
    """
    반환값:
      - 'EQUIPMENT_LEGACY' : 루트 태그 == 'WorkModel' (기존 장비 실행 메타 XML)
      - 'TOOL_MASTER'      : 루트 태그 == 'tool_catalog' 또는 tool_xml.TAG_TO_TOOL_CLASS 키(단일 공구 태그)
      - 'STEPNC_PLAN'      : 루트 태그 == 'step_nc_plan'
      - 'STEPNC_FOREIGN'   : 루트 태그는 다르지만 자식에 ('workpiece', 'operations', 'work_plans')
                             3요소가 모두 있음 (외부 CAPP 의 <TOOLPATH_RIGHT> 같은 커스텀 루트).
                             적재하지 않고 "루트 태그를 step_nc_plan 으로 맞춰 달라" 는 안내만 남긴다
      - 'UNKNOWN'          : 그 외
    """
```

- **`STEPNC_FOREIGN`을 따로 둔 이유**: 1차 개정판은 커스텀 루트도 `STEPNC_PLAN`으로 판별했지만, XSD는 루트를 `step_nc_plan`으로 고정하므로(P1.3-2) 그런 파일은 판별 직후 XSD에서 반드시 실패한다. "인식한다"와 "거부한다"가 한 흐름에 같이 있으면 사용자는 XSD 오류 수십 줄을 받는다. 판별 단계에서 원인 한 줄로 알리는 편이 낫다. 커스텀 루트 수용은 선반 확장(부록 A-3) 때 어댑터로 다룬다.
- **계획 XML 처리 순서** (`stepnc_xml_parser.load_plan()`):
  1. `xml_safe.read_limited()`로 크기 상한 검사 → 원본 바이트 읽기 (이 바이트가 아카이브·`stepnc_xml_sha256`의 대상)
  2. `detect_xml_kind()` → `STEPNC_PLAN`이 아니면 종료
  3. `generated_from` 속성이 있으면 적재 거부(P4.6)
  4. `normalize_capp_literals()` (`"None"`·`"[]"` 요소 제거, P1.3-3) → XSD 검증 → 비즈니스 검증
     - XSD가 이미 보는 것: 참조 무결성(`feature_refs`·`operation_ref`), id·`order`·`feature_no` 중복, `<work_plan>` 1개, 값의 타입과 범위
     - 파이썬이 볼 것: `order`가 1부터 이어지는지, `tool_num`과 공구 요소의 `tool_code`가 같은 번호인지, `line_start ≤ line_end`와 `@min ≤ @max`(XSD 1.0은 값끼리 비교하지 못한다)
  5. `plan_xml_hash = canonical_sha256(원본)[:16]` — 어댑터가 고치기 **전** 원본으로 계산한다(같은 파일은 언제나 같은 신원)
  6. P4.5 표에 따라 Workplan 생성/재사용 → Workingstep 적재 → 아카이브 → (Job 폴더에서 왔으면) `bind_job_to_stepnc_plan()`
  - 2~4에서 실패하면 **DB 변경 0건**이다. 5~6은 한 트랜잭션이다. 처음 보는 Job 폴더라면 Job을 만드는 것만 따로 커밋된다(기존 `get_or_create_job()`의 동작).
  - **틀린 곳은 한국어로 알린다**: `89행 feed_rate: '710,0' 은 숫자가 아닙니다`처럼 줄 번호·태그·까닭을 적는다. 20곳까지 적고 나머지는 `외 n건`으로 줄인다. 값이 틀려서 끊긴 참조는 적지 않는다(원인만 알린다). XML 문법 자체가 틀린 파일은 `XML 문법이 틀렸습니다.` 뒤에 줄 번호와 파서의 영어 문장을 그대로 붙인다.
  - **같은 계획을 두 곳에서 동시에 넣으면** 늦은 쪽이 `uq_workplan_identity`에 걸린다. 한 번 다시 시도해 먼저 들어간 계획을 쓴다. 대시보드(P6.2-2)가 저장하는 동안 수집기도 같은 파일을 읽는다.

### 4.4 밀링 STEP-NC XML → DB 매핑 명세

#### A. `<workpiece>` → `Part`

| XML 경로 | DB 컬럼 (`part`) | 병합/충돌 규칙 |
| :--- | :--- | :--- |
| `project_code` (또는 폴더 경로) | `project_code` | 폴더 경로가 있으면 폴더 우선, 단독 업로드 시 XML 값 사용 |
| `part_name` (또는 폴더 경로) | `part_name` | 폴더 경로가 있으면 폴더 우선, 단독 업로드 시 XML `part_name` 또는 `its_id` |
| `its_material/material_identifier` | `material_code` | `canonical_material()` 정규화; 기존 부품에 이미 수기 입력된 소재가 있으면 보존(옵션 `overwrite=False`) |
| `its_material/standard_identifier` | `material_standard` | 비어 있을 때 채움. 계획의 소재가 부품에 적힌 소재와 다르면 채우지 않는다(다른 소재의 규격이다) |
| `its_boundary_geometry/@type` | `stock_shape` | 적지 않는다. v1의 XSD는 `block`만 받고, 열의 기본값이 `'block'`이다 (추후 선반 `'right_circular_cylinder'` → `'cylinder'`) |
| `its_boundary_geometry/{x,y,z}` | `stock_x`, `stock_y`, `stock_z` | **사람이 입력한 값이 우선.** 비어 있을 때만 채우고, 이미 값이 있는데 XML과 다르면 **덮어쓰지 않고** 두 값을 적은 경고를 프리뷰·로그에 남긴다(`stock_difference()`) |
| `its_boundary_geometry/stock_origin` | `stock_origin` | `'corner'` (기본) 또는 `'center'`. 소재 크기와 같은 우선 규칙 |
| `global_tolerance` | `global_tolerance` | `FLOAT` |

- **소재 크기를 채웠으면 `resync_part_workingsteps()`를 호출한다.** 소재 크기는 그 Part의 **NC Workplan** 워킹스텝 형상 분류(`feature_type`·`feature_geometry`)의 입력이다(V3.3.2: 소재 크기가 없으면 형상 분류를 기록하지 않는다). 계획 XML이 소재 크기를 처음 채웠는데 다시 계산하지 않으면, 같은 Part의 기존 NC Workplan은 형상 분류가 빈 채로 남는다. 채우는 경로는 대시보드와 같은 `job_manager.set_part_stock()`을 쓴다(STEPNC 계획 자신은 보호되어 건너뛰어진다).
- 실험실 표준 소재(121×101×28, `corner`)와 다른 값이 XML에 있으면 오타일 가능성이 높으므로, 선등록 프리뷰(P6.2-2)에서 소재 크기를 눈에 띄게 보여 준다.

#### B. `<work_plans>/<work_plan>` → `Workplan` & `WorkplanFileArchive`

| XML 경로 | DB 컬럼 | 비고 |
| :--- | :--- | :--- |
| `root/@process_type` | `workplan.process_type` | `'milling'`만 받는다. `'turning'`은 P8 전까지 XSD에서 거부한다 |
| *(고정)* | `workplan.plan_source` | `'STEPNC_XML'` |
| `program_code` (없으면 `its_id`) | `workplan.program_code` | NC 프로그램 식별자 (예: `O0911`) |
| `canonical_sha256(xml)[:16]` | `workplan.plan_xml_hash` | 동일 프로그램의 수정본 구분 (정규형 해시 16hex, 원칙 6) |
| *(생성)* | `workplan.nc_hash` | **항상** `f"XML:{plan_xml_hash}"`. 생성 후 바뀌지 않는다(NC가 와도 그대로) |
| `plan_name` | `workplan.setup_name` | 예: `SETUP_TOP` |
| `setup_number` | `workplan.setup_number` | 예: `1` |
| `version` | `workplan.plan_version` | 예: `v1.0` (표시용. 신원은 `plan_xml_hash`가 정한다 — 버전 문자열만 같고 내용이 다르면 다른 계획이다) |
| 원본 파일 경로 / 바이트 / 해시 | `workplan_file_archive.stepnc_xml_*` | 15MB 이하 `LONGBLOB` 이중화 + Vault 아카이빙. `stepnc_xml_sha256`은 **원본 바이트**의 SHA-256 64hex |
| `<work_plan>` 개수 | — | 정확히 1개. 둘 이상이면 XSD 검증에서 거부(P1.5) |

#### C. `<working_step>` + 참조 `<feature>` + 참조 `<operation>` → `Workingstep`

각 `<working_step>`의 `feature_refs/str`로 `<features>` 딕셔너리를 조회하고, `operation_ref`로 `<operations>` 딕셔너리를 조회하여 조립한다. **계획에 적힌 값이 먼저이고, 없을 때만 아래 순서로 구한다.** 이 표를 옮긴 함수가 `steps_from_plan()`이다. 키는 DB가 매기는 셋(`step_id`, `workplan_id`, `tool_id`)을 뺀 `workingstep`의 모든 컬럼(28개)이다.

| XML 출처 | DB 컬럼 (`workingstep`) | 변환 규칙 |
| :--- | :--- | :--- |
| `ws/order` | `step_order` | `INT` (1부터 순차 검증) |
| `ws/its_id` | `plan_step_id` | 예: `WS01` |
| `ws/feature_refs/str[0]` | `feature_id_ref` | 예: `F_slot_1` |
| `feature/feature_no` (없으면 등장 순번) | `feature_no` | Workplan 내 1부터 |
| `feature` 태그명 | `feature_type` | `slot`, `step`, `planar_face`, `closed_pocket`, `open_pocket`, `round_hole`. `<unclassified_feature>`는 `NULL` |
| `feature` 치수 노드들 | `feature_geometry` (JSON) | **NC 파서와 같은 키**로 만든다. 아래 [형상 키 대응](#형상-키-대응) 참고 |
| `ws/operation_ref` | `operation_id_ref` | 예: `OP01_SLOT1_ROUGH` |
| `operation` 태그명 | `operation_type` | ISO 14649-11 이름 (`bottom_and_side_rough_milling` 등). `<unclassified_operation>`은 `operation_label` 값, 없으면 `NULL` |
| `operation/its_machining_strategy/@type` | `strategy` | `unidirectional`, `bidirectional`, `contour`, `helical`, `circular` |
| `operation/tool_reference/tool_num` | `tool_number`, `xml_tool_code` | `tool_num=6` → `tool_number=6`, `xml_tool_code='T06'`. `tool_num`이 없으면 `tool_number=0`(현행 `NOT NULL` 컬럼), `xml_tool_code=NULL` |
| `tool_number` ↔ `tool` 테이블 | `tool_id` | **T번호로만 연결**한다(`index_by_number`, 기존 `relink_workingsteps()`와 같은 규칙). 그 번호의 장착 공구가 없으면 `NULL` (마스터 자동 생성 금지) |
| `operation/tool_reference` XML 원문 | `planned_tool_spec` | `<tool_reference>...</tool_reference>` 조각 그대로 보존 |
| `operation/technology/spindle_speed/rot_speed` | `spindle_speed` | RPM (`FLOAT`) |
| `operation/technology/feed_rate` | `feed_rate` | mm/min (`FLOAT`) |
| `operation/its_machining_strategy/axial_cutting_depth` | `depth_of_cut` | `ap` (mm) |
| `operation/its_machining_strategy/radial_cutting_depth` | `radial_cutting_depth` | `ae` (mm) |
| `operation/allowance_bottom`, 없으면 `allowance_side` | `allowance` | 잔여 여유량 (mm) |
| `ws/pass_count`, 없으면 `toolpath` 개수 | `pass_count` | 패스 수 (`INT`). `<its_toolpath>`도 없으면 `NULL` |
| `ws/nc_reference`, 없으면 패스별 `nc_reference`의 최소·최대 | `nc_line_start`, `nc_line_end` | 둘 다 없으면 `NULL` |
| `ws/start_position`·`end_position`, 없으면 첫 패스의 시작·마지막 패스의 끝 | `start_position`, `end_position` | `{"X": ..., "Y": ..., "Z": ...}` JSON. 적지 않은 축은 `null` |
| `ws/cutting_distance`, 없으면 패스 `length`의 합 | `cutting_distance` | mm. 합이 0이면 `NULL` |
| `ws/removed_volume`, 없으면 패스 `volume`의 합 | `removed_volume` | mm³ (`DOUBLE`). 아는 값이 없으면 `NULL` |
| `ws/its_toolpath` 패스별 요약 목록 | `toolpaths` (JSON) | 기존 NC 파서(`nc_parser.py`)와 **같은 9개 키**: `nc_lines`, `start`, `end`, `z`, `stage`, `ap`, `ae`, `length`, `volume`. `<moves>` 좌표 목록은 넣지 않는다. 값이 없는 키는 `null`. `start`·`end`·`z`·`length`가 적혀 있지 않으면 `contact` 이동에서 구한다: 첫 `contact`의 시작점(= 앞 이동의 끝점. 패스의 첫 이동이면 앞 패스의 마지막 이동을 본다), 마지막 `contact`의 끝점, 가장 낮은 Z, 길이 합. 공구를 바꾸면 앞 공구의 끝점에서 잇지 않고, 시작점을 모르면 `start`와 `length`를 비워 둔다. 원호(`circular_move`)는 NC 파서와 같은 식으로 잰다 |
| `ws/setup` | `setup_info` (JSON) | `{"name", "work_offset", "safe_z", "approach_dir", "setup_number", "clamp_note"}` |
| `ws/note` | `plan_note` | CAPP 근거·예상 Ra 등 |
| `<working_step>` (대용량 `<its_toolpath><moves>` 제외 경량 조각) | `spec_xml` | 메타·`setup`·`note`·`nc_reference`·`toolpath` 요약 (3중 저장 방지, 전체 원문은 `stepnc_xml_content`) |

##### 형상 키 대응

`feature_geometry`의 키가 NC Workplan과 같아야 `master_tree`가 두 종류를 같은 코드로 그린다.

| XML | JSON 키 | 규칙 |
| :--- | :--- | :--- |
| `width`, `length`, `depth`, `diameter`, `floor_z`, `area`, `axis_deg`, `basis`, `bottom` | 같은 이름 | 적지 않은 값은 키를 만들지 않는다 |
| `x_range`, `y_range` | `x`, `y` | `[min, max]` |
| `walls` | `walls` | `{"left", "right", "start", "end"}`, 값은 `wall` / `open` |
| `ends` | `ends` | 두 값 목록. 줄임말은 풀어 쓴다: `through` → `["open", "open"]`, `blind` → `["open", "wall"]`, `closed` → `["wall", "wall"]` |
| `hole_count` | `holes` | 드릴링 구멍 표시. 이 값이 있으면 `diameter`·`depth`를 몰라도 키를 `null`로 둔다(NC 파서와 같게) |
| `positions/position` | `positions` | `[[x, y], …]` |
| `feature_placement` | `placement` | 계획에만 있는 키 |

##### 절삭 거리가 NC 파서와 다를 수 있다

계획의 `contact` 길이와 NC 파서의 `length`는 세는 범위가 다르다. NC 파서는 절삭 이송(G1)이면 소재 밖에서 내려오는 구간도 더하고, 계획은 `approach`로 적은 구간을 뺀다. `O0911` 예제의 WS01은 계획 260mm, NC 267mm이고 차이 7mm는 Z5에서 Z-2로 내려가는 구간이다. 두 값을 나란히 보이는 화면은 아직 없다. 만들 때 이 정도 차이를 오류로 표시하지 않는다(계획값은 `machining_window["plan_cutting_distance"]`에 있다. P5.4).

### 4.5 `Workplan` 신원·병합·재업로드 상태 머신 및 기존 파이프라인 공존 규칙 (핵심!)

세 가지 규칙이 전부다. 아래 표는 이 규칙을 상황별로 풀어 쓴 것이다.

1. **신원 불변**: STEPNC Workplan = `(part_code, program_code, 'XML:<plan_xml_hash>')`. 같은 내용의 XML은 언제 어디로 들어와도 같은 행이고, 다른 내용이면 다른 행이다. 어떤 후속 파일도 이 신원을 바꾸거나 행을 지우지 않는다(`is_protected_plan()`). 예외는 아직 Job이 없는 계획의 파일이 다른 내용으로 바뀐 경우 하나다. 그 내용의 계획이 없으면 그 자리에서 바꿔 끼우고(표의 "수정본" 행), 이미 있으면 Job이 없는 옛 계획을 지운다.
2. **연결은 근거 파일로**: Job이 STEPNC 계획에 연결되는 경우는 그 Job 폴더 `XML/`에 계획 XML이 있을 때뿐이다(`bind_job_to_stepnc_plan()`). 그 밖의 경우 Job은 지금과 똑같이 NC Workplan(또는 임시 Workplan)에 연결된다.
3. **NC는 첨부물**: 계획에 연결된 Job의 NC는 계획의 워킹스텝·신원을 바꾸지 않고, 비어 있는 아카이브 칸만 채운다.

| 현재 DB 상태 | 유입 이벤트 | 처리 규칙 |
| :--- | :--- | :--- |
| 해당 신원의 Workplan 없음 | `STEPNC_Plans/`에 계획 XML | `plan_source='STEPNC_XML'`, `nc_hash='XML:<plan_xml_hash>'`로 Workplan·Workingstep·아카이브 생성. Job은 만들지 않는다(Job 0건이 정상) |
| 같은 신원의 Workplan 있음 | 같은 내용의 계획 XML 재투입 (어느 폴더든, 재기동 스캔 포함) | Workplan·Workingstep은 건드리지 않는다(멱등). Job 폴더에서 왔으면 연결만 확인한다 |
| Job이 임시(`NOHASH`) Workplan에 연결 | 그 Job `XML/`에 계획 XML | 계획이 없으면 만들고 → `bind_job_to_stepnc_plan()`. Job이 떠난 임시 Workplan은 기존 규칙대로 정리 |
| Job이 STEPNC 계획에 연결 | 그 Job의 `.nc` 도착 | `nc_hash`·Workingstep 불변. 계획 아카이브 `nc_*`가 비어 있으면 채우고, 다른 내용의 NC가 이미 있으면 덮어쓰지 않고 경고. NC Workplan을 새로 만들지 않는다 |
| Job이 NC Workplan에 연결 (같은 Job의 NC가 먼저 처리됨) | 그 Job `XML/`에 계획 XML | `bind_job_to_stepnc_plan()`: Job을 계획으로 옮기고, Job이 0건이 된 NC Workplan은 기존 규칙대로 정리하고, Job 폴더의 NC를 계획 아카이브에 첨부. **위 두 행(계획 XML 먼저, NC 나중)과 순서만 반대이고 최종 상태는 같다** |
| Job이 STEPNC 계획에 연결 | `TDMS` 도착 (`ProgramName` 표기 차이, 예: `O0911` vs `O0911.NC`) | `_adopt_tdms_program()`은 `program_code`를 바꾸지 않고 Job을 옮기지도 않는다. `program_key()` 비교 불일치 시 `machining_window["program_mismatch"]`에 경고만 기록 |
| Job이 STEPNC 계획에 연결 | 그 Job의 장비 XML(`<WorkModel>`) 도착 | Job을 옮기지 않는다. 실행 요약 빈칸만 채운다 |
| 같은 Part·같은 `program_code`의 NC Workplan 있음 | 계획 XML 투입 | 별도 STEPNC Workplan으로 **나란히** 생성. NC Workplan과 거기 연결된 Job은 그대로다. 자동 전환·자동 병합 없음 |
| NC Workplan에 연결된 기존 Job | 사용자가 대시보드에서 "이 Job을 계획 ○○로 연결" | 시스템이 계획 XML을 그 Job `XML/`에 복사 → 바로 위 "Job이 NC Workplan에 연결" 행과 같은 경로. 기존 워킹스텝을 "백업 후 교체"하지 않는다(NC Workplan은 다른 Job이 쓰고 있으면 남고, 아니면 정리된다) |
| STEPNC 계획 A, `STEPNC_Plans/`의 **같은 경로** 파일이 내용 B로 바뀜 | 수정본 | **A에 연결된 Job 0건이고 같은 내용의 파일이 그 폴더에 따로 없음** → 제자리 교체(같은 `workplan_id`, `nc_hash`·`plan_xml_hash`·Workingstep·아카이브를 B로 갱신). **A에 Job 1건 이상** → B를 새 Workplan으로 만들고 A는 그대로 둔다(실행된 Job의 계획은 바뀌지 않는다). A의 `stepnc_xml_raw_path`는 Job `XML/` 사본으로 옮긴다(P2.3 ⑤) |
| Job `XML/`에 서로 다른 계획 XML이 둘 이상 | — | 오류 상태. 나중에 온 파일은 계획으로 등록만 하고 Job 연결은 바꾸지 않으며 경고를 남긴다. 대시보드는 Job 폴더에 계획 XML을 하나만 두도록 막는다. 연결된 쪽의 파일을 지우면 남은 계획으로 옮긴다 |
| Job `XML/`의 계획 파일을 다른 계획으로 바꿔 넣음 | 수정본 | 연결의 근거인 파일이 바뀌었으므로 Job을 새 계획으로 옮긴다. 예전 계획은 지우지 않는다(원문 경로만 비운다). 새 파일을 먼저 넣고 옛 파일을 지워도, 이름을 바꿔 덮어써도 같다(P5.2-3) |
| STEPNC 계획에 연결된 Job이 삭제됨 | — | 계획은 남는다(Job 0건 정상) |

- **같은 경로 판정**은 `workplan_file_archive.stepnc_xml_raw_path`로 한다. 파일 이름을 바꿔 넣은 수정본은 "수정본"이 아니라 새 계획으로 취급된다(내용이 다르므로 어차피 다른 신원이다). 내용은 그대로 두고 이름만 바꾸면 계획은 하나로 남고, 적어 둔 경로만 새 이름으로 따라간다.
- **1차 개정판의 "미실행 Workplan 덮어쓰기" 체크박스는 없앤다.** 제자리 교체 조건(Job 0건)을 시스템이 판정하므로 사람이 고를 것이 없다. 프리뷰에서 "제자리 교체됨 / 새 버전으로 추가됨" 중 어느 쪽인지만 알려 준다.
- `nc_parser.sync_workplan_nc_cutting_conditions(db, workplan_id, ...)`:
  - **`is_protected_plan(wp)`이면 `Workingstep`을 삭제·재생성하지 않고 즉시 `False` 반환**한다 (로그: `[NC Sync] Workplan {id} 는 STEP-NC XML 기준이므로 NC 재구성을 건너뜁니다.`).
  - NC 파일 자체의 아카이브(`workplan_file_archive.nc_raw_path`, `nc_file_content`, `nc_file_sha256`)는 P4.2-4의 "비어 있을 때만" 규칙으로 저장한다. TDMS NC 블록 정렬(`tdms_alignment.py`)은 Job 폴더의 NC를 먼저 쓴다(P4.2-5).
- `resync_workingsteps.py`:
  - `plan(db, workplan_id)`에서 `is_protected_plan(wp)`이면 새 상태 상수 `STEPNC_XML = "stepnc_xml"`을 반환해 미리보기에는 `"STEP-NC XML 기준 (유지)"`로 표시하고 `--apply` 시 건드리지 않는다.
- `job_manager.resync_part_workingsteps(db, part)`:
  - 소재 크기 변경 시 `STEPNC_XML` Workplan은 건드리지 않는다. 그 수는 `count_stepnc_plans()`로 세어 UI(`data_upload.py`)에 안내한다.

### 4.6 DB → 밀링 STEP-NC XML 역직렬화 (`export_workplan_to_stepnc_xml`)

- **목적**:
  1. `plan_source == 'STEPNC_XML'`이면 `workplan_file_archive.stepnc_xml_content`의 **원본 바이트를 그대로** 반환한다. DB 값으로 다시 만든 "반영본"은 제공하지 않는다(원문과 다른 XML이 같은 계획의 이름으로 돌아다니면 `plan_xml_hash` 대조가 무의미해진다).
  2. 기존 **`plan_source == 'NC'`**인 Workplan(예: `O0911`, `O1110`, `O0912`)도 `Part` + `Workplan` + `Workingstep` + 연결된 `Tool`을 조합해 **유효한 `<step_nc_plan>` XML로 자동 생성**하여 내보낸다.
- 이 기능 덕분에 기존 밀링 실측 데이터 전체를 즉시 STEP-NC XML 형식으로 표준화·검증·외부 LLM/CAM 연계에 사용할 수 있다.
- **NC 역생성 XML의 규칙 (2차 개정)**:
  - 루트에 **`generated_from="NC"`**를 붙인다. 이 속성이 있는 파일은 `STEPNC_Plans/`·Job `XML/`·대시보드 어디로 들어와도 **계획으로 적재하지 않고** 안내만 남긴다. 역생성 XML을 다시 넣으면 NC에서 추정한 값이 "계획"으로 둔갑해 같은 가공에 NC Workplan과 STEPNC Workplan이 겹쳐 생기고, 계획 대 실측 비교는 자기 자신과의 비교가 된다. 사람이 역생성 XML을 고쳐 실제 계획으로 쓰려면 속성을 지우고 넣는다.
  - NC Workplan에는 XSD 필수값을 채울 수 없는 스텝이 있다. 소재 크기가 없는 Part의 스텝은 `feature_type`이 `NULL`이고(V3.3.2 규칙), 절삭 없이 호출만 된 공구는 공정 종류가 없다. 이런 스텝은 **`<unclassified_feature>` / `<unclassified_operation>`**으로 내보낸다(P1.5). 값을 지어내지 않는다.
  - `<workpiece>`의 소재 치수는 Part에 값이 있을 때만 내보낸다(XSD에서 선택 요소).
  - `<tool_reference>`에는 `tool_num`과, 연결된 공구가 있으면 그 `spec_xml`을 넣는다. 이 태그는 밀링 공구 25종만 받으므로 연결된 공구가 선반 클래스거나, 공구의 T번호가 스텝의 번호와 다르면 `tool_num`만 적는다. 공구를 모르는 스텝(`tool_number=0`, `xml_tool_code=NULL`)은 `tool_num`도 뺀다. NC가 실제로 `T0`을 부른 스텝(`xml_tool_code='T00'`)은 `0`을 적는다.
  - **id는 이름이 아니라 번호로 만든다**: 형상 `F{feature_no}`, 공정 `OP{step_order:02d}`, 스텝 `WS{step_order:02d}`. 이름으로 만들면 이름이 같은 둘에서 XSD의 중복 검사에 걸린다.
  - 황삭·정삭처럼 같은 `feature_no`를 쓰는 스텝들은 형상을 `<features>`에 한 번만 적고 함께 참조한다. 형상이 없는 스텝은 `<feature_refs/>`를 빈 채로 둔다.
  - 사람이 적은 공정 이름(예: `PROBE`)은 `<unclassified_operation>`의 `<operation_label>`로 내보낸다.
  - 실수는 `repr()`로 적는다. 반올림하면 왕복에서 값이 달라진다.
  - `toolpaths` JSON의 9개 키만으로 `<toolpath>` 요약을 만든다. NC Workplan에는 `<moves>` 좌표가 저장돼 있지 않으므로 `<moves>`는 생략한다(XSD에서 선택 요소).

### 4.7 P4 검증 체크리스트

- [x] `milling_plan_O0911_sample.xml` 적재 → `Part`(소재 121×101×28), `Workplan`(`plan_source='STEPNC_XML'`), `Workingstep`(WS01~WS02) 정확히 생성
- [x] 계획에 연결된 Job에 `O0911.nc`를 나중에 넣어도 `Workingstep`이 NC 추정값으로 덮어씌워지지 않고, `nc_hash`가 `XML:…` 그대로이며, NC 아카이브만 추가됨
- [x] **같은 Part에 `O0911` NC Workplan이 이미 있는 상태**에서 위 시나리오를 실행해도 STEPNC Workplan과 NC Workplan이 둘 다 남고, NC Workplan의 Job·워킹스텝·아카이브가 그대로임 (운영 DB와 같은 조건 — 1차 개정판 설계가 깨지던 경우)
- [x] **순서 무관성**: 한 Job의 `계획 XML · NC · TDMS · <WorkModel>` 네 파일을 가능한 순서 여러 가지로 처리했을 때 `job.workplan_id`, Workplan 수, 워킹스텝, 아카이브 SHA가 전부 같음 (파라미터화 테스트)
- [x] **선등록 계획 생존**: `STEPNC_Plans/`에 넣은 Job 0건 계획이 ① 같은 Part의 다른 Job 수집 ② `clean_dummy_data` ③ 수집기 재기동 스캔 ④ `resync_workingsteps --apply` 뒤에도 남아 있음
- [x] 같은 계획 XML을 들여쓰기만 바꿔 다시 넣으면 Workplan이 늘지 않음(정규형 해시), 숫자 하나를 바꾸면 수정본 규칙이 적용됨
- [x] 수정본: Job 0건 계획은 제자리 교체(`workplan_id` 유지), Job이 있는 계획은 새 Workplan이 생기고 기존 Job의 워킹스텝이 바뀌지 않음
- [x] 한 계획에 연결된 Job 두 개가 서로 다른 NC를 가졌을 때, 계획 아카이브의 NC는 먼저 온 것 그대로이고 각 Job의 TDMS 정렬은 자기 폴더의 NC를 사용함
- [x] `<work_plan>`이 둘인 XML, `generated_from="NC"`인 XML, 커스텀 루트 XML은 **DB 변경 0건**으로 거부되고 원인이 한 줄로 안내됨
- [x] 기존 `O0911` NC 기반 Workplan을 `export_workplan_to_stepnc_xml()`로 내보낸 뒤 XSD 검증 통과, 소재 크기 없는 Part의 Workplan도 내보내기·XSD 통과(`<unclassified_feature>`)
- [x] `test_iso14649_plan_schema.py`의 변환 함수를 실제 역직렬화기·파서로 바꿔도 전부 통과 (`workingstep` 20개 열 왕복)
- [x] `toolpaths` JSON·`feature_geometry` 키가 NC Workplan과 STEPNC Workplan에서 같고, `master_tree`가 두 종류를 같은 코드로 그림
- [x] 기존 `WorkModel` XML을 `parse_xml()`에 넣었을 때 기존과 100% 동일하게 동작 (`test_pipeline_two_files.py` 등 기존 파이프라인 테스트 무수정 통과)

### 4.8 P4 구현 결과 (2026-12-27)

시험은 DB를 쓰지 않는 단위 시험과, 실험실 DB 백업을 옮긴 임시 MySQL 8.0.46에서 했다. 실험실 DB·보관소·수집 폴더에는 손대지 않았다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 파일이 오는 순서 | 한 Job의 계획·NC·TDMS·`<WorkModel>`을 24가지 순서로 모두 넣고, 순서마다 Job·Workplan·워킹스텝·원문·가공 요약을 비교 | 모두 같음. SQLite와 MySQL 양쪽에서. 계획이 없어도 순서에 따라 달라지던 값(`is_error`, 판별할 때 본 힌트의 기록)은 비교에서 뺐다 |
| 같은 프로그램의 NC Workplan이 이미 있을 때 | 실험실 DB의 `O0911`·`O1110`이 있는 상태에서 같은 이름의 계획을 넣음 | 계획만 하나씩 늘고, 원래 있던 Workplan·Job·워킹스텝·원문은 모두 그대로 |
| 기존 NC Workplan 내보내기 | 실험실 DB의 Workplan 2개(워킹스텝 34개)를 XML로 | 모두 규격에 맞고, 다시 읽은 20개 열이 DB와 같음. 34개 모두 연결된 공구의 제원이 함께 들어감 |
| 보관소에서 되돌리기 | 원본을 지우고 보관소 사본을 새 DB에 다시 수집 | 계획과 Job 연결까지 같은 상태 |
| 같은 계획을 동시에 넣기 | 두 스레드로 다섯 번 | 한 행만 생기고 둘 다 성공. 처음에는 늦은 쪽이 오류로 끝나 고쳤다 |
| 실제 수집기 | 수집기 프로세스를 임시 DB와 임시 폴더로 켜고 계획·NC·틀린 계획·수정본을 차례로 놓은 뒤, 정리·재동기화 도구를 돌리고 다시 켬 | 등록, Job 연결, NC 첨부, 거부 안내, 새 계획 등록이 모두 규칙대로. 도구를 돌리거나 다시 켜도 계획은 그대로 |
| 틀린 값의 안내 | 규격의 값 자리마다 틀린 값을 하나씩(500가지 넘게) 넣어 봄 | 검사기의 영어 문장이 그대로 나오는 곳이 없음 |
| 기존 시험 | 파이프라인·NC·TDMS 시험을 고치지 않고 실행 | 모두 통과 |
| 시험이 규칙을 놓치지 않는지 | 새 코드를 한 군데씩 틀리게 고친 사본 105개로 시험 실행 | 처음에 11개를 놓쳐 시험을 더했다. 남은 3개는 고쳐도 결과가 같은 곳이다 |

- **시험 실행**: `python -m pytest backend/tests/test_stepnc_xml_parser.py -q` (DB 서버를 쓰지 않는다)
- **실제 MySQL 시험**: `python backend/tests/verify_stepnc_plan.py`. `.env`의 서버에 시험용 스키마를 만들었다 지운다. 원래 DB는 읽기만 한다. 같은 시험도 MySQL로 다시 돌린다.
- **써 보는 방법**: `machining_raw_data/{프로젝트}/{부품}/STEPNC_Plans/`에 계획 XML을 넣으면 등록되고, 같은 파일을 Job 폴더의 `XML/`에 두면 그 Job이 계획에 연결된다. 결과는 수집기 콘솔에 나온다.
- **P4 때문에 계획이 없는 Job에서 달라지는 것은 없다.** NC Workplan의 워킹스텝, 가공 요약, `machining_window`의 키가 모두 예전과 같다. (`machining_window["nc_sha256"]`은 아래 "Job과 NC의 짝"을 고치면서 모든 Job에 적게 됐다)
- **P5에서 한 일**: 지워진 `STEPNC_Plans/` 파일의 자동 복원, 복구 ZIP에 계획 넣기, 원문 무결성 검사, Job `XML/`에 장비 XML과 계획이 함께 있을 때 둘을 가려 복원하기([5.6](#56-p5-구현-결과-2026-12-27)).
- **P6에서 한 일**: 계획을 미리 보고 올리는 화면, 계획만 있는 부품이 보이는 계층 화면, 내보내기 단추와 REST API([6.4](#64-p6-나머지-구현-결과-2026-12-27)).

> **P5 전에 고친 기존 오류 1: Job이 섞이는 문제 (2026-12-27)**. P4와 관계없이 V3.3.5까지 있던 오류다. 시험은 `test_job_folders.py`와 `verify_job_folders.py`(실제 MySQL)다.
>
> 1. **두 폴더가 한 Job으로 합쳐짐.** 폴더 번호와 같은 `job_id`의 Job을 그 폴더의 Job으로 보았다. 빈 DB에 한 부품의 폴더 `1`, `10`, `2`가 이 순서로 들어오면 `10`이 `job_id` 2를 받고, 뒤이은 `2`가 그 Job을 가져갔다. 실제 수집기로 폴더 12개를 복원하면 Job이 9개가 됐다. 이제 `job_manager.find_folder_job()`이 `source_folder`가 같은 Job만 인정한다. 장비 XML 파서와 삭제 감지도 같은 규칙을 쓴다. **폴더 번호와 `job_id`는 다를 수 있다. 코드에서 하나로 다른 하나를 만들지 않는다.**
> 2. **업로드한 파일이 다른 Job의 폴더에 섞임.** 새 Job의 폴더를 늘 `job_id`로 정했다. 이제 `create_upload_job()`이 다른 Job·원본 폴더·보관소가 쓰지 않는 번호를 고르고, `job_id`와 다르면 화면에 알린다.
> 3. **NC를 기다리던 Job이 다른 Job의 NC를 가짐.** 같은 부품에서 NC가 아직 없는 Job들은 임시 Workplan 하나를 함께 쓰는데, 그중 하나의 NC가 오면 그 Workplan의 이름을 바꿔 모두가 그 NC와 워킹스텝을 갖게 됐다. 이제 `adopt_workplan_identity()`가 그 Job만 옮긴다.

> **P5 전에 고친 기존 오류 2: Job과 NC의 짝 (2026-12-27)**. 역시 V3.3.5까지 있던 오류다. 시험은 `test_job_nc.py`와 `verify_job_folders.py`다.
>
> **무엇이 틀렸나.** `workplan.nc_hash`를 처음 한 번만 채우고, 뒤에 온 NC는 내용을 비교하지 않았다. 그래서 프로그램 이름이 같으면 내용이 달라도 한 Workplan에 덮어써져, 그 Workplan을 함께 쓰는 Job이 모두 나중 NC와 그 워킹스텝을 보였다. ① 두 Job의 TDMS 변환이 NC보다 먼저 끝난 경우 ② NC를 같은 폴더에서 고친 뒤 고치기 전 NC로 다른 Job이 온 경우에 생겼다. 한 폴더에 NC가 여럿이면 마지막에 읽은 파일이 남아, 프로브 매크로가 그 Job의 NC가 되기도 했다.
>
> **기준 NC.** Job 폴더의 NC 가운데 그 Job이 돌린 것으로 볼 하나다. **TDMS에 기록된 가공 프로그램과 이름이 같은 NC**로 정한다. Workplan의 신원, NC 원본, 워킹스텝, TDMS 가공 구간 판별이 모두 이 NC 하나를 쓴다. 규칙은 `job_manager.rank_nc_files()`와 `job_program()`에만 있고 NC 파서·장비 XML 파서·TDMS 변환이 함께 쓴다. **NC를 고르는 코드를 다른 곳에 만들지 않는다.** 서로 다른 파일을 고르면 두 곳이 번갈아 Workplan을 바꾸거나 TDMS를 끝없이 다시 변환한다.
>
> | 정할 것 | 규칙 |
> | :--- | :--- |
> | 이름을 어디서 보나 | NC 첫머리(`<O1110.NC>`)가 먼저, 그다음 파일 이름. 확장자와 대소문자는 가리지 않고, `O11100`은 `O1110`이 아니다 |
> | 맞는 것이 둘 이상 | 백업(`old`·`backup`)이 아닌 것, 파일 이름이 프로그램 이름 그대로인 것, 이름이 짧은 것 순. 내용이 다르면 수집기 콘솔에 알린다 |
> | TDMS를 아직 변환하지 않음 | Workplan에 이미 적힌 프로그램(장비 XML이나 먼저 온 NC)과 이름이 같은 NC. TDMS를 변환하면 다시 고른다 |
> | 맞는 것이 없음 | 이름이 짧은 것. 원본 폴더에는 없고 보관소에 맞는 것이 있으면 보관소의 것 |
> | 기준이 아닌 NC | 보관소에만 둔다. Workplan과 워킹스텝에는 쓰지 않는다 |
>
> **Workplan이 갈라지고 합쳐지는 규칙** (`adopt_workplan_identity()`, `link_job_nc()`):
>
> - 함께 쓰던 Workplan에서 NC 내용이나 프로그램이 달라진 Job만 옮긴다. 남은 Job의 Workplan 번호·NC·워킹스텝은 그대로다. 혼자 쓰던 Workplan은 그 자리에서 고친다.
> - 같은 NC를 쓴 Job은 지금처럼 Workplan 하나를 함께 쓴다. 이름의 표기만 바뀌면(`O1234` → `O1234.nc`) 모두 함께 바꾼다.
> - NC가 아직 없는 Job에는 다른 Job의 NC를 붙이지 않는다. 예전에는 TDMS 변환이 먼저 끝났을 때만 붙어서, 파일이 온 순서에 따라 결과가 달랐다.
> - 구간을 판별한 NC(`machining_window["nc_sha256"]`)가 기준 NC와 다르면 TDMS를 한 번 다시 변환한다. 이 값이 없는 Job(V3.3.5까지 변환)은 다시 변환하지 않는다.
> - 공정계획(STEP-NC XML)에 연결된 Job의 규칙(P4.5)은 바뀌지 않았다.
>
> **같은 부품은 한 번에 하나씩 바꾼다** (`job_manager.lock_part()`). 수집기, TDMS 변환, 웹 화면은 서로 다른 프로세스인데 같은 Workplan을 읽고 고쳐 쓴다. NC가 도착하는 순간 변환이 끝나면 워킹스텝이 두 벌 생기거나 예전 NC의 것이 남았다(실제 MySQL에서 파일을 몰아넣은 56번 가운데 5번). 그래서 Workplan이나 워킹스텝을 바꾸기 전에 그 부품의 `part` 행을 잠근다.
>
> - 지금 거는 곳은 NC, 장비 XML, 공정계획 XML, TDMS 변환 결과, 업로드 화면의 소재 크기, 새 Job이다. **P5부터 Workplan이나 워킹스텝을 바꾸는 코드를 더할 때도 먼저 부른다.**
> - `lock_part()`는 그때까지의 변경을 커밋하고 잠근다. MySQL은 트랜잭션에서 처음 읽은 순간의 값을 계속 보여 주므로, 잠근 뒤에 다시 읽어야 최신 값이다. 잠금 앞에서 읽은 값을 뒤에서 쓰지 않는다.
> - 손으로 돌리는 정리 도구(`resync_workingsteps.py`, `clean_dummy_data.py`, `recompute_job_summary.py`)와 공구 마스터 교체의 재연결은 잠그지 않는다. 수집 중이 아닐 때 돌린다.
>
> **이미 섞인 DB**는 수집기를 다시 켜면 폴더의 NC를 다시 읽으면서 갈라진다. 실험실 DB에는 섞인 Job이 없다.
>
> **확인한 것.** 실제 수집기와 변환 프로세스를 빈 DB로 켜서 위 ①·②와 프로브가 섞인 폴더를 넣으면, 고치기 전에는 내용이 다른 NC가 섞였고 고친 뒤에는 다섯 Job이 모두 자기 NC를 가졌다. 다시 켜거나 정리·재동기화 도구를 돌려도 같다. MySQL에서 NC와 장비 XML을 넣는 동안 TDMS 변환, 소재 크기 저장, 새 Job 만들기를 함께 79번 돌려도 섞이거나 DB 오류가 나지 않았다. 새 코드를 한 곳씩 일부러 틀리게 바꾼 58가지는 위 시험이, 잠금을 한 곳씩 뺀 8가지는 MySQL 시험이 모두 잡았다.

---

## P5. 수집 파이프라인 · 파일 레이아웃 · TDMS 연계 · 복구 · 무결성

### 5.1 목표 및 완료 기준 (DoD)

- Watchdog 자동 수집, 보관소(Archive Vault) 미러링, TDMS 실가공 변환, 재난 복구(Recovery ZIP), 30분 주기 무결성 검증이 모두 STEP-NC XML과 공구 XML을 자연스럽게 다룬다.

### 5.2 수정 파일 목록

P5에서 모두 고쳤다.

1. `backend/job_layout.py` — Part 레벨 `STEPNC_DIR = "STEPNC_Plans"`와 `is_stepnc_dir()`는 P4에서 넣었다. P5에서 이름이 겹칠 때 번호를 붙이는 `free_path()`를 더했다
2. `backend/vault_layout.py` — `stepnc_dir_rel()`, `find_workplan_stepnc_xml()`, `is_xml_kind()`를 더했다. `find_job_xml()`은 `kind="WorkModel"`(장비 XML) 또는 `kind="step_nc_plan"`(계획)을 받아 루트 태그로 가려 찾는다. Job 하나를 내려받는 ZIP에는 둘 다 들어간다
3. `backend/data_insert_recognization.py`:
   - `_auto_restore()`가 Job과 별도로 `_resolve_deleted_plans()`가 찾은 부품마다 `recovery_engine.restore_part_stepnc_plans()`를 부른다. 파일 하나, `STEPNC_Plans/`, 부품, 프로젝트, 전체 가운데 무엇을 지워도 같다. Job 하나나 부품 하나의 복원이 실패해도 나머지는 이어진다
   - **Windows는 폴더가 지워져도 파일이 지워졌다고 알리고, 휴지통으로 보낸 폴더는 그 안의 파일을 따로 알리지 않는다**(watchdog 6에서 확인). 그래서 Job 폴더를 지우면 부품 이름까지만, 프로젝트 폴더를 지우면 그 이름 하나만 온다. 이름 하나만 온 알림은 버려졌으므로 프로젝트를 통째로 지우면 Job도 되돌아오지 않았다. 이제 그 이름의 프로젝트가 DB에 있는지 본다
   - 지워진 Job 폴더인지 볼 때 `processed_parquet/`은 세지 않는다. 폴더를 지운 직후 TDMS 변환기가 보관소의 TDMS로 산출물을 다시 만들어 넣으면, 원본이 하나도 없는데 "비어 있지 않은 폴더"가 된다
   - **파일 이름 바꾸기 (11차 개정)**: watchdog은 한 폴더 안의 이름 바꾸기를 삭제·생성이 아니라 이동(`on_moved`)으로 알린다. 처음에는 이 알림을 다루지 않아, 임시 파일에 적은 뒤 이름을 바꿔 덮는 프로그램이 저장한 파일과 이름을 바꾼 계획을 놓쳤다. 이제 새 이름은 고친 파일처럼 다시 읽고, 옛 이름은 지운 파일처럼 본다. 폴더 이름을 바꾼 것은 전처럼 다시 켤 때 읽는다
   - **따르던 계획의 파일이 없어진 Job (11차 개정)**: `_auto_restore()`가 그 Job의 `XML/`에 남은 계획을 다시 읽게 한다(`plans_left_in_job()`). 계획을 바꿔 넣을 때 새 파일을 먼저 넣고 옛 파일을 지우면, 새 파일은 "둘째 계획"이라 연결되지 않은 채 끝났다
   - **기동 스캔의 순서는 바꾸지 않았다.** `os.walk`는 NTFS에서 이름순으로 돌고(Job 폴더 안에서는 `Log → NC → Surface_Roughness → TDMS → XML`), 기존 파서들이 이 순서에서 검증돼 있으며, P4의 연결 규칙은 순서와 무관하다
4. `backend/tdms_visualizer.py`, `backend/tdms_alignment.py`, `backend/job_manager.py` — 가공 구간의 계획값(5.4). 값은 `job_manager.plan_window_values()` 한 곳에서 만들고, 변환할 때와 나중에 계획이 연결될 때(`bind_job_to_stepnc_plan()`)가 함께 쓴다
5. `backend/recovery_engine.py` — `restore_part_stepnc_plans()`, 종류를 가리는 `_already_has()`, 계획 사본과 NC의 복원, 복구 ZIP의 계획과 공구 마스터(5.5)
6. `backend/restore_from_vault.py` — 고칠 것이 없었다. 보관소의 폴더를 그대로 복사하므로 `STEPNC_Plans/`도 함께 돌아온다
7. `backend/integrity_monitor.py` — 번호 목록만 먼저 읽고 원문은 한 건씩 읽고 놓는다. 계획 원문도 검사한다(5.5)
8. `backend/parsers/stepnc_xml_parser.py` — 보관소의 Job `XML/`을 정리하는 `_shelve_other_plans()`(5.3). 폴더에서 같은 계획을 찾는 `find_plan_file()`과 `plan_hash_of()`는 복원에서도 쓴다
9. `frontend/components/recovery.py` — 복구 ZIP에 든 것의 안내 문구

### 5.3 디렉터리 레이아웃 확장 (`job_layout.py`, `vault_layout.py`)

기존 `CAD_Files/`와 동일한 Part 레벨 폴더를 신설하여 **Job(가공 실행) 없이 계획 XML만 단독으로 먼저 투입**할 수 있게 한다.

```text
data/machining_raw_data/{Project}/{Part}/
├── CAD_Files/                  ← Part 레벨 3D 도면 (기존)
├── STEPNC_Plans/               ← [신규] Part 레벨 STEP-NC 공정계획 XML (가공 전 단독 등록 가능)
│   └── WP_O0911_TOP.xml
└── {JobID}/                    ← 동적 가공 실행 폴더 (기존)
    ├── XML/                    ← 장비 실행 XML (<WorkModel>) + 이 Job이 따른 STEP-NC 계획 XML 사본 (연결 근거, 최대 1개)
    ├── NC/                     ← 포스트프로세싱된 NC 코드
    ├── TDMS/                   ← 12.8kHz DAQ + CNC 센서 원본
    ├── Log/                    ← 선택 장비 로그
    ├── Surface_Roughness/      ← 선택 표면조도 CSV
    ├── processed_parquet/      ← 변환 산출물
    └── etc/
```

- **양쪽 투입 모두 지원**:
  - `STEPNC_Plans/*.xml`에 투입 → `Job`을 만들지 않고 **`Part → Workplan → Workingstep`만 생성** (계획 선등록).
  - `{JobID}/XML/*.xml`에 STEP-NC XML이 투입 → 같은 내용의 계획이 이미 있으면 재사용하고 없으면 만든 뒤, **`bind_job_to_stepnc_plan()`으로 그 Job을 계획에 연결**한다. 이 파일이 Job ↔ 계획 연결의 **유일한 근거**다(원칙 7).
- **선등록 계획으로 Job을 만드는 흐름**: 대시보드에서 계획을 고르면 시스템이 `STEPNC_Plans/`의 그 파일을 새 Job의 `XML/`로 **복사**한다(이름 그대로). 수집기는 사용자가 직접 넣은 파일과 똑같이 처리한다. DB에 "이 Job은 저 계획"이라고 직접 써넣는 별도 경로를 만들지 않는다 — 그런 경로로 맺은 연결은 폴더에 흔적이 없어 보관소 복원 뒤 사라진다.
- **보관소(`archive_vault`)**: 기존 "상대경로 미러링(항등 함수)" 원칙이 그대로 유지되므로 `archive_vault/{Project}/{Part}/STEPNC_Plans/...`와 `…/{JobID}/XML/...`의 계획 사본이 원본 이름 그대로 자동 보관된다. 보관소 복원(폴더 복사 → 재수집)을 하면 `STEPNC_Plans/` 파일이 계획을 다시 만들고 Job `XML/` 사본이 연결을 다시 맺으므로, 처리 순서와 관계없이 복원 전과 같은 상태가 된다.
- **보관소의 Job `XML/`에는 그 Job이 따르는 계획만 둔다** (P5에서 추가). 보관소는 원본에서 지운 파일도 갖고 있다. 계획을 다른 이름의 파일로 바꿔 넣으면 보관소에 두 계획이 남고, 복원하면 이름이 앞선 쪽에 연결된다. 그래서 계획을 넣을 때마다 `_shelve_other_plans()`가 다른 계획을 보관소의 `{Project}/{Part}/STEPNC_Plans/`로 옮긴다(거기 이미 있으면 지우기만 한다). 복원하면 그 계획은 Job 없는 계획으로, Job은 원래 따르던 계획으로 돌아온다. 원본 폴더는 건드리지 않는다. 한 Job 폴더에 계획 파일이 둘 있을 때도 같다.
- **사본의 용량**: 계획 XML 하나가 Job마다 복사된다. P0-2에서 측정한 계획 XML 크기가 수 MB를 넘고 한 계획으로 Job을 수십 번 돌리는 운용이면 디스크 사용량을 점검한다(DB BLOB은 계획당 한 번만 저장된다).

### 5.4 TDMS 변환기(`tdms_visualizer.py`)와의 연계 규칙

1. **STEP-NC XML + NC + TDMS가 모두 있는 경우 (가장 이상적)**:
   - 계획(`Workingstep`)은 STEP-NC XML이 진실 원천.
   - 실행(`Job` 시작·종료·절삭시간·총 이동거리·NC 절삭 이동거리·Parquet·FFT)은 기존 `tdms_alignment.py`의 **TDMS + NC 블록 대조** 그대로 수행. NC는 그 Job 폴더의 것을 쓴다(P4.2-5).
2. **STEP-NC XML + TDMS만 있고 `.nc`가 없는 경우**:
   - `tdms_alignment.py`는 활동 기반(activity) 구간 판별로 가공 시작·종료·절삭시간·부하·센서 Parquet을 생성한다.
   - **`job.cutting_moving_distance`에는 계획값을 넣지 않는다.** 이 컬럼의 현행 규칙(`_apply_window_to_job()`: NC 블록 대조가 됐으면 NC 절삭 경로 길이, 아니면 TDMS 실측 절삭 이동거리)을 그대로 둔다. 계획 툴패스 길이를 여기에 섞으면 한 컬럼에 "실측"과 "계획"이 Job마다 다르게 들어가, 계획 대 실측 비교의 실측 쪽이 오염된다.
   - 계획 절삭 거리 합계(`Workingstep.cutting_distance` 합, 0.1mm까지)는 `machining_window["plan_cutting_distance"]`에, 출처는 `machining_window["plan_reference"] = "stepnc_xml"`에 적는다. NC가 있는 Job에도 똑같이 적는다. 거리를 모르는 스텝이 하나라도 있으면 합은 적지 않는다.
3. **`machining_window`에 키를 추가하는 위치**: 이 JSON은 변환할 때마다 `{**window.to_dict(), "daq_sync": …}`로 **통째로 새로 만들어진다.** 그래서 `plan_program`·`plan_reference`·`plan_cutting_distance`는 `MachiningWindow`의 필드로 두고 그 앞에서 채운다. 다른 함수에서 나중에 덧붙이면 다음 재변환 때 사라진다. TDMS를 먼저 처리한 Job에 계획이 나중에 연결되면 `window_with_plan()`이 같은 값을 더한다. 이때 앞서 연결했던 계획의 값은 먼저 뺀다. 세 키는 계획에 연결된 Job에만 있다.

### 5.5 무결성 검증 & 재난 복구 연동

- `integrity_monitor.py`:
  - 장비 XML·NC·계획 XML·CAD의 번호 목록만 먼저 읽고, 원문과 해시는 한 건씩 읽어 검증한 뒤 놓는다. 결과의 네 칸(`match`/`mismatch`/`unknown`/`no_content`)은 그대로다.
  - 공정계획의 NC는 첨부물이라 없어도 정상이고, NC로 만든 Workplan에는 계획 원문이 없다. 이런 칸은 "원본 미보존"으로 세지 않는다. 계획인데 원문이 비어 있으면 센다.
- `recovery_engine.py`:
  - `restore_part_stepnc_plans(part_code)`는 `STEPNC_Plans/`에 있다가 없어진 파일만 되돌린다. `원본 경로 → 보관소 → DB BLOB` 순으로 찾고, **내용이 그 계획과 같은 것만** 쓴다. 이미 있는 파일은 덮어쓰지 않는다. 같은 계획이 다른 이름으로 남아 있으면(이름을 바꾼 것) 되돌리지 않고 원문 경로만 그 파일로 옮긴다.
  - 전체 복구 ZIP은 Job 순회가 끝난 뒤 계획이 있는 모든 부품을 한 번 더 돈다. Job이 없고 `STEPNC_Plans/`에 있지도 않던 계획은 `STEPNC_Plans/`에 넣는다. 맨 위에는 DB에서 새로 내보낸 `공구 마스터.xml`을 넣고, DB에 공구가 없으면 보관소의 것을 넣는다.
  - ZIP의 배치는 원본 폴더와 같다. 풀어서 `machining_raw_data/`에 놓으면 수집기가 DB를 다시 채운다.
  - Job `XML/`의 계획 사본은 보관소의 Job 폴더를 복사할 때 함께 돌아온다. 보관소에 없으면 `stepnc_xml_content`를 원래 파일 이름(모르면 프로그램 이름)으로 놓는다. 이 파일이 없으면 다시 수집할 때 연결이 돌아오지 않는다.
  - `_already_has()`는 루트 태그로 종류를 가린다. 그러지 않으면 장비 XML과 계획 가운데 하나만 남은 폴더에 다른 하나가 돌아오지 않는다.
  - 계획에 연결된 Job의 NC는 그 Job 폴더(원본, 보관소)의 것을 쓴다. DB에 있는 것은 계획에 먼저 붙은 NC 하나뿐이라, 이 Job의 가공 구간을 판별한 NC와 해시가 같거나 이 Job 폴더에서 온 것일 때만 쓴다.
- `restore_from_vault.py`: 정본(`공구 마스터.xml`)이 있으면 `공구 마스터.csv`는 복사하지 않는다. XML이 없는 옛 보관소만 CSV를 복원한다 (P3에서 구현).

### 5.6 P5 구현 결과 (2026-12-27)

시험은 DB를 쓰지 않는 단위 시험, 실험실 DB 백업을 옮긴 임시 MySQL 8.0.46, 임시 폴더로 켠 실제 수집기와 TDMS 변환기에서 했다. 실험실 DB·보관소·수집 폴더에는 손대지 않았다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 지운 것이 돌아오는지 | 실제 수집기를 켜 놓고 계획 파일, `STEPNC_Plans/`, 계획만 있는 부품, Job 폴더, 부품, 프로젝트를 차례로 지움. 휴지통으로 보내는 방식과 파일을 하나씩 지우는 방식으로 | 모두 지우기 전과 바이트까지 같게 돌아오고, DB는 그대로 |
| 복구 ZIP | ZIP만 풀어 새 DB로 다시 수집 | 계획(Job 0건 포함)·연결·워킹스텝·가공 요약·공구 마스터가 전과 같음 |
| 보관소에서 되돌리기 | 계획을 다른 파일로 바꿔 넣은 Job, 계획 파일이 둘 있는 Job을 보관소에서 복원 | 원래 따르던 계획에 연결됨. 고치기 전에는 다른 계획에 연결됐다 |
| 보관소를 잃었을 때 | 보관소를 비우고 DB의 원문만으로 복원 | 계획 사본·장비 XML·NC가 돌아오고 연결도 같음 |
| 원문이 바뀌었을 때 | DB의 계획 원문을 한 글자 고침 | 무결성 검사가 어느 Workplan인지 알림. 복원에는 쓰지 않음 |
| 무결성 검사의 메모리 | 2MB 원문 24건을 검사하며 최대 사용량을 잼 | 다섯 건분 아래 |
| NC 없는 `계획 + TDMS` | 같은 TDMS를 계획과 함께 넣은 Job과 계획 없이 넣은 Job을 비교 | 절삭 이동거리·이동거리·절삭시간·시각이 모두 같음. 계획 거리는 가공 구간에만 있음 |
| 파일이 오는 순서 | P4의 24가지 순서 시험을 그대로 실행 | 새 키까지 모두 같음 |
| 시험이 규칙을 놓치지 않는지 | 새 코드를 한 군데씩 틀리게 고친 사본 66개로 시험 실행 | 처음에 12개를 놓쳤다. 있으나 없으나 결과가 같은 코드 두 곳은 지우고, 나머지는 시험을 더해 모두 잡는다 |

- **시험 실행**: `python -m pytest backend/tests/test_stepnc_recovery.py -q` (DB 서버를 쓰지 않는다)
- **실제 MySQL 시험**: `python backend/tests/verify_stepnc_plan.py`가 이 시험도 MySQL로 다시 돌린다. P6의 시험까지 더해져 한 번에 4~5분 걸린다. 여덟 창에서 `1/8`~`8/8`로 나눠 돌리면 45초쯤이다.
- **계획을 없애려면 DB에서 먼저 지운다.** 등록된 계획의 파일만 지우면 몇 초 뒤 되돌아온다. Job 폴더와 같은 규칙이다. 지금은 `DB 테이블` 화면의 `workplan`에서 지울 수 있다. **그 계획에 연결된 Job이 있으면 Job까지 함께 지워지므로**(외래 키의 `ON DELETE CASCADE`) Job이 없는 계획만 지운다. P6의 화면은 계획을 올리고, 고르고, 볼 뿐 지우지는 않는다.
- **Job 폴더의 계획 파일 하나만 지운 것은 되돌리지 않는다.** 원본이 하나라도 남은 Job 폴더는 예전부터 건드리지 않는다. 그래서 계획을 다른 파일로 바꿔 넣을 수 있다.
- **수집기가 꺼져 있을 때 지운 파일은 되돌리지 않는다.** 지워진 순간의 알림으로 움직이기 때문이다(Job 폴더도 같다). 필요하면 복구 ZIP이나 `restore_from_vault.py`를 쓴다.

---

## P6. REST API 및 Streamlit 웹 대시보드 UI 통합

### 6.1 REST API 확장 (`backend/api/`) ✅ 9차 개정에서 구현

| 파일 | 엔드포인트 | 메서드 | 설명 |
| :--- | :--- | :--- | :--- |
| `routers/tools.py` | `/api/v1/tools` | `GET` | 기존 JSON 목록에 `has_spec_xml` 추가 (`?domain=MILLING`, `?include_xml=false` 기본). `tool_domain`·`spec_xml_version`·`spec_xml_sha256`은 P2부터 나온다. 도메인은 `MILLING`/`TURNING`/`COMMON`/`UNKNOWN` |
| `routers/tools.py` | `/api/v1/tools/export/xml` | `GET` | 공구 마스터 전체 `<tool_catalog>` XML 다운로드 (**`/{tool_id}` 라우트보다 먼저 등록**해 가독성·안전성 확보) |
| `routers/tools.py` | `/api/v1/tools/templates/{iso14649_class}` | `GET` | **클래스별 빈 XML 템플릿 다운로드** (`endmill`, `twist_drill`, `touch_probe`, `cutting_component`, `unknown_tool` 등 — `/{tool_id}` 라우트보다 먼저 등록) |
| `routers/tools.py` | `/api/v1/tools/{tool_id}/xml` | `GET` | 개별 공구의 클래스별 ISO 14649 XML(`<endmill>`, `<twist_drill>` 등) 반환 (`Content-Type: application/xml; charset=utf-8`) |
| `routers/parts.py` | `/api/v1/workplans` | `GET` | `?process_type=milling`, `?plan_source=STEPNC_XML` 쿼리 필터 추가. `workplan_id` 순서로 준다(쪽을 나눠 받을 때 빠지거나 겹치지 않는다) |
| `routers/parts.py` | `/api/v1/workplans/{workplan_id}/xml` | `GET` | 해당 Workplan의 STEP-NC XML 반환. STEPNC 계획은 저장된 원본 바이트 그대로, NC 기반 Workplan은 `generated_from="NC"`가 붙은 역생성 XML(P4.6). 응답 헤더 `X-Plan-Source: STEPNC_XML` / `NC`로 어느 쪽인지 알린다 |
| `routers/jobs.py` | `/api/v1/jobs/{job_id}/full` | `GET` | `workplan.plan_source`, `workplan.setup_name`, `files.stepnc_xml_sha256`, `tools[].matches_plan` 추가 |
| `routers/export.py` | `/api/v1/export/all`, `/export/table/{table_name}` | `GET` | `?include_xml=true`일 때만 원문 포함 (P2부터 기본으로 뺀다) |

- **원문 제외 (`backend/api/serializers.py`)는 P2에서 넣었다.** `model_to_dict()`는 `XML_COLUMNS`(`spec_xml`, `tool_spec_xml`, `planned_tool_spec`)와 `DEFERRED_BINARY_COLUMNS`(`stepnc_xml_content`)를 **값을 읽기 전에 이름으로** 거른다. 읽고 나서 거르면 `deferred()` 컬럼을 행마다 따로 `SELECT`한 뒤 버리게 된다(P0-2 실측: `/tools`가 7배 느려진다). `job_to_full_dict()`도 같은 함수를 쓰므로 `/jobs/{id}/full`에도 적용된다.
  - `?include_xml=true`일 때는 `model_to_dict(row, exclude_xml=False)`를 쓰고 쿼리에 `undefer()`를 함께 넣는다. 넣지 않으면 행마다 추가 조회가 난다. 이 옵션이 싣는 것은 `XML_COLUMNS` 세 개다. 계획 원문은 바이너리라 `/workplans/{id}/xml`로만 받는다.
  - **XML로 적을 수 없으면 `409`와 까닭을 준다.** 허용되지 않은 칸에 값이 있는 공구, 워킹스텝이 없는 Workplan이 그렇다.
  - **파일 이름**은 `Content-Disposition`에 RFC 5987로 적는다(`filename*=UTF-8''…`). HTTP 헤더에는 한글을 그대로 넣을 수 없다. 다른 주소의 웹 화면도 읽을 수 있게 `Content-Disposition`과 `X-Plan-Source`를 CORS의 `expose_headers`에 넣었다.
  - `SELECT` 횟수는 `test_api_serializers.py`가 이미 센다. 목록 엔드포인트를 더하면 그 시험에도 더한다.

### 6.2 Streamlit 웹 대시보드 확장 (`frontend/components/`)

1. **공구 마스터 (`frontend/components/tool_master.py`)** ✅ 6차 개정에서 구현:
   - **`파일로 교체` 탭**: XML·CSV·XLSX를 받는다. 틀린 파일이면 줄 번호와 까닭을 보이고, 다른 것을 눌러도 파일을 바꿀 때까지 남겨 둔다. CSV·XLSX로 바꾸면 확장 영역을 이어받은 공구 수를 알린다. **이어받을 수 없는 확장 영역이 있을 때만** 그 공구 목록과 확인란을 띄우고, 확인해야 단추가 켜진다(P3.3). 동의와 확인은 그 파일에만 쓴다. 다른 파일을 올리면 처음부터 다시 받는다.
   - **`공구 추가` 탭**: 공구 종류(29개 클래스와 `cutting_component`·`unknown_tool`)를 고르고 넣는 방법을 정한다.
     - **직접 입력**: 그 종류에 있는 칸만 나온다. 장착 공구의 필수 칸에는 `*`를 붙인다. Enter로는 저장되지 않는다(적다 만 공구가 들어간다).
     - **XML 템플릿**: 빈 템플릿을 내려받아 채워 올린다. 인서트·홀더·추천 절삭조건까지 넣을 때 쓴다.
   - **내려받기**: `현재 공구 마스터 CSV` 옆에 `현재 공구 마스터 XML (ISO 14649)`. XML로 적을 수 없는 공구가 있어도 CSV는 내려받을 수 있다.
   - **상세**: 목록에서 행을 고르면 아래에 그 공구의 XML과, 인서트·홀더·추천 절삭조건이 있으면 요약 표가 나온다. 목록은 캐시하지 않는다. 수집기가 공구 마스터를 바꾼 직후 옛 목록에서 고르면 다른 공구의 XML이 열린다.
2. **데이터 삽입 (`frontend/components/data_upload.py`, 계획을 다루는 부분은 `plan_upload.py`)** ✅ 9차 개정에서 구현:
   - **`CORE_INPUTS` / `missing_core_inputs()` 완화**: 기존에는 `TDMS + NC` 둘 다 필수였으나, **이미 등록된 `STEP-NC Workplan` 선택 + `TDMS`** 업로드 시 NC 없이도 허용하도록 분기한다.
   - **계획 선택은 파일 복사로 저장한다**: 현행 흐름은 `create_upload_job()`으로 Job을 만든 뒤 파일을 Job 폴더에 놓아 수집기가 처리하게 한다. 계획을 선택한 경우에도 같은 흐름을 따른다 — 선택한 계획의 원문(`stepnc_xml_content`)을 그 Job의 `XML/`에 놓는다. 화면 코드가 `job.workplan_id`를 직접 쓰지 않는다(원칙 7).
     - 계획 파일을 **가장 먼저** 놓는다. 수집기가 계획을 먼저 읽으면 NC로 워킹스텝을 만들었다가 바꾸는 일이 없다. 계획을 놓지 못하면 나머지 파일도 놓지 않고 멈춘다.
     - Job이 따르던 계획을 바꿀 때는 앞 계획의 파일을 보관소에 넣은 뒤 지운다. 보관소에 넣지 못하면 바꾸지 않는다. 장비 XML은 건드리지 않는다.
     - 이미 따르는 계획을 다시 고르면 할 일이 없다고 보고 파일을 쓰지 않는다. 계획만 고르고 다른 파일 없이 올려도 된다(이미 있는 NC Job을 계획에 연결할 때).
   - **비교해서 알리는 것**: 계획의 프로그램과 TDMS에 기록된 프로그램, 계획의 공구와 고른 공구(`matches_plan`과 까닭), NC를 함께 올렸을 때 NC에만 또는 계획에만 있는 T번호. 막지는 않는다.
   - **`_save_part_stock()` 안내**: 소재 크기를 바꾼 뒤 그대로 둔 계획의 수는 P4에서 안내하게 했다.
   - 상단의 `업로드 목적` 라디오로 나눈다. 탭은 고르지 않은 쪽도 그려서 쓰지 않았다.
     - **가공 실행 데이터 (기존)** — `TDMS + NC` (또는 기존 `STEP-NC Workplan` + `TDMS`, 선택적으로 STEP-NC XML 첨부). STEP-NC XML 첨부 시 즉시 XSD 검증 → 공구 목록/워킹스텝 프리뷰 → `tool_picker` 자동 연동. 계획 선택과 XML 첨부는 둘 중 하나만 받는다(Job `XML/`에 계획 XML은 하나).
     - **공정계획(STEP-NC XML) 선등록** — TDMS 없이 `Project / Part`를 선택(또는 신규 입력)하고 `<step_nc_plan>` XML만 업로드. 저장 전 파싱 프리뷰를 보여 준 뒤 `STEPNC_Plans/`에 저장하여 즉시 DB에 반영. 프리뷰 항목:
       - 소재 크기 — Part에 이미 값이 있고 XML과 다르면 **불일치 경고**("Part에 등록된 값이 유지됩니다")
       - 형상 수, 워킹스텝 수, 공구별 `matches_plan` 결과(T번호에 장착된 공구와 계획 공구의 일치 여부)
       - 처리 결과 예고 — "새 계획으로 등록" / "이미 등록된 계획과 같음(변경 없음)" / "같은 이름의 기존 계획을 교체(연결된 Job 없음)" / "같은 이름의 기존 계획은 Job N건이 사용 중이라 새 버전으로 추가" 중 하나. 사용자가 고르는 덮어쓰기 옵션은 두지 않는다(P4.5). 예고는 `foresee_plan()`이 하고 DB와 폴더를 바꾸지 않는다
       - 프로젝트·부품을 고르지 않았으면 XML에 적힌 이름으로 채우는 단추. 이름이 다르면 고른 쪽에 넣는다고 알린다. 부품이 다른 프로젝트에 등록돼 있으면 막는다(부품 이름은 하나뿐이다)
       - 받을 수 없는 파일이면 줄 번호와 까닭. 폴더에도 두지 않는다
3. **계층형 마스터 데이터 (`frontend/components/master_tree.py`, 그림은 `toolpath_view.py`)** ✅ 9차 개정에서 구현:
   - **Workplan 조회 (`WORKPLAN_QUERY`)**: `FROM workplan w JOIN job j`(**INNER JOIN**)를 **`LEFT JOIN job j`**로 바꾸고, `WHERE`에 **`AND (j.job_id IS NOT NULL OR w.plan_source = 'STEPNC_XML')`**를 더했다.
     - `LEFT JOIN`만 하면 선등록 계획이 보이게 되지만, 지금까지 `INNER JOIN`이 가려 주던 **Job 없는 NC Workplan·임시 Workplan**(수집 도중의 중간 상태, 정리 전 잔재)까지 함께 나타난다. 조건을 붙여 "Job이 있거나, STEPNC 계획이거나"만 보이게 한다.
     - Job 수까지 한 번에 세려고 `SELECT DISTINCT`를 `GROUP BY`로 바꿨다. XML 원문 컬럼은 넣지 않는다.
   - Workplan 헤더에 출처 배지 표시: `STEP-NC XML` (파랑) / `NC` (회색), 셋업명(`SETUP_TOP`), 버전(`v1.0`), 실행 Job 수 표시(0건이면 "Job 없음 (선등록)").
   - **기존 표시 규칙을 따른다**: 워킹스텝 표의 값은 영문 또는 DB 원문 그대로 쓰고(한글 라벨로 바꾸지 않는다), 공구는 한 칸(`T번호 · ISO class · Ø · flutes`)에 넣으며, 이름이 있는 목록(Workplan·계획 파일·공구)은 `natural_sort`를 거친다. 같은 `program_code`의 NC Workplan과 STEPNC Workplan이 나란히 있을 수 있으므로 정렬은 `program_code` 자연 정렬 → `plan_source` → `workplan_id` 순으로 한다.
   - Workplan 우측에 **`STEP-NC XML 보기 / 다운로드`** 버튼 배치 (원본 또는 역생성 XML 즉시 확인·내려받기).
   - `WORKINGSTEP_QUERY` 및 표 확장:
     - 기존 15개 열 유지 + STEPNC 계획일 때만 `plan_step_id`(WS01) · `allowance`(mm) · `plan_note` 열 표시. `WORKINGSTEP_QUERY`에 `planned_tool_spec`·`spec_xml` 원문 컬럼을 넣지 않는다(익스팬더를 열 때 그 스텝 하나만 따로 조회).
     - `toolpaths` JSON은 NC·STEPNC 모두 같은 9개 키이므로 패스 표시는 기존 코드를 그대로 쓴다.
     - `워킹스텝 자세히 보기`에서 스텝을 고르면 그 스텝의 `setup_info`, `plan_note`, `planned_tool_spec` XML, 패스별 표, **2D/3D 툴패스 그림**이 나온다. `<moves>` 좌표는 DB 컬럼에 없으므로 고를 때 `stepnc_xml_content` 원문에서 그 스텝만 읽는다(`toolpath_moves()`). 읽은 좌표는 원문의 SHA-256과 함께 기억해, 계획이 수정본으로 바뀌면 다시 읽는다. NC Workplan은 좌표가 NC 파일에 있으므로 이 그림이 없다.
4. **다운로드 센터 (`frontend/components/download_center.py`) & ERD (`frontend/erd_component.py`)** ✅ 9차 개정에서 구현:
   - 선택 범위 ZIP을 만들 때 `STEPNC_Plans/*.xml`(처음부터 켜짐), NC로 만든 공정계획 XML, `공구 마스터.xml`을 고른다. XML로 만들 수 없는 것은 빼고 이름과 까닭을 화면에 보인다. ZIP을 수집 폴더에 그대로 풀어도 NC로 만든 XML이 계획이나 Job이 되지 않는다. Job ZIP에는 그 Job `XML/`의 계획 사본이 폴더째 들어가므로 별도 처리가 필요 없다. NC Workplan의 역생성 XML을 ZIP에 넣을 때는 파일 이름에 `_generated_from_NC`를 붙여 원본 계획 파일과 구분한다.
   - `erd_component.py`의 `tool`·`workplan`·`workingstep`·`workplan_file_archive` 설명 문구 갱신.
5. **DB 테이블 (`frontend/components/db_explorer.py`)** ✅ 9차 개정에서 구현:
   - **원문 컬럼을 빼고 읽는다**: `SELECT *`는 `deferred()`와 관계없이 XML 원문과 `LONGBLOB`을 모두 가져온다. 열 이름을 지정해 `serializers.py`의 `XML_COLUMNS`와 바이너리 형식의 칸을 뺀다. 뺀 칸의 이름을 표 위에 적고, `원문 내려받기`에서 칸과 행을 골라 하나씩 받는다.
   - **비밀번호와 로그인 토큰의 해시**(`SENSITIVE_COLUMNS`)는 표에도 내려받기에도 넣지 않는다.
   - 기본 키 순서로 읽는다. 편집은 표의 몇 번째 행인지로 고칠 행을 찾으므로 순서가 정해져 있어야 한다.
   - **공구 제원을 고쳐 저장하면 XML도 그 자리에서 다시 적는다** ✅ 6차 개정에서 구현: 편집 모드는 `tool` 행을 직접 `UPDATE`하므로 `spec_xml`이 옛 값으로 남는다. 같은 트랜잭션 끝에서 `backfill_spec_xml()`(P3.4-6)을 부르고, XML로 적을 수 없게 된 공구가 있으면 저장 뒤 화면에 이름과 까닭을 보인다.
6. **Job 화면 (`frontend/components/job_workspace.py`, `tool_picker.py`)** ✅ 9차 개정에서 구현:
   - **`NC 데이터 원본 조회`는 그 Job 폴더의 NC를 먼저 보인다.** 한 계획을 여러 Job이 쓰면 `workplan_file_archive`의 NC는 그중 한 Job의 것이다. 폴더와 보관소에 NC가 없을 때만 보관된 NC를 보인다.
   - 공구 표 아래에 계획의 공구와 다른 공구를 까닭과 함께 적는다. NC를 따르는 Job에는 나오지 않는다.

### 6.3 공구 마스터 화면 구현 결과 (2026-12-27)

시험은 실험실 DB 백업을 옮긴 임시 MySQL 8.0.46과 임시 보관소에서 했다. 실험실 DB와 보관소에는 손대지 않았다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 화면 전체 흐름 | 대시보드를 띄우고 로그인해 Edge로 조작 | 폼과 채운 템플릿으로 공구 추가, 틀린 값 안내, CSV·XML 내려받기, 홀더를 잃는 CSV의 두 번째 확인, 교체가 모두 규칙대로 됨 |
| 내려받은 XML을 그대로 다시 올리기 | 같은 화면에서 | 다시 내려받은 XML이 바이트까지 같음. 워킹스텝 34개의 연결 유지 |
| 두 번 누르기 | 브라우저에서 `공구 추가`를 두 번 누름. 임시 MySQL에서 같은 공구를 동시에 두 번 넣음 | 하나만 들어감 |
| 정렬한 목록에서 고르기 | 직경으로 정렬한 뒤 첫 행을 누름 | 누른 행의 공구가 열림 |
| `DB 테이블`에서 고치기 | 임시 MySQL에서 직경과 코너 R을 고쳐 저장 | XML이 새 제원으로 바뀌고, 드릴에 적은 코너 R은 까닭이 화면에 나옴 |
| 기존 MySQL 시험 | `verify_tool_master_xml.py`(36항목), `verify_tool_csv.py`(31), `verify_schema_patch.py`(32), `verify_reset.py`(33), `verify_e2e_cutting_conditions.py` | 모두 통과 |
| 시험이 규칙을 놓치지 않는지 | 새 코드를 한 군데씩 틀리게 고친 사본 65개로 시험 실행 | 처음에 3개를 놓쳐 시험과 코드를 고쳤고, 지금은 모두 잡음 |

- **시험 실행**: `python -m pytest backend/tests/test_tool_master_screen.py -q`(브라우저와 DB 서버를 쓰지 않는다). `streamlit`이 필요하다.
- **공구를 고치거나 지우는 화면은 없다.** 지금처럼 공구 마스터를 내려받아 고쳐 올린다.
- 이때 남아 있던 REST API와 나머지 화면은 9차 개정에서 만들었다(6.4).

### 6.4 P6 나머지 구현 결과 (2026-12-27)

시험은 DB를 쓰지 않는 단위 시험, 임시 MySQL 8.0.46, 임시 폴더로 켠 실제 수집기·TDMS 변환기·대시보드·API 서버에서 했다. 실험실 DB·보관소·수집 폴더에는 손대지 않았다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 선등록 | Edge로 로그인해 XML을 올림. 목록에 없는 프로젝트와 부품 이름을 직접 입력 | 틀린 파일은 줄 번호와 까닭이 나오고, 맞는 파일은 예고대로 새 부품과 계획이 등록됨 |
| `등록된 계획 + TDMS`로 Job 만들기 | 같은 화면에서 NC 없이 올림 | 수집기가 Job을 계획에 연결하고 TDMS를 변환함. 공구 지정도 계획의 T번호로 들어감 |
| Job의 계획 바꾸기 | 수집기를 켜 놓고 화면에서 XML 첨부로 한 번, 등록된 계획으로 한 번 바꿈 | 두 번 다 연결이 옮겨지고, 앞 계획의 파일은 되살아나지 않음 |
| 예고가 실제와 같은지 | 계획 넷을 이름 셋으로 아무렇게나 올리고, Job에 쓰고, 파일을 지우기를 12가지 난수로 14번씩 | 매번 예고와 결과가 같음 |
| 툴패스 그림 | 밝은 화면과 어두운 화면에서 2D와 3D를 눈으로 확인. 좌표의 길이·시작점·끝점을 `toolpaths`와 비교 | 맞음. 3D에서 소재 아래쪽이 잘리던 것과 `시작` 글자가 선과 겹치던 것을 고침 |
| 내려받기 | 브라우저로 받은 계획 XML, ZIP 안의 계획, `DB 테이블`의 원문, API의 `/workplans/{id}/xml`을 올린 파일과 비교 | 바이트까지 같음 |
| 원문을 읽지 않는지 | 계층 화면과 모든 테이블을 열며 나간 SQL을 기록 | 원문과 해시 칸을 읽는 문장이 없음 |
| 실제 MySQL | 공정계획 시험 426건을 MySQL로 실행 | 모두 통과. 셋업 정보의 순서가 뒤섞이는 것을 여기서 찾아 고침 |
| 시험이 규칙을 놓치지 않는지 | 새 코드를 한 군데씩 틀리게 고친 사본 90개로 시험 실행 | 처음에 17개를 놓쳐 시험을 더했고, 지금은 모두 잡음 |

- **시험 실행**: `python -m pytest backend/tests/test_api_xml_endpoints.py backend/tests/test_stepnc_preview.py backend/tests/test_plan_screens.py backend/tests/test_plan_views.py -q` (브라우저와 DB 서버를 쓰지 않는다). 화면 시험에는 `streamlit`과 `plotly`가 필요하다.
- **실제 MySQL 시험**: `python backend/tests/verify_stepnc_plan.py`.
- **`데이터 삽입`에서 공정계획을 고르지 않으면 예전과 같다.** 놓이는 파일도, 새 Job에 TDMS와 NC가 모두 필요하다는 규칙도 그대로다.
- **목록은 60초까지 예전 것일 수 있다.** 그 사이 수집기가 계획을 바꿨으면, 고른 계획의 해시가 달라진 것을 알아채고 다시 고르라고 한다.
- **계획을 지우는 화면은 없다.** 없애려면 `DB 테이블`에서 지운다(5.6의 주의를 먼저 읽는다).
- **P7에서 한 일**: `verify_e2e_stepnc_xml.py`, `README.md`와 `docs/gemini.md`, 인스톨러 빌드와 업그레이드 시험([7.4](#74-p7-구현-결과-2026-12-27)).

---

## P7. 테스트 스위트 · 기존 데이터 검증 · 배포 인스톨러 반영

### 7.1 자동화 테스트 구축 (`backend/tests/`)

| 테스트 파일 | 검증 내용 | 실행 환경 |
| :--- | :--- | :--- |
| **`test_iso14649_tool_schema.py`** (P1, 작성됨) | 공구 XSD·템플릿·카탈로그 예제: 29개 클래스, 허용/금지 표 31종 × 23칸, 열마다 값의 범위 = CSV 검사, XML 전용 칸(인서트·홀더·추천조건)의 규칙, CSV 50행 CSV → XML → CSV 바이트 동일, 빈 템플릿은 거부·채우면 통과, 파일 이름이 공구 마스터 힌트에 걸리지 않음 | 없음 |
| **`test_iso14649_plan_schema.py`** (P1, 작성됨) | 공정계획 XSD·예제: `workingstep` 20개 열 왕복(실측 NC 3개 + 시험용 NC 12개 + 옛 행), NC 파서의 형상·공정·전략 이름이 XSD에 모두 있음, 태그·속성마다 필수/선택·반복·받는 값(`fixtures/milling_plan_every_field.xml`), 참조·중복·루트 규칙, 예제 계획 = 실제 `O0911` NC | SQLite |
| **`test_schema_patch.py`** (P2, 작성됨) | `models.py` = V3.3.4 구조 + `PENDING_COLUMNS`(형식·NULL·기본값·설명·순서), 한 컬럼 실패·잠긴 표·다른 서비스가 먼저 붙인 컬럼·연결 끊김·없는 테이블·옛 공구 구조에서의 동작과 안내, 채우기 규칙, CP949 출력, 명령 종료 코드 | SQLite |
| **`test_api_serializers.py`** (P2, 작성됨) | `deferred()` 컬럼과 제외 이름이 같음, 행이 늘어도 `SELECT` 횟수가 그대로, 응답에 원문이 없음. **`deferred()` 컬럼을 더하면 이 시험의 목록에도 더한다** | SQLite |
| **`verify_schema_patch.py`** (P2, 작성됨) | 시험용 DB에서 V3.3.4 → 지금 구조로 올려 봄: 자료 보존, 새로 만든 DB와 구조 비교, 한 컬럼 실패, 잠긴 표, 네 서비스 동시 기동, 옛 공구 구조 옮기기 | 실제 MySQL (원래 DB는 구조만 읽음) |
| **`test_tool_xml.py`** (P2·P3, 작성됨) | 공구 하나와 카탈로그를 적고 읽는 규칙: 표기·순서·빈칸·거부, 도메인, 틀린 파일마다 줄 번호 안내(허용되지 않은 칸, 장착 직경 누락, 중복 T번호와 `T00`, 숫자 칸과 글자 칸의 `None`·`[]`, 네임스페이스가 붙은 태그, 외부 엔티티, 크기 상한), 프로브의 기본값은 장착일 때만, 보기만 다른 파일은 같은 해시, 확장 영역 승계와 유실 목록, `identity_hash()`, `backfill_spec_xml()`(멱등, 고친 제원 따라가기, 적을 수 없는 행 비우기), `lxml`이나 XSD가 없을 때 | SQLite |
| **`test_tool_master_xml.py`** (P3, 작성됨) | 공구 마스터 전체의 흐름: CSV 50행 → DB → XML → DB → CSV 바이트 동일, CSV로 바꿀 때 확장 영역 승계와 거부, 틀린 파일은 DB 변경 0건, 보관소 정본(쓰는 순서, 없을 때 만들기, CSV와 같은 수정 시각), 감시 폴더(같은 내용 건너뛰기, 확장 영역만 바뀐 파일 감지, 루트 위치·루트 태그·이름 힌트, 켤 때 XML 우선), 보관소 복원, Job 지정의 `tool_spec_xml`과 재연결, `matches_plan`, 공구 하나 더하기(이미 이어진 연결 유지, 중복 거부) | SQLite |
| **`test_tool_master_screen.py`** (P6, 작성됨) | 공구 마스터 화면을 Streamlit `AppTest`로 그려서 파일을 올리고 · 확인란을 누르고 · 폼을 채워 본다: 확인하기 전에는 교체되지 않음, 틀린 곳 안내, 확장 영역을 버릴 때의 두 번째 확인, 종류마다 나오는 칸, 채운 템플릿, 내려받는 내용, 고른 공구의 XML. `DB 테이블`에서 고친 공구의 XML도 본다 | SQLite + AppTest |
| **`verify_tool_master_xml.py`** (P3, 작성됨) | 원래 DB의 공구·워킹스텝·Job 지정을 시험용 DB에 옮겨 놓고 왕복, 감시 폴더, 승계와 거부, 틀린 파일, 제원만 고친 공구, 동시에 바꾸기, 제원이 같은 공구 가리기, 공구 하나 더하기(동시에 두 번 포함)를 확인 | 실제 MySQL (원래 DB는 읽기만 함) |
| **`test_xml_safe.py`** (P0-3·P3, 작성됨) | ① `canonical_sha256()`: 들여쓰기·한 줄·속성 순서·CRLF가 다른 네 파일의 해시 동일, 숫자 표기(`12.000`/`12`)는 다름(공구 `spec_xml`은 재직렬화로 흡수) ② `safe_xml_parser()`: 외부 엔티티·DTD·네트워크 차단, 크기 상한 ③ `peek_root_tag()`가 파일 전체를 읽지 않음 ④ 원본 바이트 SHA-256(`integrity.sha256_bytes`)과 정규형 해시가 서로 다른 값이며 각각 맞는 컬럼에 들어감 ⑤ 장비 XML을 예전 파서와 똑같이 읽음(인코딩 세 가지) ⑥ 표준 라이브러리 XML 파서를 쓰는 코드가 없음 | 없음 (순수 함수) |
| **`test_stepnc_xml_parser.py`** (P4, 작성됨) | 종류 판별 11가지, 예제 계획의 모든 값, 계산으로 채우는 값(원호·이어지는 패스·형상 번호), 틀린 파일마다의 한국어 안내, `"None"`/`"[]"` 어댑터, 실제 수집기로 넣는 흐름(신원과 수정본, 파일 도착 순서 24가지, 같은 프로그램의 NC Workplan, 한 계획을 쓰는 두 Job, Job 0건 계획의 생존, 소재 채우기, 보관소 복원, 동시에 넣기), 공구 마스터 오투입 차단, 내보내기와 재투입 거부, `master_tree`가 두 종류를 같은 코드로 그림. 규격의 필수 태그 표가 `test_iso14649_plan_schema.py`와 어긋나지 않는지도 본다 | SQLite |
| **`test_stepnc_recovery.py`** (P5, 작성됨) | 한 폴더의 장비 XML과 계획을 가려 찾고 되돌리기, 부품 폴더의 계획을 원본·보관소·DB 순으로 되돌리기(깨진 것·다른 계획은 쓰지 않음), 파일부터 전체 폴더까지 지웠을 때의 자동 복원(Job 0건 포함, Windows가 알리는 방식 그대로), 실제 watchdog으로 파일 이름 바꾸기와 계획 바꿔 넣기(두 순서), 복구 ZIP과 보관소로 새 DB를 다시 채워 비교, 한 계획을 쓰는 Job들의 NC, 원문 무결성 검사와 메모리, 가공 구간의 계획값 | SQLite 인메모리, 임시 폴더 |
| **`test_stepnc_preview.py`** (P6, 작성됨) | 저장하기 전의 예고가 실제 결과와 같음(난수 12가지 × 14번), 예고는 DB와 폴더를 바꾸지 않음, Job 폴더에 계획 놓기와 바꾸기, 툴패스 좌표(원호 아홉 가지, 모르는 시작점, 스텝 순서)가 `toolpaths`와 맞음, 내려받을 파일 이름, 계획이 부르는 공구 | SQLite 인메모리, 임시 폴더 |
| **`test_plan_screens.py`** (P6, 작성됨) | `데이터 삽입` 화면을 `AppTest`로: 선등록(미리보기, 예고, 부품과 다른 점, 넣을 수 없는 파일과 이름), Job이 따를 계획을 고르고 첨부하고 바꾸기, NC 없이 Job 만들기, 프로그램과 공구 비교, 계획을 고르지 않은 업로드는 예전과 같음 | SQLite + AppTest, 실제 수집기 코드 |
| **`test_plan_views.py`** (P6, 작성됨) | 계층 화면(Job 없는 계획, 정렬, 출처 표시, XML 보기, 스텝 하나의 셋업·공구·패스·그림), 툴패스 그림, 다운로드 센터(계획만 있는 부품, ZIP에 든 것, 만들지 못한 것의 안내), `DB 테이블`(모든 테이블에서 원문과 해시를 읽지 않음, 한 행씩 내려받기, 편집할 행), Job 화면의 NC | SQLite + AppTest |
| **`verify_stepnc_plan.py`** (P4, 작성됨) | 원래 DB의 NC Workplan을 모두 내보내 왕복, 같은 프로그램의 계획을 나란히 넣기, 동시에 넣기, 공정계획 시험 여섯 파일 전부를 MySQL로 | 실제 MySQL (원래 DB는 읽기만 함) |
| **`test_job_folders.py`** (P5 준비, 작성됨) | 폴더 하나 = Job 하나: 폴더 12개를 여섯 가지 순서로, 폴더 4개를 24가지 순서로 넣어도 Job이 합쳐지지 않음, 보관소에서 새 DB로 복원, 업로드 화면이 고르는 폴더 번호(`AppTest`), 폴더를 지웠을 때 복원할 Job, 임시 Workplan을 함께 쓰는 Job들 | SQLite 인메모리, 임시 폴더 |
| **`test_job_nc.py`** (P5 준비, 작성됨) | Job마다 자기 NC: 이름이 같고 내용이 다른 NC를 24가지 순서로(TDMS 변환이 파일마다 뒤따를 때와 끝에 한 번 돌 때), NC를 고쳤을 때, 한 폴더에 NC가 여럿일 때 24가지 순서로, NC가 보관소에만 있거나 백업 이름으로만 남았을 때 다시 켜기, 장비 XML이 섞일 때, 섞인 DB 고치기, 보관소 복원, 변환하는 동안 NC가 올 때, 끝없이 다시 변환하지 않는지, 공정계획의 신원 | SQLite 인메모리, 임시 폴더 |
| **`verify_job_folders.py`** (P5 준비, 작성됨) | 여러 화면이 동시에 새 Job을 만들기, 대소문자만 다른 폴더, 바꾸는 길마다 부품의 잠금을 기다리는지, NC를 넣는 동안 TDMS 변환과 화면의 저장이 함께 돌기, 위 두 시험 전부를 MySQL로 | 실제 MySQL (원래 DB는 읽기만 하고 시험용 스키마를 만들었다 지운다) |
| **기존 테스트 (무수정 통과)** | `test_pipeline_two_files.py`, `test_nc_workingstep_sync.py`, `test_tool_assignment.py`, `test_tool_master_parse.py` 등 기존 파이프라인 테스트가 **한 줄도 고치지 않고** 통과해야 한다. 보호 가드는 `plan_source='STEPNC_XML'`일 때만 작동하므로 NC 경로의 동작이 달라지면 가드 범위가 잘못된 것이다. 예외는 `test_tdms_cycle.py`의 준비 함수 하나다. 실제 PC의 수집 폴더를 읽지 않게 임시 폴더를 보게 했고, 확인하는 내용은 그대로다 | SQLite |
| **`test_api_xml_endpoints.py`** (P6, 작성됨) | 실제 앱에 HTTP 요청을 보내 `/tools/templates/{iso14649_class}`(31종), `/tools/{id}/xml`, `/tools/export/xml`, `/workplans/{id}/xml`, `/tools?include_xml=`, `/export/all`의 상태·헤더·본문을 확인: 주소가 겹치지 않음, 한글 파일 이름, 409의 까닭, 거르기, 원문은 달라고 할 때만, 행이 늘어도 `SELECT` 횟수가 그대로. `TestClient`에 필요한 `httpx`를 더하지 않으려고 ASGI를 직접 부른다 | SQLite |
| **`verify_tool_csv.py`** (P2에서 수정됨) | 신규 4개 컬럼의 **위치**(`memo` 뒤, `created_at` 앞)·타입·기본값이 `models.Tool` = DDL = 실제 `tool` 테이블에서 일치([9]·[10]), [1]은 `TOOL_XML_COLUMNS`를 뺀 뒤 `TOOL_COLUMNS`와 일치, CHECK 식 불변, CSV 바이트 동일성 유지 | 실제 MySQL |
| **`verify_e2e_stepnc_xml.py`** (P7, 작성됨) | 시험용 설치본에서 처음부터 끝까지: DB 구조와 모든 공구의 `spec_xml` → 감시 폴더의 공구 마스터 XML 반영과 되돌리기 → 공정계획 선등록(틀린 파일 거부 포함)과 `master_tree` 노출 → 계획 + TDMS로 Job 만들기, 연결, 계획 바꾸기 → 파일 이름을 바꿔 저장한 공구 마스터와 손으로 바꿔 넣은 계획 → NC Job과 내보내기의 XSD 검증·왕복, API 응답의 바이트 비교 → 12차 개정에서 더한 표준 형식(표준 형식의 계획으로 바꾸기, 외부 표준 파일의 등록, 게이지 길이를 넣기 전후의 내려받기) → **DB와 폴더를 지우고 보관소로 되돌려 재수집해 같은 계획·연결·워킹스텝 재현** → 정리한 뒤 원래 행과 파일이 그대로인지. 1분쯤 걸린다 | 실제 MySQL (**시험용 설치본만**, 아니면 시작하지 않음) |

> **실행 주의**
>
> - `verify_e2e_cutting_conditions.py`는 운영 DB에 테스트 부품을 만들었다 지운다. `verify_e2e_stepnc_xml.py`는 공구 마스터를 바꿨다 되돌리므로 시험용 설치본에서만 돈다. `python installer\build_installer.py --test`로 만든 설치 파일을 설치한 뒤 `python backend\tests\verify_e2e_stepnc_xml.py <설치 폴더>`로 실행한다.
> - `verify_schema_patch.py`, `verify_tool_master_xml.py`, `verify_stepnc_plan.py`, `verify_job_folders.py`, `verify_reset.py`는 같은 서버에 시험용 DB를 따로 만들어 쓰고 지운다. 원래 DB는 읽기만 한다.
> - 기존 관례 그대로: `test_controller_integration.py`는 실제 DB를 건드리므로 일괄 실행에서 제외하고, `test_tdms_alignment.py`는 `pytest`가 아니라 `python`으로 실행한다.

### 7.2 의존성 및 인스톨러(`installer/`) 반영

- **XML 라이브러리: `lxml` 확정** (P0-1에서 Python 3.14 `win_amd64` wheel `lxml-6.2.1-cp314-cp314-win_amd64.whl` 확인)
  - **아래 파일들은 P3에서 고쳤고, 인스톨러는 P7에서 빌드했다.** P3의 코드는 `lxml`을 import하므로, 동봉 파이썬에 `lxml`이 없으면 수집기가 뜨지 않는다.
  - `lxml`은 C 기반(`libxml2`)이라 **XSD 1.0 검증, C14N 정규화, XPath 1.0, 외부 엔티티 차단**을 단일 wheel로 제공한다.
  - `installer/requirements-runtime.txt`에는 다른 패키지와 같이 **버전을 고정**해 `lxml==6.2.1`을, `tools/requirements.txt`에는 `lxml>=6.2.1`을 넣었다. 런타임 파일은 ASCII만 쓴다(파일 머리말의 cp949 주의).
  - `installer/setup_target.py`의 `REQUIRED_MODULES`와 `installer/build_installer.py`의 `RUNTIME_SMOKE`에 `"lxml.etree"`를 넣었다. `RUNTIME_SMOKE`는 import뿐 아니라 XSD 검증과 `c14n2`·`strip_text=True`의 결과까지 본다(정규형 해시가 이 옵션에 달려 있다).
  - **XLSX 읽기에 미치는 영향 (확인 완료)**: `openpyxl`은 `lxml`이 설치돼 있으면 자동으로 그것을 쓴다. `lxml`을 넣는 릴리즈부터 공구 마스터 XLSX를 읽는 엔진이 바뀐다는 뜻이다. 두 엔진으로 공구 마스터 50행을 읽어 비교했고 결과가 같았다(실측). 코드를 고칠 것은 없다.
  - **XSD 파일 검사**: `setup_target.py verify`가 `docs/schemas/`의 XSD 두 개가 설치 폴더에 있고 실제로 읽히는지 확인한다(`check_xml_schemas()`). 스테이징 목록은 `git ls-files --cached --others --exclude-standard`에서 나오므로 XSD·템플릿·예제가 `.gitignore`에 걸리지 않아야 한다.
  - **빌드 (완료)**: `python installer\build_installer.py --rebuild-runtime`으로 동봉 파이썬(`stage/runtime`)을 새로 만들어 `lxml 6.2.1`을 넣었다. 빌드는 `requirements-runtime.txt`의 내용이 지난번과 다르면 옵션이 없어도 동봉 파이썬을 다시 만든다.
- **기존 현장 PC 업그레이드**:
  - `Setup_ManufacturingDB_v*.exe` 실행 → `setup_target.py`가 `ensure_schema()` + `sync_column_comments()`를 자동 수행 → 기존 밀링 데이터 100% 유지 + 즉시 XML 기능 활성화.
  - `schema` 단계가 컬럼과 XML을 채우고 보관소의 `공구 마스터.xml`을 만든다. `verify` 단계는 컬럼이 빠졌거나 XSD를 읽을 수 없으면 실패로, XML이 빈 공구나 보관소 정본이 없으면 주의로 알린다.
  - **업그레이드 시험은 이전 판(V3.3.4) 설치본 위에 새 인스톨러를 덮어 실행해서** 한다. 신규 설치만 시험하면 `ALTER … AFTER`·백필·컬럼별 독립 실행 경로를 한 번도 지나지 않는다.
  - 판을 되돌리는 경우(V3.3.4 재설치): 추가된 컬럼은 남아도 이전 판 코드에 영향이 없다(이전 판은 `TOOL_COLUMNS` 21개만 명시해 읽고 쓴다). 다만 이전 판으로 공구 마스터를 교체하면 `spec_xml`이 `NULL`로, `tool_domain`이 `UNKNOWN`으로 들어가므로, 다시 올린 뒤 `spec_xml IS NULL` 재시도 백필(P2.4)이 채운다. STEPNC 계획에 연결된 Job이 있는 상태에서 이전 판을 돌리면 보호 가드가 없어 P4.5의 규칙이 지켜지지 않으니, 되돌리기 전에 그 사실을 확인한다.

### 7.3 문서 동기화

아래는 모두 반영했다(10차 개정).

- `README.md`: 주요 기능(ISO 14649 XML 공구·공정계획), 디렉터리 구성(`docs/schemas/`, `tool_xml.py`, `stepnc_xml_parser.py`), REST API 엔드포인트, 릴리즈 노트 갱신.
- `docs/gemini.md`: 테이블 컬럼 명세, XML 3종 분기 흐름, `plan_source` 보호 규칙(`is_protected_plan`), Job ↔ 계획 연결 규칙(Job `XML/` 사본), 두 가지 해시 정의 갱신.
- 릴리즈 노트에 동작이 달라지는 항목을 따로 적는다: ① 하위 폴더의 공구 마스터 이름 파일은 더 이상 반영되지 않음 ② 클래스에 맞지 않는 칸에 값이 있거나, 제어 문자가 들었거나, 제원이 하나도 없는 공구 행은 CSV에서도 거부됨 ③ 인서트·홀더 정보가 있는 공구를 CSV로 지우거나 제원을 고치면 거부됨 ④ 보관소에 `공구 마스터.xml`이 함께 생기고 복원은 `.xml` 우선 ⑤ 대시보드에서 공구를 하나씩 추가하고 XML로 올리고 내려받을 수 있음 ⑥ REST API의 공구·부품·Workplan·Workingstep 응답과 `/export/all`, Job의 공구 목록에 새 키가 늘어남(기존 키와 값은 그대로) ⑦ 폴더 번호와 `job_id`가 다른 Job이 서로 섞이지 않음. 새 Job의 폴더 번호는 그 번호를 이미 쓰고 있으면 `job_id`와 다를 수 있음 ⑧ 이름이 같고 내용이 다른 NC를 쓴 Job은 Workplan을 따로 가짐. 한 Job 폴더에 NC가 여럿이면 TDMS에 기록된 프로그램과 이름이 같은 NC를 쓰고, NC가 바뀌면 TDMS를 다시 변환함 ⑨ 감시 폴더에서 프로젝트 폴더를 통째로 지워도 자동으로 되돌아옴 ⑩ 등록된 공정계획의 파일을 `STEPNC_Plans/`에서 지우면 되돌아옴(없애려면 DB에서 먼저 지운다) ⑪ 전체 복구 ZIP에 공정계획과 `공구 마스터.xml`이 들어감 ⑫ `데이터 삽입`에서 공정계획을 먼저 등록할 수 있고, 계획을 고른 Job은 NC 없이도 만들 수 있음 ⑬ `계층형 마스터 데이터`에 Job이 없는 계획도 나오고, 계획의 툴패스를 그림으로 볼 수 있음 ⑭ 데이터 다운로드의 ZIP에 등록된 공정계획이 기본으로 들어감 ⑮ `DB 테이블`에서 원문 칸과 비밀번호 해시가 보이지 않음(원문은 한 행씩 내려받기) ⑯ Job 화면의 NC 원본은 그 Job 폴더의 NC를 먼저 보임
- 판 번호 일치 검증: `python -m pytest backend/tests/test_release_version.py -q` 통과.

### 7.4 P7 구현 결과 (2026-12-27)

시험용 설치본(`D:\` 아래의 임시 폴더, 동봉 MySQL 8.0.46, 포트 3317)에서 했다. 실험실 DB·보관소·수집 폴더에는 손대지 않았다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 동봉 파이썬 | `--rebuild-runtime`으로 새로 만들어 빌드 | Python 3.14.8 + `lxml 6.2.1`. 빌드의 `RUNTIME_SMOKE`(XSD 검증, 정규형 결과)와 동봉 MySQL 기동 시험 통과. 설치 파일 148 MB |
| V3.3.4에서 올리기 | V3.3.4를 설치하고 그 판의 수집기로 실제 시료(NC·장비 XML·로그·조도·CAD, TDMS만 합성: 부품 2개, Job 3개, 워킹스텝 35개, 공구 50개, Job 공구 지정 2건)를 넣은 뒤 새 판을 덮어 설치 | 컬럼 26개 추가, 공구 50개의 `spec_xml` 채움, 보관소에 `공구 마스터.xml` 생성. `verify` 단계 문제 없음 |
| 올리기 전후 비교 | 표 18개의 모든 행과 수집 폴더·보관소의 모든 파일(SHA-256) | 예전 컬럼의 값과 파일이 모두 그대로. 모든 표의 컬럼 순서가 `models.py`와 같음 |
| E2E | 올린 설치본에서 `verify_e2e_stepnc_xml.py` | 35개 항목 모두 통과. 이어서 두 번 더 돌려도 같음(1분쯤) |
| E2E가 운영 DB에서 돌지 않는지 | 설치본이 아닌 폴더, 정식 설치본의 상태 파일, 다른 데이터 폴더의 MySQL, 프로그램이 돌고 있는 설치본을 줌 | 네 경우 모두 시작하지 않음 |
| E2E가 결함을 잡는지 | 설치본의 코드 8곳과 DB 3곳을 하나씩 틀리게 바꾸고 실행 | 11개 모두 잡음. 되돌리면 통과 |
| 새로 설치하기 | `V3.3.6`을 빈 폴더에 설치하고 E2E 실행 | 처음부터 새 컬럼과 정본 XML이 있고, 35개 항목 모두 통과 |
| 설치본의 실제 화면과 API | 올린 설치본에서 대시보드와 API 서버를 켜고 주소 8개를 부름 | 모두 응답하고 오류 줄 없음 |
| 단위 시험 | 전체를 Python 3.13과 3.14로 | 각 1,770건 통과 |

- **E2E 실행**: `python installer\build_installer.py --test`로 만든 설치 파일을 설치하고 `python backend\tests\verify_e2e_stepnc_xml.py <설치 폴더>`. 시험용 부품은 스스로 지운다. 중간에 끊겼으면 다음 실행이 치운다.
- **보관소로 되살릴 수 없는 것**: 화면에서 사람이 고른 Job 공구 지정은 DB에만 있다. DB까지 잃으면 되살린 Job의 공구는 공구 마스터의 같은 T번호로 이어진다. 이 계획 이전부터 그랬고, DB 덤프로는 되돌아온다.
- **공구 마스터 파일을 잇달아 놓을 때**: 수집기는 보관소 정본보다 오래된 파일을 반영하지 않는다. 앞 파일을 반영하는 1초 남짓 사이에 다음 파일을 놓으면 오래된 파일로 보고 알리기만 한다. 다시 저장하거나 화면에서 올리면 된다.
- **정식 설치 파일에서만 도는 부분**(서비스 등록, 방화벽, VC++ 런타임)은 시험용 설치 파일로 확인할 수 없다. 이번에 바꾸지 않았다.
- **남은 일**: 현장 PC에 설치하는 것. 올리기 전에 컨트롤러에서 `전체 중지`를 누르고, 설치 뒤 `logs\install.log`를 확인한다. 공정계획을 쓰기 시작한 뒤에는 예전 판으로 되돌리지 않는다(7.2).

### 7.5 재점검 결과 (2026-12-28)

`V3.3.6`의 코드와 이 문서를 한 줄씩 대조하고, 의심되는 곳은 실험실 DB를 옮긴 임시 MySQL과 실제 수집기로 재현했다. P0~P7의 완료 기준은 모두 지켜지고 있었고, 그 밖에서 결함 7가지를 찾아 `V3.3.7`에서 고쳤다. DB 구조는 바뀌지 않았다.

| # | 결함 | 고친 것 | 시험 |
| :---: | :--- | :--- | :--- |
| 1 | 원본 폴더에 NC가 없는 Job은 수집기를 켤 때마다 장비 XML이 Workplan을 새로 만들고, 워킹스텝이 공구당 한 행으로 줄었다. 백업 이름의 NC만 남은 폴더도 같았다 | NC를 고르는 길을 `job_nc_files()` 하나로 모으고 보관소까지 본다. NC를 찾지 못했고 프로그램이 같으면 지금 Workplan을 둔다 | `test_job_nc.py` |
| 2 | 감시 폴더에서 파일 이름을 바꾸면 몰랐다. Job 폴더에 새 계획을 먼저 넣고 옛 계획을 지우면 옛 계획에 묶여 있었다 | `on_moved()`와 `plans_left_in_job()`(P5.2-3) | `test_stepnc_recovery.py` |
| 3 | 공정계획과 사용 공구를 견줄 때 다른 Job의 NC를 볼 수 있었다 | `job_nc_content()`로 그 Job의 NC를 읽는다 | `test_plan_screens.py` |
| 4 | 자료를 올리면서 소재 정보를 함께 바꾸면 결과를 알리지 않았다 | `소재 정보만 저장`과 같은 문장을 보인다 | `test_plan_screens.py` |
| 5 | 다운로드 화면이 만들지 못한 계획 XML의 까닭을 요약만 보였다 | 틀린 곳의 목록까지 보인다 | `test_plan_views.py` |
| 6 | 네임스페이스가 붙은 태그가 있으면 공구와 계획의 검사가 오류로 멈췄다. 공구의 글자 칸에 적힌 `None`·`[]`와 `T00`을 받았다 | 줄 번호와 까닭으로 안내하고, 두 값은 거부한다(P1.3-3, P1.3-5) | `test_tool_xml.py`, `test_xml_safe.py`, `test_iso14649_tool_schema.py` |
| 7 | 좌표 방식과 소재 원점이 없는 계획을 말없이 기본값으로 읽었다 | 읽은 값을 알리고, 내보내는 XML에는 늘 적는다 | `test_stepnc_xml_parser.py` |

고치면서 하나를 더 고쳤다. `GET /tools/by-code/{tool_code}`가 0을 채우지 않은 번호(`T1`)를 찾지 못했다.

| 확인한 것 | 방법 | 결과 |
| :--- | :--- | :--- |
| 새 시험이 결함을 잡는지 | 고치기 전 코드로 새 시험을 실행 | 결함마다 실패하고, 고친 코드에서 통과 |
| 시험이 규칙을 놓치지 않는지 | 고친 곳을 한 군데씩 틀리게 바꾼 사본 17개로 실행 | 16개를 잡음. 남은 하나는 바꿔도 결과가 같은 곳이다 |
| 실제 MySQL | 실험실 DB를 옮긴 임시 MySQL 8.0.46에서 공정계획·Job 폴더 시험과 `verify_*` 스크립트 | 통과. `verify_tool_csv.py`의 [10] 한 항목은 전과 같은 까닭(실험실 DB의 메모가 비어 있음, 3.7)으로 실패 |
| 단위 시험 | 전체를 Python 3.13과 3.14로 | 각 1,827건 통과 |
| V3.3.6에서 올리기 | V3.3.6 시험용 설치본에 그 판의 수집기로 자료를 넣고 `V3.3.7`을 덮어 설치 | 표 18개의 모든 행과 수집 폴더 21개 · 보관소 23개 파일이 그대로. `verify` 단계 문제 없음. 올린 설치본에서 NC를 보관소에만 남기고 수집기를 두 번 켜도 Workplan과 워킹스텝이 그대로 |
| E2E | 올린 설치본과 새로 설치한 설치본에서 `verify_e2e_stepnc_xml.py`. 이름을 바꿔 저장하기와 계획 바꿔 넣기를 더했다 | 39개 항목 모두 통과 |
| 제거 | 두 설치본에서 `verify_uninstaller.py` | 15개 항목 모두 통과 |

---

## 부록 A. 선반(ISO 14649-12/121) 확장 브리지 (P8+)

P1~P7을 위 구조대로 구현해 두면, 이후 선반(`TOOLPATH_RIGHT_MACHINING_p1c1t1.xml`)을 붙일 때 **전체 파이프라인을 갈아엎을 필요 없이 아래 5가지만 추가**하면 된다.

1. **XSD 확장 (`docs/schemas/iso14649_turning_v1.xsd`)**:
   - 공구: `iso14649_tool_v1.xsd`의 `CuttingToolBaseType`을 상속해 `domain="TURNING"`으로, P1에서 스텁으로 둔 선반 4종(`<general_turning_tool>`, `<grooving_tool>`, `<knurling_tool>`, `<turning_threading_tool>`)을 정식 타입으로 확장해 `ToolChoiceGroup`에 추가 (`tool_cutting_edge_angle`, `tool_included_angle`, `cutting_width`, `maximum_grooving_depth`, `functional_length`, `f_dimension`, `offset_num`)
   - 소재: `its_boundary_geometry type="right_circular_cylinder"` (`radius`, `height`, `position`)
   - 형상: `revolved_flat`, `general_revolution`(`polyline`), `groove`(`square_u_profile`, `partial_circular_profile`)
   - 공정: `facing_rough`, `contouring_rough`, `contouring_finish`, `cutting_in`, `threading`
2. **DB 컬럼 소수 추가 (`schema_patch.py`)**:
   - `tool`: `nose_angle`, `cutting_width`, `max_grooving_depth`, `functional_length`, `f_dimension` (모두 `AFTER`로 위치 지정, `TOOL_COLUMNS`에 넣을지는 그때 CSV 형식 변경 여부와 함께 결정)
   - `chk_tool_mounted_complete` 도메인 분기: 장착 선반 공구는 `cutter_diameter`·`number_of_teeth`가 없으므로 현행 CHECK로는 `tool_code`를 줄 수 없다. 그때 아래 식으로 바꾸되, **`schema_patch.py`에 제약 교체 수단을 먼저 만든다** — MySQL은 CHECK 식을 수정할 수 없어 `ALTER TABLE tool DROP CHECK chk_tool_mounted_complete` → `ADD CONSTRAINT …` 두 단계가 필요하고, 현행 `PENDING_COLUMNS`는 컬럼 추가만 다룬다. `information_schema.check_constraints`의 식을 비교해 다를 때만 교체하는 `PENDING_CHECKS` 헬퍼를 두고, `models.py`·`docs/tool_iso14649_schema.sql`·`verify_tool_csv.py` [6]·[9]·[10]을 한 커밋으로 맞춘다.

     ```sql
     tool_code IS NULL
     OR (tool_domain = 'MILLING' AND iso14649_class IS NOT NULL
         AND cutter_diameter IS NOT NULL AND number_of_teeth IS NOT NULL)
     OR (tool_domain = 'TURNING' AND iso14649_class IS NOT NULL)
     ```

     이 식은 `tool_domain`이 정확해야 성립한다. 밀링 공구의 `tool_domain`이 `UNKNOWN`으로 들어가면 장착이 막히므로, 교체 전에 장착 공구 전부의 `tool_domain`을 점검한다.
   - `workingstep`: `spindle_speed_mode` (`RPM` / `CSS`), `cutting_speed` (`Vc`, m/min), `max_spindle_speed` (`G50` RPM), `feed_per_rev` (`mm/rev`, G95)
3. **파서 분기 (`stepnc_xml_parser.py`)**:
   - `process_type="turning"`(또는 `<TOOLPATH_RIGHT>`/`<TOOLPATH_LEFT>` 감지) 분기에서 위 선반 엔티티 매핑 추가.
4. **TDMS 선반 정렬 (`tdms_alignment.py`)**:
   - 2축(X, Z) 이동거리 계산, X축 반경(`radius`) vs 직경(`diameter`) 좌표계 변환 보정, G96 주속일정제어 시 RPM 변동 허용.
5. **선반 XML 생성기(외부 CAPP/LLM) 측 권장 정비 사항**:
   - 루트 태그 고정(`<step_nc_plan process_type="turning" side="RIGHT">`)
   - `"None"` / `"[]"` 문자열 리터럴 제거, 불리언은 소문자 `true` / `false`
   - `<tool>` 내 `manufacturer`, `tool_material`, `coating_type` 추가
   - `<coordinate_mode>radius</coordinate_mode>` 명시

---

## 부록 B. 향후 PostgreSQL 전환 대비 체크리스트

P1~P7의 MySQL 하이브리드 구조를 완성한 뒤, 추후 **수천 건 이상의 STEP-NC XML 문서에 대해 SQL 내부 `XMLTABLE()`/`xpath()` 복합 질의가 필수**가 되거나 **중앙 연구 DB 서버로 통합**할 시점이 오면 다음 항목만 전환하면 된다. (P1~P7의 XML 규격, XSD, 파서, UI, API 계약은 100% 재사용된다.)

| 영역 | MySQL 8.0 현재 | PostgreSQL 전환 시 변경 |
| :--- | :--- | :--- |
| **XML 컬럼** | `MEDIUMTEXT` (`spec_xml`, `planned_tool_spec`) | 네이티브 `XML` 타입 (`xpath()`, `XMLTABLE()` 직접 사용 가능) |
| **JSON 컬럼** | `JSON` (`JSON_EXTRACT`) | `JSONB` + `GIN` 인덱스 (`->>`, `@>` 연산자) |
| **바이너리 컬럼** | `LONGBLOB` (`LargeBinary(2**32-1)`) | `BYTEA` |
| **DDL / 보정** | `schema_patch.py` (`ALTER ... COMMENT`, `DATABASE()`), `sync_column_comments.py` | `COMMENT ON TABLE/COLUMN`, `current_schema()`, `ON UPDATE` 트리거 |
| **대소문자 비교** | `utf8mb4_0900_ai_ci` (비구분) | `CITEXT` 또는 `LOWER(...)` 명시적 인덱스 적용 (`part_name`, `project_code`, `source_folder`) |
| **드라이버 · 배포** | `pymysql`, `installer/` 동봉 MySQL 8.0(`OrcusMySQL`) | `psycopg`, 중앙 서버 접속 모드 또는 PostgreSQL 배포 패키지 분리 |
