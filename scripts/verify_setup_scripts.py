"""Run the staged installer in a throw-away, credential-free copy, never in the user's working tree."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from build_candidate import ROOT, files
from release_env import isolated, run_clean


def verify(folder):
    if os.name != "nt":
        raise SystemExit("Windows source installer verification requires Windows")
    dist = ROOT / "dist"
    archive = folder.resolve() / "finereport-mcp-1.0.0-source.zip"
    if dist.resolve() != dist or not archive.resolve().is_relative_to(dist) or archive.resolve() != archive:
        raise ValueError("use the locally built archive, not a link")
    with TemporaryDirectory(prefix=".s-", dir=dist) as tmp:
        work = Path(tmp)
        profile, env = isolated(work)
        env.update(FR_HOME=str(profile), FR_REPORTLETS_DIR=str(profile), PIP_CONFIG_FILE=os.devnull,
                   PIP_NO_CACHE_DIR="1", PIP_NO_INPUT="1", PIP_RETRIES="1")
        staged = work / "安装 测试"
        # Only extract reviewed inputs that still match this build byte-for-byte.
        with ZipFile(archive) as z:
            approved = {p.relative_to(ROOT).as_posix(): p for p in files()}
            assert sorted(z.namelist()) == sorted(approved)
            for name, src in approved.items():
                assert src.resolve() == src and src.stat().st_size == z.getinfo(name).file_size
                data = z.read(name)
                assert data == src.read_bytes()
                target = staged / name
                target.parent.mkdir(exist_ok=True, parents=True)
                with target.open("xb") as out:
                    out.write(data)
        py = staged / ".local/venv-1.0/Scripts/python.exe"

        def doctor(command):
            p = subprocess.run(command, shell=False, env=env, cwd=staged, capture_output=True, timeout=360,
                               stdin=subprocess.DEVNULL)
            if p.returncode or b"FineReport" not in p.stdout:
                # Report categories only. Installer output may contain registry-specific URLs.
                detail = (p.stdout + p.stderr).lower()
                issues = [item for item in ("not recognized", "no matching distribution", "could not find",
                          "permission denied", "execution of scripts", "unauthorizedaccess", "ssl", "timeout",
                          "no module", "not found", "unrecognized arguments", "exceeds", "winerror")
                          if item.encode() in detail]
                print("installer result", p.returncode, issues, flush=True)
                raise SystemExit(1)
            assert py.is_file() and not (staged / ".venv").exists()
            assert not (staged / ".env").exists() and not (profile / "codex").exists()
            run_clean([py, "-B", "-c", "import finereport_mcp as m; assert m.__version__=='1.0.0'"],
                      profile, env, timeout=30)

        doctor([os.environ["COMSPEC"], "/d", "/c", "setup.cmd --doctor"])
        print("PASS setup.cmd --doctor: clean source install, Chinese path, no configuration change", flush=True)
        doctor([os.environ["COMSPEC"], "/d", "/c", "setup.cmd --doctor"])
        print("PASS setup.cmd --doctor: reuse, no configuration change", flush=True)
        shell = shutil.which("powershell")
        if shell:
            doctor([shell, "-NoProfile", "-NonInteractive", "-File", str(staged / "setup.ps1"), "--doctor"])
            print("PASS setup.ps1 --doctor: existing disposable environment, no configuration change", flush=True)
        else:
            print("PowerShell not_verified: missing interpreter")
        git = shutil.which("git")
        bash = Path(git).resolve().parents[1] / "bin/bash.exe" if git else None
        if bash and bash.is_file():
            run_clean([bash, "--noprofile", "--norc", "-n", "setup.sh"], staged, env, timeout=20)
            print("PASS setup.sh syntax; native Linux/macOS run not_verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    verify(parser.parse_args().folder)
