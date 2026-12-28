# ISO 14649-10 / 11 / 111 (+ ISO 10303-28) 표준 적합성 개정 및 검증 계획서

- **작성일**: 2026-12-28
- **대상 버전**: ManufacturingDB `v3.3.7` 이후 개정
- **대상 스키마·코드**:
  - `docs/schemas/iso14649_tool_v1.xsd`, `docs/schemas/iso14649_milling_plan_v1.xsd`
  - `docs/schemas/templates/*.xml`, `docs/schemas/examples/*.xml`
  - `backend/tool_xml.py`, `backend/tool_inserter.py`, `backend/parsers/stepnc_xml_parser.py`, `backend/xml_safe.py`, `backend/schema_patch.py`
  - `backend/api/routers/tools.py`, `backend/api/routers/parts.py`
  - `frontend/components/plan_upload.py`, `frontend/components/tool_master.py`, `frontend/components/master_tree.py`

---

## 1. 배경 및 목표

현재 시스템(`v3.3.7`)에서 내보내는 공구 마스터 XML(`tool_catalog`)과 NC 역산 생성 공정계획 XML(`step_nc_plan`)은
내부 XSD 검증은 통과하지만, **실제 국제 표준 ISO 14649-10 / 11 / 111 및 ISO 10303-28(STEP-XML)**과
루트·네임스페이스·엔티티 계층·속성명·단위·소속 위치가 일치하지 않는 커스텀 XML 상태이다.

향후 **공정계획 선등록(`STEPNC_Plans/` 및 대시보드) 시 실제 ISO 14649 표준 기준의 XML 파일이 직접 입력**될 예정이므로,
다음 두 가지 목표를 동시에 달성해야 한다.

1. **표준 준수**: 공구 마스터 XML 및 밀링 공정계획 XML의 입력(선등록)과 출력(내보내기·NC 역산 생성)을 실제 ISO 14649-10 / 11 / 111 및 ISO 10303-28 XML 바인딩 규칙에 부합하도록 개정한다.
2. **자동 표준 적합성 검증**: 단순 자체 XSD 통과를 넘어, 공식 ISO 14649-10 / 11 / 111 EXPRESS 엔티티·필수 속성·계층·단위·참조 규칙을 기계적으로 검증하는 5단계 검증 스위트를 구축한다.

---

## 2. 현행 XML의 ISO 14649 표준 불일치 항목 (수정 대상)

### 2.1 공통: ISO 10303-28 (STEP-XML) 직렬화 및 확장 격리

| 항목 | 현행 (`v3.3.7`) | 표준 요구사항 (ISO 10303-28 Ed.2 + ISO 14649) |
| :--- | :--- | :--- |
| 루트 · 네임스페이스 | 네임스페이스 없는 자체 루트 `<tool_catalog>`, `<step_nc_plan>` | `<iso_10303_28>` + 표준 `xmlns`, `<header>`, `<uos>` 및 스키마 선언(`machining_schema`, `milling_schema`, `milling_machine_tool_schema`) |
| 엔티티 참조 | `OP01`~`OP32`에 동일 `<endmill>` XML을 32회 중복 인라인 | `id` / `ref` 기반 엔티티 참조로 공구·피처·셋업 1회 정의 후 재사용 |
| DB·현장 전용 속성 | 표준 본체에 `<tool_code>`, `<stock_count>`, `<nc_reference>`, `<basis>`, `generated_from` 등 혼재 | 전용 확장 네임스페이스(예: `xmlns:mdb="..."`) 또는 분리된 확장 블록으로 엄격히 격리 |

> **핵심 원칙 (Strict Standard Projection)**: `mdb:*` 확장 노드를 전부 제거(strip)한 순수 ISO 14649 XML만 남겨도 ISO 14649-10/11/111 표준 규칙과 참조 무결성이 100% 유효해야 한다.

---

### 2.2 ISO 14649-111: 밀링 공구 XML (`iso14649_tool_v1.xsd`, `tool_xml.py`, `templates/`)

1. **엔티티 계층 복원**:
   - 표준: `milling_cutting_tool` → `its_tool_body`(`endmill`, `ballnose_endmill`, `facemill`, `shouldermill`, `twist_drill`, `spade_drill`, `rotating_boring_cutting_tool` 등 `milling_tool_body` 서브타입) → `dimension`(`tool_dimension`) + `its_cutting_edge`(`LIST OF cutting_component`).
   - 현행 문제: `milling_cutting_tool` 없이 `<endmill>`이 최상위이며, 비표준 그룹 태그(`<identification>`, `<geometry>`, `<technology>`, `<shopfloor>`)를 사용함.
