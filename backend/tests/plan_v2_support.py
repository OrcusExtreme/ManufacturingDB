"""표준 형식(v2) 시험이 함께 쓰는 것: 시험용 공구, NC → 워킹스텝 → 표준 XML, 왕복 비교.

docs/schemas/examples 의 표준 형식 예제 두 개도 여기서 만든다: python backend/tests/plan_v2_support.py --write

공구의 게이지 길이(120.5)와 날장은 시험용 값이다. 실험실 공구 마스터의 T01 ~ T03 에는 게이지 길이가 아직 없다.
"""
import os
import sys

from lxml import etree

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND not in sys.path:
    sys.path.append(BACKEND)

import tool_xml
import tool_xml_v2
from parsers.nc_parser import parse_nc_cutting_conditions
from parsers.stepnc_plan_v2 import read_standard_plan
from parsers.stepnc_plan_v2_export import standard_plan_from_steps
from stepnc_binding import GENERATED_FROM_NC, MDB_NS, SYSTEM_NAME, read_document, strip_extension
from tool_inserter import parse_tool_master

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
EXTERNAL_PLAN = os.path.join(FIXTURES, "external_plan_pure_standard.xml")
O0911, O0912, O1110 = (os.path.join(FIXTURES, name) for name in ("O0911_20260911.nc", "O0912_edgecam.nc", "O1110_20261111_mmas.nc"))
EXAMPLES = os.path.join(os.path.dirname(BACKEND), "docs", "schemas", "examples")
PLAN_SAMPLE, CATALOG_SAMPLE = "milling_plan_O0911_standard_sample.xml", "tool_catalog_standard_sample.xml"
LAB_STOCK = (121.0, 101.0, 28.0, "corner")
# 표준 쪽에 자리가 없어 mdb 를 떼면 사라지는 칸과, 두 형식이 다르게 적는 칸
NOT_COMPARED = {"plan_step_id", "feature_id_ref", "operation_id_ref", "setup_info", "planned_tool_spec", "spec_xml", "plan_note", "allowance"}


def tool_row(code, cls, diameter, teeth=2, gauge=120.5, edge=30.0, **more):
    row = dict.fromkeys(tool_xml.TOOL_COLUMNS)
    own = more.pop("own", {})
    row |= {"tool_code": code, "iso14649_class": cls, "cutter_diameter": diameter, "number_of_teeth": teeth, "gauge_length": gauge,
            "cutting_edge_length": edge, "hand_of_cut": "RIGHT", "stock_count": 1, **more}
    box = etree.Element(cls.lower())
    if own:
        standard = etree.SubElement(box, "standard_attributes")
        for name, value in own.items():
            etree.SubElement(standard, name).text = value
    return row | tool_xml.spec_xml_columns(row, extensions_from=box)


TOOLS = {number: tool_row(f"T{number:02d}", cls, diameter, **more) for number, cls, diameter, more in (
    (1, "ENDMILL", 2.0, {}), (2, "ENDMILL", 4.0, {}), (3, "ENDMILL", 6.0, {}), (6, "ENDMILL", 12.0, {}), (9, "ENDMILL", 8.0, {}),
    (10, "BULLNOSE_ENDMILL", 10.0, {"corner_radius": 1.0}), (7, "TWIST_DRILL", 6.8, {"point_angle": 118.0}),
    (8, "TAPPING_CUTTING_TOOL", 8.0, {"own": {"thread_form_type": "M", "thread_size": "8", "thread_pitch": "1.25", "taper_thread_count": "4"}}),
    (12, "SPOTDRILL", 10.0, {"point_angle": 90.0}),
    (13, "ROTATING_BORING_CUTTING_TOOL", 20.0, {"own": {"minimum_cutting_diameter": "18", "retract_movement_forbidden": "false"}}),
    (14, "REAMING_CUTTING_TOOL", 8.0, {"own": {"taper_length": "2"}}), (29, "FACEMILL", 125.0, {"teeth": 6, "approach_angle": 45.0}))}


# ───────────────────────── 실험실 공구 · 모든 공구 종류 ─────────────────────────
TOOL_MASTER_CSV = os.path.join(os.path.dirname(BACKEND), "docs", "tool_iso14649.csv")


def with_test_lengths(row):
    """장착 공구의 빈 게이지 길이 · 날장에 시험용 값을 넣은 행. 실제 값이 아니다."""
    row = dict(row)
    if row["tool_code"]:
        for column, value in (("gauge_length", 120.5), ("cutting_edge_length", 30.0)):
            if row[column] is None and column in tool_xml_v2.required_columns((row["iso14649_class"] or "").lower()):
                row[column] = value
        row |= tool_xml.spec_xml_columns(row, extensions_from=row.get("spec_xml"))
    return row


