"""밀링 공정계획 XML ↔ Workplan · Workingstep.

형식이 둘이고 둘 다 읽는다. 매핑과 연결 규칙은 docs/iso14649_milling_xml_guideline.md 의 P4 다.

  표준 형식(v2)  ISO 14649-10 · 11 을 ISO 10303-28 로 적은 XML (<iso_10303_28>). 읽기는 stepnc_plan_v2, 적기는
                 stepnc_plan_v2_export 가 한다. NC 로 만든 계획은 이 형식으로 내보낸다
  옛 형식(v1)    V3.3.5 ~ V3.3.7 의 <step_nc_plan>. 규격은 docs/schemas/iso14649_milling_plan_v1.xsd

  종류 가리기  detect_xml_kind                Job 폴더 XML/ 에 들어온 파일이 장비 XML · 공정계획 · 공구 마스터 중 무엇인지
  읽기         read_plan                      파일 내용 → StepNcPlan. 검사까지 하고 DB 는 보지 않는다
               load_plan                      파일 → DB. 틀린 파일이면 StepNcPlanError 이고 DB 는 그대로다
               parse_stepnc_xml               수집기용. load_plan 을 부르고 결과를 화면에 적는다
               foresee_plan                   넣기 전에 어떻게 될지 (새 계획 · 이미 있음 · 수정본). DB 를 바꾸지 않는다
               put_plan_in_job                Job 폴더에 이 Job 이 따를 계획 파일을 하나만 둔다
  적기         export_workplan_to_stepnc_xml  Workplan → XML. 공정계획은 저장한 원문 그대로, NC 는 새로 만든다
               export_file                    위와 같고, 내려받을 파일 이름과 출처까지 준다
               plan_from_steps                워킹스텝 → 옛 형식(v1)
  보기         toolpath_moves                 워킹스텝 하나의 이동 좌표 (화면의 툴패스 그림)

공정계획으로 만든 Workplan(plan_source='STEPNC_XML')의 세 가지 규칙:
  1. 신원은 (부품, 프로그램, 'XML:<정규형 해시>') 이고 바뀌지 않는다. 내용이 같은 파일은 어디로 들어와도 같은 행이고,
     나중에 온 NC · TDMS · 장비 XML 이 이 행을 고치거나 지우지 않는다 (job_manager.is_protected_plan).
  2. Job 은 그 Job 폴더의 XML/ 에 계획 파일이 있을 때만 연결된다 (job_manager.bind_job_to_stepnc_plan).
  3. NC 는 첨부물이다. 비어 있는 칸만 채운다 (job_manager.attach_job_nc).
"""
import copy
import math
import os
import re
import stat
import threading
import traceback
from dataclasses import dataclass, field
from functools import lru_cache

from lxml import etree
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

import DB.database as database
import job_layout
# 공구 마스터는 읽기만 한다. 계획에 없는 공구가 나와도 만들지 않으므로 Tool 모델은 들이지 않는다 (xml_parser 와 같다).
from DB.models import Job, Part, Workingstep, Workplan, WorkplanFileArchive
from file_archive import get_or_create_workplan_archive
from integrity import sha256_bytes
from job_manager import (PLAN_SOURCE_STEPNC, UNKNOWN_MATERIAL, bind_job_to_stepnc_plan, canonical_material,
                         canonical_names, get_or_create_job, is_protected_plan, lock_part, material_is_known,
                         normalize_stock, part_stock, resync_part_workingsteps, set_part_stock)
from parsers.nc_parser import _DEPTH_DIGITS, _PATH_DIGITS, _arc_length, _resolve_nc_source
from parsers.stepnc_plan_v2 import StandardPlan, read_standard_plan, standard_moves
from parsers.stepnc_plan_v2_export import standard_plan_from_steps
from stepnc_binding import StandardXmlError, document_kind, is_standard_root, strip_extension
from tool_codes import format_tool_code, index_by_number, tool_code_number
from tool_inserter import is_python_literal
from tool_xml import CATALOG_TAG, FORMATS, TAG_TO_TOOL_CLASS, TOOL_XSD_PATH
from vault_manager import archive_file, get_abs_raw_data_path, get_abs_vault_path, get_rel_raw_data_path
from xml_safe import canonical_sha256, element_at, peek_root_tag, read_limited, read_xml, safe_xml_parser

PLAN_XSD_PATH = os.path.join(os.path.dirname(TOOL_XSD_PATH), "iso14649_milling_plan_v1.xsd")
PLAN_TAG = "step_nc_plan"
PLAN_MAX_BYTES = 15 * 1024 * 1024
MAX_PROBLEMS = 20                     # 화면과 로그에 적는 틀린 곳의 수. 나머지는 '외 n건' 으로 줄인다

# detect_xml_kind 의 답
EQUIPMENT_LEGACY = "EQUIPMENT_LEGACY"     # 장비 실행 기록 <WorkModel>
TOOL_MASTER = "TOOL_MASTER"               # 공구 카탈로그 또는 공구 하나
STEPNC_PLAN = "STEPNC_PLAN"               # 공정계획 (표준 형식 <iso_10303_28> 또는 옛 형식 <step_nc_plan>)
STEPNC_FOREIGN = "STEPNC_FOREIGN"         # 공정계획인데 받는 형식이 아니다 (맨 바깥 태그가 <TOOLPATH_RIGHT> 등, 또는 AP238)
UNKNOWN = "UNKNOWN"

XS = "{http://www.w3.org/2001/XMLSchema}"
AREA_FEATURES = ("slot", "step", "planar_face", "closed_pocket", "open_pocket")
FEATURES = (*AREA_FEATURES, "round_hole")
OPERATIONS = ("plane_rough_milling", "plane_finish_milling", "side_rough_milling", "side_finish_milling",
              "bottom_and_side_rough_milling", "bottom_and_side_finish_milling", "drilling", "center_drilling",
              "counter_sinking", "multistep_drilling", "boring", "reaming", "back_boring", "tapping",
              "thread_drilling")
SIDES = ("left", "right", "start", "end")
SETUP_KEYS = ("name", "work_offset", "safe_z", "approach_dir", "setup_number", "clamp_note")
ENDS = {"through": ["open", "open"], "blind": ["open", "wall"], "closed": ["wall", "wall"]}

# 형상 크기(workingstep.feature_geometry)의 숫자 키. XML 태그 이름과 같다
GEOMETRY_NUMBERS = ("width", "length", "depth", "diameter", "floor_z", "area", "axis_deg")
_AREA_KEYS = {"width", "length", "depth", "floor_z", "area", "axis_deg", "x", "y", "walls", "basis"}
_FEATURE_KEYS = {**dict.fromkeys(AREA_FEATURES, _AREA_KEYS), "slot": _AREA_KEYS | {"ends"},
                 "round_hole": {"diameter", "depth", "floor_z", "area", "x", "y", "walls", "holes", "positions",
                                "bottom", "basis"},
                 "unclassified_feature": _AREA_KEYS | {"diameter"}}
TOOLPATH_KEYS = ("nc_lines", "start", "end", "z", "stage", "ap", "ae", "length", "volume")


class StepNcPlanError(ValueError):
    """공정계획으로 받을 수 없는 파일. summary 는 한 줄 까닭, problems 는 고칠 곳 목록(줄 번호 포함)이다."""

    def __init__(self, summary, problems=None):
        super().__init__(summary)
        self.summary = summary
        self.problems = list(problems or [])


