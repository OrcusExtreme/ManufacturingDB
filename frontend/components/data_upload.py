import os

import pandas as pd
import streamlit as st

import job_layout

from .common import PROJECT_ROOT, RAW_DATA_DIR, engine, load_data, per_upload, records
from .auth_view import current_worker_name
from .plan_upload import render_job_plan, render_plan_registration
from .tool_picker import render_tool_picker
from cad_viewer_component import render_cad_viewer
import tool_assignment as ta
from job_manager import material_is_known, normalize_stock
from natural_sort import natural_sorted
from parsers.nc_parser import nc_program_name, tool_specs_for_workplan
from tdms_alignment import program_key, read_tdms_programs, same_program
from tool_codes import format_tool_code
from weather_service import place_name as weather_place_name

# Job 드롭다운에서 '새로 만든다'를 뜻하는 항목.
# Job 폴더 이름은 job_manager.create_upload_job 이 정한다(DB 가 부여한 번호, 다른 Job 이 쓰고 있으면 비어 있는 다음 번호).
# 사람이 직접 적지 않는다 (숫자를 직접 적으면 같은 부품 안에서 기존 Job 번호와 충돌할 수 있다).
NEW_JOB_LABEL = "+ 새 Job 생성 (번호 자동 부여)"
# 업로드 목적
RUN_PURPOSE, PLAN_PURPOSE = "가공 실행 데이터", "공정계획(STEP-NC XML) 선등록"

# 가공 요약을 계산하는 두 입력. 예전에는 장비 XML 이 요약값을 줬지만 지금은 이 둘로 계산한다
# (tdms_visualizer: TDMS CNC 채널 + NC 코드). 새 Job 은 둘 다 있어야 만든다. 공정계획(STEP-NC XML)을 따르는 Job 은 워킹스텝이
# 계획에서 오므로 NC 가 없어도 된다.
CORE_INPUTS = (
    ("tdms", "TDMS", "가공 시작·종료·절삭시간·부하"),
    ("nc", "NC", "절삭 이동거리·워킹스텝(공구·절삭조건)"),
)


def missing_core_inputs(existing_files, file_tdms, file_nc, has_plan=False):
    """이번 업로드 뒤에도 Job 에 없을 핵심 입력의 (이름, 그 입력으로 계산하는 값) 목록. has_plan: 공정계획을 따르는 Job."""
    uploaded = {"tdms": file_tdms is not None, "nc": file_nc is not None or has_plan}
    return [(label, role) for key, label, role in CORE_INPUTS
            if not uploaded[key] and key not in (existing_files or {})]


def _fs_dirs(path):
    """경로 아래의 폴더 이름들. 없으면 빈 목록."""
    try:
        return {d for d in os.listdir(path) if os.path.isdir(os.path.join(path, d))}
    except OSError:
        return set()


def _list_projects(base_raw_dir):
    """선택 가능한 프로젝트 목록 (DB ∪ 원본 폴더).

    예전에는 원본 폴더만 훑었다. 그러면 DB 에는 있는데 폴더가 지워진 프로젝트가 목록에서
    사라져, 정작 그 부품에 파일을 더 넣으려 할 때 고를 수가 없었다. 두 곳을 합쳐서 보여준다.
    """
    names = _fs_dirs(base_raw_dir)
    try:
        df = load_data("SELECT DISTINCT project_code FROM part WHERE project_code IS NOT NULL")
        names |= {str(v) for v in df['project_code'].tolist() if v}
    except Exception:
        pass
    return natural_sorted(names)       # 대소문자 구분 없이, 이름 속 번호는 수로 (Proj2 < Proj10)


def _list_parts(base_raw_dir, project_name):
    """해당 프로젝트의 부품 목록 (DB ∪ 원본 폴더)."""
    if not project_name:
        return []
    names = _fs_dirs(os.path.join(base_raw_dir, project_name))
    try:
        df = load_data(
            "SELECT part_name FROM part WHERE project_code = :proj AND part_name IS NOT NULL",
            params={"proj": project_name})
        names |= {str(v) for v in df['part_name'].tolist() if v}
    except Exception:
        pass
    return natural_sorted(names)


def _list_jobs(project_name, part_name):
    """해당 부품의 Job 목록. (표시 이름 -> 폴더 이름) 매핑을 함께 돌려준다."""
    if not (project_name and part_name):
        return [], {}
    # 프로젝트·부품 이름은 사용자가 직접 입력하는 값이라 SQL 에 그대로 끼워 넣지 않는다.
    df = load_data("""
        SELECT j.job_id, j.source_folder
        FROM job j
        LEFT JOIN workplan w ON j.workplan_id = w.workplan_id
        LEFT JOIN part p ON w.part_code = p.part_code
        WHERE p.project_code = :project AND p.part_name = :part
        ORDER BY j.job_id
    """, params={"project": project_name, "part": part_name})
    labels, folder_by_label = [], {}
    for row in records(df):
        sf = row['source_folder']
        if not sf:
            continue      # 폴더를 모르면 파일을 넣을 자리가 없다
        label = f"Job {row['job_id']} · {sf}"
        labels.append(label)
        folder_by_label[label] = str(sf).split('/')[-1]
    return labels, folder_by_label


def _list_materials():
    """이미 쓰고 있는 소재 목록. 부품을 만들 때 넣는 자리표시자('Unknown')는 뺀다."""
    try:
        df = load_data("SELECT DISTINCT material_code FROM part WHERE material_code IS NOT NULL")
    except Exception:
        return []
    names = {str(v).strip() for v in df['material_code'].tolist() if material_is_known(v)}
    return natural_sorted(names)


def _part_material(part_name):
    """(부품이 DB 에 있는지, 지금 소재). 소재가 아직 없으면('Unknown') None."""
    if not part_name:
        return False, None
    try:
        df = load_data("SELECT material_code FROM part WHERE part_name = :part",
                       params={"part": part_name})
    except Exception:
        return False, None
    if df.empty:
        return False, None
    value = df.iloc[0]['material_code']
    return True, (str(value).strip() if material_is_known(value) else None)


def _part_stock(part_name):
    """부품에 저장된 소재 (x, y, z, origin). 없으면 None."""
    if not part_name:
        return None
    try:
        df = load_data("SELECT stock_x, stock_y, stock_z, stock_origin FROM part WHERE part_name = :part",
                       params={"part": part_name})
    except Exception:
        return None
    if df.empty:
        return None
    row = df.iloc[0]
    values = [None if pd.isnull(row[c]) else row[c] for c in ("stock_x", "stock_y", "stock_z", "stock_origin")]
    return normalize_stock(*values)


