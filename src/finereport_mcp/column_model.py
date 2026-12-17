"""FineReport data-column components, separated by XML owner.

Input sorting belongs to O, post-expansion sorting belongs to Expand. Result
is a value expression, NOT SelectCount. An opaque component may be retained
unchanged; it is never deserialized into an editable XML string.
"""
from __future__ import annotations

from hashlib import sha256

from lxml import etree as XML

from .cell_io import boolean, keys, named, number, put
from .cells import SORT
from .column_conditions import content, filter_node, read_condition, shape, write_condition
from .data_columns import (AGGREGATION_TO_CLASS, GROUP_PREFIX,
                           canonical_xml, parse_binding)

OTHER = {"together": "0", "discard": "1", "keep": "2"}
SELECT = {"top": "1", "bottom": "2", "odd": "3", "even": "4", "serial": "5"}
LEGACY_ORDER = {"asc": "1", "desc": "2"}
KNOWN = {"Attributes", "RG", "Complex", "Parameters", "Condition", "Result", "SelectCount",
         "SortFormula", "cellSortAttr"}


def _inverse(options, value):
    for name, code in options.items():
        if value == code:
            return name
    raise ValueError("未知选项")


def _bool(node, attr):
    return _inverse({True: "true", False: "false"}, node.get(attr, "false"))


def _read_group(rg):
    if rg is None:
        return {"mode": "group"}
    cls = rg.get("class", "")
    if cls.rpartition(".")[0] + "." not in (GROUP_PREFIX, "com.fr.report.cellElement.core."):
        raise ValueError("未知分组类")
    tag = cls.rsplit(".", 1)[-1]
    if tag == "SummaryGrouper":
        shape(rg, {"class"}, {"FN"})
        fn = rg.find("FN")
        shape(fn, text=True)
        return {"mode": "summary", "aggregation": _inverse(AGGREGATION_TO_CLASS, content(fn))}
    if tag == "FunctionGrouper":
        shape(rg, {"class"}, {"Attr", "Custom", "FC"})
        attr = rg.find("Attr")
        mode = "group"
        if attr is not None:
            shape(attr, {"divideMode"})
            mode = _inverse({"list": "1", "group": "0", "continuous": "2"}, attr.get("divideMode", "0"))
        if rg.find("Custom") is not None or rg.find("FC") is not None:
            custom, formula = rg.find("Custom"), rg.find("FC")
            shape(custom, {"isCustom"})
            shape(formula, text=True)
            if not _bool(custom, "isCustom"):
                raise ValueError("未启用的分组公式")
            return {"mode": "formula", "formula": content(formula), "divide": mode}
        return {"mode": mode}
    if tag != "CustomGrouper":
        raise ValueError("未知分组")
    shape(rg, {"class"}, {"Attr", "ConditionListGroup"}, repeat={"ConditionListGroup"})
    attr = rg.find("Attr")
    shape(attr, {"other", "odisplay", "more", "force"})
    result = {"mode": "custom", "other": _inverse(OTHER, attr.get("other", "0")),
              "more": _bool(attr, "more"), "force": _bool(attr, "force"), "groups": []}
    if "odisplay" in attr.attrib:
        result["other_display"] = attr.get("odisplay")
    for item in rg.findall("ConditionListGroup"):
        shape(item, (), {"Display", "Condition"})
        display = item.find("Display")
        shape(display, text=True)
        result["groups"].append({"display": content(display), "condition": read_condition(item.find("Condition"))})
    return result


