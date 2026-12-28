"""'데이터 삽입' 화면의 공정계획(STEP-NC XML) (docs/iso14649_milling_xml_guideline.md P6.2).

  * 선등록: 미리보기, 저장하면 어떻게 될지의 예고, 부품과 다른 점, 넣을 수 없는 파일과 이름
  * Job 이 따를 계획: 등록된 계획 고르기 · XML 첨부 · 바꾸기, NC 없이 Job 만들기
  * 비교: 계획의 프로그램과 공구를 TDMS · NC · 실제로 고른 공구와

Streamlit 의 AppTest 로 화면을 그려서 고르고 · 올리고 · 누른다. 브라우저는 쓰지 않는다. 파일을 읽는 것은 실제 수집기다.
실제 MySQL · 보관소 · data 폴더는 건드리지 않는다 (인메모리 SQLite, 임시 폴더).
"""
import os
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import text

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(os.path.dirname(backend_dir), "frontend")
for path in (backend_dir, FRONTEND, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import DB.schema_patch
with pytest.MonkeyPatch.context() as _patch:      # components.common 은 불러올 때 실제 DB 의 구조를 맞춘다. 시험에서는 하지 않는다
    _patch.setattr(DB.schema_patch, "ensure_schema", lambda **_options: None)
    from components import common, data_upload, download_center, job_workspace, master_tree, plan_upload, tool_picker

import parsers.stepnc_xml_parser as sp
import streamlit as st
import tool_inserter
from DB.models import JobToolAssignment, Tool
from streamlit.testing.v1 import AppTest
from plan_v2_support import EXTERNAL_PLAN
from test_pipeline_two_files import NC_TEXT, TDMS_NAME, XML_LATE, build_rows, write_tdms
from test_stepnc_xml_parser import (FOLDER, OPERATION, PLAN, PLANS, REVISED, SAMPLE, changed, make_shop, nc_hash, remove, synth_plan)

SAMPLE_PLANS, SAMPLE_JOB = "Alchemist/DB_Test/STEPNC_Plans", "Alchemist/DB_Test/1"
BINARY = "application/octet-stream"


@pytest.fixture(scope="module")
def tdms_bytes(tmp_path_factory):
    path = tmp_path_factory.mktemp("tdms") / "a.tdms"
    write_tdms(str(path), build_rows()[0])
    return path.read_bytes()


@pytest.fixture
def shop(tmp_path, monkeypatch, tdms_bytes):
    shop = make_shop(tmp_path, monkeypatch)
    for module in (common, data_upload, plan_upload, tool_picker, job_workspace, tool_inserter):
        monkeypatch.setattr(module, "engine", shop.engine)
    for module, name in ((data_upload, "RAW_DATA_DIR"), (download_center, "RAW_DIR")):
        monkeypatch.setattr(module, name, str(shop.raw))
    shop.tdms = tdms_bytes
    shop.downloads = {}
    # AppTest 는 내려받기 단추를 누르지 못한다. 단추에 실린 파일을 적어 둔다
    monkeypatch.setattr(st, "download_button", lambda label, data, file_name, **_options: shop.downloads.update(
        {file_name: data.read() if hasattr(data, "read") else data}))
    st.cache_data.clear()
    yield shop
    st.cache_data.clear()


class Screen:
    """화면 하나. 위젯은 key 로 찾는다."""

    def __init__(self, page):
        self.at = AppTest.from_function(page, default_timeout=60).run()
        self.ok()

    def ok(self):
        assert not self.at.exception, self.at.exception
        return self

    def do(self, widget):
        widget.run()
        return self.ok()

    def pick(self, key, value):
        kind = "radio" if key in ("dl_purpose", "dl_plan_from") or key.endswith("_view") else "selectbox"
        return self.do(getattr(self.at, kind)(key=key).set_value(value))

    def upload(self, key, name, data):
        return self.do(self.at.file_uploader(key=key).set_value((name, data, BINARY)))

    def click(self, key):
        button = self.at.button(key=key)
        assert not button.disabled, key
        return self.do(button.click())

    def tick(self, start):
        [box] = [c for c in self.at.checkbox if c.key.startswith(start)]
        return self.do(box.check())

    def texts(self, *kinds):
        return [e.value for kind in kinds or ("error", "warning", "info", "success", "caption", "markdown") for e in getattr(self.at, kind)]

    def says(self, words, *kinds):
        found = [t for t in self.texts(*kinds) if words in t]
        assert found, (words, self.texts(*kinds))
        return found[0]

    def silent(self, words, *kinds):
        assert not [t for t in self.texts(*kinds) if words in t]


def files(root, under=""):
    top = root / under
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file()} if top.exists() else {}


