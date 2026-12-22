"""Public diagnostics consist of schema paths and fixed hints, never exception text."""
from __future__ import annotations


class InputIssue(ValueError):
    """Only use with server-defined paths, indexes and static, safe messages."""


def _named(value):
    return isinstance(value, str) and bool(value.strip())


def normalize_build(spec):
    """Accept unambiguous shorthand without modifying the caller's request or its hash."""
    if not isinstance(spec, dict):
        raise InputIssue("spec 应为 JSON 对象")
    out = dict(spec)
    if spec.keys() - {"datasets", "cells", "page", "header_tree", "charts", "param_panel",
                      "col_widths", "row_heights", "sheet_name"}:
        raise InputIssue("spec 存在未知字段。可用 datasets、cells、page、header_tree、charts、"
                         "param_panel、col_widths、row_heights、sheet_name")
    for key in ("datasets", "cells", "charts"):
        if key in spec and not isinstance(spec[key], list):
            raise InputIssue(f"spec.{key} 应为对象数组")
    for key in ("page", "param_panel", "header_tree"):
        if key in spec and spec[key] is not None and not isinstance(spec[key], dict):
            raise InputIssue(f"spec.{key} 应为对象")
    if not any(spec.get(k) for k in ("header_tree", "cells", "charts")):
        raise InputIssue("spec 至少需要 cells、header_tree 或 charts")
    names = set()
    datasets = []
    for i, raw in enumerate(spec.get("datasets", [])):
        path = f"spec.datasets[{i}]"
        if not isinstance(raw, dict) or not _named(raw.get("name")) or not _named(raw.get("sql")):
            raise InputIssue(f"{path} 需要非空字符串 name 和 sql")
        if raw.keys() - {"name", "sql", "kind", "params", "database_name", "allow_placeholders"}:
            raise InputIssue(f"{path} 只支持 name、sql、kind、params、database_name、allow_placeholders")
        if raw.get("kind", "sql") != "sql":
            raise InputIssue(f"{path}.kind 仅支持 sql，其他类型请用 fr_create_dataset")
        if "database_name" in raw and not _named(raw["database_name"]):
            raise InputIssue(f"{path}.database_name 应为非空连接名")
        if type(raw.get("allow_placeholders", False)) is not bool:
            raise InputIssue(f"{path}.allow_placeholders 应为布尔值")
        name = raw["name"].strip()
        if name in names:
            raise InputIssue(f"{path}.name 重复")
        names.add(name)
        ds = dict(raw, name=name)
        params = raw.get("params")
        if params is not None:
            if not isinstance(params, list):
                raise InputIssue(f'{path}.params 需要数组，如 ["banji"] 或 [{{"name":"banji","default":""}}]')
            seen = set()
            ds["params"] = []
            for j, p in enumerate(params):
                if isinstance(p, str):
                    p = {"name": p}
                at = f"{path}.params[{j}]"
                if (not isinstance(p, dict) or not _named(p.get("name")) or p.keys() - {"name", "default"}
                        or isinstance(p.get("default"), (dict, list))):
                    raise InputIssue(f'{at} 应为非空参数名或 {{"name":"banji","default":""}}')
                key = p["name"].strip()
                if key in seen:
                    raise InputIssue(f"{at} 参数名重复")
                seen.add(key)
                ds["params"].append({"name": key, "default": str(p.get("default", ""))})
        datasets.append(ds)
    out["datasets"] = datasets
    cells = []
    for i, raw in enumerate(spec.get("cells", [])):
        path = f"spec.cells[{i}]"
        if not isinstance(raw, dict):
            raise InputIssue(f"{path} 需要包含 coord 的对象")
        cell = dict(raw)
        if "dataset" in cell or "column" in cell:
            if "ds_col" in cell or not all(_named(cell.get(k)) for k in ("dataset", "column")):
                raise InputIssue(f'{path} 请成对传 dataset 和 column，或单独传 ds_col="ds1.CLASSNO"')
            cell["ds_col"] = {"ds": cell.pop("dataset"), "col": cell.pop("column")}
        cells.append(cell)
    out["cells"] = cells
    panel = spec.get("param_panel") or {}
    rows = panel.get("rows")
    if rows is not None:
        if not isinstance(rows, list):
            raise InputIssue("spec.param_panel.rows 应为控件二维数组")
        for i, row in enumerate(rows):
            if not isinstance(row, list) or any(not isinstance(w, dict) or not _named(w.get("name")) for w in row):
                raise InputIssue(f'spec.param_panel.rows[{i}] 需要控件数组，如 [{{"name":"banji","type":"text"}}]')
    return out
