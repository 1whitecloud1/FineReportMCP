"""Inspect actual validators, check declared requirements and replay bounded scenarios."""
from __future__ import annotations

from collections import Counter
from decimal import localcontext
import re
from typing import Any

from .cell_io import address, keys, named
from .cpt_changes import source
from .form_audit import issue
from .form_expression import checked_rule, compile_rule, evaluate, flag, helper_map, helper_source, parse, refs
from .writeback_model import VERIFIER, cell_index, inspect_sheet, controls


def sheet_of(root,name):
    candidates=[s for s in root.findall('Report') if name is None or s.get('name')==name]
    if len(candidates)!=1:
        raise ValueError("请传唯一工作表名 sheet")
    return candidates[0]


def validators(report):
    for verifier in inspect_sheet(report,0)['validators']:
        rules=verifier['rules']
        if verifier['class']!=VERIFIER or not rules:
            yield verifier['name'],None,None
            continue
        for rule in rules:
            try:
                tree=parse(rule['formula'])
            except (ValueError,TypeError):
                tree=None
            yield verifier['name'],tree,rule['message']


def guard_risks(root):
    findings=[]
    for report in root.findall('Report'):
        scope=report.get('name','')
        rows=list(validators(report))
        names=Counter(n for n,_,_ in rows)
        for name,tree,message in rows:
            where=scope+'/'+str(name)
            if not tree:
                findings.append(issue('W401',where,'自定义校验或公式无法静态回放','保留运行测试','WARN'))
                continue
            if not refs(tree) or (tree[0] in ('=','>=','<=') and tree[1]==tree[2]):
                findings.append(issue('E402',where,'校验没有有效约束','比较实际业务值与边界'))
            if tree[0] in ('<','<=') and tree[2][0]=='num' and len(refs(tree))==1:
                cumulative=re.search(r'超收|超支|累计|合计|总额|分组|over[_ -]?(receive|budget)|group[_ -]?sum|total[_ -]?limit',
                                     str(name)+' '+str(message or ''),re.I)
                if cumulative or tree[2][1]>=99999999:
                    ineffective=cumulative and tree[2][1]>=99999999
                    findings.append(issue('E402' if ineffective else 'W402',where,
                                          '仅有单格常量上限，不能证明跨行或累计额度校验',
                                          '声明 group_sum 或 sum_limit 并测试边界','FAIL' if ineffective else 'WARN'))
            if names[name]>1:
                findings.append(issue('W403',where,'同名校验有多条规则','逐条核对规则','WARN'))
        if report.find('ReportWriteAttr') is None:
            continue
        cells=cell_index(report)
        for ref,node in cells.items():
            if node is None:
                continue
            for f in node.findall('HighlightList/Highlight/Condition/Formula'):
                if '\u0024{' in (f.text or ''):
                    findings.append(issue('W410',scope+'/'+ref,'条件属性包含 SQL 式参数占位符',
                                          '核实解析位置，用 $参数名 并回放状态矩阵','WARN'))
        for job in inspect_sheet(report,0)['submitters']:
            for f in job['fields']:
                c=cells.get(f.get('cell'))
                if c is None or not f['key'] or len(job['keys'])<2:
                    continue
                if (c.find('Widget') is not None and c.find('Widget/WidgetAttr[@disabled="true"]') is None
                        and c.find('HighlightList/Highlight/HighlightAction/Widget/WidgetAttr[@disabled="true"]') is None):
                    findings.append(issue('W411',scope+'/'+f['cell'],'复合键有可编辑控件','核实编辑已有行时能否改键','WARN'))
    return findings


