"""ISO 14649 표준 적합성 검증 (docs/iso14649_standard_conformance_plan.md 의 5계층).

  L1  EXPRESS     내보낸 파일의 엔티티 계층 · 필수 속성 · 속성의 위치 · 개수 · 열거값 · WHERE 규칙
  L2  참조        id 중복 0 · 가리키는 곳이 없는 ref 0 · 같은 공구를 여러 번 적은 곳 0 · 형상/작업 1:1
  L3  표준만 남기기  mdb 를 모두 뗀 파일이 L1 · L2 · XSD 를 통과하는지 (공구 마스터 · O1110 · 모든 형상 · 모든 공구 종류)
  L4  외부 파일    mdb 가 없는 다른 프로그램의 XML 을 등록해 단위 변환 · 원본 바이트 · 보호를 본다
  L5  회귀        이 파일이 아니라 pytest backend/tests 전체다

L1 · L2 는 앱의 검사 코드(stepnc_binding)를 쓰지 않는다. 표준 사전(JSON)만 읽어 여기서 따로 구현했다. 앱이 잘못 적고 앱의
검사도 같은 잘못을 하면 앱의 검사로는 드러나지 않기 때문이다.

실행: python backend/tests/verify_iso14649_conformance.py [--express stepnc_arm_merged.exp] [파일.xml ...]
  파일을 주면 그 파일들만 L1 · L2 · XSD 로 본다. DB 와 보관소는 쓰지 않는다 (인메모리 SQLite, 임시 폴더).
  --express 는 표준 사전을 공개된 EXPRESS 원문과 견준다. 원문은 저작권 때문에 저장소에 넣지 않았다.
"""
import argparse
import functools
import json
import math
import os
import pathlib
import re
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field

if __name__ == "__main__":                       # 시험용 DB 만 쓴다. .env 의 실험실 DB 주소를 읽지 않게 미리 막는다
    os.environ.update(DB_USER="none", DB_PASSWORD="none", DB_HOST="127.0.0.1", DB_PORT="1", DB_NAME="none")

from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(os.path.dirname(HERE))
SCHEMAS = os.path.join(PROJECT, "docs", "schemas")
for _path in (HERE, os.path.join(PROJECT, "backend")):
    if _path not in sys.path:
        sys.path.append(_path)

EXP = "{urn:oid:1.0.10303.28.2.1.1}"
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
MDB = "{urn:x-manufacturingdb:iso14649-extension:2}"


# ───────────────────────── L1: EXPRESS ─────────────────────────
@dataclass
class Found:
    problems: list = field(default_factory=list)
    counted: Counter = field(default_factory=Counter)       # 무엇을 몇 번 보았는지. 아무것도 보지 않은 통과를 가려낸다

    def bad(self, node, text):
        self.problems.append(f"{node.sourceline}행 {etree.QName(node).localname}: {text}")


