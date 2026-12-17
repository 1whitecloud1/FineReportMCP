"""CPT printing metadata only. No printer access, print job or change to template data."""
from __future__ import annotations

from copy import deepcopy
from lxml import etree as X
from . import cpt_changes as changes
from .cell_io import boolean, color as _color, keys, named, number, put
from .grid_engine import _sheet
from .storage import unique

_PAPERS={"A3":(297,420),"A4":(210,297),"A5":(148,210),"letter":(215.9,279.4),"legal":(215.9,355.6)}
_SIDES=("top","left","bottom","right")
_FU_MM=144000
_TEXT="com.fr.base.headerfooter.TextHFElement"
_MARK="com.fr.base.iofile.attr.WatermarkAttr"


def _one(parent,tag,**attrs):
    found=[e for e in parent.findall(tag) if all(e.get(k)==v for k,v in attrs.items())]
    return unique(found,tag) if found else X.SubElement(parent,tag,attrs)


def _text(value):
    value=named(value,"纯文本")
    if len(value)>256 or value.startswith("=") or "$"+"{" in value:
        raise ValueError("仅支持 1–256 字符纯文本，不接受公式或参数")
    return value


def _work(viewlet,sheet,domain,read_only,edit,output,dry,expected):
    def locate(root):
        parent=root if domain=="WatermarkAttr" else _sheet(root,sheet)
        if parent is None:
            raise ValueError("没有目标工作表")
        nodes=parent.findall(domain)
        old=unique(nodes,domain) if nodes else None
        return parent,old,deepcopy(old) if old is not None else X.Element(domain)
    if read_only:
        if output is not None:
            raise ValueError("缺少写入字段")
        _,_,_,root,meta=changes.source(viewlet)
        _,_,node=locate(root)
        return dict(ok=True,**meta,**edit(node))
    def prepare(root,cfg,src,dst,warnings):
        parent,old,new=locate(root)
        values=edit(new)
        return [changes.Replacement(parent,old,new,dict(sheet=parent.get("name"),**values))],{"print_preview":"not_verified"}
    return changes.save(viewlet,output,dry,expected,"P003",prepare)


def fr_set_print_settings(viewlet:str,orientation:str|None=None,paper:str|None=None,
                          margins_mm:dict[str,float]|None=None,sheet:str|None=None,
                          output_viewlet:str|None=None,dry_run:bool=False,expected_source_sha256:str|None=None) -> dict:
    """只传模板即检查纸张，orientation=portrait/landscape，paper=A3/A4/A5/letter/legal，边距为毫米。"""
    read=all(v is None for v in (orientation,paper,margins_mm))
    def edit(node):
        config=_one(_one(node,"ReportSettings"),"PaperSetting")
        if orientation is not None:
            if orientation not in ("portrait","landscape"):
                raise ValueError("纸张方向无效")
            config.set("orientation","1" if orientation=="landscape" else "0")
        if paper is not None:
            if paper not in _PAPERS:
                raise ValueError("未知纸张规格")
            size=_one(config,"PaperSize")
            for k,x in zip(("width","height"),_PAPERS[paper]):
                size.set(k,str(round(x*_FU_MM)))
        size=config.find("PaperSize")
        width,height=(tuple(int(size.get(k))/_FU_MM for k in ("width","height")) if size is not None else _PAPERS["A4"])
        mode=config.get("orientation","0")
        if mode not in ("0","1") or min(width,height)<=0:
            raise ValueError("无法识别原有页面方向或纸幅")
        if margins_mm is not None:
            keys(margins_mm,_SIDES,"边距")
            margin=_one(config,"Margin")
            for k,v in margins_mm.items():
                margin.set(k,str(round(number(v,0,1000)*_FU_MM)))
        margins={k:int(v)/_FU_MM for k,v in (config.find("Margin").attrib.items()
                 if config.find("Margin") is not None else []) if k in _SIDES}
        display=(height,width) if mode=="1" else (width,height)
        if not read and any(margins.get(a,0)+margins.get(b,0)>=limit for a,b,limit in
                            (("left","right",display[0]),("top","bottom",display[1]))):
            raise ValueError("边距超过纸张可用范围")
        return dict(settings=dict(orientation="landscape" if mode=="1" else "portrait",
                    paper=next((k for k,v in _PAPERS.items() if v==(width,height)),"custom"),
                    paper_explicit=size is not None,width_mm=width,height_mm=height,margins_mm=margins))
    return _work(viewlet,sheet,"ReportAttrSet",read,edit,output_viewlet,dry_run,expected_source_sha256)


