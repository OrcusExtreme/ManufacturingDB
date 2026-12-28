"""공구(tool 테이블의 한 행) ↔ ISO 14649 공구 XML.

형식이 둘이다. 드나드는 파일은 국제 표준 형식(v2, ISO 14649-111 + ISO 10303-28)이고, DB 의 tool.spec_xml 과 Job 의
공구 스냅샷은 우리가 정한 v1 공구 태그다. 표준과 v1 을 서로 바꾸는 일은 tool_xml_v2 가 하고, 검사 · 해시 · DB 값은
모두 v1 태그로 한다. 그래서 어느 형식으로 들어와도 같은 공구는 같은 해시다. v1 파일도 계속 읽는다.

v1 규격은 docs/schemas/iso14649_tool_v1.xsd, 적는 규칙은 docs/iso14649_milling_xml_guideline.md 의 P1.3 · P1.4 다.

  적기   tool_dict_to_xml_element   한 행 → 공구 태그 하나 (tool.spec_xml)
         export_tool_catalog_xml    여러 행 → 표준 공구 파일 (fmt="v1" 이면 <tool_catalog>)
  읽기   parse_tool_catalog_xml     공구 파일 → 행 목록 (tool_inserter.parse_tool_master 가 부른다)
         parse_single_tool_xml      공구 하나짜리 XML(채운 템플릿) → 행 하나
         validate_tool_xml          같은 검사를 하고 결과만 알려 준다
         new_tool_row               공구 종류와 입력한 글자(대시보드 '공구 추가') → 행 하나

확장 영역(EXTENSION_TAGS: 인서트 · 홀더 · 추천 절삭조건 · 표준 전용 값)은 spec_xml 에만 있다. CSV 21개 열에는 적을 칸이 없으므로,
CSV · XLSX 로 공구 마스터를 바꿀 때 carry_over_extensions 가 기존 공구의 것을 새 행으로 옮긴다.

lxml 이 필요하다. tool_inserter 는 이 모듈을 쓰는 자리에서 늦게 불러온다 (이 모듈이 tool_inserter 를 불러온다).
"""
import copy
import os
import re
from decimal import Decimal
from functools import lru_cache

from lxml import etree

from tool_assignment import _match_key
from tool_inserter import (ALLOWED_CLASSES, TOOL_COLUMNS, ToolMasterError, _cell_out, _normalize_row, _tool_label,
                           is_python_literal, tool_domain_of)
from xml_safe import canonical_sha256, element_at, read_limited, read_xml, safe_xml_parser

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_XSD_PATH = os.path.join(PROJECT_ROOT, "docs", "schemas", "iso14649_tool_v1.xsd")
TOOL_TEMPLATE_DIR = os.path.join(PROJECT_ROOT, "docs", "schemas", "templates")             # 표준 형식(v2)
TOOL_TEMPLATE_V1_DIR = os.path.join(PROJECT_ROOT, "docs", "schemas", "templates_v1")
FORMATS = ("v2", "v1")
SCHEMA_VERSION = "1.0"
CATALOG_TAG = "tool_catalog"
CATALOG_STANDARD = "ISO-14649-111"
CATALOG_MAX_BYTES = 5 * 1024 * 1024
SINGLE_TOOL_HINT = "공구 하나를 더하려면 대시보드 '공구 마스터' 화면의 '공구 추가' 에 올리세요"

# DB 의 iso14649_class ↔ 공구 태그. 분류가 없는(NULL) 재고의 태그는 _unclassified_tag() 가 고른다.
TOOL_CLASS_TO_TAG = {cls: cls.lower() for cls in ALLOWED_CLASSES}
TAG_TO_TOOL_CLASS = {**{tag: cls for cls, tag in TOOL_CLASS_TO_TAG.items()},
                     "cutting_component": None, "unknown_tool": None}

# 날이 없는 공구: 장착 공구(tool_code 있음)인데 태그를 생략했을 때만 넣는 값. DB 의 CHECK 가 장착 공구의 날 수를
# 요구하기 때문이다. 태그가 있으면 그 값을 쓰고, 미장착이면 비워 둔다.
NON_CUTTING_DEFAULTS = {
    "TOUCH_PROBE": {"hand_of_cut": "NEUTRAL", "number_of_teeth": 0},
    "REFERENCE_TOOL": {"hand_of_cut": "NEUTRAL", "number_of_teeth": 0},
}

