"""공구 마스터 파일 ↔ DB ↔ 보관소: XML 로 바꾸고 내보내기, CSV 로 바꿀 때의 확장 영역, 감시 폴더, Job 공구 지정.

공구 하나를 XML 로 적고 읽는 규칙은 test_tool_xml.py 가 본다. 여기서는 tool_inserter 의 교체 · 보관 · 감시 폴더 반영과
수집기 · 복원 도구 · tool_assignment 가 그 XML 을 쓰는 자리를 본다.

실제 MySQL · 보관소 · 감시 폴더는 쓰지 않는다 (인메모리 SQLite, 임시 폴더).
"""
import csv
import io
import json
import os
import re
import sys
from decimal import Decimal

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

import data_insert_recognization as collector
import restore_from_vault
import tool_assignment as ta
import tool_inserter as ti
import tool_xml
import vault_layout
from DB.database import Base
from DB.models import Job, Part, Tool, Workingstep, Workplan
from stepnc_binding import MDB_NS
from xml_safe import canonical_sha256

PROJECT = os.path.dirname(backend_dir)
TOOL_CSV = os.path.join(PROJECT, "docs", "tool_iso14649.csv")
CATALOG_SAMPLE = os.path.join(PROJECT, "docs", "schemas", "examples", "tool_catalog_milling_sample.xml")
XML_NAME, CSV_NAME = "공구 마스터.xml", "공구 마스터.csv"
MDB = f"{{{MDB_NS}}}"                                       # 표준 형식에서 연구실 값이 들어 있는 이름공간
ASSEMBLY = "<assembly><holder_type>BT40-ER32</holder_type></assembly>"
tool = Tool.__table__

with open(TOOL_CSV, "rb") as _f:
    ORIGINAL = _f.read()


class Shop:
    """docs/tool_iso14649.csv 50개가 들어 있는 DB 와 빈 보관소 · 감시 폴더."""

    def __init__(self, tmp_path):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        event.listen(self.engine, "before_cursor_execute", self._mysql_only, retval=True)
        with self.engine.begin() as conn:
            # 'ON UPDATE CURRENT_TIMESTAMP' 는 MySQL 문법이라 뺀다
            conn.exec_driver_sql(str(CreateTable(tool).compile(self.engine)).replace(" ON UPDATE CURRENT_TIMESTAMP", ""))
        Base.metadata.create_all(self.engine)
        self.vault, self.watch = tmp_path / "vault", tmp_path / "watch"
        self.vault.mkdir()
        self.watch.mkdir()

    @staticmethod
    def _mysql_only(conn, cursor, sql, parameters, context, executemany):
        skip = sql.startswith("SET FOREIGN_KEY_CHECKS") or "AUTO_INCREMENT" in sql
        return ("SELECT 1" if skip else sql), parameters

    def rows(self, *names):
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(select(*(tool.c[n] for n in names)).order_by(tool.c.tool_id))]

    def update(self, tool_id, **values):
        with self.engine.begin() as conn:
            conn.execute(tool.update().where(tool.c.tool_id == tool_id).values(**values))

    def extend(self, tool_id, *extensions):
        """그 공구에 확장 영역을 넣는다 (XML 로 올린 것과 같은 상태)."""
        with self.engine.connect() as conn:
            row = dict(conn.execute(select(tool).where(tool.c.tool_id == tool_id)).mappings().one())
        element = tool_xml.tool_dict_to_xml_element(row)
        element.extend(etree.fromstring(x) for x in extensions)
        self.update(tool_id, **tool_xml.spec_xml_columns(row, extensions_from=element))

    def with_extensions(self):
        return {i: tool_xml.extension_names({"spec_xml": xml}) for i, xml in self.rows("tool_id", "spec_xml")
                if tool_xml.extension_names({"spec_xml": xml})}

    def everything(self):
        """DB 의 공구와 보관소 파일 (바뀐 것이 없는지 견줄 값)."""
        return self.rows(*(c.name for c in tool.c)), {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                                                      for p in self.vault.iterdir()}

    def put(self, name, data, age=0):
        """감시 폴더에 파일을 놓는다. age 초 전에 저장한 파일이다."""
        path = self.watch / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        saved = path.stat().st_mtime - age
        os.utime(path, (saved, saved))
        return str(path)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    shop = Shop(tmp_path)
    monkeypatch.setattr(ti, "engine", shop.engine)
    monkeypatch.setattr(ti, "SessionLocal", sessionmaker(bind=shop.engine, autoflush=False))
    monkeypatch.setattr(ti, "get_vault_path", lambda *parts: str(shop.vault.joinpath(*parts)))
    assert ti.parse_and_insert_tools(TOOL_CSV).ok
    return shop


def _edit_csv(data, line, **cells):
    """CSV 의 line 행(헤더가 1행)에서 몇 칸을 바꾼다. cells 가 없으면 그 행을 지운다."""
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    if cells:
        for column, value in cells.items():
            rows[line - 1][rows[0].index(column)] = value
    else:
        del rows[line - 1]
    out = io.StringIO(newline="")
    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# 1. 왕복과 교체
# ---------------------------------------------------------------------------
def test_fifty_tools_survive_csv_db_xml_db_csv(shop, tmp_path):
    """완료 기준: CSV -> DB -> XML -> DB -> CSV 가 바이트까지 같고, XML 도 다시 내보내면 같은 바이트다."""
    everything = shop.rows(*ti.TOOL_DB_COLUMNS)
    exported = ti.export_tool_master_xml()
    assert ti.export_tool_master_csv() == ORIGINAL
    path = tmp_path / "올릴 파일.xml"
    path.write_bytes(exported)
    result = ti.parse_and_insert_tools(str(path))
    assert result.ok and (result.inserted, result.deleted, result.mounted) == (50, 50, 18)
    assert ti.export_tool_master_csv() == ORIGINAL and ti.export_tool_master_xml() == exported
    assert shop.rows(*ti.TOOL_DB_COLUMNS) == everything


