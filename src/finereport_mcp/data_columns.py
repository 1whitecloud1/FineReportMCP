"""Shared CPT data-column inspection and update helpers.

The FineReport XML representation stores a data-column binding in an ``O``
element.  A binding is surrounded by optional condition, result-filter,
parameter, sort and extension nodes.  These helpers deliberately operate on
the existing element instead of rebuilding it, so callers can preserve nodes
that this package does not understand yet.
"""
from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from lxml import etree as XML

from .storage import parse_xml
from .tabular import fields as embedded_fields


DEFAULT_SUM = "aggregation defaulted to sum"
GROUP_PREFIX = "com.fr.report.cell.cellattr.core.group."
GROUP_CLASSES = {"list": "FunctionGrouper", "group": "FunctionGrouper", "summary": "SummaryGrouper"}
REFERENCE_TAGS = frozenset({"SimpleDSColumn", "AnDSColumn", "DSColumn", "Column"})
AGGREGATION_TO_CLASS = {
    "sum": "com.fr.data.util.function.SumFunction",
    "count": "com.fr.data.util.function.CountFunction",
    "average": "com.fr.data.util.function.AverageFunction",
    "min": "com.fr.data.util.function.MinFunction",
    "max": "com.fr.data.util.function.MaxFunction",
}
CLASS_TO_AGGREGATION = {v: k for k, v in AGGREGATION_TO_CLASS.items()}
AGGREGATIONS = frozenset(AGGREGATION_TO_CLASS)

KNOWN_COLUMN_CHILDREN = frozenset({
    "Attributes", "Condition", "Complex", "RG", "Parameters", "Result",
    "ResultFilter", "ResultSetFilter", "Dictionary", "cellSortAttr", "SortFormula", "SelectCount",
})


def _tag(node: Any) -> str:
    return str(getattr(node, "tag", "")).split("}")[-1]


def _text(node: Any) -> str:
    if node is None:
        return ""
    value = "".join(node.itertext()) if hasattr(node, "itertext") else (node.text or "")
    return value.strip().replace("]A", "]")


def xml_string(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, XML._Element):
        return XML.tostring(node, encoding="unicode", with_tail=False)
    import xml.etree.ElementTree as ET
    clone = deepcopy(node)
    clone.tail = None
    return ET.tostring(clone, encoding="unicode")


def canonical_xml(node: Any) -> str:
    """Sort attributes and ignore indentation; never trim literal or extension text."""
    if node is None:
        return ""
    if not isinstance(node.tag, str):
        return xml_string(node)
    clone = deepcopy(node) if isinstance(node, XML._Element) else parse_xml(xml_string(node))
    clone.tail = None

    def normalize(n, preserve=False):
        space = n.get("{http://www.w3.org/XML/1998/namespace}space")
        preserve = preserve if space is None else space == "preserve"
        if not preserve and len(n) and not (n.text or "").strip() and not any((ch.tail or "").strip() for ch in n):
            n.text = None
            for child in n:
                child.tail = None
        for child in n:
            if isinstance(child.tag, str):
                normalize(child, preserve)

    normalize(clone)
    try:
        return XML.tostring(clone, method="c14n", with_comments=True).decode("utf-8")
    except XML.C14NError:
        # Relative namespace URIs in legacy extensions are not C14N-compatible.
        for n in clone.iter():
            if isinstance(n.tag, str):
                items = sorted(n.attrib.items())
                n.attrib.clear()
                n.attrib.update(items)
        return xml_string(clone)


def parse_binding(o: Any) -> tuple[str, str] | None:
    if o is None or o.get("t") != "DSColumn":
        return None
    attrs = o.find("Attributes")
    if attrs is None:
        return "", ""
    return str(attrs.get("dsName", "")), str(attrs.get("columnName", ""))


