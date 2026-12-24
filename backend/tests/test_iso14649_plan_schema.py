"""밀링 공정계획 XML 규격 (docs/schemas/iso14649_milling_plan_v1.xsd · examples) 검증.

docs/iso14649_milling_xml_guideline.md P1 의 완료 기준을 시험으로 고정한다:
  - workingstep 23개 컬럼 가운데 DB 가 매기는 키 셋을 뺀 20개가 XML 로 나갔다가 같은 값으로 돌아온다
  - NC 파서가 만들 수 있는 형상 · 공정 · 전략 이름이 모두 XSD 에 있다
  - 태그 · 속성마다 필수/선택, 반복 가능 여부, 받는 값이 정한 표와 같고 참조(feature_refs · operation_ref)가 끊기지 않는다

P1 은 규격만 정하는 단계라 변환 코드(stepnc_xml_parser.py, P4)가 아직 없다. 여기서는 가이드라인 P4.4 의
매핑표를 그대로 옮긴 짧은 함수(plan_from_steps · steps_from_plan)로 규격이 값을 다 담을 수 있는지를 본다.

실제 MySQL 은 쓰지 않는다 (DB 를 거친 값은 인메모리 SQLite 로 확인한다).
"""
import copy
import functools
import math
import os
import sys

import pytest
from lxml import etree
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from DB.models import Part, Workingstep, Workplan
from parsers import nc_geometry
from parsers.nc_parser import parse_nc_cutting_conditions
from tool_codes import format_tool_code
from xml_safe import safe_xml_parser

SCHEMAS = os.path.join(os.path.dirname(backend_dir), "docs", "schemas")
PLAN_XSD = os.path.join(SCHEMAS, "iso14649_milling_plan_v1.xsd")
PLAN_SAMPLE = os.path.join(SCHEMAS, "examples", "milling_plan_O0911_sample.xml")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
O0911 = os.path.join(FIXTURES, "O0911_20260911.nc")
O0912 = os.path.join(FIXTURES, "O0912_edgecam.nc")
O1110 = os.path.join(FIXTURES, "O1110_20261111_mmas.nc")
XS = "{http://www.w3.org/2001/XMLSchema}"

SCHEMA = etree.XMLSchema(etree.parse(PLAN_XSD, safe_xml_parser()))          # xs:include 로 공구 XSD 도 읽는다

STOCK = {"x": 121.0, "y": 101.0, "z": 28.0, "origin": "corner"}
TOOLS = {1: 2.0, 2: 4.0, 3: 6.0, 6: 12.0, 7: 6.8, 8: 8.0, 9: 12.0, 29: 125.0}
TOOLS = {n: {"diameter": d, "kind": "ENDMILL", "source": "공구 마스터"} for n, d in TOOLS.items()}


def _errors(tree):
    SCHEMA.validate(tree)
    return [f"{e.line}: {e.message}" for e in SCHEMA.error_log]


# ---------------------------------------------------------------------------
# 매핑표를 옮긴 변환 (P4.4 · P4.6)
# ---------------------------------------------------------------------------
STEP_COLUMNS = (
    "step_order", "tool_number", "xml_tool_code", "operation_type", "feed_rate", "spindle_speed", "depth_of_cut",
    "radial_cutting_depth", "pass_count", "nc_line_start", "nc_line_end", "start_position", "end_position",
    "cutting_distance", "removed_volume", "feature_no", "feature_type", "feature_geometry", "strategy", "toolpaths")
STEP_KEYS = ("step_id", "workplan_id", "tool_id")            # DB 가 매기거나 T번호로 다시 잇는 값
# P2.3 이 더할 컬럼. 원래부터 XML 에서 오는 값이라 왕복을 따로 볼 것이 없다
STEP_COLUMNS_OF_P2 = ("plan_step_id", "feature_id_ref", "operation_id_ref", "allowance", "setup_info", "plan_note",
                      "planned_tool_spec", "spec_xml")

GEOMETRY_NUMBERS = ("width", "length", "depth", "diameter", "floor_z", "area", "axis_deg")
GEOMETRY_KEYS = {*GEOMETRY_NUMBERS, "x", "y", "walls", "ends", "holes", "positions", "bottom", "basis"}
SIDES = ("left", "right", "start", "end")


def _schema_names(type_name):
    """XSD 의 choice 에 적힌 요소 이름."""
    found = etree.parse(PLAN_XSD).getroot().find(f"{XS}complexType[@name='{type_name}']/{XS}choice")
    return {e.get("name") for e in found.findall(f"{XS}element")}


OPERATIONS = _schema_names("OperationsType") - {"unclassified_operation"}
FEATURES = _schema_names("FeaturesType") - {"unclassified_feature"}


def _add(parent, tag, value):
    """값이 있을 때만 태그를 만든다. 실수는 repr 로 적어 한 자리도 잃지 않는다."""
    if value is not None:
        etree.SubElement(parent, tag).text = repr(value) if isinstance(value, float) else str(value)


def _add_position(parent, tag, position):
    if position is not None:
        box = etree.SubElement(parent, tag)
        for axis in "XYZ":
            _add(box, axis.lower(), position[axis])


def _add_feature(parent, step):
    geometry = step["feature_geometry"] or {}
    assert set(geometry) <= GEOMETRY_KEYS, "규격에 자리가 없는 형상 값"
    feature = etree.SubElement(parent, step["feature_type"] or "unclassified_feature")
    _add(feature, "its_id", f"F{step['feature_no']}")
    _add(feature, "feature_no", step["feature_no"])
    for key in GEOMETRY_NUMBERS:
        _add(feature, key, geometry.get(key))
    for axis in "xy":
        if axis in geometry:
            low, high = geometry[axis]
            etree.SubElement(feature, f"{axis}_range", min=repr(low), max=repr(high))
    if "walls" in geometry:
        etree.SubElement(feature, "walls", {side: geometry["walls"][side] for side in SIDES})
    if "ends" in geometry:
        _add(feature, "ends", " ".join(geometry["ends"]))
    _add(feature, "hole_count", geometry.get("holes"))
    if "positions" in geometry:
        box = etree.SubElement(feature, "positions")
        for x, y in geometry["positions"]:
            etree.SubElement(box, "position", x=repr(x), y=repr(y))
    _add(feature, "bottom", geometry.get("bottom"))
    _add(feature, "basis", geometry.get("basis"))


