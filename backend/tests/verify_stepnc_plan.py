"""공정계획 XML(parsers/stepnc_xml_parser.py)의 적재 · 연결 · 내보내기 · 복원을 실제 MySQL 로 검증한다.

실제 DB 는 **읽기만** 한다. 같은 서버에 시험용 스키마(orcus_stepnc_selftest_<번호>)를 만들었다가 지운다. 감시 폴더와
보관소는 임시 폴더로 바꿔 쓴다.

    python backend/tests/verify_stepnc_plan.py

검사 항목
  1. 실제 DB 의 모든 NC Workplan 을 공정계획 XML 로 내보내면 규격에 맞고, 다시 읽은 워킹스텝 20개 열이 DB 와 같다.
     ISO 14649 표준 형식으로는 표준에 맞는 파일이 나오거나, 모자란 값의 목록과 함께 거부된다
  2. 실제 부품과 같은 이름 · 같은 프로그램의 공정계획을 넣어도 원래 있던 Workplan · Job · 워킹스텝이 그대로다
  3. 같은 계획을 두 곳에서 동시에 넣어도 한 행만 생긴다
  4. 공정계획 시험 전부를 인메모리 SQLite 대신 MySQL 로 돌린다: 적재(파일 도착 순서 24가지 포함), 복원 · 복구 ZIP · 무결성,
     등록 전의 예고, 대시보드 화면(데이터 삽입 · 마스터 데이터 · 다운로드 · DB 테이블), REST API
  5. 실제 DB 가 시작 때와 같다

4번은 4~5분 걸린다. 여러 창에서 나눠 돌리려면 몇 번째 묶음인지 준다 (1~3번은 1/n 에서 한다). 묶음마다 스키마가 따로다.

    python backend/tests/verify_stepnc_plan.py 1/4
"""
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

tests_dir = os.path.dirname(os.path.abspath(__file__))
for folder in (os.path.dirname(tests_dir), tests_dir):
    if folder not in sys.path:
        sys.path.append(folder)

import pytest
from lxml import etree
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import DB.database as dbmod
import parsers.stepnc_xml_parser as sp
import test_stepnc_xml_parser as cases
import verify_iso14649_conformance as standard
from DB.database import Base
from DB.models import Workplan
from xml_safe import safe_xml_parser

SCRATCH = f"orcus_stepnc_selftest_{os.getpid()}"
COPIED = ("part", "tool", "workplan", "workingstep", "job", "job_tool_assignment", "workplan_file_archive")
PLAN_TESTS = ("test_stepnc_xml_parser", "test_stepnc_recovery", "test_stepnc_preview", "test_plan_screens", "test_plan_views",
              "test_api_xml_endpoints", "test_stepnc_plan_v2")
live_engine = dbmod.engine
LIVE_DB = live_engine.url.database
assert LIVE_DB and LIVE_DB != SCRATCH
# 닫지 않은 세션이 남아 있으면 다음 시험의 TRUNCATE 가 끝없이 기다린다. 20초면 오류로 알린다
scratch = create_engine(live_engine.url.set(database=SCRATCH), pool_recycle=3600,
                        connect_args={"init_command": "SET lock_wait_timeout = 20, innodb_lock_wait_timeout = 20"})
failures = []


