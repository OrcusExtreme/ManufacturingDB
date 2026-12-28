import hashlib
import os
import re

from sqlalchemy.exc import IntegrityError, OperationalError

import job_layout
from DB.models import EnvMemo, Job, Part, Workplan

# 공정계획 XML 로 만든 Workplan 의 표시 (workplan.plan_source). NC 로 만든 Workplan 은 'NC' 다.
PLAN_SOURCE_STEPNC = "STEPNC_XML"

# 이보다 큰 NC 는 원본을 DB 에 넣지 않는다 (경로 · 해시만 적고, 파일은 원본 폴더와 보관소에 있다)
NC_BLOB_LIMIT = 15 * 1024 * 1024


def is_protected_plan(workplan):
    """공정계획 XML 로 만든 Workplan 인지. 나중에 온 NC · TDMS · 장비 XML 이 고치거나 지우면 안 되는 계획이다.

    이 판정은 여기 한 곳에만 있다. nc_hash 가 'XML:' 로 시작하는지 같은 다른 방법으로 가리지 않는다.
    """
    return workplan is not None and workplan.plan_source == PLAN_SOURCE_STEPNC


def ensure_env_memo(db, job_id):
    """Job 과 1:1 인 env_memo 행이 반드시 있게 한다 (없으면 빈 행을 만든다).

    env_memo 는 작업자·온습도·칩 형태처럼 **사람이 나중에 적어 넣는** 칸이라 수집 시점에는
    값이 없다. 그래서 예전에는 행 자체를 만들지 않았고, 화면에서 메모를 처음 저장할 때야
    생겼다. 그 결과 Job 은 있는데 env_memo 가 없는 상태가 정상이 되어, 1:1 이라는 스키마의
    약속이 실제 데이터에서는 지켜지지 않았다(조회할 때마다 LEFT JOIN 과 None 처리가 필요).

    Job 이 생기면 빈 env_memo 도 같이 만들어 관계를 항상 성립시킨다.
    이미 있으면 그대로 돌려주므로 몇 번 불러도 안전하다.
    """
    if not job_id:
        return None
    memo = db.query(EnvMemo).filter_by(job_id=job_id).first()
    if memo is None:
        memo = EnvMemo(job_id=job_id)
        db.add(memo)
        db.flush()
    return memo


def _same_part_scope(source_folder, folder_parts):
    """찾은 Job 이 요청과 같은 프로젝트·부품에 속하는지.

    source_folder 가 비어 있으면(아직 채워지기 전) 판단할 근거가 없으므로 인정하지 않는다.
    비교는 대소문자를 구분하지 않는다 — DB 콜레이션과 Windows 파일시스템이 그렇다.
    """
    if not source_folder:
        return False
    have = [p for p in str(source_folder).replace("\\", "/").strip("/").split("/") if p]
    if len(have) < 3 or len(folder_parts) < 3:
        return False
    return (have[-3].lower() == folder_parts[-3].lower()
            and have[-2].lower() == folder_parts[-2].lower())


# V3.3.5 까지의 업로드 화면이 job_id 를 받으려고 잠시 적어 둔 폴더 이름. 디스크에는 없는 폴더다.
_WAITING_FOLDER_RE = re.compile(r"NEW_\d{14}")


def find_folder_job(db, folder_id):
    """수집 폴더 '프로젝트/부품/번호' 의 Job. 없으면 None.

    폴더 번호는 job_id 가 아니다. 사람이 정하거나 예전 DB 에서 온 번호라, 같은 부품이라도 job_id 2 가 폴더 '10' 의
    Job 일 수 있다. 예전에는 폴더 '2' 의 Job 이 없으면 job_id 2 를 가져왔고, 그래서 두 폴더가 한 Job 으로 합쳐졌다
    (빈 DB 로 복원할 때 수집기가 폴더를 이름순 1 · 10 · 2 로 읽는다). 그래서 이름이 같은 Job 만 인정한다.

    번호로 찾는 것은 폴더 이름이 아직 임시인 Job 뿐이다. V3.3.5 까지의 업로드 화면이 job_id 를 폴더 번호로 쓰기로
    하고 만든 것이라, 업데이트할 때 수집을 기다리던 Job 이 있으면 여기서 제 폴더를 찾는다. flush 까지만 한다.
    """
    folder_id = str(folder_id).replace("\\", "/").strip("/")
    job = db.query(Job).filter(Job.source_folder == folder_id).first()
    if job is not None:
        return job
    parts = folder_id.split("/")
    if len(parts) < 3 or not parts[-1].isdecimal():
        return None
    job = db.query(Job).filter(Job.job_id == int(parts[-1])).first()
    if job is None or str(job.job_id) != parts[-1] or not _same_part_scope(job.source_folder, parts):
        return None             # 폴더 '02' 는 2 번이 아니다
    prefix, name = job.source_folder.rsplit("/", 1)
    if not _WAITING_FOLDER_RE.fullmatch(name):
        return None
    job.source_folder = f"{prefix}/{job.job_id}"
    db.flush()
    return job


