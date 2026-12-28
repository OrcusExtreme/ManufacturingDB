"""ISO 14649 표준 사전과 거기서 만드는 XSD (단일 소스).

docs/schemas/iso14649_express_dictionary.json 하나에 표준 엔티티의 이름 · 상위형 · 속성 · 필수 여부 · 자료형이 있다.
docs/schemas/v2/*.xsd 는 이 사전에서 ISO 10303-28 기본 바인딩 규칙으로 만들어 낸다. 손으로 고치지 않는다.

  python backend/iso14649_schema.py --write               사전에서 XSD 를 다시 만든다
  python backend/iso14649_schema.py --check               저장된 XSD 가 사전과 같은지 본다
  python backend/iso14649_schema.py --check-express 파일   사전을 EXPRESS 원본(stepnc_arm_merged.exp)과 대조한다

읽기 · 쓰기 · 적합성 검사는 stepnc_binding.py 에 있다.
"""
import argparse
import json
import re
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "docs" / "schemas"
DICTIONARY_FILE = SCHEMA_DIR / "iso14649_express_dictionary.json"
XSD_DIR = SCHEMA_DIR / "v2"
DRIVER_FILE = "iso14649_milling.xsd"            # 이 파일 하나를 열면 나머지를 끌어온다
COMMON_FILE = "iso10303_28_common.xsd"
EXTENSION_FILE = "mdb_extension.xsd"            # 우리 확장 블록. 사전에서 나오지 않고 손으로 쓴다

EXP_NS = "urn:oid:1.0.10303.28.2.1.1"           # 우리가 쓰는 10303-28 공통 이름공간
XS_NS = "http://www.w3.org/2001/XMLSchema"

SIMPLE = {"STRING": "xs:string", "REAL": "xs:double", "NUMBER": "xs:double", "INTEGER": "xs:integer",
          "BOOLEAN": "xs:boolean", "LOGICAL": "exp:logical"}

_ATTRIBUTE = re.compile(r"^(OPTIONAL )?(?:(SET|LIST) \[(\d+):(\d+|\?)\] OF )?(\w+)$")


@dataclass(frozen=True)
class Attribute:
    name: str
    optional: bool
    aggregate: str | None       # SET · LIST · None
    low: int
    high: int | None            # None 이면 상한 없음
    type: str                   # 엔티티 · 정의형 · 기본형 이름
    owner: str                  # 이 속성을 선언한 엔티티


@dataclass(frozen=True)
class Entity:
    name: str
    schema: str
    supertypes: tuple[str, ...]
    abstract: bool
    checked: bool               # False 면 이름만 알고 안쪽은 검사하지 않는다 (형상 모델)
    source: str
    rules: dict


def binding_name(express_name: str) -> str:
    """EXPRESS 이름을 10303-28 기본 바인딩의 태그 이름으로. 첫 글자만 대문자다 (its_id → Its_id)."""
    return express_name[:1].upper() + express_name[1:].lower()


