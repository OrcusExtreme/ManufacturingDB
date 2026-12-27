"""Job 별 공구 지정(job_tool_assignment) 규칙 — 단일 출처.

업로드 화면(frontend/components/data_upload.py) · Job 워크스페이스 · REST API · 공구 마스터 교체
(tool_inserter) 가 모두 이 모듈을 쓴다.

용어
  자동 연결  공구 마스터에서 NC 의 T번호와 같은 번호로 장착된 공구. workingstep.tool_id 와 같은 규칙이다.
  지정       사람이 업로드 화면이나 Job 화면에서 고른 공구 (job_tool_assignment 한 행).

Job 의 T번호별 공구는 '지정이 있으면 지정, 없으면 자동 연결' 이다. 지정 행이 있는데 tool_id 가 비어
있으면 자동 연결로 대신하지 않는다. 사람이 '공구 마스터에 없는 공구' 라고 확인했거나, 지정한 공구가
마스터 교체로 사라져 스냅샷만 남은 경우라서, 지금 그 T번호에 꽂힌 공구를 대신 내세우면 틀린 기록이 된다.

왜 따로 두나
  workingstep 은 Workplan(NC 프로그램)에 속해 같은 NC 를 돌린 Job 들이 함께 쓴다. 공구 마스터를 교체하면
  relink_workingsteps 가 모든 워킹스텝을 '지금 매거진' 기준으로 다시 잇는다. 그래서 '그 Job 에서 실제로
  꽂혀 있던 공구' 는 workingstep 에 적을 수 없고, Job 단위로 여기에 남긴다.
"""
import json
import math
from datetime import datetime
from decimal import Decimal

from sqlalchemy import bindparam, inspect, text

from natural_sort import natural_sorted
from tool_codes import format_tool_code, index_by_number
# 제원 글자 표기는 공구 마스터 CSV 내보내기와 같은 규칙(_cell_out)을 쓴다. 스냅샷과 새 마스터를
# 글자로 비교하므로 규칙이 두 곳으로 갈라지면 같은 공구를 다른 공구로 보게 된다.
from tool_inserter import TOOL_COLUMNS, _cell_out

TABLE = "job_tool_assignment"
SOURCE_MANUAL = "MANUAL"

# 스냅샷에 남기는 제원 = 공구 마스터 파일의 열에서 재고·비고를 뺀 것 (수시로 바뀌는 관리 값이다).
SNAPSHOT_COLUMNS = tuple(c for c in TOOL_COLUMNS if c not in ("stock_count", "memo"))
# 마스터 교체 뒤 '같은 공구' 를 찾을 때 비교하는 제원.
#   tool_code     매거진 포트 번호라 공구를 다른 포트로 옮기거나 재고로 빼면 바뀐다 (동률일 때만 본다)
#   gauge_length  홀더에 다시 물리면 바뀐다
MATCH_COLUMNS = tuple(c for c in SNAPSHOT_COLUMNS if c not in ("tool_code", "gauge_length"))
# 공정계획(STEP-NC XML)에 적힌 공구와 실제로 쓴 공구를 비교하는 칸과 화면에 쓸 이름
PLAN_COLUMNS = {"iso14649_class": "분류", "cutter_diameter": "직경", "number_of_teeth": "날 수",
                "corner_radius": "코너 R"}


# ---------------------------------------------------------------------------
# 제원 표기
# ---------------------------------------------------------------------------
def spec_text(value):
    """제원 한 칸을 공구 마스터 CSV 와 같은 글자로 ('' 는 모름). 판다스가 넘기는 float · NaN 도 받는다."""
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        value = Decimal(repr(value))
    return _cell_out(value)


def snapshot_of(tool_row):
    """공구 한 행(열 이름 -> 값)의 제원 스냅샷. 값은 공구 마스터 CSV 와 같은 글자 표기다."""
    return {col: spec_text(tool_row.get(col)) for col in SNAPSHOT_COLUMNS}


def _match_key(row):
    return tuple(spec_text(row.get(col)) for col in MATCH_COLUMNS)


