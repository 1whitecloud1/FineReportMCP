"""Generate concrete, reviewable calls against a verified destination schema."""
from __future__ import annotations

from hashlib import sha256
import re

from .config import Settings
from .data_columns import _schema
from .examples import fr_find_examples, fr_learn_example, reference
from .input_checks import InputIssue
from .xml_engine import next_version_viewlet

TYPES={'柱形图':'column','折线图':'line','条形图':'bar','饼图':'pie','单环图':'doughnut','面积图':'area','雷达图':'radar'}


def _palette(cards):
    for card in cards:
        for p in card.get('design',{}).get('pages',[]):
            for color in p.get('colors',[]):
                if isinstance(color,str) and re.fullmatch('#[0-9a-fA-F]{6}',color):
                    if 36 < sum(bytes.fromhex(color[1:]))/3 < 195:
                        return color
    return '#136D82'


def fr_plan_transfer(viewlet: str, requirement: str, dataset: str, dimensions: list[str],
                     measures: list[str], examples: list[str] | None=None,
                     parameters: dict[str,str] | None=None, aggregation: str='sum',
                     page_rows: int=6, filter_defaults: dict[str,str] | None=None) -> dict:
    """以已有目标模板的真实数据集重建做法。按需求自动选例或给 1–5 个 demo 路径。
    dimensions、measures 为目标列名，parameters 为目标参数名到目标字段。只返回按顺序另存的调用，不执行、不移植 SQL 或脚本。
    CPT 支持分组、列表、父子格与交叉表。空白 FVS 支持基础图表、明细表与点击筛选。filter_defaults 为联动参数名到已核实首屏值的映射，未传时明细可能等到点击才显示。"""
    from .grid_engine import to_a1
    path,rel,digest,root,board=reference(viewlet,False)
    if rel.lower().startswith('demo/'):
        raise InputIssue('请在 demo/ 外准备目标模板，先用 fr_list_datasets 核对真实字段')
    if not requirement.strip() or len(requirement)>1500 or not 1<=len(dimensions)<=6 or not 1<=len(measures)<=8:
        raise InputIssue('需要 1–1500 字需求、1–6 个维度和 1–8 个度量')
    if aggregation not in ('sum','average','count','min','max') or not 1<=page_rows<=100:
        raise InputIssue('aggregation 为 sum/average/count/min/max，page_rows 取 1–100')
    fields=dimensions+measures
    params=parameters or {}
    if (len(set(fields))!=len(fields) or len(params)>12 or
        any(not re.fullmatch(r'[^\W\d]\w{0,63}',k) for k in params)):
        raise InputIssue('维度和度量不可重复，最多 12 个参数，参数名使用标识符')
    schema=_schema(root,dataset)
    missing=sorted((set(fields)|set(params.values()))-set(schema or []))
    if not schema or missing:
        return dict(ok=False,status='blocked',code='D002',missing=missing,known_columns=list(schema or ()),
                    next_action='核对数据集名称和可确认的输出列。先用 fr_inspect_dataset 查看列和类型，不能猜字段。',steps=[])
    ext='fvs' if board else 'cpt'
    matches=fr_find_examples(requirement,ext)
    if examples is None:
        examples=[r['viewlet'] for r in matches['examples'] if r['contributes']][:5]
        if not examples:
            examples=[r['viewlet'] for r in matches['examples'] if not r['warnings']][:1]
    if not examples:
        return dict(ok=False,code='D001',steps=[],next_action='无自动匹配。用 fr_find_examples 指定功能或手动选择示例。')
    if len(examples)>5 or len(set(examples))!=len(examples) or any(not v.lower().endswith('.'+ext) for v in examples):
        raise InputIssue('请提供 1–5 份互不重复且与目标格式相同的示例')
    cards=[fr_learn_example(v) for v in examples]
    needs=set(matches['requirements'])
    selected=[]; coverage=set()
    for card in cards:
        overlap=set(card['features']) & needs
        if card['warnings']:
            overlap-=set(['联动','脚本','跳页','弹窗'])
        coverage.update(overlap)
        selected.append(dict(viewlet=card['viewlet'],source_sha256=card['source_sha256'],
                             reuse=sorted(overlap),warnings=card['warnings'],validation=card['validation'],
                             locations={k:v for k,v in card['anchors'].items() if k in overlap}))
    checks=['验证目标粒度、空值、重复、舍入和合计，核对参数空态与筛选结果。']
    steps=[];implemented=set();cfg=Settings.load()
    def step(tool,**kw):
        prev=steps[-1]['arguments']['output_viewlet'] if steps else rel
        dst=next_version_viewlet(prev,cfg.reportlets_dir)
        steps.append(dict(tool=tool,arguments=dict(viewlet=prev,output_viewlet=dst,**kw)))
    def block(why):
        return dict(ok=False,status='blocked',code='D002',next_action=why,references=selected,steps=[])
    if filter_defaults is not None and (
        not board or '联动' not in needs or set(filter_defaults)!=set(params)
        or any(not v.strip() or len(v)>256 for v in filter_defaults.values())
    ):
        return block('filter_defaults 仅用于大屏联动，键与 parameters 的参数名一致，值为已核对的非空文本')
    if board:
        if board.pages[0]['widgets']:
            return block('自动排版需空白首页。请用 fr_create_blank_fvs 和 fr_create_dataset 准备新模板，避免遮挡已有组件。')
        width,height=board.store.get('width'),board.store.get('height')
        if not width or not height or width<720 or height<480:
            return block('请先设置至少 720 × 480 的画布，或按移动端需求单独排版')
        implemented.add('大屏')
        kinds=[k for k in TYPES if k in needs]
        if not kinds and ('图表' in needs or '联动' in needs):
            kinds=[next((k for card in cards for k in TYPES if k in card['features']),'条形图')]
        table=bool({'联动','表格','动态表格','固定行分页'}&needs)
        if not kinds and not table:
            return block('请指定基础图表或明细表。地图、复杂插件与外部资源需在设计器核对。')
        if len(kinds)>3:
            return block('单次自动排版至多三张基础图，请拆页或选择主图')
        gap=round(width*.018)
        # Use the median vertical share of chart+detail examples, but reserve at
        # least one readable detail row even when the source was a full-screen chart.
        shares=[]
        for card in cards:
            for page in card.get('design',{}).get('pages',[]):
                widgets=[w for w in page['arrangement'] if not w['parent'] and w['height']]
                graphs=[w['height'] for w in widgets if w['type'].startswith('d-chart-')]
                grids=[w['height'] for w in widgets if w['type'].startswith('d-workbook')]
                if graphs and grids:
                    shares.append(max(graphs)/(max(graphs)+max(grids)))
        fraction=min(.60,max(.36,sorted(shares)[len(shares)//2])) if shares else .45
        chart_h=min(height-3*gap-121,round(height*fraction)) if table else height-2*gap
        chart_w=(width-gap*(len(kinds)+1))//max(1,len(kinds))
        top=gap
        if kinds and (chart_w<310 or chart_h<190):
            return block('主图可用面积不足，请减少同屏组件')
        for i,k in enumerate(kinds):
            vals=measures[:1] if k in ('饼图','单环图') else measures
            data=dict(dataset=dataset,category=dimensions[0],values=vals,aggregation=aggregation)
            content=dict(chart_type=TYPES[k],data=data,title='、'.join(vals)+' / '+dimensions[0],
                         axis_size=19,legend_size=19,text_color='#183244')
            if len(vals)==1 and k not in ('单环图','饼图'):
                content['colors']=[_palette(cards)]
            step('fr_add_fvs_widget',widget_type='chart',name='分析'+str(i+1),content=content,
                 layout=dict(x=gap+i*(chart_w+gap),y=top,width=chart_w,height=chart_h))
            implemented.update([k,'图表'])
        if table:
            top=chart_h+gap*2 if kinds else gap
            table_h=height-top-gap
            rows=min(page_rows,(table_h-84)//37)
            if rows<1 or len(fields)*100>width-2*gap:
                return block('表格空间不足，请减少字段或分屏。避免整表纵向压缩。')
            step('fr_add_fvs_widget',widget_type='table',name='明细',content=dict(rows=[fields,['']*len(fields)]),
                 layout=dict(x=gap,y=top,width=width-2*gap,height=table_h))
            step('fr_edit_fvs_table',widget='明细',dataset=dataset,columns=[dict(field=f,title=f,width=(width-2*gap)//len(fields)) for f in fields],
                 page_rows=rows,fit_mode='width',style=dict(font_size=20,row_height=37,align='center',
                 font_name='Microsoft YaHei',color='#183244',header=dict(font_size=20,bold=True,background='#E6EDF2',color='#35526B')))
            implemented.update(['表格','动态表格','固定行分页'])
        if '联动' in needs:
            if len(params)!=1 or list(params.values())!=[dimensions[0]]:
                return block('联动需 parameters 传一个目标参数名到主图第一维度的映射，例如 {"area":"地区"}')
            if kinds[0] in ('单环图','饼图','雷达图'):
                return block('请选条形、柱形、面积或折线作为联动源，避免把分类与系列混用')
            mapping={v:k for k,v in params.items()}
            step('fr_set_fvs_linkage',source='分析1',target='明细',mapping=mapping,filters=mapping,
                 **({'filter_defaults':filter_defaults} if filter_defaults else {}))
            if not filter_defaults:
                checks.append('首屏等待点击，若要默认显示明细，请先核对候选值并传 filter_defaults。')
            implemented.update(['联动','参数'])
            checks.append('逐一点击两个分类，比较筛选前后的明细和总数，再检查翻页与清空。')
        elif params:
            return block('此方案的 FVS 参数用于点击联动。独立查询控件请另用 fr_add_fvs_widget 配置。')
        if shares and table and kinds:
            checks.append('已参考示例主图与明细区高度占比，按目标画布保留可读行高和工具栏。')
        checks.append('保留所有可选类别明细。先用 fr_validate_fvs_interactions 和 fr_audit_fvs_business 检查覆盖，再用 fr_review_visual 实测首屏、fr_test_fvs_interactions(run_browser=true) 回放点击、翻页与回切。')
    else:
        sheet=root.find('Report')
        if sheet is None or sheet.find('Block') is not None:
            return block('需要普通工作表作为首页。聚合报表须明确分块。')
        ops=[]
        cross='交叉表' in needs or '横向扩展' in needs
        def put(c,r,**kwargs):
            ops.append(dict(op='set_cell',coord=to_a1(c,r),**kwargs))
        def col(name):
            return {'ds':dataset,'col':name}
        if cross:
            if len(dimensions)!=2 or len(measures)!=1:
                return block('交叉表模板需按行、列顺序传两个维度和一个度量。多指标应另行规划交点。')
            a,b=dimensions
            if '斜线表头' in needs:
                put(0,1,diagonal_header=dict(labels=[b,a],backslash=False))
                implemented.add('斜线表头')
            else:
                put(0,1,text=a+' / '+b)
            put(1,1,ds_col=col(b),mode='group',expand='horizontal')
            put(0,2,ds_col=col(a),mode='group',expand='vertical')
            put(1,2,ds_col=col(measures[0]),mode='summary',aggregation=aggregation,left_parent='A3',top_parent='B2')
            implemented.update(['交叉表','横向扩展','父子格','汇总','分组'])
        else:
            detail='列表' in needs
            if not needs.intersection({'列表','汇总','分组','父子格'}) and examples:
                source_modes=[v.get('mode') for card in cards for v in card['dependencies']]
                detail=bool(source_modes and source_modes[0]=='list' and 'summary' not in source_modes)
            for j,f in enumerate(fields):
                put(j,1,text=f)
                attr={} if not j else dict(left_parent=to_a1(min(j,len(dimensions))-1,2))
                if j<len(dimensions):
                    attr.update(mode='list' if detail and not j else 'group',expand='vertical')
                elif detail:
                    attr.update(mode='list')
                else:
                    attr.update(mode='summary',aggregation=aggregation)
                put(j,2,ds_col=col(f),**attr)
            implemented.update(['父子格','列表'] if detail else ['父子格','分组','汇总'])
        implemented.update(['CPT','纵向扩展','数据列'])
        for c in sheet.findall('CellElementList/C'):
            x,y=int(c.get('c',0)),int(c.get('r',0))
            if x<(2 if cross else len(fields)) and y<3 and y+int(c.get('rs',1))>1:
                return block('目标区域第 2、3 行已存在单元格或合并区。请在空白工作表准备数据集。')
        step('fr_edit_cpt_grid',operations=ops)
        for param,field in params.items():
            step('fr_add_param_widget',name=param,widget_type='text')
            checks.append('参数 '+param+' 对应 '+field+'。控件仅提供输入，按实际字典及目标库类型配置过滤，再用 fr_validate_param_linkage 验证。')
        if '填报' in needs or '多提交器' in needs:
            checks.append('此方案只生成展示部分。用 fr_build_writeback 按真实目录独立配置主从键与校验，不能当作已完成填报。')
        checks.append('用 fr_validate_grid_logic 与 fr_check_pagination 核对扩展和分页。')
    if sha256(path.read_bytes()).hexdigest()!=digest:
        raise InputIssue('P002 目标已变化，请重新规划')
    return dict(ok=True,status='partial' if needs-implemented else 'planned',executed=False,
                source_sha256=digest,references=selected,uncovered_examples=sorted(needs-coverage),
                mapping=dict(dataset=dataset,dimensions=dimensions,measures=measures,parameters=params),
                planned=sorted(implemented),manual=sorted(needs-implemented),steps=steps,checks=checks,
                next_action='按顺序逐步用 fr_tool_help 预检并另存。每一步检查实际返回路径，失败立即停止。最后用 fr_validate_template 及独立验收。')
