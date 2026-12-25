"""Read-only checks shared by CPT inspection, candidate validation and MCP tools."""
from __future__ import annotations

import re
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from . import param_model as model
from .cell_io import attrs, text
from .data_columns import _select_columns, mode_from_o
from .input_checks import InputIssue
from .linkage_events import edit_actions
from .param_values import ReturnFormat
from .sql_layout import format_dataset_sql
from .validators.native_sql import case_review, missing_reason
from .validators.sql_validator import simple_sql_issue, strip_comments
from .xml_engine import _extract_sql_params, parse_a1, to_a1


class Review:
    def __init__(self):
        self.issues = []
        self.failed = self.warnings = 0

    def add(self, code, detail, *, warn=False, **where):
        self.failed += int(not warn)
        self.warnings += int(warn)
        if len(self.issues) < 100:
            self.issues.append(dict(code=code, level='WARN' if warn else 'FAIL', detail=detail, **where))

    def cycle(self, edges, code, **where):
        try:
            TopologicalSorter(edges).prepare()
        except CycleError as exc:
            self.add(code, '存在循环依赖，请修正引用方向', cycle=exc.args[1][:20], **where)

    def result(self, **fields):
        return dict(passed=not self.failed, fail_count=self.failed, warn_count=self.warnings,
                    issues=self.issues, truncated=self.failed + self.warnings > len(self.issues), **fields)


def simplicity(queries, *, candidate=False, databases=None, target=None):
    from .validators.query_review import review_query
    from .validators.native_join import join_review
    field_checks = {}
    review = Review()
    cases = []
    joins = []
    total = missing = 0
    for name, sql in queries.items():
        joins.extend(dict(dataset=name,**row) for row in join_review(sql,target=target))
        local = (databases or {}).get(name, "FRDemo" if candidate else "").strip().casefold() == "frdemo"
        code, detail = review_query(sql, local=local)
        field_checks[name] = code or detail
        if code:
            review.add(code, detail, dataset=name, warn=not candidate)
        issue = simple_sql_issue(sql)
        if issue:
            review.add('S14', issue, dataset=name)
        if format_dataset_sql(sql).count('\n') > sql.count('\n'):
            review.add('S15', '建议按 SQL 子句换行，长字段列表每行一列，筛选条件分行缩进。显式写入查询时会自动排版',
                       dataset=name, warn=True)
        for finding in case_review(sql):
            total += 1
            if len(cases)<100:
                cases.append(dict(dataset=name,**finding))
            if not finding['reason_provided']:
                missing += 1
                review.add('S16',missing_reason(finding),warn=not candidate,dataset=name,
                           case_index=finding['index'],line=finding['line'],category=finding['category'],
                           tools=finding['tools'])
    return review.result(checked=len(queries),field_checks=field_checks,case_count=total,missing_reasons=missing,
                         cases=cases,cases_truncated=total>len(cases),joins=joins[:100],joins_truncated=len(joins)>100,
                         join_review_scope='静态建议，不证明关联键唯一、外键完整或结果等价。不会自动改写 SQL。')


def _fields(query):
    # Advisory metadata only. Never use this approximation to authorize edits.
    clean = re.sub(r'\$\{[^{}]*\}', '?', query)
    clean = re.sub(r'(?i)\bCAST\(\s*([\w.]+)\s+AS\s+(?:INTEGER|INT|DOUBLE)\s*\)', r'\1', clean)
    return _select_columns(clean)


