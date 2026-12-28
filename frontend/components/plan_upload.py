"""공정계획(STEP-NC XML) 화면 조각 — '데이터 삽입' 의 선등록 화면과, Job 이 따를 계획을 고르는 자리.

검사 · 저장 · 예고의 규칙은 backend/parsers/stepnc_xml_parser.py 에 있다. 여기서는 결과를 보여 주고, 사람이 고른 계획
파일을 정해진 폴더에 놓는다. Job 과 계획의 연결(job.workplan_id)은 화면이 적지 않는다. 수집기가 Job 폴더의 파일을 읽고
연결한다. 그래야 보관소에서 복원해도 같은 연결이 된다.
"""
import os
import re
from dataclasses import dataclass

import pandas as pd
import streamlit as st
from sqlalchemy import text

from .common import engine, load_data, per_upload, records
from .master_tree import stock_text, tool_text, workingstep_table

import job_layout  # noqa: E402  (common 이 backend 를 sys.path 에 올린 뒤에 불러온다)
import parsers.stepnc_xml_parser as stepnc  # noqa: E402
import tool_assignment as ta  # noqa: E402
from DB.models import Part  # noqa: E402
from job_manager import canonical_material  # noqa: E402
from natural_sort import natural_sorted  # noqa: E402
from tool_codes import format_tool_code  # noqa: E402
from vault_manager import get_abs_raw_data_path  # noqa: E402

FLASH_KEY = "pu_flash"        # 등록한 뒤 다시 그린 화면의 맨 위에 보일 결과 (문장, 확인할 곳 목록)
KEEP, REGISTERED, ATTACH = "keep", "registered", "attach"


# ---------------------------------------------------------------------------
# 읽기
# ---------------------------------------------------------------------------
def _session():
    from DB.database import SessionLocal
    return SessionLocal()


def _checked(data):
    """(StepNcPlan, None) 이나 (None, StepNcPlanError)."""
    try:
        return stepnc.read_plan(data), None
    except stepnc.StepNcPlanError as e:
        return None, e


def _read_upload(upload):
    return per_upload("pu_plans", upload, lambda u: _checked(u.getvalue()), keep=2, spinner="공정계획을 검사하는 중입니다…")


def _show_error(error):
    """받을 수 없는 파일의 까닭. problems 에는 고칠 곳이 줄 번호와 함께 들어 있다."""
    st.error(f"공정계획으로 받을 수 없습니다 — {error.summary}", icon=":material/error:")
    if error.problems:
        st.markdown("\n".join(f"- {problem}" for problem in error.problems))


def _registered_plans(project_name, part_name):
    """부품에 등록된 공정계획 {workplan_id: 행}. 프로그램 이름의 자연 정렬 순서."""
    rows = records(load_data("""
        SELECT w.workplan_id, w.program_code, w.setup_name, w.plan_version, w.plan_xml_hash, a.stepnc_xml_raw_path,
               COUNT(j.job_id) AS jobs
        FROM workplan w
        JOIN part p ON p.part_code = w.part_code
        LEFT JOIN workplan_file_archive a ON a.workplan_id = w.workplan_id
        LEFT JOIN job j ON j.workplan_id = w.workplan_id
        WHERE p.project_code = :project AND p.part_name = :part AND w.plan_source = 'STEPNC_XML'
        GROUP BY w.workplan_id, w.program_code, w.setup_name, w.plan_version, w.plan_xml_hash, a.stepnc_xml_raw_path
        ORDER BY w.workplan_id
    """, params={"project": project_name, "part": part_name}))
    return {int(row["workplan_id"]): row for row in natural_sorted(rows, key=lambda row: row["program_code"])}


def _plan_label(row):
    """'O0911 · SETUP_TOP · v1.0 · WP_O0911_TOP.xml · Job 2건 (ID 12)'."""
    name = os.path.basename(row["stepnc_xml_raw_path"] or "")
    words = [w for w in (row["program_code"], row["setup_name"], row["plan_version"], name) if w]
    return " · ".join([*words, f"Job {int(row['jobs'])}건"]) + f" (ID {int(row['workplan_id'])})"


