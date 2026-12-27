"""기동 시 스키마 보정(DB/schema_patch.py)을 실제 MySQL 로 검증한다.

실제 DB 는 컬럼 목록만 읽는다. 같은 서버에 시험용 스키마 둘을 만들어 V3.3.4 구조(fixtures/schema_v3.3.4.sql)와
시험 자료를 넣고, 진짜 ALTER 를 돌려 결과를 대조한 뒤 지운다.

    python backend/tests/verify_schema_patch.py

검사 항목
  1. 명령줄로 올리기 — 새 컬럼이 모두 붙고, 다시 돌리면 '없음 (이미 최신)'
  2. 자료 — 기존 칸은 updated_at 까지 그대로, 기존 행의 기본값, 공구 50개의 XML · 도메인, 공구 마스터 CSV 바이트,
     XML 을 채우는 동안에는 다른 쪽이 공구를 바꾸지 못하고, 그 직전에 바뀌면 바뀐 값으로 채움
  3. 구조 — 올린 DB 와 새로 만든 DB 의 SHOW CREATE TABLE 이 같음 (컬럼 순서 · 설명 포함)
  4. 한 컬럼이 실패 — 나머지는 붙고 이름이 보고되며, 원인을 없애면 같은 구조가 됨
  5. 다른 연결이 표를 붙잡고 있음 — 표마다 정한 시간만 기다리고, 막힌 표만 다음으로 미룸
  6. 서비스 여러 개가 동시에 켜짐 — 모두 정상 종료하고 구조가 같음
  7. ISO 14649 이전 구조의 공구 테이블 — 손대지 않고 옮기는 도구를 안내, 안내대로 옮기면 구조가 같아짐
  8. 실제 DB 의 구조가 시작 때와 같음
"""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import time

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

import DB.database as dbmod
import DB.models  # noqa: F401  모든 모델을 Base.metadata 에 올린다
import DB.schema_patch as sp
import tool_inserter
from DB.database import Base
from DB.models import Tool
from DB.sync_column_comments import sync as sync_comments
from xml_safe import canonical_sha256

project_dir = os.path.dirname(backend_dir)
CSV_PATH = os.path.join(project_dir, "docs", "tool_iso14649.csv")
V334_PATH = os.path.join(backend_dir, "tests", "fixtures", "schema_v3.3.4.sql")
SCRATCH = "orcus_patch_selftest"            # V3.3.4 에서 올려 보는 DB
FRESH = "orcus_patch_selftest_new"          # 지금 models.py 로 새로 만든 DB (비교 기준)

live_engine = dbmod.engine
LIVE_DB = live_engine.url.database
assert LIVE_DB and LIVE_DB not in (SCRATCH, FRESH)
scratch = create_engine(live_engine.url.set(database=SCRATCH), pool_recycle=3600)
fresh = create_engine(live_engine.url.set(database=FRESH), pool_recycle=3600)

with open(V334_PATH, encoding="utf-8") as f:
    V334_DDL = [ddl.strip().rstrip(";") for ddl in re.split(r";\n\n?", re.sub(r"^--.*\n", "", f.read(), flags=re.M))
                if ddl.strip()]
V334 = {re.match(r"CREATE TABLE `(\w+)`", ddl).group(1): re.findall(r"^  `(\w+)` ", ddl, re.M) for ddl in V334_DDL}
NEW = [(table, column) for table, column, _ddl in sp.PENDING_COLUMNS if column not in V334[table]]
PAST = "2026-01-02 03:04:05"                # updated_at 이 바뀌면 드러나게 옛 시각으로 넣는다

failures = []


def check(label, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + label + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(label)


def structure_of(engine, database):
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(
            "SELECT table_name, ordinal_position, column_name, column_type, is_nullable, column_default, column_comment "
            "FROM information_schema.columns WHERE table_schema = :db ORDER BY 1, 2"), {"db": database})]


def create_statements(engine):
    with engine.connect() as conn:
        return {name: re.sub(r" AUTO_INCREMENT=\d+", "", conn.execute(text(f"SHOW CREATE TABLE `{name}`")).fetchone()[1])
                for name in [r[0] for r in conn.execute(text("SHOW TABLES"))]}


def recreate(database):
    with live_engine.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS `{database}`"))
        conn.execute(text(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))