class Express:
    """표준 사전(JSON)만으로 만든 검사기."""

    def __init__(self):
        with open(os.path.join(SCHEMAS, "iso14649_express_dictionary.json"), encoding="utf-8") as f:
            raw = json.load(f)
        self.types, self.known = raw["types"], raw["entities"]
        self.every = {**raw["entities"], **raw["unchecked"]}
        self.space_of = {name: raw["schemas"][e["schema"]]["namespace"] for name, e in self.every.items()}

    def parents(self, name):
        found = [name]
        for parent in self.every[name]["supertypes"]:
            found += self.parents(parent)
        return found

    def is_a(self, name, kind):
        return name in self.every and kind in self.parents(name)

    @functools.cache                                        # noqa: B019 — 프로그램이 끝날 때까지 하나만 만든다
    def attributes(self, name):
        found = {}
        for owner in reversed(self.parents(name)):
            for attribute, text in self.known.get(owner, {}).get("attributes", {}).items():
                m = re.fullmatch(r"(OPTIONAL )?(?:(?:SET|LIST) \[(\d+):(\d+|\?)\] OF )?(\w+)", text)
                found[attribute] = (bool(m[1]), None if m[2] is None else (int(m[2]), math.inf if m[3] == "?" else int(m[3])), m[4])
        return found

    @functools.cache                                        # noqa: B019
    def base(self, name):
        """형 → ('entity', {받는 엔티티}, {감싼 값의 형}) · ('enum', {값}) · ('simple', 'REAL', 0 초과인지)"""
        if name in self.every:
            return "entity", frozenset({name}), frozenset()
        text = self.types.get(name, name)
        if text.startswith("ENUMERATION"):
            return "enum", frozenset(w.strip() for w in text[text.index("(") + 1:-1].split(","))
        if text.startswith("SELECT"):
            entities, values = set(), set()
            for member in (w.strip() for w in text[text.index("(") + 1:-1].split(",")):
                inner = self.base(member)
                if inner[0] == "entity":
                    entities |= inner[1]
                    values |= inner[2]
                else:
                    values.add(member)
            return "entity", frozenset(entities), frozenset(values)
        word, _, positive = text.partition(" > ")
        return ("simple", word, bool(positive)) if word == name or word not in self.types else self.base(word)

    # ── 나무를 훑는다 ──
    def check(self, root) -> Found:
        found = Found()
        for holder in root:
            if isinstance(holder.tag, str) and etree.QName(holder).localname == "uos":
                for node in holder.iterchildren(etree.Element):
                    if node.get("id") is None:
                        found.bad(node, "자료 묶음에 바로 있는 엔티티에 id 가 없다")
                    self.entity(node, None, found)
        self.rules(root, found)
        return found

    def entity(self, node, allowed, found):
        name = etree.QName(node).localname
        name = name[:1].lower() + name[1:]
        if name not in self.every or etree.QName(node).namespace != self.space_of[name]:
            found.bad(node, "표준에 없는 엔티티이거나 이름공간이 다르다")
            return
        found.counted["엔티티"] += 1
        if allowed is not None and not any(self.is_a(name, kind) for kind in allowed):
            found.bad(node, f"이 자리에는 {', '.join(sorted(allowed))} 만 올 수 있다")
        if node.get("ref") is not None:
            return
        if self.every[name].get("abstract"):
            found.bad(node, "추상 엔티티를 그대로 썼다")
        if name not in self.known:
            found.counted["안쪽을 보지 않은 형상 엔티티"] += 1
            return
        attributes, seen = self.attributes(name), set()
        for box in node.iterchildren(etree.Element):
            local = etree.QName(box).localname
            key = local[:1].lower() + local[1:]
            if etree.QName(box).namespace or key not in attributes or not local[:1].isupper():
                found.bad(box, f"{name} 의 속성이 아니다")
                continue
            if key in seen:
                found.bad(box, "같은 속성이 두 번 있다")
            seen.add(key)
            self.attribute(box, attributes[key], found)
        for key, (optional, _count, _type) in attributes.items():
            found.counted["필수 속성"] += not optional
            if not optional and key not in seen:
                found.bad(node, f"필수 속성 {key} 이(가) 없다")

    def attribute(self, box, attribute, found):
        _optional, count, type_ = attribute
        kind = self.base(type_)
        found.counted["속성"] += 1
        children = list(box.iterchildren(etree.Element))
        if kind[0] == "entity":
            n = len(children)
            for child in children:
                local = etree.QName(child).localname
                value = next((v for v in kind[2] if local == f"{v[:1].upper()}{v[1:]}-wrapper"), None)
                if value:
                    self.word(child, (child.text or "").strip(), self.base(value), found)
                else:
                    self.entity(child, kind[1], found)
            if count is None and n != 1:
                found.bad(box, f"엔티티가 하나여야 하는데 {n}개다")
        elif count is not None:
            words = [(c.text or "").strip() for c in children] if kind[1] == "STRING" else (box.text or "").split()
            n = len(words)
            for word in words:
                self.word(box, word, kind, found)
        else:
            if children:
                found.bad(box, "값이 와야 할 자리에 요소가 있다")
            self.word(box, (box.text or "").strip(), kind, found)
            return
        if count is not None:
            found.counted["개수 제한"] += 1
            if not count[0] <= n <= count[1]:
                found.bad(box, f"개수가 {count[0]}~{count[1]} 이어야 하는데 {n}개다")

    def word(self, box, word, kind, found):
        if kind[0] == "enum":
            found.counted["열거값"] += 1
            if word not in kind[1]:
                found.bad(box, f"열거에 없는 값이다: {word}")
            return
        pattern = {"REAL": r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", "NUMBER": r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?",
                   "INTEGER": r"[+-]?\d+", "BOOLEAN": "true|false|1|0", "LOGICAL": "true|false|unknown", "STRING": "(?s).*"}[kind[1]]
        if not re.fullmatch(pattern, word):
            found.bad(box, f"{kind[1]} 로 읽을 수 없는 값이다: {word!r}")
        elif kind[2] and float(word) <= 0:
            found.bad(box, f"0 보다 커야 한다: {word}")

    # ── WHERE 규칙 ──
    def rules(self, root, found):
        ids = {n.get("id"): n for n in root.iter(etree.Element) if n.get("id") is not None}
        projects = 0

        def name_of(node):
            local = etree.QName(node).localname
            return local[:1].lower() + local[1:]

        def items(node, attribute):
            box = None if node is None else node.find(attribute[:1].upper() + attribute[1:])
            return [] if box is None else [ids.get(c.get("ref")) if c.get("ref") else c for c in box.iterchildren(etree.Element)]

        def number(node, attribute):
            box = None if node is None else node.find(attribute[:1].upper() + attribute[1:])
            try:
                return None if box is None else float(box.text)
            except (TypeError, ValueError):
                return None

        def rule(node, holds, text):
            found.counted["규칙"] += 1
            if not holds:
                found.bad(node, text)

        def holds_workplan(plan, target, depth=0):
            return depth < 50 and any(c is target or (c is not None and name_of(c) == "workplan" and holds_workplan(c, target, depth + 1))
                                      for c in items(plan, "its_elements"))

        for node in root.iter(etree.Element):
            name = name_of(node)
            if node.get("ref") or name not in self.known or etree.QName(node).namespace != self.space_of[name]:
                continue
            has = {name_of(c) for c in node.iterchildren(etree.Element)}
            projects += name == "project"
            if name == "milling_technology" and "its_adaptive_control" not in has:
                rule(node, len(has & {"cutspeed", "spindle"}) == 1, "cutspeed 와 spindle 가운데 하나만 있어야 한다 (WR1)")
                rule(node, len(has & {"feedrate", "feedrate_per_tooth"}) == 1, "feedrate 와 feedrate_per_tooth 가운데 하나만 있어야 한다 (WR2)")
            for side in ("allowance_side", "allowance_bottom"):
                if side in self.attributes(name) and name.endswith("_rough_milling"):
                    rule(node, (number(node, side) or 0) >= 0 and side in has, f"{side} 가 있어야 하고 0 이상이어야 한다")
            if self.is_a(name, "milling_machining_operation"):
                [technology], [tool] = items(node, "its_technology") or [None], items(node, "its_tool") or [None]
                per_tooth = technology is not None and technology.find("Feedrate_per_tooth") is not None
                rule(node, not per_tooth or tool is None or not self.is_a(name_of(tool), "milling_cutting_tool")
                     or tool.find("Number_of_effective_teeth") is not None, "날당 이송을 쓰는데 공구에 날 수가 없다")
            radius, diameter = number(node, "edge_radius"), number(node, "effective_cutting_diameter")
            if name == "ballnose_endmill":
                rule(node, radius is None or (diameter is not None and abs(radius - diameter / 2) < 1e-9), "edge_radius 가 직경의 절반이 아니다")
            if name == "bullnose_endmill":
                rule(node, None not in (radius, diameter) and radius < diameter / 2, "edge_radius 가 없거나 직경의 절반 이상이다")
            if name == "slot":
                ends = [name_of(e) for e in items(node, "end_conditions")]
                rule(node, len(ends) <= 1 or "loop_slot_end_type" not in ends, "loop_slot_end_type 은 혼자만 쓴다")
            if name == "workplan":
                rule(node, not holds_workplan(node, node), "workplan 이 자기 자신을 품는다")
            if name == "back_boring":
                rule(node, any(m is not None and m.find("Oriented_spindle_stop") is not None for m in items(node, "its_machine_functions")),
                     "oriented_spindle_stop 이 없다")
            if self.is_a(name, "drilling_type_strategy"):
                for end in ("start", "end"):
                    rule(node, f"depth_of_{end}" in has or not has & {f"reduced_cut_at_{end}", f"reduced_feed_at_{end}"}, f"depth_of_{end} 이 없다")
        if projects:
            rule(root, projects == 1, f"project 가 {projects}개다")
        # 계획 문서 2.2 절이 짚은 자리. 사전을 잘못 옮겼더라도 드러나게 이름을 여기에 직접 적는다
        wrong = {"machining_workingstep": ("its_toolpath", "axial_cutting_depth", "radial_cutting_depth", "its_tool", "its_technology"),
                 "workpiece": ("its_boundary_geometry", "stock_x"), "endmill": ("cutter_diameter", "flute_length"), "slot": ("width", "length")}
        for owner, names in wrong.items():
            for node in root.iter(f"{{{self.space_of[owner]}}}{owner.capitalize()}"):
                for bad in names:
                    if node.find(bad[:1].upper() + bad[1:]) is not None or node.find(bad) is not None:
                        found.bad(node, f"{bad} 은(는) 여기에 있을 수 없다")


