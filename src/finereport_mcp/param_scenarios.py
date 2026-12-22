"""Bounded, parameterized tests over an isolated local FRDemo snapshot, never a remote DSN."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import math
import re
import sqlite3
import time

from .business_audit import Panel, Review, linkage
from .cell_io import text
from .cpt_changes import source
from .db_probe import _connect_sqlite_ro, assert_readonly
from .input_checks import InputIssue
from .param_model import ARRAY, kind
from .param_values import ReturnFormat
from .validators.native_sql import without_case_notes

_LIMIT = 5000
# This is a small grammar, not an evaluator. Only literal optional predicates and
# scalar / list placeholders are supported. Anything else stays unverified.
_TOKEN = re.compile(r"""'\$\{([\w]+)\}'|\$\{([^{}]*)\}""")
_OPTIONAL = re.compile(
    r'if\s*\(\s*len\s*\(\s*(\w+)\s*\)\s*==?\s*0\s*,\s*"(\s*(?:and\s+1\s*=\s*0)?)"\s*,'
    r'\s*"([^"]*)"\s*\+\s*(\w+)(?:\s*\+\s*"([^"]*)")?\s*\)', re.I)
_FILTER = re.compile(r"""\s*and\s+(\w+(?:\.\w+)*)\s*(?:(=)\s*('?)[?]\3|in\s*\(\s*('?)[?]\4\s*\))\s*""", re.I)
_NESTED_IN = re.compile(
    r'\$\{(\s*if\s*\(\s*len\s*\(\s*(\w+)\s*\)\s*==?\s*0\s*,\s*"\s*"\s*,'
    r'\s*"\s*and\s+\w+(?:\.\w+)*\s+in\s*\(\s*)\$\{(\w+)\}(\s*\)"\s*\)\s*\})', re.I)
_FUNCTIONS = {'sum', 'count', 'avg', 'max', 'min', 'coalesce', 'ifnull', 'nullif', 'length',
              'trim', 'lower', 'upper', 'round', 'abs', 'substr', 'like', 'date', 'strftime'}


class Unsupported(Exception):
    """Only fixed, non-sensitive reasons go to the client."""


def _model_in(query):
    # Only model a literal same-name numeric IN. Never recursively expand expressions.
    def replace(m):
        if m[2] != m[3]:
            return m[0]
        return '${' + m[1] + '"+' + m[2] + '+"' + m[4]
    return _NESTED_IN.sub(replace, query)


def expressions(queries, panel=None):
    """Compatibility with the bounded binder, independent of native preview."""
    review = Review()
    checked = modeled = 0
    for ds, sql in queries.items():
        for match in _NESTED_IN.finditer(sql):
            if match[2] == match[3]:
                modeled += 1
                review.add('PX01', '字符串内嵌套占位符，快照只模拟其意图。数字字典请改用同名参数拼接 IN 列表并在帆软预览',
                           dataset=ds, parameter=match[2], example='" AND 字段 IN ("+' + match[2] + '+")"')
        query = _model_in(sql)
        if '${' in _TOKEN.sub('', query):
            review.add('PX02', '占位符嵌套或未闭合，无法安全解释', dataset=ds)
        for m in _TOKEN.finditer(query):
            checked += 1
            expr = (m[1] or m[2]).strip()
            opt = _OPTIONAL.fullmatch(expr)
            if opt:
                name, empty, prefix, value, suffix = opt.groups('')
                filt = _FILTER.fullmatch(prefix+'?'+suffix)
                if not filt or name != value:
                    review.add('PX03', '空值判断与取值须同名，条件限等值或 IN', dataset=ds, parameter=name)
                    continue
                if m.start() and query[m.start()-1].isalnum() and any(s and s[0].isalnum() for s in (prefix,empty)):
                    review.add('PX04', 'AND 与前面的 SQL 缺少分隔空格', dataset=ds, parameter=name)
                multi = not filt[2]
                quoted = bool(filt[3] or filt[4])
            elif re.fullmatch(r'\w+', expr):
                name, quoted = expr, bool(m[1])
                multi = bool(re.search(r'(?i)\bIN\s*\(\s*$', query[:m.start()]))
            else:
                review.add('PX05', '超出本地模拟语法，需用原生引擎核验', warn=True, dataset=ds)
                continue
            if panel and name in panel.widgets and kind(panel.widgets[name]) in ARRAY:
                try:
                    fmt = ReturnFormat.read(panel.widgets[name])
                    valid = multi and _valid_format(fmt, quoted)
                except ValueError:
                    valid = False
                if not valid:
                    review.add('PX06', '多选控件需要匹配引号和分隔符的 IN 条件', dataset=ds, parameter=name)
    result = review.result(checked=checked, modeled_nested_in=modeled, preview='not_verified')
    status = 'failed' if review.failed else 'not_verified' if review.warnings else 'passed'
    return dict(result, status=status, passed=status=='passed')


def _valid_format(fmt, quoted):
    allowed = [('', "','", '')] if quoted else [('', ',', ''), ("'", "','", "'")]
    return not fmt.is_array and (fmt.start, fmt.delimiter, fmt.end) in allowed


def _authorizer(action, arg1, arg2, db, trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and db == 'main' and not (arg1 or '').lower().startswith('sqlite_'):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in _FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _bind(query, values, formats):
    if len(query) > 32000:
        raise Unsupported('单条查询超过 32000 字符')
    query = without_case_notes(query)
    if not re.match(r'(?i)^\s*select\b', query) or re.search(r'--|/\*|[?;]', query.rstrip().removesuffix(';')):
        raise Unsupported('仅支持单条只读 SELECT，仅允许规定格式的 CASE 保留理由注释')
    query = _model_in(query)
    args = []
    def replace(match):
        expr = (match[1] or match[2]).strip()
        optional = _OPTIONAL.fullmatch(expr)
        if optional:
            name, empty, prefix, value, suffix = optional.groups('')
            filt = _FILTER.fullmatch(prefix + '?' + suffix)
            if not filt or value != name:
                raise Unsupported('只识别同名参数的可选等值或 IN 条件')
            quoted, multi = bool(filt[3] or filt[4]), not filt[2]
        elif re.fullmatch(r'\w+', expr):
            name, quoted = expr, bool(match[1])
            multi = bool(re.search(r'(?i)\bIN\s*\(\s*$', query[:match.start()]))
        else:
            raise Unsupported('存在未支持的帆软公式，未执行该表达式')
        if name not in values:
            raise Unsupported('存在其他参数，无法隔离为双层联动')
        items = values[name]
        if not items and optional:
            return empty
        if len(items) > 1 and not multi:
            raise Unsupported('多选值需要 IN 条件')
        fmt = formats.get(name)
        if fmt and multi:
            if not _valid_format(fmt, quoted):
                raise Unsupported('多选返回格式与 IN 不一致，请检查数组、引号和分隔符')
            if fmt.delimiter == ',' and not quoted and any(not isinstance(v, (float, int)) for v in items):
                raise Unsupported('文本键不能直接拼成无引号的数字 IN 列表')
        if not quoted and any(isinstance(v, str) for v in items) and not (fmt and fmt.start == fmt.end == "'"):
            raise Unsupported('未提供文本引号，无法确认执行语义')
        args.extend(items or [''])
        placeholders = ','.join('?' for _ in items or [''])
        return prefix.replace("'", '') + placeholders + suffix.replace("'", '') if optional else placeholders

    sql = _TOKEN.sub(replace, query)
    if '$' in sql:
        raise Unsupported('存在未支持的占位符')
    return assert_readonly(sql), args


def _values(db, sql, columns, params, formats):
    statement, args = _bind(sql, params, formats)
    cur = db.execute(statement, args)
    if len(cur.description) > 128:
        raise Unsupported('查询超过 128 列，请缩小结果范围')
    names = [c[0].casefold() for c in cur.description]
    if any(not c or names.count(c.casefold()) != 1 for c in columns):
        raise Unsupported('结果中缺少唯一的键列，请核对字典、主数据集和 parent_column、child_column')
    indexes = [names.index(c.casefold()) for c in columns]
    rows = cur.fetchmany(_LIMIT + 1)
    if len(rows) > _LIMIT:
        raise Unsupported('单次查询结果超过 5000 行，未按截断结果验收')
    result = []
    for row in rows:
        keys = tuple(row[i] for i in indexes)
        for key in keys:
            if (not isinstance(key, (str, int, float)) or isinstance(key, float) and not math.isfinite(key)
                    or isinstance(key, str) and (not key.strip() or len(key) > 256)):
                raise Unsupported('键存在空值或不支持的类型，无法自动验证')
        result.append(keys)
    return result


def configure_snapshot(db):
    db.execute('PRAGMA query_only=ON')
    db.execute('PRAGMA trusted_schema=OFF')
    if hasattr(db, 'setlimit'):
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
    db.execute('BEGIN')
    deadline = time.monotonic() + 8
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
    db.set_authorizer(_authorizer)


def _run(db, panel, parent, child, dataset, columns, max_parents, require_parent, review, cases):
    configure_snapshot(db)
    upper, lower = panel.dicts[parent], panel.dicts[child]
    multi = kind(panel.widgets[child]) in ARRAY
    formats = {child: ReturnFormat.read(panel.widgets[child])} if multi else {}

    def rows(ds, fields, p=None, ids=()):
        return _values(db, panel.sql[ds], fields, {parent: [] if p is None else [p], child: list(ids)}, formats)

    def keys(spec, p=None):
        pairs = rows(spec['dataset'], [spec['key'], spec['value']], p)
        found = [r[0] for r in pairs]
        if len(set(pairs)) > len({str(label).strip() for _, label in pairs}):
            review.add('T09', '字典显示值无法区分不同实际值，请用 fr_check_dictionary_quality 定位', warn=True,
                       dataset=spec['dataset'])
        if len(set(found)) != len(found):
            review.add('T01', '字典实际值重复，请检查去重和类型转换', dataset=spec['dataset'])
        return list(dict.fromkeys(found))

    parents = keys(upper)
    if not parents:
        raise Unsupported('上级字典为空，没有可供验证的样本')
    blank_keys = keys(lower)
    blank = Counter(rows(dataset, columns))
    cases.append(dict(scenario='empty', rows=sum(blank.values()), choices=len(blank_keys)))
    if require_parent and blank_keys:
        review.add('T02', '要求先选上级，但上级为空时下级仍有选项')
    if not require_parent and (not blank or not blank_keys):
        review.add('T03', '空选未返回数据或下级选项，请核对空参规则')
    set_parents, available = set(parents), set(blank_keys)
    if not require_parent and any(p not in set_parents or k not in available for p, k in blank):
        review.add('T04', '空选数据有字典外的键')
    previous = None
    tested_multi = False
    for index, p in enumerate(parents[:max_parents], 1):
        choices = keys(lower, p)
        current = Counter(rows(dataset, columns, p))
        expected = Counter({k: n for k, n in blank.items() if k[0] == p})
        cases.append(dict(scenario='parent', index=index, choices=len(choices), rows=sum(current.values())))
        if (not choices or not current or any(a != p for a, b in current)
                or set(choices) != {b for a, b in current} or (blank and current != expected)):
            review.add('T05', '选上级后字典与明细键集、行数或所属上级不一致', index=index)
        for n, label in ((1, 'single'), (2, 'multi')):
            if len(choices) < n or n == 2 and not multi:
                continue
            selected = choices[:n]
            actual = Counter(rows(dataset, columns, p, selected))
            wanted = Counter({k: count for k, count in current.items() if k[1] in selected})
            cases.append(dict(scenario=label, index=index, rows=sum(actual.values()), selected=n))
            if not actual or actual != wanted or {k[1] for k in actual} != set(selected):
                review.add('T06', '下级筛选与同一上级下的预期数据不一致', index=index, scenario=label)
            tested_multi |= n == 2
        if previous:
            stale = Counter(rows(dataset, columns, p, previous))
            reset = Counter(rows(dataset, columns, p))
            cases.append(dict(scenario='switch', index=index, stale_rows=sum(stale.values()), reset_rows=sum(reset.values())))
            if reset != current or stale != Counter({k: n for k, n in current.items() if k[1] in previous}):
                review.add('T07', '切换上级后旧值过滤或清空后的数据不符合预期', index=index)
        previous = choices[:2 if multi else 1]
    if not panel.actions[parent][0][child]:
        review.add('T08', '模拟清空不能证明模板执行清空，请补充或核对上级清空事件')
    if len(parents) < 2 or multi and not tested_multi:
        raise Unsupported('可选项不足，无法覆盖切换上级或多选场景')
    return dict(parent_count=len(parents), tested_parents=min(max_parents, len(parents)),
                sampled=len(parents) > max_parents, multi=multi)


def fr_test_param_scenarios(viewlet: str, parent: str | None = None, child: str | None = None,
                            dataset: str | None = None, parent_column: str | None = None,
                            child_column: str | None = None, max_parents: int = 10,
                            require_parent: bool = False) -> dict:
    """只读试算本机 FRDemo 双层联动的空选、单选、多选、切换及清空。唯一依赖自动识别，歧义时传 parent、child、dataset。
    主查询须输出上下级键，可用 parent_column、child_column 指定别名。max_parents 为 2–30。仅模拟受支持的条件，不执行 JS 或访问外部库。"""
    if type(max_parents) is not int or not 2 <= max_parents <= 30:
        raise InputIssue('max_parents 应为 2 到 30 的整数')
    if (parent is None) != (child is None) or parent is not None and (not parent or not child or parent == child):
        raise InputIssue('parent 和 child 需同时传入不同的控件名，或同时省略')
    cfg, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    review, cases = Review(), []
    meta.update(mode='FRDemo_sqlite_snapshot', preview='not_verified', events='static_only', scenarios=cases)
    try:
        if parent is None and child is None:
            if len(panel.links) != 1:
                raise Unsupported('联动关系不唯一，请明确指定 parent 和 child')
            parent, child = panel.links[0]
        check = linkage(panel, parent, child)
        meta.update(parent=parent, child=child)
        if not check['passed']:
            return dict(**meta, **{k: check[k] for k in ('passed', 'issues', 'fail_count', 'warn_count')},
                        status='failed', next_action='请先修复 fr_validate_param_linkage 发现的错误')
        if parent not in panel.dicts or child not in panel.dicts or kind(panel.widgets[parent]) in ARRAY:
            raise Unsupported('当前自动测试需要单选上级和两个数据集字典')
        upper, lower = panel.dicts[parent], panel.dicts[child]
        dictionaries = {d['dataset'] for d in panel.dicts.values()}
        candidates = [n for n, ps in panel.params.items() if n not in dictionaries and {parent, child} <= ps]
        if dataset is None and len(candidates) == 1:
            dataset = candidates[0]
        if not dataset or dataset not in candidates:
            raise Unsupported('请指定同时引用上下级参数的唯一主数据集 dataset')
        meta.update(dataset=dataset, param_expressions=expressions(
            {n: panel.sql[n] for n in (upper['dataset'],lower['dataset'],dataset) if n in panel.sql}, panel))
        for name in (upper['dataset'], lower['dataset'], dataset):
            table = panel.tables.get(name)
            if (table is None or name not in panel.sql or
                    table.get('class', 'com.fr.data.impl.DBTableData') != 'com.fr.data.impl.DBTableData' or
                    text(table, 'Connection/DatabaseName').casefold() != 'frdemo'):
                raise Unsupported('仅支持三个数据集均明确使用本机 FRDemo，不会回退或连接外部库')
        fields = (parent_column or upper['key'], child_column or lower['key'])
        with closing(_connect_sqlite_ro(cfg.demo_db)) as db:
            coverage = _run(db, panel, parent, child, dataset, fields, max_parents, require_parent, review, cases)
        return review.result(**meta, **coverage, status='failed' if review.failed else 'passed',
                             next_action='请核对失败场景' if review.failed else
                             '仅模拟了筛选意图，请核对参数表达式并在帆软预览' if not meta['param_expressions']['passed']
                             else '快照试算完成，请用 fr_preview_verify 验证实际输出')
    except Unsupported as exc:
        reason = str(exc)
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        reason = '本机快照不可用、查询超出限制或 SQL 方言不兼容，请核对 FR_DEMO_DB 与数据集'
    return dict(**meta, passed=False, status='failed' if review.failed else 'not_verified',
                issues=review.issues, fail_count=review.failed, warn_count=review.warnings, next_action=reason)
