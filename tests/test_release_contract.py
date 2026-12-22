"""Release gates exercise the registered FastMCP tools, not just the helper functions."""
import asyncio
from hashlib import sha256
import json

import pytest
from fastmcp import Client

from finereport_mcp import __version__, server, storage

SEED = (b'<WorkBook xmlVersion="20211223"><TableDataMap/><Report name="main" '
        b'class="com.fr.report.worksheet.WorkSheet"><CellElementList>'
        b'<C c="0" r="0"><O>Title</O></C><C c="1" r="0"><O t="Formula">=3</O></C>'
        b'</CellElementList></Report></WorkBook>')


@pytest.fixture
def base(tmp_path, monkeypatch):
    root = tmp_path / "目录 with spaces" / "a" / "b" / "c"
    root.mkdir(parents=True)
    for key, value in dict(FR_MCP_ENV_FILE=str(tmp_path / "unconfigured"),
                           FR_REPORTLETS_DIR=str(root), FR_BASE_URL="offline://no-preview",
                           FR_READONLY_DSN="", FR_HOME="").items():
        monkeypatch.setenv(key, value)
    (root / "源.cpt").write_bytes(SEED)
    return root


def request(name, **data):
    async def run():
        async with Client(server.mcp) as client:
            return await client.call_tool(name, data, raise_on_error=False)
    return asyncio.run(run())


def test_catalog_freeze(base):
    from finereport_mcp.api_contract import verify_catalog
    stats = asyncio.run(verify_catalog(server.mcp))
    assert stats["tools"] == 179 and stats["resources"] == 5
    assert stats["legacy"] == 49 and stats["unchanged_from_018"] == 136
    assert stats["stable"] + stats["experimental"] == 179
    assert not stats["platform_write"]
    from finereport_mcp.api_contract import CONTRACT, output_for
    for name, spec in CONTRACT["tools"].items():
        properties = output_for(name)["properties"]
        assert "schema_version" in properties and len(properties) >= 2
        assert set(spec["output_fields"]) <= properties.keys()
    for tool in asyncio.run(server.mcp.list_tools()):
        if "output_viewlet" in tool.parameters.get("properties", {}):
            assert "change_set" in tool.output_schema["properties"], tool.name
    clone = output_for("fr_clone_template")["properties"]
    assert {"source", "target", "target_viewlet", "bytes_written", "change_set"} <= clone.keys()
    assert "change_set" not in output_for("fr_env_status")["properties"]
    assert __version__ == CONTRACT["version"] == "1.1.0"


def test_stdio_contract_retains_legacy_fields(base):
    r = request("fr_clone_template", source_viewlet="源.cpt", target_viewlet="另 存.cpt")
    assert not r.is_error
    payload = r.structured_content
    assert payload["schema_version"] == "1.0.0"
    assert payload["target_viewlet"] == "另 存.cpt"
    checked = payload["change_set"]
    assert checked["source_sha256"] == checked["baseline_sha256"] == sha256(SEED).hexdigest()
    assert checked["output_sha256"] == sha256((base / "另 存.cpt").read_bytes()).hexdigest()
    assert checked["changes"] == 0 and checked["published"] is True
    assert (base / "源.cpt").read_bytes() == SEED
    again = request("fr_clone_template", source_viewlet="源.cpt", target_viewlet="另 存.cpt")
    assert again.is_error and "P001" in str(again.content)
    assert not list(base.rglob(".fr-*"))


@pytest.mark.parametrize("field,value", [("dry_run", "false"), ("dry_run", 0),
                                         ("dry_run", "true"), ("dry_run", None)])
def test_strict_writes_do_not_coerce(base, field, value):
    r = request("fr_manage_pagination", viewlet="源.cpt", output_viewlet="bad.cpt",
                **{field:value})
    assert r.is_error and "V001" in str(r.content)
    assert not (base / "bad.cpt").exists()


def test_integer_controls_and_nested_identity(base):
    reply = request("fr_list_templates", limit=True)
    assert reply.is_error and "V001" in str(reply.content)
    reply = request("fr_list_templates", limit="5")
    assert reply.is_error
    ok = request("fr_list_templates", limit=1)
    assert ok.structured_content["count"] == 1 and ok.structured_content["schema_version"] == "1.0.0"


def test_change_during_final_staging(base, monkeypatch):
    original = storage.os.fsync
    def change(fd):
        original(fd)
        (base / "源.cpt").write_bytes(SEED.replace(b"Title", b"Concurrent change"))
    monkeypatch.setattr(storage.os, "fsync", change)
    r = request("fr_clone_template", source_viewlet="源.cpt", target_viewlet="bad.cpt")
    assert not r.is_error, r.content
    assert r.structured_content["code"] == "P002" and not r.structured_content["ok"]
    assert b"Concurrent change" in (base / "源.cpt").read_bytes()
    assert not (base / "bad.cpt").exists() and not list(base.rglob(".fr-*"))


def test_unrequested_formula_never_published(base, monkeypatch):
    from finereport_mcp import cell_io
    publish = cell_io.publish
    def unexpected(dst, data):
        assert b"=3" in data
        publish(dst, data.replace(b"=3", b"=4"))
    monkeypatch.setattr(cell_io, "publish", unexpected)
    r = request("fr_set_cell_style", viewlet="源.cpt", coord="A1", style={"bold":True},
                output_viewlet="bad.cpt")
    assert not r.is_error, r.content
    assert r.structured_content["code"] == "D002"
    assert not (base / "bad.cpt").exists() and (base / "源.cpt").read_bytes() == SEED


