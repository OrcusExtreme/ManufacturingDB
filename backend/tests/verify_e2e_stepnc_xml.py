"""공구 XML 과 공정계획 XML 을, 설치 파일이 만든 **시험용 설치본**에서 처음부터 끝까지 돌려 본다.

    python installer\\build_installer.py --test                       # 시험용 설치 파일을 만들어 설치한 뒤
    python backend\\tests\\verify_e2e_stepnc_xml.py D:\\mdb33test       # 그 설치 폴더를 준다

설치본의 파이썬 · 코드 · MySQL · 보관소를 그대로 쓰고, 수집기 · TDMS 변환기 · API 서버를 실제로 켠다. 화면은 Streamlit 의
AppTest 로 그려서 고르고 누른다. 시험용 부품(E2E_STEPNC_PART)을 만들었다가 끝나면 지운다. 1분쯤 걸린다.

운영 중인 DB 에서는 돌지 않는다. 시험용 설치 파일(--test)로 만든 설치본인지, 응답하는 MySQL 이 정말 그 설치본의 것인지
확인하고 아니면 시작하지 않는다. 공구 마스터를 바꿨다 되돌리는 단계가 있다.

검사 항목
  1. DB 구조: 더 붙일 컬럼이 없고 tool 의 컬럼 순서가 models.py 와 같다. 모든 공구의 spec_xml 이 규격에 맞고 제원과 같다
  2. 공구 마스터 XML 을 감시 폴더에 놓으면(엑셀처럼 임시 파일의 이름을 바꿔 저장해도) 반영되고, 원래 파일을 놓으면 원래대로 돌아온다
  3. 공정계획을 화면에서 등록하면 Job 없이도 계층형 마스터 데이터에 나온다. 틀린 파일은 등록되지 않는다. 첫 계획은 기존
     형식, 고친 계획은 표준 형식이고, 다른 프로그램이 만든 순수한 표준 파일도 하나 넣는다
  4. 등록된 계획과 TDMS 만으로 Job 을 만들고(NC 없음), 그 Job 의 계획을 바꾼다. 연결은 수집기가 한다. 파일 탐색기에서 새 계획을
     먼저 넣고 옛 파일을 지우거나, 이름을 바꿔 덮어 저장해도 다시 켜지 않고 알아챈다
  5. NC 로 만든 Job 은 예전처럼 NC 에서 워킹스텝을 얻고, 내보낸 XML 이 규격에 맞는다. 계획의 XML 은 올린 파일과 바이트까지 같다.
     공구의 게이지 길이가 없으면 표준 형식은 까닭을 알리고 거부하고, 공구 마스터에 넣으면 표준에 맞는 파일이 나온다
  6. 부품을 DB 와 폴더에서 모두 지우고 보관소로 되돌리면, 수집기가 같은 계획 · 같은 연결 · 같은 워킹스텝을 다시 만든다
  7. 시험용 부품을 지우면 원래 있던 행과 파일이 시작 때와 같다
"""
import configparser
import hashlib
import json
import logging
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

PROJECT, PART = "E2E_STEPNC", "E2E_STEPNC_PART"
PLAN_FILE, REVISED_FILE = "작업 지시.xml", "작업 지시 2판.xml"            # 앞은 기존 형식, 뒤는 표준 형식
OUTSIDE_FILE = "bracket.xml"                                          # 다른 프로그램이 만든 표준 파일을 본뜬 것
TOOL_MASTER = "공구 마스터.xml"
failures = []


def check(label, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + label + (f"  — {detail}" if not cond and detail != "" else ""), flush=True)
    if not cond:
        failures.append(label)
    return cond


# ---------------------------------------------------------------------------
# 시험용 설치본인지 확인하고, 그 설치본의 파이썬으로 다시 실행한다
# ---------------------------------------------------------------------------
def test_install(app_dir):
    """시험용 설치본이면 그 MySQL 설정을, 아니면 까닭을 적고 끝낸다."""
    state = configparser.ConfigParser(interpolation=None)
    state.read(os.path.join(app_dir, "installer", "install_state.ini"), encoding="ascii")
    if not state.has_section("mysql"):
        sys.exit(f"설치본이 아닙니다: {app_dir}")
    if state.get("mysql", "no_service", fallback="") != "1":
        sys.exit(f"시험용 설치본(build_installer.py --test)이 아니라 시작하지 않습니다: {app_dir}")
    return dict(state["mysql"])


