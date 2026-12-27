"""수집 폴더와 Job 의 짝(job_manager.find_folder_job · create_upload_job), Job 과 그 NC 의 짝(link_job_nc)을 실제 MySQL 로 검증한다.

실제 DB 는 **읽기만** 한다. 같은 서버에 시험용 스키마(orcus_stepnc_selftest_<번호>)를 만들었다가 지운다. 감시 폴더와
보관소는 임시 폴더로 바꿔 쓴다 (verify_stepnc_plan.py 와 같은 틀이다).

    python backend/tests/verify_job_folders.py          # 전부 (5분쯤)
    python backend/tests/verify_job_folders.py 1/4      # 여러 창에서 나눠 돌릴 때 (1~3번은 1/n 에서 한다)

검사 항목
  1. 여러 화면이 동시에 새 Job 을 만들어도 폴더가 겹치지 않고, 만들다 만 Job 이 남지 않는다
  2. 표기만 다른 폴더(MySQL 은 대소문자를 가리지 않는다)는 같은 Job 이다
  3. NC · 장비 XML · TDMS 변환 · 공정계획 · 소재 크기 · 새 Job: 같은 부품을 바꾸는 일은 한 번에 하나씩 한다
  4. 수집기가 NC 를 넣는 동안 TDMS 변환과 화면의 저장(소재 크기 · 새 Job)이 함께 돌아도, NC 와 워킹스텝이 섞이지 않고 DB 오류도 없다 (열두 번)
  5. test_job_folders.py · test_job_nc.py 의 시험 전부를 인메모리 SQLite 대신 MySQL 로 돌린다
  6. 실제 DB 가 시작 때와 같다
"""
import contextlib
import io
import itertools
import os
import random
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

tests_dir = os.path.dirname(os.path.abspath(__file__))
for path in (tests_dir, os.path.join(os.path.dirname(os.path.dirname(tests_dir)), "frontend")):
    if path not in sys.path:
        sys.path.append(path)

import test_job_nc as nc_cases
import verify_stepnc_plan as mysql          # 시험용 스키마와, 시험에 MySQL 을 붙이는 도구
import pytest
from sqlalchemy import text

import job_manager
import parsers.nc_parser as nc_parser
import tdms_visualizer as tv
from DB.models import EnvMemo, Job, JobFileArchive, Part, Workingstep, Workplan
from file_archive import get_or_create_job_archive

check = mysql.check


def uploads_at_once():
    with tempfile.TemporaryDirectory(prefix="jobfolders_selftest_") as work, pytest.MonkeyPatch.context() as monkeypatch:
        shop = mysql.cases.make_shop(Path(work), monkeypatch)

        def upload(_):
            with shop.Session() as db:
                job = job_manager.create_upload_job(db, "Synth", "Part")
                return job.job_id, job.source_folder

        print("\n[1] 동시에 새 Job 만들기")
        for round_ in range(5):
            mysql.empty_database()
            with shop.Session() as db:      # 폴더 2 · 3 의 Job 이 이미 있다 (job_id 는 1 · 2). 부품이 없을 때도 본다
                for number in (2, 3) if round_ else ():
                    job_manager.get_or_create_job(db, f"Synth/Part/{number}")
            with ThreadPoolExecutor(4) as pool:
                made = list(pool.map(upload, range(4)))
            with shop.Session() as db:
                jobs = dict(db.query(Job.job_id, Job.source_folder).all())
                rows = [db.query(model).count() for model in (Part, Workplan, EnvMemo)]
            old = 2 if round_ else 0
            check(f"{round_ + 1}번째: {sorted(folder.rsplit('/', 1)[1] for _, folder in made)}",
                  len({folder for _, folder in made}) == 4 and len(jobs) == 4 + old and dict(made).items() <= jobs.items()
                  and rows == [1, 1, 4 + old], f"{jobs} {rows}")

        print("\n[2] 대소문자만 다른 폴더")
        mysql.empty_database()
        with shop.Session() as db:
            first = job_manager.get_or_create_job(db, "Synth/Part/7").job_id
            check("같은 Job", job_manager.get_or_create_job(db, "synth/PART/7").job_id == first)
            check("업로드 화면도 등록된 표기를 쓴다", job_manager.create_upload_job(db, "synth", "PART").source_folder == "Synth/Part/2")
            job_manager.get_or_create_job(db, "Synth/Part/NEW_20261112120000")
            check("수집을 기다리던 Job 도 등록된 표기로 잇는다",
                  job_manager.get_or_create_job(db, "synth/PART/3").source_folder == "Synth/Part/3")


