import datetime

from sqlalchemy import (CheckConstraint, Column, Integer, String, Float, Double, Boolean, DateTime,
                        JSON, ForeignKey, LargeBinary, Numeric, Text, UniqueConstraint, event, text)
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Session, deferred, relationship
from .database import Base

# ISO 14649 XML 원문 칸 (MySQL 은 MEDIUMTEXT, 시험용 SQLite 는 TEXT).
#
# XML 원문과 계획 XML 바이너리는 deferred() 로 선언한다. 행을 통째로 읽는 조회(db.query(Workingstep).all() 등)가
# 쓰지도 않는 원문까지 끌어오지 않게 하기 위해서다. 원문이 필요한 곳만 그 칸을 지정해 읽거나 undefer() 를 쓴다
# (세션을 닫은 뒤에 읽으면 DetachedInstanceError 다).
# 칸을 더할 때는 api/serializers.py 의 제외 이름에도 넣는다. 빠뜨리면 목록 API 가 행마다 SELECT 를 한 번씩 더 한다.
XML_TEXT = Text().with_variant(MEDIUMTEXT(), "mysql")


# 영어 요일 이름. weekday() 가 돌려주는 0~6 을 그대로 색인한다.
#
# strftime('%A') 나 calendar.day_name 을 쓰면 안 된다. 둘 다 **로케일에 따라 달라져서**
# 한국어 Windows 에서는 '금요일' 이 나온다(실측 확인). 장비 PC 의 지역 설정에 따라 DB 에
# 들어가는 값이 바뀌면 같은 컬럼에 영어와 한국어가 섞인다. weekday() 는 로케일과 무관하므로
# 고정 표를 직접 색인해 언제 어디서 돌려도 같은 영어 이름이 나오게 한다.
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday",
             "Friday", "Saturday", "Sunday")


def english_day_of_week(value):
    """가공 시작시각에서 영어 요일을 뽑는다. 알 수 없으면 None.

    value 는 datetime 일 수도, 'YYYY-MM-DD HH:MM:SS' 문자열일 수도 있다.
    (xml_parser 는 XML 의 StartTime 문자열을 그대로 컬럼에 넣고 DB 가 변환한다)
    """
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        dt = value
    elif isinstance(value, datetime.date):
        return DAY_NAMES[value.weekday()]
    else:
        text_value = str(value).strip().replace("T", " ")
        if not text_value:
            return None
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d"):
            try:
                dt = datetime.datetime.strptime(text_value[:26], fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return None
    return DAY_NAMES[dt.weekday()]

class User(Base):
    """대시보드 로그인 계정.

    가공 데이터를 누가 넣었는지 남기기 위한 계정이다. 로그인한 사람의 `worker_name` 이
    업로드 시 그 Job 의 env_memo.worker_name 으로 들어간다.

    비밀번호는 절대 평문으로 두지 않는다. `backend/auth.py` 가 PBKDF2-HMAC-SHA256 으로
    1회용 소금(salt)과 함께 해싱한 문자열만 여기 담는다.
    """
    __tablename__ = "app_user"
    __table_args__ = {'comment': '대시보드 로그인 계정 (작업자 이름 포함)'}

    user_id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), nullable=False, unique=True, comment='로그인 아이디')
    password_hash = Column(String(255), nullable=False, comment='PBKDF2 해시 (평문 저장 안 함)')
    worker_name = Column(String(50), nullable=False, comment='작업자 이름 (env_memo 에 기록)')
    created_at = Column(DateTime, comment='가입 시각')
    last_login_at = Column(DateTime, comment='마지막 로그인 시각')


class PendingSignup(Base):
    """관리자 승인을 기다리는 가입 신청.

    승인하기 전까지는 `app_user` 에 계정을 만들지 않는다. 미승인 계정을 먼저 만들어 두면
    '계정은 있는데 로그인은 막힌' 상태가 생기고, 그 상태를 코드 곳곳에서 계속 구분해 다뤄야
    한다. 대기 줄을 따로 두면 승인을 통과한 것만 계정이 된다.

    승인·거절은 대시보드가 아니라 제조 DB Controller 의 '유저 관리' 창
    (`backend/user_manager.py`)에서 한다. 승인하면 이 행이 `app_user` 로 옮겨지고,
    거절하면 지워진다.
    """
    __tablename__ = "app_pending_signup"
    __table_args__ = {'comment': '관리자 승인 대기 중인 가입 신청'}

    pending_id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), nullable=False, unique=True, comment='가입할 아이디')
    worker_name = Column(String(50), nullable=False, comment='작업자 이름')
    password_hash = Column(String(255), nullable=False, comment='PBKDF2 해시 (평문 저장 안 함)')
    created_at = Column(DateTime, comment='신청 시각')


class AppSession(Base):
    """로그인 세션. 브라우저를 새로고침해도 로그인이 풀리지 않게 하는 근거다.

    Streamlit 의 session_state 는 웹소켓 세션에 묶여 있어 새로고침하면 사라진다. 그래서
    로그인할 때 난수 토큰을 만들어 URL 질의문자열로 넘기고, 그 토큰의 **해시**를 여기 둔다.

    토큰 자체가 아니라 해시를 저장하는 이유는 비밀번호와 같다. DB 를 들여다본 사람이 그대로
    로그인할 수 있으면 안 된다. 토큰은 256비트 난수라 사전 공격이 통하지 않으므로 느린
    해시(PBKDF2)까지는 필요 없고 SHA-256 으로 충분하다.
    """
    __tablename__ = "app_session"
    __table_args__ = {'comment': '로그인 세션 (새로고침 유지용)'}

    session_id = Column(Integer, primary_key=True, autoincrement=True)
    token_hash = Column(String(64), nullable=False, unique=True, comment='토큰 SHA-256')
    user_id = Column(Integer, ForeignKey("app_user.user_id", ondelete="CASCADE"),
                     nullable=False, comment='계정')
    created_at = Column(DateTime, comment='발급 시각')
    expires_at = Column(DateTime, nullable=False, comment='만료 시각')


