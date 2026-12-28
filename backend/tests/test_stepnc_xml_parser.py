"""공정계획 XML(<step_nc_plan>)을 읽고 · DB 에 넣고 · 다시 내보내는 과정 (docs/iso14649_milling_xml_guideline.md P4).

  * 종류 가리기: 장비 XML · 공정계획 · 공구 마스터 · 맨 바깥 태그만 다른 계획
  * 읽기: 예제 계획의 값, 틀린 파일마다의 안내, 계산으로 채우는 값(원호 · 이어지는 패스 · 형상 번호)
  * 신원: 같은 내용이면 같은 Workplan, 고친 파일은 정해 둔 규칙대로
  * 순서: 한 Job 의 계획 XML · NC · TDMS · 장비 XML 이 어떤 순서로 와도 결과가 같다 (24가지 전부)
  * 보호: 나중에 온 파일이나 정리 도구가 계획을 고치거나 지우지 않는다
  * 내보내기: 계획은 원문 그대로, NC Workplan 은 규격에 맞는 새 XML

파일은 실제 수집기(MachiningDataHandler.handle_file)로 넣는다. 실제 MySQL · 보관소 · data 폴더는 건드리지 않는다
(인메모리 SQLite, 임시 폴더). 같은 시험을 실제 MySQL 로 돌리는 것은 verify_stepnc_plan.py 다.
"""
import copy
import hashlib
import itertools
import os
import re
import shutil
import sys

import pandas as pd
import pytest
from lxml import etree
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import clean_dummy_data
import data_insert_recognization as collector
import DB.database as dbmod
import DB.schema_patch as schema_patch
import job_layout
import job_manager
import parsers.stepnc_xml_parser as sp
import parsers.tdms_parser as tdms_parser
import parsers.xml_parser as xml_parser
import resync_workingsteps as rs
import tdms_visualizer as tv
import tool_assignment
import tool_xml
import vault_manager
from DB.database import Base
from DB.models import Job, JobFileArchive, Part, Tool, Workingstep, Workplan, WorkplanFileArchive
from file_archive import get_or_create_job_archive
from integrity import sha256_bytes
from parsers.nc_parser import parse_nc_cutting_conditions
from test_iso14649_plan_schema import EVERY_FIELD, O0911, O1110, PLAN_SAMPLE, REQUIRED_CHILDREN, STOCK, VALUES
from test_pipeline_two_files import NC_TEXT, TDMS_NAME, XML_LATE, build_rows, write_tdms
from xml_safe import canonical_sha256, safe_xml_parser

SAMPLE = open(PLAN_SAMPLE, "rb").read()
STEP = "work_plans/work_plan/workingsteps/working_step"
OPERATION = "operations/bottom_and_side_rough_milling"


def sample():
    return etree.fromstring(SAMPLE, safe_xml_parser())


def changed(*changes, source=sample):
    """예제를 고친 XML 바이트. change 는 (경로, 글자) 나 root 를 받는 함수다."""
    root = source()
    for change in changes:
        if callable(change):
            change(root)
        else:
            root.find(change[0]).text = change[1]
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


def remove(path):
    def change(root):
        for element in root.findall(path):
            element.getparent().remove(element)
    return change


def attribute(path, name, value):
    return lambda root: (root if path == "." else root.find(path)).set(name, value)


def steps_of(*changes):
    return sp.read_plan(changed(*changes)).steps


# ---------------------------------------------------------------------------
# 종류 가리기
# ---------------------------------------------------------------------------
def _renamed(name):
    def change(root):
        root.tag = name
    return change


@pytest.mark.parametrize("data, kind", [
    (b"<WorkModel><WorkID>1</WorkID></WorkModel>", sp.EQUIPMENT_LEGACY),
    (SAMPLE, sp.STEPNC_PLAN),
    (b"<tool_catalog/>", sp.TOOL_MASTER),
    (b"<endmill/>", sp.TOOL_MASTER),
    (b"<unknown_tool/>", sp.TOOL_MASTER),
    (changed(_renamed("TOOLPATH_RIGHT")), sp.STEPNC_FOREIGN),
    (SAMPLE.replace(b"<step_nc_plan ", b'<step_nc_plan xmlns="urn:x" '), sp.STEPNC_FOREIGN),
    (changed(_renamed("TOOLPATH_RIGHT"), remove("work_plans")), sp.UNKNOWN),
    (b"<html><body/></html>", sp.UNKNOWN),
    (b"not xml", sp.UNKNOWN),
    (b"", sp.UNKNOWN),
], ids=["장비", "계획", "공구 카탈로그", "공구 하나", "분류 없는 공구", "다른 루트", "이름공간", "계획의 일부", "다른 XML",
        "XML 아님", "빈 파일"])
def test_kind_of_xml(data, kind, tmp_path):
    path = tmp_path / "a.xml"
    path.write_bytes(data)
    assert sp.detect_xml_kind(data) == sp.detect_xml_kind(str(path)) == kind


def test_kind_of_a_missing_file_is_unknown(tmp_path):
    assert sp.detect_xml_kind(str(tmp_path / "none.xml")) == sp.UNKNOWN


# ---------------------------------------------------------------------------
# 읽기: 예제 계획
# ---------------------------------------------------------------------------
def test_sample_plan_values():
    plan = sp.read_plan(SAMPLE)
    assert (plan.project_code, plan.part_name, plan.program_code) == ("Alchemist", "DB_Test", "O0911")
    assert plan.stock == (121.0, 101.0, 28.0, "corner")
    assert (plan.material, plan.material_standard, plan.global_tolerance) == ("AL6061", "KS_D6701", 0.01)
    assert (plan.process_type, plan.setup_name, plan.setup_number, plan.version) == ("milling", "SETUP_TOP", 1, "v1.0")
    assert plan.plan_xml_hash == canonical_sha256(SAMPLE)[:16] and plan.nc_hash == "XML:" + plan.plan_xml_hash
    assert plan.raw == SAMPLE and plan.sha256 == sha256_bytes(SAMPLE)
    assert plan.warnings == [] and len(plan.steps) == 2


def test_sample_plan_steps():
    first, second = sp.read_plan(SAMPLE).steps
    assert set(first) == set(sp.STEP_COLUMNS) and len(first) == 28          # DB 가 매기는 셋을 뺀 workingstep 의 모든 컬럼
    assert {k: first[k] for k in ("step_order", "plan_step_id", "feature_id_ref", "operation_id_ref", "tool_number",
                                  "xml_tool_code", "feature_no", "allowance", "pass_count", "nc_line_start",
                                  "nc_line_end", "cutting_distance", "removed_volume")} == {
        "step_order": 1, "plan_step_id": "WS01", "feature_id_ref": "F_slot_1", "operation_id_ref": "OP01_SLOT1_ROUGH",
        "tool_number": 6, "xml_tool_code": "T06", "feature_no": 1, "allowance": 0.0, "pass_count": 2,
        "nc_line_start": 11, "nc_line_end": 14, "cutting_distance": 260.0, "removed_volume": 4040.0}
    assert first["setup_info"] == {"name": "SETUP_TOP", "work_offset": "G54", "safe_z": 5.0, "approach_dir": "+Z",
                                   "setup_number": 1, "clamp_note": "바이스 클램프, 소재 윗면 Z=0"}
    assert first["plan_note"] == "Ø12 3날 엔드밀 왕복 2패스로 폭 20mm 슬롯 가공"
    assert first["feature_geometry"]["placement"]["location"] == {"x": 20.0, "y": 0.0, "z": 0.0}
    assert second["start_position"] == {"X": 87.0, "Y": -15.0, "Z": -2.0}

    # 계획 공구는 적힌 조각을 그대로, 워킹스텝 조각은 이동 좌표만 빼고 둔다 (원문 전체는 아카이브에 있다)
    reference = etree.fromstring(first["planned_tool_spec"])
    assert reference.tag == "tool_reference" and reference.findtext("endmill/identification/manufacturer") == "WIDIN"
    assert tool_xml.planned_tool(first["planned_tool_spec"])["number_of_teeth"] == 3
    step = etree.fromstring(first["spec_xml"])
    assert step.tag == "working_step" and step.find(".//moves") is None
    assert step.findtext("setup/work_offset") == "G54" and len(step.findall(".//toolpath")) == 2
    assert "\n  <its_id>WS01</its_id>" in first["spec_xml"] and not first["spec_xml"].endswith("\n")


def test_toolpaths_have_the_keys_of_the_nc_parser():
    (nc_step, *_) = parse_nc_cutting_conditions(O0911, tools={6: {"diameter": 12.0}}, stock=STOCK)
    for step in sp.read_plan(SAMPLE).steps:
        for path in step["toolpaths"]:
            assert list(path) == list(nc_step["toolpaths"][0])
        assert set(step["feature_geometry"]) - {"placement"} <= set(nc_step["feature_geometry"])


def test_reading_a_plan_changes_nothing(monkeypatch):
    """미리보기가 부르는 함수다. DB 세션을 열지 않는다."""
    monkeypatch.setattr(dbmod, "SessionLocal", None)
    assert sp.read_plan(PLAN_SAMPLE).program_code == "O0911"


# ---------------------------------------------------------------------------
# 읽기: 계산으로 채우는 값
# ---------------------------------------------------------------------------
def _moves(*moves):
    """첫 워킹스텝의 툴패스를 바꾼다. 묶음마다 패스 하나: (이동 종류, its_type, (x, y, z), {원호 값})."""
    def change(root):
        its_list = root.find(f"{STEP}/its_toolpath/its_list")
        its_list[:] = []
        for one in moves:
            box = etree.SubElement(etree.SubElement(its_list, "toolpath"), "moves")
            for tag, kind, point, *arc in one:
                move = etree.SubElement(box, tag)
                for name, values in [("end_point", point), *(arc[0].items() if arc else ())]:
                    if isinstance(values, tuple):
                        target = etree.SubElement(move, name)
                        for axis, value in zip("xyz", values):
                            etree.SubElement(target, axis).text = repr(value)
                        if name == "end_point":
                            etree.SubElement(move, "its_type").text = kind
                    else:
                        etree.SubElement(move, name).text = str(values)
        for tag in ("nc_reference", "removed_volume"):
            element = root.find(f"{STEP}/{tag}")
            element.getparent().remove(element)
    return change


LEAD = ("linear_move", "approach", (0.0, 0.0, -1.0))


@pytest.mark.parametrize("arc, end, length", [
    ({"center": (5.0, 0.0), "rotation": "cw"}, (10.0, 0.0, -1.0), 15.708),                  # 반원
    ({"center": (5.0, 0.0), "rotation": "ccw"}, (10.0, 0.0, -1.0), 15.708),
    ({"center": (0.0, 5.0), "rotation": "ccw"}, (5.0, 5.0, -1.0), 7.854),                   # 90도
    ({"center": (0.0, 5.0), "rotation": "cw"}, (5.0, 5.0, -1.0), 23.562),                   # 같은 두 점을 먼 쪽으로 270도
    ({"radius": 5.0, "rotation": "ccw"}, (5.0, 5.0, -1.0), 7.854),                          # radius 는 짧은 쪽 호
    ({"center": (5.0, 0.0), "rotation": "cw"}, (0.0, 0.0, -1.0), 31.416),                   # 한 바퀴
    ({"center": (5.0, 0.0), "rotation": "cw"}, (0.0, 0.0, -3.0), 31.48),                   # 헬리컬: 한 바퀴에 2mm 내려감
], ids=["반원 cw", "반원 ccw", "90도", "270도", "반지름", "한 바퀴", "헬리컬"])
def test_arc_length(arc, end, length):
    (step, _) = steps_of(_moves([LEAD, ("circular_move", "contact", end, arc)]))
    assert step["toolpaths"][0]["length"] == length and step["cutting_distance"] == length


def test_only_contact_moves_are_cutting():
    (step, _) = steps_of(_moves(
        [("rapid_move", "approach", (0.0, 0.0, 5.0)), LEAD, ("linear_move", "contact", (10.0, 0.0, -1.0)),
         ("linear_move", "contact", (10.0, 5.0, -2.0)), ("rapid_move", "lift", (10.0, 5.0, 5.0))],
        [("rapid_move", "connect", (0.0, 9.0, 5.0)), ("linear_move", "contact", (0.0, 9.0, 0.00004))]))
    one, two = step["toolpaths"]
    assert one["start"] == {"X": 0.0, "Y": 0.0, "Z": -1.0} and one["end"] == {"X": 10.0, "Y": 5.0, "Z": -2.0}
    assert (one["z"], one["length"]) == (-2.0, 15.099)
    assert (two["start"]["Z"], two["end"]["Z"], two["length"]) == (5.0, 0.0, 5.0)           # 좌표는 소수 넷째 자리까지
    assert step["cutting_distance"] == 20.099 and step["pass_count"] == 2
    assert step["start_position"] == one["start"] and step["end_position"] == two["end"]
    assert (step["nc_line_start"], step["nc_line_end"], step["removed_volume"]) == (None, None, None)


