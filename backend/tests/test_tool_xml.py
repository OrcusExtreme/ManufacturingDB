"""공구 ↔ ISO 14649 XML (tool_xml.py) 과 기존 공구 채우기 (tool_inserter.backfill_spec_xml) 검증.

여기서는 적는 규칙(표기 · 순서 · 빈칸 · 거부), 읽는 규칙(틀린 곳의 줄 번호와 까닭 · 기본값), 확장 영역의 승계, DB
채우기를 본다. CSV → XML → CSV 왕복과 클래스별 허용 칸은 test_iso14649_tool_schema.py, 공구 마스터를 통째로 바꾸는
일(파일 · 보관소 · 감시 폴더)은 test_tool_master_xml.py 가 본다.

실제 MySQL 은 쓰지 않는다. MySQL 에서만 확인되는 것(updated_at 유지, 행 잠금)은 verify_schema_patch.py 가 본다.
"""
import os
import sys
from decimal import Decimal

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from sqlalchemy import create_engine, select
from sqlalchemy.schema import CreateTable

import tool_xml
from DB.models import Tool
from tool_inserter import (ALLOWED_CLASSES, DB_FILLED_COLUMNS, TOOL_COLUMNS, TOOL_DB_COLUMNS, TOOL_XML_COLUMNS,
                           ToolMasterError, _normalize_row, backfill_spec_xml, parse_tool_master, tool_domain_of)
from xml_safe import canonical_sha256, safe_xml_parser

PROJECT = os.path.dirname(backend_dir)
TOOL_CSV = os.path.join(PROJECT, "docs", "tool_iso14649.csv")
CATALOG_SAMPLE = os.path.join(PROJECT, "docs", "schemas", "examples", "tool_catalog_milling_sample.xml")
TURNING = {"GENERAL_TURNING_TOOL", "GROOVING_TOOL", "KNURLING_TOOL", "TURNING_THREADING_TOOL"}

BLANK = dict.fromkeys(TOOL_COLUMNS)
T06 = {**BLANK, "tool_code": "T06", "manufacturer": "WIDIN", "model_code": "WAR503120", "iso14649_class": "ENDMILL",
       "hand_of_cut": "RIGHT", "cutter_diameter": Decimal("12.000"), "corner_radius": Decimal("0.000"),
       "number_of_teeth": 3, "coolant_through": False, "stock_count": 0}


ASSEMBLY = "<assembly><holder_type>BT40-ER32</holder_type><projection_length>45</projection_length></assembly>"


def _xml(row):
    return etree.tostring(tool_xml.tool_dict_to_xml_element(row), encoding="unicode")


def _with_extensions(row, *extensions):
    """row 의 XML 에 확장 영역을 넣은 spec_xml 세 칸."""
    element = tool_xml.tool_dict_to_xml_element(row)
    element.extend(etree.fromstring(x) for x in extensions)
    return tool_xml.spec_xml_columns(row, extensions_from=element)


# ---------------------------------------------------------------------------
# 열 목록
# ---------------------------------------------------------------------------
def test_xml_columns_are_not_part_of_the_tool_master_file():
    """TOOL_COLUMNS 가 늘면 CSV 형식 · 스냅샷 · 재연결 키가 한꺼번에 바뀐다. XML 칸은 따로 둔다."""
    assert len(TOOL_COLUMNS) == 21 and not set(TOOL_COLUMNS) & set(TOOL_XML_COLUMNS)
    in_table = [c.name for c in Tool.__table__.columns]
    assert [name for name in in_table if name not in DB_FILLED_COLUMNS] == list(TOOL_DB_COLUMNS)
    assert in_table[-2:] == ["created_at", "updated_at"]


# ---------------------------------------------------------------------------
# 도메인
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cls", sorted(ALLOWED_CLASSES))
def test_domain_follows_the_class(cls):
    assert tool_domain_of(cls) == ("TURNING" if cls in TURNING else "MILLING")
    assert tool_xml.tool_dict_to_xml_element({**BLANK, "iso14649_class": cls}).get("domain") == tool_domain_of(cls)


def test_unclassified_stock_stays_unknown():
    """정체 불명 재고와 인서트를 밀링으로 적으면 거짓이 된다."""
    assert tool_domain_of(None) == tool_domain_of(None, "UNKNOWN") == "UNKNOWN"
    assert tool_xml.tool_dict_to_xml_element(BLANK).get("domain") == "UNKNOWN"


def test_a_domain_set_on_purpose_is_kept():
    assert tool_domain_of("ENDMILL", "COMMON") == "COMMON" and tool_domain_of(None, "TURNING") == "TURNING"
    assert tool_domain_of("ENDMILL", "UNKNOWN") == tool_domain_of("ENDMILL", None) == "MILLING"
    assert tool_xml.tool_dict_to_xml_element({**T06, "tool_domain": "COMMON"}).get("domain") == "COMMON"


# ---------------------------------------------------------------------------
# 적는 규칙
# ---------------------------------------------------------------------------
def test_one_tool_is_written_like_this():
    """값이 없는 칸(shank_diameter …)과 빈 묶음은 태그가 없고, 0 과 false 는 남는다."""
    assert tool_xml.spec_xml_columns(T06)["spec_xml"] == """\
<endmill schema_version="1.0" domain="MILLING">
  <identification>
    <tool_code>T06</tool_code>
    <manufacturer>WIDIN</manufacturer>
    <model_code>WAR503120</model_code>
    <hand_of_cut>RIGHT</hand_of_cut>
  </identification>
  <geometry unit="mm" angle_unit="deg">
    <cutter_diameter>12</cutter_diameter>
    <corner_radius>0</corner_radius>
    <number_of_teeth>3</number_of_teeth>
  </geometry>
  <technology>
    <coolant_through>false</coolant_through>
  </technology>
  <shopfloor>
    <stock_count>0</stock_count>
  </shopfloor>
</endmill>"""


def test_blank_cells_leave_no_tag():
    assert _xml(BLANK) == '<unknown_tool schema_version="1.0" domain="UNKNOWN"/>'
    assert _xml({**BLANK, "manufacturer": "", "memo": " \n "}) == _xml(BLANK)       # 빈 글자도 '값 없음'이다


