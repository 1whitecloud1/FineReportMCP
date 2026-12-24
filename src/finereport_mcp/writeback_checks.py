"""Fail-closed mapping, schema, dependency and static DML checks. No driver is imported."""
from __future__ import annotations

from collections import Counter
import re

from .cell_io import keys, named
from .data_columns import _schema
from .validators.write_scope import mapping_warnings, same_source
from .gates import run_sql_gate
from .validators.writeback_sql import IDENT
from .writeback_model import VERIFIER, cell_index, controls, inspect_sheet
from .form_audit import constraints, lineage
from .form_expression import parse, refs


def identifier(value):
    if not re.fullmatch(IDENT,named(value,'标识符')):
        raise ValueError('只允许非数字开头的字母、汉字、数字和下划线标识符')
    return value


def connection_name(value):
    if not re.fullmatch(r'[\w.-][\w. -]{0,127}',named(value,'连接名')):
        raise ValueError('请使用已声明的连接名称，不接受 URL、连接串或 SQL')
    return value


def column_list(value):
    if not isinstance(value,list) or not 1<=len(value)<=512:
        raise ValueError('字段或键需要非空数组，最多 512 列')
    names=[identifier(x) for x in value]
    if len(set(n.casefold() for n in names))!=len(names):
        raise ValueError('重复字段')
    return names


def index_catalog(spec):
    """An explicit closed metadata snapshot, never a claim about a live database."""
    if spec is None:
        return None
    if not isinstance(spec,list) or len(spec)>128:
        raise ValueError('catalog 应为最多 128 张目标表的字段与键声明')
    result={}
    for table in spec:
        keys(table,{'connection','schema','table','columns','primary_key','unique_keys','constraints'},'表声明')
        key=(connection_name(table.get('connection')),identifier(table['schema']) if 'schema' in table else '',
             identifier(table.get('table')))
        columns=set(column_list(table.get('columns')))
        constraints(table,columns)
        unique=table.get('unique_keys',[])
        if not isinstance(unique,list):
            raise ValueError('unique_keys 应为键组合数组')
        groups=[set(column_list(group)) for group in unique]
        if 'primary_key' in table:
            groups.append(set(column_list(table['primary_key'])))
        if not groups or any(not group<=columns for group in groups):
            raise ValueError('必须声明包含于 columns 的主键或唯一键')
        if key in result:
            raise ValueError('表声明重复')
        result[key]=(columns,groups)
    return result


def _gate(item):
    """Review all DML shapes implied by this config. Do not write SQL into the CPT."""
    cols=[f['column'] for f in item['fields']]
    target='.'.join(x for x in (item['schema'],item['table']) if x)
    key=item['keys']
    where=' AND '.join(k+'=?' for k in key)
    mutable=[c for c in cols if c not in key]
    mode=item['mode']
    operations=[]
    if mode in ('insert','intelligent'):
        operations.append(('insert',f"INSERT INTO {target} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",cols))
    if mode in ('update','intelligent'):
        if not mutable:
            raise ValueError('更新至少需要一个非键字段')
        assignment=', '.join(c+'=?' for c in mutable)
        operations.append(('update',f'UPDATE {target} SET {assignment} WHERE {where}',mutable+key))
    if mode in ('delete','intelligent'):
        operations.append(('delete',f'DELETE FROM {target} WHERE {where}',key))
    if not operations:
        raise ValueError('未知提交类型')
    reports=[]
    for kind,sql,columns in operations:
        gate=run_sql_gate(sql,params=columns,mode='writeback')
        reports.append(dict(mode='writeback',operation=kind,parameters=columns,passed=gate['passed'],
                            issues=[r['code'] for r in gate['checks'] if r['level']!='PASS']))
    return reports


def _mapping_errors(root, mapping, params, strict):
    src=mapping['source']
    if src=='group':
        if not mapping['exists']:
            return ['单元格组成员缺失或重复']
        return [error for v in mapping['members']
                for error in _mapping_errors(root,dict(v,source='cell'),params,strict)]
    if src=='cell':
        if not mapping.get('exists'):
            return ['字段引用不存在或不唯一的单元格']
        if strict and mapping.get('ambiguous'):
            return ['模板字段或控件来源不唯一，或引用了图表']
        if mapping.get('dataset'):
            fields=_schema(root,mapping['dataset'])
            if fields is None:
                return ['无法验证模板数据集的投影'] if strict else []
            if mapping.get('template_field') not in fields:
                return ['模板数据集字段不存在']
    elif src=='parameter':
        if mapping['parameter'] not in params:
            return ['未声明的填报参数']
    elif src=='master_cell':
        source=mapping['master_cell']
        reports=[s for s in root.findall('Report') if s.get('name')==source['sheet']]
        if len(reports)!=1 or cell_index(reports[0]).get(source['cell']) is None:
            return ['主表来源单元格不存在']
    elif src=='formula' and not strict:
        if any(p not in params for p in mapping['parameters']):
            return ['公式中的填报参数未声明']
    elif src=='literal' and not strict:
        return []
    else:
        return ['无法证明来源有效，拒绝自由表达式或未知映射']
    return []