def test_every_way_in_fills_the_xml_columns(shop):
    """INSERT 가 21개 열만 넣으면 도메인은 UNKNOWN, XML 은 NULL 로 남는다."""
    for domain, xml, version, sha in shop.rows(*ti.TOOL_XML_COLUMNS):
        assert xml and version == "1.0" and sha == canonical_sha256(xml)
        assert domain == etree.fromstring(xml).get("domain")
    assert [d for (d,) in shop.rows("tool_domain")].count("MILLING") == 47


def test_xml_file_replaces_the_extensions_too(shop, tmp_path):
    assert ti.parse_and_insert_tools(CATALOG_SAMPLE).ok
    assert shop.with_extensions() == {2: ["assembly", "recommended_cutting_data"], 3: ["cutting_components"],
                                      5: ["cutting_components"]}
    # XML 에서 지웠으면 DB 에서도 지운다 (CSV 와 달리 승계하지 않는다)
    root = etree.fromstring(ti.export_tool_master_xml())
    [node] = [box for box in root.iter(f"{MDB}assembly") if box.getparent().get("tool_class") == "ENDMILL"]
    node.getparent().remove(node)
    path = tmp_path / "고친 카탈로그.xml"
    path.write_bytes(etree.tostring(root, encoding="UTF-8", xml_declaration=True))
    result = ti.parse_and_insert_tools(str(path))
    assert result.ok and result.extensions_kept == 0
    assert shop.with_extensions()[2] == ["recommended_cutting_data"]


def test_export_in_natural_order_lists_mounted_tools_first(shop):
    def codes(data):                                             # 확장의 mdb:tool 이 공구 순서대로 적힌다. 읽을 때도 그 순서다
        return [row["tool_code"] for row in tool_xml.parse_tool_catalog_xml(data)]
    shop.update(1, tool_code="T30")
    shop.update(40, tool_code="T01", iso14649_class="ENDMILL", cutter_diameter=1, number_of_teeth=2)
    with shop.engine.begin() as conn:
        assert ti.backfill_spec_xml(conn) == (2, [])
    file_order = [code for (code,) in shop.rows("tool_code")]
    assert (file_order[0], file_order[39]) == ("T30", "T01") and codes(ti.export_tool_master_xml()) == file_order
    natural = codes(ti.export_tool_master_xml(natural_order=True))
    assert natural == sorted(filter(None, file_order)) + [None] * file_order.count(None)


def test_export_warns_about_tools_without_xml(shop, capsys):
    before = ti.export_tool_master_xml()
    shop.update(6, spec_xml=None)
    capsys.readouterr()
    assert ti.export_tool_master_xml() == before
    assert "제원으로 새로 적었습니다: T06 (tool_id 6)" in capsys.readouterr().out


@pytest.mark.parametrize("line, cells, problem", [
    (17, {"corner_radius": "0.2"}, "17행 corner_radius: <touch_probe> 에는 없는 칸인데 값이 있습니다"),
    (7, {"memo": "첫 줄\x0b둘째 줄"}, "7행 memo: XML 에 적을 수 없는 글자(U+000B)가 있습니다"),
    (7, {"stock_count": "Infinity"}, "7행 stock_count: 0 이상의 정수여야 합니다 ('Infinity')"),
    (7, {"stock_count": "2147483648"}, "7행 stock_count: 2147483647 이하여야 합니다 ('2147483648')"),
    (7, dict.fromkeys(ti.TOOL_COLUMNS, ""), None),
], ids=["그 공구에 없는 칸", "제어 문자", "무한대", "INT 범위 밖", "빈 줄은 건너뛴다"])
def test_csv_rows_that_xml_cannot_hold_are_refused(shop, line, cells, problem, tmp_path):
    before = shop.everything()
    path = tmp_path / "고친 파일.csv"
    path.write_bytes(_edit_csv(ORIGINAL, line, **cells))
    if problem is None:
        assert len(ti.parse_tool_master(str(path))) == 49
        return
    result = ti.parse_and_insert_tools(str(path))
    assert not result.ok and result.problems == [problem]
    assert shop.everything() == before


def test_a_row_with_only_a_tool_id_is_refused(tmp_path):
    path = tmp_path / "빈 공구.csv"
    path.write_text(f"tool_id,{','.join(ti.TOOL_COLUMNS)}\n1,,WIDIN{',' * 19}\n2{',' * 21}\n", encoding="utf-8")
    with pytest.raises(ti.ToolMasterError) as caught:
        ti.parse_tool_master(str(path))
    assert caught.value.problems == ["3행: 값이 하나도 없는 공구입니다"]


@pytest.mark.parametrize("data", [
    b"<tool_catalog><endmill>",
    b'<!DOCTYPE t [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]><tool_catalog>&x;</tool_catalog>',
    b'<tool_catalog schema_version="1.0" standard="ISO-14649-111"/>',
    b"<WorkModel/>",
], ids=["문법", "외부 엔티티", "빈 카탈로그", "장비 XML"])
def test_a_bad_xml_file_changes_nothing(shop, data, tmp_path):
    before = shop.everything()
    path = tmp_path / "공구 마스터.xml"
    path.write_bytes(data)
    result = ti.parse_and_insert_tools(str(path))
    assert not result.ok and result.problems is not None and shop.everything() == before


