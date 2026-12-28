"""공정계획(STEP-NC XML)을 보고 내려받는 화면 (docs/iso14649_milling_xml_guideline.md P6.2).

  * 계층형 마스터 데이터: Job 없는 계획, 출처 표시, XML 보기, 워킹스텝 하나의 셋업 · 공구 · 툴패스
  * 데이터 다운로드: 계획 원문 · NC 로 만든 XML · 공구 마스터를 ZIP 에
  * DB 테이블: 원문 칸을 읽지 않고, 필요할 때 한 행씩 내려받는다
  * Job 화면: 함께 쓰는 계획에 붙은 남의 NC 가 아니라 자기 NC

실제 MySQL · 보관소 · data 폴더는 건드리지 않는다 (인메모리 SQLite, 임시 폴더). 화면은 AppTest 로 그린다.
"""
import io
import math
import os
import sys
import zipfile

import pytest
from lxml import etree
from sqlalchemy import event, inspect, text

for path in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

from test_plan_screens import SAMPLE_PLANS, Screen, files, shop, tdms_bytes  # noqa: F401  (shop · tdms_bytes 는 fixture)

import job_manager
import parsers.stepnc_xml_parser as sp
import tool_inserter
from components.common import XML_FORMATS
from components import db_explorer, download_center, job_workspace, master_tree, toolpath_view
from DB.models import CadFileArchive, Part, User, Workplan
from stepnc_binding import read_document, strip_extension
from test_pipeline_two_files import NC_TEXT, XML_LATE
from test_stepnc_xml_parser import (FOLDER, PLAN, PLANS, REVISED, SAMPLE, STEP, _drop_first_move_of_second_step, changed,
                                    remove)

OTHER_NC = NC_TEXT.replace("F710", "F300")


def _tree_page():
    from components.master_tree import render_master_tree
    render_master_tree()


def _download_page():
    from components.download_center import render_download_center
    render_download_center()


def titles(screen):
    return [e.label for e in screen.at.expander if e.label.startswith("Workplan")]


def recorded(shop):
    """그동안 나간 SELECT 문이 쌓이는 목록."""
    found = []
    event.listen(shop.engine, "before_cursor_execute", lambda conn, cursor, sql, *_rest: found.append(" ".join(sql.split())))
    return found


# ---------------------------------------------------------------------------
# 계층형 마스터 데이터
# ---------------------------------------------------------------------------
def test_plans_without_a_job_are_in_the_tree(shop):
    shop.put(f"{SAMPLE_PLANS}/WP_O0911_TOP.xml", SAMPLE)
    screen = Screen(_tree_page)
    assert titles(screen) == ["Workplan: DB_Test - O0911 (ID: 1) :blue-badge[STEP-NC XML] · SETUP_TOP · v1.0 · Job 없음 (선등록)"]
    screen.says(f"**공정계획 파일:** `{SAMPLE_PLANS}/WP_O0911_TOP.xml`", "markdown")
    screen.silent("NC File Path")
    [table] = [f.value for f in screen.at.dataframe]
    assert table["계획 스텝 ID"].tolist() == ["WS01", "WS02"] and table["가공 여유 (mm)"].tolist() == ["0", "0"]
    assert table["계획 메모"][0] == "Ø12 3날 엔드밀 왕복 2패스로 폭 20mm 슬롯 가공"


def test_the_tree_shows_what_belongs_to_the_part(shop):
    """같은 프로그램의 NC 와 계획은 나란히, 이름은 자연 정렬로. Job 없는 NC Workplan(수집 도중의 행)은 보이지 않는다."""
    for number in (1, 2):
        shop.put(f"Synth/Part/{number}/XML/plan.xml", PLAN)
    shop.put("Synth/Part/3/NC/O1234.nc", NC_TEXT)
    shop.put("Synth/Part/4/NC/O99.nc", OTHER_NC.replace("O1234", "O99"))
    shop.put(f"{PLANS}/b.xml", REVISED)
    with shop.Session() as db:
        db.add(Workplan(part_code=1, program_code="O5", nc_hash="NOHASH"))
        db.commit()
    (shared, revised), (ours, short, hidden) = shop.ids(), shop.ids("NC")
    plan, nc = ":blue-badge[STEP-NC XML]", ":gray-badge[NC]"
    assert [t.split("Part - ")[1] for t in titles(Screen(_tree_page))] == [
        f"O99.nc (ID: {short}) {nc} · Job 1건", f"O1234 (ID: {shared}) {plan} · Job 2건",
        f"O1234 (ID: {revised}) {plan} · Job 없음 (선등록)", f"O1234.nc (ID: {ours}) {nc} · Job 1건"]
    assert hidden > short


