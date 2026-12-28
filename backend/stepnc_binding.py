"""ISO 10303-28 형식의 표준 XML 을 읽고, 검사하고, 쓴다.

공구 파일(ISO 14649-111)과 밀링 공정계획(ISO 14649-10 · 11)이 함께 쓰는 바탕이다. 표준에 무엇이 있는지는
iso14649_schema 의 사전에서만 가져온다. 여기에는 공구나 공정의 뜻이 없다(그것은 tool_xml_v2 와 stepnc_plan_v2).

  read_document(바이트열)   읽어서 표준 꼴로 가다듬고 검사한 Document
  Writer                    값을 표준 꼴로 적어 바이트열을 만든다. 만든 것은 반드시 다시 읽어 검사한다
  strip_extension           mdb: 로 시작하는 것을 모두 떼어 낸 순수 표준 파일
  document_kind             plan(공정계획) · tools(공구) · terse(AP238) · None

표준 자료와 우리 자료는 섞지 않는다. 우리 것은 루트의 마지막 자식 <mdb:extension> 하나에만 있고, 표준 쪽을
가리킬 때는 ref 로 가리킨다. 그래서 mdb: 를 떼어 내도 나머지는 그대로 표준에 맞는 파일이다.
"""
import copy
import io
import math
import re
import threading
from dataclasses import dataclass, field
from functools import cache

from lxml import etree

from iso14649_schema import (DRIVER_FILE, EXP_NS, EXTENSION_FILE, XSD_DIR, Attribute, binding_name, dictionary)
from xml_safe import read_xml

XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
MDB_NS = "urn:x-manufacturingdb:iso14649-extension:2"
EXTENSION_VERSION = "2.0"
# 10303-28 공통 이름공간은 판마다 달랐다. 쓸 때는 첫 번째만 쓰고 읽을 때는 모두 받는다.
COMMON_NAMESPACES = (EXP_NS, "urn:iso:std:iso:10303:28:ed-2:2005:schema:common",
                     "urn:iso.org:standard:10303:part(28):version(2):xmlschema:common",
                     "urn:iso:std:iso:10303:-28:ed-2:tech:XMLschema:common")
SCHEMA_NS_PREFIX = "urn:iso10303-28:schema/"
ROOT_NAME = "iso_10303_28"
TERSE_ROOT = "iso_10303_28_terse"
SYSTEM_NAME = "ManufacturingDB"
GENERATED_FROM_NC = f"{SYSTEM_NAME}: generated from NC"      # header 의 originating_system. mdb 를 떼어 내도 남는다

NIL = f"{{{XSI_NS}}}nil"
MAX_PROBLEMS = 200
KIND_BYTES = 16 * 1024 * 1024             # 공정계획의 상한(15MB)보다 큰 파일은 어차피 받지 않는다
_PREFIXES = {"machining_schema": "m10", "milling_schema": "m11", "milling_machine_tool_schema": "m111",
             "geometry_schema": "geo", "geometric_model_schema": "gms", "topology_schema": "top"}
_TRUE, _FALSE = ("true", "1"), ("false", "0")


class StandardXmlError(ValueError):
    """표준에 맞지 않는 파일. summary 는 한 줄 까닭, problems 는 고칠 곳 목록(줄 번호 포함)이다."""

    def __init__(self, summary, problems=None):
        super().__init__(summary)
        self.summary = summary
        self.problems = list(problems or [])


def _split(tag) -> tuple[str, str]:
    """('{이름공간}이름') → (이름공간, 이름). 주석 · 처리 명령이면 이름이 빈 글자다."""
    if not isinstance(tag, str):
        return "", ""
    if tag[:1] == "{":
        space, _, name = tag[1:].partition("}")
        return space, name
    return "", tag


def _elements(node) -> list:
    return [child for child in node if isinstance(child.tag, str)]


def is_standard_root(tag) -> bool:
    return _split(tag)[1] in (ROOT_NAME, TERSE_ROOT)