# ---------------------------------------------------------------------------
# 공정계획 선등록
# ---------------------------------------------------------------------------
def _upload_page():
    from components.data_upload import render_data_upload
    render_data_upload()


def registration(name="plan.xml", data=PLAN, project="Synth", part="Part"):
    screen = Screen(_upload_page).pick("dl_purpose", data_upload.PLAN_PURPOSE)
    if project:
        screen.pick("dl_project", project).pick("dl_part", part)
    return screen.upload("uploader_plan_only", name, data)


@pytest.fixture
def new_part(shop):
    """DB 에는 없고 폴더만 있는 부품. AppTest 는 목록에 없는 이름을 고른 상태로 단추를 누르지 못한다 (브라우저에서는 된다)."""
    (shop.raw / "Alchemist" / "DB_Test").mkdir(parents=True)


def test_registering_a_plan_for_a_new_part(shop, new_part):
    """부품이 아직 DB 에 없다. XML 에 적힌 이름으로 채우고 등록한다. Job 은 만들지 않는다."""
    screen = registration("WP_O0911.xml", SAMPLE, project=None)
    screen.says("프로젝트 `Alchemist` / 부품 `DB_Test`", "info")
    assert not [b for b in screen.at.button if b.key == "btn_submit_plan"] and shop.dump()["part"] == []
    screen.click("pu_btn_names")
    assert screen.says("저장하면", "info").endswith("새 계획으로 등록합니다.")
    assert files(shop.raw) == {} and shop.dump()["part"] == []                            # 누르기 전에는 아무것도 저장하지 않는다
    screen.click("btn_submit_plan")
    assert files(shop.raw) == {f"{SAMPLE_PLANS}/WP_O0911.xml": SAMPLE}
    assert shop.plans() == [("O0911", nc_hash(SAMPLE), "STEPNC_XML", ())] and shop.part("DB_Test")["stock_x"] == 121
    screen.says("새 공정계획으로 등록했습니다: `O0911`", "success")
    screen.says("이미 등록된 계획과 내용이 같습니다", "info")
    assert screen.at.button(key="btn_submit_plan").disabled                                # 두 번 누를 일이 없다
    before = shop.dump()
    shop.rescan()                                                                          # 수집기가 같은 파일을 읽어도 그대로다
    assert shop.dump() == before


def test_the_preview(shop):
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET cutter_diameter = 10"))
    screen = registration(data=SAMPLE, project=None)
    assert {m.label: m.value for m in screen.at.metric} == {
        "소재 크기 (mm) · 원점 corner": "121 × 101 × 28", "형상": "2개", "워킹스텝": "2개", "프로그램": "O0911"}
    tools, steps = (frame.value for frame in screen.at.dataframe)
    assert tools.to_dict("records") == [{
        "T번호": "T06", "워킹스텝 수": 2, "계획의 공구": "ENDMILL · Ø12 · 3 flutes", "지금 장착된 공구": "T06 장착 · WIDIN · ENDMILL Ø10 Z3",
        "비교": "다름 — 직경: 계획 12, 실제 10"}]
    assert list(steps.columns) == [*master_tree.WORKINGSTEP_COLUMNS, *master_tree.PLAN_COLUMNS.values()]
    assert steps["계획 스텝 ID"].tolist() == ["WS01", "WS02"] and steps["공구"][0] == "T06 · ENDMILL · Ø10 · 3 flutes"


def test_the_preview_is_what_the_tree_shows_afterwards(shop, new_part):
    screen = registration("a.xml", SAMPLE, project=None).click("pu_btn_names")
    preview = screen.at.dataframe[1].value
    screen.click("btn_submit_plan")
    with shop.engine.connect() as conn:
        saved = pd.read_sql(text(master_tree.WORKINGSTEP_QUERY), conn, params={"wp": shop.ids()[0]})
    assert master_tree.workingstep_table(saved, plan=True).to_dict("records") == preview.to_dict("records")


def _edit_tool(change):
    return changed(lambda root: [change(e) for e in root.findall(f"{OPERATION}/tool_reference")])


def _other_number(reference):
    reference.find("tool_num").text = "7"
    for code in reference.iter("tool_code"):
        code.text = "T07"


def _no_spec(reference):
    for tool in reference.findall("endmill"):
        reference.remove(tool)


