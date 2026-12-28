"""공구 마스터 화면 — ISO 14649 형식 공구 마스터 조회 · 교체 · 추가 · 내려받기.

공구 마스터는 파일 한 장으로 통째로 교체한다(backend/tool_inserter.py). 고치는 흐름은 '현재 공구 마스터 내려받기
→ 수정 → 업로드' 다. CSV 는 docs/tool_iso14649.csv 와 같은 형식이고, XML 은 국제 표준(ISO 14649-111, ISO 10303-28)
형식이다 (v3.3.7 까지의 <tool_catalog> 도 받는다). 인서트 · 홀더 · 추천 절삭조건과 열이 없는 표준 값은 XML 에만 있다.
공구 하나만 더할 때는 '공구 추가' 로 넣는다.
"""
import os
import tempfile
from datetime import datetime

import pandas as pd
import streamlit as st
from sqlalchemy import text

from .common import XML_FORMAT_HELP, XML_FORMATS, engine

FLASH_KEY = "tm_flash"        # 다시 그린 뒤 맨 위에 보일 결과 (문장, 확인할 곳 목록)
REFUSED_KEY = "tm_refused"    # 반영하지 못한 파일과 그 이유 (file_id, ImportResult)
ROUND_KEY = "tm_round"        # 반영할 때마다 1 씩 는다. 입력 칸의 key 에 붙여 올린 파일과 적은 값을 비운다

# 화면에 보일 열 이름. 순서는 tool_inserter.TOOL_COLUMNS 와 같다.
COLUMN_LABELS = {
    "tool_id": "ID",
    "tool_code": "T번호",
    "manufacturer": "제조사",
    "model_code": "형번",
    "iso14649_class": "ISO 14649 분류",
    "hand_of_cut": "절삭 방향",
    "cutter_diameter": "직경 Dc",
    "shank_diameter": "생크 Ds",
    "cutting_edge_length": "날장 Lc",
    "overall_length": "전장 OAL",
    "usable_length": "유효장 LU",
    "corner_radius": "코너 R",
    "point_angle": "선단각°",
    "approach_angle": "진입각°",
    "helix_angle": "비틀림각°",
    "number_of_teeth": "날 수",
    "tool_material": "재질",
    "coating_type": "코팅",
    "coolant_through": "내부 급유",
    "stock_count": "재고",
    "gauge_length": "게이지 길이",
    "memo": "비고",
}
# 확장 영역의 제목과 칸 이름 (docs/schemas/iso14649_tool_v1.xsd 2.1)
EXTENSION_LABELS = {
    "cutting_components": ("인서트", {
        "id": "번호", "insert_code": "인서트 형번", "corner_radius": "코너 R (mm)", "cutting_edge_length": "날장 (mm)",
        "thickness": "두께 (mm)", "edges_per_insert": "인서트당 날 수"}),
    "assembly": ("홀더", {"holder_type": "홀더 형번", "projection_length": "돌출 길이 (mm)"}),
    "recommended_cutting_data": ("추천 절삭조건", {
        "code": "소재", "vc": "Vc (m/min)", "fz": "fz (mm/tooth)", "ap": "ap (mm)"}),
    "standard_attributes": ("표준 전용 값", {}),          # 칸 이름은 tool_xml_v2.LABELS
}
# 분류가 없는 재고의 태그 (나머지 공구 종류는 iso14649_class 이름을 그대로 보인다)
UNCLASSIFIED_LABELS = {"cutting_component": "cutting_component (따로 보관하는 인서트)",
                       "unknown_tool": "unknown_tool (종류를 모르는 재고)"}
REQUIRED_WHEN_MOUNTED = ("cutter_diameter", "number_of_teeth")
MAX_PROBLEMS = 50


def _key(name):
    return f"{name}_{st.session_state.get(ROUND_KEY, 0)}"


def _done(message, notes=()):
    """반영한 결과를 남기고 화면을 처음 상태로 다시 그린다."""
    st.session_state[FLASH_KEY] = (message, list(notes))
    st.session_state[ROUND_KEY] = st.session_state.get(ROUND_KEY, 0) + 1
    st.session_state.pop(REFUSED_KEY, None)
    st.cache_data.clear()
    st.rerun()


