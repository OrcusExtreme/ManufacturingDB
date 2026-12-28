"""공구 ↔ ISO 14649-111 표준 XML (v2).

DB 에 저장하는 형식(tool.spec_xml)은 v1 공구 태그 그대로다. 여기서는 그 태그와 표준 엔티티를 서로 바꾼다.

  conformance          공구 하나가 표준을 채우는지. 못 채우면 빠진 값의 목록
  write_tool           Writer 에 공구 하나를 적는다. 표준에 자리가 있는 값은 표준 쪽에, 나머지는 mdb:tool 에
  export_catalog       공구 목록 → 표준 XML 파일
  read_tools           표준 XML 파일 → v1 공구 태그 목록 (검사와 DB 값은 그 뒤 tool_xml 이 v1 과 똑같이 만든다)
  blank_template       공구 종류 하나의 빈 템플릿. docs/schemas/templates 의 파일은 이것으로 만든다:
                       python backend/tool_xml_v2.py --write  (--check 는 지금 파일과 같은지만 본다)

지키는 것
  · 표준이 꼭 요구하는 값이 하나라도 없는 공구는 표준 쪽에 적지 않는다. 지어낸 값으로 채우지 않는다. 그런 공구는
    mdb:tool 에 모든 값과 빠진 속성 이름을 적으므로, 내려받아 다시 올려도 잃는 값이 없다.
  · 같은 값을 표준 쪽과 mdb 양쪽에 적지 않는다.
  · 표준에 없는 공구(선반 공구 · 기준 공구 · 인서트 단품)와 홀더에 끼우지 않은 재고는 mdb 에만 있다.
"""
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from lxml import etree

from iso14649_schema import binding_name, dictionary
from stepnc_binding import MDB_NS, Document, New, Ref, StandardXmlError, Writer, new, read_document
from tool_codes import canonical_tool_code
from tool_inserter import _DECIMAL_COLUMNS, TOOL_COLUMNS, TOUCH_PROBE_CLASS

# v1 공구 태그 가운데 ISO 14649-111 의 엔티티인 것. 이름이 같다
CUTTING_TAGS = frozenset((
    "endmill", "ballnose_endmill", "bullnose_endmill", "profiled_end_mill", "facemill", "shouldermill", "side_mill",
    "t_slot_mill", "dovetail_mill", "thread_mill", "twist_drill", "tapered_drill", "spade_drill", "spotdrill",
    "step_drill", "counterbore", "countersink", "reaming_cutting_tool", "tapered_reamer", "combined_drill_and_reamer",
    "rotating_boring_cutting_tool", "tapping_cutting_tool", "combined_drill_and_tap"))
PROBE_TAG = TOUCH_PROBE_CLASS.lower()                   # ISO 14649-10 의 touch_probe. 절삭 공구가 아니라 its_id 만 있다
STANDARD_TAGS = CUTTING_TAGS | {PROBE_TAG}
_MAIN_SCHEMA = "milling_machine_tool_schema"

# 표준 속성 ← tool 테이블의 열
COLUMN_OF = {
    "overall_assembly_length": "gauge_length", "effective_cutting_diameter": "cutter_diameter",
    "maximum_depth_of_cut": "cutting_edge_length", "hand_of_cut": "hand_of_cut", "coolant_through_tool": "coolant_through",
    "number_of_effective_teeth": "number_of_teeth", "edge_radius": "corner_radius", "point_angle": "point_angle",
    "tool_cutting_edge_angle": "approach_angle", "maximum_usable_length": "usable_length"}
# 표준 속성인데 열이 없는 것. v1 태그의 <standard_attributes> 에 같은 이름으로 둔다
OWN_NAMES = ("tool_functional_length", "tool_cutting_edge_angle", "minimum_cutting_diameter", "taper_angle", "diameters",
             "step_length", "cutting_width", "included_angle", "cutter_width", "thread_form_type", "thread_size",
             "thread_pitch", "taper_thread_count", "taper_length", "drill_length", "retract_movement_forbidden",
             "expected_tool_life")