def split_binding(value: Any) -> tuple[str, str]:
    if isinstance(value, str):
        if "." not in value:
            raise ValueError(f"ds_col 字符串格式须为 'ds_name.col_name': {value!r}")
        ds, col = value.split(".", 1)
    elif isinstance(value, dict):
        if (set(value) - {"ds", "dataset", "col", "column"}
                or any(a in value and b in value and value[a] != value[b]
                       for a, b in (("ds", "dataset"), ("col", "column")))):
            raise ValueError("ds_col 包含未知字段或别名冲突")
        ds = value.get("ds", value.get("dataset", ""))
        col = value.get("col", value.get("column", ""))
    else:
        raise ValueError(f"非法 ds_col 格式: {value!r}")
    if not isinstance(ds, str) or not isinstance(col, str):
        raise ValueError("ds_col 的数据集名和列名必须是字符串")
    ds, col = ds.strip(), col.strip()
    if not ds or not col:
        raise ValueError(f"ds_col 缺少数据集名或列名: {value!r}")
    return ds, col


def mode_from_o(o: Any) -> str | None:
    if parse_binding(o) is None:
        return None
    rg = o.find("RG")
    cls = str(rg.get("class", "")) if rg is not None else ""
    if cls.rsplit(".", 1)[-1] == "SummaryGrouper":
        return "summary"
    attr = rg.find("Attr") if rg is not None else None
    if attr is not None and attr.get("divideMode") == "1":
        return "list"
    return "group"


def aggregation_from_o(o: Any) -> str | None:
    if mode_from_o(o) != "summary":
        return None
    fn = o.find("RG/FN")
    if fn is None:
        return None
    raw = _text(fn)
    return CLASS_TO_AGGREGATION.get(raw, raw or None)


def _condition_refs(condition: Any, local_ds: str) -> tuple[list[dict[str, str]], bool]:
    """Prove the whole condition, not just the first readable reference."""
    refs = []
    unknown = False
    known_attrs = {
        "Condition": {"class"}, "CNAME": set(), "CNUMBER": set(), "Compare": {"op"},
        "JoinCondition": {"join"},
        "O": {"t"}, **{tag: {"dsName", "columnName"} for tag in REFERENCE_TAGS},
    }
    for n in condition.iter():
        if not isinstance(n.tag, str):
            continue
        tag = n.tag
        if (tag not in known_attrs or set(n.attrib) - known_attrs[tag]
                or (tag not in {"CNAME", "CNUMBER", "O"} and (n.text or "").strip())
                or (n is not condition and (n.tail or "").strip())):
            # A column list alone proves neither the scope of a parameter
            # nor a reference embedded in text or an unrecognised predicate.
            unknown = True
        if tag == "Condition":
            cls = n.get("class", "")
            if cls not in {"", "com.fr.data.condition.CommonCondition", "com.fr.data.condition.ListCondition"}:
                unknown = True
            if (n.text or "").strip() or (len(n) and not (n.findall("CNAME") or n.findall("JoinCondition")
                                                         or any(x.tag in REFERENCE_TAGS for x in n.iter()))):
                unknown = True
            if len(n.findall("CNAME")) > 1 or len(n.findall("CNUMBER")) > 1:
                unknown = True
        elif tag == "CNUMBER":
            if not re.fullmatch(r"[0-9]{1,9}", _text(n)) or n.getparent().find("CNAME") is None:
                unknown = True
        elif tag == "CNAME" or tag in REFERENCE_TAGS:
            ds = local_ds if tag == "CNAME" else n.get("dsName", "")
            col = _text(n) if tag == "CNAME" else n.get("columnName", "")
            if not ds or not col or len(n) or col.startswith(("=", "$")):
                unknown = True
            else:
                ref = {"dataset": ds, "column": col}
                if ref not in refs:
                    refs.append(ref)
        elif tag == "O" and (n.get("t", "") not in {"", "S", "I", "B", "D", "F", "L"}
                              or len(n) or _text(n).startswith(("=", "$")) or "${" in _text(n)):
            unknown = True
        elif tag in {"Compare", "JoinCondition"} and any(
                value.strip().startswith(("=", "$")) or "${" in value for value in n.attrib.values()):
            unknown = True
    return refs, unknown or (bool(len(condition)) and not refs)


def _condition_roots(o: Any) -> list[Any]:
    """Keep nested predicates under a supported root, flag unknown wrappers."""
    result = []
    if o is not None:
        for child in o:
            if _tag(child) == "Condition":
                result.append(child)
            elif len(child):
                result.extend(_condition_roots(child))
    return result


