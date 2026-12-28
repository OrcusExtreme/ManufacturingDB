"""Job 마다 자기 NC. 이름이 같고 내용이 다른 NC 를 쓴 Job 은 Workplan 을 함께 쓰지 않는다.

V3.3.5 까지는 Workplan 의 NC 해시를 처음 한 번만 채웠다. 그 뒤에 온 NC 는 내용을 비교하지 않아서, 프로그램 이름이 같으면
내용이 달라도 한 Workplan 에 덮어썼다. 그래서 두 Job 이 모두 나중 NC 와 그 워킹스텝을 보였다.

  * 이름이 같고 내용이 다른 NC: 어떤 순서로 와도, 고쳐서 다시 넣어도 Job 마다 자기 NC · 워킹스텝 · 가공 구간
  * 한 폴더에 NC 가 여럿: TDMS 에 기록된 가공 프로그램과 이름이 같은 NC 가 기준이다
  * 그대로인 것: 같은 NC 는 Workplan 하나, 공정계획(STEP-NC XML)의 신원

실제 MySQL · 보관소 · data 폴더는 건드리지 않는다. 실제 MySQL 로 돌리는 것은 verify_job_folders.py 다.
"""
import hashlib
import itertools
import os
import shutil
import sys

import pytest
from sqlalchemy.exc import IntegrityError

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import job_manager
import parsers.nc_parser as nc_parser
import restore_from_vault
import tdms_visualizer as tv
from DB.models import Job, JobToolAssignment, Workingstep, Workplan, WorkplanFileArchive
from integrity import sha256_bytes
from parsers.nc_parser import parse_nc_cutting_conditions
from test_pipeline_two_files import NC_TEXT, XML_LATE, build_rows, write_tdms
from test_stepnc_xml_parser import make_shop, synth_plan

PART = "Synth/Part"
TDMS = "TDMS/DNM200__O2202.NC__PROBE START__260911164215.tdms"
A = NC_TEXT                                      # 프로그램 이름은 셋 다 O1234.nc 이고 이송이 다르다
B = NC_TEXT.replace("F710", "F500")
C = NC_TEXT.replace("F710", "F300")
FEED = {A: 710.0, B: 500.0, C: 300.0}
PROBE = "%\n<O2202.NC>\nM6T9\nS100M3\nG1Z-1F50\nX5\nM30\n%\n"


def tdms_of(program, tmp_path_factory):
    path = tmp_path_factory.mktemp("tdms") / "a.tdms"
    write_tdms(str(path), [(row[0].replace("O1234.nc", program), *row[1:]) for row in build_rows()[0]])
    return path.read_bytes()


@pytest.fixture(scope="module")
def recordings(tmp_path_factory):
    """가공 프로그램 이름 -> TDMS 내용."""
    return {program: tdms_of(program, tmp_path_factory) for program in ("O1234.nc", "O5678.nc")}


@pytest.fixture
def shop(tmp_path, monkeypatch, recordings):
    shop = make_shop(tmp_path, monkeypatch)
    shop.recordings = recordings
    return shop


def put_nc(shop, number, content, name="O1234.nc"):
    return shop.put(f"{PART}/{number}/NC/{name}", content)


def put_tdms(shop, number, program="O1234.nc"):
    return shop.put(f"{PART}/{number}/{TDMS}", shop.recordings[program])


def put_xml(shop, number, program="O1234"):
    return shop.put(f"{PART}/{number}/XML/work.xml", XML_LATE.replace("O1234", program))


def md5(content):
    return hashlib.md5(content.encode()).hexdigest()[:8]


def look(shop):
    """폴더 번호마다 화면에 나오는 것: 프로그램 · NC 원본 · 워킹스텝의 이송 · 가공 구간을 판별한 NC."""
    with shop.Session() as db:
        out = {}
        for job in db.query(Job):
            archive = db.get(WorkplanFileArchive, job.workplan_id)
            steps = db.query(Workingstep).filter_by(workplan_id=job.workplan_id).order_by(Workingstep.step_order)
            out[int(job.source_folder.rsplit("/", 1)[1])] = {
                "program": job.workplan.program_code, "hash": job.workplan.nc_hash, "path": archive and archive.nc_raw_path,
                "nc": archive and archive.nc_file_content and archive.nc_file_content.decode(),
                "steps": [(s.tool_number, s.feed_rate) for s in steps], "window": job.machining_window, "id": job.workplan_id}
        return out


def check(shop, owned, converted=()):
    """owned: 폴더 번호 -> 그 Job 의 NC 내용. 모든 Job 이 자기 NC 만 보이고, Workplan 은 내용마다 하나씩만 남는다."""
    seen = look(shop)
    assert set(seen) == set(owned)
    for number, content in owned.items():
        job = seen[number]
        assert job["nc"] == content, f"Job {number} 에 다른 NC 가 붙었다"
        assert job["hash"] == md5(content)
        assert (shop.raw / job["path"]).read_bytes() == content.encode(), "NC 원본 경로의 파일이 그 NC 가 아니다"
        assert job["steps"] == [(p["tool_number"], p["feed_rate"]) for p in parse_nc_cutting_conditions(content)]
        if number in converted:
            assert job["window"]["nc_sha256"] == sha256_bytes(content.encode()) and not job["window"]["program_mismatch"]
            assert job["program"] == job["window"]["program_name"]
    with shop.Session() as db:
        assert db.query(Workplan).count() == len({(seen[n]["program"], c) for n, c in owned.items()})
        assert {j.workplan_id for j in db.query(Job)} == {w.workplan_id for w in db.query(Workplan)}     # Job 없는 Workplan 이 없다
    return seen