class Part(Base):
    __tablename__ = "part"
    __table_args__ = {'comment': '가공 대상 부품 마스터 정보'}

    # 이름을 PK로 쓰면 한글/공백/이름 변경이 그대로 키에 박히고 자식 테이블까지 전파되므로,
    # 키는 의미 없는 일련번호(1부터 증가)로 두고 사람이 읽는 이름은 part_name 속성으로 분리한다.
    part_code = Column(Integer, primary_key=True, autoincrement=True, comment='부품 고유 번호 (1부터 자동 증가)')
    part_name = Column(String(100), nullable=False, unique=True, comment='부품 이름 (수집 폴더 {프로젝트}/{부품})')
    project_code = Column(String(50), comment='프로젝트 (수집 폴더 {프로젝트}/{부품})')
    # 소재는 업로드 화면에서 정한다 (job_manager.set_part_material). TDMS·NC 에는 소재 정보가 없고,
    # 장비 XML 의 MaterialCode 는 비어 있을('Unknown') 때만 채운다.
    material_code = Column(String(50), comment='소재 (업로드 화면에서 입력, XML MaterialCode 는 비어 있을 때만)')
    # 소재(블록) 크기 — ISO 14649 의 rawpiece. 업로드 화면에서 입력한다 (job_manager.set_part_stock).
    # 워킹스텝의 가공 형상 분류(slot · step · planar_face …)는 형상 둘레가 벽인지 소재 끝까지 뚫렸는지로 정하므로
    # 이 값이 있어야 한다. 없으면 형상 분류 · 크기 · 제거 체적 · 반경 절입을 기록하지 않는다 (parsers/nc_geometry.py).
    stock_x = Column(Float, comment='소재(블록) 크기 X (mm, 공작물 X 방향, ISO 14649 rawpiece). 없으면 가공 형상 분류를 기록하지 않음')
    stock_y = Column(Float, comment='소재(블록) 크기 Y (mm, 공작물 Y 방향)')
    stock_z = Column(Float, comment='소재(블록) 두께 Z (mm, 윗면이 공작물 Z0)')
    stock_origin = Column(String(20), comment='공작물 원점 위치: corner(소재 윗면의 X·Y 가장 작은 모서리, 기본) / center(윗면 가운데)')
    # STEP-NC 공정계획 XML 의 workpiece 에서 온다. NC 만 있는 부품에는 stock_shape 기본값 말고는 비어 있다.
    stock_shape = Column(String(20), server_default=text("'block'"), comment='소재 형상 (block: 밀링 직육면체 / cylinder: 선반 원통)')
    stock_geometry = Column(JSON, comment='소재 상세 기하 (원통 radius·height·z_offset 또는 확장 원점 정보)')
    material_standard = Column(String(50), comment='소재 규격 코드 (예: KS_D6701, JIS_G4053)')
    global_tolerance = Column(Float, comment='부품 전역 공차 (mm, ISO 14649 global_tolerance)')

    workplans = relationship("Workplan", back_populates="part", cascade="all, delete-orphan")


class Workplan(Base):
    __tablename__ = "workplan"
    __table_args__ = (
        # 기존에 문자열 PK로 표현하던 "부품 + 프로그램 + NC 해시" 조합은 유일 제약으로 옮겨,
        # 중복 차단 기능은 그대로 두고 PK는 숫자 대리키로 유지한다.
        UniqueConstraint('part_code', 'program_code', 'nc_hash', name='uq_workplan_identity'),
        {'comment': 'ISO14649 Workplan: 단일 NC 프로그램(코드) 단위의 정적 계획'},
    )

    workplan_id = Column(Integer, primary_key=True, autoincrement=True, comment='Workplan 고유 번호 (1부터 자동 증가)')
    part_code = Column(Integer, ForeignKey("part.part_code", ondelete="CASCADE"), nullable=False)
    # 가공 프로그램: TDMS CNC-ProgramName 중 실제로 절삭한 프로그램 (그 전에는 NC 첫머리 <O1110.NC>)
    program_code = Column(String(50), comment='NC 프로그램 (TDMS CNC-ProgramName 의 가공 프로그램, 없으면 NC 첫머리)')
    nc_hash = Column(String(32), comment='NC 원본 내용 MD5 앞 8자리 (같은 이름·다른 내용 구분용)')
    # NC 원본 경로는 workplan_file_archive.nc_raw_path 로 옮겼다.
    # 보관소 사본은 원본과 같은 자리에 있다 (backend/vault_layout.py).
    # nc_hash 는 경로가 아니라 uq_workplan_identity 를 이루는 신원 값이라 여기 남는다.

    # 이 계획이 어디서 왔는지. 기본값은 DB 가 넣는다(server_default) — 새로 만든 DB 와 컬럼을 붙여 올린 DB 의 구조가
    # 같아야 하고, 원시 SQL 로 넣는 행도 NOT NULL 에 걸리지 않아야 한다.
    # STEPNC_XML 계획의 nc_hash 는 'XML:<plan_xml_hash>' 이고, NC 가 나중에 와도 바뀌지 않는다.
    process_type = Column(String(20), nullable=False, server_default=text("'milling'"),
                          comment='가공 도메인 (milling / turning / mill_turn)')
    plan_source = Column(String(20), nullable=False, server_default=text("'NC'"),
                         comment='워킹스텝 출처: NC(NC 파싱, 기본) / STEPNC_XML(공정계획 XML 기준, NC 가 덮어쓰지 않음)')
    plan_xml_hash = Column(String(32), comment='STEP-NC 공정계획 XML 정규형 SHA-256 앞 16자리 (nc_hash = XML:<이 값>)')
    setup_name = Column(String(50), comment='셋업 이름 (예: SETUP_TOP, SETUP_B_RIGHT)')
    setup_number = Column(Integer, comment='셋업 순번 (1부터)')
    plan_version = Column(String(20), comment='공정계획 XML 버전 (예: v1.0)')

    part = relationship("Part", back_populates="workplans")
    workingsteps = relationship("Workingstep", back_populates="workplan", cascade="all, delete-orphan")
    jobs = relationship("Job", back_populates="workplan", cascade="all, delete-orphan")
    file_archive = relationship("WorkplanFileArchive", back_populates="workplan",
                                cascade="all, delete-orphan", uselist=False)

