"""FVS event editing tests: private temporary reportlets, no preview login."""
import pytest
from finereport_mcp import fvs_tools as f, interactions as api
from finereport_mcp.datasets import fr_create_dataset
from finereport_mcp.fvs import Board
from finereport_mcp.fvs_graph import Index
from finereport_mcp.storage import parse_xml, dump_xml


def good(r):
    assert r["ok"], r
    return r["output_viewlet"]


@pytest.fixture
def doc(tmp_path, monkeypatch):
    monkeypatch.setenv("FR_REPORTLETS_DIR", str(tmp_path))
    monkeypatch.setenv("FR_MCP_ENV_FILE", str(tmp_path/"empty"))
    monkeypatch.setenv("FR_BASE_URL", "offline://no-preview")
    x=good(f.fr_create_blank_fvs("first.fvs"))
    x=good(fr_create_dataset(x,"sales","embedded",dict(columns=["area",{"name":"amount","type":"int"}],
                                                       rows=[["A",3],["B",5]])))
    x=good(f.fr_add_fvs_widget(x,"chart","地区",dict(data=dict(dataset="sales",category="area",values=["amount"]))))
    x=good(f.fr_add_fvs_widget(x,"table","明细",dict(rows=[["Area","Amount"],["A",2]])))
    return good(f.fr_manage_fvs_pages(x,"add",name="第二页"))


def test_table_link_and_ordinary_changes(doc,tmp_path):
    initial=(tmp_path/doc).read_bytes()
    table=dict(dataset="sales",columns=[{"field":"area","title":"地区"},{"field":"amount","visible":False}],
               style={"font_size":12,"bold":True,"color":"#112233"},pagination=True)
    x=good(api.fr_edit_fvs_table(doc,"明细",**table))
    assert initial==(tmp_path/doc).read_bytes()
    s=api.fr_edit_fvs_table(x,"明细")["table"]
    assert s["pagination"] and s["dataset"]=="sales" and s["columns"][1]["visible"] is False
    x=good(api.fr_set_fvs_linkage(x,"地区","明细",{"area":"region"},filters={"area":"region"}))
    x=good(api.fr_set_fvs_pagination(x,True,9))
    x=good(api.fr_set_fvs_refresh(x,True,12))
    x=good(api.fr_set_fvs_refresh(x,True,13,widget="地区"))
    x=good(api.fr_manage_fvs_events(x,"地区","add",actions=[dict(type="jump",page="第二页")]))
    x=good(f.fr_set_fvs_layout(x,"地区",dict(x=30)))
    r=api.fr_inspect_fvs_events(x)
    assert r["refresh"]["interval"]["value"]==12 and r["pagination"]["autoplaySpeed"]==9
    assert r["counts"]["widgetLink"]==r["counts"]["jumpStory"]==1
    b=Board(tmp_path/x)
    assert b.pages[0]["widgets"][0]["refresh"]["interval"]==13
    ec=parse_xml(b.read(next(n for n in b.names if n.endswith(".ec"))))
    assert len(ec.findall(".//Condition//Parameter/Attributes[@name='region']"))==2 and len(ec.findall(".//O[@t='DSColumn']"))==2
    assert not f.fr_delete_fvs_widget(x,"明细")["ok"]
    assert not f.fr_manage_fvs_pages(x,"delete","第二页")["ok"]
    assert api.fr_validate_fvs_interactions(x)["preview"]=="not_verified"
    assert api.fr_validate_fvs_interactions(x)["ok"]


def test_action_order_hide_link_and_references(doc,tmp_path):
    actions=[dict(type="hide",widget="明细"),dict(type="show",widget="明细"),
             dict(type="popup",url="https://example.org/report",width=640,height=500),
             dict(type="url",url="https://example.org/help")]
    x=good(api.fr_manage_fvs_events(doc,"地区","add",actions=actions))
    assert not f.fr_delete_fvs_widget(x,"明细")["ok"]
    entry=api.fr_inspect_fvs_events(x,widget="地区")["events"][0]
    ids=[v["id"] for v in entry["actions"]]
    y=good(api.fr_manage_fvs_events(x,"地区","reorder",event_id=entry["id"],order=ids[::-1]))
    assert [a["id"] for a in api.fr_inspect_fvs_events(y)["events"][0]["actions"]]==ids[::-1]
    z=good(api.fr_manage_fvs_events(y,"地区","delete",event_id=entry["id"]))
    good(f.fr_delete_fvs_widget(z,"明细"))
    assert not api.fr_manage_fvs_events(x,"地区","reorder",event_id=entry["id"],order=ids[:1])["ok"]


@pytest.mark.parametrize("a",[{"type":"new_action"},{"type":"jump","page":"unknown"},
    {"type":"show","widget":"unknown"},{"type":"url","url":"invalid"},
    {"type":"url","url":"https://example.org","raw":{}},{"type":"link","mapping":{},"widget":"明细"}])
