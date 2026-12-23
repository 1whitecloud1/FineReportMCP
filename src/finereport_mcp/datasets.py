"""FineReport dataset operations. Each mutation publishes one checked, independent template."""
from __future__ import annotations

from .input_checks import InputIssue

from contextlib import closing
from copy import deepcopy
import re
from typing import Any

from lxml import etree as XML

from .config import Settings
from .dataset_io import Template, checked_name, server_datasets, sources
from .db_probe import assert_readonly, dry_run_sql, _connect_sqlite_ro
from .gates import run_sql_gate
from .sql_layout import format_dataset_sql
from .storage import child
from .tabular import (SHORT, MAX_CELLS, column_spec, edit_rows, excel_path, fields, preview_keys,
                      read_excel, read_rows, typed, validate_names, write_rows, infer_columns)
from .xml_engine import _extract_sql_params

CLASSES = {k: 'com.fr.data.impl.' + v for k, v in {
    'sql': 'DBTableData', 'embedded': 'EmbeddedTableData', 'excel': 'ExcelTableData',
    'tree': 'RecursionTableData', 'relation': 'ConditionTableData', 'union': 'UnionTableData',
    'program': 'ClassTableData', 'procedure': 'storeproc.StoreProcedure'}.items()}
KINDS = {value: key for key, value in CLASSES.items()}
EXCEL_NOTICE = '读取 Excel 已保存的值，不执行公式。未缓存的公式结果可能为空'
DIRECTIONS = {'in': 2147483646, 'out': 2147483645, 'inout': 2147483644}


def kind(td):
    return KINDS.get(td.get('class'), 'other')


def _text(td, key):
    return td.findtext(key, '').strip()


def _put(td, key, text):
    child(td, key).text = XML.CDATA(str(text))


def _params(td):
    result = []
    for p in td.findall('Parameters/Parameter') + td.findall('ParamterList/para/Parameter'):
        attrs = p.find('Attributes')
        if attrs is None:
            continue
        info = dict(attrs.attrib)
        info['default'] = _text(p, 'O') or _text(p, 'O/Attributes')
        result.append(info)
    return result


def describe(td, detail=False):
    ds = {'name': td.get('name'), 'class': td.get('class'), 'kind': kind(td), 'sources': sources(td)}
    if not detail:
        return ds
    ds['parameters'] = _params(td)
    if kind(td) in ('sql', 'procedure'):
        ds.update(database_name=_text(td, 'Connection/DatabaseName'), sql=_text(td, 'Query'))
    elif kind(td) == 'embedded':
        names, types = fields(td)
        ds['columns'] = [{'name': name, 'type': SHORT.get(t, t)} for name, t in zip(names, types)]
        try:
            ds['row_count'] = len(read_rows(td))
        except ValueError as exc:
            ds['read_error'] = str(exc)
    elif kind(td) == 'excel':
        attr = td.find('ExcelTableDataAttr')
        ds['file'] = dict(attr.attrib) if attr is not None else {}
    elif kind(td) == 'program':
        attr = td.find('ClassTableDataAttr')
        ds['class_name'] = attr.get('className') if attr is not None else None
    elif kind(td) == 'tree':
        ds.update(id_index=_text(td, 'markFields'), parent_index=_text(td, 'parentmarkFields'),
                  id_field=_text(td, 'markFieldsName'), parent_field=_text(td, 'parentmarkFieldsName'))
    elif kind(td) in ('relation', 'union'):
        ds['conditions'] = [n.get('FC') for n in td.findall('TDName')]
    return ds


def _parameters(td, specs, procedure=False):
    key = 'ParamterList' if procedure else 'Parameters'
    container = child(td, key)
    for old in list(container):
        container.remove(old)
    seen = set()
    for spec in specs:
        if isinstance(spec, str):
            spec = {'name': spec}
        name = checked_name(spec['name'])
        if name.casefold() in seen:
            raise ValueError('参数名重复')
        seen.add(name.casefold())
        node = XML.SubElement(XML.SubElement(container, 'para') if procedure else container, 'Parameter')
        attr = XML.SubElement(node, 'Attributes', name=name)
        if procedure:
            attr.set('type', str(int(spec.get('type', 12))))
            direction = spec.get('direction', 'in')
            if direction not in DIRECTIONS:
                raise ValueError('参数方向使用 in、out 或 inout')
            attr.set('schema', str(DIRECTIONS[direction]))
        _put(node, 'O', spec.get('default', ''))


