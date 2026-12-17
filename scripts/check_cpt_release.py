"""Run the planned pytest / stdio commands in a credential-free temporary project.

No pip, environment repair, installed reportlet output, real preview, or writeback.
On Windows --project-deps can reuse matching packages from a relocated .venv;
the temporary interpreter is created with the Python that runs this script.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from finereport_mcp.config import Settings

STEPS = {
    "release_stdio": ["scripts/smoke_release.py"],
    "delivery": ["-m", "pytest", "-q", "tests/test_interactions.py", "tests/test_exports.py",
                 "tests/test_acceptance.py", "tests/test_online.py"],
    "delivery_stdio": ["scripts/smoke_delivery.py"],
    "structure": ["-m", "pytest", "-q", "tests/test_structure_tools.py"],
    "structure_stdio": ["scripts/smoke_structure.py"],
    "config_stdio": ["scripts/smoke_config.py"],
    "writeback": ["-m", "pytest", "-q", "tests/test_writeback.py"],
    "charts": ["-m", "pytest", "-q", "tests/test_native_charts.py"],
    "target": ["-m", "pytest", "-q", "tests/test_grid_engine.py", "tests/test_cell_tools.py"],
    "columns": ["-m", "pytest", "-q", "tests/test_data_columns.py"],
    "advanced": ["-m", "pytest", "-q", "tests/test_datasets.py", "tests/test_column_tools.py",
                 "--continue-on-collection-errors"],
    "full": ["-m", "pytest", "-q"],
    "cells": ["scripts/smoke_cells.py"],
    "datasets": ["scripts/smoke_datasets.py"],
    "column_stdio": ["scripts/smoke_columns.py"],
    "stdio": ["scripts/smoke_stdio.py", "--offline"],
}


def copy_file(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, dest.open("xb") as writer:
        shutil.copyfileobj(reader, writer)


def isolated_python(folder):
    libs = ROOT / ".venv/Lib/site-packages"
    if not libs.is_dir() or sys.platform != "win32":
        raise RuntimeError("--project-deps requires an existing Windows .venv/Lib/site-packages")
    config = (ROOT / ".venv/pyvenv.cfg").read_text("utf-8")
    if not re.search(rf"(?m)^version\s*=\s*{sys.version_info.major}\.{sys.version_info.minor}\.", config):
        raise RuntimeError("run with the Python major.minor matching the existing packages")
    venv.EnvBuilder(with_pip=False).create(folder)
    with (folder / "Lib/site-packages/project-deps.pth").open("x", encoding="utf-8") as f:
        for sub in ("", "win32", "win32/lib", "Pythonwin"):
            if (libs / sub).is_dir():
                print(libs / sub, file=f)
    return folder / "Scripts/python.exe"


def demo_fixture(log, dest):
    """Offline fixture only: extract two committed demo tables, never execute the log.

    Some fresh installations keep all sample rows in FRDemo.log while
    FRDemo.script is a schema-free header. Accept only this narrow import
    shape. No UPDATE, DELETE or uncommitted records are replayed.
    """
    from finereport_mcp.demo_snapshot import _decode

    wanted = {"应收应付", "销量"}
    ddl, rows, schema = {}, [], {}
    session = None
    pending = None
    counts = dict.fromkeys(wanted, 0)
    with log.open(encoding="utf-8") as src:
        for raw in src:
            line = raw.rstrip()
            context = re.match(r"/\*C(\d+)\*/", line)
            if context:
                session = context[1]
                line = line[context.end():]
            if pending:
                if line != "COMMIT" or session != pending[0]:
                    raise ValueError("Unsupported FRDemo transaction boundary")
                rows.append(pending[2])
                counts[pending[1]] += 1
                pending = None
            if line.startswith("SET SCHEMA "):
                schema[session] = line.split()[-1]
            if not line.startswith(("INSERT ", "CREATE ", "UPDATE ", "ALTER ", "DROP ", "DELETE ")):
                continue
            m = re.match(r'(CREATE TABLE|INSERT INTO|UPDATE|ALTER TABLE|DROP TABLE|DELETE FROM) "([^"]+)"', line)
            if not m or (name := _decode(m[2])) not in wanted or schema.get(session) != "PUBLIC":
                continue
            if m[1] == "CREATE TABLE" and name not in ddl:
                columns = _decode(line[m.end():]).strip()
                columns = re.sub(r",\s*PRIMARY KEY\s*\([^)]+\)\s*\)$", ")", columns)
                columns = re.sub(r"\s+", " ", columns).replace(" REAL", " DOUBLE")
                columns = re.sub(r"([,(])\s+", r"\1", columns)
                ddl[name] = f'CREATE MEMORY TABLE PUBLIC."{name}"{columns}'
            elif m[1] == "INSERT INTO" and name in ddl and line[m.end():].startswith(" VALUES("):
                pending = (session, name, 'INSERT INTO "' + name + '"' + line[m.end():])
            else:
                raise ValueError("FRDemo import is not append-only")
    if pending or set(ddl) != wanted or not all(counts.values()):
        raise ValueError(f"Incomplete FRDemo sample fixture: {counts}")
    with dest.open("x", encoding="utf-8", newline="\n") as out:
        out.write("\n".join([*ddl.values(), "SET SCHEMA PUBLIC", *rows]) + "\n")
    print("Temporary FRDemo snapshot from committed demo rows only:", counts, flush=True)


def copy_demos(cfg, home):
    """Copy public examples and the demo class line only; never clone FineDB."""
    base = home / "webapps/webroot/WEB-INF"
    lib = base / "reportlets"
    lib.mkdir(parents=True)
    src = cfg.reportlets_dir
    if src and src.is_dir():
        relative = [
            "demo/analytics/financial/应收应付账款图表联动.cpt",
            "demo/analytics/financial/在线切换统计维度.cpt",
            "第一张FVS模板.fvs", "MCP示例/地区销量汇总.cpt", "MCP示例/区域销售看板_v2.fvs",
        ]
        for pattern in ("多列动态扩展后排序.cpt", "*销售*.fvs"):
            base_dir = src / "demo" if pattern.endswith(".fvs") else src
            match = next((p for p in sorted(base_dir.rglob(pattern)) if p.is_file()), None)
            if match:
                relative.append(match.relative_to(src).as_posix())
        for name in dict.fromkeys(relative):
            if (src / name).is_file() and (src / name).resolve().is_relative_to(src.resolve()):
                copy_file(src / name, lib / name)
    if not cfg.fr_home:
        return
    embed = cfg.fr_home / "webapps/webroot/WEB-INF/embed"
    demo = embed / "FRDemo/FRDemo.script"
    if demo.is_file():
        target = base / "embed/FRDemo/FRDemo.script"
        if b"CREATE MEMORY TABLE PUBLIC." in demo.read_bytes() or not demo.with_suffix(".log").is_file():
            copy_file(demo, target)
        else:
            log = demo.with_suffix(".log")
            copied = target.with_suffix(".log")
            stamp = log.stat()
            copy_file(log, copied)
            current = log.stat()
            if (stamp.st_mtime_ns, stamp.st_size) != (current.st_mtime_ns, current.st_size):
                raise ValueError("FRDemo log changed while copying")
            demo_fixture(copied, target)
    else:
        demo = cfg.fr_home / "webapps/webroot/help/FRDemo.db"
        if demo.is_file():
            copy_file(demo, base.parent / "help/FRDemo.db")
    for name in ("db.script", "db.log"):
        src = embed / "finedb" / name
        if not src.is_file():
            continue
        with src.open(encoding="utf-8", errors="replace") as stream:
            demo_classes = [line for line in stream if re.fullmatch(
                r"INSERT INTO FINE_CONF_CLASSNAME VALUES\('ConnectionConfig\.connections\.FRDemo','[\w.$]+'\);?\s*", line)]
        if demo_classes:
            dest = base / "embed/finedb" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("x", encoding="utf-8") as stream:
                stream.writelines(demo_classes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-deps", action="store_true")
    parser.add_argument("--steps", nargs="+", choices=list(STEPS), default=list(STEPS))
    parser.add_argument("--response-fields", action="store_true",
                        help="Report only top-level names from isolated smoke replies, never values")
    args = parser.parse_args()
    codes = {}
    traced = set()
    replies = {}
    with TemporaryDirectory(prefix="fr-cpt-check-") as tmp:
        base = Path(tmp)
        python = isolated_python(base / "python") if args.project_deps else Path(sys.executable)
        work, home = base / "work", base / "fr"
        for mask in ("src/finereport_mcp/**/*.py", "src/finereport_mcp/api_contract.json", "tests/**/*.py", "tests/fixtures/*", "scripts/smoke_*.py",
                     "pyproject.toml", "run_mcp.py", "CELL_TOOLS_GUIDE.md", "STRUCTURE_GUIDE.md", "FVS_GUIDE.md"):
            for source in ROOT.glob(mask):
                if source.is_file() and source.resolve().is_relative_to(ROOT):
                    copy_file(source, work / source.relative_to(ROOT))
        copy_demos(Settings.load(), home)
        with (work / ".env").open("x", encoding="utf-8") as stream:
            stream.write(f"FR_HOME={home}\nFR_BASE_URL=offline://not-authorized\n")
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("FR_")}
        profile = base / "profile"
        profile.mkdir()
        env.update(FR_BASE_URL="offline://not-authorized", HOME=str(profile), USERPROFILE=str(profile))
        for step in args.steps:
            parts = STEPS[step]
            if parts[0].startswith("scripts/smoke_"):
                evidence = base / ("calls_" + step + ".txt")
                parts = ["scripts/smoke_trace.py", str(evidence), *parts]
            cmd = [str(python), "-B", "-X", "utf8", *parts]
            print(">>>", step, *cmd[1:], flush=True)
            codes[step] = subprocess.run(cmd, env=env, cwd=work, check=False).returncode
            if parts[0].endswith("smoke_trace.py") and evidence.is_file():
                for name, keys in json.loads(evidence.read_text(encoding="utf8")).items():
                    traced.add(name)
                    replies.setdefault(name, set()).update(keys)
            print(step, "exit", codes[step], flush=True)
        all_smoke = {k for k, v in STEPS.items() if v[0].startswith("scripts/smoke_")} <= set(args.steps)
        if traced or all_smoke:
            if args.response_fields:
                print("response_fields", json.dumps({k: sorted(v) for k, v in replies.items()}, sort_keys=True))
            contract = json.loads((work / "src/finereport_mcp/api_contract.json").read_text(encoding="utf8"))
            missing = set(contract["tools"]) - traced
            print("stdio coverage:", len(traced), "legacy:", sum(contract["tools"][k]["legacy"] for k in traced),
                  "missing:", sorted(missing) if len(missing) < 32 else len(missing), flush=True)
            if all_smoke:
                codes["coverage"] = int(bool(missing))
                # Extra optional fields are allowed; loss of established response
                # fields on our fixed offline examples requires an explicit review.
                lost = {name: sorted(set(spec["output_fields"]) - replies.get(name, set()))
                        for name, spec in contract["tools"].items()}
                lost = {name: keys for name, keys in lost.items() if keys}
                print("missing fixture response fields:", lost)
                codes["response_fields"] = int(bool(lost))
    print("Independent exit codes:", codes)
    return int(any(codes.values()))


if __name__ == "__main__":
    raise SystemExit(main())
