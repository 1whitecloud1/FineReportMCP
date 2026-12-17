"""Sheet and range structure, not a second cell editor. Inputs are never live workbooks."""
from __future__ import annotations

from copy import deepcopy
import re
from uuid import uuid4,uuid5,NAMESPACE_URL

from lxml import etree as X

from . import sheet_refs as a1
from .cell_io import attrs, child, coord_of, keys, named, number, text
from .chart_model import resource_conflicts
from .cpt_changes import Conflict
from .data_columns import canonical_xml
from .storage import unique


def identifier(report):
    return (report.get('id') or report.get('sheetId') or report.get('mcpSheetId') or
            str(uuid5(NAMESPACE_URL,'fr:sheet:'+report.get('name',''))))


def check_name(name,existing):
    if len(named(name,'名称'))>120 or re.search(r'[:\\/?*\[\]!]|^=',name):
        raise ValueError('名称无效或属于动态名称')
    if any(v.casefold()==name.casefold() for v in existing):
        raise ValueError('名称已存在')
    return name


def get_sheet(root,key=None,*,ordinary=True):
    items=root.findall('Report')
    if key is None and not items:
        raise ValueError('找不到工作表')
    report=items[0] if key is None else unique((r for r in items if key in (r.get('name'),identifier(r))),'工作表')
    if ordinary and is_poly(report):
        raise ValueError('聚合工作表请使用 fr_manage_report_blocks，禁止套用普通网格操作')
    return report


def is_poly(r):
    return r.find('Block') is not None or r.get('class','').endswith('PolyWorkSheet')


def check_ids(root):
    names=set()
    ids=set()
    for r in root.findall('Report'):
        if not r.get('name') or r.get('name').casefold() in names or identifier(r) in ids:
            raise ValueError('工作表名称或 ID 不唯一')
        names.add(r.get('name').casefold())
        ids.add(identifier(r))


def subreport(n):
    return dict(cell=coord_of(n.getparent()),target=text(n,'packee/Path'),
                parameters=[{'key':v.get('key'),'value':text(v,'O/Attributes') or text(v,'O')}
                            for v in n.findall('KVS/KV')])


def inspect(root):
    sheets=[]
    for i,r in enumerate(root.findall('Report')):
        sheets.append(dict(index=i,id=identifier(r),name=r.get('name'),kind='aggregate' if is_poly(r) else 'worksheet',
            cells=len(r.findall('CellElementList/C')),blocks=blocks(r),columns=attrs(r,'WorkSheetAttr'),
            subreports=[subreport(o) for o in r.findall(".//C/O[@t='SubReport']")]))
    return dict(sheets=sheets,references=a1.inventory(root))


def reorder(parent,nodes,order):
    if not isinstance(order,list) or not order or len(order)!=len(nodes):
        raise ValueError('需完整列出排序对象')
    if len(set(order))!=len(order) or set(order)!=set(nodes):
        raise ValueError('排序列表缺失、重复或包含未知名称')
    positions=sorted(parent.index(x) for x in nodes.values())
    for x in nodes.values():
        parent.remove(x)
    for pos,key in zip(positions,order):
        parent.insert(pos,nodes[key])


