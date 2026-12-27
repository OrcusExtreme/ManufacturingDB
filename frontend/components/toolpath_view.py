"""워킹스텝 하나의 툴패스 그림 (2D / 3D). 공정계획 XML 의 이동 좌표(<moves>)로 그린다.

깎는 이동만 색을 쓰고, 접근 · 이동 · 후퇴는 가는 회색으로 뒤에 둔다. 좌표는 공작물 좌표(mm)이고 가로세로 비율은 실제와 같다.
"""
import streamlit as st

MAX_POINTS = 20_000                       # 이보다 많으면 앞의 패스부터 그릴 수 있는 만큼만 그린다 (SVG 가 느려진다)
# (밝은 화면, 어두운 화면)
_CUT, _MOVE, _STOCK = ("#257de0", "#338ced"), ("#8a8a8a", "#8a8a8a"), ("#b0b0b0", "#6b6b6b")
# 3D 를 처음 볼 때의 자리: 기계 앞에서 조금 오른쪽 위. X 는 오른쪽으로, Y 는 안쪽으로 간다. 소재가 화면에 다 들어오는 거리다
_EYE = {"x": 0.7, "y": -1.9, "z": 1.3}
_CUT_NAME, _MOVE_NAME, _STOCK_NAME = "절삭 이동", "비절삭 이동", "소재"


def is_dark():
    """지금 화면이 어두운 테마인지. 알 수 없으면 밝은 것으로 본다."""
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def drawable(moves, limit=MAX_POINTS):
    """앞에서부터 점 수가 limit 을 넘지 않는 만큼의 이동."""
    kept, points = [], 0
    for move in moves:
        points += len(move[2])
        if points > limit:
            break
        kept.append(move)
    return kept


def _polyline(moves):
    """이동들을 하나의 꺾은선으로. 이어지지 않는 곳은 None 으로 끊는다. ([x], [y], [z], [설명])"""
    xs, ys, zs, notes = [], [], [], []
    last = None
    for number, kind, points in moves:
        if last is not None and last != points[0]:
            for column in (xs, ys, zs, notes):
                column.append(None)
            last = None
        for point in points if last is None else points[1:]:
            for column, value in zip((xs, ys, zs), point):
                column.append(value)
            notes.append(f"패스 {number} · {kind}")
        last = points[-1]
    return xs, ys, zs, notes


def _stock_box(stock):
    """소재 블록의 (x 범위, y 범위, z 범위). Z0 은 소재 윗면이다."""
    x, y, z, origin = stock
    low = (-x / 2, -y / 2) if origin == "center" else (0.0, 0.0)
    return (low[0], low[0] + x), (low[1], low[1] + y), (-z, 0.0)


def toolpath_figure(moves, stock=None, three_d=False, dark=False):
    """이동 목록(stepnc_xml_parser.toolpath_moves) → plotly 그림. stock 은 (x, y, z, 원점) 이나 None."""
    import plotly.graph_objects as go

    shade = int(dark)
    figure = go.Figure()

    def line(name, points, color, width, notes=None):
        xs, ys, zs = points
        options = {"name": name, "x": xs, "y": ys, "mode": "lines", "line": {"color": color, "width": width},
                   "connectgaps": False}
        if notes is None:
            options["hoverinfo"] = "skip"
        else:
            options |= {"text": notes, "hovertemplate": "%{text}<br>X %{x:.3f} · Y %{y:.3f}" + (" · Z %{z:.3f}" if three_d else "")
                        + "<extra></extra>"}
        figure.add_trace(go.Scatter3d(z=zs, **options) if three_d else go.Scatter(**options))

    if stock is not None:
        (x0, x1), (y0, y1), (z0, z1) = _stock_box(stock)
        square = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        corners = [(x, y, z1) for x, y in square]
        if three_d:                       # 윗면과 아랫면을 네 모서리로 잇는다
            corners += [(x, y, z0) for x, y in square]
            for x, y in square[1:4]:
                corners += [(None,) * 3, (x, y, z1), (x, y, z0)]
        line(_STOCK_NAME, list(zip(*corners)), _STOCK[shade], 2 if three_d else 1)
    cutting = [m for m in moves if m[1] == "contact"]
    for name, group, color, width in ((_MOVE_NAME, [m for m in moves if m[1] != "contact"], _MOVE[shade], 1),
                                      (_CUT_NAME, cutting, _CUT[shade], 2)):
        if group:
            *points, notes = _polyline(group)
            line(name, points, color, width + 2 * three_d, notes)
    if cutting:                           # 깎기 시작한 점. 글자는 그림의 글자색을 따른다
        (x, y, z), (_x, after, _z) = cutting[0][2][:2]
        marker = {"name": "절삭 시작", "x": [x], "y": [y], "mode": "markers+text", "text": ["시작"],
                  "textposition": "bottom center" if after > y and not three_d else "top center",       # 선과 겹치지 않는 쪽
                  "marker": {"size": 5 if three_d else 9, "color": _CUT[shade]}, "showlegend": False, "hoverinfo": "skip"}
        figure.add_trace(go.Scatter3d(z=[z], **marker) if three_d else go.Scatter(**marker))

    figure.update_layout(height=460, margin={"l": 8, "r": 8, "t": 8, "b": 8}, hovermode="closest",
                         legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "x": 0})
    if three_d:
        figure.update_layout(scene={"xaxis_title": "X (mm)", "yaxis_title": "Y (mm)", "zaxis_title": "Z (mm)", "aspectmode": "data",
                                    "camera": {"eye": _EYE}})
    else:
        figure.update_xaxes(title="X (mm)", zeroline=False)
        figure.update_yaxes(title="Y (mm)", zeroline=False, scaleanchor="x", scaleratio=1)
    return figure


def render_toolpath(moves, stock=None, key="toolpath"):
    """툴패스 그림과 2D / 3D 전환. 그릴 이동이 없으면 안내만 한다."""
    if not moves:
        st.caption("— 이 워킹스텝의 계획에는 이동 좌표(<moves>)가 없습니다.")
        return
    shown = drawable(moves)
    view = st.radio("보기", ("2D (XY)", "3D"), horizontal=True, key=f"{key}_view", label_visibility="collapsed")
    st.plotly_chart(toolpath_figure(shown, stock, three_d=view == "3D", dark=is_dark()), width="stretch", key=f"{key}_{view}")
    if len(shown) < len(moves):
        st.caption(f"좌표가 많아 이동 {len(moves):,}개 가운데 앞의 {len(shown):,}개만 그렸습니다.")