def lab_tools(test_lengths=True):
    """{T번호: 공구 마스터의 행}. 장착 공구만."""
    rows = [row for row in parse_tool_master(TOOL_MASTER_CSV) if row["tool_code"]]
    rows = [with_test_lengths(row) if test_lengths else row | tool_xml.spec_xml_columns(row) for row in rows]
    return {int(row["tool_code"][1:]): row for row in rows}


_FILLED = {
    "Its_id": "T31", "Standard_identifier": "ISO 513", "Material_identifier": "HW-K20", "Diameters": "6 10", "Step_length": "5 12",
    "Effective_cutting_diameter": "12", "Overall_assembly_length": "121.5", "Tool_functional_length": "120", "Maximum_depth_of_cut": "26",
    "Thread_form_type": "M", "Thread_size": "12", "Thread_pitch": "1.75", "Point_angle": "118", "Included_angle": "60", "Taper_angle": "3",
    "Retract_movement_forbidden": "false", "Coolant_through_tool": "true"}
_FILLED_CELLS = {"tool_code": "T31", "manufacturer": "YG-1", "model_code": "EM-12<A&B>", "memo": "시험용", "coating_type": "TiAlN",
                 "tool_material": "HSS", "coolant_through": "false", "hand_of_cut": "RIGHT"}


def filled_template(tag):
    """빈 템플릿의 빈 자리를 모두 채운 파일. 실제로 있는 공구가 아니다."""
    root = etree.fromstring(tool_xml.export_blank_template_xml(tag))
    for leaf in root.iter(etree.Element):
        name = etree.QName(leaf).localname
        if len(leaf) or (leaf.text or "").strip() or name == "Material_property":
            continue
        if etree.QName(leaf).namespace == MDB_NS:
            leaf.text = _FILLED_CELLS.get(name) or ("2" if name in ("number_of_teeth", "stock_count") else "4.5")
        elif name == "Edge_radius":
            leaf.text = "6" if tag == "ballnose_endmill" else "0.5"
        else:
            leaf.text = _FILLED.get(name) or ("4" if tool_xml_v2.attribute_kind(name[:1].lower() + name[1:]) in ("int", "number") else "right")
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


# ───────────────────────── NC 견본 ─────────────────────────
def _mill(*moves, tool=6, start="X30Y-10", spindle="S4000M3", extra=()):
    return "\n".join((f"M6T{tool}", spindle, *extra, f"G90G0{start}Z5", *moves, "G0Z5", "M30"))


def _cycle(*lines, tool=7, spindle="S1200M3"):
    return "\n".join((f"M6T{tool}", spindle, "G90G0X0Y0Z5", *lines, "G80", "G0Z50", "M30"))