_ON_CUTTING_EDGE = ("tool_functional_length", "expected_tool_life")     # cutting_component 의 속성
LABELS = {
    "overall_assembly_length": "게이지 길이", "effective_cutting_diameter": "직경", "maximum_depth_of_cut": "날장",
    "point_angle": "선단각", "tool_cutting_edge_angle": "진입각", "maximum_usable_length": "유효 길이",
    "edge_radius": "코너 R", "tool_functional_length": "날끝까지 길이", "minimum_cutting_diameter": "최소 절삭 직경",
    "taper_angle": "테이퍼 각", "diameters": "단별 직경", "step_length": "단별 길이", "cutting_width": "절삭 폭",
    "included_angle": "더브테일 각", "cutter_width": "커터 폭", "thread_form_type": "나사 종류", "thread_size": "나사 호칭",
    "thread_pitch": "나사 피치", "taper_thread_count": "챔퍼 산 수", "taper_length": "챔퍼 길이", "drill_length": "드릴부 길이",
    "retract_movement_forbidden": "후퇴 금지 여부", "expected_tool_life": "예상 수명"}
# 날 끝에서 90도로 만나는 것이 정의인 엔드밀. 진입각을 따로 적지 않으면 90도로 적고 mdb 에 가정이라고 남긴다
_SQUARE_ENDMILLS = ("endmill", "ballnose_endmill", "bullnose_endmill")
_SQUARE_ANGLE = 90.0
# 옆면이나 중간에 날이 있어 '공구 끝 = 날끝' 이 아닌 커터. 날끝까지 길이를 게이지 길이로 대신하지 않는다
_EDGE_IS_NOT_AT_END = ("side_mill", "thread_mill")

COMPLETE, MISSING, STOCK, NOT_STANDARD = "complete", "missing", "stock", "not_standard"


@dataclass(frozen=True)
class Conformance:
    """공구 하나가 표준(ISO 14649-111)의 필수 값을 채우는지."""
    status: str                       # complete · missing(값이 모자람) · stock(미장착 재고) · not_standard(표준에 없는 공구)
    entity: str | None = None
    missing: tuple = ()               # 빠진 표준 속성 이름
    broken: tuple = ()                # 값은 있는데 표준의 규칙에 어긋나는 까닭

    @property
    def reasons(self) -> list[str]:
        """사람이 읽을 까닭. ['게이지 길이', '선단각', ...]"""
        return [LABELS.get(name, name) for name in self.missing] + list(self.broken)

    @property
    def told(self) -> str:
        """판정을 한 줄로."""
        return {COMPLETE: "표준의 필수 값을 모두 갖춤", STOCK: "미장착 재고라 표준 공구로 적지 않음",
                NOT_STANDARD: "ISO 14649-111 에 없는 종류"}.get(self.status) or "빠진 값 — " + ", ".join(self.reasons)


def standard_attribute_names(tag: str) -> tuple:
    """그 공구 종류에 적을 수 있는, 열이 없는 표준 속성."""
    if tag not in CUTTING_TAGS:
        return ()
    names = dictionary().attributes(tag).keys() | set(_ON_CUTTING_EDGE)
    # 진입각 열이 있는 종류는 그 열에 적는다 (v1 의 엔드밀 태그에는 그 열이 없다)
    return tuple(n for n in OWN_NAMES if n in names and (n != "tool_cutting_edge_angle" or tag in _SQUARE_ENDMILLS))


def required_attribute_names(tag: str) -> tuple:
    """그중 표준이 꼭 요구하는 것."""
    if tag not in CUTTING_TAGS:
        return ()
    needed = {n for n, a in dictionary().attributes(tag).items() if not a.optional}
    if tag in _SQUARE_ENDMILLS:
        needed.discard("tool_cutting_edge_angle")
    if tag in _EDGE_IS_NOT_AT_END:
        needed.add("tool_functional_length")
    return tuple(n for n in standard_attribute_names(tag) if n in needed)


def required_columns(tag: str) -> tuple:
    """표준이 꼭 요구하는 값 가운데 tool 테이블에 열이 있는 것 (열 이름, 표준의 순서)."""
    if tag not in CUTTING_TAGS:
        return ()
    needed = [n for n, a in dictionary().attributes(tag).items() if not a.optional or (tag == "bullnose_endmill" and n == "edge_radius")]
    return tuple(COLUMN_OF[n] for n in needed if n in COLUMN_OF and not (n == "tool_cutting_edge_angle" and tag in _SQUARE_ENDMILLS))


