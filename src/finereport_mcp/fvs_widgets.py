"""Duchamp widget factories and local geometry. Accept typed data only, never ZIP/XML fragments."""
from __future__ import annotations

import base64
from io import BytesIO
from math import isfinite

from lxml import etree as X
from PIL import Image

from . import chart_edit
from .cell_io import boolean, child, color, keys, named, number
from .chart_data import validate_sources
from .chart_model import FUNCTIONS
from .data_columns import _schema
from .fvs import _color,_number,_set_text,_static_title
from .fvs_graph import uid, disambiguate, resource_file, IMAGES, available
from .storage import dump_xml

KINDS={'title':('d-text-title','text'),'rich_text':('d-text','text'),'image':('d-image','multiMedia'),
       'indicator':('d-text-title','text'),'table':('d-workbook-x','text'),'chart':('d-chart-COLUMN','chart'),
       'query':('d-controller-input','controller'),'query_button':('d-query-button',None),
       'tab':('d-slideshow','container'),'pane':('d-tab-pane','tabPane'),'group':('d-group',None)}
LAYOUT={'x','y','width','height','hide','lock','keep_ratio'}


def plain(value,empty=False):
    if not isinstance(value,str) or len(value)>65536 or (not empty and not value.strip()) or value.strip().startswith(('=','<script')):
        raise ValueError('请输入非公式纯文本')
    return value


def make(name,kind):
    t,component=KINDS[kind]
    w={'id':uid(),'$modelId':uid(),'$modelType':'duchamp/Widget','type':t,'name':named(name),
       'parent':'','children':[],'hide':False,'lock':False,'events':[],'actions':[],'widgetEvents':[],
       'props':{},'opacity':100,'mobile':{},'border':{'type':'empty'},'fillType':'background',
       'states':{'width':360,'height':200,'matrix':[1,0,0,1,0,0],'animation':{},'keepRatio':False,
                 'canDragIn':kind in ('group','tab','pane'),'draggable':True,'resizable':True,'rotatable':True}}
    if component:
        w['widgetType']=component
    return w


def set_layout(w,spec):
    keys(spec,LAYOUT,'位置')
    s=w.get('states') or {}
    matrix=s.get('matrix')
    for k,i in [('x',4),('y',5)]:
        if k in spec:
            if not isinstance(matrix,list) or len(matrix)!=6:
                raise ValueError('未知矩阵，不调整位置')
            matrix[i]=_number(spec[k])
    for k in ('width','height'):
        if k in spec:
            if not s:
                raise ValueError('没有布局信息')
            s[k]=number(spec[k],1,100000)
    for k in ('hide','lock'):
        if k in spec:
            boolean(spec[k])
            w[k]=spec[k]
    if 'keep_ratio' in spec:
        boolean(spec['keep_ratio'])
        if not s:
            raise ValueError('没有布局信息')
        s['keepRatio']=spec['keep_ratio']


def set_style(w,spec):
    keys(spec,{'opacity','background','font_size','color','bold','text','run','align','fit'},'样式')
    props=w.get('props')
    t=w.get('type')
    if 'opacity' in spec:
        w['opacity']=number(spec['opacity'],0,100)
    if 'background' in spec:
        w['border']={'type':'color','value':_color(spec['background'])}
    if 'fit' in spec:
        if t!='d-image' or spec['fit'] not in ('stretch','auto','contain','cover'):
            raise ValueError('fit 仅适用于图片')
        props['fillType']=spec['fit']
    if 'text' in spec:
        if t not in ('d-text-title','d-text'):
            raise ValueError('不能覆盖非文本组件')
        for k in ('value','values'):
            if isinstance(props.get(k),str) and props[k].lstrip().startswith('='):
                raise ValueError('不能覆盖公式标题')
        plain(spec['text'])
        if 'run' in spec:
            number(spec['run'],0,100000,integer=True)
        _set_text(props,spec)
    elif 'run' in spec:
        raise ValueError('run 仅与 text 联用')
    if {'font_size','color','bold','align'} & spec.keys() and t!='d-text-title':
        raise ValueError('字号、文字色、对齐和加粗仅适用于标题或静态指标卡')
    if 'font_size' in spec:
        props.setdefault('style',{})['fontSize']=number(spec['font_size'],1,4096)
    if 'color' in spec:
        props['color']=_color(spec['color'])
    if 'bold' in spec:
        boolean(spec['bold'])
        props.setdefault('style',{})['fontWeight']='bold' if spec['bold'] else 'normal'
    if 'align' in spec:
        if spec['align'] not in ('left','center','right'):
            raise ValueError('align 仅支持 left/center/right')
        props['textAlign']=spec['align']