def check(label, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + label + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(label)


def snapshot(engine):
    with engine.connect() as conn:
        return {table: [tuple(row) for row in conn.execute(text(f"SELECT * FROM `{table}` ORDER BY 1, 2"))]
                for table in COPIED}


def empty_database():
    """시험용 스키마의 모든 행을 지우고, 시험이 보는 번호를 1부터 다시 매긴다."""
    with scratch.connect() as conn:
        assert conn.execute(text("SELECT DATABASE()")).scalar() == SCRATCH
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in Base.metadata.sorted_tables:
            if table.name in ("part", "tool", "workplan", "job"):
                conn.execute(text(f"TRUNCATE TABLE `{table.name}`"))
            else:
                conn.execute(text(f"DELETE FROM `{table.name}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()


class MySqlShop(cases.Shop):
    """시험의 감시 폴더 · 보관소 한 벌에 MySQL 을 붙인 것."""

    def new_database(self):
        self.engine = scratch
        empty_database()
        self.Session = sessionmaker(bind=scratch, autocommit=False, autoflush=False)
        self.add_tool()
        self.handler = None


def copy_live_rows():
    empty_database()
    with scratch.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in COPIED:
            live = {row[0] for row in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = :db AND table_name = :t"),
                {"db": LIVE_DB, "t": table})}
            names = ", ".join(f"`{c.name}`" for c in Base.metadata.tables[table].columns if c.name in live)
            conn.execute(text(f"INSERT INTO `{table}` ({names}) SELECT {names} FROM `{LIVE_DB}`.`{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()


def with_live_rows():
    with tempfile.TemporaryDirectory(prefix="stepnc_selftest_") as work, pytest.MonkeyPatch.context() as monkeypatch:
        shop = cases.make_shop(Path(work), monkeypatch)
        copy_live_rows()
        before = snapshot(scratch)

        print("\n[1] 실제 DB 의 NC Workplan 내보내기")
        kept = ("plan_step_id", "feature_id_ref", "operation_id_ref", "allowance", "setup_info", "plan_note",
                "planned_tool_spec", "spec_xml")
        columns = [c for c in sp.STEP_COLUMNS if c not in kept]
        with shop.Session() as db:
            plans = [(w.workplan_id, w.program_code, w.part.project_code, w.part.part_name)
                     for w in db.query(Workplan).filter_by(plan_source="NC") if w.workingsteps]
            for workplan_id, program, _project, _part in plans:
                root = etree.fromstring(sp.export_workplan_to_stepnc_xml(db, workplan_id, "v1"), safe_xml_parser())
                stored = [{c: s[c] for c in columns} for s in shop.steps(workplan_id)]
                again = [{c: s[c] for c in columns} for s in sp.steps_from_plan(root)]
                tools = len(root.findall("operations/*/tool_reference/*/identification"))
                check(f"Workplan {workplan_id} ({program}): 워킹스텝 {len(stored)}개가 규격 검사와 왕복을 통과 "
                      f"(공구 제원을 함께 적은 스텝 {tools}개)", sp._schema_problems(root) == [] and stored == again)
                try:
                    data = sp.export_workplan_to_stepnc_xml(db, workplan_id)
                except sp.StepNcPlanError as e:
                    check(f"Workplan {workplan_id} ({program}): 표준 형식은 모자란 값을 알리고 거부 {e.problems}", len(e.problems) > 0)
                    continue
                wrong = [p for pure in (data, standard.without_mdb(data)) for look in (standard.express().check, standard.references)
                         for p in look(etree.fromstring(pure)).problems] + standard.xsd(etree.fromstring(standard.without_mdb(data))).problems
                check(f"Workplan {workplan_id} ({program}): 표준 형식이 mdb 를 떼어도 표준에 맞음", wrong == [], wrong[:3])
        if not plans:
            print("  --   워킹스텝이 있는 NC Workplan 이 없습니다")
        check("내보내기는 DB 를 바꾸지 않음", snapshot(scratch) == before)

        print("\n[2] 같은 부품 · 같은 프로그램의 공정계획")
        for workplan_id, program, project, part in plans:
            with shop.Session() as db:
                data = sp.export_workplan_to_stepnc_xml(db, workplan_id, "v1").replace(b' generated_from="NC"', b"")
            shop.put(f"{project}/{part}/STEPNC_Plans/{workplan_id}.xml", data)
            shop.put(f"{project}/{part}/STEPNC_Plans/{workplan_id}.xml", data)
            after = snapshot(scratch)
            new = [row for row in after["workplan"] if row not in before["workplan"]]
            check(f"{program}: 공정계획이 하나만 더해지고 원래 행은 그대로",
                  len(new) == 1 and all(set(map(repr, before[t])) <= set(map(repr, after[t])) for t in COPIED)
                  and [len(after[t]) for t in ("part", "tool", "job")] == [len(before[t]) for t in ("part", "tool", "job")])
            before = after

        print("\n[3] 같은 계획을 동시에 넣기")
        for number in range(5):
            data = cases.synth_plan(feed=100.0 + number)
            paths = [shop.write(f"Twice/Part{number}/STEPNC_Plans/{name}.xml", data) for name in "ab"]
            with ThreadPoolExecutor(2) as pool:
                found = list(pool.map(lambda p: _outcome(p, f"Part{number}"), paths))
            with shop.Session() as db:
                plan, = db.query(Workplan).filter_by(nc_hash=cases.nc_hash(data)).all()
                check(f"{number + 1}번째: 한 행만 남고 둘 다 성공 {found}",
                      sorted(found) == ["created", "existing"] and len(plan.workingsteps) == 1)


def _outcome(path, part):
    try:
        return sp.load_plan(path, project_code="Twice", part_name=part).outcome
    except Exception as e:     # noqa: BLE001 — 실패도 결과다
        return f"{type(e).__name__}"


class OnMySql:
    """pytest 플러그인: 시험 가운데 맡은 묶음만 남긴다."""

    def __init__(self, part, parts):
        self.part, self.parts = part, parts

    def pytest_collection_modifyitems(self, items):
        assert sys.modules["test_stepnc_xml_parser"] is cases, "시험 모듈이 두 번 읽혔다"
        items[:] = items[self.part - 1::self.parts]


def main(part=1, parts=1):
    live_before = snapshot(live_engine)
    print(f"실제 DB '{LIVE_DB}': Workplan {len(live_before['workplan'])}개 · 워킹스텝 {len(live_before['workingstep'])}개 · "
          f"Job {len(live_before['job'])}개 (읽기만)")
    with live_engine.connect() as conn:
        conn.execute(text(f"CREATE DATABASE `{SCRATCH}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
    try:
        Base.metadata.create_all(scratch)
        cases.Shop = MySqlShop
        if part == 1:
            with_live_rows()
        print(f"\n[4] 시험을 MySQL 로 ({part}/{parts})")
        code = pytest.main(["-p", "no:cacheprovider", "-q", "--tb=short", "--show-capture=no", "-W", "ignore",
                            *(os.path.join(tests_dir, f"{name}.py") for name in PLAN_TESTS)],
                           plugins=[OnMySql(part, parts)])
        check("시험이 모두 통과", code == 0)
    finally:
        scratch.dispose()
        with live_engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{SCRATCH}`"))

    print("\n[5] 실제 DB")
    check(f"'{LIVE_DB}' 의 부품 · 공구 · 계획 · Job 이 시작 때와 같음", snapshot(live_engine) == live_before)
    print()
    if failures:
        print(f"실패 {len(failures)}건: {failures}")
        return 1
    print("모두 통과 — 시험용 스키마는 지웠습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main(*(int(n) for n in sys.argv[1].split("/"))) if len(sys.argv) > 1 else main())
