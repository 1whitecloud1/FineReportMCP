"""End-to-end stdio checks on generated templates and a loopback-only mock HTTP service."""
import asyncio
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openpyxl import Workbook
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    'fr_inspect_fvs_events',
    'fr_manage_fvs_events',
    'fr_set_fvs_linkage',
    'fr_set_fvs_refresh',
    'fr_set_fvs_pagination',
    'fr_edit_fvs_table',
    'fr_validate_fvs_interactions',
    'fr_batch_export',
    'fr_export_report',
    'fr_export_excel',
    'fr_export_pdf',
    'fr_export_word',
    'fr_export_image',
    'fr_set_print_settings',
    'fr_set_header_footer',
    'fr_set_watermark',
    'fr_diff_template',
    'fr_compare_data',
    'fr_test_filters',
    'fr_validate_formula',
    'fr_validate_chart',
    'fr_validate_native',
    'fr_batch_validate',
    'fr_visual_compare',
    'fr_apply_changeset',
    'fr_restore_as_copy',
    'fr_list_online_templates',
    'fr_get_online_template_params',
    'fr_list_online_datasets',
    'fr_get_online_dataset_columns',
    'fr_run_online_template',
    'fr_get_online_dataset_data',
    'fr_check_online_connection',
}


def excel(empty=False):
    out=BytesIO()
    book=Workbook()
    book.active.append(["Region","Sales"])
    if not empty:
        book.active.append(["A",15])
    book.save(out)
    return out.getvalue()


def image(fmt):
    out=BytesIO()
    Image.new("RGB",(80,32),"blue").save(out,fmt)
    return out.getvalue()