def resource(b,filename,payload,kind,*,private=False):
    if filename in available(b):
        raise ValueError('资源文件已存在')
    rid=uid()
    b.store.setdefault('resources',{})[rid]=dict(id=rid,name='/'+filename,type=kind,
        payload={'isPrivate':True} if private else {'isCustom':True,'imgSlice':[]})
    b.changed[filename]=payload
    return rid


def add_image(b,data):
    if not isinstance(data,str) or not data or len(data)>12*1024*1024:
        raise ValueError('图片需要不超过 12 MiB 的 Base64')
    raw=base64.b64decode(data,validate=True)
    try:
        with Image.open(BytesIO(raw)) as img:
            ext={'PNG':'png','JPEG':'jpg','WEBP':'webp'}.get(img.format)
            if not ext or img.width*img.height>16000000 or getattr(img,'n_frames',1)>1:
                raise ValueError('仅支持 1600 万像素以内的单帧 PNG/JPEG/WebP')
            img.verify()
        with Image.open(BytesIO(raw)) as img:
            img.load()
    except (Image.DecompressionBombError,OSError,SyntaxError) as exc:
        raise ValueError('图片无法完整解码') from exc
    return resource(b,uid()+'.'+ext,raw,'image')


def table(spec):
    keys(spec,{'rows'},'静态表格')
    rows=spec.get('rows')
    if not isinstance(rows,list) or not rows or not isinstance(rows[0],list) or not rows[0] or len(rows)*len(rows[0])>20000:
        raise ValueError('表格需为 1–20000 项的矩形 rows')
    root=X.Element('DuchampElementCaseWidget',xmlVersion='20211223',releaseVersion='11.5.0')
    editor=X.SubElement(root,'ElementCaseEditor',applyWithPXUnit='true')
    body=X.SubElement(editor,'FormElementCase')
    X.SubElement(body,'RowHeight',defaultValue='723900').text=X.CDATA(','.join(['723900']*len(rows)))
    X.SubElement(body,'ColumnWidth',defaultValue='2743200').text=X.CDATA(','.join(['2743200']*len(rows[0])))
    cells=X.SubElement(body,'CellElementList')
    for j,row in enumerate(rows):
        if not isinstance(row,list) or len(row)!=len(rows[0]):
            raise ValueError('表格每行须等宽')
        for i,v in enumerate(row):
            if v is None:
                continue
            cell=X.SubElement(cells,'C',c=str(i),r=str(j))
            obj=X.SubElement(cell,'O')
            if type(v) in (float,int) and isfinite(v):
                obj.set('t','D')
                obj.text=X.CDATA(str(v))
            else:
                obj.text=X.CDATA(plain(v,True).replace(']',']A'))
            child(cell,'PrivilegeControl')
            child(cell,'Expand')
    return dump_xml(root)


def _chart_font(parent,size,tint):
    font=child(parent,'FRFont')
    font.attrib.update({'name':'Microsoft YaHei','size':str(8*number(size,8,64,integer=True)),'style':'0'})
    child(child(font,'foreground'),'FineColor').attrib.update({'color':color(tint),'hor':'-1','ver':'-1'})


def _chart_typography(plot,spec):
    tint=spec.get('text_color','#253E55')
    for axis in plot.findall('./*/VanChartAxis'):
        attr=child(child(axis,'TextAttr'),'Attr')
        attr.attrib.update({'alignText':'0','themed':'false'})
        _chart_font(attr,spec.get('axis_size',17),tint)
    legend=plot.find('Legend4VanChart/Legend')
    if legend is not None:
        child(legend,'Attr').set('themed','false')
        _chart_font(legend,spec.get('legend_size',18),tint)
    # New 11.x VanChart readers consume nested FineColor, not an OColor attribute.
    fill=plot.find('newPlotFillStyle/AttrFillStyle')
    if fill is not None and 'colors' in spec:
        child(fill,'AFStyle').set('colorStyle','1')
        child(fill,'FillStyleName').set('fillStyleName','')
        child(fill,'PredefinedStyle').set('themed','false')
        for entry in fill.findall('ColorList/OColor'):
            value=entry.attrib.pop('colvalue')
            X.SubElement(child(entry,'colvalue'),'FineColor',color=value,hor='-1',ver='-1')