def document_kind(source) -> str | None:
    """10303-28 파일(경로 또는 바이트열)의 종류. 공정계획이면 plan, 공구만 있으면 tools, AP238 이면 terse.

    표준 파일은 루트 태그가 모두 같아서 안을 봐야 안다. project 나 workplan 이 나오면 거기서 멈추고, 앞 KIND_BYTES 까지만 본다.
    """
    parser = etree.XMLPullParser(events=("start",), resolve_entities=False, no_network=True, dtd_validation=False,
                                 huge_tree=False)
    d, kind, first, extension = dictionary(), None, True, f"{{{MDB_NS}}}extension"
    with io.BytesIO(source) if isinstance(source, (bytes, bytearray, memoryview)) else open(source, "rb") as f:
        left = KIND_BYTES
        while left > 0 and (chunk := f.read(64 * 1024)):
            left -= len(chunk)
            try:
                parser.feed(chunk)
            except etree.XMLSyntaxError:
                chunk = b""
            for _event, element in parser.read_events():
                space, name = _split(element.tag)
                if first:
                    if name == TERSE_ROOT:
                        return "terse"
                    if name != ROOT_NAME:
                        return None
                    first = False
                name = name.lower()
                if name in ("project", "workplan", "machining_workingstep"):
                    return "plan"
                if element.tag == extension:            # 표준을 채우는 공구가 하나도 없는 공구 마스터는 확장에만 있다
                    kind = {"milling_plan": "plan"}.get(element.get("kind"), "tools")
                elif space != MDB_NS and kind is None and name in d.entities and (
                        name == "touch_probe" or d.is_kind_of(name, "machining_tool")):
                    kind = "tools"
            if not chunk:
                break
    return kind


# ───────────────────────── 읽기 ─────────────────────────
@dataclass
class Document:
    root: etree._Element                 # 확장을 떼어 내고 표준 꼴로 가다듬은 것
    extension: etree._Element | None     # <mdb:extension>
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)       # 받기는 했지만 알려 줄 것
    missing: list[tuple] = field(default_factory=list)   # 빠진 필수 속성 (요소, 속성 이름)
    ids: dict[str, etree._Element] = field(default_factory=dict)
    header: dict[str, str] = field(default_factory=dict)

    def entity(self, node) -> str:
        """요소의 엔티티 이름 (소문자)."""
        return _split(node.tag)[1].lower()

    def target(self, node):
        """ref 로 가리킨 요소. 참조가 아니면 그대로."""
        return self.ids.get(node.get("ref")) if node.get("ref") else node

    def is_kind(self, node, entity: str) -> bool:
        return node is not None and dictionary().is_kind_of(self.entity(node), entity)

    def instances(self, entity: str) -> list:
        """그 종류(하위형 포함)로 정의된 요소 전부. 문서 순서. 참조는 빼고 센다."""
        d = dictionary()
        names = d.descendants(entity)
        return [n for n in self.root.iter(etree.Element)
                if not n.get("ref") and _split(n.tag)[0].startswith(SCHEMA_NS_PREFIX) and _split(n.tag)[1].lower() in names]

    def accessor(self, node, name: str):
        node = self.target(node)
        return None if node is None else node.find(binding_name(name))

    def one(self, node, name: str):
        """엔티티 속성 하나. 참조면 가리키는 요소를 준다. 없으면 None."""
        found = self.many(node, name)
        return found[0] if found else None

    def many(self, node, name: str) -> list:
        box = self.accessor(node, name) if node is not None else None
        return [] if box is None else [t for t in (self.target(c) for c in _elements(box)) if t is not None]

    def value(self, node, name: str):
        """기본형 속성의 파이썬 값(글자 · 숫자 · 참거짓 · 목록). 없으면 None."""
        box = self.accessor(node, name) if node is not None else None
        if box is None:
            return None
        attribute = dictionary().attributes(self.entity(self.target(node)))[name]
        return _python_value(attribute, box)

    def where(self, node) -> str:
        """사람이 알아볼 자리. '12행 Endmill T01'"""
        label = node.get("id") or node.get("ref") or ""
        line = f"{node.sourceline}행 " if node.sourceline else ""
        return f"{line}{_split(node.tag)[1]}{' ' + label if label else ''}"

    @property
    def generated_from_nc(self) -> bool:
        """이 시스템이 NC 를 읽어 만든 계획인가. 확장을 떼어 낸 파일도 header 로 알아본다."""
        return (self.extension is not None and self.extension.get("generated_from") == "NC") \
            or self.header.get("originating_system", "").strip() == GENERATED_FROM_NC


def _python_value(attribute: Attribute, box):
    kind = dictionary().resolve(attribute.type)
    if attribute.aggregate and kind[0] == "simple" and kind[1] == "STRING":
        return [(c.text or "").strip() for c in _elements(box)]
    text = (box.text or "").strip()
    if kind[0] != "simple":
        return text or None

    def convert(word):
        if kind[1] in ("REAL", "NUMBER"):
            return float(word)
        if kind[1] == "INTEGER":
            return int(word)
        if kind[1] == "BOOLEAN":
            return word in _TRUE
        return word
    if attribute.aggregate:
        return [convert(w) for w in text.split()]
    return convert(text)


@cache
def _standard_xsd() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(XSD_DIR / DRIVER_FILE)))


