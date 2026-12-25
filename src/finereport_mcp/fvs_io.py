"""Non-overwriting FVS transaction and same-gate validation for inspection and publication."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

from lxml import etree as XML

from . import datasets
from .cell_io import boolean, named, number
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .cpt_changes import Conflict
from .data_columns import canonical_xml
from .fvs import Board,_json
from .fvs_graph import Index, PRIVATE, available, leaves, uid
from .gates import run_js_gate, run_sql_gate
from .storage import dump_xml, parse_xml, publish
from .xml_engine import next_version_viewlet


def new_page(name):
    return {'id':uid(),'name':named(name,'页面名'),'widgets':[],'$modelId':uid(),'$modelType':'duchamp/Story',
            'border':{'type':'empty'},'backgroundFillType':'auto','fillType':'background','alignmentLines':[],
            'transition':{'open':False,'duration':2000}}


def blank(name,width,height,first):
    store={'name':named(name),'id':uid(),'$modelId':uid(),'$modelType':'duchamp/Template',
           'version':'0.1.0','width':number(width,1,32768,integer=True),
           'height':number(height,1,32768,integer=True),'adaptiveMode':'AUTO','currentStory':0,
           'stories':[new_page(first)],'backgroundStories':[],'parameterConfigs':[[]],'resources':{},
           'previewConfig':{'autoplay':False,'autoplaySpeed':10,'loop':True,'pageButtonDisplayPolicy':'always'},
           'refreshConfig':{'enabled':False,'interval':{'value':6,'type':'second'}}}
    root=XML.Element('Duchamp',xmlVersion='20211223',releaseVersion='11.5.0')
    XML.SubElement(root,'TableDataMap')
    data=_json(store)
    XML.SubElement(root,'DuchampTemplateAttr',store=data)
    XML.SubElement(root,'Parameters')
    mark=XML.SubElement(root,'TemplateIdAttMark',{'class':'com.fr.base.iofile.attr.TemplateIdAttrMark'})
    XML.SubElement(mark,'TemplateIdAttMark',TemplateId=uid())
    out=BytesIO()
    with ZipFile(out,'w',ZIP_DEFLATED) as z:
        z.writestr('editor.tpl',dump_xml(root))
        z.writestr('store.json',data.encode())
    return Board(out.getvalue())


def read(viewlet):
    cfg=Settings.load()
    src=resolve_viewlet_path(named(viewlet),cfg,must_exist=True)
    if src.suffix.lower()!='.fvs':
        raise ValueError('请使用 .fvs 文件')
    raw=src.read_bytes()
    board=Board(raw)
    return cfg,src,board,dict(source_viewlet=to_viewlet_relpath(src,cfg),source_sha256=sha256(raw).hexdigest())


def _script(src,where):
    if '事件类型' not in '\n'.join(src.splitlines()[:8]):
        src='// 事件类型：FVS | 位置：'+where+'\n'+src
    result=run_js_gate(src)
    return dict(path=where,passed=result['passed'],issues=[x['code'] for x in result['checks'] if x['level']=='FAIL'])


def audit(board,verbose=False):
    graph=Index(board)
    report=board.validate()
    report.update(structure_passed=True,index=graph.details(),sql_review=[],js_review=[],preview='not_verified')
    # A valid ZIP and matching stores can still fail during Duchamp's CacheCenter.init.
    from .fvs_design import review
    report['design_review']=review(graph)
    issues=[i for i in report['design_review']['findings'] if i['level']=='FAIL']
    report['warnings'].extend(f"{i['widget']} {i['message']}" for i in report['design_review']['findings'] if i['level']=='WARN')
    report['widget_issues']=issues
    report['structure_passed']=not issues
    if 'precomputeAttributes.json' in board.names:
        report['warnings'].append('有 precomputeAttributes.json，请在设计器复核并重建预计算；未改写缓存。')
    def check(root,local):
        for td in root.findall('TableDataMap/TableData'):
            sql=td.findtext('Query','').strip()
            if not sql:
                continue
            gate=run_sql_gate(sql,params=[p['name'] for p in datasets._params(td)] or None,
                              mode='proc' if datasets.kind(td)=='procedure' else 'dataset')
            report['sql_review'].append(dict(dataset=td.get('name'),entry=local,passed=gate['passed'],
                issues=[c['code'] for c in gate['checks'] if c['level']=='FAIL'],
                warnings=[c['code'] for c in gate['checks'] if c['level']=='WARN'],
                **({'checks':gate['checks']} if verbose else {})))
        for node in root.findall('.//JavaScript/Content'):
            if (node.text or '').strip():
                report['js_review'].append(_script(node.text.replace(']A',']'),local))
    check(board.root,'editor.tpl')
    with ZipFile(BytesIO(board.raw)) as zip:
        for filename in sorted(board.names):
            if filename.endswith(PRIVATE):
                check(parse_xml(zip.read(filename)),filename)
    for path,value in leaves(board.store):
        if path and str(path[-1]).lower() in ('javascript','js','script','code','pageloadeventhandlerstring') and value.strip():
            if 'offScreenConfig' in path:
                # Only vendor-supplied built-in handlers, not edited by these tools, are exempt.
                cur=board.store
                for key in path[:-1]:
                    cur=cur[key]
                if cur.get('builtIn') is True and value=='duchamp.switchStory(pageName)':
                    continue
            report['js_review'].append(_script(value,'/'.join(str(x) for x in path)))
    report['sql_passed']=all(x['passed'] for x in report['sql_review'])
    report['js_passed']=all(x['passed'] for x in report['js_review'])
    report['passed']=report['structure_passed'] and report['sql_passed'] and report['js_passed']
    report['status']='passed' if report['passed'] else 'blocked'
    report['next_action']='请用 html 预览并检查画面' if report['passed'] else 'SQL 或 JS 静态检查未通过，请检查原模板和变更。'
    if issues:
        report['next_action']=issues[0]['message']
    return report


def _outside(reason):
    raise Conflict('V001',reason,changed_outside_request=[{'field':reason}])


def _guard_page(page,target,details):
    """On one selected page, changing one widget cannot change a sibling implicitly."""
    action=details.get('action')
    if action=='delete' and target is None:
        return
    if not target:
        _outside('目标页面意外丢失')
    allowed={'widgets'} if action!='rename' else {'name'}
    def other(rec):
        return {k:v for k,v in rec.items() if k not in allowed}
    if other(page)!=other(target):
        _outside('页面存在未请求的属性变化')
    before={w['id']:w for w in page['widgets']}
    after={w['id']:w for w in target['widgets']}
    removable=set(details.get('removed',[]))
    if action=='ungroup':
        removable.add(details['group'])
    if before.keys()-after.keys()!=removable:
        _outside('组件意外丢失')
    added=after.keys()-before.keys()
    if added and action not in ('add_widget','copy_widget','group'):
        _outside('出现未请求的新组件')
    parents={w.get('parent') for i,w in after.items() if i in added}
    parents.update(w.get('parent') for i,w in before.items() if i in removable)
    for id in before.keys()&after.keys():
        old,new=before[id],after[id]
        if old==new:
            continue
        fields=set()
        if id in parents:
            fields.add('children')
        if action in ('group','ungroup') and id in details['children']:
            fields.update(('parent','states'))
        if id==details.get('widget'):
            if action=='style':
                fields.update(('opacity','props','border'))
            if action in ('events','linkage'):
                fields.add('widgetEvents')
            if action=='widget_refresh':
                fields.add('refresh')
            if action=='table':
                fields.add('props')
                for k in old.get('props',{}).keys()|new.get('props',{}).keys():
                    if k=='fitState' and details.get('fit_changed') and new['props'].get(k) in (1,2,3,6):
                        continue
                    if k!='toolbar' and (k not in old['props'] or k not in new['props'] or old['props'][k]!=new['props'][k]):
                        _outside('表格工具只能修改分页工具栏和指定的适配方式')
            if action=='layout':
                fields.update(('hide','lock','states'))
        diff={k for k in old.keys()|new.keys() if old.get(k)!=new.get(k) or (k in old)!=(k in new)}
        if not diff<=fields:
            _outside('非目标组件或字段发生变化')


def _guard(original,board,details):
    """Compare the real input, not just an encoder round trip. Old files are immutable."""
    before={k:v for k,v in original.items() if k not in ('stories','currentStory','resources','consanguinity','computes')}
    allowed={'refresh':'refreshConfig','pagination':'previewConfig'}.get(details.get('action'))
    if allowed:
        before[allowed]=board.store[allowed]
    if {k:v for k,v in board.store.items() if k not in ('stories','currentStory','resources','consanguinity','computes')}!=before:
        _outside('非目标大屏配置发生变化')
    changed=set(details.get('changed_pages',[]))
    after={p['id']:p for p in board.store['stories']}
    for p in original['stories']:
        if p['id'] in changed:
            _guard_page(p,after.get(p['id']),details)
        elif after.get(p['id'])!=p:
            _outside('非目标页面发生变化')
    replaced=set(board.changed)&board.names
    if replaced:
        ec=details.get('ec_entry')
        if (details.get('action') not in ('linkage','table') or replaced!={ec}
                or not ec.endswith('.ec') or Index(board).configs.get(details.get('target',details['widget']))!=ec):
            _outside('禁止覆盖已有 ZIP 成员')
    for name,entry in original.get('resources',{}).items():
        current=board.store.get('resources',{}).get(name)
        if current is None and details.get('action') not in ('delete','delete_widget'):
            _outside('已有资源意外移除')
        if current is not None and entry!=current:
            _outside('已有资源定义被意外改写')


def encode_checked(board):
    before=_json(board.store)
    board.attr.set('store',before)
    expected=canonical_xml(board.root)
    expected_files=available(board)
    changes=dict(board.changed)
    blob=board.encode()
    saved=Board(blob)
    if saved.names!=expected_files or _json(saved.store)!=before or canonical_xml(saved.root)!=expected:
        _outside('ZIP 清单、编辑器 XML 或 JSON 回读不一致')
    with ZipFile(BytesIO(board.raw)) as old, ZipFile(BytesIO(blob)) as new:
        for n in saved.names-{'editor.tpl','store.json'}:
            payload=changes[n] if n in changes else old.read(n)
            if payload!=new.read(n):
                _outside('成员内容回读不一致 '+n)
    return blob,audit(saved)


def save(viewlet,output,dry,expected,change,*,create=None,linkage_defaults=None):
    meta={'source_viewlet':viewlet,'changed':[],'warnings':[]}
    def blocked(code,reason,**details):
        return {'ok':False,'status':'blocked','code':code,'error':str(reason),**meta,**details,
                'next_action':'未输出文件。请检查引用、源版本和静态门禁。'}
    try:
        boolean(dry)
        if create is None:
            cfg,src,b,identity=read(viewlet)
            meta.update(identity)
            if expected is not None and expected!=meta['source_sha256']:
                return blocked('P002','源模板与预检哈希不一致')
            if output is None:
                output=next_version_viewlet(meta['source_viewlet'],cfg.reportlets_dir)
        else:
            cfg,src=Settings.load(),None
        dst=resolve_viewlet_path(named(output),cfg)
        if dst.exists() or dst.suffix.lower()!='.fvs':
            return blocked('P001','仅输出未占用的新 FVS 文件')
    except (ValueError,OSError,KeyError,TypeError,XML.XMLSyntaxError,BadZipFile) as exc:
        return blocked('P001',exc)
    try:
        if create is not None:
            b=create(dst.stem)
        g=Index(b)
        b.validate()
        original=deepcopy(b.store)
        before=canonical_xml(b.root)
        details=change(b,g)
        if canonical_xml(b.root)!=before:
            _outside('大屏编辑不能修改数据集或其他 XML 配置')
        meta['changed'].append(details)
        _guard(original,b,details)
        if linkage_defaults:
            if details.get('action')!='linkage' or not details.get('ec_entry'):
                _outside('只有明细筛选联动可声明首屏参数')
            from .interactions import _linkage_defaults
            _linkage_defaults(b,linkage_defaults)
            details['default_parameters']=sorted(linkage_defaults)
        data,report=encode_checked(b)
        meta.update(validation=report,warnings=report['warnings'],changed_entries=sorted(b.changed),
                    removed_entries=sorted(b.removed))
        layout_only = bool(src and details.get('action') in {'rename','layout'}
                           and not (set(b.changed)-{'editor.tpl','store.json'} or b.removed))
        if not edit_policy(report, layout_only):
            return blocked('V001',report['next_action'])
        if src and (resolve_viewlet_path(viewlet,cfg,must_exist=True)!=src or src.read_bytes()!=b.raw):
            return blocked('P002','操作期间源文件发生变化')
        if not dry:
            if resolve_viewlet_path(output,cfg)!=dst:
                return blocked('P001','输出路径变化')
            publish(dst,data)
            meta.update(output_viewlet=to_viewlet_relpath(dst,cfg),bytes_written=len(data))
        return dict(ok=True,status='passed',dry_run=dry,**meta,
                    next_action='确认后带哈希另存' if dry else '已另存，尚需授权后做 HTML 预览。')
    except Conflict as exc:
        return blocked(exc.code,exc,**exc.details)
    except OSError as exc:
        return blocked('P001',exc)
    except (ValueError,TypeError,KeyError,IndexError,OverflowError,XML.XMLSyntaxError,BadZipFile) as exc:
        return blocked('V001',exc)


def edit_policy(report, unchanged_layout):
    """Only non-executable layout changes may carry existing S01/S02 findings forward."""
    sql = {code for gate in report.get('sql_review', []) for code in gate['issues']}
    js = {code for gate in report.get('js_review', []) for code in gate['issues']}
    inherited = (unchanged_layout and report.get('structure_passed') and report.get('js_passed')
                 and bool(sql) and sql <= {'S01', 'S02'})
    report['edit_allowed'] = report['passed'] or bool(inherited)
    report['production_passed'] = report['passed']
    if inherited:
        report['warnings'].append('仅允许另存布局。原查询仍有 '+', '.join(sorted(sql))+'，交付前需明确字段并设置有效过滤。')
    if sql or js:
        report['next_action'] = ('静态校验未通过 '+ '、'.join(sorted(sql|js))+
            '。用 fr_validate_template 查看数据集或事件位置。原查询须明确列和过滤条件，脚本须核对外部依赖。')
    return report['edit_allowed']