def _original(row):
    """등록된 계획의 원문을 DB 에서 읽는다. (StepNcPlan, None) 이나 (None, 까닭). 읽은 것은 세션에 하나만 둔다."""
    key = (int(row["workplan_id"]), row["plan_xml_hash"])
    kept = st.session_state.get("pu_original")
    if kept is None or kept[0] != key:
        try:
            with _session() as db:
                plan, error = _checked(stepnc.export_workplan_to_stepnc_xml(db, key[0]))
        except stepnc.StepNcPlanError as e:
            plan, error = None, e
        if plan is not None and plan.plan_xml_hash != key[1]:        # 목록은 60초까지 예전 것이다. 그 사이 수정본으로 바뀌었다
            return None, "이 계획의 내용이 방금 바뀌었습니다. 화면을 새로 고친 뒤 다시 고르세요."
        kept = st.session_state["pu_original"] = (key, plan, error)
    _key, plan, error = kept
    return plan, None if error is None else f"보관된 원문을 읽을 수 없습니다: {error.summary}"


# ---------------------------------------------------------------------------
# 미리보기
# ---------------------------------------------------------------------------
def _notices(plan, project_name, part_name):
    """계획과 고른 부품이 어긋나는 점. 저장을 막지는 않는다."""
    notes = []
    for subject, written, picked in (("프로젝트는", plan.project_code, project_name), ("부품은", plan.part_name, part_name)):
        if written and written.lower() != picked.lower():
            notes.append(f"XML 에 적힌 {subject} `{written}` 인데 고른 {subject} `{picked}` 입니다. 고른 쪽에 넣습니다.")
    with _session() as db:
        part = db.query(Part).filter(Part.part_name == part_name).first()
        if part is not None:
            notes += filter(None, (stepnc.stock_difference(part, plan),
                                   stepnc.material_difference(part, canonical_material(db, plan.material))))
        if plan.stock is None and (part is None or not part.stock_x):
            notes.append("소재 크기가 계획에도 부품에도 없습니다. 위 소재 크기 칸이나 계획의 its_boundary_geometry 에 적어 주세요.")
    return notes + list(plan.warnings)


def _stock_cell(plan):
    return stock_text(*plan.stock) if plan.stock else None


def _summary_line(plan):
    tools = " · ".join(format_tool_code(n) if n else "번호 없음" for n in ta.tools_called_in_plan(plan.steps))
    return (f"프로그램 `{plan.program_code}` · 형상 {_feature_count(plan)}개 · 워킹스텝 {len(plan.steps)}개 · 공구 {tools} · "
            f"소재 {_stock_cell(plan) or '크기 없음'}")


def _feature_count(plan):
    return len({step["feature_id_ref"] for step in plan.steps} - {None})


def _planned_text(tools):
    return " / ".join(tool_text(None, tool.get("iso14649_class"), tool.get("cutter_diameter"), tool.get("number_of_teeth"))
                      for tool in tools)


def _tool_match_table(plan, tools):
    """T번호마다 계획의 공구와 지금 장착된 공구. tools: tool_assignment.load_tools."""
    mounted, rows = ta.auto_tool_ids(tools), []
    for number, info in ta.tools_called_in_plan(plan.steps).items():
        tool = tools.get(mounted.get(number)) if number else None        # 0번은 번호를 모르는 스텝이다
        same, why = ta.compare_with_plan(info["planned"], tool)
        if number == 0:
            verdict = "공구 번호 없음"
        elif tool is None:
            verdict = "장착된 공구 없음"
        else:
            verdict = {True: "일치", False: f"다름 — {why}", None: "비교할 제원 없음"}[same]
        rows.append({"T번호": format_tool_code(number) if number else "-", "워킹스텝 수": info["steps"],
                     "계획의 공구": _planned_text(info["planned"]) or "-",
                     "지금 장착된 공구": ta.tool_label(tool) if tool else "-", "비교": verdict})
    return pd.DataFrame(rows)