class Tool(Base):
    """공구 마스터 (ISO 14649 기반) — 매거진에 장착된 공구와 미장착 재고를 함께 담는다.

    `tool_code` 는 매거진 포트 번호라 장착된 공구에만 있고, 미장착 재고는 NULL 이다.
    (UNIQUE 는 NULL 을 여러 개 허용한다.) 장착된 공구는 NC/XML 이 T번호로 부르므로 분류·직경·
    날 수가 반드시 있어야 하고, 이를 CHECK 로 강제한다. 미장착 재고에는 시트에 '?' 로만 적힌
    행이나 인서트처럼 그 셋이 없는 것이 섞여 있어 강제하지 않는다.

    DDL 은 docs/tool_iso14649_schema.sql 과 같고(verify_tool_csv.py 가 대조한다), 데이터 원본은
    docs/tool_iso14649.csv 다. 공구 마스터는 tool_inserter.py 만 교체한다.
    """
    __tablename__ = "tool"
    __table_args__ = (
        CheckConstraint(
            "tool_code IS NULL OR (iso14649_class IS NOT NULL AND cutter_diameter IS NOT NULL "
            "AND number_of_teeth IS NOT NULL)",
            name="chk_tool_mounted_complete"),
        {'comment': '공구 마스터 (ISO 14649 기반, 매거진 장착 공구 + 미장착 재고)'},
    )

    # [1] 식별 · 제조사
    tool_id = Column(Integer, primary_key=True, autoincrement=True)
    # 표준 표기는 두 자리 0 채움 (T01 · T06 · T29). 규칙은 backend/tool_codes.py 한 곳.
    # 매칭은 이 문자열이 아니라 **번호**로 한다 (NC 는 T6 으로 적기 때문).
    tool_code = Column(String(20), unique=True, comment='매거진 포트 T번호 (T01·T06). 미장착 재고는 NULL')
    manufacturer = Column(String(50), comment='제조사명')
    model_code = Column(String(100), comment='제조사 카탈로그 형번')
    # [2] ISO 14649 분류
    iso14649_class = Column(String(50), comment='ISO 14649-111 공구 엔티티 (ENDMILL, TWIST_DRILL ...)')
    hand_of_cut = Column(String(10), server_default=text("'RIGHT'"), comment='절삭 방향 (RIGHT/LEFT/NEUTRAL)')
    # [3] 공통 치수 (mm)
    cutter_diameter = Column(Numeric(6, 3), comment='직경 Dc')
    shank_diameter = Column(Numeric(6, 3), comment='생크 직경 Ds / Dcon')
    cutting_edge_length = Column(Numeric(6, 2), comment='절삭날 길이 APMX / Lc')
    overall_length = Column(Numeric(6, 2), comment='전체 길이 OAL')
    usable_length = Column(Numeric(6, 2), comment='유효장 LU')
    # [4] 공구 종류별 치수
    corner_radius = Column(Numeric(5, 3), server_default=text("'0.000'"), comment='코너 R / 볼 반경 RE')
    point_angle = Column(Numeric(5, 2), comment='드릴 선단각 (°)')
    approach_angle = Column(Numeric(5, 2), comment='진입각 KAPR (°)')
    helix_angle = Column(Numeric(4, 2), comment='비틀림각 (°)')
    # [5] 절삭날 · 재질
    number_of_teeth = Column(Integer, server_default=text("'1'"), comment='날 수 Z')
    tool_material = Column(String(30), comment='모재 재질 (CARBIDE, HSS ...)')
    coating_type = Column(String(50), comment='코팅 (TiAlN, DLC, UNCOATED ...)')
    coolant_through = Column(Boolean, server_default=text("'0'"), comment='내부 급유 지원')
    # [6] 재고 · 세팅
    stock_count = Column(Integer, server_default=text("'0'"), comment='재고 수량')
    gauge_length = Column(Numeric(6, 3), comment='홀더 장착 후 게이지 라인 길이 (mm)')
    memo = Column(Text, comment='비고')
    # [7] ISO 14649 XML. 공구 마스터 파일(CSV · XLSX)에는 없는 칸이라 tool_inserter.TOOL_COLUMNS 에 넣지 않는다.
    #     자리(memo 다음, created_at 앞)는 schema_patch 의 AFTER · docs/tool_iso14649_schema.sql 과 같아야 한다.
    tool_domain = Column(String(20), server_default=text("'UNKNOWN'"),
                         comment='공구 적용 도메인 (MILLING / TURNING / COMMON / UNKNOWN: 정체불명·인서트 등 미분류)')
    spec_xml = deferred(Column(XML_TEXT, comment='ISO 14649 공구 클래스별 스펙 XML (DB 값에서 다시 직렬화한 정규 형태 + 확장 노드)'))
    spec_xml_version = Column(String(20), comment='spec_xml 스키마 버전 (예: 1.0)')
    spec_xml_sha256 = Column(String(64), comment='spec_xml 정규형(c14n2 + strip_text)의 SHA-256')
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"), comment='등록 시각')
    updated_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
                        comment='수정 시각')

    workingsteps = relationship("Workingstep", back_populates="tool")


