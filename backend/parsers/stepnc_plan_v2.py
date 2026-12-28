"""표준 형식(ISO 14649-10 · 11, ISO 10303-28)의 밀링 공정계획 XML 을 읽는다.

  read_standard_plan   파일 내용 → StandardPlan (workingstep 의 값 목록까지). DB 는 보지 않는다
  standard_moves       워킹스텝 하나의 이동 좌표 (화면의 툴패스 그림)
  shape_geometry       형상의 크기 → feature_geometry. 적는 쪽(stepnc_plan_v2_export)과 함께 쓴다

값의 이름과 단위는 v1 계획(stepnc_xml_parser.steps_from_plan)과 같다. 그래서 DB 에 넣는 일과 화면은 형식을 가리지 않는다.
단위: 표준은 m/s · 1/s 이고 DB 는 mm/min · RPM 이다. 회전 방향은 부호로 적히는데(시계 방향이 −) DB 에는 자리가 없어
크기만 읽는다. 원문은 그대로 보관하므로 잃지 않는다.

mdb:extension 이 없는 순수 표준 파일도 읽는다. 표준 쪽에 있는 값을 mdb 에 또 적은 파일은 받지 않는다. 두 값이 어긋나면
어느 쪽이 맞는지 알 수 없기 때문이다.
"""
import copy
import math
from dataclasses import dataclass, field

from lxml import etree

from iso14649_schema import dictionary
from parsers.nc_parser import _DEPTH_DIGITS, _PATH_DIGITS
from stepnc_binding import MDB_NS, XSI_NS, Document, StandardXmlError, read_document
from tool_codes import format_tool_code, tool_code_number

AREA_FEATURES = ("slot", "step", "planar_face", "closed_pocket", "open_pocket")
FEATURES = (*AREA_FEATURES, "round_hole")
SIDES = ("left", "right", "start", "end")
GEOMETRY_NUMBERS = ("width", "length", "depth", "diameter", "floor_z", "area", "axis_deg")
PASS_KEYS = ("nc_lines", "start", "end", "z", "stage", "ap", "ae", "length", "volume")
# DB 의 전략 이름 ← 표준 엔티티. 나머지는 표준 이름 그대로 적는다
STRATEGY_NAMES = {"contour_parallel": "contour"}
FEED_FACTOR, SPINDLE_FACTOR = 60000.0, 60.0             # m/s → mm/min, 1/s → RPM
# 차례대로 하는 일이 아니라서 워킹스텝의 순서를 정할 수 없는 구조
_NOT_SEQUENTIAL = ("if_statement", "while_statement", "parallel", "non_sequential", "selective")
_LIMITS = {"program_code": 50, "plan_name": 50, "version": 20, "project_code": 50, "part_name": 100,
           "material": 50, "material_standard": 50}
_ID_LIMIT = 50


def unit_value(value, factor):
    """표준 단위의 값을 DB 단위로. 나눴다가 다시 곱하며 생기는 끝자리를 지운다."""
    return None if value is None else round(value * factor, 6) + 0.0


def _round(value, digits=3):
    return None if value is None else round(value, digits) + 0.0


# ───────────────────────── 형상의 크기 ─────────────────────────
def shape_geometry(kind, length=None, width=None, depth=None, floor_z=None, direction=None, outline=None, ends=None,
                   diameter=None, positions=None, holes=None, bottom=None) -> dict:
    """표준의 형상이 뜻하는 크기를 feature_geometry 의 키로. 모르는 값은 키가 없다.

    direction 은 길이 방향 (x, y), outline 은 윤곽의 꼭짓점 [(x, y), ...] 로 모두 공작물 좌표다.
    """
    values = {}
    if kind == "round_hole":
        values = {"holes": holes, "diameter": _round(diameter), "depth": _round(depth), "positions": positions, "bottom": bottom}
        return {key: value for key, value in values.items() if value is not None or key in ("diameter", "depth")}
    values |= {"width": _round(width), "length": _round(length), "depth": _round(depth), "floor_z": _round(floor_z)}
    if direction is not None:
        values["axis_deg"] = round(math.degrees(math.atan2(direction[1], direction[0])) % 180, 6) % 180
    if outline:
        for axis, numbers in zip("xy", zip(*outline)):
            values[axis] = [_round(min(numbers)), _round(max(numbers))]
    if kind == "slot" and ends:
        values["walls"] = {"left": "wall", "right": "wall", "start": ends[0], "end": ends[1]}
        values["ends"] = list(ends)
    elif kind in ("planar_face", "closed_pocket"):
        values["walls"] = dict.fromkeys(SIDES, "open" if kind == "planar_face" else "wall")
    return {key: value for key, value in values.items() if value is not None}


# ───────────────────────── 좌표계 ─────────────────────────
def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(v):
    size = math.sqrt(sum(c * c for c in v))
    return tuple(c / size for c in v) if size > 1e-12 else None


class Frame:
    """axis2_placement_3d. 국부 좌표를 바깥 좌표로 옮긴다. 축을 적지 않았으면 z 는 (0,0,1), x 는 (1,0,0) 이다."""

    def __init__(self, origin=(0.0, 0.0, 0.0), z=(0.0, 0.0, 1.0), x=(1.0, 0.0, 0.0)):
        self.origin, self.z = tuple(origin), _unit(z) or (0.0, 0.0, 1.0)
        along = sum(a * b for a, b in zip(x, self.z))
        self.x = _unit([a - along * b for a, b in zip(x, self.z)])
        if self.x is None:                                      # x 와 z 가 나란하면 아무 수직 방향이나 쓴다
            self.x = _unit(_cross((0.0, 1.0, 0.0), self.z)) or _unit(_cross((1.0, 0.0, 0.0), self.z))
        self.y = _cross(self.z, self.x)

    def direction(self, v):
        v = (*v, 0.0, 0.0)[:3]
        return tuple(a * v[0] + b * v[1] + c * v[2] for a, b, c in zip(self.x, self.y, self.z))

    def point(self, p):
        return tuple(o + d for o, d in zip(self.origin, self.direction(p)))

    @property
    def upright(self):
        """z 축이 공작물의 위를 보는가. 아니면 폭 · 길이만 뜻이 있고 X · Y 범위와 바닥 Z 는 없다."""
        return self.z[2] > 1 - 1e-6