@functools.cache
def express():
    return Express()


# ───────────────────────── L2: 참조 ─────────────────────────
def references(root) -> Found:
    found, e = Found(), express()
    elements = [n for n in root.iter(etree.Element) if not n.tag.startswith(MDB)]
    count = Counter(n.get("id") for n in elements if n.get("id") is not None)
    found.problems += [f"id {key} 가 {n}번 나온다" for key, n in count.items() if n > 1]
    ids = {n.get("id"): n for n in elements if n.get("id") is not None}
    found.counted["id"] = len(ids)

    def name_of(node):
        local = etree.QName(node).localname
        return local[:1].lower() + local[1:]

    pointed = Counter()
    for node in elements:
        ref = node.get("ref")
        if ref is None:
            if node.get(NIL) is not None:
                found.bad(node, "ref 없이 nil 이다")
            continue
        found.counted["ref"] += 1
        target = ids.get(ref)
        if target is None:
            found.bad(node, f"{ref} 이(가) 파일에 없다")
        elif not e.is_a(name_of(target), name_of(node)):
            found.bad(node, f"{ref} 은(는) {name_of(target)} 이다")
        if node.get(NIL) != "true" or len(node) or (node.text or "").strip():
            found.bad(node, "참조는 비어 있고 xsi:nil 이어야 한다")
        pointed[ref] += 1
    for node in root.iter(etree.Element):
        if node.tag.startswith(MDB) and node.get("ref") is not None:
            found.counted["mdb 의 ref"] += 1
            if node.get("ref") not in ids:
                found.bad(node, f"mdb 가 가리키는 {node.get('ref')} 이(가) 파일에 없다")

    tools = [n for n in elements if n.get("ref") is None and (e.is_a(name_of(n), "machining_tool") or name_of(n) == "touch_probe")]
    found.counted["공구"] = len(tools)
    for node in tools:
        if node.get("id") is None:
            found.bad(node, "공구를 id 없이 작업 안에 적었다")
    names = Counter(n.findtext("Its_id") for n in tools)
    found.problems += [f"공구 {name} 을(를) {n}번 적었다" for name, n in names.items() if n > 1]

    steps = [n for n in elements if n.get("ref") is None and name_of(n) == "machining_workingstep"]
    if steps:
        found.counted["워킹스텝"] = len(steps)
        operations = Counter()
        for step in steps:
            for part in ("Its_feature", "Its_operation"):
                box = step.find(part)
                if box is None or len(box) != 1:
                    found.bad(step, f"{part} 가 하나가 아니다")
            operations.update(c.get("ref") for c in step.iterfind("Its_operation/*") if c.get("ref"))
        found.problems += [f"작업 {key} 을(를) 워킹스텝 {n}개가 함께 쓴다" for key, n in operations.items() if n > 1]
        reached, waiting = set(), [n for n in elements if name_of(n) == "project" and n.get("ref") is None]
        while waiting:
            for child in waiting.pop().iter(etree.Element):
                target = ids.get(child.get("ref"))
                if target is not None and target.get("id") not in reached:
                    reached.add(target.get("id"))
                    waiting.append(target)
        for key, node in ids.items():
            if name_of(node) not in ("uos", "project") and node.getparent() is not None and name_of(node.getparent()) == "uos" and key not in reached:
                if node in tools:                       # NC 가 불러 놓고 절삭하지 않은 공구. 표준은 쓰이지 않는 인스턴스를 막지 않는다
                    found.counted["작업이 쓰지 않는 공구"] += 1
                else:
                    found.bad(node, f"{key} 을(를) project 에서 따라갈 수 없다")
    return found