def business(report,rules):
    actual=list(validators(report))
    cells=cell_index(report)
    result=[]
    if not isinstance(rules,list) or not 1<=len(rules)<=64:
        raise ValueError("请传 1–64 条可核实的业务规则，不能凭字段名推断业务要求")
    seen=set()
    for spec in rules:
        wanted=compile_rule(spec)
        error=None
        try:
            checked_rule(spec,cells)
        except ValueError as exc:
            error=str(exc)
        name=spec['name']
        if name in seen:
            raise ValueError("规则名称重复")
        seen.add(name)
        current=[(tree,msg) for n,tree,msg in actual if n==name]
        status=('missing' if not current else 'ambiguous' if len(current)!=1 else
                'unsupported' if current[0][0] is None else
                'matched' if current[0][0]==parse(wanted) and current[0][1] else 'mismatch')
        expected_refs=refs(parse(wanted))
        observed=set().union(*(refs(t) for t,_ in current if t))
        result.append(dict(name=name,cell=spec['cell'],operator=spec['operator'],
                           status='invalid_references' if error else status,reference_error=error,
                           expected_formula=wanted,missing_cells=sorted(expected_refs-observed)))
    failed=[issue('E402',r['name']+'/'+r['cell'],'要求与实际校验不符 '+r['status'],
                  r['reference_error'] or '用 fr_set_report_validation 写入 '+r['expected_formula']) for r in result if r['status']!='matched']
    return dict(passed=not failed,rules=result,findings=failed,scope='按名核对公式结构，不证明未声明业务或历史取数正确')


def _response(viewlet,sheet,fn,*args):
    _,_,_,root,meta=source(viewlet)
    try:
        res=fn(sheet_of(root,sheet),*args)
        return dict(**meta,**res,status='passed' if res['passed'] else 'blocked',
                    submit_executed=False,runtime_verified=False)
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,AttributeError) as e:
        return dict(**meta,status='blocked',passed=False,error=str(e)[:300],submit_executed=False)


def fr_validate_business_rules(viewlet: str, rules: list[dict[str,Any]], sheet: str | None=None) -> dict:
    """逐条核实规则与工作表原生校验公式及引用是否相符。rules 同 fr_set_report_validation，例如 [{name:"limit",operator:"<=",cell:"H6",other:"G6"},{name:"reason",operator:"required_if",cell:"M6",when:{cell:"H6",op:">",value:0}}]。缺失或无法证明时不通过。"""
    return _response(viewlet,sheet,business,rules)


def fr_set_group_validation(viewlet: str, sheet: str, rules: list[dict[str,Any]],
                            catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                            dry_run: bool=True, expected_source_sha256: str | None=None) -> dict:
    """另存原生分组、整单上限或组合唯一校验。例 {name:"cap",operator:"group_sum",cell:"G6",group:"B6",arrays:["R8","S8"],limit:"E6",used:"F6",message:"超额"}。used 可选，须提供排除当前单据后的其他占用。arrays 是明细下方两个空辅助格，依次自动写入 =B6 和 =G6。unique 同形但不传 limit、used。sum_limit 用 array 和 limit。默认预检，辅助格需在独立非扩展区域，真实版本须填报预览复验。"""
    from .writeback_builder import fr_build_writeback
    try:
        _,_,_,root,meta=source(viewlet)
        cells=cell_index(sheet_of(root,sheet))
        helpers={}
        if not 1<=len(rules)<=64:
            raise ValueError('需要 1–64 条分组规则')
        for r in rules:
            if r.get('operator') not in ('group_sum','unique','sum_limit'):
                raise ValueError('支持 group_sum/unique/sum_limit')
            compile_rule(r)
            for dst,src in helper_map(r).items():
                if dst in helpers and helpers[dst]!=src:
                    raise ValueError('辅助格不能重复引用不同列')
                if helper_source(cells,dst)==src:
                    continue
                if cells.get(dst) is not None and cells[dst].find('O') is not None:
                    raise ValueError('辅助格已占用 '+dst)
                helpers[dst]=src
        formulas=[dict(coord=k,formula='='+v) for k,v in helpers.items()]
        return fr_build_writeback(output_viewlet,dict(formulas=formulas,validators=rules),
            viewlet=viewlet,sheet=sheet,catalog=catalog,dry_run=dry_run,
            expected_source_sha256=expected_source_sha256 or meta['source_sha256'])
    except (ValueError,KeyError,TypeError) as e:
        return dict(ok=False,status='blocked',error=str(e),submit_executed=False)


