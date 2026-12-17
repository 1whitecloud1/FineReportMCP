"""Compile an allowlisted cell patch against a detached source cell."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from lxml import etree as XML

from .cell_io import address, child, coord_of, drop, keys, named
from .cells import EXPAND, PARENTS, SORT, apply_expanded_sort
from .column_conditions import filter_node
from .column_model import LEGACY_ORDER, custom_group, describe_column, result_selection
from .column_refs import ReferenceConflict
from .data_columns import (AGGREGATIONS, GROUP_PREFIX, build_ds_column, canonical_xml,
                           merge_grouping, parse_binding)

SCOPE = {
    "dataset":"binding", "column":"binding", "mode":"group", "aggregation":"group", "group":"group",
    "conditions":"filter", "logic":"filter", "sort":"sort", "expanded_sort":"expanded_sort",
    "result_filter":"result_filter", "result_formula":"result_formula",
    "expand":"expand", "left_parent":"left_parent", "top_parent":"up_parent",
}
_COMPONENT = {"filter":"Condition", "group":"RG", "result_filter":"SelectCount", "result_formula":"Result"}
_ORDER = ("Attributes","Complex","Condition","RG","SortFormula","cellSortAttr","SelectCount","Result","Parameters")


class OutsideRequest(ValueError):
    pass


@dataclass
class ColumnEdit:
    cell: XML._Element
    scopes: set[str]
    warnings: list[str]
    before: dict
    after: dict
    changed: bool


def _put(owner, tag, node):
    """Replace exactly one native subtree in situ; leave unknown siblings in order."""
    old = owner.find(tag)
    if old is not None:
        if (old.tail or "").strip() or len(owner.findall(tag)) != 1:
            raise ValueError("不能替换混合文本或重复节点：" + tag)
        if node is None:
            owner.remove(old)
        elif canonical_xml(old) != canonical_xml(node):
            node.tail = old.tail
            owner.replace(old, node)
    elif node is not None:
        later = _ORDER[_ORDER.index(tag)+1:]
        idx = next((i for i, sub in enumerate(owner) if sub.tag in later), len(owner))
        owner.insert(idx, node)


def _group(o, spec, old, warnings):
    explicit = "group" in spec
    if explicit and ("mode" in spec or "aggregation" in spec):
        raise ValueError("group 与 mode/aggregation 不能重复")
    group = spec["group"] if explicit else {k:spec[k] for k in ("mode","aggregation") if k in spec}
    if not isinstance(group, dict):
        raise ValueError("group 需要对象")
    mode = group.get("mode", old.get("mode", "summary" if "aggregation" in group else "list"))
    if explicit and mode in ("custom", "formula"):
        _put(o, "RG", custom_group(group))
        return
    keys(group, {"mode", "aggregation"}, "显示模式")
    if mode not in ("list", "group", "summary"):
        raise ValueError("普通模式限 list、group、summary；自定义分组请传 group")
    if "aggregation" in group and (mode != "summary" or group["aggregation"] not in AGGREGATIONS):
        raise ValueError("仅 summary 支持 sum/count/average/min/max")
    if old.get("mode") in ("custom", "formula", "continuous"):
        if not explicit:
            raise ValueError("必须明确指定 group 才能替换自定义分组")
        _put(o, "RG", XML.Element("RG", {"class":GROUP_PREFIX + "FunctionGrouper"}))
    warning = merge_grouping(o, mode, group.get("aggregation"))
    if warning:
        warnings.append(warning)


def _data_sort(o, sort):
    keys(sort, {"rules"}, "数据列排序")
    rules = sort.get("rules")
    if not isinstance(rules, list) or len(rules) > 64:
        raise ValueError("rules 需要最多 64 条排序")
    complex_node = o.find("Complex")
    if complex_node is not None:
        complex_node.attrib.pop("order", None)
    sort_node = formula = None
    if rules and isinstance(rules[0], dict) and "formula" in rules[0]:
        rule = rules[0]
        keys(rule, {"formula","order"})
        if len(rules) != 1 or rule.get("order", "asc") not in LEGACY_ORDER:
            raise ValueError("排序公式不能与其他排序混用")
        if complex_node is None:
            complex_node = XML.Element("Complex")
            _put(o, "Complex", complex_node)
        complex_node.set("order", LEGACY_ORDER[rule.get("order","asc")])
        formula = XML.Element("SortFormula")
        formula.text = XML.CDATA(named(rule["formula"], "排序公式").removeprefix("=").replace("]", "]A"))
    elif rules:
        sort_node = XML.Element("cellSortAttr")
        expressions = XML.SubElement(sort_node, "sortExpressions")
        seen = set()
        for rule in rules:
            keys(rule, {"column","order"}, "排序规则")
            col, order = named(rule.get("column"), "排序字段"), rule.get("order", "asc")
            if col in seen or order not in ("asc", "desc"):
                raise ValueError("排序字段重复或方向无效")
            seen.add(col)
            XML.SubElement(expressions, "cellSortExpression", sortArea=col, sortRule=SORT[order])
    _put(o, "SortFormula", formula)
    _put(o, "cellSortAttr", sort_node)


def _expand(cell, spec):
    if not {"expand","left_parent","top_parent","expanded_sort"}.intersection(spec):
        return
    exp = child(cell, "Expand")
    if "expand" in spec:
        value = spec["expand"]
        if value not in EXPAND:
            raise ValueError("expand 需要 none、vertical 或 horizontal")
        exp.attrib.pop("dir", None)
        if EXPAND[value] is not None:
            exp.set("dir", EXPAND[value])
    for name, attr in PARENTS:
        if name in spec:
            value = spec[name]
            exp.attrib.pop(attr, None)
            exp.attrib.pop(attr+"ParentDefault", None)
            if value != "default":
                exp.set(attr+"ParentDefault", "false")
                if value != "none":
                    exp.set(attr, address(value))
    if "expanded_sort" in spec:
        sort = spec["expanded_sort"]
        keys(sort, {"rules","header","clickable"}, "扩展后排序")
        if not isinstance(sort.get("rules"), list) or len(sort["rules"]) > 64:
            raise ValueError("rules 需要最多 64 条排序")
        # Resolve references only after the entire batch is compiled. A later
        # operation in the same batch may create a referenced data column.
        apply_expanded_sort(cell, sort["rules"], sort.get("header"), sort.get("clickable", False), address)


def _masked(cell, scopes, creating):
    """Independent ownership check against the pristine cell, not the writer's output."""
    clone = deepcopy(cell)
    o, exp = clone.find("O"), clone.find("Expand")
    if creating:
        drop(clone, "O")
    elif o is not None:
        if "binding" in scopes:
            attrs = o.find("Attributes")
            for key in ("dsName","columnName"):
                attrs.attrib.pop(key, None)
        for field, tag in _COMPONENT.items():
            if field in scopes:
                drop(o, tag)
        if "sort" in scopes:
            drop(o, "SortFormula", "cellSortAttr")
            complex_node = o.find("Complex")
            if complex_node is not None:
                complex_node.attrib.pop("order", None)
                if not complex_node.attrib and not len(complex_node) and not complex_node.text:
                    o.remove(complex_node)
    if exp is not None:
        if "expanded_sort" in scopes:
            exp.attrib.pop("order", None)
            drop(exp, "SortFormula", "cellSortAttr")
        if "expand" in scopes:
            exp.attrib.pop("dir", None)
        for attr in ("left", "up"):
            if attr + "_parent" in scopes:
                exp.attrib.pop(attr, None)
                exp.attrib.pop(attr+"ParentDefault", None)
        if not exp.attrib and not len(exp) and not exp.text:
            clone.remove(exp)
    return canonical_xml(clone)