def test_a_pass_starts_where_the_last_one_ended():
    (step, _) = steps_of(_moves([LEAD, ("linear_move", "contact", (10.0, 0.0, -1.0))],
                                [("linear_move", "contact", (10.0, 4.0, -1.0))]))
    assert step["toolpaths"][1]["start"] == {"X": 10.0, "Y": 0.0, "Z": -1.0} and step["toolpaths"][1]["length"] == 4.0


@pytest.mark.parametrize("before", [[], [("rapid_move", "connect", (1.0, 1.0, 1.0))]], ids=["앞 패스에 이동이 없음", "첫 이동"])
def test_an_unknown_start_is_left_empty(before):
    """어디서 시작했는지 모르는 절삭의 시작점과 길이는 지어내지 않는다."""
    passes = [[LEAD, ("linear_move", "contact", (3.0, 0.0, -1.0))], []] if not before else []
    (step, _) = steps_of(_moves(*passes, [("linear_move", "contact", (4.0, 0.0, -1.0)),
                                          ("linear_move", "contact", (9.0, 0.0, -1.0)), *before]))
    last = step["toolpaths"][-1]
    assert last["start"] is None and last["length"] is None
    assert last["end"] == {"X": 9.0, "Y": 0.0, "Z": -1.0} and last["z"] == -1.0
    assert step["cutting_distance"] == (3.0 if passes else None)


def _drop_first_move_of_second_step(root):
    move = root.findall(STEP)[1].find("its_toolpath/its_list/toolpath/moves")[0]
    move.getparent().remove(move)


def test_the_last_point_carries_over_to_the_next_step_of_the_same_tool():
    step = steps_of(_drop_first_move_of_second_step)[1]
    assert step["start_position"] == {"X": 34.0, "Y": -15.0, "Z": -2.0}                     # 첫 스텝의 마지막 점
    step = steps_of(_drop_first_move_of_second_step,
                    lambda root: setattr(root.findall(f"{OPERATION}/tool_reference/tool_num")[1], "text", "7"))[1]
    assert step["start_position"] is None                                                   # 공구를 바꾸면 이어지지 않는다


def test_written_values_win_over_computed_ones():
    def write(root):
        ws = root.find(STEP)
        for tag, value in (("pass_count", "9"), ("cutting_distance", "1.23456"), ("removed_volume", "7.89")):
            element = ws.find(tag) if ws.find(tag) is not None else etree.SubElement(ws, tag)
            element.text = value
        position = etree.SubElement(ws, "start_position")
        etree.SubElement(position, "x").text = "1.5"
        path = ws.find("its_toolpath/its_list/toolpath")
        for tag, value in (("length", "3.00001"), ("z", "-9")):
            etree.SubElement(path, tag).text = value
    step = steps_of(write)[0]
    assert (step["pass_count"], step["cutting_distance"], step["removed_volume"]) == (9, 1.23456, 7.89)
    assert step["start_position"] == {"X": 1.5, "Y": None, "Z": None}
    assert (step["toolpaths"][0]["length"], step["toolpaths"][0]["z"]) == (3.00001, -9.0)


def test_a_known_zero_volume_is_not_the_same_as_unknown():
    assert steps_of(remove(f"{STEP}/removed_volume"))[0]["removed_volume"] == 4040.0        # 패스의 합
    zero = lambda root: [setattr(v, "text", "0") for v in root.iter("volume")]              # noqa: E731
    assert steps_of(remove(f"{STEP}/removed_volume"), zero)[0]["removed_volume"] == 0.0


def test_nc_lines_come_from_the_passes_when_the_step_has_none():
    step = steps_of(remove(f"{STEP}/nc_reference"), remove(f"{STEP}/its_toolpath/its_list/toolpath[2]/nc_reference"))[0]
    assert (step["nc_line_start"], step["nc_line_end"]) == (11, 12)


def test_a_step_without_toolpaths():
    step = steps_of(remove(f"{STEP}/its_toolpath"), remove(f"{STEP}/nc_reference"), remove(f"{STEP}/setup"),
                    remove(f"{STEP}/note"), remove(f"{STEP}/removed_volume"))[0]
    empty = ("toolpaths", "pass_count", "nc_line_start", "nc_line_end", "start_position", "end_position",
             "cutting_distance", "removed_volume", "setup_info", "plan_note")
    assert {step[key] for key in empty} == {None}


def test_steps_come_in_working_order():
    """적힌 차례가 아니라 order 를 따른다."""
    def reverse(root):
        box = root.find("work_plans/work_plan/workingsteps")
        box[:] = reversed(box)
    assert [(s["step_order"], s["plan_step_id"]) for s in steps_of(reverse)] == [(1, "WS01"), (2, "WS02")]


def test_feature_numbers_fill_the_gaps():
    first = "features/slot/feature_no"
    assert [s["feature_no"] for s in steps_of(remove(first))] == [1, 2]
    assert [s["feature_no"] for s in steps_of(remove("features/slot[2]/feature_no"), (first, "2"))] == [2, 3]
    assert [s["feature_no"] for s in steps_of(remove("features/slot[1]/feature_no"),
                                              ("features/slot[2]/feature_no", "1"))] == [2, 1]


def test_allowance_is_the_bottom_one_first():
    bottom, side = f"{OPERATION}/allowance_bottom", f"{OPERATION}/allowance_side"
    assert steps_of((bottom, "0.1"), (side, "0.3"))[0]["allowance"] == 0.1
    assert steps_of(remove(bottom), (side, "0.3"))[0]["allowance"] == 0.3
    assert steps_of(remove(bottom), remove(side))[0]["allowance"] is None


def test_short_words_for_slot_ends():
    for word, ends in (("through", ["open", "open"]), ("blind", ["open", "wall"]), ("closed", ["wall", "wall"]),
                       (" wall  open ", ["wall", "open"])):
        assert steps_of(("features/slot/ends", word))[0]["feature_geometry"]["ends"] == ends


def test_a_drilled_hole_keeps_the_cells_it_does_not_know():
    def change(root):
        hole = root.find("features/slot")
        hole.tag = "round_hole"
        hole.attrib.clear()
        for child in list(hole):
            if child.tag not in ("its_id", "feature_no", "floor_z"):
                hole.remove(child)
        etree.SubElement(hole, "hole_count").text = "4"
    assert steps_of(change)[0]["feature_geometry"] == {"diameter": None, "depth": None, "floor_z": -2.0, "holes": 4}


def test_names_are_read_the_way_the_schema_compares_them():
    """XSD 는 이름의 앞뒤 · 이어진 공백을 무시하고 참조를 맞춘다. 읽을 때도 같아야 연결이 끊기지 않는다."""
    plan = sp.read_plan(changed(("features/slot/its_id", " F  slot 1 "), (f"{STEP}/feature_refs/str", "F slot 1"),
                                ("workpiece/part_name", "  DB\n Test "), (f"{STEP}/note", "  첫 줄\n  둘째 줄 ")))
    assert plan.steps[0]["feature_id_ref"] == "F slot 1" and plan.part_name == "DB Test"
    assert plan.steps[0]["plan_note"] == "첫 줄\n  둘째 줄"                                   # 자유롭게 적는 글은 그대로 둔다


def test_comments_inside_values_are_skipped():
    data = SAMPLE.replace(b"<feature_refs><str>F_slot_1</str>", b"<feature_refs><!-- x --><str>F_<!-- x -->slot_1</str>") \
        .replace(b"<rot_speed>3800.0", b"<rot_speed>38<!-- x -->00.0", 1)
    step = sp.read_plan(data).steps[0]
    assert (step["feature_id_ref"], step["spindle_speed"]) == ("F_slot_1", 3800.0)


@pytest.mark.parametrize("change, words", [
    (lambda root: etree.SubElement(root.find(f"{STEP}/feature_refs"), "str").__setattr__("text", "F_slot_2"),
     "형상을 2개 가리켜 첫째(F_slot_1)만"),
    (remove(f"{OPERATION}/tool_reference/tool_num"), "tool_num 이 없어"),
], ids=["형상 둘", "공구 번호 없음"])
def test_things_worth_checking_are_reported(change, words):
    warnings = sp.read_plan(changed(change)).warnings
    assert any("WS01" in w and words in w for w in warnings), warnings


def test_unclassified_feature_and_operation_are_reported():
    def change(root):
        root.find("features/slot").tag = "unclassified_feature"
        root.find("features")[0].attrib.clear()
        ends = root.find("features")[0].find("ends")
        ends.getparent().remove(ends)
        operation = root.find("operations")[0]
        operation.tag = "unclassified_operation"
        operation.attrib.clear()
        etree.SubElement(operation, "operation_label").text = "PROBE"
    plan = sp.read_plan(changed(change))
    step = plan.steps[0]
    assert (step["feature_type"], step["feature_no"], step["operation_type"]) == (None, 1, "PROBE")
    assert step["feature_geometry"]["width"] == 20.0
    assert len([w for w in plan.warnings if "정해져 있지 않습니다" in w]) == 2


def test_stock_origin_may_come_from_the_setup():
    origin = "workpiece/its_boundary_geometry/stock_origin"
    def setups(*values):
        def change(root):
            for setup, value in zip(root.iter("setup"), values):
                etree.SubElement(setup, "stock_origin").text = value
        return change
    read = lambda *c: (lambda p: (p.stock[3], len(p.warnings)))(sp.read_plan(changed(*c)))    # noqa: E731
    assert read(remove(origin)) == ("corner", 1)                                           # 어디에도 없으면 알린다
    assert read(remove(origin), setups("center", "center")) == ("center", 0)
    assert read(remove(origin), setups("center", "corner")) == ("corner", 1)
    assert read(setups("corner")) == ("corner", 0)
    assert read(setups("center")) == ("corner", 1)                                         # 소재에 적힌 것이 먼저다


def test_an_unstated_coordinate_system_is_told(shop, capsys):
    """좌표계와 소재 원점은 적지 않아도 받지만, 무엇으로 봤는지 알린다. 예전에는 아무 말 없이 직교좌표 · corner 로 봤다."""
    mode, origin = "workpiece/coordinate_mode", "workpiece/its_boundary_geometry/stock_origin"
    def in_setup(root):
        etree.SubElement(next(root.iter("setup")), "coordinate_mode").text = "cartesian"
    told = lambda *c: sp.read_plan(changed(*c)).warnings                                    # noqa: E731
    assert told() == told(remove(mode), in_setup) == []                                     # 셋업에 적어도 된다
    [no_mode], [no_origin] = told(remove(mode)), told(remove(origin))
    assert "coordinate_mode" in no_mode and "cartesian" in no_mode and "stock_origin" in no_origin and "'corner'" in no_origin
    assert told(remove(mode), remove(origin)) == [no_mode, no_origin]
    assert told(remove("workpiece/its_boundary_geometry")) == []                            # 소재 크기가 없으면 원점도 볼 것이 없다
    shop.put(f"{PLANS}/a.xml", changed(remove(mode), remove(origin)))
    out = capsys.readouterr().out
    assert f"[확인 필요] {no_mode}" in out and f"[확인 필요] {no_origin}" in out
    shop.rescan()
    assert "[확인 필요]" not in capsys.readouterr().out                                      # 켤 때마다 다시 적지는 않는다


def test_a_plan_made_from_nc_states_its_coordinate_system():
    """NC 로 만든 XML 을 고쳐 계획으로 다시 넣는 사람이 좌표계를 따로 적지 않아도 된다."""
    part = {"stock_x": 10.0, "stock_y": 20.0, "stock_z": 5.0}
    steps = parse_nc_cutting_conditions(NC_TEXT, tools={6: {"diameter": 12.0}}, stock=STOCK)
    for origin, written in ((None, "corner"), ("center", "center")):
        root = sp.plan_from_steps(steps, {**part, "stock_origin": origin}, "O1234")
        assert root.findtext("workpiece/coordinate_mode") == "cartesian"
        assert root.findtext("workpiece/its_boundary_geometry/stock_origin") == written
        del root.attrib["generated_from"]
        assert sp.read_plan(etree.tostring(root)).warnings == []


