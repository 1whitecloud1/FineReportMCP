"""FineReport 11.x 内置预览服务检测、token 自动鉴权、11300001 诊断与截图辅助。"""
from __future__ import annotations

import csv
from hashlib import sha256
import os
import html
import importlib.util
import io
import json
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .storage import MAX_JSON, bounded_json
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath

_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}


def clear_token_cache() -> None:
    _TOKEN_CACHE.clear()


def _limited_read(stream, size):
    raw = stream.read(size + 1)
    if len(raw) > size:
        raise ValueError("预览响应超过允许大小")
    return raw


def _post_json(url: str, body: dict[str, Any], timeout: int) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "finereport-mcp/" + __version__},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return bounded_json(_limited_read(resp, 1024 * 1024))


def _login_token(cfg: Settings, timeout: int = 10) -> str:
    """获取决策平台 accessToken：优先 POST /login（11.0 常用），404 时回退 /token/login。"""
    key = (cfg.base_url, cfg.fr_username)
    cached = _TOKEN_CACHE.get(key)
    if cached and time.time() < cached[1]:
        return cached[0]

    body: dict[str, Any]
    try:
        body = _post_json(
            f"{cfg.base_url}/login",
            {
                "username": cfg.fr_username,
                "password": cfg.fr_password,
                "validity": -1,
                "encrypted": False,
            },
            timeout,
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        body = _post_json(
            f"{cfg.base_url}/token/login",
            {
                "username": cfg.fr_username,
                "password": cfg.fr_password,
                "decrypt": True,
                "validity": -1,
            },
            timeout,
        )

    data = body.get("data") or {}
    token = data.get("accessToken") or data.get("access_token") or ""
    if not token:
        raise RuntimeError(f"登录接口未返回 accessToken: {body.get('message', 'unknown')}")

    raw_exp = data.get("expires_in")
    ttl = max(60, int(raw_exp) - 60) if isinstance(raw_exp, (int, float)) and raw_exp > 0 else 3600
    _TOKEN_CACHE[key] = (token, time.time() + ttl)
    return token


def _redact_log_line(line: str) -> str:
    line = re.sub(r"(?i)(jdbc:[^\s'\"<>]+)", lambda m: re.sub(r"([?&;](?:user|username|password|pwd)=)[^&;\s]+", r"\1<REDACTED>", m.group(1)), line)
    return re.sub(r"(?i)((?:password|pwd|token|secret)\s*[:=]\s*)[^\s,;'\"]+", r"\1<REDACTED>", line)


def _read_fanruan_log_excerpt(cfg: Settings, rel_viewlet: str, exc_hint: str) -> list[str]:
    if not cfg.fr_home:
        return []
    log_path = cfg.fr_home / "logs" / "fanruan.log"
    if not log_path.is_file():
        return []
    try:
        with log_path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 32768))
            tail = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []

    recent = tail[-80:]
    # Prefer the most recent ERROR block mentioning the viewlet or exception hint
    anchor = -1
    for i in range(len(recent) - 1, -1, -1):
        line = recent[i]
        if "ERROR" in line and (rel_viewlet in line or Path(rel_viewlet).name in line or (exc_hint and exc_hint in line)):
            anchor = i
            break
    if anchor == -1:
        for i in range(len(recent) - 1, -1, -1):
            if "ERROR" in recent[i]:
                anchor = i
                break
    if anchor == -1:
        return []
    block = recent[anchor : min(len(recent), anchor + 12)]
    return [_redact_log_line(ln[:240]) for ln in block]