def condition_summary(o: Any) -> dict[str, Any]:
    conditions = _condition_roots(o)
    binding = parse_binding(o)
    refs = []
    unknown = len(conditions) > 1 or bool(conditions and conditions[0] is not o.find("Condition"))
    for condition in conditions:
        node = condition if isinstance(condition, XML._Element) else parse_xml(xml_string(condition))
        current, opaque = _condition_refs(node, binding[0] if binding else "")
        unknown |= opaque
        refs.extend(ref for ref in current if ref not in refs)
    nodes = [canonical_xml(c) for c in conditions]
    return {
        "present": bool(conditions), "count": len(conditions),
        "class": conditions[0].get("class") if conditions else None,
        "references": refs, "unknown_references": unknown,
        "xml": nodes[0] if nodes else None, "nodes": nodes,
    }


def _node_summary(o: Any, tags: set[str]) -> list[str]:
    values: list[str] = []
    for child in list(o) if o is not None else []:
        if _tag(child) in tags:
            values.append(canonical_xml(child))
    return values


def column_summary(cell: Any) -> dict[str, Any] | None:
    """Return a complete, JSON-safe summary for a CPT data-column cell."""
    o = cell.find("O") if cell is not None else None
    binding = parse_binding(o)
    if binding is None:
        return None
    expand = cell.find("Expand")
    parents = {
        "left": expand.get("left") if expand is not None else None,
        "up": expand.get("up") if expand is not None else None,
        "left_default": expand.get("leftParentDefault") if expand is not None else None,
        "up_default": expand.get("upParentDefault") if expand is not None else None,
    }
    sort_nodes = _node_summary(o, {"cellSortAttr", "SortFormula"})
    sort_nodes.extend(_node_summary(cell, {"cellSortAttr", "SortFormula"}))
    if expand is not None:
        sort_nodes.extend(_node_summary(expand, {"cellSortAttr", "SortFormula"}))
    params = _node_summary(o, {"Parameters"})
    result = _node_summary(o, {"Result", "ResultFilter", "ResultSetFilter", "SelectCount"})
    unknown = [
        {"tag": _tag(n), "xml": canonical_xml(n)}
        for n in (list(o) if o is not None else [])
        if _tag(n) not in KNOWN_COLUMN_CHILDREN
    ]
    extension_nodes = [
        canonical_xml(n) for n in (list(o) if o is not None else [])
        if _tag(n) not in {"Attributes", "Condition", "RG", "Parameters", "Result",
                           "ResultFilter", "ResultSetFilter", "Dictionary", "cellSortAttr"}
    ]
    rg = o.find("RG") if o is not None else None
    grouping_extension = None
    if rg is not None:
        normalized_rg = deepcopy(rg)
        normalized_rg.attrib.pop("class", None)
        for n in list(normalized_rg):
            if _tag(n) == "FN":
                normalized_rg.remove(n)
            elif _tag(n) == "Attr":
                n.attrib.pop("divideMode", None)
                if not n.attrib and not list(n) and not _text(n):
                    normalized_rg.remove(n)
        grouping_extension = canonical_xml(normalized_rg)
    return {
        "dataset": binding[0],
        "column": binding[1],
        "binding": f"{binding[0]}.{binding[1]}",
        "mode": mode_from_o(o),
        "aggregation": aggregation_from_o(o),
        "grouping": canonical_xml(rg) if rg is not None else None,
        "grouping_class": rg.get("class") if rg is not None else None,
        "function": _text(rg.find("FN")) if rg is not None else None,
        "filter": condition_summary(o),
        "result_filter": result,
        "dictionary": _node_summary(o, {"Dictionary"}),
        "parameters": params,
        "sort": sort_nodes,
        "grouping_extensions": grouping_extension,
        "extensions": extension_nodes,
        "parents": parents,
        "expand": (
            "vertical" if expand is not None and expand.get("dir") == "0" else
            "horizontal" if expand is not None and expand.get("dir") == "1" else "none"
        ),
        "unknown_nodes": unknown,
        "attributes_extensions": {
            key: value for key, value in (o.find("Attributes").attrib.items() if o.find("Attributes") is not None else [])
            if key not in {"dsName", "columnName"}
        },
        "attributes_nodes": [canonical_xml(n) for n in o.findall("Attributes/*")],
        "o_attributes": {key: value for key, value in o.attrib.items() if key != "t"},
        "complex": _node_summary(o, {"Complex"}),
    }


