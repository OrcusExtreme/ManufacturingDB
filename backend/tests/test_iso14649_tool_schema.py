"""공구 XML 의 v1 규격 (docs/schemas/iso14649_tool_v1.xsd · templates_v1 · examples) 검증.

v1 은 DB 에 저장하는 형식(tool.spec_xml)이고, v3.3.7 까지 파일로 주고받던 형식이다. 지금 주고받는 표준 형식(v2)은
test_iso14649_tool_v2.py 가 본다.

docs/iso14649_milling_xml_guideline.md P1 의 완료 기준을 시험으로 고정한다:
  - ALLOWED_CLASSES 29개 전부에 태그가 있고, 클래스별 허용/금지 표(P1.4)가 XSD 와 칸 하나까지 같다
  - 값의 길이 · 자릿수 · 허용 값이 CSV 검사(tool_inserter)와 같다
  - docs/tool_iso14649.csv 50행이 CSV -> XML -> CSV 에서 바이트 하나 안 바뀐다

공구를 XML 로 적고 읽는 쪽은 실제 코드(tool_xml)를 그대로 쓴다. 틀린 파일을 거르는 문장과 확장 영역은
test_tool_xml.py 가 본다.

실제 MySQL 은 쓰지 않는다.
"""
import copy
import functools
import os
import re
import sys
from decimal import Decimal

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from tool_inserter import (_DECIMAL_COLUMNS, _INTEGER_COLUMNS, _STRING_LIMITS, _TOOL_MASTER_NAME_HINTS,
                           ALLOWED_CLASSES, HAND_OF_CUT_VALUES, TOOL_COLUMNS, _normalize_row,
                           is_tool_master_file, parse_tool_master, rows_to_csv)
from tool_xml import export_tool_catalog_xml, parse_tool_catalog_xml, read_tool_cells, tool_dict_to_xml_element
from xml_safe import safe_xml_parser

PROJECT = os.path.dirname(backend_dir)
SCHEMAS = os.path.join(PROJECT, "docs", "schemas")
TOOL_XSD = os.path.join(SCHEMAS, "iso14649_tool_v1.xsd")
TEMPLATES = os.path.join(SCHEMAS, "templates_v1")
CATALOG_SAMPLE = os.path.join(SCHEMAS, "examples", "tool_catalog_milling_sample.xml")
TOOL_CSV = os.path.join(PROJECT, "docs", "tool_iso14649.csv")
XS = "{http://www.w3.org/2001/XMLSchema}"

SCHEMA = etree.XMLSchema(etree.parse(TOOL_XSD, safe_xml_parser()))

# ---------------------------------------------------------------------------
# 가이드라인 P1.4 의 표
# ---------------------------------------------------------------------------
# 묶음 -> 그 안의 태그 (= tool 테이블 열 이름. iso14649_class 는 공구 태그 이름이 맡는다)
GROUPS = {
    "identification": ("tool_code", "manufacturer", "model_code", "hand_of_cut"),
    "geometry": ("cutter_diameter", "shank_diameter", "cutting_edge_length", "overall_length", "usable_length",
                 "corner_radius", "point_angle", "approach_angle", "helix_angle", "number_of_teeth"),
    "technology": ("tool_material", "coating_type", "coolant_through"),
    "shopfloor": ("stock_count", "gauge_length", "memo"),
}
EXTENSIONS = ("cutting_components", "assembly", "recommended_cutting_data")      # XML 에만 있는 칸
GROUP_OF = {column: group for group, columns in GROUPS.items() for column in columns}

