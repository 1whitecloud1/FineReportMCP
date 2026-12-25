"""Offline execution of a deliberately bounded subset of FineReport form behaviour."""
from __future__ import annotations

from .storage import formula_node
from decimal import Decimal, localcontext
from typing import Any
import re

from .cell_io import address, keys, text
from .form_expression import parse, evaluate, numeric, flag, helper_source, refs
from .form_rules import _cells, validators, _response
from .writeback_model import cell_index, inspect_sheet
from .xml_engine import parse_a1, to_a1

ERRORS=(ValueError,ArithmeticError,KeyError,TypeError,IndexError,AttributeError,RecursionError)


def plain(v):
    if isinstance(v,Decimal):
        return int(v) if v==int(v) else str(v)
    return v.isoformat() if hasattr(v,'isoformat') else v


def blank(v):
    return v is None or isinstance(v,str) and not v.strip()


class Context:
    def __init__(self,inputs,case,shared,ordinal):
        self.inputs=inputs
        self.params=case.get('params',{})
        self.today=case.get('today')
        self.ordinal=ordinal
        self.cache={}
        self.busy=set()
        self.__dict__.update(shared)

    def run(self,tree):
        return evaluate(tree,self,self.arrays,self.params,self.today,budget=self.budget)

    def aggregate(self,ref):
        if ref not in self.detail or ref in self.busy:
            raise ValueError('汇总范围不明确 '+ref)
        return [c.resolve(ref) for c in self.contexts]

    def resolve(self,ref):
        if ref in self.inputs:
            return self.inputs[ref]
        if ref in self.cache:
            return self.cache[ref]
        if ref in self.busy or len(self.busy)>32:
            raise ValueError('循环或过深的公式依赖 '+ref)
        c=self.cells.get(ref)
        if c is None:
            raise ValueError('缺失或重复格 '+ref)
        if ref not in self.formulas:
            # Only literal cells can be read without a fixture.
            o=c.find('O')
            if o is not None and not len(o) and not o.get('class') and c.find('Widget') is None:
                return text(c,'O')
            raise ValueError('缺少输入格 '+ref)
        self.busy.add(ref)
        try:
            v=self.run(parse(self.formulas[ref]))
            if isinstance(v,list):
                if len(v)!=1:
                    raise ValueError('标量查找需要恰好一行 '+ref)
                v=v[0]
            self.cache[ref]=v
            return v
        finally:
            self.busy.remove(ref)


def _event(cells,row,edit):
    keys(edit,{'cell','value','row'},'edit')
    k=address(edit['cell'])
    w=cells[k].find('Widget')
    if w is None or k not in row:
        raise ValueError('编辑事件需要可编辑的输入格 '+k)
    prev=row[k]
    val=row[k]=edit['value']
    for event in w.findall("Listener[@event='stopedit']"):
        js=re.sub(r'\s+','',text(event,'JavaScript/Content'))
        upper='.toUpperCase()' in js
        trim='varv=this.getValue();if(v!=null){vars=String(v).trim()'+('.toUpperCase()' if upper else '')+';if(s!==String(v)){this.setValue(s);}}'
        if js==trim:
            if isinstance(val,str):
                row[k]=val.strip().upper() if upper else val.strip()
            continue
        call=r'_g\(\)\.setCellValue\(0,(\d+),r,""\);'
        pos='varr=FR.cellStr2ColumnRow(this.options.location).row;'
        core=re.sub(call,'',js)
        if core=="varv=this.getValue();if(v!=null&&String(v).trim()!==''&&Number(v)===0){"+pos+"}":
            clear=not blank(val) and numeric(val)==0
        elif (core=='if(this._mcpBefore!==undefined&&this._mcpBefore!==String(this.getValue())){'+pos+
              '}this._mcpBefore=String(this.getValue());' and
              text(w,"Listener[@event='beforeedit']/JavaScript/Content")=='this._mcpBefore=String(this.getValue());'):
            clear=str(prev)!=str(val)
        else:
            raise ValueError('不支持的编辑事件 '+k)
        if clear:
            for col in re.findall(call,js):
                dest=to_a1(int(col),parse_a1(k)[1])
                if dest not in row:
                    raise ValueError('事件目标格缺少初值 '+dest)
                row[dest]=''