def _diagnose_error_page(text: str, rel_viewlet: str, cfg: Settings) -> dict[str, Any] | None:
    is_err = (
        "<title>出错页面</title>" in text
        or "TemplateFileNotFoundException" in text
        or "com.fr.exception." in text
        or "current state must be StartElement" in text
        or ("IllegalStateException" in text and "com.fr." in text)
    )
    if not is_err:
        return None

    body_no_style = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
    body_no_script = re.sub(r"<script\b[^>]*>.*?</script>", " ", body_no_style, flags=re.S | re.I)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", body_no_script))
    plain = re.sub(r"\s+", " ", plain).strip()

    msg_m = re.search(r"非常抱歉，出错啦。\s*(.+?)\s*(?:详细信息|$)", plain)
    message = msg_m.group(1).strip() if msg_m else plain[:240]

    exc_hint = "current state must be StartElement" if "current state must be StartElement" in text else ""
    log_excerpt = _read_fanruan_log_excerpt(cfg, rel_viewlet, exc_hint)
    joined_log = "\n".join(log_excerpt)

    if "current state must be StartElement" in (message + joined_log) and "ReportletHyperlink" in joined_log:
        fix_hint = "ReportletHyperlink XML 解析异常：检查 </ReportletName> 后不能有空行，且必须双层 <JavaScript class=\"com.fr.js.ReportletHyperlink\"> 嵌套；建议改用 fr_edit_cpt_grid / fr_build_cpt 生成超链"
    elif "current state must be StartElement" in (message + joined_log):
        fix_hint = "FineReport StAX 读取 XML 失败：检查是否存在空行、畸形 <O> 标签或用 fr_validate_template 排查 XML 语义检查"
    elif "TemplateFileNotFoundException" in (message + joined_log):
        fix_hint = "模板文件未找到或 XML 读取被中断，检查 viewlet 路径与文件是否损坏"
    else:
        fix_hint = "FineReport 返回出错页面，请根据 log_excerpt 与 XML 语义检查排查数据集、单元格公式或超链"

    return {
        "error_type": "FineReportErrorPage",
        "message": message[:300],
        "log_excerpt": log_excerpt,
        "fix_hint": fix_hint,
    }


