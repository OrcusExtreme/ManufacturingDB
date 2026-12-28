"""REST API 의 XML 입출구 (docs/iso14649_milling_xml_guideline.md P6.1).

  * 공구: 목록의 has_spec_xml · 분야로 거르기, 마스터 전체 · 공구 하나 · 빈 템플릿 내려받기
  * 공정계획: 출처로 거르기, 원문(STEPNC_XML)과 NC 에서 만든 XML(NC) 내려받기
  * Job 전체 조회의 계획 정보, 전체 내보내기의 include_xml

실제 앱(api.main.app)에 HTTP 요청을 보낸다. 주소가 겹치는지(/tools/export/xml 과 /tools/{tool_id}/xml), 헤더에 한글 이름을
적을 수 있는지는 함수를 직접 불러서는 드러나지 않는다. DB 는 인메모리 SQLite 다. lifespan(스키마 보정)은 켜지 않는다.
"""
import asyncio
import json
import os
import sys
from urllib.parse import unquote, urlsplit

import pytest
from lxml import etree
from sqlalchemy import event, text

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (backend_dir, os.path.dirname(os.path.abspath(__file__))):
    if path not in sys.path:
        sys.path.append(path)

import parsers.stepnc_xml_parser as sp
import tool_inserter
import tool_xml
from api.main import app
from api.serializers import attachment
from DB.database import get_db
from DB.models import Tool
from test_pipeline_two_files import NC_TEXT, XML_LATE
from test_stepnc_xml_parser import FOLDER, PLAN, PLANS, SAMPLE, make_shop
from stepnc_binding import is_standard_root, read_document
from xml_safe import canonical_sha256

NC_FOLDER = "Synth/Part/2"


class Answer:
    def __init__(self, messages):
        [start] = [m for m in messages if m["type"] == "http.response.start"]
        self.status = start["status"]
        self.headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start["headers"]}
        self.content = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")

    @property
    def json(self):
        return json.loads(self.content)

    @property
    def file_name(self):
        return unquote(self.headers["content-disposition"].split("filename*=UTF-8''")[1])


def request(url, method="GET", **headers):
    """앱에 요청 하나. 시험 전용 라이브러리(httpx)를 새로 깔지 않으려고 ASGI 를 직접 부른다."""
    parts, sent = urlsplit(url), []
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": unquote(parts.path), "raw_path": parts.path.encode(), "query_string": parts.query.encode(), "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in {"host": "test", **headers}.items()],
             "client": ("127.0.0.1", 1), "server": ("test", 80)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)
    asyncio.run(app(scope, receive, send))
    return Answer(sent)


def get(url, **headers):
    return request("/api/v1" + url, **headers)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    shop = make_shop(tmp_path, monkeypatch)
    shop.put(f"{PLANS}/계획 1호.xml", PLAN)                       # Job 1 이 따르는 계획
    shop.put(f"{FOLDER}/XML/계획 1호.xml", PLAN)
    shop.put(f"{NC_FOLDER}/NC/O1234.nc", NC_TEXT)                 # 같은 프로그램을 NC 로 돌린 Job
    shop.put("Alchemist/DB_Test/STEPNC_Plans/sample.xml", SAMPLE)  # 아직 돌리지 않은 계획
    with shop.engine.begin() as conn:
        for row in ({"tool_code": "T10", "iso14649_class": "TWIST_DRILL", "cutter_diameter": 5, "number_of_teeth": 2},
                    {"tool_code": "T09", "iso14649_class": "TOUCH_PROBE", "cutter_diameter": 6, "number_of_teeth": 1},
                    {"tool_code": None, "iso14649_class": None, "memo": "이름 모를 재고"}):
            conn.execute(Tool.__table__.insert().values(**row, tool_domain=tool_xml.tool_domain_of(row["iso14649_class"]),
                                                        **tool_xml.spec_xml_columns(row)))

    def session():
        with shop.Session() as db:
            yield db
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    shop.selects = []
    event.listen(shop.engine, "before_cursor_execute", lambda conn, cursor, sql, *_rest: shop.selects.append(sql)
                 if sql.lstrip().upper().startswith("SELECT") else None)
    return shop


def selects(shop, url):
    shop.selects.clear()
    assert get(url).status == 200, url
    return len(shop.selects)


# ---------------------------------------------------------------------------
# 공구
# ---------------------------------------------------------------------------
def test_tool_list(shop):
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET spec_xml = NULL WHERE tool_code = 'T09'"))
    found = get("/tools").json
    assert found["total"] == 4 and [t["tool_code"] for t in found["items"]] == ["T06", "T09", "T10", None]
    assert [t["has_spec_xml"] for t in found["items"]] == [True, False, True, True]
    assert not [t for t in found["items"] if "spec_xml" in t]

    with_xml = get("/tools?include_xml=true").json["items"]
    assert [etree.fromstring(t["spec_xml"]).tag if t["spec_xml"] else None for t in with_xml] == \
        ["endmill", None, "twist_drill", "unknown_tool"]
    assert [{k: v for k, v in t.items() if k != "spec_xml"} for t in with_xml] == found["items"]
    assert selects(shop, "/tools") == selects(shop, "/tools?include_xml=true") == 1


