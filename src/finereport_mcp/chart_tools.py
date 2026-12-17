"""CPT native chart tools; all edits target an explicit sheet/block/anchor/index."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from lxml import etree as XML

from .cell_io import address, coord_of, grid_cell, keys, number
from .chart_data import patch_data, validate_sources
from .chart_edit import create, patch_axis, patch_effect, patch_events, patch_style
from .chart_model import FUNCTIONS, PROFILES, SECONDARY, describe
from .cpt_changes import Conflict, Replacement, save, source
from .grid_engine import _grid, _sheet
from .storage import unique
from .xml_engine import parse_a1


def fr_list_chart_types() -> dict:
    """列出 10 种原生图表创建配置及只读扩展。组合、双轴固定两个值列，组件编号从零开始。"""
    return dict(ok=True, types=[{'type':kind,'create':True,'master':'doc/Chart/'+master+'.cpt',
                   'values':2 if kind in ('dual_axis','combo') else '1–128'} for kind,(_,master) in PROFILES.items()],
                read_only=sorted(set(SECONDARY.values())|{'3d','extension'}),
                sources=['dataset','cells'], raw_xml=False, preview='not_verified')


def inspect_all(root,cfg,src,sheet=None,block=None,coord=None):
    reports=root.findall('Report') if sheet is None else [_sheet(root,sheet)]
    if coord is not None:
        coord=address(coord)
    if block is not None:
        number(block,0,2**31-1,integer=True)
    found=[]
    for report in reports:
        grids=report.findall('Block') or [report]
        for bi,grid in enumerate(grids):
            if block is not None and bi!=block:
                continue
            for obj in grid.findall("CellElementList/C/O[@t='CC']"):
                anchor=coord_of(obj.getparent())
                if coord is not None and anchor!=coord:
                    continue
                wrappers=obj.findall('Chart') or [obj]
                for index,wrapper in enumerate(wrappers):
                    info=describe(wrapper,root,cfg,src)
                    found.append(dict(sheet=report.get('name'),block=bi,coord=anchor,index=index,**info))
    return found


def fr_inspect_chart(viewlet: str, coord: str | None=None, sheet: str | None=None,
                     block: int | None=None) -> dict:
    """只读。无坐标时列出全部工作表的图表，包含数据来源、样式、坐标轴、事件、资源和未知结构。"""
    cfg,src,_,root,meta=source(viewlet)
    charts=inspect_all(root,cfg,src,sheet,block,coord)
    partial=any(c['recognition']!='recognized' for c in charts)
    return dict(ok=True,status='partial' if partial else 'passed',count=len(charts),charts=charts,**meta)


def _new_cell(cells, coord):
    x,y=parse_a1(coord)
    matches=[n for n in cells.findall('C') if int(n.get('c'))==x and int(n.get('r'))==y]
    if matches:
        original=grid_cell(cells,coord)
        if original.find('O') is not None or original.find('Widget') is not None:
            raise ValueError('目标已含内容或控件，拒绝替换')
        return original,deepcopy(original)
    # A missing anchor can still be inside a merged region.
    for c in cells.findall('C'):
        i,j=int(c.get('c')),int(c.get('r'))
        if i<=x<i+int(c.get('cs',1)) and j<=y<j+int(c.get('rs',1)):
            raise ValueError('目标在已合并单元格内')
    cell=XML.Element('C', c=str(x), r=str(y))
    XML.SubElement(cell,'PrivilegeControl')
    XML.SubElement(cell,'Expand')
    return None,cell


def _expected_bindings(previous, data):
    """Independent intent check; a data edit cannot authorize unrelated changes."""
    if not data:
        return previous
    expected=deepcopy(previous)
    row=expected[data.get('component',0)]
    by_cell=row['source']=='cells'
    for key in ('dataset','category','series','values'):
        if key not in data:
            continue
        value=data[key]
        if by_cell:
            value=[address(v) for v in value] if key=='values' else address(value)
        row[key]=value
        if row['definition']=='MeterTableDefinition':
            if key=='category':
                row['meter']['name']=value
            elif key=='values':
                row['meter']['value']=value[0]
    if 'aggregation' in data:
        row['functions']=[FUNCTIONS[data['aggregation']]]*len(row['values'])
    return expected


def _change(viewlet, coord, changes, sheet, block, index, output_viewlet, dry_run, expected_source_sha256,
            *, new=None):
    request, creation = changes, new
    def prepare(root,cfg,src,dst,warnings):
        from .online_tools import resolve_binding
        changes, new, server_fields = request, creation, {}
        if new is not None:
            spec, server_fields = resolve_binding(root, new[1])
            new = (new[0], spec, new[2])
        elif isinstance(changes, dict) and 'data' in changes:
            spec, server_fields = resolve_binding(root, changes['data'])
            changes = dict(changes, data=spec)
        if server_fields:
            warnings.append('按已授权的服务器字段写入名称引用，实际平台渲染尚需复核')
        anchor=address(coord)
        report=_sheet(root,sheet)
        if report is None:
            raise ValueError('没有工作表')
        grid=_grid(report,number(block,0,2**31-1,integer=True))
        cells=unique(grid.findall('CellElementList'),'网格')
        keys(changes,{'data','style','axis','effect','event'},'图表变更',empty=new is not None)
        if new is not None:
            original,cell=_new_cell(cells,anchor)
            obj=create(*new)
            cell.insert(0,obj)
        else:
            original=grid_cell(cells,anchor)
            cell=deepcopy(original)
            obj=unique(cell.findall('O'),'单元格对象')
            if obj.get('t')!='CC':
                raise ValueError('不是原生图表单元格')
        wrappers=obj.findall('Chart')
        wrapper=wrappers[number(index,0,len(wrappers)-1,integer=True)]
        before=describe(wrapper,root,cfg,src)
        if not before['editable']:
            raise ValueError('该图表或数据定义暂时只读')
        chart=unique(wrapper.findall('Chart'),'原生图表')
        plot=unique(chart.findall('Plot'),'绘图区')
        definition=unique(chart.findall('ChartDefinition/*'),'数据定义')
        if 'data' in changes:
            patch_data(definition,changes['data'])
        if 'style' in changes:
            patch_style(chart,plot,changes['style'])
        if 'axis' in changes:
            patch_axis(plot,changes['axis'])
        if 'effect' in changes:
            patch_effect(wrapper,plot,changes['effect'])
        if 'event' in changes:
            patch_events(plot,changes['event'],cells,anchor)
        after=describe(wrapper,root,cfg,dst)
        expected=_expected_bindings(before['sources'],changes.get('data'))
        if after['type']!=before['type'] or after['sources']!=expected:
            raise Conflict('V001','图表类型或绑定发生未请求变化')
        retained_kind=before['type'] if new is None and 'category' not in changes.get('data',{}) else None
        deps=validate_sources(definition,root,cells,anchor,retained_kind=retained_kind,server_fields=server_fields)
        for event in after['events']:
            if event['target_cell']:
                try:
                    grid_cell(cells,event['target_cell'])
                except ValueError as exc:
                    raise Conflict('C002','联动目标不存在') from exc
        if after['unknown_nodes']:
            warnings.append('保留图表未知扩展，需授权预览复核')
        if 'data' in changes or new is not None:
            warnings.append('已静态核对数据来源；图表渲染与真实数据预览尚未授权')
        site=dict(sheet=report.get('name'),block=block,coord=anchor,index=index,type=after['type'],
                  fields=['create'] if new is not None else sorted(changes),
                  sources_before=[] if new is not None else before['sources'],sources_after=after['sources'])
        return [Replacement(cells,original,cell,site)],dict(dependencies=deps,resources=after['resources'])
    return save(viewlet,output_viewlet,dry_run,expected_source_sha256,'C001',prepare)


def fr_create_chart(viewlet: str, coord: str, chart_type: str, data: dict[str,Any], title: str='',
                    style: dict[str,Any] | None=None, sheet: str | None=None, block: int=0,
                    output_viewlet: str | None=None, dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """在空格或空合并区左上角创建原生图表。data={dataset,category,values:[字段],series?,aggregation?}
    可用 server_dataset="server:ID" 替代 dataset。或 {source:"cells",category:"A1",values:["B1"]}。只另存；预览未授权。"""
    return _change(viewlet,coord,{} if style is None else {'style':style},sheet,block,0,output_viewlet,
                   dry_run,expected_source_sha256,new=(chart_type,data,title))


def fr_edit_chart(viewlet: str, coord: str, changes: dict[str,Any], sheet: str | None=None,
                  block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                  expected_source_sha256: str | None=None) -> dict:
    """原子局部修改 {data?,style?,axis?,effect?,event?}，未指定字段保持不变。图表编号从 0 开始。"""
    return _change(viewlet,coord,changes,sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


def fr_set_chart_data(viewlet: str, coord: str, data: dict[str,Any], sheet: str | None=None,
                      block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """局部重绑 dataset/category/series/values/aggregation，保留未请求的列和汇总。组合图指定 component。"""
    return fr_edit_chart(viewlet,coord,{'data':data},sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


def fr_set_chart_style(viewlet: str, coord: str, style: dict[str,Any], sheet: str | None=None,
                      block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """局部修改 title、title_color、title_visible、legend_visible、legend_position、colors。"""
    return fr_edit_chart(viewlet,coord,{'style':style},sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


def fr_set_chart_axis(viewlet: str, coord: str, axis: dict[str,Any], sheet: str | None=None,
                      block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """修改 {axis:"x"|"y",index?,title?,min?,max?,labels?,reverse?}。上下界仅适用于数值轴。"""
    return fr_edit_chart(viewlet,coord,{'axis':axis},sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


def fr_set_chart_effect(viewlet: str, coord: str, effect: dict[str,Any], sheet: str | None=None,
                      block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """修改 tooltip、zoom、zoom_type、fullscreen、export、toolbar。"""
    return fr_edit_chart(viewlet,coord,{'effect':effect},sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


def fr_manage_chart_events(viewlet: str, coord: str, event: dict[str,Any], sheet: str | None=None,
                      block: int=0, index: int=0, output_viewlet: str | None=None, dry_run: bool=False,
                      expected_source_sha256: str | None=None) -> dict:
    """添加或移除联动：{action:"add",name,target_cell,parameters:{键:"CATEGORY"}} 或 {action:"remove",name}。"""
    return fr_edit_chart(viewlet,coord,{'event':event},sheet,block,index,output_viewlet,dry_run,expected_source_sha256)


TOOLS=(fr_list_chart_types,fr_inspect_chart,fr_create_chart,fr_edit_chart,fr_set_chart_data,
       fr_set_chart_style,fr_set_chart_axis,fr_set_chart_effect,fr_manage_chart_events)