def chart(board,spec):
    keys(spec,{'chart_type','data','title','colors','legend_visible','reverse_category',
               'axis_size','legend_size','text_color'},'图表')
    typ=spec.get('chart_type','column')
    if typ not in ('column','bar','line','area','pie','doughnut','radar'):
        raise ValueError('仅支持原生基础图表，复杂图表请复制现有组件')
    data=spec.get('data')
    if not isinstance(data,dict) or data.get('source','dataset')!='dataset':
        raise ValueError('FVS 图表需已存在的数据集')
    tree=chart_edit.create(typ,data,plain(spec.get('title',''),True))
    definition=tree.find('Chart/Chart/ChartDefinition')
    validate_sources(definition[0],board.root,None,None)
    # One pie with multiple slices uses the dimension as the SERIES. A category
    # with a single fixed summary column creates one full circle per row.
    if typ in ('pie','doughnut') and data.get('series') and data['series']==data.get('category'):
        raise ValueError('分类和系列相同会生成多个满环。单环占比请保留 category，省略 series')
    if typ in ('pie','doughnut') and 'series' not in data and len(data['values'])==1:
        series=data['category']
        if '无' in (_schema(board.root,data['dataset']) or ()):
            raise ValueError('数据集包含名为无的字段，请给该列起别名再制作单环图')
        tree=chart_edit.create(typ,dict(data,category='无',series=series),plain(spec.get('title',''),True))
        validate_sources(tree.find('Chart/Chart/ChartDefinition')[0],board.root,None,None,retained_kind=typ)
    obj=tree.find('Chart/Chart')
    style={k:spec[k] for k in ('colors','legend_visible') if k in spec}
    if style:
        chart_edit.patch_style(obj,obj.find('Plot'),style)
    _chart_typography(obj.find('Plot'),spec)
    if 'reverse_category' in spec:
        if typ not in ('column','bar','line','area'):
            raise ValueError('reverse_category 仅支持分类轴图表')
        chart_edit.patch_axis(obj.find('Plot'),dict(axis='y' if typ=='bar' else 'x',reverse=spec['reverse_category']))
    tree.tag='CC'
    tree.attrib.clear()
    tree.set('xmlVersion','20211223')
    tree.set('releaseVersion','11.5.0')
    return dump_xml(tree),{'doughnut':'d-chart-PIE','area':'d-chart-AREA'}.get(typ,'d-chart-'+typ.upper())