class Workingstep(Base):
    """Workplan 안의 가공 단위 (ISO 14649 machining_workingstep).

    가공 형상 · 가공 공정(황삭/정삭)과 전략 · 절삭 조건(S·F) · 공구가 모두 같은 이어진 절삭 패스가 한 행이다.
    규칙은 parsers/nc_parser.py 의 "워킹스텝 분리 규칙" 한 곳 (형상 · 절입은 parsers/nc_geometry.py).
    형상은 실제 공구 지름으로 깎인 자리를 따라가 가른다: Ø12 로 네 줄을 깎아 슬롯 두 개를 낸 O0911(Job 1)은
    2행, 공구 하나로 조건을 바꿔 가며 깎은 실험(O1110)은 조건마다 한 행이다. 같은 자리를 얇게 다시 깎은
    정삭 패스는 황삭과 다른 행이다. NC 가 없을 때만 XML 의 ToolNumbers(공구 호출 순서)로 공구당 한 행을
    만들고, 그 행의 NC 칸(pass_count ~ toolpaths)은 비어 있다.
    """
    __tablename__ = "workingstep"
    __table_args__ = {'comment': 'ISO14649 Workingstep: Workplan 내의 개별 가공 단위 (가공 형상 · 공정(황삭/정삭)·전략 · 절삭조건 · 공구가 같은 이어진 절삭 패스)'}

    step_id = Column(Integer, primary_key=True, autoincrement=True)
    workplan_id = Column(Integer, ForeignKey("workplan.workplan_id", ondelete="CASCADE"), nullable=False)
    tool_id = Column(Integer, ForeignKey("tool.tool_id", ondelete="SET NULL"), comment='연결된 공구 ID')
    # NC 가 정한 ISO 14649-11 공정. NC 가 정하지 못한 행(절삭 없이 호출만 된 공구)은 사람이 적은 값을 둔다.
    operation_type = Column(String(50), comment='ISO 14649 가공 공정 (NC 파싱: bottom_and_side_rough_milling, plane_finish_milling, drilling 등)')

    step_order = Column(Integer, nullable=False, comment='가공 순서 (NC 에서 깎은 순서, 1부터)')
    tool_number = Column(Integer, nullable=False, comment='호출된 공구 번호 (예: 11, 15, 16, 17)')
    # 표준 표기로 적는다 (NC/XML 이 T6 으로 적어도 T06 으로 기록).
    # 공구 마스터와의 연결은 아래 tool_number(정수)로 한다.
    xml_tool_code = Column(String(50), comment='호출 공구 표준 표기 (T06 형태)')
    feed_rate = Column(Float, comment='가공 이송속도 (mm/min, NC코드 파싱)')
    spindle_speed = Column(Float, comment='스핀들 주축 회전수 (RPM, NC코드 파싱)')
    # 공작물 Z0 을 소재 윗면으로 보고, 앞 층이나 다른 공구(정면 밀링)가 이미 깎은 높이에서 잰 실제 절입.
    depth_of_cut = Column(Float, comment='축방향 절입 ap (mm, NC: 소재 격자에서 실제로 깎은 두께, 패스 중 가장 큰 값)')
    radial_cutting_depth = Column(Float, comment='반경 절입 ae (mm, 실제로 깎인 폭, 패스 중 가장 큰 값. 공구 지름을 모르면 NULL)')
    # pass_count ~ cutting_distance 는 V3.3.1, radial_cutting_depth · removed_volume · feature_* · strategy ·
    # toolpaths 는 V3.3.2 에서 생겼다. 예전 판에서 만든 행은 비어 있다 — backend/resync_workingsteps.py 로 NC 에서
    # 다시 채운다. 줄 번호는 파일의 실제 줄이라 NC 를 편집기로 열어 바로 찾을 수 있고, 나중에 TDMS 실행 블록과
    # 맞춰 스텝별 가공 시각을 붙일 때 쓴다.
    pass_count = Column(Integer, comment='이 스텝의 절삭 패스 수 (절삭 없이 호출만 된 공구는 0)')
    nc_line_start = Column(Integer, comment='NC 시작 줄 번호 (이 스텝 첫 절삭 블록, NC 파일 첫 줄이 1)')
    nc_line_end = Column(Integer, comment='NC 끝 줄 번호 (이 스텝 마지막 절삭 블록)')
    start_position = Column(JSON, comment='절삭 시작 위치 (공작물 좌표 mm, X·Y·Z: 첫 절삭 블록 직전, 모르는 축은 null)')
    end_position = Column(JSON, comment='절삭 끝 위치 (공작물 좌표 mm, X·Y·Z: 마지막 절삭 블록 뒤)')
    cutting_distance = Column(Double, comment='절삭 경로 길이 (mm, NC: 이 스텝 패스들의 G01~G03·고정 사이클 이동 합)')
    removed_volume = Column(Double, comment='제거 체적 (mm³, 소재 격자 기준: 공작물 Z0 을 소재 윗면으로 봄)')
    # 같은 형상을 황삭·정삭 두 스텝이 깎으면 두 행의 feature_no 가 같다 (ISO 14649 의 its_feature).
    feature_no = Column(Integer, comment='가공 형상 번호 (Workplan 안에서 1부터, 같은 번호 = 같은 형상: 공구 지름으로 깎인 자리가 이어진 덩어리)')
    feature_type = Column(String(30), comment='ISO 14649 가공 형상 추정 (slot / planar_face / pocket / round_hole / general)')
    feature_geometry = Column(JSON, comment='가공 형상 크기 (mm: width·length·depth·floor_z·x·y, 근거 공구 지름 basis)')
    strategy = Column(String(30), comment='가공 전략 (unidirectional / bidirectional / contour / helical / circular, 드릴링은 NULL)')
    toolpaths = Column(JSON, comment='패스별 경로 (ISO 14649 toolpath: NC 줄·시작/끝·Z·ap·ae·길이·체적 목록)')
    # 아래는 STEP-NC 공정계획 XML 로 만든 워킹스텝(workplan.plan_source = 'STEPNC_XML')에만 있다. NC 로 만든 행은 비어 있다.
    plan_step_id = Column(String(50), comment='STEP-NC XML working_step 의 its_id (예: WS01)')
    feature_id_ref = Column(String(50), comment='STEP-NC XML feature 의 its_id (예: F_slot_1)')
    operation_id_ref = Column(String(50), comment='STEP-NC XML operation 의 its_id (예: OP01_SLOT1_ROUGH)')
    allowance = Column(Float, comment='가공 여유량 (mm, 황삭 후 정삭 잔여량)')
    setup_info = Column(JSON, comment='셋업 정보 (work_offset, safe_z, approach_dir, clamp_note)')
    plan_note = Column(Text, comment='공정계획 근거 메모 (순서 이유, 공구 선정 근거, 예상 Ra 등)')
    planned_tool_spec = deferred(Column(XML_TEXT, comment='STEP-NC XML 에 명시된 계획 공구 스펙 XML 조각 (<tool_reference> ... </tool_reference>)'))
    spec_xml = deferred(Column(XML_TEXT, comment='이 워킹스텝의 경량 ISO 14649 XML 조각 (대용량 <its_toolpath><moves> 본문 제외; 전체 원문은 workplan_file_archive.stepnc_xml_content)'))

    workplan = relationship("Workplan", back_populates="workingsteps")
    tool = relationship("Tool", back_populates="workingsteps")


