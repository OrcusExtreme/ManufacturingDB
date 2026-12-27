"""기동 시 스키마 보정 (DB/schema_patch.py) 검증.

  1. 목록   models.py · PENDING_COLUMNS · docs/tool_iso14649_schema.sql 이 V3.3.4 구조에서 출발해 서로 맞는가
  2. 동작   V3.3.4 구조의 SQLite 에 ensure_schema() 를 그대로 돌린다. 한 컬럼이 실패하거나, 표가 잠겨 있거나,
            다른 서비스가 먼저 붙였거나, 연결이 끊겨도 나머지를 붙이고 무엇이 안 됐는지 알리는가

SQLite 는 MySQL 전용 문법(COMMENT · AFTER · SET SESSION · information_schema)을 모르므로, SQL 을 보내기 직전에 그
부분만 바꾼다(_to_sqlite). 실제 MySQL 에서의 컬럼 순서 · 잠금 · 동시 실행은 verify_schema_patch.py 가 본다.
"""
import io
import os
import re
import runpy
import sys

import pymysql
import pytest

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError
from sqlalchemy.schema import CreateColumn

import DB.database
import DB.models  # noqa: F401  모든 모델을 Base.metadata 에 올린다
import DB.schema_patch as sp
from DB.database import Base
from DB.models import Tool
from tool_inserter import TOOL_COLUMNS, parse_tool_master

PROJECT = os.path.dirname(backend_dir)
TOOL_CSV = os.path.join(PROJECT, "docs", "tool_iso14649.csv")
TOOL_DDL = os.path.join(PROJECT, "docs", "tool_iso14649_schema.sql")
V334_DDL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schema_v3.3.4.sql")


def _v334_columns():
    """{테이블: [컬럼, ...]} — V3.3.4 로 새로 설치한 DB."""
    with open(V334_DDL, encoding="utf-8") as f:
        ddl = f.read()
    return {name: re.findall(r"^  `(\w+)` ", body, re.M)
            for name, body in re.findall(r"^CREATE TABLE `(\w+)` \((.*?)^\)", ddl, re.M | re.S)}


V334 = _v334_columns()
MODELS = {table.name: table for table in Base.metadata.sorted_tables}
# V3.3.4 뒤에 더해진 컬럼 [(테이블, 컬럼, ADD COLUMN 정의), ...]
NEW = [(table, column, ddl) for table, column, ddl in sp.PENDING_COLUMNS if column not in V334[table]]
NEW_NAMES = [(table, column) for table, column, _ddl in NEW]
NEW_TABLES = list(dict.fromkeys(table for table, _column in NEW_NAMES))


# ---------------------------------------------------------------------------
# 1. 목록
# ---------------------------------------------------------------------------
def test_the_starting_point_is_v334():
    assert len(V334) == 18 and len(V334["tool"]) == 24 and V334["tool"][-3:] == ["memo", "created_at", "updated_at"]
    assert "plan_source" not in V334["workplan"]


def test_every_model_column_reaches_an_existing_db():
    """models.py 에만 넣고 PENDING_COLUMNS 를 빠뜨리면 새 DB 에서는 되고 쓰던 DB 에서는 Unknown column 이 난다."""
    in_models = {(name, column.name) for name, table in MODELS.items() for column in table.columns}
    in_v334 = {(name, column) for name, columns in V334.items() for column in columns}
    assert {name for name in MODELS if name not in V334} <= set(sp.PENDING_TABLES)
    assert in_models - in_v334 == set(NEW_NAMES)
    assert in_v334 <= in_models                                                  # 지우거나 이름을 바꾼 컬럼은 없다
    assert len(set(NEW_NAMES)) == len(NEW_NAMES)


def _parse(ddl):
    found = re.fullmatch(r"ADD COLUMN (?P<name>\w+) (?P<type>\S+) (?P<null>NOT NULL|NULL)( DEFAULT (?P<default>'[^']*'))? "
                         r"COMMENT '(?P<comment>[^']*)'( AFTER (?P<after>\w+))?", ddl)
    assert found, ddl
    return found


