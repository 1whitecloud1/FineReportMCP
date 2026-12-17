"""Approved read-only endpoint inventory. No platform routes, credentials or local fallback are guessed."""
from __future__ import annotations

from hashlib import sha256
from http.client import HTTPException
import json
import math
import re
from urllib.parse import urlencode

from . import read_transport, platform_catalog
from .config import Settings, _scoped_settings

# Scope of each operation and minimum grant evidence required from the trusted adapter.
TEMPLATE = ("directory", "template", "file")
ACCESS = {
    "templates": TEMPLATE, "template_params": TEMPLATE,
    "datasets": ("dataset",), "dataset_columns": ("dataset",),
    "run_template": (*TEMPLATE, "fields"), "dataset_data": ("dataset", "fields"),
    "connections": ("connection",),
    **platform_catalog.ACCESS,
}
INDEX = {"templates": "online:", "datasets": "server:", "connections": "connection:"}
DATA = {"dataset_data", "run_template"}
MAX_BYTES = 2 * 1024 * 1024
SECRET = re.compile(
    r"password|passwd|passphrase|pwd|token|secret|credential|accesskey|apikey|privatekey|"
    r"authorization|cookie|sessionid|密钥|密码|凭证|口令|令牌|私钥", re.I)
IDENTIFIER = re.compile(r"[\w.-]{1,128}")
ROUTE = re.compile(r"(?:/[\w~-][\w.~-]*)+", re.ASCII)


class Rejected(Exception):
    def __init__(self, code):
        self.code = code


def require(yes, code="invalid_request"):
    if not yes:
        raise Rejected(code)


def _object(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, "invalid_response")
        data[key] = value
    return data


def _decode(raw):
    def reject_number(_):
        raise Rejected("invalid_response")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=reject_number)
    require(type(value) is dict, "invalid_response")
    return value


def _sensitive(name):
    return bool(SECRET.search(re.sub(r"[\W_]+", "", name)))


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
            and value.isprintable())


def _field(name):
    return (_text(name) and not _sensitive(name) and
            re.fullmatch(r"[\w][\w .()（）-]*", name) is not None)


def _scalar(value):
    if type(value) in (bool, int) or value is None:
        return True
    if type(value) is float:
        return math.isfinite(value)
    return isinstance(value, str) and len(value) <= 2048 and value.isprintable()


def _inventory(cfg, op):
    path, stamp = cfg.online_manifest, cfg.online_manifest_sha256
    if not (path and stamp and path.is_absolute() and re.fullmatch("[0-9a-f]{64}", stamp)):
        raise Rejected("unsupported")
    try:
        with path.open("rb") as fd:
            raw = fd.read(65537)
        require(len(raw) <= 65536 and sha256(raw).hexdigest() == stamp)
        manifest = _decode(raw)
        require(set(manifest) <= {"profile", "plugin_version", "confirmed_read_only", "auth",
                                  "base_url", "operations", "mask_fields"})
        require(manifest.get("profile") == "fr-readonly-v1" and _text(manifest.get("plugin_version"))
                and manifest.get("confirmed_read_only") is True and manifest.get("auth") == "bearer")
        base = manifest["base_url"]
        url = read_transport.trusted_base(base)
        require(url.path in ("", "/") or ROUTE.fullmatch(url.path))
        routes = manifest["operations"]
        require(isinstance(routes, dict) and set(routes) <= ACCESS.keys() and op in routes)
        for route in routes.values():
            require(set(route) == {"method", "path"} and route["method"] == "GET"
                    and ROUTE.fullmatch(route["path"]))
        masks = manifest.get("mask_fields", [])
        require(isinstance(masks, list) and all(_text(x) for x in masks))
        return base, url.path.rstrip("/") + routes[op]["path"], {x.casefold() for x in masks}, manifest["plugin_version"]
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError, Rejected) as exc:
        raise Rejected("unsupported") from exc


def _args(op, resource, fields, params, limit, offset, timeout):
    require(all(type(n) is int for n in (limit, offset, timeout)))
    require(1 <= limit <= 200 and 0 <= offset <= 100000 and 1 <= timeout <= 20)
    query = {"limit": limit, "offset": offset}
    if op not in INDEX and op not in ("platform_info", "platform_folders", "schedules"):
        prefix = "server:" if op in ("dataset_columns", "dataset_data") else "online:"
        if op == "schedule_run":
            prefix = "run:"
        require(isinstance(resource, str) and resource.startswith(prefix))
        ident = resource[len(prefix):]
        require(IDENTIFIER.fullmatch(ident) and ident not in (".", ".."))
        query["id"] = ident
    if op in DATA:
        require(isinstance(fields, list) and 0 < len(fields) <= 32 and all(_field(x) for x in fields))
        require(len({x.casefold() for x in fields}) == len(fields))
        query["fields"] = json.dumps(fields, separators=(",", ":"), ensure_ascii=False)
        if params is not None:
            require(isinstance(params, dict) and len(params) <= 32)
            for name, value in params.items():
                require(_field(name) and _scalar(value)
                        and not (isinstance(value, str) and (len(value) > 256 or value.startswith("="))))
            query["params"] = json.dumps(params, separators=(",", ":"), ensure_ascii=False)
    if op == "template_versions" and params is not None:
        require(isinstance(params, list) and len(params) == 2 and all(
            isinstance(v, str) and IDENTIFIER.fullmatch(v) and v not in (".", "..") for v in params))
        query["versions"] = json.dumps(params, separators=(",", ":"))
    return urlencode(query)