@pytest.mark.parametrize("data, verdict", [
    (SAMPLE, "일치"),
    (_edit_tool(_other_number), "장착된 공구 없음"),
    (_edit_tool(_no_spec), "비교할 제원 없음"),
], ids=["일치", "장착 안 됨", "제원 없음"])
def test_tool_verdicts(shop, data, verdict):
    assert set(registration(data=data, project=None).at.dataframe[0].value["비교"]) == {verdict}


def test_a_step_without_a_tool_number(shop):
    """번호를 모르는 스텝은 0번으로 묶인다. 마스터에 T00 공구가 있어도 그 공구가 아니다."""
    with shop.engine.begin() as conn:
        conn.execute(Tool.__table__.insert().values(tool_code="T00", iso14649_class="ENDMILL", cutter_diameter=12, number_of_teeth=3))
    data = changed(remove(f"{OPERATION}/tool_reference/tool_num"), remove(f"{OPERATION}/tool_reference/tool_code"),
                   remove(f"{OPERATION}/tool_reference/endmill/tool_code"))
    tools, steps = (frame.value for frame in registration(data=data, project=None).at.dataframe)
    assert tools[["T번호", "지금 장착된 공구", "비교"]].values.tolist() == [["-", "-", "공구 번호 없음"]]
    assert not [t for t in steps["공구"] if "Ø12" in t]


def test_a_file_that_cannot_be_a_plan(shop):
    broken = changed((f"{OPERATION}/technology/feed_rate", "빠르게"))
    screen = registration("a.xml", broken, project=None)
    screen.says("공정계획으로 받을 수 없습니다", "error")
    line = broken.decode().split("빠르게")[0].count("\n") + 1
    assert f"{line}행" in screen.says("feed_rate", "markdown")
    assert not [b for b in screen.at.button if b.key == "btn_submit_plan"] and files(shop.raw) == {}
    screen.upload("uploader_plan_only", "b.xml", XML_LATE.encode()).says("맨 바깥 태그가 <WorkModel>", "error")
    screen.upload("uploader_plan_only", "c.xml", SAMPLE).silent("받을 수 없습니다")


@pytest.mark.parametrize("job, words, plans", [
    (False, "`plan.xml` 이름으로 등록된 기존 계획(Workplan 1, 연결된 Job 없음)을 이 내용으로 바꿉니다", 1),
    (True, "Job 1건이 쓰고 있어 그대로 두고, 이 내용을 새 계획으로 더합니다. 프로그램 이름이 같고 내용이 다른 계획 1개는 나란히", 2),
])
def test_a_changed_file_of_the_same_name(shop, job, words, plans):
    shop.put(f"{PLANS}/plan.xml", PLAN)
    if job:
        shop.put(f"{FOLDER}/XML/plan.xml", PLAN)
    screen = registration(data=REVISED)
    screen.says(words, "info")
    screen.click("btn_submit_plan").says("등록했습니다" if job else "기존 계획을 이 내용으로 바꿨습니다", "success")
    assert files(shop.raw, PLANS) == {f"{PLANS}/plan.xml": REVISED} and len(shop.ids()) == plans
    assert not job or shop.job()["workplan_id"] == shop.ids()[0]


def test_the_collector_may_be_faster(shop, monkeypatch):
    """단추를 누른 뒤 수집기가 같은 파일을 먼저 넣어도, 사람에게는 등록했다고 알린다."""
    real = sp.load_plan

    def slow(path, **options):
        real(path, **options)                # 수집기
        return real(path, **options)
    monkeypatch.setattr(sp, "load_plan", slow)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    screen = registration().click("btn_submit_plan")
    screen.says("새 공정계획으로 등록했습니다", "success")
    assert len(shop.ids()) == 1


def test_what_differs_from_the_part_is_told_before_saving(shop):
    shop.put(f"{PLANS}/first.xml", PLAN)
    other = changed(("workpiece/its_boundary_geometry/x", "120"), ("workpiece/its_material/material_identifier", "S45C"),
                    ("workpiece/part_name", "Other"), source=lambda: sp.read_xml(PLAN))
    screen = registration("other.xml", other)
    told = screen.says("확인해 주세요", "warning")
    for words in ("XML 에 적힌 부품은 `Other` 인데 고른 부품은 `Part` 입니다", "부품 121 × 101 × 28 mm (corner), 계획 120 × 101 × 28",
                  "부품 AL6061, 계획 S45C"):
        assert words in told
    screen.click("btn_submit_plan")
    part = shop.part()
    assert (part["stock_x"], part["material_code"]) == (121, "AL6061") and len(shop.ids()) == 2
    same = changed(("workpiece/part_name", "PART"), source=lambda: sp.read_xml(REVISED))
    registration("same.xml", same).silent("확인해 주세요", "warning")                       # 대소문자만 다른 이름은 같은 부품이다