# ---------------------------------------------------------------------------
# 이름이 같고 내용이 다른 NC
# ---------------------------------------------------------------------------
EVENTS = {"nc1": lambda s: put_nc(s, 1, A), "nc2": lambda s: put_nc(s, 2, B), "tdms1": lambda s: put_tdms(s, 1),
          "tdms2": lambda s: put_tdms(s, 2)}


@pytest.mark.parametrize("daemon", ["each", "end"])
@pytest.mark.parametrize("order", list(itertools.permutations(EVENTS)), ids="-".join)
def test_two_jobs_with_the_same_program_name(shop, order, daemon):
    """daemon: TDMS 변환이 파일마다 뒤따르는지(each), 파일이 다 온 뒤에 도는지(end)."""
    for event in order:
        EVENTS[event](shop)
        if daemon == "each":
            shop.daemon()
    shop.daemon()
    before = check(shop, {1: A, 2: B}, converted=(1, 2))
    shop.rescan()                                               # 수집기를 다시 켜도 바뀌지 않는다
    assert shop.daemon() == 0 and look(shop) == before


def test_converted_before_any_nc_arrives(shop):
    """보고한 경우 ①: TDMS 변환이 먼저 끝나 두 Job 이 'NC 를 모르는 O1234' 를 함께 쓰고 있다."""
    for number in (1, 2, 3):
        put_tdms(shop, number)
    assert shop.daemon() == 3
    assert [plan[:2] for plan in shop.plans()] == [("O1234.nc", "NOHASH")]
    put_nc(shop, 1, A)
    seen = look(shop)
    assert seen[1]["nc"] == A and seen[2]["nc"] is seen[3]["nc"] is None        # 아직 NC 가 없는 Job 은 없는 그대로다
    assert seen[2]["id"] == seen[3]["id"] != seen[1]["id"] and shop.daemon() == 1
    put_nc(shop, 2, B)
    put_nc(shop, 3, A)
    assert shop.daemon() == 2
    seen = check(shop, {1: A, 2: B, 3: A}, converted=(1, 2, 3))
    assert seen[1]["id"] == seen[3]["id"]                       # 같은 NC 는 여전히 Workplan 하나다


def test_corrected_nc_then_a_job_with_the_old_one(shop):
    """보고한 경우 ②: 한 폴더의 NC 를 고친 뒤, 고치기 전 NC 를 쓴 Job 이 온다."""
    put_nc(shop, 1, A)
    put_tdms(shop, 1)
    shop.daemon()
    first = look(shop)[1]
    put_nc(shop, 1, B)
    after = check(shop, {1: B})[1]
    assert after["id"] == first["id"]                           # 혼자 쓰는 Workplan 은 그 자리에서 고친다
    assert shop.daemon() == 1                                   # 고친 NC 로 한 번 다시 판별한다
    put_nc(shop, 2, A)
    put_tdms(shop, 2)
    assert shop.daemon() == 1
    check(shop, {1: B, 2: A}, converted=(1, 2))


@pytest.mark.parametrize("corrected, kept", [(1, 2), (2, 1)])
def test_correcting_the_nc_of_one_job(shop, corrected, kept):
    """같은 NC 를 함께 쓰던 두 Job 가운데 하나만 고치면 그 Job 만 갈라진다. 남은 Job 의 것은 그대로다."""
    for number in (1, 2):
        put_nc(shop, number, A)
        put_tdms(shop, number)
    shop.daemon()
    before = check(shop, {1: A, 2: A}, converted=(1, 2))
    put_nc(shop, corrected, B)
    assert shop.daemon() == 1
    after = check(shop, {corrected: B, kept: A}, converted=(1, 2))
    assert after[kept]["id"] == before[kept]["id"] and after[kept]["path"].startswith(f"{PART}/{kept}/")
    put_nc(shop, kept, B)                                       # 남은 쪽도 고치면 다시 하나가 된다
    shop.daemon()
    assert len({job["id"] for job in check(shop, {1: B, 2: B}, converted=(1, 2)).values()}) == 1


def test_leaving_a_workplan_whose_nc_file_is_gone(shop):
    """남은 Job 의 NC 파일이 디스크에 없으면 경로는 비운다. 떠난 Job 의 고친 파일을 가리키면 안 된다 (내용은 DB 에 있다)."""
    for number in (2, 1):
        put_nc(shop, number, A)
    os.remove(shop.raw / PART / "2" / "NC" / "O1234.nc")
    put_nc(shop, 1, B)
    seen = look(shop)
    assert (seen[1]["nc"], seen[2]["nc"], seen[2]["path"]) == (B, A, None)
    assert seen[2]["steps"] == [(6, FEED[A])]


def test_leaving_keeps_the_path_of_the_jobs_that_stay(shop):
    """NC 원본 경로가 남은 Job 의 파일이면 그대로 둔다."""
    for number in (1, 2, 3):
        put_nc(shop, number, A)
    put_nc(shop, 1, B)
    assert check(shop, {1: B, 2: A, 3: A})[2]["path"] == f"{PART}/3/NC/O1234.nc"


def test_leaving_while_the_nc_of_the_other_job_is_changing(shop):
    """남은 Job 의 파일도 방금 고쳐졌지만 수집기가 아직 읽지 않았으면, 내용이 다른 그 파일을 Workplan 의 원본으로 적지 않는다."""
    for number in (2, 1):
        put_nc(shop, number, A)
    (shop.raw / PART / "2" / "NC" / "O1234.nc").write_bytes(C.encode())
    put_nc(shop, 1, B)
    seen = look(shop)
    assert (seen[2]["nc"], seen[2]["path"]) == (A, None)
    shop.rescan()
    check(shop, {1: B, 2: C})


