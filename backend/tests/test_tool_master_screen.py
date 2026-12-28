"""대시보드 '공구 마스터' 화면(frontend/components/tool_master.py) 과, 'DB 테이블' 에서 공구를 고쳐 저장하는 자리.

Streamlit 의 AppTest 로 화면을 실제로 그려서 올리고 · 누르고 · 적어 본다. 브라우저는 쓰지 않는다. 교체 · 보관 규칙은
test_tool_master_xml.py 가 본다. 여기서는 그 결과가 화면에 어떻게 나오고, 사람이 확인한 것만 넘어가는지를 본다.

실제 MySQL · 보관소는 쓰지 않는다 (인메모리 SQLite, 임시 폴더).
"""
import os
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
from lxml import etree
from sqlalchemy import text

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(os.path.dirname(backend_dir), "frontend")
for _path in (backend_dir, FRONTEND):
    if _path not in sys.path:
        sys.path.append(_path)

import DB.schema_patch
with pytest.MonkeyPatch.context() as _patch:      # components.common 은 불러올 때 실제 DB 의 구조를 맞춘다. 시험에서는 하지 않는다
    _patch.setattr(DB.schema_patch, "ensure_schema", lambda **_options: None)
    from components import db_explorer, tool_master

import tool_inserter as ti
import tool_xml
import tool_xml_v2
import vault_manager
from streamlit.testing.v1 import AppTest
from test_tool_master_xml import ASSEMBLY, CSV_NAME, ORIGINAL, XML_NAME, _edit_csv, shop  # noqa: F401  (shop 은 fixture)

REPLACE, ADD_XML = "업로드한 파일로 공구 마스터 교체", "올린 파일의 공구 추가"
AGREE, DROP = "기존 공구 마스터를 지우고 교체하는 데 동의합니다.", "을 버리고 교체합니다."
INSERTS = ('<cutting_components><cutting_component id="INS1"><insert_code>R390-11T308M-PM</insert_code>'
           '</cutting_component></cutting_components>')
CUTTING_DATA = ('<recommended_cutting_data><material_group code="AL6061" vc_min="200" vc_max="450" fz_max="0.1"/>'
                '</recommended_cutting_data>')


def _page():
    from components.tool_master import render_tool_master
    render_tool_master()


class Screen:
    def __init__(self):
        self.at = AppTest.from_function(_page, default_timeout=30).run()
        self.ok()

    def ok(self):
        assert not self.at.exception, self.at.exception
        return self

    def one(self, kind, label):
        """이름이 label 로 끝나는 위젯 하나."""
        [found] = [w for w in getattr(self.at, kind) if w.label.endswith(label)]
        return found

    def has(self, kind, label):
        return any(w.label.endswith(label) for w in getattr(self.at, kind))

    def do(self, widget):
        widget.run()
        return self.ok()

    def click(self, label):
        button = self.one("button", label)
        assert not button.disabled, label
        return self.do(button.click())

    def upload(self, name, data, where="공구 마스터 파일 (.xml, .csv, .xlsx)"):
        return self.do(self.one("file_uploader", where).set_value((name, data, "application/octet-stream")))

    def tick(self, label):
        return self.do(self.one("checkbox", label).check())

    def replace(self, name, data):
        return self.upload(name, data).tick(AGREE).click(REPLACE)

    def add_by_xml(self, data):
        self.do(self.one("radio", "넣는 방법").set_value("XML 템플릿"))
        return self.upload("공구.xml", data, "채운 템플릿 (.xml, 공구 하나)").click(ADD_XML)

    def fill(self, **cells):
        for label, value in cells.items():
            kind = next(k for k in ("text_input", "number_input", "selectbox") if self.has(k, label))
            self.one(kind, label).set_value(value)
        return self

    @property
    def errors(self):
        return [e.value for e in self.at.error]

    @property
    def bullets(self):
        return [line[2:] for m in self.at.markdown if m.value.startswith("- ") for line in m.value.splitlines()]

    @property
    def done(self):
        return [s.value for s in self.at.success]