# 묶음 태그 · 속성 · 그 안의 칸 (tool 테이블의 열 이름과 같다). 적는 순서는 docs/schemas/examples 와 같다.
# 순서를 바꾸면 내용이 같은 공구의 spec_xml_sha256 이 달라진다.
_GROUPS = (
    ("identification", {}, ("tool_code", "manufacturer", "model_code", "hand_of_cut")),
    ("geometry", {"unit": "mm", "angle_unit": "deg"}, (
        "cutter_diameter", "shank_diameter", "cutting_edge_length", "overall_length", "usable_length",
        "corner_radius", "point_angle", "approach_angle", "helix_angle", "number_of_teeth")),
    ("technology", {}, ("tool_material", "coating_type", "coolant_through")),
    ("shopfloor", {}, ("stock_count", "gauge_length", "memo")),
)
_GROUP_OF = {column: group for group, _attributes, columns in _GROUPS for column in columns}
# XML 에만 있는 확장 영역과, 묶음 · 확장 영역을 적는 순서
EXTENSION_TAGS = ("cutting_components", "assembly", "recommended_cutting_data", "standard_attributes")
_WRITING_ORDER = ("identification", "geometry", "technology", "cutting_components", "shopfloor", "assembly",
                  "recommended_cutting_data", "standard_attributes")
# <cutting_component>(바디 없이 따로 보관하는 인서트)에 적을 수 없는 치수
_NOT_IN_CUTTING_COMPONENT = ("cutter_diameter", "shank_diameter", "overall_length", "usable_length", "point_angle",
                             "helix_angle", "number_of_teeth")
# 볼 엔드밀의 코너 R 이 직경의 절반에서 이만큼(mm) 넘게 벗어나면 잘못 적은 값으로 보고 알린다
_BALL_RADIUS_TOLERANCE = Decimal("0.05")


@lru_cache(maxsize=1)
def tool_schema():
    """공구 XSD (한 번만 읽는다)."""
    return etree.XMLSchema(etree.parse(TOOL_XSD_PATH, safe_xml_parser()))


def _is_unclassified(tool):
    """분류가 없는 재고의 태그(<cutting_component> · <unknown_tool>)인지."""
    return tool is not None and TAG_TO_TOOL_CLASS.get(tool.tag, "") is None


# ---------------------------------------------------------------------------
# 적기
# ---------------------------------------------------------------------------
def _unclassified_tag(row, previous):
    """iso14649_class 가 NULL 인 재고의 태그 (P1.4). 메모나 형번의 문구로 추측하지 않는다.

    <cutting_component> 에 적을 수 없는 치수가 하나라도 있으면 모든 치수를 받는 <unknown_tool> 이다. 그렇지 않으면
    전에 적힌 태그(previous)를 따르고, 그것도 없으면 날 길이가 있는지로 정한다. 어느 쪽을 골라도 값은 잃지 않는다.
    """
    if any(row.get(column) is not None for column in _NOT_IN_CUTTING_COMPONENT):
        return "unknown_tool"
    if _is_unclassified(previous):
        return previous.tag
    return "unknown_tool" if row.get("cutting_edge_length") is None else "cutting_component"


def _cell_xml(column, value):
    """칸 값 → 태그 안의 글자. 적을 값이 없으면 "". 숫자 표기는 CSV 와 같다 (12.000 → 12)."""
    if column == "coolant_through" and value is not None:
        return "true" if value else "false"
    return _cell_out(value).strip()


def _forbidden_character(value):
    """XML 1.0 에 적을 수 없는 첫 글자를 'U+000B' 꼴로. 워드 · 엑셀에서 붙여 넣은 세로 탭이 흔하다."""
    for char in value:
        code = ord(char)
        if (code < 0x20 and char not in "\t\n\r") or 0xD800 <= code <= 0xDFFF or code in (0xFFFE, 0xFFFF):
            return f"U+{code:04X}"
    return "제어 문자"


