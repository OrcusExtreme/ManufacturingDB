"""화면이 쓰는 공정계획 기능 (docs/iso14649_milling_xml_guideline.md P6.2).

  * 예고(foresee_plan): 저장하기 전에 알린 결과가 실제로 저장한 결과(load_plan)와 언제나 같다
  * Job 폴더에 계획 놓기(put_plan_in_job): 계획 파일은 하나만 남고, 그 Job 이 그 계획에 연결된다
  * 툴패스 좌표(toolpath_moves): 워킹스텝에 적힌 길이 · 시작점 · 끝점과 맞는다
  * 내려받을 파일 이름, 계획이 부르는 공구

실제 MySQL · 보관소 · data 폴더는 건드리지 않는다 (인메모리 SQLite, 임시 폴더).
"""
import copy
import math
import os
import random
import shutil
import sys

import pytest

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import job_manager
import parsers.stepnc_xml_parser as sp
import tool_assignment as ta
from DB.models import Job, Workplan
from stepnc_binding import read_document
from test_pipeline_two_files import NC_TEXT, XML_LATE
from test_stepnc_xml_parser import (FOLDER, LEAD, OPERATION, PLAN, PLANS, REVISED, SAMPLE, STEP, _drop_first_move_of_second_step,
                                    _moves, changed, make_shop, nc_hash, remove, synth_plan)

VERSIONS = [PLAN, REVISED, synth_plan(feed=5.0), synth_plan(feed=6.0, program="O5555")]


@pytest.fixture
def shop(tmp_path, monkeypatch):
    return make_shop(tmp_path, monkeypatch)


def foresee(shop, data, name, project="Synth", part="Part"):
    with shop.Session() as db:
        return sp.foresee_plan(db, sp.read_plan(data), project, part, name)


def load(shop, data, name):
    return sp.register_plan(data, name, "Synth", "Part")


# ---------------------------------------------------------------------------
# 예고
# ---------------------------------------------------------------------------
def check(shop, data, name):
    """예고한 것과 실제로 일어난 것을 견준다. 예고는 아무것도 바꾸지 않는다."""
    before, files = shop.dump(), sorted(shop.raw.rglob("*"))
    told = foresee(shop, data, name)
    assert shop.dump() == before and sorted(shop.raw.rglob("*")) == files

    def plans():
        with shop.Session() as db:
            return {w.workplan_id: (w.program_code, w.nc_hash, len(w.jobs)) for w in db.query(Workplan)}
    old, done, new = plans(), load(shop, data, name), plans()
    folder = {p.name: p.read_bytes() for p in (shop.raw / PLANS).iterdir()}
    assert folder.get(told.in_folder or name) == data                 # 같은 내용의 파일이 있으면 그것을 쓴다
    assert len(folder) == len([p for p in files if p.parent.name == "STEPNC_Plans"]) + (f"{PLANS}/{name}" not in [
        p.relative_to(shop.raw).as_posix() for p in files] and told.in_folder is None)
    assert told.outcome == done.outcome
    if told.outcome != "created":
        assert told.workplan_id == done.workplan_id
    assert sorted(told.dropped) == sorted(old[i][0] for i in old.keys() - new.keys())
    assert all(new[i][2] == jobs for i, (_program, _hash, jobs) in old.items() if i in new)          # Job 의 연결은 그대로
    program = new[done.workplan_id][0]
    assert told.same_program == sum(p == program for i, (p, _hash, _jobs) in new.items() if i != done.workplan_id)
    return told


def test_forecast_of_each_case(shop):
    assert check(shop, PLAN, "a.xml") == sp.PlanForecast("created")
    (first,) = shop.ids()
    assert check(shop, PLAN, "a.xml") == sp.PlanForecast("existing", first, in_folder="a.xml")
    assert check(shop, PLAN, "b.xml") == sp.PlanForecast("existing", first, in_folder="a.xml")
    assert [p.name for p in (shop.raw / PLANS).iterdir()] == ["a.xml"]
    assert check(shop, REVISED, "a.xml") == sp.PlanForecast("replaced", first)                       # 돌린 적 없는 계획
    shop.put(f"{FOLDER}/XML/a.xml", REVISED)
    assert check(shop, PLAN, "a.xml") == sp.PlanForecast("created", kept_jobs=1, same_program=1)     # Job 이 쓰는 계획
    second = shop.ids()[1]
    assert check(shop, VERSIONS[2], "c.xml").same_program == 2
    (shop.raw / PLANS / "a.xml").unlink()
    assert check(shop, PLAN, "c.xml") == sp.PlanForecast("existing", second, dropped=["O1234"], same_program=1)


