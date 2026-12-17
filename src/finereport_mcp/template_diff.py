"""Semantic, order-stable report fingerprints. No raw SQL, scripts, images or cell values in the result."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import re
from zipfile import ZipFile
from io import BytesIO

from .cell_io import keys,named
from .config import Settings,resolve_viewlet_path
from .data_columns import aggregation_from_o,canonical_xml,parse_binding
from .fvs import Board
from .storage import parse_xml
from .xml_engine import to_a1

TIMES={"timestamp","lastModified","modifiedTime","modifyTime","createTime","updateTime"}
EVENTS={"events","triggers","actions","widgetEvents","refresh","refreshConfig","previewConfig","transition"}
LOC={"category","field","sheet","block","coord","entry","page","widget","name"}
STYLE={"style","layout","paper","print","watermark","visibility","order_display"}
_MISSING=object()


def _hash(value):
    if not isinstance(value,bytes):
        value=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    return sha256(value).hexdigest()


def _strip_meta(obj):
    for k in TIMES:
        if k in obj and re.fullmatch(r"\d{9,17}|\d{4}-\d{2}-\d{2}(?:[T ].*)?",str(obj[k])):
            obj.pop(k)


class Snapshot:
    def __init__(self):
        self.items={}

    def record(self,category,field,value,**where):
        key=(category,field,tuple(sorted(where.items())))
        if key in self.items:
            raise ValueError("模板定位不唯一，无法比较")
        public=value if field in ("aggregation","binding","mode") else _hash(value)
        self.items[key]=public

    def chart(self,node,**where):
        # Only separate documented visual controls. Data definitions, unknown nodes, scripts
        # and formula titles remain in the logical fingerprint, even during a style change.
        styles=[]
        for tag in ("Title4VanChart","Legend4VanChart","newPlotFillStyle"):
            for item in list(node.iter(tag)):
                if any((child.tag=="O" and (len(child) or child.get("t") not in (None,"S"))) or
                       (isinstance(child.tag,str) and re.search("formula|javascript|event|link|tabledata",child.tag,re.I))
                       for child in item.iter()):
                    continue
                styles.append(canonical_xml(item))
                item.getparent().remove(item)
        if styles:
            self.record("chart","style",styles,**where)
        self.record("chart","chart",canonical_xml(node),**where)

    def cells(self,parent,**where):
        elements=parent.find("CellElementList")
        if elements is None:
            return
        for cell in list(elements.findall("C")):
            loc=dict(where,coord=to_a1(int(cell.get("c")),int(cell.get("r"))))
            if "s" in cell.attrib:
                self.record("cell","style",cell.attrib.pop("s"),**loc)
            obj=cell.find("O")
            if obj is not None and obj.get("t")=="DSColumn":
                self.record("cell","binding",parse_binding(obj),**loc)
                attr=obj.find("Attributes")
                if attr is not None:
                    for k in ("columnName","dsName"):
                        attr.attrib.pop(k,None)
                conditions=obj.findall("Condition")
                self.record("cell","filter",[canonical_xml(v) for v in conditions],**loc)
                for cond in conditions:
                    obj.remove(cond)
                agg=aggregation_from_o(obj)
                if agg is not None:
                    self.record("cell","aggregation",agg,**loc)
                    fn=obj.find("RG/FN")
                    if fn is not None:
                        fn.text=None
            elif obj is not None and obj.get("t") in ("Formula","CC"):
                if obj.get("t")=="CC":
                    self.chart(obj,**loc)
                else:
                    self.record("cell","formula",canonical_xml(obj),**loc)
                cell.remove(obj)
            for tag,kind in (("JavaScriptGroup","event"),("HyperLink","event"),("Widget","cell")):
                subs=cell.findall(tag)
                if subs:
                    self.record(kind,tag,[canonical_xml(n) for n in subs],**loc)
                    for n in subs:
                        cell.remove(n)
            self.record("cell","value",canonical_xml(cell),**loc)
            elements.remove(cell)

    def xml(self,root,**where):
        _strip_meta(root.attrib)
        for container in root.findall("TableDataMap"):
            for td in list(container.findall("TableData")):
                self.record("dataset","definition",canonical_xml(td),name=td.get("name"),**where)
                container.remove(td)
        for tag,kind,field in (("ReportParameterAttr","parameter","panel"),("Parameters","parameter","parameters"),
                              ("StyleList","template","style"),("WatermarkAttr","template","watermark"),
                              ("JavaScriptGroup","event","script")):
            subs=root.findall(tag)
            if subs:
                self.record(kind,field,[canonical_xml(n) for n in subs],**where)
                for n in subs:
                    root.remove(n)
        for i,report in enumerate(list(root.findall("Report"))):
            loc=dict(where,sheet=report.get("name",str(i)))
            self.record("sheet","order",i,**loc)
            for j,body in enumerate(report.findall("Block") or [report]):
                grid=dict(loc,block=j)
                self.cells(body,**grid)
                for tag in ("RowHeight","ColumnWidth"):
                    size=body.find(tag)
                    if size is not None:
                        self.record("block",tag,canonical_xml(size),**grid)
                        body.remove(size)
                if body is not report:
                    self.record("block","properties",canonical_xml(body),**grid)
                    report.remove(body)
            for attr in report.findall("ReportAttrSet"):
                paper = attr.findall("ReportSettings/PaperSetting")
                if paper:
                    self.record("sheet","paper",[canonical_xml(n) for n in paper],**loc)
                for tag in ("Header","Footer","ReportSettings"):
                    selected=attr.findall(tag)
                    if selected:
                        self.record("sheet","print",[canonical_xml(n) for n in selected],name=tag,**loc)
                        for n in selected:
                            attr.remove(n)
                if not len(attr) and not attr.attrib and not (attr.text or "").strip():
                    report.remove(attr)
            self.record("sheet","properties",canonical_xml(report),**loc)
            root.remove(report)
        for i,style in enumerate(list(root.findall("ElementCaseEditor/StyleList"))):
            self.record("template","style",canonical_xml(style),name="element_case_"+str(i),**where)
            style.getparent().remove(style)
        for i,ec in enumerate(root.findall(".//FormElementCase")):
            self.cells(ec,block=i,**where)
        self.record("template","properties",canonical_xml(root),**where)

    def fvs(self,board):
        board.attr.attrib.pop("store",None)
        self.xml(board.root)
        store=board.store
        def unpack(obj,loc):
            _strip_meta(obj)
            for key in list(obj):
                if key in EVENTS:
                    self.record("event",key,obj.pop(key),**loc)
                elif key in ("opacity","states","border","hide","styleConfig"):
                    self.record("widget" if "widget" in loc else "template","style",obj.pop(key),name=key,**loc)
        unpack(store,{})
        for category in ("stories","backgroundStories"):
            for i,p in enumerate(store.pop(category,[])):
                loc=dict(page=p["id"])
                unpack(p,loc)
                for j,w in enumerate(p.pop("widgets",[])):
                    wloc=dict(loc,widget=w["id"])
                    unpack(w,wloc)
                    props=w.get("props",{})
                    if props.get("stringChartCollection"):
                        self.chart(parse_xml(props.pop("stringChartCollection")),**wloc)
                    self.record("widget","properties",(j,w),**wloc)
                self.record("page","properties",(category,i,p),**loc)
        for key,category in (("resources","resource"),("parameterConfigs","parameter")):
            if key in store:
                self.record(category,key,store.pop(key))
        self.record("template","store",store)
        with ZipFile(BytesIO(board.raw)) as archive:
            for entry in sorted(board.names-{"editor.tpl","store.json"}):
                raw=archive.read(entry)
                if entry.endswith((".ec",".cpt")):
                    self.xml(parse_xml(raw),entry=entry)
                elif entry.endswith(".chart"):
                    self.chart(parse_xml(raw),entry=entry)
                else:
                    self.record("resource","bytes",raw,entry=entry)


def snapshot(raw,ext):
    model=Snapshot()
    if ext==".fvs":
        model.fvs(Board(raw))
    elif ext==".cpt":
        root=parse_xml(raw)
        if root.tag!="WorkBook":
            raise ValueError("需要工作簿模板")
        model.xml(root)
    else:
        raise ValueError("仅支持 CPT 或 FVS")
    return model.items


def diff(left,right,ext,requested=None,*,origins=None):
    allowed=[] if requested is None else requested
    if not isinstance(allowed,list) or len(allowed)>256:
        raise ValueError("requested 最多 256 个定位条件")
    for spec in allowed:
        keys(spec,LOC,"请求变化")
        named(spec.get("category"))
        named(spec.get("field"))
    before,after=snapshot(left,ext),snapshot(right,ext)
    changes=[]
    for key in sorted(before.keys()|after.keys(),key=str):
        lhs,rhs=before.get(key,_MISSING),after.get(key,_MISSING)
        if lhs==rhs:
            continue
        category,field,attrs=key
        row=dict(category=category,field=field,**dict(attrs))
        expected=any(all(k in row and row[k]==v for k,v in spec.items()) for spec in allowed)
        if origins is not None:
            row["step_indices"]=origins.get(key,[])
            expected=bool(row["step_indices"])
        action="add" if lhs is _MISSING else "delete" if rhs is _MISSING else "modify"
        row.update(requested=expected,action=action,before=None if lhs is _MISSING else lhs,
                   after=None if rhs is _MISSING else rhs,
                   logic=field not in STYLE|{"RowHeight","ColumnWidth"})
        changes.append(row)
    return dict(ok=True,status="passed",source_sha256=_hash(left),candidate_sha256=_hash(right),
                counts=dict(Counter(d["category"] for d in changes)),logic_changed=any(d["logic"] for d in changes),
                total=len(changes),changes=changes[:500],truncated=len(changes)>500,
                requested=[d for d in changes if d["requested"]][:500],unrequested=[d for d in changes if not d["requested"]][:500],
                unrequested_count=sum(not d["requested"] for d in changes))


def compare(source_viewlet,candidate_viewlet,requested):
    cfg=Settings.load()
    left=resolve_viewlet_path(source_viewlet,cfg,must_exist=True)
    right=resolve_viewlet_path(candidate_viewlet,cfg,must_exist=True)
    if left.suffix.lower()!=right.suffix.lower():
        raise ValueError("仅比较相同类型的模板")
    return diff(left.read_bytes(),right.read_bytes(),left.suffix.lower(),requested)