def _schema_problem(error, tool):
    """XSD 오류 한 건을 칸 이름이 있는 문장으로. 값이 틀린 까닭은 CSV 검사와 같은 문장을 쓴다."""
    element = element_at(tool, "/".join([".", *error.path.split("/")[2:]]))
    if element is None:
        return error.message
    name = etree.QName(element).localname
    if etree.QName(element).namespace:
        return f"{name}: 이름공간(xmlns)이 붙은 태그는 받지 않습니다. 접두어와 xmlns 를 빼고 적으세요"
    raw = error.message.split(": ", 1)[-1]              # 앞의 "Element 'xxx': " 는 칸 이름과 겹친다
    attribute = re.search(r", attribute '([^']+)'", error.message.split(": ", 1)[0])
    if attribute:
        return f"<{name}> 의 {attribute[1]} 속성: {raw}"
    if error.type_name == "SCHEMAV_ELEMENT_CONTENT":    # "This element is not expected" 를 풀어 쓴다 (P1.3-6)
        if re.search(r"\[(?!1\])\d+\]$", error.path):
            return f"{name}: 같은 태그를 두 번 적었습니다"
        group = element.getparent().tag if element is not tool else None
        if name in EXTENSION_TAGS or _GROUP_OF.get(name) == group:
            return f"{name}: <{tool.tag}> 에는 없는 칸인데 값이 있습니다"
        return f"{name}: <{group}> 안에 적을 수 없는 태그입니다"
    if len(element) == 0 and name in TOOL_COLUMNS:
        text = (element.text or "").strip()
        if text == "":
            return f"{name}: 빈 태그입니다. 모르는 값이면 태그를 지우세요"
        why = next((why for column, why in _normalize_row({name: text})[1] if column == name), None)
        if why:
            return f"{name}: {why}"
    return f"{name}: {raw}"


def _extensions(tool):
    """공구 태그에서 확장 영역을 꺼낸다. {태그: 사본}. 내용이 없는 빈 묶음은 없는 것과 같다."""
    found = {}
    for name in EXTENSION_TAGS:
        node = tool.find(name) if tool is not None else None
        if node is not None and node.find("*") is not None:
            found[name] = copy.deepcopy(node)
            found[name].tail = None
    return found


def _stored_tool(spec_xml):
    """저장된 spec_xml → 공구 태그. 비었거나 읽을 수 없으면 None (손으로 고치다 깨진 값)."""
    if not spec_xml:
        return None
    try:
        tool = read_xml(spec_xml, remove_blank_text=True)
    except (etree.XMLSyntaxError, ValueError):
        return None
    return tool if tool.tag in TAG_TO_TOOL_CLASS else None


def tool_dict_to_xml_element(row, extensions_from=None):
    """공구 한 행(열 이름 → 값)을 클래스별 태그 요소로 만든다. 규격(XSD)에 맞지 않으면 ToolMasterError.

    값이 없는 칸과 빈 묶음은 태그를 만들지 않는다. 그래야 내용이 같은 공구의 해시가 하나로 모인다.
    그 공구 종류에 없는 칸(예: 드릴의 코너 R)에 값이 있으면 빼고 적는 대신 거부한다. 빼면 XML 로 내보냈다
    다시 들일 때 그 값이 사라진다.

    extensions_from 은 같은 공구의 기존 XML(spec_xml 글자, 또는 이미 읽은 태그)이다. 확장 영역을 그대로 옮기고,
    분류가 없는 재고면 태그 이름도 따른다.
    """
    previous = _stored_tool(extensions_from) if isinstance(extensions_from, str) else extensions_from
    cls = row.get("iso14649_class")
    if cls is not None and cls not in TOOL_CLASS_TO_TAG:
        raise ToolMasterError("ISO 14649 XML 로 적을 수 없는 공구입니다.",
                              [f"iso14649_class: 정해 둔 분류명이 아닙니다 ('{cls}')"])
    tag = TOOL_CLASS_TO_TAG[cls] if cls is not None else _unclassified_tag(row, previous)

    boxes, problems = _extensions(previous), []
    for group, attributes, columns in _GROUPS:
        box = etree.Element(group, attributes)
        for column in columns:
            value = _cell_xml(column, row.get(column))
            if value == "":
                continue
            try:
                etree.SubElement(box, column).text = value
            except ValueError:
                problems.append(f"{column}: XML 에 적을 수 없는 글자({_forbidden_character(value)})가 있습니다")
        if len(box):
            boxes[group] = box
    tool = etree.Element(tag, schema_version=SCHEMA_VERSION, domain=tool_domain_of(cls, row.get("tool_domain")))
    tool.extend(boxes[name] for name in _WRITING_ORDER if name in boxes)
    if not problems:
        schema = tool_schema()
        if not schema.validate(tool):
            problems = [_schema_problem(error, tool) for error in schema.error_log]
    if problems:
        raise ToolMasterError("ISO 14649 XML 로 적을 수 없는 공구입니다.", problems)
    return tool


