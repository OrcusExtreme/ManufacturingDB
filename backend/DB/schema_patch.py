"""실행 시점에 빠져 있는 컬럼만 채워 넣는 가벼운 스키마 보정.

migrate_keys_v3.py 처럼 키 구조를 바꾸는 큰 마이그레이션과 달리, 새 기능이 추가될 때
생기는 '컬럼 하나'를 서비스 기동 중에 안전하게 붙이기 위한 용도다.
이미 있으면 아무 것도 하지 않으므로 몇 번을 실행해도 된다.

    python backend/DB/schema_patch.py       # 손으로 돌릴 때. 서비스를 켤 때마다 저절로도 돈다

컬럼은 하나씩 따로 붙인다. 하나가 실패해도 나머지는 붙고, 붙이지 못한 컬럼은 이름·이유와 함께 끝에 모아
알린다. 다음에 돌 때 빠진 것만 다시 시도한다.
"""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_backend = os.path.dirname(_here)
if _backend not in sys.path:
    sys.path.append(_backend)

from sqlalchemy import text  # noqa: E402

# ALTER 는 그 표를 쓰고 있는 다른 연결이 끝나기를 기다린다 (메타데이터 잠금). MySQL 기본 한도가 1년이라, 그대로
# 두면 누가 표를 붙잡고 있는 동안 서비스가 뜨지 않고 그 표를 읽는 조회까지 뒤에 줄을 선다. 이만큼만 기다리고
# 다음 실행에 맡긴다. (sync_column_comments.LOCK_WAIT_SECONDS 와 같은 값)
LOCK_WAIT_SECONDS = 10
_ER_LOCK_WAIT_TIMEOUT = 1205
# API·대시보드·수집기가 함께 켜지면 저마다 이 보정을 한다. 외래키로 이어진 표를 동시에 고치면 교착(1213)이 나서
# 한쪽이 실패하므로, 한 번에 한 서비스만 하고 나머지는 차례를 기다린다. 먼저 한 쪽이 다 붙여 두면 할 일이 없다.
# 이 시간 안에 차례가 오지 않으면 그냥 진행한다.
TURN_WAIT_SECONDS = 60

