"""Read-only FineVis checks. Never execute template SQL or expose raw rows in diagnostics."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import re

from . import charts, datasets, fvs_graph, fvs_io, fvs_tables, interactions
from .fvs import _value
from .input_checks import InputIssue

LIMIT = 20000
NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')


def text(v):
    return '' if v is None else str(v).strip()


def numeric(v):
    s = text(v)
    if len(s)>96 or not NUMBER.fullmatch(s):
        return None
    try:
        n = Decimal(s)
        return n if n.is_finite() and abs(n.adjusted()) <= 100 else None
    except InvalidOperation:
        return None


def validate_expected(expected):
    """Independent rows use exact displayed values including row order."""
    import math
    if not isinstance(expected,dict) or not 1<=len(expected)<=50:
        raise ValueError('datasets 必须按数据集名登记 1–50 份预期快照')
    for ds,table in expected.items():
        if not isinstance(ds,str) or not ds.strip() or not isinstance(table,dict) or set(table)!={'columns','rows'}:
            raise ValueError('每份快照只含 columns 和 rows')
        cols,rows=table['columns'],table['rows']
        if (not isinstance(cols,list) or not 1<=len(cols)<=128 or
                not all(isinstance(c,str) and c.strip() for c in cols) or len(cols)!=len(set(cols)) or
                not isinstance(rows,list) or len(rows)>LIMIT or
                any(not isinstance(row,list) or len(row)!=len(cols) or
                    any(v is not None and (type(v) not in (str,int,float) or isinstance(v,float) and not math.isfinite(v)) for v in row) for row in rows)):
            raise ValueError('快照需唯一列名、等宽行和标量，每份最多 20000 行')


def _rect(w):
    state=w.get('states') or {}
    m=state.get('matrix') or []
    if len(m)!=6 or m[:4]!=[1,0,0,1] or w.get('parent'):
        return None
    rect=[m[4],m[5],state.get('width'),state.get('height')]
    return rect if all(type(x) in (int,float) for x in rect) else None


def _column(rows,field):
    if rows is None or (rows and field not in rows[0]):
        return None
    return [r[field] for r in rows]


def _filter(g,w,table,param):
    if table.get('read_only') or not table.get('bindings'):
        return None
    _,_,body=fvs_tables._ec(g,w,False)
    names=[]
    for obj in body.findall("CellElementList/C/O[@t='DSColumn']"):
        for condition in obj.findall('Condition'):
            for cmp in condition.findall('.//Compare'):
                if cmp.get('op')!='0':
                    continue
                key=cmp.find('Parameter/Attributes')
                if key is not None and key.get('name')==param:
                    field=cmp.getparent().findtext('CNAME')
                    if field:
                        names.append(field)
    return names[0] if names and len(set(names))==1 else None


def _title_match(t,w,keys):
    title=_value(t.get('props') or {})
    a,b=_rect(t),_rect(w)
    if not a or not b or not isinstance(title,str) or t.get('hide'):
        return False
    if not (-10<=b[1]-(a[1]+a[3])<=75 and max(a[0],b[0])<min(a[0]+a[2],b[0]+b[2])):
        return False
    return any(k and re.search(r'(?<![\w])'+re.escape(k)+r'(?![\w])',title) for k in keys)


class Analysis:
    """Public report contains counts. Private model supplies the browser oracle."""
    def __init__(self,board,expected=None):
        self.board=board
        self.g=fvs_graph.Index(board,diagnose_events=True)
        self.issues=[]
        self.links=[]
        self.kpis=[]
        self.charts={}
        self.snapshots={}
        self.origins={}
        self.comparisons=[]
        self.tables={}
        self._load(expected or {})
        self._inspect()
        self._links()
        from .fvs_quality import inspect
        inspect(self)
        if not self.charts and not self.tables:
            self.flag('FV00',{},'未找到可验证的原生数据组件','UNKNOWN')

    def flag(self,code,w,reason,level='FAIL',**detail):
        self.issues.append(dict(code=code,level=level,widget=w.get('name',''),message=reason,**detail))

    def _load(self,expected):
        for td in self.board.datasets:
            name=td.get('name')
            if datasets.kind(td)!='embedded':
                continue
            try:
                cols,rows,_=datasets._data(self.board.root,td,limit=LIMIT+1)
                if len(rows)>LIMIT or len(cols)!=len(set(cols)) or any(len(r)!=len(cols) for r in rows):
                    raise ValueError()
                self.snapshots[name]=[dict(zip(cols,map(text,row))) for row in rows]
                self.origins[name]='embedded'
            except (ValueError,KeyError,IndexError,TypeError,ArithmeticError):
                self.flag('FV01',{},'快照无法完整读取或列名不唯一，需另行核对','UNKNOWN',dataset=name)
        known={t.get('name') for t in self.board.datasets}
        for ds,table in expected.items():
            cols=table['columns']
            rows=[dict(zip(cols,map(text,row))) for row in table['rows']]
            actual=self.snapshots.get(ds)
            if ds in known and ds not in self.snapshots and not any(
                    t.get('name')==ds and datasets.kind(t)=='embedded' for t in self.board.datasets):
                self.snapshots[ds]=rows
                self.origins[ds]='reviewer'
                self.comparisons.append(dict(dataset=ds,source='reviewer',expected=len(rows),matched=None))
                continue
            match=actual is not None and len(actual)==len(rows) and all(
                all(a.get(k)==v for k,v in e.items()) for a,e in zip(actual,rows))
            self.comparisons.append(dict(dataset=ds,source='embedded',expected=len(rows),
                                         actual=len(actual) if actual is not None else None,matched=match))
            if not match:
                if actual is not None:
                    self.comparisons[-1].update(different_rows=sum(any(a.get(k)!=v for k,v in e.items()) for a,e in zip(actual,rows)),
                        positions=[i for i,(a,e) in enumerate(zip(actual,rows),1) if any(a.get(k)!=v for k,v in e.items())][:20])
                self.flag('FV02',{},'实际快照与登记的预期行数、字段、顺序或值不符',dataset=ds)

    def _inspect(self):
        for w in self.g.widgets.values():
            if not w['type'].startswith('d-chart-'):
                continue
            root=self.board.chart(w)[1]
            bindings=charts.inspect_bindings(root) if root is not None else []
            if len(bindings)!=1:
                self.flag('FV10',w,'无法确认唯一图表绑定','UNKNOWN')
                continue
            link=bindings[0]
            name=link.get('dataset')
            rows=self.snapshots.get(name)
            self.charts[w['id']]=link
            measures=link.get('values') or []
            if rows is not None and not rows:
                self.flag('FV13',w,'当前数据集无记录，需确认是否允许空态','UNKNOWN',dataset=name)
            if rows is None and w['type']!='d-chart-KPI2':
                self.flag('FV14',w,'未核对图表源数据，外部数据请提供独立快照','UNKNOWN',dataset=name)
            if w['type']=='d-chart-KPI2' or link.get('kind')=='kpi':
                key=measures[0] if measures else None
                values=_column(rows,key)
                fn=root.find('.//value/ColumnField/attr')
                aggregation=fn.get('function','').split('.')[-1] if fn is not None else ''
                if aggregation=='CountFunction' and values:
                    values=[str(len(values))] if all(values) else None
                self.kpis.append(dict(widget=w,field=key,values=values,dataset=name,
                                      aggregation=aggregation,
                                      pattern=root.findtext('.//KPIGraphic/Format','')))
                if values is None:
                    self.flag('FV11',w,'未取得指标实际值。登记独立快照或用浏览器核对，不能由字段名判定可渲染','UNKNOWN',field=key)
                elif not values or any(numeric(v) is None for v in values):
                    bad=[i for i,v in enumerate(values,1) if numeric(v) is None]
                    self.flag('FV12',w,'指标卡度量需可解析的有限数值。百分数用数值加单位并设 decimal，达标文字绑定显示字段或表格，避免直接作为度量',
                              dataset=name,field=key,invalid_rows=bad[:10],row_count=len(values))
            elif w['type'] in ('d-chart-PIE','d-chart-DOUGHNUT'):
                cat,series=link.get('category'),link.get('series')
                if cat and cat!='无' and (cat==series or (not series and len(measures)==1)):
                    self.flag('FV21',w,'每个分类可能分别成一个满环。单环占比将分类设为无，分片字段作系列，或用排序条形图',
                              category=cat,series=series)
            elif w['type'] in ('d-chart-LINE','d-chart-AREA') and rows is not None:
                for col in measures:
                    nums=[numeric(v) for v in (_column(rows,col) or [])]
                    if len(nums)>=2 and None not in nums and max(map(abs,nums))>0:
                        ratio=(max(nums)-min(nums))/max(map(abs,nums))
                        if ratio<Decimal('0.05'):
                            self.flag('FV31',w,'相对零基准的波幅低于 5%，复核实际纵轴。可展示相对目标的差值并列出原值','WARN',
                                      field=col,relative_span=round(float(ratio),6))

    def _links(self):
        info=interactions.inspect(self.g,list(self.g.widgets.values()))
        self.tables={t['id']:t for t in info['tables']}
        self.events=info['events']
        self.triggers=info['triggers']
        for event in self.events:
            if not event['enabled']:
                continue
            for action in event['actions']:
                if action['type']!='widgetLink' or not action['enabled']:
                    continue
                src=self.g.widgets[event['widget']]
                if (action.get('read_only') or action.get('is_all') or event['trigger']!='CLICK'
                        or len(action.get('parameters',[]))!=1 or not action.get('widgets')):
                    self.flag('FV40',src,'联动不是单字段点击筛选，需单独实测','UNKNOWN')
                    continue
                for dest in action['widgets']:
                    if dest not in self.tables:
                        self.flag('FV40',src,'联动目标不是可回读的原生明细表','UNKNOWN')
                        continue
                    self._link(src,self.g.widgets[dest],action['parameters'][0])

    def _link(self,src,dst,param):
        table=self.tables[dst['id']]
        binding=self.charts.get(src['id'],{})
        key=param.get('name')
        source=binding.get({'CATEGORY':'category','SERIES':'series'}.get(param.get('field'),''))
        field=_filter(self.g,dst,table,key)
        ds=table.get('dataset')
        values=_column(self.snapshots.get(binding.get('dataset')),source)
        details=self.snapshots.get(ds)
        groups=_column(details,field)
        if not field or not source or values is None or groups is None:
            self.flag('FV41',dst,'无法完整确认联动的分类、目标等值筛选或数据。对外部数据可提供独立快照','UNKNOWN',parameter=key)
            return
        keys=list(dict.fromkeys(values))
        counts=Counter(groups)
        missing=[k for k in keys if not counts[k]]
        extra=set(counts)-set(keys)
        main=[p.findtext('O','') for p in self.board.root.findall('Parameters/Parameter')
              if p.find('Attributes') is not None and p.find('Attributes').get('name')==key]
        config=[item.get('value') for group in self.board.store.get('parameterConfigs',[]) if isinstance(group,list)
                for item in group if isinstance(item,dict) and item.get('name')==key]
        default=text(main[0]) if main else None
        if not keys or '' in keys or missing:
            self.flag('FV42',dst,'分类未覆盖。明细应保留全部可选分类，用参数设置默认值，不能预先删除其他分类',
                      missing_count=len(missing),source_count=len(keys),missing_positions=[i for i,k in enumerate(keys,1) if not counts[k]][:50])
        if extra:
            self.flag('FV43',dst,'明细包含无法从源图选择的类别，核对过滤口径','WARN',extra_count=len(extra))
        if default and (default not in keys or not counts[default]):
            self.flag('FV44',dst,'首屏参数不属于有明细的可选分类',parameter=key)
        if not default:
            self.flag('FV45',dst,'未确认首屏模板默认值，请核对空态或传 filter_defaults','WARN',parameter=key)
        if len(main)>1 or (config and (len(config)!=1 or text(config[0])!=default)):
            self.flag('FV46',dst,'模板 XML 和页面参数的默认值不一致',parameter=key)
        elif main and not config:
            self.flag('FV47',dst,'默认值只有 XML 声明，核对设计器另存后的首屏','WARN',parameter=key)
        for page in self.board.pages:
            if len(keys)>1 and any(w['id']==dst['id'] for w in page['widgets']):
                for w in page['widgets']:
                    if w['type']=='d-text-title' and _title_match(w,dst,keys):
                        self.flag('FV48',w,'表格上方标题写死了某个可切换分类。绑定联动参数或改用中性标题',parameter=key)
        step=table.get('page_rows')
        cols=[c.get('field') for c in table.get('columns',[]) if c['visible'] and c.get('field')]
        buckets={k:[] for k in keys}
        for row in details:
            if row[field] in buckets:
                buckets[row[field]].append([row.get(c) for c in cols])
        self.links.append(dict(src=src,dst=dst,keys=keys,groups=buckets,default=default,columns=cols,
                               param=key,step=step,pagination=table.get('pagination'),field=field,
                               source=source,dataset=ds,source_dataset=binding.get('dataset')))

    def report(self):
        failures=[i for i in self.issues if i['level']=='FAIL']
        unknown=any(i['level']=='UNKNOWN' for i in self.issues)
        return dict(passed=not failures and not unknown,blocked=bool(failures),complete=not unknown,
                    status='blocked' if failures else 'partial' if unknown else 'passed',
                    findings=self.issues,kpis=len(self.kpis),datasets=self.comparisons,
                    links=[dict(source=x['src']['name'],target=x['dst']['name'],parameter=x['param'],
                                source_field=x['source'],target_field=x['field'],categories=len(x['keys']),
                                covered=sum(bool(v) for v in x['groups'].values()),page_rows=x['step'],
                                counts=[len(v) for v in x['groups'].values()][:100]) for x in self.links],
                    scope='静态检查快照、绑定和联动覆盖。未执行数据库查询或浏览器操作。')


def apply_business(board,report):
    try:
        business=Analysis(board).report()
    except (ValueError,TypeError,AttributeError,IndexError,KeyError,ArithmeticError):
        business=dict(passed=False,blocked=False,complete=False,status='partial',links=[],
                      findings=[dict(level='UNKNOWN',code='FV01',widget='',message='不支持的业务结构，需另行验证')])
    report['business_review']=business
    report['runtime_verified']=False
    if business['blocked']:
        report.update(passed=False,status='blocked',next_action='按 business_review.findings 修复后重新验证')
    return report


def fr_audit_fvs_business(viewlet:str, datasets:dict | None=None) -> dict:
    """检查 KPI 数值、主因分图、趋势波幅、标题、联动筛选与全分类覆盖。不执行 SQL。
    可传 datasets={数据集名:{columns:[...],rows:[[...]]}} 独立核对内置数据，外部源仅作预期。"""
    _,path,board,meta=fvs_io.read(viewlet)
    if datasets is not None:
        try:
            validate_expected(datasets)
        except ValueError as exc:
            raise InputIssue(str(exc)) from None
    result=Analysis(board,datasets).report()
    if sha256(path.read_bytes()).hexdigest()!=meta['source_sha256']:
        raise InputIssue('P002 检查期间源文件变化')
    return dict(**meta,**result)