class Job(Base):
    __tablename__ = "job"
    __table_args__ = {'comment': 'Workplan을 바탕으로 수행된 실제 1회성 가공 이력'}

    job_id = Column(Integer, primary_key=True, autoincrement=True, comment='가공 이력 고유 ID')
    source_folder = Column(String(255), unique=True, comment='기존 폴더명 기반의 원본 식별자')
    workplan_id = Column(Integer, ForeignKey("workplan.workplan_id", ondelete="CASCADE"), nullable=False)
    # 가공 요약은 TDMS(CNC 채널) + NC 코드로 계산한다 (tdms_visualizer._apply_window_to_job).
    # 예전에는 장비 XML 값을 그대로 넣었다 — summary_source 로 구분한다. XML 과의 차이는 compare_xml_tdms.
    # 시각은 모두 한국 시간이다 (TDMS 는 UTC 라 +9시간).
    work_id = Column(String(50), nullable=False, comment='작업 ID: 가공 시작 시각 YYMMDDHHMMSS (장비 XML WorkID 와 같은 규칙)')

    machine_code = Column(String(50), comment='장비 코드 (TDMS 파일명 앞부분, 예: DNM200)')
    machine_ip = Column(String(20), comment='장비 IP (장비 XML 에만 있다)')

    start_time = Column(DateTime, comment='가공 시작: 실행 사이클 시작 (TDMS CNC-ProgramMode, 한국 시간)')
    end_time = Column(DateTime, comment='가공 종료: 실행 사이클 끝 (TDMS, 한국 시간)')

    cutting_seconds = Column(Double, comment='절삭시간 (초): 절삭 G코드(G01~G03·고정 사이클) + 이송 + 주축인 시간')
    moving_distance = Column(Double, comment='총 이동거리 (mm): 실행 사이클 X·Y·Z 실제 이동 합 (공구 길이 보정 G43/G49 등 위치 표시 점프 제외)')
    cutting_moving_distance = Column(Double, comment='절삭 이동거리 (mm): NC 절삭 경로 길이 (NC 블록 대조가 맞을 때, 아니면 TDMS 실측)')

    is_finish = Column(Boolean, comment='프로그램 끝까지 실행 (M02/M30 또는 마지막 블록 근처, 근거는 machining_window)')
    is_error = Column(Boolean, comment='장비 에러 (장비 XML 에만 있다, 없으면 NULL)')
    # 위 가공 요약(시작·종료·절삭시간·이동거리·완료 여부)을 어디서 얻었는지.
    #   TDMS TDMS CNC 채널(+NC 코드)로 계산했다 (tdms_visualizer). 기준값이다. 시작·종료는 실행 사이클,
    #        절삭 이동거리는 NC 코드의 절삭 경로 길이다. 나중에 XML 이 와도 덮어쓰지 않는다.
    #   XML  TDMS 기준으로 바꾸기 전에 XML 값으로 적힌 Job (schema_patch 가 표시). TDMS 를 다시 변환해도
    #        빈 칸만 채우고 이미 적힌 값은 바꾸지 않는다.
    #   NULL 아직 임시값 (TDMS·로그 파일명의 기록 시작 시각, TDMS 계산 전에 도착한 XML 값 등)
    summary_source = Column(String(10), comment='가공 요약 출처: TDMS(CNC 채널+NC 코드) / XML(예전 Job) / NULL(임시값)')
    
    machining_type = Column(String(100), nullable=True)   # 가공 종류 (수기 입력)

    # 프로젝트명·부품명은 part.project_code / part.part_name 하나만 쓴다.
    # 예전에는 Job 마다 덮어쓸 수 있는 사본(research_project / custom_part_name)을 따로 들고
    # 조회할 때마다 COALESCE 로 둘을 합쳤는데, 같은 사실이 두 곳에 적히니 어느 쪽이 맞는지
    # 알 수 없었다. 이제 Workplan -> Part 를 조인해 한 곳에서만 읽는다.

    # 파일 경로는 전부 job_file_archive 로 옮겼다.
    # (tdms_raw_path / tdms_parquet_raw_path / tdms_fft_parquet_raw_path 와 각 *_vault_path)
    # machining_window 는 경로가 아니라 판별 결과(JSON)라 여기 남는다.
    machining_window = Column(JSON, comment='TDMS 실가공 구간 판별 결과 (구간/실행 사이클/완료 근거/NC 프로그램/이동거리에서 뺀 위치 점프/DAQ 시계 보정값)')

    tool_conditions = Column(JSON, comment='런타임 공구 상태 (사용횟수, 오프셋 — 장비 XML 에만 있다)')

    workplan = relationship("Workplan", back_populates="jobs")
    machine_log = relationship("MachineLog", back_populates="job", cascade="all, delete-orphan", uselist=False)
    inspection = relationship("Inspection", back_populates="job", cascade="all, delete-orphan", uselist=False)
    env_memo = relationship("EnvMemo", back_populates="job", cascade="all, delete-orphan", uselist=False)
    surface_roughnesses = relationship("SurfaceRoughness", back_populates="job", cascade="all, delete-orphan")
    # 파일 경로는 전부 이쪽에 있다. job.file_archive.tdms_raw_path 처럼 읽는다.
    file_archive = relationship("JobFileArchive", back_populates="job",
                                cascade="all, delete-orphan", uselist=False)
    tool_assignments = relationship("JobToolAssignment", back_populates="job",
                                    cascade="all, delete-orphan")


