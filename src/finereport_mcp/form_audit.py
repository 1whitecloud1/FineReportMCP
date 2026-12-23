"""Advisory source lineage and blocking contradictions for form submissions."""
from __future__ import annotations

from datetime import date
import re
import shutil
import subprocess
from typing import Any

from .cell_io import address, coord_of, keys
from .cpt_changes import source
from .form_expression import numeric
from .validators.js_validator import strip_comments, strip_strings
from .writeback_model import cell_index


def issue(code,where,reason,fix,level='FAIL'):
    return dict(code=code,location=where,reason=reason,fix=fix,level=level)


def constraints(table,columns):
    spec=table.get("constraints",{})
    if not isinstance(spec,dict) or not set(spec)<=columns:
        raise ValueError("constraints 应以已声明的目标列为键")
    for col,rule in spec.items():
        keys(rule,{'type','nullable','enum','max_length','source_cell','source_column','constant'},col)
        if rule.get('type','text') not in ('text','number','integer','date','boolean'):
            raise ValueError(col+" 的 type 应为 text/number/integer/date/boolean")
        if type(rule.get('nullable',True)) is not bool:
            raise ValueError(col+" nullable 应为布尔值")
        if type(rule.get('max_length',1)) is not int or rule.get('max_length',1)<1:
            raise ValueError(col+" max_length 应为正整数")
        if 'enum' in rule and (not isinstance(rule['enum'],list) or not 1<=len(rule['enum'])<=512):
            raise ValueError(col+" enum 应为非空数组")
        if 'source_cell' in rule:
            address(rule['source_cell'])
        if 'source_column' in rule and not isinstance(rule['source_column'],str):
            raise ValueError(col+" source_column 应为列名")
    return spec


def value_error(v,rule):
    if v is None or v=='':
        return '' if rule.get('nullable',True) else "非空列缺值"
    if 'enum' in rule and v not in rule['enum']:
        return "超出枚举范围"
    if 'max_length' in rule and len(str(v))>rule['max_length']:
        return "超过列长度"
    t=rule.get('type')
    try:
        if t in ('integer','number'):
            n=numeric(v)
            if t=='integer' and n!=n.to_integral_value():
                return "应为整数"
        if t=='date':
            date.fromisoformat(str(v))
        if t=='boolean' and type(v) is not bool:
            return "应为布尔值"
        if t=='text' and not isinstance(v,str):
            return "应为文本"
    except (TypeError,ValueError):
        return "与 "+str(t)+" 类型不一致"
    return ''


