import os

import pandas as pd
import streamlit as st
from sqlalchemy import text, inspect, create_engine
from sqlalchemy.types import _Binary

from .common import BACKEND_DIR  # noqa: F401  (common 이 backend 를 sys.path 에 올린다)
from api.serializers import SENSITIVE_COLUMNS, XML_COLUMNS
from erd_component import render_interactive_erd, TABLE_METADATA


# 'tool' 을 고쳐 저장했는데 ISO 14649 XML 로 적을 수 없는 공구 (저장 뒤 화면을 다시 그리므로 여기 남겨 둔다)
TOOL_XML_PROBLEMS_KEY = "db_tool_xml_problems"


def order_pk_first(columns, pk_cols):
    """PK 컬럼을 항상 맨 앞에 놓은 컬럼 순서를 돌려준다.

    테이블의 물리적 컬럼 순서는 스키마 변경 이력에 따라 달라질 수 있어
    (예: 키 컬럼을 재생성하면 MySQL이 그 컬럼을 맨 뒤에 붙인다) SELECT * 순서를
    그대로 믿을 수 없다. 조회 화면에서는 물리적 순서와 무관하게 PK를 먼저 보여준다.
    복합 PK는 제약에 정의된 순서를 그대로 유지한다.
    """
    head = [c for c in pk_cols if c in columns]
    return head + [c for c in columns if c not in head]


# 원문을 내려받을 때 쓸 파일 이름이 적힌 칸
_NAME_COLUMNS = {("workplan_file_archive", "nc_file_content"): "nc_raw_path",
                 ("workplan_file_archive", "stepnc_xml_content"): "stepnc_xml_raw_path",
                 ("cad_file_archive", "file_content"): "file_name"}


def split_columns(columns):
    """(표에 보일 칸, 원문이라 따로 내려받는 칸). columns 는 inspector.get_columns() 의 것이다.

    XML 원문과 파일 원문은 한 칸이 수 MB 라 표로 읽으면 화면이 멈춘다. 비밀번호 · 로그인 토큰의 해시는 어디에도 내보이지 않는다.
    """
    originals = [c["name"] for c in columns if c["name"] in XML_COLUMNS or isinstance(c["type"], _Binary)]
    shown = [c["name"] for c in columns if c["name"] not in originals and c["name"] not in SENSITIVE_COLUMNS]
    return shown, [name for name in originals if name not in SENSITIVE_COLUMNS]


def _names(columns):
    return ", ".join(f"`{c}`" for c in columns)


def _render_originals(engine, table, pk_cols, originals):
    """표에서 뺀 원문을 한 행씩 내려받는 자리. 원문은 단추를 누를 때만 읽는다."""
    with st.expander("원문 내려받기", icon=":material/download:"):
        column = st.selectbox("칸", originals, index=None, placeholder="원문이 든 칸을 고르세요", key=f"db_original_column_{table}")
        if column is None:
            return
        name_column = _NAME_COLUMNS.get((table, column))
        with engine.connect() as conn:
            rows = conn.execute(text(
                f"SELECT {_names([*pk_cols, *([name_column] if name_column else [])])} FROM `{table}` "
                f"WHERE `{column}` IS NOT NULL ORDER BY {_names(pk_cols)}")).all()
        if not rows:
            st.caption("이 칸에 원문이 든 행이 없습니다.")
            return

        def title(i):
            keys = " · ".join(f"{pk} {value}" for pk, value in zip(pk_cols, rows[i]))
            return f"{keys} · {os.path.basename(rows[i][-1] or '')}".rstrip(" ·") if name_column else keys
        picked = st.selectbox("행", range(len(rows)), index=None, format_func=title, placeholder="행을 고르세요",
                              key=f"db_original_row_{table}_{column}")
        if picked is None or picked >= len(rows):
            return
        key = rows[picked][:len(pk_cols)]
        if not st.button("원문 준비", key="db_btn_original"):
            return
        with engine.connect() as conn:
            data = conn.execute(text(f"SELECT `{column}` FROM `{table}` WHERE " + " AND ".join(
                f"`{pk}` = :k{i}" for i, pk in enumerate(pk_cols))), {f"k{i}": value for i, value in enumerate(key)}).scalar()
        if data is None:
            st.warning("그 사이 이 행의 원문이 지워졌습니다. 화면을 새로 고치세요.", icon=":material/warning:")
            return
        name = os.path.basename(rows[picked][-1] or "") if name_column else ""
        name = name or f"{table}_{'_'.join(map(str, key))}_{column}.{'xml' if 'xml' in column or column in XML_COLUMNS else 'bin'}"
        data = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        st.download_button(f"{name} ({len(data):,} 바이트)", data=data, file_name=name, mime="application/octet-stream",
                           type="primary", icon=":material/download:", key="db_btn_original_download")