def spec_xml_columns(row, extensions_from=None):
    """공구 한 행의 spec_xml · spec_xml_version · spec_xml_sha256 값."""
    tool = tool_dict_to_xml_element(row, extensions_from)
    xml = etree.tostring(tool, encoding="unicode", pretty_print=True).rstrip("\n")
    return {"spec_xml": xml, "spec_xml_version": SCHEMA_VERSION, "spec_xml_sha256": canonical_sha256(xml)}


def _tool_element(row):
    """내보낼 공구 태그. 저장된 spec_xml 을 그대로 쓰고, 비었거나 읽을 수 없으면 제원으로 새로 적는다."""
    tool = _stored_tool(row.get("spec_xml"))
    return tool_dict_to_xml_element(row) if tool is None else tool


def _document(root):
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + etree.tostring(root, encoding="UTF-8", pretty_print=True)


def tool_conformance(row):
    """공구 한 행이 표준(ISO 14649-111)의 필수 값을 채우는지. tool_xml_v2.Conformance"""
    from tool_xml_v2 import conformance
    return conformance(_tool_element(row))


def _standard(write, tools, standard_only):
    """표준 형식으로 적는다. 적지 못하면 이 모듈의 오류로 바꾼다.

    standard_only 면 mdb 확장을 뺀다. 표준의 필수 값이 모자란 공구는 확장에만 있으므로 함께 빠진다. 남는 공구가 하나도
    없으면 빈 파일을 주지 않고 무엇이 모자란지 알린다.
    """
    from stepnc_binding import StandardXmlError, strip_extension
    from tool_xml_v2 import COMPLETE, conformance
    try:
        content = write(tools)
        if not standard_only:
            return content
        verdicts = [(tool, conformance(tool)) for tool in (tools if isinstance(tools, list) else [tools])]
        if not any(verdict.status == COMPLETE for _tool, verdict in verdicts):
            raise ToolMasterError("표준(ISO 14649-111)의 필수 값을 모두 갖춘 공구가 없어 표준 부분만 내보낼 수 없습니다.", [
                f"{tool.findtext('identification/tool_code') or tool.findtext('identification/model_code') or tool.tag}: {verdict.told}"
                for tool, verdict in verdicts])
        return strip_extension(content)
    except StandardXmlError as e:
        raise ToolMasterError(e.summary, e.problems) from e


def _v1_has_no_standard_part(standard_only):
    if standard_only:
        raise ToolMasterError("옛 형식(v1)에서는 표준 부분만 떼어 낼 수 없습니다.")


def export_tool_xml(row, fmt="v2", standard_only=False):
    """공구 하나의 XML(UTF-8 bytes). v1 이면 맨 바깥 태그가 공구 종류다 (<endmill> 등). standard_only 면 mdb 확장을 뺀다."""
    if fmt == "v1":
        _v1_has_no_standard_part(standard_only)
        return _document(_tool_element(row))
    from tool_xml_v2 import export_tool
    return _standard(export_tool, _tool_element(row), standard_only)


def export_tool_catalog_xml(rows, fmt="v2", standard_only=False):
    """공구 목록을 표준 XML(UTF-8 bytes)로. 저장된 spec_xml 을 쓰고, 없는 행만 제원으로 새로 적는다. v1 이면 <tool_catalog>.

    standard_only 면 mdb 확장을 뺀다. 표준의 필수 값이 모자란 공구와 미장착 재고는 확장에만 있어 함께 빠진다.
    """
    if fmt == "v1":
        _v1_has_no_standard_part(standard_only)
        catalog = etree.Element(CATALOG_TAG, schema_version=SCHEMA_VERSION, standard=CATALOG_STANDARD)
        catalog.extend(_tool_element(row) for row in rows)
        return _document(catalog)
    from tool_xml_v2 import export_catalog
    return _standard(export_catalog, [_tool_element(row) for row in rows], standard_only)


