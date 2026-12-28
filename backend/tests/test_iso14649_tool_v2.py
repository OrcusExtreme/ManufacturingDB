"""공구 XML 의 표준 형식(ISO 14649-111 을 ISO 10303-28 로 적은 것) 읽고 쓰기.

  * 공구 종류마다: 채운 템플릿 → 행 → 표준 파일 → 행이 같은지
  * 모자란 값은 지어내지 않고 mdb 쪽에 적는지
  * 표준에 자리가 없는 값과 열이 없는 표준 속성을 잃지 않는지
  * 다른 프로그램의 표준 파일(확장 없음)과 줄여 쓴 꼴을 읽는지
표준에 맞는 파일인지는 test_iso14649_conformance.py 가 본다.
"""
import os
import sys

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import plan_v2_support as support
import tool_xml
import tool_xml_v2 as v2
from stepnc_binding import MDB_NS, read_document, strip_extension
from tool_inserter import TOOL_COLUMNS, ToolMasterError, parse_tool_master

KEPT = (*TOOL_COLUMNS, "tool_domain", "spec_xml")
MDB = f"{{{MDB_NS}}}"
TAGS = sorted(tool_xml.TAG_TO_TOOL_CLASS)


def values(row):
    return {column: row[column] for column in KEPT}


def lab_rows():
    return parse_tool_master(support.TOOL_MASTER_CSV)


def judged(kind, standard=None, **cells):
    return tool_xml.tool_conformance(tool_xml.new_tool_row(kind, {c: str(v) for c, v in cells.items()}, standard))


# ───────────────────────── 왕복 ─────────────────────────
@pytest.mark.parametrize("tag", TAGS)
def test_a_filled_template_survives(tag):
    row = tool_xml.parse_single_tool_xml(support.filled_template(tag))
    assert values(tool_xml.parse_single_tool_xml(tool_xml.export_tool_xml(row))) == values(row)
    verdict = tool_xml.tool_conformance(row)
    assert verdict.status == (v2.COMPLETE if tag in v2.STANDARD_TAGS else v2.NOT_STANDARD), verdict.told
    if tag not in v2.STANDARD_TAGS:
        return
    pure = tool_xml.export_tool_xml(row, standard_only=True)
    assert b"mdb" not in pure
    if "number_of_effective_teeth" in v2.dictionary().attributes(tag):
        assert tool_xml.parse_single_tool_xml(pure)["tool_code"] == "T31"
    else:
        with pytest.raises(ToolMasterError, match="장착 공구로 넣을 수 없는") as refused:
            tool_xml.parse_single_tool_xml(pure)
        assert "T31" in refused.value.problems[0]


@pytest.mark.parametrize("tag", TAGS)
def test_a_blank_template_is_refused(tag):
    with pytest.raises(ToolMasterError):
        tool_xml.parse_single_tool_xml(tool_xml.export_blank_template_xml(tag))


def test_the_lab_master_survives():
    rows = lab_rows()
    again = tool_xml.parse_tool_catalog_xml(tool_xml.export_tool_catalog_xml(rows))
    assert [values(r) for r in again] == [values(r | tool_xml.spec_xml_columns(r)) for r in rows]


def test_what_is_written_twice_is_the_same_file():
    """같은 공구 마스터는 늘 같은 바이트다. 보관소가 바뀐 때만 새 버전을 만든다."""
    once = tool_xml.export_tool_catalog_xml(lab_rows())
    assert tool_xml.export_tool_catalog_xml(tool_xml.parse_tool_catalog_xml(once)) == once


# ───────────────────────── 모자란 값 ─────────────────────────
def test_missing_values_are_not_invented():
    """게이지 길이를 모르는 T01 ~ T03 은 표준 쪽에 적지 않는다. 무엇이 모자란지 적고, 아는 값은 mdb 쪽에 남긴다."""
    data = tool_xml.export_tool_catalog_xml(lab_rows())
    doc = read_document(data)
    assert not {"T01", "T02", "T03"} & {doc.value(n, "its_id") for n in doc.instances("machining_tool")}
    tools = {t.findtext(f"{MDB}tool_code"): t for t in etree.fromstring(data).iter(f"{MDB}tool")}
    for code in ("T01", "T02", "T03"):
        tool = tools[code]
        assert tool.get("ref") is None
        assert [(m.get("attribute"), m.text) for m in tool.iterfind(f"{MDB}missing")] == [("overall_assembly_length", "게이지 길이")]
        assert tool.find(f"{MDB}gauge_length") is None and tool.findtext(f"{MDB}cutter_diameter")
    assert b"120.5" not in data


