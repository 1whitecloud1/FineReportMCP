"""MCP interfaces for case-specific acceptance and the shared static CPT checks."""
from __future__ import annotations

from hashlib import sha256
from typing import Any

from . import preview_client
from .business_audit import Panel, Review, _grids, _group_direction, grid_logic, linkage, simplicity
from .cpt_changes import source
from .grid_units import read_diagonal
from .input_checks import InputIssue
from .param_scenarios import expressions, fr_test_param_scenarios


def fr_validate_param_linkage(viewlet: str, parent: str | None = None, child: str | None = None,
                              submit_mode: str = 'any', require_parent: bool = False) -> dict:
    """静态审计 CPT 下拉联动、字典字段、清空与提交事件、多选格式。可指定 parent 和 child。
    submit_mode 为 any、manual 或 auto。require_parent=true 时要求上级为空不能列出下级。未执行脚本或查询。"""
    _, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    result = linkage(panel, parent, child, submit_mode, require_parent)
    result['param_expressions'] = expressions(panel.sql,panel)
    if not result['applicable']:
        result.update(passed=False, status='not_verified', next_action='未识别出字典联动，请指定 parent 和 child 核对')
    return dict(**meta, **result)


def fr_validate_sql_simplicity(sql: str | None = None, viewlet: str | None = None, database_name: str = "FRDemo") -> dict:
    """写前传 sql，复核已有 CPT 或 FVS 传 viewlet，二选一。joins 逐项评估 JOIN 能否用字典、主从数据集或父子格替代。仅建议，不自动删 JOIN。
    拟写 SQL 的 database_name 默认 FRDemo。S17 核对字段及子查询输出，S18 检查订单明细重复汇总。field_checks 的 partial、dynamic、unverified 表示字段尚未完全核实。
    cases 按 CASE 位置列出建议和工具。拟写查询缺少具体保留理由时 S16 不通过，已有模板仅提示。
    确需保留时写 CASE /* 保留理由：统一跨报表地区分组键，避免空地区拆成多组 */ WHEN ... END，并向用户说明。仅静态检查。"""
    if (sql is None) == (viewlet is None) or sql is not None and not sql.strip():
        raise InputIssue('只传一项非空 sql 或 viewlet')
    if viewlet is None:
        return simplicity({'candidate': sql}, candidate=True, databases={'candidate':database_name})
    if viewlet.lower().endswith('.fvs'):
        from .fvs_io import read
        _,_,board,meta=read(viewlet)
        panel=Panel(board.root)
        result=simplicity(panel.sql,databases=panel.databases,target='fvs')
        if not result['checked']:
            result.update(passed=False,status='not_verified',next_action='未发现本地 SQL 查询')
        return dict(**meta,**result)
    _, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    result = simplicity(panel.sql, databases=panel.databases)
    if not result['checked']:
        result.update(passed=False, status='not_verified', next_action='未发现本地 SQL 查询')
    return dict(**meta, **result)


def fr_validate_grid_logic(viewlet: str, sheet: str | None = None) -> dict:
    """检查 CPT 工作表父格引用、循环、跨数据集关联、扩展和字段绑定。sheet 是工作表名。不会推断用户必需的列。"""
    _, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    return dict(**meta, **grid_logic(root, panel, sheet))


def _names(items):
    if items is not None and (not isinstance(items, list) or len(items) > 256 or any(
            not isinstance(v, str) or not v.strip() or len(v) > 256 for v in items)):
        raise InputIssue('清单最多 256 项，每项须为 1 至 256 个字符的非空字符串')
    return [v.strip() for v in items or ()]


