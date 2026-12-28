"""NC 에서 읽은 워킹스텝을 표준 형식(ISO 14649-10 · 11, ISO 10303-28)의 공정계획 XML 로 적는다.

  standard_plan_from_steps   workingstep 의 값 목록 → 파일 내용. 표준이 요구하는 값이 모자라면 StandardXmlError 에
                             무엇이 모자란지 적는다. 모자란 채로 적거나 지어낸 값으로 채우지 않는다
  nc_states                  NC 원문에서 그 줄에 살아 있는 지령(회전 방향 · 절삭유 · 급송 높이 등)

값이 오는 곳
  DB 의 워킹스텝   공구 · 이송 · 회전수 · 절입 · 형상 · 패스 요약
  공구 마스터      공구 제원 (tool.spec_xml)
  보관된 NC 원문   DB 에 없는 것: 회전 방향, 절삭유, 속도 조절 금지, 안전 높이, 고정 사이클의 종류
표준에 자리가 없는 값(NC 줄, 깎인 넓이, 근거 등)은 mdb:extension 에 적는다. 표준에서 계산할 수 있는 값은 다시 적지 않는다.

가정으로 적는 값은 셋이고, 파일의 mdb 쪽에 근거를 남긴다: 치수 공차 0, 엔드밀의 진입각 90도, 옆면을 따로 정삭하지 않는 황삭의 옆면 여유 0.
"""
import json
import math
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from lxml import etree

from iso14649_schema import dictionary
from job_manager import material_is_known, normalize_stock
from natural_sort import natural_sorted
from parsers.nc_parser import _CANNED_CYCLES, _COMMENT_RE, _M6_RE, _T_RE, _WORD_RE, _read_nc_text
from parsers.stepnc_plan_v2 import (AREA_FEATURES, FEED_FACTOR, GEOMETRY_NUMBERS, SIDES, SPINDLE_FACTOR, STRATEGY_NAMES,
                                    shape_geometry)
from stepnc_binding import Ref, StandardXmlError, Writer, direction, new, placement, plane, polyline
from tool_codes import format_tool_code, tool_code_number
from xml_safe import read_xml

OPERATIONS = ("plane_rough_milling", "plane_finish_milling", "side_rough_milling", "side_finish_milling",
              "bottom_and_side_rough_milling", "bottom_and_side_finish_milling", "drilling", "center_drilling",
              "counter_sinking", "boring", "reaming", "back_boring", "tapping", "thread_drilling")
_STRATEGY_ENTITY = {"unidirectional": "unidirectional", "bidirectional": "bidirectional",
                    **{name: entity for entity, name in STRATEGY_NAMES.items()}}
_ENDMILLS = ("endmill", "ballnose_endmill", "bullnose_endmill", "profiled_end_mill", "shouldermill")
MAX_HOLES = 20                           # DB 의 feature_geometry.positions 가 적어 두는 구멍 수 (nc_geometry)
# 깎인 넓이가 폭 × 길이와 이보다 더 다르면 직사각형이 아니라고 본다
_NOT_RECTANGLE = 0.03
ZERO_TOLERANCE = "공차를 알 수 없어 0으로 가정 (표준의 치수에는 공차가 꼭 있어야 한다)"


# ───────────────────────── NC 원문 읽기 ─────────────────────────
_M_RE = re.compile(r"(?<![#A-Z])M0*(\d{1,3})(?![0-9])")
_G_RE = re.compile(r"(?<![#A-Z])G0*(\d{1,2})(?:\.(\d))?(?![0-9])")
# 뜻이 모든 제어기에서 같은 M 코드. 나머지는 장비 제작사마다 달라 해석하지 않고 알린다
_COMMON_M = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 13, 14, 19, 29, 30, 48, 49, 98, 99}
_NOT_WORK_COORDINATES = {10, 28, 30, 52, 53, 92}


@dataclass(frozen=True)
class NcState:
    """NC 의 어느 줄에서 살아 있는 지령."""
    spindle: str | None = None           # M3(시계 방향) / M4 / None(멈춤 또는 모름)
    coolant: bool = False
    per_revolution: bool = False         # G95: 이송이 회전당
    override_off: bool = False           # M49: 속도 조절 금지
    rigid: bool = False                  # M29 · G84.2: 동기 탭
    cycle: int | None = None             # 고정 사이클
    safe_z: float | None = None          # 공구를 바꾼 뒤 급송으로 간 가장 높은 Z
    compensation: str | None = None      # G41 / G42
    inch: bool = False
    machine_codes: tuple = ()            # 해석하지 않은 M 코드