@pytest.mark.parametrize("column, same", [
    ("cutter_diameter", (Decimal("12.000"), Decimal("12"), Decimal("1.2E+1"), 12)),
    ("cutter_diameter", (Decimal("6.800"), Decimal("6.8"))),
    ("corner_radius", (Decimal("0.000"), Decimal("0"), 0)),
    ("coolant_through", (True, 1)),
    ("coolant_through", (False, 0)),
    ("memo", ("비고", " 비고\n")),
])
def test_same_value_gives_the_same_xml_and_hash(column, same):
    """CSV 로 넣든 DB 에서 읽든(12 / 12.000, True / 1) 같은 공구는 같은 해시여야 한다."""
    assert len({tuple(tool_xml.spec_xml_columns({**T06, column: value}).items()) for value in same}) == 1


def test_missing_and_zero_have_different_hashes():
    hashes = {tool_xml.spec_xml_columns({**T06, "corner_radius": value})["spec_xml_sha256"]
              for value in (None, Decimal("0"), Decimal("0.2"))}
    assert len(hashes) == 3


def test_hash_and_version_describe_the_stored_text():
    found = tool_xml.spec_xml_columns(T06)
    assert set(found) == set(TOOL_XML_COLUMNS) - {"tool_domain"} and found["spec_xml_version"] == "1.0"
    stored = found["spec_xml"]
    one_line = etree.tostring(etree.fromstring(stored, safe_xml_parser(remove_blank_text=True)), encoding="unicode")
    assert "\n" in stored and "\n" not in one_line
    assert found["spec_xml_sha256"] == canonical_sha256(stored) == canonical_sha256(one_line)


def test_written_order_is_the_order_of_the_catalog_sample():
    """예제 파일의 공구를 읽어 다시 적으면 (XML 에만 있는 확장 영역을 빼고) 예제와 똑같다.

    순서가 어긋나면 예제를 고쳐 올린 공구와 CSV 로 넣은 같은 공구의 해시가 갈라진다.
    """
    tools = etree.parse(CATALOG_SAMPLE, safe_xml_parser(remove_blank_text=True, remove_comments=True)).getroot()
    assert len(tools) == 7
    for tool in tools:
        cells = {leaf.tag: leaf.text for box in tool if box.tag in ("identification", "geometry", "technology", "shopfloor")
                 for leaf in box}
        if tool.tag.upper() in ALLOWED_CLASSES:
            cells["iso14649_class"] = tool.tag.upper()
        row, problems = _normalize_row(cells)
        assert not problems
        for name in ("cutting_components", "assembly", "recommended_cutting_data"):
            for extension in tool.findall(name):
                tool.remove(extension)
        assert canonical_sha256(_xml(row)) == canonical_sha256(etree.tostring(tool)), tool.tag


@pytest.mark.parametrize("cells, tag", [
    ({"cutting_edge_length": Decimal("10"), "corner_radius": Decimal("0.8")}, "cutting_component"),
    ({"cutting_edge_length": Decimal("10"), "memo": "인서트"}, "cutting_component"),
    ({"corner_radius": Decimal("0.8"), "memo": "인서트 R390-11T308M-PM"}, "unknown_tool"),
    ({"cutting_edge_length": Decimal("10"), "cutter_diameter": Decimal("16")}, "unknown_tool"),
    ({"cutting_edge_length": Decimal("10"), "number_of_teeth": 0}, "unknown_tool"),
], ids=["날 길이와 코너R", "날 길이", "문구로 추측하지 않음", "직경이 있음", "날 수 0 도 값이다"])
def test_tag_of_unclassified_stock(cells, tag):
    assert tool_xml.tool_dict_to_xml_element({**BLANK, **cells}).tag == tag


# ---------------------------------------------------------------------------
# 거부: 값을 조용히 빼지 않고 어느 칸이 문제인지 알린다
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cells, problems", [
    ({"iso14649_class": "TWIST_DRILL", "corner_radius": Decimal("0.8")},
     ["corner_radius: <twist_drill> 에는 없는 칸인데 값이 있습니다"]),
    ({"iso14649_class": "TOUCH_PROBE", "helix_angle": Decimal("30"), "tool_material": "CARBIDE"},
     ["helix_angle: <touch_probe> 에는 없는 칸인데 값이 있습니다",
      "tool_material: <touch_probe> 에는 없는 칸인데 값이 있습니다"]),
    ({"tool_code": "T06"}, ["tool_code: <unknown_tool> 에는 없는 칸인데 값이 있습니다"]),
    ({"iso14649_class": "LASER"}, ["iso14649_class: 정해 둔 분류명이 아닙니다 ('LASER')"]),
    ({"iso14649_class": "ENDMILL", "memo": "첫 줄\x0b둘째 줄", "model_code": "A\x00"},
     ["model_code: XML 에 적을 수 없는 글자(U+0000)가 있습니다", "memo: XML 에 적을 수 없는 글자(U+000B)가 있습니다"]),
    ({"iso14649_class": "ENDMILL", "memo": "끝\uffff"}, ["memo: XML 에 적을 수 없는 글자(U+FFFF)가 있습니다"]),
], ids=["드릴의 코너R", "프로브의 비틀림각과 재질", "분류 없는 장착 공구", "모르는 분류", "세로 탭", "U+FFFF"])
def test_rows_that_cannot_be_written(cells, problems):
    with pytest.raises(ToolMasterError) as caught:
        tool_xml.tool_dict_to_xml_element({**BLANK, **cells})
    assert caught.value.problems == problems


@pytest.mark.parametrize("column, value, why", [
    ("cutter_diameter", Decimal("-1"), "0 이상의 숫자여야 합니다 ('-1')"),
    ("hand_of_cut", "UP", "RIGHT / LEFT / NEUTRAL 중 하나여야 합니다 ('UP')"),
    ("tool_code", "T100", "T번호 형식이 아닙니다 ('T100', 예: T06). 미장착이면 비워 두세요"),
    ("tool_code", "T00", "0번은 공구가 없다는 뜻이라 쓸 수 없습니다 ('T00', T01 ~ T99). 미장착이면 비워 두세요"),
])
def test_values_outside_the_schema_are_rejected_with_the_cell_name(column, value, why):
    """CSV 검사를 거치지 않고 SQL 로 직접 고친 값. 까닭은 CSV 검사와 같은 문장이다."""
    with pytest.raises(ToolMasterError) as caught:
        tool_xml.tool_dict_to_xml_element({**T06, column: value})
    assert caught.value.problems == [f"{column}: {why}"]


def test_line_breaks_and_markup_in_a_memo_survive():
    memo = "첫 줄\n\t둘째 줄 <b>&amp;</b>\r\nØ12 \"R0.2\""
    stored = tool_xml.spec_xml_columns({**T06, "memo": memo})["spec_xml"]
    assert etree.fromstring(stored, safe_xml_parser()).findtext("shopfloor/memo") == memo


