"""Acceptance comparison and transaction rollback scenarios, temporary workspaces only."""
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import json
from PIL import Image
import pytest
from finereport_mcp import acceptance as a, transactions as t
from finereport_mcp import preview_client
from finereport_mcp.data_columns import AGGREGATION_TO_CLASS,build_ds_column
from finereport_mcp.fvs_io import blank
from finereport_mcp.storage import dump_xml,parse_xml
from finereport_mcp.column_conditions import filter_node


@pytest.fixture
def root(tmp_path,monkeypatch):
    monkeypatch.setenv("FR_HOME",str(tmp_path/"empty"))
    monkeypatch.setenv("FR_MCP_ENV_FILE",str(tmp_path/"empty"))
    monkeypatch.setenv("FR_REPORTLETS_DIR",str(tmp_path))
    monkeypatch.setenv("FR_BASE_URL","offline://not-authorized")
    monkeypatch.setenv("FR_NATIVE_TRUSTED_SHA256","")
    (tmp_path/"source.cpt").write_bytes(b'<WorkBook><TableDataMap/><Report name="Main"><CellElementList>'
       b'<C c="0" r="0"><O>Original</O></C></CellElementList></Report><Keep mark="1"/></WorkBook>')
    return tmp_path


def test_detect_old_aggregation_and_condition_loss(root):
    tree=parse_xml((root/"source.cpt").read_bytes())
    cell=tree.find(".//C")
    new=build_ds_column(dict(ds_col="sales.amount",aggregation="count"))
    new.insert(1,filter_node([dict(column="area",operator="=",value="East")]))
    cell.replace(cell.find("O"),new)
    (root/"count.cpt").write_bytes(dump_xml(tree))
    old=new.find("Condition")
    new.remove(old)
    new.find("RG/FN").text=AGGREGATION_TO_CLASS["sum"]
    cell.set("s","2")
    (root/"sum.cpt").write_bytes(dump_xml(tree))
    diff=a.fr_diff_template("count.cpt","sum.cpt",requested=[{"category":"cell","coord":"A1","field":"style"}])
    assert diff["ok"] and diff["logic_changed"]
    assert {d["field"] for d in diff["unrequested"]}=={"aggregation","filter"}
    assert {d["field"] for d in diff["requested"]}=={"style"}


def test_style_only_and_whitespace(root):
    raw=(root/"source.cpt").read_bytes()
    (root/"s.cpt").write_bytes(raw.replace(b'<C ',b'<C s="1" ').replace(b'><Report ',b'>\n   <Report '))
    r=a.fr_diff_template("source.cpt","s.cpt")
    assert not r["logic_changed"] and len(r["changes"])==1
    (root/"s.cpt").write_bytes(raw.replace(b"Original",b"  Original"))
    assert a.fr_diff_template("source.cpt","s.cpt")["logic_changed"]


def test_fvs_zip_order_and_event_changes(root):
    board=blank("x",1024,700,"Story")
    raw=board.raw
    (root/"a.fvs").write_bytes(raw)
    with ZipFile(BytesIO(raw)) as z,ZipFile(root/"b.fvs","x") as y:
        for n in z.namelist()[::-1]:
            y.writestr(n,z.read(n))
    assert a.fr_diff_template("a.fvs","b.fvs")["changes"]==[]
    board.store["refreshConfig"]["enabled"]=True
    (root/"c.fvs").write_bytes(board.encode())
    assert any(d["category"]=="event" for d in a.fr_diff_template("a.fvs","c.fvs")["changes"])


ROWS=[dict(id=1,area="A",sales="3.50"),dict(id=2,area="B",sales=5)]


def test_results_and_filter_evidence(root):
    result=a.fr_compare_data(ROWS,ROWS[::-1],["id"],totals=["sales"],group_by=["area"])
    assert result["equal"] and result["totals"]["sales"]["left"]=="8.5"
    assert len(result["groups"])==2
    diff=a.fr_compare_data(ROWS,[dict(ROWS[0],sales=4)],["id"],totals=["sales"])
    assert not diff["equal"] and diff["left_only"]==1 and diff["different"]==1
    assert not a.fr_compare_data(ROWS,ROWS+ROWS,["id"])["ok"]
    cases=[dict(kind="all",rows=ROWS),dict(kind="single",value="A",rows=ROWS[:1]),
           dict(kind="null",rows=[]),dict(kind="nonexistent",value="C",rows=[])]
    r=a.fr_test_filters(ROWS,"area",["id"],cases)
    assert r["ok"] and len(r["cases"])==4 and r["preview"]=="not_verified"
    cases[-1]["rows"]=ROWS[:1]
    assert not a.fr_test_filters(ROWS,"area",["id"],cases)["ok"]


