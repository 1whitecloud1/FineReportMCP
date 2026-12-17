"""Approved, GET-only fixture protocol and zero-network local change preparation."""
from hashlib import sha256
import json
from urllib.parse import urlsplit, parse_qs

import pytest

from finereport_mcp import read_transport
from finereport_mcp.fvs_io import blank


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FR_MCP_ENV_FILE", str(tmp_path / "unused"))
    monkeypatch.setenv("FR_HOME", str(tmp_path))
    monkeypatch.setenv("FR_REPORTLETS_DIR", str(tmp_path))
    for name in ("FR_ONLINE_MANIFEST", "FR_ONLINE_MANIFEST_SHA256", "FR_ONLINE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(read_transport, "request_bytes", lambda *a: pytest.fail("no transport allowed"))
    return tmp_path


def test_no_endpoints_and_no_write_registration(home):
    from finereport_mcp import publishing as p
    for result in (p.fr_list_platform_folders(), p.fr_get_template_mount("online:x"),
                   p.fr_list_permissions("online:x"), p.fr_list_schedules(),
                   p.fr_get_schedule_run("run:id"), p.fr_get_template_versions("online:x"),
                   p.fr_diff_template_versions("online:x", "v1", "v2")):
        assert result["status"] == "not_verified"
        assert result["code"] == "unsupported" and not result["ok"]
    assert not ({"fr_apply_publish", "fr_apply_mount", "fr_apply_schedule", "fr_restore_template_version"}
                & {tool.__name__ for tool in p.TOOLS})


def test_manifests_cpt_fvs_and_identical_intent_replay(home):
    from finereport_mcp import publishing as p
    src = home / "业务 报表.cpt"
    src.write_bytes(b'<WorkBook><TableDataMap><TableData name="sales" class="com.fr.data.impl.DBTableData">'
                    b'<Query>SELECT region FROM sales WHERE region IS NOT NULL</Query>'
                    b'</TableData></TableDataMap><Report name="Main"><CellElementList/></Report>'
                    b'<ReportParameterAttr><Parameter><Attributes name="p"/><O>hidden-default</O>'
                    b'</Parameter></ReportParameterAttr></WorkBook>')
    (home / "view.fvs").write_bytes(blank("Demo", 800, 600, "P1").raw)
    before = {f.name: f.read_bytes() for f in home.iterdir()}
    args = dict(request_id="job101", idempotency_key="intent101")
    result = p.fr_prepare_publish(src.name, "online:demo", **args)
    assert result["ok"] and not result["write_enabled"] and result["status"] == "not_verified", result
    assert result["operation"] == "publish" and result["platform_changed"] is False
    obj = result["manifest"]["templates"][0]
    assert obj["sha256"] == sha256(before[src.name]).hexdigest()
    assert obj["datasets"][0]["name"] == "sales" and obj["parameters"] == ["p"]
    assert "SELECT" not in repr(result) and "hidden-default" not in repr(result)
    retry = p.fr_prepare_publish(src.name, "online:demo", **args)
    assert retry["plan_sha256"] == result["plan_sha256"] and retry["replayed"]
    assert p.fr_prepare_publish(src.name, "online:other", **args)["code"] == "idempotency_conflict"
    r = p.fr_prepare_publish("view.fvs", "online:view", "job102", "intent102")
    assert r["ok"] and {x["name"] for x in r["manifest"]["resources"]} >= {"store.json", "editor.tpl"}
    assert {f.name: f.read_bytes() for f in home.iterdir()} == before


def test_separate_operations_no_external_actions(home):
    from finereport_mcp import publishing as p
    mount = p.fr_prepare_mount("online:demo", "folder:dir", "mount1", "key1")
    schedule = p.fr_prepare_schedule("online:demo", "day", "daily", "08:30", "sch1", "key2")
    assert mount["ok"] and mount["operation"] == "mount"
    assert schedule["ok"] and schedule["operation"] == "schedule"
    assert not mount["write_enabled"] and not schedule["platform_changed"]
    assert not p.fr_prepare_schedule("online:x", "S", "mail", "08:30", "sch2", "key3")["ok"]
    assert not p.fr_prepare_schedule("online:x", "S", "daily", "24:00", "sch2", "key3")["ok"]
    assert not p.fr_prepare_mount("online:x", "../secret", "x", "id")["ok"]
    assert not p.fr_prepare_publish("missing.cpt", "online:x", "x", "id")["ok"]
    assert not list(home.iterdir())


def test_package_follows_nested_subreports_and_never_follows_missing_or_cycles(home):
    from finereport_mcp import publishing as p

    def template(name, child=None):
        obj = (f'<C c="0" r="0"><O t="SubReport"><packee class="com.fr.main.impl.LinkWorkBookTemplate">'
               f'<Path>{child}</Path></packee></O></C>') if child else ""
        (home / name).write_text(f'<WorkBook><Report name="A"><CellElementList>{obj}'
                                 '</CellElementList></Report></WorkBook>', encoding="utf-8")

    template("primary.cpt", "second.cpt")
    template("second.cpt", "third.cpt")
    assert not p.fr_prepare_publish("primary.cpt", "online:x", "r10", "k10")["ok"]
    template("third.cpt", "primary.cpt")
    assert not p.fr_prepare_publish("primary.cpt", "online:x", "r11", "k11")["ok"]
    template("third.cpt")
    result = p.fr_prepare_publish("primary.cpt", "online:x", "r12", "k12")
    assert result["ok"], result
    assert {t["viewlet"] for t in result["manifest"]["templates"]} == {"primary.cpt", "second.cpt", "third.cpt"}


@pytest.fixture
def approved(home, monkeypatch):
    operations = ("platform_info", "platform_folders", "template_mount", "permissions",
                  "schedules", "schedule_run", "template_versions")
    cfg = dict(profile="fr-readonly-v1", plugin_version="fixture-1", auth="bearer", confirmed_read_only=True,
               base_url="https://fixture.invalid",
               operations={op: {"method": "GET", "path": "/" + op} for op in operations})
    body = json.dumps(cfg).encode()
    path = home / "manifest.json"
    path.write_bytes(body)
    monkeypatch.setenv("FR_ONLINE_MANIFEST", str(path))
    monkeypatch.setenv("FR_ONLINE_MANIFEST_SHA256", sha256(body).hexdigest())
    monkeypatch.setenv("FR_ONLINE_TOKEN", "demo-private")
    grant = dict(directory=True, template=True, file=True, schedule=True, permission=True, version=True)
    state = dict(platform_version="11.5", plugin_version="fixture-1", subject_id="operator",
                 operations=list(operations))
    calls = []

    def fake(base, path, headers, timeout, limit):
        assert headers["Authorization"] == "Bearer demo-private"
        target = urlsplit(path)
        op = target.path[1:]
        calls.append((op, parse_qs(target.query)))
        if op == "platform_info":
            response = state
        else:
            rows = {
                "platform_folders": [dict(id="a", name="Public"), dict(id="hidden", name="Hidden", permissions={})],
                "template_mount": [dict(id="a", name="Public")],
                "permissions": [dict(subject="operator", action="read", granted=True)],
                "schedules": [dict(id="s1", name="Daily", enabled=True)],
                "schedule_run": [dict(id="r1", task_id="s1", state="failed", reason="input_missing",
                                      attachments=[dict(name="export.pdf", size=100, url="hidden")])],
                "template_versions": [dict(id="v1", sha256="a" * 64, sections={"datasets": "f" * 64}),
                                      dict(id="v2", sha256="b" * 64, sections={"datasets": "e" * 64})],
            }[op]
            for row in rows:
                row.setdefault("permissions", grant)
                row.update(password="never-echo", token="never-echo")
            response = dict(permissions=grant, items=rows, has_more=False, subject_id="operator")
        return 200, "application/json", json.dumps(response).encode()

    monkeypatch.setattr(read_transport, "request_bytes", fake)
    return state, calls, grant


def test_scoped_get_only_platform_results_and_hash_diff(approved):
    from finereport_mcp import publishing as p
    state, calls, grant = approved
    r = p.fr_list_platform_folders()
    assert r["ok"] and [x["id"] for x in r["items"]] == ["folder:a"] and "hidden" not in repr(r)
    assert p.fr_get_template_mount("online:t")["items"][0]["id"] == "folder:a"
    assert p.fr_list_permissions("online:t")["items"][0]["granted"] is True
    assert p.fr_list_schedules()["items"][0]["id"] == "schedule:s1"
    run = p.fr_get_schedule_run("run:r1")
    assert run["items"][0]["reason"] == "input_missing"
    assert run["items"][0]["attachments"] == [dict(name="export.pdf", size=100)]
    assert "hidden" not in repr(run) and "never-echo" not in repr(run)
    assert len(p.fr_get_template_versions("online:t")["items"]) == 2
    result = p.fr_diff_template_versions("online:t", "v1", "v2")
    assert result["changed_sections"] == ["datasets"] and result["different"]
    assert p.fr_diff_template_versions("online:t", "v1", "missing")["code"] == "version_unavailable"
    assert all(name == "platform_info" for name, _ in calls[::2])
    assert all("demo-private" not in repr(args) for op, args in calls)
    grant["version"] = False
    assert not p.fr_get_template_versions("online:t")["ok"]


def test_version_capabilities_and_subject_checked_before_results(approved):
    from finereport_mcp import publishing as p
    state, calls, _ = approved
    state["plugin_version"] = "different"
    assert not p.fr_list_schedules()["ok"] and len(calls) == 1
    state.update(plugin_version="fixture-1", operations=["platform_info"])
    assert not p.fr_list_schedules()["ok"] and len(calls) == 2
    state.update(operations=["platform_info", "schedules"], subject_id="different")
    assert not p.fr_list_schedules()["ok"] and len(calls) == 4


def test_manifest_assets_are_checked_not_arbitrary_files(home, monkeypatch):
    from finereport_mcp import publishing

    doc = home / "assets.cpt"

    def prepare(name, key):
        doc.write_text(f'<WorkBook><Report name="A"><CellElementList/></Report>'
                       f'<ResourcePath>{name}</ResourcePath></WorkBook>', encoding="utf8")
        return publishing.fr_prepare_publish(doc.name, "online:local", key, key)

    asset = home / "asset.png"
    asset.write_bytes(b"fixture")
    local = prepare("asset.png", "asset-approved")
    assert local["ok"] and local["manifest"]["resources"][0]["sha256"] == sha256(b"fixture").hexdigest()
    blocked = [home / ".private.png", home / "settings.ini"]
    for p in blocked:
        p.write_bytes(b"never-hash")
    original = type(home).open

    def guarded(self, *args, **kwargs):
        assert self not in blocked, "unapproved resource was opened"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(home), "open", guarded)
    for candidate in blocked:
        result = prepare(candidate.name, "asset-refused")
        assert result["code"] == "unsupported_resource" and not result["ok"]
        assert sha256(b"never-hash").hexdigest() not in repr(result)
