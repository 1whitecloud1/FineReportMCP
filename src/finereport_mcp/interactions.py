"""Typed FVS event commands. Legacy actions and extension payloads are never deserialized as code."""
from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import urlsplit
from zipfile import BadZipFile
import re

from . import fvs_graph as graph, fvs_io as io, fvs_tables
from .cell_io import boolean, keys, named, number
from .cpt_changes import Conflict
from .storage import unique

KNOWN={"widgetLink","visibleControl","jumpStory","webPage","webPagePopover"}
TRIGGERS={"CLICK","MOUNTED","EDIT_FINISH","CAROUSEL"}


def _record(source,kind,event,actions,warnings):
    rendered=[]
    for action in actions:
        typ=action.get("type","unknown")
        body=action.get("body",action)
        item=dict(id=action.get("id"),type=typ,enabled=action.get("enabled",True))
        if typ not in KNOWN or action.get("condition") is not None or not isinstance(body,dict):
            item["read_only"]=True
            warnings.append("保留只读动作："+str(typ))
        elif typ=="widgetLink":
            item["widgets"]=[v.get("id") if isinstance(v,dict) else v for v in body.get("widgets",[])]
            item["is_all"]=body.get("isAll",False)
            item["parameters"]=[dict(name=p.get("name"),type=p.get("type"),
                                field=p.get("value") if p.get("type")=="field" else None)
                                for p in body.get("parameters",[]) if isinstance(p,dict)]
        elif typ=="jumpStory":
            item["page"]=body.get("storyId")
        elif typ=="visibleControl":
            item["visibility"]=[dict(action=v.get("actionType"),page=c.get("type"),
                                 widgets=c.get("value",{}).get("checked",[]))
                                 for v in body.get("visibleData",[]) for c in v.get("visibleConfigData",[])]
        else:
            item["path_type"]=(body.get("url") or {}).get("pathType")
        rendered.append(item)
    return dict(widget=source,origin=kind,id=event.get("id"),trigger=event.get("trigger",event.get("type")),
                enabled=event.get("enabled",True),actions=rendered)


def inspect(g,widgets):
    warnings=[]
    entries=[]
    tables=[]
    triggers=[]
    for w in widgets:
        owner=w["id"]
        for group in w.get("widgetEvents",[]):
            for e in group.get("events",[]):
                entries.append(_record(owner,"widgetEvents",e,e.get("actions",[]),warnings))
        for event in w.get("events",[]):
            entries.append(_record(owner,"events",event,event.get("actions",[]),warnings))
        if w.get("actions"):
            entries.append(_record(owner,"actions",{},w["actions"],warnings))
        for tr in w.get("triggers",[]):
            triggers.append(dict(widget=owner,trigger=tr.get("value"),
                                 fields=[f.get("value") for f in tr.get("fields",[]) if isinstance(f,dict)]))
        if w.get("type") in ("d-workbook","d-workbook-x"):
            try:
                tables.append(fvs_tables.describe(g,w))
            except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:
                warnings.append(f"表格 {owner} 只读：{exc}")
                tables.append(dict(id=owner,read_only=True))
    store=g.board.store
    selected={w["id"] for w in widgets}
    return dict(events=entries,triggers=triggers,tables=tables,
                counts=dict(Counter(a["type"] for e in entries for a in e["actions"])),
                references=[e for e in g.events if e["owner"] in selected or e["target"] in selected],
                refresh=store.get("refreshConfig",{}),pagination=store.get("previewConfig",{}),
                widget_refresh={w["id"]:w["refresh"] for w in widgets if "refresh" in w},
                warnings=list(dict.fromkeys(warnings)))