def _add_operation(parent, step):
    name = step["operation_type"]
    operation = etree.SubElement(parent, name if name in OPERATIONS else "unclassified_operation")
    _add(operation, "its_id", f"OP{step['step_order']:02d}")
    if name not in OPERATIONS:
        _add(operation, "operation_label", name)
    reference = etree.SubElement(operation, "tool_reference")
    if step["xml_tool_code"] is not None:
        _add(reference, "tool_num", step["tool_number"])
    technology = etree.SubElement(operation, "technology")
    if step["spindle_speed"] is not None:
        _add(etree.SubElement(technology, "spindle_speed"), "rot_speed", step["spindle_speed"])
    _add(technology, "feed_rate", step["feed_rate"])
    strategy = etree.SubElement(operation, "its_machining_strategy")
    if step["strategy"] is not None:
        strategy.set("type", step["strategy"])
    _add(strategy, "axial_cutting_depth", step["depth_of_cut"])
    _add(strategy, "radial_cutting_depth", step["radial_cutting_depth"])


def _add_nc_reference(parent, lines):
    if lines is not None and None not in lines:
        etree.SubElement(parent, "nc_reference", line_start=str(lines[0]), line_end=str(lines[1]))


def _add_toolpaths(parent, toolpaths):
    if toolpaths is None:
        return
    its_list = etree.SubElement(etree.SubElement(parent, "its_toolpath"), "its_list")
    for path in toolpaths:
        assert set(path) == {"nc_lines", "start", "end", "z", "stage", "ap", "ae", "length", "volume"}
        toolpath = etree.SubElement(its_list, "toolpath")
        _add_nc_reference(toolpath, path["nc_lines"])
        _add_position(toolpath, "start_position", path["start"])
        _add_position(toolpath, "end_position", path["end"])
        for key in ("z", "stage", "ap", "ae", "length", "volume"):
            _add(toolpath, key, path[key])


def plan_from_steps(steps, part=None, program_code="O0000"):
    """workingstep 행 -> 계획 XML (NC 역생성 규칙, P4.6). id 는 이름이 아니라 번호로 만든다."""
    part = part or {}
    root = etree.Element("step_nc_plan", schema_version="1.0", standard="ISO-14649-11", process_type="milling",
                         generated_from="NC")
    workpiece = etree.SubElement(root, "workpiece")
    _add(workpiece, "its_id", "WP1")
    _add(workpiece, "project_code", part.get("project_code"))
    _add(workpiece, "part_name", part.get("part_name"))
    if part.get("stock_x") is not None:
        block = etree.SubElement(workpiece, "its_boundary_geometry", type="block")
        _add(block, "stock_origin", part.get("stock_origin"))
        for axis in "xyz":
            _add(block, axis, part[f"stock_{axis}"])
    if part.get("material_code") is not None:
        _add(etree.SubElement(workpiece, "its_material"), "material_identifier", part["material_code"])
    features, operations = etree.SubElement(root, "features"), etree.SubElement(root, "operations")
    plan = etree.SubElement(etree.SubElement(root, "work_plans"), "work_plan")
    _add(plan, "its_id", "PLAN1")
    _add(plan, "program_code", program_code)
    workingsteps = etree.SubElement(plan, "workingsteps")
    written = {}
    for step in steps:
        if step["feature_no"] is not None:
            shape = (step["feature_type"], step["feature_geometry"])
            if step["feature_no"] not in written:
                _add_feature(features, step)
                written[step["feature_no"]] = shape
            assert written[step["feature_no"]] == shape, "같은 형상 번호인데 형상이 다르다"
        else:
            assert step["feature_type"] is None and step["feature_geometry"] is None
        _add_operation(operations, step)
        ws = etree.SubElement(workingsteps, "working_step")
        _add(ws, "its_id", f"WS{step['step_order']:02d}")
        _add(ws, "order", step["step_order"])
        refs = etree.SubElement(ws, "feature_refs")
        if step["feature_no"] is not None:
            _add(refs, "str", f"F{step['feature_no']}")
        _add(ws, "operation_ref", f"OP{step['step_order']:02d}")
        if step["nc_line_start"] is not None:
            _add_nc_reference(ws, [step["nc_line_start"], step["nc_line_end"]])
        _add(ws, "pass_count", step["pass_count"])
        _add_position(ws, "start_position", step["start_position"])
        _add_position(ws, "end_position", step["end_position"])
        _add(ws, "cutting_distance", step["cutting_distance"])
        _add(ws, "removed_volume", step["removed_volume"])
        _add_toolpaths(ws, step["toolpaths"])
    return root


def _float(element, path):
    text = element.findtext(path)
    return None if text is None else float(text)


def _int(element, path):
    text = element.findtext(path)
    return None if text is None else int(text)


def _position(element, tag):
    box = element.find(tag)
    return None if box is None else {axis: _float(box, axis.lower()) for axis in "XYZ"}


def _lines(element):
    reference = element.find("nc_reference")
    return None if reference is None else [int(reference.get("line_start")), int(reference.get("line_end"))]