def _submit_errors(root,item,catalog,params,issues,checks,strict,path):
    if item['kind']!='builtin':
        if strict:
            issues.append(path+': 自定义提交器只读')
        return
    start=len(issues)
    try:
        if strict and (item.get('unknown_nodes') or (item.get('conditional') and not item.get('nonblank_fields'))):
            raise ValueError('含未知节点或复杂提交条件，不能证明结构化 DML 与原条件一致')
        table=(connection_name(item.get('connection')),identifier(item['schema']) if item.get('schema') else '',
               identifier(item.get('table')))
        fields=column_list([c['column'] for c in item['fields']])
        key=column_list(item['keys'])
        if catalog is not None:
            if table not in catalog:
                raise ValueError('连接、表或 schema 不在允许清单')
            cols,groups=catalog[table]
            if not set(fields)<=cols:
                raise ValueError('存在未声明的目标字段')
            if set(key) not in groups:
                raise ValueError('匹配键不等于已声明的主键或唯一键')
        elif strict:
            raise ValueError('编辑时必须提供目标表字段及键清单')
        for field in item['fields']:
            issues.extend(path+'/'+field['column']+': '+v for v in _mapping_errors(root,field,params,strict))
        if len(issues)==start:
            reports=_gate(item)
            checks.extend(dict(submitter=path,**g) for g in reports)
            if any(not c['passed'] for c in reports):
                raise ValueError('写回 SQL 门禁失败')
    except (ValueError,TypeError) as exc:
        issues.append(path+': '+str(exc))
    seen=set()
    for event in item['events']:
        name=event.get('name')
        if not name or name in seen or not event.get('job'):
            issues.append(path+': 提交事件重名或事件类型不可验证')
        else:
            seen.add(name)
            _submit_errors(root,event['job'],catalog,params,issues,checks,strict,path+'/'+name)


def _link(manifest, endpoint):
    keys(endpoint,{'sheet','submitter','column'},'主明细端点')
    sheet,sub,col=(named(endpoint.get(k)) for k in ('sheet','submitter','column'))
    matches=[(item,field) for record in manifest if record['sheet']==sheet for item in record['submitters']
             if item['name']==sub for field in item['fields'] if field['column']==col]
    if len(matches)!=1:
        raise ValueError('主表或明细表端点不唯一')
    return matches[0]


def _relations(manifest,relations):
    if not isinstance(relations,list) or len(relations)>128:
        raise ValueError('relations 应为主明细关联数组')
    pairs = {}
    for relation in relations:
        keys(relation,{'master','detail'},'主明细关系')
        parent,src=_link(manifest,relation.get('master'))
        detail,dest=_link(manifest,relation.get('detail'))
        master=relation['master']['sheet']
        if (not src['key'] or parent is detail or parent['kind'] != 'builtin' or detail['kind'] != 'builtin'
                or parent.get('connection') != detail.get('connection')):
            raise ValueError('主明细必须为同连接的不同提交器，来源必须为主表键')
        same_sheet = master == relation['detail']['sheet']
        if same_sheet:
            if not same_source(src, dest):
                raise ValueError('同表明细字段必须引用同一主键格 cell 或同一参数，跨工作表才用 master_cell')
            if (parent['mode'] in ('insert', 'intelligent') and detail['mode'] in ('insert', 'intelligent')
                    and parent['order'] >= detail['order']):
                raise ValueError('同表新增时请将主表提交器排在明细之前')
            if parent['mode'] == detail['mode'] == 'delete' and parent['order'] <= detail['order']:
                raise ValueError('同表删除时请将明细提交器排在主表之前')
        elif not (src['source']=='cell' and dest.get('master_cell')==dict(sheet=master,cell=src['cell'])
                  or src['source']=='parameter' and src['parameter']==dest.get('parameter')):
            raise ValueError('明细字段必须实际引用主表键单元格或同一个参数')
        required, used, destinations = pairs.setdefault((id(parent),id(detail)),(set(parent['keys']),set(),set()))
        if src['column'] in used or dest['column'] in destinations:
            raise ValueError('relations 不可重复使用同一个关联端点')
        used.add(src['column'])
        destinations.add(dest['column'])
    if any(required != used for required, used, _ in pairs.values()):
        raise ValueError('relations 必须逐列覆盖主表完整复合键，不能只传部分字段')


def _with_jobs(entries):
    for item in entries:
        yield item
        yield from _with_jobs(event['job'] for event in item['events'] if event['job'])