def fr_inspect_fvs_events(viewlet:str, page:str|None=None, widget:str|None=None) -> dict:
    """读取大屏新旧事件、触发源、参数、引用、刷新、轮播、.ec 表格摘要。未知动作只读，不回显脚本和 URL。"""
    _,_,b,meta=io.read(viewlet)
    g=graph.Index(b,diagnose_events=True)
    widgets=list(g.widgets.values()) if page is None and widget is None else graph.page(b,page)["widgets"]
    if widget is not None:
        widgets=[graph.widget(graph.page(b,page),widget)]
    result=inspect(g,widgets)
    if g.broken_events:
        result["warnings"].append("F002：存在悬空事件引用，仅可读取，禁止改写。")
    return dict(ok=True,preview="not_verified",references_valid=not g.broken_events,
                broken_references=g.broken_events,**meta,**result)


def _mapping(g,source,mapping):
    if not isinstance(mapping,dict) or not 1<=len(mapping)<=32:
        raise ValueError("mapping 要求 1 至 32 个源字段到目标参数的映射")
    fields=g.source_fields(source)
    roles=g.chart_roles(source["id"])
    params=[]
    for k,v in mapping.items():
        if named(k) not in fields or not re.fullmatch(r"[^\W\d]\w{0,63}",named(v)):
            raise ValueError("源字段不在可证实的组件绑定中或参数名无效")
        matched=[role for role,column in roles.items() if column==k]
        if len(matched)>1:
            raise ValueError("同名字段同时绑定分类和系列，无法确定点击角色")
        params.append(dict(type="field",name=v,value=matched[0] if matched else k))
    if len({p["name"].casefold() for p in params})!=len(params):
        raise ValueError("目标参数重复")
    return params


def _compile(g,page,src,spec):
    if not isinstance(spec,dict):
        raise ValueError("每个动作必须是对象")
    kind=spec.get("type")
    if kind=="jump":
        keys(spec,{"type","page"})
        target=graph.page(g.board,named(spec.get("page")))
        typ,body="jumpStory",dict(storyId=target["id"])
    elif kind in ("hide","show","link"):
        keys(spec,{"type","widget","mapping"} if kind=="link" else {"type","widget"})
        target=graph.widget(page,spec.get("widget"))
        if kind=="link":
            if target is src:
                raise ValueError("不能联动自身")
            typ="widgetLink"
            body=dict(isAll=False,widgets=[target["id"]],parameters=_mapping(g,src,spec.get("mapping")))
        else:
            typ="visibleControl"
            body=dict(visibleData=[dict(targetType="widget",actionType="visible" if kind=="show" else "hidden",
                      visibleConfigData=[dict(type=page["id"],value=dict(checked=[target["id"]],halfChecked=[]))])])
    elif kind in ("url","popup"):
        keys(spec,{"type","url","width","height"} if kind=="popup" else {"type","url"})
        url=named(spec.get("url"))
        parsed=urlsplit(url)
        if (parsed.scheme!="https" or not parsed.hostname or parsed.username is not None or
                parsed.password is not None or parsed.query or parsed.fragment or len(url)>2048 or
                any(c in url for c in "\\ <>{}") or parsed.port not in (None,443)):
            raise ValueError("仅支持不含身份信息、查询串、占位符的 HTTPS 链接")
        typ="webPagePopover" if kind=="popup" else "webPage"
        body=dict(url=dict(value=url,pathType="url"),actionType="_dialog" if kind=="popup" else "_blank",
                  width=number(spec.get("width",800),100,8192,integer=True),
                  height=number(spec.get("height",600),100,8192,integer=True),parameters=[])
        if kind=="popup":
            body["dialogType"]="center"
    else:
        raise ValueError("仅支持 link、jump、show、hide、url、popup")
    return dict(id=graph.uid(),type=typ,name=kind,enabled=True,condition=None,body=body)