def test_steps_of_the_job_left_behind_use_its_own_tool(shop):
    """워킹스텝의 형상은 그 Workplan 을 쓰는 Job 의 공구 지정으로 가른다. 떠난 Job 의 공구로 계산한 값이 남으면 안 된다."""
    stock = {"x": 121.0, "y": 101.0, "z": 28.0, "origin": "corner"}
    for number in (1, 2):
        put_nc(shop, number, A)
    with shop.Session() as db:
        part = db.query(Job).first().workplan.part
        part.stock_x, part.stock_y, part.stock_z, part.stock_origin = stock.values()
        for job, diameter in zip(db.query(Job).order_by(Job.job_id), (30.0, 10.0)):
            db.add(JobToolAssignment(job_id=job.job_id, tool_number=6, source="MANUAL", tool_snapshot={"cutter_diameter": diameter}))
        db.commit()
    put_nc(shop, 2, A)

    def shapes():
        with shop.Session() as db:
            return {int(job.source_folder[-1]): job.workplan.workingsteps[0].feature_geometry for job in db.query(Job)}

    def shape(content, diameter):
        return parse_nc_cutting_conditions(content, stock=stock, tools={
            6: {"diameter": diameter, "kind": None, "source": "Job 공구 지정"}})[0]["feature_geometry"]
    assert shape(A, 30.0) != shape(A, 10.0)
    assert shapes() == {1: shape(A, 30.0), 2: shape(A, 30.0)}   # 함께 쓰는 동안은 먼저 온 Job 의 공구다
    put_nc(shop, 1, B)
    assert shapes() == {1: shape(B, 30.0), 2: shape(A, 10.0)}


def test_machine_xml_before_the_nc(shop):
    """장비 XML 이 먼저 오면 Workplan 은 '이름만 아는' 상태이고 워킹스텝은 공구 목록으로 만든 것이다."""
    for number in (1, 2):
        put_xml(shop, number)
    assert [plan[:2] for plan in shop.plans()] == [("O1234", "NOHASH")]
    listed = look(shop)[2]["steps"]
    put_nc(shop, 1, A)
    assert look(shop)[2]["steps"] == listed and look(shop)[2]["nc"] is None
    put_nc(shop, 2, B)
    check(shop, {1: A, 2: B})
    for number in (1, 2):
        put_xml(shop, number)                                   # XML 을 다시 읽어도 그대로다
    check(shop, {1: A, 2: B})


@pytest.mark.parametrize("order", list(itertools.permutations(("nc1", "nc2", "xml1", "xml2", "tdms1", "tdms2")))[::37],
                         ids="-".join)
def test_machine_xml_in_between(shop, order):
    events = EVENTS | {"xml1": lambda s: put_xml(s, 1), "xml2": lambda s: put_xml(s, 2)}
    for event in order:
        events[event](shop)
        shop.daemon()
    before = check(shop, {1: A, 2: B}, converted=(1, 2))
    shop.rescan()
    assert shop.daemon() == 0 and look(shop) == before


def test_machine_xml_does_not_take_the_nc_of_another_job(shop):
    """XML 이 뒤늦게 와도, 다른 Job 이 함께 쓰는 '이름만 아는' Workplan 에 자기 NC 의 해시를 채우지 않는다."""
    for number in (1, 2):
        put_xml(shop, number)
    shop.write(f"{PART}/1/NC/O1234.nc", A)                       # NC 는 아직 수집되지 않았고 XML 이 먼저 읽는다
    put_xml(shop, 1)
    seen = look(shop)
    assert (seen[1]["hash"], seen[2]["hash"]) == (md5(A), "NOHASH") and seen[1]["id"] != seen[2]["id"]
    shop.write(f"{PART}/3/NC/O1234.nc", B)
    put_xml(shop, 3)                                            # 처음 보는 Job 도 같다
    assert look(shop)[3]["hash"] == md5(B) and look(shop)[2]["hash"] == "NOHASH"
    put_nc(shop, 2, C)
    shop.rescan()
    check(shop, {1: A, 2: C, 3: B})


def test_lone_name_only_workplan_is_filled_in_place(shop):
    put_xml(shop, 1)
    before = look(shop)[1]["id"]
    shop.write(f"{PART}/1/NC/O1234.nc", A)
    put_xml(shop, 1)
    assert look(shop)[1]["id"] == before and look(shop)[1]["hash"] == md5(A)


def test_large_nc_is_compared_too(shop, monkeypatch):
    """DB 에 원본을 넣지 않는 큰 NC 도 내용은 비교한다."""
    monkeypatch.setattr(job_manager, "NC_BLOB_LIMIT", 10)
    put_nc(shop, 1, A)
    put_nc(shop, 2, B)
    seen = look(shop)
    assert {n: (job["hash"], job["nc"], job["path"], job["steps"]) for n, job in seen.items()} == {
        1: (md5(A), None, f"{PART}/1/NC/O1234.nc", [(6, 710.0)]), 2: (md5(B), None, f"{PART}/2/NC/O1234.nc", [(6, 500.0)])}


