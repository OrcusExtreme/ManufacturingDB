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

from lxml import etree


def safe_xml_parser(**options) -> etree.XMLParser:
    """외부 자료를 끌어오지 않는 lxml 파서.

    엔티티를 펼치지 않고, 네트워크와 DTD 를 읽지 않고, libxml2 의 기본 제한(지나치게 깊은 중첩 거부 등)을
    그대로 둔다. options 로 remove_blank_text 같은 것을 더할 수 있지만 이 네 가지는 바꿀 수 없다
    (같은 이름을 주면 TypeError).

    파일 크기는 제한하지 않는다. 상한(공구 마스터 5MB · 공정계획 15MB)은 부르는 쪽이 읽기 전에 검사한다.
    """
    return etree.XMLParser(resolve_entities=False, no_network=True, dtd_validation=False, huge_tree=False,
                           **options)


def canonical_sha256(xml: bytes | str) -> str:
    """내용이 같은 XML 이면 같은 값이 나오는 SHA-256 (정규형 해시, 16진수 64자).

    들여쓰기 · 줄바꿈(LF/CRLF) · 속성 순서 · 빈 태그 표기(<a/> 와 <a></a>) · 인코딩 · 텍스트 앞뒤 공백은
    값에 영향을 주지 않는다. 요소 순서 · 텍스트 가운데 공백 · 숫자 표기(12.000 과 12) · 주석은 내용이라
    다르면 값도 다르다.

    strip_text=True 가 빠지면 들여쓴 XML 과 한 줄 XML 의 값이 갈린다 (C14N 은 공백 텍스트를 지우지 않는다).

    DOCTYPE 이 있는 문서는 ValueError 로 거부한다. 엔티티를 펼치지 않으므로 무엇이 들었는지 알 수 없는 채로
    해시하게 되고, 이 시스템의 XML 규격(XSD)은 DTD 를 쓰지 않는다. 문법이 틀리면 etree.XMLSyntaxError 다.
    """
    if isinstance(xml, str):
        # 이미 글자로 풀린 문서라, 첫 줄에 적힌 encoding 은 무시하고 UTF-8 로 읽는다
        root = etree.fromstring(xml.encode("utf-8"), safe_xml_parser(remove_blank_text=True, encoding="utf-8"))
    else:
        root = etree.fromstring(xml, safe_xml_parser(remove_blank_text=True))
    tree = root.getroottree()
    if tree.docinfo.internalDTD is not None:
        raise ValueError("DOCTYPE(DTD) 이 있는 XML 은 받지 않습니다. <!DOCTYPE ...> 선언을 지우고 다시 넣어 주세요.")
    return hashlib.sha256(etree.tostring(tree, method="c14n2", strip_text=True)).hexdigest()