def seed():
    """V3.3.4 구조와 시험 자료. 공구는 실제 목록(docs/tool_iso14649.csv) 50개다."""
    recreate(SCRATCH)
    scratch.dispose()
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT DATABASE()")).scalar() == SCRATCH
        for ddl in V334_DDL:
            conn.exec_driver_sql(ddl.replace("%", "%%"))       # pymysql 이 설명의 % 를 자리표시로 읽지 않게
        conn.execute(Tool.__table__.insert(), [{c: row[c] for c in tool_inserter.TOOL_COLUMNS}
                                               for row in tool_inserter.parse_tool_master(CSV_PATH)])
        conn.execute(text(f"UPDATE tool SET created_at = '{PAST}', updated_at = '{PAST}'"))
        for sql in (
                "INSERT INTO part (part_name, project_code, stock_x) VALUES ('Part', 'Proj', 121), ('Other', 'Proj', NULL)",
                "INSERT INTO workplan (part_code, program_code, nc_hash) VALUES (1, 'O0911', '00183ad8'), "
                "(1, 'O1110', '0bdf1b9c'), (2, 'O0911', 'NOHASH')",
                "INSERT INTO workplan_file_archive (workplan_id, nc_raw_path, nc_file_content) VALUES (1, 'a.nc', 'O0911')",
                "INSERT INTO workingstep (workplan_id, tool_id, step_order, tool_number, xml_tool_code) VALUES "
                "(1, 6, 1, 6, 'T06'), (2, 6, 1, 6, 'T06'), (2, NULL, 2, 99, 'T99')",
                "INSERT INTO job (source_folder, workplan_id, work_id) VALUES ('Proj/Part/1', 1, '260911132435')",
                "INSERT INTO job_tool_assignment (job_id, tool_number, tool_id, source, tool_snapshot) VALUES "
                "(1, 6, 6, 'MANUAL', '{\"tool_code\": \"T06\"}')"):
            conn.exec_driver_sql(sql)


