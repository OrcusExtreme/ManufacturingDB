import os
from sqlalchemy import text
import job_layout
from DB.database import SessionLocal
# 공구 마스터(tool 테이블)는 공구 마스터 엑셀 업로드(tool_inserter.py)만이 생성/수정/삭제한다.
# XML 파서가 실수로 공구 행을 만들거나 바꾸지 못하도록 Tool 모델 자체를 import하지 않는다.
from DB.models import Part, Workplan, Workingstep, Job, WorkplanFileArchive, JobFileArchive
from vault_manager import archive_file, get_rel_raw_data_path
from file_archive import get_or_create_workplan_archive
from integrity import sha256_bytes
from tool_codes import format_tool_code, index_by_number, tool_number_from_label
from job_manager import (NC_BLOB_LIMIT, UNKNOWN_MATERIAL, canonical_material, ensure_env_memo, find_folder_job,
                         is_protected_plan, is_shared, is_stale_nc, lock_part, material_is_known, nc_content_hash,
                         rank_nc_files, settle_left_workplan, tdms_program)
from parsers.stepnc_xml_parser import (STEPNC_FOREIGN, STEPNC_PLAN, TOOL_MASTER, StepNcPlanError, detect_xml_kind,
                                       parse_stepnc_xml, read_plan)
from xml_safe import read_machine_xml


def safe_float(val, default=0.0):
    try:
        return float(val) if val else default
    except (ValueError, TypeError):
        return default

def safe_int(val, default=0):
    try:
        return int(val) if val else default
    except (ValueError, TypeError):
        return default

def _upsert_workplan(db, part_code, program_code, nc_hash, nc_file_path, nc_binary_data, job=None):
    """(부품, 프로그램, NC 해시) 의 Workplan 을 찾거나 만든다. (Workplan, 새로 만들었는지).

    이름만 같고 내용이 다른 NC 파일은 해시로 구분한다. job 은 이 XML 의 Job 이다 (처음 보는 폴더면 None).
    """
    workplan = db.query(Workplan).filter(
        Workplan.part_code == part_code,
        Workplan.program_code == program_code,
        Workplan.nc_hash == nc_hash,
    ).first()

    if not workplan and nc_hash != "NOHASH":
        # NC 파일이 XML 보다 늦게 도착하면 해시를 모르는 채로("NOHASH") Workplan 이 먼저 만들어진다.
        # 그 상태에서 NC 가 들어와 해시를 알게 됐다고 새 Workplan 을 만들면, 앞서 만든 행과
        # 거기 달린 Workingstep 이 아무 Job 도 참조하지 않는 고아로 남는다.
        # 같은 부품·프로그램의 NOHASH 행이 있으면 새로 만들지 말고 그 행의 해시를 채워 재사용한다.
        # 다른 Job 이 함께 쓰는 행이면 두고 새로 만든다. 그 Job 의 NC 는 이름만 같고 내용이 다를 수 있다.
        workplan = db.query(Workplan).filter(
            Workplan.part_code == part_code,
            Workplan.program_code == program_code,
            Workplan.nc_hash == "NOHASH",
        ).first()
        if workplan and is_shared(db, workplan.workplan_id, job):
            workplan = None
        if workplan:
            workplan.nc_hash = nc_hash
            if nc_file_path:
                wp_arc = get_or_create_workplan_archive(db, workplan.workplan_id)
                if not wp_arc.nc_raw_path:
                    wp_arc.nc_raw_path = get_rel_raw_data_path(nc_file_path)
            db.flush()
            print(f"    - 뒤늦게 확보한 NC 해시({nc_hash})를 기존 Workplan({workplan.workplan_id})에 반영했습니다.")

    if workplan:
        return workplan, False

    workplan = Workplan(part_code=part_code, program_code=program_code, nc_hash=nc_hash)
    db.add(workplan)
    db.flush()   # 자동 증가 workplan_id 확보

    # 보관소 사본은 원본과 같은 자리에 같은 이름으로 들어간다 (archive_file).
    nc_binary_data_to_save = None
    if nc_file_path:
        archive_file(nc_file_path)
        if nc_binary_data and len(nc_binary_data) <= NC_BLOB_LIMIT:
            nc_binary_data_to_save = nc_binary_data
        elif nc_binary_data:
            print(f"    - [알림] NC 파일이 15MB를 초과하여 DB 내부 저장을 생략합니다.")

    db.add(WorkplanFileArchive(
        workplan_id=workplan.workplan_id,
        nc_raw_path=get_rel_raw_data_path(nc_file_path) if nc_file_path else None,
        nc_file_content=nc_binary_data_to_save,
        nc_file_sha256=sha256_bytes(nc_binary_data_to_save) if nc_binary_data_to_save else None
    ))
    db.flush()
    return workplan, True