def plan_cell(source, spec):
    keys(spec, SCOPE, "数据列")
    scopes = {SCOPE[k] for k in spec}
    if "logic" in spec and "conditions" not in spec:
        raise ValueError("logic 需要 conditions")
    cell = deepcopy(source)
    original = parse_binding(source.find("O"))
    creating = original is None
    warnings = []
    if creating:
        if source.find("O") is not None:
            raise ValueError("不能用数据列覆盖公式、普通内容或其他对象")
        ds, col = named(spec.get("dataset"), "数据集"), named(spec.get("column"), "字段")
        old = {}
        o = build_ds_column({"ds_col":{"ds":ds,"col":col}, "mode":"list"})
        cell.insert(0, o)
    else:
        old = describe_column(source)
        o = cell.find("O")
        ds, col = named(spec.get("dataset", original[0]), "数据集"), named(spec.get("column", original[1]), "字段")
        if original == (ds, col):
            scopes.discard("binding")
        else:
            if len(o.findall("Attributes")) != 1 or not all(original):
                raise ReferenceConflict("不能重绑未解析的序号列")
            attrs = o.find("Attributes")
            attrs.set("dsName", ds)
            attrs.set("columnName", col)
        opaque = {x["field"] for x in old["raw_extensions"]}
        if "column" in opaque or scopes & opaque or "binding" in scopes and opaque:
            raise ValueError("待替换的组件含只读扩展，不允许丢弃或重绑")
        if "binding" in scopes and o.find("Parameters") is not None and len(o.find("Parameters")):
            raise ReferenceConflict("旧列含参数映射，不能证明换列后仍然有效")
    if "filter" in scopes:
        _put(o, "Condition", filter_node(spec["conditions"], spec.get("logic","and")))
    if "group" in scopes:
        _group(o, spec, old, warnings)
    if "sort" in scopes:
        _data_sort(o, spec["sort"])
    if "result_filter" in scopes:
        _put(o, "SelectCount", result_selection(spec["result_filter"]))
    if "result_formula" in scopes:
        value = spec["result_formula"]
        result = None
        if value is not None:
            result = XML.Element("Result")
            result.text = XML.CDATA(named(value, "结果公式").replace("]", "]A"))
        _put(o, "Result", result)
    _expand(cell, spec)
    if _masked(source, scopes, creating) != _masked(cell, scopes, creating):
        raise OutsideRequest(f"{coord_of(source)} 出现未申请的字段变化")
    new = describe_column(cell)
    if old.get("raw_extensions", []) != new["raw_extensions"]:
        raise OutsideRequest("数据列扩展发生未授权变化或生成了无法读取的结构")
    if new["dataset"] != ds or new["column"] != col:
        raise OutsideRequest("目标数据列与请求不一致")
    if "aggregation" in spec and spec["aggregation"] != new["aggregation"]:
        raise OutsideRequest("汇总函数与请求不一致")
    if "mode" in spec and spec["mode"] != new["mode"]:
        raise OutsideRequest("显示方式与请求不一致")
    return ColumnEdit(cell, scopes, warnings, old, new, canonical_xml(source) != canonical_xml(cell))