@pytest.fixture
def screen(shop, monkeypatch):
    monkeypatch.setattr(tool_master, "engine", shop.engine)
    monkeypatch.setattr(vault_manager, "get_abs_vault_path", lambda rel: str(shop.vault / rel))
    return Screen()


@pytest.fixture
def pick(monkeypatch):
    """목록의 n 번째 행을 고른 채로 그린다. AppTest 는 표의 행을 누르지 못한다."""
    real = tool_master.st.dataframe
    chosen = []

    def dataframe(*args, **options):
        shown = real(*args, **options)
        return SimpleNamespace(selection=SimpleNamespace(rows=list(chosen))) if options.get("on_select") else shown
    monkeypatch.setattr(tool_master.st, "dataframe", dataframe)
    return lambda n: chosen.__setitem__(slice(None), [n])


# ---------------------------------------------------------------------------
# 파일로 교체
# ---------------------------------------------------------------------------
def test_xml_upload_replaces_after_the_confirmation(shop, screen):
    shop.extend(7, ASSEMBLY)
    exported = ti.export_tool_master_xml()
    shop.update(7, spec_xml=None, spec_xml_sha256=None)
    assert screen.one("file_uploader", ".xlsx)").allowed_type == [".xml", ".csv", ".xlsx"]
    screen.upload("공구 마스터.xml", exported)
    assert screen.one("button", REPLACE).disabled
    screen.tick(AGREE).click(REPLACE)
    assert screen.done[0].startswith("공구 마스터를 교체했습니다: 50건 (장착 18 · 미장착 32).") and not screen.errors
    assert ti.export_tool_master_xml() == exported and shop.with_extensions() == {7: ["assembly"]}
    # 반영한 뒤에는 올린 파일과 동의가 비워진다. 단추를 또 눌러 다시 교체하지 않게
    assert not screen.has("button", REPLACE)
    assert not screen.do(screen.at).done                                              # 결과는 한 번만 보인다


@pytest.mark.parametrize("name, data, problem", [
    ("틀림.xml", b'<tool_catalog schema_version="1.0" standard="ISO-14649-111">\n<endmill schema_version="1.0" domain="MILLING">'
                 b'<geometry unit="mm" angle_unit="deg">\n<cutter_diameter>None</cutter_diameter></geometry></endmill></tool_catalog>',
     "3행 cutter_diameter: "),
    ("닫히지 않음.xml", b"<tool_catalog>\n<endmill>", "2행: "),
    ("틀림.csv", _edit_csv(ORIGINAL, 5, cutter_diameter="x"), "5행 cutter_diameter: 숫자가 아닙니다 ('x')"),
])
def test_a_wrong_file_shows_where_and_changes_nothing(shop, screen, name, data, problem):
    before = shop.everything()
    screen.replace(name, data)
    assert screen.errors[0].startswith("반영하지 않았습니다") and screen.bullets[0].startswith(problem)
    assert shop.everything() == before
    assert not screen.has("checkbox", DROP)                                           # 버릴지 물을 일이 아니다
    screen.do(screen.at)
    assert screen.bullets[0].startswith(problem)                                      # 다른 것을 눌러도 이유가 남아 있다
    screen.upload("고침.csv", ORIGINAL)
    assert not screen.errors and screen.one("button", REPLACE).disabled               # 새 파일은 처음부터 다시 확인받는다


def test_csv_that_keeps_the_extensions_just_says_so(shop, screen):
    shop.extend(7, ASSEMBLY)
    screen.replace("재고.csv", _edit_csv(ORIGINAL, 8, stock_count="9"))
    assert "공구 1개의 인서트 · 홀더 · 추천 절삭조건을 이어받았습니다." in screen.done[0]
    assert shop.with_extensions() == {7: ["assembly"]}