S60 = (60.0, 60.0, 20.0, "corner")
# {이름: (NC, 소재)}. NC 파서가 만드는 형상 · 작업 · 이동의 갈래를 하나씩 지난다
PROGRAMS = {
    "왼쪽 단": (_mill("G1Z-2F500", "Y70", start="X4Y-10"), S60),
    "오른쪽 단": (_mill("G1Z-2F500", "Y70", start="X58Y-10"), S60),
    "X 방향 단": (_mill("G1Z-2F500", "X70", start="X-10Y3"), S60),
    "평면": (_mill("G1Z-0.5F500", "X60", "Y10", "X0", "Y20", "X60", "Y30", "X0", "Y40", "X60", "Y50", "X0", "Y60", "X60", "G0Z5", "G0X30Y-10",
                 "G1Z-3", "Y70", start="X0Y0"), S60),
    "막힌 포켓": (_mill("G1Z-2F500", "X40", "Y25", "X20", "Y30", "X40", start="X20Y20"), S60),
    "뚫린 포켓": (_mill("G1Z-20F500", "X40", "Y25", "X20", "Y30", "X40", start="X20Y20"), S60),
    "한쪽이 열린 포켓": (_mill("G1Z-2F500", "X40", "Y25", "X-10", "Y30", "X40", tool=10, start="X-10Y20", extra=("M8",)), S60),
    "모서리 포켓": (_mill("G1Z-2F500", "X20", "Y15", "X-10", "Y0", "X20", start="X-10Y10"), S60),
    "한쪽이 막힌 슬롯": (_mill("G1Z-2F500", "Y40"), S60),
    "넓은 슬롯": (_mill("G1Z-2F500", "Y50", "X33", "Y-10"), S60),
    "양쪽이 막힌 슬롯": (_mill("G1Z-2F500", "Y45", start="X30Y10"), S60),
    "비스듬한 슬롯": (_mill("G1Z-2F500", "X40Y40", start="X20Y20"), S60),
    "꺾인 경로": (_mill("G1Z-2F500", "Y30", "X70", start="X20Y-10"), S60),
    "나선 진입 · 원호": (_mill("G1Z0F200", "G3X34Y30I-4J0Z-2F800", "G3X34Y30I-4J0Z-4", "G3X34Y30I-4J0", tool=9, start="X34Y30", spindle="S8000M4"), S60),
    "황삭 뒤 정삭": (_mill("G1Z-1.9F500", "Y70", "G0Z5", "G0Y-10", "G1Z-2F300", "Y70"), S60),
    "원점이 가운데인 소재": (_mill("G1Z-2F500", "Y40", start="X0Y-40"), (60.0, 60.0, 20.0, "center")),
    "공구 호출만 있는 공구": ("\n".join(("M6T9", "S1000M3", "G0X0Y0Z50", "M5", _mill("G1Z-2F710", "Y70", spindle="S3800M3"))), S60),
    "보정 · 절삭유": ("\n".join(("M6T6", "S4000M3", "M8", "M88", "G90G0X30Y-10Z5", "G41D6", "G1Z-2F500", "Y70", "G40", "G0Z5", "M30")), S60),
    "구멍 셋": (_cycle("G99G81X10Y10Z-5R2F100", "X20", "X30"), S60),
    "구멍 스물넷": (_cycle("G99G81X2Y10Z-5R2F100", *(f"X{2 + 2 * i}" for i in range(1, 25))), S60),
    "관통 구멍 하나": (_cycle("G99G81X10Y10Z-25R2F100"), S60),
    "소재를 모르는 구멍": (_cycle("G99G81X10Y10Z-5R2F100", "X20"), None),
    "센터 · 드릴 · 탭": ("\n".join((
        "M6T12", "S2000M3", "G90G0X0Y0Z5", "G99G81X10Y10Z-2R2F100", "X20", "G80", "G0Z50", "M6T7", "S1200M3", "G90G0X0Y0Z5",
        "G99G83X10Y10Z-15R2Q3F100", "X20", "G80", "G0Z50", "M6T8", "S300M3", "G0X0Y0Z5", "M29S300", "G99G84X10Y10Z-12R3F375", "X20",
        "G80", "G0Z50", "M30")), S60),
    "보링": (_cycle("G99G86X30Y30Z-25R3F80", tool=13, spindle="S800M3"), S60),
    "리머": (_cycle("G99G85X30Y30Z-25R3F80", tool=14, spindle="S800M3"), S60),
}
# 회전당 이송(G95)은 NC 파서가 mm/rev 그대로 적는다. 표준에는 자리가 mm/s 뿐이라 분당 이송으로 바꿔 적는다
FEED_PER_REVOLUTION = _cycle("M29S300", "G95", "G99G84X10Y10Z-12R3F1.25", "X20", tool=8, spindle="S300M3")
# 표준으로 적을 수 없는 NC 와, 거부할 때 알리는 말
REFUSED = {
    "인치": ("G20\n" + _mill("G1Z-2F500", "Y70"), "G20"),
    "주축이 돌지 않음": (_mill("G1Z-2F500", "Y70", spindle="S4000"), "주축"),
    "M29 가 없는 탭": (_cycle("G99G84X10Y10Z-12R3F375", "X20", tool=8, spindle="S300M3"), "탭"),
}