def _analyze_csv_preview(text: str, csv_check=None) -> dict[str, Any]:
    rows = list(csv.reader(io.StringIO(text)))
    if csv_check is not None:
        csv_check(rows)
    row_count = len(rows)
    col_count = max((len(r) for r in rows), default=0)
    non_empty_rows = sum(1 for r in rows if any(c.strip() for c in r))

    err_tokens = ("#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "NaN", "Infinity", "11300001", "Exception")
    error_cells: list[dict[str, Any]] = []
    subtotal_row_count = 0
    for ri, row in enumerate(rows, 1):
        row_joined = " ".join(c for c in row[:12] if c)
        if any(k in row_joined for k in ("小计", "合计", "总计")):
            subtotal_row_count += 1
        for ci, val in enumerate(row, 1):
            if any(tok in val for tok in err_tokens):
                if len(error_cells) < 10:
                    error_cells.append({"row": ri, "col": ci, "value": val[:60]})

    warnings: list[str] = []
    if row_count <= 2 or non_empty_rows == 0:
        warnings.append("CSV 仅包含极少行或为空，请检查默认参数/日期范围/数据连接是否匹配")
    if error_cells:
        warnings.append(f"检测到 {len(error_cells)}+ 处公式/运行异常值（如 #DIV/0!），请补充 IF(x=0,0,...) 分母保护")
    if non_empty_rows > 8 and subtotal_row_count >= max(3, non_empty_rows // 2):
        warnings.append(
            "小计/合计行数量接近数据行总数，疑似分组列设置了 <Attr divideMode=\"1\"/>（列表模式）导致未合并分组"
        )

    return {
        "row_count": row_count,
        "non_empty_rows": non_empty_rows,
        "col_count": col_count,
        "subtotal_row_count": subtotal_row_count,
        "error_cells": error_cells,
        "warnings": warnings,
        "head_rows": [r[:12] for r in rows[:5]],
        "tail_rows": [r[:12] for r in rows[-3:]] if row_count > 5 else [],
    }


def _diagnose_11300001(body: str) -> dict[str, str] | None:
    if "11300001" not in body:
        return None
    if "附近有语法错误" in body:
        hint = "疑似 CASE 语法错误：必须写 CASE WHEN 条件 THEN ... END"
    elif "不能对包含聚合或子查询的表达式执行聚合函数" in body:
        hint = "聚合函数参数内嵌了子查询：改用 ROW_NUMBER() OVER (...) + 条件聚合"
    elif "列名" in body and "无效" in body:
        hint = "ORDER BY 疑似引用了 SELECT 输出别名：改用源表原始列名"
    else:
        hint = "数据集配置或参数不匹配：核对 ${param} 名称、SQL 语法与数据连接"
    snippet_m = re.search(r"11300001[^\n<]{0,200}", body)
    return {
        "error_code": "11300001",
        "snippet": snippet_m.group(0).strip() if snippet_m else "检测到 11300001 错误",
        "diagnosis": hint,
    }


def check_service_alive(settings: Settings | None = None, timeout: float = 2.0) -> dict[str, Any]:
    cfg = settings or Settings.load()
    url = f"{cfg.base_url}/login"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"online": True, "url": cfg.base_url, "status": resp.status}
    except urllib.error.HTTPError as exc:
        return {"online": True, "url": cfg.base_url, "status": exc.code}
    except Exception as exc:
        return {
            "online": False,
            "url": cfg.base_url,
            "error": str(exc),
            "hint": "请先启动 FineReport 11.x 设计器或检查 FR_BASE_URL 配置",
        }


def _preview_url(base_url, query):
    ext = Path(query['viewlet']).suffix.lower()
    route = {'.fvs': 'duchamp', '.frm': 'form', '.cpt': 'report'}[ext]
    return f"{base_url}/view/{route}?{urllib.parse.urlencode(query)}"


def _parameters(params):
    restricted = {'viewlet', 'format', 'fine_auth_token', 'access_token', 'accesstoken', 'password',
                  'authorization', 'cookie', 'token', 'dsn', 'readonly_dsn', 'api_key'}
    if any(str(k).casefold() in restricted for k in params or {}):
        raise ValueError('预览参数不可替换模板、输出格式或鉴权信息')
    return {str(k): str(v) for k, v in (params or {}).items()}


def _fetch_report(
    base_url: str,
    query_params: dict[str, str],
    *,
    cookie: str | None,
    auth_token: str | None,
    timeout_sec: int,
) -> tuple[int, str, bytes]:
    url = _preview_url(base_url, query_params)
    headers = {"User-Agent": "finereport-mcp/" + __version__}
    if cookie:
        headers["Cookie"] = cookie
    elif auth_token:
        headers["Cookie"] = f"fine_auth_token={auth_token}"
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(url, method="GET")
    for k, value in headers.items():
        req.add_unredirected_header(k, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return resp.status, resp.geturl(), _limited_read(resp, MAX_JSON)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.geturl(), _limited_read(exc, MAX_JSON)


def _redact_url_token(url: str) -> str:
    return re.sub(r"((?:access_token|fine_auth_token)=)[^&]+", r"\1<REDACTED>", url)


def _is_login_redirect(final_url: str, text: str) -> bool:
    return ("/login" in final_url.lower()) or (
        "decision/login" in text.lower() and "<title>" in text.lower()
    )


def preview_check(
    viewlet: str,
    *,
    params: dict[str, Any] | None = None,
    fmt: str = "html",
    timeout_sec: int = 15,
    cookie: str | None = None,
    settings: Settings | None = None,
    csv_check=None,
) -> dict[str, Any]:
    """校验决策平台预览/导出结果；支持 cookie、自动 /login 鉴权重试与 11300001 诊断。"""
    cfg = settings or Settings.load()
    target = resolve_viewlet_path(viewlet, cfg, must_exist=True)
    rel = to_viewlet_relpath(target, cfg)

    q: dict[str, str] = {"viewlet": rel}
    if target.suffix.lower() == '.fvs' and fmt != 'html':
        raise ValueError('FVS 预览请使用 html，CSV 数据检查仅支持 CPT')
    if fmt and fmt != "html":
        q["format"] = fmt
    q.update(_parameters(params))

    if type(timeout_sec) is not int or not 1 <= timeout_sec <= 60:
        raise ValueError("预览超时应为 1 至 60 秒")
    use_auto_token = (not cookie) and bool(cfg.fr_username and cfg.fr_password)
    auth_mode = "cookie" if cookie else ("login_token" if use_auto_token else "none")

    if cfg.base_url.startswith("offline://"):
        return dict(ok=False, viewlet=rel, auth_mode=auth_mode, error="预览已离线",
                    preview="not_verified", hint="完成授权后再执行预览")
    try:
        token = _login_token(cfg) if use_auto_token else None
        status, final_url, raw = _fetch_report(
            cfg.base_url, q, cookie=cookie, auth_token=token, timeout_sec=timeout_sec
        )
        text = raw.decode("utf-8", errors="replace")
        redirected_login = _is_login_redirect(final_url, text) or response_kind(status, '', raw) == 'requires_login'
        if use_auto_token and (status in (401, 403) or redirected_login):
            _TOKEN_CACHE.pop((cfg.base_url, cfg.fr_username), None)
            token = _login_token(cfg)
            status, final_url, raw = _fetch_report(
                cfg.base_url, q, cookie=cookie, auth_token=token, timeout_sec=timeout_sec
            )
            text = raw.decode("utf-8", errors="replace")
            redirected_login = _is_login_redirect(final_url, text) or response_kind(status, '', raw) == 'requires_login'
    except Exception as exc:
        return {
            "ok": False,
            "viewlet": rel,
            "auth_mode": auth_mode,
            "error": type(exc).__name__,
            "preview": "not_verified",
            "hint": "预览请求或鉴权失败，请确认服务在线及 FR_USERNAME/FR_PASSWORD（如启用）正确",
        }

    diag = _diagnose_11300001(text)
    err_page = _diagnose_error_page(text, rel, cfg)
    ok = (200 <= status < 300) and not redirected_login and diag is None and err_page is None

    result: dict[str, Any] = {
        "ok": ok,
        "viewlet": rel,
        "format": fmt,
        "auth_mode": auth_mode,
        "url": _redact_url_token(_preview_url(cfg.base_url, q)),
        "status": status,
        "preview": "not_verified",
        "final_url": _redact_url_token(final_url),
        "redirected_to_login": redirected_login,
        "diagnosis_11300001": diag,
        "error_page": err_page,
    }

    if redirected_login or status in (401, 403):
        result.update(ok=False, requires_login=True, next_action='请由本机用户完成预览授权，当前尚未验证渲染')
        return result
    if ok and fmt in ("html", "csv"):
        kind = response_kind(status, "", raw)
        if (fmt == "html" and kind != "html") or not raw.strip() or (
                fmt == "csv" and (kind in ("empty","html","json") or b"\x00" in raw)):
            result.update(ok=False, next_action="实际响应与请求的预览格式不符，不能确认执行结果")
            return result
    if fmt == "json" and ok:
        try:
            payload = bounded_json(text)
            result["json_type"] = type(payload).__name__
            if isinstance(payload, list):
                result["row_count"] = len(payload)
                result["sample"] = payload[:5]
            elif isinstance(payload, dict):
                result["keys"] = list(payload.keys())[:20]
        except ValueError:
            result["ok"] = False
            if text.lstrip().startswith("<"):
                result["note"] = "当前版本 format=json 返回 HTML 预览页壳，建议直接用 format=html 校验"
            else:
                result["json_parse_error"] = True
            result["body_preview"] = "[redacted]"
    elif fmt == "csv" and ok:
        csv_sum = _analyze_csv_preview(text, csv_check)
        result["csv_summary"] = csv_sum
        result["has_formula_errors"] = bool(csv_sum["error_cells"])
        if csv_sum["error_cells"]:
            result["next_action"] = "存在公式异常单元格（见 csv_summary.error_cells），请使用 fr_edit_cpt_grid 修改公式并重跑校验"
        elif csv_sum["warnings"]:
            result["next_action"] = csv_sum["warnings"][0]
        else:
            result["next_action"] = "CSV 数据校验正常，未发现公式错误或异常空表"
    else:
        result["body_preview"] = text[:300] if ok else "[redacted]"
        if diag:
            result["next_action"] = diag["diagnosis"]
        elif err_page:
            result["next_action"] = err_page["fix_hint"]

    if result["ok"] and not result.get("has_formula_errors") and fmt in ("json", "html", "csv"):
        result["preview"] = "http_checked"
    return result


def _capture_current(cfg, source, rel, expected):
    try:
        return (resolve_viewlet_path(rel, cfg, must_exist=True) == source
                and sha256(source.read_bytes()).hexdigest() == expected)
    except (OSError, ValueError):
        return False


def _publish_capture(png, cfg, source, rel, expected):
    from .delivery_formats import validate
    validate("png", "image/png", png)
    # An owned, unpredictable directory; neither a browser nor a second request
    # writes directly to the public path. A failed or stale capture is discarded.
    folder = Path(tempfile.mkdtemp(prefix="fr-capture-"))
    staging = folder / ".candidate"
    dst = folder / "preview.png"
    try:
        with staging.open("xb") as f:
            f.write(png)
            f.flush()
            os.fsync(f.fileno())
        if not _capture_current(cfg, source, rel, expected):
            return None
        if staging.read_bytes() != png:
            raise ValueError("截图临时数据发生变化")
        from .publication import checkpoint
        checkpoint()
        os.link(staging, dst)
        return dst
    finally:
        staging.unlink(missing_ok=True)
        if not dst.exists():
            folder.rmdir()


def preview_screenshot(
    viewlet: str,
    *,
    params: dict[str, Any] | None = None,
    width: int = 1440,
    height: int = 900,
    wait_ms: int = 2500,
    settings: Settings | None = None,
    writeback: bool = False,
    visual_checks: list[str] | None = None,
    fvs_playback=None,
) -> dict[str, Any]:
    """可选增强：用 Playwright 无头截图预览页并收集前端控制台报错。"""
    cfg = settings or Settings.load()
    target = resolve_viewlet_path(viewlet, cfg, must_exist=True)
    rel = to_viewlet_relpath(target, cfg)

    if (any(type(n) is not int for n in (width, height, wait_ms))
            or not (1 <= width <= 8192 and 1 <= height <= 8192 and 0 <= wait_ms <= 30000)
            or width * height > 16_000_000):
        raise ValueError("截图尺寸或等待时间超出范围")
    if cfg.base_url.startswith("offline://"):
        return {"supported": False, "ok": False, "viewlet": rel, "preview": "not_verified"}
    if importlib.util.find_spec("playwright") is None:
        return {
            "supported": False,
            "viewlet": rel,
            "message": "当前环境未安装 playwright；如需截图验收，请安装 playwright 并执行 playwright install chromium",
        }

    source_hash = sha256(target.read_bytes()).hexdigest()
    q = {"viewlet": rel}
    token = None
    q.update(_parameters(params))
    if writeback:
        q['op']='write'
    if cfg.fr_username and cfg.fr_password:
        try:
            token = _login_token(cfg)
        except Exception:
            return {"supported": True, "ok": False, "viewlet": rel, "error": "登录鉴权失败",
                    "preview": "not_verified"}

    url = _preview_url(cfg.base_url, q)
    from playwright.sync_api import sync_playwright


    console_errors: list[str] = []
    failed_requests: list[str] = []
    with sync_playwright() as p:
        options = {} if Path(p.chromium.executable_path).is_file() else {'channel': 'msedge'}
        browser = p.chromium.launch(headless=True, **options)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            if token:
                page.context.add_cookies([{"url": cfg.base_url, "name": "fine_auth_token",
                                           "value": token, "httpOnly": True, "sameSite": "Strict"}])
            def on_console(message):
                if message.type != "error" or len(console_errors) >= 20:
                    return
                if visual_checks is not None:
                    from urllib.parse import urlsplit
                    url = (getattr(message, "location", {}) or {}).get("url", "")
                    if (urlsplit(url).path == "/favicon.ico"
                            and "Failed to load resource" in message.text and "404" in message.text):
                        return
                console_errors.append("console_error")

            page.on("console", on_console)
            if visual_checks is not None:
                page.on("pageerror", lambda _: console_errors.append("script_error")
                        if len(console_errors) < 20 else None)
            page.on("requestfailed", lambda r: failed_requests.append("request_failed")
                    if len(failed_requests) < 20 else None)
            if fvs_playback is not None:
                fvs_playback.setup(page)
            response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(wait_ms)
            if _is_login_redirect(page.url, page.content()) or (response and response.status in (401, 403)):
                return {'supported': True, 'ok': False, 'requires_login': True, 'viewlet': rel,
                        'next_action': '当前为登录页，不能作为报表预览'}
            if not response or not response.ok or _diagnose_error_page(page.content(), rel, cfg):
                return {'supported': True, 'ok': False, 'viewlet': rel, 'error': '预览页异常'}
            if writeback and not any(frame.evaluate(
                    "() => typeof _g==='function' && !!_g() && typeof _g().getCellValue==='function' && typeof _g().getWidgetsByName==='function'")
                    for frame in page.frames):
                return dict(ok=False,supported=True,preview='not_verified',error='未识别填报运行界面')
            if console_errors or failed_requests:
                return dict(ok=False, supported=True, viewlet=rel, preview="not_verified",
                            console_errors=console_errors, failed_requests=failed_requests)
            if fvs_playback is not None:
                fvs_playback.ready(page)
            size = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
            if not (len(size) == 2 and all(type(v) is int and v > 0 for v in size)
                    and max(width, size[0]) * max(height, size[1]) <= 16_000_000):
                raise ValueError("完整页面超出允许的截图范围")
            metrics = None
            if visual_checks is not None:
                from .transfer_review import observe
                metrics = observe(page, visual_checks)
            png = page.screenshot(type="png", full_page=True)
            if fvs_playback is not None:
                def save_step(payload):
                    dest = _publish_capture(payload,cfg,target,rel,source_hash)
                    if dest is None:
                        raise ValueError('P002 模板在交互期间发生变化')
                    return dict(screenshot_path=str(dest),screenshot_sha256=sha256(payload).hexdigest())
                fvs_playback.play(page,save_step)
        finally:
            browser.close()

    if console_errors or failed_requests:
        return dict(ok=False, supported=True, viewlet=rel, preview="not_verified",
                    console_errors=console_errors, failed_requests=failed_requests)
    if not _capture_current(cfg, target, rel, source_hash):
        return dict(ok=False, supported=True, code="P002", preview="not_verified", viewlet=rel)
    out_file = _publish_capture(png, cfg, target, rel, source_hash)
    if out_file is None:
        return dict(ok=False, supported=True, code="P002", preview="not_verified", viewlet=rel)
    return {
        "source_sha256": source_hash,
        "baseline_sha256": source_hash,
        "sha256": sha256(png).hexdigest(),
        "supported": True,
        "viewlet": rel,
        "url": _preview_url(cfg.base_url, {"viewlet": rel}),
        "screenshot_path": str(out_file),
        **({"visual_metrics": metrics} if metrics is not None else {}),
        "ok": not console_errors and not failed_requests,
        "console_errors": console_errors[:20],
        "failed_requests": failed_requests[:20],
    }



def response_kind(status,content_type,raw):
    """Only classify; diagnostics must not emit response bodies, headers or credentials."""
    mime=content_type.partition(";")[0].strip().lower()
    try:
        head=raw[:16384].decode("utf-8-sig").lstrip().lower()
    except UnicodeDecodeError:
        head=raw[:16384].decode("gb18030","ignore").lstrip().lower()
    if status in (401,403):
        return "requires_login"
    if head.startswith(("<","{","[")) or mime in ("text/html","application/json"):
        if (re.search(r"(?i)(?:(?:error)?code|status)[\"']?\s*:\s*[\"']?(?:401|403)\b",head)
                or re.search(r"(?i)(?:login|log in|sign in|sign-in|未登录|请登录|重新登录|登录超时|登录失效|未授权|type\s*=\s*['\"]?password)",head)):
            return "requires_login"
    if not 200<=status<300:
        return "service_error"
    if not raw:
        return "empty"
    if mime=="text/html" or head.startswith("<"):
        return "html"
    if mime=="application/json" or head.startswith(("{","[")):
        return "json"
    if mime in ("text/csv","application/csv"):
        return "csv"
    return "binary"


def validation_for_delivery(cfg, path, raw, board=None):
    """Apply the existing file-specific readback gates before a requested delivery/preview."""
    if path.suffix.lower() == ".fvs":
        from .fvs import Board
        from .fvs_io import audit
        return audit(board if board is not None else Board(raw))
    from .xml_engine import inspect_xml_bytes
    from .xml_validation import validate_xml_info
    from .storage import parse_xml
    if path.suffix.lower() != ".cpt" or parse_xml(raw).tag != "WorkBook":
        raise ValueError("需要有效的工作簿模板")
    info = inspect_xml_bytes(path, raw, cfg.reportlets_dir)
    if "error" in info:
        raise ValueError("必须先通过模板结构检查")
    return validate_xml_info(info, path, cfg)


def fetch_delivery(cfg,query,timeout):
    """No credentials in URLs. An optional export token is loaded only from local configuration."""
    from .read_transport import request_bytes
    from .delivery_formats import MAX_BYTES
    headers={"Accept":"*/*"}
    if cfg.export_token:
        headers.update(Authorization="Bearer "+cfg.export_token)
    url=urllib.parse.urlsplit(_preview_url(cfg.base_url,query))
    return request_bytes(cfg.base_url,url.path+"?"+url.query,headers,timeout,MAX_BYTES)
