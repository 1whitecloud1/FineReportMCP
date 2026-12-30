"""Task-level commands use the same native operations, receipt and review engines."""
from __future__ import annotations

from hashlib import sha256
import json

from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .input_checks import InputIssue
from .storage import parse_xml, publish
from .transactions import _staging
from . import fvs_business, fvs_consistency, fvs_tools, interactions, datasets, tool_guide
from .writeback_builder import fr_build_writeback

_ALLOWED={fn.__name__:fn for fn in (
    fvs_tools.fr_add_fvs_widget,fvs_tools.fr_set_fvs_layout,fvs_tools.fr_set_fvs_style,
    interactions.fr_edit_fvs_table,interactions.fr_set_fvs_linkage,interactions.fr_set_fvs_refresh,
    datasets.fr_create_dataset)}
_CONTROL={'viewlet','output_viewlet','expected_source_sha256','dry_run'}


def _simple(spec):
    required=('dataset','category','value')
    if not all(isinstance(spec.get(k),str) and spec[k].strip() for k in required):
        raise InputIssue('spec 需要 dataset、category、value，或使用 steps')
    ds,dim,measure=(spec[k] for k in required)
    fields=spec.get('columns',[dim,measure])
    if (not isinstance(fields,list) or not 2<=len(fields)<=12 or not all(isinstance(x,str) and x.strip() for x in fields)
            or len(set(fields))!=len(fields) or not {dim,measure}<=set(fields)):
        raise InputIssue('columns 需 2–12 个不重复的真实字段并包含分类和度量')
    rows=spec.get('page_rows',6)
    if type(rows) is not int or not 1<=rows<=8:
        raise InputIssue('page_rows 限 1–8，更多行请用自定义 steps 调整版面')
    title=spec.get('title',measure+' / '+dim)
    if not isinstance(title,str) or not title.strip() or len(title)>70:
        raise InputIssue('title 需 1–70 字')
    width=1824
    def step(t,**kwargs):
        return dict(tool='fr_'+t,arguments=kwargs)
    chart=dict(chart_type=spec.get('chart_type','bar'),title=title,
               data=dict(dataset=ds,category=dim,values=[measure],aggregation=spec.get('aggregation','sum')),
               text_color='#153748',axis_size=20,legend_size=20,colors=['#197365'])
    result=[step('add_fvs_widget',widget_type='chart',name='主图',content=chart,
                 layout=dict(x=48,y=36,width=width,height=454)),
            step('add_fvs_widget',widget_type='table',name='明细',content=dict(rows=[fields,['']*len(fields)]),
                 layout=dict(x=48,y=520,width=width,height=448)),
            step('edit_fvs_table',widget='明细',dataset=spec.get('detail_dataset',ds),
                 columns=[dict(field=f,title=f,width=width//len(fields)) for f in fields],
                 page_rows=rows,fit_mode='width',style=dict(font_size=20,row_height=min(55,395//(rows+1)),
                 align='center',font_name='Microsoft YaHei',color='#193345',
                 header=dict(font_size=20,bold=True,background='#E4EDF1',color='#16344C')))]
    if 'parameter' in spec or 'default' in spec:
        param=spec.get('parameter')
        first=spec.get('default')
        if not (isinstance(param,str) and param.strip() and isinstance(first,str) and first.strip()):
            raise InputIssue('联动需要 parameter 和独立核对过的 default 文本')
        if chart['chart_type'] not in ('bar','column','line','area'):
            raise InputIssue('自动联动仅支持条形、柱形、折线和面积图')
        result.append(step('set_fvs_linkage',source='主图',target='明细',mapping={dim:param},
                           filters={dim:param},filter_defaults={param:first}))
    return result


def _steps(spec):
    forms=[]
    for i,ds in enumerate(spec.get('datasets',[])):
        if (not isinstance(ds,dict) or set(ds)!={'name','kind','spec'} or ds['kind'] not in ('sql','embedded')
                or not isinstance(ds['spec'],dict) or not isinstance(ds['name'],str)):
            raise InputIssue(f'datasets[{i}] 使用 name、kind(sql/embedded)、spec')
        forms.append(dict(tool='fr_create_dataset',arguments=dict(dataset_name=ds['name'],kind=ds['kind'],spec=ds['spec'])))
    if 'steps' in spec:
        if set(spec)-{'steps','datasets'} or not isinstance(spec['steps'],list) or not spec['steps']:
            raise InputIssue('自定义模式只接收非空 steps 和可选 datasets')
        forms.extend(spec['steps'])
    else:
        extra=set(spec)-set('dataset category value columns detail_dataset datasets title chart_type parameter default aggregation page_rows'.split())
        if extra:
            raise InputIssue('spec 未声明字段 '+ '、'.join(sorted(extra)[:4]))
        forms.extend(_simple(spec))
    if not 1<=len(forms)<=80:
        raise InputIssue('合计最多 80 步')
    return forms


def fr_build_dashboard(output_viewlet:str,spec:dict,viewlet:str|None=None,dry_run:bool=True,
                       expected_source_sha256:str|None=None) -> dict:
    """原子制作原生 FVS，只发布一个新文件。默认预检。省略 viewlet 创建空白页。spec 传 dataset、category、value，
    可选 title、columns、chart_type、detail_dataset、page_rows、aggregation、parameter+default 和 datasets=[{name,kind,spec}]。
    自定义模式传 steps=[{tool,arguments}]，支持 fr_plan_transfer 的大屏步骤，内部只操作隔离副本。"""
    from .server import fr_validate_template
    from .fvs import Board
    cfg=Settings.load()
    dst=resolve_viewlet_path(output_viewlet,cfg)
    if dst.exists() or dst.is_symlink() or dst.suffix.lower()!='.fvs':
        raise InputIssue('P001 output_viewlet 必须为未占用的 .fvs 相对路径')
    raw=src=digest=None
    if viewlet is not None:
        src=resolve_viewlet_path(viewlet,cfg,must_exist=True)
        if src.suffix.lower()!='.fvs':
            raise InputIssue('viewlet 需要 .fvs')
        raw=src.read_bytes()
        digest=sha256(raw).hexdigest()
        board=Board(raw)
        if 'steps' not in spec and (board.pages[0]['widgets'] or
                (board.store.get('width'),board.store.get('height'))!=(1920,1080)):
            raise InputIssue('自动排版需要 1920×1080 空白首页。已有布局请用 steps 定点编辑')
    if expected_source_sha256 is not None and expected_source_sha256!=digest:
        return dict(ok=False,status='blocked',code='P002',error='源文件已变化，重新检查')
    if not isinstance(spec.get('datasets',[]),list) or len(spec.get('datasets',[]))>20:
        raise InputIssue('datasets 为最多 20 个数据集的数组')
    commands=_steps(spec)
    with _staging(cfg) as stage:
        current='base.fvs'
        if raw is None:
            created=fvs_tools.fr_create_blank_fvs(current)
            if not created['ok']:
                raise InputIssue('无法创建空白大屏')
        else:
            (stage.reportlets_dir/current).write_bytes(raw)
        previous=None
        for i,step in enumerate(commands):
            if (not isinstance(step,dict) or set(step)!={'tool','arguments'} or not isinstance(step['tool'],str)
                    or step['tool'] not in _ALLOWED or not isinstance(step['arguments'],dict)):
                raise InputIssue(f'步骤 {i+1} 需 tool 和 arguments，仅支持 '+ '、'.join(_ALLOWED))
            fn=step['tool']
            args=dict(step['arguments'])
            if 'viewlet' in args or 'output_viewlet' in args:
                if (not viewlet or args.pop('viewlet',None)!=(previous or viewlet) or
                        not isinstance(args.get('output_viewlet'),str)):
                    raise InputIssue(f'步骤 {i+1} 只允许连续的计划路径，手写步骤省略路径')
                previous=args.pop('output_viewlet')
            if _CONTROL.intersection(args) or fn=='fr_create_dataset' and args.get('kind') not in ('embedded','sql'):
                raise InputIssue(f'步骤 {i+1} 不能绕过统一预检或引用外部文件')
            out=f'part{i}.fvs'
            args.update(viewlet=current,output_viewlet=out)
            reason=tool_guide.diagnose(fn,args)
            if reason:
                raise InputIssue(f'步骤 {i+1} {fn}，'+reason)
            result=_ALLOWED[fn](**args)
            if not result.get('ok') or result.get('output_viewlet')!=out:
                return dict(ok=False,status='blocked',code=result.get('code','V001'),step=i+1,tool=fn,
                            error=result.get('error','步骤未产生有效副本'),next_action='检查该步骤参数，未发布任何模板')
            current=out
        if raw is None:
            # The native name and page colour are part of the delivered document.
            final=Board(stage.reportlets_dir/current)
            final.store['name']=dst.stem
            if 'steps' not in spec:
                final.pages[0]['background']={'type':'color','value':'#F6F8FA'}
            current='ready.fvs'
            (stage.reportlets_dir/current).write_bytes(final.encode())
        audit=fr_validate_template(current)
        if not audit.get('passed'):
            return dict(ok=False,status='blocked',code='V001',validation=audit,error='最终大屏未通过检查，未发布')
        payload=(stage.reportlets_dir/current).read_bytes()
    if (src and (resolve_viewlet_path(viewlet,cfg,must_exist=True)!=src or src.read_bytes()!=raw)
            or resolve_viewlet_path(output_viewlet,cfg)!=dst):
        return dict(ok=False,status='blocked',code='P002',error='文件已变化')
    reply=dict(ok=True,status='planned' if dry_run else 'saved',dry_run=dry_run,source_sha256=digest,
               steps=len(commands),preview='not_verified',business_review=audit.get('business_review'),
               next_action='确认预检后传 dry_run=false' if dry_run else '用 fr_accept 验收最终文件')
    if not dry_run:
        publish(dst,payload)
        reply.update(output_viewlet=to_viewlet_relpath(dst,cfg),output_sha256=sha256(payload).hexdigest())
    return reply


def fr_build_form(output_viewlet:str,form:dict,viewlet:str|None=None,spec:dict|None=None,
                  catalog:list[dict]|None=None,relations:list[dict]|None=None,sheet:str|None=None,
                  dry_run:bool=True,expected_source_sha256:str|None=None) -> dict:
    """原子创建或修改填报表。新建用 spec，已有模板用 viewlet。form 支持控件、主从映射、校验及按钮。
    默认预检，传 dry_run=false 仅另存一次，永不执行提交。复杂字段见 fr_tool_help 的 fr_build_writeback。"""
    from .writeback_audit import fr_audit_writeback
    result=fr_build_writeback(output_viewlet,form,viewlet,spec,sheet,catalog,relations,dry_run,expected_source_sha256)
    if result.get('ok'):
        result['next_action']='确认预检后传 dry_run=false' if dry_run else '用 fr_accept 核对最终填报文件'
        if not dry_run:
            try:
                checked=fr_audit_writeback(result['output_viewlet'],catalog,relations)
                result['audit']=dict(passed=checked.get('passed',False),status=checked.get('status'),
                                     findings=checked.get('findings',[])[:12])
            except (ValueError,OSError,KeyError,TypeError):
                result['audit']=dict(passed=False,status='not_verified')
    return result


def _brief(result):
    fields=('passed','ok','blocked','status','complete','code','error','next_action','applicable','reason')
    out={k:result[k] for k in fields if k in result}
    for k in ('findings','issues','warnings','blockers','business_risks','links'):
        items=result.get(k)
        if isinstance(items,list) and items:
            out[k]=items[:12]
            out[k+'_count']=len(items)
    return out


def fr_diagnose(viewlet:str,rules:list[dict]|None=None,reference:dict|None=None,
                previous_viewlet:str|None=None,catalog:list[dict]|None=None,relations:list[dict]|None=None) -> dict:
    """自动识别 CPT、填报、FVS 或旧 FRM。只读汇总结构、参数、业务和交互问题，不发运行分。FVS 可加 rules、reference 和 previous_viewlet。"""
    from .server import fr_validate_template
    from .audit_tools import fr_validate_grid_logic,fr_validate_param_linkage
    from .writeback_model import inspect
    from .writeback_audit import fr_audit_writeback
    from .history_tools import fr_audit_frm
    path=resolve_viewlet_path(viewlet,Settings.load(),must_exist=True)
    ext=path.suffix.lower()
    if ext not in ('.fvs','.cpt','.frm'):
        raise InputIssue('支持 .cpt、.fvs 或 .frm 文件')
    raw=path.read_bytes()
    digest=sha256(raw).hexdigest()
    checks={}
    kind=ext[1:]
    if kind!='fvs' and any(x is not None for x in (rules,reference,previous_viewlet)):
        raise InputIssue('跨表 rules、reference、previous_viewlet 仅适用于 FVS')
    if kind!='cpt' and (catalog is not None or relations is not None):
        raise InputIssue('catalog、relations 只用于填报')
    if reference is not None and rules is None:
        raise InputIssue('reference 需同时提供 rules')
    validation=fr_audit_frm(viewlet) if kind=='frm' else fr_validate_template(viewlet)
    checks['structure']=_brief(validation)
    if kind=='fvs':
        checks['business']=_brief(validation.get('business_review',{}))
        if validation.get('structure_passed',True):
            checks['interactions']=_brief(interactions.fr_validate_fvs_interactions(viewlet))
        if rules is not None:
            result=fvs_consistency.fr_check_fvs_consistency(viewlet,rules,reference,previous_viewlet)
            checks['consistency']={k:result[k] for k in ('checks','revision','passed','status')}
        elif previous_viewlet:
            from .fvs_io import read
            checks['revision']=fvs_consistency.compare(fvs_business.Analysis(read(viewlet)[2]),
                                                      fvs_business.Analysis(read(previous_viewlet)[2]))
    elif kind=='cpt':
        if validation.get('inspect') is None:
            root=parse_xml(raw)
            info=inspect(root)
            checks['grid']=_brief(fr_validate_grid_logic(viewlet))
            param=fr_validate_param_linkage(viewlet)
            if param.get('applicable'):
                checks['parameters']=_brief(param)
            has_cells=root.find('.//CellElementList/C/Widget') is not None
            if has_cells or any(x.get('submitters') or x.get('validators') for x in info['sheets']) or catalog is not None:
                kind='form'
                checks['writeback']=_brief(fr_audit_writeback(viewlet,catalog,relations))
            elif relations is not None:
                raise InputIssue('relations 需填报模板及 catalog')
    if sha256(path.read_bytes()).hexdigest()!=digest:
        raise InputIssue('P002 诊断期间模板变化')
    failed=[k for k,v in checks.items() if v.get('blocked') or v.get('status')=='blocked' or
            (v.get('passed',v.get('ok')) is False and v.get('status') not in ('partial','unknown','not_verified'))]
    unknown=[k for k,v in checks.items() if v.get('status') in ('partial','unknown','not_verified') or
             (k!='revision' and not any(p in v for p in ('passed','ok')))]
    return dict(kind=kind,viewlet=viewlet,source_sha256=digest,checks=checks,blocked=failed,unverified=unknown,
                passed=not failed and not unknown,status='blocked' if failed else 'partial' if unknown else 'static_passed',
                runtime_verified=False,next_action='先修复阻断项' if failed else '用 fr_accept 核对独立方案及运行证据')


def fr_accept(viewlet:str,profile_id:str|None=None,runtime:bool=False,rules:list[dict]|None=None,
              reference:dict|None=None,previous_viewlet:str|None=None,catalog:list[dict]|None=None,
              relations:list[dict]|None=None) -> dict:
    """一键验收。默认只做静态诊断。runtime=true 运行只读预览、支持的 FVS 点击与翻页。独立评分需已登记 profile_id。
    不执行填报提交，不接受调用方自报分数。无独立运行证据不判交付通过。"""
    from .transfer_review import fr_score_transfer,fr_review_visual
    from .form_acceptance import fr_score_acceptance,_path
    from .fvs_runtime import fr_test_fvs_interactions
    if profile_id is not None and any(x is not None for x in (rules,reference,previous_viewlet,catalog,relations)):
        raise InputIssue('独立验收只读取登记方案，附加自检条件请另用 fr_diagnose')
    report=fr_diagnose(viewlet,rules,reference,previous_viewlet,catalog,relations)
    kind=report['kind']
    verified=False
    score=None
    transfer=False
    if profile_id is not None:
        try:
            path=_path(profile_id)
            if path.stat().st_size>8_000_000:
                raise ValueError()
            transfer=json.loads(path.read_text('utf8')).get('kind')=='transfer'
        except (ValueError,OSError,AttributeError):
            raise InputIssue('需要阅卷人登记的验收编号') from None
        if transfer:
            score=fr_score_transfer(viewlet,profile_id,runtime and not report['blocked'])
            verified=bool(runtime and score['passed'] and score.get('runtime_score')==50)
        else:
            score=fr_score_acceptance(viewlet,profile_id)
        if not score.get('independent'):
            raise InputIssue('独立方案无效或与目标不符')
    observed={}
    if runtime and not report['blocked'] and kind!='frm' and (not score or not transfer):
        if kind=='fvs' and report['checks']['business'].get('links'):
            screen=fr_test_fvs_interactions(viewlet,run_browser=True)
        else:
            screen=fr_review_visual(viewlet,capture=True)
        observed={k:screen[k] for k in ('verified','preview','complete','quality','evidence_report','failures','risks',
                                        'reason','unverified','screenshot_path','interaction','steps') if k in screen}
        verified=bool(screen.get('verified'))
    path=resolve_viewlet_path(viewlet,Settings.load(),must_exist=True)
    if sha256(path.read_bytes()).hexdigest()!=report['source_sha256']:
        raise InputIssue('P002 验收期间文件变化')
    approved=bool(report['passed'] and verified and score and transfer and score.get('passed') and kind not in ('form','frm'))
    blocked=bool(report['blocked'] or score and (score.get('status') in ('blocked','runtime_failed') or
                 score.get('static_passed') is False) or observed.get('failures'))
    return dict(kind=kind,viewlet=viewlet,source_sha256=report['source_sha256'],diagnosis=report,
                accepted=approved,passed=approved,independent=bool(score),runtime_verified=verified,
                total_score=score.get('total_score') if approved else None,review=score,preview=observed,
                submit_executed=False,status='passed' if approved else 'blocked' if blocked else 'pending',
                next_action='已核完登记项' if approved else '先修复阻断项' if blocked else
                '填报需另行验证写入和事务' if kind=='form' else '仅有部分证据，请核对独立方案与运行环境')
