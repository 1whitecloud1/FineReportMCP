"""Build or amend a single-sheet writeback form in a private workspace."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any
import re

from lxml import etree as X

from . import cell_rules, cell_widgets, production_pages as pages
from .cell_io import CPT, address, boolean, child, drop, formula, keys, named, put
from .column_tools import _validate_candidate
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .cpt_changes import source
from .storage import publish, unique
from .transactions import _staging
from .writeback_audit import risks
from .writeback_checks import review
from .writeback_edit import patch_sheet
from .writeback_tools import _no_execution
from .xml_engine import parse_a1

EVENTS = {"stopedit","afteredit","beforeedit","statechange","valuechange","afterinit","click"}
PAGE = {"afterappend","afterdelete","afterload","beforeverifywrite","afterwrite","beforewrite","writesuccess","writefailure","afterverifywrite"}


def _list(spec, key):
    items = spec.get(key, [])
    if not isinstance(items,list) or len(items)>256:
        raise ValueError(key+" 应为数组，最多 256 项")
    return items


def _event(doc, item):
    keys(item,{"coord","event","js","replace","remove","page"},"事件")
    event = named(item.get('event'))
    page = item.get('page',False)
    boolean(page)
    allowed = PAGE if page else EVENTS
    if event not in allowed:
        raise ValueError("event 可选 "+"、".join(sorted(allowed)))
    if page:
        if 'coord' in item:
            raise ValueError("页面事件不传 coord")
        host = child(child(doc.root,"ReportWebAttr"),"WebWriteContent")
    else:
        c = doc.cell(item.get('coord'))
        host = unique(c.findall("Widget"),"事件目标需要已有的唯一单元格控件")
    if not page:
        kind=cell_widgets.widget_kind(host)
        editors={"number","text","textarea","combo","combo_check","tree_combo"}
        toggles={"checkbox","checkbox_group","radio"}
        if event=="valuechange" and kind in toggles:
            event="statechange"
        if event=="valuechange" and kind in editors | {"date"}:
            # Editors do not emit the label widget's valuechange event. Install a
            # paired, value-sensitive listener, never an inert event declaration.
            first="afterinit" if kind=="date" else "beforeedit"
            second="afteredit"
            marker="// MCP valuechange "
            body=item.get('js')
            if not item.get('remove') and (not isinstance(body,str) or not body.strip()):
                raise ValueError("valuechange 需要非空 js")
            if item.get("remove") and "js" in item:
                raise ValueError("移除事件不传 js")
            for actual,script in ((first,"this._mcpOriginal=String(this.getValue());"),
                    (second,"var v=String(this.getValue()); if(v!==this._mcpOriginal){this._mcpOriginal=v;\n"+str(body)+"\n}")):
                old=host.find(f"Listener[@event='{actual}']/JavaScript/Content")
                if old is not None and not (old.text or "").strip().startswith(marker):
                    raise ValueError(f"valuechange 需要 {actual}，请先核对已有事件，避免覆盖")
                change=dict(item,event=actual)
                if not item.get("remove"):
                    change['js']=marker+actual+"\n"+script
                _event(doc,change)
            return
        if ((event=="statechange" and kind not in toggles)
                or (event in ("stopedit","afteredit") and kind not in editors | {"date"})
                or (event=="beforeedit" and kind not in editors)
                or (event=="valuechange" and not host.get('class','').endswith(".Label"))):
            raise ValueError(f"{kind} 不支持 {event}，编辑控件用 stopedit，按钮用 click")
    old = host.findall(f"Listener[@event='{event}']")
    remove = item.get("remove",False)
    replace = item.get("replace",False)
    boolean(remove)
    boolean(replace)
    if remove and ('js' in item or not old):
        raise ValueError("remove 只能删除已存在的事件，不传 js")
    if old:
        if not (replace or remove):
            raise ValueError(event+" 已存在，核对后传 replace=true")
        node=unique(old,"同名事件")
        if node.find('.//Parameter') is not None or [x.tag for x in node]!=['JavaScript']:
            raise ValueError('已有事件含参数或自定义动作，请保留')
        host.remove(node)
    if not remove:
        js=item.get("js")
        if not isinstance(js,str) or not js.strip() or len(js)>32000:
            raise ValueError('js 需要 1–32000 字符')
        cell_rules._check_js(doc,js)
        node=X.SubElement(host,"Listener",event=event)
        action=X.SubElement(node,"JavaScript",{"class":"com.fr.js.JavaScriptImpl"})
        X.SubElement(action,'Parameters')
        put(action,"Content",js)


def fr_set_cell_event(viewlet: str, coord: str, event: str, js: str | None=None, sheet: str | None=None,
                      replace: bool=False, remove: bool=False, output_viewlet: str | None=None,
                      dry_run: bool=True, expected_source_sha256: str | None=None) -> dict:
    """给已有单元格控件绑定 stopedit 编辑结束、afteredit、beforeedit、valuechange、statechange、afterinit、click。编辑控件的 valuechange 自动转换为前值记录和 afteredit 比较，复选类用 statechange。js 为事件体。已有事件需 replace=true，删除用 remove=true 且不传 js。默认只预检。"""
    item=dict(coord=coord,event=event,replace=replace,remove=remove)
    if js is not None:
        item["js"]=js
    return fr_build_writeback(output_viewlet,{"events":[item]},viewlet=viewlet,sheet=sheet,
                              dry_run=dry_run,expected_source_sha256=expected_source_sha256)


def _readonly(doc, item):
    keys(item,{"coord","when"},"readonly")
    c=doc.cell(item.get("coord"))
    w=unique(c.findall("Widget"),"条件只读需要控件")
    rules=child(c,"HighlightList")
    key="MCP_ReadOnly"
    for n in rules.findall("Highlight"):
        if n.findtext("Name","").strip()==key:
            raise ValueError("该格已有 MCP_ReadOnly 规则")
    h=X.SubElement(rules,"Highlight",{"class":cell_rules.PREFIX+"DefaultHighlight"})
    put(h,"Name",key)
    h.append(cell_rules._condition(item.get("when")))
    action=X.SubElement(h,"HighlightAction",{"class":cell_rules.PREFIX+"WidgetHighlightAction"})
    locked=deepcopy(w)
    drop(locked,"Listener","WidgetName")
    child(locked,"WidgetAttr").set("disabled","true")
    action.append(locked)


def _link(doc,item):
    keys(item,{"coord","clear","replace"},"linkages")
    ref=address(item.get("coord"))
    _,row=parse_a1(ref)
    cols=[]
    for name in _list(item,"clear"):
        x,y=parse_a1(address(name))
        if y!=row or x==parse_a1(ref)[0] or x in cols:
            raise ValueError("clear 只能指向同行的其他输入格且不可重复")
        if doc.cell(name).find("Widget") is None:
            raise ValueError("联动清空目标必须是输入格")
        cols.append(x)
    if not cols:
        raise ValueError("缺少 clear 依赖格")
    first="this._mcpBefore=String(this.getValue());"
    code=("if(this._mcpBefore!==undefined && this._mcpBefore!==String(this.getValue())){"
          "var r=FR.cellStr2ColumnRow(this.options.location).row;"+
          "".join(f'_g().setCellValue(0,{x},r,"");' for x in cols)+"}this._mcpBefore=String(this.getValue());")
    for event,js in (("beforeedit",first),("stopedit",code)):
        _event(doc,dict(coord=ref,event=event,js=js,replace=item.get('replace',False)))


def _ids(doc,spec):
    keys(spec,{"anchor","coord","max_cell","replace"},"row_key")
    ref,anchor,seed=(address(spec.get(k)) for k in ("coord","anchor","max_cell"))
    x,y=parse_a1(ref)
    if parse_a1(anchor)[1]!=y or parse_a1(seed)[1]>=y or anchor==ref:
        raise ValueError("row_key 的键格与扩展格必须同行，最大键格在明细之前")
    doc.cell(seed)
    doc.cell(ref)
    if doc.cell(anchor).find("Expand[@dir='0']") is None:
        raise ValueError("row_key.anchor 需纵向扩展")
    widget=unique(doc.cell(anchor).findall("Widget/WidgetName"),"扩展控件名").get("name")
    if (not re.fullmatch(r'[A-Za-z_]\w{0,63}',widget or '') or
            sum(n.get("name")==widget for n in doc.root.iter("WidgetName"))!=1):
        raise ValueError("请为 row_key.anchor 控件指定唯一英文名称")
    # Store only a monotonic high-water mark on the live pane. Never renumber existing records.
    for event in ('afterload','afterappend'):
        code="""var p=_g(), ws=p.getWidgetsByName('%s'), seed=p.getCellValue('%s'), max=Number(seed);