def manage(root,action,sheet,name,order):
    check_ids(root)
    reports=root.findall('Report')
    names=[r.get('name') for r in reports]
    if action in ('reorder','delete','copy'):
        a1.require_movable_order(root)
    result=dict(action=action)
    if action=='reorder':
        if sheet is not None or name is not None:
            raise ValueError('排序只需 order')
        reorder(root,dict(zip(names,reports)),order)
        return dict(action=action,order=order)
    if order is not None:
        raise ValueError('只有排序接受 order')
    if action in ('add','copy','rename'):
        check_name(name,names)
    elif action!='delete' or name is not None:
        raise ValueError('action 仅支持 inspect/add/copy/rename/delete/reorder')
    if action=='add':
        if sheet is not None:
            raise ValueError('新增只需 name')
        r=X.Element('Report',{'class':'com.fr.report.worksheet.WorkSheet','name':name,'mcpSheetId':str(uuid4())})
        child(r,'CellElementList')
        pos=root.index(reports[-1])+1 if reports else len(root)
        root.insert(pos,r)
    else:
        r=get_sheet(root,named(sheet))
        previous=r.get('name')
        result.update(sheet=previous)
        if action=='copy':
            if r.find('.//ReportWriteAttr') is not None or r.find('.//WidgetName') is not None:
                raise ValueError('工作表含填报提交器或全局控件名，不自动复制')
            new=deepcopy(r)
            new.set('name',name)
            for key in ('id','sheetId','mcpSheetId'):
                if key in new.attrib:
                    oldid=new.get(key)
                    if key!='mcpSheetId' and (not re.fullmatch(r'[a-fA-F0-9-]{32,36}',oldid) or X.tostring(root,encoding='unicode').count(oldid)>1):
                        raise ValueError('无法安全重建原生工作表 ID')
                    new.set(key,str(uuid4()))
            if not any(k in new.attrib for k in ('id','sheetId','mcpSheetId')):
                new.set('mcpSheetId',str(uuid4()))
            root.insert(root.index(r)+1,new)
            r=new
        elif action=='rename':
            result['references']=a1.rewrite(root,previous,sheet_name=name)
            if not r.get('sheetId') and not r.get('id'):
                r.set('mcpSheetId',identifier(r))
            r.set('name',name)
        else:
            if len(reports)==1:
                raise ValueError('不能删除最后一张工作表')
            result['references']=a1.rewrite(root,previous,delete=True,excluded=r)
            root.remove(r)
    result.update(id=identifier(r),name=r.get('name'))
    check_ids(root)
    return result


def grid(r):
    return unique(r.findall('CellElementList'),'工作表网格')


def cell_box(c):
    x,y=int(c.get('c')),int(c.get('r'))
    return x,y,x+int(c.get('cs',1))-1,y+int(c.get('rs',1))-1


def _dimensions(r,shift):
    tag=('ColumnWidth','RowHeight')[shift.axis]
    n=r.find(tag)
    if n is not None and (n.text or '').strip():
        sizes=n.text.strip().split(',')
        if not all(s.strip().isdigit() for s in sizes):
            raise ValueError('未知的尺寸编码')
        i=shift.start
        if i<len(sizes):
            if shift.delta>0:
                default=n.get('defaultValue',('2743200','723900')[shift.axis])
                sizes[i:i]=[default]*shift.delta
            else:
                del sizes[i:i-shift.delta]
            n.text=X.CDATA(','.join(sizes))
    columns=r.find('WorkSheetAttr')
    if columns is not None:
        same=columns.get('direction','0')==str(1-shift.axis)
        fields=('start','end') if same else ('oppoStart','oppoEnd')
        for field in fields:
            if columns.get(field) is not None:
                new=shift.index(int(columns.get(field)))
                if new is None:
                    raise ValueError('删除会破坏分栏边界')
                columns.set(field,str(new))
        if columns.get('indexsToCopy'):
            raise ValueError('分栏含重复标题索引，无法安全移动')
    for tag in (('HC','FC') if shift.axis==0 else ('HR','FR')):
        for n in r.findall('ReportPageAttr/'+tag):
            if n.attrib or len(n) or (n.text or '').strip():
                raise ValueError('分页标题范围需先人工确认')
    for tag in ('ColumnPrivilegeControl','RowPrivilegeControl'):
        p=r.find(tag)
        if p is not None and (len(p) or p.attrib):
            raise ValueError('工作表含行列权限，不自动改写')


def resize(root,sheet,axis,start,count,insert):
    r=get_sheet(root,sheet)
    cells=grid(r)
    key=('c','r')[axis]
    limit=(a1.MAXCOL,a1.MAXROW)[axis]
    pos=number(start,1,limit,integer=True)-1
    count=number(count,1,min(10000,limit-pos),integer=True)
    shift=a1.Shift(axis,pos,count if insert else -count)
    moved,deleted,merged=[],[],[]
    for c in list(cells.findall('C')):
        box=cell_box(c)
        x,end=box[axis],box[axis+2]
        mark=coord_of(c)
        new=shift.index(x)
        if new is None:
            if end>=pos+count:
                raise ValueError('删除会切掉合并锚点 '+mark)
            deleted.append(mark)
            cells.remove(c)
            continue
        if new>=limit:
            raise ValueError('行列移动越界')
        if x!=new:
            c.set(key,str(new))
            moved.append(mark)
        if x<pos<=end:
            width=end-x+1+(count if insert else -min(count,end-pos+1))
            if width>1:
                c.set(key+'s',str(width))
            else:
                c.attrib.pop(key+'s',None)
            merged.append(mark)
        if cell_box(c)[axis+2]>=limit:
            raise ValueError('合并区域越界')
    _dimensions(r,shift)
    changes=a1.rewrite(root,r.get('name'),shift=shift)
    return dict(sheet=r.get('name'),axis=key,start=start,count=count,insert=insert,moved=moved,
                removed=deleted,merged=merged,references=changes)


