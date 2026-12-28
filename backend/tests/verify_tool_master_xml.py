"""공구 마스터의 XML 연동(tool_inserter · tool_xml · tool_assignment)을 실제 MySQL 로 검증한다.

실제 DB 는 **읽기만** 한다. 같은 서버에 시험용 스키마(orcus_tool_xml_selftest)를 만들어 실제 DB 내용을 그대로 복사하고,
공구 마스터를 여러 번 진짜로 교체해 본 뒤 지운다. 보관소와 감시 폴더는 임시 폴더로 바꿔 쓴다.

    python backend/tests/verify_tool_master_xml.py

검사 항목
  1. 지금 공구 마스터와 docs/tool_iso14649.csv 를 각각 CSV -> DB -> XML -> DB -> CSV 로 돌려도 바이트가 같고,
     내보낸 XML 이 규격에 맞고, 가공 이력(워킹스텝)과 Job 지정이 같은 공구에 이어진다
  2. 감시 폴더 — 인서트만 고친 XML 을 알아채 반영하고, 모양만 다른 같은 내용의 XML 은 건너뛴다
  3. CSV 로 재고만 고치면 확장 영역이 남고, 확장 영역이 사라질 CSV 는 DB 를 바꾸지 않고 거부한다
  4. 틀린 파일은 줄 번호와 함께 거부하고 DB 는 updated_at 까지 그대로다
  5. SQL 로 고친 제원을 채우기(backfill_spec_xml)가 XML 에 옮긴다
  6. 교체하는 동안 다른 연결은 공구를 바꾸지 못한다
  7. 제원이 같고 인서트만 다른 두 공구를 Job 지정이 구분하고, 공정계획의 공구와 비교한다
  8. 공구 하나를 더하면 나머지 공구는 그대로고, 두 사람이 동시에(또는 단추를 두 번) 눌러도 하나만 들어간다
  9. 실제 DB 의 공구 · 가공 이력 연결이 시작 때와 같다
"""
import csv
import io
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.append(backend_dir)

from lxml import etree
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import DB.database as dbmod
import tool_assignment as ta
import tool_inserter as ti
import tool_xml
import verify_iso14649_conformance as standard
from DB.database import Base
from DB.models import Job, Part, Workingstep, Workplan

CSV_PATH = os.path.join(os.path.dirname(backend_dir), "docs", "tool_iso14649.csv")
SCRATCH = "orcus_tool_xml_selftest"
live_engine = dbmod.engine
LIVE_DB = live_engine.url.database
assert LIVE_DB and LIVE_DB != SCRATCH
scratch = create_engine(live_engine.url.set(database=SCRATCH), pool_recycle=3600)
ASSEMBLY = "<assembly><holder_type>BT40-ER32</holder_type></assembly>"
failures = []


def check(label, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + label + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(label)


def rows(engine, sql, **params):
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql), params)]


def snapshot(engine):
    """공구 전부(updated_at 까지)와 공구를 가리키는 곳. 바뀐 것이 없는지 견줄 값."""
    return {table: rows(engine, f"SELECT * FROM `{table}` ORDER BY 1, 2") for table in ("tool", "job_tool_assignment")} | {
        "workingstep": rows(engine, "SELECT step_id, tool_id FROM workingstep ORDER BY 1")}


def seed():
    """시험용 스키마를 models.py 로 만들고 실제 DB 의 행을 복사한다 (계정 · 원본 파일 보관 테이블은 뺀다)."""
    with live_engine.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS `{SCRATCH}`"))
        conn.execute(text(f"CREATE DATABASE `{SCRATCH}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
    Base.metadata.create_all(scratch)
    with scratch.connect() as conn:
        assert conn.execute(text("SELECT DATABASE()")).scalar() == SCRATCH
        for table in ("part", "tool", "workplan", "workingstep", "job", "job_tool_assignment"):
            live = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns "
                                                    "WHERE table_schema = :db AND table_name = :t"), {"db": LIVE_DB, "t": table})}
            names = ", ".join(f"`{c.name}`" for c in Base.metadata.tables[table].columns if c.name in live)
            conn.execute(text(f"INSERT INTO `{table}` ({names}) SELECT {names} FROM `{LIVE_DB}`.`{table}`"))
        conn.commit()


