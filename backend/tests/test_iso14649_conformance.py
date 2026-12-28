"""ISO 14649 표준 적합성 검증을 pytest 로 돌린다 (docs/iso14649_standard_conformance_plan.md 의 5계층).

  * verify_iso14649_conformance.py 의 L1 ~ L4 가 모두 통과하는지
  * 그 검사기와 앱의 검사기(stepnc_binding)가 틀린 파일을 실제로 잡아내는지. 맞는 파일을 한 군데씩 망가뜨려 본다
  * 만들어 두는 파일(XSD · 빈 템플릿 · 예제)이 코드와 같은지
"""
import os
import sys

import pytest
from lxml import etree

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import iso14649_schema
import plan_v2_support as support
import tool_xml
import tool_xml_v2
import verify_iso14649_conformance as verify
from stepnc_binding import MDB_NS, read_document, strip_extension

M10, M11, M111 = (f"{{urn:iso10303-28:schema/{name}}}" for name in ("Machining_schema", "Milling_schema", "Milling_machine_tool_schema"))
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


# ───────────────────────── 5계층 ─────────────────────────
@pytest.mark.parametrize("layer", [verify.layer1, verify.layer2, verify.layer3, verify.layer4], ids=["L1", "L2", "L3", "L4"])
def test_layer(layer):
    results = list(layer())
    assert {title: found.problems for title, found in results if found.problems} == {}
    assert all(sum(found.counted.values()) for _title, found in results), "아무것도 보지 않고 통과했다"


def test_the_command_reports_and_fails_on_a_broken_file(tmp_path, monkeypatch, capsys):
    good, bad = tmp_path / "good.xml", tmp_path / "bad.xml"
    data = open(support.EXTERNAL_PLAN, "rb").read()
    good.write_bytes(data)
    bad.write_bytes(data.replace(b"<Hand_of_cut>right", b"<Hand_of_cut>RIGHT", 1))
    for path, code, words in ((good, 0, "모두 통과했습니다"), (bad, 1, "열거에 없는 값이다: RIGHT")):
        monkeypatch.setattr(sys, "argv", ["verify", str(path)])
        monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
        assert verify.main() == code
        assert words in capsys.readouterr().out


# ───────────────────────── 만들어 두는 파일 ─────────────────────────
def test_generated_files_are_up_to_date():
    assert iso14649_schema.stale_xsd() == []                    # python backend/iso14649_schema.py --write
    for tag in sorted(tool_xml.TAG_TO_TOOL_CLASS):              # python backend/tool_xml_v2.py --write
        with open(os.path.join(tool_xml.TOOL_TEMPLATE_DIR, f"{tag}.xml"), "rb") as f:
            assert f.read() == tool_xml_v2.blank_template(tag), tag
    for name, content in support.samples().items():             # python backend/tests/plan_v2_support.py --write
        with open(os.path.join(support.EXAMPLES, name), "rb") as f:
            assert f.read() == content, name


# ───────────────────────── 한 군데씩 망가뜨리기 ─────────────────────────
def _plan():
    return support.as_a_persons_plan(support.export(support.nc_text(support.O0911))[1])


def _external():
    return open(support.EXTERNAL_PLAN, "rb").read()


def _tool(tag):
    return lambda: tool_xml.export_tool_xml(tool_xml.parse_single_tool_xml(support.filled_template(tag)))


def _drop(path):
    def change(root):
        node = root.find(path)
        node.getparent().remove(node)
    return change


def _text(path, value):
    def change(root):
        root.find(path).text = value
    return change


def _set(path, name, value):
    return lambda root: root.find(path).set(name, value)


def _add(path, tag, text=None, at=None):
    def change(root):
        parent = root.find(path)
        node = etree.Element(tag)
        node.text = text
        parent.insert(len(parent) if at is None else at, node)
    return change


def _again(path):
    def change(root):
        node = root.find(path)
        node.addnext(etree.fromstring(etree.tostring(node)))
    return change


def _retag(path, tag):
    def change(root):
        root.find(path).tag = tag
    return change


def _inline_tool(root):
    """작업마다 공구를 통째로 적는 옛 방식 (계획 문서 2.2 절의 32개 중복)."""
    tool = root.find(f".//{M111}Endmill[@id='T06']")
    for ref in root.findall(f".//Its_tool/{M111}Endmill"):
        copy = etree.fromstring(etree.tostring(tool))
        del copy.attrib["id"]
        ref.getparent().replace(ref, copy)
    tool.getparent().remove(tool)


def _own_child(root):
    plan = root.find(f".//{M10}Workplan[@id='PLAN1']/Its_elements")
    etree.SubElement(plan, f"{M10}Workplan", ref="PLAN1").set(NIL, "true")