def test_tool_list_by_domain(shop):
    codes = lambda query: [t["tool_code"] for t in get(f"/tools?{query}").json["items"]]                # noqa: E731
    assert codes("domain=MILLING") == ["T09", "T10"] and codes("domain=UNKNOWN") == ["T06", None]
    assert codes("domain=MILLING&iso_class=TWIST_DRILL") == ["T10"]                                  # 조건은 함께 걸린다
    assert get("/tools?domain=TURNING").json == {"total": 0, "items": []}


def test_the_whole_tool_master(shop, monkeypatch):
    monkeypatch.setattr(tool_inserter, "engine", shop.engine)
    answer = get("/tools/export/xml")
    assert (answer.status, answer.headers["content-type"]) == (200, "application/xml; charset=utf-8")
    assert answer.file_name == "공구 마스터.xml" and answer.content == tool_inserter.export_tool_master_xml()
    # 받은 그대로 다시 올릴 수 있다
    assert [row["tool_code"] for row in tool_xml.parse_tool_catalog_xml(answer.content)] == ["T06", "T10", "T09", None]


@pytest.mark.parametrize("name", sorted(tool_xml.TAG_TO_TOOL_CLASS))
def test_blank_templates(shop, name):
    answer = get(f"/tools/templates/{name}")
    assert (answer.status, answer.headers["content-type"]) == (200, "application/xml; charset=utf-8")
    assert answer.content == tool_xml.export_blank_template_xml(name) and is_standard_root(etree.fromstring(answer.content).tag)
    assert answer.file_name == f"{name}.xml" and get(f"/tools/templates/{name.upper()}").content == answer.content
    old = get(f"/tools/templates/{name}?format=v1")
    assert old.file_name == f"{name}.xml" and etree.fromstring(old.content).tag == name


@pytest.mark.parametrize("name", ["hammer", "..%2Fendmill", "tool_catalog"])
def test_an_unknown_template_is_404(shop, name):
    assert get(f"/tools/templates/{name}").status == 404


def test_one_tool(shop):
    ids = {t["tool_code"]: t["tool_id"] for t in get("/tools").json["items"]}
    answer = get(f"/tools/{ids['T10']}/xml?format=v1")
    assert (answer.status, answer.headers["content-type"]) == (200, "application/xml; charset=utf-8")
    root = etree.fromstring(answer.content)
    assert root.tag == "twist_drill" and root.findtext("identification/tool_code") == "T10"
    [saved] = [t for t in get("/tools?include_xml=true").json["items"] if t["tool_id"] == ids["T10"]]
    assert canonical_sha256(answer.content) == saved["spec_xml_sha256"] == canonical_sha256(saved["spec_xml"])
    standard = get(f"/tools/{ids['T10']}/xml")
    assert (standard.status, standard.headers["content-type"]) == (200, "application/xml; charset=utf-8")
    assert read_document(standard.content).problems == []
    assert tool_xml.parse_single_tool_xml(standard.content)["spec_xml_sha256"] == saved["spec_xml_sha256"]       # 같은 공구다
    assert get("/tools/999/xml").status == get("/tools/999").status == 404
    assert get("/tools/abc/xml").status == 422 and "spec_xml" not in get(f"/tools/{ids['T10']}").json


@pytest.mark.parametrize("code, status", [("T06", 200), ("T6", 200), ("t6", 200), ("6", 200), ("T07", 404), ("T6_10", 404), ("0", 404)])
def test_a_tool_by_its_number(shop, code, status):
    """주소의 T번호는 T1 처럼 0 을 빼고 적어도 된다 (NC 코드가 그렇게 적는다). 예전에는 T06 이라고 적어야만 찾았다."""
    answer = get(f"/tools/by-code/{code}")
    assert answer.status == status
    if status == 200:
        assert answer.json["tool_code"] == "T06"


def test_a_tool_whose_xml_is_missing_is_written_from_its_numbers(shop):
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET spec_xml = NULL, cutter_diameter = 7.5 WHERE tool_code = 'T06'"))
    answer = get("/tools/1/xml")
    assert answer.status == 200 and str(tool_xml.parse_single_tool_xml(answer.content)["cutter_diameter"]) == "7.5"
    with shop.engine.begin() as conn:                              # 드릴에는 코너 R 을 적을 태그가 없다
        conn.execute(text("UPDATE tool SET spec_xml = NULL, corner_radius = 1 WHERE tool_code = 'T10'"))
    for url in ("/tools/2/xml", "/tools/export/xml"):
        answer = get(url)
        assert answer.status == 409 and "corner_radius" in answer.json["detail"], url