class Dictionary:
    def __init__(self, data: dict):
        self.about = data["about"]
        self.schemas = data["schemas"]
        self.types = data["types"]
        self.entities: dict[str, Entity] = {}
        self._own: dict[str, tuple[Attribute, ...]] = {}
        for name, d in data["entities"].items():
            self.entities[name] = Entity(name, d["schema"], tuple(d["supertypes"]), d["abstract"], True,
                                         d["source"], d.get("rules", {}))
            self._own[name] = tuple(self._attribute(name, a, text) for a, text in d["attributes"].items())
        for name, d in data["unchecked"].items():
            self.entities[name] = Entity(name, d["schema"], tuple(d["supertypes"]), False, False, "이름만", {})
            self._own[name] = ()
        self.by_namespace = {s["namespace"]: key for key, s in self.schemas.items()}
        self._children: dict[str, list[str]] = {}
        for name, e in self.entities.items():
            for parent in e.supertypes:
                self._children.setdefault(parent, []).append(name)

    @staticmethod
    def _attribute(owner, name, text) -> Attribute:
        m = _ATTRIBUTE.match(text)
        if not m:
            raise ValueError(f"표준 사전의 {owner}.{name} 을 읽을 수 없습니다: {text!r}")
        optional, aggregate, low, high, base = m.groups()
        return Attribute(name, bool(optional), aggregate, int(low or 0), None if high in (None, "?") else int(high),
                         base, owner)

    def namespace(self, entity: str) -> str:
        return self.schemas[self.entities[entity].schema]["namespace"]

    def tag(self, entity: str) -> str:
        return f"{{{self.namespace(entity)}}}{binding_name(entity)}"

    @cache
    def ancestors(self, entity: str) -> tuple[str, ...]:
        """자기 자신을 뺀 상위형 전부. 위에서 아래 순서."""
        found: list[str] = []
        for parent in self.entities[entity].supertypes:
            for name in (*self.ancestors(parent), parent):
                if name not in found:
                    found.append(name)
        return tuple(found)

    @cache
    def attributes(self, entity: str) -> dict[str, Attribute]:
        """물려받은 것까지 포함한 속성. 상위형의 것이 먼저다."""
        return {a.name: a for name in (*self.ancestors(entity), entity) for a in self._own[name]}

    def own_attributes(self, entity: str) -> tuple[Attribute, ...]:
        return self._own[entity]

    @cache
    def descendants(self, entity: str) -> frozenset[str]:
        """자기 자신을 포함한 하위형 전부."""
        found = {entity}
        for child in self._children.get(entity, ()):
            found |= self.descendants(child)
        return frozenset(found)

    def is_kind_of(self, entity: str, ancestor: str) -> bool:
        return entity == ancestor or ancestor in self.ancestors(entity)

    def children(self, entity: str) -> tuple[str, ...]:
        return tuple(self._children.get(entity, ()))

    # ── 자료형 ──
    @cache
    def resolve(self, type_name: str) -> tuple:
        """자료형의 뜻.

        ("entity", 이름) · ("enum", (값, …)) · ("select", (("entity"|"value", 이름), …)) ·
        ("simple", 기본형, 양수만인가)
        """
        if type_name in SIMPLE:
            return "simple", type_name, False
        if type_name in self.entities:
            return "entity", type_name
        text = self.types[type_name]
        if text.startswith("ENUMERATION OF"):
            return "enum", tuple(v.strip() for v in text[text.index("(") + 1:text.rindex(")")].split(","))
        if text.startswith("SELECT"):
            members: list[tuple[str, str]] = []
            for name in (v.strip() for v in text[text.index("(") + 1:text.rindex(")")].split(",")):
                kind = self.resolve(name)
                found = kind[1] if kind[0] == "select" else (("entity" if kind[0] == "entity" else "value", name),)
                members += [m for m in found if m not in members]
            return "select", tuple(members)
        base, _, positive = text.partition(" ")
        return "simple", base, positive == "> 0"

    def allowed_entities(self, type_name: str) -> frozenset[str] | None:
        """이 자료형 자리에 올 수 있는 엔티티(추상 포함). 엔티티를 받지 않는 자료형이면 None."""
        kind = self.resolve(type_name)
        if kind[0] == "entity":
            return self.descendants(kind[1])
        if kind[0] == "select":
            names = [n for what, n in kind[1] if what == "entity"]
            return frozenset().union(*(self.descendants(n) for n in names)) if names else None
        return None


@cache
def dictionary() -> Dictionary:
    return Dictionary(json.loads(DICTIONARY_FILE.read_text(encoding="utf-8")))


# ───────────────────────── XSD 생성 ─────────────────────────
_NOTICE = "<!-- docs/schemas/iso14649_express_dictionary.json 에서 만든 파일이다. 고치지 말고 backend/iso14649_schema.py 를 다시 돌린다. -->"


