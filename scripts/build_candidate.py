"""Stage only release inputs in an isolated copy. Never package a user's settings or templates."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from finereport_mcp import __version__


def files():
    for name in ("LICENSE", "README.md", "pyproject.toml", "uv.lock", "run_mcp.py", "FineReport-MCP.spec",
                 "scripts/Launcher.cs", "docs/DEPLOYMENT.md",
                 "scripts/CheckNativeStructure.java", "scripts/CheckNativeValidation.java", "scripts/sync_docs.py",
                 "setup.sh", "setup.cmd", "setup.ps1", ".env.example", "CHANGELOG.md"):
        yield ROOT / name
    for pattern in ("*_GUIDE.md", "COMPATIBILITY_1.0.0.md", "RELEASE_1.0.0.md", "src/finereport_mcp/**/*.py", "src/finereport_mcp/api_contract.json"):
        yield from ROOT.glob(pattern)


def export(origin, target):
    with origin.open("rb") as inp, target.open("xb") as out:
        shutil.copyfileobj(inp, out)
    print(hashlib.sha256(target.read_bytes()).hexdigest(), target.name, flush=True)


def verify_exe(python, exe, profile, env):
    """An import-only doctor check misses broken server dependencies. Exercise the frozen stdio entry."""
    from release_env import run_clean
    from verify_clean_install import SEED
    templates = profile / "templates"
    seed = templates / "测试 空格" / "a" / "b" / "c" / "源.cpt"
    seed.parent.mkdir(parents=True)
    with seed.open("xb") as stream:
        stream.write(SEED)
    local = dict(env, FR_HOME=str(profile), FR_REPORTLETS_DIR=str(templates),
                 FR_BASE_URL="offline://not-authorized", FR_MCP_ENV_FILE=str(profile / "absent.env"))
    run_clean([python, "-B", "-X", "utf8", ROOT / "scripts/verify_clean_install.py",
               "--client", __version__, "exe", "--exe-file", exe], profile, local, timeout=240)


def build(label, exe, no_wheel):
    if not label.isascii() or not label.replace("-", "").isalnum():
        raise ValueError("Use a new, short ASCII build label")
    dist = ROOT / "dist"
    if dist.resolve() != dist or (dist / label).exists():
        raise ValueError("Refusing to overwrite existing output or use a linked directory")
    path = dist / label
    path.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix=".pkg-", dir=dist) as tmp:
        dest = Path(tmp)
        work = dest / "work"
        src = dest / f"finereport-mcp-{__version__}-source.zip"
        with ZipFile(src, "x", ZIP_DEFLATED) as z:
            for orig in sorted(set(files())):
                if not orig.is_file() or orig.resolve() != orig:
                    raise ValueError("Missing or linked input: " + orig.name)
                name = orig.relative_to(ROOT)
                p = work / name
                p.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(orig, p)
                z.write(p, name.as_posix())
        export(src, path / src.name)
        if no_wheel:
            return
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("FR_", "PYTHONPATH"))}
        env.update(PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1")

        env["UV_PROJECT_ENVIRONMENT"] = str(dest / "builder")
        def run(*args):
            subprocess.run(["uv", *args], cwd=work, check=True, env=env)

        run("sync", "--locked", "--all-extras", "--python", sys.executable)
        builder = dest/"builder"/("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        run("build", "--wheel", "--python", builder, "--no-build-isolation", "--out-dir", str(dest))
        wheel, = dest.glob("*.whl")
        with ZipFile(wheel) as z:
            assert any(n.endswith("/api_contract.json") for n in z.namelist())
            for name in ("CheckNativeStructure.java", "CheckNativeValidation.java"):
                assert any(n.endswith("/native/" + name) for n in z.namelist())
            assert not z.testzip() and all(n.startswith(("finereport_mcp/", "finereport_mcp-")) for n in z.namelist())
        export(wheel, path / wheel.name)
        if exe:
            if sys.platform != "win32":
                raise RuntimeError("Windows EXE requires a Windows build host")
            from release_env import isolated, run_clean
            profile, env = isolated(dest)
            python = dest / "builder" / "Scripts" / "python.exe"
            env.update(PYINSTALLER_CONFIG_DIR=str(profile / "pyinstaller"))
            run_clean([python, "-B", "-X", "utf8", "-m", "PyInstaller", "--noconfirm",
                       "--log-level", "WARN", "--distpath", dest, "FineReport-MCP.spec"], work, env,
                      timeout=1800)
            verify_exe(python, dest / "FineReport-MCP.exe", profile, env)
            export(dest / "FineReport-MCP.exe", path / "FineReport-MCP.exe")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("label")
    parser.add_argument("--exe", action="store_true")
    parser.add_argument("--source-only", action="store_true")
    args = parser.parse_args()
    build(args.label, args.exe, args.source_only)
