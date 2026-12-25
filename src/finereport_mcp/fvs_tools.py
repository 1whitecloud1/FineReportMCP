"""Page, widget, layout and asset interfaces for FineReport Duchamp/FVS."""
from __future__ import annotations

from typing import Any

from . import fvs_graph as graph
from . import fvs_io as io
from . import fvs_widgets as build
from .cell_io import boolean,named
from .cpt_changes import Conflict


def fr_create_blank_fvs(output_viewlet: str,width: int=1920,height: int=1080,
                        page_name: str='首页',dry_run: bool=False) -> dict:
    """生成最小 FVS，含一个空白页、唯一模板与页面 ID。按原生 XML 和双存储回读，不覆盖现有目标。"""
    return io.save(None,output_viewlet,dry_run,None,lambda b,g:dict(action='create',page=b.pages[0]['id']),
                   create=lambda stem:io.blank(stem,width,height,page_name))


def _read(viewlet):
    cfg,src,b,meta=io.read(viewlet)
    idx=graph.Index(b)
    validation=b.validate()
    meta.update(index=idx.details(),warnings=validation['warnings'],preview='not_verified')
    if 'precomputeAttributes.json' in b.names:
        meta['warnings'].append('包含预计算信息，请在设计器中复核')
    return b,idx,meta