def test_refuse_unverified_actions(doc,tmp_path,a):
    r=api.fr_manage_fvs_events(doc,"地区","add",actions=[a],output_viewlet="bad.fvs")
    assert not r["ok"] and not (tmp_path/"bad.fvs").exists()


def test_legacy_unknown_ec_and_no_clobber(doc,tmp_path):
    b=Board(tmp_path/doc)
    source,target=b.pages[0]["widgets"]
    source["triggers"]=[dict(value="old")]
    source["actions"]=[dict(id="a",type="custom",trigger="old",payload=dict(value=1))]
    name=Index(b).configs[target["id"]]
    ec=parse_xml(b.read(name))
    ec.find(".//C").set("targetWidgetId",source["id"])
    b.changed[name]=dump_xml(ec)
    (tmp_path/"old.fvs").write_bytes(b.encode())
    assert not f.fr_delete_fvs_widget("old.fvs","地区")["ok"]
    r=api.fr_inspect_fvs_events("old.fvs")
    assert r["warnings"] and r["tables"] and r["counts"]["custom"]==1
    updated=good(api.fr_set_fvs_refresh("old.fvs",True,10))
    assert Board(tmp_path/updated).pages[0]["widgets"][0]["actions"]==source["actions"]
    assert not api.fr_set_fvs_refresh("old.fvs",True,10,output_viewlet=updated)["ok"]
    assert not api.fr_set_fvs_refresh("old.fvs",True,10,expected_source_sha256="0"*64)["ok"]


def test_bad_projection_and_dry_run(doc,tmp_path):
    assert not api.fr_edit_fvs_table(doc,"明细",dataset="sales",columns=[dict(field="missing")])["ok"]
    assert not api.fr_set_fvs_linkage(doc,"地区","明细",{"ghost":"area"})["ok"]
    r=api.fr_set_fvs_refresh(doc,True,9,dry_run=True,output_viewlet="dry.fvs")
    assert r["ok"] and not (tmp_path/"dry.fvs").exists()


def test_dangling_target_inspect_only(doc,tmp_path):
    b=Board(tmp_path/doc)
    b.pages[0]["widgets"][0]["actions"]=[dict(type="widgetLink",widgets=["missing"])]
    (tmp_path/"broken.fvs").write_bytes(b.encode())
    r=api.fr_inspect_fvs_events("broken.fvs")
    assert not r["references_valid"] and r["broken_references"][0]["target"]=="missing"
    assert not api.fr_validate_fvs_interactions("broken.fvs")["ok"]
    assert not api.fr_set_fvs_refresh("broken.fvs",True,10)["ok"]


def test_fvs_projection_style_and_chart_evidence(doc,tmp_path):
    from finereport_mcp import acceptance as a
    x=good(api.fr_edit_fvs_table(doc,"明细",style=dict(font_size=15,bold=True)))
    r=a.fr_diff_template(doc,x)
    assert r["ok"] and r["changes"] and not r["logic_changed"],r
    evidence=a.fr_validate_chart(doc,widget="地区")
    assert evidence["ok"] and evidence["checks"][0]["row_count"]==2,evidence
    empty=a.fr_validate_chart(doc,results={"sales":[]},widget="地区")
    assert empty["status"]=="empty_chart"


def test_legacy_api_and_live_columns_cannot_break_existing_links(doc,tmp_path):
    from finereport_mcp.fvs import edit_fvs
    x=good(api.fr_set_fvs_linkage(doc,"地区","明细",{"area":"region"}))
    with pytest.raises(ValueError):
        edit_fvs(tmp_path/x,tmp_path/"legacy.fvs",[dict(op="bind_chart",widget="地区",category="amount")])
    assert not (tmp_path/"legacy.fvs").exists()
    regular=edit_fvs(tmp_path/x,tmp_path/"layout.fvs",[dict(op="set_page",name="new")])
    assert regular["ok"] and api.fr_inspect_fvs_events("layout.fvs")["counts"]["widgetLink"]==1
    x=good(api.fr_edit_fvs_table(doc,"明细",dataset="sales",columns=[dict(field="area"),dict(field="amount")]))
    x=good(api.fr_set_fvs_linkage(x,"明细","地区",{"area":"region"}))
    result=api.fr_edit_fvs_table(x,"明细",dataset="sales",columns=[dict(field="amount"),dict(field="amount")],
                                 output_viewlet="invalid.fvs")
    assert not result["ok"] and not (tmp_path/"invalid.fvs").exists()


def test_widget_reference_cannot_identify_a_page(doc,tmp_path):
    from finereport_mcp.fvs import edit_fvs
    b=Board(tmp_path/doc)
    b.pages[0]["widgets"][0]["actions"]=[dict(type="widgetLink",widgets=[b.pages[0]["id"]])]
    (tmp_path/"ambiguous.fvs").write_bytes(b.encode())
    assert not api.fr_inspect_fvs_events("ambiguous.fvs")["references_valid"]
    with pytest.raises(ValueError):
        edit_fvs(tmp_path/"ambiguous.fvs",tmp_path/"out.fvs",[dict(op="set_page",name="new")])
    assert not (tmp_path/"out.fvs").exists()