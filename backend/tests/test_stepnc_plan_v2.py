"""표준 형식(ISO 14649-10 · 11 을 ISO 10303-28 로 적은 것)의 밀링 공정계획 읽고 쓰기.

  * NC 갈래마다: 워킹스텝 → 표준 파일 → 워킹스텝이 같은지. mdb 를 떼면 모르는 값이 될 뿐 틀린 값은 없는지
  * 단위: mm/min · RPM ↔ m/s · 1/s, 회전 방향의 부호, 공차 0 을 적는 방법
  * 표준에 꼭 있어야 하는 값을 모르면 지어내지 않고 거부하는지
  * 다른 프로그램의 파일: 화면의 미리보기, 거부하는 까닭
등록(폴더 · 화면 · Job)과 표준 적합성은 test_iso14649_conformance.py 의 L4 와 L1 ~ L3 이 본다.
"""
import os
import sys

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import parsers.stepnc_xml_parser as sp
import plan_v2_support as support
import tool_xml
from parsers.stepnc_plan_v2 import read_standard_plan, standard_moves
from stepnc_binding import StandardXmlError, read_document, strip_extension
from test_stepnc_xml_parser import NC_TEXT, make_shop

SLOT, S60 = support.PROGRAMS["비스듬한 슬롯"], support.S60
SHAPES = (*support.PROGRAMS, "O0911", "O0912", "O1110")
# 확장이 없으면 표준에 자리가 없어 모르게 되는 칸
ONLY_IN_MDB = {"pass_count", "nc_line_start", "nc_line_end", "start_position", "end_position", "cutting_distance", "removed_volume", "toolpaths"}


@pytest.fixture
def shop(tmp_path, monkeypatch):
    return make_shop(tmp_path, monkeypatch)


def _program(name):
    if name in support.PROGRAMS:
        nc, stock = support.PROGRAMS[name]
        return nc, {"stock": stock}
    return support.nc_text(getattr(support, name)), {"tools": support.lab_tools()}


# ───────────────────────── 왕복 ─────────────────────────
@pytest.mark.parametrize("name", SHAPES)
def test_nothing_is_lost_and_nothing_wrong_is_said(name):
    nc, options = _program(name)
    steps, _doc, pure = support.round_trip(nc, **options)               # 확장이 있으면 모든 칸이 같다
    cutting = [s for s in steps if s["operation_type"]]
    assert len(pure.steps) == len(cutting)
    for a, b in zip(cutting, pure.steps):
        for column in ("tool_number", "operation_type", "feed_rate", "spindle_speed", "depth_of_cut"):
            assert a[column] == b[column], column
        for column in a.keys() - support.NOT_COMPARED - {"feature_geometry", "step_order"}:
            assert b[column] is None or (b[column] == a[column] and column not in ONLY_IN_MDB), column
        old, read = a["feature_geometry"] or {}, b["feature_geometry"] or {}
        for key in old.keys() & read.keys() - {"axis_deg", "x", "y"}:
            assert old[key] == read[key], key
        if "axis_deg" in read:                                              # 0 도와 180 도는 같은 방향이다
            assert (old["axis_deg"] - read["axis_deg"]) % 180 == 0
            if min(old["axis_deg"] % 90, 90 - old["axis_deg"] % 90) < 1:    # 비스듬하면 둥근 끝과 네모난 끝의 바깥 치수가 다르다
                for key in {"x", "y"} & old.keys() & read.keys():
                    assert old[key] == pytest.approx(read[key], abs=0.1), key


def test_the_same_nc_gives_the_same_file():
    assert support.export(*SLOT)[1] == support.export(*SLOT)[1]


# ───────────────────────── 단위 ─────────────────────────
def _technology(nc, **options):
    root = etree.fromstring(support.export(nc, stock=S60, **options)[1])
    return {name: float(root.find(f".//{name}").text) for name in ("Feedrate", "Spindle")}


def test_units_and_direction_of_rotation():
    """표준의 이송은 m/s, 주축은 1/s 이고 양수가 반시계 방향이다. M3(정회전)은 음수, M4 는 양수가 된다."""
    nc = "\n".join(("M6T6", "S3000{}", "G90G0X30Y-10Z5", "G1Z-2F600", "Y70", "G0Z5", "M30"))
    assert _technology(nc.format("M3")) == {"Feedrate": 0.01, "Spindle": -50.0}
    assert _technology(nc.format("M4")) == {"Feedrate": 0.01, "Spindle": 50.0}


def test_feed_per_revolution_is_written_per_minute():
    """G95 의 이송 1.25 mm/rev 는 300 RPM 에서 375 mm/min 이다. DB 에는 NC 의 숫자가 그대로 있어, 이 칸만 다르다."""
    steps, content = support.export(support.FEED_PER_REVOLUTION, stock=S60)
    plan = read_standard_plan(support.as_a_persons_plan(content))
    assert support.differences(steps, plan) == [(1, "feed_rate", 1.25, 375.0)]


def _tolerances(**part):
    root = etree.fromstring(support.export(*SLOT, **part)[1])
    return [{etree.QName(v).localname: float(v.text) for v in kind} for box in root.iter("Implicit_tolerance") for kind in box
            for kind in [kind]], {etree.QName(kind).localname for box in root.iter("Implicit_tolerance") for kind in box}


def test_a_tolerance_of_zero():
    """공차를 모르면 0 으로 본다. plus_minus_value 는 0 보다 커야 해서 limits_and_fits 의 편차 0 으로 적는다."""
    values, kinds = _tolerances()
    assert kinds == {"Limits_and_fits"} and values[0] == {"Deviation": 0.0, "Grade": 0.0}
    values, kinds = _tolerances(global_tolerance=0.05)
    assert kinds == {"Plus_minus_value"} and values[0]["Upper_limit"] == values[0]["Lower_limit"] == 0.05


