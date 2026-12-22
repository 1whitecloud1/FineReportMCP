"""Explain SQL CASE in terms of native CPT operations without evaluating a query."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

from ..sql_layout import _TOKEN


REASON_HELP = ('若确需保留，在每个 CASE 后紧跟 /* 保留理由：说明具体业务影响 */，'
               '将示例文字换成实际原因，并向用户说明改用帆软会影响什么。')
_NOTE = re.compile(r'/\*[ \t]*保留理由[ \t]*[：:][ \t]*([\w ，。、；：,.%（()）+-]{1,200})[ \t]*\*/')
_PLACEHOLDER = re.compile(
    r'(?:说明具体业务影响|请?填写.*(?:原因|理由)|待补充|待填写|测试|示例|略|无|'
    r'(?:因为|由于)?(?:业务|实际|用户|功能|项目|报表|计算|需求|性能|逻辑|SQL|数据库|特殊|必须|需要|要求|保留|原因|必要|考虑|CASE|WHEN)+'
    r'|todo|n/?a|placeholder|test|businessrequirement)', re.I)

# Hints are conditional. No automatic rewrite can establish that the report
# preserves row visibility, aggregation grain, null semantics or authorizations.
_ADVICE = {
    'pivot': (
        '保留行维度、列维度和原始指标。行维度纵向分组，列维度横向扩展，交叉格设置左父格和上父格，按原聚合方式汇总。',
        ['fr_set_data_column', 'fr_set_data_group']),
    'format': (
        '只为突出异常时直接返回原值，用条件属性按阈值设置文字颜色、背景或字体。',
        ['fr_manage_cell_conditions']),
    'mapping': (
        '若只是编码转名称，保留实际键，用单元格形态的数据字典映射显示值。复杂显示用公式形态。',
        ['fr_set_cell_display']),
    'bucket': (
        '按区间或多条件分类可用自定义分组或公式分组，再对组内指标汇总。仅标色时用条件属性。',
        ['fr_set_data_group', 'fr_manage_cell_conditions']),
    'normalize': (
        '仅显示空值占位用公式形态。要把空值归入同一组，请用公式分组并核对组内合计。跨报表共用分组键时可保留 SQL。',
        ['fr_set_cell_display', 'fr_set_data_group']),
    'aggregate': (
        '若只为报表统计，先给指标数据列设置过滤条件，再按原方式汇总。核对空组、零值、重复行和汇总粒度。',
        ['fr_set_data_filter', 'fr_set_data_column']),
    'sort': (
        '仅调整展示顺序可用数据列排序或扩展后排序。若顺序决定取数范围，应保留数据库排序。',
        ['fr_set_data_sort']),
    'query': (
        '此处参与关联、过滤或分组。权限、取数范围和共享分组键应留在 SQL。仅展示分组可用公式分组。',
        ['fr_set_data_group']),
    'calculation': (
        '仅在报表中使用的计算可用单元格公式和父子格。逐笔舍入、分母保护或多报表统一计算口径应先核对再决定。',
        ['fr_edit_cpt_grid', 'fr_validate_formula']),
}


def _reason(comment):
    match = _NOTE.fullmatch(comment)
    if not match:
        return False
    body = ''.join(c for c in match[1] if c.isalnum())
    return (len(body) >= 4 and any(c.isalpha() for c in body) and len(set(body)) > 2 and not _PLACEHOLDER.fullmatch(body)
            and not re.search(r'\b(?:password|passwd|token|secret|pwd|dsn|authorization)\b|--',match[1],re.I))


def without_case_notes(sql):
    """Remove only well-formed reason tokens adjacent to CASE, never ordinary comments or strings."""
    if '保留理由' not in sql:
        return sql
    result = []
    last = 0
    after_case = False
    for m in _TOKEN.finditer(sql):
        if after_case and m.lastgroup == 'comment' and _reason(m[0]):
            result.extend((sql[last:m.start()], ' '))
            last = m.end()
        after_case = m.lastgroup == 'word' and m[0].upper() == 'CASE'
    return ''.join(result) + sql[last:]


@dataclass
class _Case:
    line: int
    clause: str
    aggregate: str | None
    tokens: list[str] = field(default_factory=list)
    reason: bool = False
    has_when: bool = False
    closed: bool = False
    color: bool = False
    pivot: tuple | None = None


_AGGREGATES = {'SUM','COUNT','AVG','MIN','MAX'}
_SOURCE = {'WHERE','HAVING','ON','GROUP','JOIN','FROM','QUALIFY'}
_PIVOT = re.compile(
    r'(?:(?:WHEN (?P<key>[\w.]+) = (?:N?@|\d+))|'
    r'(?P<simple>[\w.]+) WHEN (?:N?@|\d+)) THEN (?P<measure>[\w.]+)(?: ELSE (?:0|NULL))?$')


def _kind(case, counts):
    parts = case.tokens
    if case.clause in _SOURCE:
        return 'query'
    if case.clause == 'ORDER':
        return 'sort'
    if case.pivot and counts[case.pivot] >= 2:
        return 'pivot'
    if case.aggregate:
        return 'aggregate'
    if case.color:
        return 'format'
    if any(op in parts for op in ('*','/','+','-','ROUND','NULLIF')):
        return 'calculation'
    if ('IS' in parts and 'NULL' in parts) or 'TRIM' in parts:
        return 'normalize'
    if any(op in parts for op in ('<','>','BETWEEN','AND','OR','LIKE','IN')):
        return 'bucket'
    if any(a in ('THEN','ELSE') and b == '@' for a,b in zip(parts,parts[1:])):
        return 'mapping'
    return 'calculation'


def case_review(sql: str) -> list[dict]:
    """Scan searched/simple and nested CASE expressions. Never return SQL literals or reason text."""
    if not re.search(r'\bcase\b', sql, re.I):
        return []
    cases, active, levels = [], [], []
    clause, aggregate, previous = '', None, ''
    after_case = False
    last, line = 0, 1
    for match in _TOKEN.finditer(sql):
        raw = match[0]
        line += sql.count('\n', last, match.start())
        last = match.start()
        if match.lastgroup == 'comment':
            if after_case:
                active[-1].reason = _reason(raw)
            after_case = False
            continue
        after_case = False
        if match.lastgroup == 'word':
            token = raw.upper()
        elif match.lastgroup in ('quoted','dollar'):
            if raw.startswith(("'",'$')):
                token = '@'
                if active:
                    parts = active[-1].tokens
                    if parts and parts[-1]=='N' and raw.startswith("'"):
                        parts.pop()
                    if (parts and parts[-1] in ('THEN','ELSE')
                            and re.fullmatch(r"'(?:#[0-9a-f]{3,8}|red|green|yellow|blue|红色?|绿色?|黄色?)'",raw,re.I)):
                        active[-1].color = True
            else:
                token = 'IDENT_' + raw[1:-1].upper()
        else:
            token = '?' if match.lastgroup == 'formula' else raw
        if token == '(':
            levels.append((clause,aggregate))
            if previous in _AGGREGATES:
                aggregate = previous
        elif token == ')' and levels:
            clause, aggregate = levels.pop()
        elif token == 'SELECT':
            clause, aggregate = token, None
        elif token in _SOURCE or token == 'ORDER':
            clause = token
        if token == 'CASE' and previous != '.':
            if active:
                active[-1].tokens.append('EXPR')
            case = _Case(line,clause,aggregate)
            cases.append(case)
            active.append(case)
            after_case = True
        elif token == 'END' and active:
            case = active.pop()
            case.closed = True
            if case.aggregate:
                body = ' '.join(case.tokens).replace(' . ','.')
                pivot = _PIVOT.fullmatch(body)
                if pivot:
                    case.pivot = (case.aggregate,pivot['key'] or pivot['simple'],pivot['measure'])
        elif active:
            active[-1].has_when |= token == 'WHEN'
            active[-1].tokens.append(token)
        previous = token

    counts = Counter(c.pivot for c in cases if c.pivot)
    findings = []
    for case in cases:
        if not case.has_when:
            continue
        category = _kind(case,counts)
        advice, tools = _ADVICE[category]
        findings.append(dict(index=len(findings)+1,line=case.line,category=category,
                             reason_provided=case.reason and case.closed,advice=advice,tools=tools))
    return findings


def missing_reason(finding, *, fvs=False):
    tip = f"{finding['advice']}可用 {'、'.join(finding['tools'])}。"
    if fvs:
        tip = ('大屏先检查 fr_edit_fvs 的图表分类和系列绑定，以及 fr_edit_fvs_table 的字段和标题设置。'
               '涉及共享口径、过滤权限或组件无法完成的计算才考虑保留。')
    return (f"S16 第 {finding['index']} 个 CASE（第 {finding['line']} 行）缺少具体保留理由。"
            f"{tip}{REASON_HELP}")
