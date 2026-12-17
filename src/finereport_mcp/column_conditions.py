"""Native FineReport data-column predicates. Never accept XML from a caller.

A JoinCondition is an edge, not a Boolean group: each entry carries its
connector. Mixed connectors (and a non-standard first connector) survive
round trips instead of being silently flattened to AND.
"""
from __future__ import annotations

import math

from lxml import etree as XML

from .cell_io import address, keys, named, number, put
from .xml_engine import parse_a1, to_a1

PREFIX = "com.fr.data.condition."
OPS = ("=", "!=", ">", ">=", "<", "<=", "starts_with", "not_starts_with",
       "ends_with", "not_ends_with", "contains", "not_contains", "in", "not_in",
       "is_null", "not_null")
LOGIC = {"and": "0", "or": "1"}
MAX_DEPTH, MAX_NODES = 12, 256
OPERANDS = {"value", "parameter", "parent", "related", "value_formula"}


def shape(node, attrs=(), children=(), *, text=False, repeat=()):
    """Any extension inside a replaceable object makes that object read-only."""
    if (node is None or set(node.attrib) - set(attrs)
            or (not text and (node.text or "").strip())
            or any(c.tag not in children or (c.tail or "").strip() for c in node)
            or any(len(node.findall(t)) > 1 for t in set(children) - set(repeat))):
        raise ValueError("结构包含未知属性、重复节点或混合文本")


def content(node):
    # The XML writer places a line feed before CDATA. Do not trim literal spaces.
    return (node.text or "").removeprefix("\n").replace("]A", "]")


def _scalar(node):
    shape(node, {"t"}, text=True)
    raw, kind = content(node), node.get("t", "")
    if kind in ("", "S"):
        return raw
    if kind in ("I", "L"):
        return int(raw)
    if kind in ("D", "F") and math.isfinite(float(raw)):
        return float(raw)
    if kind == "B" and raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    raise ValueError("未知比较值类型")


def _write_scalar(parent, value, kind=None):
    if type(value) is bool:
        tag, body = "B", str(value).lower()
    elif type(value) is int:
        tag = kind or ("I" if -(2**31) <= value < 2**31 else "L")
        bits = 63 if tag == "L" else 31
        if tag not in ("I", "L") or not -(2**bits) <= value < 2**bits:
            raise ValueError("整数类型或范围不符")
        body = str(value)
    elif type(value) is float and math.isfinite(value):
        tag, body = kind or "D", repr(value)
        if tag not in ("D", "F") or tag == "F" and abs(value) > 3.4028234e38:
            raise ValueError("非原生浮点数")
    elif isinstance(value, str) and len(value) <= 8192 and not value.startswith("\n"):
        tag, body = kind or "", value
        if tag not in ("", "S"):
            raise ValueError("非字符串标记")
    else:
        raise ValueError("比较值应为字符串、布尔值或有限数字")
    if kind is not None and tag != kind:
        raise ValueError("值和原生类型不一致")
    put(parent, "O", body)
    if tag:
        parent.find("O").set("t", tag)


def _read_formula(v):
    if (v.get("t"), v.get("class")) not in {("XMLable", "com.fr.base.Formula"), ("Formula", "Formula")}:
        raise ValueError("未知公式类型")
    shape(v, {"class", "t"}, {"Attributes"})
    attr = v.find("Attributes")
    shape(attr, text=True)
    return {"value_formula": content(attr).removeprefix("="),
            **({"legacy_formula": True} if v.get("t") == "Formula" else {})}


