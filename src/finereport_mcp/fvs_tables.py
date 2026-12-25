"""Duchamp private element-case projection. Never replace an opaque table or shared resource."""
from __future__ import annotations

from copy import deepcopy
import re
from lxml import etree as X

from .cell_io import boolean, child, color, keys, named, number, pixels, put
from .column_conditions import filter_node
from .data_columns import _schema, merge_ds_column, parse_binding
from .storage import dump_xml, parse_xml, unique

FIT={'width':1,'both':2,'none':3,'height':6}
BREAK='com.fr.report.cell.cellattr.highlight.PageHighlightAction'


def page_info(body):
    h=body.find('ReportPageAttr/HR')
    fixed=None
    for rule in body.findall("CellElementList/C[@c='0'][@r='1']/HighlightList/Highlight"):
        m=re.fullmatch(r'=?\s*&A2\s*%\s*(\d+)\s*=\s*0\s*',(rule.findtext('Condition/Formula') or '').strip())
        if m and rule.find(f"HighlightAction[@class='{BREAK}']/P[@i='1']") is not None:
            fixed=int(m[1])
    return dict(page_rows=fixed,repeat_header=h is not None and h.get('F')=='0' and h.get('T')=='0')


def _paginate(body,rows):
    rows=number(rows,1,10000,integer=True)
    cells=body.findall('CellElementList/C')
    first=unique(body.findall("CellElementList/C[@c='0'][@r='1']"),"左首明细格 A2")
    if any(c.get('r') not in ('0','1') for c in cells) or first.find("O[@t='DSColumn']") is None or first.find("Expand[@dir='0']") is None:
        raise ValueError("固定行分页仅支持表头加一行明细，A2 必须为纵向扩展数据列")
    if any(x.get('left') or x.get('up') for x in first.findall('Expand')):
        raise ValueError("A2 不是独立扩展父格")
    existing=body.findall(f".//HighlightAction[@class='{BREAK}']")
    if body.find('.//CellPageAttr') is not None or existing and (len(existing)!=1 or page_info(body)['page_rows']!=rows):
        raise ValueError("已有不同分页规则，不覆盖原条件")
    page=body.find('ReportPageAttr')
    if page is None:
        page=X.Element('ReportPageAttr')
        body.insert(0,page)
        for tag in ('HR','FR','HC','FC'):
            X.SubElement(page,tag)
    head=child(page,'HR')
    if head.attrib and (head.get('F')!='0' or head.get('T')!='0'):
        raise ValueError("已有其他重复标题行，不覆盖")
    head.attrib.update({'F':'0','T':'0'})
    if not existing:
        highlights=child(first,'HighlightList')
        expand=first.find('Expand')
        if first.index(highlights)>first.index(expand):
            first.insert(first.index(expand),highlights)
        rule=X.SubElement(highlights,'Highlight',{'class':'com.fr.report.cell.cellattr.highlight.DefaultHighlight'})
        put(rule,'Name','每页'+str(rows)+'行')
        cond=X.SubElement(rule,'Condition',{'class':'com.fr.data.condition.FormulaCondition'})
        put(cond,'Formula',f'&A2 % {rows} = 0')
        action=X.SubElement(rule,'HighlightAction',{'class':BREAK})
        X.SubElement(action,'P',i='1')


def _button(w, enable=None):
    props=w["props"]
    if enable is not None:
        boolean(enable)
        toolbar=props.setdefault("toolbar", {"position":"top","toolbarBackground":"#FFFFFF80","toolbarButtonStyle":"dark"})
        groups=toolbar.setdefault("buttonGroups",[])
    else:
        groups=props.get("toolbar",{}).get("buttonGroups",[])
    choices=[btn for group in groups for btn in group if btn.get("type")=="page"]
    if enable is None:
        return choices[0].get("enable") if len(choices)==1 else None
    if not choices:
        groups.append([dict(type="page",enable=enable)])
    else:
        unique(choices,"分页按钮")["enable"]=enable


def _ec(g,w,writing):
    name=g.configs.get(w["id"],"")
    if w.get("type") not in ("d-workbook","d-workbook-x") or not name.endswith(".ec"):
        raise ValueError("仅支持本地 .ec 表格，外部工作簿、CPT 及插件组件只读")
    if writing:
        if list(g.configs.values()).count(name)!=1:
            raise ValueError("表格资源共享，需先复制为独立组件")
        rid=w["props"].get("configFile")
        if any(hit["owner"]!=w["id"] for hit in g.resource_refs.get(rid,[])):
            raise ValueError("资源仍被其他组件引用")
    root=parse_xml(g.board.read(name))
    body=unique(root.findall("ElementCaseEditor/FormElementCase"),"FormElementCase")
    return name,root,body


