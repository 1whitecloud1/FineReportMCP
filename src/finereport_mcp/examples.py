"""Structural discovery from local templates. Never cache report contents or scripts."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import re

from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .input_checks import InputIssue
from .storage import is_formula, parse_xml

CHARTS = {'PIE':'饼图','COLUMN':'柱形图','LINE':'折线图','BAR':'条形图','AREA':'面积图',
          'RADAR':'雷达图','GAUGE_SLOT':'槽形仪表','GAUGE_RING':'环形仪表','GAUGE_THERMOMETER':'温度计',
          'WORD_CLOUD':'词云','KPI2':'指标卡','GANTT':'甘特图','SCATTER':'散点图','BUBBLE':'气泡图',
          'COLUMN_LINE':'柱线组合图','STACK_COLUMN':'堆积柱形图','STACK_BAR':'堆积条形图',
          'AREA_MAP':'区域地图','DRILL_AREA_MAP':'钻取地图','POINT_MAP':'点地图','CUSTOM_MAP':'自定义地图',
          'GROUP_MAP':'组合地图','FUNNEL':'漏斗图','HEAT_MAP':'热力图','TREE_MAP':'矩形树图'}
WIDGETS = {'d-workbook-x':'表格','d-workbook':'表格','d-text-title':'标题','d-text':'文本',
           'd-slideshow':'轮播','d-group':'分组容器','d-image':'图片','d-tab-pane':'标签页'}
ACTIONS = {'widgetLink':'联动','webPagePopover':'弹窗','jumpStory':'跳页','javascript':'脚本'}
ALIASES = {'柱状图':'柱形图','横向柱状图':'条形图','环形图':'单环图','环图':'单环图','趋势图':'折线图',
           '交叉报表':'交叉表','行列交叉':'交叉表','横向展开':'横向扩展','纵向展开':'纵向扩展',
           '斜线':'斜线表头','条件格式':'条件属性','父子关系':'父子格','多表填报':'多提交器',
           '主从填报':'多提交器','明细表':'表格','图表联动':'联动','钻取':'联动','下拉框':'下拉控件',
           'KPI':'指标卡','看板':'大屏','驾驶舱':'大屏','普通报表':'CPT','主子表':'多提交器'}
GUIDE = {
    '数据列':'按目标粒度选择分组或列表，度量单独汇总。复核空值、重复行和总计。',
    '交叉表':'核实横纵扩展是否在同一张表相交，指定两个父格以及交点的汇总方式。按两个方向分别对账。',
    '父子格':'先建立独立扩展格，再按新坐标指定 left_parent 和 top_parent。用两组不等长数据检查串行。',
    '斜线表头':'使用 diagonal_header.labels 和 backslash，保留标题排列方向，按新字宽调整合并区域。',
    '公式':'重映射公式引用，复核除零、空值、精度和跨行合计。不要直接复制坐标。',
    '条件属性':'把状态、阈值与单位改为目标业务口径。分别测试小于、等于、大于及空值。',
    '数据字典':'核验实际值唯一，显示值允许重名。纯显示关联优先用字典。',
    '填报':'核对主从键、字段映射及提交顺序。禁止沿用演示连接与提交器。用隔离库验证改单、删行、并发与回滚。',
    '多提交器':'逐个检查提交器是否存在真正的父子键关系。按目标库重建关系和事务边界。',
    '参数':'先配置目标参数、数据字典、默认值与查询按钮。核对清空、无结果和切换上级。',
    '联动':'按新组件 ID 和新参数名重建事件。验证点击、重置、无结果及翻页。不要照搬脚本。',
    '图表':'先明确指标粒度和单位，再重绑分类、系列和度量。逐系列比对数据，复杂插件只在识别范围内修改。',
    '饼图':'单环占比使用一个分类和一个值。检查扇区个数及合计，避免每行画一张整圆。',
    '表格':'按可读行高、标题和工具栏预留空间。动态明细使用 width 适配和明确的 page_rows，验证末页。',
    '大屏':'按观看距离确定主图面积、图例与轴字。沿用业务颜色含义，按目标分辨率复核对比度与裁切。',
    '地图':'先核对区域编码、同名地区和地图资源，再映射数值。复核未匹配的地区。',
    '合并单元格':'合并区域只在锚点写值。使用最长内容检查换行及实际分页。'
}


def extract(doc, board=None, *, detailed=False):
    from . import param_model, charts
    from .data_columns import mode_from_o
    from .grid_engine import to_a1
    counts, anchors, links, warnings = Counter(), {}, [], []
    positions = {}
    def hit(key, at=None, n=1):
        if not n:
            return
        counts[key] += n
        if at:
            anchors.setdefault(key, at)
    if board is None:
        from .chart_model import chart_type
        sheets = doc.findall('Report')
        hit('CPT')
        if len(sheets)>1:
            hit('多工作表', n=len(sheets))
        panel = param_model.layout(doc)
        for widget in param_model.widgets(panel):
            kind = param_model.kind(widget)
            hit('参数',dict(widget=param_model.wname(widget),kind=kind))
            if 'combo' in str(kind).lower():
                hit('下拉控件')
        for sheet in sheets:
            name = sheet.get('name')
            submits = sheet.findall('ReportWriteAttr/SubmitVisitor') + sheet.findall('ReportWriteAttr/Submiter')
            if submits:
                hit('填报',dict(sheet=name),len(submits))
            if sheet.findall('Block'):
                hit('分块',dict(sheet=name),len(sheet.findall('Block')))
            for idx, grid in enumerate(sheet.findall('Block') or [sheet]):
                for c in grid.findall('CellElementList/C'):
                    pos = to_a1(int(c.get('c',0)),int(c.get('r',0)))
                    at = dict(sheet=name,block=idx,coord=pos)
                    hit('单元格',at)
                    if c.get('cs','1')!='1' or c.get('rs','1')!='1':
                        hit('合并单元格',at)
                    o = c.find('O')
                    t = o.get('t') if o is not None else None
                    if t=='DSColumn':
                        attr = o.find('Attributes')
                        mode = mode_from_o(o)
                        at.update(mode=mode)
                        if attr is not None:
                            at.update(dataset=attr.get('dsName'),field=attr.get('columnName'))
                        hit('数据列',at)
                        hit({'group':'分组','list':'列表','summary':'汇总'}.get(mode,'其他数据列'),at)
                        if o.find('Condition') is not None:
                            hit('数据列筛选',at)
                        if detailed:
                            from .grid_engine import column_summary
                            info=column_summary(c)
                            if info['aggregation']:
                                at['aggregation']=info['aggregation']
                            if len(links)<80:
                                links.append(at)
                    elif is_formula(o):
                        hit('公式',at)
                        if o.get('class')=='Formula':
                            hit('旧式公式',at)
                    elif t=='CC':
                        hit('图表',at)
                        for plot in o.findall('Chart/Chart/Plot'):
                            typ = chart_type(plot)
                            hit(CHARTS.get(typ.upper(), '单环图' if typ=='doughnut' else typ),at)
                    elif t=='BiasTextPainter':
                        hit('斜线表头',at)
                    for path,label in [('HighlightList/Highlight','条件属性'),('NameJavaScriptGroup/NameJavaScript','超链接'),
                                       ('Widget','单元格控件'),('Display/Dictionary','数据字典'),('O/Dictionary','数据字典')]:
                        if c.find(path) is not None:
                            hit(label,at)
                    exp=c.find('Expand')
                    if exp is not None:
                        d=exp.get('dir')
                        if d in ('0','1'):
                            at['expand']='horizontal' if d=='1' else 'vertical'
                            hit('横向扩展' if d=='1' else '纵向扩展',at)
                        if exp.get('left') or exp.get('up'):
                            at.update(left_parent=exp.get('left'),top_parent=exp.get('up'))
                            hit('父子格',at)
                if grid.find('ReportPageAttr/HR[@F]') is not None:
                    hit('重复表头',dict(sheet=name,block=idx))
        if counts['横向扩展'] and counts['纵向扩展']:
            hit('交叉表',anchors['横向扩展'])
        if counts['填报']>1:
            hit('多提交器',anchors['填报'])
    else:
        from .chart_model import chart_type
        from .fvs_graph import Index
        from .interactions import inspect
        hit('大屏')
        if len(board.pages)>1:
            hit('多页面',n=len(board.pages))
        for page in board.pages:
            for w in page['widgets']:
                typ=w['type']
                at=dict(page=page['id'], widget=w['id'], name=w.get('name'), type=typ)
                positions[w['id']]=at
                if typ.startswith('d-chart-'):
                    k=typ[8:]
                    hit('图表',at)
                    hit(CHARTS.get(k,k),at)
                    if k in {'AREA_MAP','POINT_MAP','GROUP_MAP','CUSTOM_MAP','DRILL_AREA_MAP'}:
                        hit('地图',at)
                    if 'GAUGE' in k:
                        hit('仪表盘',at)
                    _, chart=board.chart(w)
                    if chart is not None and k=='PIE' and chart_type(chart.find('.//Plot'))=='doughnut':
                        hit('单环图',at)
                    entries=charts.inspect_bindings(chart) if chart is not None else []
                    if not entries:
                        warnings.append('图表字段待核对')
                    if detailed and len(links)<80:
                        links.append(dict(**at,bindings=entries[:8]))
                elif typ in WIDGETS:
                    hit(WIDGETS[typ],at)
                elif typ.startswith('d-controller-'):
                    hit('参数',at)
                    if 'combo' in typ:
                        hit('下拉控件',at)
        try:
            graph=Index(board,diagnose_events=True)
            info=inspect(graph,list(graph.widgets.values()))
            if graph.broken_events:
                warnings.append('F002 事件目标缺失，仅参考布局')
            for event in info['events']:
                for action in event['actions']:
                    if action['type'] in ACTIONS:
                        hit(ACTIONS[action['type']],positions.get(event['widget']))
            for t in info['tables']:
                if t.get('bindings'):
                    hit('动态表格',positions[t['id']])
                    if detailed and len(links)<80:
                        links.append(dict(**positions[t['id']],bindings=t['bindings'][:32]))
                if t.get('page_rows'):
                    hit('固定行分页',positions[t['id']])
        except (ValueError,TypeError,KeyError,AttributeError,IndexError):
            warnings.append('组件依赖未完整解析，编辑前核对')
    return dict(features=dict(counts),anchors=anchors,dependencies=links,warnings=list(dict.fromkeys(warnings)))


def reference(viewlet, demo_only=True):
    cfg=Settings.load()
    path=resolve_viewlet_path(viewlet,cfg,must_exist=True)
    rel=to_viewlet_relpath(path,cfg)
    if path.suffix.lower() not in ('.cpt','.fvs') or demo_only and not rel.lower().startswith('demo/'):
        raise InputIssue('需使用本机 demo/ 下的 CPT 或 FVS 相对路径')
    from .fvs import Board
    raw=path.read_bytes()
    b=Board(raw) if rel.lower().endswith('.fvs') else None
    return path,rel,sha256(raw).hexdigest(),b.root if b else parse_xml(raw),b


def status(report):
    def codes(value):
        if isinstance(value,dict):
            if value.get('level')=='FAIL' and value.get('code'):
                yield value['code']
            for v in value.values():
                yield from codes(v)
        if isinstance(value,list):
            for v in value:
                yield from codes(v)
    blockers=set(codes(report))
    for key in ('sql_review','js_review'):
        for entry in report.get(key,[]):
            blockers.update(entry['issues'])
    if report.get('error')=='事件目标不存在':
        blockers.add('F002')
    for k in ('writeback','grid_logic','param_linkage','param_expressions','sql_simplicity','xml_semantics'):
        if (report.get(k) or {}).get('passed') is False:
            blockers.add(k)
    passed=bool(report.get('passed'))
    return dict(production_static_passed=passed,blockers=sorted(blockers) or ([] if passed else ['待核对']),
                scope='static',preview='not_verified')


def fr_learn_example(viewlet: str) -> dict:
    """按 demo/ 路径学习一份示例。返回结构、原格或组件、绑定、设计要点、迁移步骤和生产风险，不执行脚本或查询。"""
    from .server import fr_validate_template
    path,rel,digest,root,b=reference(viewlet)
    info=extract(root,b,detailed=True)
    report=fr_validate_template(rel)
    grade=status(report)
    if sha256(path.read_bytes()).hexdigest()!=digest:
        raise InputIssue('P002 示例已变化，请重新读取')
    if b:
        from .fvs_design import layout
        design=layout(b,b.pages)
        review=report.get('design_review',{})
        info['design']=dict(pages=design['pages'],canvas={k:b.store.get(k) for k in ('width','height')},
                            typography=review.get('font_sizes',[])[:80],warnings=review.get('findings',[])[:50])
    if not b:
        from .writeback_model import inspect as inspect_writeback
        from .param_model import widgets,layout as panel_layout,kind,wname
        info['parameters']=[dict(name=wname(w),type=kind(w)) for w in widgets(panel_layout(root))][:64]
        if '填报' in info['features']:
            info['submit_structure']=[dict(sheet=sheet.get('sheet'),mode=sub['mode'],keys=len(sub['keys']),
                fields=len(sub['fields']),order=sub['order'],kind=sub['kind'])
                for sheet in inspect_writeback(root)['sheets'] for sub in sheet['submitters']]
    info['dataset_dependencies']=[dict(dataset=t.get('name'),parameters=[p.get('name') for p in
         t.findall('Parameters/Parameter/Attributes')]) for t in root.findall('TableDataMap/TableData')][:64]
    info.update(viewlet=rel,source_sha256=digest,validation=grade,
                guidance=[dict(feature=k,method=v) for k,v in GUIDE.items() if k in info['features']],
                dependency_limit=80,copy_policy='只复用声明的原生结构。目标表独立绑定数据源、参数、字段与约束，禁止带入原脚本、提交器和地址。')
    return info


def fr_find_examples(requirement: str, ext: str='all', features: list[str] | None=None,
                     limit: int=5, refresh: bool=False) -> dict:
    """制作前按中文工单查本机 demo，按功能覆盖组合参考。ext 为 all/cpt/fvs，features 可明确要求。闭卷任务禁用。"""
    from .catalog import search
    if not requirement.strip() or len(requirement)>1500 or ext not in ('all','fvs','cpt') or not 1<=limit<=12:
        raise InputIssue('请给出 1–1500 字需求，ext 为 all/cpt/fvs，limit 为 1–12')
    if features is not None and (len(features)>32 or any(not k.strip() or len(k)>64 for k in features)):
        raise InputIssue('features 最多 32 个非空功能名，每项不超过 64 字')
    catalog=search('',ext,refresh=refresh,library=True)
    items=catalog['templates']
    if ext=='all':
        scope='fvs' if any(k in requirement.lower() for k in ['大屏','看板','驾驶舱','fvs']) else 'cpt' if any(k in requirement.lower() for k in ['填报','cpt','普通报表']) else None
        if scope:
            items=[x for x in items if x['type']==scope]
    vocab=set(GUIDE)|set(CHARTS.values())|{k for x in items for k in x['features']}
    wants={ALIASES.get(k.strip(),k.strip()) for k in features or []}
    if not features:
        rest=requirement.replace('kpi','KPI')
        for k in sorted(vocab|set(ALIASES),key=lambda v:(-len(v),v)):
            if k in rest:
                wants.add(ALIASES.get(k,k))
                rest=rest.replace(k,' ')
    def relevance(x):
        stem=x['viewlet'].rsplit('/',1)[-1][:-4]
        return sum(1 for i in range(len(stem)-1) if stem[i:i+2] in requirement)
    candidates=[]
    for item in items:
        overlap=wants.intersection(item['features'])
        quality=relevance(item)
        if overlap or not wants and quality:
            candidates.append((item,overlap,quality))
    result=[]
    remaining=set(wants)
    while candidates and len(result)<limit:
        candidates.sort(key=lambda t:(bool(t[0]['warnings']),-len(t[1]&remaining),-len(t[1]),-t[2],t[0]['viewlet']))
        item,hits,_=candidates.pop(0)
        add=hits&remaining if not item['warnings'] else set()
        result.append(dict(viewlet=item['viewlet'],matched=sorted(hits),contributes=sorted(add),
                           features=item['features'],warnings=item['warnings'],
                           next_call=dict(tool='fr_learn_example',arguments=dict(viewlet=item['viewlet']))))
        remaining-=add
    return dict(requirements=sorted(wants),examples=result,uncovered=sorted(remaining),available=len(items),
                errors=catalog['error_count'],indexed=catalog['indexed'],scope='demo/',
                next_action='逐个调用 fr_learn_example 核对静态拦截和依赖，再用 fr_plan_transfer。功能命中不保证业务等价。')
