from typing import Annotated, List, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from DB.database import get_db
from DB.models import Part, Workplan, Workingstep
from api.serializers import attachment, model_to_dict

router = APIRouter(tags=["Master & Process Planning"])

@router.get("/parts")
def list_parts(
    skip: int = Query(0, ge=0, description="건너뛸 레코드 수"),
    limit: int = Query(50, ge=1, le=500, description="가져올 최대 레코드 수"),
    project_code: Optional[str] = Query(None, description="프로젝트 코드로 필터링"),
    db: Session = Depends(get_db)
):
    """부품(Part) 마스터 목록을 조회합니다."""
    query = db.query(Part)
    if project_code:
        query = query.filter(Part.project_code == project_code)
    
    total = query.count()
    items = query.offset(skip).limit(limit).all()
    return {
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [model_to_dict(p) for p in items]
    }

@router.get("/parts/{part_code}")
def get_part_detail(part_code: int, db: Session = Depends(get_db)):
    """특정 부품의 상세 정보 및 연결된 Workplan 목록을 조회합니다."""
    part = db.query(Part).filter(Part.part_code == part_code).first()
    if not part:
        raise HTTPException(status_code=404, detail="부품을 찾을 수 없습니다.")
    
    data = model_to_dict(part)
    data["workplans"] = [model_to_dict(wp) for wp in part.workplans]
    return data

@router.get("/workplans")
def list_workplans(
    part_code: Optional[int] = Query(None, description="특정 부품의 Workplan만 필터링"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    process_type: Annotated[Optional[str], Query(description="가공 종류 (milling)")] = None,
    plan_source: Annotated[Optional[Literal["NC", "STEPNC_XML"]], Query(description="계획의 출처: NC(NC 파일에서 만듦) / STEPNC_XML(공정계획 XML)")] = None,
    db: Session = Depends(get_db)
):
    """ISO 14649 Workplan(가공계획) 목록을 등록한 순서로 조회합니다. 아직 가공하지 않은(Job 이 없는) 공정계획도 나옵니다."""
    query = db.query(Workplan)
    if part_code is not None:
        query = query.filter(Workplan.part_code == part_code)
    if process_type:
        query = query.filter(Workplan.process_type == process_type)
    if plan_source:
        query = query.filter(Workplan.plan_source == plan_source)

    total = query.count()
    items = query.order_by(Workplan.workplan_id).offset(skip).limit(limit).all()
    return {
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [model_to_dict(wp) for wp in items]
    }

@router.get("/workplans/{workplan_id}")
def get_workplan_detail(workplan_id: int, db: Session = Depends(get_db)):
    """특정 Workplan의 상세 정보 및 포함된 단위공정(Workingstep) 순서를 조회합니다."""
    wp = db.query(Workplan).filter(Workplan.workplan_id == workplan_id).first()
    if not wp:
        raise HTTPException(status_code=404, detail="Workplan을 찾을 수 없습니다.")
    
    data = model_to_dict(wp)
    data["workingsteps"] = [model_to_dict(ws) for ws in sorted(wp.workingsteps, key=lambda x: x.step_order)]
    return data

@router.get("/workplans/{workplan_id}/xml", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def get_workplan_xml(
    workplan_id: int,
    fmt: Annotated[Literal["v2", "v1"], Query(alias="format", description="NC 로 만든 XML 의 형식. v2: 국제 표준 형식 (ISO 14649-10 · 11, ISO 10303-28). v1: V3.3.7 까지의 <step_nc_plan>")] = "v2",
    standard_only: Annotated[bool, Query(description="mdb 확장을 뺀 순수 표준 부분만 받기 (표준 형식의 파일에서만)")] = False,
    db: Session = Depends(get_db)
):
    """특정 Workplan 의 공정계획 XML 을 조회합니다.

    응답 헤더 X-Plan-Source 가 STEPNC_XML 이면 올린 원본 그대로이고(format 은 듣지 않습니다), NC 면 NC 에서 읽은 값으로 만든
    XML 입니다 (mdb:extension 에 generated_from="NC" 가 붙습니다). XML 로 만들 수 없는 Workplan 이면 409 와 까닭을 돌려줍니다.
    표준이 꼭 요구하는 값(공구의 게이지 길이 등)이 모자란 NC Workplan 도 409 이고, 이때 format=v1 은 받을 수 있습니다.
    """
    if not db.query(Workplan.workplan_id).filter(Workplan.workplan_id == workplan_id).first():
        raise HTTPException(status_code=404, detail="Workplan을 찾을 수 없습니다.")
    from parsers.stepnc_xml_parser import StepNcPlanError, export_file
    try:
        found = export_file(db, workplan_id, fmt, standard_only)
    except StepNcPlanError as e:
        raise HTTPException(status_code=409, detail=" ".join([e.summary, *e.problems]))
    return Response(found.content, media_type="application/xml; charset=utf-8",
                    headers={"X-Plan-Source": found.plan_source, "Content-Disposition": attachment(found.file_name)})

@router.get("/workingsteps")
def list_workingsteps(
    workplan_id: Optional[int] = Query(None, description="특정 Workplan의 단위공정만 필터"),
    tool_number: Optional[int] = Query(None, description="호출 공구 번호로 필터"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db)
):
    """단위 공정(ISO 14649 Workingstep: 가공 형상 · 공정(황삭/정삭)·전략 · 절삭조건 · 공구가 같은 이어진 패스 — 형상 · 회전수 · 이송 · 축방향/반경 절입 · 패스별 경로) 목록을 조회합니다."""
    query = db.query(Workingstep)
    if workplan_id is not None:
        query = query.filter(Workingstep.workplan_id == workplan_id)
    if tool_number is not None:
        query = query.filter(Workingstep.tool_number == tool_number)
        
    total = query.count()
    items = query.order_by(Workingstep.step_order).offset(skip).limit(limit).all()
    return {
        "total": total,
        "items": [model_to_dict(ws) for ws in items]
    }