def clean_env():
    """부른 쪽의 DB 접속 정보를 물려주지 않는다. 설치본은 자기 .env 를 읽어야 한다."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("DB_", "ORCUS_", "PYTHON"))}
    # 외기 온습도 기록은 인터넷에 묻는 일이라 끈다
    return env | {"WEATHER_AUTOFILL": "0", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def write_inputs(folder):
    """시험 파일들. 만드는 코드가 pytest 를 쓰는 시험 모듈에 있어, pytest 가 없는 설치본의 파이썬 대신 여기서 만든다."""
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:0] = [os.path.dirname(tests_dir), tests_dir]
    from plan_v2_support import EXTERNAL_PLAN, as_a_persons_plan, export, steps_from
    from test_pipeline_two_files import NC_TEXT, TDMS_NAME, build_rows, write_tdms
    from test_stepnc_xml_parser import synth_plan

    def named(root):
        root.find("workpiece/project_code").text, root.find("workpiece/part_name").text = PROJECT, PART

    plan = synth_plan(edit=named)
    faster = [step | {"feed_rate": 999.0} for step in steps_from(NC_TEXT)]
    _steps, standard = export(NC_TEXT, steps=faster, program="O1234", project_code=PROJECT, part_name=PART)
    with open(EXTERNAL_PLAN, "rb") as f:
        outside = f.read()
    for name, data in ((PLAN_FILE, plan), (REVISED_FILE, as_a_persons_plan(standard)), (OUTSIDE_FILE, outside),
                       ("broken.xml", plan.replace(b"<feed_rate>711.0<", "<feed_rate>빠르게<".encode(), 1)),
                       ("broken standard.xml", outside.replace(b'ref="tool.06"', b'ref="tool.07"')),
                       ("O1234.nc", NC_TEXT.encode())):
        with open(os.path.join(folder, name), "wb") as f:
            f.write(data)
    write_tdms(os.path.join(folder, TDMS_NAME), build_rows()[0])


def main(app_dir):
    app_dir = os.path.abspath(app_dir)
    test_install(app_dir)
    with tempfile.TemporaryDirectory(prefix="stepnc_e2e_") as work:
        write_inputs(work)
        return subprocess.run([os.path.join(app_dir, "runtime", "python.exe"), os.path.abspath(__file__), app_dir, work],
                              cwd=app_dir, env=clean_env()).returncode


# ---------------------------------------------------------------------------
# 여기부터 설치본의 파이썬
# ---------------------------------------------------------------------------
class Service:
    """설치본의 프로그램 하나. 나온 글은 lines 에 모은다."""

    def __init__(self, app_dir, *args, cwd=None):
        self.lines = []
        self.process = subprocess.Popen([sys.executable, *args], cwd=cwd or app_dir, env=clean_env(), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.append(line.rstrip())

    def stop(self):
        self.process.terminate()
        self.process.wait(20)


def until(cond, timeout=45):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.5)
    return False


def plain_value(value):
    """DB 에서 읽은 값을 계획에서 읽은 값과 견줄 수 있게 한다: JSON 은 풀고 DECIMAL 은 실수로."""
    if isinstance(value, str) and value[:1] in "[{":
        return json.loads(value)
    return float(value) if isinstance(value, Decimal) else value


def alike(stored, read):
    """DB 에서 읽은 값과 계획에서 읽은 값이 같은지. MySQL 의 FLOAT 은 유효 숫자 여섯 자리로 읽힌다."""
    if isinstance(stored, dict) and isinstance(read, dict):
        return stored.keys() == read.keys() and all(alike(stored[key], read[key]) for key in stored)
    if isinstance(stored, (list, tuple)) and isinstance(read, (list, tuple)):
        return len(stored) == len(read) and all(map(alike, stored, read))
    if isinstance(stored, float) or isinstance(read, float):
        return None not in (stored, read) and math.isclose(stored, read, rel_tol=1e-5, abs_tol=1e-9)
    return stored == read


def tree(folder, skip=()):
    """폴더의 모든 파일 {상대 경로: SHA-256}. skip 으로 시작하는 것은 뺀다."""
    found = {}
    for root, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, folder).replace("\\", "/")
            if not rel.startswith(skip or ("\0",)):
                with open(path, "rb") as f:
                    found[rel] = hashlib.sha256(f.read()).hexdigest()
    return found


class Screen:
    """화면 하나. 위젯은 key 로 찾는다."""

    def __init__(self, page):
        import streamlit as st
        from streamlit.testing.v1 import AppTest
        st.cache_data.clear()                 # 목록은 60초 기억한다. 사람이 화면을 새로 연 것과 같게 한다
        self.at = AppTest.from_function(page, default_timeout=120).run()
        self.ok()

    def ok(self):
        assert not self.at.exception, self.at.exception
        return self

    def do(self, widget):
        widget.run()
        return self.ok()

    def pick(self, key, value):
        kind = "radio" if key in ("dl_purpose", "dl_plan_from") else "selectbox"
        return self.do(getattr(self.at, kind)(key=key).set_value(value))

    def upload(self, key, name, data):
        return self.do(self.at.file_uploader(key=key).set_value((name, data, "application/octet-stream")))

    def click(self, key):
        return self.do(self.at.button(key=key).click())

    def says(self, words):
        return any(words in e.value for kind in ("error", "warning", "info", "success", "caption", "markdown")
                   for e in getattr(self.at, kind))


def upload_page():
    from components.data_upload import render_data_upload
    render_data_upload()


def tree_page():
    from components.master_tree import render_master_tree
    render_master_tree()


class EndToEnd:
    def __init__(self, app_dir, work):
        self.app_dir = app_dir
        self.inputs = {name: open(os.path.join(work, name), "rb").read() for name in os.listdir(work)}
        self.tdms = next(name for name in self.inputs if name.endswith(".tdms"))
        self.services, self.logs = [], []

        mysql = test_install(app_dir)
        from dotenv import dotenv_values
        os.environ.update({k: v for k, v in dotenv_values(os.path.join(app_dir, ".env")).items() if v is not None})
        sys.path[:0] = [os.path.join(app_dir, "backend"), os.path.join(app_dir, "frontend")]
        from sqlalchemy import text

        import DB.database as dbmod
        import vault_manager
        self.text, self.engine, self.Session = text, dbmod.engine, dbmod.SessionLocal
        self.raw, self.vault = vault_manager.RAW_DATA_ROOT, vault_manager.VAULT_ROOT
        self.processed = vault_manager.PROCESSED_ROOT
        # .env 만 바뀌어 다른 서버를 가리키는 일까지 막는다: 응답하는 서버의 데이터 폴더가 이 설치본의 것이어야 한다
        [(datadir, version)] = self.rows("SELECT @@datadir, VERSION()")
        same = os.path.normcase(os.path.realpath(datadir)) == os.path.normcase(os.path.realpath(mysql["datadir"]))
        inside = os.path.normcase(os.path.realpath(self.raw)).startswith(os.path.normcase(os.path.realpath(app_dir)))
        if not (same and inside):
            sys.exit(f"이 설치본의 MySQL 이 아니라 시작하지 않습니다: {datadir}")
        import psutil
        mine = os.path.normcase(sys.executable)
        for process in psutil.process_iter(["pid", "exe"]):
            if process.pid not in (os.getpid(), os.getppid()) and os.path.normcase(process.info["exe"] or "") == mine:
                sys.exit(f"이 설치본의 프로그램이 이미 돌고 있습니다 (PID {process.pid}). 끄고 다시 실행하세요.")
        print(f"설치본 {app_dir} · 판 {open(os.path.join(app_dir, 'installer', 'VERSION')).read().strip()} · "
              f"Python {sys.version.split()[0]} · MySQL {version} (포트 {mysql['port']})")

    # -- DB 와 폴더 ---------------------------------------------------------
    def rows(self, sql, **params):
        with self.engine.connect() as conn:
            return [tuple(row) for row in conn.execute(self.text(sql), params)]

    def everything(self):
        """계정을 뺀 모든 테이블의 행. 시각과, 공구 마스터를 바꿀 때 다시 매기는 번호는 뺀다."""
        from DB.database import Base
        found = {}
        for table in Base.metadata.sorted_tables:
            if table.name.startswith("app_"):
                continue
            columns = [c.name for c in table.columns if c.name not in ("created_at", "updated_at")]
            found[table.name] = sorted(map(repr, self.rows(f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM `{table.name}`")))
        return found

    def tools(self, but=()):
        from DB.models import Tool
        columns = [c.name for c in Tool.__table__.columns if c.name not in ("created_at", "updated_at", *but)]
        return self.rows(f"SELECT {', '.join(columns)} FROM tool ORDER BY tool_id")

    def plans(self):
        """시험용 부품의 Workplan 마다 (프로그램, 해시, 출처, 연결된 Job 폴더들, 워킹스텝 값)."""
        from parsers.stepnc_xml_parser import STEP_COLUMNS
        steps = ", ".join(STEP_COLUMNS)
        return [(program, nc_hash, source,
                 [folder for folder, in self.rows("SELECT source_folder FROM job WHERE workplan_id = :w ORDER BY 1", w=workplan_id)],
                 self.rows(f"SELECT {steps} FROM workingstep WHERE workplan_id = :w ORDER BY step_order", w=workplan_id))
                for workplan_id, program, nc_hash, source in self.rows(
                    "SELECT workplan_id, program_code, nc_hash, plan_source FROM workplan JOIN part USING (part_code) "
                    "WHERE part_name = :p ORDER BY nc_hash", p=PART)]

    def converted(self, folder):
        """변환이 끝난 Job 의 가공 구간 JSON. 아직이면 None."""
        found = self.rows("SELECT machining_window FROM job JOIN job_file_archive USING (job_id) "
                          "WHERE source_folder = :f AND tdms_parquet_raw_path IS NOT NULL", f=folder)
        return json.loads(found[0][0]) if found and found[0][0] else None

    def job_hash(self, folder):
        found = self.rows("SELECT nc_hash FROM job JOIN workplan USING (workplan_id) WHERE source_folder = :f", f=folder)
        return found[0][0] if found else None

    def erase(self, vault):
        """시험용 부품을 DB 와 폴더에서 지운다. 수집기가 켜져 있으면 지운 파일을 되돌리므로 먼저 끈다."""
        self.stop()
        with self.engine.begin() as conn:
            conn.execute(self.text("DELETE FROM part WHERE part_name = :p"), {"p": PART})        # 나머지는 외래키가 함께 지운다
        for folder in (self.raw, self.processed) + ((self.vault,) if vault else ()):
            shutil.rmtree(os.path.join(folder, PROJECT), ignore_errors=True)

    # -- 프로그램 -----------------------------------------------------------
    def start(self):
        self.services = [Service(self.app_dir, os.path.join("backend", name))
                         for name in ("data_insert_recognization.py", "tdms_visualizer.py")]
        if not until(lambda: any("모니터링 시작" in line for line in self.services[0].lines), 60):
            print("\n".join(self.services[0].lines[-20:]))
            sys.exit("수집기가 뜨지 않았습니다.")

    def stop(self):
        for service in self.services:
            service.stop()
            self.logs += service.lines
        self.services = []

    def settled(self, get=None):
        """값이 3초 동안 그대로일 때까지 기다렸다가 돌려준다."""
        get = get or self.everything
        before = get()
        for _ in range(20):
            time.sleep(3)
            now = get()
            if now == before:
                break
            before = now
        return before

    # -- 검사 ---------------------------------------------------------------
    def structure(self):
        print("\n[1] DB 구조와 공구 XML")
        import tool_inserter
        import tool_xml
        from DB.models import Tool
        from DB.schema_patch import ensure_schema
        order = [name for name, in self.rows("SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() "
                                             "AND table_name = 'tool' ORDER BY ordinal_position")]
        check("tool 의 컬럼 순서가 models.py 와 같음", order == [c.name for c in Tool.__table__.columns], order)
        total, empty = self.rows("SELECT COUNT(*), COALESCE(SUM(spec_xml IS NULL), 0) FROM tool")[0]
        check(f"공구 {total}개 모두 spec_xml 이 있음", total > 0 and empty == 0, f"빈 공구 {empty}개")
        with self.engine.begin() as conn:
            again = tool_inserter.backfill_spec_xml(conn)
        check("spec_xml 이 지금 제원과 같음 (다시 채울 것이 없음)", again == (0, []), again)
        # ensure_schema 는 빈 spec_xml 도 채우므로 위 검사들보다 뒤에 부른다
        check("더 붙일 컬럼이 없음", ensure_schema(verbose=False) == [])
        catalog = tool_inserter.export_tool_master_xml()
        rows = tool_xml.parse_tool_catalog_xml(catalog)
        check("내보낸 공구 마스터 XML 이 규격에 맞고 DB 와 같음",
              [row["spec_xml_sha256"] for row in rows] == tool_inserter._spec_xml_hashes())
        # V3.3.7 에서 올라온 설치본의 정본은 다음에 공구 마스터를 바꿀 때까지 옛 형식으로 남는다. 내용은 어느 쪽이든 같아야 한다
        self.kept_v1 = self.kept_tools() == tool_inserter.export_tool_master_xml(fmt="v1")
        check(f"보관소의 공구 마스터 정본이 DB 와 같음 ({'기존' if self.kept_v1 else '표준'} 형식)",
              self.kept_v1 or self.kept_tools() == catalog)
        return catalog

    def kept_tools(self):
        """보관소의 공구 마스터 정본."""
        with open(os.path.join(self.vault, TOOL_MASTER), "rb") as f:
            return f.read()

    def tool_master(self, catalog):
        print("\n[2] 감시 폴더의 공구 마스터 XML")
        from lxml import etree

        import tool_inserter
        path = os.path.join(self.raw, TOOL_MASTER)
        if os.path.exists(path):
            print(f"  --   감시 폴더에 {TOOL_MASTER} 이 이미 있어 건너뜁니다")
            return
        root = etree.fromstring(tool_inserter.export_tool_master_xml(fmt="v1"))      # 고친 파일은 옛 형식, 되돌리는 파일은 표준 형식
        shopfloor = root.find("*/shopfloor")
        memo = shopfloor.find("memo")
        if memo is None:
            memo = etree.SubElement(shopfloor, "memo")
        memo.text = "E2E_STEPNC 시험"
        before = self.tools()
        changed_only = ("memo", "spec_xml", "spec_xml_sha256")
        rest = self.tools(but=changed_only)
        try:
            for label, data, done in (("고친 파일이 반영되고 다른 값은 그대로", etree.tostring(root, encoding="UTF-8", xml_declaration=True),
                                       lambda: self.rows("SELECT COUNT(*) FROM tool WHERE memo = 'E2E_STEPNC 시험'") == [(1,)]
                                       and self.tools(but=changed_only) == rest),
                                      ("원래 파일을 놓으면 원래대로", catalog, lambda: self.tools() == before)):
                check(label, self.put_tools(data, done))
        finally:
            self.reset_tools(catalog, before)

    def put_tools(self, data, done):
        """감시 폴더에 공구 마스터를 놓고 수집기가 반영할 때까지 기다린다."""
        import tool_inserter
        path = os.path.join(self.raw, TOOL_MASTER)
        with open(path + ".새로", "wb") as f:
            f.write(data)
        os.replace(path + ".새로", path)                      # 엑셀과 여러 편집기가 이렇게 저장한다
        # 정본까지 쓴 뒤에 다음 파일을 놓는다. 수집기는 정본보다 오래된 파일을 반영하지 않는다
        return until(lambda: done() and self.kept_tools() == tool_inserter.export_tool_master_xml())

    def reset_tools(self, catalog, before):
        """감시 폴더의 공구 마스터를 치운다. 앞에서 실패했어도 DB 의 공구 마스터는 원래대로 돌려놓는다."""
        import tool_inserter
        path = os.path.join(self.raw, TOOL_MASTER)
        self.stop()                           # 켜져 있으면 지운 파일을 되돌린다
        with open(path, "wb") as f:
            f.write(catalog)
        if self.tools() != before:
            tool_inserter.parse_and_insert_tools(path)
        os.remove(path)
        self.start()

    def registration(self):
        print("\n[3] 공정계획 선등록")
        from components.data_upload import PLAN_PURPOSE
        os.makedirs(os.path.join(self.raw, PROJECT, PART))      # AppTest 는 목록에 없는 이름을 고르지 못한다. 폴더만 있어도 목록에 나온다
        self.plan_hash, self.revised_hash, self.outside_hash = (self.hash_of(name) for name in (PLAN_FILE, REVISED_FILE, OUTSIDE_FILE))
        screen = Screen(upload_page).pick("dl_purpose", PLAN_PURPOSE).pick("dl_project", PROJECT).pick("dl_part", PART)
        screen.upload("uploader_plan_only", "broken.xml", self.inputs["broken.xml"])
        check("틀린 파일은 까닭을 알리고 등록 단추가 없음", screen.says("공정계획으로 받을 수 없습니다") and screen.says("feed_rate")
              and not [b for b in screen.at.button if b.key == "btn_submit_plan"])
        screen.upload("uploader_plan_only", "broken standard.xml", self.inputs["broken standard.xml"])
        check("틀린 표준 파일도 까닭을 알리고 등록 단추가 없음", screen.says("공정계획으로 받을 수 없습니다") and screen.says("tool.07")
              and not [b for b in screen.at.button if b.key == "btn_submit_plan"])
        for name in (PLAN_FILE, REVISED_FILE):
            screen.upload("uploader_plan_only", name, self.inputs[name]).click("btn_submit_plan")
            check(f"{name}: 등록했다고 알림", screen.says("새 공정계획으로 등록했습니다"))
        time.sleep(3)                                           # 수집기도 같은 파일을 읽는다
        found = self.settled(self.plans)
        check("계획 둘이 Job 없이 남아 있음 (수집기가 다시 읽어도 하나씩)",
              {(p[0], p[1], p[2], len(p[3])) for p in found} == {("O1234", h, "STEPNC_XML", 0) for h in (self.plan_hash, self.revised_hash)}
              and len(found) == 2, [p[:4] for p in found])
        from parsers.stepnc_xml_parser import STEP_COLUMNS, read_plan
        planned = {f"XML:{plan.plan_xml_hash}": [step["feed_rate"] for step in plan.steps]
                   for plan in (read_plan(self.inputs[name]) for name in (PLAN_FILE, REVISED_FILE))}
        feeds = {p[1]: [step[STEP_COLUMNS.index("feed_rate")] for step in p[4]] for p in found}
        check("워킹스텝이 계획의 값 (기존 형식 711 · 표준 형식 999 mm/min)", feeds == planned
              and [set(planned[h]) for h in (self.plan_hash, self.revised_hash)] == [{711.0}, {999.0}], feeds)
        stored = {f"{PROJECT}/{PART}/STEPNC_Plans/{name}": hashlib.sha256(self.inputs[name]).hexdigest() for name in (PLAN_FILE, REVISED_FILE)}
        check("감시 폴더와 보관소에 올린 파일 그대로", all({k: v for k, v in tree(root).items() if k.startswith(PROJECT)} == stored
                                                for root in (self.raw, self.vault)))

        from streamlit.testing.v1 import AppTest
        page = AppTest.from_function(tree_page, default_timeout=120)
        page.session_state["mt_selected_parts"] = [PART]
        page.run()
        titles = [e.label for e in page.expander]
        check("계층형 마스터 데이터에 Job 없는 계획 둘이 나옴",
              not page.exception and sum("O1234" in t and "STEP-NC XML" in t and "Job 없음 (선등록)" in t for t in titles) == 2, titles)
        self.outside_plan(screen)

    def outside_plan(self, screen):
        """다른 프로그램이 만든 순수한 표준 파일. 절삭 속도와 날당 이송으로 적혀 있어 환산해 넣는다."""
        from parsers.stepnc_xml_parser import STEP_COLUMNS, read_plan
        screen.upload("uploader_plan_only", OUTSIDE_FILE, self.inputs[OUTSIDE_FILE])
        check("표준 파일에서 무엇을 환산했는지 알림", screen.says("절삭 속도 5 m/s") and screen.says("날당 이송 0.1 mm"))
        screen.click("btn_submit_plan")
        check(f"{OUTSIDE_FILE}: 등록했다고 알림", screen.says("새 공정계획으로 등록했습니다"))
        time.sleep(3)
        [rows] = [p[4] for p in self.settled(self.plans) if p[1] == self.outside_hash] or [[]]
        names = ("step_order", "tool_number", "feature_type", "operation_type", "spindle_speed", "feed_rate", "start_position", "end_position")
        steps = read_plan(self.inputs[OUTSIDE_FILE]).steps
        stored, read = [[plain_value(row[STEP_COLUMNS.index(n)]) for n in names] for row in rows], [[step[n] for n in names] for step in steps]
        check("표준 파일의 워킹스텝이 읽은 값과 같음", len(steps) == 5 and alike(stored, read), (stored, read))

    def hash_of(self, name):
        import parsers.stepnc_xml_parser as sp
        return f"XML:{sp.plan_hash_of(self.inputs[name])[:16]}"

    def workplan_id(self, nc_hash):
        return self.rows("SELECT workplan_id FROM workplan JOIN part USING (part_code) WHERE part_name = :p AND nc_hash = :h",
                         p=PART, h=nc_hash)[0][0]

    def job_screen(self, job=None):
        from components.data_upload import NEW_JOB_LABEL
        screen = Screen(upload_page).pick("dl_project", PROJECT).pick("dl_part", PART)
        return screen.pick("dl_job", next(o for o in screen.at.selectbox(key="dl_job").options if o.endswith(job or NEW_JOB_LABEL)))

    def new_job(self, screen):
        """업로드 단추를 누르고 새로 생긴 Job 의 폴더를 돌려준다. 번호는 DB 에 있던 Job 에 따라 다르다."""
        folders = lambda: {f for f, in self.rows("SELECT source_folder FROM job") if f.startswith(f"{PROJECT}/{PART}/")}
        before = folders()
        screen.click("btn_submit_upload")
        [folder] = folders() - before
        return folder

    def follow(self, screen, nc_hash):
        from components.plan_upload import REGISTERED
        return screen.pick("dl_plan_from", REGISTERED).pick(f"dl_plan_id::{PROJECT}::{PART}", self.workplan_id(nc_hash))

    def jobs(self):
        print("\n[4] 계획을 따르는 Job")
        screen = self.follow(self.job_screen(), self.plan_hash).upload("uploader_tdms", self.tdms, self.inputs[self.tdms])
        self.job = self.new_job(screen)
        folder = tree(os.path.join(self.raw, *self.job.split("/")))
        check("화면이 계획 사본과 TDMS 를 Job 폴더에 놓음 (NC 없음)", {k: v for k, v in folder.items() if k.startswith(("XML/", "TDMS/", "NC/"))} ==
              {k: hashlib.sha256(self.inputs[k.split("/")[1]]).hexdigest() for k in (f"XML/{PLAN_FILE}", f"TDMS/{self.tdms}")}, list(folder))
        check("수집기가 Job 을 그 계획에 연결", until(lambda: self.job_hash(self.job) == self.plan_hash))
        check("TDMS 를 변환하고 계획 절삭 거리를 적음",
              until(lambda: (self.converted(self.job) or {}).get("plan_cutting_distance") is not None), self.converted(self.job))
        [(number, code, spec, current)] = self.rows(
            "SELECT a.tool_number, t.tool_code, a.tool_spec_xml, t.spec_xml FROM job_tool_assignment a JOIN job USING (job_id) "
            "LEFT JOIN tool t ON t.tool_id = a.tool_id WHERE source_folder = :f", f=self.job) or [(None,) * 4]
        check("사용 공구가 계획의 T번호로 적히고 그때의 XML 을 남김", number == 6 and (code is None or code == "T06" and spec == current),
              (number, code))

        screen = self.follow(self.job_screen(self.job), self.revised_hash)
        [box] = [c for c in screen.at.checkbox if c.key.startswith("dl_plan_swap")]
        screen.do(box.check()).click("btn_submit_upload")
        check("계획을 바꾸면 수집기가 연결을 옮김", until(lambda: self.job_hash(self.job) == self.revised_hash))
        self.swap_by_hand(os.path.join(self.raw, *self.job.split("/"), "XML"))

        print("\n[5] NC 로 만든 Job 과 내보내기")
        import parsers.stepnc_xml_parser as sp
        self.nc_job = self.new_job(self.job_screen().upload("uploader_tdms", self.tdms, self.inputs[self.tdms])
                                   .upload("uploader_nc", "O1234.nc", self.inputs["O1234.nc"]))
        nc_hash = hashlib.md5(self.inputs["O1234.nc"]).hexdigest()[:8]
        check("NC Job 은 이름이 같은 계획과 섞이지 않고 자기 Workplan 을 가짐", until(lambda: self.job_hash(self.nc_job) == nc_hash and
              (self.converted(self.nc_job) or {}).get("nc_sha256") is not None), self.job_hash(self.nc_job))
        workplan_id = self.workplan_id(nc_hash)
        with self.Session() as db:
            exported = sp.export_file(db, workplan_id, "v1")
            try:                                        # 공구 마스터에 게이지 길이가 없으면 표준 형식으로는 내보낼 수 없다
                standard, lacking = sp.export_file(db, workplan_id).content, []
            except sp.StepNcPlanError as e:
                standard, lacking = None, e.problems
        from lxml import etree
        from stepnc_binding import read_document, strip_extension
        check("표준 형식은 표준에 맞거나, 모자란 값을 알리고 거부함", bool(lacking) if standard is None else
              [read_document(data).problems for data in (standard, strip_extension(standard))] == [[], []], lacking)
        root = etree.fromstring(exported.content)
        kept = [c for c in sp.STEP_COLUMNS if c not in ("plan_step_id", "feature_id_ref", "operation_id_ref", "allowance", "setup_info",
                                                        "plan_note", "planned_tool_spec", "spec_xml")]
        stored = self.rows(f"SELECT {', '.join(kept)} FROM workingstep WHERE workplan_id = :w ORDER BY step_order", w=workplan_id)
        check("NC 에서 만든 XML 이 규격에 맞고, 다시 읽은 워킹스텝이 DB 와 같음",
              sp.plan_schema().validate(root) and root.get("generated_from") == "NC" and stored
              and [[plain_value(v) for v in row] for row in stored] == [[step[c] for c in kept] for step in sp.steps_from_plan(root)])
        self.api(workplan_id, exported.content)

    def swap_by_hand(self, folder):
        """화면을 쓰지 않고 Job 폴더의 계획을 바꾼다. 끝나면 폴더도 연결도 처음과 같다."""
        kept, other = os.path.join(folder, REVISED_FILE), os.path.join(folder, "바꿀 계획.xml")
        with open(other, "wb") as f:
            f.write(self.inputs[PLAN_FILE])
        time.sleep(4)
        check("새 계획을 먼저 넣으면 연결은 그대로", self.job_hash(self.job) == self.revised_hash, self.job_hash(self.job))
        os.remove(kept)
        check("이어서 옛 파일을 지우면 연결을 옮김", until(lambda: self.job_hash(self.job) == self.plan_hash), self.job_hash(self.job))
        with open(other + ".새로", "wb") as f:
            f.write(self.inputs[REVISED_FILE])
        os.replace(other + ".새로", other)
        check("이름을 바꿔 덮어 저장한 계획을 읽음", until(lambda: self.job_hash(self.job) == self.revised_hash), self.job_hash(self.job))
        os.rename(other, kept)
        time.sleep(4)
        check("이름만 바꾸면 연결은 그대로이고 옛 이름의 사본이 생기지 않음",
              self.job_hash(self.job) == self.revised_hash and os.listdir(folder) == [REVISED_FILE], os.listdir(folder))

    def api(self, nc_workplan, nc_xml):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = Service(self.app_dir, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(port),
                         cwd=os.path.join(self.app_dir, "backend"))
        try:
            def ask(path):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1{path}", timeout=20) as answer:
                        return answer.status, answer.read()
                except urllib.error.HTTPError as e:
                    return e.code, e.read()
                except OSError:
                    return None, None

            def get(path):
                status, body = ask(path)
                return body if status == 200 else None
            until(lambda: get("/overview") is not None, 40)
            import tool_inserter
            check("API: 계획의 XML 은 올린 파일과 바이트까지 같음 (기존 형식 · 표준 형식 · 다른 프로그램)",
                  [get(f"/workplans/{self.workplan_id(h)}/xml") for h in (self.plan_hash, self.revised_hash, self.outside_hash)]
                  == [self.inputs[name] for name in (PLAN_FILE, REVISED_FILE, OUTSIDE_FILE)])
            check("API: NC Workplan 의 XML 은 화면과 같음", get(f"/workplans/{nc_workplan}/xml?format=v1") == nc_xml)
            check("API: 공구 마스터 XML", get("/tools/export/xml") == tool_inserter.export_tool_master_xml())
            self.standard_form(nc_workplan, ask)
        finally:
            server.stop()
            self.logs += server.lines

    def standard_form(self, workplan_id, ask):
        """NC 로 만든 계획의 표준 형식. T06 의 게이지 길이를 비우고 받아 보고, 넣고 받아 본다 (시험용 값: 게이지 120.5, 날장 30)."""
        import parsers.stepnc_xml_parser as sp
        import tool_inserter
        import tool_xml
        from stepnc_binding import GENERATED_FROM_NC, SYSTEM_NAME, read_document
        if os.path.exists(os.path.join(self.raw, TOOL_MASTER)):
            print(f"  --   감시 폴더에 {TOOL_MASTER} 이 이미 있어 건너뜁니다")
            return
        catalog, before = tool_inserter.export_tool_master_xml(), self.tools()

        def measured(gauge, edge):
            rows = tool_xml.parse_tool_catalog_xml(catalog)
            [t06] = [row for row in rows if row["tool_code"] == "T06"]
            t06 |= {"gauge_length": gauge, "cutting_edge_length": edge}
            t06 |= tool_xml.spec_xml_columns(t06, extensions_from=t06["spec_xml"])
            return self.put_tools(tool_xml.export_tool_catalog_xml(rows),
                                  lambda: self.rows("SELECT gauge_length, cutting_edge_length FROM tool WHERE tool_code = 'T06'") == [(gauge, edge)])

        address = f"/workplans/{workplan_id}/xml"
        try:
            applied = measured(None, None)
            status, body = ask(address)
            check("API: 게이지 길이가 없으면 표준 형식은 409 와 까닭, 기존 형식은 그대로", applied and status == 409
                  and "T06" in body.decode() and "게이지 길이" in body.decode() and ask(address + "?format=v1")[0] == 200, (applied, status, body))
            applied = measured(120.5, 30.0)
            (status, body), (_, pure) = ask(address), ask(address + "?standard_only=true")
            if check("API: 게이지 길이를 넣으면 표준 형식이 나옴", applied and status == 200, (applied, status, body[:300])):
                check("표준 파일과 확장을 뺀 파일이 모두 표준에 맞음",
                      [read_document(data).problems for data in (body, pure)] == [[], []] and b"mdb" in body and b"mdb" not in pure)
                names = ("step_order", "tool_number", "feature_type", "operation_type", "spindle_speed", "feed_rate", "cutting_distance",
                         "start_position", "end_position")
                stored = [[plain_value(v) for v in row] for row in self.rows(
                    f"SELECT {', '.join(names)} FROM workingstep WHERE workplan_id = :w ORDER BY step_order", w=workplan_id)]
                # NC 로 만들었다는 표시를 떼야 계획으로 읽힌다
                plan = sp.read_plan(body.replace(b' generated_from="NC"', b"").replace(GENERATED_FROM_NC.encode(), SYSTEM_NAME.encode()))
                read = [[step[n] for n in names] for step in plan.steps]
                check("표준 파일을 다시 읽은 워킹스텝이 DB 와 같음", stored and alike(stored, read), (stored, read))
        finally:
            self.reset_tools(catalog, before)
        check("공구 마스터를 원래대로 돌려놓음", self.tools() == before)

    def rebuild(self):
        print("\n[6] 보관소로 되돌려 다시 수집")
        import parsers.stepnc_xml_parser as sp
        made = tuple(f"{folder.split('/', 1)[1]}/processed_parquet" for folder in (self.job, self.nc_job))
        before, files = self.settled(self.plans), tree(os.path.join(self.raw, PROJECT), skip=made)
        self.erase(vault=False)
        gone = self.plans() == [] and not os.path.exists(os.path.join(self.raw, PROJECT))
        restored = subprocess.run([sys.executable, os.path.join("backend", "restore_from_vault.py"), "--apply"], cwd=self.app_dir,
                                  env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")
        after = tree(os.path.join(self.raw, PROJECT))
        check("지운 파일이 모두 같은 내용으로 돌아옴", gone and restored.returncode == 0 and {k: after.get(k) for k in files} == files,
              sorted(set(files) ^ set(after)) or restored.stdout[-500:])
        self.start()
        until(lambda: self.converted(self.job) and self.converted(self.nc_job) and len(self.plans()) == len(before), 60)
        again = self.settled(self.plans)
        check("계획 · Job 의 연결이 지우기 전과 같음", [p[:4] for p in again] == [p[:4] for p in before], ([p[:4] for p in before], [p[:4] for p in again]))
        # 화면에서 고른 공구 지정은 DB 에만 있다. 되살린 NC Job 은 지름을 공구 마스터에서 얻으므로 그 출처를 적은 문구만 다르다
        def steps(plan):
            rows = [dict(zip(sp.STEP_COLUMNS, row)) for row in plan[4]]
            for row in rows:
                shape = json.loads(row["feature_geometry"] or "{}")
                if plan[2] == "NC":
                    shape.pop("basis", None)
                row["feature_geometry"] = shape
            return rows
        was, now = [steps(p) for p in before], [steps(p) for p in again]
        check("워킹스텝이 지우기 전과 같음", now == was, [(name, a[name], b[name]) for old, new in zip(was, now)
                                                 for a, b in zip(old, new) for name in a if a[name] != b[name]])
        check("Job 은 마지막에 고른 계획을 따름", self.job_hash(self.job) == self.revised_hash, self.job_hash(self.job))

    def run(self):
        self.erase(vault=True)                                   # 지난 실행이 중간에 끊겼으면 남아 있다
        catalog = self.structure()
        self.start()
        try:
            rows = self.settled()                                # 설치 뒤 처음 켠 수집기가 할 일을 마칠 때까지
            raw, vault = tree(self.raw), tree(self.vault)
            self.tool_master(catalog)
            check("바꾸고 되돌린 뒤의 정본은 표준 형식", self.kept_tools() == catalog)
            if self.kept_v1:
                vault[TOOL_MASTER] = hashlib.sha256(catalog).hexdigest()
            self.registration()
            self.jobs()
            self.rebuild()
        finally:
            self.erase(vault=True)
        # 되돌리기는 보관소에만 있던 원본도 감시 폴더에 채운다. 남겨 두면 다음 실행이 [2] 를 건너뛰므로, 보관소에 있는 것만 치운다
        kept = tree(self.vault)
        for name, digest in tree(self.raw).items():
            if name not in raw and kept.get(name) == digest:
                os.remove(os.path.join(self.raw, name))
        print("\n[7] 정리")
        now = self.everything()
        check("원래 있던 행이 그대로", now == rows, [name for name in rows if now[name] != rows[name]])
        for label, folder, files in (("감시 폴더", self.raw, raw), ("보관소", self.vault, vault)):
            left = tree(folder)
            check(f"원래 있던 {label}의 파일이 그대로", {k: left.get(k) for k in files} == files,
                  [k for k in files if left.get(k) != files[k]])
            check(f"{label}에 남은 파일이 없음", not set(left) - set(files), sorted(set(left) - set(files))[:5])
        wrong = [line for line in self.logs if "Traceback" in line or "[오류]" in line or "에러" in line]
        check("프로그램이 오류를 적지 않음", not wrong, wrong[:5])
        if failures:
            print("\n프로그램이 적은 글 (마지막 80줄)\n" + "\n".join(self.logs[-80:]))


def inside(app_dir, work):
    logging.disable(logging.WARNING)                         # 서버 없이 화면을 그린다는 Streamlit 의 경고가 화면마다 나온다
    end_to_end = EndToEnd(app_dir, work)
    end_to_end.run()
    end_to_end.engine.dispose()
    print()
    if failures:
        print(f"실패 {len(failures)}건: {failures}")
        return 1
    print("모두 통과 — 시험용 부품은 지웠습니다.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else inside(sys.argv[1], sys.argv[2]))