def one_part_at_a_time():
    """같은 부품을 바꾸는 일은 한 번에 하나다 (job_manager.lock_part). 부품을 잠가 두고, 바꾸는 길마다 기다리는지 본다.
    잠근 쪽은 그동안 워킹스텝을 지우고 새로 만든다. 기다린 쪽이 잠금 전에 읽은 것으로 이어 하면 없는 행을 고치다 실패한다."""
    print("\n[3] 같은 부품은 한 번에 하나씩 바꾼다")
    from components.data_upload import _save_part_stock
    with tempfile.TemporaryDirectory(prefix="jobfolders_selftest_") as work, pytest.MonkeyPatch.context() as monkeypatch:
        shop = mysql.cases.make_shop(Path(work), monkeypatch)
        shop.recordings = RECORDINGS
        sizes = itertools.cycle((100, 300))            # 소재 끝까지 깎았는지가 달라져 워킹스텝의 형상이 바뀐다

        def convert():
            with shop.Session() as db:
                tv.process_tdms_file(db.query(Job).filter(Job.source_folder == "Synth/Part/1").one(), db)

        def new_job():
            with shop.Session() as db:
                job_manager.create_upload_job(db, "Synth", "Part")

        def steps(db):
            workplan_id = db.query(Job.workplan_id).filter(Job.source_folder == "Synth/Part/1").scalar()
            return workplan_id, db.query(Workingstep).filter(Workingstep.workplan_id == workplan_id)

        nc_cases.put_tdms(shop, 1)
        for label, change in (("NC", lambda: nc_cases.put_nc(shop, 1, nc_cases.A)), ("장비 XML", lambda: nc_cases.put_xml(shop, 1)),
                              ("TDMS 변환", convert), ("공정계획", lambda: shop.put("Synth/Part/STEPNC_Plans/plan.xml", mysql.cases.synth_plan())),
                              ("소재 크기", lambda: _save_part_stock("Synth", "Part", (next(sizes), 100, 30, "corner"))), ("새 Job", new_job)):
            change()                                    # 처음 넣을 때는 새 행을 만드느라 잠금이 없어도 기다린다. 두 번째를 본다
            started = time.time()
            change()
            usual = time.time() - started
            with shop.Session() as holder, ThreadPoolExecutor(1) as pool:
                job_manager.lock_part(holder, part_name="Part")
                working = pool.submit(change)
                waited = not wait([working], max(1.0, usual * 4)).done
                workplan_id, rows = steps(holder)
                rows.delete()
                nc_parser.sync_workplan_nc_cutting_conditions(holder, workplan_id, commit=False)
                holder.commit()
                error = working.exception(30)
                holder.rollback()
                count = steps(holder)[1].count()
            check(f"{label}: 기다렸다가 이어서 한다 (평소 {usual:.2f}초)", waited and error is None and count == 1,
                  f"기다림 {waited}, 워킹스텝 {count}개, {error}"[:300])


def nc_while_converting(rounds):
    """수집기(NC · 장비 XML) · 변환 서비스(가공 프로그램으로 Workplan 을 맞춘다) · 화면(소재 크기를 고쳐 워킹스텝을 다시 만든다, 새 Job)은
    서로 다른 프로세스라 같은 Workplan 을 동시에 바꾼다. 결과가 맞아도 도중에 DB 오류가 났으면 실패다."""
    print("\n[4] TDMS 를 변환하는 동안 NC 가 도착하고 화면에서도 저장한다")
    for round_ in rounds:
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            problem = all_at_once(random.Random(round_))
        broken = [line.strip()[:200] for line in said.getvalue().splitlines() if "오류" in line or "에러" in line]
        check(f"{round_ + 1}번째: 네 Job 이 모두 자기 NC · 워킹스텝이고 DB 오류가 없음", problem is None and not broken, problem or broken)