def get_or_create_job(db, job_identifier):
    """
    주어진 job_identifier(job_id 숫자 또는 'Project/Part/폴더' 경로)의 Job 을 돌려주고, 없으면 더미 Part/Workplan 으로
    새로 만든다. 폴더 경로를 받으면 그 경로가 그대로 source_folder 가 된다 (find_folder_job 참고).
    """
    # 숫자 PK로 직접 전달된 경우
    if isinstance(job_identifier, int) or (isinstance(job_identifier, str) and job_identifier.isdigit()):
        job = db.query(Job).filter(Job.job_id == int(job_identifier)).first()
        if job:
            return job

    normalized_id = str(job_identifier).replace('\\', '/').strip('/')
    job = find_folder_job(db, normalized_id)
    if job:
        return job

    # 이미 등록된 부품이면 그때 쓴 표기로 맞춘다. 그러지 않으면 대소문자만 다른 업로드가
    # source_folder·Vault 폴더를 새 표기로 만들어 같은 부품이 두 갈래로 쌓인다.
    normalized_id = canonical_folder_id(db, normalized_id)
    folder_parts = normalized_id.split('/')

    print(f"    - [Job Manager] Job({job_identifier})이 존재하지 않아 새로 생성합니다.")
    
    # 프로젝트 명과 Part 명 파싱
    parsed_rp = "UnknownProject"
    parsed_cpn = "UnknownPart"
    
    if len(folder_parts) >= 3:
        parsed_rp = folder_parts[-3]
        parsed_cpn = folder_parts[-2]
    elif len(folder_parts) == 2:
        parsed_rp = folder_parts[0]
        parsed_cpn = folder_parts[1]
    elif len(folder_parts) == 1:
        if '_' in folder_parts[0]:
            sub_parts = folder_parts[0].split('_')
            if len(sub_parts) >= 2:
                parsed_rp = sub_parts[0]
                parsed_cpn = sub_parts[1]
        else:
            parsed_rp = folder_parts[0]

    # source_folder 는 반드시 '실제 디스크 폴더'와 같아야 한다.
    #
    # 예전에는 여기서 {Project}/{Part}/{job_id} 로 다시 만들었는데, 폴더 이름이 DB가 부여한
    # PK 와 다르면(예: 폴더는 7 인데 PK 는 9) 같은 폴더의 다음 파일이 이 Job 을 찾지 못해
    # 파일마다 Job 을 새로 만들었다. 실측에서 폴더 하나가 Job 8개로 쪼개졌다.
    # 폴더 경로를 받은 경우에는 그 값을 그대로 쓰고, 폴더를 모를 때만 PK 로 합성한다.
    if len(folder_parts) >= 3:
        return _create_job(db, parsed_rp, parsed_cpn, lambda job_id: normalized_id)
    return _create_job(db, parsed_rp, parsed_cpn, lambda job_id: f"{parsed_rp}/{parsed_cpn}/{job_id}")


def create_upload_job(db, project_code, part_name):
    """업로드 화면의 '새 Job'. 만든 Job 을 돌려준다. 파일은 job.source_folder 에 넣는다.

    폴더 번호는 job_id 와 같게 하되, 그 번호를 다른 Job 이 쓰고 있으면 비어 있는 다음 번호로 한다. 예전에는 늘 job_id 를
    써서, 같은 번호의 폴더가 이미 있으면(복원했거나 손으로 만든 폴더) 새 파일이 다른 Job 의 폴더에 섞였다.
    """
    project_code, part_name = canonical_names(db, project_code, part_name)
    prefix = f"{project_code}/{part_name}"
    for tries_left in (4, 3, 2, 1, 0):
        try:
            return _create_job(db, project_code, part_name, lambda job_id: _free_folder(db, prefix, job_id))
        except (IntegrityError, OperationalError):      # 다른 화면이 같은 번호를 먼저 저장했거나 서로 기다리다 풀렸다(deadlock)
            db.rollback()               # 만들던 것을 모두 되돌리고 번호부터 다시 고른다
            if not tries_left:
                raise


def _free_folder(db, prefix, number):
    """number 부터 세어 처음으로 비어 있는 폴더 '프로젝트/부품/번호'."""
    while _folder_in_use(db, f"{prefix}/{number}"):
        number += 1
    return f"{prefix}/{number}"


def _folder_in_use(db, folder_id):
    """그 폴더를 쓰는 Job 이 있거나, 원본 폴더나 보관소의 같은 자리에 파일이 있는지.

    DB 에 없어도 파일이 있으면 쓰지 않는다. 수집기가 꺼진 사이 들어온 폴더일 수 있고, DB 를 초기화한 뒤라면 보관소에 남은
    예전 Job 이다. 그 자리에 새 파일을 넣으면 보관본을 덮어쓰고, 나중에 복원할 때 두 Job 의 파일이 섞인다.
    """
    import vault_layout
    from vault_manager import get_abs_raw_data_path

    if db.query(Job.job_id).filter(Job.source_folder == folder_id).first():
        return True
    return any(not job_layout.is_ignored_file(os.path.join(folder, name))
               for top in (get_abs_raw_data_path(folder_id), vault_layout.job_dir_abs(folder_id))
               for folder, _dirs, names in os.walk(top) for name in names)


def _create_job(db, project_code, part_name, folder_of):
    """새 Job 을 만들고 커밋한다. folder_of 는 job_id 를 받아 그 Job 의 source_folder 를 정한다."""
    # 더미 Part 조회 및 생성 (이름으로 찾고, 키는 DB가 부여한 번호를 사용)
    dummy_part_name = part_name if part_name else "UNKNOWN_PART"
    lock_part(db, part_name=dummy_part_name)    # 임시 Workplan 이 지금 다른 Job 의 것으로 바뀌는 중일 수 있다
    part = db.query(Part).filter(Part.part_name == dummy_part_name).first()
    if not part:
        part = Part(
            part_name=dummy_part_name,
            project_code=project_code,
            material_code="Unknown"
        )
        db.add(part)
        db.flush()

    # 더미 Workplan 조회 및 생성 (부품 + 프로그램 + NC 해시 조합으로 식별)
    workplan = db.query(Workplan).filter(
        Workplan.part_code == part.part_code,
        Workplan.program_code == "Unknown",
        Workplan.nc_hash == "NOHASH",
    ).first()
    if not workplan:
        workplan = Workplan(
            part_code=part.part_code,
            program_code="Unknown",
            nc_hash="NOHASH",
        )
        db.add(workplan)
        db.flush()

    # Job 생성
    new_job = Job(
        workplan_id=workplan.workplan_id,
        work_id="UNKNOWN_WORKID",
    )
    db.add(new_job)
    db.flush() # new_job.job_id 취득
    new_job.source_folder = folder_of(new_job.job_id)
    db.flush()

    # Job 과 1:1 인 env_memo 를 같이 만든다 (아래 커밋에 함께 실린다).
    ensure_env_memo(db, new_job.job_id)

    # 여기서 커밋한다.
    #
    # flush() 는 INSERT 를 MySQL 로 보내 auto-increment 를 **확정**시키는데, InnoDB 는
    # 롤백해도 그 번호를 돌려주지 않는다. 예전에는 커밋을 호출자에게 맡겨 두어서,
    # flush 와 호출자의 commit 사이에서 조기 return 하거나 예외가 나는 모든 경로가
    # 조용히 번호를 태웠다. 그래서 폴더는 1인데 job_id 는 2가 되는 일이 생겼다.
    # Job 의 존재 자체는 다른 작업과 묶일 이유가 없으므로 여기서 확정한다.
    db.commit()

    print(f"    - [Job Manager] 신규 Job 등록 완료: PK {new_job.job_id} -> source_folder: {new_job.source_folder}")
    return new_job