def _read_operand(compare):
    if len(compare) != 1:
        raise ValueError("比较对象不唯一")
    v = compare[0]
    if v.tag == "ColumnRow":
        shape(v, {"column", "row"})
        return {"parent": to_a1(int(v.get("column", "-1")), int(v.get("row", "-1")))}
    if v.tag == "Parameter":
        shape(v, (), {"Attributes", "O"})
        a = v.find("Attributes")
        shape(a, {"name"})
        result = {"parameter": named(a.get("name"))}
        default = v.find("O")
        if default is not None and default.get("t") in ("XMLable", "Formula"):
            formula = _read_formula(default)
            result["default_formula"] = formula["value_formula"]
            if formula.get("legacy_formula"):
                result["legacy_formula"] = True
        elif default is not None:
            result["default"] = _scalar(default)
            if v.find("O").get("t"):
                result["value_type"] = v.find("O").get("t")
        return result
    if v.tag in ("SimpleDSColumn", "AnDSColumn"):
        shape(v, {"dsName", "columnName"})
        result = {"related": {"dataset": named(v.get("dsName")), "column": named(v.get("columnName"))}}
        if v.tag == "AnDSColumn":
            result["legacy_related"] = True
        return result
    if v.tag == "O" and v.get("t") in ("XMLable", "Formula"):
        return _read_formula(v)
    if v.tag == "O":
        return {"value": _scalar(v), **({"value_type": v.get("t")} if v.get("t") else {})}
    raise ValueError("未知条件右值")


def read_common(node):
    shape(node, {"class"}, {"CNUMBER", "CNAME", "Compare"})
    name, index, compare = node.find("CNAME"), node.find("CNUMBER"), node.find("Compare")
    shape(name, text=True)
    shape(compare, {"op"}, {"SimpleDSColumn", "AnDSColumn", "O", "ColumnRow", "Parameter"})
    op = int(compare.get("op", "-1"))
    if not 0 <= op < len(OPS):
        raise ValueError("不支持的比较符")
    result = {"type": "common", "column": named(content(name)), "operator": OPS[op]}
    if index is not None:
        shape(index, text=True)
        result["column_index"] = number(int(content(index)), 0, 2**31 - 1, integer=True)
    if op < 14 or len(compare):
        result.update(_read_operand(compare))
    return result


def read_join(node, depth, budget):
    shape(node, {"join"}, {"Condition"})
    if node.get("join") not in ("0", "1"):
        raise ValueError("未知的连接逻辑")
    return ("or" if node.get("join") == "1" else "and",
            read_condition(node.find("Condition"), depth + 1, budget))


def read_condition(node, depth=0, budget=None):
    if node is None:
        raise ValueError("缺少条件")
    budget = [MAX_NODES] if budget is None else budget
    budget[0] -= 1
    if depth > MAX_DEPTH or budget[0] < 0:
        raise ValueError("条件过大")
    kind = node.get("class", "")
    if kind == PREFIX + "CommonCondition":
        return read_common(node)
    if kind == PREFIX + "FormulaCondition":
        shape(node, {"class"}, {"Formula"})
        formula = node.find("Formula")
        shape(formula, text=True)
        return {"type": "formula", "formula": named(content(formula), "公式")}
    if kind == PREFIX + "ListCondition":
        shape(node, {"class"}, {"JoinCondition"}, repeat={"JoinCondition"})
        pairs = [read_join(j, depth, budget) for j in node]
        joins = [j for j, _ in pairs]
        logic = joins[1] if len(joins) > 1 else "and"
        if len(set(joins[1:])) > 1:
            logic = "mixed"
        result = {"type": "list", "logic": logic, "conditions": [c for _, c in pairs]}
        if logic == "mixed" or joins and joins[0] == "or":
            result["joins"] = joins
        return result
    raise ValueError("只支持 CommonCondition、FormulaCondition、ListCondition")


def _write_formula(parent, value, legacy):
    tag = {"t": "Formula", "class": "Formula"} if legacy else {"t": "XMLable", "class": "com.fr.base.Formula"}
    put(XML.SubElement(parent, "O", tag), "Attributes", "=" + named(value, "公式").removeprefix("="))


