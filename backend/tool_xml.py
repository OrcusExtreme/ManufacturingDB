"""공구 제원(tool 테이블의 한 행)을 ISO 14649 공구 XML 로 적는다.

규격은 docs/schemas/iso14649_tool_v1.xsd, 적는 규칙은 docs/iso14649_milling_xml_guideline.md 의 P1.3 · P1.4 다.
지금은 DB → XML 방향만 있다 (tool_inserter.backfill_spec_xml 이 기존 공구의 spec_xml 을 채울 때 쓴다).

lxml 이 필요하다. 이 모듈은 쓰는 자리에서 늦게 불러온다 — lxml 이 없는 파이썬에서도 수집기와 API 는 떠야 한다.
"""
import os
from functools import lru_cache

from lxml import etree

from tool_inserter import ALLOWED_CLASSES, ToolMasterError, _cell_out, tool_domain_of
from xml_safe import canonical_sha256, safe_xml_parser

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_XSD_PATH = os.path.join(PROJECT_ROOT, "docs", "schemas", "iso14649_tool_v1.xsd")
SCHEMA_VERSION = "1.0"

# DB 의 iso14649_class → 공구 태그. 분류가 없는(NULL) 재고의 태그는 _unclassified_tag() 가 고른다.
TOOL_CLASS_TO_TAG = {cls: cls.lower() for cls in ALLOWED_CLASSES}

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
# <cutting_component>(바디 없이 따로 보관하는 인서트)에 적을 수 없는 치수
_NOT_IN_CUTTING_COMPONENT = ("cutter_diameter", "shank_diameter", "overall_length", "usable_length", "point_angle",
                             "helix_angle", "number_of_teeth")


@lru_cache(maxsize=1)
def tool_schema():
    """공구 XSD (한 번만 읽는다)."""
    return etree.XMLSchema(etree.parse(TOOL_XSD_PATH, safe_xml_parser()))


def _unclassified_tag(row):
    """iso14649_class 가 NULL 인 재고의 태그 (P1.4). 메모나 형번의 문구로 추측하지 않는다.

    어느 쪽을 골라도 값은 잃지 않는다. <cutting_component> 에 적을 수 없는 치수가 하나라도 있으면 모든 치수를
    받는 <unknown_tool> 로 간다.
    """
    if row.get("cutting_edge_length") is not None \
            and all(row.get(column) is None for column in _NOT_IN_CUTTING_COMPONENT):
        return "cutting_component"
    return "unknown_tool"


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


def _schema_problem(error, tag):
    """XSD 오류 한 건을 칸 이름이 있는 문장으로."""
    column = error.path.rsplit("/", 1)[-1]
    if error.type_name == "SCHEMAV_ELEMENT_CONTENT":    # "This element is not expected" 를 풀어 쓴다 (P1.3-6)
        return f"{column}: <{tag}> 에는 없는 칸인데 값이 있습니다"
    return f"{column}: {error.message.split(': ', 1)[-1]}"     # 앞의 "Element 'xxx': " 는 칸 이름과 겹친다


def tool_dict_to_xml_element(row):
    """공구 한 행(열 이름 → 값)을 클래스별 태그 요소로 만든다. 규격(XSD)에 맞지 않으면 ToolMasterError.

    값이 없는 칸과 빈 묶음은 태그를 만들지 않는다. 그래야 내용이 같은 공구의 해시가 하나로 모인다.
    그 공구 종류에 없는 칸(예: 드릴의 코너 R)에 값이 있으면 빼고 적는 대신 거부한다. 빼면 XML 로 내보냈다
    다시 들일 때 그 값이 사라진다.
    """
    cls = row.get("iso14649_class")
    if cls is not None and cls not in TOOL_CLASS_TO_TAG:
        raise ToolMasterError("ISO 14649 XML 로 적을 수 없는 공구입니다.",
                              [f"iso14649_class: 정해 둔 분류명이 아닙니다 ('{cls}')"])
    tag = TOOL_CLASS_TO_TAG[cls] if cls is not None else _unclassified_tag(row)
    tool = etree.Element(tag, schema_version=SCHEMA_VERSION, domain=tool_domain_of(cls, row.get("tool_domain")))

    problems = []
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
            tool.append(box)
    if not problems:
        schema = tool_schema()
        if not schema.validate(tool):
            problems = [_schema_problem(error, tag) for error in schema.error_log]
    if problems:
        raise ToolMasterError("ISO 14649 XML 로 적을 수 없는 공구입니다.", problems)
    return tool


def spec_xml_columns(row):
    """공구 한 행의 spec_xml · spec_xml_version · spec_xml_sha256 값."""
    xml = etree.tostring(tool_dict_to_xml_element(row), encoding="unicode", pretty_print=True).rstrip("\n")
    return {"spec_xml": xml, "spec_xml_version": SCHEMA_VERSION, "spec_xml_sha256": canonical_sha256(xml)}