# ---------------------------------------------------------------------------
# 공정계획
# ---------------------------------------------------------------------------
def test_workplan_list(shop):
    found = get("/workplans").json
    ids = [w["workplan_id"] for w in found["items"]]
    assert found["total"] == 3 and ids == sorted(ids)
    assert [(w["program_code"], w["plan_source"]) for w in found["items"]] == \
        [("O1234", "STEPNC_XML"), ("O1234.nc", "NC"), ("O0911", "STEPNC_XML")]
    only = lambda query: [w["workplan_id"] for w in get(f"/workplans?{query}").json["items"]]        # noqa: E731
    assert only("plan_source=NC") == [ids[1]] and only("plan_source=STEPNC_XML") == [ids[0], ids[2]]
    assert only("plan_source=STEPNC_XML&part_code=1") == [ids[0]] and only("process_type=turning") == []
    assert only("process_type=milling&skip=1&limit=1") == [ids[1]]
    assert get("/workplans?plan_source=stepnc").status == 422


def test_plan_xml_is_the_original(shop):
    (plan, sample) = shop.ids()
    answer = get(f"/workplans/{plan}/xml")
    assert (answer.status, answer.headers["content-type"], answer.headers["x-plan-source"]) == \
        (200, "application/xml; charset=utf-8", "STEPNC_XML")
    assert answer.content == PLAN and answer.file_name == "계획 1호.xml"
    assert get(f"/workplans/{sample}/xml").content == SAMPLE and get("/workplans/999/xml").status == 404


def test_plan_xml_made_from_nc(shop):
    (nc,) = shop.ids("NC")
    answer = get(f"/workplans/{nc}/xml?format=v1")
    assert (answer.status, answer.headers["x-plan-source"], answer.file_name) == (200, "NC", "O1234_generated_from_NC_v1.xml")
    root = etree.fromstring(answer.content)
    assert root.get("generated_from") == "NC" and sp.plan_schema().validate(root)
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM workingstep WHERE workplan_id = :wp"), {"wp": nc})
    answer = get(f"/workplans/{nc}/xml")
    assert answer.status == 409 and "워킹스텝이 없어" in answer.json["detail"]


def test_standard_plan_xml_made_from_nc(shop):
    """공구에 표준이 요구하는 값이 없으면 지어내지 않고 무엇이 없는지 알린다. 채우면 표준 형식으로 준다."""
    (nc,) = shop.ids("NC")
    answer = get(f"/workplans/{nc}/xml")
    assert answer.status == 409 and "T06: 게이지 길이" in answer.json["detail"]
    shop.complete_the_tool()
    answer = get(f"/workplans/{nc}/xml")
    assert (answer.status, answer.headers["x-plan-source"], answer.file_name) == (200, "NC", "O1234_generated_from_NC.xml")
    doc = read_document(answer.content)
    assert doc.problems == [] and doc.generated_from_nc and doc.extension is not None
    pure = get(f"/workplans/{nc}/xml?standard_only=true")
    assert (pure.status, pure.file_name) == (200, "O1234_generated_from_NC_standard.xml") and b"mdb" not in pure.content
    assert read_document(pure.content).problems == [] and read_document(pure.content).generated_from_nc


@pytest.mark.parametrize("query", ["format=v3", "standard_only=maybe"])
def test_an_unknown_choice_is_refused(shop, query):
    for url in ("/tools/export/xml", "/tools/1/xml", f"/workplans/{shop.ids()[0]}/xml"):
        assert get(f"{url}?{query}").status == 422, url


def test_the_standard_part_alone(shop, monkeypatch):
    """확장을 뺀 파일. 표준을 채운 공구가 하나도 없으면 빈 파일 대신 무엇이 모자란지 알린다."""
    monkeypatch.setattr(tool_inserter, "engine", shop.engine)
    with shop.engine.begin() as conn:
        conn.execute(text("DELETE FROM tool WHERE tool_code = 'T09'"))
    refused = get("/tools/export/xml?standard_only=true")
    assert refused.status == 409 and "T10" in refused.json["detail"] and "선단각" in refused.json["detail"]
    shop.complete_the_tool()
    answer = get("/tools/export/xml?standard_only=true")
    assert answer.status == 200 and answer.file_name == tool_inserter.STANDARD_ONLY_FILENAME and b"mdb" not in answer.content
    assert [row["tool_code"] for row in tool_xml.parse_tool_catalog_xml(answer.content)] == ["T06"]
    assert get("/tools/export/xml?standard_only=true&format=v1").status == 409