@cache
def _extension_xsd() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(XSD_DIR / EXTENSION_FILE)))


_XSD_LOCK = threading.Lock()          # 오류 목록은 스키마 객체에 남으므로 검사와 읽기를 한 번에 한다


def _xsd_problems(schema, tree) -> list[str]:
    with _XSD_LOCK:
        return [] if schema.validate(tree) else [f"{e.line}행 {_readable(e.message)}" for e in schema.error_log]


def _readable(message) -> str:
    """XSD 의 영어 오류에서 이름공간을 줄이고, 자주 나는 셋은 우리말로 바꾼다."""
    message = message.replace(f"{{{MDB_NS}}}", "mdb:")
    found = re.match(r"Element '([^']+)'(?:, attribute '([^']+)')?: (.*)", message, re.S)
    if found is None:
        return message
    place = f"{found[1]} 의 {found[2]} 속성" if found[2] else found[1]
    value = re.search(r"(?:The value )?'([^']*)' is not (?:accepted by|a valid value of) the (?:pattern|atomic type) '([^']*)'", found[3], re.S)
    if value and not value[1].strip():
        return f"{place}: 비어 있습니다. 모르는 값이면 {'속성을' if found[2] else '태그를'} 지워 주세요."
    if value and re.search(r"decimal|double|int$|Real|Count|Line", value[2]):
        return f"{place}: 이 자리에 쓸 수 있는 숫자가 아닙니다: {value[1]}"
    if "This element is not expected" in found[3]:
        return f"{place}: 여기에 올 수 없는 태그이거나 순서가 다릅니다."
    return f"{place}: {found[3]}"