def test_losing_extensions_needs_a_second_confirmation(shop, screen):
    shop.extend(7, ASSEMBLY)
    before, without = shop.everything(), _edit_csv(ORIGINAL, 8)
    screen.replace("T07 없음.csv", without)
    assert "공구 1개의 인서트 · 홀더 · 추천 절삭조건이 사라집니다." in screen.errors[0]
    assert screen.bullets[0] == "T07 R390-016A16-11L (tool_id 7): assembly"
    assert shop.everything() == before and screen.one("button", REPLACE).disabled
    # 다른 파일을 올리면 버려도 된다는 확인은 이어지지 않는다
    screen.tick(DROP)
    assert not screen.one("button", REPLACE).disabled
    screen.upload("T07 없음 (2).csv", without)
    assert not screen.has("checkbox", DROP) and screen.one("button", REPLACE).disabled
    screen.tick(AGREE).click(REPLACE)
    assert shop.everything() == before and screen.has("checkbox", DROP)
    screen.tick(DROP).click(REPLACE)
    assert screen.done[0].startswith("공구 마스터를 교체했습니다: 49건") and shop.with_extensions() == {}


def test_doubtful_values_and_a_failed_archive_are_shown(shop, screen, monkeypatch):
    line = next(i for i, row in enumerate(ORIGINAL.decode("utf-8-sig").splitlines(), 1) if ",BALLNOSE_ENDMILL," in row)
    monkeypatch.setattr(ti, "archive_tool_master", lambda: None)
    screen.replace("볼.csv", _edit_csv(ORIGINAL, line, corner_radius="0.1"))
    assert "보관소 보관본 저장은 실패" in screen.done[0]
    assert "값을 다시 확인해 주세요." in screen.at.warning[0].value and "절반이 아닙니다" in screen.at.warning[0].value


def test_long_problem_lists_are_cut(screen):
    data = ORIGINAL
    for line in range(2, 52):
        data = _edit_csv(data, line, cutter_diameter="x", stock_count="x")
    screen.replace("모두 틀림.csv", data)
    assert len(screen.bullets) == 50 and any(c.value == "… 외 50곳" for c in screen.at.caption)


# ---------------------------------------------------------------------------
# 공구 추가
# ---------------------------------------------------------------------------
def _form_labels(screen):
    return {w.label for kind in ("text_input", "number_input", "selectbox") for w in getattr(screen.at, kind)
            if w.form_id}


def test_form_shows_only_the_cells_of_each_kind(screen):
    kinds = screen.one("selectbox", "공구 종류 (ISO 14649)")
    assert len(kinds.options) == len(tool_xml.TAG_TO_TOOL_CLASS) == 31 and kinds.value == "endmill"
    for kind in tool_xml.TAG_TO_TOOL_CLASS:
        screen.do(screen.one("selectbox", "공구 종류 (ISO 14649)").set_value(kind))
        labels = _form_labels(screen)
        own = {label for label in labels if label.endswith(" (표준)")}                # 열이 없는데 표준이 꼭 요구하는 값
        assert own == {f"{tool_xml_v2.LABELS[name]} (표준)" for name in tool_xml_v2.required_attribute_names(kind)}, kind
        shown = {label.removesuffix(" *").removesuffix(" (mm)") for label in labels - own}
        defaults = dict(tool_xml.template_cells(kind))
        assert shown == {tool_master.COLUMN_LABELS[column] for column in defaults}, kind
        assert any("표준 공구로 내보내려면" in c.value for c in screen.at.caption) == (kind in tool_xml_v2.CUTTING_TAGS), kind
        assert screen.one("selectbox", "절삭 방향").value == defaults["hand_of_cut"], kind
        assert screen.one("selectbox", "내부 급유").options == ["모름", "예", "아니오"]
        if defaults.get("number_of_teeth") == "0":                                    # 프로브 · 기준 공구
            assert screen.one("number_input", "날 수 *").value == 0