def fr_manage_fvs_pages(viewlet: str,action: str='inspect',page: str | None=None,name: str | None=None,
                        order: list[str] | None=None,output_viewlet: str | None=None,
                        dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """默认 inspect 返回页面、ID 与顺序。支持 add/copy/rename/reorder/delete，page 按 ID 或唯一名称，默认首页。"""
    if action=='inspect':
        if any(x is not None for x in (name,order,output_viewlet)):
            raise ValueError('只读检查不接收写入字段')
        b,g,meta=_read(viewlet)
        pages=b.store['stories'] if page is None else [graph.page(b,page)]
        return dict(ok=True,**meta,pages=[dict(id=p['id'],name=p.get('name'),index=b.store['stories'].index(p),
                    widgets=len(p['widgets']),ids=[w['id'] for w in p['widgets']]) for p in pages])
    def change(b,g):
        items=b.store['stories']
        result=dict(action=action,changed_pages=[])
        if action not in ('add','copy','rename','delete','reorder'):
            raise ValueError('页面 action 无效')
        if action in ('add','copy','rename'):
            graph.disambiguate(items,named(name))
        elif name is not None:
            raise ValueError('本操作不接受 name')
        if order is not None and action!='reorder':
            raise ValueError('只有 reorder 接收 order')
        if page is not None and action in ('reorder','add'):
            raise ValueError('新增或排序无需 page')
        active=b.store.get('currentStory',0)
        if type(active) is not int or not 0<=active<len(items):
            raise ValueError('当前页索引无效')
        current=items[active]
        if action=='reorder':
            if not isinstance(order,list) or len(order)!=len(items):
                raise ValueError('请列出全部页面 ID 或名称')
            chosen=[graph.page(b,k) for k in order]
            if len({p['id'] for p in chosen})!=len(items):
                raise ValueError('页面顺序中有重复项')
            items[:]=chosen
            result['order']=order
        elif action=='add':
            p=io.new_page(name)
            items.append(p)
            result['page']=p['id']
        else:
            p=graph.page(b,page)
            if action in ('rename','delete'):
                for path,value in graph.leaves(b.store):
                    if value==p['name'] and path[-1] in ('pageName','storyName','targetPageName'):
                        raise Conflict('F002','存在按名称引用的页面，不能静默改名或删除',path=path)
            if action=='copy':
                copied,remap=graph.clone(b,g,p,story=True)
                copied['name']=name
                items.insert(items.index(p)+1,copied)
                result.update(page=copied['id'],source_page=p['id'],remap=remap)
            elif action=='rename':
                result['changed_pages'].append(p['id'])
                result.update(page=p['id'],previous=p['name'],name=name)
                p['name']=name
            else:
                if len(items)==1:
                    raise ValueError('不能删除最后一页')
                ids=[p['id']]+[w['id'] for w in p['widgets']]
                impact=g.impact(ids)
                if impact['incoming']:
                    raise Conflict('F002','仍有跨页引用',references=impact)
                items.remove(p)
                graph.cleanup(b,g,ids)
                result.update(page=p['id'],references=impact,changed_pages=[p['id']])
        if 'currentStory' in b.store:
            b.store['currentStory']=items.index(current) if current in items else min(active,len(items)-1)
        return result
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_add_fvs_widget(viewlet: str,widget_type: str,name: str,content: dict[str,Any],page: str | None=None,
                      layout: dict[str,Any] | None=None,parent: str | None=None,output_viewlet: str | None=None,
                      dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """新增 title、rich_text、image、indicator、table、chart、query、query_button、tab。parent 支持组或标签页。
    indicator 的 content.data 传 dataset、category 和单项 values，content 可设 value_color、value_size、label_size、value_format(integer/decimal/auto)。
    chart 的 content 支持 chart_type、data、title、colors、legend_visible、reverse_category、axis_size、legend_size、text_color。单环图传 doughnut、分类和一个值，不填 series。"""
    def change(b,g):
        p=graph.page(b,page)
        ancestor=graph.widget(p,parent) if parent is not None else None
        w=build.add(b,p,widget_type,name,content,layout)
        if ancestor is not None:
            if ancestor['type'] not in ('d-group','d-tab-pane'):
                raise ValueError('父对象必须是组或标签页')
            w['parent']=ancestor['id']
            ancestor.setdefault('children',[]).append(w['id'])
        return dict(action='add_widget',changed_pages=[p['id']],widget=w['id'],type=w['type'],name=name,
                    children=w['children'])
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_delete_fvs_widget(viewlet: str,widget: str,page: str | None=None,cascade: bool=False,
                         output_viewlet: str | None=None,dry_run: bool=False,
                         expected_source_sha256: str | None=None) -> dict:
    """删除前列出页面、事件、图表、资源引用。组/Tab 须明确 cascade；外部入边一律阻止。"""
    def change(b,g):
        boolean(cascade)
        p=graph.page(b,page)
        w=graph.widget(p,widget)
        ids=g.tree(w['id'])
        impact=g.impact(ids)
        if impact['incoming'] or len(ids)>1 and not cascade:
            raise Conflict('F002','组件仍有外部引用或未确认级联删除',references=impact)
        if w.get('parent'):
            owner=g.widgets[w['parent']]
            if owner['type']=='d-slideshow':
                raise Conflict('F002','标签页请与所属 Tab 一同处理',references=impact)
            owner['children'].remove(w['id'])
        p['widgets'][:]=[a for a in p['widgets'] if a['id'] not in ids]
        graph.cleanup(b,g,ids)
        return dict(action='delete_widget',changed_pages=[p['id']],removed=ids,references=impact)
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_copy_fvs_widget(viewlet: str,widget: str,name: str,page: str | None=None,target_page: str | None=None,
                       layout: dict[str,Any] | None=None,output_viewlet: str | None=None,
                       dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """复制组件或整个组件树，重建 ID、子层级、事件与私有图表/表格，不共享可编辑配置。"""
    def change(b,g):
        origin=graph.page(b,page)
        to=origin if target_page is None else graph.page(b,target_page)
        w=graph.widget(origin,widget)
        graph.disambiguate(to['widgets'],named(name))
        if w['type']=='d-tab-pane':
            raise ValueError('请复制整个 Tab 容器')
        group=[g.widgets[id] for id in g.tree(w['id'])]
        copies,remap=graph.clone(b,g,group)
        top=copies[0]
        top['name']=name
        if w.get('parent'):
            if origin is not to:
                raise ValueError('跨页复制子组件需要复制其父容器')
            g.widgets[w['parent']]['children'].append(top['id'])
        for nested in copies[1:]:
            nested['name']=name+' · '+nested.get('name',nested['id'])
            graph.disambiguate(to['widgets'],nested['name'])
        if layout is not None:
            build.set_layout(top,layout)
        to['widgets'].extend(copies)
        return dict(action='copy_widget',changed_pages=[to['id']],widget=top['id'],remap=remap)
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def fr_manage_fvs_groups(viewlet: str,action: str,group: str,widgets: list[str] | None=None,
                         page: str | None=None,output_viewlet: str | None=None,
                         dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """group 创建普通分组；ungroup 拆分顶层普通组。相对坐标和父子关系一并变换。"""
    def change(b,g):
        p=graph.page(b,page)
        if action=='group' and isinstance(widgets,list):
            obj=build.group(p,[graph.widget(p,w) for w in widgets],named(group))
        elif action=='ungroup' and widgets is None:
            obj=graph.widget(p,group)
            build.ungroup(p,g,obj)
        else:
            raise ValueError('group 需 widgets，ungroup 不传 widgets')
        return dict(action=action,changed_pages=[p['id']],group=obj['id'],children=obj['children'])
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


def _set(viewlet,widget,fields,page,out,dry,expected,style):
    def change(b,g):
        p=graph.page(b,page)
        w=graph.widget(p,widget)
        (build.set_style if style else build.set_layout)(w,fields)
        return dict(action='style' if style else 'layout',changed_pages=[p['id']],widget=w['id'],fields=sorted(fields))
    return io.save(viewlet,out,dry,expected,change)


def fr_set_fvs_layout(viewlet: str,widget: str,layout: dict[str,Any],page: str | None=None,
                      output_viewlet: str | None=None,dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """设置 x、y、width、height、hide、lock、keep_ratio，不重置现有旋转/缩放。"""
    return _set(viewlet,widget,layout,page,output_viewlet,dry_run,expected_source_sha256,False)


def fr_set_fvs_style(viewlet: str,widget: str,style: dict[str,Any],page: str | None=None,
                     output_viewlet: str | None=None,dry_run: bool=False,
                     expected_source_sha256: str | None=None) -> dict:
    """配置 opacity、background、静态 text/run、标题 font_size/color/bold/align 或图片 fit。"""
    return _set(viewlet,widget,style,page,output_viewlet,dry_run,expected_source_sha256,True)


def fr_manage_fvs_resources(viewlet: str,action: str='inspect',resource: str | None=None,
                            image_base64: str | None=None,output_viewlet: str | None=None,
                            dry_run: bool=False,expected_source_sha256: str | None=None) -> dict:
    """inspect 列出资源、图表、事件引用；add_image 校验 Base64；delete 仅删除无引用的图片，不接受任意路径或 ZIP。"""
    if action=='inspect':
        if image_base64 is not None or output_viewlet is not None:
            raise ValueError('只读清单不接收写入字段')
        b,g,meta=_read(viewlet)
        if resource is not None and resource not in g.assets:
            raise ValueError('无对应资源 ID')
        assets=[dict(id=k,entry=graph.resource_file(v),kind=v.get('type'),references=g.resource_refs.get(k,[]))
                for k,v in sorted(g.assets.items()) if resource is None or resource==k]
        return dict(ok=True,**meta,resources=assets,configs=g.configs,charts=g.chart_refs,events=g.events)
    def change(b,g):
        if action=='add_image' and resource is None:
            id=build.add_image(b,image_base64)
            return dict(action=action,resource=id)
        if action!='delete' or image_base64 is not None:
            raise ValueError('请选择 add_image 或 delete，并只传对应参数')
        id=named(resource)
        if id not in g.assets:
            raise ValueError('无对应资源 ID')
        item=g.assets[id]
        entry=graph.resource_file(item)
        hits=g.resource_refs.get(id,[])
        if hits or not entry.lower().endswith(graph.IMAGES) or entry in g.configs.values():
            raise Conflict('F002','资源仍被引用或不是独立图片',references=hits)
        for k,other in g.assets.items():
            if k!=id and (graph.resource_file(other)==entry or any(True for _ in graph.referenced(other,{id,entry,'/'+entry}))):
                raise Conflict('F002','资源存在其他所有者',owner=k)
        source={k:v for k,v in b.store.items() if k!='resources'}
        if any(v in (entry,'/'+entry) for _,v in graph.leaves(source)):
            raise Conflict('F002','资源仍被路径引用')
        if any(key.endswith(graph.PRIVATE) and any(v.encode() in b.read(key) for v in (id,entry)) for key in g.files):
            raise Conflict('F002','资源仍被内嵌配置引用')
        del g.assets[id]
        b.removed.add(entry)
        return dict(action=action,resource=id,entry=entry)
    return io.save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)


TOOLS=(fr_create_blank_fvs,fr_manage_fvs_pages,fr_add_fvs_widget,fr_delete_fvs_widget,fr_copy_fvs_widget,
       fr_manage_fvs_groups,fr_set_fvs_layout,fr_set_fvs_style,fr_manage_fvs_resources)