def test_mixed_jobs_of_an_older_version_are_separated(shop):
    """V3.3.5 가 섞어 둔 DB: 수집기를 다시 켜면 폴더의 NC 로 갈라진다."""
    for number, content in ((1, A), (2, A)):
        put_nc(shop, number, content)
        put_tdms(shop, number)
    shop.daemon()
    shop.write(f"{PART}/2/NC/O1234.nc", B)
    with shop.Session() as db:                                  # 두 Job 이 폴더 2 의 NC 를 보이고, 해시는 폴더 1 의 것이다
        archive = db.query(WorkplanFileArchive).one()
        archive.nc_raw_path, archive.nc_file_content = f"{PART}/2/NC/O1234.nc", B.encode()
        archive.nc_file_sha256 = sha256_bytes(B.encode())
        db.query(Workingstep).update({Workingstep.feed_rate: FEED[B]})
        for job in db.query(Job):                               # 그때의 가공 구간에는 NC 의 해시가 없다
            job.machining_window = {k: v for k, v in job.machining_window.items() if k != "nc_sha256"}
        db.commit()
    shop.rescan()
    check(shop, {1: A, 2: B})
    assert shop.daemon() == 0                                   # 예전에 변환한 TDMS 를 전부 다시 변환하지는 않는다


def test_restoring_the_vault_into_a_new_database(shop, monkeypatch):
    for number, content in ((1, A), (2, B), (10, A)):
        put_nc(shop, number, content)
        put_nc(shop, number, PROBE, "A.nc")
        put_tdms(shop, number)
    shop.daemon()
    wanted = {1: A, 2: B, 10: A}
    before = check(shop, wanted, converted=wanted)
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
    shop.daemon()
    keep = ("program", "hash", "nc", "steps")
    assert {n: [job[k] for k in keep] for n, job in check(shop, wanted, converted=wanted).items()} == {
        n: [job[k] for k in keep] for n, job in before.items()}


# ---------------------------------------------------------------------------
# 한 폴더에 NC 가 여럿
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("daemon", ["each", "end"])
@pytest.mark.parametrize("order", list(itertools.permutations(("main", "probe", "other", "tdms"))), ids="-".join)
def test_the_nc_of_the_recorded_program_is_the_basis(shop, order, daemon):
    """기준: TDMS 에 기록된 가공 프로그램과 이름이 같은 NC. 파일 이름이 아니라 NC 첫머리의 이름을 먼저 본다."""
    files = {"main": lambda: put_nc(shop, 1, A, "finish program.nc"), "probe": lambda: put_nc(shop, 1, PROBE, "A.nc"),
             "other": lambda: put_nc(shop, 1, B.replace("O1234", "O9999"), "O12345.nc"), "tdms": lambda: put_tdms(shop, 1)}
    for kind in order:
        files[kind]()
        if daemon == "each":
            shop.daemon()
    shop.daemon()
    seen = check(shop, {1: A}, converted=(1,))
    assert seen[1]["path"] == f"{PART}/1/NC/finish program.nc"
    shop.rescan()
    assert shop.daemon() == 0 and look(shop) == seen
    assert sorted(p.name for p in (shop.vault / PART / "1" / "NC").iterdir()) == ["A.nc", "O12345.nc", "finish program.nc"]


def test_a_probe_does_not_join_two_jobs(shop):
    """프로브 매크로는 여러 Job 이 같은 것을 쓴다. 그것 때문에 두 Job 이 한 Workplan 으로 묶이지 않는다."""
    for number, content in ((1, A), (2, B)):
        put_nc(shop, number, PROBE, "A.nc")
        put_tdms(shop, number)
        put_nc(shop, number, content)
    shop.daemon()
    check(shop, {1: A, 2: B}, converted=(1, 2))


def test_right_nc_after_a_wrong_one(shop, capsys):
    """다른 프로그램의 NC 로 변환까지 끝난 뒤 맞는 NC 가 오면, 그 NC 로 바꾸고 가공 구간도 다시 판별한다."""
    put_nc(shop, 1, PROBE, "A.nc")
    put_tdms(shop, 1)
    assert shop.daemon() == 1
    wrong = look(shop)[1]
    assert wrong["window"]["program_mismatch"] and wrong["steps"] == [(9, 50.0)]
    capsys.readouterr()
    put_nc(shop, 1, A)
    assert shop.daemon() == 1
    assert check(shop, {1: A}, converted=(1,))[1]["id"] == wrong["id"]
    out = capsys.readouterr().out
    assert "NC 가 바뀌어 가공 구간을 다시 판별합니다" in out
    put_nc(shop, 1, PROBE.replace("X5", "X6"), "A.nc")          # 기준이 아닌 NC 는 바뀌어도 아무 일이 없다
    out = capsys.readouterr().out
    assert "기준 NC 는 O1234.nc" in out and "A.nc 는 보관만" in out
    assert shop.daemon() == 0
    check(shop, {1: A}, converted=(1,))


def test_deleting_the_basis_does_not_promote_a_probe(shop):
    """원본 폴더에서 기준 NC 만 지웠다. 보관소에 남아 있으므로, 남은 프로브 매크로로 바꾸거나 다시 변환하지 않는다."""
    put_nc(shop, 1, A)
    put_nc(shop, 1, PROBE, "A.nc")
    put_tdms(shop, 1)
    shop.daemon()
    before = look(shop)
    os.remove(shop.raw / PART / "1" / "NC" / "O1234.nc")
    assert shop.daemon() == 0
    shop.rescan()
    assert look(shop) == before and shop.daemon() == 0
    put_nc(shop, 1, B, "O1234 v2.nc")                           # 새로 넣은 같은 프로그램의 NC 가 보관소의 것보다 먼저다
    assert shop.daemon() == 1
    assert check(shop, {1: B}, converted=(1,))[1]["path"].endswith("O1234 v2.nc")
    shutil.rmtree(shop.raw / PART / "1" / "NC")                 # 원본을 비운 Job 도 그대로다
    assert shop.daemon() == 0


