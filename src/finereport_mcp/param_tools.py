"""CPT parameter panel operations: dependency preflight, native controls and checked save-as."""
from __future__ import annotations

from copy import deepcopy
from enum import Enum
from typing import Any

from lxml import etree as X

from . import param_model as m
from . import param_refs as refs
from .cell_io import attrs, boolean, child, keys, named, number, put, text
from .cpt_changes import Conflict, WorkbookEdit, save, source
from .gates import run_js_gate
from .linkage_events import edit_actions
from .storage import unique
from .xml_engine import _extract_sql_params

PANEL='ReportParameterAttr'
DATA='TableDataMap'


def _edit(viewlet,output,dry,expected,action,change,allowed=(PANEL,)):
    def prepare(original,cfg,src,dst,warnings):
        candidate=deepcopy(original)
        details,deps=change(candidate,cfg)
        if details.get('reused_resets'):
            warnings.append('已复用现有清空事件，未为相同的上下级重复添加事件')
        changes=[{'action':action,**details}]
        return WorkbookEdit(candidate,frozenset(allowed),changes,tuple(deps)),dict(parameter_panel=True)
    return save(viewlet,output,dry,expected,'V001',prepare)


def fr_inspect_param_panel(viewlet: str, name: str | None=None, related_fvs: list[str] | None=None) -> dict:
    """读取参数面板及三层定义；传 name 返回引用路径，related_fvs 指定关联大屏，绝不遍历无关文件。"""
    cfg,src,raw,root,meta=source(viewlet)
    grid=m.layout(root)
    defs=refs.definitions(root)
    names=[name] if name is not None else sorted({d['name'] for d in defs if d['layer']!='widget'})
    links=[]
    if related_fvs and name is None:
        raise ValueError('检查关联大屏请指定参数名')
    for param in names:
        found=refs.edges(root,param) if name is None else refs.references(root,cfg,param,related_fvs)[0]
        links.extend(dict(parameter=param,**x) for x in found)
    mobile=[w.get('widgetName') for w in grid.findall('MobileWidgetList/Widget')] if grid is not None else []
    info=[m.describe(w) for w in m.widgets(grid) if name is None or m.wname(w)==name]
    for d in info:
        d['mobile']=d['name'] in mobile
    return dict(ok=True,**meta,widgets=info,mobile_order=mobile,definitions=defs,references=links,
                design=attrs(root,PANEL+'/ParameterUI/DesignAttr'),external_scope=related_fvs or [],
                unresolved=[x for x in links if x.get('ambiguous')],preview='not_verified')


class Omitted(str, Enum):
    """An omitted argument is distinct from explicit text/empty, including over stdio."""
    EMPTY = ''
    TEXT = 'text'
    __str__ = str.__str__


def upsert(viewlet,name,default,dataset,t,label,output,layers,dry,expected):
    # Legacy fr_upsert_param accepted mixed-case widget types with surrounding spaces.
    t=None if isinstance(t,Omitted) else t.strip().lower() if isinstance(t,str) else t
    keep=isinstance(default,Omitted)
    def modify(root,cfg):
        if t is not None and t not in m.TYPES:
            raise ValueError('不支持的控件类型 '+str(t))
        if t=='number' and isinstance(default,str) and default:
            value=float(default)
        else:
            value=default
        opts={} if label is None else {'label':label}
        sync=m.sync(root,name,value,t,layers,dataset,opts,preserve_default=keep)
        return sync,[]
    result=_edit(viewlet,output,dry,expected,'upsert',modify,(PANEL,DATA))
    if result['ok']:
        sync=dict(result['changed'][0])
        sync.pop('action')
        sync['hygiene']=result['validation']['hygiene']
        sync['param_consistency']=result['validation'].get('param_consistency')
        result.update(param_sync=sync,reminder='请在设计器中预览验证参数联动')
    return result