class Panel:
    def __init__(self, root):
        self.tables = {t.get('name'): t for t in root.findall('TableDataMap/TableData') if t.get('name')}
        self.databases = {n: text(t, "Connection/DatabaseName") or "" for n, t in self.tables.items()}
        self.sql = {n: text(t, 'Query') for n, t in self.tables.items() if text(t, 'Query')}
        self.params = {n: set(_extract_sql_params(strip_comments(q))) for n, q in self.sql.items()}
        self.widgets = {}
        self.duplicates = set()
        self.dicts = {}
        self.actions = {}
        self.late = defaultdict(set)
        for w in root.findall('ReportParameterAttr/ParameterUI//InnerWidget'):
            name = model.wname(w)
            if not name:
                continue
            if name in self.widgets:
                self.duplicates.add(name)
            self.widgets[name] = w
            self.actions[name] = edit_actions(w, self.late[name])
            d = model.describe_dictionary(w)
            if d and d['dataset']:
                self.dicts[name] = dict(dataset=d['dataset'], key=d['fields'].get('kiName'),
                                        value=d['fields'].get('viName'))
        self.links = sorted((p, c) for c, d in self.dicts.items()
                            for p in self.params.get(d['dataset'], ()) if p in self.widgets)
        self.template = {n.get('name') for path in ('Parameters', 'ReportParameterAttr',
                        'ReportParameterAttr/ParameterUI/Parameters') for n in root.findall(path+'/Parameter/Attributes')}
        self.delay = attrs(root, 'ReportParameterAttr/Attributes').get('delayPlaying')
        self.layout_delay = attrs(root, 'ReportParameterAttr/ParameterUI/Layout/DelayDisplayContent').get('delay')