def _geometry(feature):
    geometry = {key: _float(feature, key) for key in GEOMETRY_NUMBERS if feature.find(key) is not None}
    for axis in "xy":
        span = feature.find(f"{axis}_range")
        if span is not None:
            geometry[axis] = [float(span.get("min")), float(span.get("max"))]
    walls = feature.find("walls")
    if walls is not None:
        geometry["walls"] = {side: walls.get(side) for side in SIDES}
    ends = feature.findtext("ends")
    if ends is not None:
        words = {"through": "open open", "blind": "open wall", "closed": "wall wall"}.get(ends.strip(), ends)
        geometry["ends"] = words.split()
    if feature.find("hole_count") is not None:               # 드릴링 구멍: 모르는 지름 · 깊이도 칸은 둔다 (NC 파서와 같게)
        geometry = {"diameter": None, "depth": None, **geometry, "holes": _int(feature, "hole_count")}
    positions = feature.find("positions")
    if positions is not None:
        geometry["positions"] = [[float(p.get("x")), float(p.get("y"))] for p in positions]
    for key in ("bottom", "basis"):
        if feature.find(key) is not None:
            geometry[key] = feature.findtext(key).strip()
    return geometry or None


def _length(a, b):
    return math.dist([a[k] for k in "XYZ"], [b[k] for k in "XYZ"])


def _toolpath(element, here):
    """toolpath 하나 -> 아홉 키. 적힌 값이 먼저고, 없으면 contact 이동에서 구한다. here: 앞 이동의 끝."""
    start = end = lowest = None
    length = 0.0
    for move in element.findall("moves/*"):
        assert move.tag != "circular_move"                   # 호 길이 계산은 P4 의 몫이다
        there = _position(move, "end_point")
        if move.findtext("its_type") == "contact" and here is not None:
            start, end = start or here, there
            length += _length(here, there)
            lowest = min(v for v in (lowest, here["Z"], there["Z"]) if v is not None)
        here = there
    explicit = {"nc_lines": _lines(element), "start": _position(element, "start_position"),
                "end": _position(element, "end_position"), "z": _float(element, "z"),
                "stage": element.findtext("stage"), "ap": _float(element, "ap"), "ae": _float(element, "ae"),
                "length": _float(element, "length"), "volume": _float(element, "volume")}
    computed = {"start": start, "end": end, "z": lowest, "length": round(length, 3) or None}
    return {k: v if v is not None else computed.get(k) for k, v in explicit.items()}, here


def steps_from_plan(root):
    """계획 XML -> workingstep 20개 컬럼."""
    features = {f.findtext("its_id").strip(): f for f in root.find("features").iterchildren(etree.Element)}
    operations = {o.findtext("its_id").strip(): o for o in root.find("operations").iterchildren(etree.Element)}
    steps, here = [], None
    for ws in root.find("work_plans/work_plan/workingsteps"):
        operation = operations[ws.findtext("operation_ref").strip()]
        reference = ws.findtext("feature_refs/str")
        feature = None if reference is None else features[reference.strip()]
        strategy = operation.find("its_machining_strategy")
        number = _int(operation, "tool_reference/tool_num")
        paths = None
        if ws.find("its_toolpath") is not None:
            paths = []
            for element in ws.find("its_toolpath/its_list"):
                path, here = _toolpath(element, here)
                paths.append(path)
        known = paths or []
        lines = _lines(ws) or ([min(p["nc_lines"][0] for p in known), max(p["nc_lines"][1] for p in known)]
                               if known and all(p["nc_lines"] for p in known) else [None, None])
        distance = _float(ws, "cutting_distance")
        volume = _float(ws, "removed_volume")
        count = _int(ws, "pass_count")
        steps.append({
            "step_order": _int(ws, "order"),
            "tool_number": number or 0,
            "xml_tool_code": format_tool_code(number),
            "operation_type": operation.findtext("operation_label") if operation.tag == "unclassified_operation"
            else operation.tag,
            "feed_rate": _float(operation, "technology/feed_rate"),
            "spindle_speed": _float(operation, "technology/spindle_speed/rot_speed"),
            "depth_of_cut": _float(operation, "its_machining_strategy/axial_cutting_depth"),
            "radial_cutting_depth": _float(operation, "its_machining_strategy/radial_cutting_depth"),
            "pass_count": count if count is not None or paths is None else len(paths),
            "nc_line_start": lines[0],
            "nc_line_end": lines[1],
            "start_position": _position(ws, "start_position") or (known[0]["start"] if known else None),
            "end_position": _position(ws, "end_position") or (known[-1]["end"] if known else None),
            "cutting_distance": distance if distance is not None
            else round(sum(p["length"] or 0 for p in known), 3) or None,
            "removed_volume": volume if volume is not None
            else round(sum(p["volume"] or 0 for p in known), 1) or None,
            "feature_no": None if feature is None else _int(feature, "feature_no"),
            "feature_type": None if feature is None or feature.tag == "unclassified_feature" else feature.tag,
            "feature_geometry": None if feature is None else _geometry(feature),
            "strategy": None if strategy is None else strategy.get("type"),
            "toolpaths": paths,
        })
    return steps


def _reparsed(root):
    """파일로 썼다가 안전 파서로 다시 읽은 것."""
    data = etree.tostring(root, encoding="UTF-8", xml_declaration=True, pretty_print=True)
    return etree.fromstring(data, safe_xml_parser())


# ---------------------------------------------------------------------------
# 왕복할 워킹스텝: NC 파서가 만드는 모든 꼴 + 예전 판 · 사람이 남긴 행
# ---------------------------------------------------------------------------
def _nc(*lines):
    return "\n".join(lines)