def _query(td, spec, cfg, creating):
    procedure = kind(td) == 'procedure'
    if 'sql' in spec and not isinstance(spec['sql'], str):
        raise InputIssue('sql 必须是非空字符串')
    sql = spec.get('sql', _text(td, 'Query')).strip()
    if not procedure and 'sql' in spec:
        sql = format_dataset_sql(sql)
    if not sql:
        raise InputIssue('缺少 sql，请传非空查询')
    if procedure:
        if not re.fullmatch(r'\{?\s*call\s+[\w.]+\s*\(\s*(?:\?\s*(?:,\s*\?\s*)*)?\)\s*\}?', sql, re.I) or sql.startswith('{') != sql.endswith('}'):
            raise ValueError('请提供 CALL 过程名(?,?) 格式，仅配置，不执行')
        if creating:
            td.insert(0, XML.Element('ResultNames'))
    else:
        try:
            assert_readonly(sql)
        except ValueError:
            raise InputIssue('sql 需要单条只读 SELECT 或 WITH 查询，请核对写操作关键字和多语句') from None
        if not re.match(r'^(select|with)\b', sql, re.I):
            raise ValueError('只支持 SELECT 或 WITH 查询')
    if not procedure:
        required = [s for s in _extract_sql_params(sql) if not s.startswith('fine_')]
        if creating or 'params' in spec:
            _parameters(td, spec.get('params', required))
        missing = set(required) - {p['name'] for p in _params(td)}
        if missing:
            raise InputIssue('请在 params 中声明新增的 SQL 参数，修改查询时同时传 changes.params')
    if creating:
        XML.SubElement(td, 'Attributes', maxMemRowCount='-1')
    if creating or 'database_name' in spec:
        connection = child(td, 'Connection')
        if not creating and connection.get('class') != 'com.fr.data.impl.NameDatabaseConnection':
            raise InputIssue('database_name 只支持切换命名连接')
        connection.set('class', 'com.fr.data.impl.NameDatabaseConnection')
        _put(connection, 'DatabaseName', checked_name(spec.get('database_name', 'FRDemo')))
    _put(td, 'Query', sql)
    if procedure:
        if creating or 'params' in spec:
            _parameters(td, spec.get('params', []), True)
        if sql.count('?') != len(_params(td)):
            raise ValueError('过程占位符和参数数量不一致')
    elif creating:
        _put(td, 'PageQuery', '')
    gate = run_sql_gate(sql, params=[p['name'] for p in _params(td)] or None,
                        mode='proc' if procedure else 'dataset', settings=cfg)
    if not gate['passed']:
        raise ValueError('SQL 门禁失败 ' + ', '.join(i['code'] for i in gate['checks'] if i['level'] == 'FAIL'))


def _excel_file(doc, td):
    attr = td.find('ExcelTableDataAttr')
    if attr is None or attr.get('isFromEnv') != 'true' or not attr.get('filePath', '').startswith('reportlets/'):
        raise ValueError('只预览 reportlets 中的 Excel 文件')
    return excel_path(doc.cfg, attr.get('filePath')[11:], linked=True), attr.get('needColumnName') == 'true'


def _render_sql(td, params):
    sql = _text(td, 'Query')
    values = {p['name']: p['default'] for p in _params(td)}
    values.update(params or {})
    if any(p not in values or not re.fullmatch(r'[\w]+', p) for p in re.findall(r'\$\{(.*?)\}', sql, re.S)):
        raise ValueError('缺少参数或存在 FineReport 表达式，需在设计器预览')
    return sql, values