# ───────────────────────── XSD ─────────────────────────
@functools.cache
def _xsd():
    return etree.XMLSchema(etree.parse(os.path.join(SCHEMAS, "v2", "iso14649_milling.xsd")))


def xsd(root) -> Found:
    found = Found(counted=Counter({"문서": 1}))
    _xsd().validate(etree.fromstring(etree.tostring(root)))
    found.problems += [f"{e.line}행 {e.message}" for e in _xsd().error_log]
    return found


def without_mdb(content: bytes) -> bytes:
    """mdb 를 떼어 낸다. 앱의 strip_extension 과 따로 구현해 둘이 같은 결과인지도 본다."""
    root = etree.fromstring(content)
    for node in list(root.iter(etree.Element)):
        if node.tag.startswith(MDB) and node.getparent() is not None:
            node.getparent().remove(node)
        for key in [k for k in node.attrib if k.startswith(MDB)]:
            del node.attrib[key]
    return etree.tostring(root)


# ───────────────────────── 검사할 자료 ─────────────────────────
def documents() -> dict:
    """{이름: 내보낸 파일}. 앱의 내보내기 함수로 만든다."""
    import plan_v2_support as support
    import tool_xml
    from tool_inserter import parse_tool_master
    rows = parse_tool_master(os.path.join(PROJECT, "docs", "tool_iso14649.csv"))
    found = {"공구 마스터 50개 (docs/tool_iso14649.csv 그대로)": tool_xml.export_tool_catalog_xml(rows),
             "공구 마스터 50개 (빈 게이지 길이 · 날장에 시험용 값)": tool_xml.export_tool_catalog_xml([support.with_test_lengths(row) for row in rows])}
    for tag in sorted(tool_xml.TAG_TO_TOOL_CLASS):
        row = tool_xml.parse_single_tool_xml(support.filled_template(tag))
        found[f"공구 종류 {tag} (모든 칸을 채운 템플릿)"] = tool_xml.export_tool_xml(row)
    for name, path in (("O0911", support.O0911), ("O0912", support.O0912), ("O1110", support.O1110)):
        found[f"공정계획 {name}"] = support.export(support.nc_text(path), tools=support.lab_tools())[1]
    for name, (nc, stock) in support.PROGRAMS.items():
        found[f"공정계획 견본 {name}"] = support.export(nc, stock=stock)[1]
    for name in (support.PLAN_SAMPLE, support.CATALOG_SAMPLE):
        with open(os.path.join(support.EXAMPLES, name), "rb") as f:
            found[f"예제 {name}"] = f.read()
    with open(support.EXTERNAL_PLAN, "rb") as f:
        found["외부 프로그램의 공정계획 (mdb 없음)"] = f.read()
    return found


