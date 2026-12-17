"""Platform reads and local-only intentions. There is no apply route, HTTP writer or scheduler here."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
import json
import re
from threading import Lock
from zipfile import BadZipFile

from lxml import etree as XML

from .package_manifest import collect, InvalidPackage
from .platform_client import query
from .report_links import LinkError


def fr_list_platform_folders(limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """仅通过核准的平台只读适配器列出可见目录。无清单或无授权时不回退本地。"""
    return query("platform_folders", limit=limit, offset=offset, timeout=timeout_sec)


def fr_get_template_mount(template_id: str, limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """按 online:ID 分页查询模板挂载的目录。"""
    return query("template_mount", resource=template_id, limit=limit, offset=offset, timeout=timeout_sec)


def fr_list_permissions(template_id: str, limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """查询 online:ID 的授权范围摘要，仅返回有权查看的主体、动作及是否获准。"""
    return query("permissions", resource=template_id, limit=limit, offset=offset, timeout=timeout_sec)


def fr_list_schedules(limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """分页列出获准读取的调度任务及启用状态，不触发执行。"""
    return query("schedules", limit=limit, offset=offset, timeout=timeout_sec)


def fr_get_schedule_run(run_id: str, timeout_sec: int = 10) -> dict:
    """按 run:ID 查任务状态、失败原因码和输出附件元数据，不返回链接或下载。"""
    return query("schedule_run", resource=run_id, limit=1, timeout=timeout_sec)


def fr_get_template_versions(template_id: str, limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """分页查询 online:ID 获准读取的版本及摘要哈希。"""
    return query("template_versions", resource=template_id, limit=limit, offset=offset, timeout=timeout_sec)


def fr_diff_template_versions(template_id: str, before: str, after: str, timeout_sec: int = 10) -> dict:
    """比较同一模板两个特定版本的内容哈希和分区哈希；未返回的分区不宣称相同。"""
    result = query("template_versions", resource=template_id, params=[before, after], limit=2, timeout=timeout_sec)
    if not result["ok"]:
        return result
    items = {v["id"]: v for v in result["items"]}
    if result["has_more"] or set(items) != {before, after}:
        return dict(ok=False, status="not_verified", code="version_unavailable", source="online")
    a, b = items[before], items[after]
    lhs, rhs = a["sections"], b["sections"]
    different = a["sha256"] != b["sha256"]
    changed = sorted(k for k in lhs.keys() & rhs.keys() if lhs[k] != rhs[k])
    if changed and not different:
        return dict(ok=False, status="blocked", code="inconsistent_hashes", source="online")
    return dict(ok=True, source="online", status="ok", before=a["sha256"], after=b["sha256"],
                different=different, changed_sections=changed,
                compared_sections=sorted(lhs.keys() & rhs.keys()),
                unavailable_sections=sorted(lhs.keys() ^ rhs.keys()))


# This bounded, process-local replay guard stores digests only. Not an apply ledger.
_INTENTS = OrderedDict()
_LOCK = Lock()
_ID = re.compile(r"[\w-][\w.-]{0,127}")


def _identifier(value, prefix=""):
    if not isinstance(value, str) or not value.startswith(prefix) or not _ID.fullmatch(value[len(prefix):]):
        raise InvalidPackage("invalid_request")
    return value


def _blocked(code):
    return dict(ok=False, code=code, status="blocked", platform_changed=False, write_enabled=False,
                next_action="修正请求或核对来源。未写入平台，不删除、不自动恢复任何已有对象。")


def _prepare(operation, template_id, request_id, key, payload):
    try:
        _identifier(request_id)
        _identifier(key)
        _identifier(template_id, "online:")
        action = dict(operation=operation, template_id=template_id, **payload())
        canonical = json.dumps(action, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        if len(canonical) > 2 * 1024**2:
            raise InvalidPackage("manifest_limit")
        plan = sha256(canonical).hexdigest()
        key_hash = sha256(key.encode()).hexdigest()
        with _LOCK:
            prior = _INTENTS.get(key_hash)
            if prior and prior != plan:
                return _blocked("idempotency_conflict")
            _INTENTS[key_hash] = plan
            _INTENTS.move_to_end(key_hash)
            if len(_INTENTS) > 2048:
                _INTENTS.popitem(last=False)
        return dict(ok=True, status="not_verified", local_preflight="passed", platform="not_verified",
                    write_enabled=False, platform_changed=False, request_id=request_id,
                    plan_sha256=plan, idempotency_sha256=key_hash, replayed=prior is not None, **action,
                    next_action="仅本地预检。请逐项核对目标、依赖和权限；未开通平台写入。失败时核对原版本，不自动删除。")
    except InvalidPackage as exc:
        return _blocked(str(exc))
    except LinkError as exc:
        return dict(**_blocked("invalid_subreport"), diagnostic=exc.details)
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OSError, OverflowError,
            RecursionError, BadZipFile, XML.XMLSyntaxError, RuntimeError):
        return _blocked("invalid_package")


def fr_prepare_publish(viewlet: str, template_id: str, request_id: str, idempotency_key: str) -> dict:
    """本地核验 CPT/FVS 文件包、子报表、资源与依赖，目标用 online:ID。只预检、不上传。"""
    return _prepare("publish", template_id, request_id, idempotency_key, lambda: {"manifest": collect(viewlet)})


def fr_prepare_mount(template_id: str, folder_id: str, request_id: str, idempotency_key: str) -> dict:
    """单独预检 online:ID 到 folder:ID 的挂载意图，不授权、不创建、不写入。"""
    return _prepare("mount", template_id, request_id, idempotency_key,
                    lambda: {"folder_id": _identifier(folder_id, "folder:")})


def fr_prepare_schedule(template_id: str, name: str, frequency: str, time_utc: str,
                        request_id: str, idempotency_key: str) -> dict:
    """仅预检单个 daily 或 weekdays 任务，时间用 UTC HH:MM；不触发任务或邮件、FTP、短信。"""
    def intent():
        if (not isinstance(name, str) or not re.fullmatch(r"[\w .（）()-]{1,80}", name) or not name.strip()
                or frequency not in ("daily", "weekdays") or not isinstance(time_utc, str)
                or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time_utc)):
            raise InvalidPackage("invalid_schedule")
        return dict(name=name, frequency=frequency, time_utc=time_utc, external_delivery=False)
    return _prepare("schedule", template_id, request_id, idempotency_key, intent)


TOOLS = (fr_list_platform_folders, fr_get_template_mount, fr_list_permissions, fr_list_schedules,
         fr_get_schedule_run, fr_get_template_versions, fr_diff_template_versions,
         fr_prepare_publish, fr_prepare_mount, fr_prepare_schedule)