class JobToolAssignment(Base):
    """Job 에서 T번호(매거진 포트)마다 실제로 꽂혀 있던 공구. 업로드 화면에서 사람이 지정한다.

    Workingstep.tool_id 와 무엇이 다른가
      Workingstep 은 Workplan(NC 프로그램)에 속해 같은 NC 를 돌린 Job 들이 함께 쓰고, 공구 연결은
      '지금 공구 마스터의 T번호' 로 자동으로 맺는다. 공구 마스터를 교체하면 과거 것까지 다시 맺는다.
      이 테이블은 '그 Job 에서 실제로 쓴 공구' 다. 같은 NC 를 다시 돌릴 때 공구를 바꿔 끼웠어도
      Job 마다 따로 남고, T번호가 없는 미장착 재고도 고를 수 있다.

    왜 스냅샷을 같이 두나
      공구 마스터는 파일로 통째로 교체되고 tool_id 도 새로 매겨진다(tool_inserter). tool_id 만 들고
      있으면 교체 뒤에 그 공구가 무엇이었는지 알 수 없다. 지정할 때의 제원을 스냅샷으로 남기고,
      교체 뒤에는 제원이 정확히 한 행과 같을 때만 tool_id 를 다시 잇는다
      (tool_assignment.relink_job_tool_assignments). 이을 행이 없으면 스냅샷이 근거로 남는다.

    tool_id 와 tool_snapshot 이 모두 NULL 인 행은 '사람이 확인했지만 공구 마스터에 없는 공구' 다.
    이 행이 있으면 T번호 자동 연결로 대신하지 않는다.
    """
    __tablename__ = "job_tool_assignment"
    __table_args__ = {'comment': 'Job 별 T번호 -> 실제 사용 공구 (업로드 때 지정, 공구 마스터 교체와 무관하게 유지)'}

    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), primary_key=True,
                    autoincrement=False, comment='가공 이력')
    tool_number = Column(Integer, primary_key=True, autoincrement=False,
                         comment='NC/XML 이 부른 공구 번호 (T6 -> 6, 공구 호출 전 구간은 0)')
    tool_id = Column(Integer, ForeignKey("tool.tool_id", ondelete="SET NULL"),
                     comment='지정한 공구 마스터 행 (마스터 교체 뒤 스냅샷 제원으로 다시 연결)')
    source = Column(String(10), nullable=False, comment='MANUAL: 화면에서 지정·확인')
    tool_snapshot = Column(JSON, comment='지정 시점 공구 제원 (공구 마스터 CSV 와 같은 글자 표기)')
    assigned_by = Column(String(50), comment='지정한 작업자')
    assigned_at = Column(DateTime, comment='지정 시각')
    tool_spec_xml = deferred(Column(XML_TEXT, comment='지정 시점 공구의 ISO 14649 XML 스냅샷 (공구 마스터 교체 시 불변 근거)'))

    job = relationship("Job", back_populates="tool_assignments")
    tool = relationship("Tool")


