"""Reviewer-owned holdouts for native reports. No supplied scores or external screenshots."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from .config import Settings
from .fvs_evidence import attach
from .examples import extract, reference, status
from .form_acceptance import _digest, _path
from .input_checks import InputIssue
from .preview_client import preview_check, preview_screenshot


def observe(page, expected):
    # Canvas detail checks are handled separately by the native FVS playback.
    return page.evaluate("""checks => {
        let tiny=0, clipped=0, texts=0, plots=0, minimum=null;
        let matched=checks.map(()=>false);
        const body=document.body;
        const error=/71310003|Cannot read properties of undefined|TemplateFileNotFoundException|11300001|未能加载模板/i.test(body.innerText);
        for(const node of body.querySelectorAll('*')){
            const rect=node.getBoundingClientRect();
            if(rect.width<=0||rect.height<=0||rect.right<=0||rect.bottom<=0||
                rect.left>=innerWidth||rect.top>=innerHeight)continue;
            const style=getComputedStyle(node);
            if(style.visibility==='hidden'||style.display==='none'||Number(style.opacity)===0)continue;
            if(node.checkVisibility&&!node.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))continue;
            if(node.matches('canvas,svg,img,table')&&rect.width>=80&&rect.height>=50)plots++;
            const value=Array.from(node.childNodes).filter(t=>t.nodeType===3).map(t=>t.textContent.trim()).join('');
            if(!value)continue;
            texts++;
            matched=matched.map((v,i)=>v||value===checks[i]);
            let font=parseFloat(style.fontSize)*(node.offsetWidth?rect.width/node.offsetWidth:1);
            if(font>0&&Number.isFinite(font)){
                minimum=minimum===null?font:Math.min(minimum,font);
                if(font<12)tiny++;
            }
            if(style.overflowX==='hidden'&&node.scrollWidth>node.clientWidth+2)clipped++;
        }
        return {texts,plots,tiny,clipped,minimum,matched,error,overflow:body.scrollWidth>innerWidth+3};
    }""",expected)


def _visual(viewlet,params,width,height,expected,digest,actor=None):
    try:
        shot=preview_screenshot(viewlet,params=params,width=width,height=height,wait_ms=1000 if actor else 4800,visual_checks=expected,
                                **({'fvs_playback':actor} if actor else {}))
        if not shot.get('ok') or not shot.get('visual_metrics'):
            reason='需要登录' if shot.get('requires_login') else '服务离线或缺少浏览器' if not shot.get('supported') else '未取得可信预览'
            return dict(verified=False,reason=reason,preview='not_verified',
                        risks=sorted(set(shot.get('console_errors',[])+shot.get('failed_requests',[]))))
        png=Path(shot['screenshot_path']).read_bytes()
        if shot['source_sha256']!=digest or sha256(png).hexdigest()!=shot['sha256']:
            return dict(verified=False,preview='not_verified',reason='P002 模板或截图已经变化')
        from PIL import Image, ImageStat
        image=Image.open(BytesIO(png))
        if image.width*image.height>16_000_000 or image.width<width or image.height<height:
            raise ValueError('invalid size')
        deviation=round(ImageStat.Stat(image.convert('L').resize((192,108))).stddev[0],2)
        if actor and hasattr(actor,'runs'):
            from .fvs_quality import pixels
            actor.quality=pixels(image,actor.runs,actor.model)
            for issue in ('obscured_text','low_contrast','clipped_titles','table_overflow','tiny_text'):
                if actor.quality[issue]:
                    actor.errors.append(issue)
            if actor.quality['truncated'] or actor.quality['unmeasured'] or not actor.quality['samples']:
                actor.unknown.append('text_coverage_incomplete')
        data=shot['visual_metrics']
        rendered=deviation>2 and not data['error'] and (data['texts']>=2 or data['plots']>0)
        problems=[k for k in ('tiny','clipped','overflow','error') if data[k]]
        return dict(verified=bool(rendered and len(expected)==len(data['matched']) and all(data['matched']) and not problems),
                    preview='captured',screenshot_path=shot['screenshot_path'],screenshot_sha256=shot['sha256'],
                    metrics=data,luminance_std=deviation,rendered=bool(rendered),risks=problems)
    except Exception:
        return dict(verified=False,preview='not_verified',reason='未取得可信截图。核对浏览器、服务状态和预览权限。')


def fr_review_visual(viewlet: str, capture: bool=False, width: int=1920, height: int=1080,
                     params: dict | None=None) -> dict:
    """核对 CPT/FVS 版面。capture=true 实际访问已配置的本机预览并截图，检查白屏、错误、字号与裁切。默认只做静态检查。"""
    from .server import fr_validate_template
    if not (320<=width<=8192 and 240<=height<=8192 and width*height<=16_000_000):
        raise InputIssue('预览宽高至少 320×240，单边不超过 8192，总像素不超过 1600 万')
    path,rel,digest,doc,board=reference(viewlet,False)
    audit=fr_validate_template(rel)
    report=dict(viewlet=rel,source_sha256=digest,static=status(audit),preview='not_verified',
                verified=False,scope='自动检查可见文字与画面，画布内部文本、业务结果、翻页与交互仍需核对。')
    if board:
        from .fvs_design import layout
        report['business_review']=audit.get('business_review',{})
        report['pages']=layout(board,board.pages)['pages']
        report['review']=audit.get('design_review',{})
    else:
        report['review']=audit.get('pagination',{})
    if capture and board:
        from .fvs_runtime import run
        from .fvs_business import Analysis
        report.update(run(rel,Analysis(board),digest,click=False,params=params,width=width,height=height))
        report['scope']='核对本次首屏、KPI 及图表渲染。交互另用 fr_test_fvs_interactions。'
    elif capture and audit.get('passed'):
        report.update(_visual(rel,params,width,height,[],digest))
    elif capture:
        report['reason']='先处理静态阻断，再执行真实预览。'
    if sha256(path.read_bytes()).hexdigest()!=digest:
        raise InputIssue('P002 预览期间文件有变化，请重新核对')
    return attach(report) if capture and board else report


def _validate(plan):
    if not isinstance(plan,dict) or set(plan)-{'viewlets','features','bindings','cases','forbid_datasets','formulas','min_font','max_widgets'}:
        raise ValueError('请核对独立验收字段')
    for k in ('viewlets','features','bindings','cases'):
        if not isinstance(plan.get(k),list) or not 1<=len(plan[k])<=100:
            raise ValueError('必须登记 viewlets、features、bindings 和 cases')
    paths=plan['viewlets']
    if any(not isinstance(v,str) or not re.fullmatch(r'[^:*?\\]+[.](?:cpt|fvs)',v) or
           v.startswith('/') or '..' in v or v.casefold().startswith('demo/') for v in paths):
        raise ValueError('请绑定 demo/ 外的具体相对路径')
    fvs=paths[0].endswith('.fvs')
    if len({v[-4:] for v in paths})>1 or len(plan['cases'])>4:
        raise ValueError('每份方案仅支持同一格式，最多四个运行用例')
    if not all(isinstance(k,str) and k.strip() for k in plan['features']):
        raise ValueError('features 请使用非空原生功能名')
    for item in plan['bindings']:
        if not isinstance(item,dict) or set(item)-{'dataset','field','sheet','block','coord','widget','role','mode','expand','aggregation','left_parent','top_parent'}:
            raise ValueError('请核对绑定位置及角色')
        if not all(isinstance(item.get(k),str) and item[k].strip() for k in ('dataset','field',*(('widget','role') if fvs else ('sheet','coord')))):
            raise ValueError('须指定 dataset、field 和具体坐标或组件角色')
        if fvs and (set(item)-{'dataset','field','widget','role'} or item['role'] not in ('category','series','values','field')):
            raise ValueError('FVS 角色使用 category、series、values 或 field')
        if not fvs and set(item)&{'widget','role'}:
            raise ValueError('CPT 需按 sheet、block 和 coord 配置')
    for case in plan['cases']:
        if (not isinstance(case,dict) or set(case)-{'params','rows','visible','datasets','rules','reference','defaults'} or not isinstance(case.get('params',{}),dict)
                or not isinstance(case.get('visible'),list) or not case['visible']
                or not all(isinstance(v,str) and v.strip() for v in case['visible'])):
            raise ValueError('每个用例必须声明 visible 预期可见文字和可选 params')
        if not fvs and (not isinstance(case.get('rows'),list) or not case['rows'] or
                        not all(isinstance(row,list) and row and all(isinstance(x,str) for x in row) for row in case['rows'])):
            raise ValueError('CPT 必须登记独立预期 CSV 完整文本行 rows')
        if set(case)&{'rules','reference','defaults'}:
            if not fvs or not case.get('datasets'):
                raise ValueError('联动首屏和跨表规则需要 FVS 独立 datasets 快照')
            defaults=case.get('defaults',{})
            if not isinstance(defaults,dict) or not all(isinstance(k,str) and k.strip() and isinstance(v,str) and v.strip() for k,v in defaults.items()):
                raise ValueError('defaults 需参数名和首屏文字')
            if 'rules' in case or 'reference' in case:
                from .fvs_consistency import validate
                validate(case.get('rules'),case.get('reference'))
                if any(r['kind']=='changed' for r in case['rules']):
                    raise ValueError('换数差异请用 fr_check_fvs_consistency，独立验收请登记换数后的预期')
        if 'datasets' in case:
            if not fvs:
                raise ValueError('登记数据快照只适用于 FVS')
            from .fvs_business import validate_expected
            validate_expected(case['datasets'])
        if fvs and 'rows' in case:
            raise ValueError('FVS 用 datasets 核对快照，用 visible 核对画面，不支持 CSV')
    if not isinstance(plan.get('forbid_datasets',[]),list) or any(not isinstance(t,str) for t in plan.get('forbid_datasets',[])):
        raise ValueError('forbid_datasets 必须是数据集名清单')
    if not isinstance(plan.get('formulas',[]),list) or fvs and plan.get('formulas'):
        raise ValueError('formulas 只适用于 CPT')
    for check in plan.get('formulas',[]):
        if not isinstance(check,dict) or set(check)!={'sheet','coord','formula'} or not all(isinstance(v,str) and v for v in check.values()):
            raise ValueError('公式要求 sheet、coord 和 formula')
    for key in ('min_font','max_widgets'):
        if key in plan and (not fvs or type(plan[key])!=int or plan[key]<1):
            raise ValueError('min_font 和 max_widgets 只接受 FVS 正整数')
    return plan


def pin_transfer(profile_id,file):
    path=_path(profile_id)
    if Path(file).stat().st_size>2_000_000:
        raise ValueError('验收方案限 2 MB')
    plan=_validate(json.loads(Path(file).read_text('utf-8-sig')))
    signature=_digest(profile_id,plan)
    path.parent.mkdir(exist_ok=True,parents=True)
    try:
        with path.open('x',encoding='utf8') as stream:
            json.dump(dict(kind='transfer',profile_id=profile_id,plan=plan,sha256=signature),stream,ensure_ascii=False)
    except FileExistsError:
        raise ValueError('验收编号已存在，请用新编号') from None
    return dict(profile_id=profile_id,sha256=signature,cases=len(plan['cases']))


def _bindings(path,doc,b):
    if not b:
        from .grid_engine import inspect_grid
        for sheet in doc.findall('Report'):
            for block,grid in enumerate(sheet.findall('Block') or [sheet]):
                if not grid.findall("CellElementList/C/O[@t='DSColumn']"):
                    continue
                for c in inspect_grid(path,sheet=sheet.get('name'),block=block,row_end=100000,col_end='ZZZ')['cells']:
                    if c['kind']=='ds_col':
                        data=c['data_column']
                        yield dict(sheet=sheet.get('name'),block=block,coord=c['coord'],dataset=data['dataset'],field=data['column'],
                                   mode=c.get('mode'),expand=c.get('expand','none'),aggregation=c.get('aggregation'),
                                   left_parent=c.get('left_parent'),top_parent=c.get('top_parent'))
    else:
        from . import charts, fvs_tables
        from .fvs_graph import Index
        g=Index(b,diagnose_events=True)
        for w in g.widgets.values():
            if w['type'] in ('d-workbook-x','d-workbook'):
                data=fvs_tables.describe(g,w)
                for item in data.get('bindings',[]):
                    yield dict(widget=w['name'],dataset=item['dataset'],role='field',field=item['field'])
            elif w['type'].startswith('d-chart-'):
                chart=b.chart(w)[1]
                for link in charts.inspect_bindings(chart) if chart is not None else []:
                    for role in ('category','series','values'):
                        for value in link.get(role,[]) if role=='values' else [link.get(role)]:
                            if value:
                                yield dict(widget=w['name'],dataset=link['dataset'],field=value,role=role)


def fr_score_transfer(viewlet: str, profile_id: str, runtime: bool=False) -> dict:
    """按阅卷人用 pin-transfer 登记的陌生任务核对目标绑定、功能、公式与视觉要求。runtime=true 实际预览。FVS 每例用 datasets 登记绑定列的独立有序快照，首屏默认取源分类第一行或用 defaults 明确指定，可用 rules、reference 追加跨表规则，检查首屏、指标与原生联动，缺证据不计运行分。"""
    from .server import fr_validate_template
    from .grid_engine import to_a1
    from .storage import is_formula
    try:
        file=_path(profile_id)
        if file.stat().st_size>8_000_000:
            raise ValueError()
        item=json.loads(file.read_text('utf8'))
        plan=_validate(item['plan'])
        if (item.get('kind')!='transfer' or item.get('profile_id')!=profile_id or
                item['sha256']!=_digest(profile_id,plan) or viewlet not in plan['viewlets']):
            raise ValueError()
    except (ValueError,KeyError,TypeError,OSError):
        raise InputIssue('请由阅卷人用 pin-transfer 登记独立方案，须匹配编号、格式与绑定路径') from None
    path,rel,digest,doc,b=reference(viewlet,False)
    if rel!=viewlet:
        raise InputIssue('请使用已登记的规范相对路径')
    findings=[]
    checked=[]
    def check(ok,code):
        checked.append(code)
        if not ok:
            findings.append(code)
    audit=fr_validate_template(rel)
    check(audit.get('passed'),'static')
    model=extract(doc,b)
    check(not model['warnings'],'unresolved')
    for i,key in enumerate(plan['features']):
        check(key in model['features'],'feature_'+str(i+1))
    check(not set(plan.get('forbid_datasets',[])) & {d.get('name') for d in doc.findall('TableDataMap/TableData')},'residual_dataset')
    actual=list(_bindings(path,doc,b))
    for i,expected in enumerate(plan['bindings']):
        wanted=expected if b else dict({'block':0},**expected)
        check(any(all(t.get(k)==v for k,v in wanted.items()) for t in actual),'binding_'+str(i+1))
    for i,expected in enumerate(plan.get('formulas',[])):
        hits=[c for r in doc.findall('Report') if r.get('name')==expected['sheet'] for c in r.findall('CellElementList/C')
              if to_a1(int(c.get('c',0)),int(c.get('r',0)))==expected['coord'] and is_formula(c.find('O'))]
        check(len(hits)==1 and (hits[0].findtext('O/Attributes') or '').strip().replace(']A',']')==expected['formula'],'formula_'+str(i+1))
    if 'max_widgets' in plan:
        check(all(len(p['widgets'])<=plan['max_widgets'] for p in b.pages),'widget_limit')
    if 'min_font' in plan:
        sizes=audit.get('design_review',{}).get('font_sizes',[])
        check(bool(sizes) and all((s.get('minimum') or 0)>=plan['min_font'] for s in sizes),'font')
    models=[]
    assessments=[]
    if b:
        from .fvs_business import Analysis
        from .fvs_runtime import run
        for i,case in enumerate(plan['cases'],1):
            snapshots=case.get('datasets',{})
            analysis=Analysis(b,snapshots)
            if snapshots:
                check(not analysis.report()['blocked'],'business_'+str(i))
            required={(entry['dataset'],entry['field']) for entry in actual
                      if not (entry['field']=='无' and entry['role']=='category')}
            required.update((link['dataset'],link['field']) for link in analysis.links)
            missing=[dict(dataset=ds,field=col) for ds,col in sorted(required)
                     if col not in snapshots.get(ds,{}).get('columns',[])]
            from .fvs_consistency import evaluate
            from .fvs_business import text
            checks=[]
            if snapshots:
                defaults=case.get('defaults',{})
                names={link['param'] for link in analysis.links}
                check(set(defaults)<=names,'declared_defaults_'+str(i))
                for j,link in enumerate(analysis.links,1):
                    param=link['param']
                    table=snapshots.get(link['source_dataset'],{})
                    fields=table.get('columns',[])
                    # Ordered independent rows supply the default unless explicitly overridden.
                    expected=defaults.get(param)
                    if expected is None and table.get('rows') and link['source'] in fields:
                        expected=text(table['rows'][0][fields.index(link['source'])])
                    if expected is not None:
                        match=bool(expected) and link['default']==expected and expected in link['keys']
                        check(match,f'default_{i}_{j}')
                        if not match:
                            analysis.flag('FV58',link['dst'],'模板默认值不符合独立首屏。核对排名、并列排序或 cases[].defaults')
                        else:
                            link['default']=expected
                if case.get('rules'):
                    checks=evaluate(analysis,case['rules'],case.get('reference'))
                    for c in checks:
                        check(c['status']=='passed',f"rule_{i}_{c['index']+1}")
                check(not any(entry.get('hide') or entry.get('opacity',100)==0 for entry in analysis.g.widgets.values()
                              if entry['name'] in {x['widget'] for x in plan['bindings']}),'visible_bindings_'+str(i))
                # An override can never be the sole evidence of the initial selection.
                if names.intersection(case.get('params',{})):
                    check(any(not names.intersection(other.get('params',{})) and other.get('datasets')
                              for other in plan['cases']),'unforced_initial_'+str(i))
            assessments.append(dict(findings=analysis.issues,checks=checks,missing_columns=missing[:100]))
            models.append((analysis,missing))
    results=[]
    if runtime and not findings:
        for i,case in enumerate(plan['cases']):
            params=case.get('params',{})
            if b:
                analysis,missing=models[i]
                if not actual or missing:
                    results.append(dict(passed=False,visual=False,preview='not_verified',complete=False,
                                        missing_columns=missing[:100],reason='请在用例 datasets 登记所有绑定列的独立预期快照'))
                    break
                screen=run(rel,analysis,digest,click=bool(analysis.links),params=params,visible=case['visible'])
                result={k:screen[k] for k in ('preview','interaction','steps','kpis','failures','unverified',
                        'quality','metrics','risks','reason','screenshot_path','screenshot_sha256') if k in screen}
                result.update(visual=screen['verified'],complete=screen.get('complete',False))
            else:
                screen=_visual(rel,params,1920,1080,case['visible'],digest)
                result=dict(visual=screen['verified'],preview=screen['preview'])
                matched=[]
                response=preview_check(rel,fmt='csv',params=params,csv_check=lambda rows:matched.append(rows==case['rows']))
                result['csv']=bool(response.get('ok') and matched==[True] and not response.get('has_formula_errors'))
            result['passed']=result['visual'] and result.get('csv',True)
            results.append(result)
            if screen['preview']=='not_verified':
                break
    if sha256(path.read_bytes()).hexdigest()!=digest:
        raise InputIssue('P002 验收期间文件发生变化')
    passed=not findings and len(results)==len(plan['cases']) and all(x['passed'] for x in results)
    static_score=round(50*(len(checked)-len(findings))/len(checked),2)
    complete=len(results)==len(plan['cases']) and all(x['preview']=='captured' and x.get('complete',True) for x in results)
    runtime_score=round(50*sum(x['passed'] for x in results)/len(plan['cases']),2) if complete else None
    if b and findings:
        static_score=0
    if b and complete and not passed:
        runtime_score=0
    out=dict(passed=passed,static_passed=not findings,profile_id=profile_id,profile_sha256=item['sha256'],
                independent=True,static_score=static_score,static_max=50,runtime_score=runtime_score,runtime_max=50,
                total_score=round(static_score+runtime_score,2) if complete and (not b or passed) else None,
                static_checks=len(checked),checked_cases=len(results),
                source_sha256=digest,findings=findings,cases=results,total_cases=len(plan['cases']),
                matched_cases=sum(x['passed'] for x in results),status='passed' if passed else 'blocked' if findings else 'runtime_failed' if complete else 'runtime_unverified',
                scope='仅核验登记项。FVS 核对快照、实际首屏和支持的分类点击及明细翻页。未核对数据库提交或每个图形的像素值。')
    return attach(dict(out,assessments=assessments)) if b else out