def linkage(panel, parent=None, child=None, submit_mode='any', require_parent=False):
    if submit_mode not in ('any', 'manual', 'auto'):
        raise InputIssue('submit_mode 可选 any、manual、auto')
    if (parent is None) != (child is None) or parent is not None and (not parent or not child or parent == child):
        raise InputIssue('parent 和 child 需同时传入两个不同的控件名，或同时省略')
    review = Review()
    if panel.delay and panel.layout_delay and panel.delay != panel.layout_delay:
        review.add('L01', '面板 delayPlaying 与布局 DelayDisplayContent 不一致，请同步延迟执行设置', warn=True)
    for name in sorted(panel.duplicates):
        review.add('L02', '参数控件重名，无法唯一判定联动关系', widget=name)
    links = []
    graph = defaultdict(set)
    for p, c in panel.links:
        graph[c].add(p)
        resets = panel.actions[p][0][c]
        links.append(dict(parent=p, child=c, dataset=panel.dicts[c]['dataset'], reset_count=resets))
        if not resets:
            review.add('L03', '未识别到切换上级时清空下级的事件，请核对旧值残留', parent=p, child=c, warn=True)
        elif resets > 1:
            review.add('L04', '同一上级重复清空下级，请合并编辑事件', parent=p, child=c)
        if c in panel.late[p]:
            review.add('L20', '检测到先提交再清空下级，请在提交前清空旧值', parent=p, child=c)
        if require_parent and (parent is None or (parent, child) == (p, c)):
            sql = panel.sql[panel.dicts[c]['dataset']]
            if re.search(r'(?i)if\s*\(\s*len\s*\(\s*'+re.escape(p)+r'\s*\)\s*==?\s*0\s*,\s*""', sql):
                review.add('L05', '上级为空时会省略过滤条件，请让下级字典返回空集', parent=p, child=c)
    review.cycle(graph, 'L06')
    if parent is not None and (parent, child) not in panel.links:
        review.add('L07', '找不到指定联动，请检查控件、下级数据字典及 SQL 上级参数引用', parent=parent, child=child)

    for ds, names in panel.params.items():
        declared = {p.get('name') for p in panel.tables[ds].findall('Parameters/Parameter/Attributes')}
        for name in sorted(names - declared):
            if not name.startswith('fine_'):
                review.add('L08', 'SQL 参数未在该数据集声明，请核对参数层级', dataset=ds, parameter=name, warn=True)
        for name in sorted(names - panel.widgets.keys()):
            if not name.startswith('fine_'):
                review.add('L09', '未找到面板控件，请核对是否由外部传参', dataset=ds, parameter=name, warn=True)
    formats, submits = {}, {}
    for name, w in panel.widgets.items():
        clears, commits = panel.actions[name]
        if commits:
            submits[name] = commits[:8]
            if len(commits) > 1:
                review.add('L10', '同一控件有多个自动提交调用，请合并事件', widget=name)
            if submit_mode == 'manual':
                review.add('L11', '要求手动查询，请移除编辑事件中的自动提交', widget=name)
            if 'afteredit' in commits and model.kind(w) in model.ARRAY:
                review.add('L12', '多选编辑后自动提交，可能频繁查询，请核对是否应在完成选择后统一提交', widget=name, warn=True)
        elif submit_mode == 'auto' and name in panel.dicts:
            review.add('L13', '要求自动查询，未找到编辑事件中的自动提交', widget=name)
        for target in clears:
            if target in panel.dicts and (name, target) not in panel.links:
                review.add('L14', '清空目标的字典未直接引用当前参数，请核对多级依赖', parent=name, child=target, warn=True)
        if name not in panel.dicts:
            continue
        d = panel.dicts[name]
        ds = d['dataset']
        if ds not in panel.tables:
            review.add('L15', '模板中未找到字典数据集，请核实服务器数据集', dataset=ds, widget=name, warn=True)
        fields = _fields(panel.sql.get(ds, ''))
        for role in ('key', 'value'):
            if not d[role] or fields and d[role].casefold() not in {x.casefold() for x in fields}:
                review.add('L16', '请检查字典实际值和显示值字段', dataset=ds, widget=name, field=role)
        if name not in panel.template:
            review.add('L17', '请核实模板级参数声明', widget=name, warn=True)
        if model.kind(w) not in model.ARRAY:
            continue
        try:
            fmt = ReturnFormat.read(w)
        except ValueError:
            review.add('L18', '多选框返回格式无效，请检查 RAAttr', widget=name)
            continue
        formats[name] = fmt.describe()
        for query, params in panel.params.items():
            if name not in params:
                continue
            for match in re.finditer(r'(?i)(\bIN\s*\(|=)\s*(\x27?)\s*(?:\$\{\s*([\w]+)\s*\}|"\s*\+\s*([\w]+)\s*\+)', panel.sql[query]):
                if (match[3] or match[4]) != name:
                    continue
                if match[1] == '=':
                    review.add('L21', '多选参数直接用于等值比较，无法按多项筛选，请核对 IN 条件', widget=name, dataset=query)
                    continue
                # IN ('...') supplies the outer quotes. Bare IN (...) needs a numeric list
                # or a fully quoted string list. Arrays require a different expression.
                wire = (fmt.start, fmt.delimiter, fmt.end)
                allowed = [('', "','", '')] if match[2] else [('', ',', ''), ("'", "','", "'")]
                if fmt.is_array or wire not in allowed:
                    review.add('L19', '多选返回格式与 IN 的引号或分隔符不匹配，请核对数字列表和文本列表', widget=name, dataset=query)
                break
    return review.result(links=links, dictionaries=panel.dicts, return_formats=formats, auto_submit=submits,
                         applicable=bool(links or parent is not None), preview='not_verified')


def _grids(root, sheet):
    for report in root.findall('Report'):
        name = report.get('name', '')
        if sheet is not None and name != sheet:
            continue
        for grid in report.findall('.//CellElementList'):
            yield name, grid


def _group_direction(cell):
    if mode_from_o(cell.find('O')) == 'group':
        return {'0': 'vertical', '1': 'horizontal'}.get(attrs(cell, 'Expand').get('dir'))