# ---------------------------------------------------------------------------
# 읽기: 틀린 곳은 줄 번호와 까닭을 모두 알려 준다
# ---------------------------------------------------------------------------
HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<tool_catalog schema_version="1.0" standard="ISO-14649-111">\n'


def _catalog(*tools):
    """공구 태그들을 담은 파일. 첫 공구의 첫 줄이 3행이다."""
    return (HEAD + "".join(tools) + "</tool_catalog>").encode("utf-8")


def _tool(tag, *lines, code="T06", domain="MILLING"):
    """묶음마다 한 줄인 공구. code 가 있으면 identification 이 둘째 줄, lines 는 그다음 줄부터다."""
    first = [f"<identification><tool_code>{code}</tool_code></identification>"] if code else []
    return "\n".join([f'<{tag} schema_version="1.0" domain="{domain}">', *first, *lines, f"</{tag}>", ""])


SIZE = "<geometry><cutter_diameter>12</cutter_diameter><number_of_teeth>3</number_of_teeth></geometry>"


@pytest.mark.parametrize("tools, problems", [
    ([_tool("twist_drill", "<geometry><cutter_diameter>6.8</cutter_diameter>", "<corner_radius>0.2</corner_radius>",
            "<number_of_teeth>2</number_of_teeth></geometry>")],
     ["6행 corner_radius: <twist_drill> 에는 없는 칸인데 값이 있습니다"]),
    ([_tool("facemill", SIZE.replace("</geometry>", "\n<point_angle>90</point_angle></geometry>"))],
     ["6행 point_angle: <facemill> 에는 없는 칸인데 값이 있습니다"]),
    ([_tool("touch_probe", "<technology><tool_material>CARBIDE</tool_material></technology>",
            "<geometry><cutter_diameter>6</cutter_diameter></geometry>")],
     ["5행 tool_material: <touch_probe> 에는 없는 칸인데 값이 있습니다"]),
    ([_tool("endmill", SIZE, "<cutting_components/>")],
     ["6행 cutting_components: <endmill> 에는 없는 칸인데 값이 있습니다"]),
    ([_tool("unknown_tool", domain="UNKNOWN")],
     ["4행 tool_code: <unknown_tool> 에는 없는 칸인데 값이 있습니다"]),
    ([_tool("endmill", SIZE.replace("</geometry>", "<memo>자리가 틀림</memo></geometry>"))],
     ["5행 memo: <geometry> 안에 적을 수 없는 태그입니다"]),
    ([_tool("endmill", SIZE.replace("</geometry>", "<cutter_diameter>10</cutter_diameter></geometry>"))],
     ["5행 cutter_diameter: 같은 태그를 두 번 적었습니다"]),
    ([_tool("endmill", SIZE, SIZE)], ["6행 geometry: 같은 태그를 두 번 적었습니다"]),
    ([_tool("endmill", "<geometry><number_of_teeth>3</number_of_teeth></geometry>")],
     ["3행 cutter_diameter: 장착 공구(T번호 있음)는 비워 둘 수 없습니다"]),
    ([_tool("endmill", SIZE.replace("12", "None"))], ["5행 cutter_diameter: 숫자가 아닙니다 ('None')"]),
    ([_tool("endmill", SIZE.replace("12", " "))],
     ["5행 cutter_diameter: 빈 태그입니다. 모르는 값이면 태그를 지우세요"]),
    ([_tool("endmill", SIZE.replace("12", "12.0004"))],
     ["5행 cutter_diameter: 소수점 아래 3자리까지만 됩니다 ('12.0004')"]),
    ([_tool("endmill", SIZE), _tool("endmill", SIZE, code="T6")],
     ["8행 tool_code: T06 가 4행에도 있습니다"]),
    ([_tool("laser", SIZE)], ["3행 <laser>: 정해 둔 공구 태그가 아닙니다 (iso14649_class 를 소문자로 적은 이름이어야 합니다)"]),
    ([_tool("endmill", SIZE, code="T00")],
     ["4행 tool_code: 0번은 공구가 없다는 뜻이라 쓸 수 없습니다 ('T00', T01 ~ T99). 미장착이면 비워 두세요"]),
    ([_tool("endmill", SIZE, "<technology><tool_material>None</tool_material>", "<coating_type>None</coating_type></technology>",
            '<shopfloor><memo> "[]" </memo></shopfloor>')],
     ["6행 tool_material: 값이 아니라 프로그램이 적은 빈 값입니다 ('None'). 모르는 값이면 비워 두세요",
      "7행 coating_type: 값이 아니라 프로그램이 적은 빈 값입니다 ('None'). 모르는 값이면 비워 두세요. 코팅이 없는 공구면 "
      "Uncoated 로 적습니다",
      "8행 memo: 값이 아니라 프로그램이 적은 빈 값입니다 ('\"[]\"'). 모르는 값이면 비워 두세요"]),
    ([_tool("endmill", SIZE, "<assembly>", "<holder_type>None</holder_type></assembly>")],
     ["7행 holder_type: 값이 아니라 프로그램이 적은 빈 값입니다 ('None'). 모르는 값이면 태그를 지우세요"]),
    # 이름공간을 쓴 태그. 접두어가 있으면 XSD 오류의 경로에도 접두어가 들어 있어, 안내를 만들다 XPathEvalError 로 멈췄다
    ([_tool("endmill", SIZE, '<x:note xmlns:x="urn:x">1</x:note>')],
     ["6행 note: 이름공간(xmlns)이 붙은 태그는 받지 않습니다. 접두어와 xmlns 를 빼고 적으세요"]),
    ([_tool("endmill", SIZE.replace("</geometry>", '\n<p:helix_angle xmlns:p="urn:x"><p:a/></p:helix_angle></geometry>'))],
     ["6행 helix_angle: 이름공간(xmlns)이 붙은 태그는 받지 않습니다. 접두어와 xmlns 를 빼고 적으세요"]),
    ([_tool("endmill", SIZE, '<note xmlns="urn:x">1</note>')],
     ["6행 note: 이름공간(xmlns)이 붙은 태그는 받지 않습니다. 접두어와 xmlns 를 빼고 적으세요"]),
    ([_tool("unknown_tool", code=None, domain="UNKNOWN")],
     ["3행 <unknown_tool>: 값이 하나도 없는 공구입니다. 아는 값을 적거나 태그를 지우세요"]),
    # 앞의 공구가 틀려도 뒤의 공구까지 모두 본다
    ([_tool("laser"), _tool("endmill", SIZE.replace("3", "3.5")), _tool("endmill", SIZE.replace("12", "-1"), code="T07")],
     ["3행 <laser>: 정해 둔 공구 태그가 아닙니다 (iso14649_class 를 소문자로 적은 이름이어야 합니다)",
      "8행 number_of_teeth: 0 이상의 정수여야 합니다 ('3.5')",
      "12행 cutter_diameter: 0 이상의 숫자여야 합니다 ('-1')"]),
], ids=["드릴의 코너R", "페이스밀의 선단각", "프로브의 재질", "솔리드의 인서트", "분류 없는 장착 공구", "묶음이 틀림", "칸 중복",
        "묶음 중복", "장착 공구의 직경", "None", "빈 태그", "자릿수", "T번호 중복", "모르는 태그", "T00", "글자 칸의 None",
        "확장 영역의 None", "이름공간 접두어", "묶음 안의 이름공간", "기본 이름공간", "빈 공구", "여러 공구"])