def _widths(body):
    w=unique(body.findall("ColumnWidth"),"列宽")
    widths=[int(x) for x in (w.text or "").strip().strip(",").split(",") if x.strip()]
    last=max((int(c.get("c","0")) for c in body.findall("CellElementList/C")),default=-1)
    if last>=16384:
        raise ValueError("超出支持的表格列数")
    return widths+[int(w.get("defaultValue","2743200"))]*max(0,last+1-len(widths))


def describe(g,w):
    result=dict(id=w["id"],name=w.get("name"),pagination=_button(w),entry=g.configs.get(w["id"]))
    if not (result["entry"] or "").endswith(".ec"):
        return dict(result,read_only=True)
    name,root,body=_ec(g,w,False)
    result.update(page_info(body),fit_mode=next((k for k,v in FIT.items() if v==w['props'].get('fitState')),None))
    widths=_widths(body)
    fields=[]
    for c in body.findall("CellElementList/C"):
        pair=parse_binding(c.find("O"))
        if pair:
            fields.append(dict(index=int(c.get("c")),row=int(c.get("r")),dataset=pair[0],field=pair[1],
                               filters=len(c.findall("O/Condition/*"))))
    ds={d["dataset"] for d in fields}
    cols=[dict(index=i,visible=n>0,width_fu=n) for i,n in enumerate(widths)]
    for d in fields:
        cols[d["index"]].setdefault("field",d["field"])
    return dict(result,columns=cols,bindings=fields,dataset=next(iter(ds)) if len(ds)==1 else None,
                styles=len(root.findall("ElementCaseEditor/StyleList/Style")))


def _plain(cell,allow_ds):
    parts=cell.findall("O")
    if len(parts)>1 or cell.get("cs","1")!="1" or cell.get("rs","1")!="1":
        raise ValueError("合并或多值单元格不支持整列改绑")
    old=cell.find("O")
    if old is not None and not (allow_ds and parse_binding(old)) and (
            old.get("t","") not in ("","D","S") or len(old) or set(old.attrib)-{"t"}):
        raise ValueError("公式、控件和复合值不允许替换")
    return old


def _project(root,body,ds,columns):
    ds=named(ds,"数据集")
    fields=_schema(root,ds)
    if fields is None or not isinstance(columns,list) or not 1<=len(columns)<=512:
        raise ValueError("必须能逐列验证字段，columns 应为 1 至 512 项")
    widths=_widths(body)
    cells=unique(body.findall("CellElementList"),"表格单元格")
    if len(columns)!=len(widths) or any(c.get("r") not in ("0","1") for c in cells.findall("C")):
        raise ValueError("只改绑等宽、表头加一行明细的模板；复杂行列结构请在设计器处理")
    def cell(i,row):
        matches=cells.findall("C[@c='%d'][@r='%d']"%(i,row))
        return unique(matches,"明细格") if matches else X.SubElement(cells,"C",c=str(i),r=str(row))
    for i,item in enumerate(columns):
        keys(item,{"field","title","visible","width"},"表格列")
        field=named(item.get("field"),"字段")
        if field not in fields:
            raise ValueError("表格字段不属于指定数据集")
        if "title" in item:
            title=named(item["title"])
            if title.startswith("="):
                raise ValueError("列标题仅限纯文本")
            head=cell(i,0)
            old=_plain(head,False)
            if old is not None:
                old.attrib.pop("t",None)
            put(head,"O",title)
        detail=cell(i,1)
        old=_plain(detail,True)
        obj,_=merge_ds_column(old,{"ds_col":{"dataset":ds,"column":field}},root)
        if old is not obj:
            if old is not None:
                detail.replace(old,obj)
            else:
                detail.insert(0,obj)
            child(detail,"Expand").set("dir","0")
        if "visible" in item:
            boolean(item["visible"])
        if "width" in item:
            widths[i]=int(pixels(item["width"],positive=True))
        if item.get("visible") is False:
            widths[i]=0
        elif item.get("visible") is True and not widths[i]:
            widths[i]=2743200
    if not any(widths):
        raise ValueError("至少应显示一列")
    body.find("ColumnWidth").text=X.CDATA(",".join(map(str,widths)))


