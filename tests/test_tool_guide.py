"""Regression cases for DSH tool selection, bad parameters and CPT shorthands."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock
import json
import sqlite3
import xml.etree.ElementTree as ET

from fastmcp import Client
import pytest

from finereport_mcp import db_probe, server, tool_guide as guide
from finereport_mcp.input_checks import InputIssue
from finereport_mcp.validators.sql_validator import simple_sql_issue


@pytest.fixture()
def home(tmp_path, monkeypatch):
    for key, value in dict(FR_MCP_ENV_FILE=str(tmp_path/"absent.env"), FR_READONLY_DSN="",
                           FR_HOME="", FR_REPORTLETS_DIR=str(tmp_path),
                           FR_DEMO_DB=str(tmp_path/"demo.db")).items():
        monkeypatch.setenv(key, value)
    db = sqlite3.connect(tmp_path/"demo.db")
    with db:
        db.execute("CREATE TABLE STSCORE(CLASSNO TEXT, NAME TEXT, password TEXT)")
        db.executemany("INSERT INTO STSCORE VALUES(?,?,?)", [(x, "A", "hidden") for x in
                                                           ("Class2", None, "Class1", "Class2")])
    db.close()
    return tmp_path


def build_args():
    return dict(output_viewlet="test.cpt", spec=dict(
        datasets=[dict(name="ds1", kind="sql", database_name="FRDemo", params=["banji"],
                       sql="""SELECT CLASSNO, NAME FROM STSCORE WHERE 1=1
