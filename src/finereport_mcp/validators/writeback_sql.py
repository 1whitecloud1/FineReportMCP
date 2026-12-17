"""A closed bound-DML grammar for static writeback checks. Never executes a statement."""
from __future__ import annotations

import re

IDENT = r'[^\W\d]\w{0,127}'
TABLE = rf'{IDENT}(?:\.{IDENT})?'
VALUE = r'(?:\?|\$\{[A-Za-z_]\w{0,127}\})'
PAIR = rf'({IDENT})\s*=\s*({VALUE})'


def validate_bound_dml(sql, params):
    """Return one error, or None. No expressions, strings, comments or raw DDL.

    The legacy validator accepts declared ${name} tokens occupying a whole
    scalar slot. Generated statements always use positional bindings.
    """
    if len(sql)>65536 or not sql.strip():
        return '写回 SQL 为空或过长'
    body=sql.strip().removesuffix(';').strip()
    if any(word in body for word in (';', '--', '/*', '*/', '+', '||', "'", '"', '#')):
        return '写回仅允许一条参数化 DML，禁止注释、文本值及自由拼接'
    insert=re.fullmatch(rf'INSERT\s+INTO\s+{TABLE}\s*\(([^()]*)\)\s*VALUES\s*\(([^()]*)\)',body,re.I)
    assignments=[]
    if insert:
        names=[x.strip() for x in insert[1].split(',')]
        slots=[x.strip() for x in insert[2].split(',')]
        if len(names)!=len(slots) or not all(re.fullmatch(IDENT,v) for v in names):
            return 'INSERT 必须列名与参数一一对应'
        if not all(re.fullmatch(VALUE,v) for v in slots):
            return 'INSERT 仅允许独立的参数占位'
        assignments=names
    else:
        update=re.fullmatch(rf'UPDATE\s+{TABLE}\s+SET\s+(.+?)\s+WHERE\s+(.+)',body,re.I|re.S)
        delete=re.fullmatch(rf'DELETE\s+FROM\s+{TABLE}\s+WHERE\s+(.+)',body,re.I|re.S)
        if not (update or delete):
            return '写回只允许 INSERT、带键条件的 UPDATE 或 DELETE'
        where=update[2] if update else delete[1]
        if update:
            for pair in update[1].split(','):
                match=re.fullmatch(PAIR,pair.strip())
                if not match:
                    return 'SET 仅支持字段与绑定参数等值赋值'
                assignments.append(match[1])
        filters=[]
        for term in re.split(r'\s+AND\s+',where,flags=re.I):
            match=re.fullmatch(PAIR,term.strip())
            if not match:
                return 'WHERE 需要以 AND 连接的字段与绑定参数等值条件'
            filters.append(match[1].casefold())
        if len(set(filters))!=len(filters):
            return '键条件重复'
    if len({k.casefold() for k in assignments})!=len(assignments):
        return '写回字段重复'
    if params is None or not all(isinstance(p,str) and re.fullmatch(IDENT,p) for p in params):
        return '写回需要明确的参数清单'
    if '?' in body and ('${' in body or body.count('?')!=len(params)):
        return '禁止混用占位符，位置参数数量须匹配'
    return None