def attribute_kind(name: str) -> str:
    """열이 없는 표준 속성을 어떤 입력란에 적는지: bool · int · number · text(문구, 또는 띄어 적은 숫자 여러 개)."""
    owners = ("cutting_component", *sorted(CUTTING_TAGS))
    a = next(found for owner in owners if (found := dictionary().attributes(owner).get(name)))
    base = dictionary().resolve(a.type)[1]
    if a.aggregate or base not in ("BOOLEAN", "INTEGER", "REAL", "NUMBER"):
        return "text"
    return {"BOOLEAN": "bool", "INTEGER": "int"}.get(base, "number")


# ───────────────────────── v1 태그 → 표준 값 ─────────────────────────
def _own_values(tool) -> dict:
    """<standard_attributes> 의 값 {이름: 글자}."""
    box = tool.find("standard_attributes")
    return {} if box is None else {leaf.tag: (leaf.xpath("string()") or "").strip() for leaf in box.iterchildren(etree.Element)}


def _to_value(attribute, word):
    kind = dictionary().resolve(attribute.type)
    if kind[0] == "enum":
        return word.lower()
    if attribute.aggregate:
        return [float(w) for w in word.split()]
    if kind[1] == "BOOLEAN":
        return word.lower() in ("true", "1")
    if kind[1] == "INTEGER":
        return int(word)
    return float(word) if kind[1] in ("REAL", "NUMBER") else word


def _standard_values(tool, cells) -> tuple[dict, dict]:
    """공구 태그의 값을 표준 속성으로. ({속성: 값}, 날(cutting_component)의 {속성: 값}). 모르는 것은 빠진다."""
    own, attributes = _own_values(tool), dictionary().attributes(tool.tag)
    edge_attributes = dictionary().attributes("cutting_component")
    values = {}
    for name, a in attributes.items():
        word = own.get(name) or cells.get(COLUMN_OF.get(name, ""), "")
        if word:
            values[name] = _to_value(a, word)
    edge = {name: _to_value(edge_attributes[name], own[name]) for name in _ON_CUTTING_EDGE if own.get(name)}
    if "tool_functional_length" not in edge and tool.tag not in _EDGE_IS_NOT_AT_END and "overall_assembly_length" in values:
        edge["tool_functional_length"] = values["overall_assembly_length"]
    if cells.get("tool_material"):
        edge["its_material"] = new("material", standard_identifier="", material_identifier=cells["tool_material"], material_property=())
    if tool.tag in _SQUARE_ENDMILLS:
        values.setdefault("tool_cutting_edge_angle", _SQUARE_ANGLE)
    return values, edge


def _broken_rules(tag, values) -> list[str]:
    diameter, radius = values.get("effective_cutting_diameter"), values.get("edge_radius")
    if tag == "ballnose_endmill" and None not in (diameter, radius) and abs(radius - diameter / 2) > 1e-9:
        return [f"볼 엔드밀의 코너 R({radius:g})이 직경의 절반이 아님"]
    if tag == "bullnose_endmill" and radius is not None and diameter is not None and radius >= diameter / 2:
        return [f"불노즈 엔드밀의 코너 R({radius:g})이 직경의 절반보다 작지 않음"]
    return []


def _judge(tool, cells) -> tuple[Conformance, dict, dict]:
    if tool.tag not in STANDARD_TAGS:
        return Conformance(NOT_STANDARD), {}, {}
    if not cells.get("tool_code"):
        return Conformance(STOCK, tool.tag), {}, {}
    if tool.tag == PROBE_TAG:
        return Conformance(COMPLETE, tool.tag), {}, {}
    values, edge = _standard_values(tool, cells)
    missing = [n for n, a in dictionary().attributes(tool.tag).items()
               if not a.optional and n not in values and n not in ("its_id", "its_cutting_edges")]
    if "tool_functional_length" not in edge and (tool.tag in _EDGE_IS_NOT_AT_END or "overall_assembly_length" not in missing):
        missing.append("tool_functional_length")
    if tool.tag == "bullnose_endmill" and "edge_radius" not in values:
        missing.append("edge_radius")
    broken = _broken_rules(tool.tag, values)
    status = MISSING if missing or broken else COMPLETE
    return Conformance(status, tool.tag, tuple(missing), tuple(broken)), values, edge


def conformance(tool) -> Conformance:
    """v1 공구 태그 하나를 표준으로 적을 수 있는지."""
    from tool_xml import read_tool_cells
    return _judge(tool, read_tool_cells(tool))[0]