@pytest.mark.parametrize("left", [(), ("O2202.nc", PROBE), ("O1234_old.nc", B)], ids=["nothing", "probe", "backup"])
@pytest.mark.parametrize("cleared", [False, True])
def test_machine_xml_does_not_forget_a_deleted_nc(shop, left, cleared, capsys):
    """TDMS 가 없는 Job 에서 수집기가 꺼진 동안 기준 NC 만 지워졌다. 장비 XML 은 원본 폴더만 보고 프로브 매크로를 고르거나
    NC 를 모르는 것으로 하여, 수집기를 켤 때마다 새 Workplan 으로 Job 을 옮겼다."""
    put_nc(shop, 1, A)
    if left:
        put_nc(shop, 1, left[1], left[0])
    put_xml(shop, 1)
    before = check(shop, {1: A})
    os.remove(shop.raw / PART / "1" / "NC" / "O1234.nc")
    if cleared:                                                 # DB 의 원본 칸이 비었어도 보관소의 NC 로 채운다
        with shop.Session() as db:
            db.query(WorkplanFileArchive).delete()
            db.query(Workplan).one().nc_hash = "NOHASH"
            db.commit()
    for _restart in range(3):
        shop.rescan()
        assert look(shop) == before
    assert "보관 생략" not in capsys.readouterr().out             # 보관소의 파일을 다시 보관하려 하지 않는다
    put_nc(shop, 1, C)                                          # 다시 넣은 NC 가 보관소의 것보다 먼저다
    check(shop, {1: C})


def test_a_new_program_in_the_machine_xml_finds_its_nc_in_the_vault(shop):
    """장비 XML 이 프로그램을 바꿔 적었다. 그 프로그램의 NC 가 보관소에만 남아 있어도 새 Workplan 에 원본과 자리가 적힌다."""
    other = C.replace("O1234", "O5678")
    put_nc(shop, 1, A)
    put_nc(shop, 1, other, "O5678.nc")
    put_xml(shop, 1)
    os.remove(shop.raw / PART / "1" / "NC" / "O5678.nc")
    put_xml(shop, 1, "O5678")
    for _restart in range(2):
        job = look(shop)[1]
        assert (job["program"], job["hash"], job["nc"], job["path"]) == ("O5678", md5(other), other, f"{PART}/1/NC/O5678.nc")
        assert job["steps"] == [(p["tool_number"], p["feed_rate"]) for p in parse_nc_cutting_conditions(other)]
        shop.rescan()


@pytest.mark.parametrize("first", ["nc", "xml"])
def test_a_job_with_only_a_backup_nc_keeps_its_workplan(shop, first):
    """백업으로 이름 지은 NC 뿐인 Job. 장비 XML 은 그 NC 를 쓰지 않는데, 그렇다고 NC 파서가 적어 둔 것을 지우지도 않는다."""
    steps = [lambda: put_nc(shop, 1, A, "O1234_old.nc"), lambda: put_xml(shop, 1)]
    for step in steps if first == "nc" else reversed(steps):
        step()
    before = check(shop, {1: A})
    for _restart in range(3):
        shop.rescan()
        assert look(shop) == before


def test_no_nc_left_anywhere(shop):
    """원본과 보관소의 NC 가 모두 없어져도 DB 에 있는 NC 와 워킹스텝은 그대로다."""
    put_nc(shop, 1, A)
    put_xml(shop, 1)
    before = look(shop)
    for root in (shop.raw, shop.vault):
        shutil.rmtree(root / PART / "1" / "NC")
    for _restart in range(2):
        shop.rescan()
        assert look(shop) == before


def test_empty_nc_is_not_converted_forever(shop):
    """빈 NC(0바이트)로는 판별할 것이 없다. 예전에는 'NC 가 생겼다' 며 5초마다 다시 변환했다."""
    put_nc(shop, 1, "")
    put_tdms(shop, 1)
    assert shop.daemon() == 1
    assert look(shop)[1]["window"]["nc_reference"] is None
    put_nc(shop, 1, A)
    assert shop.daemon() == 1
    check(shop, {1: A}, converted=(1,))


def test_before_the_tdms_the_first_program_stays(shop):
    """TDMS 가 아직 없으면 이미 적힌 프로그램과 이름이 같은 NC 를 쓴다. 뒤에 온 다른 프로그램이 덮어쓰지 않는다."""
    put_nc(shop, 1, A)
    put_nc(shop, 1, PROBE, "A.nc")
    check(shop, {1: A})
    put_xml(shop, 2)                                            # 장비 XML 이 적은 프로그램
    put_nc(shop, 2, PROBE, "A.nc")
    put_nc(shop, 2, B)
    check(shop, {1: A, 2: B})
    shop.rescan()
    check(shop, {1: A, 2: B})