# (테이블, 컬럼, ADD COLUMN 정의)
PENDING_COLUMNS = [
    ("part", "part_name",
     "ADD COLUMN part_name VARCHAR(100) NULL "
     "COMMENT '부품 이름'"),
    ("workplan", "nc_hash",
     "ADD COLUMN nc_hash VARCHAR(32) NULL "
     "COMMENT 'NC 원본 내용 MD5 앞 8자리'"),
    ("job", "machining_window",
     "ADD COLUMN machining_window JSON NULL "
     "COMMENT 'TDMS 실가공 구간 판별 결과 (구간/근거/DAQ 시계 보정값)'"),
    ("workingstep", "feed_rate",
     "ADD COLUMN feed_rate FLOAT NULL "
     "COMMENT '가공 이송속도 (mm/min, NC코드 파싱)'"),
    ("workingstep", "spindle_speed",
     "ADD COLUMN spindle_speed FLOAT NULL "
     "COMMENT '스핀들 주축 회전수 (RPM, NC코드 파싱)'"),
    ("workingstep", "depth_of_cut",
     "ADD COLUMN depth_of_cut FLOAT NULL "
     "COMMENT '축방향 절입 ap (mm, NC: 소재 격자에서 실제로 깎은 두께, 패스 중 가장 큰 값)'"),
    ("workplan_file_archive", "nc_file_sha256",
     "ADD COLUMN nc_file_sha256 VARCHAR(64) NULL "
     "COMMENT 'NC 파일 SHA-256 체크섬'"),
    ("job_file_archive", "xml_file_sha256",
     "ADD COLUMN xml_file_sha256 VARCHAR(64) NULL "
     "COMMENT 'XML 파일 SHA-256 체크섬'"),
    ("cad_file_archive", "file_sha256",
     "ADD COLUMN file_sha256 VARCHAR(64) NULL "
     "COMMENT 'CAD 파일 SHA-256 체크섬'"),
    ("env_memo", "weather",
     "ADD COLUMN weather VARCHAR(30) NULL "
     "COMMENT '날씨 (가공 시각 외기, 자동: 맑음/구름많음/흐림/비/눈 …)'"),
    ("env_memo", "weather_source",
     "ADD COLUMN weather_source VARCHAR(100) NULL "
     "COMMENT '자동으로 채운 칸과 출처 (예: open-meteo:temperature,humidity,weather)'"),
    ("env_memo", "weather_time",
     "ADD COLUMN weather_time DATETIME NULL "
     "COMMENT '자동 기록에 쓴 기준 정시 (KST). NULL 이면 아직 자동 기록 전'"),
    ("job", "summary_source",
     "ADD COLUMN summary_source VARCHAR(10) NULL "
     "COMMENT '가공 요약 출처: TDMS(CNC 채널+NC 코드) / XML(예전 Job) / NULL(임시값)'"),
    ("machine_log", "stats_source",
     "ADD COLUMN stats_source VARCHAR(10) NULL "
     "COMMENT '최대·평균 값 출처: TDMS / LOG'"),
    ("machine_log", "machine_indicators",
     "ADD COLUMN machine_indicators JSON NULL "
     "COMMENT '장비 로그의 장비 계산값 요약 (열별 절삭 중 평균·최대·최소)'"),
    # V3.3.1: 패스 정보 칸 (pass_count ~ cutting_distance). V3.3.2: ISO 14649 기준 워킹스텝(가공 형상 · 공정 ·
    # 절삭조건 · 공구)의 근거 칸 (radial_cutting_depth ~ toolpaths). models.Workingstep 참고.
    # 붙인 직후에는 비어 있다 — backend/resync_workingsteps.py(tools/recompute_jobs.bat)가 NC 로 채운다.
    ("workingstep", "pass_count",
     "ADD COLUMN pass_count INT NULL "
     "COMMENT '이 스텝의 절삭 패스 수 (절삭 없이 호출만 된 공구는 0)'"),
    ("workingstep", "nc_line_start",
     "ADD COLUMN nc_line_start INT NULL "
     "COMMENT 'NC 시작 줄 번호 (이 스텝 첫 절삭 블록, NC 파일 첫 줄이 1)'"),
    ("workingstep", "nc_line_end",
     "ADD COLUMN nc_line_end INT NULL "
     "COMMENT 'NC 끝 줄 번호 (이 스텝 마지막 절삭 블록)'"),
    ("workingstep", "start_position",
     "ADD COLUMN start_position JSON NULL "
     "COMMENT '절삭 시작 위치 (공작물 좌표 mm, X·Y·Z: 첫 절삭 블록 직전, 모르는 축은 null)'"),
    ("workingstep", "end_position",
     "ADD COLUMN end_position JSON NULL "
     "COMMENT '절삭 끝 위치 (공작물 좌표 mm, X·Y·Z: 마지막 절삭 블록 뒤)'"),
    ("workingstep", "cutting_distance",
     "ADD COLUMN cutting_distance DOUBLE NULL "
     "COMMENT '절삭 경로 길이 (mm, NC: 이 스텝 패스들의 G01~G03·고정 사이클 이동 합)'"),
    ("workingstep", "radial_cutting_depth",
     "ADD COLUMN radial_cutting_depth FLOAT NULL "
     "COMMENT '반경 절입 ae (mm, 실제로 깎인 폭, 패스 중 가장 큰 값. 공구 지름을 모르면 NULL)'"),
    ("workingstep", "removed_volume",
     "ADD COLUMN removed_volume DOUBLE NULL "
     "COMMENT '제거 체적 (mm³, 소재 격자 기준: 공작물 Z0 을 소재 윗면으로 봄)'"),
    ("workingstep", "feature_no",
     "ADD COLUMN feature_no INT NULL "
     "COMMENT '가공 형상 번호 (Workplan 안에서 1부터, 같은 번호 = 같은 형상: 공구 지름으로 깎인 자리가 이어진 덩어리)'"),
    ("workingstep", "feature_type",
     "ADD COLUMN feature_type VARCHAR(30) NULL "
     "COMMENT 'ISO 14649 가공 형상 추정 (slot / planar_face / pocket / round_hole / general)'"),
    ("workingstep", "feature_geometry",
     "ADD COLUMN feature_geometry JSON NULL "
     "COMMENT '가공 형상 크기 (mm: width·length·depth·floor_z·x·y, 근거 공구 지름 basis)'"),
    ("workingstep", "strategy",
     "ADD COLUMN strategy VARCHAR(30) NULL "
     "COMMENT '가공 전략 (unidirectional / bidirectional / contour / helical / circular, 드릴링은 NULL)'"),
    ("workingstep", "toolpaths",
     "ADD COLUMN toolpaths JSON NULL "
     "COMMENT '패스별 경로 (ISO 14649 toolpath: NC 줄·시작/끝·Z·ap·ae·길이·체적 목록)'"),
    # V3.3.2: 소재(블록) 크기. 워킹스텝의 가공 형상 분류에 필요하다 — 없으면 형상 분류 · 크기를 기록하지 않는다.
    ("part", "stock_x",
     "ADD COLUMN stock_x FLOAT NULL "
     "COMMENT '소재(블록) 크기 X (mm, 공작물 X 방향, ISO 14649 rawpiece). 없으면 가공 형상 분류를 기록하지 않음'"),
    ("part", "stock_y",
     "ADD COLUMN stock_y FLOAT NULL "
     "COMMENT '소재(블록) 크기 Y (mm, 공작물 Y 방향)'"),
    ("part", "stock_z",
     "ADD COLUMN stock_z FLOAT NULL "
     "COMMENT '소재(블록) 두께 Z (mm, 윗면이 공작물 Z0)'"),
    ("part", "stock_origin",
     "ADD COLUMN stock_origin VARCHAR(20) NULL "
     "COMMENT '공작물 원점 위치: corner(소재 윗면의 X·Y 가장 작은 모서리, 기본) / center(윗면 가운데)'"),
    # ISO 14649 XML 저장 칸 (docs/iso14649_milling_xml_guideline.md P2.3). 정의와 설명은 models.py 와 같아야 한다 —
    # 다르면 새로 설치한 DB(create_all)와 여기서 올린 DB 의 구조가 갈라진다 (test_schema_patch.py 가 대조한다).
    #
    # tool 은 자리(AFTER)까지 정한다. 새 DB 는 memo 와 created_at 사이에 두는데, 그냥 붙이면 맨 끝으로 가서
    # tests/verify_tool_csv.py 의 컬럼 순서 대조가 어긋난다. 앞 칸이 실패하면 뒤 칸도 붙을 자리가 없어 함께 실패한다.
    ("tool", "tool_domain",
     "ADD COLUMN tool_domain VARCHAR(20) NULL DEFAULT 'UNKNOWN' "
     "COMMENT '공구 적용 도메인 (MILLING / TURNING / COMMON / UNKNOWN: 정체불명·인서트 등 미분류)' "
     "AFTER memo"),
    ("tool", "spec_xml",
     "ADD COLUMN spec_xml MEDIUMTEXT NULL "
     "COMMENT 'ISO 14649 공구 클래스별 스펙 XML (DB 값에서 다시 직렬화한 정규 형태 + 확장 노드)' "
     "AFTER tool_domain"),
    ("tool", "spec_xml_version",
     "ADD COLUMN spec_xml_version VARCHAR(20) NULL "
     "COMMENT 'spec_xml 스키마 버전 (예: 1.0)' "
     "AFTER spec_xml"),
    ("tool", "spec_xml_sha256",
     "ADD COLUMN spec_xml_sha256 VARCHAR(64) NULL "
     "COMMENT 'spec_xml 정규형(c14n2 + strip_text)의 SHA-256' "
     "AFTER spec_xml_version"),
    ("job_tool_assignment", "tool_spec_xml",
     "ADD COLUMN tool_spec_xml MEDIUMTEXT NULL "
     "COMMENT '지정 시점 공구의 ISO 14649 XML 스냅샷 (공구 마스터 교체 시 불변 근거)'"),
    ("part", "stock_shape",
     "ADD COLUMN stock_shape VARCHAR(20) NULL DEFAULT 'block' "
     "COMMENT '소재 형상 (block: 밀링 직육면체 / cylinder: 선반 원통)'"),
    ("part", "stock_geometry",
     "ADD COLUMN stock_geometry JSON NULL "
     "COMMENT '소재 상세 기하 (원통 radius·height·z_offset 또는 확장 원점 정보)'"),
    ("part", "material_standard",
     "ADD COLUMN material_standard VARCHAR(50) NULL "
     "COMMENT '소재 규격 코드 (예: KS_D6701, JIS_G4053)'"),
    ("part", "global_tolerance",
     "ADD COLUMN global_tolerance FLOAT NULL "
     "COMMENT '부품 전역 공차 (mm, ISO 14649 global_tolerance)'"),
    # 이미 있는 Workplan 은 기본값 'NC' · 'milling' 이 그대로 맞는 값이라 따로 채우지 않는다.
    ("workplan", "process_type",
     "ADD COLUMN process_type VARCHAR(20) NOT NULL DEFAULT 'milling' "
     "COMMENT '가공 도메인 (milling / turning / mill_turn)'"),
    ("workplan", "plan_source",
     "ADD COLUMN plan_source VARCHAR(20) NOT NULL DEFAULT 'NC' "
     "COMMENT '워킹스텝 출처: NC(NC 파싱, 기본) / STEPNC_XML(공정계획 XML 기준, NC 가 덮어쓰지 않음)'"),
    ("workplan", "plan_xml_hash",
     "ADD COLUMN plan_xml_hash VARCHAR(32) NULL "
     "COMMENT 'STEP-NC 공정계획 XML 정규형 SHA-256 앞 16자리 (nc_hash = XML:<이 값>)'"),
    ("workplan", "setup_name",
     "ADD COLUMN setup_name VARCHAR(50) NULL "
     "COMMENT '셋업 이름 (예: SETUP_TOP, SETUP_B_RIGHT)'"),
    ("workplan", "setup_number",
     "ADD COLUMN setup_number INT NULL "
     "COMMENT '셋업 순번 (1부터)'"),
    ("workplan", "plan_version",
     "ADD COLUMN plan_version VARCHAR(20) NULL "
     "COMMENT '공정계획 XML 버전 (예: v1.0)'"),
    ("workplan_file_archive", "stepnc_xml_raw_path",
     "ADD COLUMN stepnc_xml_raw_path VARCHAR(1000) NULL "
     "COMMENT 'STEP-NC 공정계획 XML 원본 경로 (RAW_DATA_ROOT 기준 상대경로)'"),
    ("workplan_file_archive", "stepnc_xml_content",
     "ADD COLUMN stepnc_xml_content LONGBLOB NULL "
     "COMMENT 'STEP-NC 공정계획 XML 원본 바이너리 (최대 15MB DB 이중화)'"),
    ("workplan_file_archive", "stepnc_xml_sha256",
     "ADD COLUMN stepnc_xml_sha256 VARCHAR(64) NULL "
     "COMMENT 'stepnc_xml_content 원본 바이트의 SHA-256 (정규화하지 않음 — 무결성 검사가 원본 바이트를 다시 해시한다)'"),
    ("workingstep", "plan_step_id",
     "ADD COLUMN plan_step_id VARCHAR(50) NULL "
     "COMMENT 'STEP-NC XML working_step 의 its_id (예: WS01)'"),
    ("workingstep", "feature_id_ref",
     "ADD COLUMN feature_id_ref VARCHAR(50) NULL "
     "COMMENT 'STEP-NC XML feature 의 its_id (예: F_slot_1)'"),
    ("workingstep", "operation_id_ref",
     "ADD COLUMN operation_id_ref VARCHAR(50) NULL "
     "COMMENT 'STEP-NC XML operation 의 its_id (예: OP01_SLOT1_ROUGH)'"),
    ("workingstep", "allowance",
     "ADD COLUMN allowance FLOAT NULL "
     "COMMENT '가공 여유량 (mm, 황삭 후 정삭 잔여량)'"),
    ("workingstep", "setup_info",
     "ADD COLUMN setup_info JSON NULL "
     "COMMENT '셋업 정보 (work_offset, safe_z, approach_dir, clamp_note)'"),
    ("workingstep", "plan_note",
     "ADD COLUMN plan_note TEXT NULL "
     "COMMENT '공정계획 근거 메모 (순서 이유, 공구 선정 근거, 예상 Ra 등)'"),
    ("workingstep", "planned_tool_spec",
     "ADD COLUMN planned_tool_spec MEDIUMTEXT NULL "
     "COMMENT 'STEP-NC XML 에 명시된 계획 공구 스펙 XML 조각 (<tool_reference> ... </tool_reference>)'"),
    ("workingstep", "spec_xml",
     "ADD COLUMN spec_xml MEDIUMTEXT NULL "
     "COMMENT '이 워킹스텝의 경량 ISO 14649 XML 조각 (대용량 <its_toolpath><moves> 본문 제외; "
     "전체 원문은 workplan_file_archive.stepnc_xml_content)'"),
]