def export_blank_template_xml(name, fmt="v2"):
    """공구 종류 하나의 빈 XML (채워 넣을 태그만 있다). name 은 iso14649_class 나 태그 이름, None 이면 종류 미상."""
    tag = "unknown_tool" if name is None else str(name).lower()
    if tag not in TAG_TO_TOOL_CLASS:
        raise ValueError(f"정해 둔 공구 종류가 아닙니다: {name}")
    with open(os.path.join(TOOL_TEMPLATE_V1_DIR if fmt == "v1" else TOOL_TEMPLATE_DIR, f"{tag}.xml"), "rb") as f:
        return f.read()


@lru_cache(maxsize=None)
def template_cells(name):
    """공구 종류 하나에 적을 수 있는 칸과 템플릿에 미리 적힌 값. ((열 이름, 글자), ...) 템플릿에 적힌 순서다."""
    tool = read_xml(export_blank_template_xml(name, "v1"))
    return tuple((leaf.tag, leaf.xpath("string()").strip())
                 for group, _attributes, _columns in _GROUPS for leaf in tool.iterfind(f"{group}/*"))


def class_columns(name):
    """그 공구 종류의 태그에 적을 수 있는 열 이름들."""
    return frozenset(column for column, _default in template_cells(name))


# ---------------------------------------------------------------------------
# 읽기
# ---------------------------------------------------------------------------
def read_tool_cells(tool):
    """공구 태그의 칸을 CSV 와 같은 글자로. {열 이름: 글자}, 태그가 없는 칸은 빠진다. 분류는 태그 이름에서 온다."""
    cells = {}
    for column, group in _GROUP_OF.items():
        leaf = tool.find(f"{group}/{column}")
        if leaf is not None:
            cells[column] = leaf.xpath("string()").strip()
    cls = TAG_TO_TOOL_CLASS[tool.tag]
    if cls is not None:
        cells["iso14649_class"] = cls
    if cells.get("tool_code"):
        for column, value in NON_CUTTING_DEFAULTS.get(cls, {}).items():
            cells.setdefault(column, str(value))
    return cells


def doubtful_cells(row):
    """규격에는 맞지만 잘못 적은 것 같은 칸. [(열 이름, 이유)]"""
    diameter, radius = row["cutter_diameter"], row["corner_radius"]
    if row["iso14649_class"] == "BALLNOSE_ENDMILL" and diameter is not None and radius is not None \
            and abs(radius - diameter / 2) > _BALL_RADIUS_TOLERANCE:
        return [("corner_radius", f"볼 엔드밀인데 코너 R({_cell_out(radius)})이 직경({_cell_out(diameter)})의 절반이 "
                                  f"아닙니다")]
    return []


def _own_names(tag):
    from tool_xml_v2 import standard_attribute_names
    return standard_attribute_names(tag)


def _standard_tools(content, allow_single):
    """표준 공구 파일 → (v1 공구 태그 목록, 경고). 받을 수 없으면 ToolMasterError.

    하나짜리로 만든 파일(채운 템플릿, 공구 하나 내려받기)은 allow_single 일 때만 받는다. 표준 파일은 맨 바깥 태그가 모두
    같아서, 여기서 막지 않으면 공구 하나로 공구 마스터 전체를 바꾸게 된다.
    """
    from stepnc_binding import StandardXmlError
    from tool_xml_v2 import read_tools
    try:
        found = read_tools(content)
    except StandardXmlError as e:
        raise ToolMasterError(e.summary, e.problems) from e
    if not found.tools:
        raise ToolMasterError("공구가 하나도 없습니다.")
    if found.kind == "tool" and not allow_single:
        raise ToolMasterError("공구 하나만 든 파일이라 공구 마스터 전체를 바꿀 수 없습니다.", [SINGLE_TOOL_HINT])
    return found.tools, found.warnings


