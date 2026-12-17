"""Strict response projections for the optional, pinned read-only adapter. No guessed API routes."""
from __future__ import annotations

import re

_ACCESS_TEMPLATE = ("directory", "template", "file")
ACCESS = {
    "platform_info": (),
    "platform_folders": ("directory",),
    "template_mount": _ACCESS_TEMPLATE,
    "permissions": (*_ACCESS_TEMPLATE, "permission"),
    "schedules": (*_ACCESS_TEMPLATE, "schedule"),
    "schedule_run": (*_ACCESS_TEMPLATE, "schedule"),
    "template_versions": (*_ACCESS_TEMPLATE, "version"),
}
_ID = re.compile(r"[\w-][\w.-]{0,127}")
_NAME = re.compile(r"[\w .()（）-]{1,180}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SECTIONS = {"template", "datasets", "parameters", "dependencies", "resources", "layout", "events"}


class Unavailable(ValueError):
    """Authorization metadata does not establish a trusted adapter context."""


def _valid(ok):
    if not ok:
        raise ValueError("Invalid platform response")


def _string(value, pattern=_ID):
    _valid(isinstance(value, str) and value.strip() == value and pattern.fullmatch(value))
    return value


def identity(info, plugin_version, op):
    operations = info.get("operations")
    if (info.get("plugin_version") != plugin_version or not isinstance(operations, list)
            or not 1 <= len(operations) <= 128 or op not in operations
            or not all(isinstance(x, str) and _ID.fullmatch(x) for x in operations)):
        raise Unavailable()
    return dict(platform_version=_string(info.get("platform_version")), plugin_version=_string(plugin_version),
                subject_id=_string(info.get("subject_id")))


def _run(row, resource):
    ident = "run:" + _string(row.get("id"))
    _valid(ident == resource)
    state = row.get("state")
    _valid(state in ("queued", "running", "succeeded", "failed", "cancelled", "skipped"))
    files = row.get("attachments", [])
    _valid(isinstance(files, list) and len(files) <= 50)
    attachments = []
    for meta in files:
        _valid(isinstance(meta, dict) and type(meta.get("size")) is int and 0 <= meta["size"] < 2**63)
        attachments.append(dict(name=_string(meta.get("name"), _NAME), size=meta["size"]))
    # Only a reason code may leave the adapter. Never return logs, exception messages, paths or URLs.
    reason = row.get("reason")
    return dict(id=ident, task_id="schedule:" + _string(row.get("task_id")), state=state,
                reason=_string(reason) if reason else None, attachments=attachments)


def _item(op, row, resource):
    if op in ("platform_folders", "template_mount"):
        return dict(id="folder:" + _string(row.get("id")), name=_string(row.get("name"), _NAME))
    if op == "permissions":
        _valid(type(row.get("granted")) is bool)
        return dict(subject=_string(row.get("subject")), action=_string(row.get("action")), granted=row["granted"])
    if op == "schedules":
        _valid(type(row.get("enabled")) is bool)
        return dict(id="schedule:" + _string(row.get("id")), name=_string(row.get("name"), _NAME),
                    enabled=row["enabled"])
    if op == "schedule_run":
        return _run(row, resource)
    if op != "template_versions":
        raise Unavailable()
    sections = row.get("sections", {})
    _valid(isinstance(sections, dict) and sections.keys() <= _SECTIONS)
    return dict(id=_string(row.get("id")), sha256=_string(row.get("sha256"), _DIGEST),
                sections={key: _string(val, _DIGEST) for key, val in sections.items()})


def project(op, body, profile, limit, resource):
    _valid(body.get("subject_id") == profile["subject_id"])
    rows, more = body.get("items"), body.get("has_more")
    _valid(isinstance(rows, list) and len(rows) <= limit and type(more) is bool)
    items, seen = [], set()
    for row in rows:
        _valid(isinstance(row, dict))
        grant = row.get("permissions")
        if not isinstance(grant, dict) or not all(grant.get(scope) is True for scope in ACCESS[op]):
            continue
        item = _item(op, row, resource)
        key = item["id"] if op != "permissions" else (item["subject"], item["action"])
        _valid(key not in seen)
        seen.add(key)
        items.append(item)
    if op == "schedule_run":
        _valid(len(items) == 1 and not more)
    return dict(items=items, has_more=more, platform_version=profile["platform_version"],
                plugin_version=profile["plugin_version"])