def nc_states(nc_input, lines) -> dict[int, NcState]:
    """NC 원문에서 줄 번호마다 살아 있는 지령. 줄 번호는 1부터이고 nc_parser 와 같다."""
    content, wanted, found = _read_nc_text(nc_input), set(lines), {}
    blocks = [_COMMENT_RE.sub("", line).strip().upper() for line in content.splitlines()]
    uses_m6 = any(_M6_RE.search(block) for block in blocks)
    now, absolute, rapid, tool = NcState(), True, True, None
    for number, block in enumerate(blocks, start=1):
        called = _T_RE.search(block)
        if (uses_m6 and _M6_RE.search(block)) or (not uses_m6 and called and called[1] != tool):
            now = replace(now, safe_z=None, rigid=False, machine_codes=(), cycle=None)
        tool = called[1] if called else tool
        codes = [(int(code), part) for code, part in _G_RE.findall(block)]
        plain = {code for code, _part in codes}
        for code, part in codes:
            if code in (90, 91):
                absolute = code == 90
            elif code in (0, 1, 2, 3):
                rapid, now = code == 0, replace(now, cycle=None)
            elif code == 80:
                now = replace(now, cycle=None)
            elif code in _CANNED_CYCLES:
                now = replace(now, cycle=code, rigid=now.rigid or (code == 84 and part in ("2", "3")))
            elif code in (94, 95):
                now = replace(now, per_revolution=code == 95)
            elif code in (20, 21):
                now = replace(now, inch=code == 20)
            elif code in (40, 41, 42):
                now = replace(now, compensation=None if code == 40 else f"G{code}")
        machine = [int(code) for code in _M_RE.findall(block)]
        for code in machine:
            if code in (3, 4, 13, 14):
                now = replace(now, spindle="M3" if code in (3, 13) else "M4", coolant=now.coolant or code > 4)
            elif code in (7, 8):
                now = replace(now, coolant=True)
            elif code in (48, 49):
                now = replace(now, override_off=code == 49)
            elif code == 29:
                now = replace(now, rigid=True)
            elif code not in _COMMON_M and code not in now.machine_codes:
                now = replace(now, machine_codes=(*now.machine_codes, code))
        height = {letter: float(value) for letter, value in _WORD_RE.findall(block)}.get("Z")
        if height is not None and absolute and now.cycle is None and (rapid or 43 in plain) and not plain & _NOT_WORK_COORDINATES:
            now = replace(now, safe_z=height if now.safe_z is None else max(height, now.safe_z))
        if number in wanted:
            found[number] = now
        for code in machine:                                    # 이동과 같은 줄의 정지 지령은 이동이 끝난 뒤에 듣는다
            if code == 5:
                now = replace(now, spindle=None)
            elif code == 9:
                now = replace(now, coolant=False)
    return found


# ───────────────────────── 모자란 값 ─────────────────────────
class _Missing:
    """표준이 요구하는데 없는 값. 같은 까닭은 스텝 번호를 모아 한 줄로 적는다."""

    def __init__(self):
        self.of_steps, self.others = {}, []

    def step(self, order, why):
        orders = self.of_steps.setdefault(why, [])
        if order not in orders:
            orders.append(order)

    def lines(self):
        return natural_sorted(self.others) + [f"워킹스텝 {_ranges(orders)}: {why}" for why, orders in self.of_steps.items()]


def _ranges(numbers):
    """[1, 2, 3, 7] → '1~3, 7'"""
    spans = []
    for n in sorted(numbers):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}~{b}" for a, b in spans)