def tool_label(row):
    """공구 한 행을 한 줄로. 'T06 장착 · WIDIN · ENDMILL Ø12 Z3 · DLC' / '재고 · OSG GP3D1100K · TWIST_DRILL Ø10 Z2'."""
    if not row:
        return "-"
    code = spec_text(row.get("tool_code"))
    where = f"{code} 장착" if code else "재고"
    maker = " ".join(v for v in (spec_text(row.get("manufacturer")), spec_text(row.get("model_code"))) if v)
    shape = [spec_text(row.get("iso14649_class")) or "분류 미상"]
    diameter = spec_text(row.get("cutter_diameter"))
    if diameter:
        shape.append(f"Ø{diameter}")
    radius = spec_text(row.get("corner_radius"))
    if radius and radius != "0":
        shape.append(f"R{radius}")
    teeth = spec_text(row.get("number_of_teeth"))
    if teeth:
        shape.append(f"Z{teeth}")
    parts = [where, maker or "제조사 미상", " ".join(shape)]
    coating = spec_text(row.get("coating_type"))
    if coating:
        parts.append(coating)
    return " · ".join(parts)


def _as_dict(raw):
    """JSON 칸 값. MySQL 을 text() 로 읽으면 문자열, ORM 으로 읽으면 dict 로 온다."""
    if raw is None or isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _iso(value):
    if value is None:
        return None
    return value.isoformat(sep=" ") if hasattr(value, "isoformat") else str(value)


# ---------------------------------------------------------------------------
# 공구 번호 읽기 (업로드한 파일 · 이미 들어간 Job)
# ---------------------------------------------------------------------------
def _span(values):
    return (min(values), max(values)) if values else None


def _steps_by_tool(steps):
    """워킹스텝들(tool_number · spindle_speed · feed_rate)을 공구 번호로 묶는다. 처음 부른 순서."""
    collected = {}
    for step in steps:
        number = step["tool_number"] if step["tool_number"] is not None else 0
        info = collected.setdefault(number, {"steps": 0, "spindle": [], "feed": []})
        info["steps"] += 1
        if step["spindle_speed"] is not None:
            info["spindle"].append(step["spindle_speed"])
        if step["feed_rate"] is not None:
            info["feed"].append(step["feed_rate"])
    return {number: {"steps": info["steps"], "spindle": _span(info["spindle"]),
                     "feed": _span(info["feed"])}
            for number, info in collected.items()}


def tools_called_in_nc(nc_input, tools=None, stock=None):
    """NC 가 부른 공구를 가공 순서대로. {번호: {"steps": 스텝 수, "spindle": (최소, 최대), "feed": (최소, 최대)}}

    워킹스텝 분리 규칙(parsers/nc_parser.py)을 그대로 쓰므로 스텝 수가 수집 뒤 워킹스텝과 같다.
    tools 는 공구 제원 {번호: {'diameter', 'kind'}} (nc_parser.tool_specs_for_workplan) — 가공 형상을 가르는 데 쓴다.
    stock 은 부품 소재 {'x', 'y', 'z', 'origin'} — 소재 밖 허공을 지나는 경로를 깎은 것으로 세지 않는다.
    경로 · 바이트열 · 문자열을 모두 받아, 파일을 디스크에 쓰기 전(업로드 화면)에도 쓸 수 있다.
    공구를 부르기 전에 깎은 구간은 0번이다 (워킹스텝과 같은 규칙).
    """
    from parsers.nc_parser import parse_nc_cutting_conditions

    return _steps_by_tool(parse_nc_cutting_conditions(nc_input, tools=tools, stock=stock))


def tools_called_in_plan(steps):
    """공정계획이 부르는 공구를 가공 순서대로. tools_called_in_nc 와 같은 모양에 계획의 공구 제원("planned")을 더한다.

    steps 는 stepnc_xml_parser.read_plan 이 준 워킹스텝이다. 파일을 저장하기 전의 화면이 쓴다.
    """
    planned = _planned((step["tool_number"], step["planned_tool_spec"]) for step in steps
                       if step["planned_tool_spec"] is not None)
    return {number: {**info, "planned": planned.get(number, [])} for number, info in _steps_by_tool(steps).items()}