def lock_part(db, part_code=None, part_name=None):
    """이 부품의 Workplan · 워킹스텝을 바꾸기 직전에 부른다. 같은 부품을 바꾸는 다른 프로세스가 끝날 때까지 기다린다.

    수집기 · TDMS 변환 · 업로드 화면은 서로 다른 프로세스인데 같은 Workplan 을 읽고 고쳐 쓴다. 겹치면 워킹스텝이 두 벌씩
    생기거나 예전 NC 의 것이 남았다. MySQL 은 트랜잭션에서 처음 읽은 순간의 모습을 끝까지 보여 주므로(REPEATABLE READ),
    먼저 커밋하고 part 행부터 잠가야 그 뒤에 읽는 값이 최신이다. **그때까지의 변경은 커밋된다.** 다음 commit 이나 rollback
    에서 풀린다. 부품이 아직 없으면 겹칠 것도 없어 잠그지 않는다 (SQLite 는 이 잠금을 무시한다).
    """
    if part_code is None and part_name:
        part_code = db.query(Part.part_code).filter(Part.part_name == part_name).scalar()
    db.commit()
    if part_code is not None:
        db.query(Part.part_code).filter(Part.part_code == part_code).with_for_update().first()


def adopt_workplan_identity(db, job, program_code=None, nc_hash=None, nc_file_path=None):
    """
    Job 이 물고 있는 Workplan 에 '진짜 신원'(program_code / nc_hash)을 반영한다.

    get_or_create_job 이 만드는 임시 Workplan 은 (program_code='Unknown', nc_hash='NOHASH')
    이고, NC 파서는 나중에 해시를, TDMS 파서는 프로그램명을 뒤늦게 알게 된다. 예전에는 그 값을
    그대로 UPDATE 했는데, 같은 부품의 같은 프로그램이 이미 등록돼 있으면
    uq_workplan_identity(part_code, program_code, nc_hash) 에 걸려 IntegrityError 가 났다.
    그러면 그 트랜잭션 전체가 rollback 되면서 같이 담겨 있던 tdms_file_path 매핑까지 날아간다.
    (실측: 2차 가공 Job 의 TDMS 경로·Parquet·가공구간이 통째로 비었다.)

    애초에 ISO 14649 기준으로 같은 NC 프로그램을 두 번 돌린 것은 'Workplan 1개 + Job 2개'다.
    그래서 충돌은 오류가 아니라 '합쳐야 한다'는 신호로 다룬다.

    여러 Job 이 함께 쓰는 Workplan 에서 NC 내용(해시)이나 프로그램이 달라진 것은 이 Job 하나이므로 이 Job 만 옮긴다. 예전에는
    함께 쓰던 Workplan 을 그 자리에서 바꿔, 나머지 Job 까지 이 Job 의 NC 와 워킹스텝을 갖게 됐다 (NC 를 기다리는 Job 은 부품마다
    임시 Workplan 하나를 함께 쓰므로, 수집기가 꺼진 동안 두 Job 을 올리기만 해도 생긴다). 프로그램 이름의 표기만 달라진 것
    ('O1234' -> 'O1234.nc')은 모든 Job 에 똑같이 해당하므로 함께 바꾼다.

    반환값: Job 이 최종적으로 참조하게 된 Workplan (없으면 None)
    """
    from DB.models import Job, Workingstep, WorkplanFileArchive
    from file_archive import get_or_create_workplan_archive
    from tdms_alignment import same_program

    workplan = job.workplan if job is not None else None
    if workplan is None:
        return None
    if is_protected_plan(workplan):
        return workplan         # 공정계획의 신원은 바뀌지 않는다. NC 첨부는 attach_job_nc 가 한다

    target_program = program_code if program_code else workplan.program_code
    target_hash = nc_hash if nc_hash else workplan.nc_hash

    if target_program == workplan.program_code and target_hash == workplan.nc_hash:
        if nc_file_path:
            arc = get_or_create_workplan_archive(db, workplan.workplan_id)
            if not arc.nc_raw_path:
                arc.nc_raw_path = nc_file_path
        return workplan

    twin = db.query(Workplan).filter(
        Workplan.part_code == workplan.part_code,
        Workplan.program_code == target_program,
        Workplan.nc_hash == target_hash,
        Workplan.workplan_id != workplan.workplan_id,
    ).first()

    differs = target_hash != workplan.nc_hash or same_program(workplan.program_code, target_program) is False
    if differs and is_shared(db, workplan.workplan_id, job):
        if twin is None:
            twin = Workplan(part_code=workplan.part_code, program_code=target_program, nc_hash=target_hash)
            db.add(twin)
        job.workplan = twin
        db.flush()
        if nc_file_path:
            arc = get_or_create_workplan_archive(db, twin.workplan_id)
            if not arc.nc_raw_path:
                arc.nc_raw_path = nc_file_path
        settle_left_workplan(db, workplan.workplan_id)
        return twin

    if twin is None:
        workplan.program_code = target_program
        workplan.nc_hash = target_hash
        if nc_file_path:
            arc = get_or_create_workplan_archive(db, workplan.workplan_id)
            if not arc.nc_raw_path:
                arc.nc_raw_path = nc_file_path
        db.flush()
        return workplan

    # 이미 같은 신원의 Workplan 이 있다 -> 임시 Workplan 을 흡수시킨다.
    stale_id = workplan.workplan_id
    print(f"    - [Job Manager] 동일 신원 Workplan {twin.workplan_id} 발견. "
          f"임시 Workplan {stale_id} 을(를) 합칩니다. ({target_program} / {target_hash})")

    # NC 경로는 workplan_file_archive 로 옮겼다. 받는 쪽이 비어 있을 때만 채운다.
    twin_arc = get_or_create_workplan_archive(db, twin.workplan_id)
    stale_arc = db.query(WorkplanFileArchive).filter_by(workplan_id=workplan.workplan_id).first()
    if not twin_arc.nc_raw_path:
        twin_arc.nc_raw_path = nc_file_path or (stale_arc.nc_raw_path if stale_arc else None)

    # Workingstep: 받는 쪽이 비어 있을 때만 옮긴다.
    # 신원이 같다는 것은 NC 내용이 같다는 뜻이라, 양쪽 다 있으면 같은 공정의 사본이다.
    if db.query(Workingstep).filter(Workingstep.workplan_id == twin.workplan_id).count() == 0:
        db.query(Workingstep).filter(Workingstep.workplan_id == stale_id).update(
            {Workingstep.workplan_id: twin.workplan_id}, synchronize_session=False)

    # NC 원본 아카이브도 받는 쪽이 비어 있을 때만 넘긴다.
    if db.query(WorkplanFileArchive).filter(
            WorkplanFileArchive.workplan_id == twin.workplan_id).first() is None:
        db.query(WorkplanFileArchive).filter(
            WorkplanFileArchive.workplan_id == stale_id).update(
            {WorkplanFileArchive.workplan_id: twin.workplan_id}, synchronize_session=False)

    # 이 Job 뿐 아니라 임시 Workplan 을 보고 있는 모든 Job 을 함께 옮긴다.
    db.query(Job).filter(Job.workplan_id == stale_id).update(
        {Job.workplan_id: twin.workplan_id}, synchronize_session=False)
    db.flush()
    db.expire(job, ['workplan_id', 'workplan'])

    db.query(Workplan).filter(Workplan.workplan_id == stale_id).delete(synchronize_session=False)
    db.flush()
    return twin


