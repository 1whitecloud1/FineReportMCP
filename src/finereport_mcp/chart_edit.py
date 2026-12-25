"""Narrow, typed patches of native VanChart nodes. No script or XML input."""
from __future__ import annotations

from lxml import etree as XML

from .cell_io import address, attrs, boolean, color, grid_cell, keys, named, number, put
from .chart_data import create_data
from .chart_model import BASE, LEGEND, LINK, PROFILES, TITLE, TOOLTIP, VAN
from .storage import child, unique


def path(parent, route):
    for tag in route.split('/'):
        nodes = parent.findall(tag)
        parent = unique(nodes, tag) if nodes else XML.SubElement(parent,tag)
    return parent


def _title(parent, value):
    if not isinstance(value,str) or len(value)>512 or value.lstrip().startswith(('=','<')):
        raise ValueError('标题只支持最多 512 字的普通文本，不能是公式或 HTML')
    if len(parent.findall('O'))>1:
        raise ValueError('标题含重复节点')
    old=parent.find('O')
    if old is not None and (len(old) or old.get('t') not in (None,'S')):
        raise ValueError('公式或插件标题不可被普通文本覆盖')
    put(parent,'O',value)


def _base_axis(plot, axis, index, *, horizontal=False):
    kind = 'VanChartValueAxis' if axis==('X' if horizontal else 'Y') else 'VanChartAxis'
    name = axis+'轴'+(str(index+1) if index else '')
    node=XML.SubElement(child(plot,axis+'AxisList'),'VanChartAxis',{'class':BASE+'attr.axis.'+kind})
    _title(child(node,'Title'),'')
    XML.SubElement(node.find('Title'),'TitleVisible',value='true',position='0')
    XML.SubElement(node,'newAxisAttr',isShowAxisLabel='true')
    XML.SubElement(node,'AxisPosition',value='3' if axis=='X' else ('2' if index==0 else '4'))
    XML.SubElement(node,'AxisRange')
    XML.SubElement(node,'axisReversed',axisReversed='false')
    XML.SubElement(node,'VanChartAxisAttr',axisName=name,mainTickLine='0',secTickLine='0',titleUseHtml='false')


def _dual(plot):
    # Native indices are zero-based for axes, one-based for SERIES_INDEX.
    item = path(plot,'stackAndAxisCondition/ConditionCollection/ConditionAttrList/List')
    item.set('index','0')
    rule=XML.SubElement(item,'ConditionAttr',name='Y2')
    attr=XML.SubElement(child(rule,'AttrList'),'Attr',{'class':BASE+'base.AttrSeriesStackAndAxis'})
    XML.SubElement(child(attr,'AttrSeriesStackAndAxis'),'Attr',xAxisIndex='0',yAxisIndex='1',
                   stacked='false',percentStacked='false',stackID='Y2')
    cond=XML.SubElement(rule,'Condition',{'class':'com.fr.chart.chartattr.ChartCommonCondition'})
    child(cond,'CNUMBER').text='0'
    child(cond,'CNAME').text='SERIES_INDEX'
    XML.SubElement(XML.SubElement(cond,'Compare',op='0'),'O',t='I').text='2'