class _Checker:
    """표준 쪽 나무를 사전대로 훑으면서 가다듬고(이름공간 · 대소문자 · 참조 꼴) 틀린 곳을 적는다."""

    def __init__(self, doc: Document, allow_missing=False):
        self.doc, self.d, self.allow_missing = doc, dictionary(), allow_missing
        self.references: list[tuple] = []       # (참조 요소, 받을 수 있는 엔티티, 자리)
        self.respelled = 0
        self.unchecked: set[str] = set()

    def problem(self, node, text):
        if len(self.doc.problems) < MAX_PROBLEMS:
            self.doc.problems.append(f"{self.doc.where(node)}: {text}")

    # ── 준비 ──
    def collect_ids(self, holder):
        for node in holder.iter(etree.Element):
            key = node.get("id")
            if key is None:
                continue
            if key in self.doc.ids:
                self.problem(node, f"id {key} 가 겹칩니다 (먼저 나온 곳 {self.doc.ids[key].sourceline}행).")
            else:
                self.doc.ids[key] = node

    # ── 엔티티 ──
    def name_of(self, node) -> str | None:
        """요소가 뜻하는 엔티티 이름. 표준에 없으면 문제로 적고 None."""
        space, local = _split(node.tag)
        name = local.lower()
        if space and not space.lower().startswith(SCHEMA_NS_PREFIX.lower()):
            self.problem(node, f"표준에 없는 이름공간입니다: {space}")
            return None
        if name not in self.d.entities:
            self.problem(node, f"표준(ISO 14649 · 10303)에 없는 엔티티입니다: {local}")
            return None
        tag = self.d.tag(name)
        if node.tag != tag:
            node.tag = tag
            self.respelled += 1
        return name

    def instance(self, node, allowed=None, place=""):
        name = self.name_of(node)
        if name is None:
            return
        e = self.d.entities[name]
        if allowed is not None and name not in allowed:
            self.problem(node, f"{place} 자리에 올 수 없는 엔티티입니다.")
            return
        for outside in ("href", "proxy"):
            if node.get(outside):
                self.problem(node, f"다른 파일을 가리키는 {outside} 는 따라가지 않습니다. 내용을 이 파일에 넣어 주세요.")
                return
        if node.get("ref"):
            if _elements(node) or (node.text or "").strip():
                self.problem(node, "ref 로 가리키는 요소에는 내용을 함께 적을 수 없습니다.")
            node.set(NIL, "true")
            self.references.append((node, name, place))
            return
        if node.get(NIL) in _TRUE:
            self.problem(node, "비어 있다고(nil) 했는데 ref 가 없습니다.")
            return
        if e.abstract:
            self.problem(node, f"{name} 은 추상 엔티티라 그대로 쓸 수 없습니다. 하위형으로 적어야 합니다.")
            return
        if not e.checked:
            self.unchecked.add(name)
            return
        self.attributes_of(node, name)

    def attributes_of(self, node, name):
        attributes, seen = self.d.attributes(name), {}
        for box in _elements(node):
            space, local = _split(box.tag)
            key = local.lower()
            if key not in attributes or space == MDB_NS or (space and not space.lower().startswith(SCHEMA_NS_PREFIX.lower())):
                self.problem(box, f"{binding_name(name)} 에 없는 속성입니다: {local}")
                continue
            if box.tag != binding_name(key):
                box.tag = binding_name(key)
                self.respelled += 1
            if key in seen:
                self.problem(box, f"{local} 이 두 번 나왔습니다.")
                continue
            seen[key] = box
            if attributes[key].optional and not len(box) and not (box.text or "").strip() and not box.get("ref") \
                    and (box.get(NIL) in _TRUE):
                node.remove(box)            # nil 로 적은 선택 속성은 없는 것과 같다
                continue
            self.accessor(node, box, attributes[key])
        for key, a in attributes.items():
            if key not in seen and not a.optional:
                self.doc.missing.append((node, key))
                if not self.allow_missing:
                    self.problem(node, f"필수 속성 {key} 이(가) 없습니다.")

    # ── 속성 ──
    def accessor(self, node, box, a: Attribute):
        kind = self.d.resolve(a.type)
        place = f"{binding_name(a.owner)}.{a.name}"
        if kind[0] in ("entity", "select"):
            self.entity_accessor(box, a, kind, place)
            return
        if len(_elements(box)) and not (a.aggregate and kind[1] == "STRING"):
            self.problem(box, f"{a.name} 에는 값만 적습니다. 안에 다른 요소가 있습니다.")
            return
        text = (box.text or "").strip()
        if a.aggregate:
            if kind[1] == "STRING":
                words = [(c.text or "").strip() for c in _elements(box)]
                for c in _elements(box):
                    c.tag = f"{{{EXP_NS}}}string-wrapper"
                if text:
                    self.problem(box, f"{a.name} 목록은 값마다 string-wrapper 요소로 감싸야 합니다.")
            else:
                words = text.split()
            self.count(box, a, len(words))
        else:
            words = [text]
        for word in words:
            self.simple(box, a, kind, word)

    def count(self, box, a, n):
        if n < a.low or (a.high is not None and n > a.high):
            limit = f"{a.low}개 이상" if a.high is None else f"{a.low}개" if a.low == a.high else f"{a.low}~{a.high}개"
            self.problem(box, f"{a.name} 은(는) {limit}여야 하는데 {n}개입니다.")

    def simple(self, box, a, kind, word):
        if word == "" and (kind[0] == "enum" or kind[1] != "STRING"):
            self.problem(box, f"{a.name} 이(가) 비어 있습니다. 모르는 값이면 태그를 지워 주세요.")
            return
        if kind[0] == "enum":
            if word not in kind[1]:
                self.problem(box, f"{a.name} 에 쓸 수 없는 값입니다: {word} (가능: {', '.join(kind[1])})")
            return
        base, positive = kind[1], kind[2]
        try:
            if base in ("REAL", "NUMBER"):
                number = float(word)
                if not math.isfinite(number) or "_" in word:
                    raise ValueError
                if positive and number <= 0:
                    self.problem(box, f"{a.name} 은(는) 0보다 커야 합니다: {word}")
            elif base == "INTEGER":
                if "_" in word:
                    raise ValueError
                int(word)
            elif base == "BOOLEAN" and word not in _TRUE + _FALSE:
                raise ValueError
            elif base == "LOGICAL" and word not in ("true", "false", "unknown"):
                raise ValueError
        except ValueError:
            what = {"INTEGER": "정수", "BOOLEAN": "true 나 false", "LOGICAL": "true · false · unknown"}.get(base, "숫자")
            self.problem(box, f"{a.name} 은(는) {what}여야 합니다: {word}")

    def entity_accessor(self, box, a, kind, place):
        allowed = self.d.allowed_entities(a.type) or frozenset()
        self.expand_reference(box, allowed)
        values = {f"{binding_name(n)}-wrapper".lower(): n for what, n in kind[1] if what == "value"} if kind[0] == "select" else {}
        children = _elements(box)
        for child in children:
            wrapped = _split(child.tag)[1].lower()
            wrapped = wrapped if wrapped.endswith("-wrapper") else wrapped + "-wrapper"
            if wrapped in values:
                child.tag = f"{binding_name(values[wrapped])}-wrapper"
                self.simple(child, a, self.d.resolve(values[wrapped]), (child.text or "").strip())
            else:
                self.instance(child, allowed, place)
        text = (box.text or "").strip()
        if text and not children:
            self.problem(box, f"{a.name} 에는 값이 아니라 엔티티가 와야 합니다: {text[:40]}")
        elif not a.aggregate and len(children) != 1:
            self.problem(box, f"{a.name} 에는 엔티티가 하나 있어야 하는데 {len(children)}개입니다.")
        elif a.aggregate:
            self.count(box, a, len(children))

    def expand_reference(self, box, allowed):
        """참조를 줄여 쓴 꼴을 기본 바인딩으로 편다: <Its_tool ref="T01"/> · <Its_elements>WS1 WS2</Its_elements>"""
        if len(_elements(box)):
            return
        if box.get("ref"):
            names = [box.get("ref")]
        else:
            names = (box.text or "").split()
            if not names or not all(n in self.doc.ids for n in names):
                return
        for name in names:
            found = self.doc.ids.get(name)
            tag = found.tag if found is not None else self.d.tag(sorted(allowed)[0])
            child = etree.SubElement(box, tag)
            child.set("ref", name)
            child.set(NIL, "true")
            child.sourceline = box.sourceline
        box.text = None
        for extra in ("ref", NIL):
            box.attrib.pop(extra, None)

    # ── 참조와 규칙 ──
    def check_references(self):
        for node, name, place in self.references:
            target = self.doc.ids.get(node.get("ref"))
            if target is None:
                self.problem(node, f"{place} 가 가리키는 {node.get('ref')} 이(가) 파일에 없습니다.")
                continue
            actual = _split(target.tag)[1].lower()
            if target.get("ref"):
                self.problem(node, f"{node.get('ref')} 은(는) 정의가 아니라 또 다른 참조입니다.")
            elif actual not in self.d.entities or not self.d.is_kind_of(actual, name):
                self.problem(node, f"{place} 는 {name} 을 가리켜야 하는데 {node.get('ref')} 은(는) {_split(target.tag)[1]} 입니다.")
            else:
                node.tag = self.d.tag(actual)

    def check_rules(self):
        for node in list(self.doc.root.iter(etree.Element)):
            space, local = _split(node.tag)
            if not space.startswith(SCHEMA_NS_PREFIX) or node.get("ref"):
                continue
            name = local.lower()
            for owner in (*self.d.ancestors(name), name):
                for rule, text in self.d.entities[owner].rules.items():
                    if not RULES[owner, rule](self.doc, node):
                        self.problem(node, f"{text} ({owner} {rule})")


