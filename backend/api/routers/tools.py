from typing import Annotated, List, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session, undefer

from DB.database import get_db
from DB.models import Tool
from api.serializers import attachment, model_to_dict
from natural_sort import natural_sorted
from tool_codes import canonical_tool_code

router = APIRouter(tags=["Tools"])
XML_TYPE = "application/xml; charset=utf-8"
XmlFormat = Annotated[Literal["v2", "v1"], Query(alias="format", description="v2: 국제 표준 형식 (ISO 14649-111 · ISO 10303-28). v1: V3.3.7 까지의 형식")]
StandardOnly = Annotated[bool, Query(description="mdb 확장을 뺀 순수 표준 부분만 받기 (v2 에서만). 표준의 필수 값이 모자란 공구와 미장착 재고는 빠집니다")]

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
def export_tool_master(fmt: XmlFormat = "v2", standard_only: StandardOnly = False, db: Session = Depends(get_db)):
    """공구 마스터 전체를 ISO 14649-111 표준 XML 로 내려받습니다. 대시보드에 그대로 다시 올릴 수 있습니다.

    표준에 자리가 없는 값과, 표준의 필수 값이 모자란 공구는 mdb:extension 에 들어 있습니다. standard_only=true 면 그 부분을 뺍니다.
    """
    from tool_inserter import STANDARD_ONLY_FILENAME, ToolMasterError, export_tool_master_xml
    try:
        content = export_tool_master_xml(conn=db.connection(), fmt=fmt, standard_only=standard_only)
    except ToolMasterError as e:
        raise HTTPException(status_code=409, detail=" ".join([e.summary, *e.problems]))
    return Response(content, media_type=XML_TYPE, headers={"Content-Disposition": attachment(STANDARD_ONLY_FILENAME if standard_only else "공구 마스터.xml")})

@router.get("/tools/templates/{iso14649_class}", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def get_tool_template(iso14649_class: str, fmt: XmlFormat = "v2"):
    """공구 종류 하나의 빈 XML 템플릿을 내려받습니다 (endmill, twist_drill, touch_probe, cutting_component, unknown_tool 등)."""
    from tool_xml import export_blank_template_xml
    try:
        content = export_blank_template_xml(iso14649_class, fmt)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return Response(content, media_type=XML_TYPE, headers={"Content-Disposition": attachment(f"{iso14649_class.lower()}.xml")})

@router.get("/tools/{tool_id}/xml", response_class=Response, responses={200: {"content": {"application/xml": {}}}})
def get_tool_xml(tool_id: int, fmt: XmlFormat = "v2", standard_only: StandardOnly = False, db: Session = Depends(get_db)):
    """공구 하나의 ISO 14649-111 표준 XML 을 조회합니다. 인서트 · 홀더 · 추천 절삭조건은 mdb:extension 에 들어 있습니다.

    표준의 필수 값이 모자란 공구는 mdb:extension 에만 적히고, standard_only=true 면 409 와 모자란 값을 돌려줍니다.
    """
    tool = db.query(Tool).options(undefer(Tool.spec_xml)).filter(Tool.tool_id == tool_id).first()
    if not tool:
        raise HTTPException(status_code=404, detail="공구를 찾을 수 없습니다.")
    from tool_inserter import ToolMasterError
    from tool_xml import export_tool_xml
    try:
        content = export_tool_xml({c.name: getattr(tool, c.name) for c in Tool.__table__.columns}, fmt, standard_only)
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
    code = canonical_tool_code(tool_code)           # T1 · t01 · 1 을 모두 저장 표기(T01)로 맞춘다. 번호가 아니면 None
    tool = db.query(Tool).filter(Tool.tool_code == code).first() if code else None
    if not tool:
        raise HTTPException(status_code=404, detail=f"공구 번호 '{tool_code}'를 찾을 수 없습니다.")
    return model_to_dict(tool)
