"""공구 마스터 입력기 — ISO 14649 형식 파일(XML · CSV · XLSX)로 `tool` 테이블을 통째로 교체한다.

CSV · XLSX 의 형식은 docs/tool_iso14649.csv 와 같다. 첫 줄이 열 이름(TOOL_COLUMNS)이고, 빈 칸은 '모름'이라
NULL 로 들어간다(DEFAULT 로 채우지 않는다 — 모르는 코너 R 이 0 으로 저장되면 거짓이 된다).
XML 의 형식은 docs/schemas/iso14649_tool_v1.xsd 의 <tool_catalog> 다 (backend/tool_xml.py). 인서트 · 홀더 ·
추천 절삭조건(확장 영역)은 XML 에만 적을 수 있다.
대시보드 '공구 마스터' 화면의 업로드와, 수집기(Watchdog)가 감시 폴더에서 공구 마스터 파일을
발견했을 때 이 모듈을 부른다.

교체 절차
  1. 파일 전체를 먼저 검사한다. 한 칸이라도 틀리면 **DB 를 건드리지 않고** 이유를 돌려준다.
  2. 기존 공구를 모두 지우고 파일 내용을 넣는다 (한 트랜잭션). CSV · XLSX 면 기존 공구의 확장 영역을 같은
     공구인 새 행으로 옮긴다. 옮길 데가 없는 것이 있으면 넣지 않고 그 목록을 돌려준다.
  3. 가공 이력(workingstep)의 공구 연결을 T번호 기준으로 다시 맺는다.
  4. tool_id 를 1번부터 다시 매기고, DB 내용을 보관소에 '공구 마스터.xml'(정본)과 '공구 마스터.csv' 로
     남긴다. 무엇을 올렸든 보관본은 이 두 가지다.

옛 실험실 시트(실험실 공구 정리.xlsx — 회사명 / 공구 종류 / 규격 / 5축 가공기 열)는 받지 않는다.
그 시트에는 ISO 분류와 치수가 없어서, 받아들이면 조사해 채운 공구 마스터를 덮어써 버린다.
'보관소에서 원본 복원' 이 옛 시트를 감시 폴더로 되돌려 놓아도 공구 마스터는 그대로 남는다.
"""
import csv
import io
import os
import sys
from contextlib import nullcontext
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from sqlalchemy import inspect, select, text

from DB.database import SessionLocal, engine
from DB.models import Tool, Workingstep
import vault_layout
from natural_sort import natural_sorted
from vault_manager import get_vault_path

# 공구 코드 표기·매칭 규칙은 backend/tool_codes.py 한 곳에만 둔다.
from tool_codes import canonical_tool_code, index_by_number, tool_code_number

# 보관소 루트(= 감시 폴더 루트와 같은 자리)에 남기는 공구 마스터 파일 이름
TOOL_MASTER_VAULT_FILENAME = vault_layout.TOOL_MASTER_FILENAME
TOOL_MASTER_VAULT_REL_PATH = vault_layout.tool_master_rel()
TOOL_MASTER_XML_VAULT_FILENAME = vault_layout.TOOL_MASTER_XML_FILENAME

# 파일 열 = 테이블 열 (순서 포함). tool_id · created_at · updated_at 은 DB 가 채운다.
# 이 목록이 CSV 헤더 검사 · 내보내기 · Job 공구 스냅샷과 재연결을 함께 정한다. XML 칸은 여기 넣지 않는다.
TOOL_COLUMNS = (
    "tool_code", "manufacturer", "model_code", "iso14649_class", "hand_of_cut",
    "cutter_diameter", "shank_diameter", "cutting_edge_length", "overall_length", "usable_length",
    "corner_radius", "point_angle", "approach_angle", "helix_angle",
    "number_of_teeth", "tool_material", "coating_type", "coolant_through",
    "stock_count", "gauge_length", "memo",
)
DB_FILLED_COLUMNS = ("tool_id", "created_at", "updated_at")
# CSV · XLSX 에는 없고 테이블에만 있는 ISO 14649 XML 칸. 파일을 읽을 때(parse_tool_master) 함께 만든다.
TOOL_XML_COLUMNS = ("tool_domain", "spec_xml", "spec_xml_version", "spec_xml_sha256")
TOOL_DB_COLUMNS = TOOL_COLUMNS + TOOL_XML_COLUMNS

# ISO 14649-111:2010 공구 엔티티 + -10 의 touch_probe + -121(선반) 공구. 고른 근거는
# docs/tool_iso14649_sources.md. 오타가 그대로 들어가지 않도록 이 이름만 받는다.
ISO14649_CLASSES = frozenset({
    "ENDMILL", "BALLNOSE_ENDMILL", "BULLNOSE_ENDMILL", "PROFILED_END_MILL", "FACEMILL",
    "SHOULDERMILL", "SIDE_MILL", "T_SLOT_MILL", "DOVETAIL_MILL", "THREAD_MILL",
    "TWIST_DRILL", "TAPERED_DRILL", "SPADE_DRILL", "SPOTDRILL", "STEP_DRILL",
    "COUNTERBORE", "COUNTERSINK", "REAMING_CUTTING_TOOL", "TAPERED_REAMER",
    "COMBINED_DRILL_AND_REAMER", "ROTATING_BORING_CUTTING_TOOL", "TAPPING_CUTTING_TOOL",
    "COMBINED_DRILL_AND_TAP", "TOUCH_PROBE",
    "GENERAL_TURNING_TOOL", "GROOVING_TOOL", "KNURLING_TOOL", "TURNING_THREADING_TOOL",
})
# 표준에 해당 엔티티가 없어 따로 둔 이름 (마스터/게이지 툴)
LOCAL_CLASSES = frozenset({"REFERENCE_TOOL"})
ALLOWED_CLASSES = ISO14649_CLASSES | LOCAL_CLASSES
# 선반 공구 (ISO 14649-121). 나머지 분류는 모두 밀링이다.
TURNING_CLASSES = frozenset({
    "GENERAL_TURNING_TOOL", "GROOVING_TOOL", "KNURLING_TOOL", "TURNING_THREADING_TOOL",
})
TOUCH_PROBE_CLASS = "TOUCH_PROBE"
UNKNOWN_DOMAIN = "UNKNOWN"      # tool.tool_domain 의 기본값
HAND_OF_CUT_VALUES = ("RIGHT", "LEFT", "NEUTRAL")