@functools.cache
def _documents():
    return documents()


def over_all(check, change=lambda content: content) -> Found:
    """모든 자료에 검사 하나를 돌려 합친다."""
    total = Found()
    for name, content in _documents().items():
        found = check(etree.fromstring(change(content)))
        total.problems += [f"[{name}] {p}" for p in found.problems]
        total.counted += found.counted
        total.counted["파일"] += 1
    return total


# ───────────────────────── 계층 ─────────────────────────
def layer1():
    yield "EXPRESS 구조 · 필수 속성 · 개수 · 열거값 · WHERE 규칙", over_all(express().check)
    import tool_xml_v2
    covered, e, used = Found(), express(), Counter()
    for content in _documents().values():
        for node in etree.fromstring(content).iter(etree.Element):
            name = etree.QName(node).localname.lower()
            if name in e.known and etree.QName(node).namespace == e.space_of[name]:
                used[name] += 1
    missing = tool_xml_v2.CUTTING_TAGS - used.keys()
    covered.problems += [f"한 번도 적어 보지 않은 공구 종류: {', '.join(sorted(missing))}"] if missing else []
    covered.counted.update({"나온 엔티티 종류": len(used), "그중 절삭 공구 종류": len(tool_xml_v2.CUTTING_TAGS & used.keys())})
    yield "시험한 범위", covered


