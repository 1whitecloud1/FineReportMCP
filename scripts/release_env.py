"""Disposable installation paths only: never writes into an existing Python or client profile."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import sys


def isolated(base):
    profile = Path(base) / "profile"
    profile.mkdir(exist_ok=False)
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(
        ("FR_", "PIP_", "UV_", "PYTHON", "VIRTUAL_ENV", "CONDA_", "MCP_", "FASTMCP_"))}
    env.update(HOME=str(profile), USERPROFILE=str(profile), APPDATA=str(profile),
               LOCALAPPDATA=str(profile), XDG_CONFIG_HOME=str(profile), XDG_CACHE_HOME=str(profile),
               CODEX_HOME=str(profile / "codex"), PYTHONNOUSERSITE="1", PYTHONUTF8="1",
               PYTHONDONTWRITEBYTECODE="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
               FR_BASE_URL="offline://not-authorized", FR_MCP_ENV_FILE=str(profile / "absent.env"))
    return profile, env


def run_clean(command, directory, env, *, timeout=200, capture=False):
    return subprocess.run([str(a) for a in command], cwd=directory, env=env, timeout=timeout, check=True,
                          text=True, encoding="utf8", errors="replace", capture_output=capture)


def install(python, env, *requirements, replace=False):
    python = Path(python).resolve()
    if python == Path(sys.executable).resolve() or not (python.parents[1] / "pyvenv.cfg").is_file():
        raise ValueError("Only a temporary venv may receive packages")
    if shutil.which("uv"):
        command = ["uv", "pip", "install", "--no-config", "--no-cache", "--no-progress",
                   "--system-certs", "--only-binary", ":all:", "--python", python, "-q"]
        if replace:
            command.extend(("--reinstall-package", "finereport-mcp", "--no-deps"))
    else:
        command = [python, "-B", "-X", "utf8", "-m", "pip", "--isolated", "install",
                   "--disable-pip-version-check", "--no-cache-dir", "--only-binary", ":all:", "-q"]
        if replace:
            command.extend(("--force-reinstall", "--no-deps"))
    run_clean(command + list(requirements), python.parents[1], env, timeout=220)