def test_form_adds_a_tool(shop, screen):
    before = shop.rows("tool_id", *ti.TOOL_DB_COLUMNS)
    screen.do(screen.one("selectbox", "공구 종류 (ISO 14649)").set_value("twist_drill"))
    screen.fill(**{"T번호": "t30", "제조사": " OSG ", "직경 Dc (mm) *": 6.8, "선단각°": 140.0, "내부 급유": "1", "재고": 2})
    screen.click("공구 추가")
    assert screen.errors == ["반영하지 않았습니다 — 1곳이 형식에 맞지 않습니다. 기존 공구 마스터는 그대로입니다."]
    assert screen.bullets == ["날 수: 장착 공구(T번호 있음)는 비워 둘 수 없습니다"]
    assert shop.rows("tool_id", *ti.TOOL_DB_COLUMNS) == before
    screen.fill(**{"날 수 *": 2}).click("공구 추가")                                  # 적어 둔 값은 남아 있다
    assert screen.done == ["공구를 추가했습니다: T30 OSG."]
    row = dict(zip(ti.TOOL_COLUMNS, shop.rows(*ti.TOOL_COLUMNS)[-1]))
    assert {k: ti._cell_out(v) for k, v in row.items() if v is not None} == {
        "tool_code": "T30", "manufacturer": "OSG", "iso14649_class": "TWIST_DRILL", "hand_of_cut": "RIGHT",
        "cutter_diameter": "6.8", "point_angle": "140", "number_of_teeth": "2", "coolant_through": "1", "stock_count": "2"}
    assert (shop.vault / XML_NAME).read_bytes() == ti.export_tool_master_xml()
    # 다음 공구를 위해 칸이 비고 종류는 그대로다
    assert screen.one("text_input", "T번호").value == "" and screen.one("number_input", "직경 Dc (mm) *").value is None
    assert screen.one("selectbox", "공구 종류 (ISO 14649)").value == "twist_drill"


def test_form_adds_a_tool_that_meets_the_standard(shop, screen):
    """탭은 나사 피치 · 챔퍼 산 수처럼 열이 없는 값까지 있어야 표준 공구다. 화면에서 바로 적을 수 있다."""
    screen.do(screen.one("selectbox", "공구 종류 (ISO 14649)").set_value("tapping_cutting_tool"))
    screen.fill(**{"T번호": "T30", "직경 Dc (mm) *": 8.0, "날 수 *": 3, "날장 Lc (mm)": 20.0, "나사 종류 (표준)": "M", "나사 호칭 (표준)": 8.0,
                   "나사 피치 (표준)": 1.25, "챔퍼 산 수 (표준)": 4})
    screen.fill(**{"진입각° (표준)": 45.0} if screen.has("number_input", "진입각° (표준)") else {}).click("공구 추가")
    assert screen.done == ["공구를 추가했습니다: T30."]
    [spec_xml] = shop.rows("spec_xml")[-1]
    [own] = tool_xml.extension_records(spec_xml)["standard_attributes"]
    assert own == {"thread_form_type": "M", "thread_size": "8", "thread_pitch": "1.25", "taper_thread_count": "4"}
    assert tool_xml.tool_conformance({"spec_xml": spec_xml}).missing == ("overall_assembly_length",)       # 비워 둔 게이지 길이만 남는다


def test_form_refuses_an_untouched_form_and_a_taken_number(shop, screen):
    before = shop.everything()
    screen.click("공구 추가")
    assert "적은 값이 없습니다" in screen.errors[0]
    screen.fill(**{"T번호": "T06", "직경 Dc (mm) *": 6.0, "날 수 *": 2}).click("공구 추가")
    assert "T06 에는 이미 다른 공구가 있습니다." in screen.errors[0] and screen.bullets[0].startswith("T번호: T06 (tool_id 6)")
    assert shop.everything() == before


def test_pressing_enter_does_not_save_a_half_filled_form(screen):
    forms = [node.proto.form for node in _walk(screen.at.main) if getattr(node, "type", "") == "form"]
    assert [f.enter_to_submit for f in forms] == [False]