def parse_xml(file_path, job_id):
    """
    XML 파일을 파싱하여 DB에 저장하는 모듈
    (ISO14649 Part -> Workplan -> Workingstep 구조 반영)

    Job 폴더의 XML/ 에는 장비 XML(<WorkModel>)과 공정계획 XML(<step_nc_plan>)이 함께 들어온다. 공정계획은
    stepnc_xml_parser 로 넘기고, 여기서는 장비 XML 만 읽는다.
    """
    print(f"  -> [XML Parser] 파일: {os.path.basename(file_path)} / Folder ID: {job_id}")

    kind = detect_xml_kind(file_path)
    if kind == TOOL_MASTER:
        # 여기서 반영하면 파일 하나를 잘못 넣은 것으로 공구 목록 전체가 바뀐다
        print("    - [경고] Job 폴더에 들어온 공구 XML 이라 반영하지 않습니다. 공구 마스터는 대시보드의 '공구 마스터' "
              "화면에서 올리거나 감시 폴더 바로 아래에 놓아 주세요.")
        return
    if kind == STEPNC_FOREIGN:
        try:
            read_plan(file_path)
        except StepNcPlanError as e:
            print(f"    - [오류] 공정계획을 넣지 않았습니다. {e.summary}")
        return
    
    db = SessionLocal()
    try:
        if kind == STEPNC_PLAN:
            parse_stepnc_xml(file_path, job_id=job_id, db=db)
            return

        # XML 파싱
        root = read_machine_xml(file_path)
        
        # 최상위 태그가 WorkModel이 아니면 무시
        if root.tag != 'WorkModel':
            print(f"    - [스킵] 메인 가공 데이터(WorkModel)가 아닙니다. (태그: {root.tag})")
            return
            
        # 0. 계층형 폴더 구조(Project/Part/JobID)에서 Project, Part 명칭 강제 추출
        # (XML 내부 데이터가 부정확한 경우가 많으므로 사용자가 의도한 폴더 구조를 우선시함)
        path_parts = job_id.split('/')
        if len(path_parts) >= 3:
            project_code_from_path = path_parts[-3]
            part_code_from_path = path_parts[-2]
        else:
            project_code_from_path = root.findtext('ProjectCode') or 'Unknown'
            part_code_from_path = root.findtext('PartCode') or 'Unknown'

        lock_part(db, part_name=part_code_from_path)

        # 이 폴더의 Job 과 프로그램 이름. NC 를 고를 때 TDMS 에 기록된 가공 프로그램이 XML 의 ProgramCode 보다 먼저다.
        existing_job = find_folder_job(db, job_id)
        program_code = root.findtext('ProgramCode') or 'Unknown'

        # 같은 Job 폴더의 기준 NC (job_manager.rank_nc_files — NC 파서와 같은 규칙이라야 서로 다른 파일로 번갈아 바꾸지 않는다).
        # XML 은 XML/ 하위에, NC 는 NC/ 하위에 있으므로 Job 폴더까지 올라가서 찾는다.
        # 백업·이전 판 NC(is_stale_nc)는 매핑하지 않는다.
        job_dir = job_layout.job_dir_of(file_path)
        nc_files = rank_nc_files(job_layout.find_files(job_dir, job_layout.NC_DIR, ('.nc',)),
                                 tdms_program(existing_job) or program_code)
        nc_file_path = nc_files[0] if nc_files and not is_stale_nc(nc_files[0]) else None

        nc_hash = "NOHASH"
        nc_binary_data = None
        if nc_file_path and os.path.exists(nc_file_path):
            with open(nc_file_path, 'rb') as f:
                nc_binary_data = f.read()
            nc_hash = nc_content_hash(nc_binary_data)       # 이름이 같고 내용이 다른 NC 를 가린다

        work_id = root.findtext('WorkID') or 'UNKNOWN_WORKID'
        project_code = project_code_from_path
        raw_mat = root.findtext('MaterialCode')
        if not raw_mat:
            raw_mat = root.findtext('materialCode') or root.findtext('Material')
        material_code = raw_mat.strip() if raw_mat and raw_mat.strip() else 'Unknown'
        part_name = part_code_from_path

        # 1. Part Upsert (부품은 이름으로 식별하고, 키는 DB가 부여한 번호를 쓴다)
        # 소재는 업로드 화면에서 사람이 정한다 (TDMS·NC 에는 소재 정보가 없다).
        # XML 의 MaterialCode 는 부품 소재가 아직 비어 있을('Unknown') 때만 채우고, 표기는 이미 쓰는 쪽에 맞춘다.
        xml_material = canonical_material(db, material_code)      # 'Unknown' 이면 None
        part = db.query(Part).filter(Part.part_name == part_name).first()
        if not part:
            part = Part(part_name=part_name, project_code=project_code,
                        material_code=xml_material or UNKNOWN_MATERIAL)
            db.add(part)
            db.flush()
        else:
            if project_code != "Unknown":
                part.project_code = project_code
            if xml_material and not material_is_known(part.material_code):
                part.material_code = xml_material
        part_code = part.part_code

        # 이 아래에서 만드는 Vault 경로·source_folder 는 전부 여기 이름을 따라간다.
        # 들어온 표기를 그대로 쓰면 같은 부품인데도 대소문자만 다른 폴더가 새로 생기므로,
        # 이미 등록된 Part 가 있으면 그쪽 표기로 통일한다.
        project_code = part.project_code or project_code
        part_name = part.part_name or part_name

        # 2. 가공 요약을 TDMS+NC 로 이미 확정한 Job 이면 XML 은 보관하고
        #    빈 칸(장비 IP·공구 상태 등 XML 에만 있는 값)만 채운다 — 값도 Workplan 도 바꾸지 않는다.
        keep_tdms_summary = existing_job is not None and existing_job.summary_source == "TDMS"
        # 공정계획에 연결된 Job 의 Workplan 과 워킹스텝은 계획이 정한다. 장비 XML 은 실행 기록(요약 · 공구 상태)만 채운다.
        follows_plan = existing_job is not None and is_protected_plan(existing_job.workplan)

        # 3. Workplan (부품 + 프로그램 + NC 해시 조합으로 동일성 판단)
        #    TDMS 로 확정한 Job 의 가공 프로그램은 TDMS(CNC-ProgramName)·NC 로 정해졌다. 여기서 XML 의
        #    ProgramCode 로 Workplan 을 다시 고르면, 표기만 달라도('O1110' / 'O1110.NC') 새 Workplan 이 생기고
        #    Job 이 그리로 옮겨 가면서 원래 Workplan 과 워킹스텝이 고아로 지워진다. 그래서 그대로 둔다.
        workplan, is_new_workplan = None, False
        if follows_plan:
            workplan = existing_job.workplan
            print(f"    - 공정계획에 연결된 Job 이라 Workplan({workplan.workplan_id}, {workplan.program_code})을 "
                  f"그대로 둡니다 (XML ProgramCode: {program_code}).")
        elif keep_tdms_summary:
            workplan = db.query(Workplan).filter(Workplan.workplan_id == existing_job.workplan_id).first()
            if workplan is not None:
                print(f"    - 가공 요약을 TDMS 로 확정한 Job 이라 Workplan({workplan.workplan_id}, "
                      f"{workplan.program_code})을 그대로 둡니다 (XML ProgramCode: {program_code}).")
        if workplan is None:
            workplan, is_new_workplan = _upsert_workplan(db, part_code, program_code, nc_hash,
                                                         nc_file_path, nc_binary_data, existing_job)

        # 신규/기존 어느 경로로 왔든 이후 로직이 쓰는 workplan_id를 일치시킨다.
        workplan_id = workplan.workplan_id

        # 기존 Workplan 을 재사용한 갈래에서는 위에서 저장하지 않으므로 여기서 사본을 보장한다.
        # (보관소 자리는 원본 경로와 같으므로 몇 번 불러도 같은 파일을 덮어쓸 뿐이다)
        if nc_file_path:
            archive_file(nc_file_path)

        # 공구 마스터 매핑 딕셔너리 구성 (tool_code -> tool_id)
        # 읽기 전용 조회만 수행한다. 엑셀에 없는 공구 번호가 XML에 나와도 마스터에 추가하지 않고,
        # workingstep.tool_id를 비워둔 채 tool_number / xml_tool_code만 남긴다.
        # 공구 마스터를 **번호** 기준으로 색인한다. XML 은 T6 으로 적고 마스터는 T06 으로
        # 저장되므로, 표기를 그대로 비교하면 연결되지 않는다.
        tool_by_number = index_by_number(
            db.execute(text("SELECT tool_code, tool_id FROM tool WHERE tool_code IS NOT NULL"))
        )
        
        # <Tools> 에서 개별 공구의 제원/속성 정보 추출
        tool_properties = {}
        tools_node = root.find('Tools')
        if tools_node is not None:
            for tool_model in tools_node.findall('ToolModel'):
                props = {}
                properties_node = tool_model.find('Properties')
                if properties_node is not None:
                    for any_type in properties_node.findall('anyType'):
                        name = any_type.findtext('Name')
                        val = any_type.findtext('Value')
                        if name:
                            props[name] = val
                # <Tools> 의 toolCode 도 번호로 색인한다.
                # 실측 XML 은 이 값을 'T6_10' 으로 적는데, 예전에는 그 문자열을 키로 담아
                # 두고 'T6' 으로 찾아서 공구 제원(사용 횟수·오프셋)이 한 번도 붙지 않았다.
                # 이름표에서 번호만 뽑아 색인하면 표기가 어떻든 연결된다.
                tool_num_in_props = tool_number_from_label(props.get('toolCode'))
                if tool_num_in_props is not None:
                    tool_properties[tool_num_in_props] = props
                    
        # 4. Workingstep — NC 가 있으면 NC 가 기준이다 (nc_parser 의 "워킹스텝 분리 규칙":
        #    공구 교환 + 절삭 패스). XML 의 ToolNumbers 는 공구 호출 목록일 뿐이라 같은 공구로
        #    조건을 바꿔 가며 깎은 구간을 나누지 못한다 (2026-11-11 O1110: 조건 32개가 3행으로 뭉쳤다).
        #    commit=False: 이 함수가 쥔 트랜잭션 안에서 flush 까지만 한다. DB 오류는 아래 except 로
        #    올라와 Part·Workplan 과 함께 rollback 된다. (예전에는 동기화 함수가 도중에 commit 했다)
        #    TDMS 로 확정한 Job 의 워킹스텝은 NC 가 들어올 때 parse_nc 가 이미 만들었으므로 건드리지 않는다.
        from parsers.nc_parser import sync_workplan_nc_cutting_conditions
        steps_from_nc = keep_tdms_summary or follows_plan or sync_workplan_nc_cutting_conditions(
            db, workplan_id, nc_file_path=nc_file_path, nc_content=nc_binary_data, commit=False)

        # Job 런타임 상태(tool_conditions) 구성
        tool_conditions_list = []
        tool_numbers_node = root.find('ToolNumbers')
        if tool_numbers_node is not None:
            for idx, int_node in enumerate(tool_numbers_node.findall('int'), start=1):
                if int_node.text is None:
                    continue
                tool_num = safe_int(int_node.text)
                target_tool_code = format_tool_code(tool_num)   # 표시·저장용 (T06)
                props = tool_properties.get(tool_num, {})       # 매칭은 번호로
                target_tool_id = tool_by_number.get(tool_num)

                # NC 를 찾지 못했거나 읽지 못한 새 Workplan 에서만 ToolNumbers 로 공구당 한 행씩
                # 만든다 (정적 계획이므로 한 번만). 나중에 NC 가 들어오면 parse_nc 가 조건별로 다시 만든다.
                if is_new_workplan and not steps_from_nc:
                    step = Workingstep(
                        workplan_id=workplan_id,
                        tool_id=target_tool_id,
                        operation_type=None,
                        step_order=idx,
                        tool_number=tool_num,
                        xml_tool_code=target_tool_code
                    )
                    db.add(step)
                    
                # 런타임 공구 상태(오프셋, 마모 등)는 Job 테이블에 JSON으로 저장
                offsets = {}
                for i in range(9):
                    key = f'offset{i}'
                    if key in props:
                        offsets[key] = safe_float(props[key], 0.0)
                tool_conditions_list.append({
                    "step_order": idx,
                    "tool_code": target_tool_code,
                    "used_count": safe_int(props.get('toolUsedCount'), 0),
                    "offsets": offsets
                })

        # 5. Job Upsert (런타임 실행 이력). 이 폴더의 Job 은 처음에 찾아 두었다 (existing_job).
        start_time_text = root.findtext('StartTime')
        end_time_text = root.findtext('FinishTime')
        start_time = start_time_text.replace('T', ' ') if start_time_text else None
        end_time = end_time_text.replace('T', ' ') if end_time_text else None

        xml_binary_data_to_save = None
        if os.path.exists(file_path):
            with open(file_path, 'rb') as xf:
                xml_data = xf.read()
                if len(xml_data) <= 15 * 1024 * 1024:
                    xml_binary_data_to_save = xml_data
                else:
                    print(f"    - [알림] XML 파일이 15MB를 초과하여 DB 내부 저장을 생략합니다.")
        
        if existing_job:
            # source_folder는 반드시 실제 디스크 폴더 경로(job_id 파라미터)와 일치해야 한다.
            # job_id PK 기반 문자열로 재구성하면 watchdog이 인식한 실제 폴더명과 어긋나서
            # (1) 같은 폴더의 다른 파일(NC/TDMS/Log)이 이 Job을 못 찾아 중복 Job을 만들고
            # (2) 다운로드/복구 기능이 존재하는 실제 폴더를 "유실됨"으로 오판하게 된다.
            # 다만 '대소문자만 다른' 경우는 같은 폴더다(Windows·MySQL 모두 구분하지 않는다).
            # 그때까지 덮어쓰면 업로드할 때마다 표기가 뒤집혀 Vault 폴더가 갈라지므로,
            # 이미 등록된 부품 표기로 맞춘 값을 쓰고 대소문자 차이만 있을 때는 그대로 둔다.
            canonical_sf = f"{project_code}/{part_name}/{job_id.split('/')[-1]}"
            current_sf = existing_job.source_folder or ""
            if current_sf.lower() != canonical_sf.lower():
                existing_job.source_folder = canonical_sf
            else:
                canonical_sf = current_sf

            archive_file(file_path)
            # 이 Job 이 예전 코드로 만들어졌다면 env_memo 가 없을 수 있으므로 여기서 보정한다.
            ensure_env_memo(db, existing_job.job_id)
            print(f"    - 이미 존재하는 Job (PK: {existing_job.job_id} / 폴더: {existing_job.source_folder}) 발견. Job 정보를 업데이트합니다.")
            # 가공 요약(시작·종료·절삭시간·이동거리·완료 여부)의 기준은 TDMS(CNC 채널)+NC 코드다.
            # TDMS 로 이미 확정한 Job 이면(keep_tdms_summary, 2 에서 정함) XML 값으로 덮어쓰지 않는다.
            # 아직이면 XML 값을 임시로 적고(summary_source 는 비워 둔다) 나중에 TDMS 계산값이 덮어쓴다.
            if not keep_tdms_summary:
                existing_job.start_time = start_time
            # TDMS 처리 전이면 XML 의 ProgramCode 로 고른 Workplan 으로 옮긴다 (TDMS 를 처리하면 가공
            # 프로그램을 다시 맞춘다). TDMS/NC 가 먼저 처리되면서 만들어 둔 임시 Workplan 이 이 Job
            # 하나만 붙들고 있었다면 여기서 고아가 되므로, 옮긴 직후에 바로 정리한다 (다른 Job 이 남아 있으면 그 Job 것으로 맞춘다).
            previous_workplan_id = existing_job.workplan_id
            existing_job.workplan_id = workplan_id      # TDMS 로 확정한 Job 이면 같은 값이다 (3 참고)
            if previous_workplan_id and previous_workplan_id != workplan_id:
                db.flush()   # autoflush=False 라 flush 해야 참조 수가 제대로 보인다
                settle_left_workplan(db, previous_workplan_id)
            existing_job.machine_ip = root.findtext('MachineIpAddress')
            existing_job.tool_conditions = tool_conditions_list
            if keep_tdms_summary:
                print("    - 가공 요약은 TDMS 계산값을 유지합니다 (XML 의 시각·절삭시간·거리는 쓰지 않음).")
            else:
                existing_job.work_id = work_id
                existing_job.machine_code = root.findtext('MachineCode')
                existing_job.end_time = end_time
                existing_job.cutting_seconds = safe_float(root.findtext('CuttingSeconds'))
                existing_job.moving_distance = safe_float(root.findtext('MovingDistance'))
                existing_job.cutting_moving_distance = safe_float(root.findtext('CuttingMovingDistance'))
                existing_job.is_finish = (root.findtext('IsFinish') == 'true')
                existing_job.is_error = (root.findtext('IsError') == 'true')
            # 프로젝트명·부품명은 part 테이블 하나만 쓴다 (Job 별 사본을 두지 않는다).

            xml_sha256 = sha256_bytes(xml_binary_data_to_save) if xml_binary_data_to_save else None
            job_archive = db.query(JobFileArchive).filter(JobFileArchive.job_id == existing_job.job_id).first()
            if job_archive:
                job_archive.xml_file_content = xml_binary_data_to_save
                job_archive.xml_file_sha256 = xml_sha256
            else:
                db.add(JobFileArchive(job_id=existing_job.job_id,
                                      xml_file_content=xml_binary_data_to_save,
                                      xml_file_sha256=xml_sha256))
        else:
            new_job = Job(
                workplan_id=workplan_id,
                work_id=work_id,
                machine_code=root.findtext('MachineCode'),
                machine_ip=root.findtext('MachineIpAddress'),
                start_time=start_time,
                end_time=end_time,
                cutting_seconds=safe_float(root.findtext('CuttingSeconds')),
                moving_distance=safe_float(root.findtext('MovingDistance')),
                cutting_moving_distance=safe_float(root.findtext('CuttingMovingDistance')),
                is_finish=(root.findtext('IsFinish') == 'true'),
                is_error=(root.findtext('IsError') == 'true'),
                tool_conditions=tool_conditions_list,
                # summary_source 는 비워 둔다: XML 값은 TDMS 계산 전까지의 임시값이다.
            )
            db.add(new_job)
            db.flush()

            # source_folder는 watchdog이 실제로 감지한 디스크 폴더 경로(job_id 파라미터)를 그대로 사용한다.
            # job_id PK 기반으로 재구성하면 실제 폴더명과 어긋나 이후 NC/TDMS/Log 파일이 이 Job을
            # 찾지 못하고 중복 Job을 만들며, 다운로드/복구 기능도 존재하는 폴더를 "유실됨"으로 오판한다.
            new_job.source_folder = job_id
            db.flush()

            archive_file(file_path)
            db.add(JobFileArchive(
                job_id=new_job.job_id, xml_file_content=xml_binary_data_to_save,
                xml_file_sha256=sha256_bytes(xml_binary_data_to_save) if xml_binary_data_to_save else None
            ))
            # Job 과 1:1 인 env_memo 도 같이 만든다 (사람이 나중에 채우는 빈 행).
            ensure_env_memo(db, new_job.job_id)
            
        db.commit()

        print(f"    - XML 파싱 완료. DB 저장 성공 (폴더명: {job_id})")
        
    except Exception as e:
        db.rollback()
        print(f"    - [오류] XML 파싱/저장 실패: {e}")
        import traceback
        traceback.print_exc()
    finally:
        db.close()