def fr_add_param_widget(viewlet: str, name: str, widget_type: str='text', options: dict[str,Any] | None=None,
                        output_viewlet: str | None=None, dry_run: bool=False,
                        expected_source_sha256: str | None=None) -> dict:
    """新增面板控件，不隐式改 SQL。复选默认值传列表；可用 options.return_format={is_array:false,delimiter:",",start:"",end:""}。"""
    def modify(root,cfg):
        opts={} if options is None else dict(options)
        keys(opts,m.BASIC-{'name','type'},'控件',empty=True)
        return m.describe(m.add(root,name,widget_type,opts)),[]
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'add_widget',modify)


def fr_edit_param_widget(viewlet: str, name: str, changes: dict[str,Any], output_viewlet: str | None=None,
                         dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """仅修改指定控件属性、默认值或空值策略；跨层修改用 fr_upsert_param。"""
    def modify(root,cfg):
        keys(changes,m.BASIC-{'name','type'},'控件变更')
        w=m.find(m.layout(root,True),name)
        m.apply_widget(root,w,changes)
        return m.describe(w),[]
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'edit_widget',modify)


def fr_delete_param_widget(viewlet: str, name: str, related_fvs: list[str] | None=None,
                           output_viewlet: str | None=None,dry_run: bool=False,
                           expected_source_sha256: str | None=None) -> dict:
    """只删除指定的无引用控件与版面登记。阻止 SQL、公式、图表、链接、事件或指定的 FVS 仍有引用。"""
    def modify(root,cfg):
        grid=m.layout(root,True)
        w=m.find(grid,name)
        links,deps=refs.references(root,cfg,name,related_fvs)
        if any(x['kind']!='layout' for x in links):
            raise Conflict('V001','参数仍被引用',references=links,preview={'delete_widget':name})
        if m.kind(w)=='other':
            raise ValueError('不删除未知控件、提交按钮或容器')
        if w.findall('Listener'):
            raise Conflict('V001','请先显式删除其事件',references=links,events=m.describe(w)['events'])
        grid.remove(w.getparent())
        m.set_mobile(grid,name,False)
        for item in grid.findall('WidgetNameTagMap/NameTag'):
            if item.get('name')==name:
                item.getparent().remove(item)
        return dict(name=name,references=links),deps
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'delete_widget',modify)


def fr_rename_param(viewlet: str,name: str,new_name: str,related_fvs: list[str] | None=None,
                    output_viewlet: str | None=None,dry_run: bool=False,
                    expected_source_sha256: str | None=None) -> dict:
    """预检后同步重命名三层、SQL、事件、公式、图表、链接；歧义或检测到跨 FVS 引用整批拒绝。"""
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'rename',
                 lambda r,c:refs.rename(r,c,name,new_name,related_fvs),(PANEL,DATA,'Report','ReportWebAttr'))


def fr_set_param_dictionary(viewlet: str,name: str,dictionary: dict[str,Any],
                            output_viewlet: str | None=None,dry_run: bool=False,
                            expected_source_sha256: str | None=None) -> dict:
    """参数字典：{dataset,key,value}、{items:[{key,value}]}、{formula}、树 {levels:[...]} 或 {clear:true}。"""
    return fr_edit_param_widget(viewlet,name,{'dictionary':dictionary},output_viewlet,dry_run,expected_source_sha256)


def _event(w,event,action,js):
    if event not in ('stopedit','afterinit','click','beforeedit','afteredit','change','focus','blur'):
        raise ValueError('事件类型不受支持')
    found=[x for x in w.findall('Listener') if x.get('event')==event]
    if action=='add':
        if found:
            raise ValueError('控件事件已存在，拒绝覆盖')
        node=X.SubElement(w,'Listener',event=event)
        script=X.SubElement(node,'JavaScript',{'class':'com.fr.js.JavaScriptImpl'})
        X.SubElement(script,'Parameters')
    else:
        node=unique(found,'事件')
        script=unique(node.findall('JavaScript'),'事件脚本')
        if script.get('class')!='com.fr.js.JavaScriptImpl':
            raise ValueError('非标准 JS 事件，拒绝改写')
        if action=='delete' and js is None:
            w.remove(node)
            return
        if action!='edit':
            raise ValueError('action 仅支持 add/edit/delete，删除请勿传 js')
    if not isinstance(js,str) or not js.strip() or len(js)>64000:
        raise ValueError('请提供非空且长度有效的事件代码')
    if '事件类型' not in '\n'.join(js.splitlines()[:8]):
        js='// 事件类型：'+event+' | 位置：'+m.wname(w)+'（cpt）\n'+js
    gate=run_js_gate(js)
    if not gate['passed']:
        raise Conflict('V001','JS 静态校验失败',gate=gate)
    put(script,'Content',js)