def tools_called_in_xml(xml_bytes):
    """XML(WorkModel)의 <ToolNumbers> 를 호출 순서대로. NC 가 없을 때만 쓴다 (스텝 수는 모른다)."""
    from xml_safe import read_machine_xml

    root = read_machine_xml(xml_bytes)
    if root.tag != "WorkModel":
        return {}
    called = {}
    for node in root.findall("ToolNumbers/int"):
        raw = (node.text or "").strip()
        if raw.isdigit() and int(raw) not in called:
            called[int(raw)] = {"steps": None, "spindle": None, "feed": None}
    return called


def tools_in_job_workplan(conn, job_id):
    """이미 들어간 Job 의 워킹스텝에서 공구를 가공 순서대로. plan_tool_id 는 워킹스텝의 자동 연결이다."""
    rows = conn.execute(text("""
        SELECT ws.tool_number, COUNT(*) AS steps, MIN(ws.step_order) AS first_order,
               MIN(ws.spindle_speed) AS s_min, MAX(ws.spindle_speed) AS s_max,
               MIN(ws.feed_rate) AS f_min, MAX(ws.feed_rate) AS f_max,
               MAX(ws.tool_id) AS plan_tool_id
        FROM workingstep ws
        JOIN job j ON j.workplan_id = ws.workplan_id
        WHERE j.job_id = :jid
        GROUP BY ws.tool_number
        ORDER BY first_order
    """), {"jid": job_id}).mappings().all()
    return {int(r["tool_number"]): {
        "steps": int(r["steps"]),
        "spindle": (r["s_min"], r["s_max"]) if r["s_min"] is not None else None,
        "feed": (r["f_min"], r["f_max"]) if r["f_min"] is not None else None,
        "plan_tool_id": int(r["plan_tool_id"]) if r["plan_tool_id"] is not None else None,
    } for r in rows}


# ---------------------------------------------------------------------------
# 공구 마스터 · 지정 읽기
# ---------------------------------------------------------------------------
def has_table(conn):
    """job_tool_assignment 가 있는지. 스키마 보정(schema_patch) 전의 DB 에서도 화면이 깨지지 않게 한다."""
    return inspect(conn).has_table(TABLE)


def load_tools(conn):
    """공구 마스터 전체 {tool_id: 행}. 장착 공구(T번호 순: T9 · T10 · T100) 다음에 미장착 재고(tool_id 순).

    T번호는 글자가 아니라 번호로 늘어놓는다 (SQL 의 ORDER BY tool_code 는 'T10' < 'T100' < 'T11').
    """
    cols = ", ".join(SNAPSHOT_COLUMNS)
    rows = conn.execute(text(f"SELECT tool_id, {cols} FROM tool ORDER BY tool_id")).mappings().all()
    return {int(r["tool_id"]): dict(r) for r in natural_sorted(rows, key=lambda r: r["tool_code"])}


def auto_tool_ids(tools):
    """T번호 -> 그 번호로 장착된 공구의 tool_id (workingstep 자동 연결과 같은 규칙, 번호로 맞춘다)."""
    return index_by_number((row.get("tool_code"), tool_id)
                           for tool_id, row in tools.items() if row.get("tool_code"))


def load_assignments(conn, job_id):
    """Job 의 지정 {T번호: {tool_id, source, tool_snapshot, assigned_by, assigned_at}}."""
    if not has_table(conn):
        return {}
    rows = conn.execute(text(
        f"SELECT tool_number, tool_id, source, tool_snapshot, assigned_by, assigned_at "
        f"FROM {TABLE} WHERE job_id = :jid"
    ), {"jid": job_id}).mappings().all()
    return {int(r["tool_number"]): {
        "tool_id": int(r["tool_id"]) if r["tool_id"] is not None else None,
        "source": r["source"],
        "tool_snapshot": _as_dict(r["tool_snapshot"]),
        "assigned_by": r["assigned_by"],
        "assigned_at": r["assigned_at"],
    } for r in rows}