# ---------------------------------------------------------------------------
# 2. CSV 로 바꿀 때의 확장 영역
# ---------------------------------------------------------------------------
def test_csv_with_new_stock_counts_keeps_the_extensions(shop, tmp_path):
    shop.extend(7, ASSEMBLY)
    kept = shop.rows("spec_xml")[6][0]
    path = tmp_path / "재고 실사.csv"
    path.write_bytes(_edit_csv(ti.export_tool_master_csv(), 8, stock_count="99", tool_code="T40"))
    result = ti.parse_and_insert_tools(str(path))
    assert result.ok and result.extensions_kept == 1 and shop.with_extensions() == {7: ["assembly"]}
    assert shop.rows("spec_xml")[6][0] == kept.replace("<stock_count>1<", "<stock_count>99<").replace(">T07<", ">T40<")


@pytest.mark.parametrize("cells", [{"number_of_teeth": "3"}, {}], ids=["제원이 바뀜", "공구가 없어짐"])
def test_csv_that_would_drop_extensions_is_refused_unless_confirmed(shop, cells, tmp_path):
    shop.extend(7, ASSEMBLY)
    before = shop.everything()
    path = tmp_path / "새 목록.csv"
    path.write_bytes(_edit_csv(ORIGINAL, 8, **cells))
    result = ti.parse_and_insert_tools(str(path))
    assert not result.ok and result.message.startswith("공구 1개의 인서트")
    assert result.problems[0] == "T07 R390-016A16-11L (tool_id 7): assembly"
    assert shop.everything() == before

    result = ti.parse_and_insert_tools(str(path), allow_drop_extensions=True)
    assert result.ok and result.extensions_kept == 0 and shop.with_extensions() == {}


def test_a_failed_replacement_leaves_everything(shop, monkeypatch, tmp_path):
    """새 행을 넣은 뒤 재연결에서 실패해도 옛 공구 마스터가 남는다."""
    before = shop.everything()
    monkeypatch.setattr(ta, "relink_job_tool_assignments", lambda conn: 1 / 0)
    result = ti.parse_and_insert_tools(CATALOG_SAMPLE)
    assert not result.ok and "division by zero" in result.message and shop.everything() == before


# ---------------------------------------------------------------------------
# 3. 보관소
# ---------------------------------------------------------------------------
def test_vault_gets_both_files_after_a_replacement(shop):
    assert {p.name for p in shop.vault.iterdir()} == {XML_NAME, CSV_NAME}
    assert (shop.vault / XML_NAME).read_bytes() == ti.export_tool_master_xml()
    assert (shop.vault / CSV_NAME).read_bytes() == ORIGINAL


def test_csv_copy_is_never_newer_than_the_original(shop, monkeypatch, capsys):
    """XML(정본)을 쓰지 못했는데 CSV 만 새것이면, 복원할 때 옛 공구 마스터가 돌아온다."""
    before = shop.everything()[1]
    shop.update(6, stock_count=77)
    real = os.replace

    def locked(name):
        def replace(src, dest):
            if os.path.basename(dest) == name:
                raise PermissionError(13, "다른 프로그램이 파일을 쓰고 있습니다", dest)
            return real(src, dest)
        return replace

    with monkeypatch.context() as patched:
        patched.setattr(ti.os, "replace", locked(XML_NAME))
        assert ti.archive_tool_master() is None
    assert shop.everything()[1] == before and "보관 실패" in capsys.readouterr().out

    with monkeypatch.context() as patched:                       # 엑셀에서 CSV 를 열어 둔 채 바꾼 경우
        patched.setattr(ti.os, "replace", locked(CSV_NAME))
        assert ti.archive_tool_master() == str(shop.vault / XML_NAME)
    after = shop.everything()[1]
    assert set(after) == {XML_NAME, CSV_NAME} and after[CSV_NAME] == before[CSV_NAME]
    assert after[XML_NAME][0] == ti.export_tool_master_xml() and "닫아 주세요" in capsys.readouterr().out


def test_vault_from_an_older_version_gets_its_xml_with_the_csv_time(shop):
    shop.extend(6, ASSEMBLY)                                                       # CSV 와 21개 열이 같으면 DB 의 것을 쓴다
    (shop.vault / XML_NAME).unlink()
    csv_copy = shop.vault / CSV_NAME
    os.utime(csv_copy, ns=(1_700_000_000_123_456_700,) * 2)
    assert ti.ensure_vault_tool_master_xml() == str(shop.vault / XML_NAME)
    assert (shop.vault / XML_NAME).stat().st_mtime_ns == csv_copy.stat().st_mtime_ns
    made = (shop.vault / XML_NAME).read_bytes()
    assert made == ti.export_tool_master_xml() and b"<mdb:assembly>" in made
    assert ti.ensure_vault_tool_master_xml() is None                               # 두 번째부터는 할 일이 없다


def test_missing_vault_xml_comes_from_the_vault_when_the_db_differs(shop, capsys):
    """공구 목록을 비운 DB 로 만들면 보관소의 공구 마스터까지 빈 것이 된다."""
    expected = ti.export_tool_master_xml()
    (shop.vault / XML_NAME).unlink()
    with shop.engine.begin() as conn:
        conn.execute(tool.delete())
    assert ti.ensure_vault_tool_master_xml() and (shop.vault / XML_NAME).read_bytes() == expected

    (shop.vault / XML_NAME).unlink()
    (shop.vault / CSV_NAME).write_text("공구 종류,회사명\n", encoding="utf-8")
    capsys.readouterr()
    assert ti.ensure_vault_tool_master_xml() is None and not (shop.vault / XML_NAME).exists()
    assert "만들지 못했습니다: 옛 실험실 공구 시트" in capsys.readouterr().out
    (shop.vault / CSV_NAME).unlink()
    assert ti.ensure_vault_tool_master_xml() is None and list(shop.vault.iterdir()) == []


# ---------------------------------------------------------------------------
# 4. 감시 폴더
# ---------------------------------------------------------------------------
def test_same_content_is_not_applied_again(shop, capsys):
    before = shop.everything()
    for name, data in ((XML_NAME, ti.export_tool_master_xml()), (CSV_NAME, ORIGINAL)):
        assert ti.sync_from_watch_folder(shop.put(name, data)).message == "이미 반영된 내용입니다."
    assert shop.everything() == before