def is_shared(db, workplan_id, job=None):
    """그 Workplan 을 job 말고 다른 Job 도 쓰는지."""
    others = db.query(Job.job_id).filter(Job.workplan_id == workplan_id)
    if job is not None:
        others = others.filter(Job.job_id != job.job_id)
    return others.first() is not None


def settle_left_workplan(db, workplan_id):
    """방금 Job 하나가 떠난 Workplan 을 정리한다. 남은 Job 이 없으면 지우고, 있으면 그 Job 들의 것으로 맞춘다. flush 까지만 한다.

    NC 원본 경로가 떠난 Job 의 파일이면 남은 Job 의 같은 NC 로 바꾼다. 떠난 Job 의 파일은 내용이 이미 달라졌을 수 있다 (NC 를
    고쳐 다시 넣어서 갈라진 경우). 같은 NC 파일이 남아 있지 않으면 비워 둔다. 내용은 DB 에 있다.
    워킹스텝의 형상은 그 Workplan 을 쓰는 Job 의 공구 지정으로 가르므로(tool_specs_for_workplan) 다시 맞춘다.
    """
    from DB.models import WorkplanFileArchive
    from parsers.nc_parser import sync_workplan_nc_cutting_conditions
    from vault_manager import get_rel_raw_data_path

    if discard_orphan_workplan(db, workplan_id):
        return
    workplan = db.query(Workplan).filter(Workplan.workplan_id == workplan_id).first()
    if workplan is None or is_protected_plan(workplan):
        return
    archive = db.query(WorkplanFileArchive).filter_by(workplan_id=workplan_id).first()
    if archive is not None and archive.nc_raw_path:
        jobs = db.query(Job).filter(Job.workplan_id == workplan_id).order_by(Job.job_id).all()
        own = [get_rel_raw_data_path(path) for job in jobs for path in job_nc_files(job, in_vault=False)
               if nc_content_hash(_read(path)) == workplan.nc_hash]
        if archive.nc_raw_path not in own:
            archive.nc_raw_path = own[0] if own else None
    db.flush()
    sync_workplan_nc_cutting_conditions(db, workplan_id, commit=False)


def discard_orphan_workplan(db, workplan_id):
    """Job 이 다른 Workplan 으로 옮겨 가면서 아무도 참조하지 않게 된 임시 Workplan 을 지운다.

    TDMS 메타데이터의 ProgramName 과 XML 의 프로그램 코드가 다를 수 있다(예: DAQ 는
    'O2202.NC' 로 기록됐는데 실제 STEP-NC 기록은 'O0911.nc'). TDMS 가 XML 보다 먼저 처리되면
    임시 Workplan 이 TDMS 쪽 이름으로 굳어지고, 뒤이어 XML 파서가 Job 을 진짜 Workplan 으로
    옮기면서 그 행이 Job 없는 고아로 남았다. 계층형 마스터 화면에 가공 이력이 하나도 없는
    Workplan 이 끼어 보이는 원인이다.

    'NC 만 올려두고 아직 돌리지 않은 계획'을 지우지 않도록, 방금 Job 이 떠나서 참조 수가 0이
    된 경우에만 부른다. 다른 Job 이 아직 보고 있으면 아무것도 하지 않는다.
    """
    from DB.models import Job

    if not workplan_id:
        return False
    if db.query(Job).filter(Job.workplan_id == workplan_id).count() > 0:
        return False

    stale = db.query(Workplan).filter(Workplan.workplan_id == workplan_id).first()
    if stale is None or is_protected_plan(stale):
        return False            # 공정계획은 Job 이 하나도 없어도 정상이다 (가공 전에 넣어 둔 계획)

    print(f"    - [Job Manager] 참조가 사라진 임시 Workplan {workplan_id} "
          f"({stale.program_code} / {stale.nc_hash}) 을(를) 정리합니다.")
    db.delete(stale)   # Workingstep·NC 아카이브는 cascade 로 함께 정리된다
    db.flush()
    return True