def _step_table(plan, tools):
    """'계층형 마스터 데이터' 와 같은 워킹스텝 표. 공구 칸은 저장하면 이어질 공구(같은 T번호로 장착된 공구)다."""
    mounted, rows = ta.auto_tool_ids(tools), []
    for step in plan.steps:
        tool = (tools.get(mounted.get(step["tool_number"])) if step["xml_tool_code"] else None) or {}
        rows.append({**step, **{column: tool.get(column) for column in ("iso14649_class", "cutter_diameter", "number_of_teeth")}})
    return workingstep_table(pd.DataFrame(rows).rename(columns={
        "step_order": "순서", "spindle_speed": "주축회전수 (RPM)", "feed_rate": "이송속도 (mm/min)",
        "depth_of_cut": "축방향 절입 ap (mm)", "radial_cutting_depth": "반경 절입 ae (mm)", "pass_count": "패스 수",
        "cutting_distance": "절삭 길이 (mm)", "removed_volume": "제거 체적 (mm³)"}), plan=True)


def _load_tools():
    with engine.connect() as conn:
        return ta.load_tools(conn)


def _show_notices(notes):
    if notes:
        st.warning("확인해 주세요.\n\n" + "\n".join(f"- {note}" for note in notes), icon=":material/warning:")


def _show_plan(plan):
    """저장하기 전의 미리보기. 소재 크기는 잘못 적으면 형상 판단이 모두 달라지므로 크게 보인다."""
    c_stock, c_feature, c_step, c_program = st.columns([2.4, 1, 1, 1.4])
    if plan.stock:                        # 원점까지 한 줄에 크게 적으면 칸을 넘어 잘린다
        x, y, z, origin = plan.stock
        c_stock.metric(f"소재 크기 (mm) · 원점 {origin}", f"{x:g} × {y:g} × {z:g}")
    else:
        c_stock.metric("소재 크기", "없음")
    c_feature.metric("형상", f"{_feature_count(plan)}개")
    c_step.metric("워킹스텝", f"{len(plan.steps)}개")
    c_program.metric("프로그램", plan.program_code)
    words = [f"소재 {plan.material}" if plan.material else None, f"셋업 {plan.setup_name}" if plan.setup_name else None,
             f"버전 {plan.version}" if plan.version else None]
    if any(words):
        st.caption(" · ".join(filter(None, words)))
    tools = _load_tools()
    st.markdown("**공구**")
    st.dataframe(_tool_match_table(plan, tools), width="stretch", hide_index=True)
    st.markdown("**워킹스텝**")
    st.dataframe(_step_table(plan, tools), width="stretch", hide_index=True)


# ---------------------------------------------------------------------------
# 공정계획 선등록
# ---------------------------------------------------------------------------
def _name_problem(label, name, column):
    """폴더와 DB 에 넣을 수 없는 새 이름이면 그 까닭."""
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith("."):
        return f'{label} 이름에는 < > : " / \\ | ? * 를 쓸 수 없고 마침표로 끝낼 수 없습니다: {name}'
    if len(name) > column.type.length:
        return f"{label} 이름이 너무 깁니다 (최대 {column.type.length}자)"
    return None


def _target_problem(db, project_name, part_name):
    """고른 프로젝트 · 부품에 계획을 넣을 수 없으면 그 까닭."""
    part = db.query(Part).filter(Part.part_name == part_name).first()
    if part is None:
        return (_name_problem("프로젝트", project_name, Part.__table__.c.project_code)
                or _name_problem("부품", part_name, Part.__table__.c.part_name))
    if part.project_code and part.project_code.lower() != project_name.lower():
        return (f"부품 `{part.part_name}` 은(는) 프로젝트 `{part.project_code}` 에 등록돼 있습니다. "
                f"프로젝트를 `{part.project_code}` 로 고르거나 다른 부품 이름을 쓰세요.")
    return None


