"""공정계획(STEP-NC XML)의 복원 · 복구 ZIP · 무결성 검사 · 가공 구간의 계획값 (docs/iso14649_milling_xml_guideline.md P5).

  * 종류 가리기: 한 폴더에 있는 장비 XML 과 계획 사본이 서로를 가리지 않는다
  * 부품 폴더(STEPNC_Plans/): 원본 → 보관소 → DB 순으로 되돌린다. 내용이 다른 파일은 쓰지 않는다
  * 자동 복원: 파일 · 폴더 · 부품 · 프로젝트를 지웠을 때, Job 이 하나도 없는 계획까지
  * 복구 ZIP · 보관소를 새 DB 로 다시 수집하면 계획 · 연결 · 공구 마스터가 전과 같다
  * 무결성 검사가 계획 원문도 보고, 원문을 한꺼번에 메모리에 올리지 않는다
  * 계획 절삭 거리는 가공 구간에만 적고 실측 칸(cutting_moving_distance)에 섞지 않는다

실제 MySQL · 보관소 · data 폴더는 건드리지 않는다. 실제 MySQL 로 돌리는 것은 verify_stepnc_plan.py 다.
"""
import gc
import os
import shutil
import stat
import sys
import time
import tracemalloc
import zipfile

import pytest
from watchdog.events import DirDeletedEvent, FileDeletedEvent
from watchdog.observers import Observer

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import data_insert_recognization as collector
import integrity_monitor
import job_layout
import job_manager
import parsers.stepnc_xml_parser as sp
import recovery_engine
import restore_from_vault
import tool_inserter
import vault_layout
from DB.models import CadFileArchive, Job, JobFileArchive, Part, Tool, Workplan, WorkplanFileArchive
from integrity import sha256_bytes
from test_iso14649_plan_schema import PLAN_SAMPLE
from test_pipeline_two_files import NC_TEXT, TDMS_NAME, XML_LATE, build_rows
from test_stepnc_xml_parser import (FOLDER, JOB_FILES, PLAN, PLANS, REVISED, SECOND, _comparable, final_state, ingest,
                                    make_shop, nc_hash, pretty, remove, synth_plan)

OTHER = synth_plan(feed=5.0, program="O5555")                # Job 이 하나도 없는 계획
OTHER_NC = NC_TEXT.replace("F710", "F300")
STEP = "work_plans/work_plan/workingsteps/working_step"
TOOL_SAMPLE = os.path.join(os.path.dirname(PLAN_SAMPLE), "tool_catalog_milling_sample.xml")


@pytest.fixture
def shop(tmp_path, monkeypatch):
    shop = make_shop(tmp_path, monkeypatch)

    def connect():
        for module in (recovery_engine, integrity_monitor, tool_inserter):
            monkeypatch.setattr(module, "engine", shop.engine)

    new_database = shop.new_database
    shop.new_database = lambda: (new_database(), connect())
    connect()
    monkeypatch.setattr(tool_inserter, "SessionLocal", lambda: shop.Session())
    monkeypatch.setattr(collector, "RAW_DATA_ROOT", str(shop.raw))
    monkeypatch.setattr(recovery_engine, "RAW_DATA_DIR", str(shop.raw))
    monkeypatch.setattr(recovery_engine, "PROCESSED_ROOT", str(tmp_path / "work"))
    monkeypatch.setattr(restore_from_vault, "RAW_DATA_ROOT", str(shop.raw))
    monkeypatch.setattr(restore_from_vault, "VAULT_ROOT", str(shop.vault))
    monkeypatch.setattr(recovery_engine.tempfile, "tempdir", str(tmp_path))
    return shop