def _read_tool(tool, seen_codes):
    """공구 태그 하나 → (행, 문제, 경고). 문제가 있으면 행은 쓰지 않는다."""
    schema = tool_schema()
    if not schema.validate(tool):
        return None, [f"{error.line}행 {_schema_problem(error, tool)}" for error in schema.error_log], []

    def line_of(column):
        leaf = tool.find(f"{_GROUP_OF[column]}/{column}") if column in _GROUP_OF else None
        return (tool if leaf is None else leaf).sourceline

    row, found = _normalize_row(read_tool_cells(tool))
    problems = [f"{line_of(column)}행 {column}: {why}" for column, why in found]
    problems += [f"{leaf.sourceline}행 {leaf.tag}: 값이 아니라 프로그램이 적은 빈 값입니다 ('{leaf.text.strip()}'). 모르는 "
                 "값이면 태그를 지우세요" for name in EXTENSION_TAGS for box in tool.iterfind(name)
                 for leaf in box.iter(etree.Element) if leaf.text and is_python_literal(leaf.text)]
    problems += [f"{leaf.sourceline}행 {leaf.tag}: <{tool.tag}> 에는 없는 표준 속성입니다"
                 for leaf in tool.iterfind("standard_attributes/*") if leaf.tag not in _own_names(tool.tag)]
    if all(value is None for value in row.values()):
        problems.append(f"{tool.sourceline}행 <{tool.tag}>: 값이 하나도 없는 공구입니다. 아는 값을 적거나 태그를 지우세요")
    code = row["tool_code"]
    if code:
        if code in seen_codes:
            problems.append(f"{line_of('tool_code')}행 tool_code: {code} 가 {seen_codes[code]}행에도 있습니다")
        else:
            seen_codes[code] = line_of("tool_code")
    if problems:
        return None, problems, []

    warnings = [f"{line_of(column)}행 {column}: {why}" for column, why in doubtful_cells(row)]
    row["tool_domain"] = tool_domain_of(row["iso14649_class"], tool.get("domain"))
    row.update(spec_xml_columns(row, extensions_from=tool))
    return row, [], warnings


def _read_catalog(source, allow_single=False):
    """공구 XML 을 검사해 (행 목록, 경고 목록)을 돌려준다. 틀린 곳이 있으면 ToolMasterError (줄 번호 포함)."""
    from stepnc_binding import is_standard_root
    try:
        content = read_limited(source, CATALOG_MAX_BYTES)
        root = read_xml(content, remove_blank_text=True)
    except etree.XMLSyntaxError as e:
        raise ToolMasterError("XML 문법이 틀렸습니다.", [f"{e.lineno}행: {e.msg}"])
    except ValueError as e:                                                      # 크기 상한 · DOCTYPE
        raise ToolMasterError("공구 XML 로 받을 수 없는 파일입니다.", [str(e)])

    problems, warnings = [], []
    if is_standard_root(root.tag):
        tools, warnings = _standard_tools(content, allow_single)
    elif root.tag == CATALOG_TAG:
        tools = list(root.iterchildren(etree.Element))
        if not tools:
            raise ToolMasterError("공구가 하나도 없습니다.")
        # 공구는 아래에서 하나씩 본다. 한꺼번에 보면 모르는 태그 하나 뒤의 공구를 검사하지 않는다. 여기서는 루트만 본다
        schema = tool_schema()
        schema.validate(root)
        problems += [f"{error.line}행 {error.message}" for error in schema.error_log if error.path == f"/{CATALOG_TAG}"]
    elif allow_single and root.tag in TAG_TO_TOOL_CLASS:
        tools = [root]
    elif allow_single:
        raise ToolMasterError("공구 XML 이 아닙니다.",
                              [f"{root.sourceline}행: 맨 바깥 태그가 공구 종류(예: <endmill>)여야 합니다 (지금은 <{root.tag}>)"])
    else:
        hint = f". {SINGLE_TOOL_HINT}" if root.tag in TAG_TO_TOOL_CLASS else ""
        raise ToolMasterError("공구 카탈로그 XML 이 아닙니다.",
                              [f"{root.sourceline}행: 맨 바깥 태그가 표준 형식의 iso_10303_28 이나 옛 형식의 <{CATALOG_TAG}> 여야 "
                               f"합니다 (지금은 <{root.tag}>){hint}"])

    rows, seen_codes = [], {}
    for tool in tools:
        if tool.tag not in TAG_TO_TOOL_CLASS:
            problems.append(f"{tool.sourceline}행 <{tool.tag}>: 정해 둔 공구 태그가 아닙니다 "
                            f"(iso14649_class 를 소문자로 적은 이름이어야 합니다)")
            continue
        row, tool_problems, tool_warnings = _read_tool(tool, seen_codes)
        problems += tool_problems
        warnings += tool_warnings
        rows.append(row)
    if problems:
        raise ToolMasterError(f"{len(problems)}곳이 형식에 맞지 않습니다.", problems)
    return rows, warnings