def test_machine_xml_uses_the_same_basis(shop):
    """장비 XML 도 같은 규칙으로 NC 를 고른다. 예전에는 이름순 첫 파일(A.nc)을 골랐다."""
    put_nc(shop, 1, PROBE, "A.nc")
    put_nc(shop, 1, A)
    put_xml(shop, 1, "O1234.nc")
    assert check(shop, {1: A})[1]["program"] == "O1234.nc"
    put_tdms(shop, 1, "O5678.nc")                               # 그런데 실제로 깎은 것은 O5678 이었다
    put_nc(shop, 1, C.replace("O1234", "O5678"), "O5678.nc")
    with shop.Session() as db:                                  # 요약을 장비 XML 로 둔 예전 Job: TDMS 로 확정하지 않는다
        db.query(Job).one().summary_source = "XML"
        db.commit()
    shop.daemon()
    shop.rescan()
    before = look(shop)
    assert before[1]["nc"] == C.replace("O1234", "O5678")
    shop.rescan()
    assert look(shop) == before                                 # XML 과 NC 가 서로 다른 파일을 골라 번갈아 바꾸지 않는다


NAMED = [("O1234.nc", None), ("O1234_old.nc", None), ("backup_O1234.nc", None), ("probe O1234 v2.nc", None), ("O12345.nc", None), ("Z.nc", None)]


@pytest.mark.parametrize("program, files, first", [
    ("O1234.nc", NAMED, "O1234.nc"),                                                # 첫머리에 이름이 없으면 파일 이름
    ("o1234", NAMED, "O1234.nc"),
    ("O1234.nc", NAMED[1:], "probe O1234 v2.nc"),                                   # 백업보다 이름이 든 파일
    ("O1234.nc", [NAMED[1], *NAMED[4:]], "O1234_old.nc"),                           # 백업이라도 다른 프로그램보다는 맞다
    ("O1234.nc", NAMED[4:], "Z.nc"),                                                # O12345 는 O1234 가 아니다 -> 짧은 이름
    ("O1234.nc", [("O1234.nc", "O9999.NC"), ("long name.nc", "O1234.NC")], "long name.nc"),     # 첫머리가 파일 이름보다 먼저다
    ("O1234.nc", [("O1234.nc", "O9999.NC"), ("Z.nc", "O8888.NC")], "O1234.nc"),
    ("O1234.nc", [("x_old.nc", "O1234.NC"), ("longer.nc", "O1234.NC"), ("O1234.nc", "O9999.NC")], "longer.nc"),
    ("O1234.nc", [("ab.nc", "O1234.NC"), ("O1234.nc", "O1234.NC")], "O1234.nc"),    # 둘 다 맞으면 파일 이름까지 맞는 쪽
    ("O7777.nc", NAMED, "Z.nc"),
    (None, NAMED, "Z.nc"),
    (None, [("b.nc", None), ("a.nc", None), ("cc.nc", None)], "a.nc"),
    (None, [("a_old.nc", None), ("longer name.nc", None)], "longer name.nc"),
    ("Unknown", [("b.nc", None), ("Unknown.nc", None)], "b.nc"),
])
def test_order_of_nc_files(tmp_path, program, files, first):
    paths = []
    for name, header in files:
        path = tmp_path / name
        path.write_text(f"%\n<{header}>\nG0X0\n" if header else "%\nG0X0\n", encoding="utf-8")
        paths.append(str(path))
    for order in (paths, paths[::-1]):
        assert os.path.basename(job_manager.rank_nc_files(order, program)[0]) == first


def test_two_versions_of_the_same_program_are_mentioned(shop, capsys):
    """이름이 같은 NC 가 둘이면 어느 쪽을 돌렸는지 알 수 없다. 규칙대로 하나를 쓰고 알린다."""
    put_nc(shop, 1, A)
    assert "확인 필요" not in capsys.readouterr().out
    put_nc(shop, 1, A, "O1234 copy.nc")
    assert "확인 필요" not in capsys.readouterr().out            # 내용이 같으면 문제가 없다
    put_nc(shop, 1, B, "O1234_v2.nc")
    out = capsys.readouterr().out
    assert "확인 필요" in out and "O1234_v2.nc" in out
    put_nc(shop, 1, C, "O1234_old.nc")
    assert "O1234_old.nc" not in capsys.readouterr().out.split("확인 필요")[1].splitlines()[0]     # 백업은 달라도 당연하다
    check(shop, {1: A})


def test_other_programs_are_not_called_versions(shop, capsys):
    """이름이 맞는 NC 가 하나도 없으면 나머지는 서로 다른 프로그램이다. 같은 프로그램의 두 판이라고 알리지 않는다."""
    put_tdms(shop, 1)
    shop.daemon()
    for name, content in (("A.nc", PROBE), ("B.nc", PROBE.replace("O2202", "O2203"))):
        put_nc(shop, 1, content, name)
    assert "확인 필요" not in capsys.readouterr().out


def test_the_vault_is_asked_when_only_a_backup_is_left(shop):
    """원본 폴더에 백업만 남았으면 보관소의 기준 NC 가 먼저다. 보관소에도 백업뿐이거나 다른 프로그램뿐이면 원본 폴더의 것이다."""
    for name, content in (("O1234_old.nc", B), ("Z.nc", PROBE)):
        put_nc(shop, 1, content, name)
    def first():
        with shop.Session() as db:
            path = job_manager.job_nc_files(db.query(Job).one(), "O1234.nc")[0]
            return os.path.basename(path), path.startswith(str(shop.raw))
    os.remove(shop.raw / PART / "1" / "NC" / "Z.nc")
    assert first() == ("O1234_old.nc", True)
    put_nc(shop, 1, A)
    assert first() == ("O1234.nc", True)
    os.remove(shop.raw / PART / "1" / "NC" / "O1234.nc")
    assert first() == ("O1234.nc", False)