def _data(doc, td, params=None, limit=50, dialect='sqlite', trail=()):
    name, which = td.get('name'), kind(td)
    if name in trail or len(trail) >= 32:
        raise ValueError('循环或过深的数据集依赖')
    if which == 'embedded':
        names, types = fields(td)
        rows = read_rows(td)
        return names, [[typed(v, t, display=True) for v,t in zip(row, types)] for row in rows[:limit]], 'embedded'
    if which == 'excel':
        path, header = _excel_file(doc, td)
        names, _, rows = read_excel(path, header=header)
        return names, rows[:limit], 'excel_cached'
    if which == 'sql':
        sql, args = _render_sql(td, params)
        if dialect == 'sqlite' and _text(td, 'Connection/DatabaseName').casefold() != 'frdemo':
            raise ValueError('该数据集不是 FRDemo，请明确指定配置了只读连接的外部方言')
        if dialect != 'sqlite' and dialect not in ('mysql', 'oracle', 'sqlserver', 'postgresql'):
            raise ValueError('未知数据库方言')
        res = dry_run_sql(sql, params=args, limit=limit, dialect=dialect, settings=doc.cfg)
        return res['columns'], [[row[k] for k in res['columns']] for row in res['rows']], res['mode']
    if which in ('relation', 'union', 'tree'):
        if any(el.get('FC') for el in td.findall('TDName')):
            raise ValueError('条件公式交由 FineReport 运行，无法可靠离线预览')
        columns, rows = None, []
        for source in sources(td):
            cols, data, _ = _data(doc, doc.get(source), params, limit, dialect, trail+(name,))
            if columns is not None and cols != columns:
                raise ValueError('关联数据集的列不一致')
            columns = cols
            rows.extend(data)
            if len(rows) >= limit:
                break
        if which == 'tree':
            # Tree expansion is computed by the designer. Report actual links for the sampled rows.
            i = int(_text(td, 'markFields'))
            j = _text(td, 'parentmarkFields')
            if j:
                rows = [row + [row[i], row[int(j)]] for row in rows]
                columns = columns + ['__node', '__parent']
        return columns, rows[:limit], 'tree_links' if which == 'tree' else 'union'
    raise ValueError('程序、存储过程或未知类型仅支持配置检查，不在本机执行')


def _validate_graph(doc, name, trail=()):
    if name in trail or len(trail) > 32:
        raise ValueError('数据集循环依赖或层级过深')
    for dep in sources(doc.get(name)):
        _validate_graph(doc, dep, trail+(name,))


def _tree(doc, td, spec):
    name = spec.get('source', _text(td, 'originalTableDataName'))
    src = doc.get(name)
    if src is td:
        raise ValueError('树不能引用自己')
    cols = spec.get('source_columns')
    if kind(src) == 'embedded':
        cols = fields(src)[0]
    elif not cols:
        cols = _data(doc, src, limit=1)[0]
    validate_names(cols)
    for key, node in [('id_field', 'markFields'), ('parent_field', 'parentmarkFields')]:
        field = spec.get(key, _text(td, node+'Name'))
        if not field and _text(td, node).isdigit():
            field = cols[int(_text(td, node))]
        if field not in cols:
            raise ValueError(f'{key} 未在来源字段中找到')
        _put(td, node, cols.index(field))
    if _text(td, 'markFields') == _text(td, 'parentmarkFields'):
        raise ValueError('ID 和父 ID 字段不能相同')
    for node in ('markFields', 'parentmarkFields'):
        _put(td, node+'Name', cols[int(_text(td, node))])
    _put(td, 'originalTableDataName', name)


def _relation(doc, td, spec):
    names = spec.get('sources', sources(td))
    if not isinstance(names, list) or len(names) < 2 or len(set(names)) != len(names):
        raise ValueError('请提供至少两个不同的来源数据集')
    conditions = spec.get('conditions', [None]*len(names) if 'sources' in spec else [n.get('FC') for n in td.findall('TDName')])
    if len(conditions) != len(names) or (kind(td) == 'union' and any(conditions)):
        raise ValueError('conditions 必须与来源一一对应，union 不接受条件')
    for node in td.findall('TDName'):
        td.remove(node)
    cols = None
    for i, (name, condition) in enumerate(zip(names, conditions)):
        src = doc.get(name)
        if kind(src) == 'embedded':
            columns = fields(src)[0]
            if cols is not None and cols != columns:
                raise ValueError('纵向合并要求字段相同，按键关联请用 left 或 inner')
            cols = columns
        node = XML.Element('TDName')
        if condition:
            node.set('FC', condition)
        node.text = XML.CDATA(name)
        td.insert(i + int(td.find('Desensitizations') is not None), node)
    child(td, 'Parameters')


SUPPORTED = {'embedded': {'columns', 'rows'}, 'sql': {'database_name', 'sql', 'params'},
             'procedure': {'database_name', 'sql', 'params'}, 'program': {'class_name', 'params'},
             'tree': {'source', 'id_field', 'parent_field', 'source_columns'},
             'relation': {'sources', 'conditions'}, 'union': {'sources'}, 'excel': {'file_path', 'header'}}