# ── 규칙(WHERE) ── 사전의 rules 와 하나씩 짝을 이룬다. 참이면 지킨 것이다.
def _exactly_one(first, second):
    def check(doc, n):
        return doc.one(n, "its_adaptive_control") is not None or \
            (doc.accessor(n, first) is None) != (doc.accessor(n, second) is None)
    return check


def _not_negative(name):
    return lambda doc, n: (v := _number(doc, n, name)) is not None and v >= 0


def _number(doc, node, name):
    try:
        return doc.value(node, name)
    except ValueError:
        return None


def _needs(target, *names):
    return lambda doc, n: doc.accessor(n, target) is not None or all(doc.accessor(n, a) is None for a in names)


def _two_holes(doc, n):
    holes = doc.many(n, "elements")
    if len(holes) != 2 or any(doc.entity(h) != "round_hole" for h in holes):
        return False
    first, second = (_number(doc, doc.one(h, "diameter"), "theoretical_size") for h in holes)
    return first != second


def _workplan_is_a_tree(doc, n):
    seen, waiting = set(), [n]
    while waiting:
        for child in doc.many(waiting.pop(), "its_elements"):
            if child is n:
                return False
            if doc.entity(child) == "workplan" and id(child) not in seen:
                seen.add(id(child))
                waiting.append(child)
    return True


def _ballnose(doc, n):
    radius, diameter = _number(doc, n, "edge_radius"), _number(doc, n, "effective_cutting_diameter")
    return radius is None or (diameter is not None and math.isclose(radius, diameter / 2, rel_tol=1e-9, abs_tol=1e-9))


def _bullnose(doc, n):
    radius, diameter = _number(doc, n, "edge_radius"), _number(doc, n, "effective_cutting_diameter")
    return radius is not None and diameter is not None and radius < diameter / 2


