"""Generate acceptance inputs from reviewer-owned facts. No application logic by industry."""
from __future__ import annotations

from copy import deepcopy
from datetime import date,timedelta
from typing import Any

from .cell_io import address,keys
from .form_expression import compile_rule,numeric


def generate(plan):
    base=plan['base']
    if not base.get('rows') or not base.get('today') or not isinstance(base.get('values'),dict):
        raise ValueError('base 必须包含固定 today、values 和非空 rows')
    date.fromisoformat(base['today'])
    fields=list(map(address,plan['detail_fields']))
    if not fields or len(set(fields))!=len(fields) or not all(set(fields)<=row.keys() for row in base['rows']):
        raise ValueError('detail_fields 需逐行列全明细业务输入格')
    keys(base,{'values','rows','params','today','outputs'},'base')
    tests=[dict(deepcopy(base),name='baseline',expect='allow')]
    def add(name,expected='reject',failed=None):
        case=deepcopy(base)
        case.pop('outputs',None)
        case.update(name=name,expect=expected)
        if failed:
            case['failed_rule']=failed
        tests.append(case)
        return case
    def change(case,ref,v):
        target=case['values'] if ref in case['values'] else case['rows'][0]
        if ref not in target:
            raise ValueError('缺少基准格 '+ref)
        target[ref]=v
    def get(ref):
        return base['values'][ref] if ref in base['values'] else base['rows'][0][ref]
    def cleared(row):
        return {**row,**dict.fromkeys(fields,'')}
    extra=cleared(base['rows'][0])
    extra.update(plan.get('insert_keys',{}))
    if any(extra[k]!='' for k in fields):
        raise ValueError('insert_keys 不得包含业务输入')
    added=add('blank_insert','allow')
    added['rows'].append(extra)
    added['row_ops']=['update']*len(base['rows'])+['insert']
    add('no_valid_rows')['rows']=[extra]
    cleared_case=add('cleared_existing')
    cleared_case['rows'][0]=cleared(cleared_case['rows'][0])
    cleared_case['row_ops']=['update']*len(base['rows'])
    if len(base['rows'])>=2:
        add('explicit_delete','allow')['row_ops']=['delete']+['update']*(len(base['rows'])-1)
    for rule in plan['rules']:
        compile_rule(rule)
        k=rule['cell']; op=rule['operator']; name=rule['name']
        def fail(suffix=''):
            return add('rule:'+name+suffix,failed=name)
        if op=='not_empty':
            change(fail(),k,'')
        elif op=='normalized':
            change(fail(),k,' abc ')
        elif op=='unique':
            if len(base['rows'])<2:
                raise ValueError('组合唯一需至少两行基准明细')
            case=fail()
            case['rows'][1][rule['group']]=get(rule['group'])
            case['rows'][1][k]=get(k)
            if isinstance(get(k),str):
                variant=fail(':normalized')
                variant['rows'][1][rule['group']]=get(rule['group'])
                variant['rows'][1][k]=' '+get(k).lower()+' '
        elif op in ('group_sum','sum_limit'):
            # Reviewer supplies remaining capacity, never read it from the submitted formula.
            limit=plan.get('capacities',{}).get(name)
            if type(limit)!=int or limit<2:
                raise ValueError('capacities 按规则名提供可用整数额度（至少 2）')
            indices=[i for i,r in enumerate(base['rows']) if op=='sum_limit' or r[rule['group']]==get(rule['group'])]
            if len(indices)<2:
                raise ValueError('跨行额度需至少两个同组基准行')
            rest=sum(numeric(base['rows'][i][k]) for i in indices[1:])
            if rest>=limit:
                raise ValueError('基准明细已占满额度')
            for delta in (0,1):
                case=fail(':excess') if delta else add('boundary:'+name,'allow')
                change(case,k,float(limit-rest+delta))
        elif op=='date_range':
            start=date.fromisoformat(get(rule['start']))
            end=date.fromisoformat(base['today'] if rule.get('end','today')=='today' else get(rule['end']))
            for label,dt in [('early',start-timedelta(days=1)),('late',end+timedelta(days=1))]:
                change(fail(':'+label),k,dt.isoformat())
            for label,dt in [('lower',start),('upper',end)]:
                change(add('boundary:'+name+':'+label,'allow'),k,dt.isoformat())
        elif op in ('<=','>=','<','>','=','<>'):
            rhs=numeric(get(rule['other']) if 'other' in rule else rule['value'])
            change(fail(),k,float(rhs+{'<=':1,'>=':-1,'<':0,'>':0,'=':1,'<>':0}[op]))
        elif op=='block_if' and rule['op']=='=' and 'value' in rule and (k in base['values'] or k in base['rows'][0]):
            change(fail(),k,rule['value'])
        elif op in ('required_if','empty_if') and 'value' in rule['when']:
            w=rule['when']
            if w['op'] in ('=','>','<','>=','<=','<>'):
                x=w['value']
                if w['op']=='<>':
                    x=get(w['cell']) if get(w['cell'])!=x else 'X'
                elif w['op'] in ('>','<'):
                    x=float(numeric(x)+(1 if w['op']=='>' else -1))
                case=fail()
                change(case,w['cell'],x)
                change(case,k,'' if op=='required_if' else 'X')
        elif op=='allowed':
            change(fail(),k,'__INVALID__')
        elif op=='belongs_to':
            change(fail(),k,plan['foreign_values'][name])
    for spec in plan.get('checks',[]):
        ref=address(spec['cell'])
        kind=spec['kind']
        if kind=='number':
            bad=([spec['min']-1] if 'min' in spec else [])+([spec['max']+1] if 'max' in spec else [])
            if spec.get('integer'):
                bad.append(float(numeric(get(ref)))+0.5)
        elif kind=='required':
            bad=['','  ']
        elif kind=='length':
            bad=['X'*(int(spec['max'])+1)] if 0<=spec['max']<=5000 else []
        elif kind=='invalid':
            bad=spec['values']
        else:
            raise ValueError('checks.kind 使用 required、number、length、invalid')
        if not bad or len(bad)>20:
            raise ValueError('每项 checks 需要 1–20 个反例')
        for j,v in enumerate(bad):
            change(add(f'{kind}:{ref}:{j}',failed=spec.get('failed_rule')),ref,v)
    for patch in plan.get('cases',[]):
        case=add(patch['name'],patch['expect'],patch.get('failed_rule'))
        for k,v in patch.items():
            if k in ('values','params'):
                case.setdefault(k,{}).update(v)
            else:
                case[k]=deepcopy(v)
    if not 1<=len(tests)<=100 or len({c['name'] for c in tests})!=len(tests):
        raise ValueError('最多 100 个用例且名称不可重复')
    return tests


def fr_generate_acceptance_cases(plan: dict[str,Any]) -> dict:
    """按业务声明生成可复现的基准、临界、越界、空行、清空旧行、删除和组合唯一测试。plan={base:{values:{A1:"X"},rows:[{A2:"a",C2:1},{A2:"a",C2:2}],today:"2026-01-01"},detail_fields:["A2","C2"],rules:[{name:"required",operator:"not_empty",cell:"A1"}],checks:[{kind:"number",cell:"C2",min:1,integer:true}]}。分组额度另给 capacities:{规则名:剩余额度}。cases 可追加，不可删减。此工具只生成自测数据。"""
    cases=generate(plan)
    return dict(cases=cases,count=len(cases),independent=False,submit_executed=False)
