"""REST API 직렬화 (api/serializers.py): 큰 원문 칸을 읽지 않고, 행이 늘어도 SELECT 횟수가 늘지 않는가.

models.py 는 XML 원문과 계획 XML 바이너리를 deferred() 로 선언한다. model_to_dict() 가 그 이름을 거르지 않으면 행마다
SELECT 가 한 번씩 더 나간다. 측정값으로 /export/all 이 16번에서 2,166번으로 늘었다 (가이드라인 P0-2).

라우터 함수를 SQLite 세션으로 직접 부른다. 실제 MySQL 은 쓰지 않는다.
"""
import datetime
import os
import sys

import pytest

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from api.routers import export, jobs, parts, tools
from api.serializers import DEFERRED_BINARY_COLUMNS, SENSITIVE_COLUMNS, XML_COLUMNS, model_to_dict
from DB import models
from DB.database import Base

XML, BLOB = "<원문>" + "x" * 2000 + "</원문>", b"<step_nc_plan/>" * 200


def _deferred():
    """{(테이블, 컬럼)} — models.py 에서 deferred() 로 선언한 칸."""
    return {(mapper.local_table.name, name) for mapper in Base.registry.mappers
            for name, attribute in mapper.column_attrs.items() if attribute.deferred}


# ---------------------------------------------------------------------------
# 이름 목록
# ---------------------------------------------------------------------------
def test_deferred_columns_and_excluded_names_are_the_same():
    """한쪽에만 넣으면 느려지거나(제외 누락), 있지도 않은 이름을 거르게 된다(오타)."""
    assert _deferred() == {("tool", "spec_xml"), ("workingstep", "spec_xml"), ("workingstep", "planned_tool_spec"),
                           ("job_tool_assignment", "tool_spec_xml"), ("workplan_file_archive", "stepnc_xml_content")}
    assert {column for _table, column in _deferred()} == XML_COLUMNS | DEFERRED_BINARY_COLUMNS


def test_names_are_excluded_only_where_they_are_deferred():
    """이름으로 거르므로, 같은 이름의 다른 칸이 있으면 그것까지 API 에서 사라진다."""
    named = {(table.name, column.name) for table in Base.metadata.sorted_tables for column in table.columns
             if column.name in XML_COLUMNS | DEFERRED_BINARY_COLUMNS}
    assert named == _deferred()


# ---------------------------------------------------------------------------
# 조회 횟수
# ---------------------------------------------------------------------------
class Counted:
    """rows 배수만큼 자료를 넣은 DB. selects 는 그동안 나간 SELECT 문."""

    def __init__(self, rows):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        with self.engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                conn.exec_driver_sql(str(CreateTable(table).compile(self.engine)).replace(" ON UPDATE CURRENT_TIMESTAMP", ""))
        with Session(self.engine) as db:
            self._fill(db, rows)
            db.commit()
        self.selects = []
        event.listen(self.engine, "before_cursor_execute", lambda conn, cursor, sql, *_rest: self.selects.append(sql)
                     if sql.lstrip().upper().startswith("SELECT") else None)

    @staticmethod
    def _fill(db, rows):
        m = models
        for n in range(1, rows + 1):
            db.add(m.Tool(tool_id=n, tool_code=f"T{n:02d}", iso14649_class="ENDMILL", cutter_diameter=12,
                          number_of_teeth=3, tool_domain="MILLING", spec_xml=XML, spec_xml_version="1.0",
                          spec_xml_sha256="a" * 64))
        db.flush()
        part = m.Part(part_name="Part", project_code="Proj", material_code="AL6061", material_standard="KS_D6701")
        plan = m.Workplan(part=part, program_code="O0911", nc_hash="XML:0123456789abcdef", plan_source="STEPNC_XML",
                          plan_xml_hash="0123456789abcdef")
        db.add_all([part, plan, m.CadFileArchive(part=part, file_name="a.stp", file_content=b"cad")])
        db.add(m.WorkplanFileArchive(workplan=plan, nc_file_content=b"O0911", stepnc_xml_content=BLOB,
                                     stepnc_xml_sha256="b" * 64))
        for n in range(1, rows + 1):
            db.add(m.Workingstep(workplan=plan, tool_id=n, step_order=n, tool_number=n, plan_step_id=f"WS{n:02d}",
                                 planned_tool_spec=XML, spec_xml=XML))
            other = m.Workplan(part=part, program_code=f"O{n:04d}", nc_hash="NOHASH")
            db.add_all([other, m.WorkplanFileArchive(workplan=other, stepnc_xml_content=BLOB)])
        job = m.Job(workplan=plan, work_id="260911132435", source_folder="Proj/Part/1",
                    start_time=datetime.datetime(2026, 9, 11, 13, 24, 35))         # 시작 시각이 있으면 env_memo 가 생긴다
        log = m.MachineLog(job=job, stats_source="TDMS")
        roughness = m.SurfaceRoughness(job=job, measure_name="1R", ra=0.4)
        db.add_all([job, log, roughness, m.Inspection(job=job, pass_fail="PASS"), m.JobFileArchive(job=job),
                    m.LogFileArchive(machine_log=log), m.SurfaceRoughnessArchive(surface_roughness=roughness),
                    m.User(username="u", password_hash="비밀", worker_name="작업자")])
        for n in range(1, rows + 1):
            db.add(m.JobToolAssignment(job=job, tool_number=n, tool_id=n, source="MANUAL", tool_spec_xml=XML))

    def call(self, function, *args, **kwargs):
        """(라우터가 돌려준 것, 그동안의 SELECT 수). 세션을 새로 열어 앞 조회의 결과를 다시 쓰지 않게 한다."""
        self.selects.clear()
        with Session(self.engine) as db:
            return function(*args, db=db, **kwargs), len(self.selects)