def _grant(permissions, scopes):
    for scope in scopes:
        if not isinstance(permissions, dict) or permissions.get(scope) is not True:
            return scope
    return None


def _deny(scope):
    if scope not in ("directory", "file", "template", "dataset", "connection", "fields", "field", "schedule", "version", "permission"):
        raise Rejected("permission_denied")
    raise Rejected(("field" if scope == "fields" else scope) + "_forbidden")


def _project(op, body, fields, masks, limit):
    if "denied" in body:
        _deny(body["denied"])
    missing = _grant(body.get("permissions"), ACCESS[op])
    if missing:
        _deny(missing)
    rows, more = body.get("items"), body.get("has_more")
    require(isinstance(rows, list) and len(rows) <= limit and type(more) is bool, "invalid_response")
    result = {"has_more": more}
    items = []
    seen = set()
    if op in DATA:
        allowed = body.get("allowed_fields")
        if not (isinstance(allowed, list) and all(allowed.count(k) == 1 for k in fields)):
            _deny("fields")
    for row in rows:
        require(isinstance(row, dict), "invalid_response")
        if op in INDEX:
            if _grant(row.get("permissions"), ACCESS[op]):
                continue
            ident, name = row.get("id"), row.get("name")
            require(_text(ident) and IDENTIFIER.fullmatch(ident) and ident not in seen
                    and ident not in (".", "..") and _text(name), "invalid_response")
            seen.add(ident)
            item = {"id": INDEX[op] + ident, "name": name}
            if op == "templates":
                require(_text(row.get("directory")), "invalid_response")
                item["directory"] = row["directory"]
            items.append(item)
        elif op in DATA:
            require(all(k in row and _scalar(row[k]) for k in fields), "invalid_response")
            items.append({k: "***" if k.casefold() in masks else row[k] for k in fields})
        else:
            name = row.get("name")
            if row.get("allowed") is not True or not _field(name):
                continue
            require(name.casefold() not in seen and _text(row.get("type")), "invalid_response")
            seen.add(name.casefold())
            items.append({"name": name, "type": row["type"]})
    if op == "dataset_columns":
        require(_field(body.get("dataset_name")), "invalid_response")
        result["dataset_name"] = body["dataset_name"]
    result["rows" if op in DATA else "items"] = items
    return result


def _request(base, route, query, token, timeout):
    headers = {"Accept": "application/json", "Authorization": "Bearer " + token}
    status, mime, raw = read_transport.request_bytes(base, route + "?" + query, headers, timeout, MAX_BYTES)
    media = mime.partition(";")[0].strip().lower()
    if status == 401 or (status == 200 and media == "text/html"):
        raise Rejected("requires_login")
    if status == 403:
        denied = None
        if media == "application/json" and raw:
            try:
                denied = _decode(raw).get("denied")
            except (ValueError, Rejected, RecursionError):
                pass
        _deny(denied)
    require(status == 200, "service_error")
    require(media == "application/json" and len(raw) <= MAX_BYTES, "invalid_response")
    return _decode(raw)


def _fetch(op, resource, fields, params, limit, offset, timeout):
    require(_scoped_settings.get() is None, "unsupported")
    cfg = Settings.load()
    base, route, masks, plugin = _inventory(cfg, op)
    query = _args(op, resource, fields, params, limit, offset, timeout)
    token = cfg.online_token
    require(re.fullmatch(r"[!-~]{1,4096}", token), "requires_login")
    profile = None
    if op in platform_catalog.ACCESS:
        base_info, route_info, _, _ = _inventory(cfg, "platform_info")
        info = _request(base_info, route_info, "limit=1&offset=0", token, timeout)
        profile = platform_catalog.identity(info, plugin, op)
    body = _request(base, route, query, token, timeout)
    if profile is None:
        result = _project(op, body, fields, masks, limit)
    else:
        if "denied" in body:
            _deny(body["denied"])
        missing = _grant(body.get("permissions"), ACCESS[op])
        if missing:
            _deny(missing)
        result = platform_catalog.project(op, body, profile, limit, resource)
    require(token not in json.dumps(result, ensure_ascii=False), "invalid_response")
    return dict(ok=True, status="ok", source="online", limit=limit, offset=offset, **result)


def query(op, *, resource=None, fields=None, params=None, limit=50, offset=0, timeout=10):
    try:
        return _fetch(op, resource, fields, params, limit, offset, timeout)
    except Rejected as exc:
        code = exc.code
    except platform_catalog.Unavailable:
        code = "unsupported"
    except TimeoutError:
        code = "timeout"
    except (OSError, HTTPException):
        code = "service_error"
    except (TypeError, ValueError, RecursionError, OverflowError):
        code = "invalid_response"
    return dict(ok=False, code=code, status="not_verified" if code == "unsupported" else "error",
                source="online", requires_login=code == "requires_login")