@pytest.mark.parametrize("fmt", tool_xml.FORMATS)
def test_a_file_that_differs_only_in_extensions_is_applied(shop, fmt):
    """21개 열은 그대로고 홀더만 적은 파일. CSV 바이트만 견주면 '이미 반영됨' 으로 버린다."""
    root = etree.fromstring(ti.export_tool_master_xml(fmt=fmt))
    (list(root.iter(f"{MDB}tool")) if fmt == "v2" else root)[5].append(
        etree.fromstring(ASSEMBLY.replace("<assembly>", f'<assembly xmlns="{MDB_NS}">') if fmt == "v2" else ASSEMBLY))
    path = shop.put(XML_NAME, etree.tostring(root, encoding="UTF-8"), age=-5)
    result = ti.sync_from_watch_folder(path)
    assert result.ok and result.inserted == 50 and shop.with_extensions() == {6: ["assembly"]}
    assert ti.export_tool_master_csv() == ORIGINAL
    assert ti.sync_from_watch_folder(path).message == "이미 반영된 내용입니다."


def test_a_csv_in_the_watch_folder_never_wipes_extensions(shop):
    """확장 영역이 있는 공구 마스터에 같은 21개 열의 CSV 가 남아 있어도 지우지 않는다."""
    shop.extend(7, ASSEMBLY)
    ti.archive_tool_master()
    before = shop.everything()
    assert ti.sync_from_watch_folder(shop.put(CSV_NAME, ORIGINAL)).message == "이미 반영된 내용입니다."
    refused = ti.sync_from_watch_folder(shop.put(CSV_NAME, _edit_csv(ORIGINAL, 8), age=-5))
    assert not refused.ok and refused.problems[0].endswith("assembly") and shop.everything() == before


@pytest.mark.parametrize("missing", [None, XML_NAME], ids=["정본과 비교", "정본이 없으면 CSV 와 비교"])
def test_a_file_older_than_the_vault_copy_is_not_applied(shop, missing):
    if missing:
        (shop.vault / missing).unlink()
    before = shop.everything()
    old = etree.fromstring(ti.export_tool_master_xml(fmt="v1"))
    del old[10:]
    result = ti.sync_from_watch_folder(shop.put(XML_NAME, etree.tostring(old), age=3600))
    assert not result.ok and "오래된 파일" in result.message and shop.everything() == before
    assert ti.sync_from_watch_folder(shop.put(XML_NAME, etree.tostring(old), age=-5)).inserted == 10


def test_waiting_file_is_applied_after_the_vault_xml_is_made(shop):
    """업그레이드 직후: 보관소 XML 을 지금 시각으로 만들면, 서비스를 끈 사이 놓아 둔 새 파일이 버려진다."""
    (shop.vault / XML_NAME).unlink()
    an_hour_ago = os.stat(shop.vault / CSV_NAME).st_mtime - 3600
    os.utime(shop.vault / CSV_NAME, (an_hour_ago, an_hour_ago))
    waiting = shop.put(CSV_NAME, _edit_csv(ORIGINAL, 7, stock_count="42"), age=60)
    ti.ensure_vault_tool_master_xml()
    assert ti.sync_from_watch_folder(waiting).ok and shop.rows("stock_count")[5] == (42,)


@pytest.fixture
def handler(shop, monkeypatch):
    """감시 폴더만 보는 수집기. 공구 마스터로 넘긴 파일과 나머지 파서로 넘긴 파일을 적어 둔다."""
    handler = collector.MachiningDataHandler(watch_dir=str(shop.watch))
    handler.applied, handler.parsed = [], []
    monkeypatch.setattr(collector, "sync_from_watch_folder", lambda p: handler.applied.append(os.path.basename(p)))
    for name in ("parse_xml", "parse_roughness", "parse_log", "parse_nc", "parse_tdms", "parse_cad"):
        monkeypatch.setattr(collector, name, lambda *a, _name=name, **k: handler.parsed.append(_name))
    monkeypatch.setattr(handler, "wait_for_file_ready", lambda path: True)
    return handler


def test_collector_takes_the_tool_master_only_from_the_root(shop, handler, capsys):
    """Job 폴더에 참고로 넣어 둔 사본이 공구 마스터를 통째로 바꾸면 안 된다. 다른 자료로도 읽지 않는다."""
    catalog = ti.export_tool_master_xml()
    for name, data in ((XML_NAME, catalog), (CSV_NAME, ORIGINAL)):
        handler.handle_file(shop.put(f"Proj/Part/1/{name}", data))
        assert "바로 아래에 놓은 파일만" in capsys.readouterr().out
        assert handler.applied == handler.parsed == []
        handler.handle_file(shop.put(name, data))
        assert handler.applied.pop() == name
    assert handler.parsed == []


def test_collector_root_check_ignores_case_and_separators(shop, handler):
    path = shop.put(XML_NAME, ti.export_tool_master_xml())
    handler.handle_file(path.upper().replace("\\", "/"))
    assert len(handler.applied) == 1


def test_collector_refuses_other_xml_named_like_a_tool_master(shop, handler, capsys):
    handler.handle_file(shop.put(XML_NAME, b"<WorkModel><ToolNumbers/></WorkModel>"))
    handler.handle_file(shop.put("tool_iso14649.xml", "XML 이 아닌 글".encode()))
    assert handler.applied == handler.parsed == [] and capsys.readouterr().out.count("ISO 14649-111 공구 파일이나 옛 형식(<tool_catalog>)의 XML 만") == 2