def grid_logic(root, panel, sheet=None):
    review = Review()
    fields = {ds: _fields(q) for ds, q in panel.sql.items()}
    bindings = defaultdict(set)
    count = cells_checked = 0
    for name, grid in _grids(root, sheet):
        count += 1
        edges = {}
        dataset_at = {}
        expanding = set()
        merges = []
        for cell in grid.findall('C'):
            try:
                x, y = int(cell.get('c', '0')), int(cell.get('r', '0'))
                pos = to_a1(x, y)
                width, height = int(cell.get('cs', '1')), int(cell.get('rs', '1'))
                if width > 1 or height > 1:
                    merges.append((x, y, x+width, y+height, pos))
            except ValueError:
                review.add('G01', '无法解析单元格坐标', sheet=name)
                continue
            exp = attrs(cell, 'Expand')
            edges[pos] = {exp[k].strip().upper() for k in ('left', 'up') if exp.get(k)}
            node = cell.find("O[@t='DSColumn']/Attributes")
            if node is None:
                continue
            cells_checked += 1
            ds, col = node.get('dsName', ''), node.get('columnName', '')
            if not ds or not col:
                review.add('G02', '数据列缺少数据集或字段', sheet=name, coord=pos)
                continue
            bindings[ds].add(col)
            dataset_at[pos] = ds
            if fields.get(ds) and col.casefold() not in {x.casefold() for x in fields[ds]}:
                review.add('G03', '绑定字段不在数据集输出中', sheet=name, coord=pos, dataset=ds, column=col)
            mode = mode_from_o(cell.find('O'))
            if exp.get('dir') in ('0', '1'):
                expanding.add(pos)
                if mode == 'summary':
                    review.add('G10', '汇总格同时设置扩展，请核对是否造成重复汇总', warn=True, sheet=name, coord=pos)
            elif mode != 'summary' and not edges[pos] and exp.get('leftParentDefault') == exp.get('upParentDefault') == 'false':
                review.add('G04', '数据列未扩展且禁用了两个默认父格，可能仅显示一条记录', warn=True, sheet=name, coord=pos)
            elif mode == 'group' and not edges[pos]:
                review.add('G11', '分组格未配置横向或纵向扩展，请核对是否依赖默认父格', warn=True, sheet=name, coord=pos)
            elif mode in ('group','list') and len(edges[pos])==2:
                review.add('G12', '交叉格未汇总。请用 fr_check_crosstab 或明细计数核实每个交叉点是否只有一条记录',
                           warn=True, sheet=name, coord=pos)
        # References within a merged region resolve to its anchor, as in the XML checks.
        if merges:
            aliases = {}
            for parents in edges.values():
                for p in parents:
                    if p in edges or p in aliases:
                        continue
                    try:
                        col, row = parse_a1(p)
                    except ValueError:
                        continue
                    aliases[p] = next((owner for x, y, end_x, end_y, owner in merges
                                       if x <= col < end_x and y <= row < end_y), p)
            edges = {pos: {aliases.get(p, p) for p in parents} for pos, parents in edges.items()}
        review.cycle(edges, 'G05', sheet=name)
        for pos, parents in edges.items():
            for p in sorted(parents):
                if p not in edges:
                    review.add('G06', '父格不存在', sheet=name, coord=pos, parent=p)
                elif pos in dataset_at and p in expanding and dataset_at[p] != dataset_at[pos]:
                    review.add('G07', '父子格来自不同数据集，请核对关联与过滤条件', warn=True, sheet=name, coord=pos, parent=p)
    if sheet is not None and not count:
        review.add('G08', '未找到指定工作表的单元格区域', sheet=sheet)
    for name, d in panel.dicts.items():
        for ds, columns in bindings.items():
            if name in panel.params.get(ds, ()) and d['key'] and d['key'].casefold() not in {c.casefold() for c in columns}:
                review.add('G09', '该字典键参与筛选但未直接绑定到展示单元格，请按表样确认是否需要显示',
                           warn=True, dataset=ds, widget=name, column=d['key'])
    return review.result(grids=count, data_cells=cells_checked, bindings={k: sorted(v) for k, v in bindings.items()},
                         preview='not_verified')


def audit(root):
    from .pagination import audit_pagination
    from .param_scenarios import expressions
    panel = Panel(root)
    return dict(param_linkage=linkage(panel), grid_logic=grid_logic(root, panel),
                sql_simplicity=simplicity(panel.sql, databases=panel.databases), pagination=audit_pagination(root),
                param_expressions=expressions(panel.sql,panel))