2. **치수 속성명 및 물리 정의 정합화**:
   - `cutter_diameter` → `diameter`
   - `corner_radius` → `edge_radius`
   - `point_angle`(전각) → `tool_tip_half_angle`(**반각 = 전각 / 2**). DB `tool.point_angle`(전각) ↔ XML `tool_tip_half_angle`(반각) 간 `÷2 / ×2` 상호 변환을 명확히 구현·검증할 것.
   - `tool_dimension`에 없는 카탈로그/세팅 치수(`shank_diameter`, `overall_length`, `usable_length`, `approach_angle`, `helix_angle`)는 공식 EXPRESS 속성(`overall_assembly_length`, `tool_circumference_angle`, 서브타입 고유 속성 등) 존재 여부를 확인하여 표준 매핑과 `mdb:*` 확장을 명확히 구분할 것.
3. **재질·코팅·인서트 귀속 및 열거형 교정**:
   - 공구 재질(`its_material`), 코팅, 기대 수명은 공구 바디가 아니라 `cutting_component`에 귀속시킬 것.
   - `hand` 열거형은 표준 값(`LEFT`, `RIGHT`)만 허용하고 비표준 `NEUTRAL` 제거.
4. **비절삭·타 파트 공구 경계 정리**:
   - `touch_probe`(ISO 14649-10)에 `number_of_teeth`, `hand_of_cut`, `coolant_through` 같은 절삭공구 속성 금지.
   - 선반 공구(`grooving_tool` 등, ISO 14649-121)와 미분류 재고(`reference_tool`, `unknown_tool`)가 `ISO-14649-111` 밀링 공구로 오분류되지 않도록 도메인/스키마 경계를 명확히 분리할 것.

---

### 2.3 ISO 14649-10 / 11: 밀링 공정계획 XML (`iso14649_milling_plan_v1.xsd`, `stepnc_xml_parser.py`)

1. **최상위 `project` 및 필수 실행 구조 복원**:
   - 표준: `project`(`its_id`, `main_workplan`, `its_workpieces`) → `workplan`(`its_id`, `its_elements`, `its_setup`) → `machining_workingstep`(`its_id`, `its_secplane`, `its_feature` [1:1 단일 참조], `its_operation` [1:1 단일 참조]).
   - `setup`(`its_origin`: `axis2_placement_3d`, `its_secplane`: `plane` / `elementary_surface`) 포함.
   - 기존 비표준 태그(`<work_plan>`, `<working_step>`, `<feature_refs>`, `<operation_ref>`)를 표준 엔티티·참조 구조로 교정.
2. **소재(`workpiece`) 교정**:
   - `<its_boundary_geometry>` → 표준 **`its_bounding_geometry`**(`block` with `position`, `x`, `y`, `z`), `its_material`(`standard_identifier`, `material_identifier`), `global_tolerance`.
3. **가공 형상(`features`: `slot`, `step`, `planar_face`, `closed_pocket`, `open_pocket`, `round_hole`)**:
   - ISO 14649-10 표준 3D 기하 속성(`feature_placement`, `depth`, `course_of_travel`, `swept_shape`, `end_conditions` 등)을 수용·생성하도록 정의하고, Z-map 역산 요약치(`floor_z`, `area`, `x_range`, `y_range`, `walls`, `basis`)는 `mdb:*` 확장으로 분리.
4. **가공 공정(`operations`: `bottom_and_side_rough_milling` 등) 구조·속성·단위 교정**:
   - **`axial_cutting_depth`와 `radial_cutting_depth`를 `its_machining_strategy` 내부에서 꺼내어 operation 직접 속성으로 이동**.
   - `its_machining_strategy`: 표준 전략 서브타입(`unidirectional_milling`, `bidirectional_milling`, `contour_parallel` 등) 및 `cutmode`, `overlap`, `feed_direction` 지원.
   - `its_tool`: `milling_cutting_tool`을 1회 정의하고 `ref`로 참조.
   - `its_technology`(`milling_technology`): 표준 `spindle`(단위 **rev/s**, 부호로 회전방향 CW/CCW 표현 — DB RPM과 `spindle = ±RPM/60` 상호 변환), `feedrate`(단위 컨텍스트 명시 및 DB `mm/min`과 상호 변환), `feedrate_reference`(`TCP`/`CCP`), `synchronize_spindle_with_feed`, `inhibit_feedrate_override`, `inhibit_spindle_override`.
   - 표준 필수 속성 **`its_machine_functions`**(`milling_machine_functions`: `coolant`, `through_spindle_coolant`, `chip_removal` 등) 포함.
5. **`its_toolpath` 소속 위치 및 구조 교정**:
   - `<its_toolpath>`를 `workingstep`이 아니라 **`machining_operation` 하위**로 이동.
   - 표준 `toolpath_list` / `cutter_location_trajectory` / `polyline` 구조 지원(DB 시각화용 패스 요약은 파생 계산 또는 `mdb:*` 확장으로 처리).

---

## 3. 시스템 호환성 및 마이그레이션 요구사항

