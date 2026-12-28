# ISO 14649 표준 적합성 개정 — 1단계 설계안

- **작성일**: 2026-12-28
- **기준**: `v3.3.7` (커밋 `1072121`)
- **근거 계획서**: [iso14649_standard_conformance_plan.md](iso14649_standard_conformance_plan.md) 5장 1단계
- **상태**: 승인(2026-12-28)을 받아 구현했다(`v3.3.8`). 결과는 [적합성 보고서](iso14649_conformance_report.md)에 있다.
- **승인하면서 정한 것**: D1·D2는 권장안대로, **D3은 치수 공차를 기본 0으로 가정**, 외부 파일은 XML만 받는다(Part 21 텍스트는 받지 않는다).
  그래서 1.1절 D3의 권장안과 3.4절 표의 "공차를 모를 때" 열은 쓰지 않는다. 달라진 내용은 [부록](#부록-구현하면서-달라진-것)에 있다.

## 목차

1. [먼저 정할 것](#1-먼저-정할-것)
2. [근거 자료와 확인 수준](#2-근거-자료와-확인-수준)
3. [EXPRESS 매핑표](#3-express-매핑표)
4. [XSD와 mdb 확장 격리 설계](#4-xsd와-mdb-확장-격리-설계)
5. [v3.3.7 데이터 호환과 마이그레이션](#5-v337-데이터-호환과-마이그레이션)
6. [2단계 작업 순서와 5계층 검증](#6-2단계-작업-순서와-5계층-검증)
7. [남는 한계](#7-남는-한계)

---

## 1. 먼저 정할 것

### 1.1 결정이 필요한 세 가지

| | 물음 | 권장 | 권장대로 하지 않으면 |
| :-- | :--- | :--- | :--- |
| **D1** | 계획서 2.2의 이름·구조가 발행된 표준과 다른 곳(1.2절)은 어느 쪽을 따를까 | **발행된 표준** | 계획서대로 만들면 표준에 없는 이름이 들어가 Layer 1 검증을 통과할 수 없다. 드릴 각도는 값이 절반으로 틀어진다 |
| **D2** | 표준의 필수 값인데 DB에 없는 공구 제원을 어떻게 할까 | **값을 지어내지 않는다.** 실측값을 받고, 받기 전의 공구는 `mdb` 확장에만 적는다. 예외로 엔드밀 절삭날각은 분류에서 90°로 정한다 | 임의 값을 넣으면 검증은 통과하지만 충돌 검사에 쓰이는 길이가 거짓이 된다 |
| **D3** | NC에서 만든 형상의 치수 공차를 어떻게 할까 | 공차를 모르면 `step`·`planar_face`·`round_hole`은 표준의 `toolpath_feature`로 적고 분류와 치수는 `mdb`에 남긴다. 부품에 전역 공차가 있으면 그 값으로 원래 형상을 적는다 | 실험실에서 쓰는 일반 공차(예: ISO 2768-m)를 정해 주면 그 값을 기본으로 쓸 수 있다 |

**D2의 영향이 가장 크다.** [공구 표](tool_iso14649.csv) 50개를 표준의 필수 속성과 대조한 결과, 지금 표준을 만족하는 공구는 **0개**다.
표준은 홀더에 끼운 뒤의 길이(`overall_assembly_length`, DB의 `gauge_length`)를 필수로 요구하는데, 이 값이 있는 공구는 기준 공구인 T23 하나뿐이다.

| 장착 공구 | 게이지 길이와 90° 규칙을 적용하면 | 그래도 더 필요한 값 |
| :--- | :--- | :--- |
| T01 T02 T03 T07 T08 T09 T16 T18 T29 (9개) | 표준 충족 | 없음 |
| T04 T06 T11 T19 | 부족 | 날 길이(`cutting_edge_length`) |
| T17 | 부족 | 날끝각(`point_angle`) |
| T20 | 부족 | 날 길이, 후퇴 이송 금지 여부(`retract_movement_forbidden`) |
| T05 T22 (프로브), T23 (기준 공구) | 해당 없음 | 밀링 절삭공구가 아니다 (3.2절) |

게이지 길이는 가공기의 공구 보정(오프셋) 표에서 옮길 수 있다. `O1110`에 필요한 것은 **T01·T02·T03 세 개**다.
이 값이 없으면 `O1110`의 표준 XML은 만들 수 없다. 공정의 `its_tool`이 필수이기 때문이다.

### 1.2 계획서와 발행된 표준이 다른 곳

| 계획서 2.2 / 2.3 | 발행된 표준 | 확인 |
| :--- | :--- | :-: |
| `milling_cutting_tool` → `its_tool_body` → `dimension`(`tool_dimension`) | 2010년 -111에는 이 층이 없다. `endmill` 같은 종류가 곧 공구이고 치수 속성을 직접 갖는다. `its_tool_body`는 대체된 -11:2003 시절의 구조다 | ● |
| `cutter_diameter` → `diameter` | **`effective_cutting_diameter`** | ● |
| `point_angle` → `tool_tip_half_angle`, ÷2 / ×2 변환 | **`point_angle`이고 전각이다.** 변환하면 값이 틀어진다 | ● |
| `hand`는 `LEFT`·`RIGHT`만, `NEUTRAL` 제거 | `hand_of_cut`이고 값은 `left`, **`neutral`**, `right` 셋이다 | ● |
| `overall_length` → `overall_assembly_length` 검토 | 공구 전장이 아니라 게이지 면에서 공구 끝까지의 길이다. DB의 `gauge_length`에 해당한다 | ● |
| 드릴·보링·탭도 `milling_cutting_tool`의 서브타입 | 아니다. `drilling_cutting_tool`, `rotating_boring_cutting_tool`, `tapping_cutting_tool`, `reaming_cutting_tool`은 나란한 별도 종류다 | ● |
| 전략 이름 `unidirectional_milling`, `bidirectional_milling` | `unidirectional`, `bidirectional` | ○ |
| `ap`·`ae`를 공정 바로 아래로 | 맞다. 다만 `plane_milling`에는 반경 방향 절입이 없고, 드릴 계열은 `cutting_depth`를 쓴다 | ○ |
| 형상의 `depth` | 숫자가 아니라 바닥 면(`plane`)이다 | ○ |

계획서의 나머지 항목(`its_bounding_geometry`, 스핀들 rev/s와 부호, `its_machine_functions` 필수, `its_toolpath`의 위치, 형상·공정 1:1 참조)은 표준과 일치한다.
●·○의 뜻은 2장에 있다.

---

## 2. 근거 자료와 확인 수준

매핑표의 각 항목에 근거의 수준을 적었다. 표준 본문은 유료라서 공개된 미리보기 쪽까지만 확인했다.

| 표시 | 뜻 | 자료 |
| :-: | :--- | :--- |
| ● | ISO 발행본의 본문에서 직접 확인 | [ISO 14649-111:2010 미리보기](https://cdn.standards.iteh.ai/samples/34746/8b24c587fe044222ba5e2839f0628f00/ISO-14649-111-2010.pdf) (4.2.1~4.3.9), [ISO 14649-10:2004 미리보기](https://cdn.standards.iteh.ai/samples/40895/d2bf924a93334c0d81af892f792fde66/ISO-14649-10-2004.pdf) (~8쪽) |
| ◐ | 이전 판의 본문에서 확인 (2004년 판은 이를 소폭 개정한 것) | [ISO 14649-11:2003 미리보기](https://cdn.standards.iteh.ai/samples/34745/959f4c281c0f4e0d9e73d41d4b7715a2/ISO-14649-11-2003.pdf) |
| ○ | STEP Tools가 공개한 통합 EXPRESS에서 확인. AP238이 추가했다고 표시된 속성은 **뺐다** | [stepnc_arm_merged.exp](https://www.steptools.com/stds/stepnc/tech_resources/stepnc_arm_merged.exp) (SHA-256 `7f124fdf…`) |
| △ | 표준 본문은 보지 못했고 공개 구현으로 확인 | ISO 10303-28 바인딩: [OASIS PLCS XSD](https://docs.oasis-open.org/plcs/dexlib/R2/dexlib/data/schemas/), [STEP Tools ROSE 문서](http://www.steptools.com/docs/roselib/read_write.html) |

- ●와 ○가 겹치는 부분을 대조했고 `countersink` 하나를 빼면 같았다. 그래서 ○의 신뢰도는 높다고 보지만 본문 확인은 아니다.
- **ISO 14649가 정한 공식 파일 형식은 XML이 아니라 Part 21 텍스트(`.stp`, `.p21`)다**(-10 1장). ISO 14649용 공식 XSD도 없다. 그래서 XSD는 EXPRESS에서 ISO 10303-28 규칙으로 만들어 내야 한다.
- ISO의 EXPRESS 원문은 저작권이 있어 저장소에 넣지 않는다. 이름·형·필수 여부만 자체 사전으로 적는다(4.1절).

---

## 3. EXPRESS 매핑표

**필수** 열의 값: `필` = 표준에서 필수, `선` = OPTIONAL, `규칙` = OPTIONAL이지만 WHERE 규칙이 요구한다.

### 3.1 단위와 변환

| 표준의 형 | 표준 기본 단위 (-10 4.2.1 ●) | DB | 쓰기 | 읽기 |
| :--- | :--- | :--- | :--- | :--- |
| `length_measure` | mm | mm | 그대로 | 그대로 |
| `plane_angle_measure` | 도 | 도 | 그대로 | 그대로 |
| `rot_speed_measure` | 1/s, 반시계 방향이 + | RPM, 부호 없음 | `M3`은 **−**RPM/60, `M4`는 +RPM/60 | 절댓값 × 60 |
| `speed_measure` | m/s | mm/min | ÷ 60 000 | × 60 000 |

읽을 때 소수 여섯째 자리에서 반올림한다. RPM 1~60 000과 이송 0.1~20 000 mm/min을 모두 변환했다가 되돌려 오차 0건을 확인했다.

### 3.2 공구 — ISO 14649-111

**공통 속성**

| 표준 엔티티.속성 | 필수 | DB `tool` | 규칙 | 확인 |
| :--- | :-: | :--- | :--- | :-: |
| `machining_tool.its_id` | 필 | `tool_code` | `T06`. 미장착 재고는 표준 쪽에 적지 않는다 | ○ |
| `milling_machine_cutting_tool.overall_assembly_length` | 필 | `gauge_length` | 없으면 미충족 (D2) | ● |
| `.effective_cutting_diameter` | 필 | `cutter_diameter` | | ● |
| `.maximum_depth_of_cut` | 필 | `cutting_edge_length` | 없으면 미충족 | ● |
| `.hand_of_cut` | 선 | `hand_of_cut` | `RIGHT` → `right`, `NEUTRAL` → `neutral` | ● |
| `.coolant_through_tool` | 선 | `coolant_through` | | ● |
| `.its_cutting_edges` | 필, 1개 이상 | (아래) | | ● |
| `cutting_component.tool_functional_length` | 필 | `gauge_length` | 끝날 공구는 날끝이 곧 공구 끝이라 같은 값이다. `side_mill`·`thread_mill`은 따로 입력받는다 | ● |
| `cutting_component.its_material` | 선 | `tool_material` | `material.material_identifier`. 표준 번호를 모르면 `standard_identifier`는 빈 문자열 | ● |
| `cutting_component.expected_tool_life`, `.its_technology` | 선 | 인서트·추천 절삭조건 확장 | 값이 있을 때만 | ● |
| `milling_cutting_tool.number_of_effective_teeth` | 선 | `number_of_teeth` | 밀링 커터만. 드릴·탭의 날 수는 `mdb` | ○ |
| `milling_cutting_tool.edge_radius` | 선 | `corner_radius` | 볼은 D/2와 같아야 하고, 불노즈는 필수이며 D/2보다 작아야 한다 | ○ |

**종류별로 더 필요한 필수 속성**

| 종류 | 속성 | DB |
| :--- | :--- | :--- |
| `twist_drill` `spade_drill` `spotdrill` `counterbore` | `point_angle` (전각 ●) | `point_angle` |
| `tapered_drill` | `point_angle`, `taper_angle` | `point_angle`, 새 칸 |
| `step_drill` | `point_angle`, `diameters`, `step_length` | `point_angle`, 새 칸 |
| `countersink` | `point_angle`, `maximum_usable_length` | `point_angle`, `usable_length` |
| `endmill` `ballnose_endmill` `bullnose_endmill` `profiled_end_mill` | `tool_cutting_edge_angle` | `approach_angle`, 없으면 90° (`profiled_end_mill`은 제외, D2) |
| `facemill` | `tool_cutting_edge_angle` | `approach_angle` |
| `shouldermill` | 없음 | |
| `t_slot_mill` / `dovetail_mill` / `side_mill` | `cutting_width` / `included_angle` / `cutter_width` | 새 칸 |
| `thread_mill` | `thread_form_type`, `thread_size`, `thread_pitch` | 새 칸 |
| `tapping_cutting_tool` `combined_drill_and_tap` | 위 셋과 `taper_thread_count` | 새 칸 |
| `reaming_cutting_tool` / `tapered_reamer` / `combined_drill_and_reamer` | `taper_length` / 그리고 `taper_angle` / 그리고 `drill_length` | 새 칸 |
| `rotating_boring_cutting_tool` | `retract_movement_forbidden` | 새 칸 |

"새 칸"은 DB 열이 아니라 `spec_xml` 안의 새 확장 영역 `standard_attributes`에 둔다(5.1절). CSV 21개 열은 그대로다.

**표준의 밀링 공구가 아닌 것**

| 지금의 종류 | 처리 | 근거 |
| :--- | :--- | :--- |
| `touch_probe` | -10의 `touch_probe` 엔티티로 `its_id`만 적는다. 날 수·회전 방향 같은 절삭 속성은 쓰지 않는다. `machining_tool`이 아니라서 공정의 `its_tool`이 될 수 없다 | ○ |
| `general_turning_tool` `grooving_tool` `knurling_tool` `turning_threading_tool` | `mdb`에만 적고 `domain="TURNING"`. -121 스키마는 선반 확장 때 다룬다 | ○ |
| `reference_tool` `unknown_tool`, 독립 인서트 `cutting_component` | `mdb`에만. 표준에 공구로 적을 엔티티가 없다 | ○ |
| 미장착 재고 32개 | `mdb`에만. 홀더에 끼우지 않아 `overall_assembly_length`가 존재하지 않는다 | ● |

**표준에 자리가 없는 DB 열 → `mdb`**: `manufacturer`, `model_code`, `shank_diameter`, `overall_length`, `usable_length`(`countersink` 제외), `helix_angle`, `coating_type`, `stock_count`, `memo`, 홀더 조립 정보. 종류에 맞는 속성이 없는 `approach_angle`(예: `shouldermill`)도 `mdb`로 간다.

### 3.3 프로젝트·셋업·소재 — ISO 14649-10

| 표준 엔티티.속성 | 필수 | DB / 현행 v1 태그 | 규칙 | 확인 |
| :--- | :-: | :--- | :--- | :-: |
| `project.its_id`, `.main_workplan` | 필 | `program_code` / `<step_nc_plan>` | 파일마다 하나 | ● |
| `project.its_workpieces` | 필 (빈 집합 가능) | `part` | | ● |
| `workplan.its_id`, `.its_elements` | 필 | `<work_plan>`, `<workingsteps>` | 적힌 순서가 가공 순서다 | ○ |
| `workplan.its_setup` | 선 | `setup_info` | | ○ |
| `setup.its_id`, `.its_secplane` | 필 | `setup_info.safe_z` | NC는 첫 절삭 전의 급송 높이 | ○ |
| `setup.its_workpiece_setup` → `workpiece_setup.its_workpiece`, `.its_origin` | 필 | `stock_origin` | `G54` 같은 원점 이름은 `mdb` | ○ |
| `machining_workingstep.its_id`, `.its_secplane` | 필 | `plan_step_id`, `start_position.Z` | | ○ |
| `.its_feature`, `.its_operation` | 필, 하나씩 | `<feature_refs>`, `<operation_ref>` | 둘 다 `ref`로 참조 | ○ |
| `workpiece.its_id` | 필 | `<its_id>` | 과제·부품 이름은 `mdb` | ● |
| `workpiece.its_material` → `material` | 선 | `material_code`, `material_standard` | | ● |
| `workpiece.global_tolerance` | 선 | `global_tolerance` | | ● |
| `workpiece.its_bounding_geometry` → `block` | 선 | `stock_x/y/z`, `stock_origin` | `corner`면 위치 (0, 0, −z), `center`면 (−x/2, −y/2, −z). Z0이 윗면이다 | ● |

### 3.4 가공 형상 — ISO 14649-10

모든 형상의 필수 속성은 `its_id`, `its_workpiece`, `its_operations`, `feature_placement`, `depth`다. `depth`는 `plane`으로 적는다. AP238은 `depth`를 선택으로 풀었지만 ISO 14649-10에서는 필수다. (○)

표준의 치수 형인 `toleranced_length_measure`는 **공차가 필수이고 0도 될 수 없다**(-10 4.2.1.1 ●). NC에는 공차가 없으므로 다음과 같이 적는다.

| 형상 | 고유 필수 속성 | 공차를 모를 때 (D3) | 공차를 알 때 |
| :--- | :--- | :--- | :--- |
| `slot` | `course_of_travel`, `swept_shape`, `end_conditions` | `general_path` + `general_profile`(폴리라인). **공차가 필요 없다** | 바닥 모서리 R이 있으면 `linear_path` + `square_u_profile` |
| `closed_pocket` | `its_boss`, `bottom_condition`, `feature_boundary` | `general_closed_profile`(폴리라인) | `rectangular_closed_profile` |
| `open_pocket` | 위와 같되 `open_boundary` | `general_profile` | 같음 |
| `step` | `open_boundary`, `its_boss` | `toolpath_feature` | `linear_path` |
| `planar_face` | `course_of_travel`, `removal_boundary`, `its_boss` | `toolpath_feature` | `linear_path` + `linear_profile` |
| `round_hole` | `diameter`, `bottom_condition` | `toolpath_feature` | 지름과 공차 |
| 미분류 | — | `toolpath_feature` (고유 필수 속성 없음) | 같음 |

- 실제로 깎인 면적이 폭 × 길이와 다르면 직사각형이 아니므로 `toolpath_feature`로 적는다. 틀린 윤곽을 적지 않기 위해서다.
- `floor_z`, `area`, `x`, `y`, `walls`, `ends`, `basis`, `feature_no`, 원래 분류는 모두 `mdb`로 옮긴다.
- 소재 크기가 없어 형상 정보가 전혀 없는 스텝은 `feature_placement`와 `depth`도 만들 수 없다. 이때는 표준 미충족으로 알린다(4.6절).

### 3.5 가공 공정 — ISO 14649-10 / 11

| 표준 엔티티.속성 | 필수 | DB | 확인 |
| :--- | :-: | :--- | :-: |
| `machining_operation.its_id` | 필 | `operation_id_ref`, NC는 `OP01` | ○ |
| `.its_tool` | 필 | `tool_number` → 공구를 한 번 정의하고 `ref` | ○ |
| `.its_technology`, `.its_machine_functions` | 필 | 3.6절 | ○ |
| `.retract_plane`, `.start_point` | 선 | 외부 파일에서 읽기만 | ○ |
| `operation.its_toolpath` | 선 | 3.7절 | ○ |
| `two5d_milling_operation.its_machining_strategy` | 선 | `strategy` | ○ |

| 공정 | 절입 속성 | 여유량 |
| :--- | :--- | :--- |
| `plane_rough_milling` / `plane_finish_milling` | `axial_cutting_depth`. **`ae`는 자리가 없어 `mdb`** | `allowance_bottom` (황삭은 규칙) |
| `side_rough_milling` / `side_finish_milling` | `axial_cutting_depth`, `radial_cutting_depth` | `allowance_side` (황삭은 규칙) |
| `bottom_and_side_rough_milling` / `…_finish_milling` | 위와 같음 | `allowance_side`, `allowance_bottom` (황삭은 둘 다 규칙) |
| `drilling` `center_drilling` `counter_sinking` | `cutting_depth` | — |
| `multistep_drilling` | 그리고 필수 `retract_distance`, `first_depth`, `depth_of_step` | — |
| `boring` `reaming` `back_boring` | 그리고 필수 `spindle_stop_at_bottom` | — |
| `tapping` / `thread_drilling` | 그리고 필수 `compensation_chuck` / `helical_movement_on_forward` | — |

- **황삭 여유량**: 같은 형상을 뒤에서 다시 깎는 공정이 있으면 두 바닥 높이의 차이를, 없으면 0을 적고 `mdb`에 근거를 남긴다. 옆면 여유는 뒤 공정이 있는데 양을 알 수 없으면 미충족으로 알린다.
- **전략**: `unidirectional` → `unidirectional`, `bidirectional` → `bidirectional`, `contour` → `contour_parallel`. `helical`과 `circular`은 표준 2.5D 전략에 없으므로 생략하고 `mdb`에 적는다(표준에서 선택 속성이다). `overlap`, `cutmode`, `feed_direction`은 읽을 수 있게 하고, NC에서 만들 때는 확실하지 않으므로 적지 않는다.
- **드릴 계열의 필수 값**은 고정 사이클 코드에서 정한다. 예를 들어 주축 정지는 `G76`·`G86`·`G87`이면 `true`, `G85`·`G89`면 `false`다. 정할 수 없으면 미충족으로 알린다.
- **부르기만 하고 깎지 않은 공구**는 가공 공정이 아니므로 표준 쪽에 적지 않고 `mdb`에 순서와 함께 남긴다.

### 3.6 절삭 조건과 기계 기능 — ISO 14649-11

| 표준 엔티티.속성 | 필수 | 출처 | 확인 |
| :--- | :-: | :--- | :-: |
| `technology.feedrate` | 선 (날당 이송과 둘 중 하나) | `feed_rate` | ◐ |
| `technology.feedrate_reference` | 필 | `tcp`(공구 중심). `G41`/`G42` 구간은 2단계에서 가공기 설명서로 확인한 뒤 정한다 | ◐ |
| `milling_technology.spindle` | 선 (`cutspeed`와 둘 중 하나) | `spindle_speed`와 NC의 `M3`/`M4` | ◐ |
| `.synchronize_spindle_with_feed` | 필 | `G95`나 동기 탭이면 `true` | ◐ |
| `.inhibit_feedrate_override`, `.inhibit_spindle_override` | 필 | 프로그램이 금지하지 않으면 `false` | ◐ |
| `milling_machine_functions.coolant` | 필 | NC의 `M8`/`M9` | ◐ |
| `.through_spindle_coolant`, `.chip_removal` | 필 | 해당 지령이 없으면 `false` | ◐ |
| `.axis_clamping`, `.other_functions` | 필 (빈 목록 가능) | 빈 목록 | ◐ |

회전 방향과 절삭유는 지금 DB에 없다. 새 열을 만들지 않고, 내보낼 때 보관된 NC 원문(`nc_file_content`)에서 그 줄의 상태를 읽는다. `O1110`은 32개 스텝 모두 `M3`에 절삭유 켜짐으로 읽혔다. 원문이 없으면 미충족으로 알린다.

외부 파일이 `cutspeed`나 `feedrate_per_tooth`를 쓰면 공구 지름과 날 수로 RPM과 mm/min을 계산한다. 계산할 수 없으면 칸을 비우고 알린다.

### 3.7 툴패스 — ISO 14649-10

| 표준 | 필수 | v1 | 확인 |
| :--- | :-: | :--- | :-: |
| `toolpath_list.its_list` | 필, 1개 이상 | `<its_list>` | ○ |
| `cutter_location_trajectory.its_priority`, `.its_type`, `.basiccurve` | 필 | `<moves>` | ○ |
| `polyline.points` | 필, 2개 이상 | `<move>` 좌표 | ○ |

- **읽기**: 외부 파일의 `polyline`을 화면의 툴패스 그림과 절삭 거리 계산에 쓴다. 원호 같은 다른 곡선은 원문을 보존하고 그림에서는 생략한 사실을 알린다.
- **쓰기**: NC에서 만들 때는 `its_toolpath`를 적지 않는다. DB에는 패스의 시작점과 끝점만 있어서, 두 점을 이으면 실제와 다른 경로가 된다. 표준에서 선택 속성이므로 생략해도 유효하다. 패스 요약은 `mdb`에 둔다.

---

## 4. XSD와 mdb 확장 격리 설계

### 4.1 파일 구성

| 새 파일 | 역할 |
| :--- | :--- |
| `docs/schemas/iso14649_express_dictionary.json` | 엔티티·속성·형·필수 여부·WHERE 규칙·출처·확인 수준. **XSD, 쓰기, 읽기, Layer 1이 함께 쓰는 단일 근거** |
| `docs/schemas/v2/*.xsd` | 사전에서 만든 순수 표준 XSD. 스키마마다 한 파일 |
| `docs/schemas/v2/mdb_extension.xsd` | 우리 확장 블록 전용 XSD |
| `backend/stepnc_binding.py` | v2 쓰기·읽기·확장 제거·참조 검사 |

기존 v1 XSD 두 개는 지우지 않는다. 저장된 v1 자료를 읽는 데 계속 쓴다(5장).
사전에는 -10·-11·-111의 2.5D 밀링, 드릴링, 자유곡면 공정까지 넣어, 표준에 맞는 파일이 "모르는 엔티티"로 거부되지 않게 한다. DB에 자리가 없는 공정은 원문을 보존하고 종류를 비운 채 알린다.

### 4.2 XML로 적는 규칙

ISO 10303-28의 기본 바인딩을 따른다. (△)

- 맨 바깥은 `iso_10303_28`이고 그 안에 `header`와 `uos`가 있다.
- 엔티티는 첫 글자만 대문자다(`Machining_workingstep`). 속성 태그도 같고 네임스페이스를 붙이지 않는다(`Its_feature`).
- 엔티티는 `id`로 한 번 정의하고 `ref`로 참조한다. 참조에는 `xsi:nil="true"`를 붙인다.
- 네임스페이스는 EXPRESS 스키마마다 하나다: `urn:iso10303-28:schema/Machining_schema`, `…/Milling_schema`, `…/Milling_machine_tool_schema`와 기하 스키마.
- 공통 네임스페이스는 `urn:oid:1.0.10303.28.2.1.1`을 쓴다. 공개 구현마다 달라 **네 가지**가 돌아다닌다. 한 상수로 두고, 읽을 때는 네 가지를 모두 받는다.

아래는 `O1110`의 첫 공정이다. 시제품의 실제 출력에서 옮겼다.

```xml
<m11:Bottom_and_side_rough_milling id="OP01">
  <Its_id>OP01</Its_id>
  <Its_tool><m111:Endmill ref="T01" xsi:nil="true"/></Its_tool>
  <Its_technology>
    <m11:Milling_technology>
      <Feedrate>0.0025</Feedrate>                  <!-- 150 mm/min -->
      <Feedrate_reference>tcp</Feedrate_reference>
      <Spindle>-83.33333333333333</Spindle>        <!-- 5000 RPM, M3 -->
      <Synchronize_spindle_with_feed>false</Synchronize_spindle_with_feed>
      <Inhibit_feedrate_override>false</Inhibit_feedrate_override>
      <Inhibit_spindle_override>false</Inhibit_spindle_override>
    </m11:Milling_technology>
  </Its_technology>
  <Its_machine_functions>
    <m11:Milling_machine_functions>
      <Coolant>true</Coolant>
      <Through_spindle_coolant>false</Through_spindle_coolant>
      <Axis_clamping/>
      <Chip_removal>false</Chip_removal>
      <Other_functions/>
    </m11:Milling_machine_functions>
  </Its_machine_functions>
  <Its_machining_strategy><m11:Unidirectional/></Its_machining_strategy>
  <Axial_cutting_depth>0.5</Axial_cutting_depth>
  <Radial_cutting_depth>2.0</Radial_cutting_depth>
  <Allowance_side>0.0</Allowance_side>
  <Allowance_bottom>0.0</Allowance_bottom>
</m11:Bottom_and_side_rough_milling>
```

### 4.3 확장은 파일 끝의 한 블록에만

표준 엔티티 안에는 `mdb` 태그를 하나도 넣지 않는다. 확장은 맨 바깥 태그의 마지막 자식 하나로 모으고, 대상은 `ref`로 가리킨다.

```xml
<exp:iso_10303_28 version="2.0" …>
  <exp:header>…</exp:header>
  <m11:uos id="U1" …> 순수 표준 </m11:uos>
  <mdb:extension schema_version="2.0" kind="milling_plan" generated_from="NC">
    <mdb:tool ref="T01" tool_class="ENDMILL"><mdb:stock_count>5</mdb:stock_count>…</mdb:tool>
    <mdb:feature ref="F1" feature_type="slot"><mdb:floor_z>-0.5</mdb:floor_z>…</mdb:feature>
    <mdb:workingstep ref="WS01" order="1"><mdb:nc_reference line_start="8" line_end="9"/>…</mdb:workingstep>
  </mdb:extension>
</exp:iso_10303_28>
```

- 이 블록 하나를 지우면 곧 순수 표준 파일이다. 표준 쪽에서 `mdb`를 가리키는 참조는 없으므로 지워도 끊기는 곳이 없다.
- 표준을 만족하지 못한 공구는 `ref` 없이 `mdb:tool`에 **모든 칸**과 빠진 필수 속성 이름을 적는다. 그래서 공구 마스터를 내려받아 다시 올려도 잃는 값이 없다.
- 같은 값을 양쪽에 적지 않는다. 외부에서 고친 파일의 두 값이 어긋날 여지를 없애기 위해서다.
- "NC에서 만든 파일"이라는 표시는 `mdb`와 표준 `header`의 `originating_system` 두 곳에 적는다. `mdb`를 지운 파일을 계획으로 다시 넣는 일도 지금처럼 막는다.

### 4.4 검사 순서

1. 안전 파서로 읽기 (`xml_safe`, 지금과 같음)
2. `mdb` 블록을 떼어 `mdb_extension.xsd`로 따로 검사
3. 남은 표준 부분을 엄격한 XSD로 검사
4. 참조 검사: 대상이 있는지, 참조한 종류와 정의된 종류가 같은지
5. WHERE 규칙 검사: XSD로 표현할 수 없는 값끼리의 관계

### 4.5 시제품으로 확인한 것

설계가 실제로 성립하는지 임시 폴더에서 엔티티 98개로 XSD를 만들고 `O1110`을 변환해 보았다. 프로젝트 코드는 바꾸지 않았고 DB에도 접속하지 않았다.

| 항목 | v3.3.7 | 시제품 |
| :--- | --: | --: |
| 공구 정의 | 32번 반복 | 3번 정의, 32번 참조 |
| 파일 크기 | 95 KB | 97 KB (표준만 84 KB) |
| `mdb`를 지운 뒤 XSD·참조 오류 | — | 0건 |
| RPM·이송 왕복 오차 | — | 0건 |

**게이지 길이는 임시 값 100 mm로 채웠다.** 위의 0건은 형식이 맞는다는 뜻이고, 지금 자료로 표준을 만족한다는 뜻이 아니다.

일부러 틀리게 고친 파일 15가지로도 시험했다.

| 결과 | 수 | 예 |
| :--- | --: | :--- |
| XSD가 찾음 | 11 | 필수 속성 누락, `ap`를 전략 안에 둠, `its_toolpath`를 스텝에 둠, 재질을 공구 바로 아래에 둠, 형상 두 개 참조, 본문 안의 `mdb` 태그, `id` 중복 |
| 참조 검사가 찾음 | 2 | 없는 공구 참조, 다른 종류 참조 |
| 둘 다 놓침 | 2 | `spindle`과 `cutspeed`를 함께 적음, 황삭에 여유량 없음 |

놓친 두 가지는 WHERE 규칙이다. 그래서 XSD 말고 4.4절의 5번 검사가 따로 필요하다.

### 4.6 표준을 만족할 수 없을 때

표준 파일이라고 이름 붙인 불완전한 파일은 만들지 않는다.

- **공구 마스터**: 언제나 내려받을 수 있다. 부족한 공구는 `mdb`에만 들어가고, 화면에 "표준 충족 9 / 15"처럼 수와 빠진 값을 보여 준다.
- **공정계획**: 필요한 값이 빠지면 표준 XML 대신 빠진 값의 목록을 보여 준다. 예: `T01: 게이지 길이`. 지금의 v1 형식은 "기존 형식으로 받기"로 계속 받을 수 있다.

---

## 5. v3.3.7 데이터 호환과 마이그레이션

### 5.1 핵심: DB에 저장하는 형식은 그대로 두고, 드나드는 파일만 표준으로 바꾼다

`tool.spec_xml`과 v1 조각은 내부 저장 형식으로 남긴다. v2는 내보낼 때 만들고, 받을 때 풀어서 저장한다.

| | 저장 형식 유지 (권장) | `spec_xml`까지 v2로 바꿈 |
| :--- | :--- | :--- |
| 업그레이드 때 DB 변경 | **없음** | 공구 50행 전부 다시 씀 |
| Job의 공구 스냅샷 비교 | 그대로 동작 | v1과 v2를 섞어 비교하는 코드가 필요 |
| V3.3.7로 되돌리기 | 가능 | 인서트·홀더·추천 조건이 **지워진다** (V3.3.7 코드로 확인) |

종류별 새 칸(`thread_pitch` 등)은 `spec_xml`의 새 확장 영역 `standard_attributes`에 둔다. V3.3.7로 되돌리면 이 영역만 사라지고 기존 확장은 남는 것을 확인했다.

### 5.2 대상별 처리

| 대상 | 업그레이드 때 | 그 뒤 |
| :--- | :--- | :--- |
| `tool` 테이블, `spec_xml`, 해시 | 바꾸지 않음 | 내보낼 때 v2로 변환 |
| `job_tool_assignment.tool_spec_xml` (공구 스냅샷) | 바꾸지 않음 | v1 그대로 비교 |
| `workplan_file_archive`의 v1 계획 원문 | **절대 고치지 않음** | v1으로 읽고 원문 그대로 내보냄. 고치면 계획의 신원인 해시가 달라진다 |
| `workingstep`의 v1 조각, `nc_hash` | 바꾸지 않음 | v2 계획은 계획 공구를 v1 조각으로 바꿔 저장해 공구 비교가 그대로 돈다 |
| 보관소 `공구 마스터.xml` (v1) | 바꾸지 않음 | 다음에 공구 마스터를 바꿀 때 v2로 저장. v1 파일도 계속 읽힘 |
| 보관소 `공구 마스터.csv` | 바꾸지 않음 | 지금처럼 함께 저장 |
| 감시 폴더의 v1 XML | 읽힘 | v1과 v2 모두 받음 |

DB 열은 늘리지 않는다. 그래서 `schema_patch.py`에 더할 보정이 없고, `recompute_jobs.bat`도 돌릴 필요가 없다.

### 5.3 파일 종류 가리기

| 맨 바깥 태그 | 판정 |
| :--- | :--- |
| `WorkModel` | 장비 실행 XML (지금과 같음) |
| `step_nc_plan` / `tool_catalog`와 공구 태그 | v1 계획 / v1 공구 마스터 |
| `iso_10303_28` 안에 `Project` 있음 | v2 공정계획 |
| `iso_10303_28` 안에 `Project` 없이 공구만 있음 | v2 공구 마스터 |
| `iso_10303_28_terse` | AP238 변환 파일. 지원하지 않는다고 알림 |

공구 마스터를 Job 폴더에서 자동 적재하지 않는 규칙과 `is_protected_plan()` 판정은 바뀌지 않는다.

### 5.4 `mdb` 없는 외부 표준 XML을 받을 때

| 필요한 값 | 얻는 곳 | 없으면 |
| :--- | :--- | :--- |
| 과제·부품 | 폴더 경로나 화면의 선택 | 지금처럼 거부 |
| 프로그램 이름 | `project.its_id` | `workplan.its_id` |
| 스텝 순서 | `its_elements`의 순서. 안에 든 작업계획은 순서대로 펼친다 | 조건·반복·병렬 구조는 순서를 정할 수 없어 이유를 알리고 거부 |
| T번호 | `its_id`가 `T6`, `T06`, `6` 꼴일 때 | 공구 미연결로 적재하고 알림 |
| 형상 번호 | 처음 나온 순서 | — |
| 형상 치수 | 프로파일과 경로에서 계산 | 칸을 비움 |

원문 바이트 보존, `XML:` 해시 신원, 재투입 규칙은 v1 계획과 같다. DB 밖의 속성은 원문에 남으므로 잃지 않는다.
속성 이름은 네임스페이스와 관계없이 읽고, 참조는 `<Its_tool ref="T01"/>` 꼴도 받는다. 공개 구현이 두 가지로 갈려 있기 때문이다.

### 5.5 되돌리기

DB 형식이 그대로라서 V3.3.7 프로그램이 변환 없이 읽는다. 낮은 판을 덮어 설치하는 과정은 2단계에서 시험했고, 행과 파일이 모두 그대로였다([보고서](iso14649_conformance_report.md) 2.3절). 다만 다음 두 가지는 남는다.

- 그 사이 보관소에 v2로 저장된 `공구 마스터.xml`은 V3.3.7이 읽지 못한다. 옆의 CSV는 읽을 수 있고, V3.3.7 화면에서 공구 마스터를 다시 올리면 v1으로 바뀐다.
- 그 사이 등록한 v2 계획은 DB에 스텝과 원문이 남지만, V3.3.7은 그 파일을 공정계획으로 알아보지 못한다. 툴패스 그림, 재투입, 파일을 이용한 복구가 되지 않는다.

그래도 설치 전 DB 백업은 지금 절차대로 받는다.

### 5.6 함께 바꾸는 곳

| 곳 | 바뀌는 것 |
| :--- | :--- |
| `/tools/export/xml`, `/tools/{id}/xml`, `/workplans/{id}/xml` | 기본이 v2. `?standard_only=true`는 `mdb` 없이, `?format=v1`은 기존 형식 |
| `/tools/templates/{class}` | v2 템플릿. 필수 칸을 표시 |
| 템플릿 31종 | 밀링 23종과 `touch_probe`는 표준 + `mdb`, 나머지 7종은 `mdb` 전용 |
| 샘플 2종 | v2로 다시 만들고 v1 샘플은 시험용으로 옮김 |
| 대시보드 | 공구별 표준 충족 여부와 빠진 값, 계획 내려받기의 형식 선택 |
| 인스톨러 | 새 XSD와 사전을 설치 확인 목록에 추가 |
| 문서 | `iso14649_milling_xml_guideline.md`, `gemini.md`, `README.md` |

`/tools?include_xml=true`는 저장 형식(v1)을 그대로 준다.

**주의**: 위 API의 기본 형식이 바뀐다. 이 주소를 쓰는 외부 프로그램이 있으면 `?format=v1`을 붙여야 한다.

---

## 6. 2단계 작업 순서와 5계층 검증

| 순서 | 작업 | 끝났다고 보는 기준 |
| :-: | :--- | :--- |
| 1 | EXPRESS 사전과 XSD 생성기 | 사전의 모든 이름이 원본 EXPRESS와 일치 |
| 2 | 공구 v2 쓰기·읽기 | 공구 50개를 내보냈다 다시 읽어 모든 칸이 같음 |
| 3 | 계획 v2 쓰기·읽기, 외부 표준 XML 적재 | `O0911`·`O0912`·`O1110` 왕복, `mdb` 없는 파일 적재 |
| 4 | API·화면·템플릿·샘플·인스톨러·문서 | v1과 v2가 모두 동작 |
| 5 | 5계층 검증과 보고서 | 아래 표 |

| 계층 | 하는 일 | 이 설계에서 달라진 점 |
| :-: | :--- | :--- |
| L1 | `backend/tests/verify_iso14649_conformance.py`: 계층, 필수 속성, 소속 위치, 개수, 열거형, WHERE 규칙 | 열거형은 `left`·`neutral`·`right`. 반각 대신 전각 |
| L2 | 네임스페이스, 구조, 끊긴 참조, 중복 `id`, 공구 중복 정의 | 참조한 종류까지 검사 |
| L3 | `mdb`를 지운 뒤 L1·L2·XSD 재검사 | `O1110`은 T01~T03의 게이지 길이가 있어야 실행된다 |
| L4 | `mdb` 없는 표준 예제의 적재, 단위, 원문 보존, 보호 | 예제는 -11의 예제 수준으로 직접 만든다 |
| L5 | 기존 시험 전체와 실제 출력의 보고서 | 충족·미충족 공구를 나눠 적는다 |

구현은 작업 사본에서 하고, 실험실 DB와 보관소는 건드리지 않는다. 시험은 인메모리 DB와 시험용 MySQL로 한다.

---

## 7. 남는 한계

- **공식 인증이 아니다.** ISO 14649에는 공식 XSD도, 공개된 XML 검증기도 없다. L1은 사전에 적은 만큼만 보증한다.
- **표준 본문을 보지 못한 곳이 있다.** -10과 -11의 대부분, -111의 `facemill` 이후, ISO 10303-28의 바인딩 조항이다. 특히 맨 바깥 태그의 네임스페이스는 공개 구현이 서로 다르다. 표준을 구입하면 사전과 상수만 고치면 된다.
- **외부 파일과의 호환은 실물로 확인하지 못했다.** 앞으로 들어올 파일을 만드는 프로그램이 Part 21(`.stp`)이나 AP238로 내보낸다면 이 설계로는 읽을 수 없다. 샘플 파일이 있으면 2단계 전에 확인하는 것이 안전하다.
- **선반(-12, -121)은 범위 밖이다.** 선반 공구는 `mdb`에만 남는다.

---

## 부록. 구현하면서 달라진 것

| 설계 | 구현 |
| :--- | :--- |
| 3.4: 공차를 모르면 `step`·`planar_face`·`round_hole`을 `toolpath_feature`로 적는다 | 공차를 0으로 보고 원래 형상으로 적는다. `plus_minus_value`의 한계는 0보다 커야 하므로 `limits_and_fits`에 `deviation` 0, `grade` 0으로 적는다. 부품에 `global_tolerance`가 있으면 `plus_minus_value`로 적는다. 가정한 사실은 `mdb:workpiece`의 `tolerance_basis`에 남긴다 |
| 3.4: `slot`은 공차를 알면 `linear_path` + `square_u_profile` | 늘 `linear_path` + `general_profile`(꺾은선). `square_u_profile`의 각도를 재는 기준을 원문에서 확인하지 못했다 |
| 3.4: `closed_pocket`은 공차를 알면 `rectangular_closed_profile` | 늘 `general_closed_profile`(꺾은선). 직사각형의 원점이 가운데인지 모서리인지 확인하지 못했다 |
| 3.4: `planar_face`는 경로와 `linear_profile` | `face_boundary`에 경계를 꺾은선으로 함께 적어 자리를 분명히 한다 |
| 3.4: 포켓 모서리의 R | 적지 않는다. `planar_radius`와 `orthogonal_radius`의 뜻을 확인하지 못했다. 공구 반지름은 `mdb`에 있다 |
| 4.3: 공구 마스터와 공구 하나짜리 파일 | 맨 바깥 태그가 같아 `mdb:extension`의 `kind`로 가른다. 하나짜리로는 공구 마스터를 바꿀 수 없다 |
| 4.6: 공정계획의 값이 빠지면 v1을 따로 받는다 | 같다. `데이터 다운로드`의 ZIP에는 그런 계획을 v1으로 넣고 알린다 |

직사각형이 아닌 자리(꺾인 경로, 모서리 포켓, 소재 크기를 모르는 구멍 등)는 설계대로 `toolpath_feature`로 적고 원래 분류를 `mdb`에 남긴다.