def docx():
    out=BytesIO()
    with ZipFile(out,"w") as z:
        z.writestr("[Content_Types].xml",'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml",'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>hello</w:t></w:r></w:p></w:body></w:document>')
        z.writestr("_rels/.rels",'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    return out.getvalue()


PLATFORM = ("platform_info", "platform_folders", "template_mount", "permissions",
            "schedules", "schedule_run", "template_versions")


class Fixture(BaseHTTPRequestHandler):
    files = {"excel": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", excel()),
             "word": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", docx()),
             "pdf": ("application/pdf", image("PDF")), "image": ("image/png", image("PNG")),
             "csv": ("text/csv;charset=UTF-8", b"area,amount\nEast,3\n")}

    def log_message(self, *args):
        # The smoke server must not log headers or query arguments.
        return

    def do_GET(self):
        path = urlsplit(self.path)
        q = parse_qs(path.query)
        if path.path.startswith("/fixture/"):
            assert self.headers.get("Authorization") == "Bearer local-test-only"
            assert "local-test-only" not in self.path
            op = path.path.split("/")[-1]
            auth = dict(directory=True, file=True, template=True, dataset=True, fields=True, connection=True)
            if op == "platform_info":
                return self.reply(200, "application/json", json.dumps(dict(platform_version="11.5",
                    plugin_version="synthetic-only", subject_id="tester", operations=PLATFORM)).encode())
            if op in PLATFORM:
                auth.update(schedule=True, permission=True, version=True)
                rows = dict(platform_folders=[dict(id="a", name="QA")], template_mount=[dict(id="a", name="QA")],
                    permissions=[dict(subject="tester", action="read", granted=True)],
                    schedules=[dict(id="q", name="Plan", enabled=False)],
                    schedule_run=[dict(id="r", task_id="q", state="failed", reason="fixture", attachments=[])],
                    template_versions=[dict(id="v1", sha256="0"*64), dict(id="v2", sha256="1"*64)])[op]
                return self.reply(200, "application/json", json.dumps(dict(permissions=auth, subject_id="tester",
                    items=[dict(row, permissions=auth) for row in rows], has_more=False)).encode())
            if q.get("id") == ["not-allowed"]:
                return self.reply(403, "application/json", b'{"denied":"directory"}')
            if op in ("template_params", "dataset_columns"):
                rows = [dict(name="area", allowed=True, type="string")]
            elif op in ("run_template", "dataset_data"):
                rows = [dict(area="East", password="redacted")]
            else:
                rows = [dict(id="sales", name="Sales", permissions=auth, directory="root")]
            return self.reply(200, "application/json", json.dumps(dict(items=rows, has_more=False,
                permissions=auth, dataset_name="Sales", allowed_fields=["area"])).encode())
        assert "Authorization" not in self.headers
        if q.get("region") == ["login"]:
            return self.reply(200, "text/html", b'<html><form><input type="password"></form></html>')
        if q.get("region") == ["redirect"]:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        if q.get("viewlet", [""])[0].endswith(".fvs"):
            assert q.get("op") == ["export"] and q.get("merge") == ["true"]
        mime, data = self.files[q["format"][0]]
        return self.reply(200, mime, data)

    def reply(self, status, mime, body):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def commands():
    return [dict(tool="fr_create_dataset",args=dict(dataset_name="sales",kind="embedded",
                    spec=dict(columns=["area",dict(name="amount",type="int")],rows=[["East",2],["West",3]]))),
            dict(tool="fr_edit_cpt_grid",args=dict(operations=[dict(op="set_cell",coord="B2",ds_col="sales.area")])),
            dict(tool="fr_add_param_widget",args=dict(name="city",widget_type="text")),
            dict(tool="fr_create_chart",args=dict(coord="C3",chart_type="column",
                   data=dict(dataset="sales",category="area",values=["amount"])))]


async def exercise(folder, base):
    templates = folder / "templates"
    out = folder / "exports"
    templates.mkdir()
    out.mkdir()
    source = templates / "base.cpt"
    raw = (b'<WorkBook><TableDataMap/><Report name="Main"><CellElementList>'
           b'<C c="0" r="0"><O>Original</O></C></CellElementList></Report><Keep mark="1"/></WorkBook>')
    with source.open("xb") as f:
        f.write(raw)
    digest = sha256(raw).hexdigest()
    env = dict(FR_HOME=str(folder), FR_REPORTLETS_DIR=str(templates), FR_EXPORT_DIR=str(out),
               FR_EXPORT_PARAMETERS="region", FR_MCP_ENV_FILE=str(folder/"offline.env"), FR_BASE_URL=base)
    def session():
        return stdio_client(StdioServerParameters(command=sys.executable,
            args=["-B", "-X", "utf8", str(ROOT/"run_mcp.py")], cwd=str(folder), env=dict(env,FR_MCP_TOOL_PROFILE="full")))

    seen = set()
    online = dict(fr_list_online_templates={}, fr_get_online_template_params=dict(template_id="online:sales"),
                  fr_list_online_datasets={}, fr_get_online_dataset_columns=dict(dataset_id="server:sales"),
                  fr_run_online_template=dict(template_id="online:sales", fields=["area"]),
                  fr_get_online_dataset_data=dict(dataset_id="server:sales", fields=["area"]),
                  fr_check_online_connection={}, fr_list_platform_folders={},
                  fr_get_template_mount=dict(template_id="online:sales"),
                  fr_list_permissions=dict(template_id="online:sales"), fr_list_schedules={},
                  fr_get_schedule_run=dict(run_id="run:r"), fr_get_template_versions=dict(template_id="online:sales"),
                  fr_diff_template_versions=dict(template_id="online:sales", before="v1", after="v2"))
    async def call(name_, expect=True, **kw):
        reply = await client.call_tool(name_, arguments=kw)
        assert not reply.isError, (name_, reply.content)
        seen.add(name_)
        data = reply.structuredContent
        assert data["ok"] is expect, (name_, data)
        return data

    async def resources(enabled):
        uris = {str(r.uri) for r in (await client.list_resources()).resources}
        assert len(uris) == 5
        for kind in ("templates", "datasets", "connections"):
            uri = "finereport://online/" + kind
            assert uri in uris
            data = json.loads((await client.read_resource(uri)).contents[0].text)
            assert data["ok"] is enabled and (data.get("items") or data.get("code") == "unsupported"), data

    async with session() as (reader, writer), ClientSession(reader, writer) as client:
        info = await client.initialize()
        tools = {t.name for t in (await client.list_tools()).tools}
        assert info.serverInfo.version == "1.8.0" and len(tools) == 217 and EXPECTED <= tools
        assert len(EXPECTED) == 33
        assert not tools.intersection({"fr_apply_publish","fr_apply_mount","fr_apply_schedule","fr_restore_template_version"})
        for i,(intent, args) in enumerate([
            ("publish", dict(viewlet="base.cpt")), ("mount", dict(folder_id="folder:a")),
            ("schedule", dict(name="Daily", frequency="daily", time_utc="07:00"))]):
            data=await call("fr_prepare_"+intent, template_id="online:sales", request_id="r"+str(i),
                            idempotency_key="k"+str(i), **args)
            assert data["status"] == "not_verified" and not data["platform_changed"] and not data["write_enabled"]
        assert set(templates.iterdir()) == {source} and source.read_bytes()==raw
        await resources(False)
        for name, args in online.items():
            assert (await call(name, False, **args))["code"] == "unsupported"

        v = (await call("fr_create_blank_fvs", output_viewlet="board.fvs"))["output_viewlet"]
        async def save(tool, src, **kw):
            before = (templates / src).read_bytes()
            result = await call(tool, viewlet=src, **kw)
            assert (templates / src).read_bytes() == before
            assert result["output_viewlet"] != src and (templates / result["output_viewlet"]).is_file()
            return result["output_viewlet"]

        v = await save("fr_create_dataset", v, **commands()[0]["args"])
        v = await save("fr_add_fvs_widget", v, widget_type="chart", name="Source",
                       content={"data": commands()[3]["args"]["data"]})
        v = await save("fr_add_fvs_widget", v, widget_type="table", name="Detail",
                       content=dict(rows=[["Area", "Sales"], ["East", 3]]))
        v = await save("fr_manage_fvs_pages", v, action="add", name="Second")
        v = await save("fr_edit_fvs_table", v, widget="Detail", dataset="sales",
                       columns=[{"field": "area"}, {"field": "amount"}], pagination=True)
        v = await save("fr_set_fvs_linkage", v, source="Source", target="Detail",
                       mapping={"area":"region"}, filters={"area":"region"})
        v = await save("fr_set_fvs_refresh", v, enabled=True, interval_seconds=10)
        v = await save("fr_set_fvs_pagination", v, autoplay=True)
        v = await save("fr_manage_fvs_events", v, widget="Source", action="add",
                       actions=[dict(type="jump", page="Second")])
        events = await call("fr_inspect_fvs_events", viewlet=v)
        assert events["counts"]["widgetLink"] == events["counts"]["jumpStory"] == 1
        assert (await call("fr_validate_fvs_interactions", viewlet=v))["preview"] == "not_verified"
        await call("fr_delete_fvs_widget", False, viewlet=v, widget="Detail")
        x = await save("fr_set_print_settings", "base.cpt", paper="A4", orientation="landscape")
        x = await save("fr_set_header_footer", x, header={"center": "Smoke"}, footer={"left": "Review"})
        x = await save("fr_set_watermark", x, text="Review", enabled=True)
        for ext, name in [("xlsx", "excel"), ("docx", "word"), ("png", "image"), ("pdf","pdf"),
                          ("csv", "report")]:
            target = out / ("mock." + ext)
            args = {"format": ext} if name == "report" else {}
            result = await call("fr_export_" + name, viewlet=x, output_file=target.name, **args)
            assert result["sha256"] == sha256(target.read_bytes()).hexdigest()
        jobs = [dict(viewlet=v, format="png", output_file="board.png"),
                dict(viewlet=x, format="csv", output_file="data.csv")]
        assert len((await call("fr_batch_export", jobs=jobs))["generated"]) == 2
        await call("fr_batch_export", False, jobs=jobs)
        for case in ("login", "redirect"):
            bad = await call("fr_export_excel", False, viewlet=x, output_file="bad.xlsx", params={"region": case})
            assert bad["requires_login"] and not (out / "bad.xlsx").exists()
        visual = await call("fr_visual_compare", before_file="board.png", after_file="mock.png")
        assert visual["changed_pixels"] == 0 and not visual["data_verified"]

        steps = commands()
        plan = await call("fr_apply_changeset", viewlet="base.cpt", steps=steps, output_viewlet="final.cpt")
        assert plan["dry_run"] and not (templates / "final.cpt").exists()
        assert all(c["requested"] and c["step_indices"] for c in plan["changes"])
        assert {idx for c in plan["changes"] for idx in c["step_indices"]} == set(range(len(steps)))
        await call("fr_apply_changeset", viewlet="base.cpt", steps=steps, output_viewlet="final.cpt",
                   dry_run=False, expected_plan_sha256=plan["plan_sha256"], expected_source_sha256=digest)
        steps[-1]["args"]["data"]["values"] = ["missing"]
        fail = await call("fr_apply_changeset", False, viewlet="base.cpt", steps=steps, output_viewlet="absent.cpt")
        assert fail["failed_index"] == 3 and not (templates / "absent.cpt").exists()
        await call("fr_restore_as_copy", viewlet="base.cpt", output_viewlet="restore.cpt",
                   expected_source_sha256=digest)
        assert source.read_bytes() == raw == (templates / "restore.cpt").read_bytes()
        changes = await call("fr_diff_template", source_viewlet="base.cpt", candidate_viewlet="final.cpt")
        assert changes["logic_changed"] and changes["changes"]
        await call("fr_validate_chart", viewlet="final.cpt")
        await call("fr_validate_formula", viewlet="final.cpt")
        assert (await call("fr_validate_native", viewlet="base.cpt"))["native"] == "not_verified"
        batch = await call("fr_batch_validate", False, viewlets=["no.cpt", "base.cpt"])
        assert [r["ok"] for r in batch["results"]] == [False, True]
        rows = [dict(id=1, area="East", amount=3), dict(id=2, area="West", amount=4)]
        result = await call("fr_compare_data", left=rows, right=rows[::-1], primary_key=["id"],
                            totals=["amount"], group_by=["area"])
        assert result["equal"] and result["totals"]["amount"]["left"] == "7"
        cases = [dict(kind="all", rows=rows), dict(kind="single", value="East", rows=rows[:1]),
                 dict(kind="null", rows=[]), dict(kind="nonexistent", value="Other", rows=[])]
        await call("fr_test_filters", baseline=rows, field="area", primary_key=["id"], cases=cases)
        assert EXPECTED <= seen

    profile = folder / "fixture.json"
    inventory = dict(profile="fr-readonly-v1", auth="bearer", plugin_version="synthetic-only",
                     confirmed_read_only=True, base_url=base + "/fixture",
                     operations={op: {"method":"GET", "path":"/"+op} for op in
                     ("templates","datasets","dataset_columns","template_params","connections","dataset_data","run_template",*PLATFORM)})
    with profile.open("xb") as file:
        file.write(json.dumps(inventory).encode())
    env.update(FR_ONLINE_MANIFEST=str(profile), FR_ONLINE_MANIFEST_SHA256=sha256(profile.read_bytes()).hexdigest(),
               FR_ONLINE_TOKEN="local-test-only")
    async with session() as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        await resources(True)
        for name, args in online.items():
            result = await call(name, **args)
            assert "redacted" not in str(result) and "local-test-only" not in str(result)
            if "fields" in args:
                assert result["rows"] == [{"area":"East"}]
        error = await call("fr_get_online_template_params", False, template_id="online:not-allowed")
        assert error["code"] == "directory_forbidden"
    print("1.8.0: 217 tools / 5 resources; 33/33 delivery tools exercised; 14/14 online mock + offline; 3/3 local intentions; "
          "3/3 online resources; 5 export types + FVS; actual platform=not_verified")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="fr-delivery-smoke-") as home, ThreadingHTTPServer(("127.0.0.1",0), Fixture) as http:
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            asyncio.run(exercise(Path(home), "http://127.0.0.1:" + str(http.server_port)))
        finally:
            http.shutdown()
            worker.join()