${if(len(banji)==0,""," AND CLASSNO='" + banji + "'")}""")],
        cells=[dict(coord="A1", text="班级", style=dict(borders={
                   k: dict(style=1, color="#7F9DB9") for k in ["top", "bottom", "left", "right"]})),
               dict(coord="A2", dataset="ds1", column="CLASSNO", mode="group", expand="vertical"),
               dict(coord="B2", dataset="ds1", column="NAME", mode="list", left_parent="A2")]))


def test_build_string_params_columns_borders(home):
    data = build_args()
    original = deepcopy(data)
    result = server.fr_build_cpt(**data)
    assert result["ok"] and data == original
    root = ET.parse(home/"test.cpt")
    assert root.find(".//TableDataMap/TableData/Parameters/Parameter/Attributes").get("name") == "banji"
    edges = root.findall(".//StyleList/Style[1]/Border/*")
    assert len(edges) == 4 and all(e.get("style") == "1" and
        e.find("color/FineColor").get("color") == str(0x7F9DB9 - 2**24) for e in edges)
    cols = root.findall(".//CellElementList/C/O[@t='DSColumn']/Attributes")
    assert [(c.get("dsName"), c.get("columnName")) for c in cols] == [("ds1","CLASSNO"),("ds1","NAME")]
    grid = server.fr_inspect_grid("test.cpt")["cells"]
    assert grid[1]["mode"] == "group" and grid[2]["mode"] == "list" and grid[2]["left_parent"] == "A2"
    assert server.fr_validate_template("test.cpt")["passed"]


def test_registry_and_preflight(home):
    for name, example in guide.EXAMPLES.items():
        assert guide.fr_tool_help(name, example)["valid"], name
    assert "fr_db_distinct" in guide.fr_tool_help("去重")["matches"]
    assert "fr_build_cpt" in guide.fr_tool_help("fr_buid_cpt")["matches"]
    read = guide.fr_tool_help("mcp__finereport__fr_build_cpt",build_args())
    assert read["valid"] and set(read["input_schema"]["required"]) == {"spec", "output_viewlet"}
    assert not (home/"test.cpt").exists()
    assert not guide.fr_tool_help("fr_list_templates", {"limit":1.0})["valid"]
    assert not guide.fr_tool_help("fr_inspect_fvs", {"viewlet":"sample.cpt"})["valid"]


PIVOT = ",\n".join(
    f"MAX(CASE WHEN COURSE='{course}' THEN GRADE END) AS {course}"
    for course in ("English", "Math", "French", "Chemistry", "Physics"))
MULTI = """COALESCE(CAST('${replace(xuehao,"'","''")}' AS VARCHAR(4000)), '')=''
OR LOCATE(',' || CAST(CAST(STUDENTNO AS INTEGER) AS VARCHAR(20)) || ',',
          ',' || CAST('${replace(xuehao,"'","''")}' AS VARCHAR(4000)) || ',')>0"""
SCORES = f"SELECT NAME, {PIVOT} FROM PUBLIC.STSCORE WHERE {MULTI} GROUP BY NAME"


def test_sql_guidance_for_submitted_queries():
    ops = [dict(op="set_dataset", dataset="ds", sql=SCORES)]
    args = dict(dataset_name="ds", changes=dict(sql=SCORES))
    calls = {
        "fr_create_cpt_from_sql": dict(output_viewlet="out.cpt", sql=SCORES, columns=["NAME"]),
        "fr_patch_dataset_sql": dict(viewlet="in.cpt", dataset_name="ds", new_sql=SCORES),
        "fr_build_cpt": dict(output_viewlet="out.cpt", spec=dict(
            datasets=[dict(name="ds", sql=SCORES)], cells=[dict(coord="A1", text="成绩")])),
        "fr_create_dataset": dict(viewlet="in.cpt", dataset_name="ds", kind="sql", spec=dict(sql=SCORES)),
        "fr_update_dataset": dict(viewlet="in.cpt", **args),
        "fr_apply_changeset": dict(viewlet="in.cpt", output_viewlet="out.cpt",
                                   steps=[dict(tool="fr_update_dataset", args=args)]),
        "fr_build_fvs": dict(source_viewlet="in.fvs", output_viewlet="out.fvs", operations=ops),
        "fr_edit_fvs": dict(viewlet="in.fvs", operations=json.dumps(ops)),
    }
    assert set(calls) == guide.SQL_WRITERS
    assert guide.SQL_GUIDANCE in server.mcp.instructions
    for name, data in calls.items():
        result = guide.fr_tool_help(name, data)
        assert guide.SQL_GUIDANCE in result["description"]
        assert not result["valid"] and "横向扩展" in result["error"] and "多选" in result["error"], result
        assert "xuehao" not in result["error"]
    assert guide.fr_tool_help("fr_db_dry_run", {"sql": SCORES})["valid"]
    assert guide.fr_tool_help("fr_update_dataset", dict(viewlet="in.cpt", dataset_name="ds",
                                                       changes=dict(params=[])))["valid"]


def test_sql_simplicity_keeps_normal_business_logic():
    assert "横向扩展" in simple_sql_issue(f"SELECT {PIVOT} FROM t GROUP BY id")
    assert "多选" in simple_sql_issue(f"SELECT id FROM t WHERE {MULTI}")
    assert not simple_sql_issue(f"SELECT id FROM t WHERE id=? /* {SCORES} */")
    assert not simple_sql_issue("""SELECT id FROM t WHERE owner=? AND LOCATE('A', name)>0
                                    AND CAST(CAST(code AS INTEGER) AS VARCHAR(20))<>''""")
    assert not simple_sql_issue("""SELECT region, SUM(CASE WHEN status='paid' THEN amount END),
        SUM(CASE WHEN status='open' THEN balance END), MAX(CASE WHEN status='sent' THEN sent_at END)
        FROM orders WHERE owner=? AND COALESCE(CAST(code AS VARCHAR(20)), '')<>'' GROUP BY region""")


def test_sql_mcp_blocks_before_write_and_accepts_detail(home):
    async def run():
        async with Client(server.mcp) as client:
            args = build_args()
            ds = args["spec"]["datasets"][0]
            ds["sql"] = SCORES
            blocked = await client.call_tool("fr_build_cpt", dict(args, spec=json.dumps(args["spec"])),
                                             raise_on_error=False)
            assert blocked.is_error and "spec.datasets[0].sql" in str(blocked.content)
            assert "横向扩展" in str(blocked.content) and "xuehao" not in str(blocked.content)
            assert not (home/"test.cpt").exists()
            ds["sql"] = """SELECT CLASSNO, STUDENTNO, NAME, COURSE, GRADE FROM STSCORE WHERE 1=1
                ${if(len(banji)==0,""," AND CLASSNO='" + banji + "'")}
                ${if(len(xuehao)==0,""," AND STUDENTNO IN (" + xuehao + ")")}"""
            ds["params"] = ["banji", "xuehao"]
            made = await client.call_tool("fr_build_cpt", args)
            assert made.structured_content["ok"] and (home/"test.cpt").exists()
    asyncio.run(run())


@pytest.mark.parametrize("target,bad,location", [
    ("ds",{"params":[{}]},"datasets[0].params[0]"),
    ("ds",{"params":"banji"},"datasets[0].params"),
    ("ds",{"params":["banji",{"name":"banji"}]},"params[1]"),
    ("ds",{"kind":"misleading"},"datasets[0].kind"),
    ("cell",{"ds_col":"ds1.NAME"},"cells[1]"),
    ("cell",{"column":None},"cells[1]"),
    ("cell",{"mode":"bad"},"cells[1]"),
    ("cell",{"style":{"borders":{"top":{"style":True}}}},"cells[1].style.borders.top"),
])
def test_invalid_specs_have_safe_paths(home,target,bad,location):
    data = build_args()
    item = data["spec"]["datasets"][0] if target=="ds" else data["spec"]["cells"][1]
    item.update(bad)
    preflight = guide.fr_tool_help("fr_build_cpt",data)
    assert not preflight["valid"] and location in preflight["error"]
    with pytest.raises(InputIssue) as raised:
        server.fr_build_cpt(**data)
    assert location in str(raised.value)
    assert not (home/"test.cpt").exists()


def test_local_metadata_and_bounded_distinct(home):
    fields = db_probe.fr_schema_columns("stscore")
    assert fields["count"] == 3 and fields["columns"][0] == {"name":"CLASSNO","type":"TEXT"}
    assert "hidden" not in str(fields)
    result = db_probe.fr_db_distinct("stscore","classno",1)
    assert result["values"] == ["Class1"] and result["truncated"]
    assert db_probe.fr_db_distinct("STSCORE","CLASSNO")["values"] == ["Class1","Class2"]
    for args in [("STSCORE","CLASSNO",51),("STSCORE","password"),("STSCORE","missing"),
                 ("STSCORE",'NAME" FROM STSCORE --'),("missing","NAME")]:
        with pytest.raises(InputIssue):
            db_probe.fr_db_distinct(*args)


@pytest.mark.parametrize("source",["oracle","mysql","sqlserver","postgresql"])
def test_external_scope_and_no_substitution(home,source):
    result = db_probe.fr_schema_columns("STSCORE",source,"FRDEMO")
    assert result["mode"] == "degraded_sql" and result["ok"] is False
    assert "'STSCORE'" in result["sql"] and "'FRDEMO'" in result["sql"]
    assert "columns" not in result
    with pytest.raises(InputIssue):
        db_probe.fr_schema_columns("STSCORE",source,"x' OR '1'='1")


def test_dbx_never_connects_locally(home,monkeypatch):
    monkeypatch.setattr(db_probe,"probe_database",lambda **_:pytest.fail("wrong database"))
    request = dict(source="db19c",owner="FRDEMO",table="STSCORE")
    result = db_probe.fr_schema_columns(**request)
    assert not result["ok"] and result["next_tool"]=="mcp__dbx__schema_columns"
    assert result["arguments"] == request
    assert not guide.fr_tool_help("fr_schema_columns", request)["valid"]
    with pytest.raises(InputIssue):
        db_probe.fr_schema_columns("STSCORE",owner="FRDEMO")


def test_bound_external_columns_and_no_driver_error_leak(home,monkeypatch):
    sqlalchemy = pytest.importorskip("sqlalchemy")
    monkeypatch.setenv("FR_READONLY_DSN","oracle://fixture")
    engine = MagicMock()
    engine.dialect.name = "oracle"
    execute = engine.connect.return_value.__enter__.return_value.execute
    execute.return_value.fetchmany.return_value = [SimpleNamespace(_mapping={
        "COLUMN_NAME":"CLASSNO", "DATA_TYPE":"VARCHAR2", "COLUMN_DEFAULT":"never-return"})]
    monkeypatch.setattr(sqlalchemy,"create_engine",lambda dsn:engine)
    result = db_probe.fr_schema_columns("STSCORE","oracle","FRDEMO")
    assert result["columns"] == [dict(name="CLASSNO",type="VARCHAR2")]
    stmt, bindings = execute.call_args.args
    assert ":owner" in str(stmt) and ":table_name" in str(stmt)
    assert bindings == dict(owner="FRDEMO",table_name="STSCORE")
    assert "never-return" not in str(result)
    execute.side_effect = RuntimeError("secret-fixture")
    failure = db_probe.fr_schema_columns("STSCORE","oracle","FRDEMO")
    assert not failure["ok"] and "secret-fixture" not in str(failure)
    engine.dialect.name = "mysql"
    mismatch = db_probe.fr_schema_columns("STSCORE","oracle","FRDEMO")
    assert not mismatch["ok"] and execute.call_count == 2


def test_registered_diagnostics_and_help(home):
    async def run():
        async with Client(server.mcp) as c:
            for name, args, expected in [
                ("fr_db_probe", {"action":"distinct","table":"STSCORE","type":"CLASSNO"}, ["type","fr_db_distinct","column"]),
                ("fr_db_probe", {"action":"distinct","table":"STSCORE"}, ["fr_db_distinct"]),
                ("fr_schema_columns", {}, ["table","必填"]),
                ("fr_db_distinct", {"table":"STSCORE","column":"CLASSNO","limit":"secret-fixture"},["limit","integer"]),
                ("fr_inspect_fvs", {"viewlet":"demo.cpt"}, ["fr_inspect_grid"]),
                ("fr_build_cpt", {"spec":{"datasets":[{"name":"ds","params":[1],"sql":"secret-fixture"}],
                                  "cells":[{"coord":"A1"}]}, "output_viewlet":"never.cpt"},["datasets[0].params[0]"]),
            ]:
                response=await c.call_tool(name,args,raise_on_error=False)
                text=str(response.content)
                assert response.is_error and "V001" in text and all(t in text for t in expected),text
                assert "secret-fixture" not in text
            check = await c.call_tool("fr_tool_help",{"tool":"fr_build_cpt","arguments":build_args()})
            assert check.structured_content["valid"] and not list(home.glob("*.cpt"))
            args=build_args()
            args["spec"]=json.dumps(args["spec"])
            made=await c.call_tool("fr_build_cpt",args)
            assert made.structured_content["change_set"]["published"]
    asyncio.run(run())