def test_nc_workplans_look_as_before(shop):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    screen = Screen(_tree_page)
    screen.says(f"**NC File Path:** `{FOLDER}/NC/O1234.nc`", "markdown")
    [table] = [f.value for f in screen.at.dataframe]
    assert list(table.columns) == master_tree.WORKINGSTEP_COLUMNS
    assert not [s for s in screen.at.selectbox]                                          # 툴패스는 공정계획에만 있다


def test_the_tree_does_not_read_the_originals(shop):
    shop.put(f"{SAMPLE_PLANS}/a.xml", SAMPLE)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    asked = recorded(shop)
    Screen(_tree_page)
    assert asked and not [sql for sql in asked if any(name in sql for name in (
        "stepnc_xml_content", "nc_file_content", "planned_tool_spec", "spec_xml", "SELECT *"))]


STANDARD, STANDARD_ONLY, OLD = XML_FORMATS


def _dialog_page():
    from components.master_tree import open_plan_dialog
    open_plan_dialog(1)


def test_xml_dialog_formats_of_an_nc_program(shop):
    """표준이 요구하는 값이 없으면 무엇이 없는지 알리고, 옛 형식은 그대로 받을 수 있다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    screen = Screen(_dialog_page)                        # AppTest 는 대화상자만 다시 그리지 못해, 단추로 열면 고르는 순간 닫힌다
    screen.says("XML 로 만들 수 없습니다", "warning")
    screen.says("T06: 게이지 길이", "markdown")
    screen.says(f"위에서 '{OLD}' 을 고르세요", "caption")
    assert shop.downloads == {}
    screen.do(screen.at.radio(key="mt_xml_format_1").set_value(OLD))
    [(file_name, content)] = shop.downloads.items()
    assert file_name == "O1234_generated_from_NC_v1.xml" and etree.fromstring(content).get("generated_from") == "NC"

    shop.ready_for_the_standard()
    shop.downloads.clear()
    screen = Screen(_dialog_page)
    [(file_name, content)] = shop.downloads.items()
    assert file_name == "O1234_generated_from_NC.xml" and read_document(content).generated_from_nc
    screen.do(screen.at.radio(key="mt_xml_format_1").set_value(STANDARD_ONLY))
    assert shop.downloads["O1234_generated_from_NC_standard.xml"] == strip_extension(content)


@pytest.mark.parametrize("name, source", [("O1234.nc", "NC"), ("a.xml", "STEPNC_XML")])
def test_xml_dialog(shop, name, source):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT) if source == "NC" else shop.put(f"{PLANS}/a.xml", PLAN)
    shop.ready_for_the_standard()
    screen = Screen(_tree_page)
    assert shop.downloads == {}
    screen.click("mt_btn_xml_1")
    if source == "NC":
        [(file_name, content)] = shop.downloads.items()
        assert file_name == "O1234_generated_from_NC.xml" and read_document(content).problems == []
        screen.says("사람이 만든 공정계획이 아닙니다", "caption")
    else:
        assert shop.downloads == {"a.xml": PLAN} and not screen.at.radio                        # 원본은 형식을 고르지 않는다
        screen.says("올린 공정계획 원본입니다", "caption")
        content = PLAN
    assert screen.at.code[0].value == content.decode().rstrip() and screen.at.code[0].language == "xml"


def test_a_long_xml_is_cut_on_the_screen_only(shop, monkeypatch):
    monkeypatch.setattr(master_tree, "MAX_XML_PREVIEW", 100)
    shop.put(f"{PLANS}/a.xml", PLAN)
    screen = Screen(_tree_page).click("mt_btn_xml_1")
    assert screen.at.code[0].value == PLAN.decode()[:100] and shop.downloads == {"a.xml": PLAN}
    screen.says("앞의 100자만 보입니다", "caption")


def test_a_workplan_that_cannot_be_written(shop):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM workingstep"))
    Screen(_tree_page).click("mt_btn_xml_1").says("워킹스텝이 없어", "warning")
    assert shop.downloads == {}


# 워킹스텝 하나 ---------------------------------------------------------------
@pytest.fixture
def charts(monkeypatch):
    """그린 그림들. AppTest 는 그림의 내용을 알려 주지 않는다."""
    drawn, real = [], toolpath_view.st.plotly_chart
    monkeypatch.setattr(toolpath_view.st, "plotly_chart", lambda figure, **options: drawn.append(figure) or real(figure, **options))
    return drawn


def test_one_step_of_a_plan(shop, charts):
    shop.put(f"{SAMPLE_PLANS}/a.xml", SAMPLE)
    screen = Screen(_tree_page)
    assert charts == []                                                                   # 고르기 전에는 원문을 읽지 않는다
    screen.pick("mt_step_1", "WS02")
    screen.says("**셋업** · name: `SETUP_TOP` · setup_number: `1` · work_offset: `G54` · approach_dir: `+Z` · safe_z: `5.0` · clamp_note: ",
                "markdown")
    assert set(master_tree.SETUP_FIELDS) == set(sp.read_plan(SAMPLE).steps[0]["setup_info"])
    passes = screen.at.dataframe[1].value
    [step] = [s for s in sp.read_plan(SAMPLE).steps if s["plan_step_id"] == "WS02"]
    assert len(passes) == len(step["toolpaths"]) and passes["시작"][0] == "X87 · Y-15 · Z-2"
    assert screen.at.code[0].value == step["planned_tool_spec"]

    [flat] = charts
    cut = next(t for t in flat.data if t.name == toolpath_view._CUT_NAME)
    assert (cut.x[0], cut.y[0]) == (87.0, -15.0) and flat.layout.yaxis.scaleanchor == "x"
    screen.pick("mt_path_1_WS02_view", "3D")
    solid = charts[-1]
    assert {t.type for t in solid.data} == {"scatter3d"} and solid.layout.scene.aspectmode == "data"
    box = next(t for t in solid.data if t.name == "소재")
    assert (min(v for v in box.x if v is not None), max(v for v in box.x if v is not None)) == (0, 121)
    assert (min(v for v in box.z if v is not None), max(v for v in box.z if v is not None)) == (-28, 0)


def test_a_step_without_moves(shop, charts):
    shop.put(f"{SAMPLE_PLANS}/a.xml", changed(remove(f"{STEP}/its_toolpath")))
    Screen(_tree_page).pick("mt_step_1", "WS01").says("이동 좌표(<moves>)가 없습니다", "caption")
    assert charts == []


def test_a_revised_plan_is_drawn_again(shop, charts):
    """같은 Workplan 이 수정본으로 바뀌면 기억해 둔 좌표를 쓰지 않는다."""
    shop.put(f"{SAMPLE_PLANS}/a.xml", SAMPLE)
    Screen(_tree_page).pick("mt_step_1", "WS02")
    shop.put(f"{SAMPLE_PLANS}/a.xml", changed(_drop_first_move_of_second_step))
    master_tree.load_data.clear()
    Screen(_tree_page).pick("mt_step_1", "WS02")
    first, second = (next(t for t in c.data if t.name == toolpath_view._CUT_NAME).x[0] for c in charts)
    assert (first, second) == (87.0, 34.0)


def test_a_step_whose_original_is_gone(shop):
    shop.put(f"{SAMPLE_PLANS}/a.xml", SAMPLE)
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workplan_file_archive SET stepnc_xml_content = NULL"))
    screen = Screen(_tree_page).pick("mt_step_1", "WS01")
    screen.says("툴패스를 그릴 수 없습니다", "warning")
    assert len(screen.at.dataframe) == 2                                                  # DB 에 있는 값은 그대로 보인다


# ---------------------------------------------------------------------------
# 툴패스 그림
# ---------------------------------------------------------------------------
MOVES = [(1, "approach", [(0, 0, 5), (0, 0, -1)]), (1, "contact", [(0, 0, -1), (10, 0, -1)]), (1, "contact", [(10, 0, -1), (10, 5, -1)]),
         (1, "lift", [(10, 5, -1), (10, 5, 5)]), (2, "contact", [(20, 0, -1), (30, 0, -1)])]


def lines(figure):
    return {t.name: t for t in figure.data if t.mode == "lines"}


def test_cutting_and_other_moves_are_separate_lines():
    drawn = lines(toolpath_view.toolpath_figure(MOVES))
    assert list(drawn) == [toolpath_view._MOVE_NAME, toolpath_view._CUT_NAME]             # 깎는 이동을 위에 그린다
    cut = drawn[toolpath_view._CUT_NAME]
    assert list(cut.x) == [0, 10, 10, None, 20, 30] and list(cut.y) == [0, 0, 5, None, 0, 0]      # 떨어진 곳은 잇지 않는다
    assert list(cut.text) == ["패스 1 · contact"] * 3 + [None] + ["패스 2 · contact"] * 2 and cut.connectgaps is False
    assert [m for m in toolpath_view.toolpath_figure(MOVES[:1]).data if m.name == "절삭 시작"] == []


@pytest.mark.parametrize("origin, low, high", [("corner", 0, 120), ("center", -60, 60)])
def test_stock_outline(origin, low, high):
    box = lines(toolpath_view.toolpath_figure(MOVES, (120, 80, 28, origin)))["소재"]
    assert (min(box.x), max(box.x), max(box.y) - min(box.y)) == (low, high, 80)


@pytest.mark.parametrize("end, place", [((0, 9, -1), "bottom center"), ((0, -9, -1), "top center"), ((9, 0, -1), "top center")])
def test_the_start_label_is_beside_the_line(end, place):
    [start] = [t for t in toolpath_view.toolpath_figure([(1, "contact", [(0, 0, -1), end])]).data if t.name == "절삭 시작"]
    assert (start.x[0], start.y[0], start.textposition) == (0, 0, place)


def test_colors_follow_the_theme():
    colors = [{t.name: t.line.color for t in toolpath_view.toolpath_figure(MOVES, dark=dark).data}[toolpath_view._CUT_NAME] for dark in (0, 1)]
    assert colors == ["#257de0", "#338ced"] and toolpath_view.is_dark() is False


def test_too_many_points_are_cut_at_a_move():
    many = [(1, "contact", [(i, 0, 0), (i + 1, 0, 0)]) for i in range(50)]
    assert toolpath_view.drawable(many, 21) == many[:10] and toolpath_view.drawable(many) == many
    assert math.isclose(toolpath_view.MAX_POINTS, 20_000)


# ---------------------------------------------------------------------------
# 데이터 다운로드
# ---------------------------------------------------------------------------
def unzipped(shop):
    [(name, data)] = shop.downloads.items()
    assert name.endswith(".zip"), name
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert len(zf.namelist()) == len(set(zf.namelist()))
        return {n: zf.read(n) for n in zf.namelist()}


def test_a_part_with_only_plans_can_be_downloaded(shop):
    shop.put(f"{SAMPLE_PLANS}/WP_O0911.xml", SAMPLE)
    shop.put(f"{SAMPLE_PLANS}/b.xml", changed(("workpiece/global_tolerance", "0.02")))
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.Session() as db:
        part = db.query(Part).filter_by(part_name="DB_Test").one()
        db.add(CadFileArchive(part_code=part.part_code, file_name="도면.stp", file_content=b"cad"))
        db.commit()
    screen = Screen(_download_page)
    assert screen.at.selectbox(key="dc_project").options == ["(전체)", "Alchemist", "Synth"]
    screen.pick("dc_project", "Alchemist")
    assert screen.at.selectbox(key="dc_part").options == ["(전체)", "DB_Test"]
    screen.pick("dc_part", "DB_Test").says("아직 가공 이력(Job)이 없습니다", "caption")
    screen.click("dc_btn_cad")
    assert shop.downloads == {"도면.stp": b"cad"}
    shop.downloads.clear()
    screen.pick("dc_project", "(전체)").pick("dc_project", "Alchemist").click("dc_btn_scope")
    assert unzipped(shop) == {f"{SAMPLE_PLANS}/WP_O0911.xml": SAMPLE, f"{SAMPLE_PLANS}/b.xml": files(shop.raw)[f"{SAMPLE_PLANS}/b.xml"]}


def test_only_the_chosen_part(shop):
    for part in ("P1", "P2", "P10"):
        shop.put(f"Synth/{part}/STEPNC_Plans/{part}.xml", PLAN)
    with shop.Session() as db:                                       # 수집 도중에 남은, Job 없는 NC Workplan 뿐인 부품
        part = Part(part_name="Empty", project_code="Nothing")
        db.add(part)
        db.flush()
        db.add(Workplan(part_code=part.part_code, program_code="O5", nc_hash="NOHASH"))
        db.commit()
    screen = Screen(_download_page)
    assert screen.at.selectbox(key="dc_project").options == ["(전체)", "Synth"]
    screen.pick("dc_project", "Synth")
    assert screen.at.selectbox(key="dc_part").options == ["(전체)", "P1", "P2", "P10"]
    screen.pick("dc_part", "P2").click("dc_btn_scope")
    assert shop.downloads == {"P2.xml": PLAN}


def test_only_plans_in_the_database(shop):
    assert Screen(_download_page).says("다운로드할 데이터가 없습니다", "warning")
    download_center._plan_catalog.clear()
    download_center.load_data.clear()
    shop.put(f"{PLANS}/a.xml", PLAN)
    Screen(_download_page).click("dc_btn_scope")
    assert shop.downloads == {"a.xml": PLAN}                                              # 파일이 하나면 묶지 않는다


def test_a_job_without_a_folder_does_not_stop_the_download(shop, monkeypatch):
    """폴더를 모르는 Job 이 다른 Job 과 섞이면 pandas 가 그 칸을 NaN 으로 준다. 보관소에도 없는 Job 이다."""
    import recovery_engine
    monkeypatch.setattr(recovery_engine, "get_job_archive_files", lambda job_id: {})
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT.encode())
    with shop.engine.begin() as conn:
        conn.execute(text("INSERT INTO job (work_id, workplan_id) SELECT 'old', workplan_id FROM workplan"))
    screen = Screen(_download_page)
    screen.pick("dc_part", "Part").click("dc_btn_scope")
    assert shop.downloads == {"O1234.nc": NC_TEXT.encode()}                               # 파일이 하나면 묶지 않는다
    screen.pick("dc_job", 2).says("내려받을 수 있는 파일이 없습니다", "warning")


def test_the_whole_scope(shop):
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    shop.put("Synth/Part/2/NC/O1234.nc", NC_TEXT)
    shop.put("Synth/Part/3/NC/O1234.nc", OTHER_NC)
    shop.ready_for_the_standard()
    jobs = {rel: data for rel, data in files(shop.raw).items() if "STEPNC_Plans" not in rel}
    screen = Screen(_download_page)
    screen.click("dc_btn_scope")
    assert unzipped(shop) == {**jobs, f"{PLANS}/a.xml": PLAN}                             # 계획은 기본으로 들어간다
    shop.downloads.clear()
    for key in ("dc_with_generated", "dc_with_tools"):
        screen.do(screen.at.checkbox(key=key).check())
    screen.do(screen.at.checkbox(key="dc_with_plans").uncheck())
    shop.downloads.clear()
    screen.click("dc_btn_scope")
    found = unzipped(shop)
    made = {name: found.pop(name) for name in list(found) if "_generated_from_NC" in name}
    assert set(made) == {f"{PLANS}/O1234_generated_from_NC.xml", f"{PLANS}/O1234_generated_from_NC_1.xml"}
    assert all(read_document(data).generated_from_nc for data in made.values()) and len(set(made.values())) == 2
    assert found == {**jobs, "공구 마스터.xml": tool_inserter.export_tool_master_xml()}


@pytest.mark.parametrize("fmt", ["v2", "v1"])
def test_a_downloaded_scope_put_back_makes_no_new_plan(shop, fmt):
    """ZIP 을 원본 폴더에 그대로 풀어도 NC 로 만든 XML 이 계획이나 Job 이 되지 않는다. 표준으로 못 적는 것은 옛 형식으로 넣고 알린다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    if fmt == "v2":
        shop.ready_for_the_standard()
    screen = Screen(_download_page)
    screen.do(screen.at.checkbox(key="dc_with_generated").check()).click("dc_btn_scope")
    assert ("기존 형식으로 넣은 것이 있습니다" in "".join(i.value for i in screen.at.info)) == (fmt == "v1")
    if fmt == "v1":
        screen.says("T06: 게이지 길이", "info")
    before = shop.plans(), len(shop.dump()["job"])
    found = unzipped(shop)
    assert f"{PLANS}/O1234_generated_from_NC{'_v1' if fmt == 'v1' else ''}.xml" in found
    for name, data in found.items():
        shop.put(name, data)
    assert (shop.plans(), len(shop.dump()["job"])) == before


