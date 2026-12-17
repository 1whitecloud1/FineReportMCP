"""Construct only native ReportWriteAttr children. Configuration has no execute path."""
from __future__ import annotations

from copy import deepcopy
import re

from lxml import etree as XML

from .cell_io import address, boolean, grid_cell, keys, named, number, put
from .storage import child, unique
from .writeback_checks import column_list, connection_name, identifier
from .writeback_model import BUILTIN, JOB, MODES, VERIFIER, VERIFIERS, label, visitors, _mapping, cell_index
from .xml_engine import parse_a1

ATTRS={'name','connection','schema','table','mode','keys','fields'}
MAPPING={'column','cell','cells','parameter','template_field','master_cell','skip_unmodified'}


def _list(values,limit=256):
    if not isinstance(values,list) or not 1<=len(values)<=limit:
        raise ValueError(f'请提供 1–{limit} 项的数组')
    return values


def _find(entries,name):
    return unique([n for n in entries if label(n)==name],name)


def _set_type(config,mode):
    if not isinstance(mode,str) or mode not in MODES:
        raise ValueError('提交类型只接受 insert/update/delete/intelligent')
    config.set('class','com.fr.write.config.'+MODES[mode])


def _set_keys(config,names):
    chosen=set(column_list(names))
    columns=config.findall('ColumnConfig')
    if not chosen<={n.get('name') for n in columns}:
        raise ValueError('提交键必须已映射')
    for col in columns:
        col.set('isKey',boolean(col.get('name') in chosen))


def _coord(parent,ref):
    c,r=parse_a1(address(ref))
    XML.SubElement(parent,'ColumnRow',column=str(c),row=str(r))


def _source(spec):
    kinds=set(spec)&{'cell','cells','parameter','master_cell'}
    if len(kinds)!=1:
        raise ValueError('字段必须且只能选择一个来源')
    if 'cell' in kinds:
        result=XML.Element('ColumnRow')
        c,r=parse_a1(address(spec['cell']))
        result.attrib.update(dict(column=str(c),row=str(r)))
        return result
    if 'cells' in kinds:
        group=XML.Element('ColumnRowGroup')
        coords=[address(c) for c in _list(spec['cells'])]
        if len(coords)!=len(set(coords)):
            raise ValueError('重复的单元格组成员')
        for ref in coords:
            _coord(group,ref)
        return group
    if 'parameter' in kinds:
        expression='=$'+identifier(spec['parameter'])
    else:
        ref=spec['master_cell']
        keys(ref,{'sheet','cell'},'主表引用')
        sheet=named(ref.get('sheet'))
        if not re.fullmatch(r'[\w -]{1,100}',sheet):
            raise ValueError('跨表公式不支持此工作表名称')
        if not sheet.isalnum():
            sheet="'"+sheet+"'"
        expression='='+sheet+'!'+address(ref.get('cell'))
    node=XML.Element('O',{'t':'XMLable','class':'com.fr.base.Formula'})
    put(node,'Attributes',expression)
    return node


def _change_fields(config,specs,report,*,actions=False):
    seen=set()
    cells=cell_index(report)
    for spec in _list(specs,512):
        keys(spec,MAPPING|({'action'} if actions else set()),'写回字段')
        name=identifier(spec.get('column'))
        if name.casefold() in seen:
            raise ValueError('同一字段不可以修改两次')
        seen.add(name.casefold())
        matches=[n for n in config.findall('ColumnConfig') if n.get('name')==name]
        action=spec.get('action') if actions else ('update' if matches else 'add')
        if action not in ('add','update','remove'):
            raise ValueError('字段操作仅支持 add/update/remove')
        if action=='add':
            if matches:
                raise ValueError('目标字段已存在')
            col=XML.Element('ColumnConfig',name=name,isKey='false',skipUnmodified='false')
            current=config.findall('ColumnConfig')
            pos=config.index(current[-1])+1 if current else config.index(unique(config.findall('Table'),'表'))+1
            config.insert(pos,col)
        else:
            col=unique(matches,'已有字段')
        if action=='remove':
            keys(spec,{'action','column'})
            if set(col.attrib)-{'name','isKey','skipUnmodified'} or _mapping(col,cells)['source']=='unknown':
                raise ValueError('被移除字段带有未知扩展')
            config.remove(col)
            continue
        if 'skip_unmodified' in spec:
            col.set('skipUnmodified',boolean(spec['skip_unmodified']))
        if action=='add' or set(spec)&{'cell','cells','parameter','master_cell'}:
            value=_source(spec)
            old=[n for n in col if n.tag in ('ColumnRow','ColumnRowGroup','O')]
            if old:
                old=unique(old,'旧映射')
                if _mapping(col,cells)['source']=='unknown':
                    raise ValueError('旧来源含未知结构')
                if old.tag=='ColumnRow' and value.tag=='ColumnRow':
                    old.attrib.update(value.attrib)
                else:
                    value.tail=old.tail
                    col.replace(old,value)
            else:
                col.append(value)
        if 'template_field' in spec and _mapping(col,cells).get('template_field')!=named(spec['template_field']):
            raise ValueError('声明的模板字段与实际控件名或数据列不符')


