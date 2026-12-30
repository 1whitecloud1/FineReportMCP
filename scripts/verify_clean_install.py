"""Install, upgrade and roll back in a fresh venv. No user profile or platform is modified."""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import venv

from release_env import isolated, install, run_clean

ROOT = Path(__file__).resolve().parents[1]
SEED = (b'<WorkBook xmlVersion="20211223" releaseVersion="11.5.0"><TableDataMap/>'
        b'<Report name="main" class="com.fr.report.worksheet.WorkSheet"><CellElementList><C c="0" r="0"><O>Title</O></C>'
        b'</CellElementList></Report></WorkBook>')


async def installed_workflow(session, source, base, prefix):
    """Read, plan, save and inspect using the installed service, not the local project modules."""
    async def call(name, **params):
        reply = await session.call_tool(name, params)
        assert not reply.isError and reply.structuredContent["ok"], (name, reply.structuredContent)
        return reply.structuredContent

    current = source
    async def edit(name, label, **kwargs):
        nonlocal current
        dest = prefix + "-" + label + ".cpt"
        params = {"viewlet": current, "output_viewlet": dest, **kwargs}
        plan = await call(name, dry_run=True, **params)
        assert "change_set" not in plan and not (base / dest).exists()
        out = await call(name, expected_source_sha256=plan["source_sha256"], **params)
        assert out["change_set"]["source_sha256"] == plan["source_sha256"]
        assert out["change_set"]["output_sha256"] == sha256((base / dest).read_bytes()).hexdigest()
        current = dest

    await edit("fr_manage_pagination", "pages", ranges={"header_rows":[1,2]})
    await edit("fr_manage_mobile_layout", "mobile", settings={"zoom":False, "canvas":True})
    table = prefix + ".csv"
    data = b"code,quantity\n001,3\n002,9\n"
    with (base / table).open("xb") as stream:
        stream.write(data)
    probe = await call("fr_probe_file_dataset", file_path=table)
    assert probe["file_sha256"] == sha256(data).hexdigest() and probe["row_count"] == 2
    await edit("fr_import_file_dataset", "import", dataset_name="local", file_path=table,
               expected_file_sha256=probe["file_sha256"])
    assert (await call("fr_manage_pagination", viewlet=current))["ranges"]["header_rows"] == [1,2]
    assert (await call("fr_manage_mobile_layout", viewlet=current))["settings"]["canvas"]
    prepared = await call("fr_prepare_publish", viewlet=current, template_id="online:test",
                          request_id="local1", idempotency_key="offline1")
    assert not prepared["platform_changed"] and prepared["platform"] == "not_verified"
    assert prepared["manifest"]["templates"][0]["datasets"][0]["name"] == "local"
    assert (base / source).read_bytes() == SEED and (base / table).read_bytes() == data
    print("PASS", prefix, "installed pagination, mobile, CSV, source pinning, dry runs, local manifest")