def custom_group(spec):
    mode = spec.get("mode")
    if mode == "formula":
        keys(spec, {"mode", "formula", "divide"}, "分组公式")
        node = XML.Element("RG", {"class": GROUP_PREFIX + "FunctionGrouper"})
        divide = spec.get("divide", "group")
        if divide != "group":
            if divide not in ("list", "continuous"):
                raise ValueError("未知分组形式")
            XML.SubElement(node, "Attr", divideMode="1" if divide == "list" else "2")
        XML.SubElement(node, "Custom", isCustom="true")
        put(node, "FC", named(spec.get("formula"), "分组公式").removeprefix("="))
        return node
    keys(spec, {"mode", "other", "other_display", "groups", "more", "force"}, "自定义分组")
    groups, other = spec.get("groups"), spec.get("other", "discard")
    if (mode != "custom" or not isinstance(groups, list) or not 1 <= len(groups) <= 128
            or other not in OTHER):
        raise ValueError("需 1–128 条自定义分组，other 为 discard、keep 或 together")
    node = XML.Element("RG", {"class": GROUP_PREFIX + "CustomGrouper"})
    attr = XML.SubElement(node, "Attr", other=OTHER[other])
    if "other_display" in spec:
        if other != "together":
            raise ValueError("只有 together 可设其他组名")
        attr.set("odisplay", named(spec["other_display"], "其他组名"))
    for key in ("more", "force"):
        if key in spec:
            attr.set(key, boolean(spec[key]))
    seen = set()
    for item in groups:
        if not isinstance(item, dict):
            raise ValueError("每组需为对象")
        if "condition" in item:
            keys(item, {"display", "condition"})
            condition = write_condition(item["condition"])
        else:
            keys(item, {"display", "conditions", "logic"})
            condition = filter_node(item.get("conditions"), item.get("logic", "and"))
        display = named(item.get("display"), "分组名称")
        if condition is None or display in seen:
            raise ValueError("分组条件为空或分组名称重复")
        seen.add(display)
        item_node = XML.SubElement(node, "ConditionListGroup")
        put(item_node, "Display", display)
        item_node.append(condition)
    return node


def _read_selection(node):
    if node is None:
        return {"kind": "all"}
    shape(node, {"type", "count", "serial"})
    kind = _inverse(SELECT, node.get("type", "1"))
    obj = {"kind": kind}
    if kind in ("top", "bottom"):
        count = node.get("count", "")
        if count.isdecimal():
            obj["count"] = int(count)
        else:
            obj["count_formula"] = named(count, "数量公式")
    elif kind == "serial":
        serial = node.get("serial", "")
        if serial.startswith("="):
            obj["serial_formula"] = serial
        else:
            obj["indices"] = [int(v) for v in serial.split(",")]
    if ("count" in node.attrib and kind not in ("top", "bottom")
            or "serial" in node.attrib and kind != "serial"):
        raise ValueError("含额外筛选属性")
    return obj


def result_selection(spec):
    keys(spec, {"kind","count","indices","count_formula","serial_formula"}, "结果筛选")
    kind = spec.get("kind")
    if kind == "all":
        keys(spec, {"kind"})
        return None
    if kind not in SELECT:
        raise ValueError("结果筛选仅支持 all/top/bottom/odd/even/serial")
    node = XML.Element("SelectCount")
    if kind != "top":
        node.set("type", SELECT[kind])
    if kind in ("top", "bottom"):
        if "count_formula" in spec:
            keys(spec, {"kind", "count_formula"})
            node.set("count", "=" + named(spec["count_formula"], "数量公式").removeprefix("="))
        else:
            keys(spec, {"kind", "count"})
            node.set("count", str(number(spec.get("count"), 1, 2**31-1, integer=True)))
    elif kind == "serial":
        if "serial_formula" in spec:
            keys(spec, {"kind", "serial_formula"})
            node.set("serial", "=" + named(spec["serial_formula"], "序号公式").removeprefix("="))
        else:
            keys(spec, {"kind", "indices"})
            values = spec.get("indices")
            if not isinstance(values, list) or not 1 <= len(values) <= 4096:
                raise ValueError("indices 需 1–4096 个不重复的正整数")
            serial = [number(i, 1, 2**31-1, integer=True) for i in values]
            if len(set(serial)) != len(serial):
                raise ValueError("序号重复")
            node.set("serial", ",".join(map(str, serial)))
    else:
        keys(spec, {"kind"})
    return node