# 공구 태그 -> XSD 가 금지하는 태그 (표의 '—' 칸). 나머지는 모두 허용이다.
_FORBIDDEN = {
    ("endmill", "ballnose_endmill", "bullnose_endmill"):
        {"point_angle", "approach_angle", "cutting_components"},
    ("facemill", "shouldermill", "rotating_boring_cutting_tool"):
        {"point_angle", "helix_angle"},
    ("side_mill", "t_slot_mill", "dovetail_mill", "thread_mill", "profiled_end_mill"):
        {"point_angle"},
    ("twist_drill", "tapered_drill", "step_drill", "spotdrill", "counterbore", "countersink"):
        {"corner_radius", "approach_angle", "cutting_components"},
    ("spade_drill",):
        {"corner_radius", "approach_angle", "helix_angle"},
    ("reaming_cutting_tool", "tapered_reamer", "combined_drill_and_reamer", "tapping_cutting_tool",
     "combined_drill_and_tap"):
        {"corner_radius", "cutting_components"},
    ("touch_probe", "reference_tool"):
        {"cutting_edge_length", "corner_radius", "point_angle", "approach_angle", "helix_angle", "tool_material",
         "coating_type", "cutting_components", "recommended_cutting_data"},
    ("cutting_component",):
        {"tool_code", "cutter_diameter", "shank_diameter", "overall_length", "usable_length", "point_angle",
         "helix_angle", "number_of_teeth", "cutting_components", "assembly", "recommended_cutting_data"},
    ("unknown_tool",):
        {"tool_code", "cutting_components", "assembly", "recommended_cutting_data"},
    ("general_turning_tool", "grooving_tool", "knurling_tool", "turning_threading_tool"):
        {"point_angle", "helix_angle"},
}
FORBIDDEN = {tag: cells for tags, cells in _FORBIDDEN.items() for tag in tags}
UNCLASSIFIED = {"cutting_component", "unknown_tool"}                              # iso14649_class 가 NULL 인 재고
TURNING = {"general_turning_tool", "grooving_tool", "knurling_tool", "turning_threading_tool"}

VALID_TEXT = {"tool_code": "T06", "manufacturer": "WIDIN", "model_code": "ABC-1", "hand_of_cut": "RIGHT",
              "tool_material": "CARBIDE", "coating_type": "DLC", "coolant_through": "true", "memo": "메모"}


def _errors(element_or_tree):
    """XSD 오류 목록 ('줄: 내용'). 비어 있으면 통과."""
    SCHEMA.validate(element_or_tree)
    return [f"{e.line}: {e.message}" for e in SCHEMA.error_log]


def _empty_tool(tag):
    return etree.Element(tag, schema_version="1.0", domain="UNKNOWN" if tag in UNCLASSIFIED else "MILLING")


def _with_cell(tag, cell, text=None):
    """태그 하나만 적힌 공구."""
    tool = _empty_tool(tag)
    if cell in EXTENSIONS:
        etree.SubElement(tool, cell)
    else:
        etree.SubElement(etree.SubElement(tool, GROUP_OF[cell]), cell).text = VALID_TEXT.get(cell, "1") \
            if text is None else text
    return tool


def tool_tag(row):
    return tool_dict_to_xml_element(row).tag


def round_trip(rows):
    """행 목록 -> <tool_catalog> 파일 -> 행 목록 (CSV 21개 열만)."""
    data = export_tool_catalog_xml(rows, "v1")
    assert not _errors(etree.fromstring(data, safe_xml_parser()))
    return [{column: row[column] for column in TOOL_COLUMNS} for row in parse_tool_catalog_xml(data)]


# ---------------------------------------------------------------------------
# 파일
# ---------------------------------------------------------------------------
def _schema_files():
    return sorted(os.path.relpath(os.path.join(folder, name), SCHEMAS).replace(os.sep, "/")
                  for folder, _, names in os.walk(SCHEMAS) for name in names if name.endswith((".xsd", ".xml")))


GENERATED = [name for name in _schema_files() if name.startswith("v2/") and name != "v2/mdb_extension.xsd"]


def test_the_planned_files_exist():
    """빈 템플릿은 공구 분류 29종과 분류가 없는 재고 2종에 하나씩, 두 형식으로 있다. v2/ 의 XSD 는 표준 사전에서 만든다."""
    assert [name for name in _schema_files() if name not in GENERATED] == sorted(
        ["iso14649_tool_v1.xsd", "iso14649_milling_plan_v1.xsd", "v2/mdb_extension.xsd",
         "examples/tool_catalog_milling_sample.xml", "examples/milling_plan_O0911_sample.xml",
         "examples/tool_catalog_standard_sample.xml", "examples/milling_plan_O0911_standard_sample.xml"]
        + [f"{folder}/{name}.xml" for folder in ("templates", "templates_v1") for name in (
            *(cls.lower() for cls in ALLOWED_CLASSES), "cutting_component", "unknown_tool")])
    assert len(GENERATED) == 15


