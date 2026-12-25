"""Duchamp reference layout summaries and strictly offline render-risk checks."""
from collections import Counter
import re

from .storage import parse_xml

GUIDE = (
    '先确定屏幕用途和观看距离。经营分析突出趋势、差异和可追溯明细，监控屏突出告警与状态。'
    '允许参考时用 fr_search_templates(ext="fvs") 找同类本机示例，再用 fr_inspect_fvs(design=true) 比较一到两份。'
    '只借鉴信息层次、图表比例、对齐和用色。闭卷任务遵守题面。'
    '先确定主图和用户点击后需看到的结果，再排次要指标。相同口径保持同色，告警色只用于异常。'
    '用间距、字重和对齐分区，避免每块都加深色标题条、边框、装饰图标、渐变或重复说明。'
    '只保留业务标题、时间、单位和必要交互提示。禁止把制作过程、SQL 或验收说明写进画布。'
    '检查文字和背景对比、金额小数、表格可读性、默认空态、点击和翻页。在目标尺寸和缩放后实看，静态通过不能代替运行验收。'
)

def guide():
    return dict(steps=GUIDE,examples=[
        dict(query='产品营收分析',focus='浅色经营分析，观察主图与明细表的分区、留白和标题数量。'),
        dict(query='人员变动分析',focus='先核对联动来源和明细映射，按新字段重建事件。'),
        dict(query='巡展地图',focus='检查地图和表格联动、筛选与展示层次。')],
        controls=dict(indicator='用数据集绑定，value_format 选 integer、decimal 或 auto。value_color 需和底色有足够对比。',
                      chart='比较用条形图，时间序列用折线，单环占比传 category 和一个 values 字段，省略 series。颜色用 colors 数组。'
                            '1920 宽的会议屏可从 axis_size=19、legend_size=19、指标 label_size=19 和 value_size=37 开始，缩放后复核。',
                      table='大屏表格建议 20 号左右，表头与正文分别设置，用 font_name 指定已安装字体、formats 指定金额。'
                            '分页按钮不控制页数。动态明细用 fit_mode=width、page_rows 并为表头及工具栏留空间，换区后再翻页。'))


def layout(board, pages):
    result=[]
    for p in pages:
        ws=[w for w in p['widgets'] if not w.get('hide')]
        sizes=Counter()
        tones=Counter()
        bg=p.get('background') or {}
        for w in ws:
            props=w.get('props') or {}
            style=props.get('style') or {}
            if isinstance(style,dict) and isinstance(style.get('fontSize'),(int,float)):
                sizes[style['fontSize']]+=1
            bgw=w.get('border') or {}
            for c in (props.get('color'),bgw.get('value') if isinstance(bgw,dict) else None):
                if isinstance(c,str) and c.startswith(('#','var(')):
                    tones[c]+=1
        def area(w):
            state=w.get('states') or {}
            a,b=state.get('width'),state.get('height')
            return a*b if isinstance(a,(float,int)) and isinstance(b,(float,int)) else 0
        main=[w for w in ws if str(w.get('type','')).startswith(('d-chart-','d-workbook'))]
        box = max(1,(board.store.get('width') or 0)*(board.store.get('height') or 0))
        components=[]
        for w in sorted(main,key=area,reverse=True)[:12]:
            state=w.get('states') or {}
            mat=state.get('matrix') or []
            components.append(dict(name=w.get('name'),id=w.get('id'),type=w.get('type'),parent=w.get('parent'),
                x=mat[4] if len(mat)==6 else None,y=mat[5] if len(mat)==6 else None,
                width=state.get('width'),height=state.get('height'),canvas_fraction=round(area(w)/box,4)))
        result.append(dict(arrangement=components,page=p.get('name'),visible=len(ws),component_counts=dict(Counter(w.get('type') for w in ws)),
                           title_sizes=dict(sizes),colors=[k for k,v in tones.most_common(8)],
                           background_type=bg.get('type') if isinstance(bg,dict) else None,
                           largest_data_widgets=[w.get('name') for w in sorted(main,key=area,reverse=True)[:4]]))
    return dict(guide=guide(),pages=result,scope='按可见标记和组件原始尺寸归纳。嵌套、轮播、字体渲染及实际可见性需预览。')


def _luma(color):
    if not isinstance(color,str) or not re.fullmatch(r'#[\da-fA-F]{6}(?:[fF]{2})?',color):
        return None
    def linear(n):
        x=int(color[n:n+2],16)/255
        return x/12.92 if x<=0.04045 else ((x+0.055)/1.055)**2.4
    return sum(weight*linear(i) for i,weight in ((1,.2126),(3,.7152),(5,.0722)))