# ───────────────────────── 적기 ─────────────────────────
def _renamed(node, namespace, parent=None):
    """확장 영역을 이름공간만 바꿔 옮긴다. '' 이면 이름공간을 뗀다.

    요소를 새로 만든다. 베끼면 쓰지 않는 이름공간 선언과 들여쓰기가 따라와, 내용이 같은 공구의 spec_xml 글자가 달라진다.
    """
    local = etree.QName(node).localname
    tag = f"{{{namespace}}}{local}" if namespace else local
    made = etree.Element(tag, dict(node.attrib)) if parent is None else etree.SubElement(parent, tag, dict(node.attrib))
    made.sourceline = node.sourceline
    children = list(node.iterchildren(etree.Element))
    text = node.xpath("string(text()[1])") if children else "".join(node.xpath("text()"))
    made.text = text if text.strip() else None
    for child in children:
        _renamed(child, namespace, made)
    return made


def write_tool(writer: Writer, tool, tool_id: str) -> tuple[Ref | None, Conformance]:
    """v1 공구 태그 하나를 적는다. (표준 쪽에 적은 공구를 가리키는 Ref 또는 None, 판정)

    표준을 채우지 못하면 표준 쪽에는 적지 않고 mdb:tool 에 모든 값을 적는다.
    """
    from tool_xml import EXTENSION_TAGS, read_tool_cells
    cells = read_tool_cells(tool)
    verdict, values, edge = _judge(tool, cells)
    written = verdict.status == COMPLETE
    used, ref = set(), None
    if written:
        ref = Ref(tool.tag, tool_id)
        used = {"tool_code"}
        if tool.tag == PROBE_TAG:
            writer.add(tool.tag, tool_id, its_id=cells["tool_code"])
        else:
            writer.add(tool.tag, tool_id, its_id=cells["tool_code"], its_cutting_edges=[New("cutting_component", edge)], **values)
            used |= {COLUMN_OF[n] for n in values if n in COLUMN_OF} | {"tool_material"}
    node = writer.extra("tool", ref=tool_id if written else None, tool_class=tool.tag.upper(), domain=tool.get("domain"))
    for column in TOOL_COLUMNS:
        if column == "iso14649_class" or column in used or not cells.get(column):
            continue
        writer.extra(column, node, cells[column])
    for name in EXTENSION_TAGS:
        box = tool.find(name)
        if box is None or box.find("*") is None:
            continue
        box = _renamed(box, MDB_NS)
        if written and name == "standard_attributes":       # 표준 쪽에 이미 적었다
            continue
        node.append(box)
    if written and tool.tag in _SQUARE_ENDMILLS and "tool_cutting_edge_angle" not in _own_values(tool):
        writer.extra("assumed", node, "엔드밀의 날끝은 축과 직각이다. 공구 마스터에 적힌 값이 아니다", attribute="tool_cutting_edge_angle")
    for name in verdict.missing:
        writer.extra("missing", node, LABELS.get(name, name), attribute=name)
    for why in verdict.broken:
        writer.extra("missing", node, why, attribute="edge_radius")
    return ref, verdict


def _file(tools, name, kind) -> bytes:
    writer = Writer(name, kind, _MAIN_SCHEMA)
    used = set()
    for order, tool in enumerate(tools, start=1):
        code = canonical_tool_code(tool.findtext("identification/tool_code"))
        tool_id = code if code and code not in used else f"TOOL{order}"
        used.add(tool_id)
        write_tool(writer, tool, tool_id)
    return writer.finish()


def export_catalog(tools) -> bytes:
    """v1 공구 태그 목록 → 표준 공구 파일."""
    return _file(tools, "공구 마스터", "tool_catalog")


def export_tool(tool) -> bytes:
    return _file([tool], tool.findtext("identification/tool_code") or tool.findtext("identification/model_code") or tool.tag, "tool")


# ───────────────────────── 빈 템플릿 ─────────────────────────
_UNITS = {"length_measure": "mm", "plane_angle_measure": "도", "time_measure": "초"}
_COLUMN_NOTES = {
    "tool_code": "T번호", "manufacturer": "제조사", "model_code": "형번", "hand_of_cut": "절삭 방향: RIGHT · LEFT · NEUTRAL",
    "cutter_diameter": "직경 (mm)", "shank_diameter": "생크 지름 (mm)", "cutting_edge_length": "날장 (mm)", "overall_length": "전장 (mm)",
    "usable_length": "유효 길이 (mm)", "corner_radius": "코너 R (mm)", "point_angle": "선단각 (도)", "approach_angle": "진입각 (도)",
    "helix_angle": "비틀림각 (도)", "number_of_teeth": "날 수", "tool_material": "재질", "coating_type": "코팅",
    "coolant_through": "내부 급유: true · false", "stock_count": "재고", "gauge_length": "게이지 길이 (mm)", "memo": "비고"}