async def client(command, argv, version, prefix, native_home=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    base = Path(os.environ["FR_REPORTLETS_DIR"])
    source = base / "测试 空格" / "a" / "b" / "c" / "源.cpt"
    src = source.relative_to(base).as_posix()
    dst = source.with_name(prefix + ".cpt")
    dest = dst.relative_to(base).as_posix()
    count = 136 if version == "0.18.0" else 217
    params = StdioServerParameters(command=str(command), args=list(argv), env=dict(os.environ,FR_MCP_TOOL_PROFILE="full"))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        info = await session.initialize()
        assert info.serverInfo.name == "finereport-mcp" and info.serverInfo.version == version
        tools = (await session.list_tools()).tools
        resources = (await session.list_resources()).resources
        assert len(tools) == count and len(resources) == 5
        status = await session.call_tool("fr_env_status", arguments={})
        payload = status.structuredContent
        assert payload["mcp_version"] == version and not payload["preview_service"]["online"]
        if version == "0.18.0":
            manifest = json.loads((ROOT / "src/finereport_mcp/api_contract.json").read_text(encoding="utf8"))
            frozen = {k:v for k,v in manifest["tools"].items() if v["since_018"]}
            assert set(frozen) == {tool.name for tool in tools}
            assert manifest["resources"] == sorted(str(r.uri) for r in resources)
            for tool in tools:
                data = json.dumps(tool.inputSchema, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                assert sha256(data.encode()).hexdigest() == frozen[tool.name].get("input_sha256_110", frozen[tool.name]["input_sha256"]), tool.name
            print("PASS actual 0.18.0 inputs 136/136 and resources 5/5", flush=True)
        if version == "1.8.0":
            from finereport_mcp.api_contract import CONTRACT, _hash, output_for
            assert payload["schema_version"] == CONTRACT["schema_version"] and not payload["contract"]["platform_write"]
            for tool in tools:
                spec = CONTRACT["tools"][tool.name]
                assert _hash(tool.inputSchema) == spec["input_sha256"], tool.name
                assert tool.outputSchema == output_for(tool.name), tool.name
            assert sorted(str(r.uri) for r in resources) == CONTRACT["resources"]
        result = await session.call_tool("fr_clone_template", {"source_viewlet":src, "target_viewlet":dest})
        assert not result.isError and dst.read_bytes() == SEED and source.read_bytes() == SEED
        common = {"source", "source_viewlet", "target", "target_viewlet", "bytes_written", "hygiene"}
        assert common <= set(result.structuredContent) and result.structuredContent["target_viewlet"] == dest
        assert result.structuredContent["bytes_written"] == len(SEED)
        print("clone response:", version, sorted(result.structuredContent), flush=True)
        if version == "1.8.0":
            assert result.structuredContent["change_set"]["output_sha256"] == sha256(SEED).hexdigest()
            invalid = await session.call_tool("fr_manage_pagination",
                {"viewlet":src, "dry_run":"false", "output_viewlet":"denied.cpt"})
            assert invalid.isError and not (base / "denied.cpt").exists()
        if version == "1.8.0" and native_home:
            await installed_workflow(session, src, base, prefix)
        rejected = await session.call_tool("fr_clone_template", {"source_viewlet":src, "target_viewlet":dest})
        assert rejected.isError and dst.read_bytes() == SEED and not list(base.rglob(".fr-*"))
        print("PASS", prefix, version, "Python", sys.version.split()[0], count, "tools", len(resources),
              "resources; Chinese/deep paths, no overwrite, offline", flush=True)

    if version == "1.8.0":
        # Standalone builds carry the readers in their own runtime. Inspect an
        # isolated install, regardless of what is installed in the test Python.
        with TemporaryDirectory(prefix="reader-check-") as tmp:
            if list(argv) == ["--serve"]:
                home = Path(tmp) / "mcp"
                run_clean([command, "install"], tmp, dict(os.environ, FR_MCP_HOME=str(home)), capture=True)
                native, = (home / "versions").glob(f"{version}-*/_internal/finereport_mcp/native")
            else:
                native = Path(sys.prefix) / "share/finereport_mcp/native"
            for name in ("CheckNativeStructure.java", "CheckNativeValidation.java"):
                assert (native / name).read_bytes().replace(b"\r\n", b"\n") == (
                    ROOT / "scripts" / name).read_bytes().replace(b"\r\n", b"\n")
        if native_home:
            assert source.read_bytes() == SEED
            # This second isolated server receives only the synthetic input digest.
            # No catalog lookup or environment probe is needed for the native test.
            env = dict(os.environ, FR_HOME=str(native_home), FR_NATIVE_TRUSTED_SHA256=sha256(SEED).hexdigest())
            p = StdioServerParameters(command=str(command), args=list(argv), env=env)
            async with stdio_client(p) as streams, ClientSession(*streams) as session:
                await session.initialize()
                result = await session.call_tool("fr_validate_native", {"viewlet": src, "native": True})
                assert not result.isError and result.structuredContent["native"] == "passed", result.structuredContent
                assert result.structuredContent["native_scope"] == "workbook_read"
                assert result.structuredContent["preview"] == "not_verified"
                print("PASS", prefix, "installed Java reader: pinned synthetic workbook", flush=True)


def codex_config(profile, env, command, argv):
    cli = shutil.which("codex")
    if not cli:
        print("codex_isolated_config=not_verified: CLI missing", flush=True)
        return
    # No login, no 'mcp add' in a user's profile. Verify only the temporary configuration.
    home = profile / "codex"
    home.mkdir(exist_ok=False)
    args = json.dumps([str(arg) for arg in argv], ensure_ascii=False)
    cfg = ("[mcp_servers.finereport]\ncommand = " + json.dumps(str(command), ensure_ascii=False)
           + "\nargs = " + args + "\n[mcp_servers.finereport.env]\nFR_MCP_ENV_FILE = "
           + json.dumps(env["FR_MCP_ENV_FILE"], ensure_ascii=False)
           + '\nFR_BASE_URL = "offline://not-authorized"\n')
    with (home / "config.toml").open("x", encoding="utf8") as fh:
        fh.write(cfg)
    result = run_clean([cli, "mcp", "list", "--json"], profile, env, capture=True, timeout=30)
    entries = json.loads(result.stdout)
    entry, = [item for item in entries if item["name"] == "finereport"]
    assert entry.get("enabled", True) and entry["transport"]["command"] == str(command)
    assert entry["transport"]["args"] == [str(i) for i in argv]
    print("PASS Codex CLI isolated profile lookup; actual user profile unchanged", flush=True)


def clean(args):
    label = args.folder.resolve()
    wheel, = label.glob("finereport_mcp-1.8.0-*.whl")
    if args.upgrade:
        previous, = (ROOT / "dist/rollback-018-local").glob("finereport_mcp-0.18.0-*.whl")
        if sha256(previous.read_bytes()).hexdigest() != "96de909d452e860cba5637793669eb9f869c179f813528830e28b4985e07cb35":
            raise ValueError("rollback baseline mismatch")
    cache = ROOT / "dist"
    if cache.resolve() != cache or not cache.is_dir():
        raise ValueError("Use a local, non-linked distribution directory")
    # Keep the private venv and uv-managed Python below the Windows path limit.
    # No installation is registered globally or kept in the release folder.
    with TemporaryDirectory(prefix=".qa-", dir=cache) as tmp:
        base = Path(tmp).resolve()
        profile, env = isolated(base)
        package = base / "venv"
        if args.python311:
            folder = base / "python311"
            run_clean(["uv", "python", "install", "3.11", "--install-dir", folder, "--no-bin",
                       "--no-registry", "--no-config", "--no-cache", "--system-certs", "--no-progress"],
                      base, env)
            python, = folder.glob("cpython-3.11.*/python.exe")
            run_clean([python, "-B", "-X", "utf8", "-m", "venv", str(package)], base, env)
        else:
            venv.EnvBuilder(with_pip=True).create(package)
        python = package / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        client_script = Path(__file__).resolve()
        root = base / "templates"
        seed = root / "测试 空格" / "a" / "b" / "c" / "源.cpt"
        seed.parent.mkdir(parents=True)
        with seed.open("xb") as fh:
            fh.write(SEED)
        settings = profile / "isolated.env"
        with settings.open("x", encoding="utf8") as fh:
            fh.write(f"FR_REPORTLETS_DIR={root}\nFR_BASE_URL=offline://not-authorized\n")
        env.update(FR_MCP_ENV_FILE=str(settings), FR_HOME=str(profile), FR_REPORTLETS_DIR=str(root))
        config_hash = sha256(settings.read_bytes()).hexdigest()

        def check(version, prefix, exe=None):
            command = [python, "-B", "-X", "utf8", client_script, "--client", version, prefix]
            if exe:
                command.extend(["--exe-file", exe])
            if args.native_home and prefix in ("clean", "reinstall", "exe"):
                command.extend(["--native-home", args.native_home])
            run_clean(command, profile, env, timeout=180)
            assert seed.read_bytes() == SEED and sha256(settings.read_bytes()).hexdigest() == config_hash

        if args.upgrade:
            install(python, env, previous)
            check("0.18.0", "baseline")
            install(python, env, wheel, replace=True)
            check("1.8.0", "upgrade")
            install(python, env, previous, replace=True)
            check("0.18.0", "rollback")
            install(python, env, wheel, replace=True)
            check("1.8.0", "reinstall")
        else:
            install(python, env, wheel)
            check("1.8.0", "clean")
        run_clean([python, "-m", "pip", "--isolated", "check"], profile, env, timeout=30)
        if args.codex:
            codex_config(profile, env, python, ["-B", "-m", "finereport_mcp.server"])
        if args.exe:
            exe = profile / "独立 EXE" / "FineReport-MCP.exe"
            exe.parent.mkdir()
            shutil.copyfile(label / exe.name, exe)
            result = run_clean([exe, "--doctor", "--env-file", settings], profile, env, capture=True, timeout=80)
            assert "FineReport" in result.stdout
            print("PASS clean EXE --doctor", flush=True)
            check("1.8.0", "exe", exe)
        print("PASS wheel_sha256", sha256(wheel.read_bytes()).hexdigest(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--upgrade", action="store_true")
    parser.add_argument("--python311", action="store_true")
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--exe", action="store_true")
    parser.add_argument("--native-home", type=Path, help="Test installed Java reader using a generated CPT only")
    parser.add_argument("--client", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--exe-file", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.client:
        if options.exe_file:
            asyncio.run(client(options.exe_file, ["--serve"], *options.client, native_home=options.native_home))
        else:
            asyncio.run(client(sys.executable, ["-B", "-m", "finereport_mcp.server"], *options.client, native_home=options.native_home))
    elif options.folder:
        clean(options)
    else:
        parser.error("provide a local distribution folder")
