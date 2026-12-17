"""Read native CPT chart layers without evaluating expressions or loading plugin classes."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from .cell_io import text, attrs

# Structural profiles distilled from the stock 11.5 doc/Chart CPTs. Do not
# copy example data, user scripts, refresh timers, IDs or the whole workbook.
PROFILES = {
    'column': ('column.VanChartColumnPlot', 'ColumnChart/柱形图'),
    'bar': ('column.VanChartColumnPlot', 'BarChart/条形图'),
    'line': ('line.VanChartLinePlot', 'LineChart/折线图'),
    'area': ('area.VanChartAreaPlot', 'AreaChart/面积图'),
    'pie': ('PiePlot4VanChart', 'PieChart/基础饼图'),
    'doughnut': ('PiePlot4VanChart', 'PieChart/饼图中心显示标签'),
    'combo': ('custom.VanChartCustomPlot', 'Combination/柱形-折线组合图'),
    'dual_axis': ('line.VanChartLinePlot', 'LineChart/双轴折线图'),
    'gauge': ('gauge.VanChartGaugePlot', 'Dashboard/仪表盘'),
    'radar': ('radar.VanChartRadarPlot', 'RadarChart/圆形雷达图'),
}
BASE = 'com.fr.plugin.chart.'
VAN = BASE+'vanchart.VanChart'
SECONDARY = {
    'VanChartScatterPlot':'scatter', 'VanChartBubblePlot':'bubble', 'VanChartGanttPlot':'gantt',
    'VanChartFunnelPlot':'funnel', 'VanChartWordCloudPlot':'word_cloud', 'VanChartHeatMapPlot':'heatmap',
    'VanChartTreeMapPlot':'treemap', 'VanChartMapPlot':'map', 'VanChartDrillMapPlot':'drill_map',
    'VanChartMultiPiePlot':'multi_pie', 'VanChartStructurePlot':'structure', 'VanChartBoxPlot':'box',
    'Bar2DPlot':'legacy_bar', 'PiePlot':'legacy_pie',
}
COMMON = {'MoreNameCDDefinition','OneValueCDDefinition','NormalReportDataDefinition',
          'MeterTableDefinition','MeterReportDefinition'}
KNOWN = COMMON | {'BubbleTableDefinition','BubbleReportDefinition','StructureTableDefinition',
                  'VanGanttTableDefinition','WordCloudTableDefinition','BoxTableDefinition'}
FUNCTIONS = {k:'com.fr.data.util.function.'+k.capitalize()+'Function'
             for k in ('sum','count','average','max','min','none')}
LINK = 'com.fr.chart.web.ChartHyperRelateCellLink'
TOOLTIP = 'ConditionCollection/DefaultAttr/ConditionAttr/AttrList/Attr/AttrTooltip/Attr'
LEGEND = 'Legend4VanChart/Legend/Attr'
TITLE = 'Title4VanChart/Title'


def chart_type(plot):
    if plot is None:
        return 'unknown'
    cls = plot.get('class', '')
    if cls == BASE+PROFILES['column'][0]:
        return 'bar' if attrs(plot,'VanChartColumnPlotAttr').get('isBar') == 'true' else 'column'
    if cls == BASE+PROFILES['pie'][0]:
        v = attrs(plot,'PieAttr4VanChart').get('innerRadius','0')
        try:
            return 'doughnut' if float(v) > 0 else 'pie'
        except ValueError:
            return 'unknown'
    if cls == BASE+PROFILES['line'][0] and len(plot.findall('YAxisList/VanChartAxis')) > 1:
        return 'dual_axis'
    for key, (kind, _) in PROFILES.items():
        if cls == BASE+kind:
            return key
    return SECONDARY.get(cls.rsplit('.',1)[-1],'unknown')


def _value(parent, path):
    obj = parent.find(path)
    if obj is None:
        return None
    return (obj.findtext('Attributes') or obj.text or '').strip().replace(']A',']')


def _reference(value):
    value = value or ''
    if re.fullmatch(r'=[a-zA-Z]{1,3}[1-9][0-9]*', value):
        return value[1:].upper()
    return value


def data_parts(definition):
    """Return physical definitions, not a blind scan over every TableData/Name."""
    if definition.tag in KNOWN:
        return [definition]
    if definition.tag == 'VanGanttDefinition':
        return definition.findall('dataDefinition/VanGanttTableDefinition')
    if definition.tag in ('CustomDefinition','VanMapDefinition','DillMapDefinition','MultiPieValueDefinition'):
        return [node for node in definition.iterdescendants() if node.tag in KNOWN]
    return []


def source_model(d):
    item = dict(definition=d.tag, source='dataset', dataset=text(d,'TableData/Name') or None,
                category=attrs(d,'CategoryName').get('value'), series=None, values=[])
    if d.tag == 'OneValueCDDefinition':
        item.update(series=d.get('seriesName'), values=[d.get('valueName')], functions=[d.get('function')])
    elif d.tag == 'MoreNameCDDefinition':
        cols = d.findall('ChartSummaryColumn')
        item.update(values=[v.get('name') for v in cols], functions=[v.get('function') for v in cols],
                    aliases=[v.get('customName') for v in cols])
    elif d.tag == 'NormalReportDataDefinition':
        series = d.findall('Series/SeriesDefinition')
        item.update(source='cells', category=_reference(_value(d,'Category/O')),
                    series=[_reference(_value(s,'SeriesName/O')) for s in series],
                    values=[_reference(_value(s,'SeriesValue/O')) for s in series])
    elif d.tag == 'MeterTableDefinition':
        cfg = attrs(d,'MeterTable201109')
        item.update(category=cfg.get('name'), values=[cfg.get('value')], meter=cfg)
    elif d.tag == 'MeterReportDefinition':
        item.update(source='cells', category=_reference(_value(d,'meterDefinitionName/O')),
                    values=[_reference(_value(d,'meterDefinitionValue/O'))])
    elif d.tag == 'BubbleTableDefinition':
        cfg = attrs(d, 'BubbleTableDefinition201109')
        item.update(series=cfg.get('seriesName'), coordinates=cfg,
                    values=[cfg[k] for k in ('bubbleX','bubbleY','bubbleSize') if cfg.get(k)])
    elif d.tag == 'BubbleReportDefinition':
        item.update(source='cells', coordinates=[{v.tag:_reference(_value(v,'O')) for v in s}
                     for s in d.findall('BubbleDefinition201109/BubbleSeriesValue')])
    elif d.tag == 'VanGanttTableDefinition':
        cfg = attrs(d,'GanttAttr')
        item.update(category=cfg.get('firstprocess'), series=cfg.get('seriesname'), schedule=cfg,
                    processes=[n.get('process') for n in d.findall('processList/process')],
                    values=[cfg[k] for k in ('starttime','endtime','progress') if cfg.get(k)])
    elif d.tag == 'StructureTableDefinition':
        cfg = attrs(d,'StructureAttr')
        item.update(category=cfg.get('nodename'), series=cfg.get('seriesname'), tree=cfg,
                    values=[cfg[k] for k in ('nodeid','parentid','nodevalue') if cfg.get(k)])
    elif d.tag == 'WordCloudTableDefinition':
        item.update(category=d.get('wordname'),values=[d.get('wordvalue')])
    elif d.tag == 'BoxTableDefinition':
        item.update(box=attrs(d,'resultDefinition/BoxTableResultDefinition/Attr'))
    if item['source']=='dataset' and not item['dataset']:
        item['source']='unknown'
    if d.getparent() is not None and d.getparent().tag=='DefinitionMap':
        item['component']=d.getparent().get('key')
    return item


def _flag(parent, path, attr):
    value=attrs(parent,path).get(attr)
    return None if value is None else value=='true'


def _axis(a):
    bounds = attrs(a,'AxisRange')
    return {'name':attrs(a,'VanChartAxisAttr').get('axisName'), 'title':_value(a,'Title/O'),
            'min':bounds.get('minValue'), 'max':bounds.get('maxValue'),
            'reverse':_flag(a,'axisReversed','axisReversed'), 'labels':_flag(a,'newAxisAttr','isShowAxisLabel')}


@lru_cache(maxsize=128)
def _jar_has(path, timestamp, size, member):
    try:
        with ZipFile(path) as jar:
            jar.getinfo(member)
            return True
    except (OSError, BadZipFile, KeyError):
        return False


def _file_status(ref, cfg, target):
    # Never request URLs, open UNC paths, or follow links outside approved roots.
    if not ref or ref.startswith('//') or '\\' in ref or ':' in ref or '..' in ref.split('/') or '%' in ref:
        return 'unresolved'
    path = ref.lstrip('/')
    if ref.startswith('/com/fr/'):
        if not cfg.fr_home:
            return 'unresolved'
        lib = cfg.fr_home/'webapps/webroot/WEB-INF/lib'
        for jar in sorted(lib.glob('fine-*.jar')):
            info=jar.stat()
            if _jar_has(jar,info.st_mtime_ns,info.st_size,path):
                return 'engine'
    root = cfg.reportlets_dir.resolve()
    loc = (root if ref.startswith('/') else target.parent)/path
    if loc.resolve().is_relative_to(root) and loc.is_file():
        return 'present'
    if cfg.fr_home and path.startswith(('assets/','WEB-INF/')):
        assets = (cfg.fr_home/'webapps/webroot').resolve()
        if (assets/path).resolve().is_relative_to(assets) and (assets/path).is_file():
            return 'present'
    return 'missing'


def resources(wrapper, root, cfg, target):
    records = []
    def add(kind, ref, state):
        row = dict(kind=kind, reference=ref, status=state)
        if row not in records:
            records.append(row)
    for n in wrapper.iter():
        if not isinstance(n.tag, str):
            continue
        if n.tag in ('FineImage','FRImage'):
            ident = n.get('imageId')
            if (n.findtext('IM') or '').strip():
                state = 'embedded'
            elif ident and any(x.get('imageId')==ident and (x.findtext('IM') or '').strip()
                               for x in root.iter('FineImage')):
                state = 'embedded'
            else:
                state = 'missing'
            add(n.tag, ident or '(inline)', state)
        if n.get('pluginID'):
            add('plugin',n.get('pluginID'),'not_verified')
        for key, value in n.attrib.items():
            if key.lower() in ('chartimagepath','imagepath','resourcepath','resourcefile','geourl','requiredjs',
                                'requiredcss','filename','imagefile','filepath','resourceurl','imageurl','resourceid') or (
                    key.lower() in ('path','src','file','resource','url') and value):
                for ref in (x.strip() for x in value.split(',')):
                    if ref:
                        add(key,ref,_file_status(ref,cfg,target))
        if n.tag in ('ReportletName','ImagePath','ResourcePath','FilePath','ResourceFile','Resource') and (n.text or '').strip():
            ref=n.text.strip()
            add(n.tag,ref,_file_status(ref,cfg,target))
    return records


def resource_conflicts(root, cfg, source, target, objects=None):
    """Saving in a different folder must not silently switch a chart's local assets."""
    problems=[]
    relocated=source.parent!=target.parent
    if objects is None:
        objects=root.findall(".//C/O[@t='CC']")
    for obj in objects:
        for row in resources(obj,root,cfg,target):
            ref=row['reference']
            status=row['status']
            if status=='present' and relocated and not ref.startswith('/'):
                # Absolute reportlet resources are rooted at reportlets. Relative ones
                # must resolve to the same physical file, not just an equal basename.
                old=source.parent/ref
                new=target.parent/ref
                base=cfg.reportlets_dir.resolve()
                if (not old.resolve().is_relative_to(base) or not new.resolve().is_relative_to(base)
                        or not old.is_file() or not new.is_file() or not old.samefile(new)):
                    status='relocated'
            if status not in ('engine','present','embedded'):
                problems.append(dict(row,status=status))
    return problems