@pytest.mark.parametrize("name", _schema_files())
def test_files_follow_the_writing_rules(name):
    """P1.3-1: UTF-8 선언, LF, 들여쓰기 2칸."""
    with open(os.path.join(SCHEMAS, name), "rb") as f:
        data = f.read()
    assert data.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n')
    assert b"\r" not in data and b"\t" not in data and data.endswith(b">\n")
    if name in GENERATED:                                   # 만드는 프로그램이 한 칸씩 들여 쓴다. 지금 사전과 같은지는 v2 시험이 본다
        return
    for number, line in enumerate(data.decode("utf-8").split("\n"), start=1):
        assert line == line.rstrip(), f"{number}행 끝에 공백"
        if line.lstrip().startswith("<"):
            assert (len(line) - len(line.lstrip())) % 2 == 0, f"{number}행 들여쓰기"


@pytest.mark.parametrize("name", _schema_files())
def test_file_names_never_look_like_a_tool_master(name):
    """예제를 감시 폴더에 복사해도 공구 마스터로 읽히지 않는다. P3 에서 .xml 확장자를 받아도 이름 힌트에 걸리지 않는다."""
    base = os.path.basename(name)
    assert not is_tool_master_file(base)
    assert not any(hint in base for hint in _TOOL_MASTER_NAME_HINTS)


# ---------------------------------------------------------------------------
# 클래스와 태그
# ---------------------------------------------------------------------------
def _global_elements():
    return {e.get("name") for e in etree.parse(TOOL_XSD).getroot().findall(f"{XS}element")}


def test_every_allowed_class_has_a_tag():
    """태그가 없는 클래스가 있으면 CSV 로는 들어가는데 XML 로는 내보낼 수 없는 공구가 생긴다."""
    tags = {cls.lower() for cls in ALLOWED_CLASSES}
    assert len(tags) == 29
    assert _global_elements() == tags | UNCLASSIFIED | {"tool_catalog"}
    assert set(FORBIDDEN) == tags | UNCLASSIFIED


def test_mounted_tool_group_has_the_25_milling_tools():
    """공정계획의 tool_reference 가 쓰는 묶음: 밀링 24 + reference_tool. 선반 · 미분류 재고는 들어가지 않는다."""
    group = etree.parse(TOOL_XSD).getroot().find(f"{XS}group[@name='MillingToolChoiceGroup']")
    refs = [e.get("ref") for e in group.iter(f"{XS}element")]
    assert len(refs) == len(set(refs)) == 25
    assert set(refs) == {cls.lower() for cls in ALLOWED_CLASSES} - TURNING


@pytest.mark.parametrize("tag", sorted(FORBIDDEN))
def test_allowed_and_forbidden_tags_match_the_table(tag):
    """표의 칸마다 그 태그 하나만 적은 공구를 만들어 통과/거부가 표와 같은지 본다."""
    cells = [*GROUP_OF, *EXTENSIONS]
    assert len(cells) == 23
    assert {c for c in cells if _errors(_with_cell(tag, c))} == FORBIDDEN[tag]
    assert not _errors(_empty_tool(tag))                                          # 아는 값이 없는 재고도 적을 수 있다
    for group in GROUPS:                                                          # 묶음 안도 모두 선택이다
        tool = _empty_tool(tag)
        etree.SubElement(tool, group)
        assert not _errors(tool), group
    in_catalog = etree.Element("tool_catalog", schema_version="1.0", standard="ISO-14649-111")
    in_catalog.append(_empty_tool(tag))
    assert not _errors(in_catalog)


def test_forbidden_tag_error_names_the_tag_and_line():
    drill = etree.fromstring(b"""<twist_drill schema_version="1.0" domain="MILLING">
  <geometry unit="mm" angle_unit="deg">
    <cutter_diameter>6.8</cutter_diameter>
    <corner_radius>0.8</corner_radius>
  </geometry>
</twist_drill>""", safe_xml_parser())
    (error,) = _errors(drill)
    assert error.startswith("4: Element 'corner_radius'")


# ---------------------------------------------------------------------------
# 값의 범위 = CSV 검사
# ---------------------------------------------------------------------------
def _csv_accepts(column, text):
    _, problems = _normalize_row({column: text})
    return column not in {name for name, _ in problems}