@pytest.mark.parametrize("table, column, ddl", NEW, ids=[f"{t}.{c}" for t, c in NEW_NAMES])
def test_added_column_is_the_same_as_in_a_fresh_db(table, column, ddl):
    """형식 · NULL · 기본값 · 설명이 다르면 새로 설치한 DB 와 올린 DB 의 구조가 갈라진다."""
    model, patch = MODELS[table].columns[column], _parse(ddl)
    default = model.server_default.arg.text if model.server_default is not None else None
    assert patch["name"] == column
    model_type = model.type.compile(mysql.dialect())
    assert patch["type"] == {"INTEGER": "INT", "BLOB(4294967295)": "LONGBLOB"}.get(model_type, model_type)
    assert (patch["null"] == "NULL") == model.nullable
    assert patch["default"] == default and model.default is None
    assert patch["comment"] == model.comment
    assert not text(ddl)._bindparams                                             # 설명의 ':단어' 를 변수로 읽지 않는다


@pytest.mark.parametrize("table", NEW_TABLES)
def test_added_columns_end_up_in_the_same_order(table):
    order = list(V334[table])
    for name, column, ddl in NEW:
        if name == table:
            after = _parse(ddl)["after"]
            order.insert(order.index(after) + 1 if after else len(order), column)
    assert order == [c.name for c in MODELS[table].columns]


def test_tool_ddl_file_has_the_same_columns():
    """타입 · 기본값까지의 대조는 verify_tool_csv.py 가 MySQL 로 한다."""
    with open(TOOL_DDL, encoding="utf-8") as f:
        body = re.search(r"CREATE TABLE tool \((.*?)^\)", f.read(), re.M | re.S).group(1)
    names = re.findall(r"^    ([a-z]\w*) +[A-Z]", re.sub(r"--[^\n]*", "", body), re.M)
    assert names == [c.name for c in Tool.__table__.columns]


# ---------------------------------------------------------------------------
# 2. 동작
# ---------------------------------------------------------------------------
_COLUMNS_VIEW = ("(SELECT m.name AS table_name, c.name AS column_name, lower(c.type) AS data_type, 'db' AS table_schema "
                 "FROM sqlite_master m JOIN pragma_table_info(m.name) c WHERE m.type = 'table')")


def _to_sqlite(sql):
    if sql.startswith("SET SESSION"):
        return "SELECT 1"
    if sql.startswith("SELECT GET_LOCK("):
        return "SELECT :seconds" if ":seconds" in sql else "SELECT ?"
    if sql.startswith("ALTER TABLE"):
        return re.sub(r" AFTER \w+$", "", re.sub(r" COMMENT '[^']*'", "", sql))
    return sql.replace("information_schema.columns", _COLUMNS_VIEW).replace("DATABASE()", "'db'")