RULES = {
    ("project", "ONE"): lambda doc, n: len(doc.instances("project")) == 1,
    ("general_pocket_bottom_condition", "WR1"): lambda doc, n: not doc.many(doc.one(n, "shape"), "its_operations"),
    ("slot", "WR1"): lambda doc, n: len(ends := doc.many(n, "end_conditions")) <= 1
        or all(doc.entity(e) != "loop_slot_end_type" for e in ends),
    ("compound_feature", "WR1"): lambda doc, n: not any(doc.many(e, "its_operations") for e in doc.many(n, "elements")),
    ("counterbore_hole", "WR1"): _two_holes,
    ("countersunk_hole", "WR1"): _two_holes,
    ("rectangular_pattern", "WR1"): lambda doc, n: (_number(doc, n, "number_of_rows") or 0) > 1
        and doc.accessor(n, "row_spacing") is not None and doc.accessor(n, "row_layout_direction") is not None,
    ("thread", "WR1"): lambda doc, n: all(doc.entity(s) in ("round_hole", "circular_closed_shape_profile", "boss")
                                          for s in doc.many(n, "applied_shape")),
    ("in_process_geometry", "WR1"): lambda doc, n: any(doc.accessor(n, a) is not None for a in ("as_is", "to_be", "removal")),
    ("offset_vector", "WR1"): lambda doc, n: all(doc.accessor(v, "initial_value") is not None
                                                 for v in doc.many(n, "translate") + doc.many(n, "rotate")),
    ("workplan", "WR1"): _workplan_is_a_tree,
    ("setup_instruction", "WR1"): lambda doc, n: any(doc.accessor(n, a) is not None for a in ("description", "external_document")),
    ("ballnose_endmill", "WR1"): _ballnose,
    ("bullnose_endmill", "WR1"): _bullnose,
    ("milling_machining_operation", "WR1"): lambda doc, n: doc.accessor(doc.one(n, "its_technology"), "feedrate_per_tooth") is None
        or not doc.is_kind(doc.one(n, "its_tool"), "milling_cutting_tool")
        or doc.accessor(doc.one(n, "its_tool"), "number_of_effective_teeth") is not None,
    ("milling_technology", "WR1"): _exactly_one("cutspeed", "spindle"),
    ("milling_technology", "WR2"): _exactly_one("feedrate", "feedrate_per_tooth"),
    ("plane_rough_milling", "WR1"): _not_negative("allowance_bottom"),
    ("side_rough_milling", "WR1"): _not_negative("allowance_side"),
    ("bottom_and_side_rough_milling", "WR1"): _not_negative("allowance_side"),
    ("bottom_and_side_rough_milling", "WR2"): _not_negative("allowance_bottom"),
    ("drilling_type_strategy", "WR1"): _needs("depth_of_start", "reduced_cut_at_start", "reduced_feed_at_start"),
    ("drilling_type_strategy", "WR2"): _needs("depth_of_end", "reduced_cut_at_end", "reduced_feed_at_end"),
    ("back_boring", "WR1"): lambda doc, n: doc.accessor(doc.one(n, "its_machine_functions"), "oriented_spindle_stop") is not None,
    ("person", "WR1"): lambda doc, n: any(doc.accessor(n, a) is not None for a in ("last_name", "first_name")),
}


def _remove_extension(root) -> etree._Element | None:
    """root 에서 mdb: 요소와 속성을 모두 떼어 낸다. 확장 블록(루트의 자식)은 돌려준다."""
    block = None
    for node in [n for n in root.iter(etree.Element) if _split(n.tag)[0] == MDB_NS]:
        parent = node.getparent()
        if parent is None:
            continue
        if parent is root and block is None and _split(node.tag)[1] == "extension":
            block = copy.deepcopy(node)
        previous = node.getprevious()
        if node.tail and node.tail.strip():         # 뒤에 붙은 글자는 표준 쪽 것이라 남긴다
            if previous is not None:
                previous.tail = (previous.tail or "") + node.tail
            else:
                parent.text = (parent.text or "") + node.tail
        parent.remove(node)
    for node in root.iter(etree.Element):
        for key in [k for k in node.attrib if _split(k)[0] == MDB_NS]:
            del node.attrib[key]
    return block


def _with_declaration(root) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + etree.tostring(root, encoding="UTF-8") + b"\n"


def strip_extension(content: bytes) -> bytes:
    """mdb: 로 시작하는 요소와 속성을 모두 떼어 낸 순수 표준 파일."""
    root = read_xml(content)
    if not is_standard_root(root.tag):
        raise StandardXmlError("표준 형식(ISO 10303-28)의 파일이 아니라 표준 부분만 남길 수 없습니다.")
    _remove_extension(root)
    etree.cleanup_namespaces(root)
    if len(root):
        root[-1].tail = "\n"
    return _with_declaration(root)