def kpi(board,content):
    """Native Duchamp KPI2 is an ECharts field collection, not a van chart."""
    keys(content,{'data','title','value_color','value_size','value_format','label_size'},'指标卡')
    data=content.get('data')
    keys(data,{'dataset','category','values','aggregation'},'指标数据')
    source=named(data.get('dataset'),'数据集')
    label=named(data.get('category'),'显示字段')
    values=data.get('values')
    if not isinstance(values,list) or len(values)!=1:
        raise ValueError('KPI 只接受一个度量字段')
    value=named(values[0],'度量字段')
    cols=_schema(board.root,source)
    if not cols or value not in cols or label not in cols:
        raise ValueError('无法静态确认指标卡的数据集或字段')
    fn=data.get('aggregation','none')
    if not isinstance(fn,str) or fn not in FUNCTIONS:
        raise ValueError('指标卡汇总仅支持 none/sum/count/average/min/max')
    from . import datasets
    from .fvs_business import LIMIT, numeric
    for td in board.datasets:
        if td.get('name')==source and datasets.kind(td)=='embedded' and fn!='count':
            names,rows,_=datasets._data(board.root,td,limit=LIMIT+1)
            pos=names.index(value)
            if not rows or any(pos>=len(row) or numeric(row[pos]) is None for row in rows):
                raise ValueError('KPI 度量 '+value+' 需有限数值。百分数用数值加单位，状态文字请用显示字段或表格')
    title=plain(content.get('title',''),True)
    root=X.Element('CC',xmlVersion='20211223',releaseVersion='11.5.0')
    X.SubElement(root,'LayoutAttr',selectedIndex='0')
    chart=X.SubElement(root,'Chart',name='',chartClass='com.fr.plugin.wysiwyg.chart.kpi.KPIElectronChart')
    X.SubElement(chart,'attr',refreshEnabled='false',refreshTime='10.0')
    definition=X.SubElement(chart,'ChartDataDefinitionProvider',{'class':'com.fr.chartx.data.DataSetDefinition'})
    fields=X.SubElement(definition,'AbstractColumnFieldCollection',{
        'class':'com.fr.plugin.wysiwyg.chart.kpi.KPIColumnFieldCollection',
        'pluginID':'com.fr.plugin.wysiwyg.v11','plugin-version':'4.15.0'})
    for slot,col in [('display',label),('value',value)]:
        item=X.SubElement(X.SubElement(fields,slot,type='ColumnField'),'ColumnField')
        attrs=X.SubElement(item,'attr',fieldName=col)
        if slot=='value':
            attrs.set('function',FUNCTIONS[fn])
        X.SubElement(X.SubElement(item,'DataFilterProperties'),'attr',
                     useTop='false',top='0',merge='false',hideNull='false')
    X.SubElement(fields,'FieldCollectionAttr',interval='0.0',title=title)
    X.SubElement(X.SubElement(definition,'TableData',{'class':'com.fr.data.impl.NameTableData'}),
                 'Name').text=X.CDATA(source.replace(']',']A'))
    heading=X.SubElement(chart,'ETitle')
    X.SubElement(heading,'attr',align='left',title=title)
    X.SubElement(heading,'moreAttr',isShow='true' if title else 'false',useHtml='false',floating='false')
    graphic=X.SubElement(chart,'KPIGraphic')
    def paint(parent,tint):
        X.SubElement(parent,'FineColor',color=color(tint),hor='-1',ver='-1')
    paint(child(child(graphic,'kpiGraphicAttr'),'themeColor'),'#007871')
    fmt=content.get('value_format','auto')
    patterns={'integer':'#,##0','decimal':'#,##0.00','auto':'#,##0.########'}
    if not isinstance(fmt,str) or fmt not in patterns:
        raise ValueError('value_format 仅支持 integer、decimal、auto')
    X.SubElement(graphic,'Format',{'class':'com.fr.base.CoreDecimalFormat','roundingMode':'6'}).text=X.CDATA(patterns[fmt])
    for key in ('title','name','value'):
        part=child(child(graphic,key),'AutoCustomTextFont')
        X.SubElement(part,'textFontAutoCustom',auto='false')
        sz=number(content.get('value_size',32) if key=='value' else content.get('label_size',18),8,96,integer=True)
        font=X.SubElement(part,'FRFont',name='Microsoft YaHei',style='1' if key=='value' else '0',size=str(sz*8))
        paint(child(font,'foreground'),content.get('value_color','#102E49'))
    return dump_xml(root)