@pytest.mark.parametrize("place, tag", [(".", "workpiece"), ("workpiece", "its_id"), ("operations/*", "tool_num")])
def test_a_tag_with_a_namespace_is_named(place, tag):
    """접두어를 쓴 태그(<x:note>)는 안내를 만들다 XPathEvalError 로 멈췄다."""
    def change(root):
        root.find(place).append(etree.Element(f"{{urn:x}}{tag}", nsmap={"x": "urn:x"}))
    with pytest.raises(sp.StepNcPlanError) as caught:
        sp.read_plan(changed(change))
    [problem] = caught.value.problems
    assert problem.endswith(f"<{tag}> 에 이름공간(xmlns)이 붙어 있습니다. 접두어와 xmlns 를 빼고 적으세요")


def test_optional_plan_values():
    plan = sp.read_plan(changed(*(remove(f"work_plans/work_plan/{t}") for t in
                                  ("program_code", "plan_name", "setup_number", "version")),
                                *(remove(f"workpiece/{t}") for t in
                                  ("part_name", "project_code", "its_boundary_geometry", "its_material", "global_tolerance"))))
    assert (plan.program_code, plan.part_name) == ("WP_O0911_TOP", "WP_DB_TEST_01")          # 이름이 없으면 its_id
    assert {plan.setup_name, plan.setup_number, plan.version, plan.stock, plan.material, plan.material_standard,
            plan.global_tolerance, plan.project_code} == {None}


# ---------------------------------------------------------------------------
# 읽기: 받지 않는 파일
# ---------------------------------------------------------------------------
def problems(data):
    with pytest.raises(sp.StepNcPlanError) as caught:
        sp.read_plan(data)
    return caught.value


@pytest.mark.parametrize("data, words", [
    (changed(attribute(".", "generated_from", "NC")), "generated_from 속성을 지우고"),
    (changed(_renamed("TOOLPATH_RIGHT")), "맨 바깥 태그가 <TOOLPATH_RIGHT>"),
    (changed(attribute(".", "process_type", "turning")), "'turning' 인 공정계획은 아직"),
    (SAMPLE.replace(b"<step_nc_plan ", b"<!DOCTYPE a><step_nc_plan "), "DOCTYPE"),
    (b"<step_nc_plan>" + b" " * sp.PLAN_MAX_BYTES, "너무 큽니다"),
], ids=["NC 에서 만든 XML", "다른 루트", "선반", "DOCTYPE", "너무 큰 파일"])
def test_refused_with_one_line(data, words):
    """규격 오류 수십 줄 대신 까닭 한 줄만 알린다."""
    error = problems(data)
    assert words in error.summary and error.problems == []


def test_broken_xml_names_the_line():
    (problem,) = problems(SAMPLE.replace(b"</features>", b"</feature>")).problems
    assert re.match(r"\d+행: ", problem)


def _twice(path):
    def change(root):
        element = root.find(path)
        element.addnext(copy.deepcopy(element))
    return change


def _extra(path, tag, value="1"):
    return lambda root: etree.SubElement(root.find(path), tag).__setattr__("text", value)


def _swap_reference(root):
    reference = root.find(f"{OPERATION}/tool_reference")
    reference[:] = reversed(reference)


def _other_tool(root):
    root.find(f"{OPERATION}/tool_reference/endmill").tag = "grooving_tool"


FEED = f"{OPERATION}/technology/feed_rate"


@pytest.mark.parametrize("change, words", [
    (_twice("work_plans/work_plan"), "<work_plan> 은 파일 하나에 하나만"),
    ((FEED, "710,0"), "feed_rate: '710,0' 은 숫자가 아닙니다"),
    ((FEED, ""), "feed_rate: 비어 있습니다. 모르는 값이면 태그를 지우세요"),
    ((FEED, "-3"), "feed_rate: 0 이상이어야 합니다 (지금 '-3')"),
    (("workpiece/its_boundary_geometry/x", "0"), "x: 0 보다 커야 합니다 (지금 '0')"),
    ((f"{OPERATION}/its_machining_strategy/overlap", "1.5"), "overlap: 1 이하여야 합니다"),
    ((f"{STEP}/order", "1.5"), "order: '1.5' 은 정수가 아닙니다"),
    ((f"{OPERATION}/machine_functions/coolant", "yes"), "coolant: 'yes' 은 쓸 수 없습니다. true 또는 false"),
    (("features/slot/ends", "open"), "ends: 'open' 은 쓸 수 없습니다. through"),
    ((f"{STEP}/its_toolpath/its_list/toolpath/stage", "ROUGH"), "stage: rough, finish 가운데 하나여야 합니다 (지금 'ROUGH')"),
    ((f"{STEP}/step_name", "가" * 101), "step_name: 100자까지 적을 수 있습니다"),
    ((f"{STEP}/operation_ref", "OP99"), "operation_ref 의 'OP99' 이 <operations> 에 없습니다"),
    ((f"{STEP}/feature_refs/str", "F_none"), "feature_refs 의 'F_none' 이 <features> 에 없습니다"),
    ((f"{STEP}/its_id", "WS02"), "its_id 가 'WS02' 인 working_step 이 둘 이상입니다"),
    ((f"{STEP}/order", "2"), "order 가 2 인 working_step 이 둘 이상입니다"),
    (("features/slot/feature_no", "2"), "feature_no 가 2 인 형상이 둘 이상입니다"),
    (remove("features/slot[1]/width"), "<slot> 안에 꼭 적어야 하는 태그가 없습니다: width"),
    (remove("workpiece"), "<step_nc_plan> 안에 꼭 적어야 하는 태그가 없습니다: workpiece"),
    (_twice("features/slot/width"), "<slot> 안에 <width> 을 두 번 적었습니다"),
    (_extra("features/slot", "corner"), "<corner> 은 <slot> 안에 적을 수 없는 태그입니다"),
    (_extra("features", "groove"), "<groove> 은 <features> 안에 적을 수 없는 태그입니다"),
    (_extra(f"{OPERATION}/tool_reference/endmill/geometry", "point_angle", "118"), "<point_angle> 은 <geometry> 안에"),
    (_swap_reference, "<tool_reference> 안은 its_id, tool_num, offset_num, 공구 태그 순서로만"),
    (_other_tool, "<grooving_tool> 은 밀링 공정계획의 공구로 적을 수 없습니다"),
    (attribute(f"{OPERATION}/its_machining_strategy", "type", "zigzag"), "type 속성: unidirectional, bidirectional"),
    (attribute(".", "schema_version", "2.0"), "schema_version 속성: '1.0' 이어야 합니다 (지금 '2.0')"),
    (lambda root: root.attrib.pop("process_type"), "<step_nc_plan> 에 process_type 속성이 없습니다"),
    (attribute("features/slot", "color", "red"), "<slot> 에 적을 수 없는 속성입니다: color"),
    # XSD 1.0 이 보지 못하는 규칙
    (lambda root: setattr(root.findall(f"{STEP}/order")[1], "text", "3"), "order 는 1부터 빠짐없이 이어져야 합니다 (지금 1, 3)"),
    ((f"{OPERATION}/tool_reference/tool_num", "7"), "tool_num 은 7 인데 공구의 tool_code 는 T06 입니다"),
    (attribute(f"{STEP}/nc_reference", "line_start", "99"), "<nc_reference> 의 line_start(99)이 line_end(14)보다 큽니다"),
    (attribute("features/slot/x_range", "min", "50"), "<x_range> 의 min(50)이 max(40.0)보다 큽니다"),
    (attribute("features/slot/y_range", "max", "-1"), "<y_range> 의 min(0.0)이 max(-1)보다 큽니다"),
])
def test_what_is_wrong_and_where(change, words):
    error = problems(changed(change))
    assert "규격에 맞지 않습니다" in error.summary
    assert any(words in problem for problem in error.problems), error.problems
    assert len(error.problems) == 1                                                          # 딸려 나온 오류로 덮지 않는다


def test_problems_point_at_the_line_of_the_file():
    lines = SAMPLE.decode("utf-8").split("\n")
    number = next(i for i, line in enumerate(lines) if "<feed_rate>710.0</feed_rate>" in line)
    lines[number] = lines[number].replace("710.0", "710 mm")
    (problem,) = problems("\n".join(lines).encode("utf-8")).problems
    assert problem.startswith(f"{number + 1}행 feed_rate: ")


def test_broken_feature_does_not_blame_its_references():
    """형상의 이름이 틀리면 그 형상을 가리키는 참조도 끊긴다. 원인만 알린다."""
    (problem,) = problems(changed(("features/slot/its_id", "x" * 51))).problems
    assert problem.endswith("행 its_id: 50자까지 적을 수 있습니다 (지금 '" + "x" * 51 + "')")
    (duplicate, missing) = problems(changed(("features/slot/its_id", "F_slot_2"))).problems
    assert "'F_slot_2' 인 형상이 둘 이상" in duplicate and "'F_slot_1' 이 <features> 에 없습니다" in missing
    found = problems(changed(("features/slot/its_id", "F_slot_2"), (FEED, "x"))).problems
    assert len(found) == 2 and any("둘 이상" in p for p in found) and any("feed_rate" in p for p in found)


def test_every_kind_of_wrong_value_is_explained_in_korean():
    """규격의 값 자리마다 틀린 값을 하나씩 넣어 본다. 검사기의 영어 문장이 그대로 나가지 않는다."""
    english, checked = re.compile(r"[A-Za-z]+ (?:is|not|the|of|has|value|must|constraint)\b"), 0
    source = etree.parse(EVERY_FIELD, safe_xml_parser()).getroot()
    del source.attrib["generated_from"]
    places = [(e, None) for e in source.iter(etree.Element) if len(e) == 0 and (e.text or "").strip()] + \
             [(e, a) for e in source.iter(etree.Element) for a in e.attrib]
    for element, name in places:
        key = name or element.tag
        parent = element.tag if name else element.getparent().tag
        bad = VALUES.get(f"{parent}/{key}", VALUES.get(key, ((), ("", "x"))))[1]
        keep = element.get(name) if name else element.text
        for value in bad:
            if value in ("None", "[]") and not name or key in ("process_type", "generated_from"):
                continue                                                                    # 따로 다루는 값이다
            element.set(name, value) if name else setattr(element, "text", value)
            found = problems(etree.tostring(source)).problems
            assert found and not any(english.search(p) for p in found), found
            assert any(key in p or "이어져야" in p or "없습니다" in p for p in found), (key, value, found)
            checked += 1
        element.set(name, keep) if name else setattr(element, "text", keep)
    assert checked > 500


def test_required_tags_are_the_same_as_in_the_schema():
    """안내에 쓰는 '꼭 적어야 하는 태그' 표가 규격과 어긋나지 않게 한다 (원호는 XSD 의 문장을 쓴다)."""
    assert {tag: " ".join(children) for tag, children in sp.REQUIRED_CHILDREN.items()} == \
        {tag: names for tag, names in REQUIRED_CHILDREN.items() if tag != "circular_move"}
    assert set(sp.OPERATIONS) | set(sp.FEATURES) < set(REQUIRED_CHILDREN)


def test_an_arc_without_its_rotation():
    data = changed(_moves([LEAD, ("circular_move", "contact", (1.0, 0.0, -1.0), {"radius": 5.0})]))
    assert problems(data).problems[0].endswith("<circular_move> 안에 꼭 적어야 하는 태그가 없습니다: rotation")


def test_many_problems_are_cut_short():
    def change(root):
        for element in root.iter("x", "y", "z"):
            element.text = "?"
    found = problems(changed(change)).problems
    assert len(found) == sp.MAX_PROBLEMS + 1 and re.fullmatch(r"외 \d+건", found[-1])


# ---------------------------------------------------------------------------
# "None" · "[]" (외부 공정계획 프로그램이 모르는 값을 적는 방법)
# ---------------------------------------------------------------------------
def test_none_written_as_text_counts_as_missing():
    corner = f"{OPERATION}/tool_reference/endmill/geometry/corner_radius"
    data = changed((f"{STEP}/note", " None "), ("workpiece/global_tolerance", "None"), (corner, "'None'"),
                   (f"{STEP}/setup/clamp_note", "[]"))
    plan = sp.read_plan(data)
    assert (plan.steps[0]["plan_note"], plan.global_tolerance, plan.steps[0]["setup_info"]["clamp_note"]) == (None,) * 3
    assert "corner_radius" not in plan.steps[0]["planned_tool_spec"]
    assert plan.warnings == ["값이 None 이나 [] 로 적힌 태그 4개는 적지 않은 것으로 봤습니다"]
    assert plan.raw == data and plan.plan_xml_hash == canonical_sha256(data)[:16]            # 원문과 신원은 고치기 전의 것