def _save_part_stock(project_name, part_name, stock):
    """부품 소재 크기를 저장하고, 이미 들어간 워킹스텝의 가공 형상을 다시 판단한다.

    (바뀌었는지, 다시 맞춘 Workplan 수, 공정계획이라 그대로 둔 Workplan 수)
    """
    from job_manager import count_stepnc_plans, lock_part, resync_part_workingsteps, set_part_stock
    from DB.database import SessionLocal

    db_s = SessionLocal()
    try:
        lock_part(db_s, part_name=part_name)        # 수집기가 지금 이 부품의 워킹스텝을 만드는 중일 수 있다
        part, changed = set_part_stock(db_s, project_name, part_name, *stock)
        saved = part is not None and changed
        resynced = resync_part_workingsteps(db_s, part) if saved else 0
        kept = count_stepnc_plans(db_s, part) if saved else 0
        db_s.commit()
        return changed, resynced, kept
    except Exception:
        db_s.rollback()
        raise
    finally:
        db_s.close()


def _stock_saved_text(stock, resynced, kept):
    """소재 크기를 저장한 결과 한 문장. 공정계획의 형상은 계획이 정하므로 다시 판단하지 않는다(kept)."""
    saved = f"소재 크기를 {_stock_text(stock)} 로 저장"
    if not resynced and not kept:       # 새 부품
        return f"{saved}했습니다."
    plans = f", 공정계획 XML 로 만든 {kept}개는 그대로" if kept else ""
    return f"{saved}하고 워킹스텝 가공 형상을 다시 판단했습니다 (Workplan {resynced}개{plans})."


def _stock_text(stock):
    return f"{stock[0]:g} × {stock[1]:g} × {stock[2]:g} mm ({stock[3]})" if stock else None


def _save_part_material(project_name, part_name, material):
    """부품 소재를 저장한다. 저장한 값(이미 쓰는 표기로 맞춘 것)을, 바뀐 게 없으면 None 을 돌려준다."""
    from job_manager import set_part_material
    from DB.database import SessionLocal

    db_s = SessionLocal()
    try:
        part, changed = set_part_material(db_s, project_name, part_name, material)
        saved = part.material_code if (part is not None and changed) else None
        db_s.commit()
        return saved
    except Exception:
        db_s.rollback()
        raise
    finally:
        db_s.close()


def _job_id_of(project_name, part_name, job_folder):
    """폴더 이름으로 Job PK 를 되찾는다. 없으면 None."""
    df = load_data("""
        SELECT j.job_id
        FROM job j
        LEFT JOIN workplan w ON j.workplan_id = w.workplan_id
        LEFT JOIN part p ON w.part_code = p.part_code
        WHERE p.project_code = :project AND p.part_name = :part
          AND j.source_folder = :sf
    """, params={"project": project_name, "part": part_name,
                 "sf": f"{project_name}/{part_name}/{job_folder}"})
    return int(df.iloc[0]['job_id']) if not df.empty else None


def _existing_files(job_dir):
    """이미 들어가 있는 자료 종류 -> 파일명. 업로더 옆 배지에 쓴다."""
    found = {}
    for key, kind, suffixes in (
        ('tdms', job_layout.TDMS_DIR, ('.tdms',)),
        ('nc', job_layout.NC_DIR, ('.nc',)),
        ('log', job_layout.LOG_DIR, ('.log',)),
    ):
        hit = job_layout.find_files(job_dir, kind, suffixes)
        if hit:
            found[key] = os.path.basename(hit[0])
    return found


def _uploader(label, key, types=None, multiple=False, done_name=None, disabled=False):
    """제목 + '삽입 완료' 배지 + 업로더를 한 묶음으로 그린다."""
    c1, c2 = st.columns([3, 2])
    with c1:
        st.markdown(f"**{label}**")
    with c2:
        if done_name:
            st.badge("파일 삽입 완료", color="green", icon=":material/check_circle:")
    return st.file_uploader(label, type=types, accept_multiple_files=multiple,
                            key=key, label_visibility="collapsed", disabled=disabled)


def _save_job_attributes(job_id, worker_name, values, is_new_job):
    """업로드와 함께 받은 메타데이터·환경·품질 값을 DB 에 기록한다.

    예전에는 이 입력이 Job 워크스페이스의 '편집 모드' 안에 있어서, 파일을 올린 뒤 화면을
    옮겨 다시 찾아 들어가야 했다. 값을 아는 시점은 가공을 막 끝낸 업로드 때이므로 입력도
    그 자리에서 받는다.

    **빈 칸은 '변경하지 않음'으로 다룬다.** 이유가 있다.

      - `surface_roughness_ra/rz` 는 사람이 적는 값이 아니라 조도 CSV 에서 파서가 평균 내
        채우는 **측정값**이다(roughness_parser). 빈 칸을 그대로 NULL 로 쓰면 이미 측정된
        값을 지워 버린다.
      - 기존 Job 에 파일을 덧붙이는 경우, 이번에 적지 않은 칸까지 비우는 것은 의도가 아니다.

    작업자 이름은 로그인 계정에서 온다. 새 Job 이면 항상 적고, 기존 Job 은 **비어 있을 때만**
    채운다 — 이미 다른 사람이 기록돼 있다면 그 기록이 사실이므로 덮어쓰지 않는다.
    """
    from sqlalchemy import text as _text

    def _filled(items):
        """값이 실제로 들어온 칸만 남긴다."""
        return {k: v for k, v in items.items()
                if v is not None and not (isinstance(v, str) and not v.strip())}

    written = []

    with engine.connect() as conn:
        # --- job.machining_type ---
        mt = (values.get("machining_type") or "").strip()
        if mt:
            conn.execute(_text("UPDATE job SET machining_type=:mt WHERE job_id=:jid"),
                         {"mt": mt, "jid": job_id})
            written.append("가공 종류")

        # --- env_memo ---
        # Job 이 생길 때 빈 행이 함께 만들어지지만(job_manager.ensure_env_memo) 없으면 만든다.
        if not conn.execute(_text("SELECT 1 FROM env_memo WHERE job_id=:jid"),
                            {"jid": job_id}).first():
            conn.execute(_text("INSERT INTO env_memo (job_id) VALUES (:jid)"), {"jid": job_id})

        env = _filled({
            "temperature": values.get("temperature"),
            "humidity": values.get("humidity"),
            "chip_shape": values.get("chip_shape"),
            "abnormal_noise": values.get("abnormal_noise"),
            "free_memo": values.get("free_memo"),
        })

        if worker_name:
            current = conn.execute(_text("SELECT worker_name FROM env_memo WHERE job_id=:jid"),
                                   {"jid": job_id}).scalar()
            if is_new_job or not (current or "").strip():
                env["worker_name"] = worker_name
                written.append(f"작업자({worker_name})")
            elif current.strip() != worker_name:
                written.append(f"작업자는 기존 기록 '{current}' 유지")

        if env:
            # day_of_week 는 가공 시작시각에서 계산되는 파생값이라 여기서 건드리지 않는다.
            sets = ", ".join(f"{k}=:{k}" for k in env)
            conn.execute(_text(f"UPDATE env_memo SET {sets} WHERE job_id=:jid"),
                         {**env, "jid": job_id})

            # 온도·습도 칸에는 가공 시각 외기 값이 자동으로 들어가 있을 수 있다(weather_service).
            # 사람이 적은 칸은 '자동으로 채운 칸' 표시에서 빼야 분석할 때 실내 측정값과 외기 값을 가를 수 있다.
            typed = [k for k in ("temperature", "humidity") if k in env]
            if typed:
                try:
                    from weather_service import mark_manual
                    mark_manual(conn, job_id, typed)
                except Exception as e:      # 표시를 못 고쳐도 사람이 적은 값은 저장한다
                    print(f"[데이터 삽입] 자동 기록 표시를 고치지 못했습니다 (Job {job_id}): {e}")

        # --- inspection ---
        ins = _filled({
            "dimension_tolerance": values.get("dimension_tolerance"),
            "surface_roughness_ra": values.get("roughness_ra"),
            "surface_roughness_rz": values.get("roughness_rz"),
            "pass_fail": values.get("pass_fail"),
        })
        if ins:
            if conn.execute(_text("SELECT 1 FROM inspection WHERE job_id=:jid"),
                            {"jid": job_id}).first():
                sets = ", ".join(f"{k}=:{k}" for k in ins)
                conn.execute(_text(f"UPDATE inspection SET {sets} WHERE job_id=:jid"),
                             {**ins, "jid": job_id})
            else:
                cols = ", ".join(ins)
                binds = ", ".join(f":{k}" for k in ins)
                conn.execute(_text(
                    f"INSERT INTO inspection (job_id, {cols}) VALUES (:jid, {binds})"),
                    {**ins, "jid": job_id})
            written.append("품질 점검")

        conn.commit()

    return written