# ───────────────────────── 형상 ─────────────────────────
@dataclass
class _Area:
    """바닥이 있는 형상의 자리. 길이 방향 u 와 그 왼쪽 v 로 적은 직사각형이다."""
    length: float
    width: float
    depth: float
    floor: float
    middle: tuple
    u: tuple

    @property
    def v(self):
        return -self.u[1], self.u[0]

    @property
    def top(self):
        return round(self.floor + self.depth, 6)

    def at(self, s, t):
        """가운데에서 길이 방향으로 s, 옆으로 t 간 자리."""
        return tuple(round(m + a * s + b * t, 6) for m, a, b in zip(self.middle, self.u, self.v))

    def corners(self):
        return [self.at(s * self.length / 2, t * self.width / 2) for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def _known(geometry, *names):
    return all(geometry.get(name) is not None for name in names)


def _area_of(geometry) -> _Area | None:
    if not _known(geometry, "length", "width", "depth", "floor_z", "x", "y", "axis_deg") \
            or min(geometry["length"], geometry["width"], geometry["depth"]) <= 0:
        return None
    angle = math.radians(geometry["axis_deg"])
    return _Area(geometry["length"], geometry["width"], geometry["depth"], geometry["floor_z"],
                 tuple(sum(geometry[axis]) / 2 for axis in "xy"), tuple(round(c, 12) + 0.0 for c in (math.cos(angle), math.sin(angle))))


def _overlap_share(inner, outer):
    """inner 의 X · Y 범위가 outer 안에 든 비율."""
    share = 1.0
    for axis in "xy":
        (a0, a1), (b0, b1) = inner[axis], outer[axis]
        share *= max(0.0, min(a1, b1) - max(a0, b0)) / (a1 - a0) if a1 > a0 else 0.0
    return share


class _PlanWriter:
    def __init__(self, steps, part, program_code, tool_specs, nc_text):
        self.steps = [self._plain(step) for step in steps]
        self.part, self.program = part, program_code or "PLAN1"
        self.missing, self.specs = _Missing(), tool_specs
        self.cutting = [s for s in self.steps if not self._called_only(s)]
        self.states = nc_states(nc_text, [s["nc_line_start"] for s in self.cutting if s["nc_line_start"]]) if nc_text else {}
        self.has_nc = bool(nc_text)
        self.stock = normalize_stock(*(part.get(f"stock_{axis}") for axis in "xyz"), part.get("stock_origin"))
        self.writer = Writer(self.program, "milling_plan", from_nc=True)
        self.tools = {}                  # 공구 번호 → (Ref 또는 None, 공구 태그 또는 None, 칸)
        self.features = {}               # 형상 번호 → Ref
        self.tolerance = self._tolerance()

    @staticmethod
    def _plain(step):
        """JSON 칸을 글자로 주는 DB 도 받는다."""
        return {key: json.loads(value) if key in ("feature_geometry", "toolpaths", "start_position", "end_position")
                and isinstance(value, str) else value for key, value in step.items()}

    @staticmethod
    def _called_only(step):
        return not step["pass_count"] and step["nc_line_start"] is None and step["feature_no"] is None and not step["toolpaths"]

    # ── 치수 ──
    def _tolerance(self):
        """모든 치수에 붙이는 공차와 그 근거. 부품의 전역 공차를 모르면 0 이다.

        plus_minus_value 는 0 을 적을 수 없는 자료형이라, 0 은 limits_and_fits(편차 0, 등급 0)로 적는다.
        """
        given = self.part.get("global_tolerance")
        if not given or given <= 0:
            return new("limits_and_fits", deviation=0.0, grade=0.0), ZERO_TOLERANCE
        decimals = max(-Decimal(repr(float(given))).normalize().as_tuple().exponent, 0)        # 0.05 → 2
        return new("plus_minus_value", upper_limit=given, lower_limit=given, significant_digits=decimals), f"부품의 전역 공차 ±{given:g} mm"

    def size(self, value):
        return new("toleranced_length_measure", theoretical_size=value, implicit_tolerance=self.tolerance[0])

    # ── 공구 ──
    def _tool_tag(self, step):
        """공구 마스터에 저장된 공구 태그. 없거나 번호가 다르면 None."""
        spec = self.specs.get(step["step_order"])
        try:
            tool = read_xml(spec, remove_blank_text=True) if spec else None
        except (etree.XMLSyntaxError, ValueError):
            return None
        if tool is None:
            return None
        code = tool.findtext("identification/tool_code")
        return tool if tool_code_number(code) == step["tool_number"] else None

    def write_tools(self):
        from tool_xml import read_tool_cells
        from tool_xml_v2 import COMPLETE, NOT_STANDARD, PROBE_TAG, write_tool
        used = {s["tool_number"] for s in self.cutting}
        for step in self.steps:
            number = step["tool_number"]
            if number in self.tools or step["xml_tool_code"] is None:
                continue
            code, tool = format_tool_code(number), self._tool_tag(step)
            if tool is None:
                self.tools[number] = None, None, {}
                if number in used:
                    self.missing.others.append(f"{code}: 공구 마스터에 이 번호로 장착된 공구가 없습니다")
                continue
            ref, verdict = write_tool(self.writer, tool, code)
            self.tools[number] = ref, tool.tag, read_tool_cells(tool)
            if number not in used:
                continue
            if verdict.status == NOT_STANDARD or tool.tag == PROBE_TAG:
                self.missing.others.append(f"{code}: 가공 공정의 공구로 적을 수 없는 종류입니다 ({tool.tag})")
            elif verdict.status != COMPLETE:
                self.missing.others.append(f"{code}: {', '.join(verdict.reasons)}")

    def cell(self, step, name) -> float | None:
        value = self.tools.get(step["tool_number"], (None, None, {}))[2].get(name)
        return float(value) if value else None

    # ── 형상 ──
    def write_feature(self, number, steps):
        """형상 하나. 표준에 적은 형상을 가리키는 Ref, 적을 수 없으면 None."""
        first = steps[0]
        kind, geometry = first["feature_type"], first["feature_geometry"] or {}
        orders = [s["step_order"] for s in steps]
        if kind is None or not geometry:
            for order in orders:
                self.missing.step(order, "가공 형상을 모릅니다. 부품의 소재 크기와 공구 직경을 넣으면 정해집니다")
            return None
        self.note = None
        if kind == "round_hole" and "positions" in geometry:
            written = self._holes(geometry, first)
        elif kind == "round_hole":
            written = self._milled_hole(geometry, first)
        else:
            written = self._area(kind, geometry, steps)
        if written is None:
            for order in orders:
                self.missing.step(order, "형상의 크기나 위치가 비어 있습니다. 워킹스텝을 NC 에서 다시 계산해 주세요")
            return None
        entity, values, derived = written
        ref = self.writer.add(entity, f"F{number}", its_id=f"F{number}", its_workpiece=Ref("workpiece", "WP1"),
                              its_operations=[Ref(s["operation_type"], f"OP{s['step_order']:02d}") for s in steps
                                              if s["operation_type"] in OPERATIONS], **values)
        self.extra_features.append((ref, None if ref.entity == kind or entity == "general_pattern" else kind, number, geometry, derived, self.note))
        return ref

    def _plain_feature(self, x, y, top, depth, u, why):
        """표준의 여섯 형상으로 적을 수 없는 것. 자리와 바닥만 적고 크기는 mdb 에 둔다."""
        self.note = why
        return "toolpath_feature", {"feature_placement": placement(x, y, top, (0, 0, 1), (*u, 0)), "depth": plane(-depth)}, \
            {"depth": depth, "floor_z": round(top - depth, 3)}

    def _area(self, kind, geometry, steps):
        area = _area_of(geometry)
        if area is None:
            return None
        origin = area.at(-area.length / 2, 0)
        why = self._not_rectangle(geometry, steps)
        if why or kind not in AREA_FEATURES:
            return self._plain_feature(*origin, area.top, area.depth, area.u, why or f"표준에 없는 형상 종류입니다: {kind}")
        writer = getattr(self, f"_write_{kind}")
        written = writer(area, geometry, origin, steps)
        if written is None:
            return self._plain_feature(*origin, area.top, area.depth, area.u, "벽의 배치를 알 수 없어 형상의 종류만 mdb 에 적었습니다")
        values, shape = written
        values.setdefault("feature_placement", placement(*origin, area.top, (0, 0, 1), (*area.u, 0)))
        return kind, values | {"depth": plane(-area.depth)}, \
            shape_geometry(kind, depth=area.depth, floor_z=round(area.top - area.depth, 6), **({"direction": area.u} | shape))

    def _not_rectangle(self, geometry, steps):
        """깎인 자리가 직사각형이 아니면 그 까닭. 더 깊은 다른 형상이 파낸 넓이와 공구가 남기는 모서리는 넣고 본다."""
        if geometry.get("area") is None:
            return None
        whole = geometry["length"] * geometry["width"]
        seen = geometry["area"]
        for other in self.shapes.values():
            if other is not geometry and _known(other, "area", "x", "y", "floor_z") and other["floor_z"] < geometry["floor_z"] - 1e-6:
                seen += other["area"] * _overlap_share(other, geometry)
        radius = min(filter(None, (self.cell(s, "cutter_diameter") for s in steps)), default=0.0) / 2
        walls = [geometry.get("walls", {}).get(side) == "wall" for side in ("start", "left", "end", "right")]
        seen += sum(a and b for a, b in zip(walls, walls[1:] + walls[:1])) * (1 - math.pi / 4) * radius ** 2
        if abs(seen - whole) <= _NOT_RECTANGLE * whole:
            return None
        return f"깎인 자리가 폭 × 길이의 직사각형과 달라(넓이가 {seen / whole:.0%}) toolpath_feature 로 적었습니다"

    def _write_slot(self, area, geometry, _origin, steps):
        ends = list(geometry.get("ends") or ())
        if len(ends) != 2:
            return None
        diameter = min(filter(None, (self.cell(s, "cutter_diameter") for s in steps)), default=None)

        def end(kind):
            if kind == "open":
                return new("open_slot_end_type")
            if diameter is None:
                return None
            if area.width <= diameter * 1.02:
                return new("radiused_slot_end_type")
            return new("flat_slot_end_type", corner_radius1=self.size(diameter / 2), corner_radius2=self.size(diameter / 2))
        kinds = [end(kind) for kind in ends]
        if None in kinds:
            return None
        self._corner_note(steps)
        half, depth = area.width / 2, area.depth
        return ({"course_of_travel": new("linear_path", distance=self.size(area.length), its_direction=direction(1, 0, 0)),
                 "swept_shape": new("general_profile", its_profile=polyline([(0, -half, 0), (0, -half, -depth), (0, half, -depth), (0, half, 0)])),
                 "end_conditions": kinds},
                {"length": area.length, "width": area.width, "ends": ends, "outline": area.corners()})

    def _write_planar_face(self, area, _geometry, _origin, _steps):
        """모서리에서 시작해 길이 방향으로 쓸어 가는 면. 경계도 꺾은선으로 함께 적어 자리를 분명히 한다."""
        x, y = area.corners()[0]
        rectangle = [(0, 0, 0), (area.length, 0, 0), (area.length, area.width, 0), (0, area.width, 0), (0, 0, 0)]
        return ({"feature_placement": placement(x, y, area.top, (0, 0, 1), (*area.u, 0)),
                 "course_of_travel": new("linear_path", distance=self.size(area.length), its_direction=direction(1, 0, 0)),
                 "removal_boundary": new("linear_profile", profile_length=new(
                     "numeric_parameter", parameter_name="profile length", its_parameter_value=area.width, its_parameter_unit="mm")),
                 "face_boundary": new("general_closed_profile", closed_profile_shape=polyline(rectangle)), "its_boss": ()},
                {"length": area.length, "width": area.width, "outline": area.corners()})

    def _write_step(self, area, geometry, _origin, _steps):
        """벽을 따라가는 경로로 적는다. 국부 y 가 깎아 낸 쪽이다. 폭을 적는 자리는 표준에 없다."""
        walls = [side for side, kind in (geometry.get("walls") or {}).items() if kind == "wall"]
        if len(walls) != 1:
            return None
        (ux, uy), (vx, vy) = area.u, area.v
        length, half = area.length, area.width / 2
        start, x_axis, distance = {
            "left": (area.at(-length / 2, -half), (ux, uy), length), "right": (area.at(length / 2, half), (-ux, -uy), length),
            "start": (area.at(-length / 2, half), (-vx, -vy), area.width), "end": (area.at(length / 2, -half), (vx, vy), area.width)}[walls[0]]
        self.note = "표준의 step 에는 폭을 적는 자리가 없어 폭은 여기에만 있습니다. 국부 x 는 벽을 따라, 국부 y 는 깎아 낸 쪽으로 잡았습니다"
        return ({"feature_placement": placement(*start, area.top, (0, 0, 1), (*x_axis, 0)),
                 "open_boundary": new("linear_path", distance=self.size(distance), its_direction=direction(1, 0, 0)), "its_boss": ()},
                {"length": distance, "direction": x_axis})

    def _pocket_bottom(self, area):
        through = self.stock is not None and area.floor <= -self.stock[2] + 1e-6
        return new("through_pocket_bottom_condition" if through else "planar_pocket_bottom_condition")

    def _write_closed_pocket(self, area, _geometry, _origin, steps):
        self._corner_note(steps, sides=True)
        half = area.width / 2
        rectangle = [(0, -half, 0), (area.length, -half, 0), (area.length, half, 0), (0, half, 0), (0, -half, 0)]
        return ({"its_boss": (), "bottom_condition": self._pocket_bottom(area),
                 "feature_boundary": new("general_closed_profile", closed_profile_shape=polyline(rectangle))},
                self._pocket_shape(area))

    def _write_open_pocket(self, area, geometry, _origin, steps):
        """벽이 이어진 만큼을 열린 윤곽(open_boundary)으로 적는다."""
        half, ring = area.width / 2, ("left", "end", "right", "start")
        corners = [(0, -half, 0), (area.length, -half, 0), (area.length, half, 0), (0, half, 0)]
        wall = [(geometry.get("walls") or {}).get(side) == "wall" for side in ring]
        begins = [i for i in range(4) if wall[i] and not wall[i - 1]]
        if len(begins) != 1:
            return None
        points = [corners[begins[0]]]
        while wall[(begins[0] + len(points) - 1) % 4]:
            points.append(corners[(begins[0] + len(points)) % 4])
        self._corner_note(steps, sides=True)
        return ({"its_boss": (), "bottom_condition": self._pocket_bottom(area),
                 "open_boundary": new("general_profile", its_profile=polyline(points))}, self._pocket_shape(area))

    @staticmethod
    def _pocket_shape(area):
        """읽을 때는 긴 쪽을 길이로 본다. 폭이 더 길면 그 값과 다르므로 mdb 에 남게 한다."""
        long, short = max(area.length, area.width), min(area.length, area.width)
        return {"length": long, "width": short, "direction": area.u if area.length >= area.width else area.v, "outline": area.corners()}

    def _corner_note(self, steps, sides=False):
        """윤곽을 곧은 선으로 적으므로, 공구가 남기는 둥근 모서리는 글로 남긴다."""
        notes = []
        bottom = max(filter(None, (self.cell(s, "corner_radius") for s in steps)), default=0.0)
        diameter = min(filter(None, (self.cell(s, "cutter_diameter") for s in steps)), default=0.0)
        if sides and diameter:
            notes.append(f"옆면이 만나는 모서리에 R{diameter / 2:g} 이 남습니다")
        if bottom:
            notes.append(f"바닥 모서리에 R{bottom:g} 이 남습니다")
        if notes:
            self.note = ". ".join([*notes, "윤곽은 곧은 선으로 적었습니다"])

    def _hole_bottom(self, through, step):
        """구멍 바닥. 막힌 구멍의 바닥 모양은 공구가 정한다. 알 수 없으면 None."""
        if through:
            return new("through_bottom_condition")
        tag = self.tools.get(step["tool_number"], (None, None, {}))[1]
        angle, radius = self.cell(step, "point_angle"), self.cell(step, "corner_radius")
        if angle:
            return new("flat_hole_bottom") if angle >= 180 else new("conical_hole_bottom", tip_angle=angle)
        if tag in _ENDMILLS:
            return new("flat_with_radius_hole_bottom", corner_radius=self.size(radius)) if radius else new("flat_hole_bottom")
        return None

    def _holes(self, geometry, step):
        """고정 사이클의 구멍. 여럿이면 표준의 general_pattern 이다."""
        spots, count = geometry["positions"], geometry.get("holes")
        lowest = min((p["z"] for p in step["toolpaths"] or () if p.get("z") is not None), default=(step["start_position"] or {}).get("Z"))
        if not spots or not geometry.get("depth") or lowest is None:
            return None
        floor = max(lowest, -self.stock[2]) if self.stock else lowest
        top, depth, (x, y) = round(floor + geometry["depth"], 6), geometry["depth"], spots[0]
        bottom = self._hole_bottom(geometry.get("bottom") == "through", step)
        why = "소재 두께를 몰라 관통 구멍인지 알 수 없습니다" if geometry.get("bottom") is None else f"구멍이 {count}개인데 위치는 {len(spots)}개까지만 저장되어 있습니다" if count and count > len(spots) else \
            "구멍의 지름을 모릅니다" if not geometry.get("diameter") else "막힌 구멍의 바닥 모양을 알 수 없습니다" if bottom is None else None
        if why:
            return self._plain_feature(x, y, top, depth, (1.0, 0.0), f"{why}. toolpath_feature 로 적었습니다")
        hole = {"depth": plane(-depth), "diameter": self.size(geometry["diameter"]), "bottom_condition": bottom}
        derived = shape_geometry("round_hole", diameter=geometry["diameter"], depth=depth, holes=len(spots), positions=spots,
                                 bottom=geometry.get("bottom") or "blind")
        if len(spots) == 1:
            return "round_hole", hole | {"feature_placement": placement(x, y, top)}, derived
        base = new("round_hole", its_id="hole", its_workpiece=Ref("workpiece", "WP1"), its_operations=(), feature_placement=placement(x, y, top), **hole)
        # 되풀이 형상의 기준은 공작물 원점에 둔다. 그러면 위치를 기준에서 재든 공작물에서 재든 같은 값이다
        return "general_pattern", {"feature_placement": placement(), "replicate_base_feature": base,
                                   "replicate_locations": [placement(px, py, top) for px, py in spots]}, derived

    def _milled_hole(self, geometry, step):
        """엔드밀로 돌려 파낸 둥근 구멍."""
        if not _known(geometry, "diameter", "depth", "floor_z", "x", "y") or min(geometry["diameter"], geometry["depth"]) <= 0:
            return None
        x, y = (sum(geometry[axis]) / 2 for axis in "xy")
        depth, top = geometry["depth"], round(geometry["floor_z"] + geometry["depth"], 6)
        through = self.stock is not None and geometry["floor_z"] <= -self.stock[2] + 1e-6
        bottom = self._hole_bottom(through, step) if self.stock is not None else None
        if bottom is None:
            why = "막힌 구멍의 바닥 모양을 알 수 없습니다" if self.stock is not None else "소재 두께를 몰라 관통 구멍인지 알 수 없습니다"
            return self._plain_feature(x, y, top, depth, (1.0, 0.0), f"{why}. toolpath_feature 로 적었습니다")
        return "round_hole", {"feature_placement": placement(x, y, top), "depth": plane(-depth), "diameter": self.size(geometry["diameter"]),
                              "bottom_condition": bottom}, \
            shape_geometry("round_hole", diameter=geometry["diameter"], depth=depth, holes=1, positions=[[x, y]], bottom="through" if through else "blind")

    # ── 공정 ──
    def write_operation(self, step, state, later):
        """공정 하나. 적을 수 없으면 None 이고 까닭은 missing 에 있다."""
        entity, order = step["operation_type"], step["step_order"]
        if entity not in OPERATIONS:
            if step["feature_type"] is not None:                # 형상을 몰라 생긴 일이면 형상 쪽에서 이미 알렸다
                self.missing.step(order, f"표준에 없는 가공 공정입니다: {entity or '비어 있음'}")
            return
        if step["feed_rate"] is None:
            self.missing.step(order, "이송속도(F)가 없습니다")
        if step["spindle_speed"] is None:
            self.missing.step(order, "주축 회전수(S)가 없습니다")
        if step["xml_tool_code"] is None:
            self.missing.step(order, "공구 번호가 없습니다")
        tool = self.tools.get(step["tool_number"], (None,))[0]
        if state is None or None in (tool, step["feed_rate"], step["spindle_speed"]):
            return
        if state.spindle is None:
            self.missing.step(order, "NC 에 주축 회전 지령(M3 · M4)이 없어 회전 방향을 알 수 없습니다")
            return
        attributes, values = dictionary().attributes(entity), {}
        cycle = self._cycle_values(entity, state, order)
        if cycle is None:
            return
        depth = "axial_cutting_depth" if "axial_cutting_depth" in attributes else "cutting_depth"
        values[depth] = step["depth_of_cut"]
        if "radial_cutting_depth" in attributes:
            values["radial_cutting_depth"] = step["radial_cutting_depth"]
        if step["strategy"] in _STRATEGY_ENTITY and "allow_multiple_passes" in dictionary().attributes(_STRATEGY_ENTITY[step["strategy"]]) \
                and "axial_cutting_depth" in attributes:
            values["its_machining_strategy"] = new(_STRATEGY_ENTITY[step["strategy"]])
        if entity.endswith("_rough_milling"):
            allowances = self._allowances(step, later, attributes)
            if allowances is None:
                return
            values |= allowances
        feed = step["feed_rate"] * (step["spindle_speed"] if state.per_revolution else 1)
        turn = -1 if state.spindle == "M3" else 1                # 표준은 반시계 방향이 +
        machine = {"oriented_spindle_stop": cycle.pop("oriented_spindle_stop", None)}
        self.writer.add(
            entity, f"OP{order:02d}", its_id=f"OP{order:02d}", its_tool=tool,
            its_technology=new("milling_technology", feedrate=feed / FEED_FACTOR, feedrate_reference="tcp",
                               spindle=turn * step["spindle_speed"] / SPINDLE_FACTOR,
                               synchronize_spindle_with_feed=state.per_revolution or (entity == "tapping" and state.rigid),
                               inhibit_feedrate_override=state.override_off, inhibit_spindle_override=state.override_off),
            its_machine_functions=new("milling_machine_functions", coolant=state.coolant, through_spindle_coolant=False, axis_clamping=(),
                                      chip_removal=False, other_functions=(), **machine),
            **values, **cycle)

    def _cycle_values(self, entity, state, order):
        """드릴 계열 공정이 더 요구하는 값. 고정 사이클의 정의로 정해지는 것만 적는다. 정할 수 없으면 None."""
        if entity in ("boring", "reaming"):
            stops = {76: True, 86: True, 88: True, 85: False, 89: False}.get(state.cycle)
            if stops is None:
                self.missing.step(order, "구멍 바닥에서 주축이 멈추는지 알 수 없습니다 (고정 사이클 G76 · G85 · G86 · G88 · G89 가 아닙니다)")
                return None
            return {"spindle_stop_at_bottom": stops}
        if entity == "tapping":
            if not state.rigid:
                self.missing.step(order, "동기 탭인지 알 수 없습니다. NC 에 M29 나 G84.2 가 없어 탭 척의 보정 여부(compensation_chuck)를 정하지 못합니다")
                return None
            return {"compensation_chuck": False}
        if entity in ("back_boring", "thread_drilling"):
            self.missing.step(order, {"back_boring": "뒷면 보링에서 주축이 멈추는 방향", "thread_drilling": "나선 이동 여부"}[entity] + "을 NC 로 알 수 없습니다")
            return None
        return {}

    def _allowances(self, step, later, attributes):
        """황삭이 남기는 양. 바닥은 형상 바닥과의 차이, 옆면은 뒤에 정삭이 없을 때만 0 으로 안다."""
        found = {}
        if "allowance_bottom" in attributes:
            floor = (step["feature_geometry"] or {}).get("floor_z")
            heights = [p["z"] for p in step["toolpaths"] or () if p.get("z") is not None]
            if floor is None or not heights:
                self.missing.step(step["step_order"], "황삭이 바닥에 남기는 양(allowance_bottom)을 알 수 없습니다")
                return None
            found["allowance_bottom"] = max(round(min(heights) - floor, 3), 0.0) + 0.0
        if "allowance_side" in attributes:
            finishing = [s for s in later if (s["operation_type"] or "").endswith("_finish_milling")]
            if not all(self._same_lines(step, s) for s in finishing):
                self.missing.step(step["step_order"], "같은 형상을 뒤에서 정삭하는데, 황삭이 옆면에 남긴 양(allowance_side)을 NC 로 알 수 없습니다")
                return None
            found["allowance_side"] = 0.0
        return found

    def _same_lines(self, rough, finish):
        """정삭이 황삭과 같은 지름의 공구로 같은 곧은 선만 다시 지나가는지. 그러면 옆면에 남긴 양은 0 이다."""
        def lines(step):
            found = set()
            for path in step["toolpaths"] or ():
                start, end = (tuple((path.get(name) or {}).get(axis) for axis in "XYZ") for name in ("start", "end"))
                if None in (*start, *end, path.get("length")):
                    return None
                # 곧은 선(수직으로 내려간 뒤 곧게 간 것 포함)이 아니면 양 끝만으로는 지나간 자리를 알 수 없다
                across, down = math.dist(start[:2], end[:2]), abs(end[2] - start[2])
                if min(abs(path["length"] - straight) for straight in (across + down, math.hypot(across, down))) > 0.06:
                    return None
                found.add(frozenset((start[:2], end[:2])))
            return found
        before, after = lines(rough), lines(finish)
        size = self.cell(rough, "cutter_diameter")
        return bool(before and after) and after <= before and size is not None and size == self.cell(finish, "cutter_diameter")

    # ── 확장 ──
    def write_feature_extra(self, ref, kind, number, ordinal, geometry, derived, note):
        rest = {key: value for key, value in geometry.items() if value is not None and derived.get(key) != value}
        node = self.writer.extra("feature", ref=ref.id, feature_type=kind, feature_no=None if number == ordinal else number)
        for key in GEOMETRY_NUMBERS:
            if key in rest:
                self.writer.extra(key, node, repr(float(rest[key])))
        for axis in "xy":
            if axis in rest:
                self.writer.extra(f"{axis}_range", node, min=repr(float(rest[axis][0])), max=repr(float(rest[axis][1])))
        if rest.get("walls"):
            self.writer.extra("walls", node, **{side: rest["walls"].get(side) for side in SIDES})
        if rest.get("ends"):
            self.writer.extra("ends", node, " ".join(rest["ends"]))
        if "holes" in rest:
            self.writer.extra("hole_count", node, rest["holes"])
        if "positions" in rest:
            box = self.writer.extra("positions", node)
            for x, y in rest["positions"]:
                self.writer.extra("position", box, x=repr(float(x)), y=repr(float(y)))
        for key, text in (("bottom", rest.get("bottom")), ("basis", rest.get("basis")), ("note", note)):
            if text:
                self.writer.extra(key, node, text)

    def write_step_extra(self, step, state):
        called = self._called_only(step)
        entity = step["operation_type"]
        attributes = {} if called or entity not in OPERATIONS else dictionary().attributes(entity)
        told = {} if not called else {"order": step["step_order"], "tool_code": step["xml_tool_code"], "operation_type": entity,
                                      "spindle_speed": _number(step["spindle_speed"]), "feed_rate": _number(step["feed_rate"])}
        lines = (step["nc_line_start"], step["nc_line_end"])
        node = self.writer.extra(
            "workingstep", ref=None if called else f"WS{step['step_order']:02d}", **told,
            strategy=None if step["strategy"] in _STRATEGY_ENTITY and attributes else step["strategy"],
            radial_cutting_depth=None if "radial_cutting_depth" in attributes else _number(step["radial_cutting_depth"]),
            line_start=lines[0], line_end=lines[1], pass_count=step["pass_count"], start=_point(step["start_position"]),
            end=_point(step["end_position"]), cutting_distance=_number(step["cutting_distance"]), removed_volume=_number(step["removed_volume"]))
        notes = []
        if state is not None and state.per_revolution:
            notes.append(f"NC 의 이송은 회전당 {step['feed_rate']:g} mm (G95) 이다. 회전수를 곱해 분당 이송으로 적었다")
        if state is not None and state.compensation:
            notes.append(f"{state.compensation} 공구경 보정 중. 이송의 기준은 공구 중심(tcp)으로 적었다")
        if state is not None and state.machine_codes:
            notes.append("장비마다 뜻이 다른 M 코드는 해석하지 않았다: " + ", ".join(f"M{c}" for c in state.machine_codes))
        if notes:
            self.writer.extra("note", node, ". ".join(notes))
        if not called and (entity or "").endswith("_rough_milling"):
            basis = [text for name, text in (("allowance_bottom", "바닥은 형상 바닥과 이 스텝의 가장 낮은 Z 의 차이"),
                                             ("allowance_side", "옆면은 뒤에 정삭이 없거나 정삭이 같은 선을 다시 지나가 0")) if name in attributes]
            self.writer.extra("allowance_basis", node, ", ".join(basis))
        for path in step["toolpaths"] or ():
            line = path.get("nc_lines") or (None, None)
            self.writer.extra("pass", node, line_start=line[0], line_end=line[1], start=_point(path.get("start")), end=_point(path.get("end")),
                              z=_number(path.get("z")), stage=path.get("stage"),
                              **{key: _number(path.get(key)) for key in ("ap", "ae", "length", "volume")})

    # ── 전체 ──
    def write(self) -> bytes:
        if not self.cutting:
            raise StandardXmlError("깎는 워킹스텝이 없어 표준 공정계획으로 적을 수 없습니다.")
        add, by_feature = self.writer.add, {}
        for step in self.cutting:
            if step["feature_no"] is None:
                self.missing.step(step["step_order"], "가공 형상 번호가 없습니다. 워킹스텝을 NC 에서 다시 계산해 주세요")
            else:
                by_feature.setdefault(step["feature_no"], []).append(step)
        self.shapes = {number: steps[0]["feature_geometry"] or {} for number, steps in by_feature.items()}
        states = self._read_states()
        heights = [state.safe_z for state in states.values() if state.safe_z is not None]

        add("project", "PROJECT1", its_id=self.program, main_workplan=Ref("workplan", "PLAN1"), its_workpieces=[Ref("workpiece", "WP1")])
        self._write_workpiece()
        if heights:
            add("setup", "SETUP1", its_id="SETUP1", its_secplane=plane(max(heights)), its_workpiece_setup=[
                new("workpiece_setup", its_workpiece=Ref("workpiece", "WP1"), its_origin=placement(), its_instructions=())])
            self.writer.extra("setup", ref="SETUP1", security_plane_basis="공구를 바꾼 뒤 급송으로 간 가장 높은 Z (여러 스텝이면 그중 가장 높은 것)")
        add("workplan", "PLAN1", its_id="PLAN1", its_setup=Ref("setup", "SETUP1") if heights else None,
            its_elements=[Ref("machining_workingstep", f"WS{s['step_order']:02d}") for s in self.cutting])
        self.write_tools()
        self.extra_features = []
        for number, steps in by_feature.items():
            if len({(s["feature_type"], json.dumps(s["feature_geometry"], sort_keys=True)) for s in steps}) > 1:
                for s in steps:
                    self.missing.step(s["step_order"], f"형상 {number}번의 크기가 스텝마다 다릅니다. 워킹스텝을 NC 에서 다시 계산해 주세요")
                continue
            self.features[number] = self.write_feature(number, steps)
        for index, step in enumerate(self.cutting):
            order, state = step["step_order"], states.get(step["step_order"])
            later = [s for s in self.cutting[index + 1:] if s["feature_no"] == step["feature_no"]]
            self.write_operation(step, state, later)
            feature = self.features.get(step["feature_no"])
            if state is not None and state.safe_z is not None and feature is not None and step["operation_type"] in OPERATIONS:
                add("machining_workingstep", f"WS{order:02d}", its_id=f"WS{order:02d}", its_secplane=plane(state.safe_z),
                    its_feature=feature, its_operation=Ref(step["operation_type"], f"OP{order:02d}"))
        problems = self.missing.lines()
        if problems:
            raise StandardXmlError("표준 공정계획에 꼭 있어야 하는 값이 모자랍니다.", problems)
        for ordinal, (ref, kind, number, geometry, derived, note) in enumerate(self.extra_features, start=1):
            self.write_feature_extra(ref, kind, number, ordinal, geometry, derived, note)
        for step in self.steps:
            self.write_step_extra(step, states.get(step["step_order"]))
        return self.writer.finish()

    def _read_states(self):
        """스텝마다의 NC 상태. 원문이나 줄 번호가 없으면 그 스텝은 빠진다."""
        states = {}
        for step in self.cutting:
            order, state = step["step_order"], self.states.get(step["nc_line_start"])
            if not self.has_nc:
                self.missing.step(order, "보관된 NC 원문이 없어 회전 방향 · 절삭유 · 안전 높이를 알 수 없습니다")
            elif state is None:
                self.missing.step(order, "NC 의 줄 번호가 없습니다. 워킹스텝을 NC 에서 다시 계산해 주세요")
            elif state.inch:
                self.missing.step(order, "인치(G20) 프로그램입니다. 저장된 값의 단위를 믿을 수 없습니다")
            else:
                states[order] = state
                if state.safe_z is None:
                    self.missing.step(order, "NC 에 공구를 바꾼 뒤의 급송 높이(G0 Z)가 없어 안전 평면을 정할 수 없습니다")
        return states

    def _write_workpiece(self):
        part = self.part
        material, standard = part.get("material_code"), part.get("material_standard")
        values = {}
        if material_is_known(material) or standard:
            values["its_material"] = new("material", standard_identifier=standard or "",
                                         material_identifier=material if material_is_known(material) else "", material_property=())
        if self.stock is not None:
            x, y, z, origin = self.stock
            corner = (-x / 2, -y / 2, -z) if origin == "center" else (0.0, 0.0, -z)
            values["its_bounding_geometry"] = new("block", name="", position=placement(*corner), x=x, y=y, z=z)
        name = " ".join((part.get("part_name") or "").split())
        self.writer.add("workpiece", "WP1", its_id=name or "WP1", global_tolerance=part.get("global_tolerance"), clamping_positions=(), **values)
        self.writer.extra("workpiece", ref="WP1", project_code=part.get("project_code"),
                          tolerance_basis=self.tolerance[1])


def _number(value):
    return None if value is None else repr(float(value))


def _point(position):
    if position is None:
        return None
    return " ".join("-" if position.get(axis) is None else repr(float(position[axis])) for axis in "XYZ")


def standard_plan_from_steps(steps, part=None, program_code=None, tool_specs=None, nc_text=None) -> bytes:
    """workingstep 의 값 목록 → 표준 형식의 공정계획 XML. 이 시스템이 NC 로 만들었다는 표시가 붙는다.

    part: part 테이블의 값 {열 이름: 값}. tool_specs: {step_order: 연결된 공구의 spec_xml}. nc_text: 보관된 NC 원문(내용이나 경로).
    표준이 꼭 요구하는 값이 모자라면 StandardXmlError 이고, problems 가 모자란 값의 목록이다.
    """
    return _PlanWriter(steps, part or {}, program_code, tool_specs or {}, nc_text).write()