def _shared_operation(root):
    for ref in root.findall(f".//{M11}Bottom_and_side_rough_milling[@ref='OP02']"):
        ref.set("ref", "OP01")
    operation = root.find(f".//{M11}Bottom_and_side_rough_milling[@id='OP02']")
    operation.getparent().remove(operation)


STEP, OPERATION, TOOL = f".//{M10}Machining_workingstep[@id='WS01']", f".//{M11}Bottom_and_side_rough_milling[@id='OP01']", f".//{M111}Endmill[@id='T06']"
TECHNOLOGY, SLOT = f"{OPERATION}/Its_technology/{M11}Milling_technology", f".//{M10}Slot[@id='F1']"
# (이름, 맞는 파일, 망가뜨리기, 앱이 알리는 말)
BROKEN = [
    # L1 — 필수 속성
    ("공구에 게이지 길이가 없음", _plan, _drop(f"{TOOL}/Overall_assembly_length"), "필수 속성 overall_assembly_length"),
    ("공구에 절삭날이 없음", _plan, _drop(f"{TOOL}/Its_cutting_edges"), "필수 속성 its_cutting_edges"),
    ("형상에 깊이가 없음", _plan, _drop(f"{SLOT}/Depth"), "필수 속성 depth"),
    ("치수에 공차가 없음", _plan, _drop(f"{SLOT}//Implicit_tolerance"), "필수 속성 implicit_tolerance"),
    ("워킹스텝에 안전 평면이 없음", _plan, _drop(f"{STEP}/Its_secplane"), "필수 속성 its_secplane"),
    ("황삭에 옆면 여유가 없음", _plan, _drop(f"{OPERATION}/Allowance_side"), "(bottom_and_side_rough_milling WR1)"),
    ("기계 기능에 절삭유가 없음", _plan, _drop(f"{OPERATION}//Coolant"), "필수 속성 coolant"),
    # L1 — 속성의 위치 (계획 문서 2.2 절)
    ("절입을 워킹스텝에 적음", _plan, _add(STEP, "Axial_cutting_depth", "2.0"), "Machining_workingstep 에 없는 속성입니다: Axial_cutting_depth"),
    ("공구 경로를 워킹스텝에 적음", _plan, _add(STEP, "Its_toolpath"), "Machining_workingstep 에 없는 속성입니다: Its_toolpath"),
    ("소재 크기를 표에 없는 이름으로 적음", _plan, _add(f".//{M10}Workpiece[@id='WP1']", "Its_boundary_geometry"), "없는 속성입니다"),
    ("공구 지름을 옛 이름으로 적음", _plan, _retag(f"{TOOL}/Effective_cutting_diameter", "Cutter_diameter"), "없는 속성입니다: Cutter_diameter"),
    ("표준에 없는 엔티티", _plan, _add(f"{SLOT}/End_conditions", f"{M10}Wall_slot_end_type", at=0), "없는 엔티티입니다"),
    ("다른 자리의 엔티티", _plan, _add(f"{SLOT}/End_conditions", f"{M10}Through_bottom_condition", at=0), "자리에 올 수 없는 엔티티"),
    # L1 — 추상 · 개수 · 형 · 열거값
    ("추상 엔티티", _plan, _add(f"{OPERATION}/Its_machining_strategy", f"{M11}Two5d_milling_strategy"), "추상 엔티티"),
    ("끝 조건이 셋", _plan, _add(f"{SLOT}/End_conditions", f"{M10}Open_slot_end_type"), "3개입니다"),
    ("좌표가 넷", _plan, _text(f"{SLOT}//Coordinates", "1 2 3 4"), "4개입니다"),
    ("속성이 두 번", _plan, _again(f"{TECHNOLOGY}/Feedrate"), "두 번 나왔습니다"),
    ("숫자가 아닌 값", _plan, _text(f"{TOOL}/Effective_cutting_diameter", "Ø12"), "숫자여야 합니다"),
    ("참거짓이 아닌 값", _plan, _text(f"{OPERATION}//Coolant", "ON"), "true 나 false여야 합니다"),
    ("정수가 아닌 날 수", _plan, _text(f"{TOOL}/Number_of_effective_teeth", "2.0"), "정수여야 합니다"),
    ("열거에 없는 절삭 방향", _plan, _text(f"{TOOL}/Hand_of_cut", "RIGHT"), "쓸 수 없는 값입니다: RIGHT"),
    ("열거에 없는 이송 기준", _plan, _text(f"{TECHNOLOGY}/Feedrate_reference", "TCP"), "쓸 수 없는 값입니다: TCP"),
    ("0 이하인 소재 크기", _plan, _text(".//Its_bounding_geometry//X", "0"), "0보다 커야 합니다"),
    # L1 — WHERE 규칙
    ("주축 회전수와 절삭 속도를 함께", _plan, _add(TECHNOLOGY, "Cutspeed", "2.4", at=2), "(milling_technology WR1)"),
    ("이송이 없음", _plan, _drop(f"{TECHNOLOGY}/Feedrate"), "(milling_technology WR2)"),
    ("음수인 바닥 여유", _plan, _text(f"{OPERATION}/Allowance_bottom", "-0.1"), "(bottom_and_side_rough_milling WR2)"),
    ("자기 자신을 품은 작업 계획", _plan, _own_child, "(workplan WR1)"),
    ("날당 이송인데 날 수가 없음", _external, _drop(f".//{M111}Facemill[@id='tool.29']/Number_of_effective_teeth"), "(milling_machining_operation WR1)"),
    ("볼 엔드밀의 반지름이 직경의 절반이 아님", _tool("ballnose_endmill"), _text(".//Edge_radius", "5"), "(ballnose_endmill WR1)"),
    ("코너 R 이 직경의 절반", _tool("bullnose_endmill"), _text(".//Edge_radius", "6"), "(bullnose_endmill WR1)"),
    ("코너 R 이 없는 불노즈", _tool("bullnose_endmill"), _drop(".//Edge_radius"), "(bullnose_endmill WR1)"),
    # L2 — 참조
    ("없는 공구를 가리킴", _plan, _set(f"{OPERATION}/Its_tool/*", "ref", "T99"), "T99 이(가) 파일에 없습니다"),
    ("형상 자리에서 공구를 가리킴", _plan, _set(f"{STEP}/Its_feature/*", "ref", "T06"), "T06 은(는) Endmill 입니다"),
    ("겹친 id", _plan, _set(f".//{M10}Slot[@id='F2']", "id", "F1"), "id F1 가 겹칩니다"),
    ("참조에 내용이 있음", _plan, _add(f"{STEP}/Its_feature/*", "Its_id", "F1"), "내용을 함께 적을 수 없습니다"),
    ("ref 없이 비움", _plan, _set(f"{SLOT}/End_conditions/*", NIL, "true"), "ref 가 없습니다"),
]
# 표준의 EXPRESS 로는 막을 수 없지만 L2 가 보는 것 (앱은 다른 프로그램의 파일이면 받는다)
ONLY_LAYER2 = [("작업마다 공구를 통째로 적음", _inline_tool, "공구 T06 을(를) 2번 적었다"),
               ("한 작업을 두 워킹스텝이 씀", _shared_operation, "작업 OP01 을(를) 워킹스텝 2개가 함께 쓴다")]