# ---------------------------------------------------------------------------
# Job 의 기준 NC
# ---------------------------------------------------------------------------
# Job 폴더에는 NC 가 여럿일 수 있다 (프로브 매크로, 고치기 전 판, 잘못 올린 다른 프로그램). 그 가운데 이 Job 이 돌린 것으로 볼
# 하나를 '기준 NC' 라고 한다. Workplan 의 신원 · 워킹스텝 · NC 원본과 TDMS 가공 구간 판별이 모두 기준 NC 하나로 정해진다.
#
#   규칙: TDMS 에 기록된 가공 프로그램과 이름이 같은 NC.  (rank_nc_files, job_program)
#
# NC 를 읽는 곳(NC 파서 · 장비 XML 파서 · TDMS 변환)은 모두 여기 함수를 쓴다. 서로 다른 파일을 고르면 두 곳이 번갈아
# Workplan 을 바꾸거나 TDMS 를 끝없이 다시 변환한다.

# 'O1110_old.nc' · 'backup_O1110.nc' · 'O1110(OLD).nc' 는 걸리고 'Mold.nc' · 'Holder.nc' 는 안 걸린다.
_STALE_NC_NAME_RE = re.compile(r'(?<![a-z])(backup|old)(?![a-z])', re.IGNORECASE)


def is_stale_nc(path):
    """백업 · 이전 판으로 이름 지은 NC 인지. 판정은 파일 이름에서만, 단어 단위로 한다 (폴더 이름의 old 는 보지 않는다)."""
    return bool(_STALE_NC_NAME_RE.search(os.path.basename(path)))


def known_program(name):
    """임시값('Unknown')이 아닌 프로그램 이름. 모르면 None."""
    return name if name and str(name).strip().lower() != "unknown" else None


def tdms_program(job):
    """TDMS 에 기록된 이 Job 의 가공 프로그램. TDMS 를 아직 변환하지 않았거나 기록에 없으면 None."""
    window = job.machining_window if job is not None else None
    return known_program((window or {}).get("program_name"))


def job_program(job):
    """이 Job 이 돌린 프로그램 이름: TDMS 의 가공 프로그램 → Workplan 에 적힌 이름(장비 XML 이나 먼저 온 NC). 모르면 None."""
    return tdms_program(job) or (known_program(job.workplan.program_code) if job.workplan is not None else None)


def _nc_match(path, program):
    """NC 파일이 그 프로그램인지. 0 첫머리의 이름(<O1110.NC>)이 같다 · 1 파일 이름에 들어 있다 · 2 아니다."""
    from parsers.nc_parser import nc_program_name
    from tdms_alignment import same_program

    if not known_program(program):
        return 2
    try:
        with open(path, "rb") as f:
            head = f.read(4096)         # 이름은 맨 앞에만 온다
    except OSError:
        head = b""                      # 아직 복사 중이다. 파일 이름으로만 본다
    if same_program(nc_program_name(head), program):
        return 0
    word = re.escape(os.path.splitext(str(program).strip())[0])
    return 1 if re.search(rf"(?<![0-9a-z]){word}(?![0-9a-z])", os.path.basename(path), re.IGNORECASE) else 2


def rank_nc_files(paths, program=None):
    """NC 파일들을 그 프로그램의 NC 로 볼 순서로 늘어놓는다. 맨 앞이 기준 NC 다. 어느 순서로 넘겨도 결과가 같다.

    ① 첫머리의 프로그램 이름이 같은 것 ② 파일 이름에 그 프로그램이 든 것 ③ 나머지. 같은 급이면 백업이 아닌 것,
    파일 이름이 프로그램 이름 그대로인 것, 이름이 짧은 것 순이다. 프로그램을 모르면 모두 ③ 이다.
    """
    from tdms_alignment import same_program

    program = known_program(program)
    def rank(path):
        name = os.path.basename(path)
        return (_nc_match(path, program), is_stale_nc(path), same_program(name, program) is not True, len(name), name.lower())
    return sorted(paths, key=rank) if len(paths) > 1 else list(paths)


def job_nc_files(job, program=None, in_vault=True, folder=None):
    """그 Job 폴더에 있는 NC 파일 경로들. 기준 NC 가 맨 앞이다 (rank_nc_files).

    in_vault: 원본 폴더에 NC 가 없거나, 다른 프로그램의 NC 나 백업뿐이면 보관소의 Job 폴더를 본다. 원본에서 기준 NC 만
    지워졌다고 남은 프로브 매크로나 이전 판으로 바꾸지 않는다.
    folder: 원본 Job 폴더를 이미 알 때 (장비 XML 파서). 처음 보는 폴더라 Job 이 아직 없어도(None) 그 폴더에서 고른다.
    """
    import vault_layout
    from vault_manager import get_abs_raw_data_path

    source = job.source_folder if job is not None else None
    if folder is None and not source:
        return []
    def look(folder):
        return rank_nc_files(job_layout.find_files(folder, job_layout.NC_DIR, (".nc",)), program)

    found = look(folder or get_abs_raw_data_path(source))
    other = not found or _nc_match(found[0], program) == 2
    if in_vault and source and (other or is_stale_nc(found[0])):
        kept = look(vault_layout.job_dir_abs(source))
        if kept and (not found or (_nc_match(kept[0], program) < 2 and (other or not is_stale_nc(kept[0])))):
            return kept
    return found


def is_nc_of_job(job, archive):
    """Workplan 에 저장된 NC 가 이 Job 의 것인지.

    NC 로 만든 Workplan 은 NC 의 내용이 곧 신원이라 늘 그렇다. 공정계획은 여러 Job 이 함께 쓰고 저장된 NC 는 그중 한
    Job 의 것이다. 다른 Job 의 NC 를 넣으면 다시 수집할 때 그 Job 의 가공 구간이 엉뚱한 NC 로 판별된다.
    """
    if not is_protected_plan(job.workplan):
        return True
    used = (job.machining_window or {}).get("nc_sha256")
    if used:
        return used == archive.nc_file_sha256
    return (archive.nc_raw_path or "").lower().startswith(f"{job.source_folder}/".lower())