def _common_xsd() -> str:
    text = "".join(f'<xs:element name="{n}" type="xs:string" minOccurs="0"/>' for n in
                   ("preprocessor_version", "originating_system", "authorization", "documentation"))
    return f'''<?xml version="1.0" encoding="UTF-8"?>
{_NOTICE}
<xs:schema xmlns:xs="{XS_NS}" xmlns:exp="{EXP_NS}" targetNamespace="{EXP_NS}" elementFormDefault="qualified">
 <xs:simpleType name="logical"><xs:restriction base="xs:string"><xs:enumeration value="true"/><xs:enumeration value="false"/><xs:enumeration value="unknown"/></xs:restriction></xs:simpleType>
 <xs:simpleType name="positive"><xs:restriction base="xs:double"><xs:minExclusive value="0"/></xs:restriction></xs:simpleType>
 <xs:complexType name="Entity"><xs:attribute name="id" type="xs:ID"/><xs:attribute name="ref" type="xs:IDREF"/><xs:attribute name="path" type="xs:NMTOKENS"/><xs:attribute name="pos" type="xs:string"/></xs:complexType>
 <xs:element name="Entity" type="exp:Entity" abstract="true" nillable="true"/>
 <xs:complexType name="Unchecked" mixed="true"><xs:complexContent mixed="true"><xs:extension base="exp:Entity"><xs:sequence><xs:any namespace="##any" processContents="skip" minOccurs="0" maxOccurs="unbounded"/></xs:sequence></xs:extension></xs:complexContent></xs:complexType>
 <xs:element name="string-wrapper" type="xs:string"/>
 <xs:complexType name="uos"><xs:sequence><xs:element ref="exp:Entity" minOccurs="0" maxOccurs="unbounded"/></xs:sequence><xs:attribute name="id" type="xs:ID"/><xs:attribute name="express" type="xs:string"/><xs:attribute name="configuration" type="xs:string"/><xs:attribute name="schemaLocation" type="xs:string"/><xs:attribute name="edo" type="xs:anyURI"/><xs:attribute name="defaultLanguage" type="xs:language"/></xs:complexType>
 <xs:element name="uos" type="exp:uos"/>
 <xs:element name="header"><xs:complexType><xs:sequence><xs:element name="name" type="xs:string" minOccurs="0"/><xs:element name="time_stamp" type="xs:dateTime" minOccurs="0"/><xs:element name="author" minOccurs="0"/><xs:element name="organization" minOccurs="0"/>{text}</xs:sequence></xs:complexType></xs:element>
 <xs:element name="iso_10303_28"><xs:complexType><xs:sequence><xs:element ref="exp:header" minOccurs="0"/><xs:element ref="exp:uos" maxOccurs="unbounded"/></xs:sequence><xs:attribute name="version" type="xs:string"/></xs:complexType></xs:element>
</xs:schema>
'''