def _configure(node,spec,report,*,new):
    keys(spec,ATTRS,'提交器')
    if new:
        if not {'connection','table','mode','keys','fields'}<=spec.keys():
            raise ValueError('新增提交器必须提供连接、表、类型、字段和匹配键')
        attr=XML.SubElement(node,'Attributes')
        dml=XML.SubElement(node,'DMLConfig')
        table=XML.SubElement(dml,'Table',schema='')
        XML.SubElement(dml,'Condition',{'class':'com.fr.data.condition.ListCondition'})
    else:
        attr=unique(node.findall('Attributes'),'提交连接')
        dml=unique(node.findall('DMLConfig'),'DMLConfig')
        table=unique(dml.findall('Table'),'提交表')
    if 'connection' in spec:
        attr.set('dsName',connection_name(spec['connection']))
    if 'table' in spec:
        table.set('name',identifier(spec['table']))
    if 'schema' in spec:
        table.set('schema',identifier(spec['schema']) if spec['schema']!='' else '')
    if 'mode' in spec:
        _set_type(dml,spec['mode'])
    if 'fields' in spec:
        _change_fields(dml,spec['fields'],report)
    if 'keys' in spec:
        _set_keys(dml,spec['keys'])


def _upsert(attr,report,submitters):
    seen=set()
    for spec in _list(submitters,64):
        keys(spec,ATTRS,'内置提交')
        name=named(spec.get('name'))
        if name in seen:
            raise ValueError('同一提交器不可重复修改')
        seen.add(name)
        items=[n for n in visitors(attr) if label(n)==name]
        if items:
            node=unique(items,'提交器')
            if node.get('class')!=BUILTIN:
                raise ValueError('不能改写自定义提交器')
        else:
            node=XML.Element('SubmitVisitor',{'class':BUILTIN})
            put(node,'Name',name)
            existing=visitors(attr)
            attr.insert(attr.index(existing[-1])+1 if existing else 0,node)
        _configure(node,spec,report,new=not items)


def _order(parent,items,names):
    if not isinstance(names,list) or len(items)!=len(names) or not all(isinstance(n,str) for n in names):
        raise ValueError('order 必须列出完整执行顺序')
    if len(set(names))!=len(names):
        raise ValueError('order 包含重名项')
    positions=[parent.index(n) for n in items]
    ordered=[deepcopy(_find(items,name)) for name in names]
    for pos,node in zip(positions,ordered):
        parent[pos]=node


