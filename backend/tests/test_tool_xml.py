"""공구 한 행 → ISO 14649 XML (tool_xml.py) 과 기존 공구 채우기 (tool_inserter.backfill_spec_xml) 검증.

CSV → XML → CSV 왕복과 클래스별 허용 칸은 test_iso14649_tool_schema.py 가 같은 함수로 본다. 여기서는 적는 규칙
(표기 · 순서 · 빈칸 · 거부)과 DB 채우기를 본다.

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


def _xml(row):
    return etree.tostring(tool_xml.tool_dict_to_xml_element(row), encoding="unicode")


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


def test_values_outside_the_schema_are_rejected_with_the_cell_name():
    """CSV 검사를 거치지 않고 SQL 로 직접 고친 값."""
    for column, value in (("cutter_diameter", Decimal("-1")), ("hand_of_cut", "UP"), ("tool_code", "T100")):
        with pytest.raises(ToolMasterError) as caught:
            tool_xml.tool_dict_to_xml_element({**T06, column: value})
        (problem,) = caught.value.problems
        assert problem.startswith(f"{column}: [facet ") and str(value) in problem


def test_line_breaks_and_markup_in_a_memo_survive():
    memo = "첫 줄\n\t둘째 줄 <b>&amp;</b>\r\nØ12 \"R0.2\""
    stored = tool_xml.spec_xml_columns({**T06, "memo": memo})["spec_xml"]
    assert etree.fromstring(stored, safe_xml_parser()).findtext("shopfloor/memo") == memo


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
        conn.execute(tool.insert(), parse_tool_master(TOOL_CSV))
        conn.commit()
        yield conn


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
    # 이미 XML 이 있는 행은 내용이 달라도 건드리지 않는다. 나중에 비게 된 행만 채운다
    db.execute(tool.update().where(tool.c.tool_id == 1).values(spec_xml="<endmill/>", tool_domain="COMMON"))
    db.execute(tool.update().where(tool.c.tool_id == 2).values(
        spec_xml=None, spec_xml_version=None, spec_xml_sha256=None, tool_domain="UNKNOWN"))
    assert backfill_spec_xml(db) == (1, [])
    rows = _table(db, *TOOL_XML_COLUMNS)
    assert rows[0][:2] == ("COMMON", "<endmill/>") and rows[1:] == after_first[1:]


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
