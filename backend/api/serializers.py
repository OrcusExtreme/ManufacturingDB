import datetime
import decimal
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote

from sqlalchemy.orm import object_session

from DB.models import WorkplanFileArchive
from natural_sort import natural_sorted

# 보안상 외부 API 응답에서 무조건 제외해야 하는 컬럼명
SENSITIVE_COLUMNS: Set[str] = {"password_hash", "token_hash"}
# 원문이 커서 목록 · 일괄 조회에서 기본으로 빼는 XML 컬럼명
XML_COLUMNS: Set[str] = {"spec_xml", "tool_spec_xml", "planned_tool_spec"}
# models.py 에서 deferred() 로 선언한 바이너리 컬럼명
DEFERRED_BINARY_COLUMNS: Set[str] = {"stepnc_xml_content"}

def serialize_val(val: Any) -> Any:
    """기본 데이터 타입을 JSON 직렬화 가능한 형태로 변환합니다."""
    if val is None:
        return None
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.isoformat()
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, (bytes, bytearray)):
        return f"<binary {len(val)} bytes>"
    return val

def model_to_dict(
    instance: Any,
    exclude_binary: bool = True,
    exclude_columns: Optional[Set[str]] = None,
    exclude_xml: bool = True
) -> Optional[Dict[str, Any]]:
    """SQLAlchemy 모델 인스턴스를 딕셔너리로 변환합니다.

    deferred() 컬럼은 값을 읽는 순간 그 행만을 위한 SELECT 가 따로 나갑니다. 읽고 나서 버리면 행 수만큼
    조회가 늘어나므로, XML 원문과 deferred 바이너리는 값을 읽기 전에 이름으로 거릅니다.
    """
    if instance is None:
        return None
    
    ex_cols = SENSITIVE_COLUMNS.copy()
    if exclude_columns:
        ex_cols.update(exclude_columns)
    if exclude_xml:
        ex_cols.update(XML_COLUMNS)
    if exclude_binary:
        ex_cols.update(DEFERRED_BINARY_COLUMNS)

    result = {}
    for col in instance.__table__.columns:
        col_name = col.name
        if col_name in ex_cols:
            continue
        val = getattr(instance, col_name)
        if isinstance(val, (bytes, bytearray)) and exclude_binary:
            continue
        result[col_name] = serialize_val(val)
    return result

def attachment(file_name: str) -> str:
    """내려받을 파일 이름을 적은 Content-Disposition. 한글 이름은 RFC 5987 로 적는다 (헤더에는 라틴 문자만 들어간다)."""
    plain = "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in file_name)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(file_name, safe='')}"

def job_to_full_dict(job: Any) -> Dict[str, Any]:
    """Job 인스턴스와 이에 연결된 공정, 계측, 품질, 환경 데이터를 계층형 딕셔너리로 통합합니다."""
    data = model_to_dict(job) or {}
    
    # 1. 공정 계획 (Workplan & Part & Workingsteps)
    if job.workplan:
        wp = job.workplan
        data["workplan"] = model_to_dict(wp)
        if wp.part:
            data["part"] = model_to_dict(wp.part)
        else:
            data["part"] = None
        data["workingsteps"] = [model_to_dict(ws) for ws in sorted(wp.workingsteps or [],
                                                                    key=lambda ws: (ws.step_order is None, ws.step_order or 0))]
    else:
        data["workplan"] = None
        data["part"] = None
        data["workingsteps"] = []

    # 2. 장비 요약 로그 (MachineLog)
    data["machine_log"] = model_to_dict(job.machine_log) if job.machine_log else None

    # 3. 표면 조도 측정값 목록 (SurfaceRoughness) — 측정 위치 번호 순 (1R, 2R, …, 10R)
    data["surface_roughness"] = [model_to_dict(r) for r in natural_sorted(job.surface_roughnesses or [],
                                                                          key=lambda r: r.measure_name)]

    # 4. 품질 검사 결과 (Inspection)
    data["inspection"] = model_to_dict(job.inspection) if job.inspection else None

    # 5. 환경 및 작업자 메모 (EnvMemo)
    #    온도·습도는 수기 값이거나 가공 시각 외기 자동 값이다. 어느 칸이 자동인지는 weather_source 에 있다.
    data["env_memo"] = model_to_dict(job.env_memo) if job.env_memo else None

    # 5-1. T번호마다 실제로 쓴 공구 (업로드 때 지정한 공구 > 공구 마스터의 같은 T번호 자동 연결)
    try:
        from tool_assignment import job_tool_rows
        session = object_session(job)
        data["tools"] = job_tool_rows(session.connection(), job.job_id) if session else None
    except Exception as e:      # 공구 표를 못 만들어도 나머지 프로필은 돌려준다
        print(f"[API] Job {getattr(job, 'job_id', '?')} 공구 목록을 만들지 못했습니다: {e}")
        data["tools"] = None

    # 6. 파일 아카이브 경로 메타데이터 (JobFileArchive)
    if hasattr(job, "file_archive") and job.file_archive:
        fa = job.file_archive
        data["files"] = {
            "tdms_raw_path": fa.tdms_raw_path,
            "tdms_parquet_raw_path": fa.tdms_parquet_raw_path,
            "tdms_fft_parquet_raw_path": fa.tdms_fft_parquet_raw_path,
            "xml_sha256": fa.xml_file_sha256,
        }
    else:
        data["files"] = None
    # 공정계획(STEP-NC XML)의 원문은 Workplan 에 붙어 있다. 원문은 /workplans/{id}/xml 이 준다
    # (archive 행을 통째로 읽으면 15MB 까지 되는 NC 원문이 함께 온다)
    session = object_session(job)
    plan_sha256 = (session.query(WorkplanFileArchive.stepnc_xml_sha256)
                   .filter(WorkplanFileArchive.workplan_id == job.workplan_id).scalar()) if session else None
    if plan_sha256:
        data["files"] = {**(data["files"] or {}), "stepnc_xml_sha256": plan_sha256}

    return data