def review(g):
    findings=[]
    fonts=[]
    width=g.board.store.get('width')
    def typography(role,nodes,threshold):
        if not nodes:
            return
        sizes=[]
        for node in nodes:
            raw=node.get('size') if node is not None else None
            if isinstance(raw,str) and re.fullmatch(r'[0-9]{1,5}',raw):
                sizes.append(int(raw)/8)
        smallest=min(sizes) if len(sizes)==len(nodes) else None
        fonts.append(dict(widget=w.get('name'),role=role,minimum=smallest))
        if isinstance(width,(int,float)) and width>=1800 and (smallest is None or smallest<threshold):
            note('FVS_SMALL_TEXT',f'{role}最小字号为 {smallest if smallest is not None else "默认或未知"}，会议屏建议从 {threshold} 起试，实看是否裁字。')
    def note(code,reason,block=False):
        findings.append(dict(code=code,widget=w.get('name'),id=w.get('id'),message=reason,level='FAIL' if block else 'WARN'))
    for w in g.widgets.values():
        kind=w.get('type','')
        props=w.get('props') or {}
        fill=w.get('border') or {}
        bg=fill.get('value') if isinstance(fill,dict) and fill.get('type')=='color' else None
        fg=props.get('color') if kind=='d-text-title' else None
        # The plugin calls version.split. Native legacy workbooks may use an empty
        # string (valid for split), which differs from an absent or null version.
        if (kind in ('d-workbook-x','d-workbook','d-text') and w.get('$modelType')=='duchamp/Widget'
                and not isinstance(w.get('version'),str)):
            note('FVS_WIDGET_VERSION','缺少组件版本，插件兼容处理可能在 version.split 失败。请用新版工具重建此组件。',True)
        if kind=='d-text-title':
            v=props.get('values')
            version=w.get('version')
            if version!='0.0.1' and (version or w.get('$modelType')=='duchamp/Widget') and not (
                    isinstance(v,str) or (isinstance(v,dict) and v.get('source') is not None)):
                note('FVS_TITLE_VALUES','标题缺少有效 props.values，可能触发 71310003。静态标题可用 fr_edit_fvs 的 set_widget 指定 text 后另存。',True)
        entry=g.configs.get(w['id'])
        if entry and entry.endswith(('.ec','.chart')):
            doc=parse_xml(g.board.read(entry))
            if entry.endswith('.ec'):
                from .fvs_tables import page_info
                body=doc.find('ElementCaseEditor/FormElementCase')
                styles=doc.findall('.//StyleList/Style')
                used={c.get('s') for c in doc.findall('.//CellElementList/C')}
                typography('表格',[s.find('FRFont') for i,s in enumerate(styles) if str(i) in used],18)
                if body is not None and body.find(".//O[@t='DSColumn']") is not None:
                    if props.get('fitState') in (2,6):
                        note('FVS_TABLE_HEIGHT','动态表格纵向铺满可能压缩多行。明细建议 fit_mode=width。')
                    enabled=any(btn.get('type')=='page' and btn.get('enable') for group in
                                (props.get('toolbar') or {}).get('buttonGroups',[]) for btn in group)
                    if enabled and not page_info(body)['page_rows'] and body.find('.//CellPageAttr') is None:
                        note('FVS_PAGINATION','已开工具栏，未识别固定行数分页。设置 page_rows 并在预览中实际翻页。')
                if any(f.get('name') in ('','Default',None) for f in doc.findall('.//StyleList/Style/FRFont')):
                    note('FVS_FONT','表格引用 Default 或未声明字体。指定服务器已安装字体再做缺失检测。')
            elif kind=='d-chart-KPI2':
                font=doc.find('.//KPIGraphic/value/AutoCustomTextFont/FRFont')
                typography('指标值',[font],30)
                typography('指标标签',[doc.find('.//KPIGraphic/name/AutoCustomTextFont/FRFont')],17)
                tint=font.find('foreground/FineColor') if font is not None else None
                if tint is None or not re.fullmatch(r'-?\d{1,12}',tint.get('color','')):
                    note('FVS_KPI_COLOR','指标卡依赖默认文字色，浅底可能白字。显式设置 value_color 并核对真实数字。')
                else:
                    fg='#%06X'%(int(tint.get('color'))&0xffffff)
            elif kind=='d-chart-BAR':
                plot=doc.find('./Chart/Chart/Plot')
                if plot is not None and plot.find('VanChartColumnPlotAttr[@isBar="true"]') is not None:
                    x=plot.find('XAxisList/VanChartAxis')
                    y=plot.find('YAxisList/VanChartAxis')
                    if (x is not None and y is not None and x.get('class','').endswith('.VanChartAxis')
                            and y.get('class','').endswith('.VanChartValueAxis')):
                        note('FVS_BAR_AXES','横向条形图的 X 应为数值轴，Y 应为分类轴。请重新创建图表。',True)
            elif kind=='d-chart-PIE':
                d=doc.find('.//MoreNameCDDefinition')
                if d is not None and len(d.findall('ChartSummaryColumn'))==1 and d.find('CategoryName') is not None:
                    note('FVS_PIE_SPLIT','单度量配分类会按行产生多张饼。若要看整体占比，需单图多系列。')
            if entry.endswith('.chart'):
                typography('坐标轴',[axis.find('TextAttr/Attr/FRFont') for axis in doc.findall('.//Plot/*/VanChartAxis')],17)
                typography('图例',[v.find('FRFont') for v in doc.findall('.//Legend4VanChart/Legend')
                                 if v.find("Attr[@visible='true']") is not None],17)
        a,b=_luma(fg),_luma(bg)
        if a is not None and b is not None and (max(a,b)+.05)/(min(a,b)+.05)<3:
            note('FVS_CONTRAST','文字和组件底色对比过低，实际展示可能看不到内容。')
    return dict(findings=findings,font_sizes=fonts,render='not_verified',scope='读取模板字号，实际像素取决于缩放、适配和字体安装。图表数据和点击结果需要原生预览。')
