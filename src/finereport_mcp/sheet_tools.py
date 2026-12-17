"""Sheet, row, column, range, subreport and aggregate block APIs. No direct XML input."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any

from lxml import etree as X

from . import sheet_model as m
from . import report_links
from . import sheet_refs as a1
from .cell_io import attrs,child,coord_of,grid_cell,keys,named,number,put,text
from .config import resolve_viewlet_path,to_viewlet_relpath
from .cpt_changes import Conflict,WorkbookEdit,save,source
from .storage import parse_xml,unique


def _apply(viewlet,out,dry,expected,fn,*,refs=False):
    def prepare(original,cfg,src,dst,warnings):
        candidate=deepcopy(original)
        m.check_ids(candidate)
        dependencies=[]
        details=fn(candidate,cfg,src,dst,dependencies)
        m.check_ids(candidate)
        allowed={'Report'}
        if refs:
            allowed.update(('ReportParameterAttr','ReportWebAttr'))
        return WorkbookEdit(candidate,frozenset(allowed),[details],tuple(dependencies)),dict(
            sheet_count=len(candidate.findall('Report')),unique_ids=True)
    return save(viewlet,out,dry,expected,'V001',prepare)


def _inspect_only(*args):
    if any(a is not None for a in args):
        raise ValueError('只读检查不接收写入字段')


def fr_manage_sheets(viewlet: str,action: str='inspect',sheet: str | None=None,name: str | None=None,
                     order: list[str] | None=None,output_viewlet: str | None=None,dry_run: bool=False,
                     expected_source_sha256: str | None=None) -> dict:
    """inspect 读取名称、ID、顺序、引用、子报表和分块。写入 add/copy/rename/delete/reorder(完整名称列表)。"""
    if action=='inspect':
        _inspect_only(name,order,output_viewlet)
        _,_,_,root,meta=source(viewlet)
        info=m.inspect(root)
        if sheet is not None:
            selected=m.get_sheet(root,sheet,ordinary=False)
            info['sheets']=[s for s in info['sheets'] if s['id']==m.identifier(selected)]
        return dict(ok=True,**meta,**info,preview='not_verified')
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,
                  lambda r,*_:m.manage(r,action,sheet,name,order),refs=True)


def _shift(viewlet,sheet,start,count,axis,insert,out,dry,expected):
    return _apply(viewlet,out,dry,expected,lambda root,*_:m.resize(root,sheet,axis,start,count,insert),refs=True)


def fr_insert_rows(viewlet: str,start: int,count: int=1,sheet: str | None=None,
                      output_viewlet: str | None=None,dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """插入行。start 从 1 开始；校验并调整公式、父格、合并区域、排序、条件、链接和图表引用。"""
    return _shift(viewlet,sheet,start,count,1,True,output_viewlet,dry_run,expected_source_sha256)


def fr_insert_columns(viewlet: str,start: int,count: int=1,sheet: str | None=None,
                      output_viewlet: str | None=None,dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """插入列。start 从 1 开始；校验并调整公式、父格、合并区域、排序、条件、链接和图表引用。"""
    return _shift(viewlet,sheet,start,count,0,True,output_viewlet,dry_run,expected_source_sha256)


def fr_delete_rows(viewlet: str,start: int,count: int=1,sheet: str | None=None,
                      output_viewlet: str | None=None,dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """删除行。start 从 1 开始；校验并调整公式、父格、合并区域、排序、条件、链接和图表引用。"""
    return _shift(viewlet,sheet,start,count,1,False,output_viewlet,dry_run,expected_source_sha256)


def fr_delete_columns(viewlet: str,start: int,count: int=1,sheet: str | None=None,
                      output_viewlet: str | None=None,dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """删除列。start 从 1 开始；校验并调整公式、父格、合并区域、排序、条件、链接和图表引用。"""
    return _shift(viewlet,sheet,start,count,0,False,output_viewlet,dry_run,expected_source_sha256)


def _related(cfg,rel,deps):
    p=resolve_viewlet_path(named(rel),cfg,must_exist=True)
    if p.suffix.lower()!='.cpt':
        raise ValueError('关联模板必须是 CPT')
    raw=p.read_bytes()
    deps.append((rel,p,sha256(raw).hexdigest()))
    root=parse_xml(raw)
    if root.tag!='WorkBook':
        raise ValueError('关联文件不是工作簿')
    return p,root


def fr_copy_range(viewlet: str,region: str,destination: str,parts: list[str],sheet: str | None=None,
                  target_sheet: str | None=None,source_viewlet: str | None=None,output_viewlet: str | None=None,
                  dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """从 source_viewlet（默认当前模板）复制 A1:B3 到当前空白目标。parts 显式列 value/style/merge/expand/conditions/widget/links/sort 或 all。"""
    def change(root,cfg,src,dst,deps):
        path,origin=_related(cfg,source_viewlet,deps) if source_viewlet is not None else (src,root)
        return m.transfer(root,origin,path,dst,cfg,sheet,region,destination,target_sheet,parts)
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_move_range(viewlet: str,region: str,destination: str,sheet: str | None=None,
                  output_viewlet: str | None=None,dry_run: bool=False,
                  expected_source_sha256: str | None=None) -> dict:
    """同表移动完整区域到空白位置，更新源范围内外所有已识别引用。拒绝切断合并或部分重叠的引用。"""
    def change(root,cfg,src,dst,deps):
        return m.transfer(root,root,src,dst,cfg,sheet,region,destination,None,['all'],move=True)
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,change,refs=True)


def fr_clear_range(viewlet: str,region: str,sheet: str | None=None,parts: list[str] | None=None,
                   output_viewlet: str | None=None,dry_run: bool=False,
                   expected_source_sha256: str | None=None) -> dict:
    """默认只清除值，保留坐标、合并、父格、扩展。parts 也可列 style、conditions、links、widget。"""
    def change(root,*_):
        targets=m._select(m.grid(m.get_sheet(root,sheet)),a1.box(region))
        chosen=['value'] if parts is None else parts
        mapping={'value':'O','style':None,'conditions':'ConditionAttributes','links':'NameJavaScriptGroup','widget':'Widget'}
        if not targets or not isinstance(chosen,list) or not chosen or not set(chosen)<=mapping.keys() or len(chosen)!=len(set(chosen)):
            raise ValueError('未选中有效单元格或清理字段无效')
        changed=[]
        for c in targets:
            for part in chosen:
                if part=='style':
                    if c.attrib.pop('s',None) is not None:
                        changed.append(coord_of(c))
                else:
                    for node in c.findall(mapping[part]):
                        c.remove(node)
                        changed.append(coord_of(c))
        if not changed:
            raise ValueError('所选区域没有可清理的指定内容')
        return dict(cells=sorted(set(changed)),parts=chosen)
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_find_replace(viewlet: str,find: str,replace: str | None=None,sheet: str | None=None,
                    region: str | None=None,output_viewlet: str | None=None,dry_run: bool=False,
                    expected_source_sha256: str | None=None) -> dict:
    """只查找、替换明确的纯文本，区分大小写。省略 replace 为只读；不接触公式、SQL、脚本和绑定。"""
    def search(root):
        named(find,'查找文本')
        scope=[m.get_sheet(root,sheet)] if sheet is not None else root.findall('Report')
        result=[]
        for report in scope:
            if m.is_poly(report):
                raise ValueError('聚合报表不可直接替换')
            cells=m.grid(report)
            selected=cells.findall('C') if region is None else m._select(cells,a1.box(region))
            for c in selected:
                o=c.find('O')
                if o is None or len(o) or o.get('t') not in (None,'S','String'):
                    continue
                raw=(o.text or '').replace(']A',']')
                if find not in raw:
                    continue
                result.append(dict(sheet=report.get('name'),coord=coord_of(c),count=raw.count(find)))
                if replace is not None:
                    if not isinstance(replace,str) or len(replace)>65536:
                        raise ValueError('替换文本无效')
                    if raw.count(find)*len(replace)>1000000:
                        raise ValueError('替换后文本过大')
                    o.text=X.CDATA(raw.replace(find,replace).replace(']',']A'))
        return result
    if replace is None:
        _inspect_only(output_viewlet)
        _,_,_,root,meta=source(viewlet)
        return dict(ok=True,**meta,matches=search(root))
    def modify(root,*_):
        matches=search(root)
        if not matches:
            raise ValueError('没有匹配到纯文本')
        return dict(matches=matches)
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,modify)


def fr_set_subreport(viewlet: str,coord: str,sheet: str | None=None,target: str | None=None,
                     parameters: dict[str,Any] | None=None,output_viewlet: str | None=None,
                     dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """读取或重绑已有 SubReport，不创建。parameters 为 {子参数:{cell:'A1'} 或 {parameter:'p'} 或 {value:'常量'}}。"""
    def get(root):
        c=grid_cell(m.grid(m.get_sheet(root,sheet)),coord)
        return unique(c.findall("O[@t='SubReport']"),'现有子报表')
    if target is None and parameters is None:
        _inspect_only(output_viewlet)
        _,_,_,r,meta=source(viewlet)
        return dict(ok=True,**meta,subreport=m.subreport(get(r)))
    def change(root,cfg,src,dst,deps):
        obj=get(root)
        pack=unique(obj.findall('packee'),'子报表引用')
        if pack.get('class')!='com.fr.main.impl.LinkWorkBookTemplate':
            raise ValueError('仅支持外部链接的子报表')
        rel=target if target is not None else text(pack,'Path')
        file,other=_related(cfg,rel,deps)
        if file==src or file==dst:
            raise ValueError('禁止自引用')
        params={a.get('name') for a in other.findall('ReportParameterAttr/Parameter/Attributes')}
        main={a.get('name') for a in root.findall('ReportParameterAttr/Parameter/Attributes')}
        if target is not None:
            put(pack,'Path',to_viewlet_relpath(file,cfg))
        if parameters is not None:
            keys(parameters,params,'子表参数')
            kvs=child(obj,'KVS')
            for key,spec in parameters.items():
                keys(spec,{'cell','parameter','value'})
                if len(spec)!=1:
                    raise ValueError('每项子参数只接收一个来源')
                pairs=[k for k in kvs.findall('KV') if k.get('key')==key]
                pair=unique(pairs,'参数') if pairs else X.SubElement(kvs,'KV',key=key)
                if any(n.tag!='O' for n in pair) or len(pair)>1:
                    raise ValueError('子参数含未知扩展')
                if 'value' in spec:
                    val=spec['value']
                    if not isinstance(val,str) or val.startswith('='):
                        raise ValueError('value 仅支持静态文本')
                    o=X.Element('O')
                    o.text=X.CDATA(val.replace(']',']A'))
                else:
                    if 'cell' in spec:
                        ref=coord_of(grid_cell(m.grid(m.get_sheet(root,sheet)),spec['cell']))
                        if ref==coord_of(obj.getparent()):
                            raise ValueError('子表不能引用自身')
                    else:
                        if named(spec['parameter']) not in main:
                            raise ValueError('主表参数不存在')
                        ref='$'+spec['parameter']
                    o=X.Element('O',{'t':'Formula','class':'Formula'})
                    put(o,'Attributes','='+ref)
                if len(pair):
                    pair.replace(pair[0],o)
                else:
                    pair.append(o)
        if any(k.get('key') not in params for k in obj.findall('KVS/KV')):
            raise ValueError('子表缺少已绑定参数')
        try:
            edges, files = report_links.resolve_graph(cfg, src, root, dst)
        except report_links.LinkError as exc:
            raise Conflict('R003', '子报表链接未通过递归校验', diagnostic=exc.details) from exc
        deps.extend((to_viewlet_relpath(path,cfg),path,sha256(raw).hexdigest())
                    for path,(raw,_) in files.items())
        return dict(m.subreport(obj), checked_links=len(edges))
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_manage_report_blocks(viewlet: str,sheet: str,action: str='inspect',block: str | None=None,
                            name: str | None=None,bounds: dict[str,int] | None=None,
                            order: list[str] | None=None,output_viewlet: str | None=None,
                            dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """聚合报表 PolyECBlock：inspect/add/copy/delete/rename/layout/reorder，bounds 用原生 FU。"""
    if action=='inspect':
        _inspect_only(block,name,bounds,order,output_viewlet)
        _,_,_,root,meta=source(viewlet)
        report=m.get_sheet(root,sheet,ordinary=False)
        if not m.is_poly(report):
            raise ValueError('不是聚合报表')
        return dict(ok=True,**meta,blocks=m.blocks(report))
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,
                  lambda root,*_:m.manage_blocks(root,sheet,action,block,name,bounds,order))


def fr_set_report_columns(viewlet: str,columns: dict[str,Any],sheet: str | None=None,
                          output_viewlet: str | None=None,dry_run: bool=False,
                          expected_source_sha256: str | None=None) -> dict:
    """设置普通报表原生分栏。{direction:0或1,start,end,max,opposite_start?,opposite_end?}；输入为 1 起始。"""
    def change(root,*_):
        keys(columns,{'direction','start','end','max','opposite_start','opposite_end'})
        r=m.get_sheet(root,sheet)
        node=child(r,'WorkSheetAttr')
        direction=number(columns.get('direction'),0,1,integer=True)
        node.set('direction',str(direction))
        node.set('maxRowOrColumn',str(number(columns.get('max'),1,a1.MAXROW,integer=True)))
        for prefix,lo,hi in [('', 'start','end'),('opposite_','oppoStart','oppoEnd')]:
            if prefix and not any(k.startswith(prefix) for k in columns):
                continue
            start=number(columns.get(prefix+'start'),1,a1.MAXROW,integer=True)
            end=number(columns.get(prefix+'end'),start,a1.MAXROW,integer=True)
            node.set(lo,str(start-1))
            node.set(hi,str(end-1))
        return dict(sheet=r.get('name'),columns=dict(node.attrib))
    return _apply(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


TOOLS=(fr_manage_sheets,fr_insert_rows,fr_delete_rows,fr_insert_columns,fr_delete_columns,
       fr_copy_range,fr_move_range,fr_clear_range,fr_find_replace,fr_set_subreport,
       fr_manage_report_blocks,fr_set_report_columns)