NC_PROGRAMS = {
    # 정면 황삭 1mm -> 정면 정삭 0.2mm
    "정면 황삭·정삭": _nc("M6T29", "S900M3", "G90G0X-70Y50.5Z5", "G1Z-1F700", "X190", "G0Z5",
                    "S1200", "G0X-70", "G1Z-1.2F300", "X190", "G0Z5", "M30"),
    "슬롯 황삭·정삭(공구 둘)": _nc("M6T6", "S4000M3", "G90G0X10Y-10Z5", "G1Z-1.8F500", "Y115", "G0Z5",
                          "M6T9", "S6000M3", "G0X10Y115Z5", "G1Z-2F300", "Y-10", "G0Z5", "M30"),
    "닫힌 포켓": _nc("M6T6", "S4000M3", "G90G0X20Y20Z5", "G1Z-2F500", "X40", "Y25", "X20", "Y30", "X40", "G0Z5", "M30"),
    "열린 포켓(모서리)": _nc("M6T6", "S4000M3", "G90G0X-10Y4Z5", "G1Z-2F500", "X20", "Y12", "X-10", "Y20", "X20",
                      "G0Z5", "M30"),
    "헬리컬 구멍": _nc("M6T8", "S8000M3", "G90G0X30Y30Z5", "G1Z0F200", "G3X34Y30I-4J0Z-2F800", "G3X34Y30I-4J0Z-4",
                  "G3X34Y30I-4J0", "G0Z5", "M30"),
    "원 한 바퀴": _nc("M6T1", "S8000M3", "G90G0X26Y20Z5", "G1Z-1F200", "G2I-6J0F1000", "G0Z5", "M30"),
    "드릴·탭·보링": _nc("M6T7", "S1200M3", "G90G0X0Y0Z5", "G99G81X10Y10Z-8R2F100", "X20", "X30.125", "G80", "G0Z50",
                   "M6T8", "S300M3", "G0X0Y0Z5", "G99G84X10Y10Z-6R3F375", "X20", "G80", "G0Z50",
                   "M6T9", "S500M3", "G0X0Y0Z5", "G99G85X60Y60Z-30R2F50", "G80", "G0Z50",
                   "M6T3", "S400M3", "G0X0Y0Z5", "G99G87X80Y60Z-5R2F40", "G80", "G0Z50", "M30"),
    "구멍 25개(목록은 20개까지)": _nc("M6T7", "S1200M3", "G90G0X0Y0Z5", "G99G81X5Y5Z-5R2F100",
                             *[f"X{5 + 4 * i}" for i in range(1, 25)], "G80", "G0Z50", "M30"),
    "호출만 한 공구": _nc("M6T5", "S1000M3", "G0X0Y0Z50", "M5", "M6T6", "S3800M3", "G0X0Y-10Z5", "G1Z-2F710", "Y115",
                    "G0Z5", "M30"),
    "위치를 모르는 증분 지령": _nc("M6T6", "S4000M3", "G91", "G1Z-6F500", "Y50", "G0Z6", "X10Y-50", "G1Z-6", "Y50", "G0Z6",
                         "M30"),
    "공구 번호를 모름": _nc("S4000M3", "G90G0X10Y-10Z5", "G1Z-2F500", "Y115", "G0Z5", "M30"),
    "T0": _nc("M6T0", "S4000M3", "G90G0X10Y-10Z5", "G1Z-2F500", "Y115", "G0Z5", "M30"),
}


def _stored(program, **known):
    """NC 파싱 결과를 DB 에 저장되는 값으로. tool_number 는 NOT NULL 이라 모르는 공구는 0 이다 (nc_parser 와 같은 규칙)."""
    return [{**s, "tool_number": s["tool_number"] or 0} for s in parse_nc_cutting_conditions(program, **known)]


def _from_nc():
    sources = {"O0911": O0911, "O0912": O0912, "O1110": O1110, **NC_PROGRAMS}
    for name, program in sources.items():
        for label, stock in (("소재 있음", STOCK), ("소재 없음", None)):
            yield f"{name} / {label}", _stored(program, tools=TOOLS, stock=stock)
    yield "O0911 / 공구 지름 모름", _stored(O0911, stock=STOCK)


def _empty_step(**values):
    return {**dict.fromkeys(STEP_COLUMNS), **values}


# NC 가 아니라 예전 판이나 사람이 남긴 행 (운영 DB 에 있을 수 있는 꼴)
OTHER_STEPS = {
    "XML ToolNumbers 만 있는 행": [_empty_step(step_order=n, tool_number=t, xml_tool_code=f"T{t:02d}")
                             for n, t in enumerate((1, 2, 3), start=1)],
    "V3.3.1 행(형상 없음)": [_empty_step(
        step_order=1, tool_number=6, xml_tool_code="T06", feed_rate=710.0, spindle_speed=3800.0, depth_of_cut=2.0,
        pass_count=4, nc_line_start=11, nc_line_end=18, start_position={"X": 26.0, "Y": -15.0, "Z": 5.0},
        end_position={"X": 95.0, "Y": -15.0, "Z": None}, cutting_distance=527.0)],
    "사람이 적은 공정 이름": [_empty_step(step_order=1, tool_number=5, xml_tool_code="T05", operation_type="PROBE",
                              spindle_speed=0.0, pass_count=0),
                  _empty_step(step_order=2, tool_number=6, xml_tool_code="T06", operation_type="측정 & 확인 <1차>",
                              pass_count=0)],
}
ALL_STEPS = {**dict(_from_nc()), **OTHER_STEPS}


def _columns(steps):
    return [{c: s[c] for c in STEP_COLUMNS} for s in steps]


def test_every_workingstep_column_has_a_place():
    """현행 23개 = DB 가 매기는 키 3개 + 왕복하는 20개. 컬럼이 늘면 XML 에서의 자리를 먼저 정해야 한다."""
    assert len(STEP_COLUMNS) == 20 and len(STEP_KEYS) == 3
    columns = {c.name for c in Workingstep.__table__.columns} - set(STEP_COLUMNS_OF_P2)
    assert columns == set(STEP_COLUMNS) | set(STEP_KEYS)