def links():
    """워킹스텝과 Job 지정이 가리키는 공구를 tool_id 가 아니라 제원으로 (교체하면 tool_id 는 새로 매겨진다)."""
    spec = ", ".join(f"t.{c}" for c in ti.TOOL_COLUMNS)
    return (rows(scratch, f"SELECT w.step_id, {spec} FROM workingstep w LEFT JOIN tool t USING (tool_id) ORDER BY 1"),
            rows(scratch, f"SELECT a.job_id, a.tool_number, {spec} FROM job_tool_assignment a "
                          f"LEFT JOIN tool t USING (tool_id) ORDER BY 1, 2"))


def edit_csv(data, line, **cells):
    """CSV 의 line 행(헤더가 1행)에서 몇 칸을 바꾼다. cells 가 없으면 그 행을 지운다."""
    table = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    if cells:
        for column, value in cells.items():
            table[line - 1][table[0].index(column)] = value
    else:
        del table[line - 1]
    out = io.StringIO(newline="")
    csv.writer(out).writerows(table)
    return out.getvalue().encode("utf-8-sig")


def add_job():
    """가공 이력이 없는 DB(새로 설치한 PC)면 시험용 스키마에 T06 을 부르는 Job 하나를 만든다."""
    with sessionmaker(bind=scratch)() as db:
        part = Part(part_name="selftest", project_code="selftest", material_code="AL6061")
        db.add(part)
        db.flush()
        plan = Workplan(part_code=part.part_code, program_code="O0001", nc_hash="selftest")
        db.add(plan)
        db.flush()
        db.add_all([Workingstep(workplan_id=plan.workplan_id, step_order=1, tool_number=6, xml_tool_code="T06"),
                    Job(workplan_id=plan.workplan_id, work_id="selftest", source_folder="selftest/selftest/1")])
        db.commit()


def quietly(function, *args, **options):
    """안내 문구를 찍지 않고 부른다."""
    stdout, sys.stdout = sys.stdout, io.StringIO()
    try:
        return function(*args, **options)
    finally:
        sys.stdout = stdout


