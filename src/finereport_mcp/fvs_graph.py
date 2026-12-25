"""Duchamp page/widget relationships and private ZIP resources. Never extract archive paths."""
from __future__ import annotations

from copy import deepcopy
from pathlib import PurePosixPath
import re
from uuid import uuid4

from . import charts
from .cell_io import named
from .cpt_changes import Conflict
from .fvs import _select
from .storage import parse_xml

PRIVATE=('.chart','.ec','.cpt')
IMAGES=('.png','.jpg','.jpeg','.webp','.gif')
WIDGET_KEYS={'widgets','widgetId','widgetIds','targetWidgetId','targetWidgetIds','notRelationWidgetIds',
             'sourceWidgetId','linkWidgetIds','linkedWidgets','widget','targetWidget'}
PAGE_KEYS={'pageId','storyId','targetPageId','targetStoryId','targetPage','targetStory'}
ID_KEYS={'id','$modelId','configFile','parent','children','resourceId','coverId','targetId','target','sourceId'}
EVENT_KEYS={'triggers','widgetEvents','events','actions','interactions','interactive','linkages','event'}


def uid():
    return str(uuid4())


def leaves(value,path=()):
    if isinstance(value,dict):
        for k,v in value.items():
            yield from leaves(v,path+(k,))
    elif isinstance(value,list):
        for i,v in enumerate(value):
            yield from leaves(v,path+(i,))
    elif isinstance(value,str):
        yield path,value


def fail(message,**kwargs):
    raise Conflict('F002',message,**kwargs)


def _put(index,kind,obj):
    id=obj.get('id')
    if not isinstance(id,str) or not id.strip() or id in index:
        raise Conflict('F001',kind+' ID 缺失或重复',duplicate_id=id)
    index[id]=obj


def _valid_path(path):
    return (path and not path.startswith('/') and ':' not in path and '\\' not in path and
            all(seg not in ('','.','..') and not seg.endswith((' ','.')) for seg in path.split('/')))


def resource_file(entry):
    raw=entry.get('name')
    if not isinstance(raw,str):
        fail('资源缺少路径')
    path=raw.removeprefix('/')
    if not _valid_path(path):
        fail('资源路径不合法')
    return path


def available(board):
    return (board.names | set(board.changed))-board.removed


def page(board,ref):
    stories=board.store['stories']
    return _select(stories,named(ref),'页面') if ref is not None else stories[0]


def widget(p,ref):
    return _select(p['widgets'],named(ref),'组件')


def _semantic(path):
    return next((x for x in reversed(path) if isinstance(x,str)),'')