_NEEDED_WHEN_MOUNTED = ("cutter_diameter", "number_of_teeth")


def _slot(parent, tag, text, note):
    """값이 들어갈 자리 하나와 그 설명."""
    leaf = etree.SubElement(parent, tag)
    leaf.text = text or ""
    parent.append(etree.Comment(f" {note} "))
    return leaf


def _standard_slots(writer, tag, defaults):
    """표준 쪽의 자리. 채운 tool 테이블의 열 이름들을 돌려준다."""
    d = dictionary()
    node = etree.SubElement(writer.uos, d.tag(tag), id="TOOL1")
    _slot(node, binding_name("its_id"), "", "필수: T번호 (예: T06). 미장착 재고면 비워 두세요")
    if tag == PROBE_TAG:
        return {"tool_code"}
    edge = etree.SubElement(etree.SubElement(node, binding_name("its_cutting_edges")), d.tag("cutting_component"))
    _slot(edge, binding_name("tool_functional_length"), "", "필수: 게이지면에서 날끝까지 길이 (mm). 보통 게이지 길이와 같습니다")
    material = etree.SubElement(etree.SubElement(edge, binding_name("its_material")), d.tag("material"))
    _slot(material, binding_name("standard_identifier"), "", "재질의 규격 이름. 비워 두어도 됩니다")
    _slot(material, binding_name("material_identifier"), "", "재질. 비워 두어도 됩니다")
    etree.SubElement(material, binding_name("material_property"))
    _slot(edge, binding_name("expected_tool_life"), "", "예상 수명 (초)")
    for name, a in d.attributes(tag).items():
        if name in ("its_id", "its_cutting_edges"):
            continue
        kind = d.resolve(a.type)
        what = LABELS.get(name) or {"hand_of_cut": "절삭 방향", "coolant_through_tool": "내부 급유", "number_of_effective_teeth": "날 수"}.get(name, name)
        unit = f" ({_UNITS[a.type]}{', 단마다 띄어 적습니다' if a.aggregate else ''})" if a.type in _UNITS else ""
        choices = ": " + " · ".join(kind[1]) if kind[0] == "enum" else ": true · false" if kind[1] == "BOOLEAN" else ""
        needed = "필수: " if not a.optional or (tag == "bullnose_endmill" and name == "edge_radius") else \
            "장착 시 필수: " if name == "number_of_effective_teeth" else ""
        default = defaults.get(COLUMN_OF.get(name, ""), "")
        if name == "tool_cutting_edge_angle" and tag in _SQUARE_ENDMILLS:
            default = f"{_SQUARE_ANGLE:g}"
        _slot(node, binding_name(name), default.lower() if name == "hand_of_cut" else default, needed + what + unit + choices)
    return {"tool_code", "tool_material"} | {COLUMN_OF[n] for n in d.attributes(tag) if n in COLUMN_OF}


def blank_template(tag) -> bytes:
    """공구 종류 하나의 빈 템플릿. 표준에 있는 값은 표준 쪽에, 나머지는 mdb:tool 에 자리가 있다."""
    from tool_xml import template_cells
    defaults, standard = dict(template_cells(tag)), tag in STANDARD_TAGS
    writer = Writer(f"{tag} template", "tool", _MAIN_SCHEMA)
    writer.uos.append(etree.Comment(" 모르는 값은 태그째 지우세요. '필수' 를 하나라도 지우면 공구 마스터에는 들어가지만 표준 공구로 내보낼 수 없습니다 " if standard else
                                    " ISO 14649-111 에 없는 종류라 표준 쪽에는 적을 것이 없습니다. 아래 mdb:tool 에 적으세요 "))
    used = _standard_slots(writer, tag, defaults) if standard else set()
    mounted = "tool_code" in defaults
    node = writer.extra("tool", ref="TOOL1" if standard else None, tool_class=tag.upper(), domain="MILLING" if standard else _domain(tag))
    node.append(etree.Comment(" 모르는 값은 태그째 지우세요 " + ("(미장착 재고면 tool_code 도 지웁니다) " if mounted and not standard else "")))
    for column, default in defaults.items():
        if column not in used:
            _slot(node, f"{{{MDB_NS}}}{column}", default, ("장착 시 필수: " if mounted and column in _NEEDED_WHEN_MOUNTED else "") + _COLUMN_NOTES[column])
    return re.sub(rb">\n +<!--", b">   <!--", writer.to_bytes())


