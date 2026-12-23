"""Advisory read-scope checks. Only declared writeback mappings can prove a conflict."""
from __future__ import annotations

import re

UNFILTERED = ("W101 未发现有效单据过滤条件。若用作填报明细，请按当前单据主键过滤并保留关联键，"
              "避免混入其他单据。全量字典或统计查询请独立使用。")
UNVERIFIED = "W102 未能静态核实填报查询的单据范围，请复核动态条件、联表和参数绑定。"
LINK = "W103 同一工作表中疑似主从键来源不同，请核对是否引用同一主键格或参数，并传 relations 明确关联。"
ORDER = "W104 疑似明细先于单头提交，请检查新增顺序。删除主从记录时须先处理明细。"


def _truth(node, exp):
    """Only prove simple tautologies. Unknown expressions never prove isolation."""
    if isinstance(node, exp.Paren):
        return _truth(node.this, exp)
    if isinstance(node, exp.And):
        return _truth(node.this, exp) and _truth(node.expression, exp)
    if isinstance(node, exp.Or):
        return _truth(node.this, exp) or _truth(node.expression, exp)
    return (isinstance(node, exp.Boolean) and node.this is True or
            isinstance(node, exp.EQ) and isinstance(node.this, exp.Literal) and node.this == node.expression)


def scope_warning(sql, *, bound=False):
    if not isinstance(sql, str) or not sql.strip():
        return None
    if len(sql) > 100_000 or not re.match(r'(?is)^\s*(select|with)\b', sql):
        return UNVERIFIED if bound else None
    from sqlglot import exp, parse
    from sqlglot.errors import SqlglotError
    try:
        cleaned = re.sub(r"\$\{[\w.]+\}", "__fr_bound_value__", sql)
        if re.search(r"\$\{", cleaned):
            return UNVERIFIED if bound else None
        statements = parse(cleaned, read="sqlite")
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            return UNVERIFIED if bound else None
        tree = statements[0]
        queries = list(tree.find_all(exp.Select))
        scoped = True
        for query in queries:
            if not any(t.find_ancestor(exp.Select) is query for t in query.find_all(exp.Table)):
                continue
            where = query.args.get('where')
            if not where or _truth(where.this, exp):
                # CTEs and derived tables may have a restrictive outer predicate.
                if len(queries) == 1 or query.parent is not None and isinstance(query.parent, exp.Union):
                    return UNFILTERED
                scoped = False
                continue
            if not any(isinstance(n, (exp.Placeholder, exp.Parameter)) or
                       isinstance(n, (exp.Literal, exp.Identifier)) and "__fr_bound_value__" in n.name
                       for n in where.walk()):
                scoped = False
        if bound and not scoped:
            return UNVERIFIED
    except (SqlglotError, RecursionError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return UNVERIFIED if bound else None
    return None


def changed_scope(before, after):
    """Catch silent semantic changes even when output aliases have been kept."""
    from ..xml_engine import _extract_sql_params
    if not before or not after or before.strip() == after.strip():
        return
    if set(_extract_sql_params(before)) - set(_extract_sql_params(after)):
        yield "W105 原查询的参数引用减少，请核对单号、上级筛选与权限范围，避免跨单取数。"
    if len(before) + len(after) > 200_000:
        return
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError

    def aggregate(sql):
        plain = re.sub(r"\$\{[\w.]+\}", "__fr_bound_value__", sql)
        tree = parse_one(plain, read="sqlite")
        return (isinstance(tree, exp.Select) and not tree.args.get('group')
                and any(f.find_ancestor(exp.Select) is tree and not f.find_ancestor(exp.Window)
                        for f in tree.find_all(exp.AggFunc)))
    try:
        if aggregate(before) and not aggregate(after):
            yield "W106 原查询的单行汇总已改变。仅沿用别名不能保证结果相同，请复核 MAX、SUM 等聚合和行数。"
    except (SqlglotError, RecursionError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return


def same_source(left, right):
    kind = left.get("source")
    return (kind in ("cell", "parameter") and kind == right.get("source")
            and bool(left.get(kind)) and left.get(kind) == right.get(kind))


def mapping_warnings(root, records):
    """Review only datasets actually bound to submit fields, not unrelated dictionaries."""
    queries = {d.get("name"): d.findtext("Query") for d in root.findall("TableDataMap/TableData")}
    seen = set()
    for record in records:
        items = [it for it in record["submitters"] if it["kind"] == "builtin" and it.get('keys')]
        for index, item in enumerate(items):
            for field in item["fields"]:
                for member in field.get("members") or [field]:
                    ds = member.get("dataset")
                    if ds not in queries or ds in seen:
                        continue
                    seen.add(ds)
                    hint = scope_warning(queries[ds], bound=True)
                    if hint:
                        yield f"{hint}（第 {record['index']+1} 张表，提交器 {index+1}，来源格 {member.get('cell')}）"
            if len(item["keys"]) < 2:
                continue
            for j, parent in enumerate(items):
                if j == index or parent.get("connection") != item.get("connection"):
                    continue
                if len(parent["keys"]) != 1 or parent["keys"][0] not in item["keys"]:
                    continue
                left = next((f for f in parent["fields"] if f.get("key")), None)
                right = next((f for f in item["fields"] if f["column"] == parent["keys"][0]), None)
                if left and right and not same_source(left, right):
                    yield LINK
                if j > index and parent.get("mode") in ("insert", "intelligent") and item.get("mode") in ("insert", "intelligent"):
                    yield ORDER