def validate_tool_xml(xml_bytes, allow_single=False):
    """공구 XML 을 검사한다. (통과 여부, 메시지 목록). DB 는 보지 않는다.

    통과하지 못하면 메시지는 고칠 곳(줄 번호 포함)이고, 통과하면 확인해 볼 곳(경고)이다. allow_single 이면
    <tool_catalog> 말고 공구 태그 하나짜리 XML 도 받는다.
    """
    try:
        _rows, warnings = _read_catalog(xml_bytes, allow_single)
    except ToolMasterError as e:
        return False, e.problems or [e.summary]
    return True, warnings


def parse_tool_catalog_xml(source):
    """<tool_catalog> 파일(경로 또는 바이트열) → 공구 행 목록. 틀린 곳이 있으면 ToolMasterError.

    행마다 TOOL_DB_COLUMNS 의 키를 모두 갖는다. spec_xml 은 파일에 적힌 글자가 아니라 읽은 값에서 다시 적은 것이고
    (12.000 도 12 가 된다) 확장 영역만 파일의 것을 옮긴다. 그래서 보기만 다른 파일은 같은 해시가 된다.
    """
    rows, warnings = _read_catalog(source)
    for warning in warnings:
        print(f"    - [확인 필요] {warning}")
    return rows


def parse_single_tool_xml(source):
    """공구 하나만 든 XML(채운 템플릿) → 행 하나. 틀린 곳이 있거나 공구가 여럿이면 ToolMasterError."""
    rows, _warnings = _read_catalog(source, allow_single=True)
    if len(rows) > 1:
        raise ToolMasterError(f"공구가 {len(rows)}개 든 파일입니다. 한 번에 하나만 추가할 수 있습니다.")
    return rows[0]


def new_tool_row(kind, cells, standard=None):
    """공구 종류(TAG_TO_TOOL_CLASS 의 태그)와 칸의 글자 {열 이름: 글자} → 공구 마스터에 넣을 행 하나.

    standard 는 열이 없는 표준 속성 {이름: 글자} 이다 (나사 피치, 챔퍼 산 수 등. tool_xml_v2.standard_attribute_names).
    검사는 CSV · XML 로 올릴 때와 같다. 틀린 칸이 있으면 ToolMasterError 이고 문제마다 '열 이름: 이유' 꼴이다.
    """
    cls = TAG_TO_TOOL_CLASS[kind]
    cells = {column: value.strip() for column, value in cells.items()}
    row, found = _normalize_row({**cells, "iso14649_class": cls or ""})
    if found:
        raise ToolMasterError(f"{len(found)}곳이 형식에 맞지 않습니다.", [f"{column}: {why}" for column, why in found])
    if all(cells.get(column, "") in ("", default) for column, default in template_cells(kind)):
        raise ToolMasterError("적은 값이 없습니다. 아는 값을 적어 주세요.")
    row["tool_domain"] = tool_domain_of(cls)
    given = etree.Element(kind)                                                 # 분류 없는 재고도 고른 종류의 태그로
    own = {name: value.strip() for name, value in (standard or {}).items() if value.strip()}
    if own:
        box = etree.SubElement(given, "standard_attributes")
        for name in sorted(own, key=_own_names(kind).index):
            etree.SubElement(box, name).text = own[name]
    row.update(spec_xml_columns(row, extensions_from=given))
    return row


def planned_tool(planned_tool_spec):
    """공정계획의 <tool_reference> 조각에 적힌 계획 공구의 칸 {열 이름: 값}. 공구 태그가 없으면 None."""
    try:
        reference = read_xml(planned_tool_spec) if planned_tool_spec else None
    except (etree.XMLSyntaxError, ValueError):
        return None
    tool = next((node for node in reference.iterchildren(etree.Element) if TAG_TO_TOOL_CLASS.get(node.tag)),
                None) if reference is not None else None
    return _normalize_row(read_tool_cells(tool))[0] if tool is not None else None