def _show_flash():
    message, notes = st.session_state.pop(FLASH_KEY, (None, []))
    if message:
        st.success(message, icon=":material/check_circle:")
    if notes:
        st.warning("값을 다시 확인해 주세요.\n\n" + "\n".join(f"- {note}" for note in notes[:MAX_PROBLEMS]),
                   icon=":material/help:")


def _show_problems(message, problems):
    st.error(f"반영하지 않았습니다 — {message} 기존 공구 마스터는 그대로입니다.", icon=":material/error:")
    if problems:
        st.markdown("\n".join(f"- {p}" for p in problems[:MAX_PROBLEMS]))
    if len(problems) > MAX_PROBLEMS:
        st.caption(f"… 외 {len(problems) - MAX_PROBLEMS}곳")


def _archive_note(result):
    return "" if result.archived else " (보관소 보관본 저장은 실패 — 서버 로그 확인)"


# ---------------------------------------------------------------------------
# 파일로 교체
# ---------------------------------------------------------------------------
def _replace_with(uploaded, allow_drop_extensions):
    from tool_inserter import parse_and_insert_tools

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(uploaded.name)[1]) as tmp:
        tmp.write(uploaded.getbuffer())
    try:
        with st.spinner("공구 마스터를 교체하는 중입니다..."):
            return parse_and_insert_tools(tmp.name, allow_drop_extensions=allow_drop_extensions)
    finally:
        try:
            os.remove(tmp.name)
        except OSError:
            pass


def _import_section():
    st.caption("아래에서 내려받는 XML 이나 CSV 와 같은 형식의 파일(XML · CSV · XLSX)을 올리면 공구 마스터를 통째로 "
               "교체합니다. T번호가 있는 공구는 매거진 장착 공구, 비어 있으면 미장착 재고입니다. 인서트 · 홀더 · 추천 "
               "절삭조건은 XML 에만 적을 수 있고, CSV · XLSX 로 바꾸면 제원이 같은 공구에 그대로 남습니다.")

    uploaded = st.file_uploader("공구 마스터 파일 (.xml, .csv, .xlsx)", type=["xml", "csv", "xlsx"],
                                key=_key("tm_file_uploader"))
    if not uploaded:
        return

    st.warning(
        "기존 공구 마스터를 모두 지우고 이 파일 내용으로 교체합니다. 가공 이력의 공구 연결은 T번호 "
        "기준으로 다시 맺습니다. 다만 업로드 때 Job 마다 지정한 공구는 T번호가 아니라 지정 당시 제원으로 "
        "다시 찾으므로 그 Job 의 기록은 바뀌지 않습니다. 파일에 형식 오류가 한 곳이라도 있으면 아무것도 "
        "바꾸지 않습니다.",
        icon=":material/warning:",
    )
    # 확인란의 key 에 file_id 를 붙인다. 다른 파일을 올리면 동의를 다시 받는다.
    ready = st.checkbox("기존 공구 마스터를 지우고 교체하는 데 동의합니다.", key=f"tm_chk_replace_{uploaded.file_id}")

    refused_file, refused = st.session_state.get(REFUSED_KEY, (None, None))
    drop_extensions = False
    if refused_file == uploaded.file_id:
        _show_problems(refused.message, refused.problems)
        if refused.lost:
            drop_extensions = st.checkbox(
                f"위 공구 {len(refused.lost)}개의 인서트 · 홀더 · 추천 절삭조건을 버리고 교체합니다.",
                key=f"tm_chk_drop_{uploaded.file_id}")
            ready = ready and drop_extensions

    if not st.button("업로드한 파일로 공구 마스터 교체", type="primary", key="tm_btn_sync", disabled=not ready):
        return
    result = _replace_with(uploaded, drop_extensions)
    if not result.ok:
        st.session_state[REFUSED_KEY] = (uploaded.file_id, result)
        st.rerun()

    message = (f"공구 마스터를 교체했습니다: {result.inserted}건 (장착 {result.mounted} · 미장착 {result.unmounted}). "
               f"가공 이력 공구 연결 {result.linked}건 · 미연결 {result.unlinked}건.")
    if result.job_linked or result.job_unlinked:
        message += (f" Job 별 지정 공구 {result.job_linked}건 다시 연결 · {result.job_unlinked}건은 새 마스터에 "
                    f"같은 제원이 없어 지정 당시 제원으로만 남음.")
    if result.extensions_kept:
        message += f" 공구 {result.extensions_kept}개의 인서트 · 홀더 · 추천 절삭조건을 이어받았습니다."
    _done(message + _archive_note(result), result.doubts)


