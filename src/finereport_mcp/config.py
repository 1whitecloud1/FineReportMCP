"""配置加载、路径白名单校验与 FineDB 脱敏数据源读取。"""
from __future__ import annotations

import json
import os
import re
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_scoped_settings = ContextVar("fr_scoped_settings",default=None)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def get_app_root() -> Path:
    """Managed installs store user data outside the immutable package."""
    if home := os.environ.get("FR_MCP_HOME"):
        return Path(home).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


def default_env_path() -> Path:
    """默认 .env 路径：优先读取环境变量 FR_MCP_ENV_FILE，否则位于应用根目录。"""
    env_override = os.environ.get("FR_MCP_ENV_FILE", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    return get_app_root() / ("config/.env" if os.environ.get("FR_MCP_HOME") else ".env")


def _parse_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


@dataclass(frozen=True)
class Settings:
    fr_home: Path | None
    reportlets_dir: Path | None
    demo_db: Path | None
    base_url: str
    frm_skill_dir: Path | None
    readonly_dsn: str = field(repr=False)
    fr_username: str
    fr_password: str = field(repr=False)
    release_version: str = "11.5.0"
    excel_dir: Path | None = None
    export_dir: Path | None = None
    export_parameters: tuple[str,...] = ()
    native_trusted_sha256: tuple[str,...] = ()
    online_manifest: Path | None = None
    online_manifest_sha256: str = ""
    online_token: str = field(default="",repr=False)
    export_token: str = field(default="",repr=False)
    docs_dir: Path | None = None

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Settings":
        if env_file is None and _scoped_settings.get() is not None:
            return _scoped_settings.get()
        target_env = env_file or default_env_path()
        file_vars = _parse_env_file(target_env)

        def get(name: str, default: str = "") -> str:
            return os.environ.get(name) or file_vars.get(name) or default

        fr_home_raw = get("FR_HOME")
        fr_home = Path(fr_home_raw) if fr_home_raw else None

        rep_raw = get("FR_REPORTLETS_DIR")
        if rep_raw:
            reportlets_dir: Path | None = Path(rep_raw)
        elif fr_home is not None:
            reportlets_dir = fr_home / "webapps" / "webroot" / "WEB-INF" / "reportlets"
        else:
            reportlets_dir = None

        demo_raw = get("FR_DEMO_DB")
        if demo_raw:
            demo_db: Path | None = Path(demo_raw)
        elif fr_home is not None:
            demo_db = fr_home / "webapps" / "webroot" / "help" / "FRDemo.db"
        else:
            demo_db = None

        if fr_home and (not demo_db or not demo_db.is_file()) and (not demo_raw or demo_db.name == 'FRDemo.db'):
            snapshot = fr_home / 'webapps/webroot/WEB-INF/embed/FRDemo/FRDemo.script'
            if snapshot.is_file():
                demo_db = snapshot
        base_url = get("FR_BASE_URL", "http://localhost:8075/webroot/decision").rstrip("/")
        frm_raw = get("FR_FRM_SKILL_DIR")
        frm_skill_dir = Path(frm_raw) if frm_raw else None

        version = get("FR_RELEASE_VERSION", "11.5.0")
        if not re.fullmatch(r"11\.\d+\.\d+", version):
            raise ValueError("FR_RELEASE_VERSION 应为 11.x.y")
        return cls(
            release_version=version,
            docs_dir=Path(get("FR_DOCS_DIR")) if get("FR_DOCS_DIR") else None,
            excel_dir=Path(get("FR_EXCEL_DIR")) if get("FR_EXCEL_DIR") else get_app_root() / "imports",
            native_trusted_sha256=tuple(x.strip().lower() for x in get("FR_NATIVE_TRUSTED_SHA256").split(",") if x.strip()),
            export_dir=Path(get("FR_EXPORT_DIR")) if get("FR_EXPORT_DIR") else None,
            export_parameters=tuple(k.strip() for k in get("FR_EXPORT_PARAMETERS").split(",") if k.strip()),
            export_token=get("FR_EXPORT_TOKEN"),
            online_manifest=Path(get("FR_ONLINE_MANIFEST")) if get("FR_ONLINE_MANIFEST") else None,
            online_manifest_sha256=get("FR_ONLINE_MANIFEST_SHA256").strip().lower(),
            online_token=get("FR_ONLINE_TOKEN"),
            fr_home=fr_home,
            reportlets_dir=reportlets_dir,
            demo_db=demo_db,
            base_url=base_url,
            frm_skill_dir=frm_skill_dir,
            readonly_dsn=get("FR_READONLY_DSN"),
            fr_username=get("FR_USERNAME"),
            fr_password=get("FR_PASSWORD"),
        )


def resolve_viewlet_path(
    viewlet: str,
    settings: Settings | None = None,
    *,
    must_exist: bool = False,
) -> Path:
    """将 viewlet 相对路径安全解析到 reportlets_dir 下，严禁路径穿越。"""
    cfg = settings or Settings.load()
    if cfg.reportlets_dir is None:
        raise ValueError("未配置 FR_REPORTLETS_DIR 或 FR_HOME，请在 .env 或环境变量中设置模板目录")

    cleaned = viewlet.strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        raise ValueError("viewlet 路径不能为空")
    if ":" in cleaned or ".." in Path(cleaned).parts or viewlet.strip().startswith(("/", "\\")):
        raise ValueError(f"必须使用模板相对路径: {viewlet}")
    if Path(cleaned).suffix.lower() not in {".cpt", ".frm", ".fvs"}:
        raise ValueError("只支持 .cpt、.frm、.fvs 模板")
    if any(part.endswith((" ", ".")) or Path(part).is_reserved() for part in Path(cleaned).parts):
        raise ValueError(f"非法 viewlet 路径（禁止盘符或 '..' 穿越）: {viewlet}")

    root = cfg.reportlets_dir.resolve()
    target = (root / cleaned).resolve()
    if cleaned.lower().startswith("reportlets/") and not target.exists():
        stripped = cleaned[len("reportlets/") :]
        if stripped:
            alt = (root / stripped).resolve()
            try:
                alt.relative_to(root)
                if not must_exist or alt.is_file():
                    cleaned = stripped
                    target = alt
            except ValueError:
                pass
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"路径越界，必须位于 reportlets 目录内: {viewlet}") from exc

    if target == root:
        raise ValueError("viewlet 不能指向 reportlets 根目录本身")
    if must_exist and not target.is_file():
        raise FileNotFoundError(f"模板文件不存在: {cleaned}")
    if must_exist:
        from .storage import MAX_ARCHIVE, MAX_XML
        if target.stat().st_size > (MAX_ARCHIVE if target.suffix.lower() == ".fvs" else MAX_XML):
            raise ValueError("模板超出解析容量上限")
    return target