def fr_manage_param_events(viewlet: str,name: str,event: str,action: str,js: str | None=None,
                           output_viewlet: str | None=None,dry_run: bool=False,
                           expected_source_sha256: str | None=None) -> dict:
    """按事件类型 add/edit/delete，JS 需通过内置校验，不在服务器执行。"""
    def modify(root,cfg):
        _event(m.find(m.layout(root,True),name),named(event),action,js)
        return dict(widget=name,event=event,operation=action),[]
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'events',modify)


def fr_set_param_linkage(viewlet: str,levels: list[dict[str,Any]],output_viewlet: str | None=None,
                         dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """联动 2–16 层 [{name,dataset,key,value,default?,label?,widget_type?,return_format?}]。沿用原控件；新控件支持 combo、combo_checkbox、checkbox_group。每级 SQL 须引用上级。"""
    def modify(root,cfg):
        if not isinstance(levels,list) or not 2<=len(levels)<=16:
            raise ValueError('联动要求 2–16 个参数')
        names=[m.ident(a.get('name')) for a in levels if isinstance(a,dict)]
        if len(names)!=len(levels) or len(set(n.casefold() for n in names))!=len(levels):
            raise ValueError('联动层级需要唯一参数名')
        summary=[]
        for i,level in enumerate(levels):
            keys(level,{'name','dataset','key','value','default','label','allow_blank','widget_type','return_format'},'级联层')
            name=names[i]
            ds=named(level.get('dataset'))
            table=unique([t for t in root.findall('TableDataMap/TableData') if t.get('name')==ds],'字典数据集')
            sql=text(table,'Query')
            upstream=set(_extract_sql_params(sql))
            if i and names[i-1] not in upstream:
                raise Conflict('V001','下级字典 SQL 未引用直接上级参数',dataset=ds,required=names[i-1])
            if upstream.intersection(names[i:]):
                raise ValueError('字典对本级或下级有循环引用')
            grid=m.layout(root)
            existing=[w for w in m.widgets(grid) if m.wname(w)==name]
            control=unique(existing,'参数控件') if existing else None
            widget_type=level.get('widget_type',m.kind(control) if existing else 'combo')
            if widget_type not in ('combo','combo_checkbox','checkbox_group'):
                raise ValueError('联动支持普通下拉框、下拉复选框和复选按钮组')
            if existing and m.kind(control)!=widget_type:
                raise ValueError('联动不隐式换型，请先用 fr_upsert_param 显式换型')
            options={k:level[k] for k in ('label','allow_blank','return_format') if k in level}
            options['dictionary']={k:named(level.get(k)) for k in ('dataset','key','value')}
            if existing:
                # A complex CAST/IF query need not have a statically inferable schema.
                # Keep exactly the already bound native dictionary; never exempt a rebind.
                dictionaries=control.findall('Dictionary')
                info=m.describe_dictionary(control)
                cols=m._schema(root,ds)
                if (len(dictionaries)==1 and info['class']=='com.fr.data.impl.TableDataDictionary'
                        and info['dataset']==ds and info['fields']==dict(kiName=level['key'],viName=level['value'])
                        and (cols is None or {level['key'],level['value']}<=set(cols))):
                    options.pop('dictionary')
            wire=None
            if widget_type in m.ARRAY:
                wire=(m.ReturnFormat.read(control) if existing else
                      m.ReturnFormat.requested(level['return_format']) if 'return_format' in level else m.ReturnFormat())
            default=level.get('default')
            if 'default' not in level:
                values=[m.get_default(n.getparent(),widget_type,return_format=wire) for n in m.declared(root,name)]
                if existing:
                    values.append(m.describe(control)['default'])
                if values and any(v!=values[0] for v in values):
                    raise Conflict('V001','三层默认值不一致，需明确指定 default',parameter=name)
                default=values[0] if values else None
            summary.append(m.sync(root,name,default,widget_type,opts=options,
                                  preserve_default='default' not in level and bool(existing),linkage=True))
        reused = []
        for i,name in enumerate(names[:-1]):
            w=m.find(m.layout(root),name)
            clears, commits = edit_actions(w)
            targets = names[i+1:]
            if any(clears[n] > 1 for n in targets) or len(commits) > 1:
                raise Conflict('V001','已有重复清空或提交事件，请先核对参数事件',parameter=name)
            reused.extend(dict(parent=name,child=n) for n in targets if clears[n])
            missing = [n for n in targets if not clears[n]]
            if not missing:
                continue
            if commits:
                raise Conflict('V001','上级已有自动提交事件，需先在提交前清空下级，避免提交旧值',parameter=name,children=missing)
            js='// 事件类型：stopedit | 位置：'+name+'（cpt）\n'+'\n'.join(
                'var level%d = _g().getParameterContainer().getWidgetByName("%s");\n'
                'if (level%d) { level%d.setValue(""); }'%(j,n,j,j) for j,n in enumerate(missing))
            _event(w,'stopedit','add',js)
        return dict(levels=summary,order=names,reused_resets=reused),[]
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'linkage',modify,(PANEL,DATA))