def referenced(value,keys):
    for path,v in leaves(value):
        if v in keys:
            yield path,v
        elif len(v)>36:
            for found in re.findall(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',v):
                if found in keys:
                    yield path,found


class Index:
    """Index both legacy widget-ID files and resource maps. Public image assets can be shared."""
    def __init__(self,b,*,diagnose_events=False):
        self.diagnose_events=diagnose_events
        self.broken_events=[]
        self.board=b
        self.widgets={}
        self.pages={}
        self.owner={}
        self.configs={}
        self.assets=b.store.get('resources',{})
        self.files=available(b)
        self.events=[]
        self.chart_refs={}
        self.resource_refs={}
        if not isinstance(self.assets,dict):
            fail('资源表损坏')
        seen=set()
        for filename in self.files:
            clean=filename.rstrip('/') if not filename.startswith('/geo/') else filename[1:].rstrip('/')
            if not _valid_path(clean) or clean.casefold() in seen:
                fail('ZIP 路径冲突或无法规范化',entry=filename)
            seen.add(clean.casefold())
        for id,item in self.assets.items():
            if item.get('id',id)!=id or not id:
                raise Conflict('F001','资源 ID 与索引不一致')
            key=resource_file(item)
            if key not in self.files:
                fail('资源在 ZIP 中不存在',resource=id,entry=key)
        b.pages=b.store['stories']+b.store.get('backgroundStories',[])
        for p in b.pages:
            _put(self.pages,'页面',p)
            for w in p['widgets']:
                _put(self.widgets,'组件',w)
                self.owner[w['id']]=p['id']
        if self.pages.keys() & self.widgets.keys():
            raise Conflict('F001','组件与页面共用了 ID')
        for p in b.pages:
            self._walk({k:v for k,v in p.items() if k!='widgets'},p['id'])
        for w in self.widgets.values():
            self._widget(w)
        for owner,filename in self.configs.items():
            if filename.endswith('.ec'):
                self._ec_references(owner,filename)
        self._walk({k:v for k,v in b.store.items() if k not in ('stories','backgroundStories','resources')},'store')

    def _ec_references(self,owner,filename):
        # Inspect structured IDs, and treat references inside executable text as opaque.
        doc=parse_xml(self.board.read(filename))
        for node in doc.iter():
            for key,value in [*node.attrib.items(),(node.tag,(node.text or '').strip())]:
                if not value:
                    continue
                if key in WIDGET_KEYS|PAGE_KEYS|{'TargetId','WidgetId','PageId','targetId'}:
                    if not self._target(key,value):
                        if self.diagnose_events:
                            self.broken_events.append(dict(owner=owner,path=(filename,key),target=value))
                            continue
                        fail('表格事件目标不存在或类型不符',owner=owner,entry=filename)
                    self.events.append(dict(owner=owner,target=value,path=(filename,key)))
                elif key in ('Content','JavaScript','script','code'):
                    for _,target in referenced(value,self.widgets.keys()|self.pages.keys()):
                        self.events.append(dict(owner=owner,target=target,path=(filename,key),opaque=True))

    def _target(self,field,value):
        if field in WIDGET_KEYS or field in ('checked','halfChecked','WidgetId'):
            return value in self.widgets
        if field in PAGE_KEYS or field in ('type','PageId'):
            return value in self.pages
        return value in self.widgets or value in self.pages

    def source_fields(self,source):
        """Resolve actual projected fields, not the entire data set, for field-mapped actions."""
        from .data_columns import _schema
        from .fvs_tables import describe
        fields=set()
        for binding in self.chart_refs.get(source["id"],[]):
            columns=_schema(self.board.root,binding["dataset"])
            if columns:
                projected={binding.get("category"),binding.get("series"),*binding.get("values",[])}
                fields.update(projected.intersection(columns))
        if source.get("type") in ("d-workbook","d-workbook-x"):
            for col in describe(self,source).get("bindings",[]):
                if col["field"] in (_schema(self.board.root,col["dataset"]) or ()):
                    fields.add(col["field"])
        return fields

    def chart_roles(self,owner):
        """Native VanChart click payload keys, mapped back to the bound field names."""
        refs=self.chart_refs.get(owner,[])
        w=self.widgets.get(owner,{})
        if len(refs)!=1 or w.get('type') not in ('d-chart-BAR','d-chart-COLUMN','d-chart-LINE','d-chart-PIE','d-chart-AREA','d-chart-RADAR'):
            return {}
        ref=refs[0]
        return {k.upper():ref[k] for k in ('category','series') if ref.get(k) not in (None,'','无')}

    def check_link_fields(self,owner=None,previous=None):
        """Revalidate field-based widget links after a projection change, including older edit APIs."""
        widgets=self.widgets.values() if owner is None else (self.widgets[owner],)
        for w in widgets:
            if w["id"] not in self.chart_refs and w.get("type") not in ("d-workbook","d-workbook-x"):
                continue
            groups=w.get("widgetEvents") or []
            items=list(w.get("actions") or [])
            for event in [*(w.get("events") or []),*(e for g in groups for e in g.get("events",[]))]:
                items.extend(event.get("actions") or [])
            mapped={p["value"] for a in items if isinstance(a,dict) and a.get("type")=="widgetLink"
                    for p in (a.get("body",a).get("parameters") or [])
                    if isinstance(p,dict) and p.get("type")=="field" and isinstance(p.get("value"),str)}
            roles=self.chart_roles(w['id'])
            if previous and any(previous.chart_roles(w['id']).get(k)!=roles.get(k) for k in mapped):
                fail('重绑会改变既有联动分类或系列，请先核对联动',owner=w['id'])
            if mapped and not {roles.get(k,k) for k in mapped}<=self.source_fields(w):
                fail('联动需要的源字段已失效或无法证明',owner=w["id"])

    def _walk(self,obj,owner):
        for path,v in leaves(obj):
            field=_semantic(path)
            # Both ["widget-id"] and [{"id":"widget-id"}] occur in event actions.
            if field=='id' and _semantic(path[:-1]) in WIDGET_KEYS|PAGE_KEYS:
                field=_semantic(path[:-1])
            endpoint=field in WIDGET_KEYS|PAGE_KEYS and any(k in EVENT_KEYS for k in path)
            if field in ('targetWidgetId','widgetId','targetPageId','storyId','pageId','targetId'):
                endpoint=True
            if field in ('target','sourceId') and any(k in EVENT_KEYS for k in path) and (v in self.widgets or v in self.pages):
                endpoint=True
            if 'visibleConfigData' in path and field in ('checked','halfChecked','type'):
                endpoint=True
            if endpoint and v:
                if not self._target(field,v):
                    if self.diagnose_events:
                        self.broken_events.append(dict(owner=owner,path=path,target=v))
                        continue
                    fail('事件目标不存在',owner=owner,path=path,target=v)
                self.events.append(dict(owner=owner,path=path,target=v))
            if field.lower() in ('code','script','javascript','js','scriptcontent'):
                for target in re.findall(r'''["']([^"']+)["']''',v):
                    if target in self.widgets or target in self.pages:
                        self.events.append(dict(owner=owner,path=path,target=target,opaque=True))
            if v in self.assets:
                self.resource_refs.setdefault(v,[]).append(dict(owner=owner,path=path))

    def _widget(self,w):
        id=w['id']
        parent=w.get('parent')
        children=w.get('children') or []
        if not isinstance(children,list) or len(set(children))!=len(children):
            fail('子组件不唯一',widget=id)
        if parent and (parent not in self.widgets or id not in self.widgets[parent].get('children',[])):
            fail('父组件缺失或关系不对称',widget=id)
        for cid in children:
            if self.owner.get(cid)!=self.owner[id] or self.widgets[cid].get('parent')!=id:
                fail('子组件跨页或关系不对称',widget=id)
        trace={id}
        while parent:
            if parent in trace or parent not in self.widgets:
                fail('组件存在环或父节点缺失',widget=id)
            trace.add(parent)
            parent=self.widgets[parent].get('parent')
        self._walk(w,id)
        props=w.get('props') or {}
        rid=props.get('configFile')
        kind=w.get('type','')
        expected=('.chart',) if w.get('widgetType')=='chart' else ('.ec','.cpt') if kind in ('d-workbook','d-workbook-x') else ()
        if rid:
            key=resource_file(self.assets[rid]) if rid in self.assets else next(
                (rid+ext for ext in expected if rid+ext in self.files),None)
            if key is None or expected and not key.endswith(expected):
                fail('组件配置不存在或类型错误',widget=id,resource=rid)
            self.configs[id]=key
        elif expected:
            matches=[id+ext for ext in expected if id+ext in self.files]
            if matches:
                self.configs[id]=matches[0]
            elif expected==('.chart',) and props.get('stringChartCollection')=='':
                self.board.warnings.append('原模板保留未配置的空图表 '+id)
            elif not props.get('stringChartCollection') and not props.get('workbookName'):
                fail('组件缺少内置配置',widget=id)
        if w.get('widgetType')=='chart' and (id in self.configs or props.get('stringChartCollection')):
            doc=parse_xml(self.board.read(self.configs[id])) if id in self.configs else parse_xml(props['stringChartCollection'])
            self.chart_refs[id]=charts.bindings(doc)
        asset=props.get('asset') or {}
        if isinstance(asset,dict) and asset.get('type')=='custom':
            value=asset.get('value')
            if isinstance(value,dict):
                src=value.get('imageSource','').removeprefix('/')
                if src not in self.files:
                    fail('图片组件引用不存在的文件',widget=id)
            elif not isinstance(value,str) or value not in self.assets:
                fail('图片组件引用不存在的自定义资源',widget=id)

    def details(self):
        return dict(pages=len(self.pages),widgets=len(self.widgets),resources=len(self.assets),
                    charts=len(self.chart_refs),configs=len(self.configs),event_references=len(self.events))

    def impact(self,ids):
        ids=set(ids)
        incoming=[e for e in self.events if e['target'] in ids and e['owner'] not in ids]
        resource_ids=[k for k,l in self.resource_refs.items() if any(h['owner'] in ids for h in l)]
        return dict(pages=sorted({self.owner.get(i,i) for i in ids}),
            parents=[self.widgets[i].get('parent') for i in ids if i in self.widgets and self.widgets[i].get('parent')],
            incoming=incoming,events=[e for e in self.events if e['owner'] in ids],
            resources=resource_ids,entries=[self.configs[i] for i in ids if i in self.configs],
            charts={i:self.chart_refs[i] for i in ids if i in self.chart_refs})

    def tree(self,id):
        result=[]
        todo=[id]
        while todo:
            k=todo.pop()
            result.append(k)
            todo.extend(reversed(self.widgets[k].get('children') or []))
        return result


def disambiguate(collection,name):
    if any(p.get('name')==named(name) or p.get('id')==name for p in collection):
        raise Conflict('F001','名称与现有对象冲突',name=name)
    return name


def rewrite(value,mapping,path=()):
    if isinstance(value,list):
        return [rewrite(v,mapping,path+(i,)) for i,v in enumerate(value)]
    if isinstance(value,dict):
        return {mapping.get(k,k):rewrite(v,mapping,path+(k,)) for k,v in value.items()}
    if isinstance(value,str):
        field=_semantic(path)
        if path[-2:]==('props','values'):  # 0.0.2 title, possibly literal UUID text
            return value
        if field in ('name','text','label','title','insert') or field=='value' and 'asset' not in path and not any(k in EVENT_KEYS for k in path):
            return value
        if value in mapping and (field in ID_KEYS|WIDGET_KEYS|PAGE_KEYS or 'asset' in path or
                any(k in EVENT_KEYS for k in path) or len(value)>=32):
            return mapping[value]
        if len(value)>36 and field not in ('name','text','value','label','title','insert'):
            def replace(m):
                if m[0] in mapping and field.lower() in ('code','script','javascript','js','scriptcontent'):
                    fail('脚本内部引用不能安全改写',path=path)
                return mapping.get(m[0],m[0])
            return re.sub(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',replace,value)
    return value


def _owned_ids(value,mapping,external,path=()):
    if isinstance(value,dict):
        for idkey in ('id','$modelId'):
            if value.get(idkey) and value[idkey] not in external and (idkey=='$modelId' or any(k in EVENT_KEYS for k in path)):
                mapping.setdefault(value[idkey],uid())
        for key,sub in value.items():
            _owned_ids(sub,mapping,external,path+(key,))
    if isinstance(value,list):
        for sub in value:
            _owned_ids(sub,mapping,external,path)


def _copy_computes(b,mapping):
    links=b.store.get('consanguinity',{}).get('widgetComputesMap',{})
    for key,data in list(links.items()):
        if key in mapping:
            links[mapping[key]]=rewrite(deepcopy(data),mapping)
    computes=b.store.get('computes',{})
    if isinstance(computes,dict):
        for key,config in list(computes.items()):
            prefix,sep,suffix=key.partition('.')
            if prefix in mapping:
                computes[mapping[prefix]+sep+suffix]=rewrite(deepcopy(config),mapping)


def clone(b,index,source,*,story=False):
    """Generate fresh page, widget, model, action and private asset IDs before rewriting any edge."""
    doc=deepcopy(source)
    controls=doc['widgets'] if story else doc
    mapping={w['id']:uid() for w in controls}
    if story:
        mapping[doc['id']]=uid()
    for edge in index.events:
        if edge.get('opaque') and edge['owner'] in mapping and edge['target'] in mapping:
            fail('脚本引用不能随组件自动改写',references=[edge])
    _owned_ids(doc,mapping,index.widgets.keys()|index.pages.keys()|index.assets.keys())
    owners=set(w['id'] for w in controls)
    needed=set()
    for w in controls:
        old=w['id']
        for ext in PRIVATE+IMAGES:
            if old+ext in index.files:
                needed.add(old+ext)
        if old in index.configs:
            needed.add(index.configs[old])
        rid=(w.get('props') or {}).get('configFile')
        if rid and rid not in index.assets:
            mapping.setdefault(rid,uid())
    assets=b.store.get('resources',{})
    private={rid for rid,entry in assets.items() if resource_file(entry) in needed}
    for path,rid in referenced(doc,index.assets):
        item=index.assets[rid]
        if item.get('payload',{}).get('isPrivate') or resource_file(item).endswith(PRIVATE):
            private.add(rid)
    for rid in private:
        mapping.setdefault(rid,uid())
        needed.add(resource_file(assets[rid]))
    files={}
    for filename in sorted(needed):
        stem=PurePosixPath(filename).stem
        suffix=PurePosixPath(filename).suffix
        new=mapping.get(stem,uid())+suffix
        if new in available(b) or new in files.values():
            raise Conflict('F001','复制后的资源文件冲突')
        files[filename]=new
        mapping[filename]=new
        mapping['/'+filename]='/'+new
    for rid in sorted(private):
        item=deepcopy(assets[rid])
        key=resource_file(item)
        item=rewrite(item,mapping)
        item['id']=mapping[rid]
        item['name']=('/' if assets[rid]['name'].startswith('/') else '')+files[key]
        assets[item['id']]=item
    for old,new in files.items():
        blob=b.read(old)
        if old.endswith(PRIVATE):
            obj=parse_xml(blob)
            # XML payloads are kept byte-identical unless a structured event target is present.
            touched=False
            for node in obj.iter():
                for k,v in node.attrib.items():
                    if v in mapping and k in ID_KEYS|WIDGET_KEYS|PAGE_KEYS:
                        node.set(k,mapping[v])
                        touched=True
                if node.text and node.text.strip() in mapping and node.tag in ('WidgetId','PageId','TargetId'):
                    node.text=mapping[node.text.strip()]
                    touched=True
            if touched:
                from .storage import dump_xml
                blob=dump_xml(obj)
        b.changed[new]=blob
    _copy_computes(b,mapping)
    return rewrite(doc,mapping),dict(ids={k:mapping[k] for k in sorted(owners)},resources=files)


def cleanup(b,index,ids):
    """Remove only proven-private resources with no remaining owners; keep shared and opaque files."""
    store=b.store
    resources=store.get('resources',{})
    ids=set(ids)
    for key in ('computes',):
        region=store.get(key,{})
        if isinstance(region,dict):
            for k in list(region):
                if k.partition('.')[0] in ids:
                    region.pop(k)
    links=store.get('consanguinity',{}).get('widgetComputesMap',{})
    for id in ids:
        links.pop(id,None)
    candidates={index.configs[id] for id in ids if id in index.configs}
    keep={key for id,key in index.configs.items() if id not in ids}
    for rid,entry in list(resources.items()):
        key=resource_file(entry)
        if key not in candidates or key in keep:
            continue
        hits=[r for r in index.resource_refs.get(rid,[]) if r['owner'] not in ids]
        if hits:
            keep.add(key)
            continue
        resources.pop(rid)
    for key in candidates-keep:
        if not any(resource_file(x)==key for x in resources.values()):
            b.removed.add(key)