# ---------------------------------------------------------------------------
# 공구 추가
# ---------------------------------------------------------------------------
def _cell_input(kind, column, default):
    """칸 하나의 입력란을 그리고, 적은 값을 CSV 에 적는 글자로 돌려준다."""
    from tool_inserter import _DECIMAL_COLUMNS, _INTEGER_COLUMNS, _STRING_LIMITS, HAND_OF_CUT_VALUES, _cell_text

    label, key = COLUMN_LABELS[column], _key(f"tm_add_{kind}_{column}")
    if column in _DECIMAL_COLUMNS and not column.endswith("_angle"):
        label += " (mm)"
    if column in REQUIRED_WHEN_MOUNTED:
        label += " *"
    if column == "tool_code":
        return st.text_input(label, key=key, placeholder="예: T06 (비우면 미장착 재고)")
    if column == "hand_of_cut":
        options = ("", *HAND_OF_CUT_VALUES)
        return st.selectbox(label, options, index=options.index(default), key=key, format_func=lambda v: v or "모름")
    if column == "coolant_through":
        return st.selectbox(label, ("", "1", "0"), key=key, format_func={"": "모름", "1": "예", "0": "아니오"}.get)
    if column in _INTEGER_COLUMNS:
        return _cell_text(st.number_input(label, value=int(default) if default else None, min_value=0, step=1, key=key))
    if column in _DECIMAL_COLUMNS:
        return _cell_text(st.number_input(label, value=None, min_value=0.0, key=key,
                                          format=f"%.{_DECIMAL_COLUMNS[column][1]}f"))
    return st.text_input(label, key=key, max_chars=_STRING_LIMITS.get(column))


def _standard_input(kind, name):
    """열이 없는 표준 속성 하나의 입력란 (나사 피치, 챔퍼 산 수 등). 적은 값을 XML 에 적는 글자로 돌려준다."""
    from tool_inserter import _cell_text
    from tool_xml_v2 import LABELS, attribute_kind

    label, key, how = f"{LABELS[name]} (표준)", _key(f"tm_add_{kind}_{name}"), attribute_kind(name)
    if how == "bool":
        return st.selectbox(label, ("", "true", "false"), key=key, format_func={"": "모름", "true": "예", "false": "아니오"}.get)
    if how == "text":
        return st.text_input(label, key=key, placeholder="단마다 띄어 적기: 6 10" if name in ("diameters", "step_length") else None)
    whole = {"step": 1, "min_value": 0} if how == "int" else {"min_value": 0.0, "format": "%.3f"}
    return _cell_text(st.number_input(label, value=None, key=key, **whole))


def _add_form(kind):
    from tool_xml import new_tool_row, template_cells
    from tool_xml_v2 import required_attribute_names, required_columns

    fields, own = template_cells(kind), required_attribute_names(kind)
    mountable = any(column == "tool_code" for column, _default in fields)
    st.caption("이 종류의 공구에 있는 칸만 나옵니다. 모르는 값은 비워 두세요. "
               + ("T번호를 적으면 매거진 장착 공구가 되고, 그때는 * 칸을 반드시 채워야 합니다." if mountable else
                  "분류가 없는 재고라 T번호를 줄 수 없습니다."))
    needed = [COLUMN_LABELS[column] for column in required_columns(kind)]
    if needed:
        st.caption(f"ISO 14649 표준 공구로 내보내려면 {' · '.join(needed)}" + (" 와 이름에 (표준) 이 붙은 칸" if own else "")
                   + " 이 모두 있어야 합니다. 비워 두어도 공구 마스터에는 들어갑니다.")
    # Enter 로 저장되면 적다 만 공구가 들어간다
    with st.form(_key("tm_add_form"), enter_to_submit=False):
        columns = st.columns(4)
        cells = {}
        for i, (column, default) in enumerate(fields):
            with columns[i % 4]:
                cells[column] = _cell_input(kind, column, default)
        standard = {}
        for i, name in enumerate(own, start=len(fields)):
            with columns[i % 4]:
                standard[name] = _standard_input(kind, name)
        submitted = st.form_submit_button("공구 추가", type="primary", icon=":material/add:")
    if submitted:
        _add(lambda: new_tool_row(kind, cells, standard))


