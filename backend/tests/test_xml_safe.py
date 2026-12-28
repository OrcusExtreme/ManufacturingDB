"""공용 XML 파서 · 정규형 해시 (backend/xml_safe.py) — docs/iso14649_milling_xml_guideline.md P0-3 의 규칙을 고정한다.

여기서 정한 값이 나중에 DB 신원(workplan.nc_hash = 'XML:' + 앞 16자리)이 된다. 계산 방법이 조용히 바뀌면
이미 등록된 계획이 전부 '다른 계획'이 되므로, 해시 값 자체도 하나 적어 둔다.

실제 MySQL · 외부 네트워크는 쓰지 않는다 (네트워크 차단 확인은 이 PC 안의 임시 포트로 한다).
"""
import hashlib
import http.server
import os
import re
import sys
import threading
import xml.etree.ElementTree as ET

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from integrity import sha256_bytes, verify_content
from xml_safe import (PEEK_BYTES, canonical_sha256, element_at, peek_root_tag, read_limited, read_machine_xml, read_xml,
                      safe_xml_parser)

EXAMPLES = os.path.join(os.path.dirname(backend_dir), "docs", "schemas", "examples")

TOOL = """<?xml version="1.0" encoding="UTF-8"?>
<endmill schema_version="1.0" domain="MILLING">
  <identification>
    <tool_code>T06</tool_code>
    <manufacturer>WIDIN</manufacturer>
  </identification>
  <geometry unit="mm" angle_unit="deg">
    <cutter_diameter>12</cutter_diameter>
    <number_of_teeth>3</number_of_teeth>
  </geometry>
  <shopfloor>
    <memo>플랫 엔드밀, 날장 32mm</memo>
  </shopfloor>
</endmill>
"""
# 위 공구의 정규형: 선언 없음 · 속성 이름순 · 요소 사이 공백 없음. canonical_sha256 은 이 글자의 SHA-256 이다.
TOOL_CANONICAL = (
    '<endmill domain="MILLING" schema_version="1.0">'
    '<identification><tool_code>T06</tool_code><manufacturer>WIDIN</manufacturer></identification>'
    '<geometry angle_unit="deg" unit="mm">'
    '<cutter_diameter>12</cutter_diameter><number_of_teeth>3</number_of_teeth></geometry>'
    '<shopfloor><memo>플랫 엔드밀, 날장 32mm</memo></shopfloor>'
    '</endmill>'
)
TOOL_HASH = hashlib.sha256(TOOL_CANONICAL.encode("utf-8")).hexdigest()


def _read(name):
    with open(os.path.join(EXAMPLES, name), "rb") as f:
        return f.read()


def _one_line(data):
    root = etree.fromstring(data, etree.XMLParser(remove_blank_text=True))
    return etree.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True)


def _attributes_reversed(data):
    root = etree.fromstring(data)
    for element in root.iter(etree.Element):
        items = list(element.attrib.items())
        element.attrib.clear()
        for key, value in reversed(items):
            element.set(key, value)
    return etree.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True)


DOCUMENTS = {
    "공구 하나": lambda: TOOL.encode("utf-8"),
    "공구 카탈로그 예제": lambda: _read("tool_catalog_milling_sample.xml"),
    "공정계획 예제": lambda: _read("milling_plan_O0911_sample.xml"),
}


# ---------------------------------------------------------------------------
# 정규형 해시: 보기만 다른 파일은 같은 값
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("document", DOCUMENTS)
def test_same_content_in_four_layouts_has_one_hash(document):
    indented = DOCUMENTS[document]()                                         # ① 들여쓰기 2칸
    layouts = {
        "① 들여쓰기 2칸": indented,
        "② 한 줄": _one_line(indented),
        "③ 속성 순서 변경": _attributes_reversed(indented),
        "④ CRLF 줄바꿈": indented.replace(b"\n", b"\r\n"),
    }
    assert b"\r\n" not in indented
    assert len(set(layouts.values())) == 4, "네 파일의 바이트가 서로 달라야 이 시험이 의미가 있다"
    assert len({canonical_sha256(data) for data in layouts.values()}) == 1


@pytest.mark.parametrize("document", DOCUMENTS)
def test_default_c14n_would_not_be_enough(document):
    """strip_text=True 가 필요한 이유. 이 시험이 실패하면(기본 옵션도 같아지면) 규칙을 다시 볼 수 있다."""
    indented = DOCUMENTS[document]()
    for method in ("c14n", "c14n2"):
        plain = [etree.tostring(etree.fromstring(data), method=method)
                 for data in (indented, _one_line(indented))]
        assert plain[0] != plain[1]


