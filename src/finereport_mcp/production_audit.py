"""Read-only business checks. Never run native formulas, scripts or remote SQL."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
import math
import re
import sqlite3

from .business_audit import Panel, Review
from .cell_io import text
from .cpt_changes import source
from .db_probe import _connect_sqlite_ro
from .input_checks import InputIssue
from .param_model import ARRAY, kind
from .param_scenarios import _bind, _LIMIT, configure_snapshot, expressions, Unsupported
from .param_values import ReturnFormat


def fr_check_param_expressions(viewlet: str | None = None, sql: str | None = None) -> dict:
    """传 CPT 路径 viewlet 或候选 sql 二选一。定位嵌套占位符、空参判断、IN 引号与多选格式风险。
    只检查本机可模拟的语法，不执行 SQL 或公式。未覆盖语法需帆软预览。"""
    if (viewlet is None) == (sql is None) or sql is not None and not sql.strip():
        raise InputIssue('请只传 viewlet 或非空 sql')
    if sql is not None:
        return expressions({'candidate': sql})
    _, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    return dict(**meta, **expressions(panel.sql, panel))


def _options(params, limit, scale=2):
    if type(limit) is not int or not 1 <= limit <= 50 or type(scale) is not int or not 0 <= scale <= 8:
        raise InputIssue('limit 应为 1–50，scale 应为 0–8 的整数')
    supplied = {}
    if params is not None and (not isinstance(params, dict) or len(params)>32):
        raise InputIssue('params 应为最多 32 项的对象')
    for name, value in (params or {}).items():
        items = value if isinstance(value, list) else [] if value in (None, '') else [value]
        if len(items)>100 or any(type(v) not in (str, int, float) or
                isinstance(v, str) and (not v.strip() or len(v)>256) or
                type(v) is float and not math.isfinite(v) for v in items):
            raise InputIssue('参数只接受有限数字、短文本或至多 100 项的列表')
        supplied[name] = items
    return supplied


def _local(panel, ds):
    t = panel.tables.get(ds)
    if (t is None or ds not in panel.sql or t.get('class','com.fr.data.impl.DBTableData')!='com.fr.data.impl.DBTableData'
            or text(t, 'Connection/DatabaseName').casefold()!='frdemo'):
        raise Unsupported('需指定明确连接 FRDemo 的 SQL 数据集，请核对 dataset。不回退到其他数据源')
    if len(t.getparent().findall('TableData')) != len(panel.tables):
        raise Unsupported('数据集名称不唯一或缺失')


def _columns(columns, *, allow_empty=False):
    if (not isinstance(columns, list) or not allow_empty and not columns or len(columns)>16 or
            any(not isinstance(k, str) or not k.strip() or len(k)>128 for k in columns)
            or len({k.casefold() for k in columns}) != len(columns)):
        raise InputIssue('字段名须非空且不重复，最多 16 列')


def _projection(sql, fields):
    # Qualified identifiers opt in to recovering unprojected source fields.
    # Never change the grain of DISTINCT, compound, window or aggregated queries.
    extra = list(dict.fromkeys(k for k in fields if '.' in k))
    if not extra:
        return sql
    if (any(not re.fullmatch(r'[^\W\d]\w*\.[^\W\d]\w*', k) for k in extra)
            or len(re.findall(r'(?i)\bselect\b', sql)) != 1
            or re.search(r'(?i)\b(distinct|group|having|union|except|intersect|over|limit|offset)\b|'
                         r'\b(sum|avg|count|min|max|total|group_concat)\s*\(|\border\s+by\s+\d', sql)):
        raise Unsupported('仅普通明细 SELECT 可用 表别名.字段 补取源列，聚合查询须直接使用已有结果列')
    m = re.search(r'(?i)\s+from\s+', sql)
    if not m or any(not re.search(r'(?i)\b(?:from|join)\s+(?:\w+\s+(?:as\s+)?)?'
                                     + re.escape(k.split('.')[0])+r'\b',sql[m.start():]) for k in extra):
        raise Unsupported('补取字段必须使用 FROM 或 JOIN 中已有的简单表别名')
    return sql[:m.start()] + ''.join(', '+k+' AS "'+k+'"' for k in extra) + sql[m.start():]


def _rows(db, panel, ds, fields, supplied):
    if any(not k for k in fields):
        raise Unsupported('缺少实际值或显示值字段')
    names = panel.params[ds]
    formats = {k:ReturnFormat.read(panel.widgets[k]) for k in names
               if k in panel.widgets and kind(panel.widgets[k]) in ARRAY}
    sql, args = _bind(panel.sql[ds], {k:supplied.get(k, []) for k in names}, formats)
    cur = db.execute(_projection(sql, fields), args)
    labels = [d[0].casefold() for d in cur.description]
    if len(labels)>128:
        raise Unsupported('结果超过 128 列')
    if any(labels.count(k.casefold()) != 1 for k in fields):
        raise Unsupported('缺列或存在重名列，请核对结果列。未投影的明细源列可显式传 表别名.字段')
    indices = [labels.index(k.casefold()) for k in fields]
    rows = []
    for row in cur:
        if len(rows)>=_LIMIT:
            raise Unsupported('结果超过 5000 行，请缩小参数范围，不使用截断数据验收')
        item = tuple(row[i] for i in indices)
        if any(isinstance(v,bytes) or isinstance(v,str) and len(v)>256 or
               isinstance(v,float) and not math.isfinite(v) for v in item):
            raise Unsupported('验收字段包含二进制、超长或非有限值')
        rows.append(item)
    return rows


def _run(cfg, meta, sources, supplied, check):
    review = Review()
    meta.update(mode='FRDemo_sqlite_snapshot', preview='not_verified', parameters=sorted(supplied))
    try:
        for panel, ds, label in sources:
            _local(panel, ds)
            extra = supplied.keys()-panel.params[ds]
            if extra and label != 'dictionary':
                raise Unsupported('传入了数据集未使用的参数，请核对两侧筛选条件')
        if supplied.keys() - set().union(*(p.params[ds] for p,ds,_ in sources)):
            raise Unsupported('存在未使用的参数，请核对字典依赖的上级控件')
        meta['param_expressions'] = [dict(side=label, dataset=ds, **expressions({ds:p.sql[ds]}, p))
                                     for p,ds,label in sources]
        with closing(_connect_sqlite_ro(cfg.demo_db)) as db, localcontext() as ctx:
            configure_snapshot(db)
            ctx.prec = 100
            result = check(db, review)
        advice = '请核对差异样本和字段口径' if review.failed else '仅本机快照通过，仍需核对帆软预览'
        if any(not r['passed'] for r in meta['param_expressions']):
            advice += '。参数兼容性未通过，快照只模拟筛选意图'
        return review.result(**meta, **result, status='failed' if review.failed else 'passed', next_action=advice)
    except Unsupported as exc:
        reason = str(exc)
    except (OSError, sqlite3.Error, DecimalException, ValueError, OverflowError):
        reason = '快照不可用、SQL 方言或字段不兼容，或超过安全限制。请核对 FR_DEMO_DB 和数据集'
    return dict(**meta, status='not_verified', passed=False, next_action=reason)


def _blank(v):
    return v is None or isinstance(v,str) and not v.strip()


def fr_check_dictionary_quality(viewlet: str, widget: str | None = None, params: dict | None = None,
                                limit: int = 10) -> dict:
    """检查本机 FRDemo 数据集字典的空值、重复键、一键多名和同名异键。widget 可选，params 可指定上级筛选。
    省略参数按空选检查，最多返回 limit 个歧义样本。"""
    supplied = _options(params,limit)
    cfg, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    widgets = list(panel.dicts) if widget is None else [widget]
    if not widgets or any(w not in panel.dicts or w in panel.duplicates for w in widgets):
        return dict(**meta, passed=False, status='not_verified', next_action='请指定唯一的参数面板数据集字典控件')
    datasets = list(dict.fromkeys(panel.dicts[w]['dataset'] for w in widgets))

    def check(db, review):
        reports = []
        cache = {}
        for w in widgets:
            spec = panel.dicts[w]
            fields = (spec['key'],spec['value'])
            token = (spec['dataset'],fields)
            if token not in cache:
                cache[token] = _rows(db,panel,spec['dataset'],fields,supplied)
            rows = cache[token]
            labels, keys = defaultdict(set), defaultdict(set)
            counts = Counter()
            for k, label in rows:
                if not _blank(k):
                    counts[k] += 1
                    if not _blank(label):
                        display = str(label).strip()
                        labels[display].add(k)
                        keys[k].add(display)
            ambiguous = [dict(label=l, keys=sorted(values,key=str)[:10]) for l,values in labels.items() if len(values)>1]
            metrics = dict(empty_keys=sum(_blank(k) for k,l in rows), empty_labels=sum(_blank(l) for k,l in rows),
                           duplicate_keys=sum(n>1 for n in counts.values()), conflicting_keys=sum(len(v)>1 for v in keys.values()),
                           ambiguous_labels=len(ambiguous))
            for i,(field, msg) in enumerate(zip(metrics, ('实际值为空','显示值为空','实际值重复','同一实际值对应多个显示值',
                                                       '不同实际值同名，请在显示列加编号并保留原始实际值')),1):
                if metrics[field]:
                    review.add('DQ0'+str(i),msg,widget=w,count=metrics[field],dataset=spec['dataset'])
            if not rows:
                review.add('DQ06','字典没有选项，请检查上级参数',widget=w)
            reports.append(dict(widget=w,**spec,rows=len(rows),**metrics,samples=ambiguous[:limit]))
        return dict(dictionaries=reports)
    return _run(cfg,meta,[(panel,n,'dictionary') for n in datasets],supplied,check)


def _decimal(value):
    if _blank(value):
        raise Unsupported('金额或计算因子为空，未按零补齐')
    v = Decimal(str(value))
    if not v.is_finite() or abs(v)>Decimal('1e20') or v.as_tuple().exponent < -30:
        raise Unsupported('金额或计算因子超出可审计范围')
    return v


def _key(row):
    if any(_blank(v) for v in row):
        raise Unsupported('业务键存在空值，无法可靠对齐')
    return tuple(row)


def _round(v, scale):
    return v.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)


def fr_audit_precision(viewlet: str, dataset: str = 'detail', amount_column: str = '行净销售额',
                       price_column: str = '单价', quantity_column: str = '数量',
                       discount_column: str | None = '折扣', keys: list[str] | None = None,
                       params: dict | None = None, scale: int = 2, input_scale: int = 2,
                       limit: int = 10) -> dict:
    """用本机 FRDemo 快照逐行核对金额。单价和折扣先按 input_scale 规整，再按单价×数量×(1−折扣)四舍五入到 scale 位。
    discount_column=null 表示无折扣。keys 用于定位，简单明细可用 d.单价 等补取未输出的源字段。"""
    supplied = _options(params,limit,scale)
    _options(None,limit,input_scale)
    keys = [] if keys is None else keys
    _columns(keys, allow_empty=True)
    factors = [amount_column,price_column,quantity_column] + ([] if discount_column is None else [discount_column])
    _columns(factors)
    cfg, _, _, root, meta = source(viewlet)
    panel = Panel(root)
    fields = keys + factors
    meta.update(dataset=dataset, keys=keys, scale=scale, input_scale=input_scale, rounding='ROUND_HALF_UP',
                added_fields=[k for k in fields if '.' in k])

    def check(db,review):
        rows = _rows(db,panel,dataset,fields,supplied)
        if not rows:
            raise Unsupported('没有可核对的明细行')
        actual = expected = raw_sum = absolute = Decimal(0)
        mismatches = half = over = 0
        samples = []
        for i,row in enumerate(rows,1):
            key = _key(row[:len(keys)])
            value, price, quantity, *discount = map(_decimal,row[len(keys):])
            rate = _round(discount[0],input_scale) if discount else Decimal(0)
            raw = _round(price,input_scale)*quantity*(1-rate)
            want = _round(raw, scale)
            half += abs(raw-want)==Decimal(5).scaleb(-scale-1)
            over += value != _round(value,scale)
            actual += value
            expected += want
            absolute += abs(value-want)
            raw_sum += raw
            if value != want:
                mismatches += 1
                if len(samples)<limit:
                    samples.append(dict(row=i,key=dict(zip(keys,key)),actual=str(value),raw=str(raw),
                                        expected=str(want),delta=str(value-want)))
        if mismatches:
            review.add('PR01','逐行金额与十进制舍入规则不符，请检查中间精度和舍入顺序',count=mismatches)
        if over:
            review.add('PR02','金额存在超出目标小数位的非零值',count=over)
        if re.search(r'(?i)[+-]\s*(?:\d+(?:\.\d*)?e-\d+|0\.0{4,}\d+)',panel.sql[dataset]):
            review.add('PR03','查询包含微量修正，负数和半分边界需另验',warn=True)
        return dict(rows=len(rows), mismatch_count=mismatches,halfway_rows=half,excess_precision_rows=over,
                    actual_total=str(actual),expected_total=str(expected),delta=str(actual-expected),
                    absolute_delta=str(absolute),round_after_sum=str(_round(raw_sum,scale)),samples=samples)
    return _run(cfg,meta,[(panel,dataset,'source')],supplied,check)


def fr_reconcile_reports(viewlet: str, reference_viewlet: str, keys: list[str],
                         amount_column: str = '行净销售额', dataset: str = 'detail',
                         reference_dataset: str | None = None, reference_column: str | None = None,
                         reference_keys: list[str] | None = None, params: dict | None = None,
                         aggregate: bool = False, scale: int = 2, limit: int = 10) -> dict:
    """同一 FRDemo 快照按业务键核对两报表数据集，差额为当前减参考。默认逐笔拒绝重复键，aggregate=true 显式分组汇总。
    两侧默认同列名，reference_keys 按位置对应 keys。简单明细可传 d.订单ID 补取源列。params 同时作用于两侧。"""
    supplied = _options(params,limit,scale)
    ref_keys = keys if reference_keys is None else reference_keys
    _columns(keys)
    _columns(ref_keys)
    if len(keys)!=len(ref_keys) or type(aggregate) is not bool:
        raise InputIssue('两侧键列数必须相等，aggregate 应为布尔值')
    ref_ds = dataset if reference_dataset is None else reference_dataset
    ref_amount = amount_column if reference_column is None else reference_column
    _columns([amount_column])
    _columns([ref_amount])
    cfg, _, _, root, meta = source(viewlet)
    _, _, _, ref_root, other = source(reference_viewlet)
    panel, ref_panel = Panel(root), Panel(ref_root)
    meta.update(reference_viewlet=other['source_viewlet'],reference_sha256=other['source_sha256'],
                dataset=dataset,reference_dataset=ref_ds,keys=keys,reference_keys=ref_keys,
                aggregate=aggregate,scale=scale,rounding='ROUND_HALF_UP')

    def check(db, review):
        def index(p,ds,cols,amount,side):
            rows = _rows(db,p,ds,cols+[amount],supplied)
            values,counts = defaultdict(Decimal),Counter()
            for row in rows:
                k = _key(row[:-1])
                counts[k] += 1
                values[k] += _round(_decimal(row[-1]),scale)
            duplicates = sum(n>1 for n in counts.values())
            if duplicates and not aggregate:
                review.add('RC01','键不唯一，请补全明细键或明确要求分组汇总',side=side,count=duplicates)
            total = sum(values.values(),_round(Decimal(0),scale))
            return values,counts,dict(rows=len(rows),unique_keys=len(values),duplicate_keys=duplicates,
                                      total=str(total),added_fields=[k for k in cols+[amount] if '.' in k])
        a,ac,source_info = index(panel,dataset,keys,amount_column,'source')
        b,bc,ref_info = index(ref_panel,ref_ds,ref_keys,ref_amount,'reference')
        if not a and not b:
            raise Unsupported('两侧均为空，未取得对账证据')
        samples = []
        different = only_a = only_b = 0
        absolute = Decimal(0)
        for key in dict.fromkeys([*a,*b]):
            delta = a.get(key,0)-b.get(key,0)
            if key not in a:
                only_b += 1
                reason = 'reference_only'
            elif key not in b:
                only_a += 1
                reason = 'source_only'
            elif not aggregate and (ac[key]>1 or bc[key]>1):
                reason = 'duplicate'
            elif delta:
                different += 1
                reason = 'amount'
            else:
                continue
            absolute += abs(delta)
            if len(samples)<limit:
                samples.append(dict(key=dict(zip(keys,key)),reason=reason,
                                    source=str(a[key]) if key in a else None,
                                    reference=str(b[key]) if key in b else None,delta=str(delta),
                                    source_rows=ac[key],reference_rows=bc[key]))
        if only_a or only_b:
            review.add('RC02','两侧业务键覆盖不一致',source_only=only_a,reference_only=only_b)
        if different:
            review.add('RC03','相同业务键的金额不一致',count=different)
        return dict(source=source_info,reference=ref_info,source_only=only_a,reference_only=only_b,
                    amount_mismatches=different,delta=str(Decimal(source_info['total'])-Decimal(ref_info['total'])),
                    absolute_delta=str(absolute),samples=samples)
    return _run(cfg,meta,[(panel,dataset,'source'),(ref_panel,ref_ds,'reference')],supplied,check)


TOOLS = (fr_check_param_expressions,fr_check_dictionary_quality,fr_audit_precision,fr_reconcile_reports)