class _XsdWriter:
    """엔티티마다 이름 머리(X-group)와 실제 요소(X)를 둔다. 자리에는 머리를 적어 하위형이 저절로 들어가게 한다."""

    def __init__(self, d: Dictionary):
        self.d = d
        self.prefix = {s: "s" + str(i) for i, s in enumerate(d.schemas, 1)}

    def q(self, entity: str, suffix: str = "") -> str:
        return f"{self.prefix[self.d.entities[entity].schema]}:{binding_name(entity)}{suffix}"

    def has_group(self, entity: str) -> bool:
        e = self.d.entities[entity]
        return e.checked and (e.abstract or bool(self.d.children(entity)))

    def head_of(self, entity: str) -> str:
        """이 엔티티가 붙을 머리. 첫 번째 상위형 쪽만 따라간다 (XSD 1.0 은 머리를 하나만 허용한다)."""
        for parent in self.d.entities[entity].supertypes[:1]:
            return self.q(parent, "-group") if self.has_group(parent) else self.head_of(parent)
        return "exp:Entity"

    def _primary_line(self, entity: str) -> set[str]:
        found, parents = {entity}, self.d.entities[entity].supertypes[:1]
        while parents:
            found.add(parents[0])
            parents = self.d.entities[parents[0]].supertypes[:1]
        return found

    def targets(self, type_name: str) -> list[str]:
        kind = self.d.resolve(type_name)
        names = [kind[1]] if kind[0] == "entity" else [n for what, n in kind[1] if what == "entity"]
        refs = []
        for name in names:
            covered = name if self.has_group(name) else None
            refs.append(self.q(name, "-group") if covered else self.q(name))
            # 두 번째 상위형으로만 이어진 하위형은 머리로 닿지 않아 하나씩 적는다
            for sub in sorted(self.d.descendants(name) - {name}):
                line = self._primary_line(sub)
                if not (covered and name in line) and not self.d.entities[sub].abstract:
                    refs.append(self.q(sub))
        return list(dict.fromkeys(refs))

    def accessor(self, a: Attribute) -> str:
        kind = self.d.resolve(a.type)
        name = binding_name(a.name)
        least = ' minOccurs="0"' if a.optional else ""
        if kind[0] in ("entity", "select"):
            refs = [f'<xs:element ref="{r}"/>' for r in self.targets(a.type)]
            if kind[0] == "select":
                refs += [self._wrapper(n) for what, n in kind[1] if what == "value"]
            low, high = (a.low, "unbounded" if a.high is None else a.high) if a.aggregate else (1, 1)
            return (f'<xs:element name="{name}"{least}><xs:complexType><xs:choice minOccurs="{low}" maxOccurs="{high}">'
                    + "".join(refs) + "</xs:choice></xs:complexType></xs:element>")
        if kind[0] == "enum":
            return f'<xs:element name="{name}"{least}>{self._enum(kind[1])}</xs:element>'
        base = "exp:positive" if kind[2] else SIMPLE[kind[1]]
        if not a.aggregate:
            return f'<xs:element name="{name}" type="{base}"{least}/>'
        high = "" if a.high is None else str(a.high)
        if kind[1] == "STRING":         # 글자 목록은 빈칸으로 나눌 수 없어 하나씩 감싼다
            return (f'<xs:element name="{name}"{least}><xs:complexType><xs:sequence><xs:element ref="exp:string-wrapper" '
                    f'minOccurs="{a.low}" maxOccurs="{high or "unbounded"}"/></xs:sequence></xs:complexType></xs:element>')
        most = f'<xs:maxLength value="{high}"/>' if high else ""
        return (f'<xs:element name="{name}"{least}><xs:simpleType><xs:restriction><xs:simpleType><xs:list itemType="{base}"/>'
                f'</xs:simpleType><xs:minLength value="{a.low}"/>{most}</xs:restriction></xs:simpleType></xs:element>')

    @staticmethod
    def _enum(values) -> str:
        return ('<xs:simpleType><xs:restriction base="xs:string">'
                + "".join(f'<xs:enumeration value="{v}"/>' for v in values) + "</xs:restriction></xs:simpleType>")

    def _wrapper(self, type_name: str) -> str:
        kind = self.d.resolve(type_name)
        name = f"{binding_name(type_name)}-wrapper"
        if kind[0] == "enum":
            return f'<xs:element name="{name}">{self._enum(kind[1])}</xs:element>'
        return f'<xs:element name="{name}" type="{"exp:positive" if kind[2] else SIMPLE[kind[1]]}"/>'

    def schema(self, key: str) -> str:
        body = [' <xs:element name="uos" type="exp:uos" substitutionGroup="exp:uos"/>']
        for name, e in self.d.entities.items():
            if e.schema != key:
                continue
            tag, head = binding_name(name), self.head_of(name)
            if not e.checked:
                body.append(f' <xs:element name="{tag}" type="exp:Unchecked" nillable="true" substitutionGroup="{head}"/>')
                continue
            if self.has_group(name):
                body.append(f' <xs:element name="{tag}-group" type="exp:Entity" abstract="true" nillable="true" substitutionGroup="{head}"/>')
                head = self.q(name, "-group")
            if e.abstract:
                continue
            accessors = "\n   ".join(self.accessor(a) for a in self.d.attributes(name).values())
            body.append(f' <xs:element name="{tag}" type="{self.q(name)}" nillable="true" substitutionGroup="{head}"/>')
            inner = f"<xs:all>\n   {accessors}\n  </xs:all>" if accessors else ""
            body.append(f' <xs:complexType name="{tag}"><xs:complexContent><xs:extension base="exp:Entity">{inner}</xs:extension></xs:complexContent></xs:complexType>')
        text = "\n".join(body)
        others = [s for s in self.d.schemas if s != key and re.search(rf'"{self.prefix[s]}:', text)]
        prefixes = " ".join(f'xmlns:{self.prefix[s]}="{self.d.schemas[s]["namespace"]}"' for s in (key, *others))
        imports = "\n".join(f' <xs:import namespace="{self.d.schemas[s]["namespace"]}" schemaLocation="{s}.xsd"/>' for s in others)
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n{_NOTICE}\n'
                f'<xs:schema xmlns:xs="{XS_NS}" xmlns:exp="{EXP_NS}" {prefixes} targetNamespace="{self.d.schemas[key]["namespace"]}" elementFormDefault="unqualified">\n'
                f' <xs:annotation><xs:documentation>{self.d.schemas[key]["standard"]} {key}, ISO 10303-28 기본 바인딩</xs:documentation></xs:annotation>\n'
                f' <xs:import namespace="{EXP_NS}" schemaLocation="{COMMON_FILE}"/>\n'
                + (imports + "\n" if imports else "") + text + "\n</xs:schema>\n")