def _plot(parent, kind, tag='Plot'):
    node=XML.SubElement(parent,tag,{'class':BASE+PROFILES[kind][0]})
    XML.SubElement(node,'Attr',isNullValueBreak='true',autoRefreshPerSecond='0',
                   seriesDragEnable='false',plotStyle='0',combinedSize='50.0')
    default=XML.SubElement(child(node,'ConditionCollection'),'DefaultAttr',
                           {'class':'com.fr.chart.chartglyph.ConditionAttr'})
    attr=XML.SubElement(child(XML.SubElement(default,'ConditionAttr',name=''),'AttrList'),'Attr',
                        {'class':BASE+'base.AttrTooltip'})
    XML.SubElement(child(attr,'AttrTooltip'),'Attr',enable='true',followMouse='false',
                   showMutiSeries='false',isCustom='false')
    path(node,LEGEND).attrib.update({'visible':'true','position':'4'})
    if kind in ('pie','doughnut'):
        XML.SubElement(node,'PieAttr4VanChart',roseType='normal',startAngle='0.0',endAngle='360.0',
                       innerRadius='60.0' if kind=='doughnut' else '0.0',supportRotation='false')
        XML.SubElement(node,'VanChartRadius',radiusType='auto',radius='100')
    elif kind=='gauge':
        XML.SubElement(node,'VanChartGaugePlotAttr',gaugeStyle='pointer')
        path(node,'GaugeDetailStyle/GaugeDetailStyleAttr').set('horizontalLayout','true')
        path(node,'gaugeAxis/AxisRange')
    else:
        XML.SubElement(node,'VanChartRectanglePlotAttr',vanChartPlotType='custom' if kind=='dual_axis' else 'normal',
                       isDefaultIntervalBackground='true')
        _base_axis(node,'X',0,horizontal=kind=='bar')
        _base_axis(node,'Y',0,horizontal=kind=='bar')
        if kind=='dual_axis':
            _base_axis(node,'Y',1)
            _dual(node)
        if kind in ('column','bar'):
            XML.SubElement(node,'VanChartColumnPlotAttr',seriesOverlapPercent='20.0',categoryIntervalPercent='20.0',
                           fixedWidth='false',columnWidth='0',filledWithImage='false',isBar=boolean(kind=='bar'))
        if kind=='radar':
            XML.SubElement(node,'VanChartRadarPlotAttr',radarType='circle')
        if kind=='combo':
            XML.SubElement(node,'VanChartCustomPlotAttr',customStyle='column_line')
            for subtype in ('column','line'):
                _plot(child(node,'CustomPlotList'),subtype,'VanChartPlot')
    return node


def create(kind, data, title):
    if kind not in PROFILES:
        raise ValueError('该图表类型尚未开放创建')
    obj=XML.Element('O',t='CC')
    XML.SubElement(obj,'LayoutAttr',selectedIndex='0')
    wrapper=XML.SubElement(obj,'Chart',name='默认',chartClass=VAN)
    chart=XML.SubElement(wrapper,'Chart',{'class':VAN})
    XML.SubElement(chart,'ChartAttr',isJSDraw='true',isStyleGlobal='false')
    _title(path(chart,TITLE),title)
    XML.SubElement(path(chart,TITLE),'TitleVisible',value='true',position='0')
    XML.SubElement(path(chart,'Title4VanChart'),'Attr4VanChart',useHtml='false',floating='false')
    _plot(chart,kind)
    XML.SubElement(chart,'DataProcessor',{'class':'com.fr.base.chart.chartdata.model.NormalDataModel'})
    create_data(child(chart,'ChartDefinition'),kind,data)
    XML.SubElement(wrapper,'tools',hidden='true',sort='true',export='true',fullScreen='true')
    XML.SubElement(child(wrapper,'VanChartZoom'),'zoomAttr',zoomVisible='false',zoomResize='true',zoomType='xy')
    return obj


def patch_style(chart, plot, style):
    keys(style,{'title','title_visible','legend_visible','legend_position','colors','title_color'},'样式')
    if 'title' in style:
        if attrs(chart,'Title4VanChart/Attr4VanChart').get('useHtml')=='true':
            raise ValueError('不能覆盖 HTML 标题')
        _title(path(chart,TITLE),style['title'])
    if 'title_visible' in style:
        path(chart,TITLE+'/TitleVisible').set('value',boolean(style['title_visible']))
    if 'title_color' in style:
        path(chart,TITLE+'/TextAttr/Attr/FRFont').set('foreground',color(style['title_color']))
    if 'legend_visible' in style:
        path(plot,LEGEND).set('visible',boolean(style['legend_visible']))
    if 'legend_position' in style:
        path(plot,LEGEND).set('position',str(number(style['legend_position'],0,8,integer=True)))
    if 'colors' in style:
        colors=style['colors']
        if not isinstance(colors,list) or not 1<=len(colors)<=64:
            raise ValueError('需要 1–64 个颜色')
        fill=path(plot,'newPlotFillStyle/AttrFillStyle')
        palette=path(fill,'ColorList')
        for node in palette.findall('OColor'):
            if len(node) or set(node.attrib)-{'colvalue'}:
                raise ValueError('调色板含扩展属性')
            palette.remove(node)
        for value in colors:
            XML.SubElement(palette,'OColor',colvalue=color(value))
        path(fill,'isCustomFillStyle').set('isCustomFillStyle','true')