def main():
    live_before = snapshot(live_engine)
    print(f"실제 DB '{LIVE_DB}': 공구 {len(live_before['tool'])}개 · 워킹스텝 {len(live_before['workingstep'])}개 · "
          f"Job 지정 {len(live_before['job_tool_assignment'])}개 (읽기만)")
    work = tempfile.TemporaryDirectory(prefix="tool_xml_selftest_")
    real = dbmod.engine, ti.engine, ti.SessionLocal, ti.get_vault_path
    vault, watch = os.path.join(work.name, "vault"), os.path.join(work.name, "watch")
    os.makedirs(vault)
    os.makedirs(watch)

    def put(name, data, newer=True):
        path = os.path.join(watch, name)
        with open(path, "wb") as f:
            f.write(data)
        if newer:                                       # 방금 만든 보관본보다 새 파일
            os.utime(path, (os.path.getmtime(path) + 5,) * 2)
        return path

    try:
        seed()
        dbmod.engine = ti.engine = scratch              # 이 프로세스의 코드가 시험용 DB 와 임시 보관소를 보게 한다
        ti.SessionLocal = sessionmaker(bind=scratch, autoflush=False)
        ti.get_vault_path = lambda *parts: os.path.join(vault, *parts)
        load = lambda path, **options: quietly(ti.parse_and_insert_tools, path, **options)
        sync = lambda path: quietly(ti.sync_from_watch_folder, path)

        print("\n[1] 왕복")
        with open(CSV_PATH, "rb") as f:
            docs = f.read()
        for label, original in (("지금 공구 마스터", ti.export_tool_master_csv()), ("docs/tool_iso14649.csv", docs)):
            count = len(list(csv.reader(io.StringIO(original.decode("utf-8-sig"), newline="")))) - 1
            assert load(put("원본.csv", original)).ok
            # 모든 Job 의 T번호에 사람이 지정한 기록이 있게 한다
            with scratch.begin() as conn:
                conn.execute(text("DELETE FROM job_tool_assignment"))
                for job_id, number, tool_id in conn.execute(text(
                        "SELECT DISTINCT j.job_id, w.tool_number, w.tool_id FROM job j JOIN workingstep w USING (workplan_id) "
                        "WHERE w.tool_number > 0")).all():
                    ta.save_assignments(conn, job_id, {number: tool_id})
            before, stored = links(), rows(scratch, f"SELECT {', '.join(ti.TOOL_DB_COLUMNS)} FROM tool ORDER BY tool_id")
            exported = ti.export_tool_master_xml(fmt="v1")
            tree = etree.fromstring(exported)
            check(f"{label} {count}개를 내보낸 옛 형식 XML 이 규격에 맞음", len(tree) == count and tool_xml.tool_schema().validate(tree),
                  str(tool_xml.tool_schema().error_log)[:300])
            canonical = ti.export_tool_master_xml()
            wrong = [p for data in (canonical, standard.without_mdb(canonical)) for look in (standard.express().check, standard.references)
                     for p in look(etree.fromstring(data)).problems] + standard.xsd(etree.fromstring(standard.without_mdb(canonical))).problems
            check(f"{label}: ISO 14649-111 표준 형식이 mdb 를 떼어도 표준에 맞음", wrong == [], str(wrong[:3]))
            for name, data in (("옛 형식", exported), ("표준 형식", canonical)):
                result = load(put("내보낸 것.xml", data))
                check(f"{label}: {name}을 다시 넣어도 CSV · XML 이 바이트까지 같음",
                      result.ok and ti.export_tool_master_csv() == original and ti.export_tool_master_xml() == canonical
                      and ti.export_tool_master_xml(fmt="v1") == exported
                      and rows(scratch, f"SELECT {', '.join(ti.TOOL_DB_COLUMNS)} FROM tool ORDER BY tool_id") == stored,
                      str(result.problems[:5]))
            linked = sum(1 for row in before[0] if any(row[1:])), sum(1 for row in before[1] if any(row[2:]))
            check(f"{label}: 워킹스텝 {linked[0]}개 · Job 지정 {linked[1]}개가 같은 공구에 이어짐", links() == before)
            check(f"{label}: tool_id 가 1번부터 빈 번호 없이 다시 매겨짐",
                  [r[0] for r in rows(scratch, "SELECT tool_id FROM tool ORDER BY tool_id")] == list(range(1, count + 1)))
        with open(os.path.join(vault, "공구 마스터.xml"), "rb") as x, open(os.path.join(vault, "공구 마스터.csv"), "rb") as c:
            check("보관소에 정본 XML(표준 형식)과 CSV 가 함께 있음", x.read() == canonical and c.read() == docs)

        print("\n[2] 감시 폴더")
        root = etree.fromstring(exported)
        root[6].append(etree.fromstring('<cutting_components><cutting_component id="INS1"><insert_code>R390-11T308M-PM'
                                        '</insert_code></cutting_component></cutting_components>'))
        root[5].append(etree.fromstring(ASSEMBLY))
        path = put("공구 마스터.xml", etree.tostring(root, encoding="UTF-8"))
        result = sync(path)
        extended = rows(scratch, "SELECT tool_id FROM tool WHERE spec_xml REGEXP '<(assembly|cutting_components)>' ORDER BY 1")
        check("인서트 · 홀더만 고친 XML 을 알아채 반영함", result.ok and result.inserted == 50 and extended == [(6,), (7,)],
              f"{result.message} {extended}")
        check("21개 열은 그대로", ti.export_tool_master_csv() == docs)
        state = snapshot(scratch)
        old = ti.export_tool_master_xml(fmt="v1")
        looks = {"표준 형식": ti.export_tool_master_xml(), "들여쓴 것": old, "한 줄": etree.tostring(root, encoding="UTF-8"),
                 "12.000 표기": old.replace(b"<cutter_diameter>12<", b"<cutter_diameter>12.000<"),
                 "CRLF": old.replace(b"\n", b"\r\n")}
        results = {label: sync(put("공구 마스터.xml", data)).message for label, data in looks.items()}
        check("모양만 다른 같은 내용의 XML 은 건너뜀", set(results.values()) == {"이미 반영된 내용입니다."}
              and snapshot(scratch) == state, str(results))

        print("\n[3] CSV 로 바꿀 때의 확장 영역")
        result = load(put("재고.csv", edit_csv(docs, 8, stock_count="99")))
        kept = rows(scratch, "SELECT tool_code, stock_count FROM tool WHERE spec_xml LIKE '%R390-11T308M-PM</insert_code>%'")
        check("재고만 고친 CSV: 인서트가 같은 공구에 남음", result.ok and result.extensions_kept == 2 and kept == [("T07", 99)],
              f"{result.message} {kept}")
        for label, cells in (("공구를 지운", {}), ("제원을 고친", {"number_of_teeth": "3"})):
            state = snapshot(scratch)
            result = load(put("빠진 것.csv", edit_csv(docs, 8, **cells)))
            check(f"{label} CSV: DB 를 바꾸지 않고 사라질 공구를 알려 줌",
                  not result.ok and result.problems[0].startswith("T07 ") and "cutting_components" in result.problems[0]
                  and snapshot(scratch) == state, str(result.problems))
        result = load(put("빠진 것.csv", edit_csv(docs, 8)), allow_drop_extensions=True)
        check("확인하고 올리면 진행함", result.ok and result.inserted == 49 and result.extensions_kept == 1, result.message)
        assert load(put("처음으로.xml", exported)).ok

        print("\n[4] 틀린 파일")
        state = snapshot(scratch)
        good = exported.decode("utf-8")
        t06 = good.index("<tool_code>T06<")
        first = good.index("<cutter_diameter>", t06)
        end = good.index("</cutter_diameter>", first) + len("</cutter_diameter>")
        line = good.count("\n", 0, first) + 1
        for label, data, expected in (
                ("태그를 닫지 않음", good.replace("</geometry>", "", 1), "행: "),
                ("모르는 공구 태그", good.replace("<endmill ", "<laser ", 1).replace("</endmill>", "</laser>", 1), "행 <laser>"),
                ("장착 공구의 직경이 없음", good[:first] + good[end:], "cutter_diameter: 장착 공구"),
                ("직경이 None", good[:first] + "<cutter_diameter>None</cutter_diameter>" + good[end:],
                 f"{line}행 cutter_diameter: 숫자가 아닙니다"),
                ("T번호 중복", good.replace("<tool_code>T07<", "<tool_code>T6<", 1), "tool_code: T06 가 "),
                ("외부 엔티티", good.replace("?>", '?>\n<!DOCTYPE tool_catalog [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]>', 1)
                 .replace("<memo>", "<memo>&x;", 1), "DOCTYPE"),
                ("공구 하나짜리", good[good.index("  <endmill "):good.index("</endmill>")] + "</endmill>", "맨 바깥 태그가")):
            result = load(put("틀린 것.xml", data.encode("utf-8")))
            check(f"{label}: 거부하고 DB 는 그대로", not result.ok and any(expected in p for p in result.problems)
                  and snapshot(scratch) == state, f"{result.message} {result.problems[:3]}")
        result = load(put("틀린 것.csv", edit_csv(docs, 7, memo="첫 줄\x0b둘째 줄")))
        check("메모에 제어 문자가 든 CSV: 거부하고 DB 는 그대로", result.problems ==
              ["7행 memo: XML 에 적을 수 없는 글자(U+000B)가 있습니다"] and snapshot(scratch) == state, str(result.problems))

        print("\n[5] 제원만 고친 공구")
        assert sync(put("공구 마스터.xml", etree.tostring(root, encoding="UTF-8"))).inserted == 50
        with scratch.begin() as conn:
            conn.execute(text("UPDATE tool SET cutter_diameter = 12.5, updated_at = '2026-01-02 03:04:05' WHERE tool_code = 'T06'"))
        with scratch.begin() as conn:
            filled = ti.backfill_spec_xml(conn)
        ((xml, updated),) = rows(scratch, "SELECT spec_xml, updated_at FROM tool WHERE tool_code = 'T06'")
        check("다음 기동 때 XML 이 새 값으로 바뀌고 홀더는 그대로", filled == (1, []) and "<cutter_diameter>12.5<" in xml
              and "<holder_type>BT40-ER32<" in xml, f"{filled} {xml}")
        check("공구를 고친 시각은 그대로", str(updated) == "2026-01-02 03:04:05", str(updated))
        assert load(put("처음으로.xml", exported)).ok

        print("\n[6] 동시에 바꾸기")
        tried = []

        def interfere(_conn, _cursor, sql, *_rest):
            if sql.startswith("DELETE FROM tool") and not tried:
                tried.append(None)
                with create_engine(scratch.url).connect() as other:
                    other.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
                    try:
                        other.execute(text("UPDATE tool SET memo = '바뀜' WHERE tool_id = 50"))
                    except OperationalError as e:
                        tried[0] = e.orig.args[0]
        event.listen(scratch, "before_cursor_execute", interfere)
        try:
            result = load(put("원본.csv", docs))
        finally:
            event.remove(scratch, "before_cursor_execute", interfere)
        check("확장 영역을 옮기는 동안 다른 연결은 공구를 바꾸지 못함", tried == [1205] and result.ok, str(tried))

        print("\n[7] Job 공구 지정")
        find_job = ("SELECT j.job_id, j.workplan_id, MIN(w.tool_number) FROM job j JOIN workingstep w USING (workplan_id) "
                    "WHERE w.tool_number > 0 GROUP BY 1, 2 ORDER BY 1 LIMIT 1")
        if not rows(scratch, find_job):
            add_job()
        ((job_id, plan_id, number),) = rows(scratch, find_job)
        code = f"T{number:02d}"

        def twins(*inserts):
            return ('<tool_catalog schema_version="1.0" standard="ISO-14649-111">' + "".join(
                f'<shouldermill schema_version="1.0" domain="MILLING"><identification><tool_code>{c}</tool_code></identification>'
                f'<geometry><cutter_diameter>16</cutter_diameter><number_of_teeth>2</number_of_teeth></geometry>'
                f'<cutting_components><cutting_component><insert_code>{insert}</insert_code></cutting_component>'
                f'</cutting_components><shopfloor><memo>{memo}</memo></shopfloor></shouldermill>' for c, insert, memo in inserts)
                + "</tool_catalog>").encode("utf-8")
        assert load(put("쌍둥이.xml", twins((code, "PM", ""), ("T98", "PL", "")))).ok
        with scratch.begin() as conn:
            conn.execute(text("DELETE FROM job_tool_assignment"))
            ta.save_assignments(conn, job_id, {number: 1})
        result = load(put("쌍둥이.xml", twins((code, "PL", "옮김"), ("T98", "PM", "옮김"))))
        check("제원이 같은 두 공구가 포트를 바꿔도 지정은 그 인서트를 따라감",
              (result.job_linked, result.job_unlinked) == (1, 0)
              and rows(scratch, "SELECT tool_id FROM job_tool_assignment") == [(2,)], str(result))
        planned = (f'<tool_reference tool_code="{code}"><shouldermill schema_version="1.0" domain="MILLING"><geometry>'
                   f'<cutter_diameter>{{}}</cutter_diameter></geometry></shouldermill></tool_reference>')
        verdicts = []
        for diameter in ("16.000", "20"):
            with scratch.begin() as conn:
                conn.execute(text("UPDATE workplan SET plan_source = 'STEPNC_XML' WHERE workplan_id = :w"), {"w": plan_id})
                conn.execute(text("UPDATE workingstep SET planned_tool_spec = :x WHERE workplan_id = :w AND tool_number = :n"),
                             {"x": planned.format(diameter), "w": plan_id, "n": number})
                row = next(r for r in ta.job_tool_rows(conn, job_id) if r["tool_number"] == number)
                verdicts.append((row["matches_plan"], row["plan_mismatch_reason"]))
        check("공정계획의 공구와 비교함", verdicts == [(True, None), (False, "직경: 계획 20, 실제 16")], str(verdicts))

        print("\n[8] 공구 하나 더하기")
        assert load(put("처음으로.xml", exported)).ok
        with scratch.begin() as conn:
            conn.execute(text("UPDATE tool SET updated_at = '2026-01-02 03:04:05'"))
            conn.execute(text("UPDATE workingstep SET tool_number = 97, tool_id = NULL WHERE workplan_id = :w AND tool_number = :n"),
                         {"w": plan_id, "n": number})
        before, linked = rows(scratch, "SELECT * FROM tool ORDER BY tool_id"), rows(
            scratch, "SELECT step_id, tool_id FROM workingstep WHERE tool_id IS NOT NULL ORDER BY 1")

        def add_twice(cells):
            row = tool_xml.new_tool_row("twist_drill", cells)
            with ThreadPoolExecutor(2) as pool:
                return sorted(quietly(lambda: list(pool.map(ti.add_tool, (row, row)))), key=lambda r: r.ok)
        refused, added = add_twice({"tool_code": "T97", "cutter_diameter": "6.8", "number_of_teeth": "2"})
        after = rows(scratch, "SELECT * FROM tool ORDER BY tool_id")
        check("같은 T번호를 동시에 두 번 더하면 하나만 들어감",
              added.ok and not refused.ok and "이미 다른 공구가" in refused.message, f"{added} {refused}")
        check("나머지 공구는 고친 시각까지 그대로", after[:-1] == before)
        check("적지 않은 칸은 NULL (DEFAULT 0 이 아니다)",
              rows(scratch, "SELECT corner_radius, stock_count, coolant_through FROM tool WHERE tool_code = 'T97'") == [(None,) * 3])
        steps = rows(scratch, "SELECT step_id FROM workingstep w JOIN tool t USING (tool_id) WHERE t.tool_code = 'T97'")
        check("그 T번호를 부르던 이력만 새 공구에 이어짐", len(steps) == added.linked > 0
              and set(linked) <= set(rows(scratch, "SELECT step_id, tool_id FROM workingstep")), f"{len(steps)} {added.linked}")
        refused, added = add_twice({"model_code": "GP3D", "stock_count": "3"})
        check("똑같은 재고를 동시에 두 번 더해도 하나만 들어감",
              added.ok and not refused.ok and "똑같은 재고가" in refused.message, f"{added} {refused}")
        with open(os.path.join(vault, "공구 마스터.xml"), "rb") as x:
            check("보관소에도 두 공구가 들어감", x.read() == ti.export_tool_master_xml() and len(before) + 2 == len(
                rows(scratch, "SELECT tool_id FROM tool")))
    finally:
        dbmod.engine, ti.engine, ti.SessionLocal, ti.get_vault_path = real
        scratch.dispose()
        with live_engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{SCRATCH}`"))
        work.cleanup()

    print("\n[9] 실제 DB")
    check(f"'{LIVE_DB}' 의 공구 · 워킹스텝 연결 · Job 지정이 시작 때와 같음", snapshot(live_engine) == live_before)
    print()
    if failures:
        print(f"실패 {len(failures)}건: {failures}")
        return 1
    print("모두 통과 — 시험용 스키마는 지웠습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