def test_folder_comes_before_the_vault_when_nothing_matches(shop):
    """보관소에도 그 프로그램의 NC 가 없으면 원본 폴더에 남아 있는 것을 쓴다."""
    for name in ("A.nc", "BB.nc"):
        put_nc(shop, 1, PROBE, name)
    os.remove(shop.raw / PART / "1" / "NC" / "A.nc")
    with shop.Session() as db:
        [path] = job_manager.job_nc_files(db.query(Job).one(), "O1234")
    assert os.path.samefile(path, shop.raw / PART / "1" / "NC" / "BB.nc")


# ---------------------------------------------------------------------------
# TDMS 가 알려 준 프로그램
# ---------------------------------------------------------------------------
def test_tdms_of_another_program_renames_only_its_own_job(shop):
    """같은 NC 를 올린 두 Job 가운데 하나가 사실은 다른 프로그램을 돌렸다. 다른 Job 의 이름은 그대로여야 한다."""
    for number, program in ((1, "O1234.nc"), (2, "O5678.nc")):
        put_nc(shop, number, A)
        put_tdms(shop, number, program)
        shop.daemon()
    seen = look(shop)
    assert {n: (job["program"], job["nc"], job["steps"]) for n, job in seen.items()} == {
        1: ("O1234.nc", A, [(6, 710.0)]), 2: ("O5678.nc", A, [(6, 710.0)])}
    assert not seen[1]["window"]["program_mismatch"] and seen[2]["window"]["program_mismatch"]
    assert [seen[n]["path"] for n in (1, 2)] == [f"{PART}/{n}/NC/O1234.nc" for n in (1, 2)]
    shop.rescan()
    assert look(shop) == seen and shop.daemon() == 0
    put_nc(shop, 2, C.replace("O1234", "O5678"), "O5678.nc")
    assert shop.daemon() == 1
    check(shop, {1: A, 2: C.replace("O1234", "O5678")}, converted=(1, 2))


def test_nc_arriving_while_the_tdms_is_being_converted(shop, monkeypatch):
    """수백 MB 의 TDMS 를 변환하는 동안(1~2분) NC 가 도착한다. 변환이 끝나며 그 NC 를 떼어 내면 안 된다."""
    for number in (1, 2):
        put_tdms(shop, number)
    real, late = tv.build_aligned_frames, [lambda: put_nc(shop, 1, A), lambda: put_nc(shop, 2, B)]
    def slow(*args, **kwargs):
        if late:
            late.pop(0)()
        return real(*args, **kwargs)
    monkeypatch.setattr(tv, "build_aligned_frames", slow)
    shop.daemon()
    assert not late
    check(shop, {1: A, 2: B}, converted=(1, 2))


@pytest.mark.parametrize("gap", [1, 2])
def test_the_converter_runs_between_two_steps_of_the_collector(shop, monkeypatch, gap):
    """NC 의 신원을 적고 워킹스텝을 만들기까지 커밋이 두 번이다. 그 사이에 변환이 끝나 기준 NC 가 바뀌어도 앞의 NC 로 덮어쓰지 않는다."""
    put_tdms(shop, 1)
    put_nc(shop, 1, PROBE, "A.nc")                              # TDMS 를 변환하기 전이라 프로그램은 O2202 로 알고 있다
    lock, calls = nc_parser.lock_part, []
    def lock_after_the_converter(*args, **kwargs):
        calls.append(1)
        if len(calls) == gap:
            args[0].commit()
            shop.daemon()
        return lock(*args, **kwargs)
    monkeypatch.setattr(nc_parser, "lock_part", lock_after_the_converter)
    put_nc(shop, 1, B)
    assert len(calls) == 2
    check(shop, {1: B})
    shop.daemon()
    check(shop, {1: B}, converted=(1,))


def test_nc_stays_when_its_steps_cannot_be_stored(shop, monkeypatch, capsys):
    """워킹스텝을 저장하지 못해도 NC 의 연결은 남는다. 수집기를 다시 켜면 워킹스텝을 만든다."""
    with monkeypatch.context() as broken:
        broken.setattr(nc_parser, "_apply_nc_steps", lambda *args: 1 / 0)
        put_nc(shop, 1, A)
    assert "에러" in capsys.readouterr().out
    assert (look(shop)[1]["nc"], look(shop)[1]["steps"]) == (A, [])
    shop.rescan()
    check(shop, {1: A})


def test_large_nc_is_read_from_the_vault(shop, monkeypatch):
    """DB 에 내용을 넣지 않는 큰 NC 는 원본이 지워졌어도 보관소에서 읽어 워킹스텝을 만든다."""
    monkeypatch.setattr(job_manager, "NC_BLOB_LIMIT", 10)
    put_nc(shop, 1, A)
    os.remove(shop.raw / PART / "1" / "NC" / "O1234.nc")
    with shop.Session() as db:
        db.query(Workingstep).delete()
        assert nc_parser.sync_workplan_nc_cutting_conditions(db, db.query(Job).one().workplan_id)
    assert look(shop)[1]["steps"] == [(6, FEED[A])]


@pytest.mark.parametrize("failures, linked", [(1, True), (2, False)])
def test_two_processes_change_the_same_workplan(shop, monkeypatch, capsys, failures, linked):
    """수집기와 TDMS 변환이 같은 순간에 같은 Workplan 을 만들면 늦은 쪽이 유일 키에 걸린다. 다시 읽고 한 번 더 한다."""
    real, left = nc_parser.link_job_nc, [None] * failures

    def raced(db, job, arrived=None):
        if left:
            left.pop()
            real(db, job, arrived)
            raise IntegrityError("INSERT", {}, Exception("Duplicate entry"))
        return real(db, job, arrived)
    monkeypatch.setattr(nc_parser, "link_job_nc", raced)
    put_nc(shop, 1, A)
    assert ("에러 발생" in capsys.readouterr().out) is not linked
    assert (shop.vault / PART / "1" / "NC" / "O1234.nc").read_bytes() == A.encode()     # 보관소에는 어느 쪽이든 남는다
    if linked:
        check(shop, {1: A})