@st.cache_data(show_spinner=False)
def _tools_in_uploaded_nc(nc_bytes, tool_specs, stock=None):
    # 15MB NC 를 화면이 다시 그려질 때마다 파싱하지 않도록 내용(과 공구 마스터 지름 · 소재) 기준으로 캐시한다.
    # 공구 지름은 수집 때와 같이 공구 마스터의 같은 T번호 공구다 — 워킹스텝(가공 형상) 수가 수집 뒤와 같다.
    stock_dict = dict(zip(("x", "y", "z", "origin"), stock)) if stock else None
    return ta.tools_called_in_nc(nc_bytes, tools=tool_specs, stock=stock_dict)


# ---------------------------------------------------------------------------
# NC ↔ TDMS 프로그램 확인
# ---------------------------------------------------------------------------

def _read_uploaded_tdms_programs(upload):
    """(가공 프로그램, 기록에 나온 프로그램들, 읽지 못한 이유)."""
    try:
        program, seen = read_tdms_programs(upload.getvalue())
        return program, seen, None
    except Exception as e:
        # 화면 글자(마크다운)를 깨뜨리지 않게 백틱을 바꾸고 길이를 줄인다
        reason = (str(e) or type(e).__name__).replace("`", "'")
        return None, [], reason[:150]


def _read_uploaded_nc_program(upload):
    """NC 첫머리의 프로그램 이름 (<O1110.NC> -> O1110.NC). 없으면 None.

    파일 이름으로 대신하지 않는다. 장비가 붙인 이름(DNM200__O2202.NC__PROBE START__…_O1110.NC.nc)에는
    기록 시작 때 프로그램까지 섞여 있어 엉뚱한 경고를 낸다. 수집기도 첫머리 이름만 비교한다.
    """
    return nc_program_name(upload.getvalue())


def _job_programs(job_pk):
    """이미 수집된 자료의 (TDMS 에서 가공한 프로그램, NC 첫머리 프로그램). 모르면 None.

    NC 는 이 Job 의 것만 본다. 공정계획을 함께 쓰는 Job 들은 DB 에 저장된 NC 가 그중 한 Job 의 것이라, 그것을 읽으면 다른 Job 의
    프로그램과 견주게 된다.
    """
    from DB.database import SessionLocal
    from DB.models import Job
    from job_manager import job_nc_content, tdms_program

    try:
        with SessionLocal() as db:
            job = db.get(Job, int(job_pk))
            return tdms_program(job), nc_program_name(job_nc_content(db, job) or b"")
    except Exception as e:      # 읽지 못하면 비교하지 않을 뿐이다
        print(f"[데이터 삽입] Job {job_pk} 의 프로그램을 읽지 못했습니다: {e}")
        return None, None


