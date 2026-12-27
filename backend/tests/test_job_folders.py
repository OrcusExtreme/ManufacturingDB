"""수집 폴더 하나 = Job 하나. 폴더 번호가 job_id 와 달라도 서로 다른 폴더가 한 Job 으로 합쳐지지 않는다.

폴더 번호는 사람이 정하거나 예전 DB 에서 온 것이고 job_id 는 지금 DB 가 매긴다. 둘은 같을 때가 많지만 약속은 아니다.
V3.3.5 까지는 폴더 '2' 의 Job 을 못 찾으면 job_id 2 인 Job 을 같은 부품이라는 이유로 가져갔다. 그 Job 이 폴더 '10' 의
것이면 두 Job 이 하나가 됐다 (빈 DB 로 복원할 때 수집기가 폴더를 이름순 1 · 10 · 2 로 읽는다).

  * 수집: 어떤 순서로 와도 폴더마다 자기 Job (NC · TDMS · 조도 · 장비 XML · 공정계획 · etc)
  * 복원: 보관소에서 새 DB 로 되돌려도 원래와 같다
  * 업로드 화면: 새 Job 의 폴더는 아무도 쓰지 않는 번호다
  * 삭제 감지: 지워진 폴더의 Job 만 복원한다

실제 MySQL · 보관소 · data 폴더는 건드리지 않는다 (인메모리 SQLite, 임시 폴더). 실제 MySQL 과 수집기 프로세스로
돌리는 것은 verify_job_folders.py 다.
"""
import itertools
import os
import random
import shutil
import sys
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(os.path.dirname(backend_dir), "frontend")
for path in (backend_dir, FRONTEND, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import DB.schema_patch
with pytest.MonkeyPatch.context() as _patch:      # components.common 은 불러올 때 실제 DB 의 구조를 맞춘다. 시험에서는 하지 않는다
    _patch.setattr(DB.schema_patch, "ensure_schema", lambda **_options: None)
    from components import common, data_upload, tool_picker

import job_manager
import parsers.log_parser as log_parser
import parsers.roughness_parser as roughness_parser
import recovery_engine
import restore_from_vault
import streamlit as st
from DB.models import Job, JobFileArchive, Part, SurfaceRoughness, Workplan, WorkplanFileArchive
from streamlit.testing.v1 import AppTest
from test_pipeline_two_files import NC_TEXT, XML_LATE, build_rows, write_tdms
from test_stepnc_xml_parser import make_shop, synth_plan

PART = "Synth/Part"
BY_NAME = [1, 10, 11, 12, 2, 3, 4, 5, 6, 7, 8, 9]        # 수집기가 폴더를 읽는 순서 (이름순)
SHUFFLED = [random.Random(seed).sample(BY_NAME, len(BY_NAME)) for seed in (1, 2, 3)]


@pytest.fixture(scope="module")
def tdms_bytes(tmp_path_factory):
    path = tmp_path_factory.mktemp("tdms") / "a.tdms"
    write_tdms(str(path), build_rows()[0])
    return path.read_bytes()


@pytest.fixture
def shop(tmp_path, monkeypatch, tdms_bytes):
    shop = make_shop(tmp_path, monkeypatch)
    session = lambda: shop.Session()        # noqa: E731 — new_database 뒤에도 지금 DB 를 연다
    for module in (roughness_parser, log_parser):
        monkeypatch.setattr(module, "SessionLocal", session)
    monkeypatch.setattr(roughness_parser, "RAW_DATA_ROOT", str(shop.raw))
    monkeypatch.setattr(roughness_parser, "PROCESSED_DIR", str(shop.processed))
    shop.tdms = tdms_bytes
    return shop


def files_of(number, tdms):
    """폴더 하나의 파일들. 번호마다 프로그램 · 가공 날짜 · 조도가 모두 다르다."""
    curve = "\n".join(["DATAAXIS:X", "XPITCH:0.5", "DATANUM:4", *(f",{i},{z * number}" for i, z in enumerate((1, -1, 1, -1)))])
    return {f"NC/O{1000 + number}.nc": NC_TEXT.replace("O1234", f"O{1000 + number}").encode(),
            f"TDMS/DNM200__O2202.NC__PROBE START__2609{number:02}164215.tdms": tdms,
            f"Surface_Roughness/curve_S{number}_F1.csv": curve.encode()}


def expected(number, part=PART):
    """그 폴더의 파일만으로 만든 Job 의 값."""
    folder = f"{part}/{number}"
    nc, tdms, _ = (f"{folder}/{rel}" for rel in files_of(number, b""))
    return folder, {"program": f"O{1000 + number}.nc", "start": datetime(2026, 9, number, 16, 42, 15), "nc": nc, "tdms": tdms,
                    "roughness": [(f"S{number}_F1", float(number))]}


def stored(shop):
    """DB 의 Job 마다 (폴더, 값). 폴더는 유일하다."""
    with shop.Session() as db:
        return {job.source_folder: {
            "program": job.workplan.program_code, "start": job.start_time,
            "nc": db.get(WorkplanFileArchive, job.workplan_id).nc_raw_path,
            "tdms": db.query(JobFileArchive).filter_by(job_id=job.job_id).one().tdms_raw_path,
            "roughness": [(r.measure_name, r.ra) for r in db.query(SurfaceRoughness).filter_by(job_id=job.job_id)]}
            for job in db.query(Job)}


def ids(shop):
    """폴더 -> job_id."""
    with shop.Session() as db:
        return dict(db.query(Job.source_folder, Job.job_id).all())


def put_folder(shop, number, part=PART):
    for rel, data in files_of(number, shop.tdms).items():
        shop.put(f"{part}/{number}/{rel}", data)


# ---------------------------------------------------------------------------
# 수집
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("order", [BY_NAME, sorted(BY_NAME), sorted(BY_NAME, reverse=True), *SHUFFLED],
                         ids=["by_name", "by_number", "backwards", "mixed1", "mixed2", "mixed3"])
def test_every_folder_gets_its_own_job(shop, order):
    for number in order:
        put_folder(shop, number)
    assert stored(shop) == dict(map(expected, BY_NAME))
    assert ids(shop) == {f"{PART}/{number}": i for i, number in enumerate(order, 1)}


def test_files_of_many_folders_mixed_together(shop):
    """여러 폴더를 한꺼번에 복사하면 파일이 섞여서 들어온다."""
    files = [(number, rel, data) for number in BY_NAME for rel, data in files_of(number, shop.tdms).items()]
    random.Random(7).shuffle(files)
    for number, rel, data in files:
        shop.put(f"{PART}/{number}/{rel}", data)
    assert stored(shop) == dict(map(expected, BY_NAME))


@pytest.mark.parametrize("order", list(itertools.permutations((1, 2, 3, 10))), ids=lambda order: "-".join(map(str, order)))
def test_no_order_merges_two_folders(shop, order):
    with shop.Session() as db:
        made = {number: job_manager.get_or_create_job(db, f"{PART}/{number}").job_id for number in order}
        assert len(set(made.values())) == 4
        assert {number: job_manager.get_or_create_job(db, f"{PART}/{number}").job_id for number in order} == made
    assert ids(shop) == {f"{PART}/{number}": job_id for number, job_id in made.items()}


def job_plans(shop):
    """폴더마다 (프로그램, 그 NC 파일, 워킹스텝 수). NC 가 없으면 (None, None, 0)."""
    with shop.Session() as db:
        out = {}
        for job in db.query(Job):
            archive = db.get(WorkplanFileArchive, job.workplan_id)
            named = job.workplan.program_code != "Unknown"
            out[int(job.source_folder.rsplit("/", 1)[1])] = (job.workplan.program_code if named else None,
                                                             archive and archive.nc_raw_path, len(job.workplan.workingsteps))
        return out


def plan_of(number):
    folder, values = expected(number)
    return values["program"], values["nc"], 1


def put_kind(shop, kind, *numbers):
    for number in numbers:
        for rel, data in files_of(number, shop.tdms).items():
            if rel.startswith(kind):
                shop.put(f"{PART}/{number}/{rel}", data)


def test_a_job_without_nc_does_not_take_another_jobs_nc(shop):
    """NC 를 기다리는 Job 은 부품마다 임시 Workplan 하나를 함께 쓴다. NC 는 그 폴더의 Job 에만 붙는다."""
    put_kind(shop, "TDMS", 1, 2, 3)
    assert job_plans(shop) == dict.fromkeys((1, 2, 3), (None, None, 0)) and len(shop.plans()) == 1
    put_kind(shop, "NC", 2)
    assert job_plans(shop) == {1: (None, None, 0), 2: plan_of(2), 3: (None, None, 0)}
    put_kind(shop, "NC", 1)         # 예전에는 이때 폴더 2 의 NC 가 폴더 1 의 것으로 바뀌었다
    assert job_plans(shop) == {1: plan_of(1), 2: plan_of(2), 3: (None, None, 0)}
    put_kind(shop, "NC", 3)
    assert job_plans(shop) == {n: plan_of(n) for n in (1, 2, 3)}
    assert [jobs for *_, jobs in shop.plans()] == [(f"{PART}/1",), (f"{PART}/2",), (f"{PART}/3",)]    # 임시 Workplan 이 남지 않는다


def test_uploads_while_the_collector_is_off(shop):
    """수집기가 꺼진 사이 화면에서 두 번 올리면, 켤 때 두 Job 이 모두 NC 를 기다리고 있다."""
    assert [new_upload(shop) for _ in range(2)] == [(1, f"{PART}/1"), (2, f"{PART}/2")]
    for number in (1, 2):
        for rel, data in files_of(number, shop.tdms).items():
            shop.write(f"{PART}/{number}/{rel}", data)
    shop.rescan()
    assert stored(shop) == dict(map(expected, (1, 2))) and job_plans(shop) == {n: plan_of(n) for n in (1, 2)}


def test_same_nc_is_still_one_workplan(shop):
    """같은 NC 를 두 번 돌린 것은 Workplan 하나 + Job 둘이다. 기다리던 순서와 관계없다."""
    put_kind(shop, "TDMS", 1, 2, 3)
    for number in (1, 2):
        shop.put(f"{PART}/{number}/NC/O1234.nc", NC_TEXT)
    [waiting, same] = sorted(shop.plans(), key=lambda plan: len(plan[3]))
    assert waiting[0] == "Unknown" and waiting[3] == (f"{PART}/3",)
    assert same[0] == "O1234.nc" and same[3] == (f"{PART}/1", f"{PART}/2")


def test_tdms_program_of_one_job_does_not_rename_the_others(shop):
    """TDMS 변환이 가공 프로그램을 알아낸 Job 만 임시 Workplan 을 떠난다. 같은 프로그램이면 한 Workplan 으로 모인다."""
    put_kind(shop, "TDMS", 1, 2)
    shop.put(f"{PART}/3/etc/memo.txt", "x")
    assert shop.daemon() == 2
    assert {n: plan[0] for n, plan in job_plans(shop).items()} == {1: "O1234.nc", 2: "O1234.nc", 3: None}
    assert sorted(jobs for *_, jobs in shop.plans()) == [(f"{PART}/1", f"{PART}/2"), (f"{PART}/3",)]


def test_shared_workplan_keeps_all_its_jobs_when_the_name_changes(shop):
    """같은 NC 를 쓰는 두 Job: TDMS 의 표기(O1234.nc)로 이름이 바뀌어도 NC 와 워킹스텝을 계속 함께 쓴다."""
    for number in (1, 2):
        shop.put(f"{PART}/{number}/NC/O1234.nc", NC_TEXT.replace("<O1234.nc>", "<O1234>"))
    [before] = shop.plans()
    put_kind(shop, "TDMS", 1, 2)
    shop.daemon()
    [after] = shop.plans()
    assert (before[0], after[0]) == ("O1234", "O1234.nc") and before[1:] == after[1:] == (after[1], "NC", (f"{PART}/1", f"{PART}/2"))
    assert [plan[2] for plan in job_plans(shop).values()] == [1, 1]


def test_only_the_job_that_learned_something_moves(shop):
    """함께 쓰던 Workplan 에서 NC 내용이나 프로그램이 달라진 Job 만 옮긴다. 이름의 표기만 바뀌면 모두 같이 간다."""
    with shop.Session() as db:
        first, second, third = (job_manager.get_or_create_job(db, f"{PART}/{n}") for n in (1, 2, 3))
        assert first.workplan_id == second.workplan_id == third.workplan_id
        moved = job_manager.adopt_workplan_identity(db, first, program_code="O1", nc_file_path="a/b/1/NC/O1.nc")
        assert moved is first.workplan and moved.workplan_id != second.workplan_id == third.workplan_id
        assert db.get(WorkplanFileArchive, moved.workplan_id).nc_raw_path == "a/b/1/NC/O1.nc"
        assert db.get(WorkplanFileArchive, second.workplan_id) is None
        for (program, nc_hash), new, together in [
                (("O2", "NOHASH"), {"nc_hash": "11111111"}, False), (("O3", "abcd1234"), {"nc_hash": "22222222"}, False),
                (("O4", "abcd1234"), {"program_code": "O5"}, False), (("O6", "abcd1234"), {"program_code": "O6.NC"}, True),
                (("O7", "NOHASH"), {"program_code": "o7.nc"}, True), (("O8", "NOHASH"), {"program_code": "O8"}, True)]:
            shared = Workplan(part_code=moved.part_code, program_code=program, nc_hash=nc_hash)
            db.add(shared)
            second.workplan = third.workplan = shared
            db.flush()
            now = job_manager.adopt_workplan_identity(db, second, **new)
            assert second.workplan is now and (now.program_code, now.nc_hash) == (
                new.get("program_code", program), new.get("nc_hash", nc_hash))
            assert third.workplan is shared and (now is shared) is together
            assert together or (shared.program_code, shared.nc_hash) == (program, nc_hash)


def test_two_parts_in_an_empty_database(shop):
    """번호는 부품마다 따로다. 부품이 여럿이면 job_id 와 폴더 번호는 거의 다 어긋난다."""
    for part, number in itertools.product(("Synth/A", "Synth/B"), (1, 10, 2, 3)):
        put_folder(shop, number, part)
    assert stored(shop) == dict(expected(n, part) for part in ("Synth/A", "Synth/B") for n in (1, 2, 3, 10))


def test_machine_xml_alone(shop):
    """장비 XML 은 Job 을 따로 찾는다 (parse_xml). 가장 먼저 와도 같은 규칙이다."""
    for number in (1, 10, 2):
        shop.put(f"{PART}/{number}/XML/work.xml", XML_LATE.replace("260911164217", f"W{number}"))
    with shop.Session() as db:
        assert {j.source_folder: j.work_id for j in db.query(Job)} == {f"{PART}/{n}": f"W{n}" for n in (1, 10, 2)}
        assert {j.source_folder: db.query(JobFileArchive).filter_by(job_id=j.job_id).one().xml_file_content.count(f"W{j.source_folder[11:]}<".encode())
                for j in db.query(Job)} == {f"{PART}/{n}": 1 for n in (1, 10, 2)}


def test_machine_xml_after_the_other_files(shop):
    for number in (1, 10, 2):
        put_folder(shop, number)
    before = stored(shop)
    for number in (2, 1, 10):
        shop.put(f"{PART}/{number}/XML/work.xml", XML_LATE.replace("O1234", f"O{1000 + number}.nc").replace("260911164217", f"W{number}"))
    with shop.Session() as db:
        assert {j.source_folder: j.work_id for j in db.query(Job)} == {f"{PART}/{n}": f"W{n}" for n in (1, 10, 2)}
    assert {k: v["roughness"] for k, v in stored(shop).items()} == {k: v["roughness"] for k, v in before.items()}


def test_plan_and_etc_files(shop):
    """공정계획과 참고 파일도 같은 함수로 Job 을 찾는다."""
    for number in (1, 10):
        shop.put(f"{PART}/{number}/etc/memo.txt", str(number))
    for number in (2, 10, 1):
        shop.put(f"{PART}/{number}/XML/plan.xml", synth_plan())
    assert ids(shop) == {f"{PART}/1": 1, f"{PART}/10": 2, f"{PART}/2": 3}
    assert [jobs for *_, jobs in shop.plans() if jobs] == [(f"{PART}/1", f"{PART}/10", f"{PART}/2")]


def test_job_deleted_and_collected_again(shop):
    """쓰던 DB 에서도 어긋난다: Job 을 지우고 수집기를 다시 켜면 남은 폴더가 새 job_id 를 받는다."""
    for number in (1, 2, 3):
        put_folder(shop, number)
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM job WHERE job_id = 2"))
    shop.rescan()
    assert ids(shop) == {f"{PART}/1": 1, f"{PART}/2": 4, f"{PART}/3": 3}
    put_folder(shop, 4)             # 다음 번호 폴더를 손으로 만들어 넣는다
    assert ids(shop) == {f"{PART}/1": 1, f"{PART}/2": 4, f"{PART}/3": 3, f"{PART}/4": 5}
    assert stored(shop) == dict(map(expected, (1, 2, 3, 4)))


def test_merged_jobs_are_repaired_by_deleting_the_job(shop):
    """이미 합쳐진 DB: 그 Job 을 지우고 수집기를 다시 켜면 폴더마다 자기 Job 이 생긴다."""
    for number in (1, 10):
        put_folder(shop, number)
    with shop.Session() as db:      # V3.3.5 가 하던 일: 폴더 2 가 폴더 10 의 Job(job_id 2) 을 가져간다
        db.get(Job, 2).source_folder = f"{PART}/2"
        db.commit()
    put_folder(shop, 2)
    assert stored(shop)[f"{PART}/2"]["roughness"] == [("S10_F1", 10.0), ("S2_F1", 2.0)]      # 섞여 있다
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM job WHERE job_id = 2"))
    shop.rescan()
    assert stored(shop) == dict(map(expected, (1, 2, 10)))


# ---------------------------------------------------------------------------
# 수집기를 켤 때 · 보관소에서 새 DB 로 복원
# ---------------------------------------------------------------------------
def test_starting_with_twelve_folders(shop):
    for number in BY_NAME:
        for rel, data in files_of(number, shop.tdms).items():
            shop.write(f"{PART}/{number}/{rel}", data)
    shop.rescan()
    first = ids(shop)
    assert stored(shop) == dict(map(expected, BY_NAME))
    shop.rescan()                   # 다시 켜도 늘거나 바뀌지 않는다
    assert ids(shop) == first and stored(shop) == dict(map(expected, BY_NAME))


def test_restoring_the_vault_into_a_new_database(shop, monkeypatch, capsys):
    for number in sorted(BY_NAME):
        put_folder(shop, number)
    before = stored(shop)
    shutil.rmtree(shop.raw)
    shop.raw.mkdir()
    handler = shop.handler
    shop.new_database()
    shop.handler = handler
    monkeypatch.setattr(restore_from_vault, "RAW_DATA_ROOT", str(shop.raw))
    monkeypatch.setattr(restore_from_vault, "VAULT_ROOT", str(shop.vault))
    monkeypatch.setattr(restore_from_vault, "ensure_vault_root", lambda: (True, ""))
    assert restore_from_vault.main(["--apply"]) == 0
    shop.rescan()
    assert before == stored(shop) == dict(map(expected, BY_NAME))


# ---------------------------------------------------------------------------
# 임시 폴더 이름 (V3.3.5 까지의 업로드 화면이 만든 Job)
# ---------------------------------------------------------------------------
WAITING = f"{PART}/NEW_20261112120000"


@pytest.mark.parametrize("first", ["nc", "xml"])
def test_job_waiting_for_its_folder(shop, first):
    """업데이트 전에 업로드한 Job 은 폴더 이름이 아직 임시다. 폴더 번호가 job_id 인 약속으로 만든 Job 이라 그대로 잇는다."""
    with shop.Session() as db:
        job_manager.get_or_create_job(db, f"{PART}/99")
        waiting = job_manager.get_or_create_job(db, WAITING).job_id
    assert waiting == 2
    if first == "nc":
        put_folder(shop, 2)
    else:
        shop.put(f"{PART}/2/XML/work.xml", XML_LATE)
    assert ids(shop) == {f"{PART}/99": 1, f"{PART}/2": 2}


def test_waiting_job_keeps_the_registered_spelling(shop):
    with shop.Session() as db:
        job_manager.get_or_create_job(db, WAITING)
        assert job_manager.get_or_create_job(db, "synth/PART/1").source_folder == f"{PART}/1"


@pytest.mark.parametrize("name, folder", [
    (WAITING, f"{PART}/2"),                         # 번호가 다르다
    (WAITING, f"{PART}/01"),
    (WAITING, f"{PART}/²"),
    (WAITING, "Synth/Other/1"),                     # 다른 부품
    (WAITING, "Other/Part/1"),                      # 다른 프로젝트
    (f"{PART}/NEW_1", f"{PART}/1"),                 # 사람이 지은 폴더 이름
    (f"{PART}/NEW_20261112120000_2", f"{PART}/1"),
    (f"{PART}/A_NEW_20261112120000", f"{PART}/1"),
    (f"{PART}/test", f"{PART}/1"),
])
def test_only_a_waiting_job_is_taken_by_number(shop, name, folder):
    with shop.Session() as db:
        assert job_manager.get_or_create_job(db, name).job_id == 1
        assert job_manager.get_or_create_job(db, folder).job_id == 2
    assert ids(shop) == {name: 1, folder: 2}


# ---------------------------------------------------------------------------
# 업로드 화면이 만드는 새 Job
# ---------------------------------------------------------------------------
def new_upload(shop):
    with shop.Session() as db:
        job = job_manager.create_upload_job(db, "Synth", "Part")
        return job.job_id, job.source_folder


def test_upload_folder_is_the_job_number(shop):
    assert [new_upload(shop) for _ in range(3)] == [(n, f"{PART}/{n}") for n in (1, 2, 3)]
    with shop.Session() as db:
        assert db.query(Part).count() == 1
        assert [j.env_memo is not None for j in db.query(Job)] == [True] * 3
    put_folder(shop, 2)             # 수집기는 그 Job 을 그대로 쓴다
    assert ids(shop) == {f"{PART}/{n}": n for n in (1, 2, 3)}


def test_upload_skips_numbers_of_other_jobs(shop):
    for number in (3, 4):           # job_id 는 1, 2
        put_folder(shop, number)
    before = stored(shop)
    assert new_upload(shop) == (3, f"{PART}/5")
    assert new_upload(shop) == (4, f"{PART}/6")
    assert {k: v for k, v in ids(shop).items() if v < 3} == {f"{PART}/3": 1, f"{PART}/4": 2}
    put_folder(shop, 5)
    after = stored_without_empty(shop)
    assert after == before | dict([expected(5)]) and ids(shop)[f"{PART}/5"] == 3


def stored_without_empty(shop):
    """업로드만 하고 파일이 아직 없는 Job 은 뺀다."""
    with shop.Session() as db:
        have = {j for (j,) in db.query(JobFileArchive.job_id)}
        for job in db.query(Job).filter(Job.job_id.notin_(have)).all():
            db.delete(job)
        db.commit()
    return stored(shop)


@pytest.mark.parametrize("where", ["raw", "vault"])
def test_upload_skips_folders_that_hold_files(shop, where):
    """DB 에 없어도 파일이 든 폴더는 쓰지 않는다: 수집기가 꺼진 사이 들어온 폴더, 초기화한 뒤 보관소에 남은 예전 Job."""
    for number in (1, 2):
        path = getattr(shop, where).joinpath("Synth", "Part", str(number), "NC", "O1.nc")
        path.parent.mkdir(parents=True)
        path.write_text(NC_TEXT)
    assert new_upload(shop) == (1, f"{PART}/3")


def test_upload_uses_empty_folders(shop):
    for number, name in ((1, None), (2, "desktop.ini")):
        folder = shop.raw.joinpath("Synth", "Part", str(number), "NC")
        folder.mkdir(parents=True)
        if name:
            (folder / name).write_text("x")
    assert [new_upload(shop), new_upload(shop)] == [(1, f"{PART}/1"), (2, f"{PART}/2")]


def test_upload_uses_the_registered_spelling(shop):
    put_folder(shop, 1)
    with shop.Session() as db:
        assert job_manager.create_upload_job(db, "synth", "Part").source_folder == f"{PART}/2"


def test_two_uploads_at_once(shop, monkeypatch):
    """같은 번호를 동시에 고르면 늦은 쪽이 다시 고른다. 중간에 만든 것은 남기지 않는다."""
    put_folder(shop, 2)
    real, calls = job_manager._free_folder, []

    def late(db, prefix, number):
        calls.append(number)
        return f"{prefix}/2" if len(calls) == 1 else real(db, prefix, number)      # 고른 직후에 다른 화면이 먼저 저장했다
    monkeypatch.setattr(job_manager, "_free_folder", late)
    job_id, folder = new_upload(shop)
    assert len(calls) == 2 and folder == f"{PART}/{job_id if job_id != 2 else 3}"
    with shop.Session() as db:
        assert db.query(Job).count() == 2


def test_failed_upload_leaves_no_job(shop, monkeypatch):
    put_folder(shop, 2)
    before = shop.dump()
    monkeypatch.setattr(job_manager, "_free_folder", lambda db, prefix, number: f"{prefix}/2")
    with shop.Session() as db:
        with pytest.raises(IntegrityError):
            job_manager.create_upload_job(db, "Synth", "Part")
        db.rollback()
    assert shop.dump() == before


def _page():
    from components.data_upload import render_data_upload
    render_data_upload()


@pytest.fixture
def open_screen(shop, monkeypatch):
    """화면을 여는 함수. 목록은 열 때의 DB 에서 온다 (AppTest 는 목록에 없는 새 이름을 고르지 못한다)."""
    for module in (common, data_upload, tool_picker):
        monkeypatch.setattr(module, "engine", shop.engine)
    monkeypatch.setattr(data_upload, "RAW_DATA_DIR", str(shop.raw))
    st.cache_data.clear()
    yield lambda: AppTest.from_function(_page, default_timeout=30).run()
    st.cache_data.clear()


def upload(at, number, tdms):
    """화면에서 프로젝트 · 부품 · 새 Job 을 고르고 두 파일을 올린다."""
    at.selectbox(key="dl_project").set_value("Synth").run()
    at.selectbox(key="dl_part").set_value("Part").run()
    at.selectbox(key="dl_job").set_value(data_upload.NEW_JOB_LABEL).run()
    assert [at.selectbox(key=f"dl_{name}").value for name in ("project", "part", "job")] == ["Synth", "Part", data_upload.NEW_JOB_LABEL]
    nc, tdms_name, _ = files_of(number, tdms)
    for word, name, data in ((".nc", nc, files_of(number, tdms)[nc]), (".tdms", tdms_name, tdms)):
        [box] = [u for u in at.file_uploader if word in (u.allowed_type or [])]
        box.set_value((name.split("/")[1], data, "application/octet-stream")).run()
    at.button(key="btn_submit_upload").click().run()
    assert not at.exception, at.exception
    return at


def tree(root):
    return {os.path.relpath(os.path.join(folder, name), root).replace("\\", "/") for folder, _, names in os.walk(root) for name in names}


def test_upload_screen_never_writes_into_another_jobs_folder(shop, open_screen):
    """폴더 2 의 Job 은 job_id 1 이다. 다음 업로드(job_id 2)가 폴더 2 에 파일을 섞으면 안 된다."""
    put_folder(shop, 2)
    before, files = stored(shop), tree(shop.raw)
    at = upload(open_screen(), 7, shop.tdms)
    assert not at.error, [e.value for e in at.error]
    nc, tdms_name, _ = files_of(7, b"")
    assert tree(shop.raw) - files == {f"{PART}/3/{nc}", f"{PART}/3/{tdms_name}"}
    assert ids(shop) == {f"{PART}/2": 1, f"{PART}/3": 2}
    assert any("폴더 번호" in i.value and "`3`" in i.value for i in at.info)            # job_id 와 다르면 알린다
    shop.rescan()
    assert ids(shop) == {f"{PART}/2": 1, f"{PART}/3": 2}
    after = stored(shop)
    assert after[f"{PART}/2"] == before[f"{PART}/2"]
    assert after[f"{PART}/3"]["program"] == "O1007.nc" and after[f"{PART}/3"]["nc"] == f"{PART}/3/{nc}"


def test_upload_screen_in_the_usual_case(shop, open_screen):
    with shop.Session() as db:
        job_manager.set_part_material(db, "Synth", "Part", "AL6061")        # 소재만 먼저 등록한 부품
        db.commit()
    at = upload(open_screen(), 7, shop.tdms)
    nc, tdms_name, _ = files_of(7, b"")
    assert tree(shop.raw) == {f"{PART}/1/{nc}", f"{PART}/1/{tdms_name}"} and ids(shop) == {f"{PART}/1": 1}
    assert not at.error and not any("폴더 번호" in i.value for i in at.info)
    [done] = [s.value for s in at.success if "업로드했습니다" in s.value]
    assert "2개의 파일" in done


# ---------------------------------------------------------------------------
# 폴더를 지웠을 때의 자동 복원
# ---------------------------------------------------------------------------
def test_deleted_folder_restores_only_its_own_job(shop, monkeypatch):
    for number in (1, 10, 2):       # 폴더 10 의 job_id 는 2
        put_folder(shop, number)
    restored = []
    monkeypatch.setattr(recovery_engine, "restore_single_job_to_raw_data", lambda job_id: restored.append(job_id) or ("", 0))
    monkeypatch.setattr("data_insert_recognization.RAW_DATA_ROOT", str(shop.raw))
    with shop.Session() as db:
        for number, job_id in ((1, 1), (10, 2), (2, 3)):
            assert [j.job_id for j in shop.handler._resolve_deleted_target(db, ["Synth", "Part", str(number)])] == [job_id]
        assert shop.handler._resolve_deleted_target(db, ["Synth", "Part", "3"]) == []
        assert shop.handler._resolve_deleted_target(db, ["Other", "Part", "2"]) == []
    shutil.rmtree(shop.raw / "Synth" / "Part" / "10")
    shutil.rmtree(shop.raw / "Synth" / "Part" / "2")
    shop.handler._auto_restore({("Synth", "Part", "2")})
    assert restored == [3]