def _rules(attr,report,rules):
    seen=set()
    for spec in _list(rules,64):
        keys(spec,{'name','cell','operator','value','message','action'},'校验规则')
        name=named(spec.get('name'))
        if name in seen:
            raise ValueError('重复校验器')
        seen.add(name)
        found=[n for n in attr if n.tag in VERIFIERS and label(n)==name]
        mode=spec.get('action','set')
        if mode not in ('set','remove'):
            raise ValueError('校验器只支持 set/remove')
        if found or mode=='remove':
            v=unique(found,'校验器')
            if v.get('class')!=VERIFIER or v.tag!='TopVerifier':
                raise ValueError('旧版或自定义校验器只读')
            rule=unique(v.findall('VerifyItem'),'校验项')
            if ([n.tag for n in rule]!=['O','message'] or len(rule.find('message'))
                    or set(rule.attrib)-{'class'} or rule.get('class')!='com.fr.data.VerifyItem'
                    or [n.tag for n in rule.find('O')]!=['Attributes']
                    or len(rule.find('O/Attributes'))):
                raise ValueError('校验项带有未知扩展')
            if mode=='remove':
                keys(spec,{'name','action'})
                if ([n.tag for n in v]!=['name','VerifyItem'] or len(v.find('name')) or set(v.attrib)-{'class'}
                        or any(n.attrib for n in (v.find('name'),rule.find('message'),rule.find('O/Attributes')))
                        or set(rule.find('O').attrib)-{'class','t'}):
                    raise ValueError('该校验器含未知节点')
                attr.remove(v)
                continue
            formula=unique(rule.findall('O'),'校验公式')
            if formula.get('class')!='com.fr.base.Formula':
                raise ValueError('不支持此公式类型')
        else:
            v=XML.SubElement(attr,'TopVerifier',{'class':VERIFIER})
            put(v,'name',name)
            rule=XML.SubElement(v,'VerifyItem',{'class':'com.fr.data.VerifyItem'})
            formula=XML.SubElement(rule,'O',{'t':'XMLable','class':'com.fr.base.Formula'})
        ref=address(spec.get('cell'))
        grid_cell(report.find('CellElementList'),ref)
        operator=spec.get('operator')
        if operator=='not_empty' and 'value' not in spec:
            expression=f'=LEN({ref})>0'
        elif operator in ('=','<>','>','>=','<','<='):
            val=number(spec.get('value'),-1e15,1e15)
            expression=f'={ref}{operator}{val}'
        else:
            raise ValueError('校验只支持 not_empty 或数值比较')
        message=named(spec.get('message'))
        if message.startswith(('=','<')) or len(message)>512:
            raise ValueError('请使用普通文本校验消息')
        put(formula,'Attributes',expression)
        put(rule,'message',message)


def _event(dml,report,spec):
    keys(spec,{'action','name','job','order'},'提交事件')
    action=spec.get('action')
    if action=='reorder':
        keys(spec,{'action','order'})
        _order(dml,dml.findall('NameSubmitJob'),spec.get('order'))
        return
    name=named(spec.get('name'))
    existing=[n for n in dml.findall('NameSubmitJob') if n.get('name')==name]
    if action=='add' and not existing:
        keys(spec,{'action','name','job'})
        event=XML.SubElement(dml,'NameSubmitJob',name=name)
        job=XML.SubElement(event,'SubmitJob',{'class':JOB})
        _configure(job,spec.get('job'),report,new=True)
    elif action=='remove':
        keys(spec,{'action','name'})
        event=unique(existing,'提交事件')
        if len(event)!=1 or event[0].get('class')!=JOB:
            raise ValueError('自定义事件只读')
        dml.remove(event)
    else:
        raise ValueError('只支持 add/remove/reorder，事件名称不能重复')


def patch_sheet(attr,report,request):
    """Patch the detached attribute. Unknown siblings are never reconstructed."""
    keys(request,{'sheet','submitters','order','validators','target','fields','mode','keys','event'},'工作表')
    if 'submitters' in request:
        _upsert(attr,report,request['submitters'])
    if 'order' in request:
        _order(attr,visitors(attr),request['order'])
    if 'validators' in request:
        _rules(attr,report,request['validators'])
    if set(request)&{'fields','mode','keys','event'}:
        visitor=_find(visitors(attr),named(request.get('target')))
        if visitor.get('class')!=BUILTIN:
            raise ValueError('自定义提交器只读')
        dml=unique(visitor.findall('DMLConfig'),'DMLConfig')
        if 'fields' in request:
            _change_fields(dml,request['fields'],report,actions=True)
        if 'keys' in request:
            _set_keys(dml,request['keys'])
        if 'mode' in request:
            _set_type(dml,request['mode'])
        if 'event' in request:
            _event(dml,report,request['event'])
    if not set(request)-{'sheet','target'}:
        raise ValueError('空的工作表变更')