def frame_of(doc: Document, node) -> Frame:
    if node is None:
        return Frame()
    numbers = {}
    for name, inner in (("location", "coordinates"), ("axis", "direction_ratios"), ("ref_direction", "direction_ratios")):
        found = doc.one(node, name)
        if found is not None:
            numbers[name] = (*(doc.value(found, inner) or ()), 0.0, 0.0, 0.0)[:3]
    return Frame(numbers.get("location", (0, 0, 0)), numbers.get("axis", (0, 0, 1)), numbers.get("ref_direction", (1, 0, 0)))


def _points(doc, curve):
    """꺾은선의 점 목록 [(x, y, z), ...]. 꺾은선이 아니면 None."""
    if curve is None or doc.entity(curve) != "polyline":
        return None
    return [(*(doc.value(p, "coordinates") or ()), 0.0, 0.0, 0.0)[:3] for p in doc.many(curve, "points")]


def _length_of(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


# ───────────────────────── 형상 읽기 ─────────────────────────
class _Shapes:
    """표준의 형상 엔티티 → (feature_type, feature_geometry). 기준점의 뜻을 확인하지 못한 값은 비운다."""

    def __init__(self, doc: Document):
        self.doc = doc

    def size(self, node, name):
        """toleranced_length_measure 의 치수."""
        found = self.doc.one(node, name)
        return None if found is None else self.doc.value(found, "theoretical_size")

    def depth_and_floor(self, node, frame):
        """바닥 면(depth) → (깊이, 바닥 Z). 바닥이 비스듬하거나 평면이 아니면 모른다."""
        surface = self.doc.one(node, "depth") if "depth" in dictionary().attributes(self.doc.entity(node)) else None
        if surface is None or self.doc.entity(surface) != "plane":
            return None, None
        at = frame_of(self.doc, self.doc.one(surface, "position"))
        if abs(at.z[2]) < 1 - 1e-6:
            return None, None
        return abs(at.origin[2]), frame.point(at.origin)[2] if frame.upright else None

    def read(self, node):
        doc, kind = self.doc, self.doc.entity(node)
        if doc.is_kind(node, "replicate_feature"):
            return self._pattern(node, kind)
        frame = frame_of(doc, doc.one(node, "feature_placement"))
        depth, floor = self.depth_and_floor(node, frame)
        reader = getattr(self, f"_{kind}", None)
        values = {"depth": depth, "floor_z": floor} | (reader(node, frame) if reader else {})
        geometry = shape_geometry(kind, **values)
        placement = doc.one(node, "feature_placement")
        if placement is not None:
            geometry["placement"] = {name: dict(zip("xyz", map(_round, vector, (9, 9, 9)))) for name, vector in
                                     (("location", frame.origin), ("axis", frame.z), ("ref_direction", frame.x))}
        return (kind if kind in FEATURES else None), geometry

    def _path(self, path, frame):
        """이동 경로 → {length, direction}, 그리고 공작물 좌표의 (시작점, 방향). 곧은 경로만 방향이 있다."""
        doc = self.doc
        local = frame_of(doc, doc.one(path, "placement"))
        kind = doc.entity(path)
        if kind == "linear_path":
            length, way = self.size(path, "distance"), _unit(doc.value(doc.one(path, "its_direction"), "direction_ratios"))
            return length, (local.origin, local.direction(way)) if way else None
        if kind == "general_path":
            points = _points(doc, doc.one(path, "swept_path"))
            if points is None:
                return None, None
            way = _unit([b - a for a, b in zip(points[0], points[-1])])
            straight = way is not None and math.isclose(_length_of(points), math.dist(points[0], points[-1]), rel_tol=1e-9)
            return _length_of(points), (local.point(points[0]), local.direction(way)) if straight else None
        radius = self.size(path, "radius")
        sweep = 360.0 if kind == "complete_circular_path" else abs(doc.value(path, "sweep_angle"))
        return radius * math.radians(sweep), None

    def _slot(self, node, frame):
        doc = self.doc
        length, line = self._path(doc.one(node, "course_of_travel"), frame)
        profile = doc.one(node, "swept_shape")
        width, middle = self._profile_width(profile)
        kinds = ["open" if doc.entity(e) == "open_slot_end_type" else "wall" for e in doc.many(node, "end_conditions")]
        values = {"length": length, "width": width, "ends": kinds if len(kinds) == 2 else None}
        if line and frame.upright:
            start, way = frame.point(line[0]), frame.direction(line[1])
            values["direction"] = way[:2]
            if width is not None and middle is not None:
                side = (-way[1], way[0])
                values["outline"] = [(start[0] + way[0] * s + side[0] * t, start[1] + way[1] * s + side[1] * t)
                                     for s in (0.0, length) for t in (middle - width / 2, middle + width / 2)]
        return values

    def _profile_width(self, profile):
        """홈의 단면 → (폭, 경로에서 단면 가운데까지의 거리). 거리를 정할 수 없으면 None."""
        doc, kind = self.doc, self.doc.entity(profile)
        if kind == "general_profile":
            points = _points(doc, doc.one(profile, "its_profile"))
            if points is None:
                return None, None
            local = frame_of(doc, doc.one(profile, "placement"))
            across = [local.point(p)[1] for p in points]
            return (max(across) - min(across), (max(across) + min(across)) / 2) if max(across) > min(across) else (None, None)
        if "width" in dictionary().attributes(kind):
            return self.size(profile, "width"), 0.0 if doc.one(profile, "placement") is None else None
        if kind == "partial_circular_profile":
            sweep = min(abs(doc.value(profile, "sweep_angle")), 180.0)
            return 2 * self.size(profile, "radius") * math.sin(math.radians(sweep / 2)), None
        return None, None

    def _planar_face(self, node, frame):
        doc = self.doc
        length, line = self._path(doc.one(node, "course_of_travel"), frame)
        width = doc.value(doc.one(doc.one(node, "removal_boundary"), "profile_length"), "its_parameter_value")
        values = {"length": length, "width": width}
        if line and frame.upright:
            values["direction"] = frame.direction(line[1])[:2]
        boundary = doc.one(node, "face_boundary")
        if boundary is not None and frame.upright:
            values["outline"] = self._outline(boundary, frame)
        return values

    def _step(self, node, frame):
        length, line = self._path(self.doc.one(node, "open_boundary"), frame)
        return {"length": length, "direction": frame.direction(line[1])[:2] if line and frame.upright else None}

    def _outline(self, profile, frame, name="closed_profile_shape"):
        """꺾은선으로 적은 윤곽의 공작물 좌표 꼭짓점. 꺾은선이 아니면 None."""
        doc = self.doc
        if name not in dictionary().attributes(doc.entity(profile)):
            return None
        points = _points(doc, doc.one(profile, name))
        local = frame_of(doc, doc.one(profile, "placement"))
        return None if points is None else [frame.point(local.point(p))[:2] for p in points]

    def _closed(self, profile, frame):
        """닫힌 윤곽 → 폭 · 길이. 정해진 꼴의 윤곽은 기준점이 가운데인지 모서리인지 확인하지 못해 X · Y 범위를 비운다."""
        doc, kind = self.doc, self.doc.entity(profile)
        if kind == "rectangular_closed_profile":
            return {"width": self.size(profile, "profile_width"), "length": self.size(profile, "profile_length")}
        if kind in ("circular_closed_profile", "ngon_profile"):
            return dict.fromkeys(("width", "length"), self.size(profile, "diameter"))
        return self._extent([_points(doc, doc.one(profile, "closed_profile_shape"))], self._outline(profile, frame), frame)

    @staticmethod
    def _extent(lines, outline, frame):
        """꺾은선 윤곽들의 국부 x · y 크기. 긴 쪽이 길이다."""
        if any(line is None for line in lines):
            return {}
        points = [p for line in lines for p in line]
        size = [max(p[i] for p in points) - min(p[i] for p in points) for i in (0, 1)]
        if min(size) <= 0:
            return {}
        values = {"length": max(size), "width": min(size)}
        if frame.upright:
            values |= {"direction": (frame.x if size[0] >= size[1] else frame.y)[:2], "outline": outline}
        return values

    def _closed_pocket(self, node, frame):
        return self._closed(self.doc.one(node, "feature_boundary"), frame)

    def _open_pocket(self, node, frame):
        doc, lines, outline = self.doc, [], []
        for name in ("open_boundary", "wall_boundary"):
            profile = doc.one(node, name)
            if profile is None:
                continue
            if doc.entity(profile) != "general_profile":
                return {}
            lines.append(_points(doc, doc.one(profile, "its_profile")))
            outline += self._outline(profile, frame, "its_profile") or []
        return self._extent(lines, outline, frame)

    def _round_hole(self, node, frame):
        bottom = self.doc.one(node, "bottom_condition")
        return {"diameter": self.size(node, "diameter"), "holes": 1,
                "positions": [[_round(c) for c in frame.origin[:2]]] if frame.upright else None,
                "bottom": "through" if self.doc.entity(bottom) == "through_bottom_condition" else "blind"}

    def _pattern(self, node, kind):
        """되풀이하는 형상. 구멍이면 위치를 모아 하나의 형상으로 읽는다 (NC 파서와 같다)."""
        doc = self.doc
        base = doc.one(node, "replicate_base_feature")
        base_kind, geometry = self.read(base)
        geometry.pop("placement", None)
        if base_kind != "round_hole":
            return base_kind, geometry
        frame = frame_of(doc, doc.one(node, "feature_placement"))
        first = frame_of(doc, doc.one(base, "feature_placement")).origin
        spots, count = None, None
        if kind == "general_pattern":
            spots = [frame.point(frame_of(doc, item).origin) for item in doc.many(node, "replicate_locations")]
        elif kind == "rectangular_pattern":
            columns, rows = doc.value(node, "number_of_columns"), doc.value(node, "number_of_rows") or 1
            along = _unit(doc.value(doc.one(node, "its_direction"), "direction_ratios"))
            across = doc.one(node, "row_layout_direction")
            across = _unit(doc.value(across, "direction_ratios")) if across is not None else (0.0, 0.0, 0.0)
            step, row = self.size(node, "spacing"), self.size(node, "row_spacing") or 0.0
            spots = [tuple(f + i * step * a + j * row * b for f, a, b in zip(first, (*along, 0.0)[:3], (*across, 0.0)[:3]))
                     for j in range(rows) for i in range(columns)]
        elif kind == "circular_pattern":
            count, step = doc.value(node, "number_of_feature"), math.radians(doc.value(node, "angle_increment"))
            arm = [f - o for f, o in zip(first, frame.origin)]
            spots = [(frame.origin[0] + arm[0] * math.cos(i * step) - arm[1] * math.sin(i * step),
                      frame.origin[1] + arm[0] * math.sin(i * step) + arm[1] * math.cos(i * step), first[2]) for i in range(count)]
        moved = any(doc.many(node, name) for name in ("relocated_base_feature", "missing_base_feature")
                    if name in dictionary().attributes(kind))
        geometry["holes"] = count or len(spots)
        geometry.pop("positions", None)
        if moved:                                               # 옮기거나 뺀 구멍은 따로 풀지 않는다. 수도 위치도 다르다
            geometry.pop("holes")
        elif frame.upright:
            geometry["positions"] = [[_round(c) for c in spot[:2]] for spot in spots]
        return base_kind, geometry


# ───────────────────────── 툴패스 ─────────────────────────
def _trajectories(doc, operation):
    """공정의 툴패스 [(패스 순번, its_type, 점 목록 또는 None), ...]. 깎는 경로(contact) 하나가 패스 하나다."""
    box = doc.one(operation, "its_toolpath")
    found, number = [], 1
    for path in doc.many(box, "its_list") if box is not None else []:
        kind = doc.value(path, "its_type")
        kind = "contact" if kind == "trajectory_path" else kind
        points = None
        if doc.entity(path) == "cutter_location_trajectory":
            points = _points(doc, doc.one(path, "basiccurve"))
            if points and doc.value(path, "its_direction") is False:
                points = points[::-1]
        found.append((number, kind, points))
        number += kind == "contact"
    return found


def _position(point):
    return None if point is None else {axis: round(value, _DEPTH_DIGITS) + 0.0 for axis, value in zip("XYZ", point)}


def _passes(trajectories):
    paths = []
    for _number, kind, points in trajectories:
        if kind != "contact":
            continue
        values = dict.fromkeys(PASS_KEYS)
        if points:
            values |= {"start": _position(points[0]), "end": _position(points[-1]),
                       "z": round(min(p[2] for p in points), _DEPTH_DIGITS) + 0.0, "length": round(_length_of(points), _PATH_DIGITS)}
        paths.append(values)
    return paths


# ───────────────────────── 확장 읽기 ─────────────────────────
def _local(node):
    return etree.QName(node).localname


def _extras(doc: Document, tag) -> list:
    return [] if doc.extension is None else doc.extension.findall(f"{{{MDB_NS}}}{tag}")


def _number(node, name):
    value = node.get(name)
    return None if value is None else float(value)


def _whole(node, name):
    value = node.get(name)
    return None if value is None else int(value)


def _point_of(node, name):
    value = node.get(name)
    return None if value is None else {axis: None if word == "-" else float(word) for axis, word in zip("XYZ", value.split())}


def _lines_of(node):
    start, end = _whole(node, "line_start"), _whole(node, "line_end")
    return None if start is None or end is None else [start, end]


def _extra_geometry(node) -> dict:
    """mdb:feature 의 크기 → feature_geometry 의 키."""
    geometry = {}
    for item in node.iterchildren(etree.Element):
        name, text = _local(item), (item.text or "").strip()
        if name in GEOMETRY_NUMBERS:
            geometry[name] = float(text)
        elif name in ("x_range", "y_range"):
            geometry[name[0]] = [float(item.get("min")), float(item.get("max"))]
        elif name == "walls":
            geometry["walls"] = {side: item.get(side) for side in SIDES if item.get(side) is not None}
        elif name == "ends":
            geometry["ends"] = text.split()
        elif name == "hole_count":
            geometry["holes"] = int(text)
        elif name == "positions":
            geometry["positions"] = [[float(p.get("x")), float(p.get("y"))] for p in item.iterchildren(etree.Element)]
        elif name in ("bottom", "basis"):
            geometry[name] = text
    return geometry


def _extra_passes(node):
    return [{"nc_lines": _lines_of(p), "start": _point_of(p, "start"), "end": _point_of(p, "end"), "stage": p.get("stage"),
             **{key: _number(p, key) for key in ("z", "ap", "ae", "length", "volume")}}
            for p in node.findall(f"{{{MDB_NS}}}pass")]


# ───────────────────────── 계획 읽기 ─────────────────────────
@dataclass
class StandardPlan:
    """표준 계획 하나에서 읽은 값. 이름은 stepnc_xml_parser.StepNcPlan 과 같다."""
    program_code: str
    project_code: str | None = None
    part_name: str | None = None
    stock: tuple | None = None                # (x, y, z, 원점)
    material: str | None = None
    material_standard: str | None = None
    global_tolerance: float | None = None
    setup_name: str | None = None
    setup_number: int | None = None
    version: str | None = None
    steps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _words(value):
    return " ".join((value or "").split()) or None


class _Names:
    """its_id 는 사람이 붙인 이름이라 비거나 겹칠 수 있다. DB 와 화면에서 가리킬, 겹치지 않는 이름을 준다.

    요소를 id() 로 구분한다. lxml 은 파이썬 쪽에서 잡고 있지 않은 요소의 껍데기를 새로 만들므로 요소도 함께 갖고 있는다.
    """

    def __init__(self, doc, prefix):
        self.doc, self.prefix, self.names, self.used = doc, prefix, {}, set()

    def of(self, node):
        if id(node) not in self.names:
            choices = [_words(self.doc.value(node, "its_id")), node.get("id")]
            name = next((n for n in choices if n and len(n) <= _ID_LIMIT and n not in self.used), None)
            number = len(self.names) + 1
            while name is None or name in self.used:
                name, number = f"{self.prefix}{number}", number + 1
            self.names[id(node)] = name, node
            self.used.add(name)
        return self.names[id(node)][0]


class _Reader:
    def __init__(self, doc: Document):
        self.doc, self.problems, self.warnings = doc, [], list(doc.notes)
        self.shapes = _Shapes(doc)
        self.planned = {}                      # 공구 요소 → (공구 번호, 계획 공구 조각, 요소)
        self.features = {}                     # 형상 요소 → [번호, 종류, 크기, 이름, 요소]
        self.names = {name: _Names(doc, prefix) for name, prefix in (("ws", "WS"), ("feature", "F"), ("operation", "OP"))}
        self.extra = {tag: self._by_target(tag, kinds) for tag, kinds in (
            ("tool", ("machining_tool", "touch_probe")), ("setup", ("setup",)), ("workpiece", ("workpiece",)),
            ("feature", ("manufacturing_feature",)), ("workingstep", ("machining_workingstep",)))}

    def _by_target(self, tag, kinds):
        """확장을 가리키는 대상별로. {id: 요소}. 엉뚱한 것을 가리키거나 둘이 같은 것을 가리키면 문제다."""
        found = {}
        for node in _extras(self.doc, tag):
            key = node.get("ref")
            if key is None or key not in self.doc.ids:
                continue
            if not any(self.doc.is_kind(self.doc.ids[key], kind) for kind in kinds):
                self.problems.append(f"{node.sourceline}행 mdb:{tag} 이(가) 가리키는 {key} 은(는) {_local(self.doc.ids[key])} 입니다")
            elif key in found:
                self.problems.append(f"{node.sourceline}행 mdb:{tag} 둘이 같은 {key} 을(를) 가리킵니다")
            found[key] = node
        return found

    def extra_of(self, tag, node):
        return None if node is None else self.extra[tag].get(node.get("id"))

    def twice(self, extra, name, what):
        """표준 쪽에 이미 있는 값을 mdb 에 또 적었다."""
        self.problems.append(f"{extra.sourceline}행 mdb:{_local(extra)} 의 {name}: 표준 쪽의 {what} 에 이미 있는 값입니다. mdb 쪽을 지워 주세요")

    # ── 순서 ──
    def sequence(self, workplan, setup=None):
        """작업계획을 가공 순서대로 편다. [(machining_workingstep, setup), ...]"""
        doc, found = self.doc, []
        own = doc.one(workplan, "its_setup")
        setup = setup if own is None else own
        for item in doc.many(workplan, "its_elements"):
            kind = doc.entity(item)
            if kind == "machining_workingstep":
                found.append((item, setup))
            elif kind == "workplan":
                found += self.sequence(item, setup)
            elif kind in _NOT_SEQUENTIAL:
                self.problems.append(f"{doc.where(item)}: 조건 · 반복 · 병렬 구조는 가공 순서를 하나로 정할 수 없어 받지 않습니다")
            else:
                self.warnings.append(f"{doc.where(item)}: 가공이 아니라서 워킹스텝으로 만들지 않았습니다")
        return found

    # ── 공구 ──
    def tool(self, node):
        """공정의 공구 → (공구 번호, 계획 공구 조각). 번호는 its_id 가 T6 · T06 · 6 꼴일 때만 안다."""
        key = id(node)
        if key not in self.planned:
            from tool_xml_v2 import tool_to_v1
            doc = self.doc
            number = tool_code_number(doc.value(node, "its_id"))
            number = number or None                              # 0 번은 '번호를 모름' 이다
            if number is None:
                self.warnings.append(f"{doc.where(node)}: its_id '{doc.value(node, 'its_id')}' 가 T번호가 아니라 공구 마스터와 잇지 않았습니다")
            reference = etree.Element("tool_reference")
            if number is not None:
                etree.SubElement(reference, "tool_num").text = str(number)
            try:
                reference.append(tool_to_v1(doc, node, self.extra_of("tool", node), self.warnings))
            except StandardXmlError as e:
                self.warnings += [e.summary, *e.problems]
            etree.indent(reference, space="  ")
            self.planned[key] = number, etree.tostring(reference, encoding="unicode"), node
        return self.planned[key][:2]

    def tool_value(self, node, name):
        """공구의 표준 속성 하나. 그 종류에 없는 속성이면 None."""
        return self.doc.value(node, name) if name in dictionary().attributes(self.doc.entity(node)) else None

    def cutting_data(self, operation, tool):
        """절삭 조건 → (RPM, mm/min). 절삭 속도나 날당 이송으로 적혔으면 공구 제원으로 계산한다."""
        doc, place = self.doc, self.names["operation"].of(operation)
        technology = doc.one(operation, "its_technology")
        attributes = dictionary().attributes(doc.entity(technology))
        read = {name: doc.value(technology, name) for name in ("spindle", "cutspeed", "feedrate", "feedrate_per_tooth") if name in attributes}
        rpm = None if read.get("spindle") is None else unit_value(abs(read["spindle"]), SPINDLE_FACTOR)
        if rpm is None and read.get("cutspeed") is not None:
            diameter = self.tool_value(tool, "effective_cutting_diameter")
            if diameter:
                rpm = round(read["cutspeed"] * 60000 / (math.pi * diameter), 3)
                self.warnings.append(f"{place}: 절삭 속도 {read['cutspeed']:g} m/s 를 공구 지름 {diameter:g} mm 로 {rpm:g} RPM 으로 바꿔 적었습니다")
            else:
                self.warnings.append(f"{place}: 절삭 속도로 적혀 있는데 공구 지름을 몰라 회전수를 비웠습니다")
        feed = unit_value(read.get("feedrate"), FEED_FACTOR)
        if feed is None and read.get("feedrate_per_tooth") is not None:
            teeth = self.tool_value(tool, "number_of_effective_teeth")
            if teeth and rpm:
                feed = round(read["feedrate_per_tooth"] * teeth * rpm, 3)
                self.warnings.append(f"{place}: 날당 이송 {read['feedrate_per_tooth']:g} mm 를 {teeth}날 · {rpm:g} RPM 으로 {feed:g} mm/min 로 바꿔 적었습니다")
            else:
                self.warnings.append(f"{place}: 날당 이송으로 적혀 있는데 날 수나 회전수를 몰라 이송속도를 비웠습니다")
        return rpm, feed

    # ── 형상 ──
    def feature(self, node):
        key = id(node)
        if key not in self.features:
            doc, extra = self.doc, self.extra_of("feature", node)
            kind, geometry = self.shapes.read(node)
            name, number = self.names["feature"].of(node), None
            if extra is not None:
                told = extra.get("feature_type")
                if told is not None and kind is not None and told != kind:
                    self.problems.append(f"{extra.sourceline}행 mdb:feature 의 feature_type 은 {told} 인데 표준 쪽의 형상은 {_local(node)} 입니다")
                kind, number = kind or told, _whole(extra, "feature_no")
                geometry.pop("placement", None)
                geometry |= _extra_geometry(extra)
            if kind is None:
                self.warnings.append(f"{name}: 형상 {_local(node)} 은(는) 이 시스템이 분류하는 여섯 가지가 아니라 종류를 비웠습니다")
            self.features[key] = [number, kind, geometry or None, name, node]
        return self.features[key]

    def number_features(self):
        """번호를 적지 않은 형상에 처음 나온 순서대로 번호를 준다. 적힌 번호는 건너뛴다."""
        taken = {f[0] for f in self.features.values() if f[0] is not None}
        for ordinal, feature in enumerate(self.features.values(), start=1):
            if feature[0] is None:
                number = ordinal
                while number in taken:
                    number += 1
                feature[0] = number
                taken.add(number)

    # ── 스텝 ──
    def step(self, node, setup):
        doc, extra = self.doc, self.extra_of("workingstep", node)
        operation, feature = doc.one(node, "its_operation"), doc.one(node, "its_feature")
        tool = doc.one(operation, "its_tool")
        kind = doc.entity(operation)
        attributes = dictionary().attributes(kind)
        number, spec = self.tool(tool)
        rpm, feed = self.cutting_data(operation, tool)

        def own(name):
            return doc.value(operation, name) if name in attributes else None
        strategy = doc.one(operation, "its_machining_strategy") if "its_machining_strategy" in attributes else None
        strategy = doc.entity(strategy) if strategy is not None else None
        strategy = None if strategy == "drilling_type_strategy" else STRATEGY_NAMES.get(strategy, strategy)
        radial = own("radial_cutting_depth")
        trajectories = _trajectories(doc, operation)
        paths = _passes(trajectories) if trajectories else None
        if any(points is None for _n, _k, points in trajectories):
            self.warnings.append(f"{self.names['ws'].of(node)}: 꺾은선(polyline)이 아닌 툴패스는 그림과 절삭 거리에서 뺐습니다. 원문에는 남아 있습니다")
        if extra is not None:
            for name in ("order", "tool_code", "operation_type", "spindle_speed", "feed_rate"):
                if extra.get(name) is not None:
                    self.twice(extra, name, "워킹스텝")
            for name, value in (("strategy", strategy), ("radial_cutting_depth", radial)):
                if extra.get(name) is not None and value is not None:
                    self.twice(extra, name, "공정")
            strategy, radial = strategy or extra.get("strategy"), _number(extra, "radial_cutting_depth") if radial is None else radial
            passes = _extra_passes(extra)
            if passes and paths is not None:
                self.twice(extra, "pass", "its_toolpath")
            paths = passes or paths
        known = paths or []
        lengths = [p["length"] for p in known]
        distance = round(sum(lengths), _PATH_DIGITS) or None if known and None not in lengths else None
        told = {} if extra is None else {
            "pass_count": _whole(extra, "pass_count"), "nc_line_start": _whole(extra, "line_start"), "nc_line_end": _whole(extra, "line_end"),
            "start_position": _point_of(extra, "start"), "end_position": _point_of(extra, "end"),
            "cutting_distance": _number(extra, "cutting_distance"), "removed_volume": _number(extra, "removed_volume")}

        def first(name, other):
            return told[name] if told.get(name) is not None else other
        allowance = own("allowance_bottom")
        self.feature(feature)
        return {
            "tool_number": number or 0, "xml_tool_code": format_tool_code(number), "operation_type": kind,
            "feed_rate": feed, "spindle_speed": rpm,
            "depth_of_cut": own("axial_cutting_depth") if "axial_cutting_depth" in attributes else own("cutting_depth"),
            "radial_cutting_depth": radial,
            "pass_count": first("pass_count", None if paths is None else len(paths)),
            "nc_line_start": first("nc_line_start", None), "nc_line_end": first("nc_line_end", None),
            "start_position": first("start_position", known[0]["start"] if known else None),
            "end_position": first("end_position", known[-1]["end"] if known else None),
            "cutting_distance": first("cutting_distance", distance), "removed_volume": first("removed_volume", None),
            "feature_no": feature, "strategy": strategy, "toolpaths": paths,
            "plan_step_id": self.names["ws"].of(node), "operation_id_ref": self.names["operation"].of(operation),
            "allowance": own("allowance_side") if allowance is None else allowance,
            "setup_info": self.setup_info(node, setup),
            "plan_note": None if extra is None else (extra.findtext(f"{{{MDB_NS}}}note") or "").strip() or None,
            "planned_tool_spec": spec, "spec_xml": self.fragment(node, operation)}

    def called_only(self, extra):
        """부르기만 하고 깎지 않은 공구. 표준의 가공 워킹스텝이 아니라서 mdb 에만 있다."""
        number = tool_code_number(extra.get("tool_code"))
        values = dict.fromkeys(("depth_of_cut", "radial_cutting_depth", "nc_line_start", "nc_line_end", "start_position", "end_position",
                                "cutting_distance", "removed_volume", "feature_no", "strategy", "toolpaths", "plan_step_id",
                                "operation_id_ref", "allowance", "setup_info", "planned_tool_spec", "spec_xml"))
        return values | {"tool_number": number or 0, "xml_tool_code": format_tool_code(number), "operation_type": extra.get("operation_type"),
                         "feed_rate": _number(extra, "feed_rate"), "spindle_speed": _number(extra, "spindle_speed"),
                         "pass_count": _whole(extra, "pass_count") or 0,
                         "plan_note": (extra.findtext(f"{{{MDB_NS}}}note") or "").strip() or None}

    def plane_height(self, surface):
        if surface is None or self.doc.entity(surface) != "plane":
            return None
        at = frame_of(self.doc, self.doc.one(surface, "position"))
        return _round(at.origin[2], _DEPTH_DIGITS) if abs(at.z[2]) > 1 - 1e-6 else None

    def setup_info(self, node, setup):
        extra = self.extra_of("setup", setup)
        said = {} if extra is None else extra.attrib
        height = self.plane_height(self.doc.one(node, "its_secplane"))
        if height is None and setup is not None:
            height = self.plane_height(self.doc.one(setup, "its_secplane"))
        name = said.get("name") or (_words(self.doc.value(setup, "its_id")) if setup is not None else None)
        number = said.get("setup_number")
        return {"name": name, "work_offset": said.get("work_offset"), "safe_z": height, "approach_dir": said.get("approach_dir"),
                "setup_number": None if number is None else int(number), "clamp_note": said.get("clamp_note")}

    def fragment(self, node, operation):
        """워킹스텝과 그 공정만 떼어 낸 조각. 툴패스는 커서 뺀다 (전체는 원문에 있다)."""
        copied, inner = copy.deepcopy(node), copy.deepcopy(operation)
        for path in inner.findall("Its_toolpath"):
            inner.remove(path)
        copied.tail = inner.tail = None
        box = copied.find("Its_operation")
        for child in list(box):
            box.remove(child)
        box.append(inner)
        etree.cleanup_namespaces(copied, keep_ns_prefixes=["xsi"] if XSI_NS in copied.nsmap.values() else None)
        etree.indent(copied, space="  ")
        return etree.tostring(copied, encoding="unicode")

    # ── 소재와 부품 ──
    def workpiece(self, project, steps):
        """계획의 공작물. 과제에 적힌 것이 여럿이면 첫 형상이 가리키는 것이다."""
        pieces = self.doc.many(project, "its_workpieces") if project is not None else []
        if len(pieces) == 1:
            return pieces[0]
        feature = self.doc.one(steps[0][0], "its_feature")
        named = self.doc.one(feature, "its_workpiece") if "its_workpiece" in dictionary().attributes(self.doc.entity(feature)) else None
        if len(pieces) > 1:
            self.warnings.append(f"공작물(workpiece)이 {len(pieces)}개라 첫 워킹스텝이 깎는 것을 부품으로 봤습니다")
        return named if named is not None else pieces[0] if pieces else None

    def stock(self, piece):
        """소재 블록 → (x, y, z, 원점). 원소재(its_rawpiece)에 적힌 것이 먼저다."""
        doc = self.doc
        raw = doc.one(piece, "its_rawpiece")
        box = next((b for b in (doc.one(p, "its_bounding_geometry") for p in (raw, piece) if p is not None) if b is not None), None)
        if box is None:
            return None
        if doc.entity(box) != "block":
            self.warnings.append(f"소재 형상이 직육면체(block)가 아니라 소재 크기를 비웠습니다: {_local(box)}")
            return None
        frame, size = frame_of(doc, doc.one(box, "position")), [doc.value(box, axis) for axis in "xyz"]
        corners = [frame.point([s * on for s, on in zip(size, (i & 1, i >> 1 & 1, i >> 2))]) for i in range(8)]
        low, high = ([f(c[i] for c in corners) for i in range(3)] for f in (min, max))
        extent = [_round(b - a) for a, b in zip(low, high)]
        if sorted(extent) != sorted(_round(s) for s in size):
            self.warnings.append("소재 블록이 축에 비스듬해 소재 크기를 비웠습니다")
            return None
        if max(abs(low[0]), abs(low[1]), abs(high[2])) < 1e-6:
            origin = "corner"
        elif max(abs(low[0] + high[0]), abs(low[1] + high[1]), abs(high[2])) < 1e-6:
            origin = "center"
        else:
            origin = "corner"
            self.warnings.append("공작물 원점이 소재 윗면의 모서리도 가운데도 아닙니다. 원점을 'corner' 로 적었으니 부품의 소재 원점을 확인해 주세요. "
                                 f"소재 윗면은 Z{high[2]:g}, 가장 작은 모서리는 X{low[0]:g} Y{low[1]:g} 입니다. 형상 좌표는 파일에 적힌 그대로입니다")
        return (*extent, origin)

    def limited(self, name, value, label):
        if value is not None and len(value) > _LIMITS[name]:
            self.problems.append(f"{label}은(는) {_LIMITS[name]}자까지 적을 수 있습니다 ({len(value)}자)")
        return value

    # ── 전체 ──
    def plan(self) -> StandardPlan:
        doc = self.doc
        project = next(iter(doc.instances("project")), None)
        if project is not None:
            main = doc.one(project, "main_workplan")
        else:                                                    # project 가 없는 조각 파일: 다른 계획에 들어 있지 않은 작업계획
            plans = doc.instances("workplan")
            inside = {id(child) for plan in plans for child in doc.many(plan, "its_elements")}
            roots = [plan for plan in plans if id(plan) not in inside]
            if len(roots) != 1:
                raise StandardXmlError("공정계획의 시작점을 알 수 없습니다.", [
                    f"과제(project)가 없고, 맨 위의 작업계획(workplan)이 {len(roots)}개입니다. project 하나의 main_workplan 으로 적어 주세요"])
            main = roots[0]
        ordered = self.sequence(main)
        if not ordered and not self.problems:
            self.problems.append("가공 워킹스텝(machining_workingstep)이 하나도 없습니다")
        if self.problems:
            raise StandardXmlError("받을 수 없는 공정계획입니다.", self.problems)
        steps = [self.step(node, setup) for node, setup in ordered]
        self.number_features()
        for step in steps:
            number, kind, geometry, name, _node = self.features[id(step["feature_no"])]
            step |= {"feature_no": number, "feature_type": kind, "feature_geometry": geometry, "feature_id_ref": name}
        steps = self.with_called_tools(steps)
        for order, step in enumerate(steps, start=1):
            step["step_order"] = order
        plan = self.head(project, main, ordered)
        plan.steps, plan.warnings = steps, list(dict.fromkeys(self.warnings))
        if self.problems:
            raise StandardXmlError(f"{len(self.problems)}곳을 고쳐야 받을 수 있는 공정계획입니다.", self.problems)
        return plan

    def with_called_tools(self, steps):
        """깎지 않고 부르기만 한 공구를 적힌 순서에 끼워 넣는다."""
        for extra in sorted((n for n in _extras(self.doc, "workingstep") if n.get("ref") is None),
                            key=lambda n: _whole(n, "order") or 10 ** 9):
            order = _whole(extra, "order") or len(steps) + 1
            step = self.called_only(extra) | {"feature_type": None, "feature_geometry": None, "feature_id_ref": None}
            steps.insert(min(order - 1, len(steps)), step)
        return steps

    def head(self, project, main, ordered) -> StandardPlan:
        doc = self.doc
        extra = next(iter(_extras(doc, "plan")), None)
        said = {} if extra is None else extra.attrib
        program = said.get("program_code") or (_words(doc.value(project, "its_id")) if project is not None else None) \
            or _words(doc.value(main, "its_id"))
        if program is None:
            self.problems.append("프로그램 이름이 없습니다. project 나 workplan 의 its_id 에 적어 주세요")
        setups = {id(setup): setup for _node, setup in ordered if setup is not None}
        setup = next(iter(setups.values())) if len(setups) == 1 else None
        inner = self.extra_of("setup", setup)
        setup_name = said.get("plan_name") or (inner.get("name") if inner is not None else None) \
            or (_words(doc.value(setup, "its_id")) if setup is not None else None)
        number = said.get("setup_number") or (inner.get("setup_number") if inner is not None else None)
        plan = StandardPlan(self.limited("program_code", program, "프로그램 이름"), version=self.limited("version", said.get("version"), "버전"),
                            setup_name=self.limited("plan_name", setup_name, "셋업 이름"), setup_number=None if number is None else int(number))
        piece = self.workpiece(project, ordered)
        if piece is None:
            self.warnings.append("공작물(workpiece)이 없어 부품 정보를 비웠습니다")
            return plan
        about = self.extra_of("workpiece", piece)
        about = {} if about is None else about.attrib
        plan.project_code = self.limited("project_code", about.get("project_code"), "과제 이름")
        plan.part_name = self.limited("part_name", about.get("part_name") or _words(doc.value(piece, "its_id")), "부품 이름")
        plan.stock, plan.global_tolerance = self.stock(piece), doc.value(piece, "global_tolerance")
        material = doc.one(piece, "its_material")
        if material is not None:
            plan.material = self.limited("material", _words(doc.value(material, "material_identifier")), "소재 이름")
            plan.material_standard = self.limited("material_standard", _words(doc.value(material, "standard_identifier")), "소재 규격")
        return plan


def _checked(content) -> Document:
    doc = read_document(content)
    if doc.problems:
        raise StandardXmlError(f"{len(doc.problems)}곳이 ISO 14649 표준 형식에 맞지 않습니다.", doc.problems)
    if doc.extension is not None and doc.extension.get("kind") != "milling_plan":
        raise StandardXmlError(f"mdb:extension 의 kind 가 {doc.extension.get('kind')} 입니다. 공정계획이면 milling_plan 이어야 합니다.")
    return doc


def read_standard_plan(content: bytes) -> StandardPlan:
    """표준 형식의 공정계획을 검사하고 읽는다. 받을 수 없으면 StandardXmlError (고칠 곳 목록 포함)."""
    doc = _checked(content)
    if doc.generated_from_nc:
        raise StandardXmlError(
            "이 시스템이 NC 로 만들어 내보낸 XML 이라 공정계획으로 넣지 않습니다. 고쳐서 계획으로 쓰려면 mdb:extension 의 generated_from "
            "속성과 header 의 originating_system 에 적힌 'generated from NC' 를 지우고 넣어 주세요.")
    return _Reader(doc).plan()


def standard_moves(content: bytes, plan_step_id) -> list:
    """워킹스텝 하나의 이동 좌표. [(패스 순번, its_type, [(x, y, z), ...]), ...]"""
    doc = _checked(content)
    names = _Names(doc, "WS")
    reader = _Reader(doc)
    project = next(iter(doc.instances("project")), None)
    plans = [doc.one(project, "main_workplan")] if project is not None else doc.instances("workplan")
    for node, _setup in (item for plan in plans for item in reader.sequence(plan)):
        if names.of(node) == plan_step_id:
            return [(number, kind, points) for number, kind, points in _trajectories(doc, doc.one(node, "its_operation")) if points]
    return []