def tree(root):
    """폴더 안의 모든 파일 {상대경로: 내용}."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def at(root, rel):
    return root.joinpath(*rel.split("/"))


def part_code(shop, name="Part"):
    return shop.part(name)["part_code"]


def job_id(shop, folder=FOLDER):
    return shop.job(folder)["job_id"]


def restart(shop, files=None):
    """새 DB 로 raw 폴더를 처음부터 다시 수집한다. files 를 주면 raw · 보관소를 비우고 그 파일들만 놓는다."""
    if files is not None:
        for folder in (shop.raw, shop.vault):
            shutil.rmtree(folder)
            folder.mkdir()
        for rel, data in files.items():
            path = at(shop.raw, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    shop.new_database()
    shop.handler = collector.MachiningDataHandler(watch_dir=str(shop.raw))
    shop.rescan()
    shop.daemon()


def recovery_zip():
    """복구 ZIP 의 내용 {경로: 내용}. 화면용 메모(metadata_export.json)는 뺀다."""
    path = recovery_engine.create_recovery_zip()
    try:
        with zipfile.ZipFile(path) as zf:
            assert zf.testzip() is None and len(zf.namelist()) == len(set(zf.namelist()))
            return {name: zf.read(name) for name in zf.namelist() if not name.endswith("metadata_export.json")}
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# 한 폴더에 있는 장비 XML 과 계획 사본
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("plan_name, machine_name", [("a.xml", "z.xml"), ("z.xml", "a.xml")])
def test_the_two_kinds_of_xml_are_told_apart(shop, plan_name, machine_name):
    shop.put(f"{FOLDER}/XML/{plan_name}", PLAN)
    shop.put(f"{FOLDER}/XML/{machine_name}", XML_LATE)
    find = lambda **kind: os.path.basename(vault_layout.find_job_xml(FOLDER, **kind))        # noqa: E731
    assert (find(kind="step_nc_plan"), find(kind="WorkModel"), find()) == (plan_name, machine_name, "a.xml")
    # 이름을 주어도 종류가 먼저다
    assert os.path.basename(vault_layout.find_job_xml(FOLDER, plan_name, kind="WorkModel")) == machine_name
    assert vault_layout.find_job_xml(SECOND, kind="WorkModel") is None
    assert vault_layout.is_xml_kind(str(shop.vault / "none.xml"), "WorkModel") is False      # 그 사이 지워진 파일

    files = recovery_engine.get_job_archive_files(job_id(shop))["xml"]
    assert [(name, arcname) for _path, name, arcname in files] == [(machine_name, f"XML/{machine_name}"),
                                                                  (plan_name, f"XML/{plan_name}")]
    path = recovery_engine.create_single_job_zip(job_id(shop), ["메타데이터 (XML)"])
    with zipfile.ZipFile(path) as zf:
        assert {n: zf.read(n) for n in zf.namelist()} == {f"XML/{plan_name}": PLAN, f"XML/{machine_name}": XML_LATE.encode()}
    os.remove(path)


@pytest.mark.parametrize("kept, expected", [
    ("plan", {"XML/metadata.xml": XML_LATE.encode(), "XML/work order.xml": PLAN}),
    ("machine", {"XML/m.xml": XML_LATE.encode(), "XML/work order.xml": PLAN}),
    ("both", {"XML/m.xml": XML_LATE.encode(), "XML/work order.xml": PLAN}),
    ("none", {"XML/metadata.xml": XML_LATE.encode(), "XML/work order.xml": PLAN})])
def test_one_kind_of_xml_does_not_hide_the_other(shop, kept, expected):
    """보관소에 한 종류만 남았으면 다른 종류는 DB 의 원문으로 채운다. 계획은 원래 파일 이름이다."""
    shop.put(f"{FOLDER}/XML/work order.xml", PLAN)
    shop.put(f"{FOLDER}/XML/m.xml", XML_LATE)
    for name, kind in (("work order.xml", "plan"), ("m.xml", "machine")):
        if kept not in (kind, "both"):
            at(shop.vault, f"{FOLDER}/XML/{name}").unlink()
    shutil.rmtree(at(shop.raw, FOLDER))
    _dest, count = recovery_engine.restore_single_job_to_raw_data(job_id(shop))
    assert tree(at(shop.raw, FOLDER)) == expected and count == 2
    _dest, count = recovery_engine.restore_single_job_to_raw_data(job_id(shop))              # 몇 번을 돌려도 같다
    assert tree(at(shop.raw, FOLDER)) == expected and count == 0


def test_the_job_is_linked_again_when_only_the_database_is_left(shop):
    """보관소를 잃어도 DB 의 원문만으로 계획 · 장비 XML · NC 를 되살리고, 다시 수집하면 연결까지 같다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    ingest(shop, ("nc", "plan", "workmodel"))
    before = shop.plans()
    shutil.rmtree(shop.vault)
    shop.vault.mkdir()
    files = recovery_zip()
    assert {f"{PLANS}/a.xml", f"{FOLDER}/XML/a.xml", f"{FOLDER}/XML/metadata.xml", f"{FOLDER}/NC/O1234.nc"} <= set(files)
    restart(shop, files)
    assert shop.plans() == before == [("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,))]


def test_a_plan_without_a_file_name_is_named_after_its_program(shop):
    """원문 경로를 모르는 계획(수정본에 자리를 내준 것)은 프로그램 이름으로 놓는다. 파일 이름에 못 쓰는 글자는 바꾼다."""
    plan = synth_plan(program="O12:34/A")
    shop.put(f"{FOLDER}/XML/a.xml", plan)
    with shop.Session() as db:
        db.query(WorkplanFileArchive).filter(WorkplanFileArchive.stepnc_xml_content.isnot(None)).one().stepnc_xml_raw_path = None
        db.commit()
    shutil.rmtree(shop.vault)
    shutil.rmtree(at(shop.raw, FOLDER))
    recovery_engine.restore_single_job_to_raw_data(job_id(shop))
    assert tree(at(shop.raw, FOLDER)) == {"XML/O12_34_A.xml": plan}


def test_a_file_with_the_same_name_is_not_overwritten(shop):
    """계획의 자리에 다른 내용(읽지 못한 수정본)이 있으면 그 파일은 두고 다른 이름으로 놓는다."""
    shop.put(*JOB_FILES["plan"])
    path = shop.write(JOB_FILES["plan"][0], b"<step_nc_plan>")
    shutil.rmtree(shop.vault)
    recovery_engine.restore_single_job_to_raw_data(job_id(shop))
    recovery_engine.restore_single_job_to_raw_data(job_id(shop))
    assert tree(at(shop.raw, FOLDER)) == {"XML/plan.xml": b"<step_nc_plan>", "XML/plan (2).xml": PLAN} and os.path.exists(path)


# ---------------------------------------------------------------------------
# 한 계획을 쓰는 Job 들의 NC
# ---------------------------------------------------------------------------
def test_a_job_does_not_get_the_nc_of_another_job(shop):
    """계획에 붙는 NC 는 하나(먼저 온 Job 의 것)다. NC 가 없던 Job 이나 다른 NC 로 깎은 Job 에 그것을 넣으면 안 된다."""
    third = "Synth/Part/3"
    for folder, nc in ((FOLDER, NC_TEXT), (SECOND, None), (third, OTHER_NC)):
        shop.put(f"{folder}/XML/plan.xml", PLAN)
        if nc:
            shop.put(f"{folder}/NC/O1234.nc", nc)
    (plan_id,) = shop.ids()
    assert shop.archive(plan_id)["nc_raw_path"] == f"{FOLDER}/NC/O1234.nc"

    ncs = lambda folder: [open(p, "rb").read() for p, *_ in                                  # noqa: E731
                          recovery_engine.get_job_archive_files(job_id(shop, folder))["nc"]]
    assert (ncs(FOLDER), ncs(SECOND), ncs(third)) == ([NC_TEXT.encode()], [], [OTHER_NC.encode()])
    shutil.rmtree(shop.raw / "Synth")                                                        # 보관소만 남아도 같다
    assert (ncs(FOLDER), ncs(SECOND), ncs(third)) == ([NC_TEXT.encode()], [], [OTHER_NC.encode()])

    shutil.rmtree(shop.vault)                                                                # DB 의 원문만 남았을 때
    for folder in (FOLDER, SECOND, third):
        recovery_engine.restore_single_job_to_raw_data(job_id(shop, folder))
    files = {rel: data for rel, data in tree(shop.raw).items() if "/NC/" in rel}
    assert files == {f"{FOLDER}/NC/O1234.nc": NC_TEXT.encode()}


def test_the_same_nc_used_by_two_jobs_is_restored_for_both(shop):
    """붙은 NC 가 다른 Job 의 파일이어도, 이 Job 의 가공 구간을 판별한 NC 와 내용이 같으면 그 Job 의 NC 다."""
    for folder in (FOLDER, SECOND):
        shop.put(f"{folder}/XML/plan.xml", PLAN)
        shop.put(f"{folder}/NC/my.nc", NC_TEXT)
        shop.put(f"{folder}/TDMS/{TDMS_NAME}", build_rows()[0])
    shop.daemon()
    shutil.rmtree(shop.raw / "Synth")
    shutil.rmtree(shop.vault)
    recovery_engine.restore_single_job_to_raw_data(job_id(shop, SECOND))
    assert tree(at(shop.raw, SECOND)) == {"XML/plan.xml": PLAN, "NC/my.nc": NC_TEXT.encode()}


def test_nc_workplans_are_restored_as_before(shop):
    """공정계획이 없는 Job 은 Workplan 의 NC 가 곧 그 Job 의 NC 다 (신원이 NC 의 내용이다)."""
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{SECOND}/NC/O1234.nc", NC_TEXT)
    shutil.rmtree(shop.raw / "Synth")
    assert [n for _p, n, _a in recovery_engine.get_job_archive_files(job_id(shop))["nc"]] == ["O1234.nc"]
    shutil.rmtree(shop.vault)
    for folder in (FOLDER, SECOND):
        recovery_engine.restore_single_job_to_raw_data(job_id(shop, folder))
    assert tree(shop.raw) == {f"{f}/NC/O1234.nc": NC_TEXT.encode() for f in (FOLDER, SECOND)}


# ---------------------------------------------------------------------------
# 부품 폴더의 계획 되돌리기
# ---------------------------------------------------------------------------
def restore(shop, name="Part"):
    return [os.path.relpath(p, shop.raw).replace("\\", "/") for p in
            recovery_engine.restore_part_stepnc_plans(part_code(shop, name))]


def test_a_deleted_plan_comes_back_from_the_vault(shop):
    path = shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/b.xml", OTHER)
    os.utime(path, (1_700_000_000, 1_700_000_000))
    shop.rescan()
    before = tree(shop.raw)
    assert restore(shop) == []                                                               # 다 있으면 할 일이 없다
    os.remove(path)
    assert restore(shop) == [f"{PLANS}/a.xml"] and restore(shop) == []
    assert tree(shop.raw) == before and os.path.getmtime(path) == 1_700_000_000


@pytest.mark.parametrize("vault", ["없음", "깨짐", "다른 계획"])
def test_the_database_copy_is_the_last_resort(shop, vault):
    """보관본이 없거나 그 계획이 아니면 DB 의 원문을 쓴다."""
    path = shop.put(f"{PLANS}/a.xml", PLAN)
    kept = at(shop.vault, f"{PLANS}/a.xml")
    kept.unlink() if vault == "없음" else kept.write_bytes(PLAN[:300] if vault == "깨짐" else REVISED)
    os.remove(path)
    assert restore(shop) == [f"{PLANS}/a.xml"] and open(path, "rb").read() == PLAN


def test_a_damaged_original_is_not_put_back(shop, capsys):
    """보관소에도 없고 DB 의 원문도 깨졌으면 놓지 않고 알린다. 다른 계획의 복원은 이어진다."""
    for name, plan in (("a.xml", PLAN), ("b.xml", OTHER)):
        os.remove(shop.put(f"{PLANS}/{name}", plan))
        at(shop.vault, f"{PLANS}/{name}").unlink()
    with shop.Session() as db:
        db.query(WorkplanFileArchive).filter_by(stepnc_xml_raw_path=f"{PLANS}/a.xml").one().stepnc_xml_content = REVISED
        db.commit()
    assert restore(shop) == [f"{PLANS}/b.xml"]
    out = capsys.readouterr().out
    assert "[경고]" in out and f"{PLANS}/a.xml" in out and f"{PLANS}/b.xml" not in out.split("[경고]")[1].splitlines()[0]


def test_an_older_formatting_in_the_vault_is_the_same_plan(shop):
    """보기 좋게 고쳐 쓴 같은 계획이면 보관소의 것(가장 나중에 둔 파일 그대로)을 쓴다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    path = shop.put(f"{PLANS}/a.xml", pretty(PLAN))
    os.remove(path)
    assert restore(shop) == [f"{PLANS}/a.xml"] and open(path, "rb").read() == pretty(PLAN) != PLAN


def test_a_renamed_plan_is_not_restored_under_its_old_name(shop):
    """다른 이름으로 같은 계획이 있으면 되돌리지 않고 원문 경로만 옮긴다. 그래야 그 파일을 고쳤을 때 수정본이 된다."""
    path = shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/b.xml", PLAN)
    (plan_id,) = shop.ids()
    os.remove(path)
    assert restore(shop) == [] and set(tree(shop.raw)) == {f"{PLANS}/b.xml"}
    assert shop.archive(plan_id)["stepnc_xml_raw_path"] == f"{PLANS}/b.xml"
    shop.put(f"{PLANS}/b.xml", REVISED)
    assert shop.plans() == [("O1234", nc_hash(REVISED), "STEPNC_XML", ())]


def test_only_files_of_the_plan_folder_come_back(shop):
    """Job 폴더로만 들어온 계획을 부품 폴더에 새로 만들지 않는다. 그 파일은 Job 폴더 복원이 맡는다."""
    shop.put(*JOB_FILES["plan"])
    shop.put(f"{PLANS}/other.xml", OTHER)
    os.remove(at(shop.raw, JOB_FILES["plan"][0]))
    os.remove(at(shop.raw, f"{PLANS}/other.xml"))
    assert restore(shop) == [f"{PLANS}/other.xml"] and set(tree(shop.raw)) == {f"{PLANS}/other.xml"}


def test_a_file_the_plan_folder_already_has_is_left_alone(shop):
    """그 자리에 다른 파일이 있으면(읽지 못한 수정본) 덮어쓰지 않는다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/a.xml", b"<step_nc_plan>")
    assert restore(shop) == [] and tree(shop.raw) == {f"{PLANS}/a.xml": b"<step_nc_plan>"}


def test_the_folder_name_is_kept_as_it_was(shop):
    """손으로 만든 폴더라 표기가 다를 수 있다. 부품마다 따로 되돌린다."""
    rels = [f"{PLANS.replace('STEPNC_Plans', 'stepnc_plans')}/a.xml", "Synth/Part2/STEPNC_Plans/a.xml"]
    for rel in rels:
        os.remove(shop.put(rel, PLAN))
    assert restore(shop) == rels[:1] and set(tree(shop.raw)) == {rels[0]}
    assert "stepnc_plans" in os.listdir(at(shop.raw, "Synth/Part"))
    assert restore(shop, "Part2") == rels[1:]


def test_an_unknown_part_restores_nothing(shop):
    assert recovery_engine.restore_part_stepnc_plans(999) == []


# ---------------------------------------------------------------------------
# 지웠을 때의 자동 복원
# ---------------------------------------------------------------------------
PLAN_ONLY = "Synth/Planned/STEPNC_Plans/later.xml"


@pytest.fixture
def filled(shop):
    """Job 하나(계획 연결)와 계획만 있는 부품 하나. 다른 프로젝트에도 하나씩 있다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/other.xml", OTHER)
    for name in ("nc", "plan", "workmodel"):
        shop.put(*JOB_FILES[name])
    shop.put(PLAN_ONLY, synth_plan(part="Planned"))
    shop.put("Second/Next/STEPNC_Plans/n.xml", synth_plan(feed=3.0, part="Next"))
    shop.tree = tree(shop.raw)
    shop.before = shop.dump()
    return shop


def deleted(shop, rel, is_file=False):
    """지운다. Windows 가 알리는 대로 삭제 이벤트를 만들어 수집기에 넘기고, 모인 것을 한 번에 처리하게 한다.

    탐색기에서 폴더를 지우면(휴지통) 그 폴더 하나만, 그것도 파일이 지워졌다고 알린다 (watchdog 6 의 Windows 구현).
    """
    path = at(shop.raw, rel) if rel else shop.raw
    os.remove(path) if is_file else shutil.rmtree(path)
    pending = []
    shop.handler.delete_queue = type("Queue", (), {"put": staticmethod(pending.append)})
    shop.handler.on_deleted(FileDeletedEvent(str(path)) if rel else DirDeletedEvent(str(path)))
    shop.handler._auto_restore(set(pending))
    return pending


@pytest.mark.parametrize("rel", ["Synth/Part/STEPNC_Plans", "Synth/Part/1", "Synth/Part", "Synth/Planned", "Synth", "Second",
                                 "Synth/Planned/STEPNC_Plans", ""], ids=lambda rel: rel or "전체")
def test_whatever_was_deleted_comes_back(filled, rel, capsys):
    deleted(filled, rel)
    assert tree(filled.raw) == filled.tree
    assert "복원 대상에서 제외" not in capsys.readouterr().out
    assert filled.dump() == filled.before


@pytest.mark.parametrize("rel", [f"{PLANS}/a.xml", f"{PLANS}/other.xml", PLAN_ONLY])
def test_a_single_deleted_plan_file_comes_back(filled, rel, capsys):
    assert deleted(filled, rel, is_file=True) == [tuple(rel.split("/")[:-1])]
    assert tree(filled.raw) == filled.tree
    out = capsys.readouterr().out
    assert "공정계획" in out and rel in out and "복원 대상에서 제외" not in out


def test_a_folder_with_only_converted_files_is_a_deleted_one(filled):
    """폴더를 지운 직후 변환기가 보관소의 TDMS 로 processed_parquet 을 다시 만들어 넣어도 원본을 되돌린다."""
    folder = at(filled.raw, FOLDER)
    shutil.rmtree(folder)
    (folder / "processed_parquet").mkdir(parents=True)
    (folder / "processed_parquet" / "viz.parquet").write_bytes(b"p")
    filled.handler._auto_restore({("Synth", "Part")})
    assert tree(filled.raw) == {**filled.tree, f"{FOLDER}/processed_parquet/viz.parquet": b"p"}
    os.remove(folder / "NC" / "O1234.nc")                                                    # 원본이 하나라도 남은 폴더는 그대로 둔다
    filled.handler._auto_restore({("Synth", "Part", "1")})
    assert not (folder / "NC" / "O1234.nc").exists()


def test_restored_plans_are_not_collected_again(filled, monkeypatch):
    filled.handler.processed_files.clear()
    deleted(filled, PLANS)
    monkeypatch.setattr(filled.handler, "process_stepnc_plan", lambda *a: pytest.fail("다시 수집했다"))
    for name in ("a.xml", "other.xml"):
        filled.handler.handle_file(str(at(filled.raw, f"{PLANS}/{name}")))


def test_a_plan_removed_from_the_database_stays_deleted(filled, capsys):
    """계획을 정말 없애려면 DB 에서 먼저 지운다. 그 뒤에는 파일을 지워도 되돌리지 않는다."""
    with filled.Session() as db:
        db.delete(db.query(Workplan).join(Part).filter(Part.part_name == "Planned").one())
        db.commit()
    deleted(filled, PLAN_ONLY, is_file=True)
    assert set(filled.tree) - set(tree(filled.raw)) == {PLAN_ONLY}
    assert "'Synth/Planned/STEPNC_Plans'는 DB에 등록된" in capsys.readouterr().out


def test_nothing_is_said_when_nothing_is_missing(filled, capsys):
    """폴더를 지웠다가 곧 다시 넣었거나(수정본), 옆 폴더만 지웠을 때."""
    filled.handler._auto_restore({("Synth", "Part", "STEPNC_Plans"), ("Synth", "Part"), ("Synth",)})
    assert capsys.readouterr().out == "" and tree(filled.raw) == filled.tree


def test_only_the_plans_of_the_deleted_place_are_looked_at(filled, capsys):
    """이름이 비슷한 다른 부품 · 프로젝트는 보지 않는다. 등록되지 않은 폴더를 지운 것은 계획이 있는 부품에서도 알린다."""
    filled.put("Synth/Part2/STEPNC_Plans/a.xml", synth_plan(part="Part2"))
    filled.put("Synth2/P_rt/STEPNC_Plans/a.xml", synth_plan(part="P_rt"))
    filled.put("Synth2/Pxrt/STEPNC_Plans/a.xml", synth_plan(part="Pxrt"))
    with filled.Session() as db:
        def found(*rel_parts):
            codes = filled.handler._resolve_deleted_plans(db, list(rel_parts))
            return {name for (name,) in db.query(Part.part_name).filter(Part.part_code.in_(codes))}
        assert found("Synth", "Part") == found("Synth", "Part", "stepnc_plans") == {"Part"}
        assert found("Synth2", "P_rt") == {"P_rt"} and found("Synth2") == {"P_rt", "Pxrt"}
        assert found("Synth") == {"Part", "Part2", "Planned"} and len(found()) == 6
        assert found("Synth", "Part", "1") == found("Synth", "Part", "CAD_Files") == set()
    capsys.readouterr()
    filled.handler._auto_restore({("Synth", "Part", "77")})
    assert "'Synth/Part/77'는 DB에 등록된" in capsys.readouterr().out


def test_a_file_directly_under_the_root_is_not_a_project(filled, capsys):
    filled.write("공구 마스터.csv", "x")
    pending = deleted(filled, "공구 마스터.csv", is_file=True)
    assert pending == [] and capsys.readouterr().out == ""


def test_a_failed_restore_does_not_stop_the_others(filled, monkeypatch, capsys):
    real = recovery_engine.restore_part_stepnc_plans
    first = part_code(filled)
    def broken(code):
        if code == first:
            raise PermissionError("다른 프로그램이 쓰는 중")
        return real(code)
    monkeypatch.setattr(recovery_engine, "restore_part_stepnc_plans", broken)
    monkeypatch.setattr(recovery_engine, "restore_single_job_to_raw_data", lambda job_id: (_ for _ in ()).throw(OSError("디스크")))
    deleted(filled, "Synth")
    assert set(tree(filled.raw)) == {PLAN_ONLY, "Second/Next/STEPNC_Plans/n.xml"}
    out = capsys.readouterr().out
    assert "다른 프로그램이 쓰는 중" in out and "디스크" in out


# ---------------------------------------------------------------------------
# 이름을 바꾼 파일 · 바꿔 넣은 계획
# ---------------------------------------------------------------------------
@pytest.fixture(params=["files first", "folders first"])
def watched(shop, request):
    """진짜 watchdog 을 붙인 감시 폴더. settle() 이 그동안 온 알림을 처리한다.

    수집기는 새 파일과 지워진 폴더를 스레드 둘로 처리한다. 어느 쪽이 먼저여도 같아야 하므로 두 순서로 모두 돌린다.
    """
    waiting = {"file_queue": [], "delete_queue": []}
    for name, got in waiting.items():
        setattr(shop.handler, name, type("Queue", (), {"put": staticmethod(got.append)}))
    files, folders = waiting.values()

    def read_files():
        while files:
            shop.handler.handle_file(files.pop(0))

    def restore_folders():
        if folders:
            pending = set(folders)
            folders.clear()
            shop.handler._auto_restore(pending)

    def settle():
        for _round in range(6):
            before = None
            while before != (len(files), len(folders)):         # 알림이 더 오지 않을 때까지
                before = len(files), len(folders)
                time.sleep(0.25)
            if before == (0, 0):
                return
            for work in (read_files, restore_folders) if request.param == "files first" else (restore_folders, read_files):
                work()
        pytest.fail("알림이 끝나지 않는다")

    observer = Observer()
    observer.schedule(shop.handler, str(shop.raw), recursive=True)
    observer.start()
    shop.settle = settle
    yield shop
    observer.stop()
    observer.join()


def save_by_renaming(path, data):
    """임시 파일에 적은 뒤 이름을 바꿔 덮는다. 엑셀과 여러 편집기가 이렇게 저장한다."""
    path.with_name("A1B2C3D4").write_bytes(data)
    os.replace(path.with_name("A1B2C3D4"), path)


def test_a_file_saved_by_renaming_is_read(watched, capsys):
    """예전에는 이름 바꾸기 알림을 받지 않아, 이렇게 저장한 파일은 수집기를 다시 켤 때까지 옛 내용이었다."""
    plan, nc, tools = (at(watched.raw, rel) for rel in (f"{PLANS}/a.xml", f"{FOLDER}/NC/O1234.nc", "공구 마스터.xml"))
    for path, data in ((plan, PLAN), (nc, NC_TEXT.encode()), (tools, open(TOOL_SAMPLE, "rb").read())):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    watched.settle()
    assert watched.plans() == [("O1234", nc_hash(PLAN), "STEPNC_XML", ()), ("O1234.nc", job_manager.nc_content_hash(
        NC_TEXT.encode()), "NC", (FOLDER,))]
    capsys.readouterr()
    makers = tools.read_bytes().replace(b"<manufacturer>", b"<manufacturer>New ")
    for path, data in ((plan, REVISED), (nc, OTHER_NC.encode()), (tools, makers)):
        save_by_renaming(path, data)
    watched.settle()
    assert watched.plans() == [("O1234", nc_hash(REVISED), "STEPNC_XML", ()), ("O1234.nc", job_manager.nc_content_hash(
        OTHER_NC.encode()), "NC", (FOLDER,))]
    with watched.Session() as db:
        named = [t.manufacturer for t in db.query(Tool) if t.manufacturer]
        assert named and all(name.startswith("New ") for name in named)
    assert "복원 대상에서 제외" not in capsys.readouterr().out    # 임시 파일이 없어진 것을 가공 이력이 지워진 것으로 알리지 않는다


@pytest.mark.parametrize("rel", [f"{PLANS}/a.xml", f"{FOLDER}/XML/a.xml"])
def test_a_renamed_plan_is_followed_to_its_new_name(watched, rel):
    """이름만 바꾼 계획: 원문 경로가 새 이름을 가리키고, 옛 이름의 사본을 되돌리지 않는다. 그 파일을 고치면 수정본이다."""
    path = watched.write(rel, PLAN)
    watched.settle()
    before = watched.plans()
    os.rename(path, path.replace("a.xml", "b.xml"))
    watched.settle()
    new = rel.replace("a.xml", "b.xml")
    assert watched.plans() == before and set(tree(watched.raw)) == {new}
    assert watched.archive(watched.ids()[0])["stepnc_xml_raw_path"] == new


def test_a_plan_renamed_to_something_else_is_a_deleted_one(watched):
    """부품 폴더의 계획을 .tmp 로 바꾸면 그 계획은 없어진 것이다. 지웠을 때와 같이 되돌린다."""
    path = watched.write(f"{PLANS}/a.xml", PLAN)
    watched.settle()
    os.rename(path, path + ".tmp")
    watched.settle()
    assert tree(watched.raw) == {f"{PLANS}/a.xml": PLAN, f"{PLANS}/a.xml.tmp": PLAN}


@pytest.mark.parametrize("how", ["delete", "rename"])
def test_a_plan_added_before_the_old_one_is_removed(watched, how, capsys):
    """Job 폴더의 계획을 바꿔 끼우는데 새 파일을 먼저 넣었다. 예전에는 옛 파일을 지워도 다시 켤 때까지 옛 계획에 연결돼 있었다."""
    second = FOLDER.replace("/1", "/2")
    old = watched.write(f"{FOLDER}/XML/old.xml", PLAN)
    watched.write(f"{second}/XML/old.xml", PLAN)
    watched.write(*JOB_FILES["workmodel"])                       # 장비 XML 은 계획이 아니다
    watched.settle()
    watched.write(f"{FOLDER}/XML/new.xml", REVISED)
    watched.settle()
    assert ("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER, second)) in watched.plans()       # 계획이 둘이면 먼저 연결된 쪽
    os.remove(old) if how == "delete" else os.rename(old, old + ".tmp")
    watched.settle()
    assert f"[공정계획] {FOLDER} 이(가) 따르던 계획 파일이 없어져, 남아 있는 계획을 다시 읽습니다: new.xml\n" in capsys.readouterr().out
    expected = sorted([("O1234", nc_hash(REVISED), "STEPNC_XML", (FOLDER,)), ("O1234", nc_hash(PLAN), "STEPNC_XML", (second,))])
    assert watched.plans() == expected
    watched.rescan()
    assert watched.plans() == expected


def test_other_files_of_the_job_do_not_change_its_plan(watched, monkeypatch):
    """따르는 계획의 파일이 그대로 있으면, 다른 계획이나 NC 를 지워도 계획을 다시 읽지 않는다."""
    watched.write(f"{FOLDER}/XML/a.xml", PLAN)
    watched.settle()
    other = watched.write(f"{FOLDER}/XML/b.xml", REVISED)
    nc = watched.write(f"{FOLDER}/NC/O1234.nc", NC_TEXT)
    watched.settle()
    before = watched.plans()
    monkeypatch.setattr(watched.handler, "process_xml", lambda *a: pytest.fail("다시 읽었다"))
    for path in (nc, other):
        os.remove(path)
    watched.settle()
    assert watched.plans() == before


@pytest.mark.parametrize("planned", [False, True], ids=["nc job", "planned job"])
def test_nothing_is_left_for_the_next_start_after_renaming(watched, planned):
    """Job 의 파일 이름을 모두 바꿨다. 자료는 그대로이고, 다시 켜서 폴더를 처음부터 읽은 것과 같은 상태다."""
    kinds = ["nc", "tdms", "workmodel", *(["plan"] if planned else [])]
    for name in kinds:
        watched.write(*JOB_FILES[name])
    watched.settle()
    assert watched.daemon() == 1
    before = {**watched.job(), "plans": watched.plans()}
    for name in kinds:
        path = at(watched.raw, JOB_FILES[name][0])
        os.rename(path, path.with_name("new " + path.name))
    watched.settle()
    again = watched.daemon()
    assert {**watched.job(), "plans": watched.plans()} == before
    state = watched.dump()
    watched.rescan()
    assert (watched.daemon(), again) == (0, 0)                   # 수백 MB 짜리를 이름 때문에 다시 변환하지 않는다
    assert watched.dump() == state


def test_a_renamed_folder_waits_for_the_next_start(watched):
    """폴더 이름을 바꾼 것은 다시 켤 때 새 폴더로 읽는다. 그 자리에서 옛 폴더를 되살리거나 Job 을 새로 만들지 않는다."""
    watched.write(f"{PLANS}/a.xml", PLAN)
    watched.write(*JOB_FILES["nc"])
    watched.settle()
    before = watched.dump()
    os.rename(at(watched.raw, FOLDER), at(watched.raw, "Synth/Part/9"))
    watched.settle()
    # 임시 파일의 이름이 바뀐 것은 무엇이 지워진 것이 아니다. 감시 폴더나 부품 폴더 전체를 되살릴 까닭이 없다
    for folder in ("", "Synth/Part/CAD_Files/"):
        path = watched.write(f"{folder}note.tmp", "x")
        os.rename(path, path.replace(".tmp", ".md"))
    path = watched.write("A1B2C3D4", "x")
    os.rename(path, path + ".md")
    watched.settle()
    assert watched.dump() == before and not at(watched.raw, FOLDER).exists()


# ---------------------------------------------------------------------------
# 전체 복구 ZIP
# ---------------------------------------------------------------------------
def test_the_recovery_zip_rebuilds_everything(filled):
    """복구 ZIP 만으로 새 DB 를 채우면 계획 · 연결 · 워킹스텝 · 가공 요약 · 공구 마스터가 전과 같다."""
    result = tool_inserter.parse_and_insert_tools(TOOL_SAMPLE)                                # 인서트 · 홀더까지 든 공구 마스터
    assert result.ok, result.message
    filled.put(*JOB_FILES["tdms"])
    filled.daemon()
    before, plans, master = _comparable(final_state(filled)), filled.plans(), tool_inserter.export_tool_master_xml()
    files = recovery_zip()
    assert b"<mdb:insert_code>" in master and files["공구 마스터.xml"] == master and "공구 마스터.csv" not in files
    assert {rel: data for rel, data in files.items() if "/STEPNC_Plans/" in rel} == \
        {rel: data for rel, data in filled.tree.items() if "/STEPNC_Plans/" in rel}

    filled.add_tool = lambda: None                                                           # 공구도 ZIP 에서 온다
    restart(filled, files)
    after = _comparable(final_state(filled))
    for part in before:
        assert after[part] == before[part], part
    assert filled.plans() == plans
    assert tool_inserter.export_tool_master_xml() == master


def test_every_plan_is_in_the_zip_exactly_once(shop):
    """Job 이 없는 계획은 부품 폴더에, Job 이 있는 계획은 Job 폴더에 (부품 폴더에도 있던 것은 둘 다) 들어간다."""
    shop.put(f"{FOLDER}/XML/run.xml", PLAN)                                                  # Job 폴더로만 들어온 계획
    shop.put(f"{SECOND}/XML/plan.xml", OTHER)
    shop.put(f"{PLANS}/plan.xml", REVISED)
    with shop.Session() as db:                                                               # 그 Job 을 DB 에서 지우면 계획만 남는다
        db.delete(db.query(Job).filter_by(source_folder=SECOND).one())
        db.commit()
    shutil.rmtree(at(shop.raw, SECOND))
    files = {rel: data for rel, data in recovery_zip().items() if rel.endswith(".xml") and "/" in rel}
    assert files == {f"{FOLDER}/XML/run.xml": PLAN, f"{PLANS}/plan.xml": REVISED, f"{PLANS}/plan (2).xml": OTHER}


def test_a_plan_loaded_from_elsewhere_goes_to_the_part_folder(shop, tmp_path):
    """원본 폴더 밖의 파일로 등록한 계획(절대경로가 적힌다). 원래 자리에 쓰지 않고 복구 ZIP 의 부품 폴더에만 넣는다."""
    outside = tmp_path / "desk" / "STEPNC_Plans" / "loose.xml"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(PLAN)
    sp.load_plan(str(outside))
    outside.unlink()
    assert restore(shop) == [] and tree(tmp_path / "desk") == tree(shop.raw) == {}
    assert recovery_zip()[f"{PLANS}/loose.xml"] == PLAN


def test_the_zip_takes_the_original_when_the_vault_is_damaged(shop):
    shop.put(f"{PLANS}/a.xml", pretty(PLAN))
    at(shop.vault, f"{PLANS}/a.xml").write_bytes(b"<x/>")
    with shop.Session() as db:
        db.query(WorkplanFileArchive).one().stepnc_xml_content = None
        db.commit()
    assert recovery_zip()[f"{PLANS}/a.xml"] == pretty(PLAN)


def test_a_zip_without_tools_has_no_tool_master(shop):
    """공구가 하나도 없는 DB 로 빈 공구 마스터를 만들지 않는다. 보관소에 있으면 그것을 넣는다."""
    with shop.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM tool")
    assert recovery_zip() == {}
    (shop.vault / "공구 마스터.xml").write_bytes(b"<tool_catalog/>")
    assert recovery_zip() == {"공구 마스터.xml": b"<tool_catalog/>"}


def test_the_zip_is_made_even_when_one_part_fails(filled, monkeypatch, capsys):
    monkeypatch.setattr(tool_inserter, "export_tool_master_xml", lambda: (_ for _ in ()).throw(RuntimeError("공구 표가 없음")))
    files = recovery_zip()
    assert f"{PLANS}/a.xml" in files and "공구 마스터.xml" not in files
    assert "공구 표가 없음" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 보관소에서 다시 만들기: 그 Job 이 따르지 않은 계획에 연결되면 안 된다
# ---------------------------------------------------------------------------
def rebuild_from_vault(shop):
    shutil.rmtree(shop.raw)
    shop.raw.mkdir()
    assert restore_from_vault.main(["--apply"]) == 0
    restart(shop)


def test_a_replaced_plan_does_not_take_the_job_back(shop):
    """계획을 다른 이름의 파일로 바꿔 넣은 Job. 보관소에는 예전 파일도 남아 있고 이름이 앞선다."""
    old = shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    os.remove(old)
    shop.put(f"{FOLDER}/XML/b.xml", REVISED)
    before = shop.plans()
    assert ("O1234", nc_hash(REVISED), "STEPNC_XML", (FOLDER,)) in before and len(before) == 2
    files = recovery_zip()
    rebuild_from_vault(shop)
    assert shop.plans() == before
    restart(shop, files)
    assert shop.plans() == before


def test_a_second_plan_in_a_job_folder_does_not_take_the_job(shop):
    """한 Job 폴더에 계획이 둘이면 먼저 연결된 쪽이 그 Job 의 계획이다. 이름순으로 다시 읽어도 그래야 한다."""
    shop.put(f"{FOLDER}/XML/z.xml", PLAN)
    shop.put(f"{FOLDER}/XML/a.xml", REVISED)
    before = shop.plans()
    assert ("O1234", nc_hash(PLAN), "STEPNC_XML", (FOLDER,)) in before
    for _ in range(2):                                                                       # 다시 켜도 그대로다
        assert set(tree(shop.vault)) == {f"{FOLDER}/XML/z.xml", f"{PLANS}/a.xml"} and shop.plans() == before
        shop.rescan()
    assert set(tree(shop.raw)) == {f"{FOLDER}/XML/z.xml", f"{FOLDER}/XML/a.xml"}             # 원본 폴더는 건드리지 않는다
    files = recovery_zip()
    rebuild_from_vault(shop)
    assert shop.plans() == before
    restart(shop, files)
    assert shop.plans() == before


def test_a_run_plan_points_to_the_copy_of_its_job_even_with_the_same_name(shop):
    """부품 폴더의 파일을 고치면, 이미 돌린 계획의 원문 경로는 이름이 같은 Job 폴더의 사본으로 옮겨 간다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    (plan_id,) = shop.ids()
    shop.put(f"{PLANS}/a.xml", REVISED)
    assert shop.archive(plan_id)["stepnc_xml_raw_path"] == f"{FOLDER}/XML/a.xml"


def test_a_free_name_is_numbered(tmp_path):
    for expected in ("a.xml", "a (2).xml", "a (3).xml"):
        path = job_layout.free_path(str(tmp_path), "a.xml")
        assert os.path.basename(path) == expected
        open(path, "w").close()


def test_the_vault_keeps_one_copy_of_a_plan_it_already_has(shop):
    """부품 폴더에 있는 계획이면 보관소의 Job 폴더에서는 지우기만 한다. 이름이 겹치는 다른 계획은 덮어쓰지 않는다."""
    shop.put(f"{PLANS}/a.xml", PLAN)
    shop.put(f"{PLANS}/b.xml", OTHER)
    third = synth_plan(feed=1.0)
    shop.put(f"{FOLDER}/XML/m.xml", XML_LATE)
    for name, plan in (("a.xml", PLAN), ("b.xml", third), ("c.xml", REVISED)):
        path = shop.put(f"{FOLDER}/XML/{name}", plan)
        kept = at(shop.vault, f"{FOLDER}/XML/{name}")
        assert kept.read_bytes() == plan
        os.chmod(kept, stat.S_IREAD)                                                         # 보관본이 읽기 전용이어도 옮긴다
        if name != "c.xml":
            os.remove(path)
    assert tree(shop.vault) == {f"{PLANS}/a.xml": PLAN, f"{PLANS}/b.xml": OTHER, f"{PLANS}/b (2).xml": third,
                                f"{FOLDER}/XML/c.xml": REVISED, f"{FOLDER}/XML/m.xml": XML_LATE.encode()}


def test_a_vault_that_cannot_be_changed_does_not_stop_the_collection(shop, monkeypatch, capsys):
    old = shop.put(f"{FOLDER}/XML/a.xml", PLAN)
    os.remove(old)
    monkeypatch.setattr(sp.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("잠김")))
    shop.put(f"{FOLDER}/XML/b.xml", REVISED)
    out = capsys.readouterr().out
    assert "[경고]" in out and "잠김" in out and "연결했습니다" in out


# ---------------------------------------------------------------------------
# 무결성 검사
# ---------------------------------------------------------------------------
def test_plans_are_verified_too(shop, capsys):
    shop.put(f"{PLANS}/a.xml", PLAN)
    ingest(shop, ("nc", "plan", "workmodel"))
    shop.put("Synth/Old/1/NC/O7.nc", NC_TEXT.replace("O1234", "O0007"))
    with shop.Session() as db:
        db.add(CadFileArchive(part_code=part_code(shop), file_name="p.step", file_content=b"cad", file_sha256=sha256_bytes(b"cad")))
        db.commit()
    # 장비 XML · 계획의 NC · 계획 원문 · NC Workplan 의 NC · CAD. 계획이 없는 Workplan 의 빈 칸은 세지 않는다
    assert integrity_monitor.verify_all_archives() == {"match": 5, "mismatch": 0, "unknown": 0, "no_content": 0}
    (plan_id,) = shop.ids()
    with shop.Session() as db:
        row = db.query(WorkplanFileArchive).filter_by(workplan_id=plan_id).one()
        row.stepnc_xml_content = PLAN.replace(b"711", b"712")
        db.commit()
    capsys.readouterr()
    assert integrity_monitor.verify_all_archives() == {"match": 4, "mismatch": 1, "unknown": 0, "no_content": 0}
    out = capsys.readouterr().out
    assert f"원본 불일치 감지 - Workplan {plan_id} 공정계획 XML" in out and sha256_bytes(PLAN) in out


def test_missing_and_unverifiable_plans_are_counted(shop):
    """계획 원문이 비었으면 '원본 미보존', 기준 해시가 없으면 '검증 불가'. NC 가 없는 계획은 정상이라 세지 않는다."""
    for name, plan in (("a.xml", PLAN), ("b.xml", OTHER), ("c.xml", REVISED)):
        shop.put(f"{PLANS}/{name}", plan)
    assert integrity_monitor.verify_all_archives() == {"match": 3, "mismatch": 0, "unknown": 0, "no_content": 0}
    with shop.Session() as db:
        first, second, _third = db.query(WorkplanFileArchive).order_by(WorkplanFileArchive.workplan_id)
        first.stepnc_xml_content, second.stepnc_xml_sha256 = None, None
        db.commit()
    assert integrity_monitor.verify_all_archives() == {"match": 1, "mismatch": 0, "unknown": 1, "no_content": 1}


def test_empty_archives_are_counted_once(shop):
    """아무것도 적히지 않은 아카이브: NC Workplan 은 NC 가, 공정계획은 계획 원문이 없는 것이다 (한 건씩)."""
    shop.put(*JOB_FILES["nc"])
    shop.put(f"{PLANS}/a.xml", PLAN)
    with shop.Session() as db:
        for row in db.query(WorkplanFileArchive):
            for column in row.__table__.columns:
                if column.name != "workplan_id":
                    setattr(row, column.name, None)
        db.commit()
    assert integrity_monitor.verify_all_archives() == {"match": 0, "mismatch": 0, "unknown": 0, "no_content": 2}


def test_a_row_deleted_meanwhile_is_skipped(shop, monkeypatch):
    for name, plan in (("a.xml", PLAN), ("b.xml", OTHER)):
        shop.put(f"{PLANS}/{name}", plan)
    real, seen = integrity_monitor.verify_content, []
    def verify(content, stored):
        if not seen:
            with shop.engine.begin() as conn:
                conn.exec_driver_sql("DELETE FROM workplan_file_archive WHERE workplan_id = 2")
        seen.append(1)
        return real(content, stored)
    monkeypatch.setattr(integrity_monitor, "verify_content", verify)
    # MySQL 은 처음 읽은 순간의 모습을 끝까지 보여 주므로 지워진 행까지 센다
    assert integrity_monitor.verify_all_archives()["match"] == (1 if shop.engine.dialect.name == "sqlite" else 2)


def test_originals_are_checked_one_at_a_time(shop):
    """원문을 목록에 모으면 전부 메모리에 올라간다. 계획 · NC · 장비 XML 24개(개당 2MB)를 보는 동안 몇 개분만 쓴다."""
    size, count = 2 * 1024 * 1024, 8
    with shop.Session() as db:
        part = Part(part_name="Big", project_code="Synth", material_code="Unknown")
        db.add(part)
        db.flush()
        for i in range(count):
            data = bytes([i]) * size
            workplan = Workplan(part_code=part.part_code, program_code=f"O{i}", nc_hash=f"XML:{i}", plan_source="STEPNC_XML")
            db.add(workplan)
            db.flush()
            job = Job(workplan_id=workplan.workplan_id, source_folder=f"Synth/Big/{i}", work_id=str(i))
            db.add(job)
            db.flush()
            db.add(WorkplanFileArchive(workplan_id=workplan.workplan_id, nc_file_content=data, nc_file_sha256=sha256_bytes(data),
                                       stepnc_xml_content=data, stepnc_xml_sha256=sha256_bytes(data)))
            db.add(JobFileArchive(job_id=job.job_id, xml_file_content=data, xml_file_sha256=sha256_bytes(data)))
        db.commit()
    gc.collect()
    tracemalloc.start()
    try:
        assert integrity_monitor.verify_all_archives()["match"] == 3 * count
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    limit = 1.5 if shop.engine.dialect.name == "sqlite" else 5      # MySQL 드라이버는 한 건을 옮기며 세 벌까지 든다
    assert peak < limit * size, f"{peak / size:.1f}개분"


# ---------------------------------------------------------------------------
# 가공 구간에 적는 계획값
# ---------------------------------------------------------------------------
def plan_total(shop):
    (plan_id,) = shop.ids()
    return round(sum(s["cutting_distance"] for s in shop.steps(plan_id)), 1)


@pytest.mark.parametrize("order", [("plan", "tdms"), ("tdms", "plan")], ids="-".join)
def test_plan_and_tdms_without_an_nc(shop, order):
    """NC 가 없으면 실측 절삭 이동은 TDMS 로 계산하고, 계획의 거리는 가공 구간에 따로 적는다."""
    ingest(shop, order)
    job = shop.job()
    window = job["machining_window"]
    assert (window["plan_reference"], window["plan_cutting_distance"]) == ("stepnc_xml", plan_total(shop)) and plan_total(shop) > 0
    assert window["method"] != "nc_block" and window["nc_reference"] is None and "nc_sha256" not in window
    assert job["cutting_moving_distance"] not in (None, plan_total(shop))

    restart(shop, {JOB_FILES["tdms"][0]: at(shop.raw, JOB_FILES["tdms"][0]).read_bytes()})    # 같은 TDMS 를 계획 없이 넣었을 때
    alone = shop.job()
    assert not {"plan_reference", "plan_cutting_distance", "plan_program"} & set(alone["machining_window"])
    for name in ("cutting_moving_distance", "moving_distance", "cutting_seconds", "start_time", "end_time", "is_finish"):
        assert alone[name] == job[name] and job[name] is not None, name


def test_plan_values_stay_after_a_recalculation(shop):
    import recompute_job_summary
    ingest(shop, ("plan", "nc", "tdms"))
    window = shop.job()["machining_window"]
    assert (window["method"], window["plan_cutting_distance"]) == ("nc_block", plan_total(shop))
    with shop.Session() as db:
        _before, after = recompute_job_summary.recompute(db, db.query(Job).one())
        db.rollback()
    for key in ("plan_program", "plan_reference", "plan_cutting_distance"):
        assert after["machining_window"][key] == window[key]


def test_a_plan_with_unknown_distances_has_no_total(shop):
    """거리를 모르는 스텝이 있으면 합을 적지 않는다. 아는 것만 더하면 계획이 실제보다 짧아 보인다."""
    def unknown(root):
        for tag in ("cutting_distance", "its_toolpath"):
            remove(f"{STEP}/{tag}")(root)
    shop.put(JOB_FILES["plan"][0], synth_plan(edit=unknown))
    assert None in {s["cutting_distance"] for s in shop.steps(shop.ids()[0])}
    shop.put(*JOB_FILES["tdms"])
    shop.daemon()
    window = shop.job()["machining_window"]
    assert window["plan_reference"] == "stepnc_xml" and "plan_cutting_distance" not in window


def test_moving_to_another_plan_changes_the_plan_values(shop):
    """연결을 옮기면 예전 계획의 거리가 남지 않는다."""
    def no_distance(root):
        for element in root.iter("feed_rate"):
            element.text = "5.0"
        for tag in ("cutting_distance", "its_toolpath"):
            for step in root.findall(STEP):
                for child in step.findall(tag):
                    step.remove(child)
    ingest(shop, ("plan", "tdms"))
    assert "plan_cutting_distance" in shop.job()["machining_window"]
    shop.put(JOB_FILES["plan"][0], synth_plan(program="O5678", edit=no_distance))
    window = shop.job()["machining_window"]
    assert (window["plan_program"], window["plan_reference"]) == ("O5678", "stepnc_xml") and "plan_cutting_distance" not in window


def test_plan_values_only_for_plans(shop):
    shop.put(*JOB_FILES["nc"])
    shop.put(*JOB_FILES["plan"])
    with shop.Session() as db:
        plan = db.query(Workplan).filter_by(plan_source="STEPNC_XML").one()
        assert set(job_manager.plan_window_values(plan)) == {"plan_program", "plan_reference", "plan_cutting_distance"}
        plan.workingsteps.clear()
        assert "plan_cutting_distance" not in job_manager.plan_window_values(plan)            # 스텝이 없으면 0 이 아니라 모르는 것
        plan.plan_source = "NC"
        assert job_manager.plan_window_values(plan) == {} == job_manager.plan_window_values(None)