def test_only_square_end_mills_get_an_assumed_angle():
    cells = dict(tool_code="T31", cutter_diameter=12, number_of_teeth=2, gauge_length=120, cutting_edge_length=26)
    assert judged("endmill", **cells).status == v2.COMPLETE
    assert judged("ballnose_endmill", **cells).status == v2.COMPLETE
    assert judged("bullnose_endmill", corner_radius=1, **cells).status == v2.COMPLETE
    assert judged("facemill", **cells).reasons == ["진입각"]
    data = tool_xml.export_tool_xml(tool_xml.new_tool_row("endmill", {c: str(v) for c, v in cells.items()}))
    assert [a.get("attribute") for a in etree.fromstring(data).iter(f"{MDB}assumed")] == ["tool_cutting_edge_angle"]


@pytest.mark.parametrize("kind, cells, standard, reasons", [
    ("endmill", {}, None, ["게이지 길이", "날장"]),
    ("twist_drill", {"gauge_length": 120, "cutting_edge_length": 40}, None, ["선단각"]),
    ("bullnose_endmill", {"gauge_length": 120, "cutting_edge_length": 26}, None, ["코너 R"]),
    ("bullnose_endmill", {"gauge_length": 120, "cutting_edge_length": 26, "corner_radius": 6}, None, ["불노즈 엔드밀의 코너 R(6)이 직경의 절반보다 작지 않음"]),
    ("thread_mill", {"gauge_length": 120, "cutting_edge_length": 26},
     {"thread_form_type": "M", "thread_size": "12", "thread_pitch": "1.75"}, ["날끝까지 길이"]),
], ids=["길이를 모름", "선단각을 모름", "코너 R 을 모름", "코너 R 이 너무 큼", "날이 중간에 있음"])
def test_reasons_a_tool_falls_short(kind, cells, standard, reasons):
    row = tool_xml.new_tool_row(kind, {c: str(v) for c, v in dict(tool_code="T31", cutter_diameter=12, number_of_teeth=2, **cells).items()}, standard)
    verdict = tool_xml.tool_conformance(row)
    assert (verdict.status, verdict.reasons) == (v2.MISSING, reasons)
    with pytest.raises(ToolMasterError):
        tool_xml.export_tool_xml(row, standard_only=True)
    assert values(tool_xml.parse_single_tool_xml(tool_xml.export_tool_xml(row))) == values(row)


def test_stock_is_not_a_tool_of_the_standard():
    """표준의 공구에는 its_id 가 꼭 있다. T번호가 없는 재고는 mdb 쪽에만 적는다."""
    assert judged("endmill", model_code="EM-1", cutter_diameter=12, stock_count=3).status == v2.STOCK


# ───────────────────────── 들어오는 파일 ─────────────────────────
def test_one_tool_cannot_replace_the_master():
    data = support.filled_template("endmill")
    with pytest.raises(ToolMasterError, match="전체를 바꿀 수 없습니다"):
        tool_xml.parse_tool_catalog_xml(data)
    assert tool_xml.parse_single_tool_xml(data)["tool_code"] == "T31"


def test_a_plan_is_not_a_tool_master():
    with pytest.raises(ToolMasterError, match="공정계획입니다"):
        tool_xml.parse_tool_catalog_xml(open(support.EXTERNAL_PLAN, "rb").read())


def test_a_catalog_of_another_program():
    """확장이 없는 표준 공구 파일. 표준에 자리가 있는 값은 그대로 읽는다."""
    rows = [support.with_test_lengths(row) for row in lab_rows()]
    mills = [r for r in rows if tool_xml.tool_conformance(r).status == v2.COMPLETE and r["iso14649_class"] in ("ENDMILL", "FACEMILL")]
    pure = tool_xml.parse_tool_catalog_xml(strip_extension(tool_xml.export_tool_catalog_xml(mills)))
    assert len(pure) == len(mills) > 5
    for a, b in zip(mills, pure):
        for column in ("tool_code", "iso14649_class", "cutter_diameter", "gauge_length", "cutting_edge_length", "hand_of_cut", "number_of_teeth", "tool_material"):
            assert a[column] == b[column], (a["tool_code"], column)


def test_what_the_standard_cannot_say_is_told():
    """표준의 드릴 · 탭 · 프로브에는 날 수의 자리가 없는데 공구 마스터는 장착 공구의 날 수를 요구한다. 지어내지 않고 알린다."""
    rows = [support.with_test_lengths(row) for row in lab_rows()]
    with pytest.raises(ToolMasterError, match="장착 공구로 넣을 수 없는") as refused:
        tool_xml.parse_tool_catalog_xml(strip_extension(tool_xml.export_tool_catalog_xml(rows)))
    assert all("날 수" in p or "프로브" in p or "직경" in p for p in refused.value.problems), refused.value.problems


def test_the_short_form_is_read_too():
    """이름공간이 없고, 이름의 대소문자가 다르고, 참조를 짧게 쓴 파일."""
    data = support.filled_template("endmill")
    text = data.decode().replace("Overall_assembly_length", "overall_assembly_length").replace("m111:Endmill", "m111:endmill")
    assert values(tool_xml.parse_single_tool_xml(text.encode())) == values(tool_xml.parse_single_tool_xml(data))