def test_the_steps_cover_every_kind_the_nc_parser_makes():
    """아래 왕복 시험이 빈말이 아니도록: 형상 · 공정 · 전략 이름이 모두 한 번은 나온다."""
    steps = [s for steps in ALL_STEPS.values() for s in steps]
    assert {s["feature_type"] for s in steps} == {"slot", "step", "planar_face", "closed_pocket", "open_pocket",
                                                  "round_hole", None}
    assert {s["strategy"] for s in steps} == {"unidirectional", "bidirectional", "contour", "helical", "circular", None}
    assert {s["operation_type"] for s in steps} - {None, "PROBE", "측정 & 확인 <1차>"} == {
        "plane_rough_milling", "plane_finish_milling", "bottom_and_side_rough_milling",
        "bottom_and_side_finish_milling", "drilling", "tapping", "boring", "back_boring"}
    keys = {k for s in steps for k in s["feature_geometry"] or {}}
    assert keys == GEOMETRY_KEYS
    assert any(s["tool_number"] == 0 and s["xml_tool_code"] is None for s in steps)
    assert any(s["feature_no"] and s["feature_type"] is None for s in steps)                # 소재 크기가 없는 스텝


@pytest.mark.parametrize("name", ALL_STEPS)
def test_workingsteps_survive_xml(name):
    """완료 기준: 20개 컬럼이 하나의 손실도 없이 왕복한다."""
    steps = _columns(ALL_STEPS[name])
    assert steps
    plan = _reparsed(plan_from_steps(steps))
    assert not _errors(plan)
    assert steps_from_plan(plan) == steps


def test_rows_read_from_the_database_survive_xml():
    """파서가 만든 dict 가 아니라 DB 에서 읽은 행으로도 같다. 소재 · 프로그램 값도 함께 본다."""
    engine = create_engine("sqlite://")
    for model in (Part, Workplan, Workingstep):
        model.__table__.create(engine)
    header = {"part_name": "부품 & <시험> 01", "project_code": "Alchemist", "material_code": "AL6061",
              "stock_x": 121.0, "stock_y": 101.0, "stock_z": 28.0, "stock_origin": "corner"}
    with Session(engine) as db:
        part = Part(**header)
        db.add(part)
        db.flush()
        for n, steps in enumerate(ALL_STEPS.values()):
            plan = Workplan(part_code=part.part_code, program_code=f"O{n:04d}.NC", nc_hash=f"{n:08x}")
            db.add(plan)
            db.flush()
            db.add_all(Workingstep(workplan_id=plan.workplan_id, **{c: s[c] for c in STEP_COLUMNS}) for s in steps)
        db.commit()
    checked = 0
    with Session(engine) as db:
        part = db.query(Part).one()
        # Part 의 모든 값이 workpiece 에 자리가 있다 (part_code 는 DB 가 매기는 번호, 나머지는 P2.3 이 더할 컬럼)
        assert {c.name for c in Part.__table__.columns} - {"stock_shape", "stock_geometry", "material_standard",
                                                           "global_tolerance"} == {"part_code", *header}
        for plan in db.query(Workplan).all():
            rows = [{c: getattr(ws, c) for c in STEP_COLUMNS}
                    for ws in sorted(plan.workingsteps, key=lambda ws: ws.step_order)]
            xml = _reparsed(plan_from_steps(rows, {c: getattr(part, c) for c in header}, plan.program_code))
            assert not _errors(xml)
            assert steps_from_plan(xml) == rows
            workpiece = xml.find("workpiece")
            assert {"part_name": workpiece.findtext("part_name"), "project_code": workpiece.findtext("project_code"),
                    "material_code": workpiece.findtext("its_material/material_identifier"),
                    "stock_origin": workpiece.findtext("its_boundary_geometry/stock_origin"),
                    **{f"stock_{a}": _float(workpiece, f"its_boundary_geometry/{a}") for a in "xyz"}} == header
            assert xml.findtext("work_plans/work_plan/program_code") == plan.program_code
            checked += len(rows)
    assert checked == sum(map(len, ALL_STEPS.values())) > 100


def test_schema_knows_every_name_the_nc_parser_uses():
    assert FEATURES == {nc_geometry.SLOT, nc_geometry.STEP, nc_geometry.PLANAR_FACE, nc_geometry.CLOSED_POCKET,
                        nc_geometry.OPEN_POCKET, nc_geometry.ROUND_HOLE}
    milling = {f"{head}_{stage}_milling" for head in ("plane", "bottom_and_side")
               for stage in (nc_geometry.ROUGH, nc_geometry.FINISH)}
    assert milling | set(nc_geometry.DRILL_OPERATIONS.values()) <= OPERATIONS
    assert len(OPERATIONS) == 15


# ---------------------------------------------------------------------------
# 예제 계획 = 실제 O0911
# ---------------------------------------------------------------------------
def _sample():
    return etree.parse(PLAN_SAMPLE, safe_xml_parser()).getroot()


def test_plan_sample_says_the_same_as_the_real_nc():
    """예제에 적은 값(계산으로 채운 값 포함)을 실제 NC 를 파싱한 결과와 견준다."""
    root = _sample()
    assert not _errors(root)
    plan, nc = steps_from_plan(root), parse_nc_cutting_conditions(O0911, tools=TOOLS, stock=STOCK)
    same = [c for c in STEP_COLUMNS if c not in ("start_position", "cutting_distance", "feature_geometry", "toolpaths")]
    assert [{c: s[c] for c in same} for s in plan] == [{c: s[c] for c in same} for s in nc]
    for ours, theirs in zip(plan, nc):
        shape = ours["feature_geometry"]
        assert shape == {k: theirs["feature_geometry"][k] for k in shape}
        assert {"width", "length", "depth", "floor_z", "ends", "x", "y"} == set(shape)
        for mine, real in zip(ours["toolpaths"], theirs["toolpaths"], strict=True):
            assert {k: v for k, v in mine.items() if k not in ("start", "length")} == \
                {k: v for k, v in real.items() if k not in ("start", "length")}
    # 첫 패스만 다르다: 소재 밖에서 Z5 -> Z-2 로 내려가는 7mm 를 계획은 approach 로, NC 파서는 절삭 이송으로 센다
    assert [s["cutting_distance"] for s in plan] == [260.0, 260.0]
    assert [s["cutting_distance"] for s in nc] == [267.0, 260.0]
    assert plan[0]["start_position"] == {"X": 26.0, "Y": -15.0, "Z": -2.0}
    assert plan[1]["start_position"] == nc[1]["start_position"]