def layer2():
    yield "참조 무결성 · 공구 중복 · 형상과 작업의 1:1", over_all(references)


def layer3():
    from stepnc_binding import strip_extension
    yield "mdb 를 뗀 뒤 EXPRESS", over_all(express().check, without_mdb)
    yield "mdb 를 뗀 뒤 참조", over_all(references, without_mdb)
    yield "mdb 를 뗀 뒤 XSD", over_all(xsd, without_mdb)
    left = Found()
    for name, content in _documents().items():
        pure = strip_extension(content)
        left.counted["파일"] += 1
        if b"mdb" in pure or b"manufacturingdb:iso14649-extension" in pure:
            left.problems.append(f"[{name}] mdb 가 남아 있다")
        if etree.tostring(etree.fromstring(pure), method="c14n", exclusive=True) != \
                etree.tostring(_same_spacing(without_mdb(content)), method="c14n", exclusive=True):
            left.problems.append(f"[{name}] 앱이 뗀 것과 여기서 뗀 것이 다르다")
    yield "앱의 standard_only 출력", left
    yield "O1110 을 실제 공구 값으로 내보내면", _refused_with_real_values()


def _same_spacing(content):
    root = etree.fromstring(content)
    if len(root):
        root[-1].tail = "\n"
    return root


def _refused_with_real_values() -> Found:
    """게이지 길이를 모르는 공구가 있으면 지어내지 않고 거부하는지. 모자란 값의 목록을 자료로 남긴다."""
    import plan_v2_support as support
    from stepnc_binding import StandardXmlError
    found = Found()
    try:
        support.export(support.nc_text(support.O1110), tools=support.lab_tools(test_lengths=False))
        found.counted["모자란 값 없이 내보냄"] = 1
    except StandardXmlError as e:
        found.counted.update({f"거부 — {p}": 1 for p in e.problems})
        if not e.problems or not all("게이지 길이" in p or "날장" in p for p in e.problems):
            found.problems.append(f"모자란 값이 아닌 까닭으로 거부했다: {e.summary} {e.problems}")
    return found


def layer4():
    """외부 파일을 실제 수집기 코드로 등록한다."""
    import pytest
    from test_stepnc_xml_parser import make_shop
    for title, check in (("STEPNC_Plans/ 폴더로 등록 · 단위 변환 · 원본 바이트 · 보호", external_plan_from_folder),
                         ("대시보드 선등록 · Job 폴더에 넣은 같은 파일", external_plan_from_screen)):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, pytest.MonkeyPatch.context() as patch:
            shop = make_shop(pathlib.Path(folder), patch)
            try:
                yield title, check(shop)
            finally:
                shop.engine.dispose()


# 외부 견본의 값을 사람이 환산한 것. 파일에는 m/s · 1/s 로 적혀 있다 (주축 -50 1/s = 정회전 3000 RPM, 이송 0.01 m/s = 600 mm/min).
# 첫 워킹스텝은 절삭 속도 5 m/s · 날당 0.1 mm 로 적혀 있어 Ø63 · 5날로 환산한다
EXTERNAL_STEPS = (
    # 공구, 작업, 형상, 이송, 주축, ap, ae, 폭 · 길이 · 깊이 또는 지름 · 깊이
    (29, "plane_rough_milling", "planar_face", 5000 * 60 / (math.pi * 63) * 5 * 0.1, 5000 * 60 / (math.pi * 63), 1.0, None,
     {"width": 80.0, "length": 100.0, "depth": 1.0}),
    (6, "bottom_and_side_rough_milling", "slot", 600.0, 3000.0, 4.0, 12.0, {"width": 12.0, "length": 100.0, "depth": 4.0}),
    (6, "bottom_and_side_rough_milling", "closed_pocket", 750.0, 3600.0, 3.0, 7.2, {"width": 24.0, "length": 40.0, "depth": 6.0}),
    (6, "bottom_and_side_finish_milling", "closed_pocket", 480.0, 4500.0, 6.0, 0.2, {"width": 24.0, "length": 40.0, "depth": 6.0}),
    (11, "drilling", "round_hole", 240.0, 2400.0, None, None, {"diameter": 8.5, "depth": 29.0}))