def test_wrong_files_are_refused_with_every_line(tools, problems):
    data = _catalog(*tools)
    with pytest.raises(ToolMasterError) as caught:
        tool_xml.parse_tool_catalog_xml(data)
    assert caught.value.problems == problems
    assert tool_xml.validate_tool_xml(data) == (False, problems)


def test_wrong_attributes_name_the_attribute():
    for before, after, name in (('domain="MILLING"', 'domain="LASER"', "domain"),
                                ('schema_version="1.0" domain', 'schema_version="2.0" domain', "schema_version"),
                                ("<geometry>", '<geometry unit="inch">', "unit")):
        ok, (problem,) = tool_xml.validate_tool_xml(_catalog(_tool("endmill", SIZE).replace(before, after)))
        assert not ok and f"의 {name} 속성: " in problem, problem
    good = _catalog(_tool("endmill", SIZE))                                                    # 카탈로그 자체의 속성
    for before, after in ((b'schema_version="1.0" standard', b'schema_version="2.0" standard'), (b"ISO-14649-111", b"ISO")):
        assert before in good
        ok, problems = tool_xml.validate_tool_xml(good.replace(before, after, 1))
        assert not ok and problems[0].startswith("2행 "), problems


@pytest.mark.parametrize("data, summary, problem", [
    (b"<tool_catalog><endmill></tool_catalog>", "XML 문법이 틀렸습니다.", "1행: Opening and ending tag mismatch"),
    (b"", "XML 문법이 틀렸습니다.", "Document is empty"),
    (b"<WorkModel/>", "공구 카탈로그 XML 이 아닙니다.", "1행: 맨 바깥 태그가 표준 형식의 iso_10303_28 이나 옛 형식의 <tool_catalog> 여야 합니다 (지금은 <WorkModel>)"),
    (_tool("endmill", SIZE).encode(), "공구 카탈로그 XML 이 아닙니다.", "(지금은 <endmill>)"),
    (b'<!DOCTYPE t [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]><tool_catalog>&x;</tool_catalog>',
     "공구 XML 로 받을 수 없는 파일입니다.", "DOCTYPE"),
], ids=["문법", "빈 파일", "장비 XML", "공구 하나", "외부 엔티티"])
def test_files_that_are_not_a_tool_catalog(data, summary, problem):
    with pytest.raises(ToolMasterError) as caught:
        tool_xml.parse_tool_catalog_xml(data)
    assert caught.value.summary == summary and problem in caught.value.problems[0]


def test_a_catalog_without_tools_is_refused():
    """그대로 반영하면 공구 마스터가 통째로 지워진다."""
    for data in (_catalog(), _catalog("<!-- 비었음 -->")):
        assert tool_xml.validate_tool_xml(data) == (False, ["공구가 하나도 없습니다."])


def test_oversized_files_are_refused_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_xml, "CATALOG_MAX_BYTES", 1000)
    monkeypatch.setattr(tool_xml, "read_xml", lambda *a, **k: pytest.fail("크기를 보기 전에 읽었다"))
    path = tmp_path / "공구 마스터.xml"
    path.write_bytes(_catalog(f"<!--{'가' * 400}-->"))
    with pytest.raises(ToolMasterError, match="받을 수 없는"):
        tool_xml.parse_tool_catalog_xml(str(path))


def test_one_tool_alone_is_checked_only_when_asked():
    one = _tool("endmill", SIZE).encode()
    assert tool_xml.validate_tool_xml(one, allow_single=True) == (True, [])
    assert tool_xml.validate_tool_xml(one)[0] is False
    ok, problems = tool_xml.validate_tool_xml(_tool("endmill", SIZE.replace("12", "x")).encode(), allow_single=True)
    assert not ok and problems == ["3행 cutter_diameter: 숫자가 아닙니다 ('x')"]


def test_ball_radius_that_is_not_half_the_diameter_is_only_a_warning(capsys):
    size = SIZE.replace("</geometry>", "<corner_radius>{}</corner_radius></geometry>")
    for radius, warned in (("6", False), ("6.05", False), ("6.051", True), ("0", True)):
        data = _catalog(_tool("ballnose_endmill", size.format(radius)))
        ok, warnings = tool_xml.validate_tool_xml(data)
        assert ok and bool(warnings) == warned, radius
        assert len(tool_xml.parse_tool_catalog_xml(data)) == 1
        assert ("[확인 필요] 5행 corner_radius: 볼 엔드밀인데" in capsys.readouterr().out) == warned


# ---------------------------------------------------------------------------
# 읽기: 값
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("tag", ["touch_probe", "reference_tool"])
def test_tools_without_teeth_get_defaults_only_when_mounted(tag):
    size = "<geometry><cutter_diameter>6</cutter_diameter></geometry>"
    written = ("<geometry><cutter_diameter>6</cutter_diameter><number_of_teeth>1</number_of_teeth></geometry>",
               "<technology><coolant_through>1</coolant_through></technology>")
    mounted, explicit, stock = tool_xml.parse_tool_catalog_xml(_catalog(
        _tool(tag, size), _tool(tag, *written, code="T07").replace("</identification>",
                                                                  "<hand_of_cut>RIGHT</hand_of_cut></identification>"),
        _tool(tag, size, code=None)))
    cells = ("hand_of_cut", "number_of_teeth", "coolant_through")
    assert [mounted[c] for c in cells] == ["NEUTRAL", 0, None]
    assert [explicit[c] for c in cells] == ["RIGHT", 1, True]
    assert [stock[c] for c in cells] == [None, None, None]
    assert "<number_of_teeth>0</number_of_teeth>" in mounted["spec_xml"]            # 채운 값은 XML 에도 적힌다