def _forecast_text(told, file_name):
    """저장하면 어떻게 될지 한두 문장으로."""
    if told.outcome == "existing":
        words = [f"이미 등록된 계획과 내용이 같습니다 (Workplan {told.workplan_id})."
                 + (" 바뀌는 것이 없습니다." if told.in_folder else " 등록 내용은 그대로 두고 원본 파일만 폴더에 다시 둡니다.")]
    elif told.outcome == "replaced":
        words = [f"`{file_name}` 이름으로 등록된 기존 계획(Workplan {told.workplan_id}, 연결된 Job 없음)을 이 내용으로 바꿉니다."]
    elif told.kept_jobs:
        words = [f"`{file_name}` 이름으로 등록된 기존 계획은 Job {told.kept_jobs}건이 쓰고 있어 그대로 두고, 이 내용을 새 계획으로 더합니다."]
    else:
        words = ["새 계획으로 등록합니다."]
    if told.dropped:
        words.append(f"`{file_name}` 이름으로 등록돼 있던, 아직 가공하지 않은 계획({', '.join(told.dropped)})은 지워집니다.")
    if told.overwrites:
        words.append(f"폴더에 있는, 등록되지 않은 같은 이름의 파일 `{file_name}` 을(를) 덮어씁니다.")
    if told.same_program:
        words.append(f"프로그램 이름이 같고 내용이 다른 계획 {told.same_program}개는 나란히 남습니다.")
    return " ".join(words)


_SAVED = {"created": "새 공정계획으로 등록했습니다", "replaced": "기존 계획을 이 내용으로 바꿨습니다",
          "existing": "이미 등록된 계획입니다. 원본 파일을 폴더에 두었습니다"}


def _use_names_in_xml(plan):
    """프로젝트 · 부품 칸을 XML 에 적힌 이름으로 채운다 (단추를 누르면 다시 그리기 전에 불린다)."""
    st.session_state["dl_project"], st.session_state["dl_part"] = plan.project_code, plan.part_name


def render_plan_registration(project_name, part_name):
    """TDMS 없이 공정계획 XML 만 먼저 등록한다. 부품이 없으면 함께 만들고, Job 은 만들지 않는다."""
    message, notes = st.session_state.pop(FLASH_KEY, (None, ()))
    if message:
        st.success(message, icon=":material/check_circle:")
        _show_notices(notes)
    upload = st.file_uploader("공정계획 XML (.xml, ISO 14649 표준 또는 기존 `<step_nc_plan>`)", type=["xml"], key="uploader_plan_only")
    if upload is None:
        st.caption("가공하기 전에 계획을 넣어 두면, 나중에 가공 데이터를 올릴 때 이 계획을 골라 NC 없이도 Job 을 만들 수 있습니다.")
        return
    plan, error = _read_upload(upload)
    if error is not None:
        _show_error(error)
        return
    if not (project_name and part_name):
        if plan.project_code and plan.part_name:
            c_note, c_button = st.columns([4, 1.4], vertical_alignment="center")
            c_note.info(f"XML 에 적힌 대상은 프로젝트 `{plan.project_code}` / 부품 `{plan.part_name}` 입니다.", icon=":material/lightbulb:")
            c_button.button("XML 의 이름으로 채우기", key="pu_btn_names", width="stretch", on_click=_use_names_in_xml, args=(plan,))
        else:
            st.info("위에서 프로젝트와 부품을 지정하세요.", icon=":material/lightbulb:")
        _show_plan(plan)
        return

    with _session() as db:
        problem = _target_problem(db, project_name, part_name)
        told = None if problem else stepnc.foresee_plan(db, plan, project_name, part_name, upload.name)
    if problem:
        st.error(problem, icon=":material/error:")
    else:
        st.info(f"**저장하면** · {_forecast_text(told, told.in_folder or upload.name)}", icon=":material/event_note:")
        _show_notices(_notices(plan, project_name, part_name))
    nothing_to_do = told is not None and told.outcome == "existing" and told.in_folder
    if st.button("공정계획 등록", type="primary", key="btn_submit_plan", icon=":material/save:", disabled=bool(problem or nothing_to_do)):
        _register(plan, upload.name, project_name, part_name, told)
    _show_plan(plan)