EXTERNAL_PART = {"part_name": "BRACKET", "project_code": "Outside", "material_code": "AL6061", "material_standard": "KS D 6759",
                 "stock_x": 100.0, "stock_y": 80.0, "stock_z": 30.0, "stock_origin": "corner", "global_tolerance": 0.05}
EXTERNAL_FOLDER = "Outside/BRACKET"


def _external():
    import plan_v2_support as support
    with open(support.EXTERNAL_PLAN, "rb") as f:
        return f.read()


def _registered(shop, found, raw, stored_at):
    """등록된 네 표(part · workplan · workingstep · workplan_file_archive)를 원문의 값과 견준다. workplan_id 를 돌려준다."""
    from DB.models import Tool, Workplan
    from integrity import sha256_bytes
    from job_manager import is_protected_plan
    from parsers.stepnc_xml_parser import export_workplan_to_stepnc_xml

    def same(what, got, expected):
        found.counted["견준 값"] += 1
        if got != expected and not (isinstance(got, float) and isinstance(expected, float) and math.isclose(got, expected, rel_tol=1e-4)):
            found.problems.append(f"{what}: {got!r} (맞는 값 {expected!r})")

    ids = shop.ids()
    same("등록된 공정계획의 수", len(ids), 1)
    if len(ids) != 1:
        return None
    [plan_id] = ids
    part = shop.part("BRACKET")
    for name, value in EXTERNAL_PART.items():
        same(f"part.{name}", part[name], value)
    with shop.Session() as db:
        plan = db.get(Workplan, plan_id)
        same("workplan.process_type", plan.process_type, "milling")
        same("is_protected_plan", is_protected_plan(plan), True)
        same("내려받는 파일이 원문과 같은지", export_workplan_to_stepnc_xml(db, plan_id) == raw, True)
        t06 = db.query(Tool.tool_id).filter_by(tool_code="T06").scalar()
    steps = shop.steps(plan_id)
    same("워킹스텝의 수", len(steps), len(EXTERNAL_STEPS))
    for i, (step, (tool, operation, feature, feed, spindle, ap, ae, size)) in enumerate(zip(steps, EXTERNAL_STEPS), 1):
        for column, value in (("tool_number", tool), ("operation_type", operation), ("feature_type", feature), ("feed_rate", feed),
                              ("spindle_speed", spindle), ("radial_cutting_depth", ae), ("tool_id", t06 if tool == 6 else None)):
            same(f"workingstep {i}.{column}", step[column], value)
        if ap is not None:
            same(f"workingstep {i}.depth_of_cut", step["depth_of_cut"], ap)
        for name, value in size.items():
            same(f"workingstep {i} 형상의 {name}", step["feature_geometry"].get(name), value)
    archive = shop.archive(plan_id)
    same("workplan_file_archive 의 원문", archive["stepnc_xml_content"] == raw, True)
    same("workplan_file_archive 의 SHA-256", archive["stepnc_xml_sha256"], sha256_bytes(raw))
    same("workplan_file_archive 의 경로", archive["stepnc_xml_raw_path"], stored_at)
    same("원본 폴더의 파일", shop.raw.joinpath(*stored_at.split("/")).read_bytes() == raw, True)
    same("보관소의 파일", shop.vault.joinpath(*stored_at.split("/")).read_bytes() == raw, True)
    return plan_id