def _add_xml(kind):
    from tool_xml import export_blank_template_xml, parse_single_tool_xml

    st.caption("인서트 · 홀더 · 추천 절삭조건까지 넣을 때 씁니다. 빈 템플릿을 내려받아 값을 채우고, 모르는 칸은 태그째 "
               "지운 뒤 올려 주세요.")
    st.download_button(f"{kind}.xml 빈 템플릿", data=export_blank_template_xml(kind), file_name=f"{kind}.xml",
                       mime="application/xml", icon=":material/download:", key="tm_btn_template")
    uploaded = st.file_uploader("채운 템플릿 (.xml, 공구 하나)", type=["xml"], key=_key("tm_add_uploader"))
    if uploaded and st.button("올린 파일의 공구 추가", type="primary", icon=":material/add:", key="tm_btn_add_xml"):
        _add(lambda: parse_single_tool_xml(uploaded.getvalue()))


def _add(read_row):
    """공구 하나를 읽어(read_row) 공구 마스터에 더한다. 틀린 곳이 있으면 그 이유를 보인다."""
    from tool_inserter import ToolMasterError, add_tool

    try:
        row = read_row()
    except ToolMasterError as e:
        _show_problems(e.summary, [_with_label(p) for p in e.problems])
        return
    result = add_tool(row)
    if not result.ok:
        _show_problems(result.message, [_with_label(p) for p in result.problems])
        return
    name = " ".join(filter(None, (row["tool_code"] or "미장착 재고", row["manufacturer"], row["model_code"])))
    message = f"공구를 추가했습니다: {name}."
    if result.linked or result.job_linked:
        message += f" 연결할 공구가 없던 가공 이력 {result.linked}건 · Job 지정 {result.job_linked}건을 이 공구에 이었습니다."
    _done(message + _archive_note(result), result.doubts)


def _with_label(problem):
    """'cutter_diameter: 이유' → '직경 Dc: 이유'. 입력란의 이름으로 바꾼다."""
    from tool_xml_v2 import LABELS

    column, colon, why = problem.partition(": ")
    name = COLUMN_LABELS.get(column) or LABELS.get(column)
    return name + colon + why if name else problem


def _add_section():
    from tool_xml import TAG_TO_TOOL_CLASS

    kinds = sorted(TAG_TO_TOOL_CLASS, key=lambda tag: (tag in UNCLASSIFIED_LABELS, tag))
    col_kind, col_how = st.columns([2, 3], vertical_alignment="bottom")
    with col_kind:
        kind = st.selectbox("공구 종류 (ISO 14649)", kinds, index=kinds.index("endmill"), key="tm_add_kind",
                            format_func=lambda tag: TAG_TO_TOOL_CLASS[tag] or UNCLASSIFIED_LABELS[tag])
    with col_how:
        how = st.radio("넣는 방법", ("직접 입력", "XML 템플릿"), horizontal=True, key="tm_add_how")
    if how == "직접 입력":
        _add_form(kind)
    else:
        _add_xml(kind)


# ---------------------------------------------------------------------------
# 내려받기
# ---------------------------------------------------------------------------
def _vault_file():
    """보관소의 공구 마스터 (절대 경로, 파일 이름). 정본 XML, 없으면 CSV, 둘 다 없으면 (None, 정본 이름)."""
    from tool_inserter import TOOL_MASTER_VAULT_FILENAME, TOOL_MASTER_XML_VAULT_FILENAME
    from vault_manager import get_abs_vault_path

    for name in (TOOL_MASTER_XML_VAULT_FILENAME, TOOL_MASTER_VAULT_FILENAME):
        path = get_abs_vault_path(name)
        if path and os.path.exists(path):
            return path, name
    return None, TOOL_MASTER_XML_VAULT_FILENAME


def _download_button(label, export, extension, mime, file_name=None):
    """export() 의 결과를 내려받는 단추. 하나를 내보내지 못해도 다른 단추는 쓸 수 있다."""
    try:
        data = export()
    except Exception as e:
        reason = " / ".join(getattr(e, "problems", ())) or e
        st.caption(f":material/error: {label} 을 내보내지 못했습니다: {reason}")
        return
    st.download_button(label, data=data, file_name=file_name or f"공구 마스터_{datetime.now():%Y%m%d}.{extension}", mime=mime,
                       icon=":material/download:", key=f"tm_btn_download_{extension}", width="stretch")