def test_stale_pin_is_not_a_success(base):
    r = request("fr_manage_pagination", viewlet="源.cpt", ranges={"header_rows":[1,2]},
                expected_source_sha256="a"*64, output_viewlet="bad.cpt")
    assert not r.is_error and r.structured_content["code"] == "P002"
    assert not (base / "bad.cpt").exists()


def test_sanitized_errors_never_echo_injected_configuration(base, monkeypatch, caplog):
    secrets = ["synthetic-74491", "synthetic-38173", "synthetic-24412", "synthetic-59842"]
    monkeypatch.setenv("FR_PASSWORD", secrets[0])
    monkeypatch.setenv("FR_READONLY_DSN", "db://tester:" + secrets[1] + "@local/private")
    def failure(*args, **kwargs):
        raise RuntimeError(f"{secrets[0]} db://tester:{secrets[1]}@local/private "
                           f"Cookie: {secrets[2]}; Authorization: Bearer {secrets[3]}")
    monkeypatch.setattr(server, "preview_check", failure)
    r = request("fr_preview_check", viewlet="源.cpt", cookie=secrets[2])
    assert r.is_error
    assert not any(secret in str(r.content) + caplog.text for secret in secrets)


def test_sanitized_return_diagnostics(base, monkeypatch):
    def fail(*args, **kwargs):
        return dict(ok=False, error="Cookie: test-123456; token=test-556677",
                    details=[{"exception":"db://a:test-998800@host/table"}])
    monkeypatch.setattr(server, "preview_check", fail)
    r = request("fr_preview_check", viewlet="源.cpt")
    assert not r.is_error and r.structured_content["ok"] is False
    reply = json.dumps(r.structured_content)
    for secret in ("test-123456", "test-556677", "test-998800"):
        assert secret not in reply


def test_parser_limits_and_timeout_before_publication(base, monkeypatch):
    from finereport_mcp import publication
    with monkeypatch.context() as patch:
        patch.setattr(storage, "MAX_XML", 32)
        with pytest.raises(ValueError):
            storage.parse_xml(SEED)
    monkeypatch.setattr(publication, "DEADLINE_SECONDS", -1)
    r = request("fr_clone_template", source_viewlet="源.cpt", target_viewlet="bad.cpt")
    assert not r.is_error and r.structured_content["code"] == "P003"
    assert not (base / "bad.cpt").exists()


def test_malformed_metadata_is_rejected():
    with pytest.raises(ValueError):
        storage.parse_xml('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE WorkBook><WorkBook/>'.encode("utf-16"))
    for invalid in ('{"a":1,"a":2}', '[NaN]', '[Infinity]'):
        with pytest.raises(ValueError):
            storage.bounded_json(invalid)


def test_cancelled_worker_skips_commit(base):
    from contextvars import copy_context
    from finereport_mcp.publication import request_budget, ChangeSet, Blocked
    with request_budget():
        copied = copy_context()
    def worker():
        with ChangeSet("fr_clone_template", {"source_viewlet":"源.cpt","target_viewlet":"out.cpt"}):
            storage.publish(base / "out.cpt", SEED)
    with pytest.raises(Blocked) as raised:
        copied.run(worker)
    assert raised.value.code == "P003"
    assert not (base / "out.cpt").exists() and not list(base.rglob(".fr-*"))


def test_jdbc_diagnostics_and_legacy_reader():
    from finereport_mcp.config import _sanitize_jdbc_url
    from finereport_mcp.xml_engine import check_hygiene
    for uri in ("jdbc:example://name:private@host/path?token=private", "jdbc:oracle:thin:name/private@server"):
        assert "private" not in _sanitize_jdbc_url(uri)
    assert not check_hygiene(b"<!DOCTYPE WorkBook><WorkBook/>")["xml_valid"]


def test_preview_response_bounded_and_external_auth_not_accepted_as_filter():
    from io import BytesIO
    from finereport_mcp.preview_client import _limited_read, _parameters
    assert _limited_read(BytesIO(b"a" * 5), 5) == b"a" * 5
    with pytest.raises(ValueError):
        _limited_read(BytesIO(b"a" * 6), 5)
    for field in ("accessToken", "access_token", "Cookie", "Authorization", "password", "DSN"):
        with pytest.raises(ValueError):
            _parameters({field:"private"})


def test_offline_mode_never_logs_in_or_fetches(base, monkeypatch):
    from finereport_mcp import preview_client
    monkeypatch.setenv("FR_USERNAME", "synthetic")
    monkeypatch.setenv("FR_PASSWORD", "unused")

    def unexpected(*args, **kwargs):
        pytest.fail("offline mode must not call a transport or attempt login")

    monkeypatch.setattr(preview_client, "_login_token", unexpected)
    monkeypatch.setattr(preview_client, "_fetch_report", unexpected)
    for run in (preview_client.preview_check, preview_client.preview_screenshot):
        r = run("源.cpt")
        assert not r["ok"] and r["preview"] == "not_verified"