def _apply(doc, td, spec, creating):
    which = kind(td)
    if which not in SUPPORTED or not spec or set(spec) - SUPPORTED[which]:
        field = 'spec' if creating else 'changes'
        if which not in SUPPORTED:
            raise InputIssue(f'{field} 不支持此类型，请先调用 fr_inspect_dataset')
        raise InputIssue(f'{field} 需要非空的 {which} 配置，允许字段 ' + '、'.join(sorted(SUPPORTED[which])))
    if which in ('sql', 'procedure'):
        _query(td, spec, doc.cfg, creating)
    elif which == 'embedded':
        child(td, 'Parameters')
        child(td, 'DSName')
        names, types = column_spec(spec['columns']) if 'columns' in spec else fields(td)
        if not creating and (names, types) != fields(td) and (doc.refs(td.get('name')) or doc.warnings):
            _field_conflict(doc, td.get('name'), '已有引用或依赖不明确，不能改变字段名称、类型或顺序')
        rows = spec['rows'] if 'rows' in spec else read_rows(td)
        if not creating and names != fields(td)[0] and 'rows' not in spec:
            raise ValueError('修改列结构时请同时提供 rows 或使用 fr_edit_embedded_data')
        write_rows(td, names, types, rows)
    elif which == 'excel':
        attr = child(td, 'ExcelTableDataAttr')
        if creating or 'file_path' in spec:
            path = excel_path(doc.cfg, spec['file_path'], linked=True)
            attr.set('filePath', 'reportlets/' + path.relative_to(doc.cfg.reportlets_dir.resolve()).as_posix())
            attr.set('isFromEnv', 'true')
        if creating or 'header' in spec:
            if type(spec.get('header', True)) is not bool:
                raise ValueError('header 必须是布尔值')
            attr.set('needColumnName', str(spec.get('header', True)).lower())
        child(td, 'Parameters')
    elif which == 'tree':
        _tree(doc, td, spec)
    elif which in ('relation', 'union'):
        _relation(doc, td, spec)
    elif which == 'program':
        if creating or 'params' in spec:
            _parameters(td, spec.get('params', []))
        if creating or 'class_name' in spec:
            cls = spec['class_name']
            if not re.fullmatch(r'[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+', cls):
                raise ValueError('请填写已部署的 Java 数据集类全名')
            child(td, 'ClassTableDataAttr').set('className', cls)
    _validate_graph(doc, td.get('name'))


def _scope_warning(doc, td):
    from .validators.write_scope import scope_warning
    if hint := scope_warning(_text(td, 'Query')):
        doc.warnings.append(hint)