def test_a_required_none_is_still_an_error():
    error = problems(changed(("features/slot/width", "None")))
    assert "없습니다: width" in error.problems[0] and "태그 1개는 적지 않은 것으로" in error.problems[1]
    assert error.summary.startswith("1곳")


def test_only_those_two_words_are_dropped():
    for value in ("NaN", "INF", "-INF"):                                                     # XSD 의 실수 형식에는 있는 값이다
        assert f"'{value}' 은 숫자가 아닙니다" in problems(changed((FEED, value))).problems[0]
    assert "none" in problems(changed((FEED, "none"))).problems[0]
    assert sp.read_plan(changed((f"{STEP}/note", "None of these"))).steps[0]["plan_note"] == "None of these"


# ---------------------------------------------------------------------------
# DB 에 넣기: 수집기와 임시 폴더
# ---------------------------------------------------------------------------
STOCK_VALUES = (121.0, 101.0, 28.0, "corner")
FOLDER = "Synth/Part/1"
PLAN_NAME = "plan.xml"


def synth_plan(feed=711.0, program="O1234", part="Part", edit=None):
    """NC_TEXT(O1234)와 같은 가공의 계획. 이송만 NC(710)와 달라, NC 가 계획을 덮어쓰면 드러난다."""
    steps = parse_nc_cutting_conditions(NC_TEXT, tools={6: {"diameter": 12.0}}, stock=STOCK)
    root = sp.plan_from_steps(steps, {"project_code": "Synth", "part_name": part, "material_code": "AL6061",
                                      "material_standard": "KS_D6701", "stock_x": 121.0, "stock_y": 101.0,
                                      "stock_z": 28.0, "stock_origin": "corner"}, program)
    del root.attrib["generated_from"]
    for element in root.iter("feed_rate"):
        element.text = repr(feed)
    if edit is not None:
        edit(root)
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, pretty_print=True)


class Shop:
    """감시 폴더 · 보관소 · DB 한 벌."""

    def __init__(self, tmp_path):
        self.raw, self.vault = tmp_path / "machining_raw_data", tmp_path / "vault"
        self.processed = tmp_path / "processed"
        for folder in (self.raw, self.vault, self.processed):
            folder.mkdir()
        self.new_database()

    def new_database(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        event.listen(self.engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        with self.engine.begin() as conn:
            # 'ON UPDATE CURRENT_TIMESTAMP' 는 MySQL 문법이라 뺀다
            conn.exec_driver_sql(str(CreateTable(Tool.__table__).compile(self.engine))
                                 .replace(" ON UPDATE CURRENT_TIMESTAMP", ""))
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)     # 운영과 같은 설정
        self.add_tool()
        self.handler = None

    def add_tool(self):
        """공구 마스터에 T06(Ø12, 3날) 하나를 넣는다."""
        row = {"tool_code": "T06", "manufacturer": "WIDIN", "hand_of_cut": "RIGHT", "iso14649_class": "ENDMILL",
               "cutter_diameter": 12, "number_of_teeth": 3, "stock_count": 1}
        with self.engine.begin() as conn:
            conn.execute(Tool.__table__.insert().values(**row, **tool_xml.spec_xml_columns(row)))

    def complete_the_tool(self):
        """T06 에 표준(ISO 14649-111)이 꼭 요구하는 값을 채운다 (시험용 값: 게이지 길이 120.5, 날장 30)."""
        with self.engine.begin() as conn:
            row = dict(conn.execute(Tool.__table__.select().where(Tool.__table__.c.tool_code == "T06")).mappings().one())
            row |= {"gauge_length": 120.5, "cutting_edge_length": 30.0}
            row |= tool_xml.spec_xml_columns(row, extensions_from=row["spec_xml"])
            conn.execute(Tool.__table__.update().where(Tool.__table__.c.tool_id == row["tool_id"]).values(**row))

    def ready_for_the_standard(self):
        """NC 를 표준 형식으로 적을 수 있게 공구의 모자란 값과 부품의 소재 크기를 채운다."""
        self.complete_the_tool()
        with self.Session() as db:
            for part in db.query(Part):
                job_manager.set_part_stock(db, part.project_code, part.part_name, *STOCK_VALUES)
                job_manager.resync_part_workingsteps(db, part)
            db.commit()

    def write(self, rel, data):
        path = self.raw.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, list):
            write_tdms(str(path), data)
        else:
            path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return str(path)

    def put(self, rel, data):
        """파일을 놓고 수집기에 넘긴다 (파일이 바뀌면 수집기는 처리했다는 표시를 지운다)."""
        path = self.write(rel, data)
        self.handler.processed_files.clear()
        self.handler.handle_file(path)
        return path

    def rescan(self):
        """수집기를 다시 켰을 때처럼 폴더 전체를 다시 넘긴다."""
        self.handler.processed_files.clear()
        for path in collector.files_at_startup(str(self.raw)):
            self.handler.handle_file(path)

    def daemon(self):
        """tdms_visualizer 데몬: 변환할 Job 이 없을 때까지. 변환 횟수를 돌려준다."""
        for conversions in itertools.count():
            assert conversions < 6, "재처리가 끝나지 않는다"
            with self.Session() as db:
                job = next((j for j in db.query(Job).join(JobFileArchive).filter(JobFileArchive.tdms_raw_path.isnot(None))
                            if tv._needs_processing(j)), None)
                if job is None:
                    return conversions
                parquet, _ = tv.process_tdms_file(job, db)
                assert parquet, "TDMS 변환 실패"
                get_or_create_job_archive(db, job.job_id).tdms_parquet_raw_path = parquet
                db.commit()

    # 보기 -----------------------------------------------------------------
    def plans(self):
        """Workplan 마다 (프로그램, nc_hash, 출처, Job 폴더들)."""
        with self.Session() as db:
            return sorted((w.program_code, w.nc_hash, w.plan_source, tuple(sorted(j.source_folder for j in w.jobs)))
                          for w in db.query(Workplan))

    def ids(self, source="STEPNC_XML"):
        with self.Session() as db:
            return [i for (i,) in db.query(Workplan.workplan_id).filter_by(plan_source=source).order_by(Workplan.workplan_id)]

    def steps(self, workplan_id):
        with self.Session() as db:
            return [{c: getattr(s, c) for c in (*sp.STEP_COLUMNS, "step_id", "tool_id")} for s in
                    db.query(Workingstep).filter_by(workplan_id=workplan_id).order_by(Workingstep.step_order)]

    def archive(self, workplan_id):
        with self.Session() as db:
            row = db.query(WorkplanFileArchive).filter_by(workplan_id=workplan_id).one()
            return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name != "workplan_id"}

    def part(self, name="Part"):
        with self.Session() as db:
            row = db.query(Part).filter_by(part_name=name).one()
            return {c.name: getattr(row, c.name) for c in row.__table__.columns}

    def job(self, folder=FOLDER):
        with self.Session() as db:
            row = db.query(Job).filter_by(source_folder=folder).one()
            return {c.name: getattr(row, c.name) for c in row.__table__.columns}

    def dump(self):
        """모든 표의 모든 값 (바뀐 것이 없는지 볼 때)."""
        with self.engine.connect() as conn:
            return {t.name: conn.execute(t.select()).fetchall() for t in Base.metadata.sorted_tables}


def make_shop(tmp_path, monkeypatch):
    shop = Shop(tmp_path)
    session = lambda: shop.Session()        # noqa: E731 — new_database 뒤에도 지금 DB 를 연다
    for module in (dbmod, tdms_parser, tv, xml_parser, clean_dummy_data, rs):
        monkeypatch.setattr(module, "SessionLocal", session)
    for module in (clean_dummy_data, schema_patch):
        monkeypatch.setattr(module, "ensure_schema", lambda verbose=True: [])                # MySQL 전용
    monkeypatch.setattr(rs, "BACKUP_DIR", str(tmp_path / "backups"))
    for module in (vault_manager, tv):
        monkeypatch.setattr(module, "RAW_DATA_ROOT", str(shop.raw))
    monkeypatch.setattr(vault_manager, "VAULT_ROOT", str(shop.vault))
    monkeypatch.setattr(tv, "PROCESSED_DIR", str(shop.processed))
    monkeypatch.setattr(collector, "get_config", lambda: {})
    monkeypatch.setattr(collector, "is_parser_enabled", lambda name: True)
    monkeypatch.setattr(collector.MachiningDataHandler, "wait_for_file_ready", lambda self, path: True)
    shop.handler = collector.MachiningDataHandler(watch_dir=str(shop.raw))
    return shop


@pytest.fixture
def shop(tmp_path, monkeypatch):
    return make_shop(tmp_path, monkeypatch)


PLANS = "Synth/Part/STEPNC_Plans"
PLAN = synth_plan()
REVISED = synth_plan(feed=999.0)
NC_MD5 = hashlib.md5(NC_TEXT.encode()).hexdigest()[:8]


def nc_hash(data):
    return "XML:" + canonical_sha256(data)[:16]


def test_sample_plan_into_an_empty_database(shop, capsys):
    """완료 기준: 예제 계획 → 부품(소재 121×101×28), Workplan, 워킹스텝 둘, 원문."""
    rel = "Alchemist/DB_Test/STEPNC_Plans/WP_O0911_TOP.xml"
    path = shop.put(rel, SAMPLE)
    assert shop.plans() == [("O0911", nc_hash(SAMPLE), "STEPNC_XML", ())]                    # Job 은 만들지 않는다
    part = shop.part("DB_Test")
    assert {k: v for k, v in part.items() if k != "part_code"} == {
        "part_name": "DB_Test", "project_code": "Alchemist", "material_code": "AL6061", "material_standard": "KS_D6701",
        "stock_x": 121.0, "stock_y": 101.0, "stock_z": 28.0, "stock_origin": "corner", "stock_shape": "block",
        "stock_geometry": None, "global_tolerance": 0.01}
    (plan_id,) = shop.ids()
    with shop.Session() as db:
        plan = db.query(Workplan).one()
        assert (plan.process_type, plan.plan_xml_hash, plan.setup_name, plan.setup_number, plan.plan_version) == \
            ("milling", canonical_sha256(SAMPLE)[:16], "SETUP_TOP", 1, "v1.0")
    steps = shop.steps(plan_id)
    assert [{k: s[k] for k in sp.STEP_COLUMNS} for s in steps] == sp.read_plan(SAMPLE).steps
    assert [s["tool_id"] for s in steps] == [1, 1]
    assert shop.archive(plan_id) == {"nc_raw_path": None, "nc_file_content": None, "nc_file_sha256": None,
                                     "stepnc_xml_raw_path": rel, "stepnc_xml_content": SAMPLE,
                                     "stepnc_xml_sha256": sha256_bytes(SAMPLE)}
    assert os.path.exists(path) and shop.vault.joinpath(*rel.split("/")).read_bytes() == SAMPLE   # 옮기지 않고, 보관한다
    assert "새 공정계획으로 등록했습니다" in capsys.readouterr().out


def test_unknown_values_are_stored_as_null(shop):
    """JSON 칸에 'null' 이라는 값이 들어가면 화면과 SQL 이 '있음' 으로 본다."""
    shop.put(f"{PLANS}/a.xml", synth_plan(edit=lambda root: [remove(f"{STEP}/{t}")(root) for t in
                                                             ("its_toolpath", "start_position", "end_position")]))
    with shop.engine.connect() as conn:
        columns = ("toolpaths", "start_position", "end_position", "setup_info")
        assert set(conn.execute(text(f"SELECT {', '.join(columns)} FROM workingstep")).one()) == {None}