_DECIMAL_COLUMNS = {   # (전체 자릿수, 소수 자릿수) — 스키마의 DECIMAL(p, s)
    "cutter_diameter": (6, 3), "shank_diameter": (6, 3), "cutting_edge_length": (6, 2),
    "overall_length": (6, 2), "usable_length": (6, 2), "corner_radius": (5, 3),
    "point_angle": (5, 2), "approach_angle": (5, 2), "helix_angle": (4, 2), "gauge_length": (6, 3),
}
_INTEGER_COLUMNS = ("number_of_teeth", "stock_count")
_INTEGER_MAX = 2147483647      # MySQL INT
_STRING_LIMITS = {"manufacturer": 50, "model_code": 100, "tool_material": 30, "coating_type": 50}
_TRUE = {"1", "TRUE", "Y", "YES"}
_FALSE = {"0", "FALSE", "N", "NO"}

# 옛 실험실 시트의 열 이름. 이것이 보이고 새 열이 없으면 옛 형식이다.
_LEGACY_MARKERS = ("5축 가공기", "공구 종류", "회사명")
# 감시 폴더에서 공구 마스터로 다룰 파일 이름 (옛 시트도 받아서 '옛 형식'이라고 알려 준다)
# 'tool_catalog' 는 넣지 않는다. 예제(docs/schemas/examples/tool_catalog_milling_sample.xml)를 감시 폴더에
# 복사하는 순간 공구 마스터가 예제 몇 건으로 바뀐다.
_TOOL_MASTER_NAME_HINTS = ("공구 마스터", "tool_iso14649", "실험실 공구 정리")
_TOOL_MASTER_EXTENSIONS = (".csv", ".xlsx", ".xml")
# mdb 확장을 뺀 공구 파일의 이름. 표준을 채우지 못한 공구와 재고가 빠져 있어, 감시 폴더에 넣어도 공구 마스터로 읽히면 안 된다
STANDARD_ONLY_FILENAME = "ISO14649-111_tools.xml"


class ToolMasterError(Exception):
    """파일을 반영할 수 없다. problems 에 사람이 읽을 이유가 행 번호와 함께 담긴다.

    lost 는 CSV · XLSX 로 바꾸면 인서트 · 홀더 · 추천 절삭조건을 잃는 공구들이다. 그 때문에 멈췄을 때만 있다.
    """

    def __init__(self, summary, problems=(), lost=()):
        super().__init__(summary)
        self.summary = summary
        self.problems = list(problems)
        self.lost = list(lost)


@dataclass
class ImportResult:
    """parse_and_insert_tools · add_tool 의 결과. ok 가 False 면 DB 는 그대로다."""
    ok: bool
    message: str
    problems: list = field(default_factory=list)
    # 확장 영역을 잃게 되어 멈췄을 때 그 공구들. allow_drop_extensions 로 다시 부르면 버리고 바꾼다
    lost: list = field(default_factory=list)
    # 반영은 했지만 잘못 적은 것 같은 칸 (예: 코너 R 이 직경의 절반이 아닌 볼 엔드밀)
    doubts: list = field(default_factory=list)
    inserted: int = 0
    mounted: int = 0
    deleted: int = 0
    linked: int = 0
    unlinked: int = 0
    # 업로드 때 사람이 지정한 Job 공구(job_tool_assignment) 중 새 마스터에서 다시 찾은 것 / 못 찾은 것
    job_linked: int = 0
    job_unlinked: int = 0
    # CSV · XLSX 로 바꿀 때 기존 공구의 확장 영역(인서트 · 홀더 · 추천 절삭조건)을 물려받은 새 행 수
    extensions_kept: int = 0
    resequenced: int = 0
    archived: str = ""

    @property
    def unmounted(self):
        return self.inserted - self.mounted


def is_tool_master_file(file_name):
    """수집기가 공구 마스터로 넘길 파일인지 (이름과 확장자로 판단)."""
    base = os.path.basename(file_name)
    ext = os.path.splitext(base)[1].lower()
    return ext in _TOOL_MASTER_EXTENSIONS and any(h in base for h in _TOOL_MASTER_NAME_HINTS)


def _is_xml(file_path):
    return os.path.splitext(file_path)[1].lower() == ".xml"


# ---------------------------------------------------------------------------
# 읽기
# ---------------------------------------------------------------------------
def _cell_text(value):
    """엑셀 칸 값을 CSV 와 같은 글자로. 6.8 이 6.800000001 같은 꼴로 바뀌지 않게 한다."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return format(Decimal(repr(value)).normalize(), "f")
    return str(value).strip()


def _read_table(file_path):
    """(열 이름 목록, [(파일 행 번호, 칸 목록), ...]). 빈 줄은 건너뛴다."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(file_path, read_only=True, data_only=True)
        try:
            raw = [[_cell_text(v) for v in row] for row in wb.worksheets[0].iter_rows(values_only=True)]
        finally:
            wb.close()
    elif ext == ".csv":
        # 엑셀에서 'CSV' 로 저장하면 한국어 Windows 는 CP949 로 쓴다. UTF-8 이 아니면 그쪽으로 읽는다.
        for encoding in ("utf-8-sig", "cp949"):
            try:
                with open(file_path, encoding=encoding, newline="") as f:
                    raw = [[c.strip() for c in row] for row in csv.reader(f)]
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ToolMasterError("파일 인코딩을 읽지 못했습니다 (UTF-8 또는 CP949 CSV 여야 합니다).")
    else:
        raise ToolMasterError(f"지원하지 않는 파일 형식입니다: {ext} (XML · CSV · XLSX)")

    if not raw:
        raise ToolMasterError("빈 파일입니다.")
    header = [h.strip() for h in raw[0]]
    while header and header[-1] == "":        # 엑셀이 남기는 오른쪽 빈 열
        header.pop()
    body = []
    for line_no, cells in enumerate(raw[1:], start=2):
        cells = list(cells) + [""] * max(len(header) - len(cells), 0)
        if any(c != "" for c in cells):
            body.append((line_no, cells))
    return header, body


def is_python_literal(value) -> bool:
    """값 대신 파이썬의 None · [] 를 글자로 적은 것인지. 외부 프로그램이 모르는 값을 이렇게 적는다."""
    return value.strip().strip("'\"") in ("None", "[]")


