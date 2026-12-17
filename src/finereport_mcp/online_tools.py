"""v0.18: Explicit read-only online operations. Never search local templates as a fallback."""
from __future__ import annotations
from typing import Any
from .platform_client import query


def fr_list_online_templates(limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """只列授权的在线目录、模板与文件。离线或无已核实接口返回 unsupported，不回退本地。"""
    return query("templates", limit=limit, offset=offset, timeout=timeout_sec)


def fr_get_online_template_params(template_id: str, limit: int = 50, offset: int = 0,
                                  timeout_sec: int = 10) -> dict:
    """获取 online:ID 可见的模板参数名和类型，不返回默认值或凭据。"""
    return query("template_params", resource=template_id, limit=limit, offset=offset, timeout=timeout_sec)


def fr_list_online_datasets(limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """列获准使用的服务器数据集（server:ID），不读取本地同名表。"""
    return query("datasets", limit=limit, offset=offset, timeout=timeout_sec)


def fr_get_online_dataset_columns(dataset_id: str, limit: int = 50, offset: int = 0,
                                  timeout_sec: int = 10) -> dict:
    """读取 server:ID 可见字段名及类型；隐藏凭据列和无权字段。"""
    return query("dataset_columns", resource=dataset_id, limit=limit, offset=offset, timeout=timeout_sec)


def fr_run_online_template(template_id: str, fields: list[str], params: dict[str, Any] | None = None,
                           limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """只读获取 online:ID 的结果。传 1–32 列、1–200 行、1–20 秒；不能用于真实填报。"""
    return query("run_template", resource=template_id, fields=fields, params=params,
                 limit=limit, offset=offset, timeout=timeout_sec)


def fr_get_online_dataset_data(dataset_id: str, fields: list[str], params: dict[str, Any] | None = None,
                               limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """按平台授权有界读取 server:ID 数据；只返回明确请求且可见的字段，执行额外脱敏。"""
    return query("dataset_data", resource=dataset_id, fields=fields, params=params,
                 limit=limit, offset=offset, timeout=timeout_sec)


def fr_check_online_connection(limit: int = 50, offset: int = 0, timeout_sec: int = 10) -> dict:
    """检查已确认的只读连接清单接口，只返回可见连接 ID 和名称，不读取连接详情。"""
    return query("connections", limit=limit, offset=offset, timeout=timeout_sec)


def resolve_binding(root, spec):
    """Only an explicit server_dataset requests schema discovery; never trust caller-declared fields."""
    if not isinstance(spec, dict) or "server_dataset" not in spec:
        return spec, {}
    if "dataset" in spec or spec.get("source", "dataset") != "dataset":
        raise ValueError("服务器数据集不能混用本地来源")
    result = fr_get_online_dataset_columns(spec["server_dataset"], limit=200)
    if not result["ok"]:
        raise ValueError("无法验证服务器数据集：" + result["code"])
    if result["has_more"] or not result["items"]:
        raise ValueError("服务器数据集字段不完整")
    name = result["dataset_name"]
    if any(t.get("name", "").strip().casefold() == name.casefold()
           for t in root.findall("TableDataMap/TableData")):
        raise ValueError("服务器数据集与模板数据集重名，不能证明绑定目标")
    local = dict(spec, dataset=name)
    del local["server_dataset"]
    return local, {name: tuple(item["name"] for item in result["items"])}


TOOLS = (fr_list_online_templates, fr_get_online_template_params, fr_list_online_datasets,
         fr_get_online_dataset_columns, fr_run_online_template, fr_get_online_dataset_data,
         fr_check_online_connection)