def generate_xsd() -> dict[str, str]:
    """사전에서 만든 XSD. {파일 이름: 내용}"""
    d = dictionary()
    writer = _XsdWriter(d)
    files = {COMMON_FILE: _common_xsd()}
    files |= {f"{key}.xsd": writer.schema(key) for key in d.schemas}
    files[DRIVER_FILE] = (f'<?xml version="1.0" encoding="UTF-8"?>\n{_NOTICE}\n<xs:schema xmlns:xs="{XS_NS}">\n'
                          f' <xs:import namespace="{EXP_NS}" schemaLocation="{COMMON_FILE}"/>\n'
                          + "".join(f' <xs:import namespace="{s["namespace"]}" schemaLocation="{key}.xsd"/>\n'
                                    for key, s in d.schemas.items()) + "</xs:schema>\n")
    return files


def write_xsd() -> list[Path]:
    XSD_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in generate_xsd().items():
        path = XSD_DIR / name
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def stale_xsd() -> list[str]:
    """사전과 다른(또는 없는) XSD 파일 이름. 비어 있어야 정상이다."""
    return [name for name, text in generate_xsd().items()
            if not (XSD_DIR / name).is_file() or (XSD_DIR / name).read_text(encoding="utf-8") != text]


# ───────────────────────── EXPRESS 원본과 대조 ─────────────────────────
def read_express(text: str) -> dict[str, dict]:
    """EXPRESS 의 ENTITY 선언. {이름: {supertypes, abstract, attributes{이름: (필수가 아닌가, 자료형, 238 이 더했나)}}}"""
    found = {}
    for m in re.finditer(r"(?is)\bENTITY\s+(\w+)(.*?)END_ENTITY\s*;", text):
        name, body = m.group(1).lower(), m.group(2)
        head, _, rest = body.partition(";")
        sup = re.search(r"(?is)SUBTYPE\s+OF\s*\(([^)]*)\)", head)
        rest = re.split(r"(?im)^\s*(?:WHERE|DERIVE|INVERSE|UNIQUE)\b", rest, maxsplit=1)[0]
        rest = re.sub(r"(?s)\(\*(.*?)\*\)", lambda k: "--" + k[1].replace("\n", " ") if "238" in k[1] else "", rest)
        attributes = {}
        for a in re.finditer(r"(?im)^\s*(\w+(?:\s*,\s*\w+)*)\s*:\s*(OPTIONAL\s+)?([^;]*);([^\n]*)", rest):
            for one in a.group(1).split(","):
                attributes[one.strip().lower()] = (bool(a.group(2)), re.sub(r"\s+", " ", a.group(3)).strip().lower(),
                                                   "ADDED BY 10303-238" in a.group(4))
        found[name] = {"supertypes": tuple(s.strip().lower() for s in sup.group(1).split(",")) if sup else (),
                       "abstract": bool(re.search(r"(?i)\bABSTRACT\b", head)), "attributes": attributes}
    return found