def read_document(content: bytes, allow_missing=False) -> Document:
    """표준 XML 을 읽고 검사한다. 고칠 곳은 Document.problems 에 있다.

    allow_missing 이면 빠진 필수 속성을 문제로 치지 않고 Document.missing 에만 적는다 (채우다 만 공구 템플릿).

    10303-28 이 아니거나 AP238 이면 StandardXmlError 다. XML 문법이 틀리거나 DOCTYPE 이 있으면 read_xml 이 거부한다.
    """
    root = read_xml(content)
    space, name = _split(root.tag)
    if name == TERSE_ROOT:
        raise StandardXmlError("AP238(ISO 10303-238) 형식의 STEP-NC 파일입니다. 이 시스템은 ISO 14649 정보 모델을 "
                               "ISO 10303-28 기본 바인딩으로 적은 XML 을 받습니다. CAM 에서 ISO 14649(ARM) XML 로 내보내 주세요.")
    if name != ROOT_NAME:
        raise StandardXmlError(f"ISO 10303-28 파일이 아닙니다. 루트가 {name} 입니다.")
    block = _remove_extension(root)
    doc = Document(root, block)
    if space not in COMMON_NAMESPACES:
        doc.problems.append(f"루트의 이름공간이 ISO 10303-28 의 것이 아닙니다: {space or '없음'}")
    checker = _Checker(doc, allow_missing)
    root.tag = f"{{{EXP_NS}}}{ROOT_NAME}"
    holders = []
    for child in _elements(root):
        _space, local = _split(child.tag)
        if local in ("header", "iso_10303_28_header"):
            child.tag = f"{{{EXP_NS}}}header"
            for item in _elements(child):
                item.tag = f"{{{EXP_NS}}}{_split(item.tag)[1]}"
                doc.header[_split(item.tag)[1]] = (item.text or "").strip()
        elif local == "uos":
            child.tag = f"{{{EXP_NS}}}uos"
            holders.append(child)
        else:
            doc.problems.append(f"{child.sourceline}행 {ROOT_NAME} 안에 올 수 없는 요소입니다: {local}")
    if not holders:
        doc.problems.append("자료 묶음 <uos> 가 없습니다.")
    for holder in holders:
        checker.collect_ids(holder)
    for holder in holders:
        for node in _elements(holder):
            checker.instance(node)
    checker.check_references()
    if not doc.problems and not doc.missing:
        checker.check_rules()
    if not doc.problems and not doc.missing:        # 사전으로 본 것을 XSD 로 한 번 더 본다. 두 검사가 갈리면 둘 다 의심한다
        doc.problems += _xsd_problems(_standard_xsd(), root.getroottree())
    if block is not None:
        doc.problems += _check_extension(block, doc)
    if checker.respelled:
        doc.notes.append(f"이름공간이나 대소문자가 기본 바인딩과 달라 맞춰 읽은 이름이 {checker.respelled}곳 있습니다.")
    if checker.unchecked:
        doc.notes.append("형상 모델은 안쪽까지 검사하지 않았습니다: " + ", ".join(sorted(checker.unchecked)))
    return doc


def _check_extension(block, doc: Document) -> list[str]:
    version = block.get("schema_version")
    if version != EXTENSION_VERSION:
        return [f"{block.sourceline}행 mdb:extension 의 버전을 모릅니다: {version or '없음'} (이 시스템은 {EXTENSION_VERSION})"]
    problems = _xsd_problems(_extension_xsd(), block)
    for node in block.iter(etree.Element):
        target = node.get("ref")
        if target is not None and target not in doc.ids:
            problems.append(f"{node.sourceline}행 mdb:{_split(node.tag)[1]} 이 가리키는 {target} 이(가) 파일에 없습니다.")
    return problems


# ───────────────────────── 쓰기 ─────────────────────────
@dataclass(frozen=True)
class Ref:
    """이미 적은(또는 뒤에 적을) 엔티티를 가리킨다."""
    entity: str
    id: str


@dataclass(frozen=True)
class New:
    """그 자리에 바로 적는 엔티티."""
    entity: str
    values: dict


def new(entity: str, **values) -> New:
    return New(entity, values)


def number_text(value) -> str:
    """숫자를 xs:double 로. 읽으면 같은 값이 되는 가장 짧은 글자이고, -0 은 0 으로 적는다."""
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"XML 에 적을 수 없는 숫자입니다: {value}")
    return repr(value + 0.0)