def _select(cells,region):
    selected=[]
    for c in cells.findall('C'):
        b=cell_box(c)
        if a1.overlaps(region,b):
            if not a1.contains(region,b):
                raise ValueError('区域不能截断合并单元格 '+coord_of(c))
            selected.append(c)
    return selected


def _extern(c,root,target,src,dst,cfg):
    """Prove equivalence, do not import datasets, style catalogs or data connections implicitly."""
    def identical(path,key,value):
        def pick(r):
            return unique([n for n in r.findall(path) if n.get(key)==value],path+':'+value)
        if canonical_xml(pick(root))!=canonical_xml(pick(target)):
            raise ValueError('跨模板依赖的定义不一致：'+value)
    for n in c.iter():
        for k in ('dsName','dataset','dataSetName','tableDataName'):
            if n.get(k):
                identical('TableDataMap/TableData','name',n.get(k))
        if n.get('class','').endswith('.NameTableData'):
            identical('TableDataMap/TableData','name',text(n,'Name'))
        if n.tag=='WidgetName' or n.tag in ('Image','Picture','JavaScript','SubReportAttr','packee'):
            raise ValueError('跨模板不能复制未证明的资源、事件或主子表')
        if n.tag=='Attributes' and (n.text or '').strip().startswith('=') and re.search(
                r'\$\w+|\b(?:SQL|VALUE|DSNAME)\s*\(',n.text,re.I):
            raise ValueError('跨模板公式存在参数或数据集依赖')
    if 's' in c.attrib:
        index=int(c.get('s'))
        styles=[r.findall('StyleList/Style') for r in (root,target)]
        if index<0 or any(index>=len(s) for s in styles) or canonical_xml(styles[0][index])!=canonical_xml(styles[1][index]):
            raise ValueError('目标模板样式编号对应内容不一致')
    if resource_conflicts(root,cfg,src,dst,c.findall(".//O[@t='CC']")):
        raise ValueError('跨模板图表资源不一致')


def _filter(c,parts):
    allowed={'value','style','merge','expand','conditions','widget','links','sort','all'}
    if not isinstance(parts,list) or not parts or not set(parts)<=allowed or len(set(parts))!=len(parts):
        raise ValueError('请显式指定复制范围：'+', '.join(sorted(allowed)))
    if 'all' in parts:
        if len(parts)>1:
            raise ValueError('all 不能与其他字段同时使用')
        if any(n.tag not in ('O','Expand','PrivilegeControl','ConditionAttributes','Widget','NameJavaScriptGroup',
                           'CellGUIAttr','CellSortAttr','CellSortExpression','CellImage','CellAttr') for n in c):
            raise ValueError('含未知单元格扩展，不能全量克隆')
        if any(len(n) or n.attrib for n in c.findall('PrivilegeControl')):
            raise ValueError('不复制权限配置')
        return
    tags={'value':{'O'},'expand':{'Expand'},'conditions':{'ConditionAttributes'},
          'widget':{'Widget'},'links':{'NameJavaScriptGroup'},'sort':{'CellSortAttr','CellSortExpression'}}
    keep=set().union(*(tags.get(a,set()) for a in parts))
    for n in list(c):
        if n.tag not in keep:
            c.remove(n)
    for name in list(c.attrib):
        if name not in ('c','r') and not (name=='s' and 'style' in parts or name in ('rs','cs') and 'merge' in parts):
            del c.attrib[name]
    if len(c)==0 and set(c.attrib)=={'c','r'}:
        raise ValueError('所选单元格没有可复制的请求属性')


