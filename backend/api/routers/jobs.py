from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from DB.database import get_db
from DB.models import Job, MachineLog, SurfaceRoughness, Inspection, EnvMemo
from api.serializers import model_to_dict, job_to_full_dict
from natural_sort import natural_sorted

router = APIRouter(tags=["Jobs & Machining Data"])

@router.get("/jobs")
def list_jobs(
    workplan_id: Optional[int] = Query(None, description="특정 Workplan의 가공 이력만 필터"),
    is_error: Optional[bool] = Query(None, description="에러 발생 여부 필터"),
    machine_code: Optional[str] = Query(None, description="공작기계 식별코드(MachineCode) 필터"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db)
):
    """실제 수행된 가공 이력(Job) 목록을 조회합니다."""
    query = db.query(Job)
    if workplan_id is not None:
        query = query.filter(Job.workplan_id == workplan_id)
    if is_error is not None:
        query = query.filter(Job.is_error == is_error)
    if machine_code:
        query = query.filter(Job.machine_code == machine_code)

    total = query.count()
    items = query.order_by(Job.start_time.desc()).offset(skip).limit(limit).all()
    return {
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [model_to_dict(j) for j in items]
    }

@router.get("/jobs/{job_id}")
def get_job_summary(job_id: int, db: Session = Depends(get_db)):
    """특정 가공 이력의 기본 메타데이터(가공시간, 장비, 에러여부)를 조회합니다."""
    job = db.query(Job).filter(Job.job_id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="가공 이력(Job)을 찾을 수 없습니다.")
    return model_to_dict(job)

@router.get("/jobs/{job_id}/full")
def get_job_full_profile(job_id: int, db: Session = Depends(get_db)):
    """
    [핵심 엔드포인트] 특정 Job에 연관된 모든 데이터(부품, 공정계획, 단위공정, 장비로그,
    표면조도 측정값, 품질검사, 작업자환경메모, 파일 경로)를 단일 계층형 JSON으로 조회합니다.
    """
    job = db.query(Job).filter(Job.job_id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="가공 이력(Job)을 찾을 수 없습니다.")
    return job_to_full_dict(job)

@router.get("/jobs/{job_id}/machine-log")
def get_job_machine_log(job_id: int, db: Session = Depends(get_db)):
    """특정 Job의 장비 알람 및 스핀들 부하/RPM 요약 로그를 조회합니다."""
    log = db.query(MachineLog).filter(MachineLog.job_id == job_id).first()
    if not log:
        raise HTTPException(status_code=404, detail="해당 Job의 장비 로그를 찾을 수 없습니다.")
    return model_to_dict(log)

@router.get("/jobs/{job_id}/roughness")
def get_job_roughness(job_id: int, db: Session = Depends(get_db)):
    """특정 Job의 표면 조도(Ra, Rq, Rz) 측정 결과 목록을 측정 위치 번호 순(1R, 2R, …, 10R)으로 조회합니다."""
    items = natural_sorted(db.query(SurfaceRoughness).filter(SurfaceRoughness.job_id == job_id).all(),
                           key=lambda r: r.measure_name)
    return {
        "job_id": job_id,
        "count": len(items),
        "items": [model_to_dict(r) for r in items]
    }

@router.get("/jobs/{job_id}/inspection")
def get_job_inspection(job_id: int, db: Session = Depends(get_db)):
    """특정 Job의 가공 완료 후 품질 측정 및 합불 판정(PASS/FAIL) 결과를 조회합니다."""
    insp = db.query(Inspection).filter(Inspection.job_id == job_id).first()
    if not insp:
        raise HTTPException(status_code=404, detail="해당 Job의 품질 검사 결과를 찾을 수 없습니다.")
    return model_to_dict(insp)

@router.get("/jobs/{job_id}/tools")
def get_job_tools(job_id: int, db: Session = Depends(get_db)):
    """특정 Job 에서 T번호마다 실제로 쓴 공구를 가공 순서대로 조회합니다.

    업로드 때 사람이 지정한 공구가 있으면 그것(basis='지정'), 없으면 공구 마스터에서 같은 T번호로
    장착된 공구(basis='자동')입니다. 지정한 공구가 공구 마스터에서 빠졌으면 in_master=false 이고
    spec 에 지정 당시 제원이 들어 있습니다.
    """
    if not db.query(Job.job_id).filter(Job.job_id == job_id).first():
        raise HTTPException(status_code=404, detail="가공 이력(Job)을 찾을 수 없습니다.")
    from tool_assignment import job_tool_rows
    return {"job_id": job_id, "items": job_tool_rows(db.connection(), job_id)}

@router.get("/jobs/{job_id}/env-memo")
def get_job_env_memo(job_id: int, db: Session = Depends(get_db)):
    """특정 Job의 작업자 이름, 온·습도 환경, 날씨, 칩 형태, 자유 메모를 조회합니다.

    온도·습도는 사람이 적은 값이거나, 비어 있던 칸을 가공 시각의 외기 값으로 자동으로 채운 값입니다.
    weather_source 에 자동으로 채운 칸이 적혀 있습니다 (예: 'open-meteo:temperature,humidity,weather').
    """
    memo = db.query(EnvMemo).filter(EnvMemo.job_id == job_id).first()
    if not memo:
        raise HTTPException(status_code=404, detail="해당 Job의 작업자/환경 메모를 찾을 수 없습니다.")
    return model_to_dict(memo)