def all_at_once(chance):
    """네 Job 의 NC(둘은 장비 XML 도)를 무작위 순서로 넣는 동안 변환과 화면을 함께 돌린다. 어긋난 것, 없으면 None."""
    with tempfile.TemporaryDirectory(prefix="jobfolders_selftest_") as work, pytest.MonkeyPatch.context() as monkeypatch:
        shop = mysql.cases.make_shop(Path(work), monkeypatch)
        shop.recordings = RECORDINGS
        owned = {1: nc_cases.A, 2: nc_cases.B, 3: nc_cases.A, 4: nc_cases.C}
        for number in owned:
            nc_cases.put_tdms(shop, number)
        stop, waiting = threading.Event(), []

        def convert():
            while not stop.is_set():
                with shop.Session() as db:
                    for job in db.query(Job).join(JobFileArchive).filter(JobFileArchive.tdms_raw_path.isnot(None)).all():
                        if not tv._needs_processing(job):
                            continue
                        parquet, _ = tv.process_tdms_file(job, db)
                        if parquet is None:
                            db.rollback()       # 변환 서비스는 1분 뒤에 다시 한다
                            break
                        get_or_create_job_archive(db, job.job_id).tdms_parquet_raw_path = parquet
                        db.commit()

        def use_the_screen():
            """소재 크기를 고치고, 파일이 아직 없는 새 Job 도 만든다."""
            for size in itertools.count(100):
                if stop.wait(0.05):
                    return
                with shop.Session() as db:
                    try:
                        if len(waiting) < 6:
                            waiting.append(job_manager.create_upload_job(db, "Synth", "Part").job_id)
                        job_manager.lock_part(db, part_name="Part")     # 업로드 화면의 _save_part_stock 과 같은 순서
                        part, _ = job_manager.set_part_stock(db, "Synth", "Part", size, 100, 30)
                        job_manager.resync_part_workingsteps(db, part)
                        db.commit()
                    except Exception as error:      # noqa: BLE001
                        print(f"[오류] 화면: {error}")

        services = [threading.Thread(target=target) for target in (convert, use_the_screen)]
        for service in services:
            service.start()
        for number in chance.sample(sorted(owned), 4):
            time.sleep(chance.random() * 0.6)
            if number in (2, 3):
                nc_cases.put_xml(shop, number)
            nc_cases.put_nc(shop, number, nc_cases.PROBE, "A.nc")
            nc_cases.put_nc(shop, number, owned[number])
        stop.set()
        for service in services:
            service.join()
        shop.daemon()
        with shop.Session() as db:
            for job in db.query(Job).filter(Job.job_id.in_(waiting)):
                if (job.workplan.program_code, job.workplan.nc_hash) != ("Unknown", "NOHASH"):
                    return f"파일이 없는 새 Job {job.job_id} 에 다른 Job 의 NC 가 붙었다: {job.workplan.program_code} {job.workplan.nc_hash}"
                previous = job.workplan_id
                db.delete(job)
                db.flush()
                job_manager.discard_orphan_workplan(db, previous)
            db.commit()
        try:
            nc_cases.check(shop, owned, converted=owned)
        except AssertionError:
            return traceback.format_exc().splitlines()[-1] + f" {nc_cases.look(shop)}"[:600]


def recordings():
    with tempfile.TemporaryDirectory(prefix="jobfolders_selftest_") as work:
        path = os.path.join(work, "a.tdms")
        nc_cases.write_tdms(path, nc_cases.build_rows()[0])
        return {"O1234.nc": Path(path).read_bytes()}


RECORDINGS = recordings()


def main(part=1, parts=1):
    live_before = mysql.snapshot(mysql.live_engine)
    print(f"실제 DB '{mysql.LIVE_DB}': Job {len(live_before['job'])}개 (읽기만)")
    with mysql.live_engine.connect() as conn:
        conn.execute(text(f"CREATE DATABASE `{mysql.SCRATCH}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
    try:
        mysql.Base.metadata.create_all(mysql.scratch)
        mysql.cases.Shop = mysql.MySqlShop
        if part == 1:
            uploads_at_once()
            one_part_at_a_time()
        nc_while_converting(range(part - 1, 12, parts))
        print(f"\n[5] 시험을 MySQL 로 ({part}/{parts})")
        code = pytest.main(["-p", "no:cacheprovider", "-q", "--tb=short", "--show-capture=no", "-W", "ignore",
                            *(os.path.join(tests_dir, f"test_job_{name}.py") for name in ("folders", "nc"))], plugins=[mysql.OnMySql(part, parts)])
        check("시험이 모두 통과", code == 0)
    finally:
        mysql.scratch.dispose()
        with mysql.live_engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{mysql.SCRATCH}`"))

    print("\n[6] 실제 DB")
    check(f"'{mysql.LIVE_DB}' 의 부품 · 공구 · 계획 · Job 이 시작 때와 같음", mysql.snapshot(mysql.live_engine) == live_before)
    print()
    if mysql.failures:
        print(f"실패 {len(mysql.failures)}건: {mysql.failures}")
        return 1
    print("모두 통과 — 시험용 스키마는 지웠습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main(*(int(n) for n in sys.argv[1].split("/"))) if len(sys.argv) > 1 else main())