def test_the_sample_catalog_in_the_watch_folder_is_not_a_tool_master(shop, handler):
    """예제를 감시 폴더에 복사하는 순간 공구 마스터가 일곱 개로 바뀌는 일을 막는다."""
    with open(CATALOG_SAMPLE, "rb") as f:
        path = shop.put("tool_catalog_milling_sample.xml", f.read())
    assert not ti.is_tool_master_file(path)
    handler.handle_file(path)
    assert handler.applied == []


def test_a_file_that_was_not_ready_is_tried_again(shop, handler, monkeypatch):
    path = shop.put(XML_NAME, ti.export_tool_master_xml())
    with monkeypatch.context() as patched:
        patched.setattr(handler, "wait_for_file_ready", lambda p: False)
        handler.handle_file(path)
    assert handler.applied == []
    handler.handle_file(path)
    handler.handle_file(path)
    assert handler.applied == [XML_NAME]


def test_startup_scan_prefers_the_xml_tool_master(shop, capsys):
    """이름순으로는 CSV 가 먼저다. 둘 다 넘기면 XML 이 '보관본보다 오래된 파일' 이 되어 확장 영역을 잃는다."""
    def scan():
        return [os.path.relpath(p, shop.watch).replace("\\", "/") for p in collector.files_at_startup(str(shop.watch))]
    shop.put(CSV_NAME, ORIGINAL)
    shop.put("Proj/Part/1/O0911.nc", b"")
    shop.put(f"Proj/Part/1/{CSV_NAME}", ORIGINAL)
    assert scan() == [CSV_NAME, "Proj/Part/1/O0911.nc", f"Proj/Part/1/{CSV_NAME}"]
    shop.put(XML_NAME, b"<WorkModel/>")                          # 공구 마스터가 아닌 XML 때문에 CSV 를 건너뛰지 않는다
    assert CSV_NAME in scan()
    shop.put(XML_NAME, ti.export_tool_master_xml())
    capsys.readouterr()
    assert scan() == [XML_NAME, "Proj/Part/1/O0911.nc", f"Proj/Part/1/{CSV_NAME}"]
    assert "건너뜁니다" in capsys.readouterr().out
    shop.put(f"Proj/Part/1/{XML_NAME}", ti.export_tool_master_xml())               # 하위 폴더는 이 규칙과 관계없다
    assert {f"Proj/Part/1/{CSV_NAME}", f"Proj/Part/1/{XML_NAME}"} < set(scan())


def test_startup_scan_survives_a_locked_file(shop, monkeypatch):
    def locked(path):
        raise PermissionError(13, "다른 프로그램이 파일을 쓰고 있습니다", path)
    shop.put(CSV_NAME, ORIGINAL)
    shop.put(XML_NAME, b"")
    monkeypatch.setattr(vault_layout, "peek_root_tag", locked)
    assert len(list(collector.files_at_startup(str(shop.watch)))) == 2


def test_restoring_an_emptied_tool_master_brings_the_extensions_back(shop, monkeypatch):
    """초기화 -> 보관소에서 복원 -> 수집기 시작. 확장 영역까지 돌아와야 한다."""
    shop.extend(7, ASSEMBLY)
    ti.archive_tool_master()
    before = shop.rows(*ti.TOOL_DB_COLUMNS)
    with shop.engine.begin() as conn:
        conn.execute(tool.delete())
    monkeypatch.setattr(restore_from_vault, "VAULT_ROOT", str(shop.vault))
    monkeypatch.setattr(restore_from_vault, "RAW_DATA_ROOT", str(shop.watch))
    monkeypatch.setattr(restore_from_vault, "ensure_vault_root", lambda: (True, ""))
    assert [os.path.basename(dest) for _src, dest, _state in restore_from_vault.plan_restore()] == [XML_NAME]
    assert restore_from_vault.main(["--apply"]) == 0
    assert os.listdir(shop.watch) == [XML_NAME]
    for path in collector.files_at_startup(str(shop.watch)):
        assert ti.sync_from_watch_folder(path).ok
    assert shop.rows(*ti.TOOL_DB_COLUMNS) == before and shop.with_extensions() == {7: ["assembly"]}


def test_restoring_an_older_vault_still_brings_the_csv(shop, monkeypatch):
    (shop.vault / XML_NAME).unlink()
    (shop.vault / "Proj").mkdir()
    (shop.vault / "Proj" / CSV_NAME).write_bytes(b"")
    monkeypatch.setattr(restore_from_vault, "VAULT_ROOT", str(shop.vault))
    monkeypatch.setattr(restore_from_vault, "RAW_DATA_ROOT", str(shop.watch))

    def planned():
        return {os.path.relpath(dest, shop.watch).replace("\\", "/") for _src, dest, _state in
                restore_from_vault.plan_restore()}
    assert planned() == {CSV_NAME, f"Proj/{CSV_NAME}"}
    ti.archive_tool_master()
    assert planned() == {XML_NAME, f"Proj/{CSV_NAME}"}                             # 루트의 CSV 만 뺀다


# ---------------------------------------------------------------------------
# 5. Job 공구 지정
# ---------------------------------------------------------------------------
@pytest.fixture
def job(shop):
    """T06 · T07 을 부르는 Job 하나. plan(칸 -> 값) 으로 워크플랜을 바꾼다."""
    db = sessionmaker(bind=shop.engine)()
    part = Part(part_name="Part", project_code="Proj", material_code="AL6061")
    db.add(part)
    db.flush()
    plan = Workplan(part_code=part.part_code, program_code="O0911.nc", nc_hash="00183ad8")
    db.add(plan)
    db.flush()
    for order, number in enumerate((6, 7), start=1):
        db.add(Workingstep(workplan_id=plan.workplan_id, step_order=order, tool_number=number, tool_id=number,
                           xml_tool_code=f"T{number:02d}"))
    made = Job(workplan_id=plan.workplan_id, work_id="A", source_folder="Proj/Part/1")
    db.add(made)
    db.commit()
    job_id = made.job_id
    db.close()
    return job_id