def _to_decimal(raw, precision, scale):
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"숫자가 아닙니다 ('{raw}')")
    if not value.is_finite() or value < 0:
        raise ValueError(f"0 이상의 숫자여야 합니다 ('{raw}')")
    exponent = value.normalize().as_tuple().exponent
    if isinstance(exponent, int) and -exponent > scale:
        raise ValueError(f"소수점 아래 {scale}자리까지만 됩니다 ('{raw}')")
    if value >= Decimal(10) ** (precision - scale):
        raise ValueError(f"{Decimal(10) ** (precision - scale)} 보다 작아야 합니다 ('{raw}')")
    return value


def _to_int(raw):
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"정수가 아닙니다 ('{raw}')")
    if not value.is_finite() or value != value.to_integral_value() or value < 0:
        raise ValueError(f"0 이상의 정수여야 합니다 ('{raw}')")
    if value > _INTEGER_MAX:
        raise ValueError(f"{_INTEGER_MAX} 이하여야 합니다 ('{raw}')")
    return int(value)


def _normalize_row(cells_by_name):
    """한 행을 DB 에 넣을 값으로 바꾼다. 문제는 (열, 이유) 목록으로 돌려준다."""
    row, problems = {}, []
    for col in TOOL_COLUMNS:
        raw = cells_by_name.get(col, "")
        try:
            if raw == "":
                row[col] = None
            elif col == "tool_code":
                code = canonical_tool_code(raw)
                if code is None:
                    raise ValueError(f"T번호 형식이 아닙니다 ('{raw}', 예: T06). 미장착이면 비워 두세요")
                if tool_code_number(code) == 0:     # 워킹스텝의 0번은 '번호를 모름' 이다. 이 공구는 어디에도 이어지지 않는다
                    raise ValueError(f"0번은 공구가 없다는 뜻이라 쓸 수 없습니다 ('{raw}', T01 ~ T99). 미장착이면 비워 두세요")
                row[col] = code
            elif col == "iso14649_class":
                value = raw.upper()
                if value not in ALLOWED_CLASSES:
                    raise ValueError(f"정해 둔 분류명이 아닙니다 ('{raw}')")
                row[col] = value
            elif col == "hand_of_cut":
                value = raw.upper()
                if value not in HAND_OF_CUT_VALUES:
                    raise ValueError(f"RIGHT / LEFT / NEUTRAL 중 하나여야 합니다 ('{raw}')")
                row[col] = value
            elif col in _DECIMAL_COLUMNS:
                row[col] = _to_decimal(raw, *_DECIMAL_COLUMNS[col])
            elif col in _INTEGER_COLUMNS:
                row[col] = _to_int(raw)
            elif col == "coolant_through":
                value = raw.upper()
                if value not in _TRUE | _FALSE:
                    raise ValueError(f"1 / 0 (또는 TRUE / FALSE) 이어야 합니다 ('{raw}')")
                row[col] = value in _TRUE
            else:
                limit = _STRING_LIMITS.get(col)
                if limit and len(raw) > limit:
                    raise ValueError(f"{limit}자를 넘습니다 ({len(raw)}자)")
                if is_python_literal(raw):
                    raise ValueError(f"값이 아니라 프로그램이 적은 빈 값입니다 ('{raw}'). 모르는 값이면 비워 두세요"
                                     + (". 코팅이 없는 공구면 Uncoated 로 적습니다" if col == "coating_type" else ""))
                row[col] = raw
        except ValueError as e:
            row[col] = None
            problems.append((col, str(e)))

    # 장착 공구(T번호 있음)는 분류·직경·날 수가 반드시 있어야 한다 (DB 의 CHECK 와 같은 규칙)
    if row.get("tool_code"):
        for col in ("iso14649_class", "cutter_diameter", "number_of_teeth"):
            if row.get(col) is None and not any(p[0] == col for p in problems):
                problems.append((col, "장착 공구(T번호 있음)는 비워 둘 수 없습니다"))
    return row, problems


def _with_xml(row):
    """검사를 통과한 행에 XML 칸(TOOL_XML_COLUMNS)을 붙인다. XML 로 적을 수 없는 값이 있으면 ToolMasterError."""
    # 늦게 불러온다: tool_xml 이 이 모듈의 검사와 표기 규칙을 가져다 쓴다.
    from tool_xml import spec_xml_columns
    row = {**row, "tool_domain": tool_domain_of(row["iso14649_class"])}
    return {**row, **spec_xml_columns(row)}


def parse_tool_master(file_path):
    """파일을 읽어 검사를 통과한 행 목록을 돌려준다. 틀린 곳이 있으면 ToolMasterError.

    행은 TOOL_DB_COLUMNS 의 키를 모두 갖는다. CSV · XLSX 로 읽은 행도 그 제원으로 만든 spec_xml 을 갖고,
    그 공구 종류의 XML 에 없는 칸(예: 드릴의 코너 R)에 값이 있으면 여기서 거부한다.
    """
    if _is_xml(file_path):
        from tool_xml import parse_tool_catalog_xml
        return parse_tool_catalog_xml(file_path)
    header, body = _read_table(file_path)

    if "iso14649_class" not in header and any(m in header for m in _LEGACY_MARKERS):
        raise ToolMasterError(
            "옛 실험실 공구 시트 형식이라 반영하지 않았습니다.",
            ["ISO 14649 형식(docs/tool_iso14649.csv 와 같은 열)의 CSV · XLSX 를 올려 주세요. "
             "대시보드 '공구 마스터' 화면에서 현재 공구 마스터를 CSV 로 내려받아 고쳐 쓰면 됩니다."])

    problems = []
    unknown = [h or "(빈 이름)" for h in header if h not in TOOL_COLUMNS and h not in DB_FILLED_COLUMNS]
    missing = [c for c in TOOL_COLUMNS if c not in header]
    duplicated = sorted({h for h in header if h and header.count(h) > 1})
    if unknown:
        problems.append(f"알 수 없는 열: {', '.join(unknown)}")
    if missing:
        problems.append(f"없는 열: {', '.join(missing)}")
    if duplicated:
        problems.append(f"두 번 나온 열: {', '.join(duplicated)}")
    if problems:
        raise ToolMasterError("열 구성이 공구 마스터 형식과 다릅니다.", problems)
    if not body:
        raise ToolMasterError("공구 행이 하나도 없습니다.")

    rows, seen_codes = [], {}
    for line_no, cells in body:
        if any(c != "" for c in cells[len(header):]):
            problems.append(f"{line_no}행: 열 이름이 없는 칸에 값이 있습니다")
        row, row_problems = _normalize_row(dict(zip(header, cells)))
        if not row_problems:
            if all(value is None for value in row.values()):     # tool_id 같은 칸에만 값이 있는 줄
                problems.append(f"{line_no}행: 값이 하나도 없는 공구입니다")
                continue
            try:
                row = _with_xml(row)
            except ToolMasterError as e:
                problems += [f"{line_no}행 {problem}" for problem in e.problems]
        problems += [f"{line_no}행 {col}: {why}" for col, why in row_problems]
        code = row.get("tool_code")
        if code:
            if code in seen_codes:
                problems.append(f"{line_no}행 tool_code: {code} 가 {seen_codes[code]}행에도 있습니다")
            else:
                seen_codes[code] = line_no
        rows.append(row)
    if problems:
        raise ToolMasterError(f"{len(problems)}곳이 형식에 맞지 않습니다.", problems)
    return rows