def _register(plan, file_name, project_name, part_name, told):
    try:
        with st.spinner("공정계획을 저장하는 중입니다…"):
            result = stepnc.register_plan(plan.raw, file_name, project_name, part_name)
    except Exception as e:
        st.error(f"공정계획을 등록하지 못했습니다: {e} — 폴더에 파일이 저장됐다면 수집기가 다시 넣습니다.", icon=":material/error:")
        return
    # 수집기가 같은 파일을 먼저 넣었으면 결과는 '이미 있음' 이다. 사람에게는 예고한 일이 일어난 것이다
    outcome = told.outcome if result.outcome == "existing" else result.outcome
    st.session_state[FLASH_KEY] = (f"{_SAVED[outcome]}: `{plan.program_code}` (Workplan {result.workplan_id}, 부품 `{part_name}`).",
                                   [w for w in result.warnings if w not in plan.warnings])
    st.cache_data.clear()
    st.rerun()


# ---------------------------------------------------------------------------
# Job 이 따를 계획
# ---------------------------------------------------------------------------
@dataclass
class JobPlan:
    """화면에서 정한, 이 Job 이 따를 공정계획."""
    chosen: stepnc.StepNcPlan | None = None      # 이번에 고르거나 첨부한 계획
    file_name: str | None = None                 # Job 폴더 XML/ 에 둘 이름
    current: dict | None = None                  # 지금 따르는 계획: plan_xml_hash, program_code, workplan_id(아직 수집 전이면 None), plan
    problem: str | None = None                   # 이대로는 올릴 수 없는 까닭

    @property
    def changes(self):
        """올리면 Job 폴더에 계획 파일을 새로 두어야 하는지."""
        return self.chosen is not None and (self.current is None or self.current["plan_xml_hash"] != self.chosen.plan_xml_hash)

    @property
    def follows(self):
        """올린 뒤에 공정계획을 따르는 Job 인지. 그러면 워킹스텝은 계획에서 오고 NC 는 없어도 된다."""
        return self.chosen is not None or self.current is not None

    @property
    def program(self):
        return self.chosen.program_code if self.chosen else self.current["program_code"] if self.current else None

    def tools(self, conn, job_id):
        """계획이 부르는 공구 (tool_assignment.tools_called_in_plan 의 모양). 계획을 따르지 않으면 {}."""
        plan = self.chosen or (self.current or {}).get("plan")
        if plan is not None:
            return ta.tools_called_in_plan(plan.steps)
        if self.current is None:
            return {}
        planned = ta.planned_tools(conn, job_id)
        return {number: {**info, "planned": planned.get(number, [])}
                for number, info in ta.tools_in_job_workplan(conn, job_id).items()}


def _plan_in_folder(job_folder):
    """Job 폴더의 XML/ 에 놓여 있는 계획 (파일 이름, StepNcPlan). 없으면 None. 아직 수집되지 않은 Job 에서 본다."""
    folder = get_abs_raw_data_path(f"{job_folder}/{job_layout.XML_DIR}")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        path = os.path.join(folder, name)
        if name.lower().endswith(".xml") and stepnc.detect_xml_kind(path) == stepnc.STEPNC_PLAN:
            plan, _error = _checked(path)
            if plan is not None:
                return name, plan
    return None


def _current_plan(job_id, job_folder):
    """이 Job 이 지금 따르는 계획 (JobPlan.current). NC 를 따르면 None."""
    if job_id is None:
        return None
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT w.workplan_id, w.program_code, w.plan_xml_hash, a.stepnc_xml_raw_path FROM job j "
            "JOIN workplan w ON w.workplan_id = j.workplan_id "
            "LEFT JOIN workplan_file_archive a ON a.workplan_id = w.workplan_id "
            "WHERE j.job_id = :jid AND w.plan_source = 'STEPNC_XML'"), {"jid": job_id}).mappings().first()
    if row is not None:
        return {**row, "file_name": os.path.basename(row["stepnc_xml_raw_path"] or ""), "plan": None}
    found = _plan_in_folder(job_folder)
    return found and {"workplan_id": None, "program_code": found[1].program_code, "plan_xml_hash": found[1].plan_xml_hash,
                      "file_name": found[0], "plan": found[1]}