@st.cache_data(ttl=60)
def get_table_statistics(_engine, all_db_tables):
    counts = {}
    with _engine.connect() as conn:
        for t in all_db_tables:
            try:
                res = conn.execute(text(f"SELECT COUNT(*) FROM `{t}`")).scalar()
                counts[t] = res or 0
            except Exception:
                counts[t] = 0
    return counts


@st.dialog("데이터베이스 Root 인증 및 저장")
def db_auth_and_save_dialog(engine, current_table, pk_cols, edited_rows, added_rows, deleted_rows):
    st.warning("경고: 데이터베이스의 실제 레코드가 수정됩니다. 인증을 위해 Root 계정 정보를 입력하세요.")

    db_host = os.getenv("DB_HOST", "localhost")
    db_port = os.getenv("DB_PORT", "3306")
    db_name = os.getenv("DB_NAME", "lab_db")

    root_id = st.text_input("Root ID", value="root")
    root_pw = st.text_input("Root Password", type="password")

    if st.button("인증 및 저장 실행"):
        if not root_pw:
            st.error("비밀번호를 입력하세요.")
            return

        try:
            temp_db_url = f"mysql+pymysql://{root_id}:{root_pw}@{db_host}:{db_port}/{db_name}"
            temp_engine = create_engine(temp_db_url)

            with temp_engine.begin() as temp_conn:
                for row_idx, edits in edited_rows.items():
                    original_df = st.session_state[f"original_df_{current_table}"]
                    pk_values = {pk: original_df.iloc[row_idx][pk] for pk in pk_cols}

                    set_clauses = []
                    for col, val in edits.items():
                        if col not in pk_cols:
                            set_clauses.append(f"`{col}` = :{col}_{row_idx}")

                    if set_clauses:
                        where_clauses = [f"`{pk}` = :pk_{pk}_{row_idx}" for pk in pk_cols]
                        update_sql = f"UPDATE `{current_table}` SET {', '.join(set_clauses)} WHERE {' AND '.join(where_clauses)}"

                        params = {f"{col}_{row_idx}": val for col, val in edits.items() if col not in pk_cols}
                        for pk in pk_cols:
                            params[f"pk_{pk}_{row_idx}"] = pk_values[pk]

                        temp_conn.execute(text(update_sql), params)

                for i, row_data in enumerate(added_rows):
                    cols = list(row_data.keys())
                    vals = [f":v_{i}_{col}" for col in cols]
                    if cols:
                        insert_sql = f"INSERT INTO `{current_table}` ({', '.join([f'`{c}`' for c in cols])}) VALUES ({', '.join(vals)})"
                        params = {f"v_{i}_{col}": val for col, val in row_data.items()}
                        temp_conn.execute(text(insert_sql), params)

                for row_idx in deleted_rows:
                    original_df = st.session_state[f"original_df_{current_table}"]
                    pk_values = {pk: original_df.iloc[row_idx][pk] for pk in pk_cols}
                    where_clauses = [f"`{pk}` = :pk_{pk}_{row_idx}" for pk in pk_cols]
                    delete_sql = f"DELETE FROM `{current_table}` WHERE {' AND '.join(where_clauses)}"
                    params = {f"pk_{pk}_{row_idx}": pk_values[pk] for pk in pk_cols}
                    temp_conn.execute(text(delete_sql), params)

                if current_table == "tool":
                    # 공구의 XML(spec_xml)도 고친 제원에 맞춘다. 내려받는 공구 마스터 XML 이 이 값을 쓴다.
                    from tool_inserter import backfill_spec_xml
                    _written, problems = backfill_spec_xml(temp_conn)
                    st.session_state[TOOL_XML_PROBLEMS_KEY] = [f"{tool}: {why}" for tool, why in problems]

            st.success("데이터베이스에 변경사항이 성공적으로 반영되었습니다!")
            if f"editor_{current_table}" in st.session_state:
                del st.session_state[f"editor_{current_table}"]
            st.cache_data.clear()
            st.rerun()

        except Exception as e:
            st.error(f"인증 실패 또는 쿼리 실행 오류: {e}")