def test_a_part_of_another_project_is_not_taken(shop, monkeypatch):
    shop.put(f"{PLANS}/first.xml", PLAN)
    shop.put(SAMPLE_PLANS + "/a.xml", SAMPLE)
    monkeypatch.setattr(data_upload, "_list_parts", lambda *_args: ["DB_Test", "Part"])          # 목록에 없는 이름도 적을 수 있다
    before = files(shop.raw), shop.dump()
    screen = registration("b.xml", REVISED, "Alchemist", "Part")
    screen.says("부품 `Part` 은(는) 프로젝트 `Synth` 에 등록돼 있습니다", "error")
    assert screen.at.button(key="btn_submit_plan").disabled and (files(shop.raw), shop.dump()) == before


@pytest.mark.parametrize("project, part, words", [
    ("A/B", "P", "쓸 수 없고"), ("A", "P?", "쓸 수 없고"), ("A", "P.", "쓸 수 없고"), ("A" * 51, "P", "최대 50자"), ("A", "P" * 101, "최대 100자"),
    ("새 프로젝트", "부품 1", None)])
def test_new_names_must_fit_a_folder_and_the_database(shop, project, part, words):
    with shop.Session() as db:
        problem = plan_upload._target_problem(db, project, part)
    assert problem is None if words is None else words in problem


def test_a_failure_while_saving_is_shown(shop, monkeypatch):
    shop.put(f"{PLANS}/first.xml", PLAN)
    screen = registration(data=REVISED)
    monkeypatch.setattr(sp, "load_plan", lambda *args, **options: (_ for _ in ()).throw(RuntimeError("DB 연결 끊김")))
    screen.click("btn_submit_plan").says("등록하지 못했습니다: DB 연결 끊김", "error")
    screen.silent("등록했습니다", "success")


# ---------------------------------------------------------------------------
# Job 이 따를 계획
# ---------------------------------------------------------------------------
def job_screen(job=data_upload.NEW_JOB_LABEL, project="Synth", part="Part"):
    screen = Screen(_upload_page).pick("dl_project", project).pick("dl_part", part)
    return screen.pick("dl_job", next(o for o in screen.at.selectbox(key="dl_job").options if o.endswith(job)))


def choose(screen, workplan_id, part="Synth::Part"):
    return screen.pick("dl_plan_from", plan_upload.REGISTERED).pick(f"dl_plan_id::{part}", workplan_id)


def submit(screen):
    return screen.click("btn_submit_upload")


def test_a_new_job_from_a_registered_plan_without_nc(shop):
    """완료 기준: 등록된 계획 + TDMS 만으로 Job 을 만든다. 연결은 수집기가 파일을 읽고 한다."""
    shop.put(f"{PLANS}/작업 지시.xml", PLAN)
    (plan,) = shop.ids()
    screen = job_screen()
    screen.silent("공정계획이 있어 선택")
    choose(screen, plan)
    assert "O1234 · 작업 지시.xml · Job 0건 (ID 1)" in screen.at.selectbox(key="dl_plan_id::Synth::Part").options
    screen.says("프로그램 `O1234`", "caption")
    assert [m.value for m in screen.at.markdown if "NC 가공코드" in m.value][0].count("공정계획이 있어 선택") == 1
    screen.upload("uploader_tdms", TDMS_NAME, shop.tdms)
    submit(screen)
    screen.says("2개의 파일을 업로드했습니다", "success")
    screen.says("`O1234` 계획에 연결됩니다", "success")
    assert files(shop.raw, FOLDER) == {f"{FOLDER}/XML/작업 지시.xml": PLAN, f"{FOLDER}/TDMS/{TDMS_NAME}": shop.tdms}
    screen.silent("이 Job 에는 아직", "warning")
    assert shop.job()["workplan_id"] != plan                                              # 화면은 연결을 적지 않는다
    shop.rescan()
    assert shop.job()["workplan_id"] == plan and shop.ids("NC") == []
    with shop.Session() as db:
        [pick] = db.query(JobToolAssignment)
        assert (pick.tool_number, pick.tool_id) == (6, 1)                                  # 공구 칸은 계획의 T번호로 나온다