def test_formula_native_login_errors_and_independent_batch(root,monkeypatch):
    raw=(root/"source.cpt").read_bytes()
    (root/"broken.cpt").write_bytes(raw.replace(b"<O>Original</O>",b'<O t="Formula"><Attributes>=SUM(#REF!</Attributes></O>'))
    invalid=a.fr_validate_formula("broken.cpt")
    assert not invalid["ok"] and invalid["status"]=="formula_error"
    assert invalid["issues"][0]["coord"]=="A1" and invalid["issues"][0]["context"]=="C"
    batch=a.fr_batch_validate(["broken.cpt","missing.cpt","source.cpt"])
    assert [r["ok"] for r in batch["results"]]==[False,False,True]
    r=a.fr_validate_native("source.cpt",native=True)
    assert r["static"]=="passed" and r["native"]==r["preview"]=="not_verified" and r["status"]=="partial"
    for response,expected in [({"ok":False,"requires_login":True},"requires_login"),
                              ({"ok":False,"error":"bad"},"service_error")]:
        monkeypatch.setattr(preview_client,"preview_check",lambda *a,**kw:response)
        assert a.fr_validate_native("source.cpt",preview=True)["preview"]==expected


def commands():
    return [dict(tool="fr_create_dataset",args=dict(dataset_name="sales",kind="embedded",
                    spec=dict(columns=["area",dict(name="amount",type="int")],rows=[["East",2],["West",3]]))),
            dict(tool="fr_edit_cpt_grid",args=dict(operations=[dict(op="set_cell",coord="B2",ds_col="sales.area")])),
            dict(tool="fr_add_param_widget",args=dict(name="city",widget_type="text")),
            dict(tool="fr_create_chart",args=dict(coord="C3",chart_type="column",
                   data=dict(dataset="sales",category="area",values=["amount"])))]


def test_atomic_and_rollback(root):
    digest=sha256((root/"source.cpt").read_bytes()).hexdigest()
    req=commands()
    plan=t.fr_apply_changeset("source.cpt",req,"done.cpt")
    assert plan["ok"] and plan["dry_run"] and list(root.glob("*.cpt"))==[root/"source.cpt"],plan
    res=t.fr_apply_changeset("source.cpt",req,"done.cpt",dry_run=False,expected_source_sha256=digest,
                             expected_plan_sha256=plan["plan_sha256"])
    assert res["ok"],res
    assert res["changes"] and all(c["requested"] and c["step_indices"] for c in res["changes"])
    assert {i for c in res["changes"] for i in c["step_indices"]}=={0,1,2,3}
    assert {p.name for p in root.iterdir()}=={"done.cpt","source.cpt"}
    assert parse_xml((root/"done.cpt").read_bytes()).find("Keep").get("mark")=="1"
    bad=commands()
    bad[-1]["args"]["data"]["values"]=["absent"]
    failed=t.fr_apply_changeset("source.cpt",bad,"bad.cpt",dry_run=False,expected_source_sha256=digest,
                                 expected_plan_sha256=plan["plan_sha256"])
    assert not failed["ok"] and not (root/"bad.cpt").exists()
    failed=t.fr_apply_changeset("source.cpt",bad,"bad.cpt")
    assert not failed["ok"] and failed["failed_index"]==3 and not (root/"bad.cpt").exists()
    assert sha256((root/"source.cpt").read_bytes()).hexdigest()==digest
    assert not t.fr_apply_changeset("source.cpt",req,"done.cpt")["ok"]
    assert t.fr_restore_as_copy("source.cpt","restored.cpt",digest)["ok"]
    assert (root/"restored.cpt").read_bytes()==(root/"source.cpt").read_bytes()
    assert not t.fr_restore_as_copy("source.cpt","done.cpt",digest)["ok"]
    assert a.fr_validate_chart("done.cpt")["status"]=="passed"
    assert a.fr_validate_chart("done.cpt",results={"sales":[]})["status"]=="empty_chart"
    assert a.fr_validate_chart("done.cpt",results={"sales":[{"area":"A"}]})["status"]=="missing_value"
    assert a.fr_validate_chart("done.cpt",results={"sales":[{"area":"","amount":5}]})["status"]=="empty_category"


def test_steps_cannot_escape(root):
    for spec in [dict(tool="fr_db_dry_run",args={}),dict(tool="fr_create_dataset",args={"viewlet":"x.cpt"}),
                 dict(tool="fr_edit_cpt_grid",args=dict(output_viewlet="x.cpt",operations=[]))]:
        assert not t.fr_apply_changeset("source.cpt",[spec],"out.cpt")["ok"]
    assert {p.name for p in root.iterdir()}=={"source.cpt"}