def _change(g,page,w,action,event_id,actions,order,trigger,enabled):
    if action not in ("add","delete","reorder","enable"):
        raise ValueError("事件操作应为 add、delete、reorder 或 enable")
    if (action=="add")!=(actions is not None) or (action=="reorder")!=(order is not None) or (
            action=="enable")!=(enabled is not None):
        raise ValueError("动作与所给字段不匹配")
    groups=w.setdefault("widgetEvents",[])
    if action=="add":
        if event_id is not None or not isinstance(actions,list) or not 1<=len(actions)<=32 or trigger not in TRIGGERS:
            raise ValueError("需要 1 至 32 个结构化动作及有效触发类型；新增 ID 自动分配")
        if trigger=="CAROUSEL" and w.get("type") not in ("d-slideshow","d-chart-CAROUSEL_CATALOG"):
            raise ValueError("该组件不支持轮播事件")
        if trigger=="EDIT_FINISH" and w.get("widgetType")!="controller":
            raise ValueError("仅控件支持编辑结束事件")
        choices=[v for v in groups if v.get("target")==""]
        if not choices:
            if groups:
                raise ValueError("特殊触发区域仅可在设计器编辑")
            choices=[dict(target="",events=[])]
            groups.extend(choices)
        group=unique(choices,"触发区")
        event=dict(id=graph.uid(),trigger=trigger,mode="selective",enabled=True,name=trigger,
                   actions=[_compile(g,page,w,a) for a in actions])
        group["events"].append(event)
        return event
    group,event=unique(((gr,e) for gr in groups for e in gr.get("events",[]) if e.get("id")==named(event_id)),"事件")
    old=event["actions"]
    if any(a.get("type") not in KNOWN or a.get("condition") is not None for a in old):
        raise ValueError("动作中含脚本、扩展或条件，整个事件只读")
    if action=="delete":
        group["events"].remove(event)
    elif action=="enable":
        boolean(enabled)
        event["enabled"]=enabled
    elif action=="reorder":
        by_id={a["id"]:a for a in old}
        if len(old)!=len(by_id) or len(old)!=len(order) or set(order)!=set(by_id):
            raise ValueError("请完整列出每个动作 ID 且不得重复")
        old[:]=[by_id[i] for i in order]
    return event


def _save(viewlet,output,dry,expected,change,*,linkage_defaults=None):
    result=io.save(viewlet,output,dry,expected,change,linkage_defaults=linkage_defaults)
    if result.get("ok"):
        result["preview"]="not_verified"
        result["next_action"]="授权后请用 fr_validate_fvs_interactions(preview=true) 检查 HTML，实测点击请用 fr_test_fvs_interactions(run_browser=true)。"
    return result


def fr_manage_fvs_events(viewlet:str, widget:str, action:str="inspect", event_id:str|None=None,
                         actions:list[dict[str,Any]]|None=None, order:list[str]|None=None,
                         trigger:str="CLICK",enabled:bool|None=None,page:str|None=None,
                         output_viewlet:str|None=None,dry_run:bool=False,expected_source_sha256:str|None=None) -> dict:
    """检查或 add、enable、reorder、delete 事件。新增 actions 为 link/jump/show/hide/url/popup；按完整动作 ID 排序。"""
    if action=="inspect":
        if any(v is not None for v in (event_id,actions,order,enabled,output_viewlet)):
            raise ValueError("检查不接收写入字段")
        return fr_inspect_fvs_events(viewlet,page,widget)
    def change(b,g):
        p=graph.page(b,page)
        w=graph.widget(p,widget)
        e=_change(g,p,w,action,event_id,actions,order,trigger,enabled)
        return dict(action="events",widget=w["id"],changed_pages=[p["id"]],event=e["id"],operation=action,
                    actions=[a["id"] for a in e["actions"]])
    return _save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def _linkage_defaults(board, defaults):
    """FineVis reads the initial value from the template, not just the EC filter."""
    from lxml import etree as xml
    if not defaults:
        return
    groups=board.store.get("parameterConfigs")
    buckets=board.root.findall("Parameters")
    if (not isinstance(groups,list) or not groups or len(buckets)!=1 or
            any(not isinstance(g,list) or not all(isinstance(p,dict) for p in g) for g in groups)):
        raise ValueError("模板参数结构不明确，请在设计器核对首屏参数")
    bucket=buckets[0]
    for name,value in defaults.items():
        if not name.strip() or len(value)>1024 or value.lstrip().startswith(("=", "${")):
            raise ValueError("filter_defaults 只接受普通文本值，不能用公式")
        nodes=[p for p in bucket.findall("Parameter")
               if (p.find("Attributes") is not None and p.find("Attributes").get("name","").casefold()==name.casefold())]
        entries=[p for g in groups for p in g if str(p.get("name","")).casefold()==name.casefold()]
        if nodes or entries:
            if (len(nodes)==len(entries)==1 and nodes[0].find("Attributes").get("name")==name and
                    nodes[0].find("O") is not None and not nodes[0].find("O").attrib and
                    len(nodes[0].find("O"))==0 and (nodes[0].findtext("O") or "")==value and
                    all(entries[0].get(k)==v for k,v in dict(name=name,type="string",value=value).items())):
                continue
            raise ValueError("filter_defaults 与已有模板参数冲突，未覆盖。请核对参数 "+name)
        node=xml.SubElement(bucket,"Parameter")
        xml.SubElement(node,"Attributes",name=name)
        xml.SubElement(node,"O").text=xml.CDATA(value)
        groups[0].append(dict(name=name,type="string",value=value))