def empty_pie_category(kind, src):
    # The shipped FR pie and doughnut samples use 无 for an omitted dimension,
    # with a separate, real series field. Never accept it as a new field bypass.
    return (kind in ('pie','doughnut') and src['definition']=='OneValueCDDefinition'
            and src['category']=='无' and src['series'] not in (None,'','无'))


def dependency_sites(cell):
    """Yield field roles shared by the data-set projection editors and chart tools."""
    for index,wrapper in enumerate(cell.findall("O[@t='CC']/Chart")):
        site=dict(scope='chart',chart_index=index)
        for definition in wrapper.findall('Chart/ChartDefinition/*'):
            if not isinstance(definition.tag,str):
                continue
            parts=data_parts(definition)
            handled=set()
            for part in parts:
                info=source_model(part)
                dataset=info['dataset']
                if info['source']!='dataset' or not dataset:
                    continue
                if part.tag not in COMMON:
                    continue
                handled.update(part.findall('TableData/Name'))
                for key in ('category','series','values'):
                    if key=='category' and empty_pie_category(chart_type(wrapper.find('Chart/Plot')),info):
                        continue
                    values=info[key] if key=='values' else [info[key]]
                    for column in values:
                        if column:
                            yield dict(site,kind='field',dataset=dataset,column=column,role='chart.'+key)
            for ref in definition.findall('.//TableData/Name'):
                if ref not in handled and (ref.text or '').strip():
                    yield dict(site,kind='opaque',dataset=ref.text.strip(),role='chart.'+definition.tag)