def add(board,p,kind,name,content,layout):
    if kind not in KINDS or kind in ('pane','group'):
        raise ValueError('仅支持 title/rich_text/image/indicator/table/chart/query/query_button/tab')
    disambiguate(p['widgets'],name)
    w=make(name,kind)
    props=w['props']
    if layout is not None:
        set_layout(w,layout)
    extras=[]
    if kind=='indicator' and 'data' in content:
        w.update(type='d-chart-KPI2',widgetType='chart',functionPoint='interactiveChart')
        props['configFile']=resource(board,w['id']+'.chart',kpi(board,content),'chart',private=True)
    elif kind in ('title','indicator'):
        if kind=='indicator':
            keys(content,{'value','unit','label'},'静态指标卡')
            value=content.get('value')
            if type(value) not in (int,float) or not isfinite(value):
                raise ValueError('静态指标卡 value 需为有限数值')
            title=plain(content.get('label',''),True)+str(value)+plain(content.get('unit',''),True)
        else:
            keys(content,{'text'})
            title=plain(content.get('text'))
        _static_title(w,title)
        props.update(style={'fontSize':42 if kind=='indicator' else 24,'fontWeight':'bold'},
                     color='#FFFFFF',textAlign='center')
    elif kind=='rich_text':
        w['version']='0.0.1'  # props.value uses the native pre-migration rich text format
        keys(content,{'runs'})
        runs=content.get('runs')
        if not isinstance(runs,list) or not 1<=len(runs)<=500:
            raise ValueError('需要 1–500 段富文本')
        values=[]
        for run in runs:
            keys(run,{'text','bold','color','size'})
            attributes={}
            if 'bold' in run:
                boolean(run['bold'])
                attributes['bold']=run['bold']
            if 'color' in run:
                attributes['color']=_color(run['color'])
            if 'size' in run:
                attributes['size']=number(run['size'],1,4096)
            values.append(dict(insert=plain(run.get('text')),attributes=attributes))
        props['value']=values+[{'insert':'\n'}]
    elif kind=='image':
        keys(content,{'resource'})
        rid=named(content.get('resource'))
        record=board.store.get('resources',{}).get(rid)
        if not record or not resource_file(record).lower().endswith(IMAGES):
            raise ValueError('图片资源不存在')
        props.update(asset={'type':'custom','value':rid},fillType='auto',hue=0)
    elif kind=='table':
        w['version']='0.0.2'
        rid=resource(board,w['id']+'.ec',table(content),'ec',private=True)
        props.update(configFile=rid,workbookName='',fitState=1)
    elif kind=='chart':
        payload,w['type']=chart(board,content)
        props['configFile']=resource(board,w['id']+'.chart',payload,'chart',private=True)
        w['functionPoint']='interactiveChart'
    elif kind=='query':
        keys(content,{'default','allow_blank'},empty=True)
        allow=content.get('allow_blank',True)
        boolean(allow)
        props.update(fontSize=14,enable=True,validation={'allowEmpty':{'open':allow,'errorTip':''}},
                     valueConfig={'type':'string','payload':{'value':plain(content.get('default',''),True)}})
    elif kind=='query_button':
        keys(content,{'text'},empty=True)
        props.update(value=plain(content.get('text','查询')),notRelationWidgetIds=[],fontStyle={'fontSize':14})
    else:
        keys(content,{'tabs'})
        tabs=content.get('tabs')
        if not isinstance(tabs,list) or not 1<=len(tabs)<=50 or len(set(tabs))!=len(tabs):
            raise ValueError('tabs 需要 1–50 个不重复的页签名')
        props.update(current=0,tabButtonType='tab',tabCard={'layout':'equal','showType':'fix'})
        for label in tabs:
            pane=make(name+' · '+plain(label),'pane')
            disambiguate(p['widgets'],pane['name'])
            pane['props']['tabName']=label
            pane['parent']=w['id']
            pane['states'].update(width=w['states']['width'],height=w['states']['height'])
            w['children'].append(pane['id'])
            extras.append(pane)
    p['widgets'].extend([w,*extras])
    return w


def _simple(w):
    m=w.get('states',{}).get('matrix')
    if not isinstance(m,list) or len(m)!=6 or m[:4]!=[1,0,0,1]:
        raise ValueError('旋转、缩放或非标准坐标需在设计器分组')
    return m


def group(p,items,name):
    disambiguate(p['widgets'],name)
    if len(items)<2 or len({w['id'] for w in items})!=len(items) or any(w.get('parent') for w in items):
        raise ValueError('请提供至少两个无父节点的不同组件')
    dims=[(_simple(w)[4],_simple(w)[5],w['states']['width'],w['states']['height']) for w in items]
    x=min(a for a,_,_,_ in dims)
    y=min(a for _,a,_,_ in dims)
    parent=make(name,'group')
    set_layout(parent,{'x':x,'y':y,'width':max(a+b for a,_,b,_ in dims)-x,
                       'height':max(a+b for _,a,_,b in dims)-y})
    for w in items:
        mat=_simple(w)
        set_layout(w,dict(x=mat[4]-x,y=mat[5]-y))
        parent['children'].append(w['id'])
        w['parent']=parent['id']
    p['widgets'].append(parent)
    return parent


def ungroup(p,index,w):
    if w['type']!='d-group' or w.get('parent'):
        raise ValueError('仅可拆开顶层普通分组')
    if any(w.get(k) for k in ('events','actions','widgetEvents')) or index.impact([w['id']])['incoming']:
        raise ValueError('分组仍有关联事件')
    origin=_simple(w)
    for cid in w['children']:
        child=index.widgets[cid]
        mat=_simple(child)
        set_layout(child,dict(x=mat[4]+origin[4],y=mat[5]+origin[5]))
        child['parent']=''
    p['widgets'].remove(w)