1. **순수 외부 표준 XML 선등록 지원**:
   - `mdb:*` 확장이 전혀 없는 외부 표준 ISO 14649-10/11/111 XML을 `STEPNC_Plans/` 또는 대시보드(`데이터 삽입 > 공정계획 선등록`)로 투입해도 오류 없이 `part`, `workplan`, `workingstep`, `workplan_file_archive`에 적재되고 `job_manager.is_protected_plan()` 보호가 유지되어야 한다.
2. **기존 DB·보관소 데이터 하위 호환 및 마이그레이션**:
   - 기존 `v3.3.5`–`v3.3.7` 설치본의 `tool.spec_xml`, `workplan_file_archive`, Archive Vault 보관본(`공구 마스터.xml`)을 깨뜨리지 않고 업그레이드할 수 있는 마이그레이션·백필(`schema_patch.py`, `backfill_spec_xml()`, `recompute_jobs.bat`) 또는 명시적 스키마 버전 분기 전략을 수립한다.
3. **전 구간 동기화**:
   - REST API(`/api/v1/tools/export/xml`, `/api/v1/tools/{id}/xml`, `/api/v1/tools/templates/{class}`, `/api/v1/workplans/{id}/xml`), 빈 공구 템플릿 31종(`docs/schemas/templates/*.xml`), 샘플(`docs/schemas/examples/*.xml`), 문서(`docs/iso14649_milling_xml_guideline.md`, `docs/gemini.md`, `README.md`)를 모두 일관되게 갱신한다.

---

## 4. 5단계 ISO 14649 표준 적합성 자동 검증 체계 (필수 산출물)

자체 XSD 통과만으로 검증을 종료하지 않고, 아래 5단계 검증을 자동화하여 실행 결과를 보고한다.

1. **Layer 1 — 공식 EXPRESS 명세 대조 검증기 (`backend/tests/verify_iso14649_conformance.py`)**:
   - ISO 14649-10(`machining_schema`), ISO 14649-11(`milling_schema`), ISO 14649-111(`milling_machine_tool_schema`)의 공식 EXPRESS 정의를 근거로 엔티티 계층, 필수(non-OPTIONAL) 속성 누락, 속성 소속 위치(`ap`/`ae` → operation 직속, `its_toolpath` → operation 직속, `its_material` → `cutting_component` 직속), 카디널리티(`machining_workingstep.its_feature` 1:1), 표준 열거형(`hand`: `LEFT`/`RIGHT`만 허용)을 전수 검증한다.
   - 구현 전 EXPRESS 공식 엔티티·속성 매핑표를 문서로 확정한다(추측 금지).
2. **Layer 2 — ISO 10303-28 XML 바인딩 & 참조 무결성 검증**:
   - 네임스페이스, `<iso_10303_28>` / `<uos>` 구조, 모든 `ref`의 대상 `id` 존재 여부(dangling reference 0건), 중복 `id` 0건, 동일 공구 중복 인라인 0건 검증.
3. **Layer 3 — 순수 표준 XML 스트리핑(Strict Standard Projection) 검증**:
   - 시스템이 내보낸 공구 마스터 XML과 `O1110` NC 역산 생성 XML에서 `mdb:*` 확장 노드를 모두 제거한 뒤, 남은 순수 XML이 Layer 1·Layer 2 및 XSD 검증을 100% 통과하는지 검증.
4. **Layer 4 — 외부 표준 ISO 14649 샘플 선등록 & 라운드트립 검증**:
   - ISO 14649-11 Annex 수준 예제(`planar_face`, `slot`, `closed_pocket`, `round_hole` + `milling_cutting_tool` 포함, `mdb:*` 없음) 픽스처를 추가하여:
     - `stepnc_xml_parser` 선등록 성공
     - 단위 변환(`tool_tip_half_angle` ↔ `point_angle`, `spindle` rev/s ↔ RPM, `feedrate` ↔ mm/min) 정확성
     - `export_file` 원문 바이트 보존 및 `is_protected_plan()` 유지 검증.
5. **Layer 5 — 전체 회귀 및 실 출력물 검증 리포트**:
   - 기존 `backend/tests/test_*.py` 전체 + 신규 표준 적합성 테스트 전부 통과.
   - 수정 후 새로 내보낸 공구 마스터 XML과 `O1110` 생성 XML에 대해 표준 적합성 검증기를 실행하고, 통과 항목과 표준상 제약/한계를 정리한 검증 리포트를 출력한다.

---

## 5. 작업 진행 절차

1. **1단계 (설계·매핑 확정)**: 관련 코드와 스키마를 읽고 ① 공식 ISO 14649-10/11/111 EXPRESS 매핑표, ② 수정될 XSD 및 `mdb:*` 확장 격리 설계안, ③ 기존 `v3.3.7` 데이터 하위 호환/마이그레이션 계획을 제시하여 사용자 승인을 받는다.
2. **2단계 (구현 및 5단계 검증)**: 승인된 설계안에 따라 스키마·파서·직렬화기·템플릿·API·UI·문서를 수정하고, 위 5단계 검증을 모두 통과시킨 뒤 검증 리포트를 보고한다.