# 새 기능으로 생긴 '테이블'. 컬럼과 달리 ALTER 로 붙일 수 없어 models.py 정의 그대로 만든다.
# 예전에는 테이블을 DB 초기화(reset_database_and_storage)와 설치(setup_target)의 create_all 만
# 만들어서, 이미 쓰던 DB 에는 새 테이블이 생기지 않았다. 없는 것만 만들고, 있으면 건드리지 않는다.
PENDING_TABLES = [
    "job_tool_assignment",
]


def _existing_columns(conn):
    """{테이블: {컬럼, ...}} — 지금 DB 에 있는 것. 컬럼마다 따로 묻지 않고 한 번에 읽는다."""
    found = {}
    for table, column in conn.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = DATABASE()")):
        found.setdefault(table, set()).add(column)
    return found


def _column_exists(conn, table, column):
    return bool(conn.execute(text(
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
    ), {"t": table, "c": column}).scalar())


def _data_type(conn, table, column):
    """information_schema 기준 데이터 타입(예: 'int', 'varchar')을 소문자로 돌려준다."""
    value = conn.execute(text(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
    ), {"t": table, "c": column}).scalar()
    return (value or "").lower()


def _backfill_part_name(conn, verbose):
    """part_name을 갓 추가한 직후, 이름을 PK로 쓰던 구 스키마에서만 이름을 옮겨온다.

    V2.3.2 이전에는 part.part_code가 사람이 읽는 부품 이름을 담은 VARCHAR였다.
    그 시절 DB에 part_name을 붙였다면 part_code의 값이 곧 이름이므로 그대로 복사하면 된다.
    반면 마이그레이션이 끝난 DB에서 part_code는 숫자 대리키라, 같은 복사를 하면
    '3' 같은 일련번호가 부품 이름으로 박힌다. 그래서 part_code가 문자형일 때만 복사한다.
    """
    if _data_type(conn, "part", "part_code").startswith(("varchar", "char", "text")):
        conn.execute(text("UPDATE part SET part_name = part_code WHERE part_name IS NULL"))
        if verbose:
            print("[스키마 보정] 구 스키마의 part_code(이름)를 part_name으로 옮겼습니다.")
        return

    orphan = conn.execute(text(
        "SELECT COUNT(*) FROM part WHERE part_name IS NULL"
    )).scalar()
    if orphan:
        # 숫자 PK를 이름으로 쓰면 사람이 못 읽는 이름이 생기므로 채우지 않고 알리기만 한다.
        print(f"[스키마 보정 경고] 이름이 비어 있는 part 행이 {orphan}건 있습니다. "
              f"part_code는 숫자 키라 자동으로 채우지 않으니 직접 이름을 지정해 주세요.")