# ───────────────────────── NC → 표준 XML ─────────────────────────
def nc_text(path):
    """NC 견본 파일. EDGECAM 이 만든 파일은 cp949 다."""
    with open(path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp949")


def steps_from(nc, stock=LAB_STOCK, tools=None):
    tools = TOOLS if tools is None else tools
    sizes = {n: {"diameter": float(row["cutter_diameter"]), "kind": row["iso14649_class"], "source": "공구 마스터"}
             for n, row in tools.items() if row["cutter_diameter"]}
    return parse_nc_cutting_conditions(nc, tools=sizes, stock=dict(zip(("x", "y", "z", "origin"), stock)) if stock else None)


def specs_for(steps, tools=None):
    tools = TOOLS if tools is None else tools
    return {s["step_order"]: tools[s["tool_number"]]["spec_xml"] for s in steps if s["tool_number"] in tools}


def part_of(stock=LAB_STOCK, **more):
    return {"project_code": "과제", "part_name": "부품", "material_code": "AL6061", "material_standard": None, "global_tolerance": None,
            **dict(zip(("stock_x", "stock_y", "stock_z", "stock_origin"), stock or (None,) * 4)), **more}


def export(nc, stock=LAB_STOCK, tools=None, steps=None, program="O1", **part):
    """NC 본문 → (워킹스텝, 표준 XML)."""
    steps = steps_from(nc, stock, tools) if steps is None else steps
    return steps, standard_plan_from_steps(steps, part_of(stock, **part), program, specs_for(steps, tools), nc)


def as_a_persons_plan(content):
    """NC 로 만들었다는 표시만 뗀다. 그래야 계획으로 읽힌다."""
    return content.replace(b' generated_from="NC"', b"").replace(GENERATED_FROM_NC.encode(), SYSTEM_NAME.encode())


def differences(steps, plan):
    """DB 에 들어가는 칸이 다른 곳 [(순서, 칸, 원래 값, 읽은 값)].

    형상 크기는 원래 있던 값만 본다. 표준에는 있고 NC 파서는 적지 않던 값(구멍 하나의 위치 등)은 늘어날 수 있다.
    """
    assert len(steps) == len(plan.steps)
    found = []
    for a, b in zip(steps, plan.steps):
        for key in a:
            old, read = a[key], b[key]
            if key == "feature_geometry" and old and read:
                assert set(read) - set(old) <= {"holes", "positions", "bottom", "floor_z"}
                read = {name: read.get(name) for name in old}
            if key not in NOT_COMPARED and old != read:
                found.append((a["step_order"], key, old, read))
    return found


def checked(content):
    """내보낸 파일과 mdb 를 뗀 파일이 모두 표준에 맞는지 보고, 순수 파일의 Document 를 준다."""
    pure = strip_extension(content)
    for data in (content, pure):
        assert read_document(data).problems == []
    assert b"mdb" not in pure
    return read_document(pure)


def round_trip(nc, **options):
    """내보내고 다시 읽어 잃은 값이 없는지 본다. (워킹스텝, 순수 표준 Document, 순수 파일에서 읽은 계획)"""
    steps, content = export(nc, **options)
    doc = checked(content)
    assert differences(steps, read_standard_plan(as_a_persons_plan(content))) == []
    return steps, doc, read_standard_plan(as_a_persons_plan(strip_extension(content)))


# ───────────────────────── 예제 ─────────────────────────
_PLAN_NOTE = """
  밀링 공정계획 예제 (표준 형식: ISO 14649-10 · 11 · 111 을 ISO 10303-28 XML 로 적은 것)

  NC 프로그램 O0911(부품 DB_Test, 121 x 101 x 28 소재에 폭 20 · 깊이 2 슬롯 두 개, T06 Ø12)에서 만들었다. 좌표 · 회전수 ·
  이송 · 절입은 NC 와 같다. 공구의 게이지 길이(120.5)와 날장(30)은 적는 방법을 보이려는 예시 값이라 실제 값이 아니다.

  맨 끝의 mdb:extension 은 표준에 자리가 없는 연구실 값이다. 통째로 지워도 표준에 맞는 파일이고, 그대로 등록할 수 있다.
"""
_CATALOG_NOTE = """
  공구 마스터 예제 (표준 형식: ISO 14649-111 을 ISO 10303-28 XML 로 적은 것)

  표준이 꼭 요구하는 값을 갖춘 장착 공구는 표준 쪽에, 나머지 값과 값이 모자란 공구 · 미장착 재고는 맨 끝의 mdb:extension 에
  있다. mdb:missing 이 그 공구에 모자란 값이다. T06 의 게이지 길이(120.5)와 날장(30), 홀더(assembly)와 추천 절삭조건은 적는
  방법을 보이려는 예시 값이라 실제 값이 아니다.

  공구 마스터는 올린 파일의 내용으로 통째로 바뀐다. 이 예제를 올리면 공구가 일곱 개만 남는다.
"""


def samples():
    """{파일 이름: 내용}."""
    _steps, plan = export(nc_text(O0911), program="O0911", project_code="Alchemist", part_name="DB_Test")
    rows = tool_xml.parse_tool_catalog_xml(os.path.join(EXAMPLES, "tool_catalog_milling_sample.xml"))
    for row in rows:
        if row["tool_code"] == "T06":
            row |= {"gauge_length": 120.5, "cutting_edge_length": 30.0}
            row |= tool_xml.spec_xml_columns(row, extensions_from=row["spec_xml"])
    found = {PLAN_SAMPLE: (_PLAN_NOTE, as_a_persons_plan(plan)), CATALOG_SAMPLE: (_CATALOG_NOTE, tool_xml.export_tool_catalog_xml(rows))}
    return {name: content.replace(b"?>\n", f"?>\n<!--{note}-->\n".encode(), 1) for name, (note, content) in found.items()}


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit("사용법: python backend/tests/plan_v2_support.py --write")
    for _name, _content in samples().items():
        with open(os.path.join(EXAMPLES, _name), "wb") as _f:
            _f.write(_content)
        print(_name, len(_content))