# ---------------------------------------------------------------------------
# 종류 가리기
# ---------------------------------------------------------------------------
def _localname(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else None


def detect_xml_kind(source) -> str:
    """XML 파일(경로 또는 바이트열)의 종류. 루트 태그로 가린다. 읽을 수 없으면 UNKNOWN."""
    try:
        tag = peek_root_tag(source)
    except OSError:
        return UNKNOWN
    if tag is None:
        return UNKNOWN
    if tag == "WorkModel":
        return EQUIPMENT_LEGACY
    if tag == PLAN_TAG:
        return STEPNC_PLAN
    if is_standard_root(tag):
        try:
            return {"plan": STEPNC_PLAN, "tools": TOOL_MASTER, "terse": STEPNC_FOREIGN}.get(document_kind(source), UNKNOWN)
        except OSError:
            return UNKNOWN
    if tag == CATALOG_TAG or tag in TAG_TO_TOOL_CLASS:
        return TOOL_MASTER
    try:
        root = etree.fromstring(read_limited(source, PLAN_MAX_BYTES), safe_xml_parser())
    except (etree.XMLSyntaxError, ValueError, OSError):
        return UNKNOWN
    children = {_localname(child.tag) for child in root}
    return STEPNC_FOREIGN if {"workpiece", "operations", "work_plans"} <= children else UNKNOWN


# ---------------------------------------------------------------------------
# 검사
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def plan_schema():
    """공정계획 XSD (한 번만 읽는다. 공구 XSD 도 함께 읽힌다)."""
    return etree.XMLSchema(etree.parse(PLAN_XSD_PATH, safe_xml_parser()))


_SCHEMA_LOCK = threading.Lock()       # 오류 목록은 스키마 객체에 남으므로 검사와 읽기를 한 번에 한다


def _schema_errors(root):
    schema = plan_schema()
    with _SCHEMA_LOCK:
        return [] if schema.validate(root) else list(schema.error_log)


def normalize_capp_literals(root) -> int:
    """값 대신 파이썬의 None · [] 를 글자로 적은 태그를 지운다. 지운 수를 돌려준다.

    외부 공정계획 프로그램(CAPP)이 모르는 값을 이렇게 적는다. 규격에서는 모르는 값이면 태그를 빼므로 뺀 것과 같게 만든다.
    '모름' 이라는 뜻이 분명한 이 두 글자만 지우고, 다른 틀린 값은 그대로 두어 검사에서 걸리게 한다.
    """
    found = [element for element in root.iter(etree.Element)
             if element is not root and element.find("*") is None and is_python_literal(_text(element))]
    for element in found:
        element.getparent().remove(element)
    return len(found)


# 꼭 있어야 하는 자식. XSD 의 "Missing child element(s)" 는 적지 않아도 되는 태그까지 늘어놓으므로 따로 둔다
# (XSD 와 같은지는 시험이 확인한다). 여기에 없는 태그는 XSD 의 문장을 그대로 쓴다.
_POINT = ("x", "y", "z")
REQUIRED_CHILDREN = {
    PLAN_TAG: ("workpiece", "features", "operations", "work_plans"),
    "workpiece": ("its_id",),
    "its_boundary_geometry": _POINT,
    "feature_placement": ("location",),
    **dict.fromkeys(("location", "axis", "ref_direction", "end_point"), _POINT),
    "center": ("x", "y"),
    **dict.fromkeys(AREA_FEATURES, ("its_id", "width", "length", "depth")),
    **dict.fromkeys(("round_hole", "unclassified_feature"), ("its_id",)),
    **dict.fromkeys((*OPERATIONS, "unclassified_operation"), ("its_id", "tool_reference")),
    "spindle_speed": ("rot_speed",),
    "work_plans": ("work_plan",),
    "work_plan": ("its_id", "workingsteps"),
    "workingsteps": ("working_step",),
    "working_step": ("its_id", "order", "feature_refs", "operation_ref"),
    "its_toolpath": ("its_list",),
    **dict.fromkeys(("rapid_move", "linear_move"), ("end_point", "its_type")),
}
# 적는 순서가 정해진 두 곳 (나머지는 순서가 자유다)
_FIXED_ORDER = {"tool_reference": "its_id, tool_num, offset_num, 공구 태그",
                "circular_move": "end_point, its_type, feed_rate, center(또는 radius), rotation"}
_DUPLICATES = {"FeatureId": "its_id 가 '{0}' 인 형상이 둘 이상입니다",
               "OperationId": "its_id 가 '{0}' 인 공정이 둘 이상입니다",
               "FeatureNumber": "feature_no 가 {0} 인 형상이 둘 이상입니다",
               "WorkingstepId": "its_id 가 '{0}' 인 working_step 이 둘 이상입니다",
               "WorkingstepOrder": "order 가 {0} 인 working_step 이 둘 이상입니다"}
_REFERENCES = {"FeatureReference": "feature_refs 의 '{0}' 이 <features> 에 없습니다",
               "OperationReference": "operation_ref 의 '{0}' 이 <operations> 에 없습니다"}


def _reference_problem(message):
    """참조 · 중복 검사의 오류 문장. 다른 오류에 딸려 나온 문장(값이 틀려 비교하지 못했다는 말)이면 None."""
    duplicate = re.search(r"Duplicate key-sequence \['(.*)'\] in \w+ identity-constraint '(\w+)'", message)
    if duplicate and duplicate[2] in _DUPLICATES:
        return _DUPLICATES[duplicate[2]].format(duplicate[1])
    missing = re.search(r"No match found for key-sequence \['(.*)'\] of keyref '(\w+)'", message)
    if missing and missing[2] in _REFERENCES:
        return _REFERENCES[missing[2]].format(missing[1])
    return None


def _content_problem(element, message):
    """태그의 자리가 틀렸다는 오류("not expected" · "Missing child")의 문장."""
    name, parent = _localname(element.tag), element.getparent()
    if "Missing child element(s)" in message:
        missing = [tag for tag in REQUIRED_CHILDREN.get(name, ()) if element.find(tag) is None]
        if not missing:                                      # 원호의 center/radius, 공구 안의 태그
            missing = re.sub(r"^.*Expected is (?:one of )?\( (.*) \)\.$", r"\1", message).split(", ")
        return f"<{name}> 안에 꼭 적어야 하는 태그가 없습니다: {', '.join(missing)}"
    group = _localname(parent.tag) if parent is not None else None
    if group == "work_plans":
        return "<work_plan> 은 파일 하나에 하나만 적습니다. 셋업(NC 프로그램)마다 파일을 나눠 주세요"
    if group == "tool_reference" and name in TAG_TO_TOOL_CLASS and name not in milling_tool_tags():
        return f"<{name}> 은 밀링 공정계획의 공구로 적을 수 없습니다"
    if any(_localname(twin.tag) == name for twin in element.itersiblings(preceding=True)) \
            and group not in ("features", "operations", "workingsteps", "moves"):
        return f"<{group}> 안에 <{name}> 을 두 번 적었습니다"
    if group in _FIXED_ORDER:
        return f"<{group}> 안은 {_FIXED_ORDER[group]} 순서로만 적습니다 (<{name}> 의 자리가 다릅니다)"
    allowed = re.search(r"Expected is one of \( (.*) \)", message)
    choices = f" (적을 수 있는 것: {allowed[1]})" if allowed and group in ("features", "operations", "moves") else ""
    return f"<{name}> 은 <{group}> 안에 적을 수 없는 태그입니다{choices}"


def _value_problem(value, message):
    """값이 틀렸다는 오류의 문장."""
    if value == "":
        return "비어 있습니다. 모르는 값이면 태그를 지우세요"
    if value.lstrip("+-") in ("NaN", "INF"):                 # XSD 의 실수에는 들어 있어 범위 오류로 나온다
        return f"'{value}' 은 숫자가 아닙니다"
    number = r"\('?([^')]*)'?\)"
    for pattern, wording in (
            (r"less than the minimum value allowed " + number, "{0} 이상이어야 합니다"),
            (r"greater than the maximum value allowed " + number, "{0} 이하여야 합니다"),
            (r"must be greater than '([^']*)'", "{0} 보다 커야 합니다"),
            (r"allowed maximum length of '(\d+)'", "{0}자까지 적을 수 있습니다"),
            (r"not an element of the set \{(.*)\}", "{0} 가운데 하나여야 합니다"),
            (r"fixed value constraint '([^']*)'", "'{0}' 이어야 합니다")):
        found = re.search(pattern, message)
        if found:
            return wording.format(found[1].replace("'", "")) + f" (지금 '{value}')"
    kind = re.search(r"(?:atomic|union|list) type '([^']+)'", message)
    kind = kind[1] if kind else ""
    if re.search(r"Int|Count|int", kind):
        return f"'{value}' 은 정수가 아닙니다"
    if re.search(r"Real|Ratio|double|decimal|Number|Decimal", kind):
        return f"'{value}' 은 숫자가 아닙니다"
    if "boolean" in kind:
        return f"'{value}' 은 쓸 수 없습니다. true 또는 false 로 적습니다"
    if "Ends" in kind:
        return f"'{value}' 은 쓸 수 없습니다. through · blind · closed 또는 'open wall' 처럼 두 끝을 적습니다"
    return f"'{value}' 은 쓸 수 없는 값입니다"


def _problem(error, root):
    """XSD 오류 한 건 → 'n행 칸: 까닭'. 다른 오류에 딸려 나온 것이면 None."""
    line = f"{error.line}행 " if error.line else ""
    if error.type_name == "SCHEMAV_CVC_IDC":
        found = _reference_problem(error.message)
        return found and line + found
    if not error.path:
        return line + error.message
    element = element_at(root, error.path)
    if element is None:
        return line + error.message
    line = f"{element.sourceline}행 " if element.sourceline else ""
    if etree.QName(element).namespace:
        return line + f"<{_localname(element.tag)}> 에 이름공간(xmlns)이 붙어 있습니다. 접두어와 xmlns 를 빼고 적으세요"
    if error.type_name == "SCHEMAV_ELEMENT_CONTENT":
        return line + _content_problem(element, error.message)
    name = _localname(element.tag)
    attribute = re.search(r"[Tt]he attribute '([^']+)' is (required but missing|not allowed)", error.message)
    if attribute:
        return line + (f"<{name}> 에 {attribute[1]} 속성이 없습니다" if attribute[2] != "not allowed"
                       else f"<{name}> 에 적을 수 없는 속성입니다: {attribute[1]}")
    attribute = re.match(r"Element '[^']*', attribute '([^']+)'", error.message)
    if attribute:
        return line + f"<{name}> 의 {attribute[1]} 속성: " + _value_problem(element.get(attribute[1], "").strip(),
                                                                        error.message)
    return line + f"{name}: " + _value_problem(_text(element), error.message)


def _schema_problems(root):
    errors = _schema_errors(root)
    # 값이나 태그가 틀리면 그것을 가리키는 참조까지 줄줄이 끊긴다. 원인만 적는다 (중복은 원인이라 남긴다)
    if any(error.type_name != "SCHEMAV_CVC_IDC" for error in errors):
        errors = [e for e in errors if e.type_name != "SCHEMAV_CVC_IDC" or "Duplicate key-sequence" in e.message]
    problems = [problem for problem in (_problem(error, root) for error in errors) if problem]
    return list(dict.fromkeys(problems)) or [error.message for error in errors]


def _rule_problems(root):
    """XSD 1.0 이 볼 수 없는 규칙: 순서가 이어지는지, 두 값이 서로 맞는지."""
    problems = []
    orders = sorted(_integer(ws, "order") for ws in root.iter("working_step"))
    if orders != list(range(1, len(orders) + 1)):
        problems.append(f"order 는 1부터 빠짐없이 이어져야 합니다 (지금 {', '.join(map(str, orders[:MAX_PROBLEMS]))})")
    for reference in root.iter("tool_reference"):
        number, code = _integer(reference, "tool_num"), _token(reference, "*/identification/tool_code")
        if number is not None and code is not None and tool_code_number(code) != number:
            problems.append(f"{reference.sourceline}행 tool_num 은 {number} 인데 공구의 tool_code 는 {code} 입니다")
    for tag, low, high in (("nc_reference", "line_start", "line_end"), ("x_range", "min", "max"),
                           ("y_range", "min", "max")):
        for element in root.iter(tag):
            if float(element.get(low)) > float(element.get(high)):
                problems.append(f"{element.sourceline}행 <{tag}> 의 {low}({element.get(low)})이 "
                                f"{high}({element.get(high)})보다 큽니다")
    return problems


def _shortened(problems):
    more = len(problems) - MAX_PROBLEMS
    return problems if more <= 0 else [*problems[:MAX_PROBLEMS], f"외 {more}건"]


# ---------------------------------------------------------------------------
# 값 읽기 (검사를 통과한 XML 이라 형식은 믿는다)
# ---------------------------------------------------------------------------
def _text(element):
    """태그 안의 글자. 가운데 주석이 끼어 있어도 이어서 읽는다."""
    return element.xpath("string()").strip()


def _find_text(element, path):
    found = element.find(path)
    return None if found is None else _text(found) or None


def _token(element, path):
    """이름 · id 값. 이어진 공백은 하나로 본다 (XSD 의 token 과 같다. 참조를 맞출 때도 그렇게 비교한다)."""
    value = _find_text(element, path)
    return None if value is None else " ".join(value.split())


def _number(element, path):
    value = _find_text(element, path)
    return None if value is None else float(value)


def _integer(element, path):
    value = _find_text(element, path)
    return None if value is None else int(value)


def _elements(parent):
    return [] if parent is None else list(parent.iterchildren(etree.Element))


def _position(element, tag):
    box = element.find(tag)
    return None if box is None else {axis: _number(box, axis.lower()) for axis in "XYZ"}


def _nc_lines(element):
    reference = element.find("nc_reference")
    return None if reference is None else [int(reference.get("line_start")), int(reference.get("line_end"))]


def _fragment(element, drop=()):
    """요소 하나를 따로 떼어 들여쓰기를 고른 XML 글자로. drop 에 적은 태그는 뺀다."""
    copied = copy.deepcopy(element)
    copied.tail = None
    for tag in drop:
        for found in list(copied.iter(tag)):
            found.getparent().remove(found)
    etree.indent(copied, space="  ")
    return etree.tostring(copied, encoding="unicode")


def _geometry(feature):
    """형상 태그 → feature_geometry. NC 파서가 만드는 것과 같은 키를 쓴다 (P4.4 의 '형상 키 대응')."""
    geometry = {key: _number(feature, key) for key in GEOMETRY_NUMBERS if feature.find(key) is not None}
    for axis in "xy":
        span = feature.find(f"{axis}_range")
        if span is not None:
            geometry[axis] = [float(span.get("min")), float(span.get("max"))]
    walls = feature.find("walls")
    if walls is not None:
        geometry["walls"] = {side: walls.get(side).strip() for side in SIDES}
    ends = _token(feature, "ends")
    if ends is not None:
        geometry["ends"] = list(ENDS.get(ends) or ends.split())
    if feature.find("hole_count") is not None:               # 구멍은 지름 · 깊이를 몰라도 칸을 둔다 (NC 파서와 같게)
        geometry = {"diameter": None, "depth": None, **geometry, "holes": _integer(feature, "hole_count")}
    positions = feature.find("positions")
    if positions is not None:
        geometry["positions"] = [[float(p.get("x")), float(p.get("y"))] for p in _elements(positions)]
    for key in ("bottom", "basis"):
        value = _find_text(feature, key)
        if value is not None:
            geometry[key] = value
    placement = feature.find("feature_placement")
    if placement is not None:
        geometry["placement"] = {_localname(point.tag): {axis: _number(point, axis) for axis in _POINT}
                                 for point in _elements(placement)}
    return geometry or None


def _feature_numbers(features):
    """형상마다의 번호. 적은 번호가 먼저고, 없으면 적힌 순번을 쓰되 이미 쓰인 번호는 건너뛴다."""
    given = [_integer(feature, "feature_no") for feature in features]
    taken, numbers = {n for n in given if n is not None}, []
    for ordinal, number in enumerate(given, start=1):
        if number is None:
            number = ordinal
            while number in taken:
                number += 1
            taken.add(number)
        numbers.append(number)
    return numbers


def _move_length(move, start, end):
    """이동 하나의 길이. 원호는 NC 파서와 같은 식으로 잰다 (XY 평면, z 가 다르면 헬리컬)."""
    dx, dy, dz = (end[axis] - start[axis] for axis in "XYZ")
    if move.tag != "circular_move":
        return math.hypot(dx, dy, dz)
    center = move.find("center")
    words = ({"R": _number(move, "radius")} if center is None
             else {"I": _number(center, "x") - start["X"], "J": _number(center, "y") - start["Y"]})
    arc = _arc_length(dx, dy, words, "I", "J", clockwise=_token(move, "rotation") == "cw")
    return math.hypot(math.hypot(dx, dy) if arc is None else arc, dz)


def _toolpath(element, here):
    """<toolpath> 하나 → (toolpaths 의 아홉 키, 마지막 이동의 끝점). 적힌 값이 먼저고, 없으면 contact 이동에서 구한다.

    here 는 앞 이동의 끝점이다. 이동은 앞 이동의 끝에서 시작하므로 이것을 알아야 길이를 잰다. 모르면 None.
    """
    start = end = None
    heights, length, measured = [], 0.0, True
    moves = _elements(element.find("moves"))
    for move in moves:
        there = _position(move, "end_point")
        if _token(move, "its_type") == "contact":
            start = start if end is not None else here        # 첫 contact 의 시작점
            end = there
            heights += [point["Z"] for point in (here, there) if point is not None]
            if here is None:
                measured = False
            else:
                length += _move_length(move, here, there)
        here = there
    values = {"nc_lines": _nc_lines(element), "start": _position(element, "start_position"),
              "end": _position(element, "end_position"), "z": _number(element, "z"),
              "stage": _token(element, "stage"), "ap": _number(element, "ap"), "ae": _number(element, "ae"),
              "length": _number(element, "length"), "volume": _number(element, "volume")}
    computed = {"start": _rounded(start), "end": _rounded(end),
                "z": round(min(heights), _DEPTH_DIGITS) + 0.0 if heights else None,
                "length": round(length, _PATH_DIGITS) or None if measured else None}
    return ({key: values[key] if values[key] is not None else computed.get(key) for key in TOOLPATH_KEYS},
            here if moves else None)


def _rounded(point):
    return None if point is None else {axis: round(value, _DEPTH_DIGITS) + 0.0 for axis, value in point.items()}


def _sum_of(paths, key, digits):
    known = [path[key] for path in paths if path[key] is not None]
    return round(sum(known), digits) if known else None


_ARC_STEP = math.radians(5)            # 원호를 그릴 때 직선 하나가 도는 각


def _arc_points(move, start, end):
    """원호 이동을 짧은 직선들로 나눈 점 목록 (시작점은 빼고 끝점까지). 그릴 수 없는 원호면 끝점 하나다. _move_length 와 같은 호다."""
    clockwise = _token(move, "rotation") == "cw"
    center = move.find("center")
    if center is not None:
        cx, cy = _number(center, "x"), _number(center, "y")
    else:                                                    # radius 는 180도 이하의 호다. 중심은 진행 방향의 왼쪽(ccw)이나 오른쪽(cw)
        dx, dy = end["X"] - start["X"], end["Y"] - start["Y"]
        chord, radius = math.hypot(dx, dy), _number(move, "radius")
        if not chord:
            return [end]
        height = math.sqrt(max(radius ** 2 - chord ** 2 / 4, 0.0)) * (-1 if clockwise else 1)
        cx = (start["X"] + end["X"]) / 2 - dy / chord * height
        cy = (start["Y"] + end["Y"]) / 2 + dx / chord * height
    ax, ay, bx, by = start["X"] - cx, start["Y"] - cy, end["X"] - cx, end["Y"] - cy
    turn = math.atan2(ax * by - ay * bx, ax * bx + ay * by) * (-1 if clockwise else 1)
    if turn <= 1e-9:                                         # 시작과 끝이 같으면 한 바퀴다
        turn += 2 * math.pi
    count = max(1, math.ceil(turn / _ARC_STEP - 1e-9))
    first, r0, r1 = math.atan2(ay, ax), math.hypot(ax, ay), math.hypot(bx, by)
    points = []
    for i in range(1, count):
        share = i / count
        angle, r = first + turn * share * (-1 if clockwise else 1), r0 + (r1 - r0) * share
        points.append({"X": cx + r * math.cos(angle), "Y": cy + r * math.sin(angle),
                       "Z": start["Z"] + (end["Z"] - start["Z"]) * share})
    return [*points, end]


def toolpath_moves(source, plan_step_id):
    """공정계획 원문에서 워킹스텝 하나의 이동 좌표를 꺼낸다. [(패스 순번, its_type, [(x, y, z), ...]), ...]

    이동 좌표(<moves>)는 DB 의 컬럼에 없고 원문에만 있다. 이동 하나는 시작점부터 끝점까지이고, 원호는 짧은 직선으로
    나눈다. 시작점을 모르는 첫 이동은 뺀다 (steps_from_plan 과 같이, 공구를 바꾸면 앞 스텝에서 이어지지 않는다).
    표준 형식에서는 경로마다 점이 모두 적혀 있어 그대로 준다.
    """
    raw = read_limited(source, PLAN_MAX_BYTES)
    if is_standard_root(peek_root_tag(raw)):
        return standard_moves(raw, plan_step_id)
    root = read_xml(raw, remove_blank_text=True)
    operations = {_token(operation, "its_id"): operation for operation in _elements(root.find("operations"))}
    here = last_tool = None
    for ws in sorted(root.iter("working_step"), key=lambda ws: _integer(ws, "order")):
        tool_number = _integer(operations[_token(ws, "operation_ref")], "tool_reference/tool_num")
        if tool_number != last_tool:
            here = None
        last_tool = tool_number
        passes = _elements(ws.find("its_toolpath/its_list"))
        wanted, found = _token(ws, "its_id") == plan_step_id, []
        for number, path in enumerate(passes, start=1):
            moves = _elements(path.find("moves"))
            for move in moves:
                there = _position(move, "end_point")
                if wanted and here is not None:
                    points = _arc_points(move, here, there) if move.tag == "circular_move" else [there]
                    found.append((number, _token(move, "its_type"), [tuple(p[axis] for axis in "XYZ") for p in (here, *points)]))
                here = there
            here = here if moves else None
        here = here if passes else None
        if wanted:
            return found
    return []


def _first_known(*values):
    return next((value for value in values if value is not None), None)


def _setup_info(ws):
    setup = ws.find("setup")
    if setup is None:
        return None
    return {"name": _token(setup, "name"), "work_offset": _token(setup, "work_offset"),
            "safe_z": _number(setup, "safe_z"), "approach_dir": _token(setup, "approach_dir"),
            "setup_number": _integer(setup, "setup_number"), "clamp_note": _find_text(setup, "clamp_note")}


def steps_from_plan(root, warnings=None):
    """공정계획 XML → workingstep 의 값 목록 (가공 순서대로). 키는 DB 가 매기는 번호를 뺀 workingstep 의 모든 컬럼이다.

    검사를 통과한 XML 이어야 한다 (read_plan). warnings 를 주면 사람이 확인할 것을 거기에 더한다.
    """
    warnings = [] if warnings is None else warnings
    shapes = _elements(root.find("features"))
    features = {_token(shape, "its_id"): (shape, number) for shape, number in zip(shapes, _feature_numbers(shapes))}
    operations = {_token(operation, "its_id"): operation for operation in _elements(root.find("operations"))}
    steps, here, last_tool = [], None, None
    for ws in sorted(root.iter("working_step"), key=lambda ws: _integer(ws, "order")):
        name = _token(ws, "its_id")
        operation = operations[_token(ws, "operation_ref")]
        references = [" ".join(_text(ref).split()) for ref in _elements(ws.find("feature_refs"))]
        if len(references) > 1:
            warnings.append(f"{name}: 형상을 {len(references)}개 가리켜 첫째({references[0]})만 워킹스텝에 적었습니다")
        feature, feature_no = features[references[0]] if references else (None, None)
        tool_number = _integer(operation, "tool_reference/tool_num")
        if tool_number is None and _token(operation, "tool_reference/*/identification/tool_code"):
            warnings.append(f"{name}: 공구에 tool_code 는 있는데 tool_num 이 없어 공구 번호를 비웠습니다")
        if feature is not None and feature.tag == "unclassified_feature":
            warnings.append(f"{name}: 형상 {references[0]} 의 종류가 정해져 있지 않습니다 (unclassified_feature)")
        if operation.tag == "unclassified_operation":
            warnings.append(f"{name}: 공정 {_token(operation, 'its_id')} 의 종류가 정해져 있지 않습니다 "
                            f"(unclassified_operation)")
        if tool_number != last_tool:
            here = None                                      # 공구를 바꾸면 앞 공구의 끝점에서 이어지지 않는다
        last_tool = tool_number

        paths = None
        if ws.find("its_toolpath") is not None:
            paths = []
            for element in _elements(ws.find("its_toolpath/its_list")):
                path, here = _toolpath(element, here)
                paths.append(path)
        else:
            here = None
        known = paths or []
        spans = [path["nc_lines"] for path in known if path["nc_lines"]]
        lines = _nc_lines(ws) or ([min(s[0] for s in spans), max(s[1] for s in spans)] if spans else [None, None])
        steps.append({
            "step_order": _integer(ws, "order"),
            "tool_number": tool_number or 0,                 # 비울 수 없는 칸이라 모르면 0 (NC 파서와 같은 규칙)
            "xml_tool_code": format_tool_code(tool_number),
            "operation_type": _token(operation, "operation_label") if operation.tag == "unclassified_operation"
            else operation.tag,
            "feed_rate": _number(operation, "technology/feed_rate"),
            "spindle_speed": _number(operation, "technology/spindle_speed/rot_speed"),
            "depth_of_cut": _number(operation, "its_machining_strategy/axial_cutting_depth"),
            "radial_cutting_depth": _number(operation, "its_machining_strategy/radial_cutting_depth"),
            "pass_count": _first_known(_integer(ws, "pass_count"), None if paths is None else len(paths)),
            "nc_line_start": lines[0],
            "nc_line_end": lines[1],
            "start_position": _position(ws, "start_position") or (known[0]["start"] if known else None),
            "end_position": _position(ws, "end_position") or (known[-1]["end"] if known else None),
            "cutting_distance": _first_known(_number(ws, "cutting_distance"),
                                             _sum_of(known, "length", _PATH_DIGITS) or None),
            "removed_volume": _first_known(_number(ws, "removed_volume"), _sum_of(known, "volume", 1)),
            "feature_no": feature_no,
            "feature_type": None if feature is None or feature.tag == "unclassified_feature" else feature.tag,
            "feature_geometry": None if feature is None else _geometry(feature),
            "strategy": next((s.get("type", "").strip() or None
                              for s in operation.iterchildren("its_machining_strategy")), None),
            "toolpaths": paths,
            "plan_step_id": name,
            "feature_id_ref": references[0] if references else None,
            "operation_id_ref": _token(operation, "its_id"),
            "allowance": _first_known(_number(operation, "allowance_bottom"), _number(operation, "allowance_side")),
            "setup_info": _setup_info(ws),
            "plan_note": _find_text(ws, "note"),
            "planned_tool_spec": _fragment(operation.find("tool_reference")),
            "spec_xml": _fragment(ws, drop=("moves",)),
        })
    return steps


@dataclass
class StepNcPlan:
    """검사를 마친 공정계획 하나. DB 에 넣기 전의 값이다 (선등록 미리보기도 이것을 보여 준다)."""
    raw: bytes                             # 원본 그대로 (보관 · 무결성 해시의 대상)
    plan_xml_hash: str                     # 내용이 같은 계획인지 가리는 정규형 해시 앞 16자리
    process_type: str
    project_code: str | None
    part_name: str | None
    stock: tuple | None                    # (x, y, z, 원점)
    material: str | None
    material_standard: str | None
    global_tolerance: float | None
    program_code: str
    setup_name: str | None
    setup_number: int | None
    version: str | None
    steps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def nc_hash(self):
        """workplan.nc_hash 에 적는 신원. 한 번 정하면 바뀌지 않는다."""
        return f"XML:{self.plan_xml_hash}"

    @property
    def sha256(self):
        return sha256_bytes(self.raw)


def _stock_of(workpiece, setups, warnings):
    """<its_boundary_geometry> → (x, y, z, 원점). 원점은 거기 적힌 것이 먼저고, 없으면 셋업에 적힌 것이다."""
    box = workpiece.find("its_boundary_geometry")
    if box is None:
        return None
    in_setups = {_token(setup, "stock_origin") for setup in setups} - {None}
    origin = _token(box, "stock_origin")
    if origin is None and not in_setups:
        warnings.append("소재 원점(stock_origin)이 적혀 있지 않아 'corner'(윗면의 X · Y 가장 작은 모서리)로 봤습니다")
    elif origin is None and len(in_setups) == 1:
        origin = in_setups.pop()
    elif in_setups - {origin}:
        warnings.append(f"소재 원점(stock_origin)이 자리마다 다릅니다. '{origin or 'corner'}' 로 봤습니다")
    return normalize_stock(*(_number(box, axis) for axis in _POINT), origin or "corner")


def _standard_plan(raw) -> StepNcPlan:
    """표준 형식(v2)의 공정계획."""
    try:
        plan: StandardPlan = read_standard_plan(raw)
    except StandardXmlError as e:
        raise StepNcPlanError(e.summary, _shortened(e.problems)) from e
    return StepNcPlan(raw=raw, plan_xml_hash=canonical_sha256(raw)[:16], process_type="milling", **vars(plan))


def read_plan(source) -> StepNcPlan:
    """공정계획 파일(경로 또는 바이트열)을 검사하고 읽는다. DB 는 보지 않는다. 받을 수 없으면 StepNcPlanError."""
    try:
        raw = read_limited(source, PLAN_MAX_BYTES)
        root = read_xml(raw, remove_blank_text=True)
    except etree.XMLSyntaxError as e:
        raise StepNcPlanError("XML 문법이 틀렸습니다.", [f"{e.lineno}행: {e.msg}"]) from e
    except ValueError as e:                                                      # 크기 상한 · DOCTYPE
        raise StepNcPlanError(str(e)) from e
    if is_standard_root(root.tag):
        return _standard_plan(raw)
    if root.tag != PLAN_TAG:
        raise StepNcPlanError(
            f"받는 형식의 공정계획이 아닙니다. 맨 바깥 태그가 <{_localname(root.tag)}> 입니다. ISO 14649 를 ISO 10303-28 로 적은 표준 "
            f"XML(<iso_10303_28>)이나 옛 형식(<{PLAN_TAG}>)으로 만들어 주세요. 견본은 docs/schemas/examples 에 있습니다.")
    if root.get("generated_from") is not None:
        raise StepNcPlanError(
            "이 시스템이 NC 로 만들어 내보낸 XML 이라 공정계획으로 넣지 않습니다. 고쳐서 계획으로 쓰려면 "
            "맨 바깥 태그의 generated_from 속성을 지우고 넣어 주세요.")
    process_type = (root.get("process_type") or "").strip()
    if process_type not in ("", "milling"):
        raise StepNcPlanError(f"process_type 이 '{process_type}' 인 공정계획은 아직 받지 않습니다. 지금은 milling 만 됩니다.")

    warnings = []
    dropped = normalize_capp_literals(root)
    if dropped:
        warnings.append(f"값이 None 이나 [] 로 적힌 태그 {dropped}개는 적지 않은 것으로 봤습니다")
    problems = _schema_problems(root) or _rule_problems(root)
    if problems:
        if dropped:
            problems.append(warnings[0])
        raise StepNcPlanError(f"{len(problems) - bool(dropped)}곳이 공정계획 규격에 맞지 않습니다.", _shortened(problems))

    workpiece, plan = root.find("workpiece"), root.find("work_plans/work_plan")
    setups = list(root.iter("setup"))
    if all(box.find("coordinate_mode") is None for box in (workpiece, *setups)):
        warnings.append("좌표계(coordinate_mode)가 적혀 있지 않아 직교좌표(cartesian)로 봤습니다")
    stock = _stock_of(workpiece, setups, warnings)
    return StepNcPlan(
        raw=raw, plan_xml_hash=canonical_sha256(raw)[:16], process_type=process_type,
        project_code=_token(workpiece, "project_code"),
        part_name=_token(workpiece, "part_name") or _token(workpiece, "its_id"), stock=stock,
        material=_token(workpiece, "its_material/material_identifier"),
        material_standard=_token(workpiece, "its_material/standard_identifier"),
        global_tolerance=_number(workpiece, "global_tolerance"),
        program_code=_token(plan, "program_code") or _token(plan, "its_id"),
        setup_name=_token(plan, "plan_name"), setup_number=_integer(plan, "setup_number"),
        version=_token(plan, "version"), steps=steps_from_plan(root, warnings), warnings=warnings)


# ---------------------------------------------------------------------------
# DB 에 넣기
# ---------------------------------------------------------------------------
@dataclass
class PlanResult:
    """load_plan 의 결과."""
    workplan_id: int
    outcome: str                           # created(새 계획) / existing(이미 있음) / replaced(같은 자리의 수정본으로 바꿈)
    job_id: int | None = None
    bound: bool = False                    # 이 Job 이 지금 이 계획에 연결돼 있는지
    job_plan_hash: str | None = None       # 이 Job 이 지금 따르는 계획의 plan_xml_hash (bound 가 아니면 먼저 연결된 계획)
    warnings: list = field(default_factory=list)


def _stock_text(stock):
    return "{0:g} × {1:g} × {2:g} mm ({3})".format(*stock)


def stock_difference(part, plan):
    """부품에 적힌 소재 크기가 계획과 다르면 그 문장, 같거나 어느 한쪽이 모르면 None."""
    now = part_stock(part)
    if now is None or plan.stock is None or now == plan.stock:
        return None
    return (f"소재 크기가 부품에 적힌 값과 다릅니다: 부품 {_stock_text(now)}, 계획 {_stock_text(plan.stock)}. "
            "부품의 값을 그대로 둡니다")


def material_difference(part, material):
    """부품의 소재가 계획의 소재(canonical_material 을 거친 이름)와 다르면 그 문장, 같거나 모르면 None."""
    if material is None or not material_is_known(part.material_code) or material.lower() == part.material_code.lower():
        return None
    return f"소재가 부품에 적힌 값과 다릅니다: 부품 {part.material_code}, 계획 {material}. 부품의 값을 그대로 둡니다"


def _part_for(db, project_code, part_name):
    """계획의 부품. 없으면 만든다. 있으면 이름과 프로젝트는 그대로 둔다."""
    project_code, part_name = canonical_names(db, project_code, part_name)
    part = db.query(Part).filter(Part.part_name == part_name).first()
    if part is None:
        part = Part(part_name=part_name, project_code=project_code, material_code=UNKNOWN_MATERIAL)
        db.add(part)
        db.flush()
    return part


def _fill_part(db, part, plan, warnings):
    """부품의 빈 칸을 계획의 값으로 채운다. 이미 적힌 값(사람이 넣은 값)은 바꾸지 않고, 다르면 알린다."""
    if plan.stock is not None and part_stock(part) is None:
        set_part_stock(db, part.project_code, part.part_name, *plan.stock)
        # 소재 크기를 이제 알았으므로, 이 부품의 NC Workplan 형상 분류를 다시 판단한다
        resync_part_workingsteps(db, part)
    material = canonical_material(db, plan.material)
    if material and not material_is_known(part.material_code):
        part.material_code = material
    other_material = material_difference(part, material)
    warnings.extend(filter(None, (stock_difference(part, plan), other_material)))
    if plan.material_standard and not part.material_standard and not other_material:
        part.material_standard = plan.material_standard
    if plan.global_tolerance is not None and part.global_tolerance is None:
        part.global_tolerance = plan.global_tolerance
    db.flush()


def _write_plan(db, workplan, plan):
    """Workplan 한 행의 값 · 워킹스텝 · 원문을 계획의 것으로 채운다. 새 행이거나 Job 이 없는 행에만 쓴다."""
    workplan.program_code, workplan.nc_hash = plan.program_code, plan.nc_hash
    workplan.plan_source, workplan.plan_xml_hash = PLAN_SOURCE_STEPNC, plan.plan_xml_hash
    workplan.process_type = plan.process_type
    workplan.setup_name, workplan.setup_number = plan.setup_name, plan.setup_number
    workplan.plan_version = plan.version
    db.add(workplan)
    db.flush()

    db.query(Workingstep).filter(Workingstep.workplan_id == workplan.workplan_id).delete(synchronize_session=False)
    db.expire(workplan, ["workingsteps"])
    tools = index_by_number(db.execute(text("SELECT tool_code, tool_id FROM tool WHERE tool_code IS NOT NULL")))
    # 모르는 값은 아예 넣지 않는다. JSON 칸에 None 을 주면 SQL 의 NULL 이 아니라 'null' 이라는 값이 들어간다
    db.add_all(Workingstep(workplan_id=workplan.workplan_id,
                           tool_id=tools.get(step["tool_number"]) if step["xml_tool_code"] else None,
                           **{key: value for key, value in step.items() if value is not None})
               for step in plan.steps)
    archive = get_or_create_workplan_archive(db, workplan.workplan_id)
    archive.stepnc_xml_content, archive.stepnc_xml_sha256 = plan.raw, plan.sha256
    archive.nc_raw_path = archive.nc_file_content = archive.nc_file_sha256 = None      # 앞 계획에 붙었던 NC 는 이 계획의 것이 아니다
    db.flush()


def plan_hash_of(source):
    """계획(파일 경로 또는 바이트열)의 workplan.plan_xml_hash. 읽을 수 없거나 계획이 아니면 None."""
    try:
        if detect_xml_kind(source) != STEPNC_PLAN:
            return None
        return canonical_sha256(read_limited(source, PLAN_MAX_BYTES))[:16]
    except (etree.XMLSyntaxError, ValueError, OSError):
        return None


def find_plan_file(folder, plan_xml_hash, skip=None):
    """폴더(절대경로)에 있는 같은 내용의 계획 파일 이름. 없으면 None. skip 은 보지 않을 파일 이름이다."""
    if not folder or not os.path.isdir(folder):
        return None
    return next((name for name in sorted(os.listdir(folder)) if name.lower().endswith(".xml") and name != skip
                 and plan_hash_of(os.path.join(folder, name)) == plan_xml_hash), None)


def _copy_in(folder, plan_xml_hash, skip=None, vault=False):
    """폴더(원본 기준 상대경로)에 같은 내용의 계획 파일이 있으면 그 상대경로. 원본에 없으면 보관소도 본다."""
    skip = skip.rsplit("/", 1)[1] if skip and skip.rsplit("/", 1)[0] == folder else None
    for absolute in (get_abs_raw_data_path, *([get_abs_vault_path] if vault else [])):
        name = find_plan_file(absolute(folder), plan_xml_hash, skip)
        if name:
            return f"{folder}/{name}"
    return None


def _plans_at(db, path):
    """이 자리의 파일에서 온 공정계획들의 workplan_id 를 찾는 쿼리."""
    return (db.query(WorkplanFileArchive.workplan_id)
            .join(Workplan, Workplan.workplan_id == WorkplanFileArchive.workplan_id)
            .filter(Workplan.plan_source == PLAN_SOURCE_STEPNC, WorkplanFileArchive.stepnc_xml_raw_path == path))


def _same_plan(db, part_code, plan):
    """이 부품에 이미 있는 같은 내용의 계획. 없으면 None."""
    return (db.query(Workplan).filter(Workplan.part_code == part_code, Workplan.program_code == plan.program_code,
                                      Workplan.nc_hash == plan.nc_hash).first())


def _job_count(db, workplan_id):
    return db.query(Job).filter(Job.workplan_id == workplan_id).count()


def _release_path(db, stale_id, path, replacement, plan):
    """같은 자리의 파일이 다른 내용으로 바뀌었다. 그 자리를 가리키던 예전 계획을 정리한다. 바꿔 끼웠으면 그 Workplan.

    아직 돌린 적 없고(Job 0건) 같은 내용의 파일이 폴더에 따로 없는 계획만 수정본으로 바꾼다. 이미 돌린 계획은
    그대로 두고, 원문 경로만 Job 폴더에 있는 사본으로 옮긴다.
    """
    stale = db.query(Workplan).filter(Workplan.workplan_id == stale_id).one()
    folders = [source for (source,) in db.query(Job.source_folder).filter(Job.workplan_id == stale_id)
               .order_by(Job.job_id) if source]
    sibling = _copy_in(path.rsplit("/", 1)[0], stale.plan_xml_hash, skip=path)
    if not _job_count(db, stale_id) and sibling is None:     # foresee_plan 도 이 조건으로 예고한다
        if replacement is None:
            _write_plan(db, stale, plan)
            return stale
        db.delete(stale)                                     # 수정본과 같은 내용의 계획이 이미 있다
        db.flush()
        return None
    copies = (_copy_in(f"{folder}/{job_layout.XML_DIR}", stale.plan_xml_hash, skip=path, vault=True)
              for folder in folders)
    archive = get_or_create_workplan_archive(db, stale_id)
    archive.stepnc_xml_raw_path = sibling or next((copy_ for copy_ in copies if copy_), None)
    db.flush()
    return None


def _store_plan(db, part, plan, path, shared):
    """계획을 Workplan 으로 넣는다 (P4.5 의 표). (Workplan, 결과). shared: 부품 폴더(STEPNC_Plans/)에서 온 파일인지."""
    workplan = _same_plan(db, part.part_code, plan)
    stale = _plans_at(db, path)
    if workplan is not None:
        stale = stale.filter(Workplan.workplan_id != workplan.workplan_id)
    outcome = "existing" if workplan is not None else "created"
    for (stale_id,) in stale.all():
        replaced = _release_path(db, stale_id, path, workplan, plan)
        if replaced is not None:
            workplan, outcome = replaced, "replaced"
    if workplan is None:
        workplan = Workplan(part_code=part.part_code)
        _write_plan(db, workplan, plan)

    archive = get_or_create_workplan_archive(db, workplan.workplan_id)
    now = archive.stepnc_xml_raw_path
    in_part_folder = any(job_layout.is_stepnc_dir(name) for name in (now or "").split("/")[:-1])
    # 원문 경로는 부품 폴더의 파일이 먼저다. Job 폴더의 사본은 부품 폴더에 없을 때만 가리킨다
    if not now or not os.path.exists(get_abs_raw_data_path(now)) or (shared and not in_part_folder):
        archive.stepnc_xml_raw_path = path
    db.flush()
    return workplan, outcome


@dataclass
class PlanForecast:
    """foresee_plan 의 답. outcome 은 load_plan 의 결과(PlanResult.outcome)와 같다."""
    outcome: str                           # created / existing / replaced
    workplan_id: int | None = None         # existing · replaced 일 때 그 Workplan
    dropped: list = field(default_factory=list)        # 이 이름의 파일이 바뀌어 지워지는, 아직 가공하지 않은 계획의 프로그램
    kept_jobs: int = 0                     # 이 이름의 파일로 등록된 계획을 이미 쓴 Job 수. 그 계획은 그대로 남는다
    same_program: int = 0                  # 이 부품에 나란히 남는, 프로그램 이름이 같고 내용이 다른 계획의 수
    in_folder: str | None = None           # 부품 폴더에 이미 있는 같은 내용의 파일 이름. 있으면 새로 쓰지 않는다
    overwrites: bool = False               # 폴더에 있는, 등록되지 않은 같은 이름의 다른 파일을 덮어쓰는지


def foresee_plan(db, plan, project_code, part_name, file_name) -> PlanForecast:
    """register_plan 을 부르면 어떻게 될지. DB 도 폴더도 바꾸지 않는다 (_store_plan 과 같은 판정이다)."""
    project_code, part_name = canonical_names(db, project_code, part_name)
    folder = f"{project_code}/{part_name}/{job_layout.STEPNC_DIR}"
    in_folder = find_plan_file(get_abs_raw_data_path(folder), plan.plan_xml_hash)
    path = f"{folder}/{in_folder or file_name}"
    found = PlanForecast("created", in_folder=in_folder, overwrites=in_folder is None and os.path.exists(get_abs_raw_data_path(path))
                         and not _plans_at(db, path).count())
    part_code = db.query(Part.part_code).filter(Part.part_name == part_name).scalar()
    if part_code is None:
        return found
    same = _same_plan(db, part_code, plan)
    if same is not None:
        found.outcome, found.workplan_id = "existing", same.workplan_id
    gone = []
    for (stale_id,) in _plans_at(db, path).order_by(Workplan.workplan_id).all():
        stale = db.query(Workplan).filter(Workplan.workplan_id == stale_id).one()
        if same is not None and stale_id == same.workplan_id:
            continue
        jobs = _job_count(db, stale_id)
        if jobs or _copy_in(folder, stale.plan_xml_hash, skip=path):
            found.kept_jobs += jobs
            continue
        gone.append(stale_id)
        if found.outcome == "created":
            found.outcome, found.workplan_id = "replaced", stale_id
        else:
            found.dropped.append(stale.program_code)
    found.same_program = (db.query(Workplan).filter(
        Workplan.part_code == part_code, Workplan.program_code == plan.program_code, Workplan.nc_hash != plan.nc_hash,
        Workplan.plan_source == PLAN_SOURCE_STEPNC, Workplan.workplan_id.notin_(gone)).count())
    return found


def register_plan(data, file_name, project_code, part_name) -> PlanResult:
    """선등록 화면이 부른다. 계획을 부품 폴더(STEPNC_Plans/)에 두고 바로 DB 에 넣는다. 받을 수 없는 파일이면 폴더에도 두지 않는다.

    같은 내용의 파일이 폴더에 있으면 새로 쓰지 않고 그것을 넣는다. 수집기도 이 파일을 읽지만 결과는 같다 (load_plan).
    """
    plan = read_plan(data)
    with database.SessionLocal() as db:
        project_code, part_name = canonical_names(db, project_code, part_name)
    folder = get_abs_raw_data_path(f"{project_code}/{part_name}/{job_layout.STEPNC_DIR}")
    path = os.path.join(folder, find_plan_file(folder, plan.plan_xml_hash) or file_name)
    if plan_hash_of(path) != plan.plan_xml_hash:
        os.makedirs(folder, exist_ok=True)
        with open(path, "wb") as f:
            f.write(plan.raw)
    return load_plan(path, project_code=project_code, part_name=part_name)


def _bind_job(db, job, workplan, warnings):
    """Job 폴더에서 온 계획을 그 Job 에 연결한다. 연결돼 있으면 True.

    Job 폴더에 계획이 둘이면 먼저 연결된 쪽을 둔다. 앞 계획의 파일이 이제 없으면(다른 계획으로 바꿔 넣음) 옮긴다.
    """
    current = job.workplan
    if is_protected_plan(current) and current.workplan_id != workplan.workplan_id and job.source_folder:
        kept = _copy_in(f"{job.source_folder}/{job_layout.XML_DIR}", current.plan_xml_hash)
        if kept:
            warnings.append(f"이 Job 폴더에 공정계획이 이미 있습니다({kept}). 이번 파일은 계획으로 등록만 하고 "
                            "Job 의 연결은 바꾸지 않습니다. Job 폴더에는 계획을 하나만 두세요")
            return False
    bind_job_to_stepnc_plan(db, job, workplan)
    return True


def plans_left_in_job(job):
    """이 Job 이 따르던 계획의 파일이 XML/ 에서 없어졌을 때 거기 남아 있는 다른 계획 파일들의 경로. 그대로 있으면 빈 목록.

    새 계획을 먼저 넣고 옛 파일을 나중에 지우면, 새 파일을 읽을 때는 앞 계획이 있어 Job 을 옮기지 않는다(_bind_job). 수집기가
    지운 것을 알았을 때 이 파일들을 다시 읽으면 옮겨진다.
    """
    if not is_protected_plan(job.workplan) or not job.source_folder:
        return []
    folder = get_abs_raw_data_path(f"{job.source_folder}/{job_layout.XML_DIR}")
    if not os.path.isdir(folder) or find_plan_file(folder, job.workplan.plan_xml_hash):
        return []
    paths = (os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.lower().endswith(".xml"))
    return [path for path in paths if plan_hash_of(path)]


def _shelve_other_plans(source_folder, plan_xml_hash):
    """보관소의 Job XML/ 에는 그 Job 이 따르는 계획만 남긴다. 다른 계획은 보관소의 부품 폴더(STEPNC_Plans/)로 옮긴다.

    보관소는 원본에서 지운 파일도 갖고 있다. 계획을 다른 이름의 파일로 바꿔 넣은 Job 은 보관소에 계획이 둘이 되고, 그대로
    되돌려 다시 수집하면 이름이 앞선 쪽에 연결된다. 옮겨 두면 그 계획도 남고 Job 의 연결도 하나로 정해진다.
    """
    folder = get_abs_vault_path(f"{source_folder}/{job_layout.XML_DIR}")
    shelf = get_abs_vault_path(f"{source_folder.rsplit('/', 1)[0]}/{job_layout.STEPNC_DIR}")
    try:
        for name in os.listdir(folder) if os.path.isdir(folder) else ():
            path = os.path.join(folder, name)
            other = plan_hash_of(path) if name.lower().endswith(".xml") else None
            if other in (None, plan_xml_hash):
                continue
            if find_plan_file(shelf, other):
                os.chmod(path, stat.S_IWRITE)
                os.remove(path)
            else:
                os.makedirs(shelf, exist_ok=True)
                os.replace(path, job_layout.free_path(shelf, name))
    except OSError as e:
        print(f"    - [경고] 보관소에서 이 Job 이 따르지 않는 공정계획을 치우지 못했습니다: {e}")


def put_plan_in_job(source_folder, data, file_name):
    """Job 폴더의 XML/ 에 이 Job 이 따를 계획 파일을 하나만 둔다. 그 파일의 경로를 돌려준다.

    Job 을 계획에 연결하는 것은 이 파일을 읽은 수집기다 (load_plan). 화면은 DB 에 연결을 직접 적지 않는다. 다른 계획의
    파일이 있으면 지운다. 두 개가 있으면 먼저 연결된 쪽이 남는다(_bind_job). 아직 수집되지 않은 파일일 수 있어 지우기 전에
    보관소에 넣는다. 장비 XML 은 건드리지 않는다.
    """
    wanted = plan_hash_of(data)
    if wanted is None:
        raise ValueError("공정계획 XML 이 아닙니다.")
    folder = get_abs_raw_data_path(f"{source_folder}/{job_layout.XML_DIR}")
    os.makedirs(folder, exist_ok=True)
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if name.lower().endswith(".xml") and plan_hash_of(path) not in (None, wanted):
            if not archive_file(path):
                raise OSError(f"앞 계획의 파일을 보관소에 넣지 못해 바꾸지 않았습니다: {name}")
            os.remove(path)
    same = find_plan_file(folder, wanted)
    if same:
        return os.path.join(folder, same)
    path = job_layout.free_path(folder, file_name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def load_plan(file_path, job_id=None, project_code=None, part_name=None, db=None) -> PlanResult:
    """공정계획 파일을 DB 에 넣는다. 받을 수 없는 파일이면 StepNcPlanError 이고 DB 는 바뀌지 않는다.

    job_id('프로젝트/부품/차수')를 주면 Job 폴더에서 온 파일이라 그 Job 을 계획에 연결한다. 부품 폴더(STEPNC_Plans/)의
    파일은 project_code · part_name 만 주고, 이때는 Job 을 만들지 않는다. 둘 다 없으면 XML 에 적힌 부품이다.
    """
    plan = read_plan(file_path)
    warnings = list(plan.warnings)
    folder = str(job_id).replace("\\", "/").strip("/").split("/") if job_id else []
    if len(folder) >= 3:
        project_code, part_name = folder[-3], folder[-2]
    if part_name and plan.part_name and plan.part_name.lower() != part_name.lower():
        warnings.append(f"XML 의 부품은 {plan.part_name} 인데 폴더의 부품은 {part_name} 입니다. 폴더를 따릅니다")
    project_code, part_name = project_code or plan.project_code, part_name or plan.part_name
    path = get_rel_raw_data_path(os.path.abspath(file_path))

    def store():
        told = list(warnings)
        job = get_or_create_job(db, job_id) if job_id else None        # 새 Job 이면 여기서 커밋된다
        lock_part(db, job.workplan.part_code if job is not None else None, part_name)
        part = job.workplan.part if job is not None else _part_for(db, project_code, part_name)
        workplan, outcome = _store_plan(db, part, plan, path, shared=job is None)
        if outcome == "existing":
            told.clear()                                     # 처음 넣을 때 알린 것을 켤 때마다 다시 적지 않는다
        else:
            _fill_part(db, part, plan, told)
        bound = _bind_job(db, job, workplan, told) if job is not None else False
        result = PlanResult(workplan.workplan_id, outcome, job.job_id if job is not None else None, bound,
                            job.workplan.plan_xml_hash if job is not None else None, told)
        source_folder = job.source_folder if job is not None else None
        db.commit()
        return result, source_folder

    own_session, db = db is None, db or database.SessionLocal()
    try:
        try:
            result, source_folder = store()
        except (IntegrityError, OperationalError):           # 같은 계획(부품)을 다른 곳에서 막 넣었다. 그것을 보고 다시 한다
            db.rollback()
            result, source_folder = store()
    except Exception:
        db.rollback()
        raise
    finally:
        if own_session:
            db.close()
    archive_file(file_path)
    if source_folder:
        _shelve_other_plans(source_folder, result.job_plan_hash)
    return result


_OUTCOMES = {"created": "새 공정계획으로 등록했습니다", "existing": "이미 등록된 공정계획입니다",
             "replaced": "수정본으로 바꿨습니다 (아직 가공하지 않은 계획)"}


def parse_stepnc_xml(file_path, job_id=None, project_code=None, part_name=None, db=None):
    """수집기가 부른다. 공정계획 파일을 DB 에 넣고 결과를 화면에 적는다. PlanResult, 넣지 못하면 None."""
    print(f"  -> [STEP-NC Parser] 파일: {os.path.basename(file_path)} / "
          f"{job_id or '/'.join(filter(None, (project_code, part_name))) or 'XML 에 적힌 부품'}")
    try:
        result = load_plan(file_path, job_id=job_id, project_code=project_code, part_name=part_name, db=db)
    except StepNcPlanError as e:
        print(f"    - [오류] 공정계획을 넣지 않았습니다. {e.summary}")
        for problem in e.problems:
            print(f"      · {problem}")
        return None
    except Exception as e:     # noqa: BLE001 — 파일 하나가 실패해도 수집은 이어진다
        print(f"    - [오류] 공정계획을 저장하지 못했습니다: {e}")
        traceback.print_exc()
        return None
    print(f"    - {_OUTCOMES[result.outcome]} (Workplan {result.workplan_id})"
          + (f". Job {result.job_id} 에 연결했습니다" if result.bound else ""))
    for warning in result.warnings:
        print(f"    - [확인 필요] {warning}")
    return result


# ---------------------------------------------------------------------------
# DB → XML
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def milling_tool_tags():
    """<tool_reference> 에 적을 수 있는 밀링 공구 태그 (공구 XSD 의 MillingToolChoiceGroup)."""
    group = etree.parse(TOOL_XSD_PATH, safe_xml_parser()).getroot().find(f"{XS}group[@name='MillingToolChoiceGroup']")
    return frozenset(element.get("ref") for element in group.iter(f"{XS}element"))


def _add(parent, tag, value):
    """값이 있을 때만 태그를 만든다. 실수는 repr 로 적어 한 자리도 잃지 않는다."""
    if value is not None and str(value).strip():
        etree.SubElement(parent, tag).text = repr(value) if isinstance(value, float) else str(value)


def _add_position(parent, tag, position):
    if position is not None:
        box = etree.SubElement(parent, tag)
        for axis in "XYZ":
            _add(box, axis.lower(), position.get(axis))


def _feature_tag(step):
    """형상을 적을 태그. 종류를 모르거나 그 종류에 꼭 필요한 크기를 모르면 unclassified_feature 다."""
    kind, geometry = step["feature_type"], step["feature_geometry"] or {}
    if kind not in FEATURES or (kind in AREA_FEATURES and any(geometry.get(k) is None for k in ("width", "length", "depth"))):
        return "unclassified_feature"
    return kind


def _add_feature(parent, step, its_id, number):
    tag = _feature_tag(step)
    geometry = {key: value for key, value in (step["feature_geometry"] or {}).items() if key in _FEATURE_KEYS[tag]}
    feature = etree.SubElement(parent, tag)
    _add(feature, "its_id", its_id)
    _add(feature, "feature_no", number)
    for key in GEOMETRY_NUMBERS:
        _add(feature, key, geometry.get(key))
    for axis in "xy":
        if geometry.get(axis):
            low, high = geometry[axis]
            etree.SubElement(feature, f"{axis}_range", min=repr(low), max=repr(high))
    if geometry.get("walls"):
        etree.SubElement(feature, "walls", {side: v for side, v in geometry["walls"].items() if side in SIDES and v})
    if geometry.get("ends"):
        _add(feature, "ends", " ".join(geometry["ends"]))
    _add(feature, "hole_count", geometry.get("holes"))
    if geometry.get("positions") is not None:
        box = etree.SubElement(feature, "positions")
        for x, y in geometry["positions"]:
            etree.SubElement(box, "position", x=repr(x), y=repr(y))
    _add(feature, "bottom", geometry.get("bottom"))
    _add(feature, "basis", geometry.get("basis"))


def _tool_element(spec_xml, tool_number):
    """공구 마스터에 저장된 공구 XML → 계획에 넣을 태그. 밀링 공구가 아니거나 번호가 다르면 None."""
    try:
        tool = read_xml(spec_xml, remove_blank_text=True) if spec_xml else None
    except (etree.XMLSyntaxError, ValueError):
        return None
    if tool is None or tool.tag not in milling_tool_tags():
        return None
    return tool if tool_code_number(_token(tool, "identification/tool_code")) in (None, tool_number) else None


def _add_operation(parent, step, tool_spec):
    name = step["operation_type"]
    operation = etree.SubElement(parent, name if name in OPERATIONS else "unclassified_operation")
    _add(operation, "its_id", f"OP{step['step_order']:02d}")
    if name not in OPERATIONS:
        _add(operation, "operation_label", name)
    reference = etree.SubElement(operation, "tool_reference")
    if step["xml_tool_code"] is not None:                    # 번호를 모르는 스텝의 tool_number 는 0 이라 구분한다
        _add(reference, "tool_num", step["tool_number"])
        tool = _tool_element(tool_spec, step["tool_number"])
        if tool is not None:
            reference.append(tool)
    if step["spindle_speed"] is not None or step["feed_rate"] is not None:
        technology = etree.SubElement(operation, "technology")
        if step["spindle_speed"] is not None:
            _add(etree.SubElement(technology, "spindle_speed"), "rot_speed", step["spindle_speed"])
        _add(technology, "feed_rate", step["feed_rate"])
    if any(step[key] is not None for key in ("strategy", "depth_of_cut", "radial_cutting_depth")):
        strategy = etree.SubElement(operation, "its_machining_strategy")
        if step["strategy"] is not None:
            strategy.set("type", step["strategy"])
        _add(strategy, "axial_cutting_depth", step["depth_of_cut"])
        _add(strategy, "radial_cutting_depth", step["radial_cutting_depth"])


def _add_nc_reference(parent, lines):
    if lines and None not in lines:
        etree.SubElement(parent, "nc_reference", line_start=str(lines[0]), line_end=str(lines[1]))


def _add_workingstep(parent, step, feature_id):
    ws = etree.SubElement(parent, "working_step")
    _add(ws, "its_id", f"WS{step['step_order']:02d}")
    _add(ws, "order", step["step_order"])
    _add(etree.SubElement(ws, "feature_refs"), "str", feature_id)
    _add(ws, "operation_ref", f"OP{step['step_order']:02d}")
    _add_nc_reference(ws, [step["nc_line_start"], step["nc_line_end"]])
    _add(ws, "pass_count", step["pass_count"])
    _add_position(ws, "start_position", step["start_position"])
    _add_position(ws, "end_position", step["end_position"])
    _add(ws, "cutting_distance", step["cutting_distance"])
    _add(ws, "removed_volume", step["removed_volume"])
    if step["toolpaths"] is None:
        return
    its_list = etree.SubElement(etree.SubElement(ws, "its_toolpath"), "its_list")
    for path in step["toolpaths"]:
        toolpath = etree.SubElement(its_list, "toolpath")
        _add_nc_reference(toolpath, path.get("nc_lines"))
        _add_position(toolpath, "start_position", path.get("start"))
        _add_position(toolpath, "end_position", path.get("end"))
        for key in ("z", "stage", "ap", "ae", "length", "volume"):
            _add(toolpath, key, path.get(key))


def plan_from_steps(steps, part=None, program_code=None, tool_specs=None):
    """workingstep 의 값 목록 → 공정계획 XML (P4.6 의 'NC 역생성' 규칙). generated_from="NC" 를 붙인다.

    모르는 값은 지어내지 않고 태그를 뺀다. id 는 이름이 아니라 번호로 만든다 (이름은 겹칠 수 있다).
    part: part 테이블의 값 {열 이름: 값}. tool_specs: {step_order: 연결된 공구의 spec_xml}.
    """
    part, tool_specs = part or {}, tool_specs or {}
    root = etree.Element(PLAN_TAG, schema_version="1.0", standard="ISO-14649-11", process_type="milling",
                         generated_from="NC")
    workpiece = etree.SubElement(root, "workpiece")
    _add(workpiece, "its_id", "WP1")
    _add(workpiece, "project_code", part.get("project_code"))
    _add(workpiece, "part_name", part.get("part_name"))
    _add(workpiece, "coordinate_mode", "cartesian")          # NC 파서는 직교좌표만 읽는다
    if all(part.get(f"stock_{axis}") for axis in _POINT):
        block = etree.SubElement(workpiece, "its_boundary_geometry", type="block")
        _add(block, "stock_origin", part.get("stock_origin") or "corner")
        for axis in _POINT:
            _add(block, axis, part[f"stock_{axis}"])
    standard, material = part.get("material_standard"), part.get("material_code")
    if standard or material_is_known(material):
        box = etree.SubElement(workpiece, "its_material")
        _add(box, "standard_identifier", standard)
        _add(box, "material_identifier", material if material_is_known(material) else None)
    _add(workpiece, "global_tolerance", part.get("global_tolerance"))

    features, operations = etree.SubElement(root, "features"), etree.SubElement(root, "operations")
    plan = etree.SubElement(etree.SubElement(root, "work_plans"), "work_plan")
    _add(plan, "its_id", "PLAN1")
    _add(plan, "program_code", program_code)
    workingsteps = etree.SubElement(plan, "workingsteps")
    written = {}                                             # 형상 번호 → 적은 형상. 황삭과 정삭은 같은 형상을 함께 가리킨다
    for step in steps:
        number, shape = step["feature_no"], (step["feature_type"], step["feature_geometry"])
        if number is not None and written.setdefault(number, shape) is shape:
            feature_id = f"F{number}"
            _add_feature(features, step, feature_id, number)
        elif number is not None and written[number] == shape:
            feature_id = f"F{number}"
        elif shape != (None, None):                          # 예전 판이 남긴 행: 번호가 없거나, 번호는 같은데 형상이 다르다
            feature_id = f"F_WS{step['step_order']:02d}"
            _add_feature(features, step, feature_id, None)
        else:
            feature_id = None
        _add_operation(operations, step, tool_specs.get(step["step_order"]))
        _add_workingstep(workingsteps, step, feature_id)
    return root


STEP_COLUMNS = tuple(c.name for c in Workingstep.__table__.columns
                     if c.name not in ("step_id", "workplan_id", "tool_id"))


def _standard_part_of(content) -> bytes:
    """mdb 확장을 뺀 순수 표준 파일."""
    try:
        return strip_extension(content)
    except StandardXmlError as e:
        raise StepNcPlanError(e.summary, e.problems) from e


def export_workplan_to_stepnc_xml(db, workplan_id, fmt="v2", standard_only=False) -> bytes:
    """Workplan 을 공정계획 XML 로 내보낸다. 내보낼 수 없으면 StepNcPlanError.

    공정계획(STEPNC_XML)은 저장해 둔 원본 바이트를 그대로 준다. DB 값으로 다시 만들면 같은 계획의 이름을 단 다른
    파일이 생긴다. 그래서 fmt 는 NC Workplan 에만 듣는다. NC Workplan 은 NC 에서 읽은 값으로 새로 만들고 규격 검사를
    통과한 것만 준다. 표준(v2)이 요구하는 값이 모자라면 무엇이 모자란지 알리고, 그때도 옛 형식(v1)으로는 줄 수 있다.
    standard_only 면 mdb 확장을 뺀다 (표준 형식에서만).
    """
    if fmt not in FORMATS:
        raise ValueError(f"모르는 형식입니다: {fmt}")
    workplan = db.query(Workplan).filter(Workplan.workplan_id == workplan_id).first()
    if workplan is None:
        raise StepNcPlanError(f"Workplan {workplan_id} 이 없습니다.")
    if is_protected_plan(workplan):
        content = (db.query(WorkplanFileArchive.stepnc_xml_content)
                   .filter(WorkplanFileArchive.workplan_id == workplan_id).scalar())
        if not content:
            raise StepNcPlanError(f"Workplan {workplan_id} 의 공정계획 원문이 DB 에 없습니다.")
        return _standard_part_of(bytes(content)) if standard_only else bytes(content)

    rows = (db.query(Workingstep).filter(Workingstep.workplan_id == workplan_id)
            .order_by(Workingstep.step_order, Workingstep.step_id).all())
    if not rows:
        raise StepNcPlanError(f"Workplan {workplan_id} 에 워킹스텝이 없어 내보낼 것이 없습니다.")
    deferred = ("planned_tool_spec", "spec_xml")             # NC 워킹스텝에는 없는 칸이다. 읽으면 행마다 SELECT 가 나간다
    steps = [{column: getattr(row, column) for column in STEP_COLUMNS if column not in deferred} for row in rows]
    specs = {order: spec for order, spec in db.execute(text(
        "SELECT s.step_order, t.spec_xml FROM workingstep s JOIN tool t ON t.tool_id = s.tool_id "
        "WHERE s.workplan_id = :wp"), {"wp": workplan_id})}
    part = {column.name: getattr(workplan.part, column.name) for column in Part.__table__.columns}
    if fmt == "v2":
        try:
            content = standard_plan_from_steps(steps, part, workplan.program_code, specs, _resolve_nc_source(db, workplan_id, None, None))
        except StandardXmlError as e:
            raise StepNcPlanError(e.summary, _shortened(e.problems)) from e
        except ValueError as e:                              # XML 에 적을 수 없는 글자
            raise StepNcPlanError(f"Workplan {workplan_id} 의 값을 XML 로 적을 수 없습니다: {e}") from e
        return _standard_part_of(content) if standard_only else content
    if standard_only:
        raise StepNcPlanError("옛 형식(v1)에서는 표준 부분만 떼어 낼 수 없습니다.")
    try:
        root = plan_from_steps(steps, part, workplan.program_code, specs)
    except ValueError as e:                                  # XML 에 적을 수 없는 글자
        raise StepNcPlanError(f"Workplan {workplan_id} 의 값을 XML 로 적을 수 없습니다: {e}") from e
    problems = _schema_problems(root)
    if problems:
        raise StepNcPlanError(f"Workplan {workplan_id} 을 공정계획 규격으로 적을 수 없습니다.", _shortened(problems))
    etree.indent(root, space="  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + etree.tostring(root, encoding="UTF-8") + b"\n"


def plan_file_name(raw_path, program_code):
    """공정계획 원문의 파일 이름. 원래 이름을 모르면 프로그램 이름으로 짓는다."""
    return os.path.basename((raw_path or "").replace("\\", "/")) or _safe_name(program_code) + ".xml"


def _safe_name(text_):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text_ or "").strip(" .") or "plan"


@dataclass
class ExportedPlan:
    """내려받을 공정계획 XML 하나."""
    file_name: str
    plan_source: str                       # STEPNC_XML(원문 그대로) / NC(NC 에서 만든 것)
    content: bytes


def export_file(db, workplan_id, fmt="v2", standard_only=False) -> ExportedPlan:
    """Workplan 의 공정계획 XML 을 파일 이름과 함께 준다. 내보낼 수 없으면 StepNcPlanError.

    계획은 원래 파일 이름을 쓰고, NC 로 만든 것은 이름에 _generated_from_NC 를 붙여 사람이 만든 계획과 섞이지 않게 한다.
    mdb 확장을 뺀 것은 원문과 다른 파일이라 이름에 _standard 를, 옛 형식은 _v1 을 붙인다.
    """
    content = export_workplan_to_stepnc_xml(db, workplan_id, fmt, standard_only)
    mark = "_standard" if standard_only else ""
    program, source, raw_path = (
        db.query(Workplan.program_code, Workplan.plan_source, WorkplanFileArchive.stepnc_xml_raw_path)
        .outerjoin(WorkplanFileArchive, WorkplanFileArchive.workplan_id == Workplan.workplan_id)
        .filter(Workplan.workplan_id == workplan_id).one())
    if source == PLAN_SOURCE_STEPNC:
        stem, extension = os.path.splitext(plan_file_name(raw_path, program))
        return ExportedPlan(f"{stem}{mark}{extension}", source, content)
    mark = "_v1" if fmt == "v1" else mark
    return ExportedPlan(f"{_safe_name(re.sub(r'(?i)[.]nc$', '', program or ''))}_generated_from_NC{mark}.xml", source, content)