class MachineLog(Base):
    __tablename__ = "machine_log"
    __table_args__ = {'comment': '가공 단위 장비 알람 및 로그 요약 테이블 (Job과 1:1)'}

    log_id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), nullable=False, unique=True)
    max_spindle_load = Column(Float, comment='최대 스핀들 부하')
    max_spindle_rpm = Column(Float, comment='최대 스핀들 RPM')
    max_feed_rate = Column(Float, comment='최대 이송 속도(Feed Rate)')
    avg_spindle_rpm = Column(Float, comment='평균 스핀들 RPM')
    # 알람은 TDMS 에도, 지금 장비 로그에도 열이 없다. 모르면 0 이 아니라 NULL 로 둔다.
    alarm_count = Column(Integer, comment='알람 발생 횟수 (알 수 없으면 NULL)')
    critical_alarm_msg = Column(Text, comment='주요 알람 메시지 (존재 시)')
    # 위 최대·평균 값을 어디서 계산했는지. TDMS(CNC 채널, 약 27Hz 실행 사이클) 가 기준이고,
    # TDMS 가 없는 Job 만 장비 로그(10Hz)로 계산한다 (LOG). 예전 판(V3.3.0 전)에서 로그 없이 들어와 비어 있으면
    # 수집기가 TDMS 로 그 값만 채운다 (tdms_visualizer.fill_missing_machine_stats).
    stats_source = Column(String(10), comment='최대·평균 값 출처: TDMS / LOG')
    # 장비 로그에만 있는 장비 계산값(채터 수준·소리·절삭계수 추정 등) 요약. 열별 절삭 중 평균·최대·최소.
    # 형식은 parsers/log_parser.summarize_machine_indicators 참고.
    machine_indicators = Column(JSON, comment='장비 로그의 장비 계산값 요약 (열별 절삭 중 평균·최대·최소)')

    job = relationship("Job", back_populates="machine_log")
    file_archive = relationship("LogFileArchive", back_populates="machine_log",
                                cascade="all, delete-orphan", uselist=False)


class SurfaceRoughness(Base):
    __tablename__ = "surface_roughness"
    __table_args__ = {'comment': '표면조도 측정 결과 (1:N 측정 가능)'}
    
    roughness_id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), nullable=False)
    measure_name = Column(String(100), comment='측정 항목 또는 부위 이름 (예: Roughness_1)')
    
    ra = Column(Float, comment='산술평균거칠기 (Ra, μm)')
    rq = Column(Float, comment='제곱평균제곱근거칠기 (Rq, μm)')
    rz = Column(Float, comment='십점평균거칠기 (Rz, μm)')
    
    # 평가곡선 Parquet 경로는 surface_roughness_archive 로 옮겼다
    # (profile_parquet_raw_path). 보관소 자리는 vault_layout 로 계산한다.

    job = relationship("Job", back_populates="surface_roughnesses")
    file_archive = relationship("SurfaceRoughnessArchive", back_populates="surface_roughness",
                                cascade="all, delete-orphan", uselist=False)


class Inspection(Base):
    __tablename__ = "inspection"
    __table_args__ = {'comment': '가공 완료 후 품질 측정 테이블'}

    inspection_id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), nullable=False, unique=True)
    dimension_tolerance = Column(String(100), comment='치수 및 공차')
    surface_roughness_ra = Column(Float, comment='표면조도 Ra')
    surface_roughness_rz = Column(Float, comment='표면조도 Rz')
    pass_fail = Column(String(10), comment='합불 판정 (PASS/FAIL)')

    job = relationship("Job", back_populates="inspection")


class EnvMemo(Base):
    __tablename__ = "env_memo"
    __table_args__ = {'comment': '작업자, 환경, 수기 메모 테이블'}

    env_id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), nullable=False, unique=True)
    worker_name = Column(String(50), comment='작업자')
    # 사람이 업로드 화면에서 적는 칸이다. 비어 있으면 가공 시각의 외기 값을 자동으로 채운다
    # (backend/weather_service.py). 어느 칸이 자동인지는 weather_source 에 남는다.
    temperature = Column(Float, comment='온도 (℃, 수기 · 비어 있으면 가공 시각 외기 자동)')
    humidity = Column(Float, comment='습도 (%, 수기 · 비어 있으면 가공 시각 외기 자동)')
    # 가공 시작시각(job.start_time)에서 자동으로 채운다 (영어: Monday~Sunday).
    # 파생값이라 사람이 입력하지 않는다 — 아래 _sync_day_of_week 참고.
    day_of_week = Column(String(10), comment='요일 (job.start_time 에서 자동 계산, 영어)')
    chip_shape = Column(String(100), comment='칩 형태')
    abnormal_noise = Column(String(100), comment='이상 소음')
    free_memo = Column(Text, comment='자유 메모')
    # 가공 시각의 날씨 (backend/weather_service.py 가 채운다). 온도·습도 칸은 수기 값과 외기 값이
    # 같은 칸에 섞이므로, 자동으로 채운 칸의 이름을 weather_source 에 남겨 분석할 때 가른다.
    weather = Column(String(30), comment='날씨 (가공 시각 외기, 자동: 맑음/구름많음/흐림/비/눈 …)')
    weather_source = Column(String(100), comment="자동으로 채운 칸과 출처 (예: 'open-meteo:temperature,humidity,weather')")
    weather_time = Column(DateTime, comment='자동 기록에 쓴 기준 정시 (KST). NULL 이면 아직 자동 기록 전')

    job = relationship("Job", back_populates="env_memo")


class WorkplanFileArchive(Base):
    __tablename__ = "workplan_file_archive"
    __table_args__ = {'comment': 'Workplan 관련 대용량 파일 경로 및 원본 아카이브'}
    
    workplan_id = Column(Integer, ForeignKey("workplan.workplan_id", ondelete="CASCADE"), primary_key=True)
    # 예전에는 nc_file_path 한 칸에 xml_parser 가 Vault 경로를, nc_parser 가 원본 폴더 경로를
    # 섞어 넣어서 읽는 쪽이 어느 기준인지 알 수 없었다. 기준별로 칸을 나눈다.
    nc_raw_path = Column(String(1000), comment='NC 원본 파일 경로 (RAW_DATA_ROOT 기준 상대경로)')

    workplan = relationship("Workplan", back_populates="file_archive")
    nc_file_content = Column(LargeBinary(length=(2**32)-1), nullable=True, comment='NC 원본 바이너리 (최대 4GB LONGBLOB)')
    nc_file_sha256 = Column(String(64), nullable=True, comment='nc_file_content 저장 시점의 SHA-256 (복원 검증 기준값)')
    # STEP-NC 공정계획 XML 원본. 해시는 원본 바이트 그대로의 것(integrity.sha256_bytes)이고, 내용이 같은 계획인지 가리는
    # 정규형 해시(workplan.plan_xml_hash)와 다른 값이다. 정규형 해시를 넣으면 무결성 검사가 '손상' 으로 본다.
    stepnc_xml_raw_path = Column(String(1000), comment='STEP-NC 공정계획 XML 원본 경로 (RAW_DATA_ROOT 기준 상대경로)')
    stepnc_xml_content = deferred(Column(LargeBinary(length=(2**32)-1), nullable=True,
                                         comment='STEP-NC 공정계획 XML 원본 바이너리 (최대 15MB DB 이중화)'))
    stepnc_xml_sha256 = Column(String(64), nullable=True,
                               comment='stepnc_xml_content 원본 바이트의 SHA-256 (정규화하지 않음 — 무결성 검사가 원본 바이트를 다시 해시한다)')