def _assigned(shop, number):
    with shop.engine.connect() as conn:
        return conn.execute(text("SELECT tool_id, tool_spec_xml FROM job_tool_assignment WHERE tool_number = :n"),
                            {"n": number}).one()


def test_assignment_keeps_the_xml_of_that_moment(shop, job, tmp_path):
    shop.extend(7, ASSEMBLY)
    stored = shop.rows("spec_xml")[6][0]
    with shop.engine.begin() as conn:
        assert ta.save_assignments(conn, job, {6: None, 7: 7}) == [6, 7]
    assert _assigned(shop, 7) == (7, stored) and "<assembly>" in stored
    assert _assigned(shop, 6) == (None, None)
    path = tmp_path / "비운 목록.csv"
    path.write_bytes(_edit_csv(ORIGINAL, 8))
    result = ti.parse_and_insert_tools(str(path), allow_drop_extensions=True)
    assert (result.job_linked, result.job_unlinked) == (0, 1) and _assigned(shop, 7) == (None, stored)
    with shop.engine.begin() as conn:                                             # 다시 지정하면 새 공구의 것으로 바뀐다
        ta.save_assignments(conn, job, {7: 1})
    assert _assigned(shop, 7)[1] == shop.rows("spec_xml")[0][0]


def _twins(*lines):
    """제원이 같은 숄더밀들. (T번호, 인서트) 마다 한 개."""
    return [f"""<shouldermill schema_version="1.0" domain="MILLING"><identification>{f'<tool_code>{code}</tool_code>' if code else ''}
        <model_code>R390</model_code></identification>
        <geometry><cutter_diameter>16</cutter_diameter><number_of_teeth>2</number_of_teeth></geometry>
        {f'<cutting_components><cutting_component><insert_code>{insert}</insert_code></cutting_component></cutting_components>'
         if insert else ''}<shopfloor><memo>{memo}</memo></shopfloor></shouldermill>""" for code, insert, memo in lines]


def _load(shop, tmp_path, tools):
    path = tmp_path / "쌍둥이.xml"
    path.write_text(f'<tool_catalog schema_version="1.0" standard="ISO-14649-111">{"".join(tools)}</tool_catalog>',
                    encoding="utf-8")
    result = ti.parse_and_insert_tools(str(path))
    assert result.ok, result.problems
    return result


def test_relink_tells_twins_apart_by_their_inserts(shop, job, tmp_path):
    """바디가 같고 인서트만 다른 공구 둘. T번호를 서로 바꾸고 비고를 고쳐도 지정은 그 인서트를 따라간다."""
    _load(shop, tmp_path, _twins(("T07", "PM", ""), ("T08", "PL", "")))
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {7: 1})
    result = _load(shop, tmp_path, _twins(("T07", "PL", "바뀜"), ("T08", "PM", "바뀜")))
    assert (result.job_linked, result.job_unlinked) == (1, 0) and _assigned(shop, 7)[0] == 2


@pytest.mark.parametrize("snapshot_xml", ["그대로", None, "<shouldermill", "<!DOCTYPE a><a/>"])
def test_relink_falls_back_to_the_t_number(shop, job, tmp_path, snapshot_xml):
    """인서트까지 같거나, XML 이 없는 예전 지정이거나, XML 이 깨졌으면 전처럼 T번호로 고른다."""
    _load(shop, tmp_path, _twins(("T07", "PM", ""), ("T08", "PM", "")))
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {7: 1})
        if snapshot_xml != "그대로":
            conn.execute(text("UPDATE job_tool_assignment SET tool_spec_xml = :xml"), {"xml": snapshot_xml})
    _load(shop, tmp_path, _twins(("T08", "PM", ""), ("T07", "PM", "")))
    assert _assigned(shop, 7)[0] == 2
    result = _load(shop, tmp_path, _twins(("T10", "PM", ""), ("T11", "PM", "")))
    assert (result.job_linked, result.job_unlinked) == (0, 1) and _assigned(shop, 7)[0] is None


def test_two_unknown_xmls_are_not_the_same_tool(shop, job, tmp_path):
    """지정의 XML 이 깨졌고 후보 하나의 XML 이 비었다. 둘 다 모르는 것이지 같은 공구라는 뜻이 아니다."""
    _load(shop, tmp_path, _twins(("T08", "PM", ""), ("T07", "PM", "")))
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {7: 2})
        conn.execute(text("UPDATE job_tool_assignment SET tool_spec_xml = '<shouldermill'"))
    shop.update(1, spec_xml=None)
    with shop.engine.begin() as conn:
        assert ta.relink_job_tool_assignments(conn) == (1, 0)
    assert _assigned(shop, 7)[0] == 2


def test_relink_ignores_inserts_nobody_has_any_more(shop, job, tmp_path):
    """지정한 인서트가 새 목록에 없으면 좁히지 않고 T번호로 고른다."""
    _load(shop, tmp_path, _twins(("T07", "PM", ""), ("T08", "PL", "")))
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {7: 1})
    _load(shop, tmp_path, _twins(("T07", "PH", ""), ("T08", "PL", "")))
    assert _assigned(shop, 7)[0] == 1


# ---------------------------------------------------------------------------
# 6. 공정계획의 공구와 비교
# ---------------------------------------------------------------------------
def _planned(**cells):
    cells = {"cutter_diameter": "12", "number_of_teeth": "3", **cells}
    body = "".join(f"<{k}>{v}</{k}>" for k, v in cells.items() if v is not None)
    return (f'<tool_reference tool_code="T06"><endmill schema_version="1.0" domain="MILLING"><geometry>{body}'
            f'</geometry></endmill></tool_reference>')