def test_a_cutting_tool_gets_no_defaults():
    ok, problems = tool_xml.validate_tool_xml(_catalog(
        _tool("endmill", "<geometry><cutter_diameter>12</cutter_diameter></geometry>")))
    assert not ok and problems == ["3행 number_of_teeth: 장착 공구(T번호 있음)는 비워 둘 수 없습니다"]


def test_files_that_only_look_different_give_the_same_row():
    """들여쓰기 · 태그 순서 · 주석 · 빈 묶음 · 12.000 과 T6 같은 표기가 달라도 같은 공구다. 저장하는 XML 은 다시 적은 것이다."""
    plain = _tool("endmill", SIZE)
    other = _tool("endmill", "<!-- 메모 -->", SIZE.replace("12", " 12.000 "), "<shopfloor></shopfloor>", "<assembly/>",
                  code="T6")
    first, second = (tool_xml.parse_tool_catalog_xml(_catalog(t))[0] for t in (plain, other))
    assert first == second and first["tool_code"] == "T06" and "메모" not in second["spec_xml"]
    assert set(first) == set(TOOL_DB_COLUMNS)


def test_the_domain_written_in_the_file_is_kept():
    (row,) = tool_xml.parse_tool_catalog_xml(_catalog(_tool("endmill", SIZE, domain="COMMON")))
    assert row["tool_domain"] == "COMMON" and 'domain="COMMON"' in row["spec_xml"]
    (row,) = tool_xml.parse_tool_catalog_xml(_catalog(_tool("endmill", SIZE, domain="UNKNOWN")))
    assert row["tool_domain"] == "MILLING"                                         # 분류를 아는데 '모름' 일 수는 없다


def test_sample_catalog_keeps_its_extensions_and_survives_an_export():
    rows = tool_xml.parse_tool_catalog_xml(CATALOG_SAMPLE)
    assert {row["tool_code"]: tool_xml.extension_names(row) for row in rows if tool_xml.extension_names(row)} == {
        "T06": ["assembly", "recommended_cutting_data"], "T07": ["cutting_components"],
        "T29": ["cutting_components"]}
    exported = tool_xml.export_tool_catalog_xml(rows)
    assert tool_xml.parse_tool_catalog_xml(exported) == rows
    assert tool_xml.export_tool_catalog_xml(tool_xml.parse_tool_catalog_xml(exported)) == exported


def test_export_writes_tools_whose_xml_is_missing_or_broken():
    kept, blank, broken = ({**T06, "tool_domain": "MILLING", **tool_xml.spec_xml_columns(T06)} for _ in range(3))
    blank["spec_xml"], broken["spec_xml"] = None, "<endmill"
    first, *others = etree.fromstring(tool_xml.export_tool_catalog_xml([kept, blank, broken], "v1"), safe_xml_parser())
    assert [etree.tostring(o).strip() for o in others] == [etree.tostring(first).strip()] * 2


def test_blank_templates_are_served_by_class_or_tag():
    for name in (*ALLOWED_CLASSES, "cutting_component", "unknown_tool", None):
        root = etree.fromstring(tool_xml.export_blank_template_xml(name, "v1"), safe_xml_parser())
        assert root.tag == ("unknown_tool" if name is None else name.lower())
        assert root.get("domain") == ("TURNING" if root.tag.upper() in TURNING else
                                      "MILLING" if root.tag.upper() in ALLOWED_CLASSES else "UNKNOWN")
    for name in ("LASER", "", "../examples/tool_catalog_milling_sample"):
        for fmt in tool_xml.FORMATS:
            with pytest.raises(ValueError, match="정해 둔 공구 종류가 아닙니다"):
                tool_xml.export_blank_template_xml(name, fmt)


# ---------------------------------------------------------------------------
# 공구 하나 (대시보드 '공구 추가')
# ---------------------------------------------------------------------------
KINDS = sorted(tool_xml.TAG_TO_TOOL_CLASS)
FULL = {"tool_code": "t6", "manufacturer": "WIDIN", "model_code": "A1", "hand_of_cut": "LEFT", "cutter_diameter": "12.5",
        "shank_diameter": "12", "cutting_edge_length": "30", "overall_length": "80", "usable_length": "32",
        "corner_radius": "0.5", "point_angle": "140", "approach_angle": "90", "helix_angle": "45",
        "number_of_teeth": "3", "tool_material": "CARBIDE", "coating_type": "DLC", "coolant_through": "1",
        "stock_count": "2", "gauge_length": "112.5", "memo": "새 공구"}


def _filled(kind):
    return {column: FULL[column] for column, _default in tool_xml.template_cells(kind)}


@pytest.mark.parametrize("kind", KINDS)
def test_new_tool_takes_every_cell_of_its_kind(kind):
    row = tool_xml.new_tool_row(kind, _filled(kind))
    assert list(row) == list(TOOL_DB_COLUMNS)
    assert row["iso14649_class"] == (kind.upper() if kind.upper() in ALLOWED_CLASSES else None)
    root = etree.fromstring(row["spec_xml"], safe_xml_parser())
    assert root.tag == kind and len(tool_xml.read_tool_cells(root)) == len(_filled(kind)) + (row["iso14649_class"] is not None)
    assert tool_xml.parse_single_tool_xml(row["spec_xml"].encode()) == row              # XML 로 올려도 같은 공구다
    assert row["tool_domain"] == tool_domain_of(row["iso14649_class"])


@pytest.mark.parametrize("kind", KINDS)
def test_an_untouched_form_is_not_a_tool(kind):
    blank = dict(tool_xml.template_cells(kind))
    for cells in (blank, dict.fromkeys(blank, " "), {}):
        with pytest.raises(ToolMasterError, match="적은 값이 없습니다"):
            tool_xml.new_tool_row(kind, cells)


def test_new_tool_reports_the_wrong_cells_by_name():
    with pytest.raises(ToolMasterError) as e:
        tool_xml.new_tool_row("endmill", {"tool_code": "6번", "cutter_diameter": "12.3456"})
    assert [p.split(": ")[0] for p in e.value.problems] == ["tool_code", "cutter_diameter"]
    with pytest.raises(ToolMasterError) as e:
        tool_xml.new_tool_row("endmill", {"tool_code": "T06"})
    assert [p.split(": ")[0] for p in e.value.problems] == ["cutter_diameter", "number_of_teeth"]
    with pytest.raises(ToolMasterError) as e:
        tool_xml.new_tool_row("twist_drill", {"model_code": "A", "corner_radius": "1"})
    assert e.value.problems == ["corner_radius: <twist_drill> 에는 없는 칸인데 값이 있습니다"]