def transfer(root,source,src,dst,cfg,sheet,region,destination,target_sheet,parts,move=False):
    origin=get_sheet(source,sheet)
    target=get_sheet(root,target_sheet if target_sheet is not None else origin.get('name'))
    area=a1.box(region)
    dx,dy=a1.coords(named(destination))
    dx-=area[0]
    dy-=area[1]
    output=(area[0]+dx,area[1]+dy,area[2]+dx,area[3]+dy)
    if output[2]>=a1.MAXCOL or output[3]>=a1.MAXROW:
        raise ValueError('目标区域越界')
    srcgrid,tgrid=grid(origin),grid(target)
    selected=_select(srcgrid,area)
    if not selected:
        raise ValueError('没有可复制的单元格')
    if _select(tgrid,output):
        raise ValueError('目标区域非空，拒绝覆盖')
    if move and origin is not target:
        raise ValueError('移动仅支持同表，跨表请显式复制')
    translation=a1.Translate(dx,dy,area if move else None)
    refs=[]
    if move:
        refs=a1.rewrite(root,origin.get('name'),shift=translation)
    for c in selected:
        new=c if move else deepcopy(c)
        if not move:
            _filter(new,parts)
            if new.find('.//WidgetName') is not None:
                raise ValueError('无法安全复制全局控件名')
            if source is not root:
                _extern(new,source,root,src,dst,cfg)
            refs.extend(a1.rewrite(new,origin.get('name'),scope=origin.get('name'),shift=translation,
                                   available={r.get('name') for r in root.findall('Report')},copy=True))
        new.set('c',str(int(c.get('c'))+dx))
        new.set('r',str(int(c.get('r'))+dy))
        if not move:
            tgrid.append(new)
    return dict(sheet=origin.get('name'),target=target.get('name'),range=region,destination=destination,
                count=len(selected),parts=parts,references=refs)


def blocks(r):
    return [dict(index=i,kind=b.get('class'),bounds=attrs(b,'PECBAttr'),cells=len(b.findall('CellElementList/C')))
            for i,b in enumerate(r.findall('Block'))]


def manage_blocks(root,sheet,action,block,name,bounds,order):
    r=get_sheet(root,sheet,ordinary=False)
    if not is_poly(r):
        raise ValueError('普通工作表不是聚合报表')
    nodes=r.findall('Block')
    mapping={attrs(n,'PECBAttr').get('blockName'):n for n in nodes}
    if None in mapping or len(nodes)!=len(mapping):
        raise ValueError('分块名称缺失或不唯一')
    if action=='reorder':
        if any(v is not None for v in (block,name,bounds)):
            raise ValueError('排序只接受 order')
        reorder(r,mapping,order)
        return dict(order=order)
    if order is not None:
        raise ValueError('只有排序接受 order')
    if action in ('add','copy','rename'):
        check_name(name,mapping)
    elif action not in ('delete','layout') or name is not None:
        raise ValueError('分块操作需为 add/copy/delete/layout/rename/reorder')
    if action=='add':
        if block is not None:
            raise ValueError('新增分块不传旧名称')
        obj=X.Element('Block',{'class':'com.fr.report.poly.PolyECBlock'})
        child(obj,'CellElementList')
        X.SubElement(obj,'PECBAttr',blockName=name)
        r.insert(r.index(nodes[-1])+1 if nodes else len(r),obj)
    else:
        obj=mapping.get(named(block))
        if obj is None or not obj.get('class','').endswith('PolyECBlock'):
            raise ValueError('只管理现有网格分块')
        if action in ('delete','rename','copy'):
            for n in root.iter():
                if n is obj.find('PECBAttr'):
                    continue
                if any(block+'!' in v or block+'.' in v or v==block for v in (n.text or '',*n.attrib.values())):
                    raise ValueError('聚合分块仍有外部引用')
        if action=='copy':
            if obj.find('.//WidgetName') is not None:
                raise ValueError('分块含全局控件名')
            obj=deepcopy(obj)
            r.insert(r.index(nodes[-1])+1,obj)
        if action in ('rename','copy'):
            obj.find('PECBAttr').set('blockName',name)
        if action=='delete':
            if len(nodes)<2:
                raise ValueError('不能删除最后的分块')
            r.remove(obj)
    if action in ('layout','add','copy'):
        keys(bounds,{'x','y','width','height'})
        if action in ('add','copy') and set(bounds)!={'x','y','width','height'}:
            raise ValueError('新分块必须指定完整位置和尺寸，单位为原生 FU')
        for k,v in bounds.items():
            obj.find('PECBAttr').set(k,str(number(v,int(k in ('width','height')),2147483647,integer=True)))
    elif bounds is not None:
        raise ValueError('此操作不接收 bounds')
    return dict(sheet=sheet,action=action,blocks=blocks(r))