class Writer:
    """표준 파일 하나를 만든다. 속성은 사전의 순서대로 적고, None 인 값은 적지 않는다.

    빠진 필수 속성이나 규칙 위반은 여기서 막지 않는다. finish() 가 만든 파일을 다시 읽어 검사하고, 하나라도
    어긋나면 StandardXmlError 를 낸다. 그래서 검사에 떨어지는 파일은 밖으로 나가지 않는다.
    """

    def __init__(self, name: str, kind: str, main_schema: str = "milling_schema", from_nc: bool = False):
        d = dictionary()
        nsmap = {"exp": EXP_NS, "xsi": XSI_NS, "mdb": MDB_NS} | {p: d.schemas[s]["namespace"] for s, p in _PREFIXES.items()}
        self.d = d
        self.root = etree.Element(f"{{{EXP_NS}}}{ROOT_NAME}", nsmap=nsmap, version="2.0")
        header = etree.SubElement(self.root, f"{{{EXP_NS}}}header")
        for tag, text in (("name", name), ("preprocessor_version", SYSTEM_NAME),
                          ("originating_system", GENERATED_FROM_NC if from_nc else SYSTEM_NAME)):
            etree.SubElement(header, f"{{{EXP_NS}}}{tag}").text = text
        self.uos = etree.SubElement(self.root, f"{{{d.schemas[main_schema]['namespace']}}}uos", id="UOS1",
                                    express=f"urn:iso10303-28:express/{main_schema[:1].upper()}{main_schema[1:]}")
        self.extension = etree.Element(f"{{{MDB_NS}}}extension", nsmap={"mdb": MDB_NS},
                                       schema_version=EXTENSION_VERSION, kind=kind)
        if from_nc:
            self.extension.set("generated_from", "NC")

    # ── 표준 쪽 ──
    def add(self, entity: str, id: str, **values) -> Ref:
        node = self._entity(self.uos, New(entity, values))
        node.set("id", id)
        return Ref(entity, id)

    def _entity(self, parent, item: New):
        node = etree.SubElement(parent, self.d.tag(item.entity))
        attributes = self.d.attributes(item.entity)
        unknown = item.values.keys() - attributes.keys()
        if unknown:
            raise KeyError(f"{item.entity} 에 없는 속성: {sorted(unknown)}")
        for name, a in attributes.items():
            value = item.values.get(name)
            if value is None:
                continue
            self._attribute(etree.SubElement(node, binding_name(name)), a, value)
        return node

    def _attribute(self, box, a: Attribute, value):
        kind = self.d.resolve(a.type)
        if kind[0] in ("entity", "select"):
            for item in value if a.aggregate else [value]:
                if isinstance(item, Ref):
                    child = etree.SubElement(box, self.d.tag(item.entity), ref=item.id)
                    child.set(NIL, "true")
                else:
                    self._entity(box, item)
        elif a.aggregate and kind[1] == "STRING":
            for word in value:
                etree.SubElement(box, f"{{{EXP_NS}}}string-wrapper").text = str(word)
        else:
            box.text = " ".join(self._text(kind, v) for v in value) if a.aggregate else self._text(kind, value)

    @staticmethod
    def _text(kind, value) -> str:
        if kind[0] == "enum":
            return str(value)
        if kind[1] == "BOOLEAN":
            return "true" if value else "false"
        if kind[1] == "INTEGER":
            return str(int(value))
        if kind[1] in ("REAL", "NUMBER"):
            return number_text(value)
        return str(value)

    # ── 우리 쪽 ──
    def extra(self, tag: str, parent=None, text=None, **attributes):
        """확장 블록에 요소를 더한다. 값이 None 인 속성은 적지 않는다."""
        node = etree.SubElement(self.extension if parent is None else parent, f"{{{MDB_NS}}}{tag}",
                                **{k: str(v) for k, v in attributes.items() if v is not None})
        if text is not None:
            node.text = str(text)
        return node

    def to_bytes(self) -> bytes:
        root = copy.deepcopy(self.root)
        if len(self.extension) or self.extension.get("generated_from"):
            root.append(copy.deepcopy(self.extension))
        etree.cleanup_namespaces(root, keep_ns_prefixes=["exp", "xsi"])
        etree.indent(root)
        return _with_declaration(root)

    def finish(self) -> bytes:
        content = self.to_bytes()
        problems = read_document(content).problems
        if problems:
            raise StandardXmlError("표준에 맞는 파일을 만들지 못했습니다.", problems)
        return content


# ── 자주 쓰는 형상 값 ──
def point(*coordinates) -> New:
    return new("cartesian_point", name="", coordinates=coordinates)


def direction(*ratios) -> New:
    return new("direction", name="", direction_ratios=ratios)


def placement(x=0.0, y=0.0, z=0.0, axis=None, x_axis=None) -> New:
    return new("axis2_placement_3d", name="", location=point(x, y, z),
               axis=direction(*axis) if axis else None, ref_direction=direction(*x_axis) if x_axis else None)


def plane(z: float) -> New:
    """국부 좌표계의 xy 와 나란한 평면."""
    return new("plane", name="", position=placement(0.0, 0.0, z))


def polyline(points) -> New:
    return new("polyline", name="", points=[point(*p) for p in points])