def job_nc_content(db, job):
    """이 Job 의 기준 NC 내용: 자기 폴더(원본 · 보관소) -> DB 에 저장된 NC (이 Job 의 것일 때만). 없으면 None."""
    from DB.models import WorkplanFileArchive

    for path in job_nc_files(job, job_program(job))[:1]:
        return _read(path)
    archive = db.query(WorkplanFileArchive).filter_by(workplan_id=job.workplan_id).first()
    return archive.nc_file_content if archive is not None and is_nc_of_job(job, archive) else None


def nc_rel_path(path):
    """NC 경로 칸에 적는 RAW_DATA_ROOT 기준 상대경로. 보관소는 원본 폴더와 같은 자리에 같은 이름으로 두므로, 보관소의 NC 도
    원본의 자리로 적는다."""
    from vault_manager import VAULT_ROOT, get_rel_raw_data_path, is_inside_vault
    return os.path.relpath(path, VAULT_ROOT).replace("\\", "/") if is_inside_vault(path) else get_rel_raw_data_path(path)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def nc_content_hash(content):
    """workplan.nc_hash 에 적는 값: NC 내용의 MD5 앞 8자리. 이름이 같고 내용이 다른 NC 를 가린다."""
    return hashlib.md5(content).hexdigest()[:8]


def store_nc(archive, path, content):
    """NC 원본(자리 · 내용 · 해시)을 Workplan 의 아카이브에 적는다. 큰 파일은 내용을 빼고 적는다 (보관소에 있다)."""
    from integrity import sha256_bytes

    archive.nc_raw_path = nc_rel_path(path)
    archive.nc_file_sha256 = sha256_bytes(content)
    archive.nc_file_content = content if len(content) <= NC_BLOB_LIMIT else None
    if archive.nc_file_content is None:
        print("    - [알림] NC 파일이 15MB를 초과하여 DB 내부 저장을 생략합니다.")


def link_job_nc(db, job, arrived=None):
    """이 Job 의 기준 NC 로 Workplan 의 신원(프로그램 · 해시)과 NC 원본을 맞춘다. (기준 NC 경로, NC 가 바뀌었는지).

    예전에는 해시를 처음 한 번만 채우고 뒤에 온 NC 의 내용을 비교하지 않았다. 그래서 이름이 같고 내용이 다른 NC 가 같은
    Workplan 에 덮어써져, 그 Workplan 을 함께 쓰던 다른 Job 까지 이 NC 와 워킹스텝을 갖게 됐다. 지금은 내용이 다르면
    adopt_workplan_identity 가 이 Job 만 갈라 놓는다 (혼자 쓰던 Workplan 이면 그 자리에서 고친다).

    arrived 는 지금 들어온 NC 파일이다. 기준 NC 는 폴더 전체에서 고르므로 그 파일이 아닐 수 있다.
    공정계획에 연결된 Job(attach_job_nc 가 한다)이나 NC 가 없는 Job 이면 (None, False). flush 까지만 한다.
    """
    from file_archive import get_or_create_workplan_archive
    from parsers.nc_parser import nc_program_name

    if job.workplan is None or is_protected_plan(job.workplan):
        return None, False
    files = job_nc_files(job, job_program(job)) or ([arrived] if arrived else [])
    if not files:
        return None, False
    path, content = files[0], _read(files[0])
    _mention_other_versions(files, content, job_program(job))
    program = None
    if not known_program(job.workplan.program_code):
        # 프로그램을 아직 모르면 NC 첫머리의 이름(<O1110.NC>)을 임시로 쓴다. 최종 근거는 TDMS 의 CNC-ProgramName 이다
        # (tdms_visualizer 가 맞춘다). 파일 이름은 장비가 붙인 이름이 50자를 넘을 수 있어 첫머리에 없을 때만 쓴다.
        program = (nc_program_name(content) or os.path.splitext(os.path.basename(path))[0])[:50]
    workplan = adopt_workplan_identity(db, job, program_code=program, nc_hash=nc_content_hash(content),
                                       nc_file_path=nc_rel_path(path))

    archive = get_or_create_workplan_archive(db, workplan.workplan_id)
    before = archive.nc_file_sha256
    store_nc(archive, path, content)
    db.flush()
    return path, archive.nc_file_sha256 != before


def _mention_other_versions(files, content, program):
    """기준 NC 와 프로그램 이름이 같은데 내용이 다른 NC 가 폴더에 더 있으면 알린다. 이름만으로는 어느 쪽을 돌렸는지 모른다."""
    if len(files) < 2 or _nc_match(files[0], program) == 2:
        return
    others = [os.path.basename(p) for p in files[1:]
              if _nc_match(p, program) == _nc_match(files[0], program) and not is_stale_nc(p) and _read(p) != content]
    if others:
        print(f"    - [확인 필요] 프로그램 이름이 같고 내용이 다른 NC 가 이 Job 폴더에 더 있습니다: {', '.join(others)}. "
              f"{os.path.basename(files[0])} 를 기준으로 씁니다.")


# ---------------------------------------------------------------------------
# 공정계획(STEP-NC XML)과 Job
# ---------------------------------------------------------------------------
def attach_job_nc(db, job):
    """공정계획에 연결된 Job 의 NC 를 그 계획의 아카이브에 붙인다. 붙였으면 True.

    비어 있을 때만 붙인다. 한 계획을 여러 Job 이 함께 쓰므로, 뒤에 온 Job 의 NC 가 먼저 붙은 NC 를 바꾸면 안 된다
    (각 Job 의 TDMS 정렬은 자기 폴더의 NC 를 쓴다 — tdms_visualizer.find_nc_source). flush 까지만 한다.
    """
    from file_archive import get_or_create_workplan_archive
    from integrity import sha256_bytes
    from vault_manager import rel_under_raw_data

    if not is_protected_plan(job.workplan):
        return False
    path = next(iter(job_nc_files(job, job.workplan.program_code)), None)
    if path is None or rel_under_raw_data(path) is None:
        return False            # 원본 폴더에 없는 NC 는 경로를 적을 수 없다
    content = _read(path)
    sha256 = sha256_bytes(content)
    archive = get_or_create_workplan_archive(db, job.workplan_id)
    if archive.nc_file_content or archive.nc_raw_path:
        if archive.nc_file_sha256 and archive.nc_file_sha256 != sha256:
            print(f"    - [확인 필요] 공정계획 Workplan {job.workplan_id} 에 붙은 NC({archive.nc_raw_path})와 이 Job 의 "
                  f"NC({os.path.basename(path)})가 다릅니다. 계획의 NC 는 그대로 두고, 이 Job 의 TDMS 는 자기 NC 로 맞춥니다.")
        return False
    store_nc(archive, path, content)
    db.flush()
    return True