def _xml_accepts(column, text):
    tag = next(t for t in sorted(FORBIDDEN) if column not in FORBIDDEN[t])
    return not _errors(_with_cell(tag, column, text))


def _boundary_values(column):
    if column in _DECIMAL_COLUMNS:
        precision, scale = _DECIMAL_COLUMNS[column]
        limit, step = Decimal(10) ** (precision - scale), Decimal(1).scaleb(-scale)
        good = ["0", str(step), str(limit - step), str(limit - step) + "00", "12.5"]
        bad = [str(limit), str(step / 10), str(limit - step) + "1", "-1", "-0.5", "abc", "None", "[]", "1,5", "12mm",
               "NaN", "INF"]
    elif column in _INTEGER_COLUMNS:
        good, bad = ["0", "3", "2147483647"], ["-1", "2.5", "abc", "None", "[]", "NaN"]
    elif column in _STRING_LIMITS:
        limit = _STRING_LIMITS[column]
        good, bad = ["x", "가" * limit, "R390-11T308M-PM (2날) & <특수>"[:limit]], ["가" * (limit + 1)]
    elif column == "hand_of_cut":
        good, bad = list(HAND_OF_CUT_VALUES), ["UP", "None"]
    elif column == "tool_code":
        good, bad = ["T6", "T06", "T006", "T99", "T10"], ["T100", "T", "X6", "T6_10", "T-6", "None", "T0", "T00", "T000"]
    elif column == "coolant_through":
        good, bad = ["1", "0"], ["2", "None", "[]", "yes!"]
    else:
        assert column == "memo"
        good, bad = ["가" * 5000, "첫 줄\n둘째 줄"], []
    return good, bad


@pytest.mark.parametrize("column", sorted(GROUP_OF))
def test_value_limits_are_the_same_as_for_csv(column):
    good, bad = _boundary_values(column)
    for text in good:
        assert _csv_accepts(column, text) and _xml_accepts(column, text), text
    for text in bad:
        assert not _csv_accepts(column, text) and not _xml_accepts(column, text), text


def test_each_column_has_one_type_in_every_tool():
    """위 시험은 열마다 한 클래스만 본다. 같은 열이 클래스마다 다른 타입을 쓰지 않아야 그것으로 충분하다."""
    types = {}
    for element in etree.parse(TOOL_XSD).iter(f"{XS}element"):
        if element.get("name") in GROUP_OF:
            types.setdefault(element.get("name"), set()).add(element.get("type"))
    assert set(types) == set(GROUP_OF)
    assert {column: found for column, found in types.items() if len(found) != 1} == {}


@pytest.mark.parametrize("column, text", [
    ("tool_code", "t6"), ("tool_code", "6"), ("hand_of_cut", "right"), ("number_of_teeth", "3.0"),
    ("cutter_diameter", "1e2"), ("coolant_through", "Y"),
])
def test_notations_only_csv_accepts(column, text):
    """엑셀을 거친 표기를 봐주는 것은 CSV 뿐이다. XML 은 정해진 표기만 받는다 (P1.3)."""
    assert _csv_accepts(column, text) and not _xml_accepts(column, text)


def test_booleans_are_xml_booleans():
    assert [t for t in ("true", "false", "1", "0", "True", "False", "TRUE", "")
            if _xml_accepts("coolant_through", t)] == ["true", "false", "1", "0"]


def test_empty_tag_is_allowed_only_for_free_text():
    """P1.3-3: 값이 없으면 태그를 뺀다. 빈 태그는 글자 칸에서만 받는다."""
    assert {c for c in GROUP_OF if _xml_accepts(c, "")} == {"manufacturer", "model_code", "tool_material",
                                                           "coating_type", "memo"}


def test_class_is_the_tag_name_not_an_attribute():
    tool = _empty_tool("endmill")
    tool.set("iso14649_class", "ENDMILL")
    assert _errors(tool)


