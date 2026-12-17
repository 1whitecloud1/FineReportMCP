"""Read-only protocol fixtures, no real accounts, API, platform or business data."""
import json
from hashlib import sha256
from urllib.parse import parse_qs,urlsplit
import pytest
from finereport_mcp import online_tools as o,read_transport,chart_tools,param_tools
from finereport_mcp.storage import parse_xml


@pytest.fixture
def disabled(tmp_path,monkeypatch):
    monkeypatch.setenv("FR_REPORTLETS_DIR",str(tmp_path))
    monkeypatch.setenv("FR_HOME",str(tmp_path))
    monkeypatch.setenv("FR_MCP_ENV_FILE",str(tmp_path/"empty"))
    for key in ("FR_ONLINE_MANIFEST","FR_ONLINE_MANIFEST_SHA256","FR_ONLINE_TOKEN"):
        monkeypatch.delenv(key,raising=False)
    return tmp_path


def test_no_implicit_service_or_local_fallback(disabled,monkeypatch):
    monkeypatch.setattr(read_transport,"request_bytes",lambda *a:pytest.fail("no call expected"))
    for r in (o.fr_list_online_templates(),o.fr_list_online_datasets(),o.fr_check_online_connection(),
              o.fr_get_online_dataset_data("server:sales",["area"])):
        assert not r["ok"] and r["status"]=="not_verified" and r["code"]=="unsupported"
        assert "rows" not in r and "items" not in r


@pytest.fixture
def config(disabled,monkeypatch):
    inventory={"profile":"fr-readonly-v1","plugin_version":"test-contract-1","confirmed_read_only":True,
               "auth":"bearer","base_url":"https://fixture.invalid/approved",
               "operations":{k:{"method":"GET","path":"/"+k} for k in
                         ["templates","template_params","datasets","dataset_columns","run_template","dataset_data","connections"]},
               "mask_fields":["name"]}
    raw=json.dumps(inventory).encode()
    p=disabled/"profile.json"
    p.write_bytes(raw)
    monkeypatch.setenv("FR_ONLINE_MANIFEST",str(p))
    monkeypatch.setenv("FR_ONLINE_MANIFEST_SHA256",sha256(raw).hexdigest())
    monkeypatch.setenv("FR_ONLINE_TOKEN","demo-reviewer")
    calls=[]
    def fake(base,path,headers,timeout,limit):
        assert base==inventory["base_url"] and timeout<=20 and limit<=2*1024*1024
        assert "demo-" not in path and path.startswith("/approved/")
        op=urlsplit(path).path.rsplit("/",1)[1]
        args=parse_qs(urlsplit(path).query)
        assert 1<=int(args["limit"][0])<=200 and 0<=int(args["offset"][0])
        calls.append((op,args))
        analyst=headers["Authorization"]=="Bearer demo-analyst"
        permission=dict(directory=True,template=True,file=True,dataset=True,connection=True,fields=True)
        if args.get("id")==["private"] and not analyst:
            return 403,"application/json",b'{"denied":"dataset"}'
        if op=="templates":
            items=[dict(id="sales",name="Sales",directory="public",permissions=permission),
                   dict(id="private",name="Private",directory="internal",permissions=dict(permission,directory=analyst))]
        elif op=="datasets":
            items=[dict(id="sales",name="ServerSales",permissions=permission)]
        elif op=="connections":
            items=[dict(id="c1",name="Service",permissions=permission,password="no-leak")]
        elif op in ("dataset_columns","template_params"):
            items=[dict(name="area",type="string",allowed=True),dict(name="amount",type="int",allowed=True),
                   dict(name="name",type="string",allowed=True),dict(name="private",type="int",allowed=analyst),
                   dict(name="access_token",type="string",allowed=True)]
        else:
            items=[dict(area="East",amount=12,name="customer",private=44,password="no-leak",access_token="no-leak")]
        payload=dict(items=items,permissions=permission,dataset_name="ServerSales",has_more=False)
        if args.get("id")==["no-file"]:
            payload["permissions"]=dict(permission,file=False)
        if args.get("id")==["no-template"]:
            payload["permissions"]=dict(permission,template=False)
        if args.get("id")==["no-field"]:
            payload["permissions"]=dict(permission,fields=False)
        if op in ("run_template","dataset_data"):
            payload["allowed_fields"]=["area","amount","name"]+(["private"] if analyst else [])
        return 200,"application/json",json.dumps(payload).encode()
    monkeypatch.setattr(read_transport,"request_bytes",fake)
    return disabled,calls


def test_roles_and_no_leak(config,monkeypatch):
    root,calls=config
    r=o.fr_list_online_templates()
    assert r["ok"] and [a["id"] for a in r["items"]]==["online:sales"] and "internal" not in repr(r)
    assert o.fr_list_online_datasets()["items"][0]["id"]=="server:sales"
    assert o.fr_get_online_template_params("online:no-file")["code"]=="file_forbidden"
    assert o.fr_get_online_template_params("online:no-template")["code"]=="template_forbidden"
    assert o.fr_get_online_dataset_columns("server:private")["code"]=="dataset_forbidden"
    assert o.fr_get_online_dataset_data("server:sales",["private"])["code"]=="field_forbidden"
    assert o.fr_get_online_dataset_data("server:no-field",["area"])["code"]=="field_forbidden"
    result=o.fr_get_online_dataset_data("server:sales",["area","name"],limit=1,offset=2)
    assert result["rows"]==[dict(area="East",name="***")]
    assert "no-leak" not in repr(result) and "demo-" not in repr(calls) and "customer" not in repr(result)
    assert o.fr_run_online_template("online:sales",["area"],params={"area":"East"})["rows"]==[dict(area="East")]
    assert "no-leak" not in repr(o.fr_check_online_connection())
    monkeypatch.setenv("FR_ONLINE_TOKEN","demo-analyst")
    assert len(o.fr_list_online_templates()["items"])==2
    assert o.fr_get_online_dataset_data("server:sales",["private"])["rows"]==[dict(private=44)]


