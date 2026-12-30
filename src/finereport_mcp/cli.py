"""CLI for both console scripts and the standalone Windows distribution."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from . import deployment as deploy
from .config import Settings, default_env_path


async def probe():
    from fastmcp import Client
    from .server import mcp
    from .api_contract import CONTRACT, _hash, output_for
    async with Client(mcp) as client:
        tools = await client.list_tools()
        resources = await client.list_resources()
        if ({tool.name for tool in tools} != set(CONTRACT["tools"])
                or sorted(str(item.uri) for item in resources) != CONTRACT["resources"]):
            raise ValueError("MCP 注册清单不完整")
        for tool in tools:
            if (_hash(tool.inputSchema) != CONTRACT["tools"][tool.name]["input_sha256"]
                    or tool.outputSchema != output_for(tool.name)):
                raise ValueError("接口不匹配 " + tool.name)
        check = await client.call_tool("fr_validate_sql_simplicity", {"sql":
            "SELECT CASE WHEN id=1 THEN 'A' ELSE 'B' END AS label FROM t"})
        if check.structured_content.get("missing_reasons") != 1:
            raise ValueError("SQL 校验未就绪")
    return deploy.build_info()


def status(root):
    from .client_config import paths, registration
    cfg = Settings.load()
    info = dict(deploy.build_info(), home=str(root), active=deploy.active(root),
                config=str(default_env_path()), reportlets=bool(cfg.reportlets_dir and cfg.reportlets_dir.is_dir()),
                index=deploy.index_status(cfg.docs_dir or root/"knowledge"), clients={})
    for name, path in paths().items():
        if not path.is_file():
            info["clients"][name] = "missing"
            continue
        entry = registration(name, path.read_text(encoding="utf-8-sig")) or {}
        info["clients"][name] = ("managed" if entry.get("command") == str(deploy.launcher(root))
                                and entry.get("args") == ["serve"] else "other")
    if info["active"]:
        exe = root/"versions"/info["active"]/deploy.EXE
        record = deploy.state(root)
        info["integrity"] = (exe.is_file() and deploy.digest(exe)==(exe.parent/"sha256").read_text()
                             and deploy.check_host(exe.parent)
                             and deploy.launcher(root).is_file()
                             and deploy.digest(deploy.launcher(root))==record.get("shim"))
    return info


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args in (["serve"], ["--serve"]):
        from .server import main as serve
        serve()
        return 0
    if args[0] in ("--doctor", "doctor"):
        from .setup_cli import main as setup
        return setup(["--doctor", *args[1:]])
    if args[0] == "docs" and len(args) > 1 and args[1] in ("sync", "rebuild"):
        from .docs_sync import main as sync
        return sync((["--rebuild"] if args[1]=="rebuild" else [])+args[2:])
    parser = argparse.ArgumentParser(prog="finereport-mcp", description="FineReport MCP 管理工具")
    subs = parser.add_subparsers(dest="action", required=True)
    for action, help_text in [
        ("serve", "启动 stdio 服务"), ("version","版本、构建标识和工具数量"),
        ("status","检查部署、目录和客户端"), ("doctor","只读检查 FineReport 环境"),
        ("probe","校验 MCP 工具、资源与 SQL 门禁"), ("rollback","回退版本或恢复接入前配置"),
        ("uninstall","解除接入并停用入口，保留用户数据及版本备份")]:
        sub = subs.add_parser(action, help=help_text)
        if action == "serve":
            sub.add_argument("--profile", choices=("core","full","fvs","form","cpt","data","docs"))
        if action == "probe":
            sub.add_argument("--stage-runtime",type=Path,help=argparse.SUPPRESS)
    subs.add_parser("docs", help="教程索引管理").add_argument("command",choices=["sync","rebuild"])
    subs.add_parser("init", help="初始化用户数据").add_argument("--from",dest="source",type=Path)
    setup = subs.add_parser("install", help="从独立 EXE 安装，按需接入客户端")
    setup.add_argument("--client", action="append", choices=["codex","dsh"], default=[])
    upgrade = subs.add_parser("upgrade", help="校验并切换独立 EXE")
    upgrade.add_argument("exe", type=Path)
    upgrade.add_argument("--sha256", required=True)
    pin = subs.add_parser("pin-acceptance", help="阅卷人登记只读验收方案，变更请用新编号")
    pin.add_argument("profile_id")
    pin.add_argument("file", type=Path)
    transfer = subs.add_parser("pin-transfer", help="阅卷人登记独立的 CPT/FVS 泛化验收题")
    transfer.add_argument("profile_id")
    transfer.add_argument("file", type=Path)
    opt = parser.parse_args(["version"] if args == ["--version"] else args)
    root = deploy.home()
    try:
        if opt.action == "serve":
            from .server import main as serve
            serve(opt.profile)
            return 0
        if opt.action == "version":
            data = deploy.build_info()
        elif opt.action == "pin-transfer":
            from .transfer_review import pin_transfer
            data = pin_transfer(opt.profile_id, opt.file)
        elif opt.action == "pin-acceptance":
            from .form_acceptance import pin_profile
            data = pin_profile(opt.profile_id, opt.file)
        elif opt.action == "probe":
            data = asyncio.run(probe())
            if opt.stage_runtime:
                deploy.prepare_host(opt.stage_runtime)
        elif opt.action == "init":
            data = deploy.initialize(root, opt.source.resolve() if opt.source else None)
        elif opt.action == "install":
            if not getattr(sys,"frozen",False):
                parser.error("请从 Windows 独立发行包运行 install")
            path = Path(sys.executable)
            if path.name == deploy.HOST:
                path = path.with_name(deploy.EXE)
            data = deploy.install(root,path,sorted(set(opt.client)))
        elif opt.action == "upgrade":
            data = deploy.install(root,opt.exe.resolve(),[],opt.sha256)
        elif opt.action in ("rollback","uninstall"):
            data = deploy.revert(root, opt.action=="uninstall")
        elif opt.action == "status":
            data = status(root)
        else:
            parser.error("请使用 serve 或 docs sync / docs rebuild")
        print(json.dumps(data, ensure_ascii=True))
        return 0
    except Exception as exc:
        # Parser errors can contain credentials in source lines. Never print them.
        message = str(exc) if type(exc) is ValueError and str(exc).isascii() is False else type(exc).__name__
        print(f"FineReport MCP {opt.action} 失败 {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
