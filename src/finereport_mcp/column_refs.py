"""Field-level impact analysis for advanced DSColumn edits.

Read paths can be partial; writes must prove every newly introduced reference.
Formula support is intentionally a small, non-executing expression grammar.
No function lookup in user XML, SQL interpolation or JavaScript evaluation.
"""
from __future__ import annotations

import re

from .cell_io import address, coord_of
from .input_checks import InputIssue
from .chart_model import dependency_sites
from .column_model import describe_column
from .data_columns import _schema, parse_binding


class ReferenceConflict(ValueError):
    pass


class ProjectionConflict(ReferenceConflict, InputIssue):
    """Safe, bounded projection diagnostic; raw references are never interpolated."""

    def __init__(self, dataset, conflicts, names):
        self.conflicts = conflicts

        def label(value, fallback):
            if isinstance(value, str) and re.fullmatch(r"[^\W\d]\w{0,63}", value):
                return value
            return fallback

        def cell(site):
            ref = site.get("coord")
            return ref if isinstance(ref, str) and re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,9}",ref) else "引用处"

        entries = []
        for site in conflicts:
            field = site.get("column")
            if site["kind"] == "opaque":
                problem = "引用无法静态解析"
            elif not names:
                problem = "无法确认输出列"
            elif field not in names:
                problem = "缺少"
            else:
                problem = "列顺序已改变"
            detail = f"{cell(site)} {problem} {label(field,'关联字段')}"
            if detail not in entries:
                entries.append(detail)
            if len(entries) == 12:
                break
        suffix = f"（共 {len(conflicts)} 处）" if len(conflicts) > len(entries) else ""
        super().__init__(f"D002 数据集 {label(dataset,'dataset_name')} 的 SQL 变更会影响已有绑定，"
                         + "、".join(entries) + suffix +
                         "。请用 fr_check_dataset_dependencies 查看依赖，保留原字段、别名、汇总粒度和单据过滤。"
                         "更换 output_viewlet 不能解决此冲突")