def bind_job_to_stepnc_plan(db, job, workplan):
    """Job 을 공정계획에 연결한다. 연결을 바꿨으면 True, 이미 그 계획이면 아무것도 하지 않고 False.

    Job 과 공정계획을 잇는 유일한 함수다. 근거는 그 Job 폴더 XML/ 에 있는 계획 파일이고, 그 파일을 읽은
    stepnc_xml_parser.load_plan 만 부른다. 파일 없이 DB 에서만 이으면 보관소에서 복원했을 때 연결이 사라진다.

    NC · TDMS · 장비 XML 이 먼저 처리된 Job 이어도, 계획이 먼저 온 경우와 같은 상태로 만든다: 떠난 Workplan 은
    기존 규칙대로 정리하고, 폴더에 있는 NC 를 계획에 붙이고, 이미 판별한 가공 구간에 계획과의 비교를 더한다.
    flush 까지만 하고 커밋은 부른 쪽이 한다.
    """
    if job.workplan_id == workplan.workplan_id:
        return False
    previous = job.workplan
    previous_id = job.workplan_id
    job.workplan_id = workplan.workplan_id
    db.flush()
    # 옛 Workplan 객체가 이 Job 을 자기 목록에 든 채로 지워지면 Job 까지 함께 지워진다 (jobs 관계가 delete-orphan)
    db.expire(job, ["workplan"])
    db.expire(workplan, ["jobs"])
    if previous is not None:
        db.expire(previous, ["jobs"])
    settle_left_workplan(db, previous_id)
    attach_job_nc(db, job)
    if job.machining_window:
        from tdms_alignment import window_with_plan
        files = job_nc_files(job, workplan.program_code)
        job.machining_window = window_with_plan(job.machining_window, nc_sha256=_file_sha256(files[0]) if files else None,
                                                **plan_window_values(workplan))
    db.flush()
    print(f"    - [Job Manager] Job {job.job_id} 을(를) 공정계획 Workplan {workplan.workplan_id} "
          f"({workplan.program_code}) 에 연결했습니다.")
    return True


def plan_window_values(workplan):
    """가공 구간(job.machining_window)에 적는 공정계획의 값. 공정계획이 아니면 빈 dict.

    계획 절삭 거리는 실측 칸(job.cutting_moving_distance)에 넣지 않는다. 한 칸에 실측과 계획이 Job 마다 다르게 들어가면
    둘을 비교할 수 없다. 거리를 모르는 스텝이 있으면 합을 적지 않는다. 아는 것만 더하면 계획이 실제보다 짧아 보인다.
    """
    if not is_protected_plan(workplan):
        return {}
    values = {"plan_program": workplan.program_code, "plan_reference": "stepnc_xml"}
    distances = [step.cutting_distance for step in workplan.workingsteps]
    if distances and None not in distances:
        values["plan_cutting_distance"] = round(sum(distances), 1)
    return values


def _file_sha256(path):
    from integrity import sha256_bytes
    return sha256_bytes(_read(path))


def count_stepnc_plans(db, part):
    """부품의 공정계획 Workplan 수. 소재 크기를 바꿔도 다시 나누지 않는 계획이 몇 개인지 알릴 때 쓴다."""
    return (db.query(Workplan).filter(Workplan.part_code == part.part_code,
                                      Workplan.plan_source == PLAN_SOURCE_STEPNC).count())


def canonical_names(db, project_code, part_name):
    """들어온 프로젝트/부품 표기를 DB 에 이미 등록된 표기로 맞춰 돌려준다.

    Windows 파일시스템과 MySQL 기본 콜레이션은 둘 다 대소문자를 구분하지 않는다. 그래서
    같은 부품을 'DB_Test' 로도 'DB_TEST' 로도 넣을 수 있고, 조회는 어느 쪽으로도 같은 행을
    찾아 준다(중복 Part 는 생기지 않는다). 문제는 Vault 폴더 이름을 'DB 에 저장된 이름'이
    아니라 '이번에 들어온 이름'으로 만들고 있었다는 점이다. 그래서 업로드할 때마다 표기가
    다른 폴더가 따로 쌓였다. 실측에서 jobs/Alchemist 아래에 DB_TEST 와 TEST 가, cad_models
    아래에 Part_DB_TEST 와 Part_TEST 가 각각 남았다.

    Windows 에서는 대소문자가 달라도 열리니 당장은 티가 안 나지만, 보관소를 리눅스/NAS 로
    옮기거나 다른 PC 에서 복원하면 대소문자를 구분하는 파일시스템에서 경로가 통째로 어긋난다.
    그래서 '먼저 등록된 표기'를 기준으로 못박아 더 이상 흔들리지 않게 한다.
    """
    from DB.models import Part

    if not part_name:
        return project_code, part_name

    row = db.query(Part).filter(Part.part_name == part_name).first()
    if row is None:
        return project_code, part_name

    canon_part = row.part_name or part_name
    canon_proj = project_code
    if row.project_code and project_code and row.project_code.lower() == project_code.lower():
        canon_proj = row.project_code

    if canon_part != part_name or canon_proj != project_code:
        print(f"    - [표기 통일] '{project_code}/{part_name}' -> 이미 등록된 표기 "
              f"'{canon_proj}/{canon_part}' 를 사용합니다.")
    return canon_proj, canon_part