def _walk(block):
    for child in getattr(block, "children", {}).values():
        yield child
        yield from _walk(child)


@pytest.mark.parametrize("fmt", tool_xml.FORMATS)
def test_filled_template_adds_a_tool_with_its_extensions(shop, screen, fmt):
    screen.do(screen.one("selectbox", "공구 종류 (ISO 14649)").set_value("shouldermill"))
    row = tool_xml.new_tool_row("shouldermill", {"tool_code": "T31", "cutter_diameter": "20", "number_of_teeth": "3"})
    element = etree.fromstring(row["spec_xml"])
    element.extend(etree.fromstring(x) for x in (INSERTS, ASSEMBLY))
    before = shop.everything()
    screen.add_by_xml(tool_xml.export_blank_template_xml("shouldermill"))             # 채우지 않은 템플릿
    assert "행 Tool_functional_length: " in screen.bullets[0] and "비어 있습니다" in screen.bullets[0] and shop.everything() == before
    assert any(b.label == "shouldermill.xml 빈 템플릿" for b in screen.at.get("download_button"))
    screen.add_by_xml(etree.tostring(element) if fmt == "v1" else tool_xml.export_tool_xml({"spec_xml": etree.tostring(element, encoding="unicode")}))
    assert screen.done == ["공구를 추가했습니다: T31."]
    assert shop.with_extensions() == {51: ["cutting_components", "assembly"]}


def test_added_tool_reports_the_history_it_was_linked_to(shop, screen):
    with shop.engine.begin() as conn:
        conn.execute(text("INSERT INTO workingstep (workplan_id, step_order, tool_number) VALUES (1, 1, 30), (1, 2, 30)"))
    screen.fill(**{"T번호": "T30", "직경 Dc (mm) *": 6.0, "날 수 *": 2}).click("공구 추가")
    assert "연결할 공구가 없던 가공 이력 2건 · Job 지정 0건을 이 공구에 이었습니다." in screen.done[0]


# ---------------------------------------------------------------------------
# 내려받기 · 목록 · 상세
# ---------------------------------------------------------------------------
def _downloads(screen):
    return {b.label: b for b in screen.at.get("download_button")}


def test_both_downloads_are_the_current_tool_master(shop, screen, monkeypatch):
    shop.extend(7, ASSEMBLY)
    offered = {}
    monkeypatch.setattr(tool_master.st, "download_button", lambda label, data, **options: offered.update({label: (data, options)}))
    screen.do(screen.at)
    csv_data, csv_options = offered["현재 공구 마스터 CSV"]
    xml_data, xml_options = offered["현재 공구 마스터 XML (ISO 14649)"]
    assert csv_data == ti.export_tool_master_csv() == ORIGINAL and xml_data == ti.export_tool_master_xml()
    assert csv_options["file_name"].endswith(".csv") and xml_options["file_name"].endswith(".xml")
    # 내려받은 이름 그대로 감시 폴더 루트에 넣어도 공구 마스터로 알아본다
    assert ti.is_tool_master_file(csv_options["file_name"]) and ti.is_tool_master_file(xml_options["file_name"])

    screen.do(screen.one("selectbox", "XML 형식").set_value("기존 형식 (v3.3.7 까지)"))
    assert offered["현재 공구 마스터 XML (ISO 14649)"][0] == ti.export_tool_master_xml(fmt="v1")


def test_the_standard_part_alone_is_not_a_tool_master(shop, screen, monkeypatch):
    """확장을 뺀 파일에는 표준을 채운 공구만 있다. 감시 폴더에 넣거나 해도 공구 마스터를 바꾸면 안 된다."""
    offered = {}
    monkeypatch.setattr(tool_master.st, "download_button", lambda label, data, **options: offered.update({label: (data, options)}))
    screen.do(screen.one("selectbox", "XML 형식").set_value("표준만 (mdb 확장 제외)"))
    data, options = offered["현재 공구 마스터 XML (ISO 14649)"]
    assert data == ti.export_tool_master_xml(standard_only=True) and b"mdb" not in data
    assert options["file_name"] == ti.STANDARD_ONLY_FILENAME and not ti.is_tool_master_file(options["file_name"])
    assert any("다시 올리지 마세요" in c.value for c in screen.at.caption)