def test_nc_still_being_copied(shop, monkeypatch):
    """복사 중인 NC 는 열 수 없다. 변환 서비스가 멈추지 않고 다음 바퀴에 다시 본다."""
    put_nc(shop, 1, A)
    put_tdms(shop, 1)
    shop.daemon()
    path = shop.write(f"{PART}/1/NC/O1234 v2.nc", B)
    real = open

    def locked(name, *args, **kwargs):
        if str(name) == path:
            raise PermissionError(13, "다른 프로세스가 사용 중")
        return real(name, *args, **kwargs)
    for module in (tv, job_manager):
        monkeypatch.setattr(module, "open", locked, raising=False)
    assert shop.daemon() == 0
    assert job_manager.rank_nc_files([path, str(shop.raw / PART / "1" / "NC" / "O1234.nc")], "O1234")[0].endswith("O1234.nc")


def test_recording_of_two_programs_is_not_converted_forever(shop, tmp_path):
    """기록 전체에서 가장 오래 깎은 프로그램과, 고른 실행 구간의 프로그램이 다를 수 있다. 그래도 한 번만 변환한다."""
    rows = build_rows()[0]
    cut = ("O5555.NC", 3, "X7", "G01", 500, 3000, 0.0, 0.0, 0.0, 12.0)
    idle = ("O5555.NC", 0, "M30", "G00", 0, 0, 0.0, 0.0, 0.0, 2.0)
    rows = rows + ([cut] * 90 + [idle] * 150) * 3
    shop.put(f"{PART}/1/{TDMS}", rows)
    put_nc(shop, 1, PROBE, "A.nc")
    put_nc(shop, 1, A)
    assert shop.daemon() == 1
    window = look(shop)[1]["window"]
    assert (window["program_name"], window["nc_looked_for"]) == ("O1234.nc", "O5555.NC")
    assert look(shop)[1]["nc"] == A                             # Workplan 은 그 구간의 프로그램과 이름이 같은 NC 다
    shop.rescan()
    assert shop.daemon() == 0


def test_window_has_no_extra_name_usually(shop):
    put_nc(shop, 1, A)
    put_tdms(shop, 1)
    shop.daemon()
    window = look(shop)[1]["window"]
    assert "nc_looked_for" not in window and "plan_program" not in window
    assert window["nc_sha256"] == sha256_bytes(A.encode())


def test_recompute_preview_changes_nothing(shop):
    """재계산 미리보기는 되돌린다. NC 를 다시 고르는 것도 그 안에서만 일어난다."""
    import recompute_job_summary
    put_nc(shop, 1, A)
    put_tdms(shop, 1)
    shop.daemon()
    before = shop.dump()
    with shop.Session() as db:
        recompute_job_summary.recompute(db, db.query(Job).one())
        db.rollback()
    assert shop.dump() == before


# ---------------------------------------------------------------------------
# 그대로인 것
# ---------------------------------------------------------------------------
def test_plan_keeps_its_identity(shop):
    """공정계획에 연결된 Job: NC 가 달라도 계획은 나뉘지 않는다. 각 Job 의 TDMS 는 자기 NC 로 맞춘다."""
    for number in (1, 2):
        shop.put(f"{PART}/{number}/XML/plan.xml", synth_plan())
    for number, content in ((1, A), (2, B)):
        put_nc(shop, number, content)
        put_nc(shop, number, PROBE, "A.nc")
        put_tdms(shop, number)
    shop.daemon()
    [plan] = shop.plans()
    assert plan[2:] == ("STEPNC_XML", (f"{PART}/1", f"{PART}/2")) and plan[1].startswith("XML:")
    assert {n: job["window"]["nc_sha256"] for n, job in look(shop).items()} == {1: sha256_bytes(A.encode()), 2: sha256_bytes(B.encode())}
    shop.rescan()
    assert shop.plans() == [plan] and shop.daemon() == 0
    with shop.Session() as db:                                  # 부르는 쪽이 가리지 않아도 계획은 지킨다
        for job in db.query(Job):
            assert job_manager.link_job_nc(db, job) == (None, False)
        assert not db.dirty and not db.new
    assert shop.plans() == [plan]


def test_own_nc_is_read_from_the_vault(shop):
    """원본 폴더를 비운 Job 은 보관소의 NC 를 쓴다. 여럿이면 여기서도 같은 규칙으로 고른다."""
    for name, content in (("O1234.nc", A), ("A.nc", PROBE)):
        put_nc(shop, 1, content, name)
    shutil.rmtree(shop.raw / PART / "1" / "NC")
    with shop.Session() as db:
        job = db.query(Job).one()
        assert tv.find_nc_source(job, db, prefer_name="O1234.nc") == (A.encode(), "O1234.nc")
        assert tv.find_nc_source(job, db, prefer_name="O2202.NC") == (PROBE.encode(), "A.nc")
        shutil.rmtree(shop.vault / PART / "1")
        assert tv.find_nc_source(job, db) == (A.encode(), "O1234.nc")       # 둘 다 없으면 DB 에 보관된 원본