def _write_operand(compare, term, operand):
    extra = {"value": {"value_type"}, "parameter": ({"default_formula", "legacy_formula"} if
             "default_formula" in term else {"default", "value_type"}),
             "related": {"legacy_related"}, "value_formula": {"legacy_formula"}}.get(operand, set())
    keys(term, {"type", "column", "column_index", "operator", operand, *extra}, "比较条件")
    for flag in ("legacy_formula", "legacy_related"):
        if flag in term and type(term[flag]) is not bool:
            raise ValueError("旧格式标记需要布尔值")
    value = term[operand]
    if operand == "value":
        _write_scalar(compare, value, term.get("value_type"))
    elif operand == "parent":
        col, row = parse_a1(address(value))
        XML.SubElement(compare, "ColumnRow", column=str(col), row=str(row))
    elif operand == "related":
        keys(value, {"dataset", "column"}, "关联列")
        tag = "AnDSColumn" if term.get("legacy_related") is True else "SimpleDSColumn"
        XML.SubElement(compare, tag, dsName=named(value.get("dataset")), columnName=named(value.get("column")))
    elif operand == "parameter":
        parameter = XML.SubElement(compare, "Parameter")
        XML.SubElement(parameter, "Attributes", name=named(value, "参数"))
        if "default_formula" in term:
            _write_formula(parameter, term["default_formula"], term.get("legacy_formula", False))
        else:
            _write_scalar(parameter, term.get("default", ""), term.get("value_type"))
    else:
        _write_formula(compare, value, term.get("legacy_formula", False))


def write_condition(term, depth=0, budget=None):
    budget = [MAX_NODES] if budget is None else budget
    budget[0] -= 1
    if not isinstance(term, dict) or depth > MAX_DEPTH or budget[0] < 0:
        raise ValueError("条件应为对象，最多 12 层、256 个节点")
    node = XML.Element("Condition")
    kind = term.get("type", "list" if "conditions" in term else "formula" if "formula" in term else "common")
    if kind == "formula":
        keys(term, {"type", "formula"}, "公式条件")
        node.set("class", PREFIX + "FormulaCondition")
        put(node, "Formula", named(term.get("formula"), "公式"))
    elif kind == "list":
        keys(term, {"type", "logic", "conditions", "joins"}, "组合条件")
        terms, logic = term.get("conditions"), term.get("logic", "and")
        if not isinstance(terms, list) or len(terms) > MAX_NODES or logic not in ("and", "or", "mixed"):
            raise ValueError("组合条件需数组和有效逻辑")
        joins = term.get("joins", (["and"] + [logic] * (len(terms)-1)) if terms else [])
        if (not isinstance(joins, list) or len(joins) != len(terms)
                or any(j not in ("and", "or") for j in joins)
                or logic != "mixed" and any(j != logic for j in joins[1:])):
            raise ValueError("连接逻辑冲突")
        node.set("class", PREFIX + "ListCondition")
        for join, child in zip(joins, terms):
            XML.SubElement(node, "JoinCondition", join=LOGIC[join]).append(
                write_condition(child, depth + 1, budget))
    elif kind == "common":
        node.set("class", PREFIX + "CommonCondition")
        if "column_index" in term:
            put(node, "CNUMBER", number(term["column_index"], 0, 2**31-1, integer=True))
        put(node, "CNAME", named(term.get("column"), "过滤字段"))
        op = term.get("operator")
        op = "=" if op == "==" else "!=" if op == "<>" else op
        if op not in OPS:
            raise ValueError("未知比较符")
        compare = XML.SubElement(node, "Compare", op=str(OPS.index(op)))
        operands = OPERANDS.intersection(term)
        if len(operands) == 1 and OPS.index(op) < 14:
            _write_operand(compare, term, operands.pop())
        elif not operands and OPS.index(op) >= 14:
            keys(term, {"type", "column", "column_index", "operator"})
        else:
            raise ValueError("比较值、父格、关联列、公式和参数必须唯一，判空不能传比较值")
    else:
        raise ValueError("未知条件类型")
    return node


def filter_node(terms, logic="and"):
    if not isinstance(terms, list) or logic not in ("and", "or"):
        raise ValueError("conditions 应为数组，logic 仅支持 and、or")
    if not terms:
        return None
    return write_condition(terms[0] if len(terms) == 1 else {"conditions": terms, "logic": logic})