def render_job_plan(project_name, part_name, job_id, job_folder, disabled=False):
    """Job 이 따를 공정계획을 정하는 자리. JobPlan 을 돌려준다.

    job_id · job_folder('프로젝트/부품/번호')는 이미 있는 Job 일 때만 준다. 계획은 등록된 것에서 고르거나 XML 을 첨부하거나
    둘 중 하나다. Job 폴더에 계획이 둘이면 어느 쪽을 따르는지 알 수 없다.
    """
    st.markdown("**공정계획 (STEP-NC XML)** — 선택")
    if disabled:
        st.caption("Job 을 지정하면 등록된 공정계획을 고르거나 XML 을 첨부할 수 있습니다.")
        return JobPlan()
    job = JobPlan(current=_current_plan(job_id, job_folder))
    if job.current is not None:
        name = f" (`{job.current['file_name']}`)" if job.current["file_name"] else ""
        st.caption(f":material/check_circle: 이 Job 은 공정계획 `{job.current['program_code']}`{name} 을(를) 따릅니다."
                   + ("" if job.current["workplan_id"] else " 아직 수집되지 않았습니다."))
    how = st.radio("공정계획", (KEEP, REGISTERED, ATTACH), horizontal=True, key="dl_plan_from", label_visibility="collapsed",
                   format_func={KEEP: "그대로 둠" if job.current else "없음 (NC 로 워킹스텝을 만듦)",
                                REGISTERED: "등록된 계획에서 고르기", ATTACH: "XML 첨부"}.get)
    if how == REGISTERED:
        _choose_registered(job, project_name, part_name)
    elif how == ATTACH:
        _choose_attached(job, project_name, part_name)
    if job.chosen is None:
        return job

    st.caption(_summary_line(job.chosen))
    if not job.changes:
        st.caption("이미 이 계획을 따르고 있어 계획 파일은 그대로 둡니다.")
    elif job.current is not None:
        # 확인은 이 계획에만 쓴다. 다른 계획을 고르면 다시 받는다
        agreed = st.checkbox(f"이 Job 이 따르는 계획을 `{job.current['program_code']}` 에서 `{job.program}` (으)로 바꿉니다.",
                             key=f"dl_plan_swap::{job_id}::{job.chosen.plan_xml_hash}")
        job.problem = None if agreed else "계획을 바꾸려면 위 확인란을 누르세요."
    _show_notices(_notices(job.chosen, project_name, part_name))
    with st.expander("계획의 워킹스텝 보기", icon=":material/list_alt:"):
        st.dataframe(_step_table(job.chosen, _load_tools()), width="stretch", hide_index=True)
    return job


def _choose_registered(job, project_name, part_name):
    plans = _registered_plans(project_name, part_name)
    if not plans:
        st.caption("이 부품에 등록된 공정계획이 없습니다. 위의 **공정계획 선등록** 에서 먼저 넣거나 XML 을 첨부하세요.")
        job.problem = "따를 공정계획을 고르지 않았습니다."
        return
    picked = st.selectbox("등록된 공정계획", list(plans), index=None, placeholder="계획을 고르세요", label_visibility="collapsed",
                          format_func=lambda i: _plan_label(plans[i]), key=f"dl_plan_id::{project_name}::{part_name}")
    if picked is None:
        job.problem = "따를 공정계획을 고르지 않았습니다."
        return
    row = plans[picked]
    job.chosen, job.problem = _original(row)
    job.file_name = stepnc.plan_file_name(row["stepnc_xml_raw_path"], row["program_code"])
    if job.problem:
        st.error(job.problem, icon=":material/error:")


def _choose_attached(job, project_name, part_name):
    upload = st.file_uploader("공정계획 XML 첨부", type=["xml"], key="uploader_plan", label_visibility="collapsed")
    if upload is None:
        job.problem = "첨부할 공정계획 XML 을 고르지 않았습니다."
        return
    job.chosen, error = _read_upload(upload)
    job.file_name = upload.name
    if error is not None:
        job.problem = "첨부한 공정계획에 틀린 곳이 있습니다."
        _show_error(error)
        return
    same = [i for i, row in _registered_plans(project_name, part_name).items() if row["plan_xml_hash"] == job.chosen.plan_xml_hash]
    st.caption(f"이미 등록된 계획(Workplan {same[0]})과 내용이 같아 그 계획에 연결됩니다." if same
               else "이 부품에 없는 계획이라 함께 등록됩니다.")