def _backfill_summary_source(conn, verbose):
    """summary_source 를 갓 붙였을 때, 이미 XML 로 요약을 적은 Job 을 'XML' 로 표시한다.

    표시하지 않으면 그 Job 의 TDMS 를 나중에 다시 변환할 때 XML 값(시작·종료·절삭시간·거리)이
    TDMS 계산값으로 조용히 바뀐다. 이미 쌓인 기록은 그대로 두고, 바꿀지는 사람이 정한다.
    """
    result = conn.execute(text(
        "UPDATE job SET summary_source = 'XML' WHERE summary_source IS NULL AND job_id IN "
        "(SELECT job_id FROM job_file_archive WHERE xml_file_content IS NOT NULL)"))
    if verbose and result.rowcount:
        print(f"[스키마 보정] XML 로 가공 요약을 적었던 Job {result.rowcount}건을 'XML' 출처로 표시했습니다.")


def _backfill_tool_xml(conn, verbose):
    """spec_xml 이 빈 공구에 도메인과 ISO 14649 XML 을 채운다 (tool_inserter.backfill_spec_xml).

    다른 두 이관과 달리 컬럼을 붙인 때만이 아니라 빈 행이 남아 있는 한 매번 한다. lxml 이 없는 파이썬으로 먼저
    켰거나 그 사이 이 칸을 모르는 코드가 공구 마스터를 바꿔 넣었어도, 다음 기동 때 저절로 채워진다.
    """
    if not conn.execute(text("SELECT COUNT(*) FROM tool WHERE spec_xml IS NULL")).scalar():
        return
    # 여기서 불러온다. 공구 입력기 쪽에 문제가 있어도 컬럼 보정까지 막히면 안 된다.
    from tool_inserter import backfill_spec_xml
    filled, problems = backfill_spec_xml(conn)
    if verbose and filled:
        print(f"[스키마 보정] 공구 {filled}개에 ISO 14649 XML 을 채웠습니다.")
    if problems:
        print("[스키마 보정 경고] ISO 14649 XML 을 채우지 못한 공구가 있습니다 "
              "(공구 정보는 그대로이고, 다음에 켤 때 다시 시도합니다).")
        for name, reason in problems:
            _say(f"  - {name}: {reason}")


