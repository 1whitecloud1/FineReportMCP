"""Read-only sheet checks. Sources are resolved only under the configured reportlets root."""
from __future__ import annotations

from .storage import is_formula
import re
import sqlite3
import time
from contextlib import closing
from hashlib import sha256

from .cpt_changes import source
from .data_columns import aggregation_from_o, mode_from_o, parse_binding
from .db_probe import _connect_sqlite_ro, _quote_ident
from .grid_units import FONT_SCALE, fr_convert_units, measure, read_diagonal
from .input_checks import InputIssue
from .pagination import axes, axis_name, estimate, page_info
from .xml_engine import parse_a1, to_a1


def _report(root, name):
    reports = root.findall('Report')
    if name is not None:
        reports = [r for r in reports if r.get('name') == name]
    if not reports or name is not None and len(reports)!=1:
        raise InputIssue('请用 fr_inspect_grid 核对工作表名称')
    if reports[0].find('Block') is not None:
        raise InputIssue('当前仅估算普通工作表，聚合分块需单独核对页面')
    return reports[0]


def fr_check_pagination(viewlet: str, sheet: str | None = None, column_counts: dict[str,int] | None = None,
                        row_counts: dict[str,int] | None = None, require_single_width: bool = False) -> dict:
    """CPT 分页估算，默认第一张普通工作表。column_counts={"C":5}、row_counts={"4":9} 为展开后的总列数和总行数。
    扣除边距、页眉页脚、重复行列，计入强制分页并单列 Web 固定行数估算。require_single_width=true 要求横向一页。"""
    _,_,_,root,meta=source(viewlet)
    report=_report(root,sheet)
    return dict(**meta,**estimate(report,report,column_counts,row_counts,require_single_width))


def _cells(report):
    result={}
    for c in report.findall('CellElementList/C'):
        key=to_a1(int(c.get('c','0')),int(c.get('r','0')))
        if key in result:
            raise InputIssue('工作表存在重复坐标，请先检查模板结构')
        result[key]=c
    return result


def _attr(node, key, default=None):
    return node.get(key,default) if node is not None else default


def _style(style):
    font=style.find('FRFont') if style is not None else None
    background=style.find('Background') if style is not None else None
    border={}
    for side in ('Top','Left','Bottom','Right'):
        edge=style.find('Border/'+side) if style is not None else None
        if edge is not None and edge.get('style','0')!='0':
            border[side]=[edge.get('style'),_attr(edge.find('color/FineColor'),'color',edge.get('color','-16777216'))]
    return dict(font_size_pt=int(_attr(font,'size',0))/FONT_SCALE or None, font=_attr(font,'name'),
                bold=bool(int(_attr(font,'style',0)) & 1),align=_attr(style,'horizontal_alignment'),
                valign=_attr(style,'vertical_alignment'), borders=border,
                foreground=_attr(font.find('foreground/FineColor'),'color',font.get('foreground')) if font is not None else None,
                background=_attr(background.find('color/FineColor'),'color',background.get('color')) if background is not None else None)


def _signature(cell,styles):
    obj=cell.find('O')
    exp=cell.find('Expand')
    binding=parse_binding(obj)
    diag=read_diagonal(obj)
    kind='empty' if obj is None else _attr(obj,'t','text')
    if is_formula(obj):
        kind='formula'
    def parent(axis):
        return _attr(exp,axis) or ('none' if _attr(exp,axis+'ParentDefault')=='false' else 'default')
    idx=int(cell.get('s','-1'))
    sig=dict(span=[int(cell.get('cs','1')),int(cell.get('rs','1'))],kind=kind,
             expand={'0':'vertical','1':'horizontal'}.get(_attr(exp,'dir'),'none'),
             left_parent=parent('left'),top_parent=parent('up'),
             binding=list(binding) if binding else None, mode=mode_from_o(obj), aggregation=aggregation_from_o(obj),
             diagonal=diag, **_style(styles[idx] if 0<=idx<len(styles) else None))
    if kind in ('text','formula'):
        # Report a changed literal without exposing sensitive values in a layout report.
        sig['content']=sha256(''.join(obj.itertext()).strip().encode()).hexdigest()
    return sig