# ---------------------------------------------------------------------------
# 같은 공구 찾기
# ---------------------------------------------------------------------------
def identity_hash(spec_xml):
    """'같은 공구' 인지 가리는 해시. 수시로 바뀌는 관리 값(T번호 · 재고 · 게이지 길이 · 메모)을 빼고 계산한다.

    인서트 · 홀더(확장 영역)가 다르면 값이 다르다. DB 에 저장하지 않고 필요할 때 계산한다.
    """
    tool = read_xml(spec_xml, remove_blank_text=True)
    for path in ("identification/tool_code", "shopfloor", "standard_attributes/tool_functional_length"):
        node = tool.find(path)
        if node is not None:
            node.getparent().remove(node)
    for name in ("identification", "standard_attributes"):
        box = tool.find(name)
        if box is not None and len(box) == 0:
            tool.remove(box)
    return canonical_sha256(etree.tostring(tool, encoding="unicode"))


def carry_over_extensions(new_rows, old_rows):
    """CSV · XLSX 로 공구 마스터를 바꿀 때, 기존 공구의 XML 에만 있는 정보를 같은 공구인 새 행으로 옮긴다.

    짝짓는 규칙은 Job 공구 지정의 재연결(tool_assignment)과 같다: 제원(MATCH_COLUMNS)이 같은 새 행이 하나면 그 행,
    여럿이면 T번호까지 같은 한 행. 옮기는 것은 확장 영역과, 사람이 따로 정한 tool_domain, 분류 없는 재고의 태그다.
    new_rows 의 XML 칸을 그 자리에서 고친다.

    확장 영역이 있는데 짝을 찾지 못한 기존 공구(사라질 것)의 목록을 돌려준다.
    """
    by_key = {}
    for row in new_rows:
        by_key.setdefault(_match_key(row), []).append(row)

    claims, lost = {}, []
    for order, old in enumerate(old_rows):
        previous = _stored_tool(old["spec_xml"])
        if previous is None:
            continue
        candidates = by_key.get(_match_key(old), [])
        if len(candidates) > 1:
            candidates = [row for row in candidates if row["tool_code"] == old["tool_code"]]
        if len(candidates) == 1:
            claims.setdefault(id(candidates[0]), (candidates[0], []))[1].append((order, old, previous))
        elif _extensions(previous):
            lost.append((order, old))

    for row, owners in claims.values():
        # 제원이 같은 기존 공구가 여럿인데 새 행은 하나다. T번호가 같은 쪽, 그다음은 확장 영역이 있는 쪽이 잇는다
        owners.sort(key=lambda owner: (owner[1]["tool_code"] != row["tool_code"], not _extensions(owner[2])))
        (_order, old, previous), *others = owners
        row["tool_domain"] = tool_domain_of(row["iso14649_class"], old["tool_domain"])
        row.update(spec_xml_columns(row, extensions_from=previous))
        lost += [(order, other) for order, other, xml in others if _extensions(xml)]
    return [old for _order, old in sorted(lost, key=lambda item: item[0])]


def stored_class_and_domain(spec_xml):
    """저장된 spec_xml 에 적힌 (iso14649_class, 도메인). 비었거나 읽을 수 없으면 None."""
    tool = _stored_tool(spec_xml)
    return None if tool is None else (TAG_TO_TOOL_CLASS[tool.tag], tool.get("domain"))


def extension_names(row):
    """그 공구의 spec_xml 에 들어 있는 확장 영역의 태그 이름들."""
    return list(_extensions(_stored_tool(row["spec_xml"])))


def extension_records(spec_xml):
    """공구의 확장 영역을 표로. {태그: [{칸 이름: 글자}, ...]}. 인서트와 소재는 하나가 한 줄이고, 없는 영역은 빠진다."""
    records = {}
    for name, node in _extensions(_stored_tool(spec_xml)).items():
        items = [node] if name in ("assembly", "standard_attributes") else node.iterchildren(etree.Element)
        records[name] = [{**item.attrib, **{leaf.tag: leaf.xpath("string()").strip()
                                            for leaf in item.iterchildren(etree.Element)}} for item in items]
    return records


def describe_lost(row):
    """사라질 확장 영역을 알리는 한 줄. 예: 'T07 R390-016A16-11L (tool_id 7): cutting_components, assembly'"""
    return f"{_tool_label(row)}: {', '.join(extension_names(row))}"