# A deliberately small *proof*, not a query executor or a best-guess SQL parser.
_IDENT = r'(?:[^\W\d]\w*|"[^"\r\n]+"|`[^`\r\n]+`|\[[^\]\r\n]+\])'
_FIELD = rf"(?:{_IDENT}\s*\.\s*)?{_IDENT}"
_SELECT_ITEM = re.compile(
    rf"(?:(?P<plain>{_FIELD})|(?P<aggregate>(?:sum|count|avg|min|max)\s*\(\s*(?:{_FIELD}|\*)\s*\)))"
    rf"(?:\s+AS\s+(?P<alias>{_IDENT}))?", re.I)


def _projection_items(body):
    """Split top-level fields only. Fail closed on unbalanced or unfamiliar quoting."""
    start = depth = 0
    for token in re.finditer(r"""'(?:''|[^'])*'|"[^"]*"|`[^`]*`|\[[^\]]*\]|[(),'"`\[\]\\]""",body):
        value = token[0]
        if value == '(':
            depth += 1
        elif value == ')':
            depth -= 1
            if depth<0:
                raise ValueError
        elif value == ',':
            if not depth:
                yield body[start:token.start()].strip()
                start = token.end()
        elif len(value)==1 or '\\' in value:
            raise ValueError
    if depth:
        raise ValueError
    yield body[start:].strip()


def _literal_condition(match):
    # Imported lazily because the binder also consumes column metadata.
    from .param_scenarios import _OPTIONAL, _FILTER
    opt = _OPTIONAL.fullmatch(match[1].strip())
    if opt and opt[1]==opt[4] and _FILTER.fullmatch(opt[3]+'?'+(opt[5] or '')):
        return ' AND 1=1 '
    return match[0]


def _union_all_columns(sql):
    """Only two fixed-width SELECTs with static scalar fields and explicit computed aliases."""
    if len(sql) > 32000 or re.search(r"(--|/\*|\*/|;)",sql):
        return None
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError
    try:
        plain = re.sub(r"'\$\{[^\W\d]\w*\}'", "'__fr_value__'", sql)
        if "$" + "{" in plain:
            return None
        tree = parse_one(plain, read="sqlite")
        if not isinstance(tree,exp.Union) or tree.args.get("distinct") is not False or tree.args.get("by_name"):
            return None
        left, right = tree.this, tree.expression
        if (not all(isinstance(q, exp.Select) for q in (left,right))
                or len(left.selects) != len(right.selects) or len(list(tree.find_all(exp.Select))) != 2):
            return None
        for q in (left, right):
            for item in q.selects:
                if q is left and not isinstance(item,(exp.Column,exp.Alias)):
                    return None
                if any(not isinstance(node,(exp.Alias,exp.Column,exp.Identifier,exp.Concat,exp.Cast,
                                             exp.CurrentTimestamp,exp.DataType,exp.Null,exp.Literal))
                       or "__fr_value__" in node.name for node in item.walk()):
                    return None
        names = tuple(item.alias_or_name for item in left.selects)
        if not names or any(not re.fullmatch(r"[^\W\d]\w*",name) for name in names):
            return None
        return names if len(set(n.casefold() for n in names)) == len(names) else None
    except (SqlglotError, ValueError, TypeError, AttributeError, RecursionError, IndexError, KeyError):
        return None