def test_what_cannot_be_written_is_told(shop):
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM workingstep"))
        conn.execute(text("INSERT INTO tool (tool_code, iso14649_class, cutter_diameter, number_of_teeth, corner_radius) "
                          "VALUES ('T09', 'TWIST_DRILL', 5, 2, 1)"))
    screen = Screen(_download_page)
    for key in ("dc_with_generated", "dc_with_tools"):
        screen.do(screen.at.checkbox(key=key).check())
    told = screen.click("dc_btn_scope").says("뺀 것이 있습니다", "warning")
    assert "O1234.nc (ID 1): " in told and "공구 마스터: " in told and "corner_radius" in told
    assert shop.downloads == {"O1234.nc": NC_TEXT.encode()}


def test_what_is_wrong_with_a_plan_is_told(shop):
    """NC 로 만든 계획에 형식에 맞지 않는 값이 있다. 예전에는 '형식에 맞지 않습니다' 까지만 적고 어디가 틀렸는지는 버렸다."""
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workingstep SET spindle_speed = -5"))
    screen = Screen(_download_page)
    screen.do(screen.at.checkbox(key="dc_with_generated").check())
    told = screen.click("dc_btn_scope").says("뺀 것이 있습니다", "warning")
    assert "O1234.nc (ID 1): " in told and "rot_speed: 0 이상이어야 합니다 (지금 '-5.0')" in told