def _download_section():
    from tool_inserter import STANDARD_ONLY_FILENAME, export_tool_master_csv, export_tool_master_xml

    path, name = _vault_file()
    col_info, col_csv, col_xml = st.columns([3, 1.4, 2], vertical_alignment="center")
    with col_info:
        if path:
            updated_at = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
            st.caption(f":material/folder_zip: 보관소 보관본: `archive_vault/{name}` · 최종 갱신 {updated_at}")
        else:
            st.caption(f":material/folder_off: 보관소 보관본(`archive_vault/{name}`)이 아직 없습니다. "
                       "공구 마스터를 한 번 교체하면 만들어집니다.")
    with col_csv:
        _download_button("현재 공구 마스터 CSV", export_tool_master_csv, "csv", "text/csv")
    with col_xml:
        chosen = XML_FORMATS[st.selectbox("XML 형식", list(XML_FORMATS), key="tm_xml_format", help=XML_FORMAT_HELP)]
        partial = chosen.get("standard_only", False)
        _download_button("현재 공구 마스터 XML (ISO 14649)", lambda: export_tool_master_xml(**chosen), "xml", "application/xml",
                         STANDARD_ONLY_FILENAME if partial else None)
        if partial:
            st.caption("표준의 필수 값이 모자란 공구와 미장착 재고는 빠집니다. 공구 마스터로 다시 올리지 마세요.")


# ---------------------------------------------------------------------------
# 표준 충족 현황
# ---------------------------------------------------------------------------
def _conformance_section(mounted):
    """장착 공구가 ISO 14649-111 의 필수 값을 갖췄는지. 모자란 공구는 표준 공구로도, 표준 공정계획의 공구로도 적을 수 없다."""
    from natural_sort import natural_sort_frame
    from tool_xml import tool_conformance
    from tool_xml_v2 import COMPLETE, NOT_STANDARD

    rows, standard = [], 0
    for row in mounted.to_dict("records"):
        verdict = tool_conformance({"spec_xml": row["spec_xml"]}) if isinstance(row["spec_xml"], str) else None
        standard += verdict is None or verdict.status != NOT_STANDARD
        if verdict is None or verdict.status != COMPLETE:
            rows.append({"T번호": row["tool_code"], "ISO 14649 분류": row["iso14649_class"], "형번": row["model_code"],
                         "표준에 모자란 것": verdict.told if verdict else "이 공구의 XML 이 비어 있습니다"})
    complete = len(mounted) - len(rows)
    title = f"ISO 14649-111 표준 충족: 장착 공구 {standard}개 가운데 {complete}개"
    if not rows:
        st.caption(f":material/verified: {title}")
        return
    with st.expander(title, icon=":material/rule:"):
        st.caption("모자란 값이 있는 공구는 내려받는 XML 의 `mdb:extension` 에만 적히고, 그 공구를 쓴 NC 는 표준 공정계획 XML 로 만들 수 없습니다. "
                   "게이지 길이와 날장은 CSV · XML 로, 나머지는 XML 로 적어 다시 올리면 됩니다.")
        st.dataframe(natural_sort_frame(pd.DataFrame(rows), "T번호"), hide_index=True, width="stretch")