def _create(doc, name, which, spec, output, **save_options):
    doc.available(name)
    if which == 'example':
        if set(spec) - {'table', 'limit'}:
            raise ValueError('示例数据集只需 table 和 limit')
        table = checked_name(spec.get('table', '销量'))
        limit = max(1, min(1000, int(spec.get('limit', 50))))
        with closing(_connect_sqlite_ro(doc.cfg.demo_db)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                raise ValueError('FRDemo 中未找到表 ' + table)
            cursor = conn.execute(f'SELECT * FROM "{table}" LIMIT ?', (limit,))
            names = [c[0] for c in cursor.description]
            rows = [list(row) for row in cursor]
        if any(isinstance(v, bytes) for row in rows for v in row):
            raise ValueError('示例数据集不支持二进制字段')
        spec = {'columns': infer_columns(names, rows), 'rows': rows}
        which = 'embedded'
        doc.warnings.append('已导入 FRDemo 样本快照，不随演示库更新')
    if which not in SUPPORTED:
        raise InputIssue('kind 可选 ' + '、'.join(SUPPORTED) + '、example')
    td = XML.SubElement(doc.mapping, 'TableData', {'name': name, 'class': CLASSES[which]})
    if which != 'excel':
        XML.SubElement(td, 'Desensitizations', desensitizeOpen='false')
    _apply(doc, td, spec, True)
    if which == 'sql':
        _scope_warning(doc, td)
    return doc.save(output, dataset=describe(td, True), **save_options)


def fr_list_datasets(viewlet: str) -> dict:
    """列出 CPT、FRM、FVS 的模板数据集、类型和来源。服务器配置请用 fr_list_server_datasets。"""
    doc = Template(viewlet)
    return {'viewlet': doc.rel, 'count': len(doc.items), 'datasets': [describe(td) for td in doc.items]}


def fr_inspect_dataset(viewlet: str, dataset_name: str, probe_columns: bool = False) -> dict:
    """查看数据集类型、字段、参数、查询、来源和引用。probe_columns=true 尝试只读获取实际结果列。"""
    doc = Template(viewlet)
    td = doc.get(dataset_name)
    result = describe(td, True)
    if probe_columns:
        result['result_columns'] = _data(doc, td, limit=1)[0]
    refs = doc.refs(dataset_name)
    return dict(result, viewlet=doc.rel, reference_count=len(refs), references=refs[:100], warnings=doc.warnings)


def fr_create_dataset(viewlet: str, dataset_name: str, kind: str, spec: dict[str, Any],
                      output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """先用 fr_list_datasets 核对版本和名称，dry_run=true 仅试改。向已有模板新增数据集并另存。kind 为 sql(sql,database_name,params)、embedded(columns,rows)、excel(file_path,header)、
    example(table,limit) 从 FRDemo 提取内置样本、tree(source,id_field,parent_field)、relation(sources,conditions)、union(sources)、program(class_name,params)、procedure(sql,database_name,params)。
    列可写名称或 {name,type}。程序及存储过程只配置，不执行。"""
    return _create(Template(viewlet), dataset_name, kind, spec, output_viewlet, dry_run=dry_run)


def fr_update_dataset(viewlet: str, dataset_name: str, changes: dict[str, Any],
                      output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """先用 fr_list_datasets 核对版本和名称，dry_run=true 仅试改。修改 SQL 前先用 fr_check_dataset_dependencies 核对原字段，D002 不能靠换输出路径解决。按原类型局部修改数据集并另存，changes 使用 fr_create_dataset 的 spec 字段。重命名用 fr_rename_dataset。"""
    doc = Template(viewlet)
    td = doc.get(dataset_name)
    sites = _column_sites(doc) if 'sql' in changes else []
    old_sql = _text(td, "Query") if "sql" in changes else ""
    _apply(doc, td, changes, False)
    if 'sql' in changes and kind(td) == 'sql':
        _scope_warning(doc, td)
        from .validators.write_scope import changed_scope
        doc.warnings.extend(changed_scope(old_sql, _text(td, "Query")))
    if sites:
        from .column_refs import validate_projection
        validate_projection(doc.root, dataset_name, sites)
    if doc.refs(dataset_name):
        doc.warnings.append('该数据集有引用，请复核输出字段与原有绑定是否一致')
    return doc.save(output_viewlet, dry_run=dry_run, dataset=describe(td, True))


def _column_sites(doc):
    if doc.src.suffix.lower() != '.cpt':
        return []
    from .column_refs import workbook_dependencies
    return workbook_dependencies(doc.root)


def _field_conflict(doc, name, message, columns=None):
    sites = [r for r in _column_sites(doc) if r['dataset'] == name and
             (r['kind'] == 'opaque' or r['kind'] == 'field' and
              (not columns or r['column'] in columns))]
    detail = ', '.join(dict.fromkeys(
        f"{r['sheet']}/{r['block']}:{r['coord']} {r['role']} {r.get('column', '?')}" for r in sites))
    raise ValueError(message + ('；' + detail if detail else ''))


def fr_check_dataset_dependencies(viewlet: str, dataset_name: str | None = None,
                                  column: str | None = None) -> dict:
    """检查数据集引用。CPT 增列级依赖（条件、排序、汇总、分组、结果和父格）。
    可传 column 预查更名或删除该字段的影响；未识别的引用另列，不据此断定可删除。"""
    doc = Template(viewlet)
    sites = _column_sites(doc)
    results = []
    for td in ([doc.get(dataset_name)] if dataset_name is not None else doc.items):
        name = td.get('name')
        refs = doc.refs(name)
        local = [r for r in sites if r['dataset'] == name]
        field_refs = [r for r in local if r['kind'] == 'field']
        unresolved = [r for r in local if r['kind'] == 'opaque']
        results.append(dict(name=name, sources=sources(td), reference_count=len(refs), references=refs[:100],
                            references_truncated=len(refs)>100, column_dependencies=field_refs,
                            affected_columns=[r for r in field_refs if column is None or r['column']==column],
                            other_dependencies=[r for r in local if r['kind'] in ('parameter','cell')],
                            unresolved_dependencies=unresolved))
    return {'viewlet': doc.rel, 'datasets': results,
            'unused_candidates': [d['name'] for d in results if not d['reference_count']
                                  and not d['column_dependencies'] and not d['unresolved_dependencies']],
            'scope': '本模板静态引用，无法推断动态脚本拼接、跨文件引用或第三方插件', 'warnings': doc.warnings}


def fr_delete_dataset(viewlet: str, dataset_name: str, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """先用 fr_list_datasets 核对版本和名称，dry_run=true 仅试改。检查当前模板引用后另存删除版。仍有引用时拒绝写入，原文件不变。"""
    doc = Template(viewlet)
    td = doc.get(dataset_name)
    refs = doc.refs(dataset_name)
    if refs or doc.warnings:
        return {'ok': False, 'blocked_by_dependencies': True, 'reference_count': len(refs), 'references': refs[:100],
                'warnings': doc.warnings}
    doc.mapping.remove(td)
    return doc.save(output_viewlet, dry_run=dry_run, deleted=dataset_name)


def fr_rename_dataset(viewlet: str, dataset_name: str, new_name: str, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """先用 fr_list_datasets 核对版本和名称，dry_run=true 仅试改。另存并同步修改数据集名、静态公式、单元格、图表、字典、树和大屏数据绑定。"""
    doc = Template(viewlet)
    td = doc.get(dataset_name)
    doc.available(new_name)
    if doc.refs(new_name):
        raise InputIssue('new_name 已有外部引用，不能遮蔽原有绑定')
    hits = doc.refs(dataset_name, new_name)
    td.set('name', new_name)
    if _text(td, 'DSName') == dataset_name:
        _put(td, 'DSName', new_name)
    if doc.refs(dataset_name) or doc.warnings:
        raise ValueError('有无法可靠更新的引用，未写入')
    return doc.save(output_viewlet, dry_run=dry_run, previous=dataset_name, name=new_name, updated_count=len(hits), updated=hits[:100])


def fr_copy_dataset(source_viewlet: str, target_viewlet: str, dataset_name: str, new_name: str | None = None,
                    include_dependencies: bool = True, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """先用 fr_list_datasets 核对版本和名称，dry_run=true 仅试改。将数据集复制至目标模板的新版，可跨 CPT/FRM/FVS。默认递归复制树和关联的来源，重名冲突时停止。"""
    src = Template(source_viewlet)
    dst = Template(target_viewlet, src.cfg)
    copied = []
    def copy(name, dest, stack):
        if name in stack or len(stack) >= 32:
            raise ValueError('数据集存在循环或层级过深')
        td = src.get(name)
        if stack and any(d.get('name') == dest for d in dst.items):
            if include_dependencies and XML.tostring(td, with_tail=False) != XML.tostring(dst.get(dest), with_tail=False):
                raise ValueError(f'同名来源 {dest} 的定义不同，不能自动复用')
            return
        dst.available(dest)
        for dep in sources(td):
            if include_dependencies:
                copy(dep, dep, stack+(name,))
            else:
                dst.get(dep)
        dst.available(dest)
        clone = deepcopy(td)
        clone.set('name', dest)
        if _text(clone, 'DSName') == name:
            _put(clone, 'DSName', dest)
        dst.mapping.append(clone)
        copied.append(dest)
    copy(dataset_name, new_name or dataset_name, ())
    return dst.save(output_viewlet, dry_run=dry_run, copied=copied, copied_from=src.rel)


def fr_preview_dataset(viewlet: str, dataset_name: str, params: dict[str, Any] | None = None,
                       limit: int = 20, dialect: str = 'sqlite') -> dict:
    """预览最多 50 行。支持内置、Excel、FRDemo 快照、只读外部 SQL、无条件合并、树的父子关系。不会执行程序或过程。"""
    doc = Template(viewlet)
    cols, data, mode = _data(doc, doc.get(dataset_name), params, max(1, min(limit, 50)), dialect)
    keys = preview_keys(cols)
    result = dict(viewlet=doc.rel, dataset=dataset_name, mode=mode, columns=keys, row_count=len(data),
                  rows=[dict(zip(keys, row)) for row in data])
    if keys != cols:
        result['column_map'] = [{'column': i, 'name': name, 'key': key}
                                for i, (name, key) in enumerate(zip(cols, keys), 1)]
        doc.warnings.append('存在空列名或重名列，预览使用临时键。编辑时请使用 column_map 中的整数列号。')
    if mode == 'excel_cached':
        doc.warnings.append(EXCEL_NOTICE)
    if doc.warnings:
        result['warnings'] = doc.warnings
    return result


def fr_edit_embedded_data(viewlet: str, dataset_name: str, operations: list[dict[str, Any]],
                          output_viewlet: str | None = None) -> dict:
    """原生内置表另存。行号 row 从 1 开始，column 用唯一列名或从 1 开始的整数列号，空名或重名列需按位置编辑、整行用数组。op 为 set_cell(row,column,value)、insert_row/set_row(row,values)、
    delete_row(row)、append_rows/replace_rows(rows)、add_column(name,type,default)、delete_column(column)、rename_column(column,name)。"""
    doc = Template(viewlet)
    td = doc.get(dataset_name)
    if kind(td) != 'embedded':
        raise ValueError('该数据集不是内置数据集')
    actions = {op.get('op') for op in operations}
    if actions & {'add_column', 'delete_column', 'rename_column'}:
        refs = doc.refs(dataset_name)
        if doc.warnings or (refs and actions & {'delete_column', 'rename_column'}):
            _field_conflict(doc, dataset_name, '存在绑定或依赖不明确，不能直接删除或更名字段，请先调整依赖')
        if any(kind(other) in ('union', 'relation') and dataset_name in sources(other) for other in doc.items):
            raise ValueError('该表参与纵向合并，不能单独增加字段')
    count = edit_rows(td, operations)
    return doc.save(output_viewlet, row_count=count, columns=fields(td)[0])


def fr_import_excel(viewlet: str, dataset_name: str, file_path: str, mode: str = 'embedded',
                    sheet: str | None = None, header: bool = True, output_viewlet: str | None = None) -> dict:
    """读取 .xlsx 或 .xls 并另存。embedded 导入指定表缓存值，link 链接 reportlets 下首表。路径用模板根相对路径或 FR_EXCEL_DIR 内绝对路径。"""
    doc = Template(viewlet)
    if mode not in ('embedded', 'link') or (mode == 'link' and sheet is not None):
        raise ValueError('mode 用 embedded 或 link，链接只支持首表')
    path = excel_path(doc.cfg, file_path, linked=mode == 'link')
    names, types, rows = read_excel(path, sheet, header)
    doc.warnings.append(EXCEL_NOTICE)
    if mode == 'link':
        res = _create(doc, dataset_name, 'excel', {'file_path': str(path), 'header': header}, output_viewlet)
    else:
        cols = [{'name': n, 'type': t} for n, t in zip(names, types)]
        res = _create(doc, dataset_name, 'embedded', {'columns': cols, 'rows': rows}, output_viewlet)
    return dict(res, mode=mode, row_count=len(rows), columns=names)


def fr_create_tree_dataset(viewlet: str, dataset_name: str, source: str, id_field: str, parent_field: str,
                           source_columns: list[str] | None = None, output_viewlet: str | None = None) -> dict:
    """以 ID 和父 ID 字段创建原生递归树。不能离线取列时，source_columns 按实际返回顺序列出全部列名。"""
    return _create(Template(viewlet), dataset_name, 'tree', dict(source=source, id_field=id_field,
                   parent_field=parent_field, source_columns=source_columns), output_viewlet)


def _join(doc, name, left, right, lk, rk, join, output):
    tables = [doc.get(left), doc.get(right)]
    sql_mode = all(kind(t) == 'sql' for t in tables)
    if not sql_mode and any(kind(t) not in ('embedded', 'excel') for t in tables):
        raise ValueError('按键关联要求同库 SQL 或两个内置/Excel 来源')
    if sql_mode:
        databases = {_text(t, 'Connection/DatabaseName') for t in tables}
        if len(databases) != 1:
            raise ValueError('两份 SQL 需要相同数据库连接')
    def read_source(t):
        if kind(t) == 'excel':
            path, header = _excel_file(doc, t)
            names, types, rows = read_excel(path, header=header)
            doc.warnings.append(EXCEL_NOTICE)
            return names, rows, types
        names, rows, _ = _data(doc, t, limit=1 if sql_mode else MAX_CELLS)
        return names, rows, None if sql_mode else fields(t)[1]

    a, b = map(read_source, tables)
    for cols, key in ((a[0], lk), (b[0], rk)):
        validate_names(cols)
        if key not in cols:
            raise ValueError(f'找不到关联字段 {key}')
    ia, ib = a[0].index(lk), b[0].index(rk)
    names = list(a[0])
    indexes = [i for i in range(len(b[0])) if i != ib]
    for i in indexes:
        column = b[0][i]
        while column.casefold() in {n.casefold() for n in names}:
            column = 'right_' + column
        names.append(column)
    if sql_mode:
        def q(value):
            return '"' + value.replace('"', '""') + '"'
        columns = [f'a.{q(c)}' for c in a[0]] + [f'b.{q(b[0][i])} AS {q(n)}' for i,n in zip(indexes,names[len(a[0]):])]
        sa, sb = [_text(t, 'Query').rstrip(';') for t in tables]
        sql = (f"SELECT {', '.join(columns)} FROM (\n{sa}\n) a {join.upper()} JOIN (\n{sb}\n) b "
               f'ON a.{q(lk)} = b.{q(rk)}')
        params = {}
        for table in tables:
            for p in _params(table):
                if p['name'] in params and params[p['name']] != p:
                    raise ValueError('来源参数定义冲突')
                params[p['name']] = p
        spec = dict(database_name=databases.pop(), sql=sql, params=list(params.values()))
        doc.warnings.append('关联 SQL 内含两份查询的副本，修改来源 SQL 定义后需重新生成')
        return dict(_create(doc, name, 'sql', spec, output), mode='sql_join')
    lookup = {}
    for row in b[1]:
        if row[ib] is not None:
            lookup.setdefault(row[ib], []).append([row[i] for i in indexes])
    rows = []
    for row in a[1]:
        for extra in lookup.get(row[ia], [[None]*len(indexes)] if join == 'left' else []):
            if (len(rows)+1) * len(names) > MAX_CELLS:
                raise ValueError('关联结果超过 100 万单元格')
            rows.append(row+extra)
    columns = [{'name': n, 'type': k} for n, k in zip(names, a[2] + [b[2][i] for i in indexes])]
    doc.warnings.append('关联结果为内置快照，数据源变更后需重新生成')
    return dict(_create(doc, name, 'embedded', {'columns': columns, 'rows': rows}, output), mode='embedded_join')


def fr_create_relation_dataset(viewlet: str, dataset_name: str, sources: list[str],
                               conditions: list[str | None] | None = None, join_type: str = 'union',
                               left_key: str | None = None, right_key: str | None = None,
                               output_viewlet: str | None = None) -> dict:
    """union 使用原生 ConditionTableData，可逐来源传 conditions。left/inner 按左右键连接两份数据，FRDemo 用 SQL，内置或 Excel 用快照。"""
    doc = Template(viewlet)
    if join_type == 'union':
        if left_key or right_key:
            raise ValueError('请指定 left 或 inner 进行按键关联')
        spec = {'sources': sources}
        if conditions is not None:
            spec['conditions'] = conditions
        return _create(doc, dataset_name, 'relation', spec, output_viewlet)
    if join_type not in ('left', 'inner') or len(sources) != 2 or not left_key or not right_key or conditions:
        raise ValueError('left/inner 要求两个来源和左右关联字段，不接受 conditions')
    return _join(doc, dataset_name, *sources, left_key, right_key, join_type, output_viewlet)


def fr_list_server_datasets(query: str = '') -> dict:
    """只读查询本机 FineDB 快照中的服务器数据集名称和类型，按名称筛选。不是在线目录，不返回业务行或连接凭据。"""
    return server_datasets(Settings.load(), query)


TOOLS = (fr_list_datasets, fr_inspect_dataset, fr_create_dataset, fr_update_dataset, fr_delete_dataset,
         fr_rename_dataset, fr_copy_dataset, fr_preview_dataset, fr_edit_embedded_data, fr_import_excel,
         fr_create_relation_dataset, fr_create_tree_dataset, fr_list_server_datasets, fr_check_dataset_dependencies)