@pytest.mark.parametrize("xml", [
    '<tool_catalog schema_version="1.0" standard="ISO-14649-111"/>',
    '<tool_catalog schema_version="1.0"><endmill schema_version="1.0" domain="MILLING"/></tool_catalog>',
    '<tool_catalog standard="ISO-14649-111"><endmill schema_version="1.0" domain="MILLING"/></tool_catalog>',
    '<tool_catalog schema_version="1.0" standard="ISO-14649-111"><laser_head schema_version="1.0" domain="MILLING"/>'
    '</tool_catalog>',
    '<tool_catalog schema_version="2.0" standard="ISO-14649-111"><endmill schema_version="1.0" domain="MILLING"/>'
    '</tool_catalog>',
    '<tool_catalog schema_version="1.0" standard="ISO-14649-121"><endmill schema_version="1.0" domain="MILLING"/>'
    '</tool_catalog>',
    '<tools><endmill schema_version="1.0" domain="MILLING"/></tools>',
], ids=["공구 0개", "standard 없음", "버전 없음", "없는 클래스", "다른 버전", "다른 standard", "다른 루트"])
def test_malformed_catalog_is_rejected(xml):
    assert _errors(etree.fromstring(xml))


# ---------------------------------------------------------------------------
# 공통 속성과 XML 에만 있는 칸 (인서트 목록 · 홀더 · 추천 절삭조건): 견줄 CSV 열이 없어 규칙을 여기에 적는다
# ---------------------------------------------------------------------------
EXTENDED_TOOL = """<facemill schema_version="1.0" domain="MILLING">
  <geometry unit="mm" angle_unit="deg"/>
  <cutting_components>
    <cutting_component id="INS1">
      <insert_code>WNMU0806</insert_code>
      <corner_radius>0.8</corner_radius>
      <cutting_edge_length>8</cutting_edge_length>
      <thickness>6.5</thickness>
      <edges_per_insert>6</edges_per_insert>
    </cutting_component>
  </cutting_components>
  <assembly>
    <holder_type>BT40-FMB40-60</holder_type>
    <projection_length>60</projection_length>
  </assembly>
  <recommended_cutting_data>
    <material_group code="AL6061" vc_min="200" vc_max="800" fz_min="0.05" fz_max="0.2" ap_max="5"/>
  </recommended_cutting_data>
</facemill>"""
NOT_A_NUMBER = ("", "None", "[]", "NaN", "INF", "-1")
# 태그 · 속성 이름 -> (받는 값, 거부하는 값)
EXTENDED_VALUES = {
    "schema_version": (("1.0",), ("", "2.0")),
    "domain": (("MILLING", "TURNING", "COMMON", "UNKNOWN"), ("", "milling")),
    "unit": (("mm",), ("", "inch")),
    "angle_unit": (("deg",), ("", "rad")),
    "id": (("INS1", "1번 인서트"), ()),
    "code": (("P", "가" * 50), ("", "가" * 51)),
    **dict.fromkeys(("insert_code", "holder_type"), (("", "가" * 100), ("가" * 101,))),
    "corner_radius": (("0", "99.999"), (*NOT_A_NUMBER, "100", "0.0001")),
    "cutting_edge_length": (("0", "9999.99"), (*NOT_A_NUMBER, "10000", "0.001")),
    "edges_per_insert": (("0", "8"), (*NOT_A_NUMBER, "1.5")),
    **dict.fromkeys(("thickness", "projection_length", "vc_min", "vc_max", "fz_min", "fz_max", "ap_max"),
                    (("0", "0.0125", "1200"), NOT_A_NUMBER)),
}


def test_which_extended_values_are_accepted():
    tool, used = etree.fromstring(EXTENDED_TOOL), set()
    for element in tool.iter():
        places = [(name, value, functools.partial(element.set, name)) for name, value in element.items()]
        if len(element) == 0 and element.text:
            places.append((element.tag, element.text, functools.partial(setattr, element, "text")))
        for name, current, change in places:
            good, bad = EXTENDED_VALUES[name]
            for value in (*good, *bad):
                change(value)
                assert (_errors(tool) == []) == (value in good), f"{name}={value!r}"
            change(current)
            used.add(name)
    assert used == set(EXTENDED_VALUES) and not _errors(tool)


def test_which_extended_parts_are_required():
    """태그는 모두 선택이다. 속성은 공구의 schema_version · domain 과 소재 이름(code)만 필수다."""
    tool = etree.fromstring(EXTENDED_TOOL)
    for element in list(tool.iter()):
        for name, value in element.items():
            del element.attrib[name]
            assert (_errors(tool) != []) == (name in ("schema_version", "domain", "code")), name
            element.set(name, value)
        parent = element.getparent()
        if parent is not None:
            place = parent.index(element)
            parent.remove(element)
            assert not _errors(tool), element.tag
            parent.insert(place, element)