def test_a_file_that_was_never_registered(shop):
    """폴더에 있지만 등록되지 않은 파일: 같은 내용이면 그것을 넣고, 다른 내용이면 덮어쓴다고 미리 알린다."""
    shop.write(f"{PLANS}/a.xml", PLAN)
    assert check(shop, PLAN, "b.xml") == sp.PlanForecast("created", in_folder="a.xml")
    shop.write(f"{PLANS}/memo.xml", "<memo/>")
    told = check(shop, REVISED, "memo.xml")
    assert told == sp.PlanForecast("created", same_program=1, overwrites=True)
    assert not check(shop, VERSIONS[2], "memo.xml").overwrites        # 등록된 계획의 자리다. 바꿔 끼운다고 따로 알린다


def test_a_plan_with_another_copy_is_not_dropped(shop):
    """바꿔 끼우는 파일의 계획이 다른 이름으로도 폴더에 있으면, 그 계획은 남는다."""
    load(shop, PLAN, "a.xml")
    shop.write(f"{PLANS}/b.xml", PLAN)
    assert check(shop, REVISED, "a.xml") == sp.PlanForecast("created", same_program=1)
    assert len(shop.ids()) == 2


def test_a_file_that_is_not_a_plan_is_not_put_in_the_folder(shop):
    for data in (XML_LATE.encode(), PLAN[:-20], changed(remove("workpiece"))):
        with pytest.raises(sp.StepNcPlanError):
            load(shop, data, "a.xml")
    assert not (shop.raw / PLANS).exists() and shop.dump()["workplan"] == []


def test_forecast_for_a_part_that_does_not_exist_yet(shop):
    assert foresee(shop, PLAN, "a.xml", "New", "New Part") == sp.PlanForecast("created")
    shop.write("New/New Part/STEPNC_Plans/x.xml", PLAN)
    assert foresee(shop, PLAN, "a.xml", "New", "New Part").in_folder == "x.xml"
    assert shop.dump()["part"] == [] and shop.dump()["workplan"] == []


def test_forecast_follows_the_names_the_database_uses(shop, monkeypatch):
    """화면에서 대소문자를 달리 적어도 이미 있는 부품을 본다 (load_plan 과 같은 규칙). SQLite 는 대소문자를 가린다."""
    load(shop, PLAN, "a.xml")
    monkeypatch.setattr(sp, "canonical_names", lambda db, project, part: (project.title(), part.title()))
    assert foresee(shop, PLAN, "a.xml", "synth", "part").outcome == "existing"
    shutil.rmtree(shop.raw / "Synth")
    sp.register_plan(REVISED, "b.xml", "synth", "part")               # 폴더 이름도 DB 의 이름으로 만든다
    assert [p.relative_to(shop.raw).as_posix() for p in shop.raw.rglob("*.xml")] == [f"{PLANS}/b.xml"]


@pytest.mark.parametrize("seed", range(12))
def test_the_forecast_is_what_happens(shop, seed):
    """계획 넷을 이름 셋으로 아무렇게나 올리고 · Job 에 쓰고 · 파일을 지운다. 매번 예고가 맞아야 한다."""
    pick, outcomes = random.Random(seed), set()
    for turn in range(14):
        told = check(shop, pick.choice(VERSIONS), pick.choice(["a.xml", "b.xml", "c.xml"]))
        outcomes.add(told.outcome)
        what = pick.random()
        if what < 0.35:
            shop.put(f"Synth/Part/{turn + 1}/XML/plan.xml", pick.choice(VERSIONS))
        elif what < 0.5:
            for path in sorted((shop.raw / PLANS).glob("*.xml"))[:1]:
                path.unlink()
    assert "existing" in outcomes and len(outcomes) > 1


def test_differences_with_the_part(shop):
    other = changed(("workpiece/its_boundary_geometry/x", "120"), ("workpiece/its_material/material_identifier", "S45C"),
                    source=lambda: sp.read_xml(PLAN))
    load(shop, PLAN, "a.xml")
    plan = sp.read_plan(other)
    with shop.Session() as db:
        part = db.query(job_manager.Part).one()
        assert sp.stock_difference(part, sp.read_plan(PLAN)) is None and sp.material_difference(part, "al6061") is None
        said = [sp.stock_difference(part, plan), sp.material_difference(part, plan.material)]
    assert "부품 121 × 101 × 28 mm (corner), 계획 120 × 101 × 28 mm (corner)" in said[0]
    assert "부품 AL6061, 계획 S45C" in said[1]
    assert load(shop, other, "b.xml").warnings == said                                               # 저장할 때 알리는 것과 같다
    with shop.Session() as db:
        assert sp.material_difference(db.query(job_manager.Part).one(), None) is None