def test_unclassified_stock_keeps_the_kind_that_was_chosen():
    """날 길이가 없으면 규칙상 unknown_tool 이지만, 사람이 인서트로 골랐으면 인서트다."""
    for kind in ("cutting_component", "unknown_tool"):
        for cells in ({"model_code": "R390"}, {"model_code": "R390", "cutting_edge_length": "10"}):
            assert tool_xml.new_tool_row(kind, cells)["spec_xml"].startswith(f"<{kind} ")


def test_single_tool_file():
    one = _xml(T06).encode()
    row = tool_xml.parse_single_tool_xml(one)
    assert row["model_code"] == "WAR503120" and list(row) == list(TOOL_DB_COLUMNS)
    catalog = b'<tool_catalog schema_version="1.0" standard="ISO-14649-111">%s</tool_catalog>'
    assert tool_xml.parse_single_tool_xml(catalog % one) == row
    with pytest.raises(ToolMasterError, match="공구가 2개 든 파일입니다"):
        tool_xml.parse_single_tool_xml(catalog % (one + one.replace(b"T06", b"T07")))
    with pytest.raises(ToolMasterError) as e:
        tool_xml.parse_single_tool_xml(b"<WorkModel/>")
    assert e.value.problems == ["1행: 맨 바깥 태그가 공구 종류(예: <endmill>)여야 합니다 (지금은 <WorkModel>)"]
    with pytest.raises(ToolMasterError) as e:                      # 공구 하나짜리로 전체를 바꾸려 하면 갈 곳을 알려 준다
        tool_xml.parse_tool_catalog_xml(one)
    assert "'공구 추가' 에 올리세요" in e.value.problems[0]


def test_ball_radius_that_is_not_half_the_diameter_is_doubtful():
    ball = {**T06, "iso14649_class": "BALLNOSE_ENDMILL", "corner_radius": Decimal("6")}
    assert tool_xml.doubtful_cells(ball) == []
    assert tool_xml.doubtful_cells({**ball, "corner_radius": None}) == []
    assert tool_xml.doubtful_cells({**T06, "corner_radius": Decimal("1")}) == []           # 볼 엔드밀만 본다
    [(column, why)] = tool_xml.doubtful_cells({**ball, "corner_radius": Decimal("1")})
    assert column == "corner_radius" and "코너 R(1)" in why and "직경(12)" in why


def test_extensions_as_tables():
    shoulder = {**T06, "iso14649_class": "SHOULDERMILL"}
    xml = _with_extensions(
        shoulder, ASSEMBLY,
        '<cutting_components><cutting_component id="A"><insert_code>R390</insert_code><thickness>3.59</thickness>'
        '</cutting_component><cutting_component><insert_code>R391</insert_code></cutting_component></cutting_components>',
        '<recommended_cutting_data><material_group code="AL6061" vc_max="450"/></recommended_cutting_data>')["spec_xml"]
    assert tool_xml.extension_records(xml) == {
        "cutting_components": [{"id": "A", "insert_code": "R390", "thickness": "3.59"}, {"insert_code": "R391"}],
        "assembly": [{"holder_type": "BT40-ER32", "projection_length": "45"}],
        "recommended_cutting_data": [{"code": "AL6061", "vc_max": "450"}]}
    for nothing in (_xml(T06), None, "<깨진"):
        assert tool_xml.extension_records(nothing) == {}


# ---------------------------------------------------------------------------
# 공정계획에 적힌 공구
# ---------------------------------------------------------------------------
def test_planned_tool_reads_the_tool_inside_the_reference():
    tool_element = _tool("endmill", SIZE)
    reference = f'<tool_reference tool_code="T06"><!-- 주석 -->{tool_element}</tool_reference>'
    planned = tool_xml.planned_tool(reference)
    assert (planned["iso14649_class"], planned["cutter_diameter"], planned["number_of_teeth"]) == \
        ("ENDMILL", Decimal("12"), 3) and planned["corner_radius"] is None
    for nothing in (None, "", '<tool_reference tool_code="T06"/>', "<tool_reference", "<!DOCTYPE a><a/>"):
        assert tool_xml.planned_tool(nothing) is None


# ---------------------------------------------------------------------------
# 같은 공구 찾기와 확장 영역 승계
# ---------------------------------------------------------------------------
INSERTS = '<cutting_components><cutting_component id="INS1"><insert_code>{}</insert_code></cutting_component></cutting_components>'
SHOULDER = {**BLANK, "tool_code": "T07", "model_code": "R390", "iso14649_class": "SHOULDERMILL",
            "cutter_diameter": Decimal("16"), "number_of_teeth": 2, "stock_count": 1}


def _row(cells, *extensions, **changes):
    """parse_tool_master 가 돌려주는 모양의 행."""
    row = {**cells, **changes}
    row["tool_domain"] = tool_domain_of(row["iso14649_class"], row.get("tool_domain"))
    return {**row, **_with_extensions(row, *extensions)}


def _old(tool_id, cells, *extensions, **changes):
    return {"tool_id": tool_id, **_row(cells, *extensions, **changes)}


def test_identity_ignores_what_changes_every_day():
    base = _row(SHOULDER, INSERTS.format("R390-11T308M-PM"))
    same = _row(SHOULDER, INSERTS.format("R390-11T308M-PM"), tool_code=None, stock_count=9, memo="비고",
                gauge_length=Decimal("120.5"))
    assert tool_xml.identity_hash(base["spec_xml"]) == tool_xml.identity_hash(same["spec_xml"])
    for other in (_row(SHOULDER), _row(SHOULDER, INSERTS.format("R390-11T304M-PM")),
                  _row(SHOULDER, INSERTS.format("R390-11T308M-PM"), number_of_teeth=3)):
        assert tool_xml.identity_hash(other["spec_xml"]) != tool_xml.identity_hash(base["spec_xml"])
    blank = {**BLANK, "iso14649_class": "ENDMILL"}
    assert tool_xml.identity_hash(_row(blank, tool_code=None)["spec_xml"]) == \
        tool_xml.identity_hash(_row({**blank, "cutter_diameter": None}, memo="비고")["spec_xml"])
    sized = {**blank, "cutter_diameter": Decimal(12), "number_of_teeth": 3}               # 식별 칸이 T번호뿐인 공구
    assert tool_xml.identity_hash(_row(sized, tool_code="T06")["spec_xml"]) == \
        tool_xml.identity_hash(_row(sized, tool_code=None)["spec_xml"])