def test_plans_with_and_without_a_name_are_listed_together(shop):
    """pandas 는 빈 셋업 이름을 NaN 으로 준다. 이름이 있는 계획과 없는 계획이 섞이면 목록을 그리다 멈췄다 (V3.3.7 까지)."""
    with open(EXTERNAL_PLAN, "rb") as f:
        shop.put(f"{PLANS}/bracket.xml", f.read())
    shop.put(f"{PLANS}/작업 지시.xml", PLAN)
    screen = job_screen()
    choose(screen, shop.ids()[1])
    options = screen.at.selectbox(key="dl_plan_id::Synth::Part").options
    assert options == ["BRACKET 01 · first side · bracket.xml · Job 0건 (ID 1)", "O1234 · 작업 지시.xml · Job 0건 (ID 2)"]


def test_a_job_without_a_folder_is_not_offered(shop):
    """폴더를 모르는 Job 에는 파일을 넣을 자리가 없다. 폴더가 있는 Job 과 섞여도 고를 수 없어야 한다."""
    shop.put(f"{PLANS}/작업 지시.xml", PLAN)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT.encode())
    with shop.engine.begin() as conn:
        conn.execute(text("INSERT INTO job (work_id, workplan_id) SELECT 'old', MIN(workplan_id) FROM workplan"))
    screen = Screen(_upload_page).pick("dl_project", "Synth").pick("dl_part", "Part")
    assert [o for o in screen.at.selectbox(key="dl_job").options if o.startswith("Job ")] == [f"Job 1 · {FOLDER}"]