def test_plan_sample_carries_the_lab_stock():
    workpiece = _sample().find("workpiece")
    box = workpiece.find("its_boundary_geometry")
    assert (box.get("type"), box.findtext("stock_origin")) == ("block", "corner")
    assert [_float(box, a) for a in "xyz"] == [121.0, 101.0, 28.0]
    assert (workpiece.findtext("project_code"), workpiece.findtext("part_name")) == ("Alchemist", "DB_Test")


# ---------------------------------------------------------------------------
# 규격 전수 확인: 태그와 속성을 모두 한 번씩 쓴 계획을 한 군데씩 바꿔, 통과/거부가 아래 표와 같은지 본다 (P1.3 · P1.5)
# ---------------------------------------------------------------------------
EVERY_FIELD = os.path.join(FIXTURES, "milling_plan_every_field.xml")

# 부모 태그 -> 꼭 있어야 하는 자식. 여기에 없는 자식은 모두 선택이다
REQUIRED_CHILDREN = {
    "step_nc_plan": "workpiece features operations work_plans",
    "workpiece": "its_id",
    "its_boundary_geometry": "x y z",
    "feature_placement": "location",
    **dict.fromkeys(("location", "axis", "ref_direction", "end_point"), "x y z"),
    "center": "x y",
    **dict.fromkeys(("slot", "step", "planar_face", "closed_pocket", "open_pocket"), "its_id width length depth"),
    **dict.fromkeys(("round_hole", "unclassified_feature"), "its_id"),
    **dict.fromkeys((*OPERATIONS, "unclassified_operation"), "its_id tool_reference"),
    "spindle_speed": "rot_speed",
    "work_plans": "work_plan",
    "work_plan": "its_id workingsteps",
    "workingsteps": "working_step",
    "working_step": "its_id order feature_refs operation_ref",
    "its_toolpath": "its_list",
    **dict.fromkeys(("rapid_move", "linear_move"), "end_point its_type"),
    "circular_move": "end_point its_type center radius rotation",                # center 와 radius 는 둘 중 하나
}
REQUIRED_ATTRIBUTES = {
    "step_nc_plan": "schema_version standard process_type",
    "its_boundary_geometry": "type",
    "nc_reference": "line_start line_end",
    "walls": "left right start end",
    "position": "x y",
    "endmill": "schema_version domain",
    **dict.fromkeys(("x_range", "y_range"), "min max"),
}
# 여러 번 적을 수 있는 태그. 나머지는 한 묶음에 한 번뿐이다
REPEATABLE = {*FEATURES, "unclassified_feature", *OPERATIONS, "unclassified_operation", "position", "str",
              "working_step", "toolpath", "rapid_move", "linear_move", "circular_move"}

NOT_A_VALUE = ("", "None", "[]")                                                 # 빠진 값이 다른 값으로 둔갑하지 않는다
NOT_A_NUMBER = (*NOT_A_VALUE, "NaN", "INF", "-INF", "710,0", "710 mm")


def _same(names, good, bad):
    return dict.fromkeys(names.split(), (good, bad))


# 태그 · 속성 이름 -> (받는 값, 거부하는 값). 자리에 따라 다른 이름은 '부모/이름' 으로 적는다
VALUES = {
    **_same("x y z min max floor_z axis_deg retract_plane safe_z allowance_side allowance_bottom",
            ("-1", "0", "0.5", "1e12"), (*NOT_A_NUMBER, "1.1e12", "-1.1e12")),
    **_same("width length depth diameter area global_tolerance rot_speed feed_rate axial_cutting_depth "
            "radial_cutting_depth cutting_distance removed_volume ap ae volume",
            ("0", "0.5"), (*NOT_A_NUMBER, "-0.1")),
    **_same("density radius its_boundary_geometry/x its_boundary_geometry/y its_boundary_geometry/z",
            ("0.1",), (*NOT_A_NUMBER, "0", "-1")),
    "overlap": (("0", "1"), (*NOT_A_NUMBER, "-0.1", "1.1")),
    **_same("feature_no order setup_number line_start line_end", ("1", "99"), (*NOT_A_NUMBER, "0", "1.5")),
    **_same("hole_count tool_num offset_num pass_count", ("0", "99"), (*NOT_A_NUMBER, "-1", "1.5")),
    **_same("coolant through_spindle_coolant", ("true", "false", "1", "0"), (*NOT_A_VALUE, "True", "False", "yes")),
    **_same("its_id str operation_ref", ("1", "가" * 50), ("", "가" * 51)),
    **_same("work_offset plan_type version", ("1", "가" * 20), ("", "가" * 21)),
    **_same("project_code standard_identifier material_identifier operation_label program_code plan_name name",
            ("1", "가" * 50), ("", "가" * 51)),
    **_same("part_name step_name", ("1", "가" * 100), ("", "가" * 101)),
    **_same("note clamp_note basis", ("", "첫 줄\n둘째 줄", "가" * 5000), ()),
    **_same("left right start end", ("wall", "open"), (*NOT_A_VALUE, "blind")),
    "side": (("TOP", "BOTTOM", "FRONT", "BACK", "LEFT", "RIGHT"), (*NOT_A_VALUE, "top")),
    "domain": (("MILLING", "TURNING", "COMMON", "UNKNOWN"), (*NOT_A_VALUE, "milling")),
    "coordinate_mode": (("cartesian",), (*NOT_A_VALUE, "radius")),
    "stock_origin": (("corner", "center"), (*NOT_A_VALUE, "Corner")),
    "ends": (("open open", "open wall", "wall open", "wall wall", "through", "blind", "closed"),
             (*NOT_A_VALUE, "open", "open wall open", "through blind")),
    "bottom": (("through", "blind"), (*NOT_A_VALUE, "open")),
    "feedrate_reference": (("tcp", "ccp"), (*NOT_A_VALUE, "TCP")),
    "its_machining_strategy/type": (("unidirectional", "bidirectional", "contour", "helical", "circular"),
                                    (*NOT_A_VALUE, "zigzag")),
    "approach_dir": (("+X", "-X", "+Y", "-Y", "+Z", "-Z"), (*NOT_A_VALUE, "Z")),
    "stage": (("rough", "finish"), (*NOT_A_VALUE, "ROUGH")),
    "its_type": (("approach", "lift", "connect", "non_contact", "contact"), (*NOT_A_VALUE, "cut")),
    "rapid_move/its_type": (("approach", "lift", "connect", "non_contact"), (*NOT_A_VALUE, "contact")),
    "rotation": (("cw", "ccw"), (*NOT_A_VALUE, "CW")),
}
# 값이 하나로 정해진 속성: 계획에 적힌 그 값만 받는다
ONE_VALUE = {"schema_version", "standard", "process_type", "generated_from", "type"}