def _style(root,body,spec):
    keys(spec,{"font_size","bold","color","font_name","header","row_height","formats","align"},"表格样式")
    header=spec.get('header',{})
    if 'header' in spec:
        keys(header,{'color','background','bold','font_size'},'表头样式')
    formats=spec.get('formats',{})
    if not isinstance(formats,dict) or not set(formats).issubset({o.get('columnName') for o in body.findall('.//O[@t="DSColumn"]/Attributes')}):
        raise ValueError('formats 要求表格已绑定字段名到 integer 或 decimal 的映射')
    if 'row_height' in spec:
        height=pixels(spec['row_height'],positive=True)
        rows=body.find('RowHeight')
        if rows is None or not rows.text:
            raise ValueError('表格无已知行高')
        rows.text=X.CDATA(','.join(height if int(v)>0 else v for v in rows.text.split(',')))
    styles=child(root.find("ElementCaseEditor"),"StyleList")
    initial=styles.findall("Style")
    by_index={}
    for cell in body.findall("CellElementList/C"):
        ref=cell.get("s")
        current={**spec,**header} if cell.get('r')=='0' else spec
        binding=cell.find('O[@t="DSColumn"]/Attributes')
        fmt=formats.get(binding.get('columnName')) if binding is not None else None
        group=(ref,cell.get('r')=='0' and bool(header),fmt)
        if group not in by_index:
            if ref is not None and not 0<=int(ref)<len(initial):
                raise ValueError("无效原样式索引")
            style=deepcopy(initial[int(ref)]) if ref is not None else X.Element("Style")
            if 'align' in current:
                align={'center':'0','left':'2','right':'4'}.get(current['align'])
                if align is None:
                    raise ValueError('align 仅支持 left、center、right')
                style.set('horizontal_alignment',align)
            if fmt is not None:
                if fmt not in ('integer','decimal'):
                    raise ValueError('formats 仅支持 integer、decimal')
                old=style.find('Format')
                if old is not None:
                    if old.get('class')!='com.fr.base.CoreDecimalFormat' or len(old):
                        raise ValueError('拒绝替换复合或非数值格式')
                    style.remove(old)
                node=X.Element('Format',{'class':'com.fr.base.CoreDecimalFormat','roundingMode':'6'})
                node.text=X.CDATA('#,##0.00' if fmt=='decimal' else '#,##0')
                style.insert(0,node)
            font=child(style,"FRFont")
            if 'font_name' in spec or font.get("name") in (None,"","Default"):
                font.set("name",named(spec.get('font_name','Microsoft YaHei'),'字体名'))
            if "font_size" in current:
                font.set("size",str(number(current["font_size"],6,96,integer=True)*8))
            if "bold" in current:
                boolean(current["bold"])
                font.set("style",str(int(font.get("style","0")) & ~1 | int(current["bold"])))
            if "background" in current:
                bg=child(style,'Background')
                if bg.get('name') not in (None,'NullBackground','ColorBackground'):
                    raise ValueError('不覆盖复杂表头背景')
                bg.set('name','ColorBackground')
                child(child(bg,'color'),'FineColor').set('color',color(current['background']))
            if "color" in current:
                fine=child(child(font,"foreground"),"FineColor")
                fine.set("color",color(current["color"]))
                for k in ("hor","ver"):
                    if k not in fine.attrib:
                        fine.set(k,"-1")
            by_index[group]=str(len(styles.findall("Style")))
            styles.append(style)
        cell.set("s",by_index[group])


def _filter(root,body,filters,mapping,filter_defaults=None):
    if not isinstance(filters,dict) or not filters or len(filters)>32:
        raise ValueError("filters 应为目标列到参数的有限映射")
    objects=body.findall("CellElementList/C/O[@t='DSColumn']")
    pairs=[parse_binding(o) for o in objects]
    if not pairs or len({d for d,_ in pairs})!=1:
        raise ValueError("联动筛选要求单数据集表格")
    schema=_schema(root,pairs[0][0])
    terms=[]
    for field,param in filters.items():
        if not schema or named(field) not in schema or named(param) not in mapping.values():
            raise ValueError("联动条件字段或参数未证明有效")
        terms.append(dict(column=field,operator="=",parameter=param,default=(filter_defaults or {}).get(param,"")))
    for obj in objects:
        conditions=obj.findall("Condition")
        new=filter_node(terms)
        if conditions:
            old=unique(conditions,"原条件")
            if len(old) or (old.text or "").strip() or set(old.attrib)-{"class"} or not old.get("class","").endswith(".ListCondition"):
                raise ValueError("拒绝覆盖已有或未知的筛选条件")
            obj.replace(old,new)
        else:
            obj.insert(1,new)


def edit(g,w,*,dataset=None,columns=None,style=None,pagination=None,filters=None,mapping=None,filter_defaults=None,
         page_rows=None,fit_mode=None):
    name,root,body=_ec(g,w,True)
    if dataset is not None or columns is not None:
        _project(g.board.root,body,dataset,columns)
    if style is not None:
        _style(root,body,style)
    if page_rows is not None:
        if pagination is False or fit_mode not in (None,'width','none'):
            raise ValueError('固定行分页需要分页栏，使用 width 或 none 避免纵向压缩')
        _paginate(body,page_rows)
        pagination=True
        fit_mode=fit_mode or 'width'
    if fit_mode is not None:
        if not isinstance(fit_mode,str) or fit_mode not in FIT:
            raise ValueError('fit_mode 只支持 width、both、none、height')
        w['props']['fitState']=FIT[fit_mode]
    if pagination is not None:
        _button(w,pagination)
    if filters is not None:
        _filter(g.board.root,body,filters,mapping,filter_defaults)
    if any(x is not None for x in (columns,style,filters,page_rows)):
        if g.board.read(name)!=dump_xml(root):
            g.board.changed[name]=dump_xml(root)
            return name
    return None