def _has_column(conn, table, column):
    """그 컬럼이 있는지. 스키마 보정(schema_patch)이 붙이지 못한 DB 에서도 지정과 재연결은 되어야 한다."""
    return column in {c["name"] for c in inspect(conn).get_columns(table)}


# ---------------------------------------------------------------------------
# 쓰기
# ---------------------------------------------------------------------------
def save_assignments(conn, job_id, picks, assigned_by=None, now=None):
    """사람이 고른 공구를 기록한다. picks: {T번호: tool_id 또는 None(공구 마스터에 없는 공구)}.

    지정할 때의 제원을 스냅샷으로 함께 남긴다. tool_snapshot 은 21개 열에서 뽑은 JSON 이고, tool_spec_xml 은 인서트 ·
    홀더까지 든 ISO 14649 XML 이다. 트랜잭션은 호출한 쪽이 쥔다 (engine.begin()).
    기록한 T번호 목록을 돌려준다.
    """
    if not picks:
        return []
    now = now or datetime.now()
    wanted = sorted({int(tid) for tid in picks.values() if tid is not None})
    tools = {}
    with_xml = _has_column(conn, "tool", "spec_xml") and _has_column(conn, TABLE, "tool_spec_xml")
    if wanted:
        columns = (*SNAPSHOT_COLUMNS, "spec_xml") if with_xml else SNAPSHOT_COLUMNS
        query = text(f"SELECT tool_id, {', '.join(columns)} FROM tool WHERE tool_id IN :ids"
                     ).bindparams(bindparam("ids", expanding=True))
        tools = {int(r["tool_id"]): dict(r) for r in conn.execute(query, {"ids": wanted}).mappings()}

    written = []
    for number, tool_id in picks.items():
        tool_id = int(tool_id) if tool_id is not None else None
        if tool_id is not None and tool_id not in tools:
            # 화면을 띄운 사이에 공구 마스터가 교체되면 tool_id 가 다른 공구를 가리킬 수 있다.
            raise ValueError(f"{format_tool_code(number)}: 공구 마스터에 tool_id {tool_id} 가 없습니다. "
                             "공구 마스터가 방금 바뀌었다면 화면을 새로 고친 뒤 다시 고르세요.")
        snapshot = snapshot_of(tools[tool_id]) if tool_id is not None else None
        params = {"jid": job_id, "n": int(number)}
        # MySQL·SQLite 공통으로 쓰려고 upsert 대신 지우고 넣는다 (같은 트랜잭션이라 중간 상태는 안 보인다).
        conn.execute(text(f"DELETE FROM {TABLE} WHERE job_id = :jid AND tool_number = :n"), params)
        conn.execute(text(
            f"INSERT INTO {TABLE} (job_id, tool_number, tool_id, source, tool_snapshot, assigned_by, assigned_at) "
            f"VALUES (:jid, :n, :tid, :src, :snap, :by, :at)"
        ), {**params, "tid": tool_id, "src": SOURCE_MANUAL,
            "snap": json.dumps(snapshot, ensure_ascii=False) if snapshot is not None else None,
            "by": assigned_by, "at": now})
        if with_xml and tool_id is not None:
            conn.execute(text(f"UPDATE {TABLE} SET tool_spec_xml = :xml WHERE job_id = :jid AND tool_number = :n"),
                         {**params, "xml": tools[tool_id]["spec_xml"]})
        written.append(int(number))
    return written


def _same_identity(conn, spec_xml, candidates):
    """candidates [(tool_id, T번호), ...] 중 spec_xml 과 같은 공구 (tool_xml.identity_hash: 재고 · 메모 · T번호는 뺀다)."""
    from tool_xml import identity_hash

    def hash_of(xml):
        try:
            return identity_hash(xml) if xml else None
        except (SyntaxError, ValueError):       # 읽을 수 없는 XML 때문에 공구 마스터 교체가 막히면 안 된다
            return None

    wanted = hash_of(spec_xml)
    query = text("SELECT spec_xml FROM tool WHERE tool_id = :tid")
    return [c for c in candidates
            if wanted is not None and hash_of(conn.execute(query, {"tid": c[0]}).scalar()) == wanted]