class OldDb:
    """V3.3.4 구조의 SQLite. on_alter[(테이블, 컬럼)] 에 넣은 함수는 그 컬럼의 ALTER 대신 불린다."""

    def __init__(self, path):
        self.engine = create_engine(f"sqlite:///{path}")
        self.ran, self.on_alter = [], {}
        with self.engine.begin() as conn:
            for name, table in MODELS.items():
                columns = ", ".join(str(CreateColumn(c).compile(self.engine)) for c in table.columns if c.name in V334[name])
                conn.exec_driver_sql(f"CREATE TABLE {name} ({columns})".replace(" ON UPDATE CURRENT_TIMESTAMP", ""))
            for tool_id, row in enumerate(parse_tool_master(TOOL_CSV), start=1):
                conn.execute(Tool.__table__.insert(), {"tool_id": tool_id, **{c: row[c] for c in TOOL_COLUMNS}})
            conn.execute(text("INSERT INTO part (part_code, part_name, stock_x) VALUES (1, 'Part', 121), (2, 'Other', NULL)"))
            conn.execute(text("INSERT INTO workplan (workplan_id, part_code, program_code, nc_hash) "
                              "VALUES (1, 1, 'O0911.nc', '00183ad8'), (2, 2, 'O1110.nc', 'NOHASH')"))
        event.listen(self.engine, "before_cursor_execute", self._hook, retval=True)

    def _hook(self, conn, cursor, sql, parameters, context, executemany):
        self.ran.append(sql)
        translated = _to_sqlite(sql)
        alter = re.match(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", sql)
        if alter and alter.groups() in self.on_alter:
            self.on_alter[alter.groups()](cursor, translated)
        return translated, parameters

    def rows(self, sql):
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(text(sql))]

    def columns(self, table):
        return [r[1] for r in self.rows(f"PRAGMA table_info({table})")]

    def altered(self):
        return [m.groups() for m in (re.match(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", sql) for sql in self.ran) if m]


@pytest.fixture
def old(tmp_path, monkeypatch):
    db = OldDb(tmp_path / "old.db")
    monkeypatch.setattr(DB.database, "engine", db.engine)
    return db


def mysql_error(code, message, lost=False):
    def fail(_cursor, _sql):
        raise OperationalError("ALTER ...", {}, pymysql.err.OperationalError(code, message), connection_invalidated=lost)
    return fail


NO_RIGHT = (1142, "ALTER command denied to user 'app'@'localhost' for table 'x'")
LOCKED = (1205, "Lock wait timeout exceeded; try restarting transaction")


def test_upgrade_adds_everything_once(old, capsys):
    before = {table: old.rows(f"SELECT {', '.join(V334[table])} FROM {table}") for table in NEW_TABLES}
    assert sp.patch_schema() == (NEW_NAMES, [])
    out = capsys.readouterr().out
    assert [f"[스키마 보정] {t}.{c} 컬럼을 추가했습니다." for t, c in NEW_NAMES] == out.splitlines()[:len(NEW)]
    assert out.splitlines()[len(NEW):] == ["[스키마 보정] 공구 50개의 ISO 14649 XML 을 제원에 맞췄습니다."]
    for table in NEW_TABLES:
        assert set(old.columns(table)) == {c.name for c in MODELS[table].columns}
        assert old.rows(f"SELECT {', '.join(V334[table])} FROM {table}") == before[table]

    old.ran.clear()
    assert sp.patch_schema() == ([], []) and sp.ensure_schema() == []
    assert old.altered() == [] and capsys.readouterr().out == ""


def test_existing_rows_get_the_defaults(old):
    sp.ensure_schema(verbose=False)
    assert old.rows("SELECT DISTINCT process_type, plan_source, plan_xml_hash FROM workplan") == [("milling", "NC", None)]
    assert old.rows("SELECT DISTINCT stock_shape, stock_geometry FROM part") == [("block", None)]
    assert old.rows("SELECT tool_domain, COUNT(*) FROM tool GROUP BY 1 ORDER BY 1") == \
        [("MILLING", 47), ("TURNING", 1), ("UNKNOWN", 2)]


@pytest.mark.parametrize("broken", [NEW_NAMES[0], ("workplan", "plan_source"), NEW_NAMES[-1]],
                         ids=["첫 컬럼", "가운데 컬럼", "마지막 컬럼"])
def test_one_failure_does_not_stop_the_others(old, capsys, broken):
    """예전에는 첫 실패에서 나머지 컬럼이 모두 건너뛰어지고 경고 한 줄만 남았다."""
    old.on_alter[broken] = mysql_error(*NO_RIGHT)
    added, failed = sp.patch_schema(verbose=False)
    assert added == [name for name in NEW_NAMES if name != broken]
    assert failed == [(*broken, str(NO_RIGHT))]
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("[스키마 보정 경고] 붙이지 못한 컬럼이 있습니다.")
    assert out[1:] == [f"  - {'.'.join(broken)}: {NO_RIGHT}"]

    old.on_alter.clear()                                                         # 원인을 없애고 다시 켜면 그것만 붙는다
    assert sp.patch_schema(verbose=False) == ([broken], [])


def test_a_locked_table_is_not_waited_for_again(old, capsys):
    """잠긴 표의 컬럼 8개를 하나하나 10초씩 기다리면 서비스가 그만큼 늦게 뜬다. 다른 표는 그대로 붙인다."""
    in_table = [name for name in NEW_NAMES if name[0] == "workingstep"]
    old.on_alter[in_table[1]] = mysql_error(*LOCKED)
    added, failed = sp.patch_schema(verbose=False)
    assert [name for name in old.altered() if name[0] == "workingstep"] == in_table[:2]
    assert added == [name for name in NEW_NAMES if name not in in_table[1:]]
    assert failed == [(*name, str(LOCKED)) for name in in_table[1:]]
    names = ", ".join(column for _table, column in in_table[1:])
    assert capsys.readouterr().out.splitlines()[1:] == [f"  - workingstep.{names}: {LOCKED}"]


def test_waiting_is_limited_only_for_this_connection(old):
    """대기 한도를 걸고, 다른 서비스가 보정을 마치기를 기다린 다음에 무엇이 없는지 본다."""
    sp.ensure_schema(verbose=False)
    assert old.ran[:2] == ["SET SESSION lock_wait_timeout = 10", "SET SESSION innodb_lock_wait_timeout = 10"]
    assert old.ran[2].startswith("SELECT GET_LOCK(CONCAT('schema_patch.', LEFT(DATABASE(), 40))")
    opened = []
    event.listen(old.engine, "connect", lambda *_args: opened.append(1))
    with old.engine.connect():
        assert opened == [1]                                                     # 한도를 건 연결을 다시 쓰지 않는다


def test_column_added_by_another_service_is_not_a_failure(old, capsys):
    """API · 대시보드 · 수집기가 함께 켜지면 '없다'고 본 뒤 붙이기 전에 다른 쪽이 먼저 붙일 수 있다."""
    def other_service_first(cursor, sql):
        cursor.execute(sql)
        mysql_error(1060, "Duplicate column name 'plan_source'")(cursor, sql)
    old.on_alter["workplan", "plan_source"] = other_service_first
    added, failed = sp.patch_schema(verbose=False)
    assert failed == [] and capsys.readouterr().out == ""
    assert added == [name for name in NEW_NAMES if name != ("workplan", "plan_source")]
    assert "plan_source" in old.columns("workplan")


def test_lost_connection_stops_without_an_exception(old, capsys):
    broken = ("workplan", "process_type")
    old.on_alter[broken] = mysql_error(2013, "Lost connection to MySQL server during query", lost=True)
    added, failed = sp.patch_schema(verbose=False)
    assert added == NEW_NAMES[:NEW_NAMES.index(broken)] and old.altered()[-1] == broken
    assert failed == [("*", "*", "(2013, 'Lost connection to MySQL server during query')")]
    assert capsys.readouterr().out == ("[스키마 보정 경고] DB 에 접속하지 못했거나 연결이 끊겨 끝까지 확인하지 못했습니다: "
                                       "(2013, 'Lost connection to MySQL server during query')\n")


def test_db_that_is_off_does_not_stop_the_service(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(DB.database, "engine", create_engine(f"sqlite:///{tmp_path}/no/such/dir/x.db"))
    assert sp.ensure_schema() == []
    assert "접속하지 못했거나" in capsys.readouterr().out
    ((table, column, reason),) = sp.patch_schema()[1]
    assert (table, column) == ("*", "*") and "unable to open database file" in reason


def test_missing_table_is_reported_once(old, capsys):
    with old.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE workplan_file_archive")
    added, failed = sp.patch_schema(verbose=False)
    assert failed == [("workplan_file_archive", "*", "테이블이 없습니다")]
    assert added == [name for name in NEW_NAMES if name[0] != "workplan_file_archive"]
    assert capsys.readouterr().out.splitlines()[1:] == ["  - workplan_file_archive: 테이블이 없습니다"]


def test_missing_assignment_table_is_created_with_its_new_column(old, capsys):
    """V3.2 이전의 DB. 표를 models.py 로 통째로 만들므로 컬럼을 따로 붙이지 않는다."""
    with old.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE job_tool_assignment")
    added, failed = sp.patch_schema()
    assert failed == [] and added == [("job_tool_assignment", "*")] + [n for n in NEW_NAMES if n[0] != "job_tool_assignment"]
    assert "tool_spec_xml" in old.columns("job_tool_assignment")
    assert capsys.readouterr().out.startswith("[스키마 보정] job_tool_assignment 테이블을 만들었습니다.\n")


def test_failed_table_creation_does_not_stop_the_columns(old, monkeypatch):
    with old.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE job_tool_assignment")

    def fail(*_args, **_kwargs):
        mysql_error(1142, "CREATE command denied")(None, None)
    monkeypatch.setattr(MODELS["job_tool_assignment"], "create", fail)
    added, failed = sp.patch_schema(verbose=False)
    assert failed == [("job_tool_assignment", "*", "(1142, 'CREATE command denied')")]
    assert added == [name for name in NEW_NAMES if name[0] != "job_tool_assignment"]


def test_old_tool_structure_is_left_alone(old, capsys):
    """ISO 14649 로 옮기기 전의 공구 테이블에는 memo 도 CHECK 도 없다. 옮기는 도구를 안내하고 손대지 않는다."""
    with old.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE tool")
        conn.exec_driver_sql("CREATE TABLE tool (tool_id INTEGER, tool_code TEXT, company_name TEXT, tool_type TEXT)")
        conn.exec_driver_sql("INSERT INTO tool VALUES (1, 'T1', 'YG-1', '엔드밀')")
    added, failed = sp.patch_schema(verbose=False)
    assert old.columns("tool") == ["tool_id", "tool_code", "company_name", "tool_type"]
    assert added == [name for name in NEW_NAMES if name[0] != "tool"]
    assert [(t, c) for t, c, _why in failed] == [name for name in NEW_NAMES if name[0] == "tool"]
    (line,) = capsys.readouterr().out.splitlines()[1:]
    assert line.startswith("  - tool.tool_domain, spec_xml, spec_xml_version, spec_xml_sha256: ISO 14649 이전 구조")
    assert "python backend/migrate_tool_iso14649.py --apply" in line


# ---------------------------------------------------------------------------
# 기존 행의 값 채우기
# ---------------------------------------------------------------------------
def test_tools_without_xml_are_filled_at_the_next_start(old, capsys):
    """lxml 이 없는 채로 먼저 켰거나 다른 프로그램이 넣은 공구. 다음 기동 때 저절로 채워진다."""
    sp.ensure_schema(verbose=False)
    with old.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET spec_xml = NULL, spec_xml_sha256 = NULL, tool_domain = 'UNKNOWN' WHERE tool_id <= 3"))
    old.ran.clear()
    assert sp.patch_schema() == ([], [])
    assert capsys.readouterr().out == "[스키마 보정] 공구 3개의 ISO 14649 XML 을 제원에 맞췄습니다.\n"
    assert old.rows("SELECT COUNT(*) FROM tool WHERE spec_xml IS NULL OR spec_xml_sha256 IS NULL") == [(0,)]
    assert old.rows("SELECT DISTINCT tool_domain FROM tool WHERE tool_id <= 3") == [("MILLING",)]


def test_tools_edited_without_their_xml_are_rewritten_at_the_next_start(old, capsys):
    """XML 이 빈 행이 하나도 없어도 본다. 'DB 테이블' 화면이나 SQL 로 제원만 고치면 XML 에는 옛 값이 남는다."""
    sp.ensure_schema(verbose=False)
    with old.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET corner_radius = 0.5 WHERE tool_id = 6"))
    capsys.readouterr()
    assert sp.patch_schema() == ([], [])
    assert capsys.readouterr().out == "[스키마 보정] 공구 1개의 ISO 14649 XML 을 제원에 맞췄습니다.\n"
    assert "<corner_radius>0.5</corner_radius>" in old.rows("SELECT spec_xml FROM tool WHERE tool_id = 6")[0][0]


def test_unwritable_tool_is_named_every_time(old, capsys):
    with old.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET memo = :memo WHERE tool_id = 6"), {"memo": "첫 줄\x0b둘째 줄"})
    for _ in range(2):
        assert sp.patch_schema(verbose=False)[1] == []                           # 컬럼은 모두 붙었으므로 실패가 아니다
        out = capsys.readouterr().out.splitlines()
        assert out[0].startswith("[스키마 보정 경고] ISO 14649 XML 을 채우지 못한 공구가 있습니다")
        assert out[1:] == ["  - T06 (tool_id 6): memo: XML 에 적을 수 없는 글자(U+000B)가 있습니다"]


def test_one_time_moves_run_only_when_the_column_was_just_added(old, monkeypatch):
    ran = []
    for name in ("_backfill_part_name", "_backfill_summary_source"):
        monkeypatch.setattr(sp, name, lambda conn, verbose, name=name: ran.append(name))
    sp.ensure_schema(verbose=False)
    assert ran == []
    with old.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE part DROP COLUMN part_name")
        conn.exec_driver_sql("ALTER TABLE job DROP COLUMN summary_source")
    sp.ensure_schema(verbose=False)
    assert ran == ["_backfill_part_name", "_backfill_summary_source"]
    sp.ensure_schema(verbose=False)
    assert len(ran) == 2


def test_a_failing_backfill_stops_neither_the_others_nor_the_service(old, monkeypatch, capsys):
    with old.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE part DROP COLUMN part_name")

    def fail(_conn, _verbose):
        raise RuntimeError("일부러 낸 오류")
    monkeypatch.setattr(sp, "_backfill_part_name", fail)
    added, failed = sp.patch_schema(verbose=False)
    assert ("part", "part_name") in added and failed == []
    assert capsys.readouterr().out == "[스키마 보정 경고] part.part_name 값을 채우지 못했습니다: 일부러 낸 오류\n"
    assert old.rows("SELECT COUNT(*) FROM tool WHERE spec_xml IS NULL") == [(0,)]


# ---------------------------------------------------------------------------
# 출력과 명령줄
# ---------------------------------------------------------------------------
def test_messages_never_stop_a_service_that_logs_in_cp949(old, monkeypatch):
    """한국어 Windows 에서 출력을 파일로 돌리면 CP949 다. 공구 이름의 글자 하나 때문에 기동이 멈추면 안 된다."""
    with old.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET memo = :memo, model_code = 'Kyoçera — é' WHERE tool_id = 6"), {"memo": "a\x0bb"})
    old.on_alter["workplan", "plan_source"] = mysql_error(1064, "near '— é'")
    log = io.TextIOWrapper(io.BytesIO(), encoding="cp949", newline="")
    monkeypatch.setattr(sys, "stdout", log)
    sp.ensure_schema()
    log.flush()
    written = log.buffer.getvalue().decode("cp949")
    assert "[스키마 보정] tool.spec_xml 컬럼을 추가했습니다." in written
    assert "T06 Kyo?era ? ? (tool_id 6): memo" in written and "workplan.plan_source: (1064" in written


def _run_cli():
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(sp.__file__, run_name="__main__")
    return stopped.value.code


def test_command_line(old, capsys):
    old.on_alter["workplan", "plan_source"] = mysql_error(*NO_RIGHT)
    assert _run_cli() == 1
    out = capsys.readouterr().out
    assert "추가된 컬럼: [('tool', 'tool_domain')," in out and "workplan.plan_source: (1142" in out
    assert _run_cli() == 1                                                       # 추가한 것이 없어도 '최신'이 아니다
    out = capsys.readouterr().out
    assert "이미 최신" not in out and "workplan.plan_source: (1142" in out
    old.on_alter.clear()
    assert _run_cli() == 0 and "추가된 컬럼: [('workplan', 'plan_source')]" in capsys.readouterr().out
    assert _run_cli() == 0 and capsys.readouterr().out == "추가된 컬럼: 없음 (이미 최신)\n"