@pytest.fixture(scope="module")
def small():
    return Counted(3)


@pytest.fixture(scope="module")
def large():
    return Counted(12)


def _tools(db_):
    return db_.call(tools.list_tools, iso_class=None, mounted_only=False, skip=0, limit=100)


def test_tool_list_is_one_select(small, large):
    for source, rows in ((small, 3), (large, 12)):
        found, selects = _tools(source)
        assert found["total"] == len(found["items"]) == rows and selects == 1
    assert "spec_xml," not in large.selects[0] and "spec_xml_sha256" in large.selects[0]


def test_export_all_is_one_select_per_table(small, large):
    for source, rows in ((small, 3), (large, 12)):
        found, selects = source.call(export.export_all_database_data)
        tables = found["database"]
        assert selects == len(export.MODEL_MAP) == 16
        assert not [name for name, table in tables.items() if "error" in table or not table["count"]]
        for name in ("tool", "workingstep", "job_tool_assignment"):
            assert tables[name]["count"] == rows


@pytest.mark.parametrize("call", [
    lambda db_: db_.call(export.export_single_table, "workingstep", skip=0, limit=None),
    lambda db_: db_.call(export.export_single_table, "workplan_file_archive", skip=0, limit=None),
    lambda db_: db_.call(parts.get_part_detail, 1),
    lambda db_: db_.call(parts.get_workplan_detail, 1),
    lambda db_: db_.call(jobs.get_job_full_profile, 1),
], ids=["/export/table/workingstep", "/export/table/workplan_file_archive", "/parts/1", "/workplans/1", "/jobs/1/full"])
def test_selects_do_not_grow_with_the_rows(small, large, call):
    assert call(small)[1] == call(large)[1]


# ---------------------------------------------------------------------------
# 내용
# ---------------------------------------------------------------------------
def test_big_originals_and_passwords_are_not_in_the_response(small):
    found, _selects = small.call(export.export_all_database_data)
    responses = [found, _tools(small)[0], small.call(parts.get_workplan_detail, 1)[0], small.call(jobs.get_job_full_profile, 1)[0]]
    for response in responses:
        written = repr(response)
        assert "<원문>" not in written and "step_nc_plan" not in written and "비밀" not in written
    hidden = XML_COLUMNS | DEFERRED_BINARY_COLUMNS | SENSITIVE_COLUMNS
    assert not [name for table in found["database"].values() for name in hidden & set(table["records"][0])]


def test_the_short_new_columns_are_in_the_response(small):
    database = small.call(export.export_all_database_data)[0]["database"]
    first = {name: table["records"][0] for name, table in database.items()}
    assert {k: first["tool"][k] for k in ("tool_domain", "spec_xml_version")} == \
        {"tool_domain": "MILLING", "spec_xml_version": "1.0"}
    assert (first["workplan"]["plan_source"], first["workplan"]["process_type"]) == ("STEPNC_XML", "milling")
    assert database["workplan"]["records"][1]["plan_source"] == "NC"             # 적지 않으면 DB 기본값
    assert first["part"]["stock_shape"] == "block" and first["workingstep"]["plan_step_id"] == "WS01"
    assert first["workplan_file_archive"]["stepnc_xml_sha256"] == "b" * 64


def test_originals_can_be_asked_for(small):
    with Session(small.engine) as db:
        step = db.query(models.Workingstep).first()
        assert "spec_xml" in inspect(step).unloaded                                # 읽기 전까지는 가져오지 않는다
        found = model_to_dict(step, exclude_xml=False)
        assert found["spec_xml"] == found["planned_tool_spec"] == XML
        archive = db.query(models.WorkplanFileArchive).filter_by(workplan_id=1).one()
        found = model_to_dict(archive, exclude_binary=False)
        assert found["stepnc_xml_content"] == f"<binary {len(BLOB)} bytes>"
        assert "stepnc_xml_content" not in model_to_dict(archive, exclude_xml=False)
