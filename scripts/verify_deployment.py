"""Read-only verification from an unrelated cwd, with preview access disabled."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys
import tempfile
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from finereport_mcp.client_config import paths, registration
from finereport_mcp.deployment import build_info, home, launcher, index_status


async def check(name, command, args, expected):
    with tempfile.TemporaryDirectory(prefix="fr-stdio-check-") as folder:
        spec = StdioServerParameters(command=str(command), args=args, cwd=folder,
                                     env={"FR_BASE_URL":"offline://verification"})
        start = time.monotonic()
        async with stdio_client(spec) as io, ClientSession(*io) as session:
            info = await session.initialize()
            seconds = round(time.monotonic()-start,2)
            assert info.serverInfo.version == expected["version"]
            assert len((await session.list_tools()).tools) == expected["tools"]
            assert len((await session.list_resources()).resources) == expected["resources"]

            async def call(tool, **kwargs):
                result = await session.call_tool(tool, kwargs)
                assert not result.isError, tool
                return result.structuredContent

            env = await call("fr_env_status")
            assert env["contract"]["build"]==expected["build"]
            assert env["reportlets_exists"] and not env["contract"]["platform_write"]
            assert not env["preview_service"]["online"]
            categories = await call("fr_list_doc_categories")
            assert categories["indexed"] == expected["indexed"] > 0
            hits = await call("fr_search_docs",query="参数联动",limit=2)
            assert hits["total"] > 0
            read = await call("fr_read_doc",doc_id=hits["results"][0]["doc_id"])
            assert read["ok"] and read["markdown"]
            assert (await call("fr_search_functions",query="SUMIFS"))["total"] > 0
            decision = await call("fr_validate_sql_simplicity",
                                  sql="SELECT CASE WHEN id=1 THEN 'A' ELSE 'B' END AS label FROM t")
            assert decision["missing_reasons"]==1
            if env["demo_db_exists"]:
                assert (await call("fr_schema_columns",table="STSCORE"))["ok"]
            print(name,expected["version"],expected["build"],"init",seconds,"seconds",
                  "docs",categories["indexed"],"hits",hits["total"],"resources",expected["resources"],
                  "tools",expected["tools"],"demo",env["demo_db_exists"],"PASS",flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registered",action="store_true")
    args = parser.parse_args()
    root = home()
    expected = dict(build_info(), **index_status(root/"knowledge"))
    if args.registered:
        for name,path in paths().items():
            entry = registration(name,path.read_text(encoding="utf-8-sig"))
            assert entry["command"] == str(launcher(root)) and entry["args"] == ["serve"]
            await check(name,entry["command"],entry["args"],expected)
    else:
        await check("staged",launcher(root),["serve"],expected)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(),timeout=180))
