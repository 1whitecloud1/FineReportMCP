"""Name-aware parameter graph. Ambiguous scripts and cross-file edges never get a global replace."""
from __future__ import annotations

from hashlib import sha256
import re
from zipfile import BadZipFile

from .cell_io import named
from .config import resolve_viewlet_path
from .cpt_changes import Conflict
from .fvs import Board
from .param_model import declared, ident, layout, widgets, wname
from .storage import parse_xml


def definitions(root):
    result=[]
    for location,path in (
        ('dataset','TableDataMap/TableData/Parameters/Parameter/Attributes'),
        ('template','ReportParameterAttr/Parameter/Attributes'),
        ('panel','ReportParameterAttr/ParameterUI/Parameters/Parameter/Attributes'),
        ('widget','ReportParameterAttr/ParameterUI/Layout/Widget/InnerWidget/WidgetName')):
        for node in root.findall(path):
            rec=dict(name=node.get('name'),layer=location,path=root.getroottree().getpath(node))
            if location=='dataset':
                rec['dataset']=node.getparent().getparent().getparent().get('name')
            if rec['name']:
                result.append(rec)
    return result


def _sql(value,name,new):
    token=re.compile(r'(?<![\w.])'+re.escape(name)+r'(?![\w.(])')
    def sub(m):
        # SQL strings *inside* the expression are literals, not parameter identifiers.
        pieces=re.split(r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''',m[1])
        for i in range(0,len(pieces),2):
            pieces[i]=token.sub(new,pieces[i])
        return '$'+'{'+''.join(pieces)+'}'
    return re.sub(r'\$\{([^{}]+)\}',sub,value)


def _kind(node):
    labels=[str(n.tag).lower()+' '+n.get('class','').lower() for n in [node,*node.iterancestors()]]
    if node.tag=='Query':
        return 'sql'
    if any('hyperlink' in x or x.startswith(('link ','url ')) for x in labels):
        return 'link'
    if any('chart' in x or x.startswith('cc ') for x in labels):
        return 'chart'
    if any('javascript' in x or 'listener' in x for x in labels):
        return 'event'
    return 'formula'


def edges(root,name,new=None,*,rewrite=False):
    """Only declared name slots, explicit $ references, and known widget lookup calls."""
    target=new or '__fr_param_preview_'+name
    token=re.compile(r'(?<!\$)\$'+re.escape(name)+r'(?!\w)')
    call=re.compile(r'''((?:getWidgetByName|getParameterByName|getParameter|getWidget)\s*\(\s*['"])'''+re.escape(name)+r'''(['"]\s*\))''')
    refs=[]
    known=set(declared(root,name))
    own={w.find('WidgetName') for w in widgets(layout(root)) if wname(w)==name}
    known.update(own)
    for node in root.iter():
        if not isinstance(node.tag,str) or node in known:
            continue
        for prop,value in [(None,node.text),*node.attrib.items()]:
            if not value or name not in value:
                continue
            category=_kind(node)
            ambiguous=False
            if value==name and ((prop=='widgetName' and node.tag=='Widget') or
                                (prop=='name' and node.tag=='NameTag')):
                if not any(n.tag=='ParameterUI' for n in node.iterancestors()):
                    continue
                category,changed='layout',target
            elif value==name and (prop in ('parameter','parameterName','paramName','widgetName','param') or
                                  (prop is None and node.tag in ('ParameterName','ParamName','WidgetName'))):
                changed=target
            else:
                changed=_sql(value,name,target)
                if category!='sql':
                    if category=='event':
                        changed=call.sub(lambda m:m[1]+target+m[2],changed)
                        # An otherwise recognized call can coexist with an ambiguous JS literal.
                        unhandled=call.sub('',value)
                        if re.search(r'''["']'''+re.escape(name)+r'''["']''',unhandled):
                            ambiguous=True
                    if category=='link' and prop in ('url','href'):
                        changed=re.sub(r'([?&])'+re.escape(name)+r'(?==)',lambda m:m[1]+target,changed)
                    if node.tag not in ('O','Text') or value.strip().startswith('='):
                        chunks=re.split(r'("(?:[^"]|"")*")',changed) if category=='formula' else [changed]
                        for i in range(0,len(chunks),2):
                            chunks[i]=token.sub('$'+target,chunks[i])
                        changed=''.join(chunks)
                elif name in value and re.search(r'\$\{[^}]*\b'+re.escape(name)+r'\b',value) and changed==value:
                    ambiguous=True
                if changed==value and not ambiguous:
                    continue
            refs.append(dict(kind=category,path=root.getroottree().getpath(node),
                             field=prop or '#text',ambiguous=ambiguous))
            if rewrite and not ambiguous:
                if prop is None:
                    from lxml.etree import CDATA
                    node.text=CDATA(changed)
                else:
                    node.set(prop,changed)
    return refs


def external(cfg,names,name):
    if names is None:
        return [],[]
    if not isinstance(names,list) or len(names)>64:
        raise ValueError('related_fvs 需为至多 64 个母版名称')
    refs,dependencies=[],[]
    for rel in names:
        path=resolve_viewlet_path(named(rel),cfg,must_exist=True)
        if path.suffix.lower()!='.fvs':
            raise ValueError('只可指定相关 FVS')
        raw=path.read_bytes()
        dependencies.append((rel,path,sha256(raw).hexdigest()))
        try:
            board=Board(raw)
            board.validate()
            def scan(x,path):
                if isinstance(x,dict):
                    for k,v in x.items():
                        scan(v,path+'/'+k)
                elif isinstance(x,list):
                    for i,v in enumerate(x):
                        scan(v,path+'/'+str(i))
                elif isinstance(x,str) and (x==name or re.search(r'\$(?:\{\s*)?'+re.escape(name)+r'(?!\w)',x)):
                    refs.append(dict(kind='fvs',viewlet=rel,path=path))
            scan(board.store,'store')
            for member in ['editor.tpl',*sorted(k for k in board.names if k.endswith(('.chart','.ec','.cpt')))]:
                root=parse_xml(board.read(member))
                if member=='editor.tpl':
                    root.find('DuchampTemplateAttr').attrib.pop('store',None)
                for ref in edges(root,name)+[d for d in definitions(root) if d['name']==name]:
                    refs.append(dict(kind='fvs',viewlet=rel,path=member+'#'+ref['path']))
        except (BadZipFile,KeyError) as exc:
            raise ValueError('关联 FVS 无法安全检查') from exc
    return refs,dependencies


def references(root,cfg,name,related_fvs=None):
    ext,deps=external(cfg,related_fvs,name)
    return edges(root,ident(name))+ext, deps


def rename(root,cfg,name,new,related_fvs):
    ident(new)
    defs=definitions(root)
    matches=[r for r in defs if r['name']==name]
    refs,deps=references(root,cfg,name,related_fvs)
    preview=dict(before=name,after=new,definitions=matches,references=refs)
    if not matches or any(d['name'].casefold()==new.casefold() for d in defs):
        raise Conflict('V001','参数不存在、新名称已占用或大小写冲突',**preview)
    if any(ref['kind']=='fvs' or ref.get('ambiguous') for ref in refs):
        raise Conflict('V001','存在未确认事件或跨 FVS 引用，禁止只改一侧',**preview)
    if any(sum(1 for d in matches if (d['layer'],d.get('dataset'))==(m['layer'],m.get('dataset')))>1 for m in matches):
        raise Conflict('V001','同层出现重复参数',**preview)
    # Collect first, then mutate: a failure cannot publish a partly renamed graph.
    edges(root,name,new,rewrite=True)
    for node in declared(root,name):
        node.set('name',new)
    for w in widgets(layout(root)):
        if wname(w)==name:
            w.find('WidgetName').set('name',new)
        elif wname(w)=='L_'+name and w.get('class','').endswith('.Label'):
            if any(d['name']=='L_'+new for d in defs):
                raise Conflict('V001','关联标签重名',**preview)
            w.find('WidgetName').set('name','L_'+new)
    if edges(root,name):
        raise Conflict('V001','旧引用残留',**preview)
    return preview,deps