def _positions(node,tag,values):
    if values is not None:
        keys(values,{"left","center","right"},tag)
    found=[c for c in node.findall(tag) if c.get("reportPageType","0")=="0"]
    if not found and values is None:
        return {}
    obj=unique(found,tag) if found else X.SubElement(node,tag,reportPageType="0")
    if not found:
        X.SubElement(obj,"Background",name="NullBackground")
    result={}
    for pos in ("left","center","right"):
        field=pos.title()+"List"
        matches=obj.findall(field)
        if not matches and found and pos not in (values or {}):
            continue
        li=_one(obj,field)
        element=li[0] if len(li)==1 and li[0].tag=="HFElement" and li[0].get("className")==_TEXT else None
        if values is not None and pos in values:
            if len(li) and (element is None or len(element)!=1 or element[0].tag!="FRFont" or (element.text or "").strip()):
                raise ValueError("公式、图片、混合页码和未知页眉页脚只读")
            if element is None:
                element=X.SubElement(li,"HFElement",className=_TEXT)
                X.SubElement(element,"FRFont",name="宋体",style="0",size="80")
            element.find("FRFont").tail=X.CDATA(_text(values[pos]).replace("]","]A"))
        result[pos]=dict(text=(element.find("FRFont").tail or "").replace("]A","]") if element is not None and element.find("FRFont") is not None else None,
                         count=len(li),read_only=bool(len(li) and element is None))
    return result


def fr_set_header_footer(viewlet:str,header:dict[str,str]|None=None,footer:dict[str,str]|None=None,
                         sheet:str|None=None,output_viewlet:str|None=None,dry_run:bool=False,
                         expected_source_sha256:str|None=None) -> dict:
    """检查或设置默认页眉页脚的 left、center、right 纯文本；不覆盖已有复合、图片或公式位置。"""
    def edit(node):
        return dict(header=_positions(node,"Header",header),footer=_positions(node,"Footer",footer))
    return _work(viewlet,sheet,"ReportAttrSet",header is footer is None,edit,output_viewlet,dry_run,expected_source_sha256)


def fr_set_watermark(viewlet:str,text:str|None=None,enabled:bool|None=None,color:str|None=None,
                     font_size:int|None=None,output_viewlet:str|None=None,dry_run:bool=False,
                     expected_source_sha256:str|None=None) -> dict:
    """检查或修改模板级文本水印；保留未指定的间距、字体和扩展节点。"""
    read=all(v is None for v in (text,enabled,color,font_size))
    def edit(node):
        if node.get("class",_MARK)!=_MARK:
            raise ValueError("未识别水印类")
        node.set("class",_MARK)
        mark=_one(node,"WatermarkAttr")
        if enabled is not None:
            mark.set("valid",boolean(enabled))
        if font_size is not None:
            mark.set("fontSize",str(number(font_size,6,144,integer=True)))
        if color is not None:
            c=_one(_one(mark,"color"),"FineColor")
            c.set("color",_color(color))
            for key in ("hor","ver"):
                if key not in c.attrib:
                    c.set(key,"-1")
        if text is not None:
            if len(mark.findall("Text"))>1 or any(len(e) for e in mark.findall("Text")):
                raise ValueError("复合水印只读")
            put(mark,"Text",_text(text))
        value=mark.findtext("Text","").replace("]A","]")
        on=mark.get("valid","false")=="true"
        if on and not read and not value:
            raise ValueError("启用水印需要文字")
        fine=mark.find("color/FineColor")
        return dict(watermark=dict(text=value,enabled=on,font_size=mark.get("fontSize"),
                                   color=fine.get("color") if fine is not None else None))
    return _work(viewlet,None,"WatermarkAttr",read,edit,output_viewlet,dry_run,expected_source_sha256)


TOOLS=(fr_set_print_settings,fr_set_header_footer,fr_set_watermark)