def _plan(shop, specs, source="STEPNC_XML"):
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workplan SET plan_source = :s"), {"s": source})
        for order, spec in enumerate(specs, start=1):
            conn.execute(text("UPDATE workingstep SET planned_tool_spec = :x WHERE step_order = :o"), {"x": spec, "o": order})


def _verdicts(shop, job):
    with shop.engine.connect() as conn:
        return {r["tool_number"]: (r["matches_plan"], r["plan_mismatch_reason"]) for r in ta.job_tool_rows(conn, job)}


@pytest.mark.parametrize("spec, verdict", [
    (_planned(), (True, None)),
    (_planned(cutter_diameter="12.000", corner_radius="0"), (True, None)),                       # 표기만 다르다
    (_planned(cutter_diameter="10"), (False, "직경: 계획 10, 실제 12")),
    (_planned(number_of_teeth="4", corner_radius="0.5"), (False, "날 수: 계획 4, 실제 3 · 코너 R: 계획 0.5, 실제 0")),
    (_planned().replace("endmill", "ballnose_endmill"), (False, "분류: 계획 BALLNOSE_ENDMILL, 실제 ENDMILL")),
    (_planned(cutter_diameter=None, number_of_teeth=None), (True, None)),                        # 적힌 칸만 본다
    ('<tool_reference tool_code="T06"/>', (None, None)),
    (None, (None, None)),
], ids=["같음", "표기만 다름", "직경", "날 수와 코너R", "분류", "모르는 칸", "공구 제원 없음", "조각 없음"])
def test_used_tool_is_compared_with_the_plan(shop, job, spec, verdict):
    _plan(shop, [spec, None])
    assert _verdicts(shop, job) == {6: verdict, 7: (None, None)}


def test_nc_plans_have_nothing_to_compare(shop, job):
    _plan(shop, [_planned(cutter_diameter="10"), None], source="NC")
    assert _verdicts(shop, job) == {6: (None, None), 7: (None, None)}


def test_plan_is_compared_with_the_assigned_tool_not_the_t_number(shop, job):
    """사람이 다른 공구를 지정했으면 그 공구와 비교하고, 공구를 모르면 판단하지 않는다."""
    _plan(shop, [_planned(), None])
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {6: 1})
    matches, reason = _verdicts(shop, job)[6]
    assert matches is False and reason.startswith("직경: 계획 12, 실제 2")
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {6: None})
    assert _verdicts(shop, job)[6] == (None, None)


def test_steps_that_plan_different_tools_for_one_number(shop, job):
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE workingstep SET tool_number = 6, tool_id = 6"))
    _plan(shop, [_planned(), _planned(cutter_diameter="10")])
    assert _verdicts(shop, job) == {6: (False, "직경: 계획 10, 실제 12")}


def test_job_tool_rows_stay_json(shop, job):
    """API 가 그대로 내보내는 값이다."""
    import json
    _plan(shop, [_planned(cutter_diameter="10"), None])
    with shop.engine.connect() as conn:
        rows = ta.job_tool_rows(conn, job)
    assert json.loads(json.dumps(rows, ensure_ascii=False)) == rows
    assert not re.search(r"spec_xml", json.dumps(rows)) and isinstance(rows[0]["matches_plan"], bool)


def test_unknown_values_on_either_side_are_not_a_difference():
    used = {"iso14649_class": "ENDMILL", "cutter_diameter": Decimal("12.000"), "number_of_teeth": 3, "corner_radius": None}
    plan = {"iso14649_class": "ENDMILL", "cutter_diameter": Decimal("12"), "number_of_teeth": None, "corner_radius": Decimal("0.5")}
    assert ta.compare_with_plan([plan], used) == (True, None)
    assert ta.compare_with_plan([plan], None) == ta.compare_with_plan([], used) == ta.compare_with_plan(None, used) == (None, None)


# ---------------------------------------------------------------------------
# 공구 하나 더하기 (대시보드 '공구 추가')
# ---------------------------------------------------------------------------
DRILL = {"tool_code": "T30", "manufacturer": "OSG", "cutter_diameter": "6.8", "number_of_teeth": "2"}


def _steps(shop):
    with shop.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text("SELECT tool_number, tool_id FROM workingstep ORDER BY step_id"))]


def test_added_tool_goes_last_and_leaves_the_others(shop):
    before = shop.rows(*(c.name for c in tool.c))
    row = tool_xml.new_tool_row("twist_drill", DRILL)
    result = ti.add_tool(row)
    assert result.ok and (result.inserted, result.mounted, result.unmounted) == (1, 1, 0) and result.doubts == []
    assert shop.rows(*(c.name for c in tool.c))[:-1] == before
    assert shop.rows("tool_id", *ti.TOOL_DB_COLUMNS)[-1] == (51, *(row[c] for c in ti.TOOL_DB_COLUMNS))
    assert shop.rows("corner_radius", "stock_count")[-1] == (None, None)              # 모르는 칸이 DEFAULT 0 이 되지 않는다
    # 보관소의 두 파일에도 들어간다. 다시 올리면 같은 공구 마스터가 된다
    assert result.archived == str(shop.vault / XML_NAME)
    assert (shop.vault / XML_NAME).read_bytes() == ti.export_tool_master_xml()
    assert (shop.vault / CSV_NAME).read_bytes() == ti.export_tool_master_csv() != ORIGINAL
    assert ti.parse_and_insert_tools(result.archived).inserted == 51


def test_added_tool_keeps_its_inserts_and_holder(shop):
    row = tool_xml.new_tool_row("shouldermill", {**DRILL, "tool_code": ""})
    element = etree.fromstring(row["spec_xml"])
    element.append(etree.fromstring(ASSEMBLY))
    result = ti.add_tool(tool_xml.parse_single_tool_xml(etree.tostring(element)))
    assert result.ok and (result.mounted, result.unmounted) == (0, 1)
    assert shop.with_extensions() == {51: ["assembly"]}