# ---------------------------------------------------------------------------
# 목록 · 상세
# ---------------------------------------------------------------------------
def _tool_detail(tool):
    """목록에서 고른 공구의 ISO 14649 XML 과 확장 영역."""
    from tool_xml import export_tool_xml, extension_records, tool_conformance
    from tool_xml_v2 import LABELS

    with engine.connect() as conn:
        spec_xml = conn.execute(text("SELECT spec_xml FROM tool WHERE tool_id = :id"), {"id": int(tool["tool_id"])}).scalar()
    names = (tool[c] for c in ("tool_code", "iso14649_class", "manufacturer", "model_code"))
    title = " · ".join(str(name) for name in names if pd.notna(name))
    with st.expander(title or f"ID {tool['tool_id']}", expanded=True, icon=":material/construction:"):
        if not spec_xml:
            st.warning("이 공구의 XML 이 비어 있습니다. 시스템을 다시 켜면 제원으로 채웁니다. 그래도 비어 있으면 서버 "
                       "로그에 이유가 나옵니다.", icon=":material/warning:")
            return
        records = extension_records(spec_xml)
        if not records:
            st.caption("인서트 · 홀더 · 추천 절삭조건이 적혀 있지 않습니다.")
        st.caption(f":material/rule: ISO 14649-111: {tool_conformance({'spec_xml': spec_xml}).told}")
        for (name, items), column in zip(records.items(), st.columns(max(len(records), 1))):
            heading, labels = EXTENSION_LABELS[name]
            labels = labels or LABELS
            with column.container(border=True):
                st.markdown(f"**{heading}**")
                st.table(pd.DataFrame([_with_ranges(item) for item in items]).rename(columns=labels).fillna(""),
                         hide_index=True)
        standard_tab, stored_tab = st.tabs(["ISO 14649 표준 형식", "DB 에 저장된 형식"])
        standard_tab.code(export_tool_xml({"spec_xml": spec_xml}).decode("utf-8"), language="xml")
        stored_tab.code(spec_xml, language="xml")


def _with_ranges(record):
    """'vc_min' · 'vc_max' 처럼 나뉜 칸을 '200~450' 한 칸으로 합친다."""
    merged = {}
    for name, value in record.items():
        base, _, end = name.rpartition("_")
        if end not in ("min", "max"):
            merged[name] = value
        else:
            low, high = record.get(f"{base}_min", ""), record.get(f"{base}_max", "")
            merged[base] = low if low == high else f"{low}~{high}"
    return merged


def _list_section():
    from tool_inserter import TOOL_COLUMNS

    # 캐시(load_data)를 쓰지 않는다. 수집기가 공구 마스터를 바꾼 직후 옛 목록에서 고르면 다른 공구의 XML 이 열린다.
    with engine.connect() as conn:
        tools_df = pd.read_sql(text(f"SELECT tool_id, {', '.join(TOOL_COLUMNS)}, spec_xml FROM tool ORDER BY tool_id"), conn)
    if tools_df.empty:
        st.warning("등록된 공구가 없습니다. 위에서 공구 마스터 파일을 올려 채워 주세요.")
        return

    mounted = tools_df["tool_code"].notna()
    st.markdown("#### :material/build: 공구 목록")
    if mounted.any():
        _conformance_section(tools_df[mounted])
    tools_df = tools_df.drop(columns="spec_xml")
    views = {
        "전체": tools_df,
        "매거진 장착": tools_df[mounted],
        "미장착 재고": tools_df[~mounted],
    }
    view = st.radio("보기", list(views), horizontal=True, label_visibility="collapsed", key="tm_view",
                    format_func=lambda v: f"{v} {len(views[v])}")
    shown = views[view].copy()
    shown["coolant_through"] = shown["coolant_through"].map({1: "예", 0: "아니오", True: "예", False: "아니오"})

    picked = st.dataframe(
        shown,
        width="stretch", hide_index=True,
        column_config={col: label for col, label in COLUMN_LABELS.items()},
        on_select="rerun", selection_mode="single-row", key=_key(f"tm_table_{view}"),
    ).selection.rows
    if picked and picked[0] < len(shown):
        _tool_detail(shown.iloc[picked[0]])
    else:
        st.caption(":material/touch_app: 행 맨 왼쪽 칸을 눌러 공구를 고르면 ISO 14649 XML 과 인서트 · 홀더 · 추천 "
                   "절삭조건을 볼 수 있습니다.")


def render_tool_master():
    st.subheader("공구 마스터 (Tool Master)")
    st.caption("ISO 14649 기반 공구 마스터입니다. 매거진에 장착된 공구는 T번호로 NC 의 공구 호출과 "
               "연결되고, 미장착 재고는 T번호 없이 재고로만 관리합니다.")
    with st.container():        # 결과가 나타났다 사라져도 아래 탭이 처음으로 돌아가지 않게 자리를 잡아 둔다
        _show_flash()

    tab_replace, tab_add = st.tabs([":material/upload_file: 파일로 교체", ":material/add_circle: 공구 추가"],
                                   key="tm_tabs")
    with tab_replace:
        _import_section()
    with tab_add:
        _add_section()
    _download_section()
    st.divider()
    _list_section()