def test_which_extended_tags_may_repeat():
    tool = etree.fromstring(EXTENDED_TOOL)
    for element in list(tool.iter())[1:]:
        twin = copy.deepcopy(element)
        element.addnext(twin)
        assert (_errors(tool) == []) == (element.tag in ("cutting_component", "material_group")), element.tag
        twin.getparent().remove(twin)


# ---------------------------------------------------------------------------
# 왕복: CSV -> XML -> CSV
# ---------------------------------------------------------------------------
def test_every_table_column_has_a_place_in_xml():
    assert set(GROUP_OF) | {"iso14649_class"} == set(TOOL_COLUMNS) and len(TOOL_COLUMNS) == 21


def test_tool_master_csv_survives_xml_byte_for_byte():
    """완료 기준: 21개 열이 하나의 손실도 없이 왕복한다 (행 순서 · 빈칸과 0 의 구분 포함)."""
    with open(TOOL_CSV, "rb") as f:
        original = f.read()
    rows = parse_tool_master(TOOL_CSV)
    assert len(rows) == 50 and rows_to_csv(rows) == original
    for fmt in ("v1", "v2"):
        exported = export_tool_catalog_xml(rows, fmt)
        returned = parse_tool_catalog_xml(exported)
        assert returned == rows                                                  # spec_xml 과 해시까지 같다
        assert rows_to_csv(returned) == original
        assert export_tool_catalog_xml(returned, fmt) == exported                # XML 도 다시 내보내면 같은 바이트다


def test_rows_without_a_class_choose_their_tag_by_the_filled_cells():
    """P1.4 선택 규칙. N행은 CSV 파일의 줄 번호다 (헤더가 1행)."""
    tags = {line: tool_tag(row) for line, row in enumerate(parse_tool_master(TOOL_CSV), start=2)}
    assert {line: tag for line, tag in tags.items() if tag in UNCLASSIFIED} == \
        {20: "unknown_tool", 35: "cutting_component"}
    assert tags[24] == "grooving_tool" and tags[6] == tags[17] == "touch_probe" and tags[18] == "reference_tool"


@pytest.mark.parametrize("tag", sorted(FORBIDDEN))
def test_every_allowed_cell_survives_with_extreme_values(tag):
    """허용된 칸을 모두 가장 긴 글자 · 가장 큰 수로 채운 행도 그대로 돌아온다."""
    row = dict.fromkeys(TOOL_COLUMNS)
    if tag not in UNCLASSIFIED:
        row["iso14649_class"] = tag.upper()
    for column in GROUP_OF:
        if column in FORBIDDEN[tag]:
            continue
        if column in _DECIMAL_COLUMNS:
            precision, scale = _DECIMAL_COLUMNS[column]
            row[column] = Decimal(10) ** (precision - scale) - Decimal(1).scaleb(-scale)
        elif column in _INTEGER_COLUMNS:
            row[column] = 2147483647
        elif column in _STRING_LIMITS:
            row[column] = ("<Ø&\"'>" + "가" * 100)[:_STRING_LIMITS[column]]
        else:
            row[column] = {"tool_code": "T99", "hand_of_cut": "NEUTRAL", "coolant_through": False,
                           "memo": "첫 줄\n  둘째 줄 <b>&amp;</b>\r\n셋째 줄"}[column]
    if tag == "unknown_tool":
        assert tool_tag(row) == "unknown_tool"
    assert round_trip([row]) == [row]
    assert [{c: r[c] for c in TOOL_COLUMNS} for r in parse_tool_catalog_xml(export_tool_catalog_xml([row]))] == [row]      # 표준 형식(v2)도


def test_blank_and_zero_stay_different():
    """미장착 프로브: 빈칸은 빈칸으로, 0 은 0 으로 돌아온다 (기본값을 채워 넣지 않는다)."""
    blank = {**dict.fromkeys(TOOL_COLUMNS), "iso14649_class": "TOUCH_PROBE", "cutter_diameter": Decimal("6")}
    zero = {**blank, "hand_of_cut": "NEUTRAL", "number_of_teeth": 0, "coolant_through": False, "stock_count": 0}
    assert round_trip([blank, zero]) == [blank, zero]
    assert [{c: r[c] for c in TOOL_COLUMNS} for r in parse_tool_catalog_xml(export_tool_catalog_xml([blank, zero]))] == [blank, zero]