def _select_columns(sql: str) -> tuple[str, ...] | None:
    from .validators.native_sql import without_case_notes
    sql = without_case_notes(sql)
    match = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?(.+?)\s+FROM\s+\S", sql, re.I | re.S)
    if not match:
        return None
    if re.search(r"(?i)\bUNION\s+ALL\b", sql):
        return _union_all_columns(sql)
    # A scalar placeholder in a quoted predicate does not define a field.
    # Structural parameters, comments and compound queries remain unproven.
    remainder = re.sub(r"'\$\{[^\W\d]\w*\}'", "''", sql[match.end() - 1:])
    if '${' in remainder and len(remainder)<=32000:
        remainder = re.sub(r'\$\{([^{}]+)\}',_literal_condition,remainder)
    if re.search(r"(--|/\*|\*/|;|\$\{|\b(?:select|union|intersect|except)\b)", match[1] + " " + remainder, re.I):
        return None
    fields = []
    try:
        parts = list(_projection_items(match[1]))
    except ValueError:
        return None
    for part in parts:
        item = _SELECT_ITEM.fullmatch(part)
        if item and not (item["aggregate"] and not item["alias"]):
            name = item["alias"] or re.search(rf"({_IDENT})$", item["plain"])[1]
        else:
            # A computed scalar with a literal alias still exposes one known
            # column. Do not infer names for arbitrary expressions or stars.
            aliased = re.fullmatch(rf"(.+?)\s+AS\s+({_IDENT})",part,re.I|re.S)
            if not aliased:
                return None
            expr,name = aliased.groups()
            if not (re.fullmatch(rf'(?is)(?:COALESCE|NVL|ISNULL)\s*\(\s*(?:MAX|MIN|AVG|SUM|COUNT)\s*\(\s*{_FIELD}\s*\)\s*,\s*-?\d+(?:\.\d+)?\s*\)',expr)
                    or re.fullmatch(r'(?is)ROUND\s*\(.+\)(?:\s*/\s*\d+(?:\.\d+)?)?',expr)
                    or re.fullmatch(rf'(?is)CASE\s+(?:{_FIELD}\s+)?WHEN\s+.+\s+END',expr)
                    or re.fullmatch(rf"{_FIELD}\s*\|\|\s*'[^']*'\s*\|\|\s*{_FIELD}",expr)):
                return None
        fields.append(name[1:-1] if name[0] in '"`[' else name)
    return tuple(fields)


def _fvs_projection(sql):
    """Recognise named outer select columns only. Never infer a star or execute a query."""
    if len(sql)>32000 or re.search(r'(--|/\*|\*/|;|\$\{)',sql):
        return None
    from sqlglot import exp, parse
    from sqlglot.errors import SqlglotError
    try:
        trees=parse(sql)
        if len(trees)!=1 or not isinstance(trees[0],exp.Select):
            return None
        tree=trees[0]
        if any(isinstance(n,(exp.DML,exp.DDL,exp.Into,exp.SetOperation,exp.Unnest,exp.Lateral)) for n in tree.walk()):
            return None
        if not tree.find(exp.Table) or not tree.selects:
            return None
        if any(not isinstance(item,(exp.Column,exp.Alias)) or item.is_star
               or not re.fullmatch(r'[^\W\d]\w*',item.alias_or_name) for item in tree.selects):
            return None
        return tuple(item.alias_or_name for item in tree.selects)
    except (SqlglotError,ValueError,TypeError,RecursionError,IndexError,KeyError):
        return None


def _schema(root: Any, ds: str) -> tuple[str, ...] | None:
    tables = [t for t in root.findall("TableDataMap/TableData") if t.get("name") == ds]
    if len(tables) != 1:
        return None
    table = tables[0]
    if len(table.findall("ColumnNames")) + len(table.findall("Query")) != 1:
        return None
    if table.find("ColumnNames") is not None:
        columns, types = embedded_fields(table)
        if types and len(types) != len(columns):
            return None
        names = tuple(columns)
    else:
        query = table.find("Query")
        names = _select_columns(query.text or "") if not len(query) else None
        if not names and not len(query) and root.tag=='Duchamp':
            names = _fvs_projection(query.text or "")
    if not names or not all(names) or len({name.casefold() for name in names}) != len(names):
        return None
    return names


def dataset_fields(root: Any) -> dict[str, set[str] | None]:
    return {name: set(cols) if (cols := _schema(root, name)) else None
            for t in root.findall("TableDataMap/TableData") if (name := t.get("name"))}