def compare_with_express(text: str) -> tuple[int, list[str]]:
    """사전에서 출처가 ARM 인 엔티티를 원본과 하나씩 맞춰 본다. (대조한 엔티티 수, 다른 점)

    ISO 본문으로 고친 엔티티와 238 이 느슨하게 했다고 표시된 속성은 일부러 다르므로 세지 않는다.
    """
    d, source = dictionary(), read_express(text)
    # 표시는 같은 줄에 있거나("RELAXED BY") 바로 다음 줄에 있다("THE OPTIONAL QUALIFICATION ADDED BY")
    relaxed = {name: set(re.findall(r"(?im)^\s*(\w+)\s*:.*(?:RELAXED BY 10303-238|\n\s*--.*OPTIONAL QUALIFICATION ADDED BY 10303-238)", body))
               for name, body in ((m.group(1).lower(), m.group(2)) for m in
                                  re.finditer(r"(?is)\bENTITY\s+(\w+)(.*?)END_ENTITY\s*;", text))}
    compared, differences = 0, []
    for name, e in d.entities.items():
        if not e.checked or e.source != "ARM":
            continue
        theirs = source.get(name)
        if theirs is None:
            differences.append(f"{name}: 원본에 없습니다")
            continue
        compared += 1
        if set(theirs["supertypes"]) != set(e.supertypes):
            differences.append(f"{name}: 상위형이 다릅니다 (사전 {e.supertypes}, 원본 {theirs['supertypes']})")
        if theirs["abstract"] != e.abstract:
            differences.append(f"{name}: 추상 여부가 다릅니다")
        ours = {a.name: a for a in d.own_attributes(name)}
        original = {k: v for k, v in theirs["attributes"].items() if not v[2]}
        for missing in original.keys() ^ ours.keys():
            differences.append(f"{name}.{missing}: 한쪽에만 있습니다")
        for key in original.keys() & ours.keys():
            if key in relaxed.get(name, ()):
                continue
            a, (optional, type_text, _) = ours[key], original[key]
            many = re.match(r"(set|list)\s*\[\s*(\d+)\s*:\s*(\d+|\?)\s*\]\s*of\s+(\w+)$", type_text)
            shape = (many[1].upper(), int(many[2]), None if many[3] == "?" else int(many[3]), many[4]) if many else (None, 0, None, type_text)
            if (a.optional, a.aggregate, a.low, a.high, a.type.lower()) != (optional, *shape):
                differences.append(f"{name}.{key}: 자료형이 다릅니다 (원본 {'OPTIONAL ' if optional else ''}{type_text})")
    return compared, differences


def main() -> int:
    parser = argparse.ArgumentParser(description="ISO 14649 표준 사전과 XSD")
    parser.add_argument("--write", action="store_true", help="사전에서 docs/schemas/v2 의 XSD 를 다시 만든다")
    parser.add_argument("--check", action="store_true", help="저장된 XSD 가 사전과 같은지 본다")
    parser.add_argument("--check-express", metavar="파일", help="사전을 EXPRESS 원본과 대조한다")
    args = parser.parse_args()
    if args.write:
        print(f"XSD {len(write_xsd())}개를 만들었습니다: {XSD_DIR}")
    failed = False
    if args.check:
        stale = stale_xsd()
        failed |= bool(stale)
        print("XSD 가 사전과 다릅니다: " + ", ".join(stale) if stale else "XSD 가 사전과 같습니다.")
    if args.check_express:
        compared, differences = compare_with_express(Path(args.check_express).read_text(encoding="latin-1"))
        failed |= bool(differences)
        print(f"엔티티 {compared}개를 대조했고 다른 점은 {len(differences)}개입니다.")
        for line in differences:
            print("  " + line)
    if not (args.write or args.check or args.check_express):
        parser.print_help()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