def _render_program_check(file_tdms, file_nc, job_pk, job_plan):
    """올리려는 NC 가 TDMS 에서 실제로 깎은 프로그램과 같은지 미리 비교한다.

    TDMS 파일명·채널 속성의 프로그램은 '기록을 시작할 때' 띄워 둔 것이라 가공한 프로그램과 다를 수 있다
    (DB_Test/1: 이름은 O2202 프로브, 실제 가공은 O0911). 그래서 CNC-ProgramName 채널에서 절삭이 일어난
    프로그램을 읽는다 — 수집기(tdms_visualizer)와 같은 규칙이다. 다르면 경고만 하고 업로드는 막지 않는다.
    한쪽만 올리면 이 Job 에 이미 들어간 다른 쪽과 비교한다. 공정계획을 따르는 Job 은 계획의 프로그램도 비교하고, NC 가
    없으면 계획의 프로그램을 TDMS 와 비교한다.
    """
    if file_tdms is None and file_nc is None and not job_plan.changes:
        return
    stored_tdms = stored_nc = None
    if job_pk is not None and (file_tdms is None or file_nc is None):
        stored_tdms, stored_nc = _job_programs(job_pk)

    # NC 쪽을 먼저 본다. 비교할 이름이 없으면(NC 를 아직 안 골랐거나 첫머리에 이름이 없다) 큰 TDMS 를
    # 읽을 이유가 없다.
    if file_nc is not None:
        nc_program = per_upload("dl_nc_programs", file_nc, _read_uploaded_nc_program)
        nc_where = "올리는 NC"
    else:
        nc_program, nc_where = stored_nc, "이 Job 에 이미 들어간 NC"
    if same_program(nc_program, job_plan.program) is False:
        st.warning(f"**공정계획과 NC 의 프로그램이 다릅니다.** 계획은 `{job_plan.program}`, {nc_where}는 `{nc_program}` 입니다. "
                   "다른 가공의 계획이나 NC 를 고른 것은 아닌지 확인하세요.", icon=":material/warning:")
    by_plan = not nc_program
    if by_plan:
        nc_program, nc_where = job_plan.program, "공정계획"
    if not nc_program:
        return

    tdms_seen = []
    if file_tdms is not None:
        tdms_program, tdms_seen, tdms_error = per_upload(
            "dl_tdms_programs", file_tdms, _read_uploaded_tdms_programs,
            spinner="TDMS 에서 가공 프로그램을 읽는 중입니다… (수백 MB 파일은 10초쯤 걸립니다)")
        if tdms_error:
            st.caption(f":material/help: TDMS 에서 가공 프로그램을 읽지 못해 NC 와 비교하지 못했습니다 "
                       f"({tdms_error}). 수집 뒤 Job 화면에서 다시 확인합니다.")
            return
        tdms_where = "올리는 TDMS"
    else:
        tdms_program, tdms_where = stored_tdms, "이 Job 에 이미 들어간 TDMS"

    match = same_program(nc_program, tdms_program)
    if match is None:
        return          # 한쪽을 아직 모른다 (다른 쪽이 없거나 수집 중)
    if match:
        st.caption(f":material/check_circle: 프로그램 확인 — {nc_where}의 프로그램 `{nc_program}` 이(가) "
                   f"{tdms_where}에서 가공한 프로그램과 같습니다.")
        return
    also_ran = any(program_key(name) == program_key(nc_program) for name in tdms_seen)
    st.warning(
        f"**프로그램이 다릅니다.** {nc_where}의 프로그램은 `{nc_program}` 인데, {tdms_where}에서 실제로 "
        f"가공한 프로그램은 `{tdms_program}` 입니다."
        + (f" (`{nc_program}` 도 TDMS 에 기록돼 있지만 절삭은 `{tdms_program}` 에서 일어났습니다.)"
           if also_ran else "")
        + (" 다른 공정계획을 고른 것은 아닌지 확인하세요. 이대로 올리면 워킹스텝(공구·절삭조건)이 실제 가공과 다릅니다."
           if by_plan else
           " 다른 NC 를 고른 것은 아닌지 확인하세요. 이대로 올리면 워킹스텝(공구·절삭조건)이 틀리고, "
           "절삭 이동거리는 NC 대신 TDMS 실측값으로 계산될 수 있습니다."),
        icon=":material/warning:")


def _with_nc_tools(planned, in_nc):
    """계획이 부르는 공구에 NC 에만 있는 번호를 더하고, 두 쪽이 다르면 알린다 (0번은 번호를 모르는 구간이라 비교하지 않는다)."""
    only_nc, only_plan = [n for n in in_nc if n and n not in planned], [n for n in planned if n and n not in in_nc]
    if in_nc and (only_nc or only_plan):
        parts = [f"{where}에만 있는 공구: {', '.join(format_tool_code(n) for n in numbers)}"
                 for where, numbers in (("NC", only_nc), ("공정계획", only_plan)) if numbers]
        st.warning("공정계획과 NC 가 부르는 공구가 다릅니다. " + " · ".join(parts), icon=":material/warning:")
    return {**planned, **{n: in_nc[n] for n in only_nc}}


def _render_tool_section(file_nc, job_pk, disabled, job_plan, stock=None):
    """사용한 공구 번호마다 공구 마스터의 어느 공구였는지 고른다. 저장할 지정을 돌려준다.

    공구 번호는 올리는 NC 에서 읽는다(워킹스텝 분리 규칙과 같아서 스텝 수도 수집 뒤와 같다).
    공정계획을 따르는 Job 이면 계획에서 읽고(워킹스텝이 계획에서 온다), NC 에만 있는 번호를 더한다.
    둘 다 없으면 이 Job 에 이미 들어간 워킹스텝에서 읽는다.
    파일은 아직 디스크에 쓰기 전이라 업로드한 내용(바이트열)을 그대로 파싱한다.
    """
    st.markdown("---")
    st.markdown("#### 사용 공구")

    called, origin = {}, None
    try:
        if file_nc is not None:
            with engine.connect() as conn:
                tool_specs = tool_specs_for_workplan(conn)
            called, origin = (dict(_tools_in_uploaded_nc(file_nc.getvalue(), tool_specs, stock)),
                              f"NC `{file_nc.name}`")
    except Exception as e:
        st.warning(f"업로드한 파일에서 공구 번호를 읽지 못했습니다: {e}", icon=":material/warning:")
    if job_plan.follows:
        with engine.connect() as conn:
            planned = job_plan.tools(conn, job_pk)
        if planned:
            called, origin = _with_nc_tools(planned, called), f"공정계획 `{job_plan.program}`"

    existing = {}
    if job_pk is not None:
        with engine.connect() as conn:
            existing = ta.load_assignments(conn, job_pk)
            if not called:
                called = ta.tools_in_job_workplan(conn, job_pk)
                origin = "이 Job 에 이미 들어간 NC" if called else None
        for number in existing:        # 전에 지정했는데 이번 목록에 없는 번호도 보여 준다
            called.setdefault(number, {"steps": None})

    if not called:
        st.caption("NC 를 올리면 사용한 공구 번호가 여기에 나타나고, 각 번호가 공구 마스터의 "
                   "어느 공구였는지 고를 수 있습니다.")
        return {}

    st.caption(f"{origin}에서 읽은 공구 번호입니다. 기본값은 공구 마스터에서 같은 T번호로 장착된 공구입니다. "
               "실제로 다른 공구를 꽂았다면 바꿔 주세요 (미장착 재고도 고를 수 있습니다). "
               "여기서 정한 공구는 이 Job 의 기록으로 남아, 나중에 공구 마스터를 교체해도 바뀌지 않습니다.")
    return render_tool_picker(called, existing, key_prefix="dl", disabled=disabled)


def _to_float(text_value):
    """빈 칸은 None, 숫자가 아니면 None. (입력이 틀려도 업로드를 막지는 않는다)"""
    if text_value is None:
        return None
    text_value = str(text_value).strip()
    if not text_value:
        return None
    try:
        return float(text_value)
    except ValueError:
        return None


def _pick_project(base_raw_dir):
    return (st.selectbox(
        "프로젝트 (Project)",
        options=_list_projects(base_raw_dir),
        index=None,
        placeholder="선택 또는 새 이름 입력",
        accept_new_options=True,
        key="dl_project",
    ) or "").strip()