def test_plan_and_machine_xml_are_different_kinds(shop):
    shop.put(f"{FOLDER}/XML/plan.xml", PLAN)
    shop.put(f"{FOLDER}/XML/machine.xml", XML_LATE)
    screen = Screen(_download_page).pick("dc_job", 1)
    buttons = {b.label: b.key for b in screen.at.button if (b.key or "").startswith("dc_cat_")}
    assert set(buttons) == {"전체 데이터 (2)", "공정계획 (STEP-NC XML) (1)", "메타데이터 (XML) (1)"}
    screen.click(buttons["공정계획 (STEP-NC XML) (1)"])
    assert shop.downloads == {"plan.xml": PLAN}
    assert set(download_center.CATEGORY_SLUGS) == set(download_center.CATEGORY_ORDER)


# ---------------------------------------------------------------------------
# DB 테이블
# ---------------------------------------------------------------------------
def _explorer_page():
    from components import common
    from components.db_explorer import render_db_explorer
    render_db_explorer(common.engine)


@pytest.fixture
def explorer(shop, monkeypatch):
    monkeypatch.setattr(db_explorer, "render_interactive_erd", lambda selected_table, **_options: selected_table)

    def open_table(name):
        monkeypatch.setattr(db_explorer.st, "query_params", {"table": name})
        db_explorer.get_table_statistics.clear()
        return Screen(_explorer_page)
    return open_table