def _reorder(parent,records,order):
    if not isinstance(order,list) or len(order)!=len(records) or len(set(order))!=len(order) or set(order)!=set(records):
        raise ValueError('顺序需逐一列出所有控件，不得缺漏或重复')
    positions=sorted(parent.index(r) for r in records.values())
    for node in records.values():
        parent.remove(node)
    for i,k in zip(positions,order):
        parent.insert(i,records[k])


def fr_set_param_layout(viewlet: str,layout: dict[str,Any],output_viewlet: str | None=None,
                        dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """布局 {width,height,visible,delay,widgets:[{name,bounds,visible,enabled,mobile}],order,mobile_order}，尺寸为像素。"""
    def modify(root,cfg):
        keys(layout,{'width','height','visible','delay','widgets','order','mobile_order'})
        grid=m.layout(root,True)
        ui=grid.getparent()
        for dim in ('width','height'):
            if dim in layout:
                val=str(number(layout[dim],1,100000,integer=True))
                child(ui,'DesignAttr').set(dim,val)
                if dim=='width':
                    child(grid,'Design_Width').set('design_width',val)
        if 'visible' in layout:
            v=boolean(layout['visible'])
            child(grid,'Display').set('display',v)
            child(ui.getparent(),'Attributes').set('showWindow',v)
        if 'delay' in layout:
            child(ui.getparent(),'Attributes').set('delayPlaying',boolean(layout['delay']))
        seen=set()
        if not isinstance(layout.get('widgets',[]),list):
            raise ValueError('widgets 必须是数组')
        for spec in layout.get('widgets',[]):
            keys(spec,{'name','bounds','visible','enabled','mobile'})
            name=named(spec.get('name'))
            if name in seen:
                raise ValueError('同一控件不能重复配置')
            seen.add(name)
            m.apply_widget(root,m.find(grid,name),spec)
        all_widgets=m.widgets(grid)
        records={m.wname(w):w.getparent() for w in all_widgets}
        if 'order' in layout:
            if len(records)!=len(all_widgets):
                raise ValueError('同名控件无法排序')
            _reorder(grid,records,layout['order'])
        if 'mobile_order' in layout:
            mobile=child(grid,'MobileWidgetList')
            fields={n.get('widgetName'):n for n in mobile.findall('Widget')}
            if len(fields)!=len(mobile.findall('Widget')) or not set(fields)<=set(records):
                raise ValueError('移动面板名单有未知或重复项')
            _reorder(mobile,fields,layout['mobile_order'])
        return dict(layout=layout),[]
    return _edit(viewlet,output_viewlet,dry_run,expected_source_sha256,'layout',modify)


TOOLS=(fr_inspect_param_panel,fr_add_param_widget,fr_edit_param_widget,fr_delete_param_widget,fr_rename_param,
       fr_set_param_dictionary,fr_set_param_linkage,fr_set_param_layout,fr_manage_param_events)
