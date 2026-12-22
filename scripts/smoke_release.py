"""Exercise the legacy calls outside the domain smoke suites over run_mcp.py."""
from __future__ import annotations

import asyncio
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from finereport_mcp.api_contract import CONTRACT, _hash, output_for


async def exercise(home):
    folder = home / "兼容性 回归" / "nested" / "reportlets"
    folder.mkdir(parents=True)
    original = (ROOT / "tests/fixtures/sample.cpt").read_bytes()
    with (folder / "sample.cpt").open("xb") as f:
        f.write(original)
    db = home / "isolated.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE sales(region TEXT, amount REAL)")
        conn.execute("INSERT INTO sales VALUES ('North', 1)")
        conn.commit()
    before = sha256(db.read_bytes()).digest()
    env = dict(FR_HOME=str(home), FR_REPORTLETS_DIR=str(folder), FR_DEMO_DB=str(db),
               FR_MCP_ENV_FILE=str(home / "no.env"), FR_BASE_URL="offline://not-authorized",
               FR_READONLY_DSN="", FR_USERNAME="", FR_PASSWORD="")
    command, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv)>1 else (sys.executable, ["-B","-X","utf8",str(ROOT / "run_mcp.py")])
    server = StdioServerParameters(command=command, args=args,
                                   env=env, cwd=str(home))
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        info = await client.initialize()
        assert info.serverInfo.name == CONTRACT["name"] and info.serverInfo.version == CONTRACT["version"]
        tools = (await client.list_tools()).tools
        assert len(tools) == 179
        assert sorted(str(r.uri) for r in (await client.list_resources()).resources) == CONTRACT["resources"]
        for tool in tools:
            spec = CONTRACT["tools"][tool.name]
            assert _hash(tool.inputSchema) == spec["input_sha256"], tool.name
            assert tool.outputSchema == output_for(tool.name), tool.name

        async def call(name, **kwargs):
            res = await client.call_tool(name, arguments=kwargs)
            assert not res.isError and res.structuredContent["schema_version"] == "1.0.0", (name, res.content)
            result = res.structuredContent
            if dest := kwargs.get("output_viewlet", kwargs.get("target_viewlet")):
                assert "change_set" in result, (name, result)
                receipt = result["change_set"]
                assert receipt["published"] and receipt["output_sha256"] == sha256((folder / dest).read_bytes()).hexdigest()
            return result

        assert (await call("fr_list_templates", limit=1))["count"] == 1
        assert (await call("fr_inspect_template", viewlet="sample.cpt"))["template_kind"] == "cpt"
        assert (await call("fr_db_probe", dialect="sqlite", action="tables"))["rows"][0]["exact_rows"] == 1
        clone = await call("fr_clone_template", source_viewlet="sample.cpt", target_viewlet="中文/另 存.cpt")
        assert clone["change_set"]["source_sha256"] == sha256(original).hexdigest()
        sql = await call("fr_patch_dataset_sql", viewlet="sample.cpt", dataset_name="ds1", params=["region"],
                         new_sql="SELECT region, SUM(amount) AS amount FROM sales WHERE region = '${region}' GROUP BY region LIMIT 50",
                         output_viewlet="sql.cpt")
        assert sql["ok"]
        js = await call("fr_patch_js_event", viewlet="sample.cpt", target_widget="region",
                        event_type="stopedit", js_code='if (!this.getValue()) { FR.Msg.toast("请选择地区"); }',
                        output_viewlet="event.cpt")
        assert js["ok"]
        for name in ("sql.cpt", "event.cpt"):
            assert (await call("fr_validate_template", viewlet=name))["passed"]
        denied = await client.call_tool("fr_create_cpt_from_sql", {"output_viewlet":"denied.cpt",
                  "sql":"SELECT * FROM sales", "columns":["region","amount"]})
        assert denied.structuredContent["blocked_by_gate"] and not (folder / "denied.cpt").exists()
        created = await call("fr_create_cpt_from_sql", output_viewlet="new.cpt",
                             sql="SELECT region, SUM(amount) AS total_amt FROM sales WHERE region = '${region}' GROUP BY region ORDER BY region LIMIT 100",
                             columns=["region", "total_amt"], title="测试", column_labels={"region":"地区","total_amt":"合计"},
                             params=[{"name":"region","default":"North","widget_type":"text","label":"地区"}])
        assert created["ok"]
        assert (await call("fr_create_blank_fvs", output_viewlet="base.fvs"))["ok"]
        assert (await call("fr_edit_fvs", viewlet="base.fvs", output_viewlet="board.fvs",
                           operations=[{"op":"set_page", "name":"验证"}]))["ok"]
        assert (await call("fr_build_fvs", source_viewlet="board.fvs", output_viewlet="independent.fvs"))["ok"]
        preview = await call("fr_preview_check", viewlet="sample.cpt", format="csv")
        assert not preview["ok"]
        capture = await call("fr_preview_screenshot", viewlet="sample.cpt")
        assert not capture["ok"] and capture["preview"] == "not_verified" and "screenshot_path" not in capture
        assert (folder / "sample.cpt").read_bytes() == original and not list(folder.rglob(".fr-*"))
        assert sha256(db.read_bytes()).digest() == before
        print("PASS input/output schemas 179, resources 5, legacy SQL/JS/DB fixture/CPT/FVS, no real preview")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="fr-compat-") as temp:
        asyncio.run(exercise(Path(temp)))