def _check_master_refs(manifest, issues):
    edges={}
    for row in manifest:
        for item in _with_jobs(row['submitters']):
            for field in item['fields']:
                if field['source']!='master_cell':
                    continue
                ref=field['master_cell']
                matches=[entry for other in manifest if other['sheet']==ref['sheet']
                         for entry in other['submitters'] if entry.get('connection')==item.get('connection')
                         and any(v.get('cell')==ref['cell'] and v['key'] for v in entry['fields'])]
                if len(matches)!=1:
                    issues.append('跨表来源不是唯一的同连接主表键')
                edges.setdefault(row['sheet'],set()).add(ref['sheet'])
    pending=set(edges)
    while pending:
        ready={s for s in pending if not edges[s] & pending}
        if not ready:
            issues.append('主明细工作表引用成环')
            break
        pending-=ready


def review(root,catalog=None,relations=None,overrides=None,*,samples=None):
    """One independent diagnostic per sheet; override nodes are not attached to the source."""
    definitions=catalog
    catalog=index_catalog(catalog)
    overrides=overrides or {}
    declared=[p.get('name') for tag in ('Parameters','ReportParameterAttr')
              for p in root.findall(tag+'/Parameter/Attributes')]
    params={p for p,count in Counter(declared).items() if p and count==1}
    meta,summary,issues,warnings=[],[],[],[]
    for i,report in enumerate(root.findall('Report')):
        node=overrides.get(i)
        strict=node is not None
        record=inspect_sheet(report,i,node)
        meta.append(record)
        errors,checks=[],[]
        if record['node_count']>1:
            errors.append('重复 ReportWriteAttr')
        if record['unknown_nodes'] and strict:
            errors.append('存在未知的提交配置，仅支持读取')
        entries=record['submitters']
        names=[s['name'] for s in entries]
        if len(names)!=len(set(names)) or not all(names):
            errors.append('提交器缺名或重名')
        for s in entries:
            _submit_errors(root,s,catalog,params,errors,checks,strict,s['name'] or '(unnamed)')
        cells=cell_index(report) if strict and record['validators'] else {}
        for v in record['validators']:
            if v['class']!=VERIFIER:
                if strict:
                    errors.append('自定义校验器仅支持读取')
                continue
            if not v['rules'] or any(not r['formula'] or not r['message'] for r in v['rules']):
                errors.append('校验器缺少公式或消息')
            for rule in v['rules']:
                if strict:
                    try:
                        tree=parse(rule['formula'])
                        used=refs(tree)
                        if tree[0] not in ('AND','OR','NOT','EXACT','<','>','<=','>=','=','<>') or not used or any(cells.get(c) is None for c in used):
                            raise ValueError
                    except (ValueError,TypeError):
                        errors.append('校验器引用不存在或无法静态证明公式有效')
                if any(p not in params for p in re.findall(r'\$([^\W\d]\w*)',rule['formula'])):
                    errors.append('校验公式引用未声明参数')
        for attr in ([node] if strict else report.findall('ReportWriteAttr')):
            if any(isinstance(x.tag,str) and x.tag.lower() in ('sql','query','commandtext','sqlstatement','statement')
                   for x in attr.iter()):
                errors.append('不接受写回原始 SQL 节点；只允许结构化 DMLConfig')
        if entries and catalog is None:
            warnings.append('未提供离线字段清单，数据库字段与键未核实')
        if any(s['kind']!='builtin' or any(f['source'] in ('formula','literal') for f in s['fields']) for s in entries):
            warnings.append('存在只读公式、常量或自定义提交器，未执行')
        summary.append(dict(sheet=record['sheet'],index=i,configured=record['configured'],passed=not errors,
                            issues=errors,writeback_gates=checks))
    ui=controls(root)
    if ui['page_checks']['conflicting_shortcuts']:
        warnings.append('多个填报按钮声明了相同快捷键，请核对作用范围')
    if ui['page_checks']['unverified_row_targets']:
        warnings.append('增删行按钮未找到明确的纵向扩展目标，请核对 FixCell')
    if any(b['fail_verify_submit'] for b in ui['buttons']):
        issues.append('提交按钮允许校验失败后继续提交')
    if not any(b["widget_class"].split(".")[-1]!="Verify" for b in ui["buttons"]) and any(s['submitters'] for s in meta):
        warnings.append('没有显式提交按钮，可能使用系统工具栏')
    if ui['listeners']:
        warnings.append('发现提交监听器，仅核对静态配置，未触发')
    if relations is not None:
        try:
            _relations(meta,relations)
        except ValueError as exc:
            issues.append(str(exc))
    _check_master_refs(meta,issues)
    warnings.extend(mapping_warnings(root,meta))
    sources,diagnostics=lineage(root,meta,definitions,samples)
    for d in diagnostics:
        (issues if d['level']=='FAIL' else warnings).append(
            "{code} {location} {reason}。{fix}".format(**d))
    passed=not issues and all(s['passed'] for s in summary)
    return dict(passed=passed,status='blocked' if not passed else ('partial' if warnings else 'passed'),
                sheets=summary,issues=issues,warnings=list(dict.fromkeys(warnings)),**ui,
                lineage=sources,mapping_findings=diagnostics,
                catalog='provided' if catalog is not None else 'not_verified',
                database='not_verified',submit_executed=False,preview='not_verified')
