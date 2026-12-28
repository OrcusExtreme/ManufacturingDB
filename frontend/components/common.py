import os
import sys

import pandas as pd
import streamlit as st
from sqlalchemy import text

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BACKEND_DIR = os.path.join(PROJECT_ROOT, 'backend')
FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))

for _p in (BACKEND_DIR, FRONTEND_DIR):
    if _p not in sys.path:
        sys.path.append(_p)

from DB.database import engine  # noqa: E402
from DB.schema_patch import ensure_schema  # noqa: E402
from vault_manager import RAW_DATA_ROOT as RAW_DATA_DIR  # noqa: E402  경로 기준은 vault_manager 한 곳

# 화면 쿼리가 새로 생긴 컬럼(예: workingstep.depth_of_cut)을 읽는다. 대시보드가 수집기보다
# 먼저 뜨면 그 컬럼이 아직 없을 수 있으므로, 이 모듈을 처음 불러올 때(프로세스당 한 번) 맞춘다.
# 이미 있으면 아무 것도 하지 않고, DB 에 붙지 못해도 경고만 찍고 넘어간다.
ensure_schema(verbose=False)


# XML 을 내려받을 때 고르는 형식: 화면의 이름 -> 내보내는 함수에 줄 값
XML_FORMATS = {
    "ISO 14649 표준": {"fmt": "v2"},
    "표준만 (mdb 확장 제외)": {"fmt": "v2", "standard_only": True},
    "기존 형식 (v3.3.7 까지)": {"fmt": "v1"},
}
XML_FORMAT_HELP = ("ISO 14649-10 · 11 · 111 을 ISO 10303-28 XML 로 적습니다. 표준에 자리가 없는 연구실 값은 파일 끝의 `mdb:extension` 에만 "
                   "들어 있어, 그 부분을 떼어 내도 표준에 맞는 파일입니다.")


@st.cache_data(ttl=60)
def load_data(query, params=None):
    if params:
        return pd.read_sql(text(query), con=engine, params=params)
    return pd.read_sql(text(query), con=engine)


def records(frame):
    """행마다 dict 하나. 빈 칸은 모두 None 이다.

    pandas 3 은 글자 열의 NULL 을 NaN 으로 준다. NaN 은 참이라 `값 or ""` 나 `if 값` 이 걸러 내지 못하고, 빈 칸이 있는 행과
    없는 행이 섞일 때만 드러난다. 화면에서 행을 하나씩 다룰 때는 이 함수를 쓴다.
    """
    return [{name: None if pd.isna(value) else value for name, value in row.items()} for row in frame.to_dict("records")]


def per_upload(slot, upload, compute, keep=4, spinner=None):
    """업로드한 파일 하나에 대한 계산 결과를 세션에 기억한다 (file_id 기준).

    st.cache_data 를 쓰지 않는 이유: 업로드가 끝나면 목록을 새로 보이려고 캐시를 모두 비우는데
    (st.cache_data.clear), 그때 수백 MB TDMS 를 다시 읽게 된다. 세션 값은 그 영향을 받지 않는다.
    spinner: 처음 계산할 때만 띄울 안내 (다시 그릴 때는 기억한 값을 바로 쓴다).
    """
    memo = st.session_state.setdefault(slot, {})
    if upload.file_id not in memo:
        if spinner:
            with st.spinner(spinner):
                memo[upload.file_id] = compute(upload)
        else:
            memo[upload.file_id] = compute(upload)
        while len(memo) > keep:
            memo.pop(next(iter(memo)))
    return memo[upload.file_id]