# ---------------------------------------------------------------------------
# 내보내기 (대시보드 내려받기 · 보관소 보관본)
# ---------------------------------------------------------------------------
def _cell_out(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Decimal):
        text_value = format(value, "f")
        return text_value.rstrip("0").rstrip(".") if "." in text_value else text_value
    return str(value)


def rows_to_csv(rows):
    """행 목록(열 이름 → 값)을 업로드 형식 CSV(UTF-8 BOM, bytes)로. 내용이 같으면 바이트도 같다."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(TOOL_COLUMNS)
    writer.writerows([_cell_out(row[col]) for col in TOOL_COLUMNS] for row in rows)
    return buf.getvalue().encode("utf-8-sig")


def export_tool_master_csv():
    """현재 공구 마스터를 업로드 형식 그대로의 CSV(UTF-8 BOM, bytes)로 내보낸다.

    올린 파일을 그대로 다시 내려받으면 같은 내용이 되도록, tool_id 순서(= 올린 행 순서)를 지킨다.
    """
    with engine.connect() as conn:
        result = conn.execute(text(f"SELECT {', '.join(TOOL_COLUMNS)} FROM tool ORDER BY tool_id"))
        rows = [dict(zip(TOOL_COLUMNS, r)) for r in result]
    for row in rows:
        if row["coolant_through"] is not None:      # MySQL BOOLEAN 은 0/1 정수로 돌아온다
            row["coolant_through"] = bool(row["coolant_through"])
    return rows_to_csv(rows)


def export_tool_master_xml(natural_order=False, conn=None, fmt="v2", standard_only=False):
    """현재 공구 마스터를 ISO 14649-111 표준 XML(UTF-8, bytes)로 내보낸다. 표준에 자리가 없는 값은 mdb 확장에 들어간다.

    CSV 와 같이 tool_id 순서(= 올린 행 순서)를 지킨다. 그래야 다시 올렸을 때 같은 공구 마스터가 된다.
    natural_order 는 사람이 볼 때 쓴다: 장착 공구를 T번호 순으로 놓고 미장착 재고를 뒤에 둔다.
    conn 을 주면 그 연결로 읽는다. fmt="v1" 이면 V3.3.7 까지의 <tool_catalog> 이고, standard_only 면 mdb 확장을 뺀다.
    """
    from tool_xml import export_tool_catalog_xml
    with engine.connect() if conn is None else nullcontext(conn) as source:
        rows = _tool_rows(source)
    if natural_order:
        rows = natural_sorted(rows, key=lambda r: r["tool_code"])
    blank = [_tool_label(row) for row in rows if not row["spec_xml"]]
    if blank:
        print(f"    - [경고] XML 이 비어 있어 제원으로 새로 적었습니다: {', '.join(blank)}")
    return export_tool_catalog_xml(rows, fmt, standard_only)


def _tool_rows(conn, lock=False):
    """tool 테이블 전체 (tool_id 순서). lock 이면 이 트랜잭션이 끝날 때까지 다른 쪽이 고치지 못하게 한다."""
    tool = Tool.__table__
    query = select(tool.c.tool_id, *(tool.c[name] for name in TOOL_DB_COLUMNS)).order_by(tool.c.tool_id)
    return [dict(row) for row in conn.execute(query.with_for_update() if lock else query).mappings()]


def _write_to_vault(file_name, data, modified_ns=None):
    """보관소 루트의 파일을 data 로 바꾼다. 경로를 돌려준다. modified_ns 를 주면 수정 시각을 그 값으로 한다.

    임시 파일에 다 쓴 뒤 바꿔 끼운다. 파일을 바로 열면 그 순간 기존 보관본이 비워진다.
    """
    dest = get_vault_path(file_name)
    tmp = dest + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        if modified_ns is not None:
            os.utime(tmp, ns=(modified_ns, modified_ns))
        os.replace(tmp, dest)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return dest


def archive_tool_master():
    """DB 의 공구 마스터를 보관소 루트에 '공구 마스터.xml'(정본)과 '공구 마스터.csv' 로 남긴다.

    정본의 경로를 돌려준다 (실패하면 None). 보관소를 감시 폴더로 되돌리면(보관소에서 원본 복원) 수집기가 정본으로
    공구 마스터를 다시 채운다. 그래서 정본을 먼저 쓰고, 쓰지 못했으면 CSV 도 그대로 둔다. CSV 만 새것이면 복원할
    때 옛 공구 마스터가 돌아온다.
    """
    try:
        # 쓰기 전에 두 내용을 다 만든다. 내보내기가 실패하면 보관본은 손대지 않는다.
        xml, csv_data = export_tool_master_xml(), export_tool_master_csv()
        dest = _write_to_vault(TOOL_MASTER_XML_VAULT_FILENAME, xml)
    except Exception as e:
        print(f"    - [경고] 공구 마스터 보관 실패: {e}")
        return None
    try:
        _write_to_vault(TOOL_MASTER_VAULT_FILENAME, csv_data)
    except Exception as e:
        print(f"    - [경고] 정본({dest})은 보관했지만 {TOOL_MASTER_VAULT_FILENAME} 는 바꾸지 못했습니다 "
              f"(엑셀에서 열려 있으면 닫아 주세요): {e}")
    return dest


def ensure_vault_tool_master_xml():
    """보관소에 '공구 마스터.csv' 만 있으면 정본 XML 을 만든다. 만든 경로 (할 일이 없거나 실패하면 None).

    V3.3.5 이하에서 올라온 PC 에는 CSV 만 있다. 수집기가 시작할 때와 설치할 때 부른다.

    수정 시각은 CSV 의 것을 그대로 준다. 지금 시각으로 만들면, 감시 폴더에서 기다리던 새 공구 마스터 파일을
    sync_from_watch_folder 가 '마지막으로 반영된 것보다 오래된 파일' 로 보고 버린다.
    """
    try:
        csv_path = get_vault_path(TOOL_MASTER_VAULT_FILENAME)
        if os.path.exists(get_vault_path(TOOL_MASTER_XML_VAULT_FILENAME)) or not os.path.exists(csv_path):
            return None
        with open(csv_path, "rb") as f:
            same_as_db = f.read() == export_tool_master_csv()
        if same_as_db:
            data = export_tool_master_xml()          # DB 에는 확장 영역까지 있을 수 있다
        else:                                        # 초기화해서 비었거나 DB 를 직접 고쳤다. 보관본의 내용을 지킨다
            from tool_xml import export_tool_catalog_xml
            data = export_tool_catalog_xml(parse_tool_master(csv_path))
        dest = _write_to_vault(TOOL_MASTER_XML_VAULT_FILENAME, data, os.stat(csv_path).st_mtime_ns)
    except Exception as e:
        detail = "".join(f"\n        · {p}" for p in getattr(e, "problems", [])[:10])
        print(f"[경고] 보관소에 {TOOL_MASTER_XML_VAULT_FILENAME} 을 만들지 못했습니다: {e}{detail}")
        return None
    print(f"[알림] 보관소의 공구 마스터를 ISO 14649 XML 로도 남겼습니다: {dest}")
    return dest


# ---------------------------------------------------------------------------
# ISO 14649 XML 칸 채우기
# ---------------------------------------------------------------------------
def tool_domain_of(iso14649_class, current=None):
    """공구의 tool_domain. 이미 정해진 값(current)이 있으면 그대로 두고, 비었거나 기본값이면 분류로 정한다.

    분류가 없는 재고(정체 불명 공구, 따로 보관하는 인서트)를 밀링으로 적지 않는다. 모르는 것은 UNKNOWN 이다.
    """
    if current not in (None, UNKNOWN_DOMAIN):
        return current
    if iso14649_class is None:
        return UNKNOWN_DOMAIN
    return "TURNING" if iso14649_class in TURNING_CLASSES else "MILLING"


def _tool_label(row):
    """안내에 적을 공구 이름. 예: 'T06 WAR503120 (tool_id 6)', '미장착 (tool_id 20)'"""
    return f"{' '.join(filter(None, (row['tool_code'] or '미장착', row['model_code'])))} (tool_id {row['tool_id']})"


def _fresh_xml_columns(row):
    """공구 한 행의 XML 칸(TOOL_XML_COLUMNS)이 지금 제원대로면 어떤 값이어야 하는지. 적을 수 없으면 ToolMasterError.

    확장 영역은 저장된 XML 의 것을 그대로 옮긴다. 분류가 바뀌었는데 도메인은 전에 적힌 그대로면 도메인도 새 분류로
    다시 정한다. 전에 적힌 것과 다르면 사람이 정한 값이다.
    """
    from tool_xml import spec_xml_columns, stored_class_and_domain
    domain, stored = row["tool_domain"], stored_class_and_domain(row["spec_xml"])
    if stored and stored[0] != row["iso14649_class"] and stored[1] == domain:
        domain = None
    domain = tool_domain_of(row["iso14649_class"], domain)
    return {"tool_domain": domain,
            **spec_xml_columns({**row, "tool_domain": domain}, extensions_from=row["spec_xml"])}


def _xml_updates(rows):
    """공구마다 고쳐야 할 XML 칸. ([(tool_id, 바꿀 값)], [(공구, XML 을 적지 못한 이유)])"""
    updates, problems = [], []
    unavailable = None
    try:
        from tool_xml import extension_names, tool_schema
        tool_schema()
    except Exception as e:
        unavailable = f"XML 을 만들 수 없습니다 ({type(e).__name__}: {e})"

    blank = 0
    for row in rows:
        try:
            if unavailable:
                raise ToolMasterError(unavailable)
            fresh = _fresh_xml_columns(row)
        except ToolMasterError as e:
            # 도메인은 분류만으로 정해지므로 채운다. 제원과 어긋난 XML 은 남겨 두지 않는다 (틀린 XML 보다 빈칸이 낫다)
            fresh = {"tool_domain": tool_domain_of(row["iso14649_class"], row["tool_domain"])}
            if unavailable:
                blank += row["spec_xml"] is None
            else:
                fresh |= dict.fromkeys(("spec_xml", "spec_xml_version", "spec_xml_sha256"))
                dropped = extension_names(row)
                reason = " / ".join(e.problems)
                problems.append((_tool_label(row), reason + (
                    f" (이 공구의 {', '.join(dropped)} 도 지웠습니다. 보관소의 {TOOL_MASTER_XML_VAULT_FILENAME} 에는 "
                    f"남아 있습니다)" if dropped else "")))
        changed = {name: value for name, value in fresh.items() if row[name] != value}
        if changed:
            updates.append((row["tool_id"], changed))
    if blank:
        problems.append((f"공구 {blank}개", unavailable))
    return updates, problems


def backfill_spec_xml(conn):
    """공구의 도메인과 ISO 14649 XML 을 지금 제원에 맞춘다. (XML 을 적은 수, [(공구, 못 적은 이유), ...])

    schema_patch 가 서비스를 켤 때마다 부른다. 커밋도 부르는 쪽이 한다. XML 이 빈 행을 채우고, 대시보드 'DB 테이블'
    이나 SQL 로 제원만 고쳐 XML 과 어긋난 행도 다시 적는다. 내보내기 · Job 공구 스냅샷 · 같은 공구 판정이 모두
    spec_xml 을 읽으므로 옛 제원이 남아 있으면 안 된다.

      - tool_id 와 제원(TOOL_COLUMNS)은 읽기만 한다. 그래서 가공 이력의 공구 연결을 다시 맺지 않아도 된다.
        공구 정보가 바뀐 것이 아니므로 updated_at 도 그대로 둔다.
      - 맞는 행은 건드리지 않는다. 몇 번을 불러도 결과가 같다.
      - XML 로 적을 수 없는 행은 도메인만 채우고 이유를 돌려준다. 한 행 때문에 나머지가 멈추지 않는다.
      - lxml 이나 규격 파일을 쓸 수 없으면 도메인만 채운다. XML 은 다음에 다시 시도한다.
    """
    updates, problems = _xml_updates(_tool_rows(conn))
    if not updates:
        return 0, problems
    # 읽은 뒤 쓰기 전에 공구 마스터가 교체되면 옛 제원의 XML 이 새 공구에 붙는다. 고칠 것이 있을 때만 행을 잠그고
    # 다시 읽는다.
    updates, problems = _xml_updates(_tool_rows(conn, lock=True))
    tool = Tool.__table__
    for tool_id, values in updates:
        conn.execute(tool.update().where(tool.c.tool_id == tool_id).values(updated_at=tool.c.updated_at, **values))
    return sum(1 for _tool_id, values in updates if values.get("spec_xml") or values.get("spec_xml_sha256")), problems


# ---------------------------------------------------------------------------
# 교체
# ---------------------------------------------------------------------------
# tool.tool_id 를 들고 있는 테이블. resequence_tool_ids 는 외래키 검사를 끈 채 번호를 옮기므로
# (그동안은 ON UPDATE/DELETE 동작도 돌지 않는다) 여기 빠진 테이블은 엉뚱한 공구를 가리키게 된다.
TOOL_REF_TABLES = ("workingstep", "job_tool_assignment")


def _tool_ref_tables(conn):
    """TOOL_REF_TABLES 중 이 DB 에 실제로 있는 것 (스키마 보정 전의 DB 도 있다)."""
    existing = set(inspect(conn).get_table_names())
    return [t for t in TOOL_REF_TABLES if t in existing]


def resequence_tool_ids():
    """
    tool_id를 1번부터 빈 번호 없이 다시 부여한다.
    기존 정렬 순서는 그대로 두고, 삭제 등으로 생긴 중간 빈 번호만 앞으로 당긴다.
    tool_id 를 참조하는 테이블(TOOL_REF_TABLES)도 같은 트랜잭션에서 함께 옮기므로 가공 이력 연결은 유지된다.
    반환값: 번호가 실제로 바뀐 공구 수
    """
    with engine.begin() as conn:
        old_ids = [row[0] for row in conn.execute(text("SELECT tool_id FROM tool ORDER BY tool_id"))]
        if not old_ids:
            conn.execute(text("ALTER TABLE tool AUTO_INCREMENT = 1"))
            return 0

        next_auto_increment = len(old_ids) + 1
        changed = sum(1 for new_id, old_id in enumerate(old_ids, start=1) if new_id != old_id)
        if changed == 0:
            conn.execute(text(f"ALTER TABLE tool AUTO_INCREMENT = {next_auto_increment}"))
            return 0

        # PK 충돌을 피하기 위해 전체를 임시 번호 구간으로 밀어둔 뒤 1번부터 다시 부여한다.
        offset = max(old_ids) + 1000
        ref_tables = _tool_ref_tables(conn)
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            conn.execute(text("UPDATE tool SET tool_id = tool_id + :off"), {"off": offset})
            for table in ref_tables:
                conn.execute(text(f"UPDATE {table} SET tool_id = tool_id + :off WHERE tool_id IS NOT NULL"),
                             {"off": offset})
            for new_id, old_id in enumerate(old_ids, start=1):
                conn.execute(text("UPDATE tool SET tool_id = :new_id WHERE tool_id = :old_id"),
                             {"new_id": new_id, "old_id": old_id + offset})
                for table in ref_tables:
                    conn.execute(text(f"UPDATE {table} SET tool_id = :new_id WHERE tool_id = :old_id"),
                                 {"new_id": new_id, "old_id": old_id + offset})
        finally:
            # 커넥션이 풀에 반납되기 전에 반드시 원복한다 (FK 검사 해제가 다른 작업으로 새는 것 방지)
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

        # 다음 신규 공구가 N+1번을 받도록 AUTO_INCREMENT도 맞춰준다.
        conn.execute(text(f"ALTER TABLE tool AUTO_INCREMENT = {next_auto_increment}"))
        return changed


def relink_workingsteps(db, only_unlinked=False):
    """
    공구 마스터를 교체한 뒤 workingstep의 공구 연결을 tool_code 기준으로 다시 맺는다.
    only_unlinked 면 지금 연결이 없는 Workingstep만 본다 (공구를 하나 더했을 때. 이미 맺은 연결은 그대로 둔다).
    전체 교체 과정에서 tool_id가 새로 부여되므로, XML이 남긴 xml_tool_code(없으면 tool_number)로 재매칭한다.
    이번 파일에 없는 공구 번호를 호출한 Workingstep은 tool_id가 NULL로 남지만
    tool_number / xml_tool_code는 그대로 보존되므로, 나중에 그 공구를 장착 공구로 넣으면 다시 연결된다.
    미장착 재고(tool_code 없음)는 T번호가 없으므로 연결 대상이 아니다.
    반환값: (연결된 Workingstep 수, 연결되지 않은 Workingstep 수)
    """
    # 매칭은 표기가 아니라 **번호**로 한다.
    #
    # 예전에는 `t.tool_code = CONCAT('T', w.tool_number)` 처럼 문자열을 만들어 비교했다.
    # 저장 표기를 T6 -> T06 으로 바꾸는 순간 그 비교는 전부 어긋나고, 연결이 조용히 끊겨
    # 화면에서는 공구가 '미연결' 로 보인다. 번호로 비교하면 어느 쪽이 T6 이든 T06 이든
    # 같은 공구로 이어진다 (옛 표기가 남아 있는 DB 에서도 그대로 동작한다).
    if not only_unlinked:
        db.execute(text("UPDATE workingstep SET tool_id = NULL"))

    tool_by_number = index_by_number(
        db.execute(text("SELECT tool_code, tool_id FROM tool WHERE tool_code IS NOT NULL"))
    )
    linked = unlinked = 0
    steps = db.query(Workingstep)
    if only_unlinked:
        steps = steps.filter(Workingstep.tool_id.is_(None))
    for ws in steps.all():
        # tool_number(정수)가 1순위, 그것이 비어 있으면 xml_tool_code 표기에서 번호를 뽑는다.
        number = ws.tool_number if ws.tool_number else tool_code_number(ws.xml_tool_code)
        tool_id = tool_by_number.get(number) if number is not None else None
        ws.tool_id = tool_id
        if tool_id is None:
            unlinked += 1
        else:
            linked += 1
    db.flush()
    return linked, unlinked


def replace_tool_master(rows, keep_extensions=True, allow_drop_extensions=False):
    """검사를 통과한 행으로 공구 마스터를 통째로 교체한다. 통계 dict 를 돌려준다.

    ORM 객체가 아니라 Core INSERT 에 모든 열을 명시해 넣는다. 그래야 빈 칸이 확실히 NULL 로
    들어간다(열을 빼면 DB 가 DEFAULT 로 채운다 — 모르는 코너 R 이 0, 모르는 날 수가 1 이 된다).

    keep_extensions 는 기존 공구의 확장 영역을 같은 공구인 새 행으로 옮길지다. CSV · XLSX 에는 적을 칸이 없어서
    기본이 True 다. XML 로 올릴 때는 False 를 준다 — 파일에서 지웠으면 DB 에서도 지워야 한다. 옮길 데가 없는
    확장 영역이 있으면 ToolMasterError 로 멈추고, allow_drop_extensions 이면 버리고 진행한다.
    """
    # 늦게 불러온다: 두 모듈 모두 이 모듈의 표기 규칙(_cell_out)을 가져다 쓴다.
    from tool_assignment import relink_job_tool_assignments
    from tool_xml import carry_over_extensions, describe_lost, extension_names

    db = SessionLocal()
    try:
        kept = 0
        if keep_extensions:
            old_rows = _tool_rows(db.connection(), lock=True)
            lost = carry_over_extensions(rows, old_rows)
            if lost and not allow_drop_extensions:
                described = [describe_lost(row) for row in lost]
                raise ToolMasterError(
                    f"공구 {len(lost)}개의 인서트 · 홀더 · 추천 절삭조건이 사라집니다.",
                    described
                    + ["CSV · XLSX 에는 이 정보를 적을 칸이 없습니다. 제원이 같은 공구에는 저절로 옮겨지지만, 위 공구는 "
                       "새 파일에서 없어졌거나 제원이 달라졌습니다. 공구 마스터 XML 을 고쳐서 넣으면 함께 바꿀 수 있습니다."],
                    lost=described)
            kept = sum(1 for row in rows if extension_names(row))
        deleted = db.query(Tool).delete(synchronize_session=False)
        db.execute(Tool.__table__.insert(), [{col: row[col] for col in TOOL_DB_COLUMNS} for row in rows])
        linked, unlinked = relink_workingsteps(db)
        # 사람이 Job 마다 지정한 공구는 T번호가 아니라 지정할 때의 제원(스냅샷)으로 다시 찾는다.
        # 그래서 공구를 다른 포트로 옮기거나 마스터를 고쳐 올려도 그 Job 의 기록은 바뀌지 않는다.
        job_linked, job_unlinked = relink_job_tool_assignments(db.connection())
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    # 삭제·삽입으로 밀린 번호를 1번부터 다시 정렬한다 (가공 이력 연결도 함께 옮긴다).
    # 교체는 이미 커밋됐으므로, 여기서 실패해도 교체 실패로 보고하지 않고 경고만 남긴다.
    try:
        resequenced = resequence_tool_ids()
    except Exception as e:
        print(f"    - [경고] tool_id 정리 실패 (공구 마스터 교체는 완료): {e}")
        resequenced = 0
    return {
        "deleted": deleted,
        "inserted": len(rows),
        "mounted": sum(1 for r in rows if r["tool_code"]),
        "linked": linked,
        "unlinked": unlinked,
        "job_linked": job_linked,
        "job_unlinked": job_unlinked,
        "extensions_kept": kept,
        "resequenced": resequenced,
    }


def add_tool(row):
    """새 공구 하나를 공구 마스터의 맨 뒤에 더한다 (대시보드 '공구 추가'). ImportResult 를 돌려준다.

    row 는 tool_xml.new_tool_row 나 parse_single_tool_xml 이 검사를 마친 행이다. 다른 공구와 그 연결은 건드리지
    않는다. 연결할 공구가 없던 가공 이력과 Job 지정만 새 공구와 맞는지 다시 본다 (교체할 때와 같은 규칙).
    """
    from tool_assignment import relink_job_tool_assignments

    db = SessionLocal()
    try:
        _refuse_duplicate(row, _tool_rows(db.connection(), lock=True))
        db.execute(Tool.__table__.insert(), {col: row[col] for col in TOOL_DB_COLUMNS})
        linked, unlinked = relink_workingsteps(db, only_unlinked=True)
        job_linked, job_unlinked = relink_job_tool_assignments(db.connection(), only_unlinked=True)
        db.commit()
    except ToolMasterError as e:
        db.rollback()
        return _refused(e)
    except Exception as e:
        db.rollback()
        print(f"    - [오류] 공구 추가 실패 (기존 공구 마스터 유지): {e}")
        return ImportResult(ok=False, message=f"DB 에 넣지 못했습니다: {e}")
    finally:
        db.close()

    print(f"    - 공구 추가: {row['tool_code'] or '미장착'} {row['model_code'] or ''} "
          f"(가공 이력 {linked}건 · Job 지정 {job_linked}건 연결)")
    return ImportResult(ok=True, message="공구를 추가했습니다.", inserted=1, mounted=1 if row["tool_code"] else 0,
                        linked=linked, unlinked=unlinked, job_linked=job_linked, job_unlinked=job_unlinked,
                        archived=archive_tool_master() or "", doubts=_doubts([row]))


def _doubts(rows):
    """규격에는 맞지만 다시 볼 칸. 예: 'T08 GBN100 corner_radius: 볼 엔드밀인데 …'"""
    from tool_xml import doubtful_cells
    return [f"{' '.join(filter(None, (row['tool_code'] or '미장착', row['model_code'])))} {column}: {why}"
            for row in rows for column, why in doubtful_cells(row)]


def _refuse_duplicate(row, tools):
    """같은 T번호의 공구나, T번호 없이 모든 칸이 똑같은 재고가 이미 있으면 ToolMasterError."""
    if row["tool_code"]:
        number = tool_code_number(row["tool_code"])
        twin = next((t for t in tools if tool_code_number(t["tool_code"]) == number), None)
        if twin:
            raise ToolMasterError(f"{row['tool_code']} 에는 이미 다른 공구가 있습니다.", [
                f"tool_code: {_tool_label(twin)} 이 쓰고 있습니다. 그 자리의 공구를 바꾸려면 공구 마스터 파일을 고쳐서 "
                "교체하세요"])
    else:
        # XML 에는 T번호를 포함해 모든 칸이 들어 있어서, 해시가 같으면 똑같은 재고다
        twin = next((t for t in tools if t["spec_xml_sha256"] == row["spec_xml_sha256"]), None)
        if twin:
            raise ToolMasterError("모든 칸이 똑같은 재고가 이미 있습니다.", [
                f"stock_count: {_tool_label(twin)} 과 같습니다. 수량이 늘었으면 공구 마스터 파일에서 재고를 고치세요"])


def _refused(error):
    """반영하지 않은 이유(ToolMasterError)를 찍고 ImportResult 로 돌려준다."""
    print(f"    - [반영 안 함] {error.summary} 기존 공구 마스터는 그대로입니다.")
    for problem in error.problems[:30]:
        print(f"        · {problem}")
    if len(error.problems) > 30:
        print(f"        · … 외 {len(error.problems) - 30}곳")
    return ImportResult(ok=False, message=error.summary, problems=error.problems, lost=error.lost)


def _read_or_report(file_path):
    """파일을 검사해 (행 목록, None) 또는 (None, 실패 ImportResult) 를 돌려준다."""
    print(f"\n  -> [Tool Inserter] 공구 마스터 파일 읽는 중: {os.path.basename(file_path)}")
    try:
        return parse_tool_master(file_path), None
    except ToolMasterError as e:
        return None, _refused(e)
    except Exception as e:
        print(f"    - [오류] 공구 마스터 파일을 읽지 못했습니다: {e}")
        return None, ImportResult(ok=False, message=f"파일을 읽지 못했습니다: {e}")


def parse_and_insert_tools(file_path, allow_drop_extensions=False):
    """파일로 공구 마스터를 교체한다 (대시보드 업로드 — 사람이 고른 파일이라 항상 반영).

    CSV · XLSX 로 바꾸면 확장 영역을 잃는 공구가 있을 때는 바꾸지 않고 그 목록을 돌려준다. 잃어도 된다고 확인한
    경우에만 allow_drop_extensions 를 준다. ImportResult 를 돌려준다. 수집기는 sync_from_watch_folder 를 쓴다.
    """
    rows, failure = _read_or_report(file_path)
    if failure:
        return failure
    if _is_xml(file_path):
        return _apply(rows, keep_extensions=False)
    return _apply(rows, allow_drop_extensions=True) if allow_drop_extensions else _apply(rows)


def sync_from_watch_folder(file_path):
    """수집기용: 감시 폴더의 공구 마스터 파일을 반영하되, 반영할 이유가 없으면 건너뛴다.

    수집기는 기동할 때 감시 폴더의 기존 파일을 모두 다시 처리한다. 보관소 복원으로 놓인
    '공구 마스터.xml' 이 감시 폴더에 그대로 남아 있으면, 그 뒤 대시보드에서 올린 새 공구 마스터가
    재시작할 때마다 옛 파일로 조용히 되돌아간다. 그래서 두 경우는 반영하지 않는다.
      - 내용이 지금 DB 와 같다            → 이미 반영됨 (재시작마다 다시 쓰지 않는다)
      - 내용이 다른데 마지막으로 반영된 보관본보다 오래된 파일이다 → 되돌림 방지, 경고만
    DB 를 초기화한 뒤 복원하면 DB 가 비어 있고 파일은 보관본보다 오래되지 않으므로 다시 채워진다.

    XML 이면 21개 열뿐 아니라 공구마다 spec_xml 의 해시까지 같아야 같은 내용이다. 확장 영역만 고친 파일도 있기
    때문이다. CSV · XLSX 에는 확장 영역이 없으므로 21개 열만 본다.
    """
    rows, failure = _read_or_report(file_path)
    if failure:
        return failure
    if rows_to_csv(rows) == export_tool_master_csv() and (
            not _is_xml(file_path) or [row["spec_xml_sha256"] for row in rows] == _spec_xml_hashes()):
        print("    - 지금 공구 마스터와 내용이 같아 건너뜁니다.")
        return ImportResult(ok=True, message="이미 반영된 내용입니다.")
    vault_copy = get_vault_path(TOOL_MASTER_XML_VAULT_FILENAME)
    if not os.path.exists(vault_copy):
        vault_copy = get_vault_path(TOOL_MASTER_VAULT_FILENAME)
    if os.path.exists(vault_copy) and os.path.getmtime(vault_copy) > os.path.getmtime(file_path):
        print(f"    - [반영 안 함] 마지막으로 반영된 공구 마스터({vault_copy})보다 오래된 파일입니다. "
              f"이 파일로 바꾸려면 대시보드 '공구 마스터' 화면에서 올리세요.")
        return ImportResult(ok=False, message="마지막으로 반영된 공구 마스터보다 오래된 파일입니다.")
    return _apply(rows, keep_extensions=False) if _is_xml(file_path) else _apply(rows)


def _spec_xml_hashes():
    """DB 에 있는 공구의 spec_xml 해시 (tool_id 순서)."""
    tool = Tool.__table__
    with engine.connect() as conn:
        return list(conn.execute(select(tool.c.spec_xml_sha256).order_by(tool.c.tool_id)).scalars())


def _apply(rows, **options):
    """공구 마스터를 교체하고 보관한다. options 는 replace_tool_master 의 것이다."""
    try:
        stats = replace_tool_master(rows, **options)
    except ToolMasterError as e:
        return _refused(e)
    except Exception as e:
        print(f"    - [오류] 공구 DB 교체 실패 (기존 공구 마스터 유지): {e}")
        return ImportResult(ok=False, message=f"DB 교체에 실패했습니다: {e}")

    result = ImportResult(ok=True, message="공구 마스터를 교체했습니다.",
                          archived=archive_tool_master() or "", doubts=_doubts(rows), **stats)
    print(f"    - 공구 마스터 교체 완료: {result.inserted}건 (장착 {result.mounted} · "
          f"미장착 {result.unmounted}), 기존 {result.deleted}건 삭제")
    print(f"    - Workingstep 공구 재연결: 연결 {result.linked}건 / 미연결 {result.unlinked}건"
          f"(장착 공구에 없는 T번호)")
    if result.job_linked or result.job_unlinked:
        print(f"    - Job 별 지정 공구 재연결: 연결 {result.job_linked}건 / 미연결 {result.job_unlinked}건"
              f"(새 마스터에 같은 제원의 공구가 없어 지정 당시 스냅샷으로만 남음)")
    if result.extensions_kept:
        print(f"    - 인서트 · 홀더 · 추천 절삭조건을 물려받은 공구: {result.extensions_kept}개")
    if result.archived:
        print(f"    - 보관: {result.archived}")
    print("")
    return result