def widget_error(widget,v,datasets):
    if blank(v):
        return widget.find('TextAttr[@allowBlank="false"]') is not None or text(widget,'allowBlank')=='false'
    n=widget.find('NumberAttr')
    if n is not None:
        try:
            x=numeric(v)
        except ValueError:
            return True
        return (n.get('allowDecimals')=='false' and x!=int(x) or n.get('allowNegative')=='false' and x<0
                or n.get('minValue') is not None and x<numeric(n.get('minValue'))
                or n.get('maxValue') is not None and x>numeric(n.get('maxValue')))
    reg=widget.find('Reg/CusReg')
    if reg is not None:
        pat=reg.get('ct','')
        # No arbitrary regex evaluation.
        m=re.fullmatch(r'\^([a-zA-Z0-9_-]*)(\\d|\[\\s\\S\]|\[0-9\]|\[A-Z0-9\])\{(\d{1,5})(?:,(\d{1,5}))?\}\$',pat)
        if not m:
            raise ValueError('不支持的输入格式表达式')
        return not bool(re.fullmatch(pat[1:-1],str(v)))
    d=widget.find('Dictionary')
    if d is not None:
        name=text(d,'TableDataDictAttr/TableData/Name')
        field=d.find('FormulaDictAttr')
        if name not in datasets or field is None or not field.get('kiName'):
            raise ValueError('缺少字典样本 '+name)
        if str(v) not in {str(row[field.get('kiName')]) for row in datasets[name]}:
            # A dictionary limits choices, but is not a server-side ownership check.
            raise ValueError('候选字典外的值，须核实提交时归属校验 '+name)
    return False


def _case(report,case,datasets,budget):
    keys(case,{'name','values','rows','params','today','expect','failed_rule','outputs','edits','row_ops','datasets'},'用例')
    if case['expect'] not in ('allow','reject') or ('failed_rule' in case and case['expect']!='reject'):
        raise ValueError('expect 使用 allow/reject，拒绝时可指定 failed_rule')
    cells=cell_index(report)
    formulas={k:text(c,'O/Attributes') for k,c in cells.items() if c is not None and formula_node(c) is not None}
    detail_rows={c.get('r') for c in cells.values() if c is not None and c.find('Expand[@dir="0"]') is not None}
    if len(detail_rows)>1:
        raise ValueError('多处纵向扩展，明细范围不唯一')
    detail={k for k,c in cells.items() if c is not None and c.get('r') in detail_rows}
    values=dict(_cells(case.get('values',{}),cells))
    rows=[dict(_cells(r,cells)) for r in case.get('rows',[{}])]
    if not 1<=len(rows)<=500 or not isinstance(case.get('params',{}),dict):
        raise ValueError('需要 1–500 行及 params 对象')
    for r in rows:
        if (values.keys()|r.keys()) & formulas.keys():
            raise ValueError('禁止传入公式或辅助格结果，应提供原始输入与样本数据集')
        if r.keys()-detail or values.keys() & detail:
            raise ValueError('表头与明细行格名混用')
    for edit in case.get('edits',[]):
        _cells({edit['cell']:edit['value']},cells)
        i=edit.get('row',1)
        if type(i)!=int or not 1<=i<=len(rows):
            raise ValueError('编辑行号超范围')
        _event(cells,rows[i-1] if edit['cell'] in detail else values,edit)
    jobs=inspect_sheet(report,0)['submitters']
    fields={f['cell'] for job in jobs for f in job['fields'] if not f['key'] and f.get('cell') in detail}
    filtered=bool(fields) and any(set(j.get('nonblank_fields',[]))==fields for j in jobs)
    ops=case.get('row_ops',['insert']*len(rows))
    if len(ops)!=len(rows) or any(o not in ('insert','update','delete') for o in ops):
        raise ValueError('row_ops 逐行传 insert/update/delete')
    retained=[]; skipped=[]; cleared=[]; deleted=[]; incomplete=[]
    for i,(op,r) in enumerate(zip(ops,rows),1):
        if op=='delete':
            deleted.append(i)
            continue
        if fields and fields<=r.keys() and all(blank(r[k]) for k in fields):
            if op=='update':
                cleared.append(i)
            elif filtered and len(rows)>1:
                skipped.append(i)
                continue
            elif not filtered:
                incomplete.append(i)
        retained.append((i,r))
    if not retained:
        # Evaluate the template's own minimum row constraint against the empty placeholder.
        retained=[(1,{k:'' for k in rows[0]})]
    actual=list(validators(report))
    if not 1<=len(actual)<=128:
        raise ValueError('没有可回放的校验器或超过 128 条')
    contexts=[]; arrays={}
    shared=dict(cells=cells,formulas=formulas,detail=detail,datasets=datasets,budget=budget,contexts=contexts,arrays=arrays)
    for j,(_,r) in enumerate(retained,1):
        contexts.append(Context({**values,**r},case,shared,j))
    for k in {k for _,t,_ in actual if t for k in refs(t)}:
        src=helper_source(cells,k)
        if src:
            arrays[k]=contexts[0].aggregate(src)
    if not case.get('today') and (any('TODAY' in s.upper() for s in formulas.values()) or
                                   any('TODAY' in str(t) for _,t,_ in actual)):
        raise ValueError('涉及 TODAY，需给定 today 固定日期')
    failures=[]; unknown=[]; derived=[]
    for j,ctx in enumerate(contexts):
        rid=retained[j][0]
        outside={}
        for k,v in ctx.inputs.items():
            w=cells[k].find('Widget')
            if w is None:
                continue
            try:
                if widget_error(w,v,datasets):
                    failures.append(dict(rule='widget:'+k,row=rid,message=text(w,'EMSG') or '控件输入约束'))
            except ERRORS as e:
                if str(e).startswith('候选字典外'):
                    outside[k]=str(e)
                else:
                    unknown.append(dict(rule='widget:'+k,row=rid,reason=str(e)))
        for name,t,message in actual:
            try:
                if not t:
                    raise ValueError('未支持的公式或校验器')
                if not flag(ctx.run(t)):
                    if 'select' in str(t):
                        for ref in refs(t):
                            outside.pop(ref,None)
                    bad=dict(rule=name,row=rid,message=message)
                    if t[0]=='<=' and 'GREPARRAY' in str(t[1]) and t[1][0] in ('SUM','+'):
                        lhs=t[1] if t[1][0]=='SUM' else t[1][1]
                        if lhs[0]=='SUM' and lhs[1][0]=='GREPARRAY' and lhs[1][2][0]=='=':
                            bad.update(group=plain(ctx.run(lhs[1][2][2])),
                                       excess=plain(numeric(ctx.run(t[1]))-numeric(ctx.run(t[2]))))
                    failures.append(bad)
            except ERRORS as e:
                unknown.append(dict(rule=name,row=rid,reason=str(e)))
            if budget[0]<0:
                raise ValueError('回放计算量超限')
        unknown.extend(dict(rule='widget:'+k,row=rid,reason=msg) for k,msg in outside.items())
        for k,want in case.get('outputs',{}).items():
            if k in detail and (not isinstance(want,list) or len(want)!=len(contexts)):
                raise ValueError('明细 outputs 必须逐行给出预期值 '+k)
            expected=want[j] if k in detail else want
            v=ctx.resolve(k)
            if type(expected) in (int,float):
                ok=numeric(v)==numeric(expected)
            else:
                ok=plain(v)==expected
            if not ok:
                unknown.append(dict(rule='output:'+k,row=rid,reason='计算结果不符',actual=plain(v),expected=expected))
        derived.append({k:plain(v) for k,v in ctx.cache.items()})
    if not failures and (cleared or incomplete or (fields and not any(any(not blank(r.get(k)) for k in fields) for _,r in retained))):
        unknown.append(dict(rule='row_lifecycle',reason='无法证明旧行清空被拒绝、新空行被过滤或至少保留一行'))
    outcome='unknown' if unknown else 'reject' if failures else 'allow'
    matched=outcome==case['expect'] and ('failed_rule' not in case or any(f['rule']==case['failed_rule'] for f in failures))
    return dict(matched=matched,actual=outcome,failures=failures[:32],unknown=unknown[:16],derived=derived[:25],
                skipped=skipped,cleared=cleared,deleted=deleted)


