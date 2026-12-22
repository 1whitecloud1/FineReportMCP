from pathlib import Path
import json
import sqlite3
from contextlib import closing

import pytest

from finereport_mcp import client_config, deployment, cli
from finereport_mcp.config import Settings, default_env_path

CODEX = """# unrelated
[mcp_servers.finereport]
command = 'source.exe'
args = ['legacy.py']
enabled = true

[mcp_servers.dbx]
command = 'dbx'
"""
DSH = """- insert:
    - id: mcp-finereport
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: finereport
        transport: stdio
        command: 'source.exe'
        args: ['legacy.py']
        env: {SETTING: 'preserve'}
- insert:
    - id: another
      name: 'unrelated'
"""


@pytest.mark.parametrize("client,sample", [("codex",CODEX),("dsh",DSH),("codex",""),("dsh","")])
def test_client_roundtrip(client,sample):
    original = b"\xef\xbb\xbf"+sample.replace("\n","\r\n").encode()
    exe = Path("测试 空格")/"finereport-mcp.exe"
    new = client_config.bind(client,original,exe)
    assert client_config.bind(client,new,exe)==new
    assert client_config.registration(client,new.decode("utf-8-sig"))["args"]==["serve"]
    more = b"\r\n# unrelated change\r\n"
    assert client_config.restore(client,new+more,original,new)==original+more
    with pytest.raises(ValueError):
        client_config.restore(client,new.replace(b"serve",b"other"),original,new)


def test_conflict_and_partial_write_restore(tmp_path):
    one, two = tmp_path/"1", tmp_path/"2"
    one.write_bytes(b"original")
    two.write_bytes(b"new user edit")
    with pytest.raises(ValueError):
        deployment.apply([(one,b"original",b"changed"),(two,b"earlier",b"new")])
    assert one.read_bytes()==b"original" and two.read_bytes()==b"new user edit"
    with pytest.raises(ValueError):
        client_config.bind("dsh",(DSH+DSH).encode(),one)


def test_migration_integrity_and_settings(tmp_path,monkeypatch):
    home = tmp_path/"home"
    source = tmp_path/"old"
    (source/"knowledge").mkdir(parents=True)
    (source/"imports").mkdir()
    (source/"imports/a.txt").write_text("123")
    (source/".env").write_bytes(b"FR_HOME=old\n")
    with closing(sqlite3.connect(source/"knowledge/index.sqlite3")) as db:
        db.executescript("CREATE TABLE articles(x); CREATE TABLE articles_fts(x);"
                         "INSERT INTO articles VALUES(1); INSERT INTO articles_fts VALUES(1);")
    info = deployment.initialize(home,source)
    assert info["index"]["indexed"] == 1
    assert deployment.inventory(source/"knowledge")==deployment.inventory(home/"knowledge")
    assert (home/"imports/a.txt").read_bytes()==b"123"
    monkeypatch.setenv("FR_MCP_HOME",str(home))
    for k in ("FR_HOME","FR_MCP_ENV_FILE","FR_EXCEL_DIR"):
        monkeypatch.delenv(k,raising=False)
    assert default_env_path()==home/"config/.env"
    default_env_path().write_text("FR_HOME=new")
    deployment.initialize(home,source)
    assert Settings.load().fr_home==Path("new") and Settings.load().excel_dir==home/"imports"
    assert (source/".env").read_bytes()==b"FR_HOME=old\n"


def test_install_upgrade_rollback_uninstall(tmp_path,monkeypatch):
    root = tmp_path/"home"
    (tmp_path/"launcher.exe").write_bytes(b"launcher")
    clients = {k: tmp_path/(k+".cfg") for k in ("codex","dsh")}
    for key, sample in (("codex",CODEX),("dsh",DSH)):
        clients[key].write_bytes(sample.encode())
    monkeypatch.setattr(client_config,"paths",lambda:clients)
    monkeypatch.setattr(deployment,"PACKAGE",tmp_path)
    monkeypatch.setattr(deployment,"probe",lambda exe,root:dict(version="1.1.0"))
    exe=tmp_path/"candidate.exe"
    exe.write_bytes(b"first")
    v1=deployment.install(root,exe,clients)
    assert deployment.active(root)==v1["active"]
    assert deployment.install(root,exe,clients)["active"]==v1["active"]
    exe.write_bytes(b"next")
    with pytest.raises(ValueError):
        deployment.install(root,exe,[],"0"*64)
    assert deployment.active(root)==v1["active"]
    v2=deployment.install(root,exe,[],deployment.digest(exe))
    assert v1["active"]!=v2["active"]
    assert deployment.revert(root)["active"]==v1["active"]
    assert b'serve' in clients["dsh"].read_bytes()
    assert not deployment.revert(root, True)["active"]
    assert clients["codex"].read_bytes()==CODEX.encode()
    assert clients["dsh"].read_bytes()==DSH.encode()
    assert (root/"config/.env").exists()


def test_cli_version(capsys):
    assert cli.main(["version"])==0
    info=json.loads(capsys.readouterr().out)
    assert info["version"]=="1.1.0" and info["schema_version"]=="1.0.0"
    assert info["tools"]==179 and info["resources"]==5 and len(info["build"])==16


def test_staged_runtime_and_changed_dependency(monkeypatch, tmp_path):
    root = tmp_path/"user"
    monkeypatch.setenv("FR_MCP_HOME", str(root))
    payload = tmp_path/"payload"
    payload.mkdir()
    (payload/deployment.HOST).write_bytes(b"host")
    (payload/"runtime.dll").write_bytes(b"example")
    monkeypatch.setattr(deployment.sys,"frozen",True,raising=False)
    monkeypatch.setattr(deployment.sys,"_MEIPASS",str(payload),raising=False)
    stage = root/"versions/tmp/release"
    stage.mkdir(parents=True)
    with pytest.raises(ValueError):
        deployment.prepare_host(tmp_path)
    deployment.prepare_host(stage)
    assert deployment.check_host(stage)
    (stage/"_internal/runtime.dll").write_bytes(b"changed")
    assert not deployment.check_host(stage)