def test_tools_come_only_from_the_master(shop):
    """계획에 처음 보는 공구가 나와도 공구 마스터는 그대로다. 번호가 같은 장착 공구만 잇는다."""
    before = shop.dump()["tool"]
    def other_tool(root):
        root.findall(f"{OPERATION}/tool_reference/tool_num")[1].text = "17"
    rel = "Alchemist/DB_Test/STEPNC_Plans/a.xml"
    shop.put(rel, changed(other_tool))
    assert shop.dump()["tool"] == before
    assert [(s["tool_number"], s["xml_tool_code"], s["tool_id"]) for s in shop.steps(shop.ids()[0])] == \
        [(6, "T06", 1), (17, "T17", None)]
    shop.put("Alchemist/DB_Test/STEPNC_Plans/b.xml", changed(remove(f"{OPERATION}/tool_reference/tool_num")))
    assert [(s["tool_number"], s["xml_tool_code"], s["tool_id"]) for s in shop.steps(shop.ids()[1])][0] == (0, None, None)


def test_planned_tool_is_compared_with_the_mounted_one(shop):
    folder = "Alchemist/DB_Test/1"
    shop.put(f"{folder}/XML/{PLAN_NAME}", SAMPLE)
    job_id = shop.job(folder)["job_id"]
    for teeth, same in ((3, True), (4, False)):                                              # 계획에는 3날로 적혀 있다
        with shop.engine.begin() as conn:
            conn.execute(text("UPDATE tool SET number_of_teeth = :n"), {"n": teeth})
            (row,) = tool_assignment.job_tool_rows(conn, job_id)
        assert (row["tool_number"], row["steps"], row["basis"], row["in_master"]) == (6, 2, "자동", True)
        assert row["matches_plan"] is same and bool(row["plan_mismatch_reason"]) is not same


def test_a_wrong_file_changes_nothing(shop, capsys):
    """완료 기준: 거부한 파일은 DB 변경 0건이고 원인을 한 줄로 알린다. Job 도 만들지 않는다."""
    shop.put(f"{PLANS}/good.xml", PLAN)
    before = shop.dump()
    capsys.readouterr()
    second_plan = changed(_twice("work_plans/work_plan"))
    for data, words in ((second_plan, "파일 하나에 하나만"), (changed(attribute(".", "generated_from", "NC")), "generated_from"),
                        (changed(_renamed("TOOLPATH_RIGHT")), "받는 형식의 공정계획이 아닙니다"), (b"<step_nc_plan>", "문법이 틀렸"),
                        (changed((FEED, "x")), "숫자가 아닙니다")):
        for rel in (f"{PLANS}/bad.xml", "Synth/Part/7/XML/bad.xml", "Synth/New/STEPNC_Plans/bad.xml"):
            shop.put(rel, data)
            out = capsys.readouterr().out
            assert words in out and "Traceback" not in out, out
            assert len([line for line in out.splitlines() if "[오류]" in line]) == 1
            assert shop.dump() == before
    assert not (shop.vault / "Synth" / "New").exists()


def test_a_failure_while_saving_rolls_back(shop, monkeypatch, capsys):
    before = shop.dump()
    monkeypatch.setattr(sp, "_fill_part", lambda *a: (_ for _ in ()).throw(RuntimeError("중간에 끊김")))
    shop.put(f"{PLANS}/a.xml", PLAN)
    assert "저장하지 못했습니다: 중간에 끊김" in capsys.readouterr().out
    assert shop.dump() == before and not (shop.vault / "Synth").exists()


@pytest.mark.parametrize("rel", [f"{PLANS}/a.xml", f"{FOLDER}/XML/a.xml"], ids=["부품 폴더", "Job 폴더"])
def test_the_same_plan_stored_by_someone_else_meanwhile(shop, monkeypatch, capsys, rel):
    """대시보드와 수집기가 같은 파일을 동시에 넣으면 늦은 쪽이 유일 키에 걸린다. 오류로 끝내지 않고 먼저 들어간 것을 쓴다."""
    real, raced = sp._write_plan, []
    def race(db, workplan, plan):
        if not raced:
            raced.append(1)
            db.rollback()                                                                    # 늦은 쪽은 아직 아무것도 적지 않았다
            assert sp.load_plan(shop.write(f"{PLANS}/other.xml", PLAN), project_code="Synth", part_name="Part").outcome == "created"
            raise IntegrityError("INSERT", {}, Exception("Duplicate entry"))
        real(db, workplan, plan)
    monkeypatch.setattr(sp, "_write_plan", race)
    shop.put(rel, PLAN)
    assert "이미 등록된 공정계획입니다" in capsys.readouterr().out and len(shop.ids()) == 1
    assert shop.plans()[0][3] == ((FOLDER,) if "XML" in rel else ())


def test_tool_master_in_a_job_folder_is_not_applied(shop, capsys):
    before = shop.dump()
    with open(os.path.join(os.path.dirname(PLAN_SAMPLE), "tool_catalog_milling_sample.xml"), "rb") as f:
        catalog = f.read()
    for data in (catalog, b'<endmill schema_version="1.0" domain="MILLING"/>'):
        shop.put("Synth/Part/1/XML/tools.xml", data)
        assert "공구 XML 이라 반영하지 않습니다" in capsys.readouterr().out
    assert shop.dump() == before


def test_folder_decides_the_part(shop, capsys):
    """폴더의 부품 이름이 먼저다. 이미 등록된 부품이면 그때 쓴 표기를 따른다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put("synth/PART/STEPNC_Plans/b.xml", synth_plan(feed=5.0, part="Other"))
    out = capsys.readouterr().out
    assert "XML 의 부품은 Other 인데 폴더의 부품은 PART" in out
    with shop.Session() as db:
        assert db.query(Workplan).filter(Workplan.part_code == shop.part()["part_code"]).count() >= 1


def test_load_plan_without_a_folder_uses_the_names_in_the_file(shop, tmp_path):
    path = tmp_path / "loose.xml"
    path.write_bytes(SAMPLE)
    result = sp.load_plan(str(path))
    assert (result.outcome, result.job_id, result.bound) == ("created", None, False)
    assert shop.part("DB_Test")["project_code"] == "Alchemist"


# ---------------------------------------------------------------------------
# 신원과 수정본
# ---------------------------------------------------------------------------
def pretty(data):
    root = etree.fromstring(data, safe_xml_parser(remove_blank_text=True))
    return etree.tostring(root, encoding="utf-16", xml_declaration=True)


def test_same_content_is_the_same_plan(shop, capsys):
    shop.put(f"{PLANS}/a.xml", PLAN)
    (plan_id,), steps, archive = shop.ids(), shop.steps(shop.ids()[0]), shop.archive(shop.ids()[0])
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/a.xml", pretty(PLAN))                                                 # 보기만 다른 파일
    shop.put(f"{PLANS}/copy.xml", pretty(PLAN))
    shop.rescan()
    assert shop.ids() == [plan_id] and shop.steps(plan_id) == steps and shop.archive(plan_id) == archive
    assert "이미 등록된 공정계획입니다" in capsys.readouterr().out


def test_things_to_check_are_told_only_once(shop, capsys):
    """수집기는 켜질 때마다 모든 파일을 다시 읽는다. 이미 알린 것을 매번 적지 않는다."""
    for rel in (f"{PLANS}/a.xml", f"{FOLDER}/XML/b.xml"):
        told = []
        for _ in range(2):
            shop.put(rel, synth_plan(part=f"Other_{rel[-5]}"))
            told.append(f"XML 의 부품은 Other_{rel[-5]} 인데 폴더의 부품은 Part 입니다" in capsys.readouterr().out)
        assert told == [True, False]


def test_a_revised_plan_nobody_ran_is_replaced_in_place(shop, capsys):
    shop.put(f"{PLANS}/a.xml", PLAN)
    (plan_id,) = shop.ids()
    fewer = synth_plan(feed=999.0, program="O7777")
    shop.put(f"{PLANS}/a.xml", fewer)
    assert shop.plans() == [("O7777", nc_hash(fewer), "STEPNC_XML", ())] and shop.ids() == [plan_id]
    assert [s["feed_rate"] for s in shop.steps(plan_id)] == [999.0] * len(sp.read_plan(fewer).steps)
    assert shop.archive(plan_id)["stepnc_xml_content"] == fewer
    assert shop.archive(plan_id)["stepnc_xml_sha256"] == sha256_bytes(fewer)
    assert "수정본으로 바꿨습니다" in capsys.readouterr().out


def test_a_revised_plan_that_was_run_becomes_a_new_one(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{FOLDER}/XML/{PLAN_NAME}", PLAN)
    (old_id,) = shop.ids()
    steps = shop.steps(old_id)
    assert shop.archive(old_id)["stepnc_xml_raw_path"] == f"{PLANS}/a.xml"
    shop.put(f"{PLANS}/a.xml", REVISED)
    (kept, new_id) = shop.ids()
    assert kept == old_id and shop.steps(old_id) == steps and shop.job()["workplan_id"] == old_id
    assert shop.archive(old_id)["stepnc_xml_raw_path"] == f"{FOLDER}/XML/{PLAN_NAME}"          # 이제 이 파일이 그 내용이다
    assert shop.archive(old_id)["stepnc_xml_content"] == PLAN
    assert shop.archive(new_id)["stepnc_xml_raw_path"] == f"{PLANS}/a.xml"
    shop.rescan()
    assert shop.ids() == [old_id, new_id] and shop.steps(old_id) == steps


def test_the_old_path_may_only_be_in_the_vault(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    copy_ = shop.put(f"{FOLDER}/XML/{PLAN_NAME}", PLAN)
    os.remove(copy_)
    shop.put(f"{PLANS}/a.xml", REVISED)
    assert shop.archive(shop.ids()[0])["stepnc_xml_raw_path"] == f"{FOLDER}/XML/{PLAN_NAME}"
    shutil.rmtree(shop.vault / "Synth" / "Part" / "1")
    shop.put(f"{PLANS}/b.xml", PLAN)                                                          # 부품 폴더에 다시 놓았다
    assert shop.archive(shop.ids()[0])["stepnc_xml_raw_path"] == f"{PLANS}/b.xml"
    shop.put(f"{PLANS}/b.xml", synth_plan(feed=5.0))
    assert shop.archive(shop.ids()[0])["stepnc_xml_raw_path"] is None                        # 어디에도 없으면 비운다
    assert shop.archive(shop.ids()[0])["stepnc_xml_content"] == PLAN


def test_a_plan_kept_under_another_name_is_not_replaced(shop):
    """같은 계획이 다른 파일로도 있으면 그 파일의 계획으로 남는다. 다시 켜도 늘지 않는다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/b.xml", PLAN)
    (old_id,) = shop.ids()
    shop.put(f"{PLANS}/a.xml", REVISED)
    assert len(shop.ids()) == 2 and shop.archive(old_id)["stepnc_xml_raw_path"] == f"{PLANS}/b.xml"
    shop.rescan()
    assert len(shop.ids()) == 2