def validate_binding(root: Any, ds: str, col: str) -> tuple[bool, str | None]:
    tables = [t for t in root.findall("TableDataMap/TableData") if t.get("name") == ds]
    if len(tables) != 1:
        return False, f"模板不存在数据集或存在重名数据集 {ds}"
    known = _schema(root, ds)
    if known is not None and col not in known:
        return False, f"数据集 {ds} 不存在字段 {col}"
    return True, None


class BindingConflict(ValueError):
    """Engine callers keep ValueError compatibility; MCP callers get structured D002."""

    def __init__(self, before, after, detail):
        self.conflict = {"before": before, "after": after, **detail}
        super().__init__("D002 条件引用无法证明有效: " + str(detail))


def validate_condition_references(old_o: Any, new_ds: str, root: Any) -> tuple[bool, dict[str, Any] | None]:
    summary = condition_summary(old_o)
    if not summary["present"]:
        return True, None
    old_ds, _ = parse_binding(old_o)
    refs = summary["references"]
    if summary["unknown_references"]:
        return False, {"reason": "unsupported_condition", "conflicting_fields": refs}
    conflicts = []
    for ref in refs:
        ds = new_ds if ref["dataset"] == old_ds else ref["dataset"]
        if ref["column"] not in (_schema(root, ds) or ()):
            conflicts.append({"dataset": ds, "column": ref["column"]})
    # If CNUMBER is present, its position must also remain meaningful. Merely
    # finding CNAME somewhere in a reordered result is not enough.
    old_columns, new_columns = _schema(root, old_ds), _schema(root, new_ds)
    for pos in old_o.findall("Condition//CNUMBER"):
        index = int(_text(pos))
        name = _text(pos.getparent().find("CNAME"))
        # Reordering is never inferred. On identical projections the legacy
        # ordinal can only be retained if the named column matches its exact
        # position or the equivalent one-based position. Otherwise fail closed.
        exact = (old_columns and new_columns and index < min(len(old_columns), len(new_columns))
                 and old_columns[index] == new_columns[index] == name)
        unchanged = (old_columns and old_columns == new_columns and 0 < index < len(old_columns)
                     and old_columns[index - 1] == name)
        if not (exact or unchanged):
            conflicts.append({"dataset": new_ds, "column": name, "position": index})
    if conflicts or (refs and new_columns is None):
        return False, {"reason": "missing_or_unproven_field", "conflicting_fields": conflicts or refs}
    return True, None


def build_ds_column(spec: dict[str, Any]):
    """Construct only a new binding. Existing O subtrees never take this path."""
    ds, col = split_binding(spec["ds_col"])
    mode = spec.get("mode", "summary" if "aggregation" in spec else "list")
    o = XML.Element("O", t="DSColumn")
    XML.SubElement(o, "Attributes", dsName=ds, columnName=col)
    XML.SubElement(o, "Complex")
    rg = XML.SubElement(o, "RG", {"class": GROUP_PREFIX + GROUP_CLASSES[mode]})
    if mode == "summary":
        XML.SubElement(rg, "FN").text = XML.CDATA(AGGREGATION_TO_CLASS[spec.get("aggregation", "sum")])
    elif mode == "list":
        XML.SubElement(rg, "Attr", divideMode="1")
    XML.SubElement(o, "Parameters")
    return o