def test_extensions_follow_the_tool_when_only_shop_values_change():
    new = [_row(T06), _row(SHOULDER, tool_code="T09", stock_count=5, memo="포트 이동")]
    old = [_old(1, T06), _old(2, SHOULDER, INSERTS.format("R390-11T308M-PM"), ASSEMBLY, tool_domain="COMMON")]
    assert tool_xml.carry_over_extensions(new, old) == []
    assert tool_xml.extension_names(new[0]) == []
    assert tool_xml.extension_names(new[1]) == ["cutting_components", "assembly"]
    element = etree.fromstring(new[1]["spec_xml"])
    assert element.findtext("identification/tool_code") == "T09" and element.findtext("shopfloor/memo") == "포트 이동"
    assert new[1]["tool_domain"] == element.get("domain") == "COMMON"               # 사람이 정한 도메인도 따라간다
    assert new[1]["spec_xml_sha256"] == canonical_sha256(new[1]["spec_xml"])


def test_a_changed_or_removed_tool_with_extensions_is_reported():
    old = [_old(1, T06, ASSEMBLY), _old(2, SHOULDER, INSERTS.format("A")), _old(3, {**T06, "tool_code": "T08"})]
    lost = tool_xml.carry_over_extensions([_row(SHOULDER, number_of_teeth=3)], old)
    assert [row["tool_id"] for row in lost] == [1, 2]                               # 확장 영역이 없는 3번은 말하지 않는다
    assert tool_xml.describe_lost(lost[1]) == "T07 R390 (tool_id 2): cutting_components"


def test_identical_tools_are_told_apart_by_the_t_number():
    old = [_old(1, SHOULDER, INSERTS.format("A")), _old(2, SHOULDER, INSERTS.format("B"), tool_code="T08")]
    new = [_row(SHOULDER, tool_code="T08"), _row(SHOULDER)]
    assert tool_xml.carry_over_extensions(new, old) == []
    assert ["<insert_code>B<" in new[0]["spec_xml"], "<insert_code>A<" in new[1]["spec_xml"]] == [True, True]
    # 둘 다 포트를 옮기면 어느 쪽인지 알 수 없다
    moved = [_row(SHOULDER, tool_code="T11"), _row(SHOULDER, tool_code="T12")]
    assert [row["tool_id"] for row in tool_xml.carry_over_extensions(moved, old)] == [1, 2]


@pytest.mark.parametrize("reverse", [False, True])
def test_two_old_tools_never_share_one_new_row(reverse):
    """제원이 같은 두 공구가 한 행으로 줄었다. 하나만 잇고 나머지의 정보는 사라진다고 알린다."""
    old = [_old(1, SHOULDER, INSERTS.format("A"), tool_code="T08"), _old(2, SHOULDER, INSERTS.format("B")),
           _old(3, SHOULDER, tool_code=None)]
    new = [_row(SHOULDER)]
    lost = tool_xml.carry_over_extensions(new, old[::-1] if reverse else old)
    assert [row["tool_id"] for row in lost] == [1] and "<insert_code>B<" in new[0]["spec_xml"]
    # T번호가 같은 쪽이 없으면 확장 영역이 있는 쪽이 잇는다
    new = [_row(SHOULDER, tool_code="T15")]
    assert tool_xml.carry_over_extensions(new, [_old(3, SHOULDER, tool_code=None), _old(1, SHOULDER, ASSEMBLY)]) == []
    assert tool_xml.extension_names(new[0]) == ["assembly"]


def test_the_tag_of_unclassified_stock_is_carried_over():
    insert = {**BLANK, "corner_radius": Decimal("0.8"), "memo": "인서트"}
    element = etree.Element("cutting_component", schema_version="1.0", domain="UNKNOWN")
    old = {"tool_id": 1, **insert, "tool_domain": "UNKNOWN", **tool_xml.spec_xml_columns(insert, extensions_from=element)}
    assert old["spec_xml"].startswith("<cutting_component ")
    new = [_row(insert, stock_count=3)]
    assert new[0]["spec_xml"].startswith("<unknown_tool ")
    assert tool_xml.carry_over_extensions(new, [old]) == [] and new[0]["spec_xml"].startswith("<cutting_component ")


# ---------------------------------------------------------------------------
# 기존 공구 채우기
# ---------------------------------------------------------------------------
tool = Tool.__table__


@pytest.fixture
def db():
    """docs/tool_iso14649.csv 50개가 들어 있고 XML 칸은 빈 DB (컬럼을 막 붙인 상태)."""
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        # 'ON UPDATE CURRENT_TIMESTAMP' 는 MySQL 문법이라 뺀다
        conn.exec_driver_sql(str(CreateTable(tool).compile(engine)).replace(" ON UPDATE CURRENT_TIMESTAMP", ""))
        conn.execute(tool.insert(), [{c: row[c] for c in TOOL_COLUMNS} for row in parse_tool_master(TOOL_CSV)])
        conn.commit()
        yield conn


def _give_extensions(conn, tool_id, *extensions):
    row = dict(conn.execute(select(tool).where(tool.c.tool_id == tool_id)).mappings().one())
    conn.execute(tool.update().where(tool.c.tool_id == tool_id).values(**_with_extensions(row, *extensions)))


def _table(conn, *names):
    return [tuple(r) for r in conn.execute(select(*(tool.c[n] for n in names)).order_by(tool.c.tool_id))]


def test_backfill_fills_every_tool_and_changes_nothing_else(db):
    kept = ("tool_id", *TOOL_COLUMNS, "created_at", "updated_at")
    before = _table(db, *kept)
    assert {row[0] for row in _table(db, "tool_domain")} == {"UNKNOWN"}
    assert backfill_spec_xml(db) == (50, [])
    assert _table(db, *kept) == before

    schema = tool_xml.tool_schema()
    for tool_id, cls, domain, xml, version, sha in _table(db, "tool_id", "iso14649_class", *TOOL_XML_COLUMNS):
        element = etree.fromstring(xml, safe_xml_parser())
        assert schema.validate(element), (tool_id, schema.error_log)
        assert domain == element.get("domain") == tool_domain_of(cls)
        assert (version, sha) == ("1.0", canonical_sha256(xml))
    domains = [row[0] for row in _table(db, "tool_domain")]
    assert {d: domains.count(d) for d in set(domains)} == {"MILLING": 47, "UNKNOWN": 2, "TURNING": 1}