def run_cases(report,cases,datasets=None):
    if not isinstance(cases,list) or not 1<=len(cases)<=100:
        raise ValueError('每次回放 1–100 个用例')
    results=[]; budget=[2500000]
    with localcontext() as ctx:
        ctx.prec=96
        for i,c in enumerate(cases,1):
            try:
                trial=_case(report,c,c.get('datasets',datasets or {}),budget)
            except ERRORS as e:
                trial=dict(matched=False,actual='unknown',unknown=[dict(reason=str(e)[:250])],failures=[])
            results.append(dict(name=c.get('name',str(i)),expected=c.get('expect'),**trial))
    return dict(passed=all(x['matched'] for x in results),cases=results,
                scope='离线回放实际控件、受支持的编辑事件、公式、校验与行过滤。样本代替查询，未运行 JS、浏览器或提交')


def fr_replay_form(viewlet: str,cases: list[dict[str,Any]],datasets: dict[str,list[dict[str,Any]]] | None=None,
                   sheet: str | None=None) -> dict:
    """用原始输入回放实际填报，不接受公式格结果。cases=[{name:"测试",expect:"allow",today:"2026-02-01",params:{mode:"Q"},values:{B2:"A"},rows:[{B6:"X",G6:1}],row_ops:["insert"],edits:[{row:1,cell:"G6",value:2}],outputs:{I6:[2]}}]。datasets 按名称提供行对象数组。拒绝可指定 failed_rule。缺证据为 unknown。"""
    return _response(viewlet,sheet,run_cases,cases,datasets)