def _cells(row,cells):
    if not isinstance(row,dict) or any(k not in cells or cells[k] is None for k in row):
        raise ValueError("用例请使用当前工作表存在的 A1 大写格名")
    if any(type(v) not in (str,int,float,bool,type(None)) for v in row.values()):
        raise ValueError("格值仅接受字符串、数字、布尔或 null")
    return row


def replay(report,cases):
    if any(set(c)&{'datasets','outputs','edits','row_ops'} for c in cases):
        from .form_replay import run_cases
        return run_cases(report,cases)
    cells=cell_index(report)
    actual=list(validators(report))
    if not actual or len(actual)>128:
        raise ValueError('没有可回放的校验器或超过 128 条')
    if not 1<=len(cases)<=100:
        raise ValueError("需要 1–100 个用例")
    helpers={c:helper_source(cells,c) for _,t,_ in actual if t for c in refs(t)}
    helpers={k:v for k,v in helpers.items() if v}
    results=[]
    budget=[2500000]
    for i,case in enumerate(cases):
        keys(case,{'name','values','rows','params','today','expect','failed_rule'},'case')
        expected=case.get('expect')
        if expected not in ('allow','reject') or ('failed_rule' in case and expected!='reject'):
            raise ValueError("expect 为 allow/reject，拒绝用例可传 failed_rule")
        values=_cells(case.get('values',{}),cells)
        rows=case.get('rows',[{}])
        if not isinstance(rows,list) or not 1<=len(rows)<=500:
            raise ValueError("每个用例需要 1–500 行明细")
        inputs=[]
        for row in rows:
            if set(_cells(row,cells)) & values.keys() or (set(row)|set(values)) & helpers.keys():
                raise ValueError("表头不能覆盖明细或辅助格")
            inputs.append({**values,**row})
        arrays={h:[row[s] for row in inputs] for h,s in helpers.items() if all(s in row for row in inputs)}
        failures,unknown=[],[]
        with localcontext() as context:
            context.prec=96
            for name,t,msg in actual:
                if not t:
                    unknown.append(dict(rule=name,reason='公式或校验器未支持'))
                    continue
                for j,row in enumerate(inputs):
                    try:
                        valid=flag(evaluate(t,row,arrays,case.get('params'),case.get('today'),budget=budget))
                    except (ValueError,TypeError,IndexError,ArithmeticError) as e:
                        if budget[0]<0:
                            raise ValueError('回放计算量过大，请缩小用例') from None
                        unknown.append(dict(rule=name,row=j+1,reason=str(e)))
                        break
                    if not valid:
                        failures.append(dict(rule=name,row=j+1,cells=sorted(refs(t)),message=msg))
                        break
        actual_result='unknown' if unknown else 'reject' if failures else 'allow'
        matched=expected==actual_result and ('failed_rule' not in case or any(f['rule']==case['failed_rule'] for f in failures))
        results.append(dict(name=case.get('name',str(i+1)),matched=matched,expected=expected,
                            actual=actual_result,failures=failures,unknown=unknown))
    return dict(passed=all(x['matched'] for x in results),cases=results,
                scope='回放 CPT 实际内置校验公式。格值来自用例，不执行取数、JavaScript 或数据库写入')


def fr_test_template_rules(viewlet: str, cases: list[dict[str,Any]], sheet: str | None=None) -> dict:
    """从 CPT 读取校验公式并逐行回放。例 cases=[{name:"上限",values:{E1:100},rows:[{B6:"A",G6:45},{B6:"A",G6:56}],expect:"reject",failed_rule:"cap"}]。表头 values、明细 rows 均用设计格名，参数放 params，today 可传 YYYY-MM-DD。缺失数据或未知公式不计通过。"""
    def with_dependencies(report,cases):
        first=replay(report,cases)
        if any(r['unknown'] for r in first['cases']) and not any('datasets' in c for c in cases):
            from .form_replay import run_cases
            auto=run_cases(report,cases)
            for r,computed in zip(first['cases'],auto['cases']):
                if r['unknown'] and not computed['unknown']:
                    r.update(computed,derived_automatically=True)
            first['passed']=all(r['matched'] for r in first['cases'])
        return first
    return _response(viewlet,sheet,with_dependencies,cases)