# ───────────────────────── 지어내지 않는다 ─────────────────────────
@pytest.mark.parametrize("nc, words", support.REFUSED.values(), ids=support.REFUSED.keys())
def test_what_the_nc_does_not_say_is_refused(nc, words):
    with pytest.raises(StandardXmlError) as refused:
        support.export(nc, stock=S60)
    assert any(words in p for p in refused.value.problems)


@pytest.mark.parametrize("tools, words", [
    ({6: support.tool_row("T06", "ENDMILL", 12.0, gauge=None)}, "T06: 게이지 길이"),
    ({6: support.tool_row("T06", "ENDMILL", 12.0, gauge=None, edge=None)}, "T06: 게이지 길이, 날장"),
], ids=["게이지 길이를 모름", "둘 다 모름"])
def test_a_tool_that_falls_short_is_named(tools, words):
    with pytest.raises(StandardXmlError) as refused:
        support.export(*SLOT, tools=tools)
    assert refused.value.problems == [words]


def test_the_lab_tools_as_they_are():
    """실험실 공구 마스터에는 게이지 길이가 아직 없다. 값이 채워지면 이 시험을 고친다."""
    with pytest.raises(StandardXmlError) as refused:
        support.export(support.nc_text(support.O1110), tools=support.lab_tools(test_lengths=False))
    assert refused.value.problems == [f"T0{n}: 게이지 길이" for n in (1, 2, 3)]


def test_an_nc_plan_is_not_taken_back_as_a_plan():
    """NC 로 만든 파일을 계획으로 넣으면 NC 워크플랜이 사람이 짠 계획으로 둔갑한다. 확장을 떼어도 알아본다."""
    content = support.export(*SLOT)[1]
    for data in (content, strip_extension(content)):
        with pytest.raises(sp.StepNcPlanError):
            sp.read_plan(data)
    assert sp.read_plan(support.as_a_persons_plan(content)).program_code == "O1"


# ───────────────────────── 다른 프로그램의 파일 ─────────────────────────
def _external(*changes):
    data = open(support.EXTERNAL_PLAN, encoding="utf-8").read()
    for old, new in changes:
        assert old in data
        data = data.replace(old, new)
    return data.encode()


def test_the_path_of_another_program():
    data = _external()
    assert [(no, kind, len(points)) for no, kind, points in standard_moves(data, "step.slot")] == [(1, "approach", 2), (1, "contact", 2), (2, "lift", 2)]
    [slot] = [s for s in sp.read_plan(data).steps if s["plan_step_id"] == "step.slot"]
    assert (slot["cutting_distance"], slot["pass_count"]) == (120.0, 1)
    assert slot["start_position"] == {"X": -10.0, "Y": 20.0, "Z": -5.0} and slot["end_position"] == {"X": 110.0, "Y": 20.0, "Z": -5.0}


def test_what_was_converted_is_told():
    warnings = " ".join(sp.read_plan(_external()).warnings)
    assert "절삭 속도 5 m/s" in warnings and "날당 이송 0.1 mm" in warnings


@pytest.mark.parametrize("change, words", [
    (("<Overall_assembly_length>118.5</Overall_assembly_length>", ""), "overall_assembly_length"),
    (('ref="tool.06"', 'ref="tool.07"'), "tool.07"),
    (("<Coordinates>110 20 25</Coordinates>", "<Coordinates>110 twenty 25</Coordinates>"), "twenty"),
], ids=["필수 값이 없음", "없는 공구를 가리킴", "숫자가 아닌 좌표"])
def test_why_a_file_is_refused(change, words):
    with pytest.raises(sp.StepNcPlanError) as refused:
        sp.read_plan(_external(change))
    text = " ".join([refused.value.summary, *refused.value.problems])
    assert words in text and "행" in text


def test_a_tool_without_a_number():
    """T번호가 아닌 이름의 공구도 받는다. 번호는 0(모름)으로 두고, 이름은 계획의 공구에 남긴다."""
    plan = sp.read_plan(_external(("<Its_id>T06</Its_id>", "<Its_id>EM-12</Its_id>")))
    [slot] = [s for s in plan.steps if s["plan_step_id"] == "step.slot"]
    assert slot["tool_number"] == 0 and "EM-12" in slot["planned_tool_spec"]
    assert any("EM-12" in w for w in plan.warnings)


def test_a_plan_and_an_nc_of_the_same_part_live_side_by_side(shop):
    """옛 형식의 계획 · 표준 형식의 계획 · NC 가 한 부품에 있어도 서로 건드리지 않는다."""
    from test_stepnc_xml_parser import PLAN
    standard = support.as_a_persons_plan(support.export(support.nc_text(support.O0911), project_code="Synth", part_name="Part", program="O0911")[1])
    shop.put("Synth/Part/STEPNC_Plans/old.xml", PLAN)
    shop.put("Synth/Part/STEPNC_Plans/new.xml", standard)
    shop.put("Synth/Part/J1_20261201_T06/O1234.nc", NC_TEXT)
    assert [program for program, _hash, source, _jobs in shop.plans() if source == "STEPNC_XML"] == ["O0911", "O1234"]
    before = shop.dump()
    shop.rescan()
    assert shop.dump() == before


def test_the_planned_tool_keeps_its_values():
    """계획이 말한 공구는 공구 마스터가 아니라 워킹스텝에 남는다."""
    [first, *_rest] = sp.read_plan(_external()).steps
    tool = tool_xml.planned_tool(first["planned_tool_spec"])
    assert tool is not None and "<gauge_length>130</gauge_length>" in first["planned_tool_spec"]
    assert read_document(_external()).problems == []