class JobFileArchive(Base):
    __tablename__ = "job_file_archive"
    __table_args__ = {'comment': 'Job 원본 파일 아카이브 (TDMS 원본·Parquet 경로, 장비 XML 원본)'}
    
    job_id = Column(Integer, ForeignKey("job.job_id", ondelete="CASCADE"), primary_key=True)

    # *_raw_path 만 둔다. 장비가 어디에 떨궜는지는 '사실'이라 저장해야 하지만,
    # 보관소 안의 자리는 레코드로부터 계산되는 '규칙'이라 저장하지 않는다.
    # 규칙은 backend/vault_layout.py 한 곳에만 있다.
    xml_file_content = Column(LargeBinary(length=(2**32)-1), nullable=True, comment='XML 원본 바이너리 (최대 4GB LONGBLOB)')
    xml_file_sha256 = Column(String(64), nullable=True, comment='xml_file_content 저장 시점의 SHA-256 (복원 검증 기준값)')

    tdms_raw_path = Column(String(1000), comment='TDMS 원본 파일 경로')
    tdms_parquet_raw_path = Column(String(1000), comment='TDMS Time-domain Parquet 원본 경로')
    tdms_fft_parquet_raw_path = Column(String(1000), comment='TDMS FFT Parquet 원본 경로')

    job = relationship("Job", back_populates="file_archive")

    
class CadFileArchive(Base):
    __tablename__ = "cad_file_archive"
    __table_args__ = {'comment': '가공 대상 도면 원본 파일 아카이브 (STEP, STP, STL)'}
    
    cad_id = Column(Integer, primary_key=True, autoincrement=True)
    part_code = Column(Integer, ForeignKey("part.part_code", ondelete="CASCADE"), nullable=False)
    file_name = Column(String(255), comment='파일 원본명')
    file_type = Column(String(20), comment='파일 확장자 (step, stp, stl)')
    file_content = Column(LargeBinary(length=(2**32)-1), nullable=True, comment='CAD 원본 바이너리 (15MB 제한)')
    file_sha256 = Column(String(64), nullable=True, comment='file_content 저장 시점의 SHA-256 (복원 검증 기준값)')

    part = relationship("Part")


class SurfaceRoughnessArchive(Base):
    __tablename__ = "surface_roughness_archive"
    __table_args__ = {'comment': '표면조도 측정 결과 파일 경로 아카이브'}
    
    roughness_id = Column(Integer, ForeignKey("surface_roughness.roughness_id", ondelete="CASCADE"), primary_key=True)
    profile_parquet_raw_path = Column(String(1000), nullable=True, comment='평가곡선 Parquet 원본 경로')

    surface_roughness = relationship("SurfaceRoughness", back_populates="file_archive")


class LogFileArchive(Base):
    __tablename__ = "log_file_archive"
    __table_args__ = {'comment': 'MachineLog 관련 파일 경로 아카이브 (로그/CSV)'}
    
    log_id = Column(Integer, ForeignKey("machine_log.log_id", ondelete="CASCADE"), primary_key=True)
    log_raw_path = Column(String(1000), comment='원시 로그/CSV 원본 경로')

    machine_log = relationship("MachineLog", back_populates="file_archive")


# ---------------------------------------------------------------------------
# day_of_week 자동 채움
# ---------------------------------------------------------------------------
# job.start_time 을 채우는 곳이 8군데다 (xml/log/tdms 파서, 복구 backfill,
# tdms_visualizer). 그 자리마다 요일 계산을 끼워 넣으면 언젠가 한 곳이 빠지고, 그러면
# 같은 컬럼에 값이 있는 Job 과 없는 Job 이 섞인다. 그래서 '어디서 채우든' 한 번은 지나가는
# flush 직전에 딱 한 곳에서 맞춘다.
#
# 요일은 날짜로부터 계산되는 파생값이므로 사람이 고칠 값이 아니다. start_time 이 바뀌면
# 요일도 따라 바뀌어야 하니, 비어 있을 때만 채우는 게 아니라 **항상 동기화**한다.
@event.listens_for(Session, "before_flush")
def _sync_day_of_week(session, flush_context, instances):
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, Job):
            continue
        wanted = english_day_of_week(obj.start_time)
        if wanted is None:
            continue      # 시작시각을 아직 모르면 나중 flush 에서 다시 본다

        memo = obj.env_memo
        if memo is None:
            # 아직 DB 에 없는 Job 이면 job_id 가 없다. 관계로 이어 두면 SQLAlchemy 가
            # INSERT 순서를 맞춰 주므로 PK 를 몰라도 된다.
            memo = EnvMemo()
            obj.env_memo = memo
            session.add(memo)
        if memo.day_of_week != wanted:
            memo.day_of_week = wanted