def fr_compare_layout(viewlet: str, reference_viewlet: str, sheet: str | None = None,
                      reference_sheet: str | None = None, tolerance_pct: float = 10,
                      limit: int = 80) -> dict:
    """只读对照两份 CPT 的有效行列尺寸、纸张、合并、字体、边框、斜线、绑定、扩展和合计。
    reference_viewlet 用本机官方样例的相对路径。行列尺寸默认容差 10%，仅比较指定工作表或各自首表，不渲染。"""
    if not 0<=tolerance_pct<=100 or type(limit) is not int or not 1<=limit<=300:
        raise InputIssue('tolerance_pct 范围 0–100，limit 范围 1–300')
    _,_,_,root,meta=source(viewlet)
    _,_,_,ref,ref_meta=source(reference_viewlet)
    a,b=_report(root,sheet),_report(ref,reference_sheet)
    differences,counts=[],{}
    def compare(loc, field, current, expected):
        if current==expected:
            return
        if field in ('col_width','row_height') and current is not None and expected is not None:
            if abs(current-expected)*100 <= expected*tolerance_pct:
                return
            current,expected=measure(current),measure(expected)
        counts[field]=counts.get(field,0)+1
        if len(differences)<limit:
            if field=='content':
                current,expected='不同','参考内容'
            differences.append(dict(location=loc,field=field,actual=current,reference=expected))
    ax,bx=axes(a),axes(b)
    for idx,key in enumerate(('col_width','row_height')):
        left,right=ax[idx],bx[idx]
        for i in range(max(len(left),len(right))):
            compare(axis_name(i,idx==0),key,left[i] if i<len(left) else None,right[i] if i<len(right) else None)
    page1,page2=page_info(a)[0],page_info(b)[0]
    for k,v in page1.items():
        if not k.startswith(('default_','available_')):
            compare('sheet',k,v,page2[k])
    for tag in ('HR','HC','FR','FC'):
        items=[r.find('ReportPageAttr/'+tag) for r in (a,b)]
        compare('sheet',tag,*[(_attr(item,'F'),_attr(item,'T')) for item in items])
    for label in ('FrozenColumnRow',):
        compare('sheet',label,*[_attr(r.find('ReportAttrSet/ReportSettings/'+label),'columnrow') for r in (a,b)])
    ca,cb=_cells(a),_cells(b)
    sa,sb=root.findall('StyleList/Style'),ref.findall('StyleList/Style')
    for addr in sorted(ca.keys() | cb.keys(),key=lambda pos:parse_a1(pos)[::-1]):
        if addr not in ca or addr not in cb:
            compare(addr,'present',addr in ca, addr in cb)
            continue
        sig1,sig2=_signature(ca[addr],sa),_signature(cb[addr],sb)
        for field in sorted(sig1.keys() | sig2.keys()):
            compare(addr,field,sig1.get(field),sig2.get(field))
    total=sum(counts.values())
    return dict(ok=True,**meta,reference_viewlet=ref_meta['source_viewlet'],reference_sha256=ref_meta['source_sha256'],
                sheet=a.get('name'),reference_sheet=b.get('name'),matched=not total,counts=counts,
                difference_count=total,differences=differences,truncated=total>limit,tolerance_pct=tolerance_pct,
                preview='not_verified',scope='结构差异供复核，显式父格与默认父格可能等效。未对比实际渲染。')