def merge_grouping(o: Any, mode: str, aggregation: str | None = None) -> str | None:
    old_mode = mode_from_o(o)
    if mode == old_mode and aggregation is None:
        return None
    if aggregation is not None and (mode != "summary" or aggregation not in AGGREGATIONS):
        raise ValueError("aggregation 只适用于 summary，需为 sum/count/average/min/max")
    if len(o.findall("RG")) > 1:
        raise ValueError("分组设置不唯一，拒绝猜测")
    rg = o.find("RG")
    if rg is None:
        rg = XML.Element("RG")
        params = o.find("Parameters")
        o.insert(o.index(params) if params is not None else len(o), rg)
    if len(rg.findall("FN")) > 1 or len(rg.findall("Attr")) > 1:
        raise ValueError("分组属性或汇总函数不唯一")
    fn = rg.find("FN")
    if mode != old_mode or aggregation is not None:
        cls = rg.get("class", "")
        prefix = cls[:cls.rfind(".") + 1] if cls else GROUP_PREFIX
        if cls and (prefix not in {GROUP_PREFIX, "com.fr.report.cellElement.core."}
                    or cls != prefix + GROUP_CLASSES[old_mode]):
            raise ValueError("无法安全切换自定义分组模式")
    if mode != old_mode:
        rg.set("class", prefix + GROUP_CLASSES[mode])
        attr = rg.find("Attr")
        if mode == "list":
            if attr is None:
                attr = XML.SubElement(rg, "Attr")
            attr.set("divideMode", "1")
        elif attr is not None:
            attr.attrib.pop("divideMode", None)
            if not attr.attrib and not len(attr) and not _text(attr):
                rg.remove(attr)
        if old_mode == "summary" and fn is not None:
            if fn.attrib or len(fn) or _text(fn) not in CLASS_TO_AGGREGATION:
                raise ValueError("汇总函数含未知扩展，无法安全退出汇总")
            rg.remove(fn)
    if mode != "summary":
        return None
    if fn is not None and (len(fn) or (old_mode != "summary" and _text(fn) not in CLASS_TO_AGGREGATION)):
        raise ValueError("无法判定原分组函数归属")
    defaulted = mode != old_mode and aggregation is None and fn is None
    if fn is None:
        fn = XML.SubElement(rg, "FN")
    if aggregation is not None or defaulted:
        fn.text = XML.CDATA(AGGREGATION_TO_CLASS[aggregation or "sum"])
    return DEFAULT_SUM if defaulted else None


def merge_ds_column(old_o: Any, spec: dict[str, Any], root: Any) -> tuple[Any, list[str]]:
    """Patch explicitly requested fields and keep all unrelated XML in place."""
    previous = parse_binding(old_o)
    if "ds_col" not in spec and not previous:
        raise ValueError("mode/aggregation 需要已有数据列或显式 ds_col")
    binding = split_binding(spec["ds_col"]) if "ds_col" in spec else previous
    ds, col = binding
    warnings = []
    if previous != binding:
        valid, reason = validate_binding(root, ds, col)
        if not valid:
            if previous and _condition_roots(old_o):
                raise BindingConflict(previous, binding, {"reason": "missing_target_field",
                                      "conflicting_fields": [{"dataset": ds, "column": col}]})
            raise ValueError(reason)
    if previous is None:
        if spec.get("mode") == "summary" and "aggregation" not in spec:
            warnings.append(DEFAULT_SUM)
        return build_ds_column(spec), warnings
    if not all(previous) or len(old_o.findall("Attributes")) != 1:
        raise BindingConflict(previous, binding, {"reason": "ambiguous_source_binding", "conflicting_fields": []})
    if previous != binding:
        if _condition_roots(old_o):
            valid, conflict = validate_condition_references(old_o, ds, root)
            if not valid:
                raise BindingConflict(previous, binding, conflict)
            if previous[0] != ds:
                for node in old_o.find("Condition").iter():
                    if node.tag in REFERENCE_TAGS and node.get("dsName") == previous[0]:
                        node.set("dsName", ds)
            warnings.append("条件字段引用已按数据集字段清单核验")
        from .column_refs import ReferenceConflict, validate_advanced_rebind
        try:
            validate_advanced_rebind(root, old_o, previous, binding)
        except ReferenceConflict as exc:
            raise BindingConflict(previous, binding, {"reason": "unproven_advanced_reference",
                                  "conflicting_fields": getattr(exc, "conflicts", [])}) from exc
        attrs = old_o.find("Attributes")
        if ds != previous[0]:
            attrs.set("dsName", ds)
        if col != previous[1]:
            attrs.set("columnName", col)
    if "mode" in spec or "aggregation" in spec:
        warning = merge_grouping(old_o, spec.get("mode", mode_from_o(old_o)), spec.get("aggregation"))
        if warning:
            warnings.append(warning)
    return old_o, warnings