def test_limits_transport_and_manifest_pin(config,monkeypatch):
    root,calls=config
    for request in (dict(fields=[]),dict(fields=["password"]),dict(fields=["name"],limit=201),
                    dict(fields=["name"],timeout_sec=99),dict(fields=["name"],offset=-1)):
        assert not o.fr_get_online_dataset_data("server:sales",**request)["ok"]
    assert not o.fr_get_online_dataset_columns("sales")["ok"]
    assert not calls
    def timeout(*args):
        raise TimeoutError("demo-reviewer")
    monkeypatch.setattr(read_transport,"request_bytes",timeout)
    r=o.fr_list_online_datasets()
    assert r["code"]=="timeout" and "demo-reviewer" not in repr(r)
    (root/"profile.json").write_bytes(b"{}")
    assert o.fr_list_online_datasets()["status"]=="not_verified"


def test_bind_explicit_server_fields_to_new_local_copy(config):
    root,_=config
    (root/"c.cpt").write_bytes(b'<WorkBook><Report name="Sheet"><CellElementList/></Report></WorkBook>')
    r=o.fr_get_online_dataset_columns("server:sales")
    assert r["ok"] and {i["name"] for i in r["items"]}=={"area","amount","name"}
    data=dict(server_dataset="server:sales",category="area",values=["amount"])
    created=chart_tools.fr_create_chart("c.cpt","A1","column",data)
    assert created["ok"],created
    path=created["output_viewlet"]
    assert "ServerSales" in (root/path).read_text(encoding="utf8")
    widget=param_tools.fr_add_param_widget(path,"region","combo")
    assert widget["ok"],widget
    result=param_tools.fr_set_param_dictionary(widget["output_viewlet"],"region",
                       dict(server_dataset="server:sales",key="area",value="area"))
    assert result["ok"],result
    doc=parse_xml((root/result["output_viewlet"]).read_bytes())
    assert doc.findtext(".//TableDataDictAttr/TableData/Name")=="ServerSales"
    assert not doc.findall(".//TableDataMap/TableData")
    bad=chart_tools.fr_create_chart("c.cpt","A1","column",dict(data,values=["private"]))
    assert not bad["ok"]
    (root/"same.cpt").write_bytes(b'<WorkBook><TableDataMap><TableData name="ServerSales"/></TableDataMap>'
                                    b'<Report name="Sheet"><CellElementList/></Report></WorkBook>')
    assert not chart_tools.fr_create_chart("same.cpt","A1","column",data)["ok"]


def test_no_approval_no_call_and_no_implicit_resource(config,monkeypatch):
    """The endpoint, HTTP verb, grants and advertised profile are not caller arguments."""
    root,calls=config
    path=root/"profile.json"
    original=json.loads(path.read_bytes())
    def install(obj):
        raw=json.dumps(obj).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("FR_ONLINE_MANIFEST_SHA256",sha256(raw).hexdigest())
    for profile in (dict(original,confirmed_read_only=False),dict(original,auth="unknown"),
                    dict(original,operations={}),dict(original,base_url="http://fixture.invalid"),
                    dict(original,operations={"templates":dict(method="POST",path="/templates")})):
        install(profile)
        assert o.fr_list_online_templates()["code"]=="unsupported"
    install(original)
    monkeypatch.delenv("FR_ONLINE_TOKEN")
    assert o.fr_list_online_templates()["requires_login"] and calls==[]


def test_too_many_rows_or_missing_grants_rejected(config,monkeypatch):
    root,calls=config
    def deliver(obj):
        monkeypatch.setattr(read_transport,"request_bytes",lambda *a:(200,"application/json",json.dumps(obj).encode()))
    row={"area":"never-return"}
    permit=dict(dataset=True,fields=True)
    for response in [
        dict(permissions=permit,items=[row,row],allowed_fields=["area"],has_more=False),
        dict(permissions=permit,items=[row],allowed_fields=[],has_more=False),
        dict(permissions={},items=[row],allowed_fields=["area"],has_more=False),
        dict(permissions=permit,items=[row],allowed_fields=["area"]),
        dict(permissions=permit,items=[{"area":"demo-reviewer"}],allowed_fields=["area"],has_more=False),
    ]:
        deliver(response)
        r=o.fr_get_online_dataset_data("server:sales",["area"],limit=1)
        assert not r["ok"] and "rows" not in r and "never-return" not in repr(r) and "demo-reviewer" not in repr(r)


def test_interleaved_server_schema_does_not_become_local_authority(config):
    root,calls=config
    (root/"source.cpt").write_bytes(b'<WorkBook><Report name="Data"><CellElementList/></Report></WorkBook>')
    data=dict(server_dataset="server:sales",category="area",values=["amount"])
    assert chart_tools.fr_create_chart("source.cpt","A1","column",data)["ok"]
    assert not chart_tools.fr_create_chart("source.cpt","A1","column",
                                          dict(dataset="ServerSales",category="area",values=["amount"]))["ok"]
    from finereport_mcp import transactions
    steps=[dict(tool="fr_create_chart",args=dict(coord="A1",chart_type="column",data=data))]
    assert not transactions.fr_apply_changeset("source.cpt",steps,"final.cpt")["ok"]
    assert len(calls)==1 and not (root/"final.cpt").exists()