def fr_validate_requirements(viewlet: str, required_columns: list[str] | None = None,
                             required_headers: list[str] | None = None,
                             required_widgets: list[str] | None = None, sheet: str | None = None,
                             required_groups: dict[str, str] | None = None) -> dict:
    """按需求检查 CPT 明细绑定、静态文字和可见参数控件。至少传一项清单。
    required_columns 如 ["ds1.STUDENTNO","NAME"]，只查单元格绑定。required_groups 如 {"ds1.CLASSNO":"vertical","COURSE":"horizontal"}。"""
    columns, headers, widgets = map(_names, (required_columns, required_headers, required_widgets))
    if not (columns or headers or widgets or required_groups):
        raise InputIssue('至少提供一项 required_columns、required_headers、required_widgets 或 required_groups')
    groups = required_groups or {}
    if any(d not in ('vertical', 'horizontal') for d in groups.values()):
        raise InputIssue('required_groups 的值应为 vertical 或 horizontal')
    _names(list(groups))
    _, _, _, root, meta = source(viewlet)
    review = Review()
    bound, labels, grouped = set(), set(), set()
    panel = Panel(root)
    available = {name for name, w in panel.widgets.items()
                 if (w.find('WidgetAttr') is None or w.find('WidgetAttr').get('invisible') != 'true')
                 and w.get('class', '').rsplit('.', 1)[-1] not in ('Label', 'FormSubmitButton')}
    found = False
    for _, cells in _grids(root, sheet):
        found = True
        for cell in cells.findall('C'):
            obj = cell.find('O')
            if obj is None:
                continue
            if obj.get('t') == 'DSColumn':
                attr = obj.find('Attributes')
                if attr is not None:
                    col = attr.get('columnName', '')
                    keys = (col.casefold(), (attr.get('dsName', '') + '.' + col).casefold())
                    bound.update(keys)
                    if direction := _group_direction(cell):
                        grouped.update((k, direction) for k in keys)
            elif diagonal := read_diagonal(obj):
                labels.update(part.strip() for part in diagonal['labels'])
            elif not obj.get('t') and not obj.get('class') and obj.text:
                labels.add(obj.text.strip())
    if sheet is not None and not found:
        review.add('R01', '不存在指定工作表的单元格区域', sheet=sheet)
    missing = dict(columns=[c for c in columns if c.casefold() not in bound],
                   headers=[h for h in headers if h not in labels],
                   widgets=[w for w in widgets if w not in available])
    if groups:
        missing['groups'] = {k: d for k, d in groups.items() if (k.strip().casefold(), d) not in grouped}
    for group, items in missing.items():
        if items:
            review.add('R02', '所选范围缺少要求的项目，请核对字段绑定、静态表头、分组扩展或控件', group=group, missing=items)
    return review.result(**meta, missing=missing, preview='not_verified')


def fr_preview_verify(viewlet: str, params: dict[str, Any] | None = None, expected_rows: int | None = None,
                      expected_headers: list[str] | None = None, expected_values: dict[str, list[str]] | None = None,
                      timeout_sec: int = 15) -> dict:
    """请求 CPT 的 CSV 预览，验证非空行总数（含标题和表头）、同一行的表头及指定列的非空值集合。
    expected_values 如 {"学号":["1","2"]}，按表头定位，适用于单行表头明细表。未授权或离线时返回未验证。"""
    if expected_rows is not None and (type(expected_rows) is not int or expected_rows < 1):
        raise InputIssue('expected_rows 为包含标题与表头的正整数')
    if type(timeout_sec) is not int or not 1 <= timeout_sec <= 60:
        raise InputIssue('timeout_sec 范围为 1 到 60 秒')
    values = {name: set(_names(items)) for name, items in (expected_values or {}).items()}
    headers = set(_names(expected_headers)) | set(_names(list(values)))
    cfg, path, _, _, meta = source(viewlet)
    review = Review()

    def verify(rows):
        if not headers:
            return
        for number, row in enumerate(rows):
            names = [s.strip().lstrip('\ufeff') for s in row]
            if not headers.issubset(names):
                continue
            for name, expected in values.items():
                if names.count(name) != 1:
                    review.add('P13', '指定列名不唯一，无法核验该列', header=name)
                    continue
                i = names.index(name)
                actual = {r[i].strip() for r in rows[number+1:] if len(r) > i and r[i].strip()}
                if actual != expected:
                    review.add('P14', '预览的非空值集合与预期不符', header=name,
                               expected_count=len(expected), actual_count=len(actual))
            return
        review.add('P12', '未找到同时包含所需列名的表头')

    result = preview_client.preview_check(viewlet, fmt='csv', params=params, timeout_sec=timeout_sec,
                                          settings=cfg, csv_check=verify)
    summary = result.get('csv_summary')
    if not summary or result.get('requires_login') or not result.get('ok'):
        return dict(**meta, passed=False, status='not_verified', preview='not_verified',
                    requires_login=bool(result.get('requires_login')),
                    next_action=result.get('next_action') or result.get('hint') or '请确认预览服务和访问权限')
    if not path.is_file() or sha256(path.read_bytes()).hexdigest() != meta['source_sha256']:
        return dict(**meta, passed=False, status='not_verified', preview='not_verified',
                    next_action='模板在核验期间发生变化，请重新验证')
    if summary['error_cells'] or not summary['non_empty_rows']:
        review.add('P10', '预览为空或含公式、运行错误')
    if expected_rows is not None and summary['non_empty_rows'] != expected_rows:
        review.add('P11', '预览非空行数与预期不符', expected=expected_rows)
    return review.result(**meta, status='failed' if review.failed else 'passed',
                         preview=result['preview'], non_empty_rows=summary['non_empty_rows'],
                         columns=summary['col_count'], warnings=summary['warnings'])


TOOLS = (fr_validate_param_linkage, fr_test_param_scenarios, fr_validate_sql_simplicity,
         fr_validate_grid_logic, fr_validate_requirements, fr_preview_verify)