def _create_missing_tables(conn, verbose, added, failed):
    """PENDING_TABLES 중 없는 테이블을 models.py 정의로 만든다."""
    from sqlalchemy import inspect
    from DB.database import Base
    import DB.models  # noqa: F401  모든 모델을 Base.metadata 에 올린다

    existing = set(inspect(conn).get_table_names())
    for name in PENDING_TABLES:
        if name in existing:
            continue
        try:
            Base.metadata.tables[name].create(bind=conn)
            conn.commit()
        except Exception as e:
            conn.rollback()
            if getattr(e, "connection_invalidated", False):
                raise
            if name not in _existing_columns(conn):     # 있으면 함께 켜진 다른 서비스가 방금 만든 것이다
                failed.append((name, "*", _reason(e)))
            continue
        added.append((name, "*"))
        if verbose:
            print(f"[스키마 보정] {name} 테이블을 만들었습니다.")


def _reason(error):
    """사람이 읽을 이유 한 줄. SQLAlchemy 가 덧붙이는 SQL 전문과 도움말 주소는 뺀다."""
    return str(getattr(error, "orig", None) or error)


def _errno(error):
    """MySQL 오류 번호 (예: 1205). MySQL 오류가 아니면 None."""
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args else None


def _say(message):
    """공구 이름이나 MySQL 오류가 섞인 글을 찍는다.

    서비스의 출력이 CP949 로 기록되는 PC 에서는 그 글에 든 글자 하나 때문에 print 가 오류를 낼 수 있다.
    안내 문장 때문에 서비스가 뜨지 못하면 안 되므로, 적을 수 없는 글자는 '?' 로 바꿔 찍는다.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    print(message.encode(encoding, "replace").decode(encoding))


def _add_columns(conn, verbose, added, failed):
    """PENDING_COLUMNS 중 없는 것을 하나씩 붙인다. 하나가 실패해도 다음 것으로 넘어간다."""
    existing = _existing_columns(conn)
    missing_tables = {table for table, _column, _ddl in PENDING_COLUMNS} - set(existing)
    reported = {table for table, _column, _why in failed}
    failed += [(table, "*", "테이블이 없습니다") for table in sorted(missing_tables - reported)]

    skip = {}       # 테이블 -> 남은 컬럼을 시도하지 않는 이유
    if "tool" in existing and "iso14649_class" not in existing["tool"]:
        skip["tool"] = ("ISO 14649 이전 구조의 공구 테이블이라 건너뜁니다. 먼저 옮기세요: "
                        "python backend/migrate_tool_iso14649.py --apply")

    for table, column, ddl in PENDING_COLUMNS:
        if table in missing_tables or column in existing[table]:
            continue
        if table in skip:
            failed.append((table, column, skip[table]))
            continue
        try:
            conn.execute(text(f"ALTER TABLE {table} {ddl}"))
            conn.commit()
        except Exception as e:
            conn.rollback()
            if getattr(e, "connection_invalidated", False):
                raise                       # 연결이 끊겼다. 남은 컬럼도 모두 같은 이유로 실패한다
            if _column_exists(conn, table, column):
                continue                    # 함께 켜진 다른 서비스가 방금 붙였다
            failed.append((table, column, _reason(e)))
            if _errno(e) == _ER_LOCK_WAIT_TIMEOUT:
                skip[table] = _reason(e)    # 같은 표의 다음 컬럼도 똑같이 기다리게 된다
            continue
        added.append((table, column))
        if verbose:
            print(f"[스키마 보정] {table}.{column} 컬럼을 추가했습니다.")


def _run_backfills(conn, verbose, added):
    """기존 행의 값 채우기. 하나가 실패해도 나머지는 하고, 서비스 기동을 막지 않는다."""
    steps = []
    # 이름 이관은 part_name을 '이번에 처음 붙였을 때'만 필요하다.
    # 기동할 때마다 돌리면 이후에 지운 이름이 매번 되살아난다.
    if ("part", "part_name") in added:
        steps.append(("part.part_name", _backfill_part_name))
    if ("job", "summary_source") in added:
        steps.append(("job.summary_source", _backfill_summary_source))
    wanted = {column for table, column, _ddl in PENDING_COLUMNS if table == "tool"}
    if wanted <= _existing_columns(conn).get("tool", set()):
        steps.append(("tool.spec_xml", _backfill_tool_xml))

    for name, backfill in steps:
        try:
            backfill(conn, verbose)
            conn.commit()
        except Exception as e:
            conn.rollback()
            _say(f"[스키마 보정 경고] {name} 값을 채우지 못했습니다: {_reason(e)}")


def _report_failures(failed):
    """붙이지 못한 것을 (테이블, 이유)별로 묶어 찍는다."""
    print("[스키마 보정 경고] 붙이지 못한 컬럼이 있습니다. 이 컬럼을 쓰는 화면과 API 는 오류가 납니다. "
          "원인을 없앤 뒤 다시 시작하면 빠진 것만 다시 붙입니다.")
    grouped = {}
    for table, column, reason in failed:
        grouped.setdefault((table, reason), []).append(column)
    for (table, reason), columns in grouped.items():
        name = table if columns == ["*"] else f"{table}.{', '.join(columns)}"
        _say(f"  - {name}: {reason}")


def patch_schema(verbose=True):
    """빠진 테이블·컬럼을 추가하고 (추가한 것, 붙이지 못한 것) 을 돌려준다.

    추가한 것    [(테이블, 컬럼), ...]. 테이블을 통째로 만든 경우는 (테이블, '*') 로 적는다.
    못 붙인 것   [(테이블, 컬럼, 이유), ...]. verbose 가 False 여도 끝에 모아 찍는다. DB 에 접속하지 못했으면
                 ('*', '*', 이유) 하나다.

    예외를 올리지 않는다. 권한이 없거나 DB가 아직 준비되지 않은 상황에서 서비스 기동을 막지 않는다.
    """
    from DB.database import engine

    added, failed = [], []
    try:
        with engine.connect() as conn:
            # 잠금 대기 한도는 이 연결에만 건다. 풀에서 떼어 두어야 끝난 뒤 다른 작업으로 새지 않는다.
            conn.detach()
            for name in ("lock_wait_timeout", "innodb_lock_wait_timeout"):
                conn.execute(text(f"SET SESSION {name} = {int(LOCK_WAIT_SECONDS)}"))
            # 이름 잠금이라 커밋해도 남고, 이 연결을 닫을 때 풀린다
            conn.execute(text("SELECT GET_LOCK(CONCAT('schema_patch.', LEFT(DATABASE(), 40)), :seconds)"),
                         {"seconds": TURN_WAIT_SECONDS})
            conn.commit()
            _create_missing_tables(conn, verbose, added, failed)
            _add_columns(conn, verbose, added, failed)
            conn.commit()
            _run_backfills(conn, verbose, added)
    except Exception as e:
        _say(f"[스키마 보정 경고] DB 에 접속하지 못했거나 연결이 끊겨 끝까지 확인하지 못했습니다: {_reason(e)}")
        failed.append(("*", "*", _reason(e)))
    columns = [item for item in failed if item[0] != "*"]
    if columns:
        _report_failures(columns)
    return added, failed


def ensure_schema(verbose=True):
    """빠진 테이블·컬럼을 추가한다. 서비스와 도구가 시작할 때 부르는 입구다.

    반환값은 실제로 추가한 (테이블, 컬럼) 목록이다. 붙이지 못한 것까지 필요하면 patch_schema() 를 쓴다.
    """
    return patch_schema(verbose)[0]


if __name__ == "__main__":
    changed, not_added = patch_schema()
    if changed or not not_added:
        print("추가된 컬럼:", changed if changed else "없음 (이미 최신)")
    sys.exit(1 if not_added else 0)
