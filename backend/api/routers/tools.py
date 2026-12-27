from typing import Annotated, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session, undefer

from DB.database import get_db
from DB.models import Tool
from api.serializers import attachment, model_to_dict
from natural_sort import natural_sorted

router = APIRouter(tags=["Tools"])
XML_TYPE = "application/xml; charset=utf-8"

@router.get("/tools")
def list_tools(
    iso_class: Optional[str] = Query(None, description="ISO 14649 공구 분류 (ENDMILL, TWIST_DRILL 등)"),
    mounted_only: bool = Query(False, description="매거진에 장착된 공구만 조회(tool_code 존재)"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    domain: Annotated[Optional[str], Query(description="공구 분야 (MILLING / TURNING / COMMON / UNKNOWN)")] = None,
    include_xml: Annotated[bool, Query(description="공구별 ISO 14649 XML 원문(spec_xml)까지 포함")] = False,
    db: Session = Depends(get_db)
):
    """ISO 14649 공구 마스터 목록을 조회합니다. 장착 공구를 T번호 순(T9 · T10 · T100)으로, 그다음 미장착 재고(tool_id 순).

    has_spec_xml 은 그 공구의 XML 이 저장돼 있는지입니다. 원문은 /tools/{tool_id}/xml 로 받거나 include_xml=true 로 함께 받습니다.
    """
    query = db.query(Tool, Tool.spec_xml.isnot(None))
    if include_xml:
        query = query.options(undefer(Tool.spec_xml))
    if domain:
        query = query.filter(Tool.tool_domain == domain)
    if iso_class:
        query = query.filter(Tool.iso14649_class == iso_class)
    if mounted_only:
        query = query.filter(Tool.tool_code.isnot(None))

    # T번호는 번호로 늘어놓는다 (SQL 의 ORDER BY tool_code 는 글자 순서이고 T번호 없는 재고가 맨 앞).
    # 공구 마스터는 수십 행이라 모두 읽어 정렬한 뒤 자른다.
    rows = natural_sorted(query.order_by(Tool.tool_id).all(), key=lambda row: row[0].tool_code)
    total = len(rows)
    items = rows[skip:skip + limit]
    return {
        "total": total,
        "items": [{**model_to_dict(t, exclude_xml=not include_xml), "has_spec_xml": bool(has_xml)} for t, has_xml in items]
    }

# 아래 둘은 /tools/{tool_id} 보다 먼저 등록한다. 뒤에 두면 'export' 를 공구 번호로 읽으려다 422 가 된다.
@router.get("/tools/export/xml", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def export_tool_master(db: Session = Depends(get_db)):
    """공구 마스터 전체를 ISO 14649 <tool_catalog> XML 로 내려받습니다. 대시보드에 그대로 다시 올릴 수 있습니다."""
    from tool_inserter import ToolMasterError, export_tool_master_xml
    try:
        content = export_tool_master_xml(conn=db.connection())
    except ToolMasterError as e:
        raise HTTPException(status_code=409, detail=" ".join([e.summary, *e.problems]))
    return Response(content, media_type=XML_TYPE, headers={"Content-Disposition": attachment("공구 마스터.xml")})

@router.get("/tools/templates/{iso14649_class}", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def get_tool_template(iso14649_class: str):
    """공구 종류 하나의 빈 XML 템플릿을 내려받습니다 (endmill, twist_drill, touch_probe, cutting_component, unknown_tool 등)."""
    from tool_xml import export_blank_template_xml
    try:
        content = export_blank_template_xml(iso14649_class)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return Response(content, media_type=XML_TYPE, headers={"Content-Disposition": attachment(f"{iso14649_class.lower()}.xml")})

@router.get("/tools/{tool_id}/xml", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def get_tool_xml(tool_id: int, db: Session = Depends(get_db)):
    """공구 하나의 ISO 14649 XML(<endmill>, <twist_drill> 등)을 조회합니다. 인서트·홀더·추천 절삭조건까지 들어 있습니다."""
    tool = db.query(Tool).options(undefer(Tool.spec_xml)).filter(Tool.tool_id == tool_id).first()
    if not tool:
        raise HTTPException(status_code=404, detail="공구를 찾을 수 없습니다.")
    from tool_inserter import ToolMasterError
    from tool_xml import export_tool_xml
    try:
        content = export_tool_xml({c.name: getattr(tool, c.name) for c in Tool.__table__.columns})
    except ToolMasterError as e:
        raise HTTPException(status_code=409, detail=" ".join([e.summary, *e.problems]))
    return Response(content, media_type=XML_TYPE)

@router.get("/tools/{tool_id}")
def get_tool(tool_id: int, db: Session = Depends(get_db)):
    """특정 공구의 상세 스펙(직경, 날 수, 재질 등)을 조회합니다."""
    tool = db.query(Tool).filter(Tool.tool_id == tool_id).first()
    if not tool:
        raise HTTPException(status_code=404, detail="공구를 찾을 수 없습니다.")
    return model_to_dict(tool)

@router.get("/tools/by-code/{tool_code}")
def get_tool_by_code(tool_code: str, db: Session = Depends(get_db)):
    """매거진 포트 T번호(예: T06, T1)로 공구를 조회합니다."""
    # 표준화 처리: 숫자로 들어올 경우 T06 형식 맞춤 지원
    clean_code = tool_code.upper().strip()
    if clean_code.isdigit():
        clean_code = f"T{int(clean_code):02d}"

    tool = db.query(Tool).filter(Tool.tool_code == clean_code).first()
    if not tool:
        raise HTTPException(status_code=404, detail=f"공구 번호 '{tool_code}'를 찾을 수 없습니다.")
    return model_to_dict(tool)