def policy(report,states):
    """Compare action accessibility rather than merely counting highlights."""
    root=report.getroottree().getroot()
    cells=cell_index(report)
    checks=[]
    if not 1<=len(states)<=40:
        raise ValueError("需声明 1–40 个状态")
    for case in states:
        keys(case,{'name','params','values','editable','locked','append','delete','submit'},'状态')
        name=named(case.get('name'))
        values=_cells(case.get('values',{}),cells)
        params=case.get('params',{})
        if not isinstance(params,dict):
            raise ValueError("params 应为参数对象")
        targets={}
        for key in ('editable','locked'):
            for ref in case.get(key,[]):
                ref=address(ref)
                if ref in targets:
                    raise ValueError("状态中格名重复")
                targets[ref]=(key=='editable',ref)
        for action,kind in (('append','AppendRowButton'),('delete','DeleteRowButton')):
            if action not in case:
                continue
            buttons=[k for k,c in cells.items() if c is not None and c.find('Widget') is not None and
                     c.find('Widget').get('class','').split('.')[-1]==kind]
            for ref in buttons or [None]:
                targets[action+':'+str(ref)]=(case[action],ref)
        def record(action,expected,actual,note=''):
            if type(expected) is not bool:
                raise ValueError("操作权限用布尔值")
            checks.append(dict(state=name,action=action,expected=expected,actual=actual,
                               matched=actual is expected,note=note))
        for action,(expected,ref) in targets.items():
            c=cells.get(ref)
            if c is None:
                record(action,expected,None if ref else False,'未发现对应单元格按钮或控件')
                continue
            widget=c.find('Widget')
            enabled=widget is not None and widget.find('WidgetAttr[@disabled="true"]') is None
            note=''
            for h in c.findall('HighlightList/Highlight'):
                effect=h.find('HighlightAction/Widget/WidgetAttr')
                if effect is None:
                    continue
                formula=h.findtext('Condition/Formula','')
                try:
                    if '\u0024{' in formula:
                        note='参数占位符解析待核实，按预期代入'
                        formula=re.sub(r"""(['"]?)\$\{(\w+)\}\1""",r'$\2',formula)
                    if flag(evaluate(parse(formula),values,params=params)):
                        enabled=effect.get('disabled')!='true'
                except (ValueError,TypeError,ArithmeticError):
                    enabled=None
                    note='无法确定条件结果'
                    break
            record(action,expected,enabled,note)
            if note:
                checks[-1]['matched']=False
        if 'submit' in case:
            buttons=controls(root)['buttons']
            submit=any(not b['widget_class'].endswith('Verify') for b in buttons)
            bypass=any(b['fail_verify_submit'] for b in buttons)
            guard=False
            uncertain=False
            for _,tree,_ in validators(report):
                if tree and refs(tree) and refs(tree)<=values.keys():
                    try:
                        if not flag(evaluate(tree,values,params=params)):
                            if tree[0]=='NOT' or (tree[0] in ('=','<>') and tree[2][0]=='str'):
                                guard=True
                            else:
                                uncertain=True
                    except (ValueError,TypeError,ArithmeticError):
                        pass
            custom=any(n.get('event') in ('beforewrite','beforeverifywrite') for n in root.iter('Listener'))
            enabled=False if guard and not bypass else None if custom or not submit or uncertain else True
            record('submit',case['submit'],enabled,'仅核对显式提交入口与表头规则，事件控制待实测')
        if not targets and 'submit' not in case:
            raise ValueError("请声明要验证的操作")
    return dict(passed=all(c['matched'] for c in checks),checks=checks,
                scope='按声明状态检查输入格、单元格增删按钮和提交校验，不证明后端授权')


def fr_validate_edit_policy(viewlet: str, states: list[dict[str,Any]], sheet: str | None=None) -> dict:
    """按业务状态验证权限矩阵。例 states=[{name:"已确认",params:{mode:"Q"},values:{Q2:"C"},locked:["B2","G6"],editable:[],append:false,delete:false,submit:false}]。状态名自定，未知条件不通过。"""
    return _response(viewlet,sheet,policy,states)