def test_hash_value_is_pinned():
    """lxml 을 올렸을 때 정규형이 바뀌면 여기서 먼저 드러난다 (이미 저장된 신원과 어긋난다는 뜻이다)."""
    assert canonical_sha256(TOOL) == TOOL_HASH
    assert canonical_sha256('<b  z="1" a="2"><c/> <d> x </d></b>') == \
        hashlib.sha256(b'<b a="2" z="1"><c></c><d>x</d></b>').hexdigest()                 # 빈 태그는 여닫이로 적는다


def test_encoding_and_text_input_do_not_matter():
    body = '<endmill domain="MILLING"><memo>날장 32mm</memo></endmill>'
    expected = canonical_sha256(body)
    assert canonical_sha256(body.encode("utf-8")) == expected
    assert canonical_sha256(b"\xef\xbb\xbf" + body.encode("utf-8")) == expected       # 메모장이 붙이는 BOM
    assert canonical_sha256("\ufeff" + body) == expected
    declared = '<?xml version="1.0" encoding="EUC-KR"?>' + body
    assert canonical_sha256(declared.encode("euc-kr")) == expected
    assert canonical_sha256(declared) == expected                                     # 이미 풀린 글자면 선언을 무시


# ---------------------------------------------------------------------------
# 정규형 해시: 내용이 다르면 다른 값
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("before, after", [
    ("<cutter_diameter>12</cutter_diameter>", "<cutter_diameter>12.000</cutter_diameter>"),
    ("<cutter_diameter>12</cutter_diameter>", "<cutter_diameter>10</cutter_diameter>"),
    ("플랫 엔드밀, 날장 32mm", "플랫 엔드밀,  날장 32mm"),
    ("플랫 엔드밀, 날장 32mm", "플랫 엔드밀,\n날장 32mm"),
    ('domain="MILLING"', 'domain="COMMON"'),
    ("    <manufacturer>WIDIN</manufacturer>\n", ""),
    ("    <manufacturer>WIDIN</manufacturer>\n", "    <manufacturer/>\n"),
    ("  <shopfloor>", "  <!-- 2026-12-24 실측 -->\n  <shopfloor>"),
], ids=["12→12.000", "다른 치수", "가운데 공백", "가운데 줄바꿈", "속성 값", "태그 없음", "빈 태그", "주석"])
def test_content_change_changes_the_hash(before, after):
    assert before in TOOL
    assert canonical_sha256(TOOL.replace(before, after)) != TOOL_HASH


def test_element_order_is_content():
    assert canonical_sha256("<a><x/><y/></a>") != canonical_sha256("<a><y/><x/></a>")


def test_edge_spaces_are_not_content():
    """<memo> · <note> 의 앞뒤 공백에는 의미가 없다 (가이드라인 P1.3-3)."""
    padded = TOOL.replace("<memo>플랫 엔드밀, 날장 32mm</memo>", "<memo>\n      플랫 엔드밀, 날장 32mm\n    </memo>")
    assert padded != TOOL
    assert canonical_sha256(padded) == TOOL_HASH


# ---------------------------------------------------------------------------
# 원본 바이트 해시(무결성)와는 다른 값이다
# ---------------------------------------------------------------------------
def test_canonical_hash_must_not_be_used_for_integrity():
    data = TOOL.encode("utf-8")
    assert verify_content(data, sha256_bytes(data)).ok is True
    assert verify_content(data, canonical_sha256(data)).ok is False                   # 멀쩡한 파일이 '손상'이 된다
    assert sha256_bytes(data) != sha256_bytes(data.replace(b"\n", b"\r\n"))


