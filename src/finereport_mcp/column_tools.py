"""CPT data-column tools: preflight one immutable source, publish one verified copy."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any

from lxml import etree as XML

from .cell_io import address, boolean, grid_cell, keys, named, number
from .cells import check_parent_cycle
from .column_edits import SCOPE, OutsideRequest, plan_cell
from .column_model import describe_column
from .column_refs import ReferenceConflict, references, validate_references
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .data_columns import _schema, canonical_xml
from .grid_engine import _grid, _sheet
from .storage import dump_xml, parse_xml, publish, unique
from .xml_engine import inspect_xml_bytes, next_version_viewlet
from .xml_validation import validate_xml_info


def _source(viewlet):
    cfg = Settings.load()
    src = resolve_viewlet_path(named(viewlet, "模板"), cfg, must_exist=True)
    if src.suffix.lower() != ".cpt":
        raise ValueError("数据列工具只支持 CPT")
    data = src.read_bytes()
    root = parse_xml(data)
    if root.tag != "WorkBook":
        raise ValueError("不是 CPT WorkBook")
    return cfg, src, data, root


def _location(root, sheet, block, coord):
    report = _sheet(root, sheet)
    if report is None:
        raise ValueError("没有工作表")
    index = number(block, 0, 2**31-1, integer=True)
    grid = _grid(report, index)
    cells = unique(grid.findall("CellElementList"), "单元格网格")
    return cells, {"sheet":report.get("name"), "block":index, "coord":address(coord)}


def fr_inspect_data_column(viewlet: str, coord: str, sheet: str | None = None, block: int = 0) -> dict:
    """读取 CPT 数据列、条件 AST、父格继承、自定义分组、两阶段排序、结果筛选与引用。
    raw_extensions 是只读摘要，不可写回。source_sha256 可在批量发布时校对源版本。"""
    cfg, src, data, root = _source(viewlet)
    cells, site = _location(root, sheet, block, coord)
    model = describe_column(grid_cell(cells, site["coord"]))
    fields = _schema(root, model["dataset"])
    deps = references(model, fields or ())
    partial = any(r["kind"] == "opaque" for r in deps)
    return {"ok":True, "source_viewlet":to_viewlet_relpath(src,cfg), **site, "source_sha256":sha256(data).hexdigest(),
            "status":"partial" if partial else "passed", "data_column":model, "dependencies":deps,
            "schema_proven": fields is not None, "warnings":["含只读结构或未解析公式"] if partial else []}


def _blocked(code, reason, **details):
    return {"ok":False, "status":"blocked", "code":code, "error":str(reason),
            "next_action":"检查冲突后重新读取源模板；本批未生成输出。", **details}


def _requests(root, operations, sheet, block):
    """Consolidate disjoint fields on the same cell; never silently take last writer."""
    if not isinstance(operations, list) or not 1 <= len(operations) <= 256:
        raise ValueError("批量操作需 1–256 个对象")
    grouped = {}
    for op in operations:
        keys(op, {"sheet","block","coord","changes"}, "批量操作")
        changes = op.get("changes")
        keys(changes, SCOPE, "变更")
        cells, site = _location(root, op.get("sheet",sheet), op.get("block",block), op.get("coord"))
        key = (cells,site["coord"])
        _, _, acc = grouped.setdefault(key, (cells,site,{}))
        if set(acc) & set(changes):
            raise ValueError("同一列存在重复变更：" + site["coord"])
        acc.update(changes)
    return list(grouped.values())


def _preflight(root, operations, sheet, block):
    planned, impact, warnings = [], [], []
    for cells, site, changes in _requests(root, operations, sheet, block):
        original = grid_cell(cells, site["coord"], create=True)
        edit = plan_cell(original, changes)
        planned.append((cells, original, edit, site))
    # No authorisation is inferred from the serialized candidate. Only cells
    # compiled from isolated source copies may be substituted in this workbook.
    for cells, original, edit, site in planned:
        cells.replace(original, edit.cell)
    for cells, original, edit, site in planned:
        if {"left_parent", "up_parent"} & edit.scopes:
            check_parent_cycle(cells, edit.cell)
        deps = validate_references(root, cells, site["coord"], edit.after, edit.scopes)
        warnings.extend(edit.warnings)
        if any(d["kind"] == "opaque" for d in deps):
            warnings.append(f"{site['coord']} 已保留未修改的只读组件")
        values = {k:{"before":edit.before.get(k),"after":v} for k, v in edit.after.items()
                  if k not in edit.before or edit.before.get(k) != v}
        impact.append({**site, "fields":sorted(edit.scopes), "changed":edit.changed,
                       "changes":values, "dependencies":deps})
    return impact, list(dict.fromkeys(warnings))


def _validate_candidate(root, target, cfg):
    # Freeze before serialization. A lossy XML writer or mutation at this point
    # must not authorize itself, including edits to an unrelated sheet or style.
    expected = canonical_xml(root)
    data = dump_xml(root).replace(b"\r\n",b"\n").replace(b"\r",b"\n")
    if canonical_xml(parse_xml(data)) != expected:
        raise OutsideRequest("回读候选模板存在未请求的 XML 差异")
    info = inspect_xml_bytes(target, data, cfg.reportlets_dir)
    if "error" in info:
        raise ValueError(info["error"])
    report = validate_xml_info(info, target, cfg)
    # No generated path or real preview claim before publication.
    validation = {key:report[key] for key in ("passed","hygiene","xml_semantics","sql_gates","js_gates",
                  "grid_logic","param_linkage","sql_simplicity","pagination","param_expressions") if key in report}
    if report.get("writeback") and not report["writeback"]["passed"]:
        validation["writeback"]=report["writeback"]
    validation.update(preview="not_verified", param_consistency=report["param_consistency"], status="passed" if report["passed"] else "blocked")
    return data, validation


def fr_manage_data_column_batch(viewlet: str, operations: list[dict[str, Any]], sheet: str | None = None,
                                block: int = 0, output_viewlet: str | None = None, dry_run: bool = False,
                                expected_source_sha256: str | None = None) -> dict:
    """CPT 数据列整批预检并只另存一次。每项 {coord,changes[,sheet,block]}，changes 同 fr_set_data_column。
    dry_run=true 仅返回影响和校验；发布可传预检得到的 expected_source_sha256 锁定源版本。
    任何引用、静态检查、源版本或请求外差异冲突均取消整批，不覆盖原件或已有文件。"""
    context = {"source_viewlet":viewlet}
    try:
        cfg, src, raw, root = _source(viewlet)
        rel, digest = to_viewlet_relpath(src, cfg), sha256(raw).hexdigest()
        context.update(source_viewlet=rel, source_sha256=digest)
        if expected_source_sha256 is not None and expected_source_sha256 != digest:
            return _blocked("P002", "源版本与预检不符", **context)
        output = next_version_viewlet(rel, cfg.reportlets_dir) if output_viewlet is None else named(output_viewlet)
        dst = resolve_viewlet_path(output, cfg)
        if dst.suffix.lower() != ".cpt" or dst.exists():
            return _blocked("P001", "目标必须为不存在的 CPT，拒绝覆盖", **context)
    except (OSError, ValueError, XML.XMLSyntaxError) as exc:
        return _blocked("P001", exc, **context)
    try:
        boolean(dry_run)
        impact, warnings = _preflight(root, deepcopy(operations), sheet, block)
        context.update(impact=impact, warnings=warnings)
        data, validation = _validate_candidate(root, dst, cfg)
        if any({"sort", "expanded_sort"}.intersection(item["fields"]) for item in impact):
            validation["sort_runtime"] = "not_verified"
            warnings.append("仅核对排序配置；排序结果和表头点击行为需授权预览确认")
        context["validation"] = validation
        if not validation["passed"]:
            return _blocked("V001", "未通过静态门禁", **context)
        if src.read_bytes() != raw:
            return _blocked("P002", "检查期间源文件已改变", **context)
        result = dict(ok=True, status="passed", dry_run=dry_run, changed=[i for i in impact if i["changed"]],
                      next_action="复核影响后传源哈希发布" if dry_run else "已另存；真实预览仍需授权", **context)
        if not dry_run:
            if resolve_viewlet_path(output,cfg) != dst:
                return _blocked("P001", "目标位置已改变", **context)
            publish(dst, data)
            result.update(output_viewlet=to_viewlet_relpath(dst,cfg), bytes_written=len(data))
        return result
    except ReferenceConflict as exc:
        return _blocked("D002", exc, conflicts=getattr(exc, "conflicts", []), **context)
    except OutsideRequest as exc:
        return _blocked("V001", exc, changed_outside_request=[{"field":str(exc)}], **context)
    except (ValueError, TypeError, XML.XMLSyntaxError, OverflowError) as exc:
        return _blocked("D001", exc, **context)
    except OSError as exc:
        return _blocked("P001", exc, **context)


def fr_set_data_column(viewlet: str, coord: str, spec: dict[str, Any], sheet: str | None = None,
                       block: int = 0, output_viewlet: str | None = None) -> dict:
    """仅修改指定数据列属性并另存。空格需 dataset 和 column；模式 list/group/summary；
    aggregation=sum/count/average/min/max；另可设 expand、left_parent/top_parent、conditions/logic、
    group、sort、expanded_sort、result_filter、result_formula。未指定的结构不动，拒绝覆盖原格公式。"""
    return fr_manage_data_column_batch(viewlet,[{"coord":coord,"changes":spec}],sheet,block,output_viewlet)


def fr_set_data_filter(viewlet: str, coord: str, conditions: list[dict[str, Any]], logic: str = "and",
                       sheet: str | None = None, block: int = 0, output_viewlet: str | None = None) -> dict:
    """替换数据过滤（非条件样式）。传 [{column,operator,value}]，value 可改为 parameter、parent、
    related:{dataset,column} 或 value_formula。也支持 {formula} 和嵌套 {conditions,logic}。[] 表示清除。"""
    return fr_set_data_column(viewlet,coord,{"conditions":conditions,"logic":logic},sheet,block,output_viewlet)


def fr_set_data_group(viewlet: str, coord: str, group: dict[str, Any], sheet: str | None = None,
                      block: int = 0, output_viewlet: str | None = None) -> dict:
    """group.mode 为 list、group、summary（可指定 aggregation）、formula 或 custom。
    custom 需 groups:[{display,conditions,logic}]，other=keep/discard/together。"""
    return fr_set_data_column(viewlet,coord,{"group":group},sheet,block,output_viewlet)


def fr_set_data_sort(viewlet: str, coord: str, rules: list[dict[str, Any]], stage: str = "data",
                     header: str | None = None, clickable: bool = False, sheet: str | None = None,
                     block: int = 0, output_viewlet: str | None = None) -> dict:
    """stage=data 时传 [{column,order}] 或单个 {formula,order}；expanded 用 [{coord,order}]，
    可设 header 及 clickable。order=asc/desc。空数组清除指定阶段，不影响另一阶段。"""
    if stage == "expanded":
        patch = {"expanded_sort":{"rules":rules,"header":header,"clickable":clickable}}
    elif stage == "data" and header is None and clickable is False:
        patch = {"sort":{"rules":rules}}
    else:
        return _blocked("D001", "stage 仅支持 data 或 expanded，只有后者可带表头")
    return fr_set_data_column(viewlet,coord,patch,sheet,block,output_viewlet)


def fr_set_result_filter(viewlet: str, coord: str, result_filter: dict[str, Any], sheet: str | None = None,
                         block: int = 0, output_viewlet: str | None = None) -> dict:
    """结果集筛选：kind=all 清除，top/bottom 需 count，odd/even 取奇偶项，
    serial 需 1 起算的 indices。不会覆盖 Result 值公式。"""
    return fr_set_data_column(viewlet,coord,{"result_filter":result_filter},sheet,block,output_viewlet)


TOOLS = (fr_inspect_data_column, fr_set_data_column, fr_set_data_filter, fr_set_data_group,
         fr_set_data_sort, fr_set_result_filter, fr_manage_data_column_batch)