def test_images_are_not_data_validation(root,monkeypatch):
    folder=root.parent/(root.name+"-images")
    folder.mkdir()
    monkeypatch.setenv("FR_EXPORT_DIR",str(folder))
    first=Image.new("RGB",(5,5),"white")
    first.save(folder/"a.png")
    first.putpixel((2,3),(0,0,0))
    first.save(folder/"b.png")
    r=a.fr_visual_compare("a.png","b.png")
    assert r["changed_pixels"]==1 and r["ratio"]==0.04 and r["data_verified"] is False


def test_chart_style_classified_without_hiding_new_binding(root):
    from finereport_mcp.chart_tools import fr_set_chart_style,fr_set_chart_data
    req=commands()
    plan=t.fr_apply_changeset("source.cpt",req,"base.cpt")
    result=t.fr_apply_changeset("source.cpt",req,"base.cpt",dry_run=False,
             expected_source_sha256=plan["source_sha256"],expected_plan_sha256=plan["plan_sha256"])
    assert result["ok"]
    style=fr_set_chart_style("base.cpt","C3",dict(title_color="#115599",legend_visible=False,
                                                colors=["#336699","#882233"]))
    assert style["ok"],style
    changed=style["output_viewlet"]
    inspected=a.fr_diff_template("base.cpt",changed,requested=[{"category":"chart","field":"style","coord":"C3"}])
    assert inspected["total"] and not inspected["logic_changed"] and inspected["unrequested_count"]==0,inspected
    rebound=fr_set_chart_data(changed,"C3",dict(aggregation="max"))
    assert rebound["ok"],rebound
    delta=a.fr_diff_template(changed,rebound["output_viewlet"])
    assert delta["logic_changed"] and any(d["category"]=="chart" for d in delta["changes"])


def test_schema_and_key_checks_on_empty_and_filtered_sets(root):
    # Empty result sets still carry column evidence. Do not erase a schema drift.
    old=dict(columns=["id","area","count"],rows=[],source="sql")
    new=dict(columns=["id","area"],rows=[],source="template")
    r=a.fr_compare_data(old,new,["id"])
    assert r["ok"] and not r["equal"] and r["left_only_columns"]==["count"]
    assert not a.fr_compare_data(old,new,["missing"])["ok"]
    assert not a.fr_compare_data([{"id":1,"area":"East"},{"id":2,"area":"West"}],
                                 [{"id":1,"area":"West"},{"id":2,"area":"West"}],
                                 ["id"],group_by=["area"],columns=["id"])["equal"]


def test_controls_and_partial_validation(root):
    bad=[dict(tool="fr_set_print_settings",args={"paper":"A5","dry_run":False})]
    assert not t.fr_apply_changeset("source.cpt",bad,"none.cpt")["ok"]
    p=t.fr_apply_changeset("source.cpt",commands(),"new.cpt")
    assert p["ok"]
    (root/"source.cpt").write_bytes((root/"source.cpt").read_bytes().replace(b"Original",b"New"))
    assert not t.fr_apply_changeset("source.cpt",commands(),"new.cpt",False,p["source_sha256"],p["plan_sha256"])["ok"]
    assert not (root/"new.cpt").exists()


def test_response_types_and_active_html_login(root,monkeypatch):
    monkeypatch.setenv("FR_BASE_URL","http://127.0.0.1/service")  # _fetch_report is mocked below
    def expired(*a,**kw):
        return 200,"http://127.0.0.1/service",b'<html><form><input type="password"></form></html>'
    monkeypatch.setattr(preview_client,"_fetch_report",expired)
    assert a.fr_validate_native("source.cpt",preview=True)["preview"]=="requires_login"
    def incorrect(*a,**kw):
        return 200,"http://127.0.0.1/service",b'{"message":"service not ready"}'
    monkeypatch.setattr(preview_client,"_fetch_report",incorrect)
    assert a.fr_validate_native("source.cpt",preview=True)["preview"]=="service_error"


def test_changeset_rejects_cross_domain_drift_in_staged_result(root, monkeypatch):
    """Regardless of a prior stage's success flag, a print operation cannot change a cell."""
    raw=(root/"source.cpt").read_bytes()
    original=t._run
    def changed(cfg,step,src,dst):
        name=original(cfg,step,src,dst)
        dst.write_bytes(dst.read_bytes().replace(b"Original",b"Wrong"))
        return name
    monkeypatch.setattr(t,"_run",changed)
    steps=[dict(tool="fr_set_print_settings",args={"paper":"A4"})]
    result=t.fr_apply_changeset("source.cpt",steps,"unexpected.cpt")
    assert not result["ok"] and result["failed_index"]==0 and not (root/"unexpected.cpt").exists()
    assert (root/"source.cpt").read_bytes()==raw