def _read_sort(parent, expanded):
    obj = {"rules": []}
    if parent is None:
        return obj
    owner = parent if expanded else parent.find("Complex")
    code = owner.get("order") if owner is not None else None
    formula, sort = parent.find("SortFormula"), parent.find("cellSortAttr")
    if formula is not None:
        shape(formula, text=True)
        obj["legacy_formula"] = content(formula)
    if code is not None:
        obj["legacy_order"] = _inverse(LEGACY_ORDER, code)
    if sort is None:
        return obj
    shape(sort, (), {"sortExpressions", "sortHeader"} if expanded else {"sortExpressions"})
    expressions, header = sort.find("sortExpressions"), sort.find("sortHeader")
    if expressions is not None:
        shape(expressions, (), {"cellSortExpression"}, repeat={"cellSortExpression"})
        for rule in expressions:
            shape(rule, {"sortArea", "sortRule"})
            obj["rules"].append({"coord" if expanded else "column": named(rule.get("sortArea")),
                                 "order": _inverse(SORT, rule.get("sortRule"))})
    if header is not None:
        shape(header, {"sortArea", "headerArea"}, {"sortItem"}, repeat={"sortItem"})
        obj.update(header=header.get("headerArea"), sort_area=header.get("sortArea"),
                   clickable=bool(len(header)))
        for item in header:
            shape(item, {"sortRule"}, {"FineColor"})
            _inverse(SORT, item.get("sortRule"))
            for color in item:
                shape(color, {"color", "hor", "ver"})
    return obj


def describe_column(cell):
    """Return an editable view plus opaque, fingerprinted, read-only components."""
    o, exp = cell.find("O"), cell.find("Expand")
    binding = parse_binding(o)
    if binding is None:
        raise ValueError("单元格不是数据列")
    opaque = []
    def extension(field, node, path):
        opaque.append({"field": field, "path": path, "read_only": True,
                       "sha256": sha256(canonical_xml(node).encode("utf-8")).hexdigest()})

    def read(field, owner, tags, decode):
        try:
            if owner is not None and any(len(owner.findall(t)) > 1 for t in tags):
                raise ValueError("重复节点")
            return decode()
        except (ValueError, TypeError, OverflowError):
            for tag in tags:
                for node in owner.findall(tag) if owner is not None else ():
                    extension(field, node, f"{owner.tag}/{tag}")
            return {"type": "opaque", "editable": False}

    if len(cell.findall("O")) != 1 or len(cell.findall("Expand")) > 1:
        extension("column", cell, "C")
    if set(o.attrib) - {"t"} or (o.text or "").strip():
        extension("column", o, "O")
    for node in o:
        if node.tag not in KNOWN or (node.tail or "").strip():
            field = "result_filter" if node.tag in ("ResultFilter", "ResultSetFilter") else "extension"
            extension(field, node, "O/" + (node.tag if isinstance(node.tag, str) else "comment"))
    for tag, permitted in (("Attributes", {"dsName", "columnName"}), ("Complex", {"order", "reselect"})):
        for node in o.findall(tag):
            if len(o.findall(tag)) != 1 or set(node.attrib)-permitted or len(node) or (node.text or "").strip():
                extension("binding" if tag == "Attributes" else "sort", node, "O/" + tag)
    if not all(binding):
        extension("binding", o, "O/Attributes")
    parents = {}
    for key in ("left", "up"):
        default = exp is None or exp.get(key + "ParentDefault") != "false"
        parents[key] = (exp.get(key) if exp is not None else None) or ("default" if default else "none")
        parents[key + "_inherited"] = default and parents[key] == "default"
    cond = o.find("Condition")
    group = read("group", o, ("RG",), lambda: _read_group(o.find("RG")))
    result = o.find("Result")
    def result_formula():
        if result is None:
            return None
        shape(result, text=True)
        return content(result)
    return {
        "dataset": binding[0], "column": binding[1], "mode": group.get("mode"),
        "aggregation": group.get("aggregation"), "group": group,
        "parents": parents, "expand": {None:"none", "0":"vertical", "1":"horizontal"}.get(
            exp.get("dir") if exp is not None else None, "unknown"),
        "filter": read("filter", o, ("Condition",), lambda: read_condition(cond) if cond is not None else None),
        "sort": read("sort", o, ("cellSortAttr","SortFormula","Complex"), lambda: _read_sort(o,False)),
        "expanded_sort": read("expanded_sort", exp, ("cellSortAttr","SortFormula"), lambda: _read_sort(exp,True)),
        "result_filter": read("result_filter", o, ("SelectCount",), lambda: _read_selection(o.find("SelectCount"))),
        "result_formula": read("result_formula", o, ("Result",), result_formula),
        "raw_extensions": opaque,
    }