# ---------------------------------------------------------------------------
# 외부 자료 차단
# ---------------------------------------------------------------------------
@pytest.fixture
def local_web():
    """요청 경로를 기록하는 임시 웹 서버 (127.0.0.1)."""
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'<!ENTITY x "LEAKED">')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", hits
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_external_file_entity_is_never_read(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    payload = f'<!DOCTYPE a [<!ENTITY x SYSTEM "{secret.as_uri()}">]><a><memo>&x;</memo></a>'.encode("utf-8")
    root = etree.fromstring(payload, safe_xml_parser())
    assert b"TOP-SECRET" not in etree.tostring(root.getroottree())
    assert "TOP-SECRET" not in "".join(t for t in root.itertext() if isinstance(t, str))
    with pytest.raises(ValueError, match="DOCTYPE"):
        canonical_sha256(payload)


def test_no_network_request_is_made(local_web):
    base, hits = local_web
    for payload in (
        f'<!DOCTYPE a SYSTEM "{base}/a.dtd"><a>1</a>',
        f'<!DOCTYPE a [<!ENTITY x SYSTEM "{base}/x.txt">]><a>&x;</a>',
        f'<!DOCTYPE a [<!ENTITY % p SYSTEM "{base}/p.dtd"> %p;]><a>1</a>',
    ):
        try:
            etree.fromstring(payload.encode("utf-8"), safe_xml_parser())
        except etree.XMLSyntaxError:
            pass                                                                      # 거부해도 된다. 요청만 없으면 된다
        with pytest.raises((ValueError, etree.XMLSyntaxError)):
            canonical_sha256(payload)
    assert hits == []


def test_entity_bomb_is_rejected():
    levels = "".join(f'<!ENTITY a{i} "{("&a%d;" % (i - 1)) * 10}">' for i in range(1, 10))
    bomb = f'<!DOCTYPE a [<!ENTITY a0 "ha">{levels}]><a>&a9;</a>'
    with pytest.raises((ValueError, etree.XMLSyntaxError)):
        canonical_sha256(bomb)


def test_deep_nesting_is_rejected():
    with pytest.raises(etree.XMLSyntaxError):
        canonical_sha256("<a>" * 1000 + "</a>" * 1000)


@pytest.mark.parametrize("option", ["resolve_entities", "no_network", "dtd_validation", "huge_tree"])
def test_safety_options_cannot_be_overridden(option):
    with pytest.raises(TypeError):
        safe_xml_parser(**{option: True})


@pytest.mark.parametrize("broken", ["", "   ", "<a><b></a>", "<a>", "None"])
def test_broken_xml_raises_syntax_error(broken):
    with pytest.raises(etree.XMLSyntaxError):
        canonical_sha256(broken)


def test_doctype_is_refused_before_anyone_uses_the_content():
    """엔티티를 펼치지 않으므로 그 자리의 값이 조용히 비게 된다. 받지 않고 알린다."""
    for data in ("<!DOCTYPE a><a/>", b'<!DOCTYPE a [<!ENTITY x "1">]><a>&x;</a>'):
        for read in (read_xml, canonical_sha256):
            with pytest.raises(ValueError, match="DOCTYPE"):
                read(data)


# ---------------------------------------------------------------------------
# 읽기 전에 거르기: 크기와 종류
# ---------------------------------------------------------------------------
def test_size_is_checked_before_reading(tmp_path, monkeypatch):
    path = tmp_path / "a.xml"
    path.write_bytes(b"x" * 100)
    assert read_limited(str(path), 100) == read_limited(b"x" * 100, 100) == read_limited(bytearray(b"x" * 100), 100)
    for source in (str(path), b"x" * 100):
        with pytest.raises(ValueError, match="파일이 너무 큽니다"):
            read_limited(source, 99)
    monkeypatch.setattr("builtins.open", lambda *a, **k: pytest.fail("큰 파일을 열었다"))
    with pytest.raises(ValueError, match="상한 5MB"):
        monkeypatch.setattr(os.path, "getsize", lambda p: 6 * 1024 * 1024)
        read_limited(str(path), 5 * 1024 * 1024)


@pytest.mark.parametrize("data, tag", [
    (b'<?xml version="1.0"?>\n<!-- <tool_catalog> -->\n<?pi x?><milling_process_plan a="1"><x>', "milling_process_plan"),
    ("\ufeff<tool_catalog/>".encode("utf-8"), "tool_catalog"),
    ('<?xml version="1.0" encoding="UTF-16"?><WorkModel/>'.encode("utf-16"), "WorkModel"),
    (b"<tool_catalog><endmill></tool_catalog>", "tool_catalog"),            # 뒷부분이 깨진 것은 여기서 알 수 없다
    (b'<tool_catalog xmlns="urn:x"/>', "{urn:x}tool_catalog"),
    (b"", None), (b"tool_code,manufacturer\nT01,YG-1\n", None), (b"\x00\x01PK", None), (b"<!-- x -->", None),
], ids=["선언과 주석 뒤", "BOM", "UTF-16", "뒤가 깨짐", "이름공간", "빈 파일", "CSV", "바이너리", "주석뿐"])
def test_root_tag_tells_what_kind_of_file_it_is(tmp_path, data, tag):
    path = tmp_path / "file.xml"
    path.write_bytes(data)
    assert peek_root_tag(str(path)) == peek_root_tag(data) == peek_root_tag(bytearray(data)) == tag


def test_only_the_beginning_of_a_file_is_read(tmp_path, monkeypatch):
    """수집기는 감시 폴더의 모든 XML 에 이것을 부른다. 수십 MB 파일이라도 앞부분만 읽는다."""
    path, read = tmp_path / "big.xml", []

    class Counting:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def read(self, size):
            read.append(size)
            return self.f.read(size)

    real_open = open
    monkeypatch.setattr("builtins.open", lambda *a, **k: Counting(real_open(*a, **k)))
    with real_open(path, "wb") as f:
        f.write(b"<WorkModel>" + b"<a>1</a>" * 200_000 + b"</WorkModel>")
    assert peek_root_tag(str(path)) == "WorkModel" and sum(read) == 4096
    read.clear()
    with real_open(path, "wb") as f:                                 # 앞부분에 루트가 없으면 끝까지 찾지 않는다
        f.write(b"<!--" + b"x" * (2 * PEEK_BYTES) + b"--><WorkModel/>")
    assert peek_root_tag(str(path)) is None and sum(read) == PEEK_BYTES


# ---------------------------------------------------------------------------
# 장비 XML (<WorkModel>): 표준 라이브러리로 읽던 때와 같은 것을 돌려준다
# ---------------------------------------------------------------------------
WORK_MODEL = """<?xml version="1.0" encoding="utf-8"?>
<!-- 머리말 -->
<?machine v1?>
<WorkModel xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <!-- 주석이 자식으로 나오면 태그를 문자열로 다루는 코드가 멈춘다 -->
  <ProgramName>O0911<!-- 가운데 주석 -->.nc</ProgramName>
  <StartTime>2026-09-11T10:20:30.1234567+09:00</StartTime>
  <Empty/><Blank></Blank><Nil xsi:nil="true"/>
  <ToolNumbers><int>6</int><?pi?><int>1</int></ToolNumbers>
  <NcCode>G01 X1. Y2. &lt;&amp;&gt; <![CDATA[(괄호 <주석>)]]></NcCode>
</WorkModel>
"""


def _shape(element):
    return element.tag, element.text or "", element.tail or "", dict(element.attrib), [_shape(e) for e in element]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_machine_xml_reads_the_same_as_before(tmp_path, encoding):
    data = WORK_MODEL.replace("utf-8", "utf-16" if encoding == "utf-16" else "utf-8").encode(encoding)
    path = tmp_path / "O0911.xml"
    path.write_bytes(data)
    expected = _shape(ET.fromstring(data))
    assert _shape(read_machine_xml(data)) == _shape(read_machine_xml(str(path))) == expected
    assert read_machine_xml(data).findtext("ProgramName") == "O0911.nc"


@pytest.mark.parametrize("xml, path, tag", [
    ('<a><b/><b><c/></b></a>', "/a/b[2]/c", "c"),
    ('<a><x:b xmlns:x="urn:x"><x:c/></x:b></a>', "/a/x:b/x:c", "{urn:x}c"),                # 접두어를 안에서 정했다
    ('<a xmlns="urn:x"><b/></a>', "/*/*[1]", "{urn:x}b"),
    ('<a><b/></a>', "/a/z", None),
])
def test_the_tag_an_error_points_to(xml, path, tag):
    root = read_xml(xml)
    found = element_at(root, path)
    assert (found is not None and found.tag or None) == tag
    if tag == "c":
        assert element_at(root[1], "./c") is found                                # 태그에서 시작하는 경로


def test_broken_machine_xml_is_still_a_syntax_error(tmp_path):
    """부르는 쪽(xml_parser · compare_xml_tdms)은 SyntaxError 로 잡는다. ET.ParseError 도 그 하위였다."""
    path = tmp_path / "x.xml"
    for data in (b"", b"<WorkModel>", b"text"):
        path.write_bytes(data)
        for source in (data, str(path)):
            with pytest.raises(SyntaxError):
                read_machine_xml(source)


def test_no_code_reads_xml_with_the_standard_library():
    """외부 엔티티 차단이 한 곳에서 빠지지 않게, 파서는 xml_safe 것만 쓴다."""
    project, found = os.path.dirname(backend_dir), []
    for top in ("backend", "frontend", "tools", "installer"):
        for folder, dirs, names in os.walk(os.path.join(project, top)):
            dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
            for name in names:
                if name.endswith(".py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        if re.search(r"\bxml\.(etree|dom|sax)\b", f.read()):
                            found.append(name)
    assert found == []