def describe(wrapper, root, cfg, target):
    """Unknown classes stay inspectable. Only known native layouts are editable."""
    charts = wrapper.findall('Chart')
    chart = charts[0] if len(charts)==1 else None
    plot = chart.find('Plot') if chart is not None else None
    kind = chart_type(plot)
    refs = resources(wrapper,root,cfg,target)
    unknown, layers, data, axes, style, effect, events = [], [], [], {}, {}, {}, []
    cls = wrapper.get('chartClass','')
    if kind=='unknown' or chart is None:
        sub = wrapper.find('SubChart')
        if sub is not None:
            cls = sub.get('class',cls)
            kind = '3d' if '3d' in cls.lower() or 'globe' in cls.lower() else 'extension'
        unknown.append({'tag':'Plot' if plot is not None else 'Chart', 'class':plot.get('class') if plot is not None else cls})
    if chart is not None and plot is not None:
        for d in chart.findall('ChartDefinition/*'):
            if not isinstance(d.tag, str):
                continue
            layers.append(d.tag)
            parts = data_parts(d)
            data.extend(source_model(part) for part in parts)
            if not parts:
                unknown.append({'tag':d.tag,'class':d.get('class')})
        for n in chart:
            if isinstance(n.tag,str) and n.tag not in ('ChartAttr','GI','Title4VanChart','Title','SwitchTitle',
                    'Plot','DataProcessor','ChartDefinition','ChartTheme','ChartVersion','ChartUUID'):
                unknown.append({'tag':n.tag, 'class':n.get('class')})
        style = dict(title=_value(chart,TITLE+'/O'),title_visible=_flag(chart,TITLE+'/TitleVisible','value'),
                     title_color=attrs(chart,TITLE+'/TextAttr/Attr/FRFont').get('foreground'),
                     legend_visible=_flag(plot,LEGEND,'visible'),legend_position=attrs(plot,LEGEND).get('position'),
                     colors=[n.get('colvalue') for n in plot.findall('newPlotFillStyle/AttrFillStyle/ColorList/OColor')])
        hidden=_flag(wrapper,'tools','hidden')
        effect = dict(toolbar=None if hidden is None else not hidden,
                      zoom=_flag(wrapper,'VanChartZoom/zoomAttr','zoomVisible'),
                      zoom_type=attrs(wrapper,'VanChartZoom/zoomAttr').get('zoomType'),
                      tooltip=_flag(plot,TOOLTIP,'enable'),fullscreen=_flag(wrapper,'tools','fullScreen'),
                      export=_flag(wrapper,'tools','export'))
        axes = {axis.lower():[_axis(a) for a in plot.findall(axis+'AxisList/VanChartAxis')] for axis in ('X','Y')}
        if plot.find('gaugeAxis') is not None:
            axes['y']=[_axis(plot.find('gaugeAxis'))]
    for event in wrapper.findall('.//NameJavaScript'):
        events.append({'name':event.get('name'), 'class':attrs(event,'JavaScript').get('class'),
                       'target_cell':attrs(event,'.//realateName').get('realateValue'),
                       'parameters':[p.get('name') for p in event.findall('.//Parameter/Attributes')]})
    recognition = 'recognized'
    if kind=='unknown':
        recognition='unknown'
    elif unknown or not data or any(x['source']=='unknown' for x in data) or any(
            x['status'] in ('unresolved','missing','not_verified') for x in refs):
        recognition='partial'
    return dict(type=kind, name=wrapper.get('name'), chart_class=cls, plot_class=plot.get('class') if plot is not None else None,
                recognition=recognition, definitions=layers, sources=data, style=style, axes=axes, effect=effect,
                events=events, resources=refs, unknown_nodes=unknown,
                editable=(kind in PROFILES and cls==VAN and chart is not None and chart.get('class')==VAN
                          and len(layers)==1 and layers[0] in COMMON|{'CustomDefinition'} and bool(data)
                          and all(x['definition'] in COMMON for x in data)))
