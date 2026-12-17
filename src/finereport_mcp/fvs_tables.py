"""Duchamp private element-case projection. Never replace an opaque table or shared resource."""
from __future__ import annotations

from copy import deepcopy
from lxml import etree as X

from .cell_io import boolean, child, color, keys, named, number, pixels, put
from .column_conditions import filter_node
from .data_columns import _schema, merge_ds_column, parse_binding
from .storage import dump_xml, parse_xml, unique


def _button(w, enable=None):
    props=w["props"]
    if enable is not None:
        boolean(enable)
        toolbar=props.setdefault("toolbar", {"position":"top"})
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
    keys(spec,{"font_size","bold","color"},"表格样式")
    styles=child(root.find("ElementCaseEditor"),"StyleList")
    initial=styles.findall("Style")
    by_index={}
    for cell in body.findall("CellElementList/C"):
        ref=cell.get("s")
        if ref not in by_index:
            if ref is not None and not 0<=int(ref)<len(initial):
                raise ValueError("无效原样式索引")
            style=deepcopy(initial[int(ref)]) if ref is not None else X.Element("Style")
            font=child(style,"FRFont")
            if "font_size" in spec:
                font.set("size",str(number(spec["font_size"],6,96,integer=True)*8))
            if "bold" in spec:
                boolean(spec["bold"])
                font.set("style",str(int(font.get("style","0")) & ~1 | int(spec["bold"])))
            if "color" in spec:
                fine=child(child(font,"foreground"),"FineColor")
                fine.set("color",color(spec["color"]))
                for k in ("hor","ver"):
                    if k not in fine.attrib:
                        fine.set(k,"-1")
            by_index[ref]=str(len(styles.findall("Style")))
            styles.append(style)
        cell.set("s",by_index[ref])


def _filter(root,body,filters,mapping):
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
        terms.append(dict(column=field,operator="=",parameter=param))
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


def edit(g,w,*,dataset=None,columns=None,style=None,pagination=None,filters=None,mapping=None):
    name,root,body=_ec(g,w,True)
    if dataset is not None or columns is not None:
        _project(g.board.root,body,dataset,columns)
    if style is not None:
        _style(root,body,style)
    if pagination is not None:
        _button(w,pagination)
    if filters is not None:
        _filter(g.board.root,body,filters,mapping)
    if any(x is not None for x in (columns,style,filters)):
        if g.board.read(name)!=dump_xml(root):
            g.board.changed[name]=dump_xml(root)
            return name
    return None