# ---------------------------------------------------------------------------
# 부품 소재
# ---------------------------------------------------------------------------
# 소재는 예전에 장비 XML 의 MaterialCode 에서만 채웠다. TDMS·NC 에는 소재 정보가 없으므로 이제
# 업로드 화면에서 사람이 정한다. 부품(part)마다 하나라 같은 부품의 모든 Job 에 공통이다.
# 부품을 처음 만들 때 넣는 'Unknown' 은 '아직 모름' 을 뜻하는 자리표시자다.
UNKNOWN_MATERIAL = "Unknown"
MATERIAL_MAX_LENGTH = 50      # part.material_code VARCHAR(50)


def material_is_known(value):
    """소재 값이 실제 소재인지 ('Unknown' · 빈 값 · None · NaN 은 모름)."""
    if value is None or value != value:      # value != value 는 NaN (화면의 DataFrame 값)
        return False
    text = str(value).strip()
    return bool(text) and text.lower() != UNKNOWN_MATERIAL.lower()


def canonical_material(db, value):
    """입력한 소재를 이미 쓰고 있는 표기로 맞춘다 ('al6061' -> 'AL6061'). 모름이면 None.

    MySQL 기본 콜레이션은 대소문자를 구분하지 않아 'AL6061' 과 'al6061' 이 섞이면 검색으로는 같은데
    화면·내보내기에는 두 가지로 보인다. 부품 이름과 같은 이유로 먼저 쓰인 표기를 따른다.
    """
    text = " ".join(str(value or "").split())[:MATERIAL_MAX_LENGTH]
    if not material_is_known(text):
        return None
    for (existing,) in db.query(Part.material_code).filter(Part.material_code.isnot(None)).distinct():
        if existing and existing.lower() == text.lower():
            return existing
    return text


def set_part_material(db, project_code, part_name, material):
    """부품의 소재를 정한다. (Part, 바뀌었는지). 소재가 모름이면 (None, False) 로 아무것도 하지 않는다.

    부품이 아직 없으면(CAD 만 올리는 새 부품) 만든다 — 나중에 들어오는 CAD·Job 이 이름으로 찾아 쓴다.
    커밋은 부른 쪽이 한다.
    """
    material = canonical_material(db, material)
    if material is None or not part_name:
        return None, False
    project_code, part_name = canonical_names(db, project_code, part_name)
    part = db.query(Part).filter(Part.part_name == part_name).first()
    if part is None:
        part = Part(part_name=part_name, project_code=project_code, material_code=material)
        db.add(part)
        db.flush()
        return part, True
    if part.material_code == material:
        return part, False
    part.material_code = material
    db.flush()
    return part, True


STOCK_ORIGINS = ("corner", "center")


def normalize_stock(x, y, z, origin="corner"):
    """소재(블록) 크기 입력 -> (x, y, z, origin). 세 값이 모두 0 보다 커야 하고, 아니면 None (모름)."""
    try:
        values = [float(v) for v in (x, y, z)]
    except (TypeError, ValueError):
        return None
    if not all(v > 0 and v == v for v in values):
        return None
    origin = str(origin or "corner").strip().lower()
    return (*[round(v, 3) for v in values], origin if origin in STOCK_ORIGINS else "corner")


def part_stock(part):
    """Part 의 소재 (x, y, z, origin). 크기를 모르면 None."""
    if part is None:
        return None
    return normalize_stock(part.stock_x, part.stock_y, part.stock_z, part.stock_origin)


def set_part_stock(db, project_code, part_name, x, y, z, origin="corner"):
    """부품의 소재(블록) 크기를 정한다. (Part, 바뀌었는지). 크기가 올바르지 않으면 (None, False).

    워킹스텝의 가공 형상 분류(slot · step · planar_face …)는 이 값으로 형상 둘레가 벽인지 소재 끝까지 뚫렸는지를
    보고 정한다 (parsers/nc_geometry.py). 이미 들어간 워킹스텝에 반영하려면 resync_part_workingsteps 를 부른다.
    부품이 아직 없으면 만든다 (set_part_material 과 같이). 커밋은 부른 쪽이 한다.
    """
    stock = normalize_stock(x, y, z, origin)
    if stock is None or not part_name:
        return None, False
    project_code, part_name = canonical_names(db, project_code, part_name)
    part = db.query(Part).filter(Part.part_name == part_name).first()
    if part is None:
        part = Part(part_name=part_name, project_code=project_code, material_code=UNKNOWN_MATERIAL)
        db.add(part)
    elif part_stock(part) == stock:
        return part, False
    part.stock_x, part.stock_y, part.stock_z, part.stock_origin = stock
    db.flush()
    return part, True


def resync_part_workingsteps(db, part):
    """부품의 모든 Workplan 워킹스텝을 NC 로 다시 판단한다 (소재 크기를 바꾼 뒤). 다시 맞춘 Workplan 수.

    NC 원본이 없는 Workplan 과 공정계획 XML 로 만든 Workplan(수는 count_stepnc_plans)은 그대로 둔다. flush 까지만
    하고 커밋은 부른 쪽이 한다.
    """
    from DB.models import Workplan
    from parsers.nc_parser import sync_workplan_nc_cutting_conditions

    done = 0
    for (workplan_id,) in db.query(Workplan.workplan_id).filter(Workplan.part_code == part.part_code):
        if sync_workplan_nc_cutting_conditions(db, workplan_id, commit=False):
            done += 1
    return done


def canonical_folder_id(db, folder_id):
    """'{프로젝트}/{부품}/{차수}' 식별자를 DB 에 등록된 표기로 맞춘다."""
    if not folder_id:
        return folder_id
    parts = str(folder_id).replace(chr(92), '/').strip('/').split('/')
    if len(parts) < 3:
        return folder_id
    proj, part_name, tail = parts[-3], parts[-2], parts[-1]
    proj, part_name = canonical_names(db, proj, part_name)
    return f"{proj}/{part_name}/{tail}"