def lineage(root,manifest,catalog,samples=None):
    from .writeback_checks import _with_jobs
    schemas={(t['connection'],t.get('schema',''),t['table']):t for t in catalog or []}
    results,findings=[],[]
    for report,record in zip(root.findall('Report'),manifest):
        cells=cell_index(report)
        sheet=record['sheet']
        for job in _with_jobs(record['submitters']):
            if job.get('kind')!='builtin':
                continue
            table=schemas.get((job.get('connection'),job.get('schema',''),job.get('table')),{})
            rules=table.get('constraints',{})
            for col,r in rules.items():
                if r.get('nullable') is False and job['mode'] in ('insert','intelligent') and not any(f['column']==col for f in job['fields']):
                    findings.append(issue('E301',f"{sheet}/{job['table']}.{col}","非空字段没有来源","补齐映射或确认数据库默认值"))
            for f in job['fields']:
                col,ref=f['column'],f.get('cell')
                r=rules.get(col,{})
                where=f"{sheet}/{job.get('table')}.{col}"
                info=dict(sheet=sheet,submitter=job['name'],table=job.get('table'),column=col,
                          cell=ref,source=f['source'],key=f['key'],constraint_verified=False)
                results.append(info)
                c=cells.get(ref)
                if c is None:
                    if any(k in r for k in ('source_cell','source_column','constant')):
                        findings.append(issue('E301',where,'不能核实指定源格','请用直接单元格映射'))
                    continue
                binding=c.find('O/Attributes')
                src=binding.get('columnName') if binding is not None else None
                obj=c.find('O')
                w=c.find('Widget')
                widget=w.get('class','').split('.')[-1] if w is not None else None
                static=obj is not None and not len(obj) and w is None and obj.get('t') not in ('Formula','XMLable')
                info.update(widget=widget,source_column=src,static=static)
                target=r.get('source_column',col)
                candidates=[k for k,v in cells.items() if v is not None and
                            (v.find('O/Attributes') is not None and
                             v.find('O/Attributes').get('columnName','').casefold()==target.casefold())]
                alt=r.get('source_cell') or (candidates[0] if len(candidates)==1 else None)
                errors=[]
                if 'source_cell' in r and address(r['source_cell'])!=ref:
                    errors.append('源格与声明不符')
                if 'source_column' in r and (src or '').casefold()!=target.casefold():
                    errors.append('绑定列与声明不符')
                if widget in ('AppendRowButton','DeleteRowButton','Button'):
                    errors.append('不能将操作按钮写入业务字段')
                if 'constant' in r and not static:
                    errors.append('要求固定值但来源可变')
                if static:
                    v=(obj.text or '').strip()
                    if 'constant' in r and str(r['constant'])!=v:
                        errors.append('常量与声明不符')
                    if 'constant' not in r and alt and alt!=ref:
                        errors.append('静态文本占用了已有同名数据列的映射')
                    elif not r and not alt and v and len(v)>1 and not v.isascii():
                        findings.append(issue('W301',where+'/'+ref,'来源是静态文本','核对标签，合法常量可用 constraints.constant 声明','WARN'))
                    errors.append(value_error(v,r))
                    info['constraint_verified']=bool(r)
                elif src and src.casefold()!=target.casefold() and alt and alt!=ref:
                    findings.append(issue('W302',where+'/'+ref,'目标另有同名绑定格','核对 '+alt+'，别名用 source_column 声明','WARN'))
                if r.get('type') in ('integer','number') and widget in ('DateEditor','FileEditor'):
                    errors.append('控件类型与数值字段冲突')
                if r.get('type')=='date' and widget=='NumberEditor':
                    errors.append('数值控件与日期字段冲突')
                for i,row in enumerate((samples or {}).get(sheet,[])):
                    if ref in row and not static:
                        reason=value_error(row[ref],r)
                        if reason:
                            errors.append(f'样本 {i+1} '+reason)
                        info['constraint_verified']=bool(r)
                if any(errors):
                    info['constraint_verified']=False
                    findings.append(issue('E301',where+'/'+ref,'、'.join(x for x in errors if x),
                                          '核对绑定，建议 '+alt if alt and alt!=ref else '核对字段来源与 constraints'))
    return results,findings


def fr_validate_writeback_mapping(viewlet: str, catalog: list[dict[str,Any]],
                                  relations: list[dict[str,Any]] | None=None,
                                  samples: dict[str,list[dict[str,Any]]] | None=None) -> dict:
    """核对真实源格、提交键、类型、枚举与长度。catalog 的每张表可增加 constraints，例如 {"STATE":{"source_cell":"Q2","source_column":"STATE","enum":["D","C"],"max_length":1,"nullable":false}}。type 支持 text/number/integer/date/boolean。合法常量用 constant 声明。samples 按工作表传入 [{格名:值}]，不回显样本。"""
    from .writeback_checks import review
    _,_,_,root,meta=source(viewlet)
    try:
        if not catalog:
            raise ValueError('需要目标表 catalog')
        for name,rows in (samples or {}).items():
            sheets=[s for s in root.findall('Report') if s.get('name')==name]
            if len(sheets)!=1 or not 1<=len(rows)<=500:
                raise ValueError("样本工作表不存在或条数不在 1–500")
            valid=cell_index(sheets[0])
            if any(not row or not set(row)<=valid.keys() for row in rows):
                raise ValueError('样本需要存在的单元格坐标')
        report=review(root,catalog,relations,samples=samples)
        if not report['lineage']:
            raise ValueError('未找到可核实的提交映射')
        return dict(**meta,**report,scope="结构与提供的样本，动态取值未作实库确认")
    except (ValueError,TypeError) as e:
        return dict(**meta,passed=False,status='blocked',error=str(e),submit_executed=False)


_GLOBALS=set("""window self globalThis parent top document console navigator location history screen localStorage sessionStorage
FR _g _p _w $ jQuery arguments this event value oldValue newValue rowIndex colIndex contentPane report
String Number Error RangeError TypeError Boolean Date Math JSON Object Array RegExp Map Set Promise
encodeURIComponent decodeURIComponent encodeURI decodeURI parseInt parseFloat isNaN isFinite eval
setTimeout clearTimeout setInterval clearInterval alert prompt confirm fetch Intl URL Blob FileReader
if for while switch catch function return typeof new void do else try throw in instanceof""".split())


