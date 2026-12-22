"""Resolve SQL fields without executing user queries. Recognize FRDemo order grain."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
import re
import sqlite3

from ..config import Settings


@lru_cache(maxsize=4)
def _script_columns(path, stamp, size):
    from ..demo_snapshot import _CREATE, _COLUMN, _identifier

    def plain(token):
        return _identifier(token)[1:-1].replace('""', '"').casefold()

    result = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.startswith('INSERT INTO '):
                break
            ddl = _CREATE.fullmatch(line.rstrip('\n'))
            if ddl:
                items = [_COLUMN.match(p) for p in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', ddl[2])]
                if all(items):
                    result[plain(ddl[1])] = {plain(item[1]) for item in items}
    return result


def _columns(tables):
    path = Settings.load().demo_db
    if not path or not path.is_file() or not tables:
        return {}
    if path.suffix.lower() == '.script':
        stat = path.stat()
        return _script_columns(path, stat.st_mtime_ns, stat.st_size)
    from ..db_probe import _connect_sqlite_ro
    with closing(_connect_sqlite_ro(path)) as db:
        return {t: names for t in tables
                if (names := {r[0].casefold() for r in db.execute(
                    "SELECT name FROM pragma_table_xinfo(?)", (t,))})}


def _label(name):
    if re.fullmatch(r"[^\W\d]\w{0,47}(?:\.[^\W\d]\w{0,47})?", name):
        return name
    return "该标识符"


def database_error(exc):
    # Do not propagate paths, literal values, rendered parameters or full SQL.
    msg = str(exc).lower()
    for prefix, hint in (
        ("no such column:", "字段不存在，请用 fr_schema_columns 核对字段及子查询输出列"),
        ("ambiguous column name:", "字段名有歧义，请用表别名限定列"),
        ("no such table:", "表不存在，请用 fr_db_probe 查询当前库的 tables"),
        ("no such function:", "当前只读方言不支持该函数，请核对函数名和数据库方言"),
        ("misuse of aggregate", "聚合函数位置错误，请核对 GROUP BY 和 HAVING"),
    ):
        if msg.startswith(prefix):
            return "S17 " + hint
    if "syntax error" in msg or "incomplete input" in msg:
        return "S17 SQL 语法错误，请检查括号、逗号、子句顺序和当前方言"
    return "D003 只读查询未完成，请核对数据源可用性、参数绑定及方言"


@dataclass
class Relation:
    fields: set | None
    table: str = ""
    detail: bool = False


def _review(tree, metadata, local):
    from sqlglot import exp
    from sqlglot.optimizer.scope import Scope, traverse_scope

    results = {}
    complete = True
    for scope in traverse_scope(tree):
        query = scope.expression
        sources = {}
        for alias, (_, source) in scope.selected_sources.items():
            if isinstance(source, Scope):
                rel = results.get(id(source), Relation(None))
            else:
                table = source.name.casefold() if isinstance(source, exp.Table) and not source.db else ""
                rel = Relation(metadata.get(table), table, local and table == "订单明细")
            sources[alias.casefold()] = rel
            if rel.fields is None:
                complete = False
        if not isinstance(query, exp.Select):
            results[id(scope)] = Relation(None)
            complete = False
            continue
        headers = {a for a, r in sources.items() if r.table == "订单"}
        details = {a for a, r in sources.items() if r.detail}
        aliases = {e.alias.casefold() for e in query.selects if e.alias}
        parent = scope.can_be_correlated
        for col in scope.columns:
            if col.is_star or col.find_ancestor(exp.Select) is not query:
                continue
            name, alias = col.name.casefold(), col.table.casefold()
            label = _label((col.table + "." if alias else "") + col.name)
            if alias:
                if alias not in sources:
                    if parent or not sources:
                        complete = False
                        continue
                    return "S17", f"{label} 的表别名未声明，请核对 FROM 和 JOIN"
                rel = sources[alias]
                if rel.fields is None or name in rel.fields:
                    continue
                kind = "表" if rel.table else "子查询或 CTE"
                problem = f"{label} 不在{kind}的输出列中，请核对字段名及 SELECT 列表"
            else:
                if (name in aliases or parent or not sources or
                        any(r.fields is None for r in sources.values())):
                    continue
                found = sum(name in r.fields for r in sources.values())
                if found == 1:
                    continue
                if found > 1:
                    if any(j.args.get("using") or j.args.get("method") == "NATURAL"
                           for j in query.args.get("joins", [])):
                        continue
                    return "S17", f"{label} 存在于多张表，请用表别名限定字段"
                problem = f"{label} 不在来源表或子查询的输出列中，请用 fr_schema_columns 核对"
            if local and headers and name in ("运费", "运货费"):
                h = _label(sorted(headers)[0])
                problem += f"。订单表的字段为 {h}.运货费。先按订单ID汇总明细，再关联订单，避免重复累计运费"
            return "S17", problem

        if local and headers and details:
            for agg in query.find_all(exp.Sum, exp.Avg, exp.Count):
                if agg.find_ancestor(exp.Select) is not query:
                    continue
                distinct = isinstance(agg.this, exp.Distinct)
                for col in agg.find_all(exp.Column):
                    if col.table and col.table.casefold() not in headers:
                        continue
                    name = col.name.casefold()
                    if name == '运货费' or (isinstance(agg, exp.Count) and name == '订单id' and not distinct):
                        return "S18", ("订单与明细是一对多，汇总订单字段可能重复计数或累计运货费。"
                                       "先按订单ID汇总明细，再关联订单。订单数可用 COUNT(DISTINCT o.订单ID)，"
                                       "不同订单的运费可能相同，不能用 SUM(DISTINCT 运货费) 去重")

        fields = {v.casefold() for v in (scope.outer_columns or query.named_selects)}
        if query.is_star and not scope.outer_columns:
            fields.discard("*")
            for expr in query.selects:
                if not expr.is_star:
                    continue
                refs = [sources.get(expr.table.casefold())] if isinstance(expr, exp.Column) else sources.values()
                if not refs or any(r is None or r.fields is None for r in refs):
                    fields = None
                    break
                for ref in refs:
                    fields.update(ref.fields)
        group = query.args.get("group")
        single = (group and len(group.expressions) == 1 and isinstance(group.expressions[0], exp.Column)
                  and group.expressions[0].name.casefold() == "订单id")
        if query.args.get("distinct") and fields == {"订单id"}:
            single = True
        results[id(scope)] = Relation(fields, detail=bool(details and not single))
    return "", "checked" if complete else "partial"


def review_query(sql, *, local=True):
    """Return (failure code, safe detail) or ('', coverage). Skip uncertain dialects/macros."""
    if not sql or len(sql) > 100_000 or not re.match(r"(?is)^\s*(select|with)\b", sql):
        return "", "unverified"
    from sqlglot import parse, exp, ErrorLevel
    from sqlglot.errors import SqlglotError
    try:
        plain = re.sub(r"\$\{[\w.]+\}", "NULL", sql)
        if "$" + "{" in plain:
            return "", "dynamic"
        trees = parse(plain, read="sqlite", error_level=ErrorLevel.RAISE)
        if len(trees) != 1 or not isinstance(trees[0], exp.Query):
            return "", "unverified"
        tree = trees[0]
        tables = {t.name.casefold() for t in tree.find_all(exp.Table)}
        if len(tables) > 64:
            return "", "unverified"
        metadata = _columns(tables) if local else {}
        return _review(tree, metadata, local)
    except (SqlglotError, RecursionError, ValueError, TypeError, AttributeError, IndexError, KeyError,
            OSError, sqlite3.Error):
        return "", "unverified"
