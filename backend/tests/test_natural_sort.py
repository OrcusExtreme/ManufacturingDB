"""자연 정렬 (backend/natural_sort.py) 과 그것을 쓰는 곳 — 조도 CSV 읽는 순서, REST API 조도 목록.

사이트 PC Job 5 의 조도 측정 위치 '20261124_1R … 32R' 가 글자 순서(10R, 11R, 1R, 20R …)로 보이던 문제.
예전 수집이 파일을 글자 순서로 읽어 roughness_id 도 그 순서라, 화면은 id 순서를 그대로 쓰지 않는다.

실제 MySQL 은 건드리지 않는다 (API 확인은 인메모리 SQLite).
"""
import os
import sys

import pandas as pd
import pytest

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from natural_sort import natural_key, natural_sort_frame, natural_sorted

# 사이트 PC Job 5 의 측정 위치 (7R 은 없다)
SITE_JOB5 = [f"20261124_{n}R" for n in range(1, 33) if n != 7]


def test_measure_names_follow_their_numbers():
    as_stored = sorted(SITE_JOB5)            # 예전 수집 순서 = roughness_id 순서
    assert as_stored[:4] == ["20261124_10R", "20261124_11R", "20261124_12R", "20261124_13R"]
    assert natural_sorted(as_stored) == SITE_JOB5


def test_numbers_inside_names_compare_as_numbers():
    assert natural_sorted(["T100", "T10", "T9", "T01"]) == ["T01", "T9", "T10", "T100"]
    assert natural_sorted(["DB_Test10", "DB_Test2", "DB_Test"]) == ["DB_Test", "DB_Test2", "DB_Test10"]
    assert natural_sorted(["부품10", "부품2", "부품1"]) == ["부품1", "부품2", "부품10"]
    assert natural_sorted(["O1110.NC", "O911.nc", "O0912.nc"]) == ["O911.nc", "O0912.nc", "O1110.NC"]
    assert natural_sorted(["Job 10", "Job 9", "job 1"]) == ["job 1", "Job 9", "Job 10"]


def test_case_is_ignored_and_ties_are_deterministic():
    assert natural_sorted(["beta", "alpha", "Alpha"]) == ["Alpha", "alpha", "beta"]
    assert natural_sorted(["1", "01", "001"]) == ["001", "01", "1"]
    assert natural_key("DB_Test2") < natural_key("db_test10")


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NA, pd.NaT, "", "  "])
def test_missing_values_go_last(missing):
    out = natural_sorted(["b2", missing, "a10"])
    assert out[:2] == ["a10", "b2"]
    assert out[2] is missing


def test_key_picks_the_compared_value():
    rows = [("/x/b_10R.csv", "b_10R"), ("/x/b_2R.csv", "b_2R"), ("/x/b_1R.csv", "b_1R")]
    assert [r[1] for r in natural_sorted(rows, key=lambda r: r[1])] == ["b_1R", "b_2R", "b_10R"]


def test_frame_sort_is_stable_and_reindexed():
    df = pd.DataFrame({"part": ["P10", "P2", "P10", "P2"], "t": [1, 2, 3, 4]}, index=[7, 8, 9, 10])
    out = natural_sort_frame(df, "part")
    assert out["part"].tolist() == ["P2", "P2", "P10", "P10"]
    assert out["t"].tolist() == [2, 4, 1, 3]          # 같은 부품 안에서는 원래(시각) 순서
    assert out.index.tolist() == [0, 1, 2, 3]


def test_frame_sort_by_two_columns_and_empty_frame():
    df = pd.DataFrame({"a": ["x2", "x10", "x2"], "b": ["r10", "r1", "r9"]})
    assert natural_sort_frame(df, "a", "b")[["a", "b"]].values.tolist() == [["x2", "r9"], ["x2", "r10"], ["x10", "r1"]]
    empty = pd.DataFrame(columns=["measure_name"])
    assert natural_sort_frame(empty, "measure_name") is empty


CURVE_CSV = "PROFILENO:1\nDATAAXIS:X\nXPITCH:0.5\nDATANUM:3\n,0.0,0.1,0\n,0.5,-0.1,0\n,1.0,0.2,0\n"


def test_roughness_curves_are_read_in_measure_order(tmp_path):
    """조도 CSV 를 읽는 순서 = 측정 행이 들어가는 순서(roughness_id). 번호 순이어야 한다."""
    from parsers.roughness_parser import _find_curve_files

    for n in (10, 1, 2, 11, 20, 3):
        (tmp_path / f"표면조도평가곡선_20261124_{n}R.CSV").write_text(CURVE_CSV, encoding="euc-kr")
    (tmp_path / "메모.csv").write_text("a,b\n1,2\n", encoding="euc-kr")       # 평가곡선이 아닌 CSV 는 뺀다
    names = [os.path.basename(p) for p in _find_curve_files(str(tmp_path))]
    assert names == [f"표면조도평가곡선_20261124_{n}R.CSV" for n in (1, 2, 3, 10, 11, 20)]


@pytest.fixture
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from DB.database import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for table in Base.metadata.sorted_tables:
        if table.name != "tool":            # MySQL 전용 기본값이 있어 SQLite 로는 못 만든다 (조도와 무관)
            table.create(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()


def test_api_lists_roughness_in_measure_order(db):
    from DB.models import SurfaceRoughness
    from api.routers.jobs import get_job_roughness
    from api.serializers import job_to_full_dict
    from job_manager import get_or_create_job

    job = get_or_create_job(db, "Alchemist/DB_Test2/5")
    for name in sorted(SITE_JOB5):           # 예전 수집처럼 글자 순서로 넣는다 (roughness_id 도 그 순서)
        db.add(SurfaceRoughness(job_id=job.job_id, measure_name=name, ra=0.2, rq=0.3, rz=1.5))
    db.commit()

    assert [r["measure_name"] for r in get_job_roughness(job.job_id, db)["items"]] == SITE_JOB5
    assert [r["measure_name"] for r in job_to_full_dict(job)["surface_roughness"]] == SITE_JOB5


def test_api_lists_tools_by_t_number_then_stock(db):
    """REST API /tools: T번호를 번호로(T9 < T10 < T100), T번호 없는 재고는 뒤에. 쪽 나누기는 정렬 뒤에."""
    from sqlalchemy import text

    from DB.models import Tool
    from api.routers.tools import list_tools

    # 모델의 MySQL 전용 기본값 때문에 tool 은 모델로 못 만든다 — 같은 열 이름으로 SQLite 표를 만든다
    other = ", ".join(c.name for c in Tool.__table__.columns if c.name != "tool_id")
    db.execute(text(f"CREATE TABLE tool (tool_id INTEGER PRIMARY KEY, {other})"))
    for tool_id, code in ((1, None), (2, "T100"), (3, "T10"), (4, "T9"), (5, "T01"), (6, None)):
        db.execute(text("INSERT INTO tool (tool_id, tool_code, iso14649_class) VALUES (:i, :c, 'ENDMILL')"),
                   {"i": tool_id, "c": code})
    db.commit()

    page = list_tools(iso_class=None, mounted_only=False, skip=0, limit=100, db=db)
    assert page["total"] == 6
    assert [t["tool_id"] for t in page["items"]] == [5, 4, 3, 2, 1, 6]
    assert [t["tool_id"] for t in list_tools(iso_class=None, mounted_only=False, skip=2, limit=2, db=db)["items"]] == [3, 2]
    assert [t["tool_code"] for t in list_tools(iso_class=None, mounted_only=True, skip=0, limit=100, db=db)["items"]] \
        == ["T01", "T9", "T10", "T100"]