def fr_set_fvs_linkage(viewlet:str, source:str, target:str, mapping:dict[str,str], filters:dict[str,str]|None=None,
                       page:str|None=None,output_viewlet:str|None=None,dry_run:bool=False,
                       expected_source_sha256:str|None=None,filter_defaults:dict[str,str]|None=None) -> dict:
    """点击 source 将 mapping 源列传入 target 参数，原生图表分类和系列自动转 CATEGORY/SERIES。
    filters 为 .ec 目标列到参数的等值筛选，可用 filter_defaults 为筛选参数设置模板级首屏默认文本值，同时作用于同名参数。已有值冲突时拒绝，不覆盖已有条件。"""
    def change(b,g):
        if filter_defaults is not None and (not filters or not isinstance(filter_defaults,dict)
                or not set(filter_defaults)<=set(filters.values()) or any(not isinstance(v,str) for v in filter_defaults.values())):
            raise ValueError("filter_defaults 只能指定 filters 使用的参数名和默认文本值")
        p=graph.page(b,page)
        w,dst=graph.widget(p,source),graph.widget(p,target)
        e=_change(g,p,w,"add",None,[dict(type="link",widget=target,mapping=mapping)],None,"CLICK",None)
        entry=None
        if filters is not None:
            entry=fvs_tables.edit(g,dst,filters=filters,mapping=mapping,filter_defaults=filter_defaults)
        return dict(action="linkage",widget=w["id"],target=dst["id"],event=e["id"],ec_entry=entry,
                    changed_pages=[p["id"]])
    return _save(viewlet,output_viewlet,dry_run,expected_source_sha256,change,linkage_defaults=filter_defaults)