def patch_axis(plot, spec):
    keys(spec,{'axis','index','title','min','max','reverse','labels'},'坐标轴')
    side=spec.get('axis')
    if side not in ('x','y') or not set(spec)-{'axis','index'}:
        raise ValueError('需要指定 x/y 及待修改属性')
    axes=plot.findall(side.upper()+'AxisList/VanChartAxis')
    if side=='y' and not axes:
        axes=plot.findall('gaugeAxis')
    if not axes:
        raise ValueError('当前图表没有该坐标轴')
    a=axes[number(spec.get('index',0),0,len(axes)-1,integer=True)]
    if 'title' in spec:
        _title(path(a,'Title'),spec['title'])
    if 'reverse' in spec:
        path(a,'axisReversed').set('axisReversed',boolean(spec['reverse']))
    if 'labels' in spec:
        path(a,'newAxisAttr').set('isShowAxisLabel',boolean(spec['labels']))
    if {'min','max'} & spec.keys():
        if a.tag!='gaugeAxis' and not a.get('class','').endswith('.VanChartValueAxis'):
            raise ValueError('只有数值轴支持上下界')
        bounds=path(a,'AxisRange')
        for key in ('min','max'):
            if key in spec:
                bounds.set(key+'Value','='+str(number(spec[key],-1e15,1e15)))
        if all(k in bounds.attrib for k in ('minValue','maxValue')):
            low,high=(float(bounds.get(k).removeprefix('=')) for k in ('minValue','maxValue'))
            if not low<high:
                raise ValueError('坐标轴下界必须小于上界')


def patch_effect(wrapper,plot,spec):
    keys(spec,{'zoom','zoom_type','tooltip','fullscreen','export','toolbar'},'交互效果')
    if 'tooltip' in spec:
        unique(plot.findall(TOOLTIP),'默认提示框').set('enable',boolean(spec['tooltip']))
    for key,attr in (('fullscreen','fullScreen'),('export','export'),('toolbar','hidden')):
        if key in spec:
            value=boolean(spec[key])
            path(wrapper,'tools').set(attr,boolean(not spec[key]) if key=='toolbar' else value)
    if 'zoom' in spec:
        path(wrapper,'VanChartZoom/zoomAttr').set('zoomVisible',boolean(spec['zoom']))
    if 'zoom_type' in spec:
        if spec['zoom_type'] not in ('x','y','xy'):
            raise ValueError('缩放方式需为 x/y/xy')
        path(wrapper,'VanChartZoom/zoomAttr').set('zoomType',spec['zoom_type'])


def patch_events(plot, spec, cells, coord):
    keys(spec,{'action','name','target_cell','parameters'},'图表事件')
    name=named(spec.get('name'))
    group=path(plot,'NameJavaScriptGroup')
    found=[v for v in group.findall('NameJavaScript') if v.get('name')==name]
    if spec.get('action')=='remove':
        keys(spec,{'action','name'})
        event=unique(found,'事件')
        if attrs(event,'JavaScript').get('class')!=LINK:
            raise ValueError('仅可移除明确的单元格联动事件')
        group.remove(event)
        return
    if found or spec.get('action')!='add':
        raise ValueError('仅支持 add/remove，名称不得重复')
    target=address(spec.get('target_cell'))
    if target==coord:
        raise ValueError('不能联动自身')
    grid_cell(cells,target)
    params=spec.get('parameters',{})
    if not isinstance(params,dict) or len(params)>32:
        raise ValueError('参数应为名称→图表字段映射')
    event=XML.SubElement(group,'NameJavaScript',name=name)
    for _ in range(2):
        event=XML.SubElement(event,'JavaScript',{'class':LINK})
    container=child(event,'Parameters')
    for key,value in params.items():
        if value not in ('CATEGORY','SERIES','VALUE') or not named(key).isidentifier():
            raise ValueError('联动只允许 CATEGORY、SERIES 或 VALUE 参数')
        p=XML.SubElement(container,'Parameter')
        XML.SubElement(p,'Attributes',name=key)
        put(XML.SubElement(p,'O',{'t':'Formula','class':'Formula'}),'Attributes','='+value)
    put(event,'TargetFrame','_blank')
    XML.SubElement(event,'Features',width='500',height='270')
    XML.SubElement(event,'realateName',realateValue=target)