def _cross_counts(cfg,table,fields):
    # Only read metadata and fixed group counts. Legacy examples sometimes select all columns.
    query=(table.findtext('Query') or '').strip()
    match=re.fullmatch(r'(?is)SELECT\s+(\*|\w+(?:\s*,\s*\w+)*)\s+FROM\s+(?:PUBLIC\.)?(\w+)'
                       r'(?:\s+WHERE\s+1\s*=\s*1)?(?:\s+ORDER\s+BY\s+\w+(?:\s*,\s*\w+)*)?\s*;?',query)
    if (table.get('class')!='com.fr.data.impl.DBTableData'
            or table.findtext('Connection/DatabaseName','').strip().casefold()!='frdemo'
            or not match or table.find('Parameters/Parameter') is not None
            or (table.findtext('PageQuery') or '').strip()):
        raise InputIssue('仅支持 FRDemo 单表明细 SELECT、可选 WHERE 1=1 和简单排序，不模拟过滤或外部数据源')
    table_name=match[2]
    if table_name.lower().startswith('sqlite_') or (match[1]!='*' and not set(fields)<=set(re.split(r'\s*,\s*',match[1]))):
        raise InputIssue('维度或指标不在可确认的明细投影中')
    with closing(_connect_sqlite_ro(cfg.demo_db)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        deadline=time.monotonic()+6
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE AND type='table'",(table_name,)).fetchone():
            raise InputIssue('本机 FRDemo 中不存在对应数据表')
        target=_quote_ident(table_name)
        known={c[1] for c in db.execute('PRAGMA table_info('+target+')')}
        if not set(fields)<=known:
            raise InputIssue('无法确认数据库字段，请核对字段大小写')
        dims=','.join(map(_quote_ident,fields[:-1]))
        raw=db.execute('SELECT '+dims+',COUNT(*) FROM '+target+' GROUP BY '+dims+' LIMIT 10001').fetchall()
        if not raw or len(raw)>10000 or any(None in row for row in raw):
            raise InputIssue('交叉点为空、含空键或超过一万组，无法确认')
        return len({row[:-2] for row in raw}),len({row[-2] for row in raw}),[row[-1] for row in raw]


def fr_check_crosstab(viewlet: str, row_cells: list[str], column_cell: str, value_cell: str,
                       sheet: str | None = None, expected_aggregation: str = 'sum') -> dict:
    """用本地 FRDemo 单表明细的分组计数检查交叉点重复、汇总和展开后分页。只读，不执行模板 SQL。
    row_cells=["A4","B4"] 按从外到内的行维度顺序，column_cell="C3"，value_cell="C4"。默认检验求和，单条记录允许直接取值。"""
    if not 1<=len(row_cells)<=12 or expected_aggregation not in ('sum','average','min','max','count'):
        raise InputIssue('行维度需 1–12 项，expected_aggregation 支持 sum、average、min、max、count')
    cfg,_,_,root,meta=source(viewlet)
    report=_report(root,sheet)
    cells=_cells(report)
    coords=[s.strip().upper() for s in [*row_cells,column_cell,value_cell]]
    if len(set(coords))!=len(coords) or any(s not in cells for s in coords):
        raise InputIssue('请指定不同的现有行维度、列维度和交叉格坐标')
    nodes=[cells[k] for k in coords]
    bindings=[parse_binding(n.find('O')) for n in nodes]
    if not all(bindings) or len({b[0] for b in bindings})!=1:
        raise InputIssue('请提供同一明细数据集中的数据列坐标')
    tables=[n for n in root.findall('TableDataMap/TableData') if n.get('name')==bindings[0][0]]
    if len(tables)!=1:
        raise InputIssue('无法确定数据集')
    issues=[]
    def issue(code,coord,detail):
        issues.append(dict(code=code,level='FAIL',coord=coord,detail=detail))
    for key,node in zip(coords[:-1],nodes[:-1]):
        if _attr(node.find('Expand'),'dir')!=('1' if key==coords[-2] else '0') or mode_from_o(node.find('O'))!='group':
            issue('X01',key,'请检查分组及扩展方向')
    def check_parent(i,axis,parent):
        exp=nodes[i].find('Expand')
        explicit=_attr(exp,axis)
        if ((explicit and explicit.upper()!=parent) or
                (not explicit and _attr(exp,axis+'ParentDefault')=='false')):
            issue('X03',coords[i],'父格与所选行列维度不符')
    for i in range(1,len(row_cells)):
        check_parent(i,'left',coords[i-1])
    value=nodes[-1]
    expand=value.find('Expand')
    if _attr(expand,'dir') in ('0','1'):
        issue('X02',coords[-1],'交叉点应由行列父格共同限定，不再独立扩展')
    check_parent(-1,'left',coords[-3])
    check_parent(-1,'up',coords[-2])
    try:
        conditions=[condition for n in nodes for condition in n.findall('O/Condition')]
        if (any(len(c) or (c.text or '').strip() or c.attrib!={'class':'com.fr.data.condition.ListCondition'} for c in conditions)
                or any(n.find('O/Parameters/Parameter') is not None for n in nodes)):
            raise InputIssue('数据列含额外条件，请在原生预览中核查')
        nr,nc,sizes=_cross_counts(cfg,tables[0],[b[1] for b in bindings])
    except (InputIssue,sqlite3.Error, OSError, ValueError) as exc:
        reason=str(exc) if isinstance(exc,InputIssue) else '无法读取本机 FRDemo 快照，请确认配置与查询范围'
        return dict(**meta,passed=False,status='not_verified',preview='not_verified',issues=issues,next_action=reason)
    agg=aggregation_from_o(value.find('O'))
    many=sum(n>1 for n in sizes)
    if agg!=expected_aggregation and (many or agg or expected_aggregation=='count' or mode_from_o(value.find('O'))=='summary'):
        issue('X04',coords[-1],f'{many} 个交叉点含多条明细，按验收要求应使用 summary 和 {expected_aggregation}')
    col=parse_a1(coords[-2])[0]
    row=parse_a1(coords[-3])[1]
    pages=estimate(report,report,{axis_name(col,True):nc},{str(row+1):nr})
    return dict(**meta,passed=not issues,status='failed' if issues else 'passed',preview='not_verified',
                scope='仅核对明细键重复与交叉格设置，分页估算单列给出。未渲染报表。',issues=issues,
                rows=nr,columns=nc,records=sum(sizes),intersections=len(sizes),multiple_records=many,
                max_records_per_intersection=max(sizes),aggregation=agg,pagination=pages)


TOOLS=(fr_convert_units,fr_check_pagination,fr_compare_layout,fr_check_crosstab)