def js_audit(root,externals=(),syntax=False):
    findings=[]
    events=[]
    hosts=set(_GLOBALS)
    for name in externals:
        if not re.fullmatch(r'[A-Za-z_$][\w$]*',name):
            raise ValueError("externals 只接受已知全局变量名")
        hosts.add(name)
    bodies=[]
    for node in root.iter('Content'):
        if node.getparent().tag!='JavaScript':
            continue
        event=next((n.get('event') for n in node.iterancestors('Listener')),'script')
        owner=next((n for n in node.iterancestors() if n.tag in ('C','InnerWidget','WebWriteContent')),None)
        where=coord_of(owner) if owner is not None and owner.tag=='C' else 'page'
        loc=f"{where}.{event}"
        raw=(node.text or '').replace(']A',']')
        if len(raw)>100000 or len(events)>=250:
            findings.append(issue('W404',loc,'事件超出静态分析范围','拆分脚本','WARN'))
            break
        code=strip_strings(strip_comments(raw))
        bodies.append('function __handler(){\n'+raw+'\n}')
        events.append(loc)
        if not code.strip(' ;\r\n\t'):
            findings.append(issue('E405',loc,'事件没有有效实现','删除空事件或补充实现'))
        locals_=set(re.findall(r'\b(?:let|const|var|function|class)\s+([\w$]+)',code))
        for params in re.findall(r'(?:function\s*[\w$]*|catch)\s*\(([^()]*)\)|\(([^()]*)\)\s*=>',code):
            locals_.update(re.findall(r'[\w$]+',''.join(params)))
        locals_.update(re.findall(r'\b([\w$]+)\s*=>',code))
        for decl in re.findall(r'\b(?:let|const|var)\s+([^;]+)',code):
            locals_.update(re.findall(r',\s*([\w$]+)\s*=',decl))
        locals_.update(re.findall(r'\b(?:window|globalThis)\.([\w$]+)\s*=(?!=)',code))
        symbols=set(re.findall(r'(?<![\w$.])([a-zA-Z_$][\w$]*)\s*(?=\.|\()',code))
        symbols.update(re.findall(r'\b(?:if|while)\s*\(\s*!?\s*([A-Za-z_$][\w$]*)\s*(?=&&|\|\||\))',code))
        symbols.difference_update({'true','false','undefined','null','NaN'})
        for sym in sorted(symbols-hosts-locals_):
            findings.append(issue('E404',loc,'事件依赖未定义的对象或函数 '+sym,'补齐定义或核实外部脚本来源'))
        for obj,body in re.findall(r'\b(?:let|const|var)\s+([\w$]+)\s*=\s*\{([^{}]*)\}',code):
            prefix=re.escape(obj)+r'\.([\w$]+)'
            defined=set(re.findall(r'([\w$]+)\s*[:(]',body)+re.findall(prefix+r'\s*=',code))
            for member in sorted(set(re.findall(prefix+r'\s*\(',code))-defined):
                findings.append(issue('E404',loc,f'{obj}.{member} 未找到实现','核实对象方法'))
        if re.search(r'(?:function\s*\w*\s*\([^)]*\)|=>)\s*\{\s*\}',code):
            findings.append(issue('W405',loc,'发现空函数','核实是否遗漏实现','WARN'))
    status='not_checked' if bodies else 'no_events'
    if syntax and bodies:
        node=shutil.which('node')
        try:
            if node:
                rc=subprocess.run([node,'--check','-'],input='\n'.join(bodies).encode('utf8'),
                                  stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=6)
                status='failed' if rc.returncode else 'passed'
        except (OSError,subprocess.TimeoutExpired):
            status='not_checked'
        if status!='passed':
            findings.append(issue('E406','JS','脚本语法错误或 Node 不可用','核实语法与 Node 环境',
                                  'FAIL' if status=='failed' else 'WARN'))
    return dict(events=events,syntax=status,findings=findings,passed=not findings,
                scope='静态依赖与语法检查，不执行脚本。外部注入、动态属性及闭包需运行验证')


def fr_audit_js_dependencies(viewlet: str, externals: list[str] | None=None) -> dict:
    """审计各事件未定义对象、缺失函数、空实现和 Node 语法。externals 只列现场已核实的全局名称。不会运行 CPT 脚本。"""
    _,_,_,root,meta=source(viewlet)
    return dict(**meta,**js_audit(root,externals or (),syntax=True),submit_executed=False)