if(seed==null||String(seed).trim()===''||!isFinite(max)||max<0||Math.floor(max)!==max){throw Error('无法取得历史最大行号');}
var used={}, missing=[];
ws.forEach(function(w){
 var r=FR.cellStr2ColumnRow(w.options.location).row, id=p.getCellValue(0,%d,r);
 if(id==null||id===''){missing.push(r);return;}
 if(!/^[1-9][0-9]*$/.test(String(id))||used[id]){throw Error('明细行号无效或重复');}
 used[id]=true; max=Math.max(max,Number(id));
});
max=Math.max(max,%s);
missing.forEach(function(r){if(max>=999999999){throw Error('行号超限');}p.setCellValue(0,%d,r,++max);});
p._mcpRowMax=max;"""%(widget,seed,x,"0" if event=="afterload" else "p._mcpRowMax||0",x)
        _event(doc,dict(page=True,event=event,js=code,replace=spec.get("replace",False)))


def _configure(doc, form, catalog, relations):
    keys(form,{"behavior","widgets","formulas","events","readonly","linkages","row_key","row_buttons","toolbar","normalize","clear_when_zero",
               "submitters","order","validators","unload_check"},"form")
    for n,item in enumerate(_list(form,"widgets")):
        keys(item,{"coord","widget_type","options","replace","dictionary"},f"widgets[{n}]")
        coord=item.get("coord")
        cell_widgets.configure_widget(doc,coord,item.get("widget_type"),item.get("options"),item.get("replace",False))
        if 'dictionary' in item:
            cell_widgets.configure_dictionary(doc,coord,item['dictionary'])
    for item in _list(form,"formulas"):
        keys(item,{"coord","formula","parent","replace"},"formulas")
        c=doc.cell(item.get("coord"),True)
        boolean(item.get("replace",False))
        if c.find('Widget') is not None or (c.find('O') is not None and not item.get('replace')):
            raise ValueError("公式仅可写空格，替换已有值需 replace=true，不能覆盖控件")
        drop(c,'O')
        obj=X.Element('O',{'t':'XMLable','class':'com.fr.base.Formula'})
        put(obj,"Attributes",formula(item.get("formula"),"公式"))
        c.insert(0,obj)
        if "parent" in item:
            parent=address(item["parent"])
            if doc.cell(parent) is c:
                raise ValueError('公式不可引用自身为父格')
            child(c,"Expand").attrib.update(dict(leftParentDefault="false",left=parent))
    if "row_buttons" in form:
        pages._buttons(doc.cells,form["row_buttons"])
    if "toolbar" in form or "unload_check" in form:
        web=child(child(doc.root,"ReportWebAttr"),"WebWriteContent")
        if "toolbar" in form:
            pages._toolbar(web,form["toolbar"])
        if "unload_check" in form:
            child(web,"UnloadCheck").set("check",boolean(form["unload_check"]))
    for item in _list(form,"events"):
        _event(doc,item)
    for item in _list(form,"linkages"):
        _link(doc,item)
    for ref in _list(form,"normalize"):
        ref=address(ref)
        widget=doc.cell(ref).find('Widget')
        if widget is None or not widget.get('class','').endswith(('.TextEditor','.TextArea')):
            raise ValueError('normalize 需要文本控件 '+ref)
        _event(doc,dict(coord=ref,event='stopedit',js=(
            "var v=this.getValue(); if(v!=null){var s=String(v).trim().toUpperCase();"
            "if(s!==String(v)){this.setValue(s);}}")))
    for item in _list(form,'clear_when_zero'):
        keys(item,{'coord','clear'},'clear_when_zero')
        ref=address(item.get('coord'))
        col,row=parse_a1(ref)
        parts=[]
        for name in _list(item,'clear'):
            x,y=parse_a1(address(name))
            if x==col or y!=row or doc.cell(name).find('Widget') is None:
                raise ValueError('清零时只能清理同行的其他输入格')
            parts.append(f'_g().setCellValue(0,{x},r,"");')
        if not parts or len(doc.root.findall('Report'))!=1:
            raise ValueError('清零联动需要单工作表和非空 clear')
        _event(doc,dict(coord=ref,event='stopedit',js=(
            "var v=this.getValue();if(v!=null && String(v).trim()!=='' && Number(v)===0){"
            "var r=FR.cellStr2ColumnRow(this.options.location).row;"+''.join(parts)+"}")))
    if "row_key" in form:
        if len(doc.root.findall('Report'))!=1:
            raise ValueError('自动行键目前仅支持单工作表')
        _ids(doc,form["row_key"])
    for item in _list(form,"readonly"):
        _readonly(doc,item)
    changes={k:form[k] for k in ('submitters','order','validators') if k in form}
    if changes:
        if not catalog:
            raise ValueError('配置提交器和校验器需要 catalog')
        _no_execution(changes)
        patch_sheet(child(doc.report,'ReportWriteAttr'),doc.report,dict(sheet=doc.sheet,**changes))
    if 'behavior' in form:
        from .form_native import configure
        configure(doc,form['behavior'])
    report=review(doc.root,catalog,relations)
    if not report['passed']:
        raise ValueError("填报失败 "+str((report['issues']+[m for s in report['sheets'] for m in s['issues']])[:4]))
    return report


def fr_build_writeback(output_viewlet: str | None, form: dict[str,Any], viewlet: str | None=None,
                       spec: dict[str,Any] | None=None, sheet: str | None=None,
                       catalog: list[dict[str,Any]] | None=None, relations: list[dict[str,Any]] | None=None,
                       dry_run: bool=True, expected_source_sha256: str | None=None) -> dict:
    """原子构建主从填报，默认预检。新建传 fr_build_cpt 的 spec，修改传 viewlet，二选一。form.behavior 可批量设插行继承、隐藏、过滤、面板和动态提示，见 fr_configure_form_behavior。form 可传 normalize:["D6"] 在结束编辑时去除首尾空格并转大写，clear_when_zero:[{coord:"H6",clear:["M6"]}] 同行清零联动。两者不覆盖既有 stopedit。支持 widgets:[{coord,widget_type,options?,dictionary?,replace?}]、formulas:[{coord,formula,parent?,replace?}]、events:[{coord,event,js,replace?} 或 {page:true,event,js}]、readonly:[{coord,when:{formula}}]、linkages:[{coord,clear:["D6","G6"]}]、row_key:{anchor:"B6",coord:"P6",max_cell:"B4"}、row_buttons:[{action:"append"或"delete",coord,target}]、toolbar:{submit:true,verify:true}、unload_check、submitters/order/validators 同 fr_set_writeback。主从请传 catalog 和 relations。只另存一个 CPT，不执行提交。"""
    from .server import fr_build_cpt
    from .xml_engine import next_version_viewlet
    try:
        boolean(dry_run)
        if (viewlet is None)==(spec is None):
            raise ValueError("viewlet 和 spec 只能指定一项")
        cfg=Settings.load()
        meta={}
        if viewlet is not None:
            cfg,src,raw,_,meta=source(viewlet)
            if expected_source_sha256 is not None and expected_source_sha256!=meta["source_sha256"]:
                return dict(ok=False,status="blocked",code="P002",error="源版本已改变")
            output_viewlet=output_viewlet or next_version_viewlet(meta["source_viewlet"],cfg.reportlets_dir)
        elif expected_source_sha256 is not None:
            raise ValueError("新建无需源哈希")
        dst=resolve_viewlet_path(named(output_viewlet),cfg)
        if dst.suffix.lower()!='.cpt' or dst.exists() or dst.is_symlink():
            return dict(ok=False,status='blocked',code='P001',error='仅允许另存全新 CPT')
        with _staging(cfg) as stage:
            if viewlet is not None:
                (stage.reportlets_dir/"base.cpt").write_bytes(raw)
            else:
                built=fr_build_cpt("base.cpt",spec)
                if not built.get("ok"):
                    raise ValueError("spec 建表失败，请用 fr_build_cpt 预检")
            doc=CPT("base.cpt",sheet)
            report=_configure(doc,form,catalog,relations)
            findings=risks(doc.root)
            if any(f['level']=='FAIL' for f in findings):
                return dict(ok=False,status='blocked',code='W001',error="存在填报业务风险",business_risks=findings)
            from .chart_model import resource_conflicts
            if viewlet is not None and resource_conflicts(doc.root,cfg,src,dst):
                raise ValueError("另存后图表资源不可用")
            data,validation=_validate_candidate(doc.root,dst,cfg)
            if not validation["passed"]:
                return dict(ok=False,status="blocked",code="V001",validation=validation,error="候选模板检查未通过")
            result=dict(ok=True,status="passed",dry_run=dry_run,**meta,writeback=report,
                        business_risks=findings,submit_executed=False,changed=sorted(form),
                        warnings=list(dict.fromkeys(doc.warnings+report["warnings"])),
                        output_sha256=sha256(data).hexdigest(),preview="not_verified")
        if viewlet is not None and (resolve_viewlet_path(viewlet,cfg,must_exist=True)!=src or src.read_bytes()!=raw):
            return dict(ok=False,status='blocked',code='P002',error='源文件在操作期间改变')
        if not dry_run:
            if resolve_viewlet_path(output_viewlet,cfg)!=dst:
                raise ValueError('目标位置已变更')
            publish(dst,data)
            result.update(output_viewlet=to_viewlet_relpath(dst,cfg),bytes_written=len(data))
        return result
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        return dict(ok=False,status="blocked",code="W001",error=str(exc)[:500],submit_executed=False)