def old_cells():
    """V3.3.4 에 있던 칸의 값 전부."""
    with scratch.connect() as conn:
        return {name: [tuple(r) for r in conn.execute(text(
            f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{name}` ORDER BY 1, 2"))]
                for name, columns in V334.items()}


def start(*args, **env):
    """시험용 DB 를 쓰는 파이썬을 띄운다 (.env 보다 환경 변수가 먼저다)."""
    env = {**os.environ, "DB_NAME": SCRATCH, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", **env}
    return subprocess.Popen([sys.executable, *args], cwd=project_dir, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8")


def run_cli():
    """python backend/DB/schema_patch.py"""
    return start(sp.__file__)


def run_migrate():
    """python backend/migrate_tool_iso14649.py --apply. 백업 CSV 와 보관소 사본은 임시 폴더로 보낸다. (종료 코드, 출력)"""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import migrate_tool_iso14649 as tool; "
            "assert tool.engine.url.database == sys.argv[3]; "      # 공구 마스터를 통째로 바꾸므로 한 번 더 확인한다
            # PROJECT_DIR 은 백업 경로를 짧게 찍는 데만 쓴다. 임시 폴더와 드라이브가 다르면 그 자리에서 오류가 난다
            "tool.PROJECT_DIR = tool.BACKUP_DIR = sys.argv[2]; sys.exit(tool.migrate(apply=True))")
    with tempfile.TemporaryDirectory() as folder:
        process = start("-c", code, backend_dir, folder, SCRATCH, ORCUS_VAULT_ROOT=folder)
        out = process.communicate(timeout=120)[0]
    return process.returncode, out


def patch():
    """이 프로세스에서 patch_schema(). (추가한 것, 실패한 것, 출력)"""
    assert dbmod.engine is scratch
    with contextlib.redirect_stdout(io.StringIO()) as out:
        added, failed = sp.patch_schema(verbose=False)
    return added, failed, out.getvalue()


def change_during_backfill(moment):
    """XML 을 채우는 도중에 다른 연결이 공구 50번을 바꾸려 할 때의 MySQL 오류 번호와 그 뒤 50번의 XML.

    오류 번호가 1205 면 기다리다 포기한 것이고 None 이면 바뀐 것이다. moment(실행할 문장 -> 지금인지) 직전에 바꿔
    본다. 옛 제원으로 만든 XML 이 새 공구에 붙으면 안 된다.
    """
    tried = []

    def change(_conn, _cursor, sql, *_rest):
        if moment(sql) and not tried:
            tried.append(None)
            with create_engine(scratch.url).connect() as other:
                other.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
                try:
                    other.execute(text("UPDATE tool SET memo = '바뀜' WHERE tool_id = 50"))
                    other.commit()
                except OperationalError as e:
                    tried[0] = e.orig.args[0]
    with scratch.connect() as conn:
        conn.execute(text("UPDATE tool SET spec_xml = NULL, updated_at = updated_at"))
        conn.commit()
        event.listen(scratch, "before_cursor_execute", change)
        try:
            filled, problems = tool_inserter.backfill_spec_xml(conn)
        finally:
            event.remove(scratch, "before_cursor_execute", change)
        conn.commit()
    assert filled == 50 and not problems, (filled, problems)
    return tried, scalar("SELECT spec_xml FROM tool WHERE tool_id = 50")


def scalar(sql):
    with scratch.connect() as conn:
        return conn.execute(text(sql)).scalar()


def different_from_fresh(any_order=()):
    """새로 만든 DB 와 구조가 다른 테이블. any_order 에 적은 테이블은 컬럼 순서를 따지지 않는다."""
    ours, wanted = create_statements(scratch), create_statements(fresh)
    for name in any_order:
        for statements in (ours, wanted):
            statements[name] = sorted(line.rstrip(",") for line in statements[name].splitlines())
    return [name for name in wanted if ours.get(name) != wanted[name]] + sorted(set(ours) - set(wanted))


def main():
    live_before = structure_of(live_engine, LIVE_DB)
    print(f"실제 DB '{LIVE_DB}': 컬럼 {len(live_before)}개 (읽기만) · 새 컬럼 {len(NEW)}개를 시험합니다")
    try:
        recreate(FRESH)
        Base.metadata.create_all(fresh)
        dbmod.engine = tool_inserter.engine = scratch       # 이 프로세스의 코드가 시험용 DB 를 보게 한다

        print("\n[1] 명령줄로 올리기")
        seed()
        before = old_cells()
        first = run_cli()
        out = first.communicate(timeout=120)[0]
        check(f"새 컬럼 {len(NEW)}개를 모두 붙이고 정상 종료",
              first.returncode == 0 and all(f"[스키마 보정] {t}.{c} 컬럼을 추가했습니다." in out for t, c in NEW), out[-800:])
        again = run_cli()
        out = again.communicate(timeout=120)[0]
        check("다시 돌리면 '없음 (이미 최신)'", again.returncode == 0 and out == "추가된 컬럼: 없음 (이미 최신)\n", out)

        print("\n[2] 자료")
        check("기존 칸의 값이 모두 그대로 (updated_at 포함)", old_cells() == before)
        with scratch.connect() as conn:
            plans = conn.execute(text("SELECT DISTINCT plan_source, process_type, plan_xml_hash FROM workplan")).fetchall()
            shapes = conn.execute(text("SELECT DISTINCT stock_shape FROM part")).fetchall()
            tools = conn.execute(text("SELECT iso14649_class, tool_domain, spec_xml, spec_xml_version, spec_xml_sha256 "
                                      "FROM tool")).fetchall()
        check("기존 Workplan 은 모두 NC · milling, 부품은 block",
              [tuple(r) for r in plans] == [("NC", "milling", None)] and [tuple(r) for r in shapes] == [("block",)],
              f"{plans} {shapes}")
        check(f"공구 {len(tools)}개 모두 XML 이 있고 해시가 맞음",
              len(tools) == 50 and all(xml and version == "1.0" and sha == canonical_sha256(xml)
                                       for _cls, _domain, xml, version, sha in tools))
        check("도메인: 분류 없음 UNKNOWN, 선반 TURNING, 나머지 MILLING",
              all(domain == tool_inserter.tool_domain_of(cls) for cls, domain, *_ in tools)
              and {domain for _cls, domain, *_ in tools} == {"MILLING", "TURNING", "UNKNOWN"})
        with open(CSV_PATH, "rb") as f:
            check("내보낸 공구 마스터 CSV 가 docs/tool_iso14649.csv 와 바이트까지 같음",
                  tool_inserter.export_tool_master_csv() == f.read())
        # 첫 행을 쓰기 직전에, 아직 쓰지 않은 마지막 행을 바꿔 본다
        tried, xml = change_during_backfill(lambda sql: sql.startswith("UPDATE tool SET"))
        check("XML 을 채우는 동안에는 다른 쪽이 공구를 바꾸지 못함", tried == [1205] and "바뀜" not in xml, str(tried))
        tried, xml = change_during_backfill(lambda sql: sql.startswith("SELECT") and "FOR UPDATE" in sql)
        check("읽고 나서 잠그기 전에 바뀌면 바뀐 값으로 채움", tried == [None] and "<memo>바뀜</memo>" in xml, f"{tried} {xml}")

        print("\n[3] 구조")
        different = different_from_fresh()
        check(f"테이블 {len(V334)}개의 SHOW CREATE TABLE 이 새로 만든 DB 와 같음", not different, str(different))
        comments = sync_comments(apply=False, engine=scratch, verbose=False)
        check("컬럼 설명이 models.py 와 같음 (sync_column_comments 가 바꿀 것이 없음)", comments["items"] == [],
              str(comments["items"][:3]))

        print("\n[4] 한 컬럼이 실패")
        pending = list(sp.PENDING_COLUMNS)
        for broken, also, any_order in (
                # 자리(AFTER)를 정하지 않은 표는 늦게 붙은 컬럼이 맨 끝으로 간다. 순서를 쓰는 곳은 tool 뿐이다
                (("workplan", "plan_source"), [], ["workplan"]),
                # tool 은 앞 칸 뒤에 붙으므로 뒤 칸도 함께 실패한다. 순서가 틀어지는 것보다 낫다
                (("tool", "spec_xml"), [("tool", "spec_xml_version"), ("tool", "spec_xml_sha256")], [])):
            seed()
            sp.PENDING_COLUMNS[:] = [(t, c, ddl.replace(" NULL ", " NULL 일부러틀린말 ", 1) if (t, c) == broken else ddl)
                                     for t, c, ddl in pending]
            try:
                added, failed, out = patch()
            finally:
                sp.PENDING_COLUMNS[:] = pending
            name = ".".join(broken)
            check(f"{name} 이 실패해도 나머지는 붙음", added == [n for n in NEW if n not in (broken, *also)], str(added))
            check(f"{name} 이 이름 · 이유와 함께 보고됨",
                  [(t, c) for t, c, _why in failed] == [broken, *also] and f"- {name}: (1064," in out, out)
            added, failed, _out = patch()
            different = different_from_fresh(any_order)
            check("원인을 없애고 다시 돌리면 남은 것만 붙고 구조가 새 DB 와 같음",
                  added == [broken, *also] and not failed and not different, f"{added} {failed} {different}")

        print("\n[5] 다른 연결이 표를 붙잡고 있음")
        seed()
        limit, sp.LOCK_WAIT_SECONDS = sp.LOCK_WAIT_SECONDS, 1
        # MySQL 은 외래키로 이어진 표까지 함께 잠근다. workingstep 을 읽는 중이면 그것이 가리키는 표도 못 고친다
        blocked = [n for n in NEW if n[0] in ("workingstep", "tool", "workplan")]
        try:
            with scratch.connect() as holder:
                holder.execute(text("SELECT COUNT(*) FROM workingstep"))        # 트랜잭션이 끝날 때까지 표를 붙잡는다
                started = time.monotonic()
                added, failed, out = patch()
                waited = time.monotonic() - started
        finally:
            sp.LOCK_WAIT_SECONDS = limit
        check("막히지 않은 표의 컬럼은 모두 붙음", added == [n for n in NEW if n not in blocked], str(added))
        check("막힌 표의 컬럼은 이유와 함께 보고됨 (표마다 한 줄)",
              [(t, c) for t, c, _why in failed] == blocked and out.count("(1205,") == 3, out)
        check(f"표마다 한 번만 기다림 (1초씩 세 표, 실제 {waited:.1f}초)", 2.5 < waited < 7)
        with scratch.connect() as conn:
            wait = conn.execute(text("SELECT @@SESSION.lock_wait_timeout = @@GLOBAL.lock_wait_timeout "
                                     "AND @@SESSION.innodb_lock_wait_timeout = @@GLOBAL.innodb_lock_wait_timeout")).scalar()
        check("대기 한도가 다른 작업의 연결로 새지 않음", wait == 1)
        added, failed, _out = patch()
        check("풀린 뒤 다시 돌리면 막혔던 표만 붙고 구조가 같음",
              added == blocked and not failed and not different_from_fresh(), f"{added} {failed}")

        print("\n[6] 서비스 네 개가 동시에 켜짐")
        seed()
        before = old_cells()
        running = [run_cli() for _ in range(4)]
        outs = [p.communicate(timeout=180)[0] for p in running]
        by_whom = [m for out in outs for m in re.findall(r"\[스키마 보정\] (\w+\.\w+) 컬럼을 추가했습니다", out)]
        check("모두 정상 종료하고 경고가 없음", all(p.returncode == 0 for p in running) and "경고" not in "".join(outs),
              "\n".join(outs)[-1500:])
        check("컬럼마다 정확히 한 서비스가 붙임", sorted(by_whom) == sorted(".".join(n) for n in NEW), str(by_whom))
        check("구조와 자료가 같고 공구 XML 이 모두 채워짐",
              not different_from_fresh() and old_cells() == before
              and scalar("SELECT COUNT(*) FROM tool WHERE spec_xml IS NULL") == 0)
        seed()
        limit, sp.TURN_WAIT_SECONDS = sp.TURN_WAIT_SECONDS, 1
        try:
            with scratch.connect() as holder:
                turn = holder.execute(text(f"SELECT GET_LOCK('schema_patch.{SCRATCH}', 0)")).scalar()
                added, failed, _out = patch()
        finally:
            sp.TURN_WAIT_SECONDS = limit
        check("다른 서비스가 차례를 놓지 않아도 정한 시간 뒤에는 진행함", turn == 1 and added == NEW and not failed,
              f"{turn} {added} {failed}")

        print("\n[7] ISO 14649 이전 구조의 공구 테이블")
        seed()
        with scratch.begin() as conn:
            conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS = 0")
            conn.exec_driver_sql("DROP TABLE tool")
            conn.exec_driver_sql("CREATE TABLE tool (tool_id INT PRIMARY KEY AUTO_INCREMENT, tool_code VARCHAR(20) NOT NULL, "
                                 "company_name VARCHAR(100), tool_type VARCHAR(100), specification VARCHAR(200))")
            conn.exec_driver_sql("INSERT INTO tool (tool_code, company_name) VALUES ('T6', 'WIDIN')")
            conn.exec_driver_sql("SET FOREIGN_KEY_CHECKS = 1")
        added, failed, out = patch()
        check("tool 말고는 모두 붙음", added == [n for n in NEW if n[0] != "tool"], str(added))
        check("tool 은 그대로 두고 옮기는 도구를 안내",
              [(t, c) for t, c, _why in failed] == [n for n in NEW if n[0] == "tool"]
              and "python backend/migrate_tool_iso14649.py --apply" in out
              and scalar("SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE() "
                         "AND table_name = 'tool'") == 5, out)
        code, out = run_migrate()
        check("안내한 도구가 끝까지 실행됨", code == 0, out[-800:])
        added, failed, out = patch()
        different = different_from_fresh()
        check("옮긴 뒤 다시 돌리면 공구 50개의 XML 이 채워지고 구조가 새 DB 와 같음",
              not added and not failed and not different
              and scalar("SELECT COUNT(*) FROM tool WHERE spec_xml IS NOT NULL") == 50, f"{added} {failed} {different}")
        check("가공 이력이 T번호로 다시 연결됨",
              scalar("SELECT COUNT(*) FROM workingstep JOIN tool USING (tool_id) WHERE tool_code = 'T06' "
                     "AND tool_number = 6") == 2)
    finally:
        dbmod.engine = tool_inserter.engine = live_engine
        scratch.dispose()
        fresh.dispose()
        with live_engine.connect() as conn:
            for database in (SCRATCH, FRESH):
                conn.execute(text(f"DROP DATABASE IF EXISTS `{database}`"))

    print("\n[8] 실제 DB")
    check(f"'{LIVE_DB}' 의 구조가 시작 때와 같음", structure_of(live_engine, LIVE_DB) == live_before)
    print()
    if failures:
        print(f"실패 {len(failures)}건: {failures}")
        return 1
    print("모두 통과 — 시험용 스키마는 지웠습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
