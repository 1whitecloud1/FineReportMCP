"""Independent offline scoring. Only the reviewer CLI can register a fixed plan."""
from __future__ import annotations

from .storage import formula_node
from hashlib import sha256
import json
from pathlib import Path
import re

from .acceptance_cases import generate
from .cell_io import keys
from .cpt_changes import source
from .datasource_audit import audit, target
from .domestic_sql import profile
from .deployment import home
from .form_native import behavior
from .form_replay import run_cases, ERRORS
from .form_rules import business, policy, sheet_of, validators
from .writeback_model import inspect_sheet


def _path(profile_id):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',profile_id):
        raise ValueError('验收编号只允许 1–64 个英文、数字、下划线和短横线')
    folder=home()/'config'/'acceptance'
    path=folder/(profile_id+'.json')
    if path.is_symlink() or path.resolve()!=path:
        raise ValueError('验收方案不能使用链接')
    return path


def _digest(profile_id,plan):
    raw=json.dumps([profile_id,plan],sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    return sha256(raw).hexdigest()


def _validate(plan):
    keys(plan,{'viewlets','sheet','catalog','relations','targets','rules','states','base','datasets','checks',
               'detail_fields','insert_keys','capacities','foreign_values','cases','requirements','detail_rows'},'验收方案')
    for name in ('viewlets','catalog','relations','rules','states'):
        if not isinstance(plan.get(name),list) or not plan[name]:
            raise ValueError('缺少必填清单 '+name)
    if any(not isinstance(v,str) or not v.lower().endswith('.cpt') or v.startswith('/') or
           any(s in v for s in ('..','\\',':','*','?')) for v in plan['viewlets']):
        raise ValueError('viewlets 逐一指定允许的相对 CPT 路径')
    if not plan.get('sheet') or not plan.get('targets') or '*' in plan['targets']:
        raise ValueError('请指定 sheet 及每个连接的 targets 版本')
    for v in plan['targets'].values():
        target(v)
        p=profile(v)
        if p and (not p['version'] or not p['mode']):
            raise ValueError('独立验收须明确国产库版本和实际兼容模式 '+p['setting'])
    if not all(t.get('constraints') and t['connection'] in plan['targets'] for t in plan['catalog']):
        raise ValueError('目录每张表必须有约束与目标数据库版本')
    if ({s.get('submit') for s in plan['states']}!={True,False} or
        any(not {'append','delete','submit'}<=s.keys() or not (s.get('locked') or s.get('editable')) for s in plan['states'])):
        raise ValueError('至少包含可提交和禁止提交两种状态，并覆盖增删与编辑权限')
    if len({r['name'] for r in plan['rules']})!=len(plan['rules']):
        raise ValueError('规则名不得重复')
    keys(plan.get('requirements',{}),{'files','hidden_rows','hidden_columns','hidden_widgets','single_sheet',
                                     'required_outputs','required_events','required_filters'},'requirements')
    cases=generate(plan)
    if len(plan['base']['rows'])<2:
        raise ValueError('独立验收需要至少两条基准行，以验证删除和保留')
    if not plan.get('requirements',{}).get('required_outputs'):
        raise ValueError('独立验收需在 requirements.required_outputs 指定必须核实的计算格')
    for c in cases:
        if c.get('expect') not in ('allow','reject') or not c.get('rows') or not c.get('name'):
            raise ValueError('用例需给出名称、明细和明确的预期')
    return cases


def pin_profile(profile_id,file):
    path=_path(profile_id)
    if Path(file).stat().st_size>2_000_000:
        raise ValueError('请使用 2MB 以内的验收方案')
    plan=json.loads(Path(file).read_text('utf-8-sig'))
    cases=_validate(plan)
    digest=_digest(profile_id,plan)
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        with path.open('x',encoding='utf8') as out:
            json.dump(dict(profile_id=profile_id,sha256=digest,plan=plan),out,ensure_ascii=False,indent=2)
    except FileExistsError:
        raise ValueError('验收编号已绑定，不能覆盖。修订请使用新编号') from None
    return dict(profile_id=profile_id,sha256=digest,cases=len(cases))


def _read(profile_id):
    path=_path(profile_id)
    if not path.is_file() or path.stat().st_size>8_000_000:
        raise ValueError('本机未登记可用验收方案，请由阅卷人用 pin-acceptance 登记')
    item=json.loads(path.read_text('utf8'))
    if item['profile_id']!=profile_id or item['sha256']!=_digest(profile_id,item['plan']):
        raise ValueError('验收方案内容或编号不匹配')
    return item['plan'],item['sha256']


def _requirements(root,report,native,req,cases):
    missing=[]
    if req.get('single_sheet') and len(root.findall('Report'))!=1:
        missing.append('single_sheet')
    for key in ('hidden_columns','hidden_rows'):
        for k in set(req.get(key,[]))-set(native[key]):
            missing.append(f'{key}:{k}')
    for name in req.get('hidden_widgets',[]):
        if [w['visible'] for w in native['panel'] if w['name']==name]!=[False]:
            missing.append('hidden_widget:'+name)
    for spec in req.get('files',[]):
        keys(spec,{'coord','types','max_size_kb','preview','max_files'},'files')
        k=spec['coord']
        entries=[f for f in native['files'] if f['coord']==k]
        f=entries[0] if len(entries)==1 else {}
        types=set(f.get('accept','').split('|'))
        mapped=any(c.get('cell')==k for j in inspect_sheet(report,0)['submitters'] for c in j['fields'])
        if (not f or mapped or not types<=set(spec['types']) or '' in types or
            not 0<float(f.get('maxSize',0))<=spec['max_size_kb'] or
            not 0<int(f.get('maxlength',0))<=spec.get('max_files',1) or
            (spec.get('preview') and not f.get('preview'))):
            missing.append('file:'+k)
    from .writeback_model import cell_index
    cells=cell_index(report)
    for ref in req.get('required_outputs',[]):
        if (cells.get(ref) is None or formula_node(cells[ref]) is None or
            not any(ref in c.get('outputs',{}) for c in cases if c['expect']=='allow')):
            missing.append('output:'+ref)
    for ref in req.get('required_events',[]):
        if not any(c.get('outputs') and any(e['cell']==ref for e in c.get('edits',[])) for c in cases):
            missing.append('event:'+ref)
    for name,filters in req.get('required_filters',{}).items():
        if not _scoped(root,name,filters):
            missing.append('scope:'+name)
    return missing


def _scoped(root,name,filters):
    """Demand bound equalities in each UNION branch, not tokens in comments or OR branches."""
    import sqlglot
    from sqlglot import exp
    items=[d for d in root.findall('TableDataMap/TableData') if d.get('name')==name]
    if len(items)!=1 or not filters:
        return False
    try:
        query=sqlglot.parse_one(items[0].findtext('Query',''))
        def check(t):
            if isinstance(t,exp.Union):
                return check(t.this) and check(t.expression)
            if not isinstance(t,exp.Select) or not t.args.get('where'):
                return False
            def pairs(e):
                if isinstance(e,exp.Paren):
                    return pairs(e.this)
                if isinstance(e,exp.And):
                    return pairs(e.this)|pairs(e.expression)
                if isinstance(e,exp.EQ):
                    for a,b in ((e.this,e.expression),(e.expression,e.this)):
                        if isinstance(a,exp.Column) and isinstance(b,exp.Literal) and b.is_string:
                            return {(a.name.upper(),b.this)}
                return set()
            return {(field.upper(),'$'+'{'+param+'}') for field,param in filters.items()}<=pairs(t.args['where'].this)
        return check(query)
    except (sqlglot.errors.SqlglotError,RecursionError):
        return False


def _score(viewlet,profile_id):
    from .writeback_audit import fr_score_writeback
    plan,digest=_read(profile_id)
    if viewlet not in plan['viewlets']:
        raise ValueError('此方案未绑定该交付路径')
    cases=_validate(plan)
    _,_,_,root,meta=source(viewlet)
    report=sheet_of(root,plan['sheet'])
    technical=fr_score_writeback(viewlet,plan['catalog'],plan['relations'],sheet=plan['sheet'],
                                 detail_rows=plan.get('detail_rows',100))
    if technical['source_sha256']!=meta['source_sha256']:
        raise ValueError('评分期间模板已改变')
    native=behavior(report)
    sql=audit(root,plan['targets'])
    actual=business(report,plan['rules'])
    try:
        matrix=policy(report,plan['states'])
    except ERRORS as e:
        matrix=dict(passed=False,checks=[dict(matched=False,note=str(e)[:150])])
    replay=run_cases(report,cases,plan.get('datasets'))
    required={r['name'] for r in plan['rules']}
    covered={c.get('failed_rule') for c,r in zip(cases,replay['cases']) if r['matched'] and c['expect']=='reject'}
    checks=list(validators(report))
    untested=sorted(required-covered)
    unlisted=sorted({n for n,_,_ in checks if n not in required},key=str)
    missing=_requirements(root,report,native,plan.get('requirements',{}),cases)
    failures=[dict(name=c['name'],expected=c['expected'],actual=c['actual'],
                   failed=[f['rule'] for f in c['failures'][:6]],reasons=[e['reason'] for e in c['unknown'][:3]])
              for c in replay['cases'] if not c['matched']]
    fields=set(plan['detail_fields'])
    jobs=inspect_sheet(report,0)['submitters']
    matching=[job for job in jobs if fields==set(native['row_filters'].get(job['name'],[])) and
              fields=={f['cell'] for f in job['fields'] if not f['key']}]
    lifecycle={'blank_insert','cleared_existing','no_valid_rows','explicit_delete'}
    ok={c['name'] for c in replay['cases'] if c['matched']}
    def passed_group(test):
        group=[c for c in replay['cases'] if test(c)]
        return bool(group) and all(c['matched'] for c in group)
    tech={item['item']:item['earned']==item['points'] for item in technical['rubric']}
    incomplete=set(technical['missing_evidence'])-{'cases','rules','states','reviewer_plan'}
    technical_ok=technical['status']!='blocked' and not incomplete
    rubric=[
        ('主从映射、键和字段约束',8,tech['主从映射与完整键'] and technical_ok),
        ('增删、提交入口、脚本和版面',5,all(tech[k] for k in ('增删行定位','提交和校验入口','脚本与扩展风险','离开提示','横向一页'))),
        ('目标库版本与查询范围',5,sql['passed'] and not any(k.startswith('scope:') for k in missing)),
        ('实际业务规则及覆盖',6,actual['passed'] and not untested and not unlisted),
        ('各状态编辑和提交权限',5,matrix['passed']),
        ('公式继承和完整行生命周期',6,len(matching)==1 and not native['missing_formula_copy'] and lifecycle<=ok),
        ('基准、边界和计算结果',6,passed_group(lambda c:c['expected']=='allow' and c['name'] not in lifecycle)),
        ('独立反例与拒绝原因',6,passed_group(lambda c:c['expected']=='reject' and c['name'] not in lifecycle) and not untested),
        ('工单指定控件、事件和输出',3,not missing and bool(plan.get('requirements')) and
         passed_group(lambda c:c['expected']=='allow' and c['name'] not in lifecycle))]
    score=sum(weight for _,weight,ok_item in rubric if ok_item)
    passed=score==50 and not failures and technical_ok
    if not passed and score==50:
        raise ValueError('发现未被评分条目覆盖的阻断项')
    return dict(**meta,profile_id=profile_id,profile_sha256=digest,independent=True,score_kind='offline_review',
                passed=passed,accepted=False,status='pending_runtime' if passed else 'blocked',
                static_score=score,static_max=50,runtime_score=None,runtime_max=50,
                rubric=[dict(item=k,points=n,earned=n if yes else 0) for k,n,yes in rubric],
                total_cases=len(cases),matched_cases=len(ok),failed_cases=failures,untested_rules=untested,
                unlisted_rules=unlisted,rule_findings=actual['findings'],missing_requirements=missing,
                missing_formula_copy=native['missing_formula_copy'],row_filter_matched=len(matching)==1,
                edit_mismatches=[c for c in matrix['checks'] if not c['matched']],sql=sql,
                technical_issues=technical['issues'],missing_evidence=sorted(incomplete),
                submit_executed=False,runtime_verified=False,scope='固定方案离线阅卷。运行分待测，未证明数据库事务、并发或浏览器行为')


def fr_score_acceptance(viewlet: str,profile_id: str) -> dict:
    """独立阅卷。仅接收已登记的 profile_id 和绑定的最终 viewlet，不能传规则、答案、权重或删减测试。阅卷人通过本机 CLI pin-acceptance 编号 文件.json 登记。离线 50 分，运行 50 分待验，未登记或不匹配拒绝评分。"""
    try:
        return _score(viewlet,profile_id)
    except ERRORS+(OSError,) as e:
        return dict(status='blocked',accepted=False,passed=False,independent=False,static_score=None,
                    runtime_score=None,submit_executed=False,error=str(e)[:220] if not isinstance(e,OSError) else '读取验收配置失败')