def external_plan_from_folder(shop) -> Found:
    """감시 폴더의 STEPNC_Plans/ 에 놓는다. 다시 읽거나 나중에 다른 NC 가 와도 그대로인지까지 본다."""
    from test_pipeline_two_files import NC_TEXT
    raw, found = _external(), Found()
    if b"manufacturingdb" in raw.lower():
        found.problems.append("외부 견본에 mdb 가 있다")
    stored_at = f"{EXTERNAL_FOLDER}/STEPNC_Plans/bracket.xml"
    shop.put(stored_at, raw)
    plan_id = _registered(shop, found, raw, stored_at)
    before = shop.dump()
    shop.rescan()
    if shop.dump() != before:
        found.problems.append("같은 파일을 다시 읽었더니 DB 가 바뀌었다")
    shop.put(f"{EXTERNAL_FOLDER}/J1_20261201_T06/O1234.nc", NC_TEXT)
    if _registered(shop, found, raw, stored_at) != plan_id:
        found.problems.append("나중에 온 NC 가 계획을 바꾸었다")
    return found


def external_plan_from_screen(shop) -> Found:
    """대시보드의 선등록과 같은 함수로 넣고, 같은 파일을 Job 폴더에도 넣는다."""
    import parsers.stepnc_xml_parser as reader
    raw, found = _external(), Found()
    result = reader.register_plan(raw, "bracket.xml", "Outside", "BRACKET")
    found.counted["등록 결과 " + result.outcome] = 1
    stored_at = f"{EXTERNAL_FOLDER}/STEPNC_Plans/bracket.xml"
    shop.rescan()                                                    # 보관소에는 수집기가 넣는다
    plan_id = _registered(shop, found, raw, stored_at)
    shop.put(f"{EXTERNAL_FOLDER}/J1_20261201_T06/bracket.xml", raw)
    from DB.models import Job
    with shop.Session() as db:
        jobs = [job.workplan_id for job in db.query(Job)]
    if jobs != [plan_id]:
        found.problems.append(f"Job 이 등록한 계획을 쓰지 않는다: {jobs}")
    if _registered(shop, found, raw, stored_at) != plan_id:
        found.problems.append("Job 폴더의 같은 파일이 계획을 바꾸었다")
    return found


def layers(express_file=None):
    if express_file:
        import iso14649_schema
        with open(express_file, encoding="latin-1") as f:
            compared, different = iso14649_schema.compare_with_express(f.read())
        yield "L1", "표준 사전과 공개된 EXPRESS 원문", Found([str(d) for d in different], Counter({"견준 정의": compared}))
    for name, layer in (("L1", layer1), ("L2", layer2), ("L3", layer3), ("L4", layer4)):
        for title, found in layer():
            yield name, title, found


def check_files(paths):
    for path in paths:
        with open(path, "rb") as f:
            root = etree.fromstring(f.read())
        for title, check in (("EXPRESS", express().check), ("참조", references), ("mdb 를 뗀 뒤 XSD", lambda r: xsd(etree.fromstring(without_mdb(etree.tostring(r)))))):
            yield os.path.basename(path), title, check(root)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="ISO 14649 표준 적합성 검증 (L1 ~ L4)")
    parser.add_argument("--express", metavar="파일", help="공개된 EXPRESS 원문 (stepnc_arm_merged.exp)")
    parser.add_argument("files", nargs="*", help="이 XML 파일들만 본다")
    options = parser.parse_args()
    failed = 0
    import contextlib
    import io
    results = check_files(options.files) if options.files else layers(options.express)
    while True:
        said = io.StringIO()
        with contextlib.redirect_stdout(said):                       # 수집기가 찍는 처리 기록은 실패했을 때만 보인다
            item = next(results, None)
        if item is None:
            break
        layer, title, found = item
        failed += bool(found.problems)
        print(f"[{'실패' if found.problems else '통과'}] {layer} · {title}")
        if found.counted:
            print("        " + " · ".join(f"{k} {v:,}" if v != 1 or not k.startswith("거부") else k for k, v in found.counted.items()))
        for problem in found.problems[:30]:
            print("      - " + problem)
        if len(found.problems) > 30:
            print(f"      … 외 {len(found.problems) - 30}곳")
        if found.problems and said.getvalue():
            print(said.getvalue())
    print("\n모두 통과했습니다." if not failed else f"\n{failed}개 항목이 실패했습니다.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