def _domain(tag):
    from tool_xml import export_blank_template_xml
    return etree.fromstring(export_blank_template_xml(tag, "v1")).get("domain")


# ───────────────────────── 읽기 ─────────────────────────
@dataclass
class ReadTools:
    kind: str | None = None                              # mdb:extension 의 kind. 우리가 만든 파일만 안다 (tool_catalog · tool)
    tools: list = field(default_factory=list)            # v1 공구 태그. sourceline 은 올린 파일의 줄이다
    warnings: list = field(default_factory=list)


def _decimal_text(value: float) -> str:
    return format(Decimal(repr(value)).normalize(), "f") if value else "0"


def _word(attribute, value) -> str:
    """표준 값 → v1 태그에 적을 글자."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return " ".join(_decimal_text(v) for v in value)
    if isinstance(value, float):
        return _decimal_text(value)
    return value.upper() if attribute.name == "hand_of_cut" else str(value)


def _fit_column(column, word):
    """열의 소수 자릿수에 맞춘 글자. 표준 파일의 숫자는 자릿수에 제한이 없다."""
    limit = _DECIMAL_COLUMNS.get(column)
    try:
        value = Decimal(word) if limit else None
    except InvalidOperation:
        value = None
    if value is None:
        return word
    rounded = value.quantize(Decimal(1).scaleb(-limit[1]))
    return word if rounded == value else format(rounded.normalize(), "f")


class _V1Tool:
    """표준에서 읽은 값으로 v1 공구 태그를 조립한다."""

    def __init__(self, tag, domain, line):
        from tool_xml import SCHEMA_VERSION, _GROUP_OF, _GROUPS, class_columns
        self.group_of, self.groups = _GROUP_OF, {name: attributes for name, attributes, _columns in _GROUPS}
        self.columns = class_columns(tag)
        self.node = etree.Element(tag, schema_version=SCHEMA_VERSION, domain=domain)
        self.line = self.node.sourceline = line

    def box(self, name, attributes=None):
        found = self.node.find(name)
        if found is None:
            found = etree.SubElement(self.node, name, attributes or {})
            found.sourceline = self.line
        return found

    def cell(self, column, word, line):
        group = self.group_of[column]
        leaf = etree.SubElement(self.box(group, self.groups[group]), column)
        leaf.text, leaf.sourceline = word, line

    def own(self, name, word, line):
        leaf = etree.SubElement(self.box("standard_attributes"), name)
        leaf.text, leaf.sourceline = word, line

    def finish(self):
        """묶음의 순서를 v1 의 순서로."""
        from tool_xml import _WRITING_ORDER
        self.node[:] = sorted(self.node, key=lambda box: _WRITING_ORDER.index(box.tag))
        return self.node


def tool_to_v1(doc: Document, node, extra=None, warnings=None):
    """표준 공구 하나(+ 그것을 가리키는 mdb:tool) → v1 공구 태그. 표준 파일은 검사를 통과한 것이어야 한다."""
    warnings = [] if warnings is None else warnings
    entity = doc.entity(node)
    tool = _V1Tool(entity, (extra.get("domain") if extra is not None else None) or "MILLING", node.sourceline)
    if entity not in STANDARD_TAGS:
        raise StandardXmlError(f"{doc.where(node)}: 이 시스템이 다루는 공구 종류가 아닙니다.")
    its_id = (doc.value(node, "its_id") or "").strip()
    code = canonical_tool_code(its_id)
    if code:
        tool.cell("tool_code", code, node.sourceline)

    def put(column, attribute, value, line):
        word = _word(attribute, value)
        fitted = _fit_column(column, word)
        if fitted != word:
            warnings.append(f"{line}행 {attribute.name} {word} 을(를) {column} 의 자릿수에 맞춰 {fitted} (으)로 읽었습니다")
        tool.cell(column, fitted, line)

    if entity != PROBE_TAG:
        own_names = standard_attribute_names(entity)
        for name, a in dictionary().attributes(entity).items():
            box = doc.accessor(node, name)
            if box is None or name in ("its_id", "its_cutting_edges"):
                continue
            value, column = doc.value(node, name), COLUMN_OF.get(name)
            if value == "":
                warnings.append(f"{box.sourceline}행 {name}({LABELS.get(name, name)}) 이(가) 비어 있어 없는 값으로 읽었습니다")
            elif name == "tool_cutting_edge_angle" and entity in _SQUARE_ENDMILLS:
                if value != _SQUARE_ANGLE:
                    tool.own(name, _word(a, value), box.sourceline)
            elif column in tool.columns:
                put(column, a, value, box.sourceline)
            elif name in own_names:
                tool.own(name, _word(a, value), box.sourceline)
            else:
                warnings.append(f"{box.sourceline}행 {name} 은(는) 공구 마스터에 적을 칸이 없어 읽지 않았습니다")
        edges = doc.many(node, "its_cutting_edges")
        if len(edges) > 1:
            warnings.append(f"{doc.where(node)}: 절삭날(cutting_component)이 {len(edges)}개라 첫 번째만 읽었습니다")
        for edge in edges[:1]:
            attributes = dictionary().attributes("cutting_component")
            length, assembly = doc.value(edge, "tool_functional_length"), doc.value(node, "overall_assembly_length")
            if length is not None and (length != assembly or entity in _EDGE_IS_NOT_AT_END):
                tool.own("tool_functional_length", _word(attributes["tool_functional_length"], length), edge.sourceline)
            life = doc.value(edge, "expected_tool_life")
            if life is not None:
                tool.own("expected_tool_life", _word(attributes["expected_tool_life"], life), edge.sourceline)
            material = doc.one(edge, "its_material")
            if material is not None and doc.value(material, "material_identifier"):
                tool.cell("tool_material", doc.value(material, "material_identifier"), material.sourceline)
            if doc.one(edge, "its_technology") is not None:
                warnings.append(f"{doc.where(node)}: 공구에 적힌 절삭 조건(its_technology)은 공구 마스터에 적을 칸이 없어 읽지 않았습니다")
    if extra is not None:
        _read_extra(tool, extra)
    elif its_id and not code:
        tool.cell("model_code", its_id, node.sourceline)
    return tool.finish()


def _read_extra(tool: _V1Tool, extra):
    """mdb:tool 의 값을 v1 태그에 더한다. 표준 쪽에 이미 있는 값을 또 적었으면 StandardXmlError."""
    from tool_xml import EXTENSION_TAGS
    for item in extra.iterchildren(etree.Element):
        name = etree.QName(item).localname
        if name in EXTENSION_TAGS:
            tool.node.append(_renamed(item, ""))
        elif name in tool.group_of:
            word = (item.text or "").strip()
            already = tool.node.find(f"{tool.group_of[name]}/{name}")
            if already is not None:
                if already.text != word:
                    raise StandardXmlError("표준 값과 mdb 값이 어긋납니다.", [
                        f"{item.sourceline}행 mdb:{name} 은 '{word}' 인데 표준 쪽의 값은 '{already.text}' 입니다. mdb:{name} 을 지워 주세요"])
                continue
            tool.cell(name, word, item.sourceline)


def read_tools(content: bytes) -> ReadTools:
    """표준 공구 파일 → v1 공구 태그 목록. 표준에 맞지 않으면 StandardXmlError.

    꼭 있어야 하는 속성이 빠진 것은 거부하지 않고 알리기만 한다. 채우다 만 템플릿도 공구 마스터에는 넣을 수 있어야
    하기 때문이다. 그 공구는 내보낼 때 mdb 에만 적힌다.
    """
    doc = read_document(content, allow_missing=True)
    if doc.problems:
        raise StandardXmlError(f"{len(doc.problems)}곳이 표준 형식에 맞지 않습니다.", doc.problems)
    if doc.instances("project") or doc.instances("workplan"):
        raise StandardXmlError("공구 파일이 아니라 공정계획입니다. '공정계획' 화면에 올려 주세요.")
    found = ReadTools(None if doc.extension is None else doc.extension.get("kind"), warnings=list(doc.notes))
    for node, name in doc.missing:
        found.warnings.append(f"{doc.where(node)}: 표준의 필수 속성 {name}({LABELS.get(name, '필수')}) 이(가) 비어 있습니다")
    nodes = {n.get("id"): n for entity in ("milling_machine_cutting_tool", "touch_probe") for n in doc.instances(entity)}
    named = set()
    for extra in [] if doc.extension is None else doc.extension.iterfind(f"{{{MDB_NS}}}tool"):
        target = extra.get("ref")
        if target is not None:
            if target not in nodes or target in named:
                raise StandardXmlError("공구 확장 정보가 잘못되었습니다.", [
                    f"{extra.sourceline}행 mdb:tool 이 가리키는 {target} 은(는) " + ("앞의 mdb:tool 도 가리킵니다" if target in named else "공구가 아닙니다")])
            named.add(target)
            if doc.entity(nodes[target]).upper() != extra.get("tool_class", "").upper():
                raise StandardXmlError("표준 값과 mdb 값이 어긋납니다.", [
                    f"{extra.sourceline}행 mdb:tool 의 tool_class 는 {extra.get('tool_class')} 인데 {target} 은(는) {etree.QName(nodes[target]).localname} 입니다"])
            found.tools.append(tool_to_v1(doc, nodes[target], extra, found.warnings))
        else:
            from tool_xml import TAG_TO_TOOL_CLASS
            tag = re.sub(r"\s", "", extra.get("tool_class", "")).lower()
            if tag not in TAG_TO_TOOL_CLASS:
                raise StandardXmlError("모르는 공구 종류입니다.", [f"{extra.sourceline}행 tool_class='{extra.get('tool_class')}'"])
            tool = _V1Tool(tag, extra.get("domain") or "UNKNOWN", extra.sourceline)
            _read_extra(tool, extra)
            found.tools.append(tool.finish())
    for key, node in nodes.items():
        if key in named:
            continue
        tool = tool_to_v1(doc, node, None, found.warnings)
        found.tools.append(tool)
        code = tool.findtext("identification/tool_code")
        if code is None:
            found.warnings.append(f"{doc.where(node)}: its_id '{doc.value(node, 'its_id')}' 가 T번호가 아니라 형번으로 읽고 미장착으로 두었습니다")
            continue
        homeless = _homeless(tool)
        if homeless:
            raise StandardXmlError("표준 파일만으로는 장착 공구로 넣을 수 없는 공구가 있습니다.", [
                f"{doc.where(node)}: {homeless} 표준에는 이 종류의 공구에 적을 자리가 없습니다. mdb:extension 에 "
                f'<mdb:tool ref="{key}" tool_class="{tool.tag.upper()}"> 를 두고 값을 적어 주세요 (빈 템플릿에 자리가 있습니다)'])
    return found


def _homeless(tool) -> str | None:
    """장착 공구에 꼭 있어야 하는 칸(DB 의 규칙) 가운데 표준에 자리가 없어 비어 있는 것. '날 수(number_of_teeth)가 ...'"""
    if tool.tag == PROBE_TAG:                               # 프로브의 날 수 · 방향은 tool_xml 이 채운다. 지름만 없다
        return "프로브의 지름(cutter_diameter)이 필요한데" if tool.find("geometry/cutter_diameter") is None else None
    if tool.find("geometry/number_of_teeth") is None and "number_of_effective_teeth" not in dictionary().attributes(tool.tag):
        return "날 수(number_of_teeth)가 필요한데"
    return None


def _main(argv) -> int:
    """docs/schemas/templates 의 빈 템플릿을 만들거나(--write) 지금 것과 견준다(--check)."""
    import os
    from tool_xml import TAG_TO_TOOL_CLASS, TOOL_TEMPLATE_DIR
    if argv not in (["--write"], ["--check"]):
        print("사용법: python backend/tool_xml_v2.py --write | --check")
        return 2
    stale = []
    for tag in sorted(TAG_TO_TOOL_CLASS):
        path, content = os.path.join(TOOL_TEMPLATE_DIR, f"{tag}.xml"), blank_template(tag)
        if argv == ["--write"]:
            os.makedirs(TOOL_TEMPLATE_DIR, exist_ok=True)
            with open(path, "wb") as f:
                f.write(content)
        elif not os.path.exists(path) or open(path, "rb").read() != content:
            stale.append(tag)
    print(f"다시 만들어야 하는 템플릿: {', '.join(stale)}" if stale else f"템플릿 {len(TAG_TO_TOOL_CLASS)}개")
    return 1 if stale else 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