def _broken(make, change):
    root = etree.fromstring(make())
    change(root)
    return etree.tostring(root)


@pytest.mark.parametrize("make, change, words", [row[1:] for row in BROKEN], ids=[row[0] for row in BROKEN])
def test_both_checkers_notice(make, change, words):
    """앱의 검사기와 따로 만든 검사기가 저마다 잡아야 한다. mdb 를 뗀 파일에서도 같다."""
    assert read_document(make()).problems == []
    for data in (_broken(make, change), strip_extension(_broken(make, change))):
        assert any(words in p for p in read_document(data).problems), read_document(data).problems
        root = etree.fromstring(data)
        assert verify.express().check(root).problems + verify.references(root).problems


@pytest.mark.parametrize("change, words", [row[1:] for row in ONLY_LAYER2], ids=[row[0] for row in ONLY_LAYER2])
def test_layer2_notices(change, words):
    assert words in verify.references(etree.fromstring(_broken(_plan, change))).problems


# ───────────────────────── mdb 확장 ─────────────────────────
MDB = f"{{{MDB_NS}}}"


@pytest.mark.parametrize("change, words", [
    (_set(f".//{MDB}workingstep", "ref", "WS99"), "WS99"),
    (_add(f".//{MDB}workingstep", f"{MDB}colour", "red"), "colour"),
    (_set(f".//{MDB}workingstep", "cutting_distance", "길다"), "cutting_distance"),
], ids=["없는 워킹스텝", "모르는 태그", "숫자가 아닌 값"])
def test_the_extension_is_checked_too(change, words):
    data = _broken(_plan, change)
    assert any(words in p for p in read_document(data).problems)
    assert read_document(strip_extension(data)).problems == []           # 떼고 나면 상관없다


def test_the_standard_part_never_depends_on_the_extension():
    """mdb 를 떼어도 표준 쪽은 한 글자도 바뀌지 않는다."""
    def standard_part(data):
        root = etree.fromstring(data)
        return [etree.tostring(node, method="c14n", exclusive=True) for node in root if not node.tag.startswith(MDB)]
    for name, content in verify._documents().items():
        with_mdb, pure = standard_part(content), standard_part(strip_extension(content))
        assert [x.strip() for x in with_mdb] == [x.strip() for x in pure], name