def test_backfill_runs_once_per_tool(db):
    backfill_spec_xml(db)
    after_first = _table(db, *TOOL_XML_COLUMNS)
    assert backfill_spec_xml(db) == (0, []) and _table(db, *TOOL_XML_COLUMNS) == after_first
    # 나중에 비었거나, 깨졌거나, 해시만 어긋난 행은 다시 채운다
    db.execute(tool.update().where(tool.c.tool_id == 1).values(spec_xml="<endmill"))
    db.execute(tool.update().where(tool.c.tool_id == 2).values(
        spec_xml=None, spec_xml_version=None, spec_xml_sha256=None, tool_domain="UNKNOWN"))
    db.execute(tool.update().where(tool.c.tool_id == 3).values(spec_xml_sha256="0" * 64))
    assert backfill_spec_xml(db) == (3, []) and _table(db, *TOOL_XML_COLUMNS) == after_first
    assert backfill_spec_xml(db) == (0, [])


def test_backfill_follows_an_edited_tool_and_keeps_its_extensions(db):
    """'DB 테이블' 화면이나 SQL 로 제원만 고친 행. 분류를 고치면 도메인도 따라가지만, 사람이 정한 도메인은 지킨다."""
    backfill_spec_xml(db)
    _give_extensions(db, 7, ASSEMBLY)
    before = _table(db, *TOOL_XML_COLUMNS)
    db.execute(tool.update().where(tool.c.tool_id == 7).values(memo="홀더 교체함", stock_count=9))
    db.execute(tool.update().where(tool.c.tool_id == 6).values(iso14649_class="GROOVING_TOOL", helix_angle=None))
    db.execute(tool.update().where(tool.c.tool_id == 1).values(iso14649_class="BULLNOSE_ENDMILL", tool_domain="COMMON"))
    assert backfill_spec_xml(db) == (3, [])
    after = _table(db, *TOOL_XML_COLUMNS)
    assert "홀더 교체함" in after[6][1] and tool_xml.extension_names({"spec_xml": after[6][1]}) == ["assembly"]
    assert after[5][0] == "TURNING" and after[5][1].startswith('<grooving_tool schema_version="1.0" domain="TURNING">')
    assert after[0][0] == "COMMON" and after[0][1].startswith('<bullnose_endmill schema_version="1.0" domain="COMMON">')
    assert [i for i, (a, b) in enumerate(zip(before, after), start=1) if a != b] == [1, 6, 7]


def test_backfill_clears_xml_that_no_longer_fits_the_tool(db):
    """고친 제원을 XML 로 적을 수 없으면 옛 XML 을 남기지 않는다. 함께 지운 확장 영역은 이름을 알린다."""
    backfill_spec_xml(db)
    _give_extensions(db, 7, ASSEMBLY)
    db.execute(tool.update().where(tool.c.tool_id == 7).values(point_angle=Decimal("118")))
    filled, ((name, reason),) = backfill_spec_xml(db)
    assert filled == 0 and "(tool_id 7)" in name
    assert reason.startswith("point_angle: <") and "assembly 도 지웠습니다" in reason
    assert _table(db, *TOOL_XML_COLUMNS)[6] == ("MILLING", None, None, None)


def test_backfill_keeps_a_domain_someone_set(db):
    db.execute(tool.update().where(tool.c.tool_id == 6).values(tool_domain="COMMON"))
    backfill_spec_xml(db)
    domain, xml, _version, _sha = _table(db, *TOOL_XML_COLUMNS)[5]
    assert domain == "COMMON" and 'domain="COMMON"' in xml


def test_one_bad_tool_does_not_stop_the_others(db):
    """워드에서 붙여 넣은 메모(세로 탭)는 지금 CSV 검사를 통과해 DB 에 들어 있을 수 있다."""
    db.execute(tool.update().where(tool.c.tool_id == 6).values(memo="첫 줄\x0b둘째 줄", model_code="WAR503120"))
    db.execute(tool.update().where(tool.c.tool_id == 19).values(memo="정체\x0b불명"))      # 분류도 형번도 없는 재고
    filled, problems = backfill_spec_xml(db)
    assert filled == 48
    reason = "memo: XML 에 적을 수 없는 글자(U+000B)가 있습니다"
    assert problems == [("T06 WAR503120 (tool_id 6)", reason), ("미장착 (tool_id 19)", reason)]
    rows = _table(db, *TOOL_XML_COLUMNS)
    assert rows[5] == ("MILLING", None, None, None)                               # 도메인은 알 수 있으므로 채운다
    assert [i for i, row in enumerate(rows, start=1) if row[1] is None] == [6, 19]
    # 메모를 고치면 다음 번에 그 행만 채워진다
    db.execute(tool.update().where(tool.c.tool_id == 6).values(memo="첫 줄\n둘째 줄"))
    filled, problems = backfill_spec_xml(db)
    assert filled == 1 and [name for name, _ in problems] == ["미장착 (tool_id 19)"]


def test_without_lxml_the_domain_is_still_filled(db, monkeypatch):
    """lxml 이 없는 파이썬으로 켜도 막히지 않고, lxml 이 생긴 뒤 다시 켜면 XML 이 채워진다."""
    with monkeypatch.context() as patched:
        patched.setitem(sys.modules, "lxml", None)
        for name in ("tool_xml", "xml_safe"):
            patched.delitem(sys.modules, name, raising=False)
        filled, ((name, reason),) = backfill_spec_xml(db)
    assert filled == 0 and name == "공구 50개" and "lxml" in reason
    rows = _table(db, *TOOL_XML_COLUMNS)
    assert all(row[1:] == (None, None, None) for row in rows)
    assert sorted({row[0] for row in rows}) == ["MILLING", "TURNING", "UNKNOWN"]
    assert backfill_spec_xml(db) == (50, [])


def test_without_the_schema_file_nothing_is_written_as_xml(db, monkeypatch):
    """규격 파일이 빠진 설치본에서 검사하지 않은 XML 을 적어 두지 않는다."""
    monkeypatch.setattr(tool_xml, "TOOL_XSD_PATH", os.path.join(PROJECT, "없는 폴더", "iso14649_tool_v1.xsd"))
    tool_xml.tool_schema.cache_clear()
    try:
        filled, ((_name, reason),) = backfill_spec_xml(db)
    finally:
        tool_xml.tool_schema.cache_clear()
    assert filled == 0 and "iso14649_tool_v1.xsd" in reason
    assert {row[0] for row in _table(db, "spec_xml")} == {None}