def to_viewlet_relpath(path: Path, settings: Settings | None = None) -> str:
    cfg = settings or Settings.load()
    if cfg.reportlets_dir is None:
        raise ValueError("未配置 FR_REPORTLETS_DIR 或 FR_HOME")
    root = cfg.reportlets_dir.resolve()
    return path.resolve().relative_to(root).as_posix()


def _infer_dialect(hint: str) -> str:
    low = hint.lower()
    if "hsqldb" in low:
        return "hsqldb"
    if "sqlite" in low or "frdemo" in low:
        return "sqlite"
    if "mysql" in low or "mariadb" in low:
        return "mysql"
    if "sqlserver" in low or "mssql" in low or "jtds" in low:
        return "sqlserver"
    if "oracle" in low:
        return "oracle"
    if "postgres" in low:
        return "postgresql"
    return "unknown"


def _sanitize_jdbc_url(url: str) -> str:
    url = re.sub(r"(://)[^/\s@]+@", r"\1<REDACTED>@", url)
    url = re.sub(r"(?i)(jdbc:oracle:\w+:)[^@\s/]+/[^@\s]+@", r"\1<REDACTED>@", url)
    return re.sub(
        r"(?i)([?&;](?:user|username|password|pwd|token|access_token|api_key|keyStorePassword)=)[^&;\s]+",
        r"\1<REDACTED>",
        url,
    )


def read_finedb_datasources(settings: Settings | None = None) -> list[dict[str, Any]]:
    """只读解析 finedb 中的数据连接名与方言（严格屏蔽凭据与账号字段）。"""
    cfg = settings or Settings.load()
    if cfg.fr_home is None:
        return []
    finedb_dir = cfg.fr_home / "webapps" / "webroot" / "WEB-INF" / "embed" / "finedb"
    files = [finedb_dir / "db.script", finedb_dir / "db.log"]
    if not any(p.is_file() for p in files):
        return []

    conn_names: list[str] = []
    conn_meta: dict[str, dict[str, str]] = {}

    entity_re = re.compile(
        r"^INSERT INTO FINE_CONF_ENTITY VALUES\('([^']+)','(.*)'\)\s*;?\s*$"
    )
    class_re = re.compile(
        r"^INSERT INTO FINE_CONF_CLASSNAME VALUES\('([^']+)','([^']+)'\)\s*;?\s*$"
    )
    sensitive_suffixes = (".password", ".username", ".user", ".pwd", ".secret")

    for fp in files:
        if not fp.is_file():
            continue
        for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            m_cls = class_re.match(line)
            if m_cls:
                key, cls_name = m_cls.group(1), m_cls.group(2)
                if key.startswith("ConnectionConfig.connections.") and key.count(".") == 2:
                    name = key.split(".", 2)[2]
                    conn_meta.setdefault(name, {})["class"] = cls_name
                continue

            m_ent = entity_re.match(line)
            if not m_ent:
                continue
            key, raw_val = m_ent.group(1), m_ent.group(2).replace("''", "'")
            if key == "ConnectionConfig.connections":
                try:
                    parsed = json.loads(raw_val)
                    if isinstance(parsed, list):
                        conn_names = [str(x) for x in parsed]
                except json.JSONDecodeError:
                    pass
                continue

            if not key.startswith("ConnectionConfig.connections."):
                continue
            if any(key.lower().endswith(s) for s in sensitive_suffixes):
                continue
            parts = key.split(".", 3)
            if len(parts) < 4:
                continue
            name, attr = parts[2], parts[3]
            if attr in ("driver", "url", "database"):
                val = "__EMPTY__" if raw_val == "__EMPTY__" else raw_val
                if attr == "url":
                    val = _sanitize_jdbc_url(val)
                conn_meta.setdefault(name, {})[attr] = val

    ordered = list(dict.fromkeys(conn_names + list(conn_meta.keys())))
    results: list[dict[str, Any]] = []
    for name in ordered:
        meta = conn_meta.get(name, {})
        hint = " ".join([name, meta.get("driver", ""), meta.get("url", ""), meta.get("class", "")])
        results.append(
            {
                "name": name,
                "class": meta.get("class", ""),
                "driver": meta.get("driver", ""),
                "dialect": _infer_dialect(hint),
                "url": meta.get("url", ""),
            }
        )
    return results
