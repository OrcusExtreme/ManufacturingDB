"""XML 을 읽고 해시하는 공용 헬퍼 (단일 소스).

공구 마스터 XML 과 STEP-NC 공정계획 XML 을 다루는 코드는 파서도 해시도 여기 것만 쓴다. 곳마다 따로 만들면
외부 엔티티 차단이 한 곳에서 빠지거나, 같은 공구가 계산 방법 차이로 다른 공구가 된다.

해시는 두 가지이고 서로 바꿔 쓸 수 없다 (docs/iso14649_milling_xml_guideline.md 원칙 6):

  integrity.sha256_bytes(원본 바이트)   저장한 파일이 그대로인가 (무결성). 공백 하나만 달라도 다른 값이다.
  canonical_sha256(xml)                 내용이 같은 XML 인가 (같은 공구 · 같은 계획). 보기 좋게 고쳐 쓴 차이는
                                        지우고 계산한다.

canonical_sha256 값을 무결성 칸에 넣으면 integrity_monitor 가 멀쩡한 파일을 '손상'으로 본다.
"""
import hashlib
import io
import os

from lxml import etree

# peek_root_tag 가 루트 태그를 찾아보는 앞부분. 그 앞에는 XML 선언과 설명 주석만 온다.
PEEK_BYTES = 64 * 1024


def safe_xml_parser(**options) -> etree.XMLParser:
    """외부 자료를 끌어오지 않는 lxml 파서.

    엔티티를 펼치지 않고, 네트워크와 DTD 를 읽지 않고, libxml2 의 기본 제한(지나치게 깊은 중첩 거부 등)을
    그대로 둔다. options 로 remove_blank_text 같은 것을 더할 수 있지만 이 네 가지는 바꿀 수 없다
    (같은 이름을 주면 TypeError).

    파일 크기는 제한하지 않는다. 상한(공구 마스터 5MB · 공정계획 15MB)은 read_limited 로 읽기 전에 검사한다.
    """
    return etree.XMLParser(resolve_entities=False, no_network=True, dtd_validation=False, huge_tree=False,
                           **options)


def read_limited(source, max_bytes) -> bytes:
    """파일 경로나 바이트열의 내용. max_bytes 보다 크면 읽지 않고 ValueError."""
    is_content = isinstance(source, (bytes, bytearray, memoryview))
    size = len(source) if is_content else os.path.getsize(source)
    if size > max_bytes:
        raise ValueError(f"파일이 너무 큽니다 ({size / 1024 / 1024:.1f}MB, 상한 {max_bytes / 1024 / 1024:g}MB)")
    if is_content:
        return bytes(source)
    with open(source, "rb") as f:
        return f.read()


def read_xml(xml: bytes | str, **options):
    """이 시스템이 정한 규격의 XML(공구 · 공정계획)을 읽어 루트 요소를 돌려준다.

    DOCTYPE 이 있는 문서는 ValueError 로 거부한다. 엔티티를 펼치지 않으므로 무엇이 들었는지 알 수 없는 채로
    받게 되고, 규격(XSD)은 DTD 를 쓰지 않는다. 문법이 틀리면 etree.XMLSyntaxError 다.
    """
    if isinstance(xml, str):
        # 이미 글자로 풀린 문서라, 첫 줄에 적힌 encoding 은 무시하고 UTF-8 로 읽는다
        root = etree.fromstring(xml.encode("utf-8"), safe_xml_parser(encoding="utf-8", **options))
    else:
        root = etree.fromstring(xml, safe_xml_parser(**options))
    if root.getroottree().docinfo.internalDTD is not None:
        raise ValueError("DOCTYPE(DTD) 이 있는 XML 은 받지 않습니다. <!DOCTYPE ...> 선언을 지우고 다시 넣어 주세요.")
    return root


def element_at(node, path):
    """XSD 오류의 경로(error.path)가 가리키는 태그. '/' 로 시작하면 node 의 문서 전체에서, 아니면 node 에서부터 본다. 없으면 None.

    <x:note> 처럼 접두어를 쓴 태그는 경로에도 접두어가 그대로 나온다. 접두어의 뜻을 함께 주지 않으면 XPathEvalError 가 난다.
    """
    root = node.getroottree().getroot()
    prefixes = {prefix: uri for found in root.iter(etree.Element) for prefix, uri in found.nsmap.items() if prefix}
    return next(iter(node.xpath(path, namespaces=prefixes)), None)


def read_machine_xml(source):
    """장비가 만든 XML(<WorkModel>)의 루트 요소. source 는 파일 경로나 바이트열이다.

    우리가 규격을 정한 파일이 아니라서 문법만 맞으면 받는다. 주석과 처리 명령은 빼고 돌려준다. 그래야 루트를
    차례로 볼 때 태그만 나온다 (lxml 은 주석도 자식으로 센다). 문법이 틀리면 SyntaxError(XMLSyntaxError)다.
    """
    if not isinstance(source, (bytes, bytearray, memoryview)):
        with open(source, "rb") as f:
            source = f.read()
    return etree.fromstring(bytes(source), safe_xml_parser(remove_comments=True, remove_pis=True))


def peek_root_tag(source) -> str | None:
    """XML(파일 경로 또는 바이트열)의 루트 태그 이름. 앞부분(PEEK_BYTES)만 읽는다. XML 이 아니면 None.

    어떤 종류의 XML 인지 가릴 때 쓴다 (공구 카탈로그 / 공정계획 / 장비 XML). 뒷부분이 깨졌는지는 모른다.
    """
    parser = etree.XMLPullParser(events=("start",), resolve_entities=False, no_network=True,
                                 dtd_validation=False, huge_tree=False)
    with io.BytesIO(source) if isinstance(source, (bytes, bytearray, memoryview)) else open(source, "rb") as f:
        left = PEEK_BYTES
        while left > 0:
            chunk = f.read(min(4096, left))
            if not chunk:
                break
            left -= len(chunk)
            try:
                parser.feed(chunk)
            except etree.XMLSyntaxError:
                left = 0            # 깨진 곳보다 앞에 루트가 있었으면 그 이름은 알 수 있다
            for _event, element in parser.read_events():
                return element.tag
    return None


def canonical_sha256(xml: bytes | str) -> str:
    """내용이 같은 XML 이면 같은 값이 나오는 SHA-256 (정규형 해시, 16진수 64자).

    들여쓰기 · 줄바꿈(LF/CRLF) · 속성 순서 · 빈 태그 표기(<a/> 와 <a></a>) · 인코딩 · 텍스트 앞뒤 공백은
    값에 영향을 주지 않는다. 요소 순서 · 텍스트 가운데 공백 · 숫자 표기(12.000 과 12) · 주석은 내용이라
    다르면 값도 다르다. DOCTYPE 이 있는 문서는 거부한다 (read_xml).

    strip_text=True 가 빠지면 들여쓴 XML 과 한 줄 XML 의 값이 갈린다 (C14N 은 공백 텍스트를 지우지 않는다).
    """
    tree = read_xml(xml, remove_blank_text=True).getroottree()
    return hashlib.sha256(etree.tostring(tree, method="c14n2", strip_text=True)).hexdigest()