def _every_field():
    return etree.parse(EVERY_FIELD, safe_xml_parser()).getroot()


def _elements(root):
    return list(root.iter(etree.Element))


def _structure_ok(root):
    """참조 · 중복 검사(key · keyref · unique)를 뺀 규칙을 모두 지키는지. 그 검사는 아래에서 따로 본다."""
    SCHEMA.validate(root)
    return all(e.type_name == "SCHEMAV_CVC_IDC" for e in SCHEMA.error_log)


def test_the_every_field_plan_uses_the_whole_schema():
    """XSD 에 태그나 속성을 더하면 계획에도 더해야 한다. 그래야 아래 시험이 새 태그도 본다.

    공구는 빈 엔드밀 하나만 넣는다. 공구 안의 태그는 test_iso14649_tool_schema.py 가 본다."""
    root = _every_field()
    assert not _errors(root)
    xsd = etree.parse(PLAN_XSD)
    names = {e.get("name") for e in xsd.iter(f"{XS}element") if e.get("name")}
    assert {e.tag for e in _elements(root)} == names | {"endmill"}
    assert {a for e in _elements(root) for a in e.attrib} == {a.get("name") for a in xsd.iter(f"{XS}attribute")} | {"domain"}


def test_which_children_are_required():
    root, wrong = _every_field(), []
    for element in _elements(root):
        parent = element.getparent()
        if parent is None:
            continue
        place = parent.index(element)
        parent.remove(element)
        if _structure_ok(root) == (element.tag in REQUIRED_CHILDREN.get(parent.tag, "").split()):
            wrong.append(f"{parent.tag}/{element.tag}")
        parent.insert(place, element)
    assert wrong == [] and not _errors(root)


def test_which_containers_may_be_empty():
    """형상 · 툴패스 · 참조 목록은 비어 있어도 되고, 공정은 하나 이상 있어야 한다."""
    root, wrong = _every_field(), []
    for element in _elements(root):
        children = list(element)
        if not children:
            continue
        for child in children:
            element.remove(child)
        if _structure_ok(root) == (element.tag in REQUIRED_CHILDREN or element.tag == "operations"):
            wrong.append(element.tag)
        element.extend(children)
    assert wrong == [] and not _errors(root)


def test_which_tags_may_repeat():
    root, wrong = _every_field(), []
    for element in _elements(root):
        if element.getparent() is None:
            continue
        twin = copy.deepcopy(element)
        element.addnext(twin)
        if _structure_ok(root) != (element.tag in REPEATABLE):
            wrong.append(f"{element.getparent().tag}/{element.tag}")
        twin.getparent().remove(twin)
    assert wrong == [] and not _errors(root)


def test_which_attributes_are_required():
    root, wrong = _every_field(), []
    for element in _elements(root):
        for name, value in element.items():
            del element.attrib[name]
            if _structure_ok(root) == (name in REQUIRED_ATTRIBUTES.get(element.tag, "").split()):
                wrong.append(f"{element.tag}/@{name}")
            element.set(name, value)
    assert wrong == [] and not _errors(root)


def _value_places(root):
    """값이 들어가는 자리마다 (부모, 이름, 지금 값, 값을 바꾸는 함수)."""
    for element in _elements(root):
        for name, value in element.items():
            yield element.tag, name, value, functools.partial(element.set, name)
        if len(element) == 0 and (element.text or "").strip():
            yield element.getparent().tag, element.tag, element.text, functools.partial(setattr, element, "text")


def test_which_values_are_accepted():
    root, wrong, used = _every_field(), [], set()
    for parent, name, current, change in list(_value_places(root)):
        key = f"{parent}/{name}" if f"{parent}/{name}" in VALUES else name
        assert key in VALUES or name in ONE_VALUE, f"{parent}/{name}: 값의 규칙을 VALUES 에 적어야 한다"
        good, bad = VALUES.get(key, ((current,), ("", "x")))
        for value in (*good, *bad):
            change(value)
            if _structure_ok(root) != (value in good):
                wrong.append(f"{parent}/{name}={value[:20]!r}")
        change(current)
        used.add(key)
    assert wrong == [] and not _errors(root)
    assert set(VALUES) <= used


def test_order_of_tags_is_free_except_in_two_places():
    """묶음 안 순서를 뒤집어도 통과한다. 예외는 tool_reference 와 circular_move 둘뿐이다 (P1.3-6)."""
    fixed = {"tool_reference", "circular_move"}
    root = _every_field()
    for element in _elements(root):
        if element.tag not in fixed:
            element[:] = reversed(element)
    assert not _errors(root)
    for tag in fixed:
        root = _every_field()
        element = next(root.iter(tag))
        element[:] = reversed(element)
        assert not _structure_ok(root), tag