# ---------------------------------------------------------------------------
# Job 폴더에 계획 놓기
# ---------------------------------------------------------------------------
def xml_files(shop, folder=FOLDER, root=None):
    where = (root or shop.raw) / folder / "XML"
    return {p.name: p.read_bytes() for p in where.iterdir()} if where.is_dir() else {}


def followed(shop, folder=FOLDER):
    with shop.Session() as db:
        return db.query(Job).filter_by(source_folder=folder).one().workplan.nc_hash


def test_a_new_job_gets_the_plan(shop):
    path = sp.put_plan_in_job(FOLDER, PLAN, "계획.xml")
    assert path == str(shop.raw.joinpath(*FOLDER.split("/"), "XML", "계획.xml")) and xml_files(shop) == {"계획.xml": PLAN}
    assert sp.put_plan_in_job(FOLDER, PLAN, "다른 이름.xml") == path and xml_files(shop) == {"계획.xml": PLAN}
    shop.rescan()
    assert followed(shop) == nc_hash(PLAN)


def test_changing_the_plan_of_a_job(shop):
    """계획 파일은 하나만 남는다. 앞 계획의 파일은 보관소에 남고, 장비 XML 은 그대로다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    shop.put(f"{FOLDER}/XML/machine.xml", XML_LATE)
    shop.put(f"{FOLDER}/XML/plan.xml", PLAN)
    path = sp.put_plan_in_job(FOLDER, REVISED, "plan.xml")
    assert xml_files(shop) == {"machine.xml": XML_LATE.encode(), "plan.xml": REVISED}
    assert xml_files(shop, root=shop.vault)["plan.xml"] == PLAN
    shop.handler.processed_files.clear()
    shop.handler.handle_file(path)
    assert followed(shop) == nc_hash(REVISED)
    assert {w[1] for w in shop.plans()} == {nc_hash(PLAN), nc_hash(REVISED)}                          # 앞 계획도 등록된 채 남는다


def test_a_plan_does_not_overwrite_another_file(shop):
    shop.write(f"{FOLDER}/XML/plan.xml", XML_LATE)                 # 같은 이름의 장비 XML
    path = sp.put_plan_in_job(FOLDER, PLAN, "plan.xml")
    files = xml_files(shop)
    assert files.pop(os.path.basename(path)) == PLAN and files == {"plan.xml": XML_LATE.encode()}


def test_an_uncollected_plan_is_kept_in_the_vault_first(shop, monkeypatch):
    shop.write(f"{FOLDER}/XML/old.xml", PLAN)                      # 아직 수집되지 않은 파일
    monkeypatch.setattr(sp, "archive_file", lambda path: None)
    with pytest.raises(OSError, match="old.xml"):
        sp.put_plan_in_job(FOLDER, REVISED, "new.xml")
    assert xml_files(shop) == {"old.xml": PLAN}                    # 보관하지 못했으면 지우지 않는다
    monkeypatch.undo()


def test_only_plans_are_put(shop):
    for data in (XML_LATE.encode(), b"", b"<a/>"):
        with pytest.raises(ValueError):
            sp.put_plan_in_job(FOLDER, data, "a.xml")
    assert xml_files(shop) == {}


# ---------------------------------------------------------------------------
# 툴패스 좌표
# ---------------------------------------------------------------------------
def length(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def contact(moves, number=1):
    """한 패스에서 깎는 이동만 이은 점 목록."""
    joined = []
    for path, kind, points in moves:
        if path == number and kind == "contact":
            assert not joined or joined[-1] == points[0], "이동이 이어지지 않는다"
            joined.extend(points[1:] if joined else points)
    return joined


def test_moves_agree_with_the_steps():
    for data in (SAMPLE, changed(_drop_first_move_of_second_step)):
        for step in sp.read_plan(data).steps:
            moves = sp.toolpath_moves(data, step["plan_step_id"])
            assert {number for number, *_ in moves} == set(range(1, len(step["toolpaths"]) + 1))
            for number, path in enumerate(step["toolpaths"], start=1):
                points = contact(moves, number)
                assert round(length(points), 3) == path["length"]
                assert [dict(zip("XYZ", p)) for p in (points[0], points[-1])] == [path["start"], path["end"]]
    assert sp.toolpath_moves(SAMPLE, "WS99") == []


@pytest.mark.parametrize("arc, end", [
    ({"center": (5.0, 0.0), "rotation": "cw"}, (10.0, 0.0, -1.0)),
    ({"center": (5.0, 0.0), "rotation": "ccw"}, (10.0, 0.0, -1.0)),
    ({"center": (0.0, 5.0), "rotation": "ccw"}, (5.0, 5.0, -1.0)),
    ({"center": (0.0, 5.0), "rotation": "cw"}, (5.0, 5.0, -1.0)),
    ({"radius": 5.0, "rotation": "ccw"}, (5.0, 5.0, -1.0)),
    ({"radius": 5.0, "rotation": "cw"}, (5.0, 5.0, -1.0)),
    ({"radius": 5.0, "rotation": "cw"}, (10.0, 0.0, -1.0)),
    ({"center": (5.0, 0.0), "rotation": "cw"}, (0.0, 0.0, -1.0)),
    ({"center": (5.0, 0.0), "rotation": "ccw"}, (0.0, 0.0, -3.0)),
], ids=["반원 cw", "반원 ccw", "90도", "270도", "반지름 ccw", "반지름 cw", "반지름 반원", "한 바퀴", "헬리컬"])
def test_arcs_become_short_lines(arc, end):
    data = changed(_moves([LEAD, ("circular_move", "contact", end, arc)]))
    [path] = sp.read_plan(data).steps[0]["toolpaths"]
    points = contact(sp.toolpath_moves(data, "WS01"))
    assert points[0] == LEAD[2] and points[-1] == end
    assert length(points) == pytest.approx(path["length"], rel=2e-3) and length(points) <= path["length"] + 1e-3
    # 모든 점이 같은 중심에서 같은 거리에 있고, 도는 방향이 맞고, 높이는 고르게 변한다
    cx, cy = arc.get("center") or ((5.0, 0.0) if end[0] == 10 else (0.0, 5.0) if arc["rotation"] == "ccw" else (5.0, 0.0))
    assert {round(math.dist(p[:2], (cx, cy)), 9) for p in points} == {5.0}
    turns = [(a[0] - cx) * (b[1] - cy) - (a[1] - cy) * (b[0] - cx) for a, b in zip(points, points[1:])]
    assert all(t < 0 for t in turns) if arc["rotation"] == "cw" else all(t > 0 for t in turns)
    falls = [b[2] - a[2] for a, b in zip(points, points[1:])]
    assert max(falls) - min(falls) < 1e-9
    assert max(math.dist(a[:2], b[:2]) for a, b in zip(points, points[1:])) <= 5 * math.radians(5) + 1e-9


def test_an_arc_without_length_is_a_point():
    """시작과 끝이 같은 radius 원호는 중심을 정할 수 없다. 길이 0 으로 본다 (읽을 때와 같다)."""
    data = changed(_moves([LEAD, ("circular_move", "contact", LEAD[2], {"radius": 5.0, "rotation": "cw"})]))
    assert contact(sp.toolpath_moves(data, "WS01")) == [LEAD[2], LEAD[2]]


def test_moves_of_an_unknown_start_are_left_out():
    first = ("linear_move", "contact", (4.0, 0.0, -1.0))
    moves = sp.toolpath_moves(changed(_moves([first, ("linear_move", "contact", (9.0, 0.0, -1.0))])), "WS01")
    assert moves == [(1, "contact", [(4.0, 0.0, -1.0), (9.0, 0.0, -1.0)])]
    # 이동이 없는 패스 뒤에서도, 다른 공구로 바꾼 뒤에서도 앞의 점을 이어 쓰지 않는다
    assert sp.toolpath_moves(changed(_moves([LEAD], [], [first])), "WS01") == []
    other_tool = changed(_drop_first_move_of_second_step,
                         lambda root: setattr(root.findall(f"{OPERATION}/tool_reference/tool_num")[1], "text", "7"))
    # 툴패스가 없는 스텝을 지나면 그 앞 스텝의 끝점도 이어 쓰지 않는다
    def empty_step_between(root):
        second = root.findall(STEP)[1]
        third = copy.deepcopy(second)
        third.set("its_id", "WS03") if second.get("its_id") else setattr(third.find("its_id"), "text", "WS03")
        third.find("order").text = "3"
        second.addnext(third)
        second.remove(second.find("its_toolpath"))
    last, third = (sp.toolpath_moves(changed(_drop_first_move_of_second_step, *more), name) for more, name in (
        ((), "WS02"), ((empty_step_between,), "WS03")))
    assert last[0][2][0] == (34.0, -15.0, -2.0) and third == last[1:]
    [begin] = [points[0] for _n, kind, points in sp.toolpath_moves(other_tool, "WS02")[:1]]
    assert begin != sp.toolpath_moves(changed(_drop_first_move_of_second_step), "WS02")[0][2][0]


def test_moves_follow_the_working_order():
    def reverse(root):
        box = root.find("work_plans/work_plan/workingsteps")
        box[:] = reversed(box)
    for name in ("WS01", "WS02"):
        assert sp.toolpath_moves(changed(_drop_first_move_of_second_step, reverse), name) == \
            sp.toolpath_moves(changed(_drop_first_move_of_second_step), name)
    assert sp.toolpath_moves(changed(remove(f"{STEP}/its_toolpath")), "WS01") == []


# ---------------------------------------------------------------------------
# 내려받을 파일
# ---------------------------------------------------------------------------
def test_names_of_exported_files(shop):
    shop.put(f"{PLANS}/작업 지시.xml", PLAN)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    shop.ready_for_the_standard()
    with shop.Session() as db:
        plan, nc = db.query(Workplan).order_by(Workplan.workplan_id)
        for fmt in sp.FORMATS:                                          # 계획은 어느 형식을 골라도 원문이다
            assert sp.export_file(db, plan.workplan_id, fmt) == sp.ExportedPlan("작업 지시.xml", "STEPNC_XML", PLAN)
        for program, name in (("O1234.nc", "O1234"), ("O77.NC", "O77"), ("A.nc.B", "A.nc.B"), ("<P/1>", "_P_1_")):
            nc.program_code = program
            db.flush()
            made = sp.export_file(db, nc.workplan_id)
            assert (made.file_name, made.plan_source) == (f"{name}_generated_from_NC.xml", "NC")
            assert read_document(made.content).generated_from_nc
            made = sp.export_file(db, nc.workplan_id, standard_only=True)
            assert made.file_name == f"{name}_generated_from_NC_standard.xml" and read_document(made.content).generated_from_nc
            made = sp.export_file(db, nc.workplan_id, "v1")
            assert made.file_name == f"{name}_generated_from_NC_v1.xml" and sp.read_xml(made.content).get("generated_from") == "NC"
        with pytest.raises(sp.StepNcPlanError):
            sp.export_file(db, 999)


@pytest.mark.parametrize("path, program, name", [
    ("Synth/Part/STEPNC_Plans/a.xml", "O1", "a.xml"), ("C:\\x\\b.xml", "O1", "b.xml"), (None, "O1", "O1.xml"),
    ("", "P/1:2*", "P_1_2_.xml"), (None, " . ", "plan.xml"), (None, None, "plan.xml")])
def test_plan_file_name(path, program, name):
    assert sp.plan_file_name(path, program) == name


# ---------------------------------------------------------------------------
# 계획이 부르는 공구
# ---------------------------------------------------------------------------
def test_tools_of_a_plan():
    called = ta.tools_called_in_plan(sp.read_plan(SAMPLE).steps)
    assert list(called) == [6] and set(called[6]) == {"steps", "spindle", "feed", "planned"}
    assert called[6]["steps"] == 2 and len(called[6]["planned"]) == 1                                 # 같은 제원은 한 번만
    assert ta.compare_with_plan(called[6]["planned"], {"cutter_diameter": 12, "iso14649_class": "ENDMILL"}) == (True, None)
    # NC 로 읽은 것과 같은 모양이다 (화면의 같은 자리에 들어간다)
    nc, plan = ta.tools_called_in_nc(NC_TEXT), ta.tools_called_in_plan(sp.read_plan(synth_plan(feed=710.0)).steps)
    assert plan == {number: {**info, "planned": []} for number, info in nc.items()}


def test_two_kinds_of_tool_under_one_number():
    def smaller_tool_in_the_second(root):
        first, second = root.findall(f"{OPERATION}/tool_reference")
        second[:] = copy.deepcopy(first)[:]
        second.find("endmill//cutter_diameter").text = "8"
    other = changed(smaller_tool_in_the_second)
    called = ta.tools_called_in_plan(sp.read_plan(other).steps)
    assert [t["cutter_diameter"] for t in called[6]["planned"]] == [12, 8]
    same, why = ta.compare_with_plan(called[6]["planned"], {"cutter_diameter": 12})
    assert same is False and why == "직경: 계획 8, 실제 12"