def test_csv_can_be_downloaded_when_the_xml_cannot(shop, screen):
    """드릴에 코너 R 을 적은 행처럼 XML 로 적을 수 없는 값이 DB 에 있을 때."""
    shop.update(11, corner_radius=1, spec_xml=None)
    screen.do(screen.at)
    assert list(_downloads(screen)) == ["현재 공구 마스터 CSV"]
    assert any("XML (ISO 14649) 을 내보내지 못했습니다: corner_radius: <twist_drill> 에는 없는 칸" in c.value for c in screen.at.caption)


@pytest.mark.parametrize("missing, shown", [((), XML_NAME), ((XML_NAME,), CSV_NAME), ((XML_NAME, CSV_NAME), None)])
def test_vault_copy_is_the_xml_when_there_is_one(shop, screen, missing, shown):
    for name in missing:
        (shop.vault / name).unlink()
    screen.do(screen.at)
    [caption] = [c.value for c in screen.at.caption if "보관소 보관본" in c.value]
    assert (f"archive_vault/{shown}` · 최종 갱신" in caption) if shown else ("아직 없습니다" in caption)


def test_picked_tool_shows_its_xml_and_extensions(shop, screen, pick):
    assert not screen.at.code and any("행 맨 왼쪽 칸" in c.value for c in screen.at.caption)
    shop.extend(7, INSERTS, ASSEMBLY, CUTTING_DATA)
    pick(6)
    screen.do(screen.at)
    [detail] = [e for e in screen.at.status if e.label.startswith("T07")]            # 아이콘이 있는 expander 를 AppTest 는 status 라 부른다
    assert detail.label == "T07 · SHOULDERMILL · Sandvik Coromant · R390-016A16-11L"
    stored = shop.rows("spec_xml")[6][0]
    assert [c.value for c in detail.code] == [tool_xml.export_tool_xml({"spec_xml": stored}).decode().rstrip(), stored]
    assert {c.language for c in detail.code} == {"xml"}
    assert any("ISO 14649-111: 빠진 값 — " in c.value or "모두 갖춤" in c.value for c in detail.caption)
    assert [m.value for m in detail.markdown] == ["**인서트**", "**홀더**", "**추천 절삭조건**"]
    assert [t.value.to_dict("records") for t in detail.table] == [
        [{"번호": "INS1", "인서트 형번": "R390-11T308M-PM"}], [{"홀더 형번": "BT40-ER32"}],
        [{"소재": "AL6061", "Vc (m/min)": "200~450", "fz (mm/tooth)": "~0.1"}]]


def test_picked_row_follows_the_view(shop, screen, pick):
    """'미장착 재고' 의 첫 행은 전체 목록의 첫 행이 아니다."""
    pick(0)
    screen.do(screen.one("radio", "보기").set_value("미장착 재고"))
    first = next(xml for code, xml in shop.rows("tool_code", "spec_xml") if code is None)
    assert screen.at.code[1].value == first and len(screen.at.code) == 2
    assert any(c.value.endswith(tool_xml.tool_conformance({"spec_xml": first}).told) for c in screen.at.caption)
    assert any("적혀 있지 않습니다" in c.value for c in screen.at.caption)


def test_picked_row_that_is_gone_shows_nothing(shop, screen, pick):
    pick(49)
    screen.do(screen.at)
    assert len(screen.at.code) == 2
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM tool WHERE tool_id = 50"))
    screen.do(screen.at)
    assert not screen.at.code


def test_tool_without_xml_says_so(shop, screen, pick):
    shop.update(1, spec_xml=None)
    pick(0)
    screen.do(screen.at)
    assert not screen.at.code and any("XML 이 비어 있습니다" in w.value for w in screen.at.warning)