HIDDEN = {"tool": ["spec_xml"], "workingstep": ["planned_tool_spec", "spec_xml"], "job_tool_assignment": ["tool_spec_xml"],
          "workplan_file_archive": ["nc_file_content", "stepnc_xml_content"], "job_file_archive": ["xml_file_content"],
          "cad_file_archive": ["file_content"]}


def test_originals_are_not_read_into_the_table(shop, explorer):
    shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    shop.put(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    with shop.Session() as db:
        db.add(User(username="u", password_hash="비밀 해시", worker_name="작업자"))
        db.commit()
    asked = recorded(shop)
    tables = inspect(shop.engine).get_table_names()
    for name in tables:
        screen = explorer(name)
        assert not screen.at.error, (name, screen.at.error)
        columns = [c["name"] for c in inspect(shop.engine).get_columns(name)]
        wanted = [c for c in columns if c not in HIDDEN.get(name, ()) and c not in ("password_hash", "token_hash")]
        frames = [f.value for f in screen.at.dataframe if list(f.value.columns)[:1] != ["컬럼명"]]
        for frame in frames:
            assert sorted(frame.columns) == sorted(wanted), name
        for column in HIDDEN.get(name, ()):
            assert f"`{column}`" in screen.says("원문이 든 칸은", "caption")
        assert name in HIDDEN or not [c for c in screen.texts("caption") if "원문이 든 칸" in c]
    assert set(HIDDEN) < set(tables)
    names = [c for hidden in HIDDEN.values() for c in hidden] + ["password_hash", "token_hash"]
    assert not [sql for sql in asked if "sqlite_" not in sql and any(f"`{n}`" in sql or "SELECT *" in sql for n in names)]


def test_rows_come_in_the_order_of_the_key(shop, explorer):
    for number in (3, 1, 2):
        shop.put(f"Synth/Part/{number}/NC/O{number}.nc", NC_TEXT.replace("O1234", f"O{number}").replace("F710", f"F{number}00"))
    asked = recorded(shop)
    [frame] = [f.value for f in explorer("job").at.dataframe if "job_id" in f.value.columns]
    assert frame["job_id"].tolist() == [1, 2, 3] and list(frame.columns)[0] == "job_id"
    assert [sql for sql in asked if "FROM `job`" in sql and "ORDER BY `job_id` LIMIT 100" in sql]


@pytest.mark.parametrize("table, column, row, name, content", [
    ("workplan_file_archive", "stepnc_xml_content", 0, "계획 1.xml", PLAN),
    ("workplan_file_archive", "nc_file_content", 0, "O1234.nc", NC_TEXT.encode()),
    ("tool", "spec_xml", 0, "tool_1_spec_xml.xml", None),
    ("workingstep", "planned_tool_spec", 1, None, None),
])
def test_one_original_at_a_time(shop, explorer, table, column, row, name, content):
    shop.put(f"{PLANS}/계획 1.xml", PLAN)
    shop.put(f"{SAMPLE_PLANS}/b.xml", SAMPLE)
    shop.put("Synth/Part/2/NC/O1234.nc", NC_TEXT)
    asked = recorded(shop)
    screen = explorer(table).pick(f"db_original_column_{table}", column).pick(f"db_original_row_{table}_{column}", row)
    assert shop.downloads == {} and not [sql for sql in asked if f"SELECT `{column}`" in sql]      # 누르기 전에는 읽지 않는다
    screen.click("db_btn_original")
    [(file_name, data)] = shop.downloads.items()
    with shop.engine.connect() as conn:
        key = {"workplan_file_archive": "workplan_id", "tool": "tool_id", "workingstep": "step_id"}[table]
        saved = conn.execute(text(f"SELECT {key}, {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY {key}")).all()[row]
    assert data == (saved[1].encode() if isinstance(saved[1], str) else saved[1]) and (content is None or data == content)
    assert file_name == (name or f"workingstep_{saved[0]}_planned_tool_spec.xml")


def test_passwords_are_nowhere_in_the_table_screen(shop, explorer):
    with shop.Session() as db:
        db.add(User(username="u", password_hash="비밀 해시", worker_name="작업자"))
        db.commit()
    screen = explorer("app_user")
    assert not [s for s in screen.at.selectbox if (s.key or "").startswith("db_original")]
    assert not [f for f in screen.at.dataframe if "password_hash" in f.value.columns]


def test_editing_still_points_at_the_right_row(shop, explorer, monkeypatch):
    """편집은 표에서의 자리(몇 번째 행)로 저장할 행을 찾는다. 원본 표의 순서가 화면과 같아야 한다."""
    for number in (1, 2):
        shop.put(f"Synth/Part/{number}/NC/O{number}.nc", NC_TEXT.replace("O1234", f"O{number}").replace("F710", f"F{number}00"))
    screen = explorer("job")
    screen.do(screen.at.toggle(key="edit_mode_job").set_value(True))
    kept = screen.at.session_state["original_df_job"]
    assert kept["job_id"].tolist() == [1, 2] and kept["source_folder"].tolist() == ["Synth/Part/1", "Synth/Part/2"]


# ---------------------------------------------------------------------------
# Job 화면의 NC
# ---------------------------------------------------------------------------
def test_nc_of_the_job_and_not_of_the_plan(shop, monkeypatch):
    """한 계획을 쓰는 두 Job 의 NC 가 다르다. 계획에는 먼저 온 Job 의 NC 가 붙어 있다."""
    for number, nc in ((1, NC_TEXT), (2, OTHER_NC)):
        shop.put(f"Synth/Part/{number}/XML/a.xml", PLAN)
        shop.put(f"Synth/Part/{number}/NC/O1234.nc", nc)
    [plan] = shop.ids()
    assert len(shop.plans()) == 1 and shop.archive(plan)["nc_file_content"] == NC_TEXT.encode()
    assert [job_workspace._own_nc(job) for job in (1, 2, 99)] == [NC_TEXT.encode(), OTHER_NC.encode(), None]
    for root in (shop.raw, shop.vault):
        (root / "Synth/Part/2/NC/O1234.nc").unlink()
    assert job_workspace._own_nc(2) is None                                                # 그때는 계획에 붙은 NC 를 보인다
    monkeypatch.setattr(job_manager, "job_nc_files", lambda *_args: (_ for _ in ()).throw(PermissionError("폴더")))
    assert job_workspace._own_nc(1) is None


def _nc_page():
    from components.common import load_data
    from components.job_workspace import show_nc_dialog
    show_nc_dialog(int(load_data("SELECT workplan_id FROM job WHERE job_id = 2").iloc[0, 0]), 2)


def test_nc_dialog(shop):
    for number, nc in ((1, NC_TEXT), (2, OTHER_NC)):
        shop.put(f"Synth/Part/{number}/XML/a.xml", PLAN)
        shop.put(f"Synth/Part/{number}/NC/O1234.nc", nc)
    assert Screen(_nc_page).at.code[0].value == OTHER_NC.rstrip()
    for root in (shop.raw, shop.vault):
        (root / "Synth/Part/2/NC/O1234.nc").unlink()
    assert Screen(_nc_page).at.code[0].value == NC_TEXT.rstrip()


# ---------------------------------------------------------------------------
# 안내 문구
# ---------------------------------------------------------------------------
def test_descriptions_name_the_plans():
    from erd_component import TABLE_METADATA
    for table, words in {"tool": "ISO 14649 XML", "workplan": "공정계획 XML", "workingstep": "계획 공구",
                         "workplan_file_archive": "공정계획 XML"}.items():
        assert words in TABLE_METADATA[table]["desc"], table