def test_every_reason_is_told(shop, monkeypatch):
    def fail(*_args):
        raise sp.StepNcPlanError("만들 수 없습니다.", ["첫째 까닭", "둘째 까닭"])
    monkeypatch.setattr(sp, "export_file", fail)
    answer = get(f"/workplans/{shop.ids()[0]}/xml")
    assert (answer.status, answer.json["detail"]) == (409, "만들 수 없습니다. 첫째 까닭 둘째 까닭")


def test_file_names_that_would_break_the_header():
    assert attachment('a"b\\c\r\n.xml') == "attachment; filename=\"a_b_c__.xml\"; filename*=UTF-8''a%22b%5Cc%0D%0A.xml"


def test_a_browser_may_read_the_headers(shop):
    exposed = get(f"/workplans/{shop.ids()[0]}/xml", Origin="http://other").headers["access-control-expose-headers"]
    assert {name.strip().lower() for name in exposed.split(",")} == {"content-disposition", "x-plan-source"}


# ---------------------------------------------------------------------------
# Job 전체 · 내보내기
# ---------------------------------------------------------------------------
def test_full_job_tells_its_plan(shop):
    full = get(f"/jobs/{shop.job()['job_id']}/full").json
    assert full["workplan"]["plan_source"] == "STEPNC_XML" and "setup_name" in full["workplan"]
    assert full["files"]["stepnc_xml_sha256"] == shop.archive(shop.ids()[0])["stepnc_xml_sha256"]
    assert [(t["tool_code"], t["matches_plan"]) for t in full["tools"]] == [("T06", None)]          # 계획에 제원이 없다
    shop.put(f"{FOLDER}/XML/machine.xml", XML_LATE)                                                  # 장비 XML 의 정보도 그대로 있다
    both = get(f"/jobs/{shop.job()['job_id']}/full").json["files"]
    assert both["stepnc_xml_sha256"] == full["files"]["stepnc_xml_sha256"] and both["xml_sha256"]
    other = get(f"/jobs/{shop.job(NC_FOLDER)['job_id']}/full").json
    assert other["workplan"]["plan_source"] == "NC" and "stepnc_xml_sha256" not in (other["files"] or {})


def test_full_job_compares_the_tool_with_the_plan(shop):
    shop.put("Alchemist/DB_Test/1/XML/sample.xml", SAMPLE)
    job = shop.job("Alchemist/DB_Test/1")["job_id"]
    [row] = get(f"/jobs/{job}/full").json["tools"]
    assert (row["tool_code"], row["matches_plan"], row["plan_mismatch_reason"]) == ("T06", True, None)
    with shop.engine.begin() as conn:
        conn.execute(text("UPDATE tool SET cutter_diameter = 10 WHERE tool_code = 'T06'"))
    [row] = get(f"/jobs/{job}/tools").json["items"]
    assert row["matches_plan"] is False and "계획 12, 실제 10" in row["plan_mismatch_reason"]


@pytest.mark.parametrize("url", ["/export/all", "/export/table/workingstep", "/export/table/tool"])
def test_export_with_xml(shop, url):
    def records(query=""):
        answer = get(url + query).json
        return ({name: table["records"] for name, table in answer["database"].items()} if "database" in answer
                else {answer["table"]: answer["data"]})
    plain, full = records(), records("?include_xml=true")
    names = {(table, name) for table, rows in full.items() for row in rows for name in row} - \
        {(table, name) for table, rows in plain.items() for row in rows for name in row}
    every = {("tool", "spec_xml"), ("workingstep", "spec_xml"), ("workingstep", "planned_tool_spec"),
             ("job_tool_assignment", "tool_spec_xml")}
    assert names == {(table, name) for table, name in every if full.get(table)} and names
    assert [{k: v for k, v in row.items() if (table, k) not in every} for table in full for row in full[table]] == \
        [row for table in plain for row in plain[table]]
    assert {type(row[name]) for table, name in names for row in full[table]} <= {str, type(None)}
    assert selects(shop, url) == selects(shop, url + "?include_xml=true")


def test_secrets_stay_out_of_the_export(shop):
    body = get("/export/table/app_user?include_xml=true").json
    assert body["total_records"] == 0
    with shop.engine.begin() as conn:
        conn.execute(text("INSERT INTO app_user (username, password_hash, worker_name) VALUES ('u', '비밀 해시', '작업자')"))
    body = get("/export/all?include_xml=true").content.decode()
    assert "작업자" in body and "비밀 해시" not in body


# ---------------------------------------------------------------------------
# 안내
# ---------------------------------------------------------------------------
def test_every_address_in_the_root_page_exists(shop):
    known = set(request("/openapi.json").json["paths"])
    listed = set(request("/").json["endpoints"].values())
    assert listed <= known and {"/api/v1/tools/export/xml", "/api/v1/workplans/{workplan_id}/xml",
                                "/api/v1/tools/templates/{iso14649_class}"} <= listed