def _conformance(screen):
    [found] = [e for e in screen.at.status if e.label.startswith("ISO 14649-111 표준 충족")]
    return found


def test_which_tools_fall_short_of_the_standard(shop, screen):
    """모자란 값은 지어내지 않는다. 어느 공구에 무엇이 없는지 화면에서 바로 보여야 채울 수 있다."""
    mounted = [dict(zip(ti.TOOL_COLUMNS, row)) for row in shop.rows(*ti.TOOL_COLUMNS) if row[0]]
    specs = {code: xml for code, xml in shop.rows("tool_code", "spec_xml") if code}
    told = {code: tool_xml.tool_conformance({"spec_xml": xml}) for code, xml in specs.items()}
    short = {code: verdict.told for code, verdict in told.items() if verdict.status != tool_xml_v2.COMPLETE}
    box = _conformance(screen)
    assert box.label == f"ISO 14649-111 표준 충족: 장착 공구 {sum(v.status != 'not_standard' for v in told.values())}개 가운데 {len(mounted) - len(short)}개"
    table = box.dataframe[0].value
    assert dict(zip(table["T번호"], table["표준에 모자란 것"])) == short and list(table["T번호"]) == sorted(short)
    assert "게이지 길이" in short["T01"]
    shop.update(1, spec_xml=None)
    assert "이 공구의 XML 이 비어 있습니다" in set(_conformance(screen.do(screen.at)).dataframe[0].value["표준에 모자란 것"])


def test_empty_tool_master_can_still_be_filled(shop, screen):
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM tool"))
    screen.do(screen.at)
    assert any("등록된 공구가 없습니다" in w.value for w in screen.at.warning)
    assert screen.replace("공구.csv", ORIGINAL).done and ti.export_tool_master_csv() == ORIGINAL


# ---------------------------------------------------------------------------
# 'DB 테이블' 에서 공구를 고쳐 저장하기
# ---------------------------------------------------------------------------
def _save_edit():
    import streamlit as st
    from components import db_explorer
    st.session_state.setdefault("original_df_tool", db_explorer.TEST_TABLE)
    db_explorer.db_auth_and_save_dialog(None, "tool", ["tool_id"], db_explorer.TEST_EDITS, [], [])


@pytest.mark.parametrize("edits, diameter, problem", [
    ({6: {"cutter_diameter": 18}}, "18", None),
    ({10: {"corner_radius": 1}}, None, "T16"),
])
def test_editing_a_tool_in_the_db_table_updates_its_xml(shop, monkeypatch, edits, diameter, problem):
    shop.extend(7, ASSEMBLY)
    monkeypatch.setattr(db_explorer, "create_engine", lambda _url: shop.engine)
    table = pd.DataFrame({"tool_id": [i for i, in shop.rows("tool_id")]}, dtype=object)   # sqlite 는 numpy 정수를 받지 못한다
    monkeypatch.setattr(db_explorer, "TEST_TABLE", table, raising=False)
    monkeypatch.setattr(db_explorer, "TEST_EDITS", edits, raising=False)
    at = AppTest.from_function(_save_edit, default_timeout=30).run()
    assert not at.exception, at.exception
    at.text_input[1].set_value("비밀번호")
    at.button[0].click().run()
    assert not at.error, at.error
    [index] = edits
    xml = shop.rows("spec_xml")[index][0]
    if diameter:
        assert f"<cutter_diameter>{diameter}</cutter_diameter>" in xml and "<assembly>" in xml
        assert at.session_state[db_explorer.TOOL_XML_PROBLEMS_KEY] == []
    else:                                       # XML 로 적을 수 없으면 옛 XML 을 남기지 않고, 이유를 다음 화면에 보인다
        assert xml is None
        [reason] = at.session_state[db_explorer.TOOL_XML_PROBLEMS_KEY]
        assert reason.startswith(problem) and "corner_radius: <twist_drill> 에는 없는 칸" in reason