@pytest.mark.parametrize("stored", ["T06", "T6"])
def test_a_number_that_is_taken_is_refused(shop, stored):
    shop.update(6, tool_code=stored)
    before = shop.everything()
    result = ti.add_tool(tool_xml.new_tool_row("twist_drill", {**DRILL, "tool_code": "6"}))
    assert not result.ok and result.message == "T06 에는 이미 다른 공구가 있습니다."
    assert result.problems[0].startswith(f"tool_code: {stored} (tool_id 6)")
    assert shop.everything() == before


def test_the_same_stock_twice_is_refused(shop):
    """단추를 두 번 누른 경우. T번호가 있으면 번호가 막아 주지만 재고는 막을 것이 없다."""
    stock = {"model_code": "GP3D", "stock_count": "3"}
    assert ti.add_tool(tool_xml.new_tool_row("twist_drill", stock)).ok
    before = shop.everything()
    result = ti.add_tool(tool_xml.new_tool_row("twist_drill", stock))
    assert not result.ok and "미장착 GP3D (tool_id 51)" in result.problems[0] and shop.everything() == before
    # 한 칸이라도 다르거나 하나가 장착돼 있으면 다른 공구다
    assert ti.add_tool(tool_xml.new_tool_row("twist_drill", {**stock, "stock_count": "4"})).ok
    assert ti.add_tool(tool_xml.new_tool_row("spotdrill", stock)).ok
    assert ti.add_tool(tool_xml.new_tool_row("twist_drill", {**stock, **DRILL})).ok


def test_a_failed_addition_leaves_everything(shop, job, monkeypatch):
    def broken(*_args, **_options):
        raise RuntimeError("연결이 끊겼습니다")
    before = shop.everything()
    monkeypatch.setattr(ta, "relink_job_tool_assignments", broken)
    result = ti.add_tool(tool_xml.new_tool_row("twist_drill", DRILL))
    assert not result.ok and "연결이 끊겼습니다" in result.message and shop.everything() == before


def test_added_tool_links_only_what_had_no_tool(shop, job):
    """T30 을 부른 이력과, 마스터에서 빠졌던 공구의 Job 지정이 새 공구에 이어진다. 이미 이어진 것은 그대로다."""
    drill = tool_xml.new_tool_row("twist_drill", DRILL)
    with shop.engine.begin() as conn:
        conn.execute(text("INSERT INTO workingstep (workplan_id, step_order, tool_number, xml_tool_code) VALUES "
                          "(1, 3, 30, NULL), (1, 4, 0, 'T30'), (1, 5, 31, 'T31')"))
        conn.execute(text("UPDATE workingstep SET tool_id = 9 WHERE tool_number = 7"))    # T번호와 다르게 이어진 이력
        ta.save_assignments(conn, job, {7: 7, 30: 6})
        conn.execute(text("UPDATE job_tool_assignment SET tool_id = NULL, tool_snapshot = :s WHERE tool_number = 30"),
                     {"s": json.dumps(ta.snapshot_of(drill))})
    result = ti.add_tool(drill)
    assert (result.linked, result.unlinked) == (2, 1) and (result.job_linked, result.job_unlinked) == (1, 0)
    assert _steps(shop) == [(6, 6), (7, 9), (30, 51), (0, 51), (31, None)]
    assert _assigned(shop, 30)[0] == 51 and _assigned(shop, 7)[0] == 7


def test_adding_a_twin_does_not_break_an_assignment(shop, job):
    """제원이 같은 공구가 둘이 되면 다시 찾을 때 가리지 못한다. 이미 이어진 지정은 다시 찾지 않는다."""
    with shop.engine.begin() as conn:
        ta.save_assignments(conn, job, {8: 7})                                        # T08 자리에 T07 공구를 꽂아 썼다
    twin = dict(zip(ti.TOOL_COLUMNS, shop.rows(*ti.TOOL_COLUMNS)[6])) | {"tool_code": None}
    cells = {c: ti._cell_out(v) for c, v in twin.items() if c != "iso14649_class"}
    assert ti.add_tool(tool_xml.new_tool_row("shouldermill", cells)).ok
    assert _assigned(shop, 8)[0] == 7


def test_result_tells_what_would_be_lost_and_what_looks_wrong(shop, tmp_path):
    shop.extend(7, ASSEMBLY)
    path = tmp_path / "목록.csv"
    path.write_bytes(_edit_csv(ORIGINAL, 8))
    refused = ti.parse_and_insert_tools(str(path))
    assert refused.lost == ["T07 R390-016A16-11L (tool_id 7): assembly"] == refused.problems[:1]
    assert ti.parse_and_insert_tools(str(path), allow_drop_extensions=True).lost == []
    path.write_bytes(_edit_csv(ORIGINAL, 2, cutter_diameter="x"))
    wrong = ti.parse_and_insert_tools(str(path))
    assert not wrong.ok and wrong.lost == [] and wrong.problems
    ball = next(i for i, r in enumerate(shop.rows("iso14649_class", "corner_radius")) if r[0] == "BALLNOSE_ENDMILL" and r[1])
    code = shop.rows("tool_code")[ball][0]
    assert ti.parse_and_insert_tools(TOOL_CSV).doubts == []
    path.write_bytes(_edit_csv(ORIGINAL, next(i for i, line in enumerate(ORIGINAL.decode("utf-8-sig").splitlines(), 1)
                                              if line.startswith(f"{code},")), corner_radius="0.1"))
    result = ti.parse_and_insert_tools(str(path))
    assert result.ok and len(result.doubts) == 1 and result.doubts[0].startswith(code) and "절반이 아닙니다" in result.doubts[0]