def _pick_part(base_raw_dir, project_name):
    return (st.selectbox(
        "부품 (Part)",
        options=_list_parts(base_raw_dir, project_name),
        index=None,
        placeholder="선택 또는 새 이름 입력",
        accept_new_options=True,
        key="dl_part",
    ) or "").strip()


def render_data_upload():
    st.subheader("외부 데이터 삽입")
    st.markdown("로컬에 있는 가공 데이터를 직접 업로드하여 파이프라인에 삽입합니다.")

    # Streamlit 기본 안내문("10GB per file • STL, STEP, STP")은 서버 설정값이라
    # 화면에 적힌 '15MB 제한' 안내와 어긋나 혼동을 줘서 숨긴다.
    # (testid가 stFileUploadDropzone -> stFileUploaderDropzone 으로 바뀌어 선택자를 갱신)
    st.markdown("""
        <style>
        [data-testid="stFileUploaderDropzoneInstructions"] {
            display: none !important;
        }
        </style>
    """, unsafe_allow_html=True)

    base_raw_dir = RAW_DATA_DIR
    os.makedirs(base_raw_dir, exist_ok=True)

    purpose = st.radio("업로드 목적", (RUN_PURPOSE, PLAN_PURPOSE), horizontal=True, key="dl_purpose")
    if purpose == PLAN_PURPOSE:
        st.markdown("#### 공정계획 선등록")
        st.caption("프로젝트와 부품은 목록에서 고르거나, 없는 이름을 직접 입력하면 새로 만들어집니다.")
        c_project, c_part = st.columns(2)
        with c_project:
            project_name = _pick_project(base_raw_dir)
        with c_part:
            part_name = _pick_part(base_raw_dir, project_name)
        render_plan_registration(project_name, part_name)
        return

    # ------------------------------------------------------------------ Part 입력
    st.markdown("#### Part 입력")
    st.caption("목록에서 고르거나, 없는 이름을 직접 입력하면 새로 만들어집니다.")

    material_flash = st.session_state.pop("dl_material_flash", None)
    if material_flash:
        st.success(material_flash, icon=":material/check_circle:")

    col_p, col_t, col_m, col_j = st.columns([1, 1, 1, 1.3])

    with col_p:
        project_name = _pick_project(base_raw_dir)
    with col_t:
        part_name = _pick_part(base_raw_dir, project_name)

    part_ready = bool(project_name and part_name)
    part_known, material_now = _part_material(part_name) if part_ready else (False, None)

    with col_m:
        # 소재는 예전에 장비 XML(MaterialCode)에서만 들어왔다. TDMS·NC 에는 소재 정보가 없어서 여기서 정한다.
        material_options = _list_materials()
        material_index = (material_options.index(material_now)
                          if material_now and material_now in material_options else None)
        material_pick = st.selectbox(
            "소재 (Material)",
            options=material_options,
            index=material_index,
            placeholder="선택 또는 새 소재 입력",
            accept_new_options=True,
            disabled=not part_ready,
            # 부품마다 따로 기억한다 — 부품을 바꾸면 그 부품에 저장된 소재가 다시 기본값이 된다.
            key=f"dl_material::{project_name}::{part_name}",
            help="부품마다 하나이며 그 부품의 모든 Job 에 공통입니다. 비워 두면 기존 소재를 그대로 둡니다.",
        )
        material_pick = " ".join((material_pick or "").split())
    material_change = (material_is_known(material_pick)
                       and material_pick.lower() != (material_now or "").lower())

    # 소재(블록) 크기. 워킹스텝의 가공 형상 분류(slot · step · planar_face …)는 형상 둘레가 벽인지 소재 끝까지
    # 뚫렸는지로 정하므로 이 값이 있어야 한다. 비워 두면 형상 분류 · 크기 · 제거 체적 · 반경 절입은 기록하지 않는다.
    stock_now = _part_stock(part_name) if part_ready else None
    stock_key = f"{project_name}::{part_name}"
    s_x, s_y, s_z, s_o = st.columns([1, 1, 1, 1.3])
    stock_inputs = []
    for col, axis, label, idx in ((s_x, "x", "소재 크기 X (mm)", 0), (s_y, "y", "소재 크기 Y (mm)", 1),
                                  (s_z, "z", "소재 두께 Z (mm)", 2)):
        with col:
            stock_inputs.append(st.number_input(
                label, min_value=0.0, value=stock_now[idx] if stock_now else None, step=1.0, format="%g",
                placeholder="비워 두면 형상 분류 안 함", disabled=not part_ready,
                key=f"dl_stock_{axis}::{stock_key}",
                help="소재(블록)의 공작물 X·Y 방향 크기와 두께. 워킹스텝의 가공 형상(slot · step · planar_face …)을 "
                     "가르는 데 씁니다. 비워 두면 형상 분류 · 크기 · 제거 체적은 기록하지 않습니다."))
    with s_o:
        origin_options = ["corner", "center"]
        stock_origin = st.selectbox(
            "공작물 원점 (Z0 = 소재 윗면)", origin_options,
            index=origin_options.index(stock_now[3]) if stock_now else 0,
            format_func=lambda v: {"corner": "corner — 윗면 모서리 (X·Y 최소)", "center": "center — 윗면 가운데"}[v],
            disabled=not part_ready, key=f"dl_stock_origin::{stock_key}")
    stock_pick = normalize_stock(*stock_inputs, stock_origin)
    stock_change = stock_pick is not None and stock_pick != stock_now

    with col_j:
        job_labels, folder_by_label = _list_jobs(project_name, part_name) if part_ready else ([], {})
        job_choice = st.selectbox(
            "가공 차수 (Job)",
            options=[NEW_JOB_LABEL] + job_labels,
            index=None,
            placeholder="선택 안 함 (CAD만 업로드)",
            disabled=not part_ready,
            key="dl_job",
            help="비워 두면 Part 레벨 CAD 파일만 업로드합니다.",
        )

    is_new_job = job_choice == NEW_JOB_LABEL
    existing_job_folder = folder_by_label.get(job_choice) if job_choice else None
    job_ready = bool(is_new_job or existing_job_folder)

    if not part_ready:
        st.info("프로젝트와 부품을 지정하면 업로드 창이 활성화됩니다.", icon=":material/lightbulb:")
    else:
        where = (f"신규 Job (번호 자동)" if is_new_job
                 else f"Job 폴더 `{existing_job_folder}`" if existing_job_folder
                 else "Part 레벨 (CAD 전용)")
        material_text = (f"소재 `{material_now}`" if material_now
                         else "소재 미등록" if part_known else "새 부품")
        material_text += f", {_stock_text(stock_now)}" if stock_now else ", 소재 크기 미입력"
        st.success(f"**대상** · 프로젝트 `{project_name}` / 부품 `{part_name}` ({material_text}) / {where}",
                   icon=":material/target:")

        if material_change or stock_change:
            notes = []
            if material_change:
                notes.append(f"소재를 `{material_now}` → `{material_pick}` 로 바꿉니다." if material_now
                             else f"소재를 `{material_pick}` 로 등록합니다.")
            if stock_change:
                notes.append(f"소재 크기를 {_stock_text(stock_pick)} 로 저장하고 이 부품의 워킹스텝 가공 형상을 "
                             "다시 판단합니다.")
            note = " ".join(notes)
            if not part_known:
                st.caption(f"{note} 업로드할 때 새 부품과 함께 저장됩니다.")
            else:
                c_note, c_btn = st.columns([4, 1], vertical_alignment="center")
                with c_note:
                    st.caption(f"{note} 업로드할 때 함께 저장되며, 파일 없이 바꾸려면 **소재 정보만 저장**을 누르세요.")
                with c_btn:
                    if st.button("소재 정보만 저장", key="dl_btn_material", width="stretch",
                                 icon=":material/save:"):
                        flash = []
                        try:
                            if material_change:
                                saved = _save_part_material(project_name, part_name, material_pick)
                                flash.append(f"소재를 `{saved}` 로 저장했습니다." if saved else "바뀐 소재가 없습니다.")
                            if stock_change:
                                changed, resynced, kept = _save_part_stock(project_name, part_name, stock_pick)
                                flash.append(_stock_saved_text(stock_pick, resynced, kept) if changed
                                             else "바뀐 소재 크기가 없습니다.")
                        except Exception as e:
                            st.error(f"소재 정보를 저장하지 못했습니다: {e}")
                        else:
                            load_data.clear()       # 목록·기본값이 60초 캐시라 비워야 바로 보인다
                            st.session_state["dl_material_flash"] = f"부품 `{part_name}`: " + " ".join(flash)
                            st.rerun()
        else:
            if part_known and not material_now:
                st.caption("이 부품은 소재가 아직 등록되지 않았습니다. 위 **소재** 칸에서 고르거나 새로 입력하세요.")
            if not stock_now and stock_pick is None:
                st.caption("소재 크기(X · Y · Z)를 넣으면 워킹스텝의 가공 형상(slot · step · planar_face …)을 판단합니다. "
                           "비워 두면 형상 분류 · 크기 · 제거 체적 · 반경 절입은 기록하지 않습니다.")

    st.markdown("---")

    # ------------------------------------------------------------------ 데이터 업로드
    st.markdown("#### 데이터 업로드")

    # --- Part 레벨: CAD ---
    st.markdown("##### :material/view_in_ar: Part 레벨")
    st.caption("CAD 모델 파일(STL/STEP)은 Job 단위가 아닌 Part 단위에 귀속됩니다. (최대 15MB)")

    cad_existing_name = None
    if part_ready:
        cad_dir_check = os.path.join(base_raw_dir, project_name, part_name, job_layout.CAD_DIR)
        if os.path.exists(cad_dir_check):
            hits = [f for f in os.listdir(cad_dir_check)
                    if f.lower().endswith(('.stl', '.step', '.stp'))]
            if hits:
                cad_existing_name = hits[0]

    file_cad = _uploader("CAD 파일 (.stl, .step, .stp) (1개) - 15MB 제한", "uploader_cad",
                         types=["stl", "step", "stp"], done_name=cad_existing_name,
                         disabled=not part_ready)

    if cad_existing_name:
        with st.expander(f"기존 CAD 모델 3D 뷰어 ({cad_existing_name}) - 360° 회전 / 메시 모드",
                         expanded=False, icon=":material/visibility:"):
            render_cad_viewer(part_name, height=460)

    # --- Job 레벨: 가공 데이터 ---
    # 가공 요약은 TDMS(CNC 채널) + NC 로 계산한다. 예전에 요약값을 주던 장비 XML 은 더 받지 않는다
    # (장비가 수집 폴더에 XML 을 직접 떨어뜨리면 수집기가 보관하고 빈 칸만 채운다 — xml_parser).
    st.markdown("##### :material/precision_manufacturing: Job 레벨")
    if part_ready and not job_ready:
        st.caption("가공 차수(Job)를 선택하거나 '새 Job 생성'을 고르면 아래 업로더가 열립니다.")
    else:
        st.caption("가공 요약은 **TDMS**(가공 시작·종료·절삭시간·부하)와 **NC**(절삭 이동거리·워킹스텝)로 "
                   "계산합니다. **새 Job 은 두 파일이 모두 필요합니다.** 공정계획을 따르는 Job 은 워킹스텝이 계획에서 "
                   "오므로 NC 가 없어도 됩니다. NC 는 최대 15MB.")

    existing_files_info = {}
    existing_job_pk = None
    if existing_job_folder:
        existing_files_info = _existing_files(
            os.path.join(base_raw_dir, project_name, part_name, existing_job_folder))
        existing_job_pk = _job_id_of(project_name, part_name, existing_job_folder)

    off = not job_ready
    job_plan = render_job_plan(project_name, part_name, existing_job_pk,
                               existing_job_folder and f"{project_name}/{part_name}/{existing_job_folder}", disabled=off)
    col_f1, col_f2 = st.columns(2)
    with col_f1:
        st.markdown("**필수**")
        file_tdms = _uploader("TDMS 센서·CNC 기록 (.tdms) (1개)", "uploader_tdms",
                              types=["tdms"], done_name=existing_files_info.get('tdms'), disabled=off)
        file_nc = _uploader("NC 가공코드 (.nc) (1개) - 15MB 제한" + (" · 공정계획이 있어 선택" if job_plan.follows else ""), "uploader_nc",
                            types=["nc"], done_name=existing_files_info.get('nc'), disabled=off)
    with col_f2:
        st.markdown("**선택**")
        file_log = _uploader("장비 로그 (.log) (1개)", "uploader_log",
                             types=["log"], done_name=existing_files_info.get('log'), disabled=off)
        file_roughness = _uploader("표면 조도 데이터 (.csv) (여러 개)", "uploader_roughness",
                                   types=["csv"], multiple=True, disabled=off)
        file_others = _uploader("기타 참고용 파일 (여러 개)", "uploader_others",
                                multiple=True, disabled=off)
    if job_ready:
        st.caption("장비 로그는 장비가 계산한 값(채터 수준·소리·절삭계수 추정 등)을 남기고 싶을 때만 올리면 됩니다. "
                   "회전수·이송·부하 요약은 TDMS 로 계산합니다.")
        _render_program_check(file_tdms, file_nc, existing_job_pk, job_plan)

    # ------------------------------------------------------------ 사용 공구
    tool_picks = (_render_tool_section(file_nc, existing_job_pk, off, job_plan, stock=stock_pick or stock_now)
                  if job_ready else {})

    # ------------------------------------------------------------ 가공 기록 입력
    st.markdown("---")
    st.markdown("#### 가공 기록")

    worker_name = current_worker_name()
    if job_ready:
        st.caption(f"작업자는 로그인 계정에서 자동으로 기록됩니다 — **{worker_name}** · "
                   "**빈 칸은 기존 값을 그대로 둡니다.**")
    else:
        st.caption("Job 을 지정하면 이 값들을 함께 기록할 수 있습니다. (CAD 단독 업로드에는 해당 없음)")

    meta = {}
    m1, m2, m3 = st.columns(3)
    with m1:
        st.markdown("**메타데이터**")
        meta["machining_type"] = st.text_input(
            "가공 종류", key="dl_machining_type", disabled=off,
            placeholder="예: 황삭 / 정삭")
        st.markdown("**환경**")
        meta["temperature"] = _to_float(st.text_input("온도 (℃)", key="dl_temp", disabled=off))
        meta["humidity"] = _to_float(st.text_input("습도 (%)", key="dl_hum", disabled=off))
        st.caption(f"비워 두면 가공 시작시각 기준 {weather_place_name()} 외기 온습도와 날씨가 자동으로 "
                   "기록됩니다 (가공 시각부터 반나절쯤 지나 반영). 직접 적은 값이 우선합니다.")
    with m2:
        st.markdown("**관찰**")
        meta["chip_shape"] = st.text_input("칩 형태", key="dl_chip", disabled=off)
        meta["abnormal_noise"] = st.text_input("이상 소음", key="dl_noise", disabled=off)
        meta["free_memo"] = st.text_area("수기 메모", key="dl_memo", disabled=off, height=110)
    with m3:
        st.markdown("**품질 점검**")
        meta["dimension_tolerance"] = st.text_input("치수 및 공차", key="dl_dim", disabled=off)
        # Ra/Rz 는 조도 CSV 를 올리면 파서가 측정값 평균으로 채운다.
        # 여기 적은 값은 그것을 덮어쓰므로, 비워 두는 것이 기본이다.
        meta["roughness_ra"] = _to_float(st.text_input(
            "표면조도 Ra (μm)", key="dl_ra", disabled=off,
            help="비워 두면 조도 CSV 에서 자동 계산됩니다. 값을 적으면 그 값이 우선합니다."))
        meta["roughness_rz"] = _to_float(st.text_input(
            "표면조도 Rz (μm)", key="dl_rz", disabled=off,
            help="비워 두면 조도 CSV 에서 자동 계산됩니다. 값을 적으면 그 값이 우선합니다."))
        meta["pass_fail"] = st.selectbox("합불 판정", ["", "PASS", "FAIL"],
                                         key="dl_pf", disabled=off)

    st.markdown("")
    submit_btn = st.button("업로드 및 파이프라인 전송", type="primary",
                           key="btn_submit_upload", disabled=not part_ready)

    if not submit_btn:
        return

    # ------------------------------------------------------------------ 검증 · 저장
    def check_size(file_obj, max_mb):
        if file_obj is None:
            return True
        files = file_obj if isinstance(file_obj, list) else [file_obj]
        return all(f.size <= max_mb * 1024 * 1024 for f in files)

    job_files = [file_tdms, file_nc, file_log, file_roughness, file_others]
    still_missing = missing_core_inputs(existing_files_info, file_tdms, file_nc, job_plan.follows) if job_ready else []

    if not check_size(file_nc, 15) or not check_size(file_cad, 15):
        st.error("오류: NC, CAD 파일은 15MB를 초과할 수 없습니다.")
        return
    if not job_ready:
        if not file_cad:
            st.error("오류: 업로드할 CAD 파일을 선택하세요. "
                     "(가공 데이터를 넣으려면 Job을 먼저 지정하세요)")
            return
    elif job_plan.problem:
        st.error(f"오류: {job_plan.problem}")
        return
    elif is_new_job and still_missing:
        # TDMS 나 NC 가 빠진 새 Job 은 가공 요약이 반쪽으로 남는다 (예전 XML 이 하던 역할을 둘이 나눠 맡는다).
        st.error(("오류: 새 Job 에는 TDMS 가 필요합니다. " if job_plan.follows else "오류: 새 Job 에는 TDMS 와 NC 가 모두 필요합니다. ")
                 + " · ".join(f"{label}(→ {role})" for label, role in still_missing) + " 이(가) 없습니다.")
        return
    elif not any(job_files) and not file_cad and not job_plan.changes:
        st.error("오류: 업로드할 파일을 최소 한 개 이상 선택해주세요.")
        return

    cad_dir = os.path.join(base_raw_dir, project_name, part_name, job_layout.CAD_DIR)
    target_job_dir = ""
    attr_job_id = None      # 가공 기록을 적을 Job (CAD 단독 업로드면 None)

    if is_new_job:
        from job_manager import create_upload_job
        from DB.database import SessionLocal

        db_s = SessionLocal()
        try:
            new_job = create_upload_job(db_s, project_name, part_name)
            attr_job_id, new_folder = new_job.job_id, new_job.source_folder
        except Exception as e:
            db_s.rollback()
            # 여기서 폴더 이름을 임의로 정하면 안 된다.
            # 예전에는 실패 시 폴더를 "1" 로 고정했는데, 이미 있는 Job 1 폴더에 남의 파일을
            # 덮어썼고 롤백으로 번호까지 밀려 실제 Job 은 2번이 됐다. 만들지 않고 멈춘다.
            st.error(f"오류: 신규 Job 을 만들지 못해 업로드를 중단했습니다. ({e})")
            return
        finally:
            db_s.close()

        target_job_dir = os.path.join(base_raw_dir, *new_folder.split("/"))
        os.makedirs(target_job_dir, exist_ok=True)
    elif existing_job_folder:
        target_job_dir = os.path.join(base_raw_dir, project_name, part_name, existing_job_folder)
        os.makedirs(target_job_dir, exist_ok=True)
        attr_job_id = _job_id_of(project_name, part_name, existing_job_folder)

    # 공정계획은 다른 파일보다 먼저 놓는다. 수집기가 계획을 먼저 읽으면 NC 로 워킹스텝을 만들었다가 바꾸는 일이 없다.
    # Job 을 계획에 연결하는 것도 이 파일을 읽은 수집기다 (화면은 job.workplan_id 를 적지 않는다).
    if job_plan.changes:
        from parsers.stepnc_xml_parser import put_plan_in_job
        try:
            put_plan_in_job(new_folder if is_new_job else f"{project_name}/{part_name}/{existing_job_folder}",
                            job_plan.chosen.raw, job_plan.file_name)
        except (OSError, ValueError) as e:
            st.error(f"오류: 공정계획 파일을 Job 폴더에 두지 못해 업로드를 중단했습니다. ({e})"
                     + (f" Job {attr_job_id} 은(는) 만들어져 있으니 다시 올릴 때 그 Job 을 고르세요." if is_new_job else ""))
            return

    # 소재는 부품에 붙는다. 파일을 놓기 전에 적어 둔다 — 장비가 수집 폴더에 XML 을 떨어뜨려도 사람이 정한
    # 소재가 이미 있어 XML 의 MaterialCode 가 덮어쓰지 않는다(비어 있을 때만 채움). 부품이 아직 없으면
    # (CAD 만 올리는 새 부품) 여기서 만들어지고, 뒤이어 들어오는 CAD 가 이름으로 찾아 쓴다.
    material_written = None
    if material_change:
        try:
            material_written = _save_part_material(project_name, part_name, material_pick)
        except Exception as e:
            st.warning(f"소재를 저장하지 못했습니다 (파일 업로드는 계속합니다): {e}")
    # 소재 크기도 파일을 놓기 전에 적는다 — 수집기가 NC 를 읽을 때 이 값으로 가공 형상을 판단한다.
    # 이미 들어간 이 부품의 워킹스텝도 새 소재 크기로 다시 판단한다.
    stock_written = None
    if stock_change:
        try:
            changed, resynced, kept = _save_part_stock(project_name, part_name, stock_pick)
            stock_written = _stock_saved_text(stock_pick, resynced, kept) if changed else None
        except Exception as e:
            st.warning(f"소재 크기를 저장하지 못했습니다 (파일 업로드는 계속합니다): {e}")

    # 공구 지정은 파일을 놓기 전에 기록한다. 수집기는 이 테이블을 건드리지 않지만, 먼저 적어 두면
    # 파일 저장 중에 화면이 끊겨도 사람이 고른 내용은 남는다.
    tool_written = []
    if attr_job_id is not None and tool_picks:
        try:
            with engine.begin() as conn:
                tool_written = ta.save_assignments(conn, attr_job_id, tool_picks, assigned_by=worker_name)
        except Exception as e:
            st.warning(f"공구 지정을 기록하지 못했습니다 (파일 업로드는 계속합니다): {e}")

    def save_file(uploaded_file, dest_dir):
        if not uploaded_file:
            return 0
        with open(os.path.join(dest_dir, uploaded_file.name), "wb") as f_out:
            f_out.write(uploaded_file.getbuffer())
        return 1

    saved_count = int(job_plan.changes)

    if file_cad:
        os.makedirs(cad_dir, exist_ok=True)
        saved_count += save_file(file_cad, cad_dir)

    if target_job_dir:
        # 자료 종류별 하위 폴더에 바로 넣는다 (수집기가 옮길 필요가 없도록).
        # NC 를 TDMS 보다 먼저 놓는다. 수집기는 들어온 순서로 처리하므로 TDMS 변환이 NC 를 바로 찾고,
        # 'NC 없이 판별 -> NC 도착 뒤 다시 판별' 하는 두 번째 변환(수백 MB 를 한 번 더 읽음)이 생기지 않는다.
        for uploaded, kind in (
            (file_nc, job_layout.NC_DIR),
            (file_tdms, job_layout.TDMS_DIR),
            (file_log, job_layout.LOG_DIR),
        ):
            if uploaded:
                saved_count += save_file(
                    uploaded, job_layout.subdir_path(target_job_dir, kind, create=True))

        for files, kind in ((file_roughness, job_layout.ROUGHNESS_DIR),
                            (file_others, job_layout.ETC_DIR)):
            if files:
                dest = job_layout.subdir_path(target_job_dir, kind, create=True)
                for uf in files:
                    saved_count += save_file(uf, dest)

    # 가공 기록(메타데이터·환경·품질)과 작업자 이름을 같은 Job 에 적는다.
    attr_written = []
    if attr_job_id is not None:
        try:
            attr_written = _save_job_attributes(attr_job_id, worker_name, meta, is_new_job)
        except Exception as e:
            st.warning(f"파일은 저장했지만 가공 기록을 쓰지 못했습니다: {e}")

    # 목록 조회는 60초 캐시라(common.load_data), 비우지 않으면 방금 만든 프로젝트·부품·Job 이
    # 한동안 드롭다운에 나타나지 않는다.
    st.cache_data.clear()

    msg_dir = target_job_dir if target_job_dir else cad_dir
    st.success(f"성공적으로 {saved_count}개의 파일을 업로드했습니다! (메인 폴더: {msg_dir})")
    if is_new_job and os.path.basename(target_job_dir) != str(attr_job_id):
        st.info(f"Job `{attr_job_id}` 의 폴더 번호는 `{os.path.basename(target_job_dir)}` 입니다. "
                f"`{attr_job_id}` 번 폴더는 이미 쓰고 있어 비어 있는 다음 번호를 썼습니다.",
                icon=":material/folder:")
    if job_plan.changes:
        st.success(f"공정계획: 수집기가 파일을 읽으면 이 Job 이 `{job_plan.program}` 계획에 연결됩니다.",
                   icon=":material/assignment:")
    if material_written:
        st.success(f"소재 반영: 부품 `{part_name}` → `{material_written}`", icon=":material/category:")
    if stock_written:
        st.success(stock_written, icon=":material/straighten:")
    if attr_written:
        st.success("가공 기록 반영: " + " · ".join(attr_written), icon=":material/edit_note:")
    if tool_written:
        st.success("공구 지정 반영: " + " · ".join(format_tool_code(n) or str(n) for n in tool_written),
                   icon=":material/build:")
    if target_job_dir and still_missing:
        # 기존 Job 에 다른 자료만 덧붙인 경우: 막지는 않지만 요약이 아직 반쪽임을 알린다
        st.warning("이 Job 에는 아직 " + " · ".join(f"**{label}**" for label, _ in still_missing)
                   + " 이(가) 없습니다. 올리면 "
                   + " · ".join(role for _, role in still_missing) + " 이(가) 계산됩니다.",
                   icon=":material/warning:")
    st.info("데이터가 계층형 폴더에 저장되었으며, 백엔드 Watchdog에 의해 파이프라인 처리가 시작됩니다.")