def relink_job_tool_assignments(conn, only_unlinked=False):
    """공구 마스터를 교체한 뒤 지정의 tool_id 를 스냅샷 제원으로 다시 잇는다. (연결, 미연결) 수.
    only_unlinked 면 지금 이어지지 않은 지정만 본다 (공구를 하나 더했을 때. 이미 이은 지정은 그대로 둔다).

    교체(tool_inserter.replace_tool_master)는 공구를 모두 지우고 새로 넣으므로 tool_id 가 전부 바뀐다.
    지정마다 스냅샷 제원(MATCH_COLUMNS)이 같은 공구를 찾아
      - 정확히 한 행이면 그 행에 잇는다.
      - 여러 행이면(제원이 똑같은 공구가 둘 이상) 지정할 때의 XML 과 같은 공구로 좁힌다 (바디가 같아도 인서트나
        홀더가 다르면 다른 공구다). 같은 것이 없거나 XML 이 없는 예전 지정이면 좁히지 않는다.
      - 그래도 여러 행이면 T번호까지 같은 한 행일 때만 잇는다.
      - 없으면 tool_id 를 비워 둔다. 스냅샷이 '그때 쓴 공구' 의 근거로 남는다.
    스냅샷이 없는 행('공구 마스터에 없음' 으로 확인한 지정)은 건드리지 않는다.
    """
    if not has_table(conn):
        return 0, 0
    # FK(ON DELETE SET NULL)가 이미 비웠겠지만, 외래키가 없는 DB 에서도 옛 번호가 엉뚱한 새 공구를
    # 가리키지 않도록 스냅샷이 있는 행은 모두 비우고 다시 찾는다 (relink_workingsteps 와 같은 방식).
    if not only_unlinked:
        conn.execute(text(f"UPDATE {TABLE} SET tool_id = NULL WHERE tool_snapshot IS NOT NULL"))

    by_key = {}
    for tool_id, row in load_tools(conn).items():
        by_key.setdefault(_match_key(row), []).append((tool_id, spec_text(row.get("tool_code"))))

    linked = unlinked = 0
    xml_column = "tool_spec_xml" if _has_column(conn, TABLE, "tool_spec_xml") else "NULL"
    rows = conn.execute(text(
        f"SELECT job_id, tool_number, tool_snapshot, {xml_column} FROM {TABLE} "
        "WHERE tool_snapshot IS NOT NULL AND tool_id IS NULL"
    )).all()
    for job_id, number, raw, spec_xml in rows:
        snapshot = _as_dict(raw) or {}
        candidates = by_key.get(_match_key(snapshot), [])
        if len(candidates) > 1 and spec_xml:
            candidates = _same_identity(conn, spec_xml, candidates) or candidates
        if len(candidates) > 1:
            candidates = [c for c in candidates if c[1] == snapshot.get("tool_code", "")]
        if len(candidates) == 1:
            conn.execute(text(f"UPDATE {TABLE} SET tool_id = :tid WHERE job_id = :jid AND tool_number = :n"),
                         {"tid": candidates[0][0], "jid": job_id, "n": number})
            linked += 1
        else:
            unlinked += 1
    return linked, unlinked


# ---------------------------------------------------------------------------
# Job 의 T번호별 공구 (화면 · API)
# ---------------------------------------------------------------------------
def planned_tools(conn, job_id):
    """Job 이 따른 공정계획(STEP-NC XML)에 적힌 공구. {T번호: [계획 공구의 칸, ...]}. NC 로 만든 계획이면 {}.

    워킹스텝마다 공구를 적을 수 있어, 한 T번호에 서로 다른 제원이 적혀 있으면 모두 돌려준다.
    """
    rows = conn.execute(text("""
        SELECT ws.tool_number, ws.planned_tool_spec
        FROM workingstep ws
        JOIN workplan w ON w.workplan_id = ws.workplan_id
        JOIN job j ON j.workplan_id = w.workplan_id
        WHERE j.job_id = :jid AND w.plan_source = 'STEPNC_XML' AND ws.planned_tool_spec IS NOT NULL
        ORDER BY ws.step_order
    """), {"jid": job_id}).all()
    return _planned(rows)