def fr_set_fvs_refresh(viewlet:str, enabled:bool, interval_seconds:int=6, widget:str|None=None,
                       page:str|None=None,output_viewlet:str|None=None,dry_run:bool=False,
                       expected_source_sha256:str|None=None) -> dict:
    """设置全局或单组件刷新间隔（秒），不会清除其他定时器。"""
    def change(b,g):
        boolean(enabled)
        number(interval_seconds,1,86400,integer=True)
        if widget is None:
            if page is not None:
                raise ValueError("全局刷新不接受 page")
            config=b.store.setdefault("refreshConfig",{})
            config["enabled"]=enabled
            config.setdefault("interval",{}).update(value=interval_seconds,type="second")
            return dict(action="refresh")
        p=graph.page(b,page)
        w=graph.widget(p,widget)
        w.setdefault("refresh",{}).update(open=enabled,interval=interval_seconds)
        return dict(action="widget_refresh",widget=w["id"],changed_pages=[p["id"]])
    return _save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_set_fvs_pagination(viewlet:str, autoplay:bool, interval_seconds:int=10, loop:bool=True,
                          output_viewlet:str|None=None,dry_run:bool=False,expected_source_sha256:str|None=None) -> dict:
    """设置 FVS 页面轮播、间隔与循环。表格翻页按钮使用 fr_edit_fvs_table。"""
    def change(b,g):
        boolean(autoplay)
        boolean(loop)
        number(interval_seconds,1,86400,integer=True)
        b.store.setdefault("previewConfig",{}).update(autoplay=autoplay,autoplaySpeed=interval_seconds,loop=loop)
        return dict(action="pagination")
    return _save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_edit_fvs_table(viewlet:str, widget:str, dataset:str|None=None, columns:list[dict[str,Any]]|None=None,
                      pagination:bool|None=None,style:dict[str,Any]|None=None,page:str|None=None,
                      output_viewlet:str|None=None,dry_run:bool=False,expected_source_sha256:str|None=None,
                      page_rows:int|None=None,fit_mode:str|None=None) -> dict:
    """默认读取表格。两行等宽 .ec 可配置 dataset、columns（field/title/width/visible）、pagination。
    pagination 只控制工具栏。固定行数请传 page_rows，自动设置 A2 行后分页、重复首行和宽度铺满。fit_mode 可用 width、none、both、height。
    style 支持 font_name、font_size、bold、color、align、row_height 像素、header（color/background/bold/font_size）和 formats（字段名映射 integer/decimal）。"""
    if all(v is None for v in (dataset,columns,pagination,style,page_rows,fit_mode)):
        if output_viewlet is not None:
            raise ValueError("缺少写入字段")
        _,_,b,meta=io.read(viewlet)
        return dict(ok=True,**meta,table=fvs_tables.describe(graph.Index(b),graph.widget(graph.page(b,page),widget)))
    def change(b,g):
        p=graph.page(b,page)
        w=graph.widget(p,widget)
        entry=fvs_tables.edit(g,w,dataset=dataset,columns=columns,pagination=pagination,style=style,
                              page_rows=page_rows,fit_mode=fit_mode)
        if columns is not None:
            g.check_link_fields(w["id"])
        return dict(action="table",widget=w["id"],ec_entry=entry,changed_pages=[p["id"]],
                    fit_changed=fit_mode is not None or page_rows is not None)
    return _save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_validate_fvs_interactions(viewlet:str,preview:bool=False) -> dict:
    """检查事件图、私有表格、双存储及 SQL/JS。仅显式 preview=true 时请求 HTML，不能代替浏览器点击联调。"""
    try:
        boolean(preview)
        _,_,b,meta=io.read(viewlet)
        from .fvs_business import apply_business
        validation=apply_business(b,io.audit(b))
        details=fr_inspect_fvs_events(viewlet)
        if meta["source_sha256"]!=details["source_sha256"]:
            raise ValueError("检查期间源文件变化")
    except (ValueError,KeyError,TypeError,AttributeError,Conflict,OSError,BadZipFile,SyntaxError):
        return dict(ok=False,status="blocked",preview="not_verified",error="无法证明事件、引用或模板结构有效")
    ok=validation["passed"]
    status="not_verified"
    if preview and ok:
        from .preview_client import preview_check
        result=preview_check(viewlet,fmt="html")
        status="requires_login" if result.get("requires_login") or result.get("redirected_to_login") else (
               "passed" if result["ok"] else "service_error")
        ok=status=="passed"
    return dict(ok=ok,status="passed" if ok else "blocked",validation=validation,preview=status,
                browser_interaction="not_verified",next_action="用 fr_test_fvs_interactions(run_browser=true) 实测分类、翻页与回切" if ok else "先修复 validation 中的阻断",references=details["references"],warnings=details["warnings"],**meta)


TOOLS=(fr_inspect_fvs_events,fr_manage_fvs_events,fr_set_fvs_linkage,fr_set_fvs_refresh,fr_set_fvs_pagination,
       fr_edit_fvs_table,fr_validate_fvs_interactions)