# Function argument bounds for a deliberately finite pure-expression subset.
_FUNCTIONS = {
    "IF": (3, 3), "LEN": (1, 1), "ISNULL": (1, 1), "NOT": (1, 1), "ABS": (1, 1),
    "YEAR": (1, 1), "MONTH": (1, 1), "DAY": (1, 1), "INT": (1, 1), "TOINTEGER": (1, 1),
    "LOWER": (1, 1), "UPPER": (1, 1), "TRIM": (1, 1), "ROUND": (1, 2),
    "ROUNDUP": (1, 2), "ROUNDDOWN": (1, 2), "MIN": (1, 64), "MAX": (1, 64),
    "SUM": (1, 64), "AVERAGE": (1, 64), "COUNT": (1, 64), "AND": (1, 64),
    "OR": (1, 64), "INARRAY": (2, 2), "SPLIT": (2, 2), "LEFT": (2, 2), "RIGHT": (2, 2),
}
_TOKEN = re.compile(
    r'''(?P<literal>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
    r'''|(?P<number>\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?)'''
    r'''|(?P<current>\$\$\$)|(?P<parameter>\$[^\W\d]\w*)'''
    r'''|(?P<name>[^\W\d]\w*)|(?P<op>==|!=|<>|<=|>=|&&|\|\||[<>=()+*/%,.!-])''')
_CELL = re.compile(r"[A-Za-z]{1,3}[1-9]\d{0,9}")
_OPS = {"==","!=","<>","<=",">=","&&","||","<",">","=","+","-","*","/","%"}


def expression_refs(expression, dataset, columns=()):
    """Parse enough syntax to prove identifiers, not to evaluate a formula."""
    if not isinstance(expression, str) or not 1 <= len(expression) <= 4096:
        raise ReferenceConflict("公式为空或过长")
    value = expression.removeprefix("=").strip()
    tokens, i, refs = [], 0, []
    while i < len(value):
        if value[i].isspace():
            i += 1
            continue
        match = _TOKEN.match(value, i)
        if not match or len(tokens) >= 512 or value.startswith(("--", "/*", "//", "*/"), i):
            raise ReferenceConflict("公式含不受支持的标记、注释或占位符")
        tokens.append((match.lastgroup, match[0]))
        i = match.end()
    tokens.append(("end", ""))
    pos = 0

    def operand(depth):
        nonlocal pos
        if depth > 24:
            raise ReferenceConflict("公式嵌套过深")
        kind, token = tokens[pos]
        if kind == "end":
            raise ReferenceConflict("公式缺少操作数")
        pos += 1
        if token in ("!", "+", "-"):
            operand(depth + 1)
        elif token == "(":
            expr(depth + 1)
            if tokens[pos][1] != ")":
                raise ReferenceConflict("公式括号不完整")
            pos += 1
        elif kind == "parameter":
            refs.append(("parameter", dataset, token[1:]))
        elif kind == "current":
            refs.append(("current", dataset, token))
        elif kind == "name":
            if tokens[pos][1] == "(":
                bounds = _FUNCTIONS.get(token.upper())
                if not bounds:
                    raise ReferenceConflict("公式含未验证函数：" + token)
                pos += 1
                argc = 0
                if tokens[pos][1] != ")":
                    while True:
                        expr(depth + 1)
                        argc += 1
                        if tokens[pos][1] != ",":
                            break
                        pos += 1
                if tokens[pos][1] != ")" or not bounds[0] <= argc <= bounds[1]:
                    raise ReferenceConflict("公式函数括号或参数数量错误：" + token)
                pos += 1
            elif tokens[pos][1] == ".":
                if tokens[pos + 1][0] != "name":
                    raise ReferenceConflict("公式限定列名不完整")
                refs.append(("field", token, tokens[pos + 1][1]))
                pos += 2
            elif token.upper() in ("TRUE", "FALSE", "NULL", "NOFILTER"):
                pass
            elif _CELL.fullmatch(token) and token not in columns:
                refs.append(("cell", dataset, address(token)))
            else:
                refs.append(("field", dataset, token))
        elif kind not in ("literal", "number"):
            raise ReferenceConflict("公式需要字段、参数或标量")

    def expr(depth):
        nonlocal pos
        operand(depth)
        while tokens[pos][1] in _OPS:
            pos += 1
            operand(depth)

    expr(0)
    if tokens[pos][0] != "end":
        raise ReferenceConflict("公式有多余内容")
    return refs


def references(model, columns=()):
    """All uses, including references that are not dataset-name attributes."""
    ds, bound = model["dataset"], model["column"]
    refs = []

    def add(scope, role, kind, value, dataset=ds, **extra):
        if kind == "current":
            value, kind = bound, "field"
        name = {"field":"column", "parameter":"parameter", "cell":"target", "opaque":"reason"}[kind]
        refs.append({"scope":scope, "role":role, "kind":kind, "dataset":dataset, name:value, **extra})

    def expr(scope, role, value):
        try:
            matches = expression_refs(value, ds, columns)
        except (ValueError, TypeError) as exc:
            add(scope, role, "opaque", str(exc))
            return
        for kind, dataset, item in matches:
            add(scope, role, kind, item, dataset)

    def predicate(node, role):
        if not node:
            return
        if node.get("type") == "list":
            for child in node["conditions"]:
                predicate(child, role)
        elif "formula" in node:
            expr(role, role, node["formula"])
        elif "column" in node:
            index = {"column_index":node["column_index"]} if "column_index" in node else {}
            add(role, role, "field", node["column"], **index)
            if "related" in node:
                f = node["related"]
                add(role, "related", "field", f["column"], f["dataset"])
            if "parameter" in node:
                add(role, role, "parameter", node["parameter"])
            if "parent" in node:
                add(role, "parent_filter", "cell", node["parent"])
            for key in ("value_formula", "default_formula"):
                if key in node:
                    expr(role, role, node[key])

    add("binding","binding","field",bound)
    if model["aggregation"]:
        add("group","aggregation","field",bound, aggregation=model["aggregation"])
    predicate(model["filter"], "filter")
    for group in model["group"].get("groups", []):
        predicate(group["condition"], "group")
    if model["group"].get("formula"):
        expr("group", "group", model["group"]["formula"])
    for key in ("left", "up"):
        parent = model["parents"][key]
        if parent not in ("default", "none"):
            add(key + "_parent", "parent", "cell", parent)
    for field in ("sort", "expanded_sort"):
        sort = model[field]
        for rule in sort.get("rules", []):
            if "column" in rule:
                add(field, field, "field", rule["column"])
            else:
                add(field, field, "cell", rule["coord"])
        if sort.get("header"):
            add(field, "sort_header", "cell", sort["header"])
        if sort.get("legacy_formula"):
            expr(field, field, sort["legacy_formula"])
    for key in ("count_formula", "serial_formula"):
        if model["result_filter"].get(key):
            expr("result_filter", "result_filter", model["result_filter"][key])
    if isinstance(model["result_formula"], str):
        expr("result_formula", "result_formula", model["result_formula"])
    for raw in model["raw_extensions"]:
        add(raw["field"], raw["field"], "opaque", raw["path"])
    return refs


def parameters(root, dataset):
    declarations = (root.findall("Parameters/Parameter/Attributes") +
                    root.findall("ReportParameterAttr/Parameter/Attributes"))
    for td in root.findall("TableDataMap/TableData"):
        if td.get("name") == dataset:
            declarations.extend(td.findall("Parameters/Parameter/Attributes"))
    return {n.get("name") for n in declarations if n.get("name")}


def validate_references(root, cells, coord, model, scopes):
    binding_change = "binding" in scopes
    refs = references(model, _schema(root, model["dataset"]) or ())
    conflicts = []
    for ref in refs:
        if not binding_change and ref["scope"] not in scopes:
            continue
        kind, ds = ref["kind"], ref["dataset"]
        if kind == "opaque":
            conflicts.append(ref)
        elif kind == "parameter":
            if ref["parameter"] not in parameters(root, ds):
                conflicts.append(ref)
        elif kind == "cell":
            target = address(ref["target"])
            if (target == coord and ref["role"] not in {"expanded_sort"}
                    or sum(1 for c in cells.findall("C") if coord_of(c) == target) != 1):
                conflicts.append(ref)
        elif kind == "field":
            if ref["role"] == "aggregation" and not binding_change:
                # Switching an aggregate doesn't change the existing binding.
                continue
            fields = _schema(root, ds) or ()
            index = ref.get("column_index")
            if (ref["column"] not in fields or index is not None and
                    (index >= len(fields) or fields[index] != ref["column"])):
                conflicts.append(ref)
    if conflicts:
        error = ReferenceConflict(f"{coord} 的字段、条件或参数引用无法证明有效")
        error.conflicts = conflicts
        raise error
    return refs


def workbook_dependencies(root):
    """Return qualified sites for every data-column reference, with no 100-row cutoff."""
    schemas = {}
    result = []
    for sheet in root.findall("Report"):
        for block, grid in enumerate(sheet.findall("Block") or [sheet]):
            cells = grid.findall("CellElementList/C")
            by_coord = {coord_of(c):parse_binding(c.find("O")) for c in cells}
            for cell in cells:
                if cell.find("O[@t='CC']") is not None:
                    site = {"sheet":sheet.get("name"), "block":block, "coord":coord_of(cell)}
                    result.extend({**site, **ref} for ref in dependency_sites(cell))
                    continue
                if not parse_binding(cell.find("O")):
                    continue
                model = describe_column(cell)
                dataset = model["dataset"]
                if dataset not in schemas:
                    schemas[dataset] = _schema(root, dataset) or ()
                for ref in references(model, schemas[dataset]):
                    site = {"sheet":sheet.get("name"), "block":block, "coord":coord_of(cell)}
                    result.append({**site, **ref})
                    if ref["kind"] == "cell":
                        parent = by_coord.get(ref["target"])
                        if parent:
                            result.append({**site, "scope":ref["scope"], "role":ref["role"],
                                           "kind":"field", "dataset":parent[0], "column":parent[1],
                                           "via":ref["target"]})
    return result


def validate_projection(root, dataset, previous_sites):
    """Guard both CPT query editors with dependencies from the source, not the candidate."""
    names = _schema(root, dataset) or ()
    conflicts = []
    for site in previous_sites:
        if site["dataset"] != dataset:
            continue
        if site["kind"] == "opaque":
            conflicts.append(site)
        elif site["kind"] == "field":
            col, idx = site["column"], site.get("column_index")
            if col not in names or idx is not None and names.index(col) != idx:
                conflicts.append(site)
    if conflicts:
        raise ProjectionConflict(dataset, conflicts, names)


def validate_advanced_rebind(root, old_o, previous, binding):
    """Keep the legacy grid editor from invalidating advanced fields on a dataset switch."""
    if previous[0] == binding[0]:
        return
    old_fields = _schema(root, previous[0])
    if old_fields and old_fields == _schema(root, binding[0]) and (
            parameters(root, previous[0]) == parameters(root, binding[0])):
        # The legacy path also carries old vendor sort expressions verbatim.
        return
    cell = old_o.getparent()
    if cell is None or cell.getparent() is None:
        raise ReferenceConflict("数据列缺少可检查的所属网格")
    model = describe_column(cell)
    model["dataset"], model["column"] = binding
    validate_references(root, cell.getparent(), coord_of(cell), model,
                        {"group", "sort", "result_formula", "result_filter"})