def _planned(rows):
    """[(T번호, planned_tool_spec), ...] → {T번호: [계획 공구의 칸, ...]}. 같은 제원은 한 번만."""
    from tool_xml import planned_tool

    found = {}
    for number, spec in rows:
        tool = planned_tool(spec)
        if tool is not None and tool not in found.setdefault(int(number), []):
            found[int(number)].append(tool)
    return found


def compare_with_plan(planned, used):
    """계획 공구들(planned_tools 의 값)과 실제로 쓴 공구 한 행을 비교한다. (같은지, 다른 까닭).

    PLAN_COLUMNS 네 칸만 보고, 어느 한쪽이라도 모르는 칸은 넘긴다. 비교할 칸이 하나도 없으면 (None, None).
    """
    compared, reasons = False, []
    for plan in planned or ():
        for column, label in PLAN_COLUMNS.items():
            # 두 쪽 모두 CSV 표기로 맞춰 비교한다. 12.000 과 12 는 같은 직경이다
            want, have = spec_text(plan.get(column)), spec_text((used or {}).get(column))
            if want == "" or have == "":
                continue
            compared = True
            reason = f"{label}: 계획 {want}, 실제 {have}"
            if want != have and reason not in reasons:
                reasons.append(reason)
    if not compared:
        return None, None
    return not reasons, " · ".join(reasons) or None


def job_tool_rows(conn, job_id):
    """Job 의 T번호별 공구를 가공 순서대로. 지정이 있으면 지정, 없으면 워킹스텝의 T번호 자동 연결.

    각 행 (JSON 으로 바로 내보낼 수 있는 값만):
      tool_number, tool_code(T06), steps(워킹스텝 수), in_workplan(현재 워킹스텝에 있는 번호인지),
      basis('지정' | '자동' | '없음'), tool_id(지금 공구 마스터 행, 없으면 None),
      in_master(지금 공구 마스터에 있는지), label, spec(제원, CSV 표기), assigned_by, assigned_at,
      matches_plan(공정계획 XML 에 적힌 공구와 같은지. 계획에 공구 제원이 없으면 None), plan_mismatch_reason
    """
    called = tools_in_job_workplan(conn, job_id)
    assigned = load_assignments(conn, job_id)
    tools = load_tools(conn)
    planned = planned_tools(conn, job_id)

    numbers = list(called) + sorted(n for n in assigned if n not in called)
    rows = []
    for number in numbers:
        info = called.get(number, {})
        pick = assigned.get(number)
        if pick is not None:
            basis = "지정"
            tool_id = pick["tool_id"]
            if tool_id is not None and tool_id in tools:
                spec, in_master = tools[tool_id], True
            else:
                spec, in_master = pick["tool_snapshot"], False   # 스냅샷만 남았거나 '마스터에 없음'
        else:
            tool_id = info.get("plan_tool_id")
            if tool_id is not None and tool_id in tools:
                basis, spec, in_master = "자동", tools[tool_id], True
            else:
                basis, spec, in_master = "없음", None, False
        matches_plan, mismatch = compare_with_plan(planned.get(number), spec)
        rows.append({
            "tool_number": number,
            "tool_code": format_tool_code(number),
            "steps": info.get("steps"),
            "in_workplan": number in called,
            "basis": basis,
            "tool_id": tool_id if in_master else None,
            "in_master": in_master,
            "label": tool_label(spec) if spec else None,
            "spec": {col: spec_text(spec.get(col)) for col in SNAPSHOT_COLUMNS} if spec else None,
            "assigned_by": pick["assigned_by"] if pick else None,
            "assigned_at": _iso(pick["assigned_at"]) if pick else None,
            "matches_plan": matches_plan,
            "plan_mismatch_reason": mismatch,
        })
    return rows