def test_reversed_tags_read_the_same():
    lists = {"features", "operations", "workingsteps", "its_list", "moves", "feature_refs", "tool_reference"}
    root = _sample()
    for element in _elements(root):
        if element.tag not in lists:
            element[:] = reversed(element)
    assert not _errors(root)
    assert steps_from_plan(root) == steps_from_plan(_sample())


def test_an_arc_has_a_center_or_a_radius_but_not_both():
    root = _every_field()
    with_center, with_radius = root.iter("circular_move")
    with_radius.find("radius").addprevious(copy.deepcopy(with_center.find("center")))
    assert not _structure_ok(root)


# ---------------------------------------------------------------------------
# 참조 · 루트 · 공구
# ---------------------------------------------------------------------------
STEP = "work_plans/work_plan/workingsteps/working_step"
OPERATION = "operations/bottom_and_side_rough_milling"


def _changed(change):
    root = _sample()
    change(root)
    return _errors(root)


def _set(path, text):
    def change(root):
        root.find(path).text = text
    return change


def _second_plan(root):
    twin = copy.deepcopy(root.find("work_plans/work_plan"))
    twin.find("its_id").text = "PLAN2"
    root.find("work_plans").append(twin)


@pytest.mark.parametrize("change, word", [
    (_set(f"{STEP}/operation_ref", "OP99"), "OP99"),
    (_set(f"{STEP}/feature_refs/str", "F_none"), "F_none"),
    (_set(f"{STEP}/its_id", "WS02"), "WS02"),
    (_set(f"{STEP}/order", "2"), "'2'"),
    (_set("features/slot/its_id", "F_slot_2"), "F_slot_2"),
    (_set("features/slot/feature_no", "2"), "'2'"),
    (_set(f"{OPERATION}/its_id", "OP02_SLOT2_ROUGH"), "OP02_SLOT2_ROUGH"),
    (_second_plan, "work_plan"),
], ids=["없는 공정 참조", "없는 형상 참조", "스텝 id 중복", "순서 중복", "형상 id 중복", "형상 번호 중복", "공정 id 중복",
        "work_plan 둘"])
def test_broken_references_are_rejected_and_the_error_names_the_cause(change, word):
    errors = _changed(change)
    assert errors and any(word in e for e in errors), errors


def test_custom_root_is_not_a_plan():
    """<TOOLPATH_RIGHT> 처럼 방향을 루트 이름에 넣은 파일은 받지 않는다 (P1.3-2)."""
    root = _sample()
    root.tag = "TOOLPATH_RIGHT"
    assert _errors(root)


def test_single_tool_is_valid_so_the_caller_checks_the_root():
    """공구 XSD 를 include 하므로 공구 태그 하나도 이 스키마를 통과한다. 루트 이름은 부르는 쪽이 본다 (P1.2)."""
    assert not _errors(etree.fromstring('<endmill schema_version="1.0" domain="MILLING"/>'))


def test_schema_hint_left_by_an_editor_is_ignored():
    """XML 편집기가 루트에 붙이는 속성. 검증은 늘 우리 XSD 로 하고 거기 적힌 주소는 읽지 않는다 (P1.3-2)."""
    root = _sample()
    root.set("{http://www.w3.org/2001/XMLSchema-instance}noNamespaceSchemaLocation", "http://127.0.0.1:1/none.xsd")
    assert not _errors(root)


def test_unclassified_feature_and_operation():
    """소재 크기가 없는 스텝 · 호출만 된 공구를 값을 지어내지 않고 적는 자리."""
    steps = _columns(parse_nc_cutting_conditions(NC_PROGRAMS["호출만 한 공구"], tools=TOOLS))
    root = _reparsed(plan_from_steps(steps))
    assert not _errors(root)
    assert [f.tag for f in root.find("features")] == ["unclassified_feature"]
    assert [o.tag for o in root.find("operations")] == ["unclassified_operation"] * 2
    assert [len(refs) for refs in root.iter("feature_refs")] == [0, 1]


@pytest.mark.parametrize("tag, valid", [
    ("endmill", True), ("twist_drill", True), ("touch_probe", True), ("reference_tool", True),
    ("grooving_tool", False), ("cutting_component", False), ("unknown_tool", False), ("tool_catalog", False),
])
def test_tool_reference_takes_only_milling_tools(tag, valid):
    def change(root):
        reference = root.find(f"{OPERATION}/tool_reference")
        reference.replace(reference.find("endmill"), etree.Element(tag, schema_version="1.0", domain="MILLING"))
    assert (_changed(change) == []) == valid


def test_tool_inside_a_plan_follows_the_same_table():
    """공정계획 안의 공구도 카탈로그와 같은 규칙이다 (엔드밀에 선단각을 적으면 오류)."""
    def change(root):
        etree.SubElement(root.find(f"{OPERATION}/tool_reference/endmill/geometry"), "point_angle").text = "118"
    assert any("point_angle" in e for e in _changed(change))


@pytest.mark.parametrize("text", ["710", "710.0", "710.0000000000001", "7.1e2", "1e-16", " 710 "])
def test_plan_numbers_accept_what_programs_write(text):
    """계획은 프로그램이 만든 실수 표기를 그대로 받는다 (공구 제원은 DB 열이 DECIMAL 이라 더 엄격하다)."""
    assert _changed(_set(f"{OPERATION}/technology/feed_rate", text)) == []


def test_error_points_at_the_line():
    with open(PLAN_SAMPLE, encoding="utf-8") as f:
        lines = f.read().split("\n")
    number = next(i for i, line in enumerate(lines) if "<feed_rate>710.0</feed_rate>" in line)
    lines[number] = lines[number].replace("710.0", "None")
    (error,) = _errors(etree.fromstring("\n".join(lines).encode("utf-8"), safe_xml_parser()))
    assert error.startswith(f"{number + 1}: Element 'feed_rate'") and "'None'" in error