def test_a_new_job_with_an_attached_plan(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = job_screen().pick("dl_plan_from", plan_upload.ATTACH)
    screen.upload("uploader_plan", "b.xml", PLAN).says("이미 등록된 계획(Workplan 1)과 내용이 같아", "caption")
    screen.upload("uploader_plan", "c.xml", REVISED).says("이 부품에 없는 계획이라 함께 등록됩니다", "caption")
    submit(screen.upload("uploader_tdms", TDMS_NAME, shop.tdms))
    assert files(shop.raw, f"{FOLDER}/XML") == {f"{FOLDER}/XML/c.xml": REVISED}
    shop.rescan()
    assert (("O1234", nc_hash(REVISED), "STEPNC_XML", (FOLDER,))) in shop.plans()


def test_what_stops_an_upload(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    before = files(shop.raw), shop.dump()
    screen = job_screen().upload("uploader_tdms", TDMS_NAME, shop.tdms)
    submit(screen).says("새 Job 에는 TDMS 와 NC 가 모두 필요합니다", "error")
    submit(screen.pick("dl_plan_from", plan_upload.REGISTERED)).says("공정계획을 고르지 않았습니다", "error")
    submit(screen.pick("dl_plan_from", plan_upload.ATTACH)).says("첨부할 공정계획 XML 을 고르지 않았습니다", "error")
    screen.upload("uploader_plan", "a.xml", changed(remove("workpiece")))
    submit(screen).says("첨부한 공정계획에 틀린 곳이 있습니다", "error")
    assert (files(shop.raw), shop.dump()) == before
    screen = choose(job_screen(), 1)
    message = submit(screen).says("새 Job 에는 TDMS 가 필요합니다", "error")
    assert "NC" not in message and (files(shop.raw), shop.dump()) == before


def test_no_plan_registered_yet(shop):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    screen = job_screen().pick("dl_plan_from", plan_upload.REGISTERED)
    screen.says("이 부품에 등록된 공정계획이 없습니다", "caption")


def test_a_plan_can_be_picked_right_after_it_is_registered(shop):
    """목록은 60초 기억한다. 등록하면 그 기억을 비운다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    job_screen().pick("dl_plan_from", plan_upload.REGISTERED).says("등록된 공정계획이 없습니다", "caption")
    registration().click("btn_submit_plan")
    choose(job_screen(), shop.ids()[0]).says("프로그램 `O1234`", "caption")


def test_linking_an_existing_nc_job_to_a_plan(shop):
    """TDMS 를 다시 올리지 않아도, 계획만으로 이미 있는 Job 을 계획에 잇는다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = choose(job_screen(FOLDER), shop.ids()[0])
    assert not [c for c in screen.at.checkbox if c.key.startswith("dl_plan_swap")]        # 바꾸는 계획이 없으면 묻지 않는다
    submit(screen).says("1개의 파일을 업로드했습니다", "success")
    shop.rescan()
    assert shop.plans() == [("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,))]


def test_changing_the_plan_of_a_job_needs_a_check(shop):
    for name, data in (("a.xml", PLAN), ("b.xml", REVISED)):
        shop.put(f"{PLANS}/{name}", data)
    shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    first, second = shop.ids()
    screen = job_screen(FOLDER)
    screen.says("이 Job 은 공정계획 `O1234` (`a.xml`) 을(를) 따릅니다", "caption")
    choose(screen, first).says("이미 이 계획을 따르고 있어", "caption")
    submit(screen).says("업로드할 파일을 최소 한 개 이상", "error")                        # 같은 계획이면 할 일이 없다
    choose(screen, second)
    submit(screen).says("계획을 바꾸려면 위 확인란을 누르세요", "error")
    assert list(files(shop.raw, FOLDER)) == [f"{FOLDER}/XML/a.xml"]
    submit(screen.tick("dl_plan_swap"))
    assert files(shop.raw, FOLDER) == {f"{FOLDER}/XML/b.xml": REVISED}
    shop.rescan()
    assert shop.job()["workplan_id"] == second and len(shop.ids()) == 2


def test_the_check_is_for_one_plan_only(shop):
    for name, data in (("a.xml", PLAN), ("b.xml", REVISED), ("c.xml", synth_plan(program="O7777"))):
        shop.put(f"{PLANS}/{name}", data)
    shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    _first, second, third = shop.ids()
    screen = choose(job_screen(FOLDER), second).tick("dl_plan_swap")
    submit(choose(screen, third)).says("계획을 바꾸려면 위 확인란을 누르세요", "error")
    assert list(files(shop.raw, FOLDER)) == [f"{FOLDER}/XML/a.xml"]


def test_a_plan_that_waits_for_the_collector(shop):
    """계획 파일은 놓였지만 아직 수집되지 않은 Job. 화면은 폴더를 보고 안다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    shop.write(f"{FOLDER}/XML/waiting.xml", PLAN)
    screen = job_screen(FOLDER)
    screen.says("(`waiting.xml`) 을(를) 따릅니다. 아직 수집되지 않았습니다", "caption")
    screen.says("공정계획 `O1234`에서 읽은 공구 번호", "caption")


def test_a_plan_that_changed_behind_the_list(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = job_screen()
    screen.pick("dl_plan_from", plan_upload.REGISTERED)           # 목록을 읽었다
    shop.put(f"{PLANS}/a.xml", REVISED)                           # 수집기가 같은 행을 수정본으로 바꿨다
    screen.pick("dl_plan_id::Synth::Part", 1).says("방금 바뀌었습니다", "error")
    submit(screen.upload("uploader_tdms", TDMS_NAME, shop.tdms)).says("방금 바뀌었습니다", "error")
    assert files(shop.raw, FOLDER) == {}


def test_a_plan_whose_original_is_gone(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workplan_file_archive SET stepnc_xml_content = NULL"))
    choose(job_screen(), 1).says("보관된 원문을 읽을 수 없습니다", "error")


def test_the_folder_cannot_be_written(shop, monkeypatch):
    shop.put(f"{PLANS}/a.xml", PLAN)
    monkeypatch.setattr(sp, "put_plan_in_job", lambda *args: (_ for _ in ()).throw(OSError("디스크 가득")))
    screen = choose(job_screen(), 1).upload("uploader_tdms", TDMS_NAME, shop.tdms)
    assert "Job 1 은(는) 만들어져 있으니" in submit(screen).says("디스크 가득", "error")
    assert files(shop.raw, FOLDER) == {}                                                   # 계획 없이 TDMS 만 들어가지 않는다


def test_the_usual_upload_is_unchanged(shop):
    """계획을 고르지 않으면 예전과 같다: XML/ 폴더도 만들지 않는다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = job_screen().upload("uploader_nc", "O1234.nc", NC_TEXT.encode()).upload("uploader_tdms", TDMS_NAME, shop.tdms)
    submit(screen).says("2개의 파일을 업로드했습니다", "success")
    assert set(files(shop.raw, FOLDER)) == {f"{FOLDER}/NC/O1234.nc", f"{FOLDER}/TDMS/{TDMS_NAME}"}
    screen.silent("계획에 연결됩니다")
    shop.rescan()
    tools = Screen(_tools_page)
    assert tools.at.dataframe and not [t for t in tools.texts() if "공정계획" in t]         # NC 를 따르는 Job 은 견줄 계획이 없다


# 프로그램 · 공구 비교 ---------------------------------------------------------
def test_program_of_the_plan_is_compared(shop):
    shop.put(f"{PLANS}/right.xml", PLAN)
    shop.put(f"{PLANS}/wrong.xml", synth_plan(program="O7777"))
    right, wrong = shop.ids()
    screen = job_screen().upload("uploader_tdms", TDMS_NAME, shop.tdms)
    choose(screen, right).says("공정계획의 프로그램 `O1234` 이(가) 올리는 TDMS에서 가공한 프로그램과 같습니다", "caption")
    message = choose(screen, wrong).says("프로그램이 다릅니다", "warning")
    assert "공정계획의 프로그램은 `O7777`" in message and "다른 공정계획을 고른 것은 아닌지" in message
    screen.upload("uploader_nc", "O1234.nc", NC_TEXT.encode()).says("계획은 `O7777`, 올리는 NC는 `O1234.nc` 입니다", "warning")
    choose(screen, right).silent("프로그램이 다릅니다", "warning")


def test_the_nc_of_another_job_is_not_compared(shop):
    """한 계획을 쓰는 두 Job. DB 에는 먼저 온 1번 Job 의 NC 만 붙어 있다. 예전에는 2번 Job 을 그 NC 와 견주어 틀린 경고를 냈다."""
    second = FOLDER.replace("/1", "/2")
    for folder in (FOLDER, second):
        shop.put(f"{folder}/XML/a.xml", PLAN)
    shop.put(f"{FOLDER}/NC/O9999.nc", NC_TEXT.replace("O1234", "O9999"))
    [plan] = shop.ids()
    assert shop.archive(plan)["nc_raw_path"] == f"{FOLDER}/NC/O9999.nc"
    first = job_screen("1").upload("uploader_tdms", TDMS_NAME, shop.tdms)
    first.says("이 Job 에 이미 들어간 NC는 `O9999.nc` 입니다", "warning")
    job_screen("2").upload("uploader_tdms", TDMS_NAME, shop.tdms).silent("O9999")
    # 자기 NC 가 있으면 그것과 견준다. 원본에서 지워졌으면 보관소의 것이다
    shop.put(f"{second}/NC/O1234.nc", NC_TEXT)
    for root in (None, shop.raw):
        if root is not None:
            (root / second / "NC" / "O1234.nc").unlink()
        job_screen("2").upload("uploader_tdms", TDMS_NAME, shop.tdms).silent("O9999")
        assert data_upload._job_programs(2) == (None, "O1234.nc")
    # 폴더에 없으면 DB 의 NC 가 자기 것일 때만 쓴다
    for number, seen in ((1, "O9999.nc"), (2, None)):
        for root in (shop.raw, shop.vault):
            for path in (root / "Synth/Part" / str(number) / "NC").iterdir() if (root / "Synth/Part" / str(number) / "NC").exists() else ():
                path.unlink()
        assert data_upload._job_programs(number) == (None, seen)
    assert data_upload._job_programs(99) == (None, None)


def test_what_happened_to_the_stock_is_told_after_an_upload(shop):
    """소재 크기를 바꾸면서 올렸다. 다시 판단한 Workplan 과 그대로 둔 공정계획의 수를 '소재 정보만 저장' 과 같이 알린다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    screen = job_screen()
    boxes = [box.key for box in screen.at.number_input if box.key.startswith("dl_stock_")]
    for key, value in zip(boxes, (150.0, 101.0, 28.0), strict=True):
        screen.do(screen.at.number_input(key=key).set_value(value))
    screen.upload("uploader_nc", "O1234.nc", NC_TEXT.encode()).upload("uploader_tdms", TDMS_NAME, shop.tdms)
    submit(screen).says("소재 크기를 150 × 101 × 28 mm (corner) 로 저장하고 워킹스텝 가공 형상을 다시 판단했습니다 "
                        "(Workplan 1개, 공정계획 XML 로 만든 1개는 그대로).", "success")
    assert shop.part()["stock_x"] == 150.0
    screen = job_screen().upload("uploader_nc", "O1234.nc", NC_TEXT.encode()).upload("uploader_tdms", TDMS_NAME, shop.tdms)
    submit(screen).silent("소재 크기를", "success")                                         # 바꾸지 않았으면 말하지 않는다


def test_picked_tools_are_compared_with_the_plan(shop):
    with shop.engine.begin() as conn:
        conn.execute(Tool.__table__.insert().values(tool_code=None, iso14649_class="ENDMILL", cutter_diameter=10, number_of_teeth=3))
    shop.put(f"{SAMPLE_PLANS}/a.xml", SAMPLE)
    screen = choose(job_screen(project="Alchemist", part="DB_Test"), 1, "Alchemist::DB_Test")
    screen.says("공정계획의 공구와 같습니다", "caption")
    screen.pick("dl_tool_6", 2)
    screen.says("공정계획의 공구와 다릅니다 — 직경: 계획 12, 실제 10", "caption")
    submit(screen.upload("uploader_tdms", TDMS_NAME, shop.tdms))
    shop.rescan()

    # Job 화면의 공구 표에도 같은 말이 나온다
    monkey = Screen(_tools_page)
    monkey.says("공정계획의 공구와 다릅니다 — T06 (직경: 계획 12, 실제 10)", "caption")


def _tools_page():
    from components.tool_picker import render_job_tools
    render_job_tools(1)


def test_tools_that_only_the_nc_calls(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = choose(job_screen(), 1)
    assert [s.key for s in screen.at.selectbox if s.key.startswith("dl_tool_")] == ["dl_tool_6"]
    screen.upload("uploader_nc", "O1234.nc", NC_TEXT.encode()).silent("부르는 공구가 다릅니다")
    extra = NC_TEXT.replace("M30", "T8 M6\nS3000 M3\nG0 X0 Y0 Z5\nG1 Z-1. F100\nG1 X50. F300\nG0 Z50\nM30")
    screen.upload("uploader_nc", "O1234b.nc", extra.encode())
    screen.says("NC에만 있는 공구: T08", "warning")
    assert [s.key for s in screen.at.selectbox if s.key.startswith("dl_tool_")] == ["dl_tool_6", "dl_tool_8"]
    screen.upload("uploader_nc", "O1234c.nc", NC_TEXT.replace("T6", "T8").encode())
    screen.says("NC에만 있는 공구: T08 · 공정계획에만 있는 공구: T06", "warning")


def test_cuts_before_the_first_tool_call_are_not_a_tool(monkeypatch):
    told = []
    monkeypatch.setattr(st, "warning", lambda message, **_options: told.append(message))
    plan, unknown, extra = {6: {"steps": 1}}, {0: {"steps": 1}}, {8: {"steps": 2}}
    assert data_upload._with_nc_tools(plan, {**unknown, **plan}) == plan and told == []
    assert data_upload._with_nc_tools(plan, {**unknown, **plan, **extra}) == {**plan, **extra} and "T00" not in told[0]


def test_an_upload_is_computed_once(monkeypatch):
    monkeypatch.setattr(st, "session_state", {})
    seen = []

    def compute(upload):
        seen.append(upload.file_id)
        return upload.file_id * 2
    for file_id in "aabacb":
        assert common.per_upload("slot", SimpleNamespace(file_id=file_id), compute, keep=2) == file_id * 2
    assert seen == ["a", "b", "c"] and list(st.session_state["slot"]) == ["b", "c"]          # 오래된 것부터 버린다


def test_a_job_that_follows_a_plan_keeps_the_tools_of_the_plan(shop):
    """계획을 따르는 Job 에 NC 를 더 올려도 워킹스텝은 계획의 것이다. 공구 칸도 계획에서 온다."""
    shop.put(f"{SAMPLE_JOB}/XML/a.xml", SAMPLE)
    screen = job_screen(SAMPLE_JOB, "Alchemist", "DB_Test").upload("uploader_nc", "O0911.nc", NC_TEXT.replace("T6", "T8").encode())
    screen.says("공정계획 `O0911`에서 읽은 공구 번호", "caption")
    screen.says("공정계획의 공구와 같습니다", "caption")
    assert [s.key for s in screen.at.selectbox if s.key.startswith("dl_tool_")] == ["dl_tool_6", "dl_tool_8"]


@pytest.mark.parametrize("have, tdms, nc, plan, missing", [
    ({}, True, False, True, []), ({}, False, False, True, ["TDMS"]), ({}, True, False, False, ["NC"]),
    ({"tdms": "a"}, False, False, True, []), ({}, False, True, False, ["TDMS"])])
def test_core_inputs_with_a_plan(have, tdms, nc, plan, missing):
    given = [object() if there else None for there in (tdms, nc)]
    assert [label for label, _role in data_upload.missing_core_inputs(have, *given, has_plan=plan)] == missing


def test_a_standard_plan_of_another_program(shop):
    """확장이 없는 ISO 14649 표준 파일을 올리면 미리보기에 환산한 값이 보이고, 저장하면 계획이 하나 생긴다."""
    with open(EXTERNAL_PLAN, "rb") as f:
        data = f.read()
    (shop.raw / "Outside" / "BRACKET").mkdir(parents=True)
    screen = registration("bracket.xml", data, project="Outside", part="BRACKET")
    assert {m.label: m.value for m in screen.at.metric} == {
        "소재 크기 (mm) · 원점 corner": "100 × 80 × 30", "형상": "4개", "워킹스텝": "5개", "프로그램": "BRACKET 01"}
    steps = screen.at.dataframe[1].value
    assert len(steps) == 5
    screen.click("btn_submit_plan")
    assert len(shop.ids()) == 1 and shop.archive(shop.ids()[0])["stepnc_xml_content"] == data