def test_revising_into_a_plan_that_exists(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/b.xml", REVISED)
    keep = shop.ids()[1]
    shop.put(f"{PLANS}/a.xml", REVISED)
    assert shop.ids() == [keep] and shop.plans() == [("O1234", nc_hash(REVISED), "STEPNC_XML", ())]


def test_a_renamed_file_keeps_its_plan(shop):
    path = shop.put(f"{PLANS}/a.xml", PLAN)
    (plan_id,) = shop.ids()
    os.remove(path)
    shop.put(f"{PLANS}/b.xml", PLAN)
    assert shop.ids() == [plan_id] and shop.archive(plan_id)["stepnc_xml_raw_path"] == f"{PLANS}/b.xml"
    shop.put(f"{PLANS}/b.xml", REVISED)
    assert shop.ids() == [plan_id]                                                           # 아직 돌리지 않았으니 제자리 교체


def test_replacing_a_plan_forgets_the_nc_of_the_old_one(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{FOLDER}/XML/{PLAN_NAME}", PLAN)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    (plan_id,) = shop.ids()
    assert shop.archive(plan_id)["nc_file_sha256"]
    with shop.Session() as db:
        db.delete(db.query(Job).one())                                                        # 가공 기록을 지웠다
        db.commit()
    assert shop.ids() == [plan_id]                                                           # 계획은 남는다
    shop.put(f"{PLANS}/a.xml", REVISED)
    archive = shop.archive(plan_id)
    assert (archive["nc_raw_path"], archive["nc_file_content"], archive["nc_file_sha256"]) == (None, None, None)


# ---------------------------------------------------------------------------
# Job 과의 연결: 파일이 오는 순서
# ---------------------------------------------------------------------------
JOB_FILES = {"plan": (f"{FOLDER}/XML/{PLAN_NAME}", PLAN), "nc": (f"{FOLDER}/NC/O1234.nc", NC_TEXT),
             "tdms": (f"{FOLDER}/TDMS/{TDMS_NAME}", build_rows()[0]),
             "workmodel": (f"{FOLDER}/XML/metadata.xml", XML_LATE)}


def final_state(shop):
    """순서와 상관없이 같아야 하는 것 전부. 번호(id)는 넣은 순서대로 매겨지므로 뺀다."""
    skip = {"job_id", "workplan_id", "part_code", "step_id"}
    values = lambda row: {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in skip}   # noqa: E731
    with shop.Session() as db:
        job = db.query(Job).filter_by(source_folder=FOLDER).one()
        state = {"job": values(job), "machine_log": job.machine_log and {
            k: v for k, v in values(job.machine_log).items() if k != "log_id"}, "job_files": values(job.file_archive)}
        # 공정계획이 없어도 순서를 타는 값: 장비 XML 이 늦으면 채우지 않는 is_error, 판별할 때 본 힌트의 기록
        del state["job"]["is_error"]
        window = state["job"]["machining_window"] = dict(state["job"]["machining_window"] or {})
        for key in ("hint_start", "hint_end"):
            window.pop(key, None)
        window["notes"] = [n for n in window.get("notes") or [] if not n.startswith("XML 기준 시작/종료와의 차이")]
        state["plans"] = sorted(({**values(w), "jobs": sorted(j.source_folder for j in w.jobs),
                                  "archive": values(w.file_archive) if w.file_archive else None,
                                  "steps": [values(s) for s in sorted(w.workingsteps, key=lambda s: s.step_order)]}
                                 for w in job.workplan.part.workplans), key=lambda p: p["nc_hash"])
        state["part"] = values(job.workplan.part)
        state["follows"] = job.workplan.nc_hash
        state["env"] = job.env_memo is not None
        return state


def ingest(shop, order, daemon_between=True):
    for name in order:
        shop.put(*JOB_FILES[name])
        if daemon_between:
            shop.daemon()
    shop.daemon()


@pytest.fixture(scope="module")
def expected(tmp_path_factory):
    """계획 → NC → TDMS → 장비 XML 순서로 넣은 결과."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        shop = make_shop(tmp_path_factory.mktemp("expected"), monkeypatch)
        ingest(shop, ("plan", "nc", "tdms", "workmodel"))
        return final_state(shop)


def test_expected_state_follows_the_plan(expected):
    """아래 순서 시험의 기준이 되는 상태가 옳은지."""
    (plan,) = expected["plans"]
    assert (plan["program_code"], plan["nc_hash"], plan["plan_source"], plan["jobs"]) == \
        ("O1234", nc_hash(PLAN), "STEPNC_XML", [FOLDER])
    assert {s["feed_rate"] for s in plan["steps"]} == {711.0}                                # NC 는 710
    assert plan["archive"]["nc_file_content"] == NC_TEXT.encode() and plan["archive"]["stepnc_xml_content"] == PLAN
    assert plan["archive"]["nc_raw_path"] == f"{FOLDER}/NC/O1234.nc"
    job = expected["job"]
    assert (job["summary_source"], job["machine_ip"], job["tool_conditions"][0]["used_count"]) == ("TDMS", "10.0.0.5", 12)
    window = job["machining_window"]
    assert (window["method"], window["program_name"], window["plan_program"], window["program_mismatch"]) == \
        ("nc_block", "O1234.nc", "O1234", False)
    assert window["nc_sha256"] == sha256_bytes(NC_TEXT.encode())
    assert expected["job_files"]["xml_file_content"] == XML_LATE.encode()                    # 장비 XML 자리에 계획이 들어가지 않는다
    assert (expected["part"]["material_code"], expected["part"]["stock_x"]) == ("AL6061", 121.0)


def _comparable(state):
    state = copy.deepcopy(state)
    state["job_files"].pop("tdms_parquet_raw_path")                                          # 임시 폴더의 절대 경로
    return state


@pytest.mark.parametrize("order", list(itertools.permutations(JOB_FILES)), ids="-".join)
def test_order_of_arrival_does_not_matter(order, shop, expected):
    """완료 기준: 네 파일을 어떤 순서로 넣어도 연결 · Workplan 수 · 워킹스텝 · 원문 · 가공 요약이 같다."""
    ingest(shop, order)
    assert _comparable(final_state(shop)) == _comparable(expected)


@pytest.mark.parametrize("order", [("tdms", "nc", "workmodel", "plan"), ("nc", "plan", "tdms", "workmodel")], ids="-".join)
def test_converting_only_at_the_end_gives_the_same(order, shop, expected):
    ingest(shop, order, daemon_between=False)
    assert _comparable(final_state(shop)) == _comparable(expected)


@pytest.mark.parametrize("order", [("plan", "nc", "tdms", "workmodel"), ("workmodel", "tdms", "nc", "plan"),
                                   ("nc", "plan", "workmodel", "tdms"), ("tdms", "plan", "nc", "workmodel")], ids="-".join)
def test_an_nc_workplan_of_the_same_program_stays(order, shop, expected):
    """완료 기준(운영 DB 와 같은 조건): 같은 부품 · 같은 프로그램의 NC Workplan 과 그 Job 은 그대로다."""
    other = "Synth/Part/9"
    shop.put("Etc/Etc/1/NC/O7.nc", NC_TEXT.replace("O1234", "O0007"))                        # Job 번호와 폴더 번호가 겹치지 않게 한다
    shop.put(f"{other}/NC/O1234.nc", NC_TEXT)
    shop.put(f"{other}/TDMS/{TDMS_NAME}", build_rows()[0])
    shop.daemon()
    with shop.Session() as db:
        job_manager.set_part_stock(db, "Synth", "Part", *STOCK_VALUES)
        job_manager.resync_part_workingsteps(db, db.query(Part).filter_by(part_name="Part").one())
        db.commit()
    (_etc, nc_id) = shop.ids("NC")
    def seen():
        archive = shop.archive(nc_id)
        assert archive.pop("nc_raw_path") in (JOB_FILES["nc"][0], f"{other}/NC/O1234.nc")     # 내용이 같은 두 파일 가운데 나중 것
        return shop.steps(nc_id), archive, shop.job(other)
    before = seen()
    ingest(shop, order)
    assert shop.plans()[1:] == [("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,)), ("O1234.nc", NC_MD5, "NC", (other,))]
    assert seen() == before
    state = _comparable(final_state(shop))
    state["plans"] = [p for p in state["plans"] if p["plan_source"] == "STEPNC_XML"]
    assert state == _comparable(expected)


def test_a_registered_plan_is_reused_by_a_job(shop, expected):
    """미리 넣어 둔 계획의 사본을 Job 폴더에 두면 그 계획에 연결된다."""
    shop.put(f"{PLANS}/a.xml", pretty(PLAN))
    (plan_id,) = shop.ids()
    ingest(shop, ("nc", "tdms", "plan", "workmodel"))
    assert shop.ids() == [plan_id] and shop.ids("NC") == [] and shop.job()["workplan_id"] == plan_id
    state = _comparable(final_state(shop))
    assert state["job"] == _comparable(expected)["job"]
    assert state["plans"][0]["archive"]["stepnc_xml_raw_path"] == f"{PLANS}/a.xml"


def test_restoring_from_the_vault_gives_the_same_state(shop):
    """보관소에서 원본을 되돌려 새 DB 에 다시 수집해도 계획 · 연결이 같다."""
    shop.put(f"{PLANS}/other.xml", synth_plan(feed=5.0, program="O5555"))
    shop.put(f"{PLANS}/a.xml", PLAN)
    ingest(shop, ("nc", "tdms", "plan", "workmodel"))
    before = _comparable(final_state(shop))
    shutil.rmtree(shop.raw)
    shutil.copytree(shop.vault, shop.raw)
    shop.new_database()
    shop.handler = collector.MachiningDataHandler(watch_dir=str(shop.raw))
    shop.rescan()
    shop.daemon()
    assert _comparable(final_state(shop)) == before and len(shop.ids()) == 2


def test_an_old_workplan_loaded_in_memory_does_not_take_the_job_with_it(shop):
    """옛 Workplan 의 Job 목록이 세션에 남아 있을 때 그 Workplan 을 지우면 옮긴 Job 까지 지워질 수 있다."""
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.Session() as db:
        job, plan = db.query(Job).one(), db.query(Workplan).filter_by(plan_source="STEPNC_XML").one()
        assert [j.job_id for j in job.workplan.jobs] == [job.job_id] and plan.jobs == []       # 관계를 미리 읽어 둔다
        assert job_manager.bind_job_to_stepnc_plan(db, job, plan) is True
        assert job_manager.bind_job_to_stepnc_plan(db, job, plan) is False
        assert [j.job_id for j in plan.jobs] == [job.job_id] and job.workplan is plan
        db.commit()
    assert shop.plans() == [("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,))]


def test_two_plans_in_one_job_folder(shop, capsys):
    """먼저 연결된 계획을 두고, 나중 것은 등록만 한다. 다시 켜도 바뀌지 않는다."""
    shop.put(f"{FOLDER}/XML/z.xml", PLAN)
    shop.put(f"{FOLDER}/XML/a.xml", REVISED)
    assert "공정계획이 이미 있습니다" in capsys.readouterr().out
    plans = [("O1234", h, "STEPNC_XML", jobs) for h, jobs in sorted([(nc_hash(PLAN), (FOLDER,)), (nc_hash(REVISED), ())])]
    assert shop.plans() == plans
    shop.rescan()
    assert shop.plans() == plans


def test_replacing_the_plan_in_a_job_folder_moves_the_job(shop):
    """Job 폴더의 계획 파일이 연결의 근거다. 그 파일을 다른 계획으로 바꾸면 연결도 바뀐다."""
    shop.put(*JOB_FILES["plan"])
    shop.put(*JOB_FILES["nc"])
    (old_id,) = shop.ids()
    shop.put(JOB_FILES["plan"][0], REVISED)
    new_id = shop.ids()[1]
    assert shop.job()["workplan_id"] == new_id and shop.ids()[0] == old_id                     # 예전 계획도 지우지 않는다
    assert shop.archive(new_id)["nc_file_content"] == NC_TEXT.encode()
    assert shop.archive(old_id)["stepnc_xml_raw_path"] is None


def test_plan_of_another_program_is_flagged(shop, capsys):
    """계획의 프로그램 이름은 바꾸지 않고, 실제로 깎은 프로그램과 다르다는 표시만 남긴다."""
    other = synth_plan(program="O5678")
    for order in (("plan", "nc", "tdms"), ("tdms", "nc", "plan")):
        shop.new_database()
        shutil.rmtree(shop.raw)
        shop.raw.mkdir()
        shop.handler = collector.MachiningDataHandler(watch_dir=str(shop.raw))
        for name in order:
            shop.put(JOB_FILES[name][0], other if name == "plan" else JOB_FILES[name][1])
            shop.daemon()
        assert shop.plans() == [("O5678", nc_hash(other), "STEPNC_XML", (FOLDER,))]
        window = shop.job()["machining_window"]
        assert (window["program_mismatch"], window["plan_program"], window["program_name"]) == (True, "O5678", "O1234.nc")
        out = capsys.readouterr().out
        assert "[경고] 공정계획의 프로그램(O5678)" in out if order[0] == "plan" else "TDMS 기준으로 맞췄습니다" in out
        assert order[0] != "plan" or "TDMS 기준으로 맞췄습니다" not in out


def test_nc_of_another_program_is_mentioned(shop, capsys):
    shop.put(*JOB_FILES["plan"])
    shop.put(f"{FOLDER}/NC/x.nc", NC_TEXT.replace("O1234", "O9999"))
    assert "NC 의 프로그램(O9999.nc)이 공정계획의 프로그램(O1234)과 다릅니다" in capsys.readouterr().out


def test_window_records_the_nc_only_when_it_was_used():
    from tdms_alignment import window_with_plan
    window = {"program_name": "O1.nc", "nc_program": None, "nc_reference": None, "notes": ["x"]}
    assert window_with_plan(window, "O1", "ab") == {**window, "plan_program": "O1", "program_mismatch": False}
    used = {**window, "nc_reference": "N10", "nc_program": "O2.nc"}
    assert window_with_plan(used, "O1", "ab") == {**used, "plan_program": "O1", "nc_sha256": "ab", "program_mismatch": True}
    assert window_with_plan(used, "O1", None) == {**used, "plan_program": "O1", "program_mismatch": True}
    known = {**used, "nc_sha256": "cd"}          # 판별에 쓴 NC 가 적혀 있으면 그대로 둔다. 지금 NC 로 바꾸면 다시 판별하지 않는다
    assert window_with_plan(known, "O1", "ab") == {**known, "plan_program": "O1", "program_mismatch": True}
    assert "plan_program" not in window


def test_recomputing_a_job_gives_the_same_summary(shop):
    """가공 요약을 다시 계산하는 도구도 계획에 연결된 Job 을 같은 규칙으로 다룬다."""
    import recompute_job_summary
    ingest(shop, ("plan", "nc", "tdms"))
    with shop.Session() as db:
        before, after = recompute_job_summary.recompute(db, db.query(Job).one())
        db.rollback()
    assert after["machining_window"]["plan_program"] == "O1234"
    skip = {"hint_start", "hint_end", "notes", "daq_sync"}                                    # 판별할 때 본 힌트의 기록
    old, new = ({k: v for k, v in s["machining_window"].items() if k not in skip and "hint" not in k} for s in (before, after))
    assert old == new                                                                        # 시각은 DB 에 초까지만 적힌다
    assert [k for k in after if k != "machining_window" and not recompute_job_summary._same_when_stored(k, before[k], after[k])] == []


def test_windows_of_jobs_without_a_plan_are_unchanged(shop):
    shop.put(*JOB_FILES["nc"])
    shop.put(*JOB_FILES["tdms"])
    shop.daemon()
    assert not {"plan_program", "nc_looked_for"} & set(shop.job()["machining_window"])


# ---------------------------------------------------------------------------
# 한 계획을 쓰는 두 Job
# ---------------------------------------------------------------------------
SECOND = "Synth/Part/2"
NC_OTHER = NC_TEXT.replace("X100", "X90")


def test_each_job_is_aligned_with_its_own_nc(shop, capsys):
    """완료 기준: 계획의 NC 는 먼저 온 것 그대로이고, 각 Job 의 TDMS 는 자기 폴더의 NC 로 맞춘다."""
    shop.put(*JOB_FILES["plan"])
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{SECOND}/XML/{PLAN_NAME}", PLAN)
    shop.put(f"{SECOND}/TDMS/{TDMS_NAME}", build_rows()[0])
    assert shop.daemon() == 1
    first = shop.job(SECOND)["machining_window"]
    assert first["nc_sha256"] == sha256_bytes(NC_TEXT.encode())                              # 아직은 계획에 붙은 NC 뿐이다
    capsys.readouterr()
    shop.put(f"{SECOND}/NC/O1234.nc", NC_OTHER)
    assert "계획의 NC 는 그대로 두고" in capsys.readouterr().out
    (plan_id,) = shop.ids()
    archive = shop.archive(plan_id)
    assert archive["nc_file_content"] == NC_TEXT.encode() and archive["nc_raw_path"] == f"{FOLDER}/NC/O1234.nc"
    assert shop.daemon() == 1 and shop.daemon() == 0                                         # 자기 NC 로 한 번만 다시 판별한다
    job = shop.job(SECOND)
    assert job["machining_window"]["nc_sha256"] == sha256_bytes(NC_OTHER.encode())
    with shop.Session() as db:
        jobs = {j.source_folder: tv.find_nc_source(j, db)[0] for j in db.query(Job)}
    assert jobs == {FOLDER: NC_TEXT.encode(), SECOND: NC_OTHER.encode()}


def test_own_nc_may_be_only_in_the_vault(shop):
    shop.put(*JOB_FILES["plan"])
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{SECOND}/XML/{PLAN_NAME}", PLAN)
    os.remove(shop.put(f"{SECOND}/NC/O1234.nc", NC_OTHER))
    with shop.Session() as db:
        job = db.query(Job).filter_by(source_folder=SECOND).one()
        assert tv.find_nc_source(job, db) == (NC_OTHER.encode(), "O1234.nc")
        shutil.rmtree(shop.vault / "Synth" / "Part" / "2" / "NC")
        assert tv.find_nc_source(job, db)[0] == NC_TEXT.encode()                              # 없으면 계획에 붙은 NC


def test_nc_only_in_the_vault_is_not_written_as_a_raw_file(shop):
    """원본 폴더에 없는 NC 는 원본 경로를 적을 수 없다. TDMS 정렬은 보관소의 NC 로 한다."""
    os.remove(shop.put(*JOB_FILES["nc"]))
    shop.put(*JOB_FILES["plan"])
    archive = shop.archive(shop.ids()[0])
    assert (archive["nc_raw_path"], archive["nc_file_content"]) == (None, None)
    with shop.Session() as db:
        assert tv.find_nc_source(db.query(Job).one(), db) == (NC_TEXT.encode(), "O1234.nc")


def test_the_nc_named_after_the_program_is_the_one(shop):
    """NC 폴더에 프로브 매크로가 함께 있어도, 어느 파일이 먼저 처리되든 계획의 프로그램 이름이 든 NC 를 붙인다."""
    probe = "%\n<O2202.NC>\nG0X0\nM30\n%\n"
    shop.write(f"{FOLDER}/NC/A.nc", probe)
    shop.write(f"{FOLDER}/NC/long_name_O1234.nc", NC_TEXT)
    shop.put(*JOB_FILES["plan"])
    shop.rescan()
    assert shop.archive(shop.ids()[0])["nc_raw_path"] == f"{FOLDER}/NC/long_name_O1234.nc"


def test_a_large_nc_is_attached_by_path_only(shop):
    shop.put(*JOB_FILES["plan"])
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT + "(" + "x" * (15 * 1024 * 1024) + ")\n")
    archive = shop.archive(shop.ids()[0])
    assert archive["nc_raw_path"] and archive["nc_file_content"] is None


# ---------------------------------------------------------------------------
# 계획은 지워지지 않는다
# ---------------------------------------------------------------------------
def test_a_plan_without_a_job_survives_everything(shop, capsys):
    """완료 기준: 같은 부품의 다른 Job 수집 · 정리 도구 · 재기동 스캔 · 워킹스텝 다시 나누기 뒤에도 그대로다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/unknown.xml", synth_plan(program="Unknown"))                           # 임시 Workplan 과 같은 이름
    shop.put(f"{PLANS}/dummy.xml", synth_plan(program="UNKNOWN_WORKPLAN_7"))
    ids = shop.ids()
    before = [(shop.steps(i), shop.archive(i)) for i in ids]
    ingest(shop, ("nc", "workmodel", "tdms"))                                                 # 계획 파일이 없는 Job
    assert shop.job()["workplan_id"] not in ids                                               # 계획 파일이 없으면 연결하지 않는다
    clean_dummy_data.run_cleanup()
    shop.rescan()
    clean_dummy_data.run_cleanup()
    rs.main(["--apply"])
    out = capsys.readouterr().out
    assert "STEP-NC XML 기준 (유지" in out and "STEP-NC XML 기준 (유지) 3" in out
    with shop.Session() as db:
        for plan_id in ids:
            assert job_manager.discard_orphan_workplan(db, plan_id) is False
    assert shop.ids() == ids and [(shop.steps(i), shop.archive(i)) for i in ids] == before


def test_nc_functions_leave_a_plan_alone(shop, capsys):
    from parsers.nc_parser import sync_workplan_nc_cutting_conditions
    shop.put(*JOB_FILES["plan"])
    shop.put(*JOB_FILES["nc"])
    (plan_id,) = shop.ids()
    before = shop.dump()
    with shop.Session() as db:
        assert sync_workplan_nc_cutting_conditions(db, plan_id) is False
        assert sync_workplan_nc_cutting_conditions(db, plan_id, nc_content=NC_OTHER.encode(), commit=False) is False
        job = db.query(Job).one()
        assert job_manager.adopt_workplan_identity(db, job, "O9999", "abcdef12", "x/y.nc") is job.workplan
        db.commit()
    assert shop.dump() == before
    assert f"Workplan {plan_id} 는 STEP-NC XML 기준이므로 NC 재구성을 건너뜁니다" in capsys.readouterr().out


def test_deleting_the_job_keeps_the_plan(shop):
    shop.put(*JOB_FILES["plan"])
    with shop.Session() as db:
        db.delete(db.query(Job).one())
        db.commit()
    assert shop.plans() == [("O1234", nc_hash(PLAN), "STEPNC_XML", ())]


# ---------------------------------------------------------------------------
# 부품의 소재
# ---------------------------------------------------------------------------
def test_stock_from_a_plan_classifies_the_nc_workplans(shop):
    """소재 크기가 없던 부품: 계획이 채우면 이미 있던 NC Workplan 의 형상 분류도 다시 판단한다."""
    shop.put(*JOB_FILES["nc"])
    (nc_id,) = shop.ids("NC")
    assert {s["feature_type"] for s in shop.steps(nc_id)} == {None}
    shop.put(f"{PLANS}/a.xml", PLAN)
    assert shop.part()["stock_x"] == 121.0 and None not in {s["feature_type"] for s in shop.steps(nc_id)}
    assert {s["feed_rate"] for s in shop.steps(nc_id)} == {710.0}


def test_values_a_person_entered_stay(shop, capsys):
    shop.put(*JOB_FILES["nc"])
    with shop.Session() as db:
        job_manager.set_part_stock(db, "Synth", "Part", 100, 100, 30)
        job_manager.set_part_material(db, "Synth", "Part", "SM45C")
        db.query(Part).one().global_tolerance = 0.5
        db.commit()
    before = shop.part()
    shop.put(f"{PLANS}/a.xml", synth_plan(edit=_extra("workpiece", "global_tolerance", "0.01")))
    assert shop.part() == before                                                             # 다른 소재의 규격도 적지 않는다
    out = capsys.readouterr().out
    assert "부품 100 × 100 × 30 mm (corner), 계획 121 × 101 × 28 mm (corner)" in out and "부품 SM45C, 계획 AL6061" in out


def test_a_cleared_stock_is_not_filled_again_at_every_start(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.Session() as db:
        db.query(Part).one().stock_x = None
        db.commit()
    shop.rescan()
    assert shop.part()["stock_x"] is None


def test_material_spelling_follows_the_database(shop):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.Session() as db:
        db.query(Part).one().material_code = "al6061"
        db.commit()
    shop.put(f"{PLANS}/a.xml", PLAN)
    assert (shop.part()["material_code"], shop.part()["material_standard"]) == ("al6061", "KS_D6701")
    shop.put("Synth/Part2/STEPNC_Plans/a.xml", PLAN)
    assert shop.part("Part2")["material_code"] == "al6061"                                   # 새 부품도 이미 쓰는 표기로 적는다


def test_changing_the_stock_counts_the_plans_left_alone(shop):
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.Session() as db:
        part = db.query(Part).one()
        assert job_manager.resync_part_workingsteps(db, part) == 1 and job_manager.count_stepnc_plans(db, part) == 1


def test_upload_screen_tells_how_many_plans_were_left_alone(shop):
    pytest.importorskip("streamlit")
    sys.path.insert(0, os.path.join(os.path.dirname(backend_dir), "frontend"))
    from components.data_upload import _save_part_stock, _stock_saved_text
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{PLANS}/a.xml", PLAN)
    assert _save_part_stock("Synth", "Part", (150.0, 101.0, 28.0, "corner")) == (True, 1, 1)
    assert _save_part_stock("Synth", "Part", (150.0, 101.0, 28.0, "corner")) == (False, 0, 0)
    stock = (150.0, 101.0, 28.0, "corner")
    assert _stock_saved_text(stock, 1, 1).endswith("(Workplan 1개, 공정계획 XML 로 만든 1개는 그대로).")
    assert _stock_saved_text(stock, 2, 0).endswith("(Workplan 2개).")
    assert _stock_saved_text(stock, 0, 0) == "소재 크기를 150 × 101 × 28 mm (corner) 로 저장했습니다."


# ---------------------------------------------------------------------------
# 수집기: 부품 폴더 STEPNC_Plans/
# ---------------------------------------------------------------------------
def test_plan_folder_is_not_a_job(shop, capsys):
    """계획 파일을 STEPNC_Plans/XML/ 로 옮기지 않고, 이 폴더를 차수로 읽지 않는다."""
    for part, folder in (("A", "STEPNC_Plans"), ("B", "stepnc_plans")):
        path = shop.put(f"Synth/{part}/{folder}/a.xml", PLAN)
        assert os.path.exists(path) and os.listdir(os.path.dirname(path)) == ["a.xml"]
    shop.put(f"{PLANS}/etc/b.xml", REVISED)                                                  # 안에 만든 폴더의 이름은 보지 않는다
    for name in ("O1234.nc", f"etc/{TDMS_NAME}", "Log/a.csv"):
        shop.put(f"{PLANS}/{name}", "x")
        assert "공정계획 XML 만 넣습니다" in capsys.readouterr().out
    with shop.Session() as db:
        assert db.query(Job).count() == 0 and db.query(Workplan).count() == 3
    assert not job_layout.is_stepnc_dir("1") and not job_layout.is_stepnc_dir(None)


def test_the_xml_switch_also_stops_plans(shop, monkeypatch, capsys):
    monkeypatch.setattr(collector, "is_parser_enabled", lambda name: name != "xml")
    shop.put(f"{PLANS}/a.xml", PLAN)
    assert "XML 파서가 꺼져 있어" in capsys.readouterr().out and shop.plans() == []


def test_folder_migration_skips_the_plan_folder(shop, monkeypatch):
    import migrate_job_folder_layout as migrate
    monkeypatch.setattr(migrate, "RAW_DATA_DIR", str(shop.raw))
    shop.write(f"{PLANS}/a.xml", PLAN)
    shop.write("Synth/Part/3/old.nc", NC_TEXT)
    assert [os.path.basename(src) for src, _dest in migrate.plan_moves()] == ["old.nc"]


def test_loose_xml_in_a_job_folder(shop):
    """Job 폴더 바로 아래 떨어진 계획도 XML/ 로 옮긴 뒤 연결한다."""
    shop.put(f"{FOLDER}/{PLAN_NAME}", PLAN)
    assert shop.plans() == [("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,))]
    assert shop.archive(shop.ids()[0])["stepnc_xml_raw_path"] == f"{FOLDER}/XML/{PLAN_NAME}"


def test_installer_does_not_count_plans_as_old_rows(shop):
    """설치 확인의 '예전 규칙으로 나눈 워킹스텝' 은 NC Workplan 만 센다. 계획은 패스 정보가 없어도 정상이다."""
    sys.path.insert(0, os.path.join(os.path.dirname(backend_dir), "installer"))
    import setup_target
    shop.put(JOB_FILES["plan"][0], synth_plan(edit=lambda root: [remove(f"{STEP}/{t}")(root) for t in
                                                                 ("its_toolpath", "pass_count")]))
    shop.put(*JOB_FILES["nc"])
    assert shop.steps(shop.ids()[0])[0]["pass_count"] is None and shop.archive(shop.ids()[0])["nc_file_content"]
    with shop.engine.connect() as conn:
        assert conn.execute(text(setup_target.STALE_WORKINGSTEP_SQL)).scalar() == 0


# ---------------------------------------------------------------------------
# 내보내기
# ---------------------------------------------------------------------------
def export(shop, workplan_id, fmt="v1", **options):
    """NC Workplan 은 옛 형식(v1)으로 내보낸다. 표준 형식(v2)은 test_stepnc_plan_v2.py 가 본다."""
    with shop.Session() as db:
        return sp.export_workplan_to_stepnc_xml(db, workplan_id, fmt, **options)


def valid(data):
    root = etree.fromstring(data, safe_xml_parser(remove_blank_text=True))
    assert sp._schema_problems(root) == [] and sp._rule_problems(root) == []
    return root


def test_a_plan_is_exported_as_it_came(shop):
    data = pretty(PLAN)
    shop.put(f"{PLANS}/a.xml", data)
    assert export(shop, shop.ids()[0]) == export(shop, shop.ids()[0], "v2") == data


@pytest.mark.parametrize("stock", [STOCK_VALUES, None], ids=["소재 있음", "소재 없음"])
@pytest.mark.parametrize("source", [O0911, O1110], ids=["O0911", "O1110"])
def test_nc_workplan_to_plan_xml_and_back(shop, source, stock):
    """완료 기준: NC Workplan → XML → 규격 통과 → 워킹스텝 20개 열이 그대로. 소재 크기가 없는 부품도 된다."""
    with open(source, encoding="utf-8") as f:
        shop.put("P & Q/부품 <1>/1/NC/a.nc".replace("<", "(").replace(">", ")"), f.read())
    with shop.Session() as db:
        part = db.query(Part).one()
        folder = f"{part.project_code}/{part.part_name}/STEPNC_Plans"
        if stock:
            job_manager.set_part_stock(db, part.project_code, part.part_name, *stock)
            job_manager.resync_part_workingsteps(db, part)
        db.commit()
    (nc_id,) = shop.ids("NC")
    data = export(shop, nc_id)
    assert data.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n<step_nc_plan ') and data == export(shop, nc_id)
    root = valid(data)
    assert root.get("generated_from") == "NC"
    columns = [c for c in sp.STEP_COLUMNS if c not in ("plan_step_id", "feature_id_ref", "operation_id_ref", "allowance",
                                                       "setup_info", "plan_note", "planned_tool_spec", "spec_xml")]
    rows = [{c: s[c] for c in columns} for s in shop.steps(nc_id)]
    assert len(columns) == 20 and [{c: s[c] for c in columns} for s in sp.steps_from_plan(root)] == rows
    assert root.findtext("work_plans/work_plan/program_code") == shop.plans()[0][0]
    box = root.find("workpiece/its_boundary_geometry")
    assert (box is None) == (stock is None) and root.find("workpiece/its_material") is None   # 'Unknown' 은 적지 않는다
    if stock is None:
        assert {f.tag for f in root.find("features")} == {"unclassified_feature"}

    # 다시 넣으면 계획이 되지 않는다. 사람이 표시를 지우고 넣으면 계획이다
    shop.put(f"{folder}/a.xml", data)
    assert shop.ids() == []
    shop.put(f"{folder}/a.xml", data.replace(b' generated_from="NC"', b""))
    assert len(shop.ids()) == 1


def test_the_linked_tool_goes_along_when_it_fits(shop):
    shop.put(*JOB_FILES["nc"])
    (nc_id,) = shop.ids("NC")
    root = valid(export(shop, nc_id))
    assert root.findtext("operations/*/tool_reference/endmill/identification/manufacturer") == "WIDIN"
    with shop.engine.begin() as conn:                                                        # 선반 공구 · 번호가 다른 공구 · 깨진 XML
        spec = conn.execute(text("SELECT spec_xml FROM tool")).scalar()
    for value in ('<grooving_tool schema_version="1.0" domain="TURNING"/>', spec.replace("T06", "T07"), "<broken", None):
        with shop.engine.begin() as conn:
            conn.execute(text("UPDATE tool SET spec_xml = :x"), {"x": value})
        references = valid(export(shop, nc_id)).findall("operations/*/tool_reference")
        assert [[child.tag for child in r] for r in references] == [["tool_num"]] * len(references)


def _row(order, **values):
    return {**dict.fromkeys(sp.STEP_COLUMNS), "step_order": order, "tool_number": 6, "xml_tool_code": "T06", **values}


def test_rows_left_by_older_versions_can_be_exported():
    area = {"width": 20.0, "length": 50.0, "depth": 2.0}
    steps = [
        _row(1, feature_no=1, feature_type="slot", feature_geometry={**area, "ends": ["open", "open"]}),
        _row(2, feature_no=1, feature_type="slot", feature_geometry={**area, "ends": ["open", "open"]}),   # 정삭: 같은 형상
        _row(3, feature_no=1, feature_type="slot", feature_geometry={**area, "width": 30.0}),              # 번호는 같은데 다른 형상
        _row(4, feature_type="pocket", feature_geometry={**area, "ends": ["open", "open"]}),               # 번호 없음 · 옛 이름
        _row(5, feature_no=2, feature_type="slot", feature_geometry={"width": 20.0}),                      # 크기를 모름
        _row(6, tool_number=0, xml_tool_code=None, operation_type="PROBE", pass_count=0),
        _row(7, tool_number=0, xml_tool_code="T00", nc_line_start=3),
    ]
    root = valid(etree.tostring(sp.plan_from_steps(steps, {"part_name": "  ", "material_code": "Unknown", "stock_x": 1.0})))
    assert [(f.tag, f.findtext("its_id"), f.findtext("feature_no")) for f in root.find("features")] == [
        ("slot", "F1", "1"), ("slot", "F_WS03", None), ("unclassified_feature", "F_WS04", None),
        ("unclassified_feature", "F2", "2")]
    assert [" ".join(r.itertext()).split() for r in root.iter("feature_refs")] == \
        [["F1"], ["F1"], ["F_WS03"], ["F_WS04"], ["F2"], [], []]
    assert [r.findtext("tool_num") for r in root.iter("tool_reference")] == ["6"] * 5 + [None, "0"]
    assert root.findtext("operations/unclassified_operation[6]/operation_label") == "PROBE"
    assert [child.tag for child in root.find("workpiece")] == ["its_id", "coordinate_mode"]    # 다 알지 못하는 소재는 적지 않는다


@pytest.mark.parametrize("fmt", sp.FORMATS)
def test_what_cannot_be_exported(shop, fmt):
    shop.complete_the_tool()
    with pytest.raises(sp.StepNcPlanError, match="Workplan 99 이 없습니다"):
        export(shop, 99, fmt)
    shop.put("Synth/Part/1/etc/memo.txt", "x")                                                # NC 가 없는 임시 Workplan
    (empty_id,) = shop.ids("NC")
    with pytest.raises(sp.StepNcPlanError, match="워킹스텝이 없어"):
        export(shop, empty_id, fmt)
    with shop.Session() as db:
        db.add(Workingstep(workplan_id=empty_id, step_order=1, tool_number=6, operation_type="세로\x0b탭"))
        db.commit()
    if fmt == "v1":                                                                           # v2 는 다른 값이 먼저 모자란다
        with pytest.raises(sp.StepNcPlanError, match="XML 로 적을 수 없습니다"):
            export(shop, empty_id, fmt)
    with shop.Session() as db:
        db.query(Workingstep).one().operation_type = None
        db.query(Workingstep).one().spindle_speed = -1.0
        db.commit()
    with pytest.raises(sp.StepNcPlanError) as caught:
        export(shop, empty_id, fmt)
    if fmt == "v1":
        assert "rot_speed: 0 이상이어야" in caught.value.problems[0]
    else:
        assert "깎는 워킹스텝이 없어" in caught.value.summary                                  # 줄 번호도 경로도 없는 행이다
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workplan_file_archive SET stepnc_xml_content = NULL"))
    with pytest.raises(sp.StepNcPlanError, match="원문이 DB 에 없습니다"):
        export(shop, shop.ids()[0], fmt)


# ---------------------------------------------------------------------------
# 화면
# ---------------------------------------------------------------------------
def test_master_tree_draws_both_kinds_with_the_same_code(shop):
    pytest.importorskip("streamlit")
    sys.path.insert(0, os.path.join(os.path.dirname(backend_dir), "frontend"))
    from components.master_tree import WORKINGSTEP_COLUMNS, WORKINGSTEP_QUERY, workingstep_table
    shop.put("Alchemist/DB_Test/1/NC/O0911.nc", open(O0911, encoding="utf-8").read())
    shop.put("Alchemist/DB_Test/STEPNC_Plans/a.xml", SAMPLE)
    tables = []
    for workplan_id in (*shop.ids("NC"), *shop.ids()):
        with shop.engine.connect() as conn:
            table = workingstep_table(pd.read_sql(text(WORKINGSTEP_QUERY), conn, params={"wp": workplan_id}))
        tables.append(table.drop(columns="절삭 길이 (mm)"))                                    # 소재 밖 진입 구간만큼 다르다 (P4.4)
        assert list(table.columns) == WORKINGSTEP_COLUMNS
    assert tables[0].to_dict("records") == tables[1].to_dict("records")


def test_job_screen_explains_the_kind_of_mismatch():
    pytest.importorskip("streamlit")
    sys.path.insert(0, os.path.join(os.path.dirname(backend_dir), "frontend"))
    from components.job_workspace import _program_mismatch_note as note
    window = {"program_mismatch": True, "program_name": "O1234.nc", "nc_program": "O1234.nc", "plan_program": "O5678"}
    assert "공정계획의 프로그램(`O5678`)" in note(window)
    assert "NC 파일의 프로그램(`O9`)" in note({**window, "nc_program": "O9", "plan_program": "O1234"})
    assert note({**window, "program_mismatch": False}) is None