# ---------------------------------------------------------------------------
# 빈 템플릿
# ---------------------------------------------------------------------------
def _template(name):
    return etree.parse(os.path.join(TEMPLATES, name), safe_xml_parser()).getroot()


TEMPLATE_NAMES = sorted(os.listdir(TEMPLATES))


@pytest.mark.parametrize("name", TEMPLATE_NAMES)
def test_template_offers_exactly_the_allowed_tags(name):
    tag = name[:-len(".xml")]
    root = _template(name)
    assert root.tag == tag
    leaves = [e.tag for e in root.iter(etree.Element) if len(e) == 0]
    assert sorted(leaves) == sorted(set(GROUP_OF) - FORBIDDEN[tag])
    assert all(e.getparent().tag == GROUP_OF[e.tag] for e in root.iter(etree.Element) if len(e) == 0)


def _fill(root):
    for leaf in root.iter(etree.Element):
        if len(leaf) == 0 and not (leaf.text or "").strip() and leaf.tag != "cutting_component":
            leaf.text = VALID_TEXT.get(leaf.tag, "1")


@pytest.mark.parametrize("name", TEMPLATE_NAMES)
def test_template_is_rejected_blank_and_accepted_when_filled(name):
    root = _template(name)
    assert _errors(root), "빈 숫자 칸이 남은 템플릿이 그대로 올라가면 안 된다"
    _fill(root)
    assert not _errors(root)
    row, problems = _normalize_row(read_tool_cells(root))
    assert not problems                                                           # CSV 검사도 통과한다 (장착 필수값 포함)
    assert {c for c, v in row.items() if v is not None} >= {c for c in GROUP_OF if c not in FORBIDDEN[root.tag]}


@pytest.mark.parametrize("name", TEMPLATE_NAMES)
def test_insert_block_works_after_deleting_the_comment_lines(name):
    """인서트형 템플릿에만 주석으로 된 cutting_components 가 있고, 주석 시작 줄과 끝 줄만 지우면 쓸 수 있다."""
    with open(os.path.join(TEMPLATES, name), encoding="utf-8") as f:
        text = f.read()
    allowed = "cutting_components" not in FORBIDDEN[name[:-len(".xml")]]
    assert ("<cutting_components>" in text) == allowed
    if not allowed:
        return
    opened = re.sub(r"(?m)^  (<!--|-->)\n", "", text)
    assert opened.count("\n") == text.count("\n") - 2
    root = etree.fromstring(opened.encode("utf-8"), safe_xml_parser())
    _fill(root)
    assert not _errors(root)
    assert root.findtext("cutting_components/cutting_component/insert_code") == "1"


# ---------------------------------------------------------------------------
# 카탈로그 예제
# ---------------------------------------------------------------------------
def _sample():
    return etree.parse(CATALOG_SAMPLE, safe_xml_parser()).getroot()


def test_catalog_sample_is_valid_and_shows_each_kind():
    root = _sample()
    assert not _errors(root)
    assert [t.tag for t in root.iterchildren(etree.Element)] == [
        "touch_probe", "endmill", "shouldermill", "twist_drill", "facemill", "unknown_tool", "cutting_component"]
    assert {t.getparent().getparent().tag for t in root.iter("cutting_component")
            if t.getparent() is not root} == {"shouldermill", "facemill"}         # 인서트를 끼운 커터 두 종류


def test_catalog_sample_passes_the_csv_rules(tmp_path):
    """예제를 CSV 로 바꾼 파일도 업로드 검사(장착 필수값 · T번호 중복 등)를 그대로 통과한다."""
    rows = parse_tool_catalog_xml(CATALOG_SAMPLE)
    path = tmp_path / "sample.csv"
    path.write_bytes(rows_to_csv(rows))
    for read, row in zip(parse_tool_master(str(path)), rows, strict=True):
        assert {c: read[c] for c in TOOL_COLUMNS} == {c: row[c] for c in TOOL_COLUMNS}