def render_db_explorer(engine):
    st.header("DB 테이블 조회 및 편집")
    st.markdown("아래 **데이터베이스 관계도(ERD)**에서 테이블을 선택하면 실시간 데이터를 조회할 수 있습니다. "
                 "정렬·검색·CSV 내보내기는 표의 컬럼 메뉴와 우측 상단 아이콘에서 바로 처리하고, 값을 고칠 때만 "
                 "**편집 모드**를 켜서 저장하면 Root 인증을 거쳐 실제 데이터베이스에 반영됩니다.")

    problems = st.session_state.pop(TOOL_XML_PROBLEMS_KEY, None)
    if problems:
        st.warning("저장은 했지만 ISO 14649 XML 로 적을 수 없는 공구가 있습니다. 값을 고쳐 주세요.\n\n"
                   + "\n".join(f"- {problem}" for problem in problems), icon=":material/warning:")

    inspector = inspect(engine)
    all_db_tables = inspector.get_table_names()

    table_counts = get_table_statistics(engine, tuple(all_db_tables))

    query_params_table = st.query_params.get("table")
    if query_params_table and query_params_table in all_db_tables:
        st.session_state['selected_erd_table'] = query_params_table
    elif 'selected_erd_table' not in st.session_state or st.session_state['selected_erd_table'] not in all_db_tables:
        st.session_state['selected_erd_table'] = "part"

    current_table = st.session_state['selected_erd_table']

    with st.container(border=True):
        clicked_table = render_interactive_erd(
            selected_table=current_table,
            table_row_counts=table_counts,
            height=540,
            key="erd_viewer_component",
        )

    if clicked_table and clicked_table in all_db_tables and clicked_table != current_table:
        st.session_state['selected_erd_table'] = clicked_table
        st.query_params['table'] = clicked_table
        current_table = clicked_table
        st.rerun()

    meta_info = TABLE_METADATA.get(current_table, {
        "label": current_table,
        "kr_name": current_table,
        "desc": "데이터베이스 테이블",
    })

    with st.container(border=True):
        m1, m2, m3 = st.columns([4, 1, 1])
        with m1:
            st.markdown(f"### `{current_table}` ({meta_info.get('kr_name')})")
            st.write(f"**테이블 설명:** {meta_info.get('desc')}")
        with m2:
            st.metric(label="총 레코드 수", value=f"{table_counts.get(current_table, 0):,} 건")
        with m3:
            cols_info = inspector.get_columns(current_table)
            st.metric(label="컬럼 수", value=f"{len(cols_info)} 개")

    tab_data, tab_schema = st.tabs([":material/table: 테이블 데이터 조회 및 편집", ":material/schema: 테이블 스키마 및 관계 정의"])

    pk_info = inspector.get_pk_constraint(current_table)
    pk_cols = pk_info.get('constrained_columns', []) if pk_info else []
    fks = inspector.get_foreign_keys(current_table)
    fk_cols = [c for fk in fks for c in fk['constrained_columns']]

    disabled_cols = list(set(pk_cols + fk_cols))

    def pk_first(columns):
        return order_pk_first(columns, pk_cols)

    with tab_data:
        try:
            with engine.connect() as conn:
                f1, f2 = st.columns([1, 3])
                with f1:
                    row_limit = st.selectbox("조회 행 수 제한", [100, 300, 500, 1000, "전체"], index=0, key=f"limit_{current_table}")
                with f2:
                    st.write("")
                    edit_mode = st.toggle(
                        ":material/edit: 편집 모드", key=f"edit_mode_{current_table}",
                        help="켜면 표를 직접 수정·추가·삭제할 수 있습니다. 편집 중에는 Streamlit 제약으로 컬럼 정렬이 비활성화됩니다.",
                    )

                limit_clause = f"LIMIT {row_limit}" if row_limit != "전체" else ""
                shown, originals = split_columns(cols_info)
                order_clause = f"ORDER BY {_names(pk_cols)}" if pk_cols else ""
                df = pd.read_sql(text(f"SELECT {_names(pk_first(shown))} FROM `{current_table}` {order_clause} {limit_clause}"), conn)
                st.session_state[f"original_df_{current_table}"] = df.copy()

                st.caption(f"조회 결과: 총 **{len(df):,}** 행(Row) / **{len(df.columns)}** 열(Column)"
                           + (f" · 원문이 든 칸은 표에서 뺐습니다: {_names(originals)}" if originals else ""))

                if not edit_mode:
                    if df.empty:
                        st.warning("선택한 테이블에 데이터가 없습니다.")
                    else:
                        st.dataframe(df, width="stretch", height=420, hide_index=True)
                        st.caption(":material/lightbulb: 컬럼 이름을 클릭하면 **오름/내림차순 정렬**과 통계를 볼 수 있고, 표 오른쪽 위 아이콘으로 "
                                   "**검색(:material/search:)** · **CSV 내보내기(:material/download:)** · 컬럼 표시/숨김을 사용할 수 있습니다.")
                else:
                    st.data_editor(
                        df, width="stretch", height=420, num_rows="dynamic",
                        key=f"editor_{current_table}", disabled=disabled_cols,
                    )

                    editor_state = st.session_state.get(f"editor_{current_table}", {})
                    edited_rows = editor_state.get("edited_rows", {})
                    added_rows = editor_state.get("added_rows", [])
                    deleted_rows = editor_state.get("deleted_rows", [])

                    if edited_rows or added_rows or deleted_rows:
                        st.info(f"수정: {len(edited_rows)}건 | 추가: {len(added_rows)}건 | 삭제: {len(deleted_rows)}건")
                        if st.button("변경사항 저장 (Save Changes)", type="primary"):
                            if not pk_cols:
                                st.error("이 테이블에는 Primary Key가 없어 수정이 불가능합니다.")
                            else:
                                db_auth_and_save_dialog(engine, current_table, pk_cols, edited_rows, added_rows, deleted_rows)
            if originals and pk_cols:
                _render_originals(engine, current_table, pk_cols, originals)

        except Exception as e:
            st.error(f"데이터 조회/편집 중 오류가 발생했습니다: {e}")

    with tab_schema:
        try:
            fk_map = {}
            for fk in fks:
                for c, rc in zip(fk['constrained_columns'], fk['referred_columns']):
                    fk_map[c] = f"🔗 {fk['referred_table']}.{rc}"

            # 스키마 탭도 같은 규칙으로 PK를 맨 위에 보여준다.
            cols_by_name = {c['name']: c for c in cols_info}
            ordered_cols = [cols_by_name[n] for n in pk_first(list(cols_by_name.keys()))]

            schema_data = []
            for col in ordered_cols:
                c_name = col['name']
                c_type = str(col['type'])
                is_pk = "🔑 PK" if c_name in pk_cols else ""
                fk_target = fk_map.get(c_name, "")
                is_nullable = "YES" if col.get('nullable', True) else "NO (NOT NULL)"
                default_val = str(col.get('default', '')) if col.get('default') is not None else "NULL"
                comment = col.get('comment', '') or ""

                schema_data.append({
                    "컬럼명": c_name,
                    "데이터 타입": c_type,
                    "기본키(PK)": is_pk,
                    "외래키(FK) 참조": fk_target,
                    "Null 허용": is_nullable,
                    "기본값": default_val,
                    "설명(Comment)": comment,
                })

            st.dataframe(pd.DataFrame(schema_data), width="stretch", hide_index=True)
            st.info("PK(기본키) 및 FK(외래키)는 무결성 보호를 위해 편집이 비활성화되어 있습니다.")
        except Exception as se:
            st.error(f"스키마 조회 중 오류: {se}")
