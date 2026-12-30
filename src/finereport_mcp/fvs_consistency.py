"""Bounded, declarative cross-dataset checks. Only actual embedded rows count as observations."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
from hashlib import sha256

from . import fvs_io
from .fvs import _value
from .fvs_business import Analysis, numeric, text, validate_expected
from .input_checks import InputIssue


# Required and optional properties. No template expressions, joins or user code.
SCHEMA = {
    'keys': ('by', 'target'),
    'order': ('order', 'by'),
    'aggregate': ('target value', 'by result function tolerance top order'),
    'capacity': ('target by value limit', 'unit'),
    'ratio': ('target value denominator result', 'by scale places complement'),
    'default': ('parameter field order', ''),
    'status': ('value threshold field good bad', 'direction'),
    'changed': ('', 'columns'),
}


def name(v):
    return isinstance(v, str) and 0 < len(v.strip()) <= 256


def validate(rules, reference=None):
    if reference is not None:
        validate_expected(reference)
    if not isinstance(rules, list) or not 1 <= len(rules) <= 64:
        raise ValueError('rules 需 1–64 条规则')
    for i, r in enumerate(rules):
        at = f'rules[{i}] '
        if not isinstance(r, dict) or not name(r.get('kind')) or r['kind'] not in SCHEMA:
            raise ValueError(at+'kind 可选 '+', '.join(SCHEMA))
        kind = r['kind']
        req, opt = SCHEMA[kind]
        required = set(req.split()) | {'kind', 'dataset'}
        if required - r.keys() or r.keys() - required - set(opt.split()):
            raise ValueError(at+kind+' 需要 dataset '+req+'，可选 '+opt)
        for k, v in r.items():
            if k in ('by', 'columns'):
                ok = (isinstance(v, list) and 1 <= len(v) <= 16 and all(map(name, v))
                      and len(set(v)) == len(v))
            elif k == 'order':
                ok = (isinstance(v, list) and 1 <= len(v) <= 8 and
                      all(isinstance(t, dict) and set(t) == {'field', 'sort'} and name(t['field'])
                          and t['sort'] in ('asc','desc','number_asc','number_desc') for t in v))
            elif k in ('threshold', 'scale', 'tolerance'):
                ok = numeric(v) is not None and (k == 'threshold' or numeric(v) >= 0)
            elif k == 'places':
                ok = type(v) is int and 0 <= v <= 12
            elif k == 'complement':
                ok = type(v) is bool
            elif k == 'top':
                ok = type(v) is int and 1 <= v <= 20000 and 'order' in r
            elif k == 'function':
                ok = v in ('sum', 'count', 'min', 'max')
            elif k == 'direction':
                ok = v in ('ge','le')
            else:
                ok = name(v)
            if not ok:
                raise ValueError(at+k+' 不合法，by 为列名数组，order 为 [{field,sort}]，数值排序用 number_desc/number_asc')
        if kind in ('ratio','aggregate') and r.get('result',r['value']) in r.get('by',[]):
            raise ValueError(at+'汇总结果不能作为分组键')
        if r.get('target')==r['dataset']:
            raise ValueError(at+'请指定另一张目标表，不能与自身对账')
        if kind == 'status' and r['good'] == r['bad']:
            raise ValueError(at+'good 与 bad 不得相同')


def number(v):
    n = numeric(v)
    if n is None:
        raise ValueError('存在空值、非数值或超范围数')
    return n


def key(row, by):
    out = tuple(text(row[k]) for k in by)
    if '' in out:
        raise ValueError('分组键为空')
    return out


def ordered(rows, order):
    rows = list(rows)
    for spec in reversed(order):
        f, mode = spec['field'], spec['sort']
        cast = number if mode.startswith('number_') else text
        rows.sort(key=lambda row: cast(row[f]), reverse=mode.endswith('desc'))
    return rows


def index_rows(rows, by):
    return Counter(key(row, by) for row in rows)


def _test(model, r, refs, previous):
    kind, ds = r['kind'], r['dataset']
    by = r.get('by', [])
    rows = model.snapshots.get(ds)
    if model.origins.get(ds) != 'embedded' or rows is None:
        return None, dict(reason='未观测到完整的内置源数据，不能以预期值代替实测')
    if not rows:
        return False, dict(reason='源为空，无法证明规则成立')
    target = r.get('target')
    other = None
    if target:
        if target.startswith('@'):
            other = refs.get(target[1:])
        elif model.origins.get(target) == 'embedded':
            other = model.snapshots[target]
        if other is None:
            return None, dict(reason='缺少目标快照，独立 reference 表用 @表名')
    if kind == 'keys':
        left = index_rows(rows, by)
        counts = dict(duplicates=len(rows)-len(left))
        if other is not None:
            right = index_rows(other, by)
            counts.update(missing=len(right.keys()-left.keys()), extra=len(left.keys()-right.keys()),
                          target_duplicates=len(other)-len(right))
        match = not any(counts.values())
        if other is not None and not match:
            counts.update(extra_positions=[i for i,row in enumerate(rows,1) if key(row,by) not in right][:20],
                          missing_positions=[i for i,row in enumerate(other,1) if key(row,by) not in left][:20])
        return match, counts
    if kind == 'changed':
        if previous is None or ds not in previous.snapshots:
            return None, dict(reason='缺少基线快照')
        cols = r.get('columns', list(rows[0]))
        def values(items):
            return [tuple(row[k] for k in cols) for row in items]
        return values(rows) != values(previous.snapshots[ds]), dict(columns=cols)
    if kind == 'default':
        ranked = ordered(rows, r['order'])
        if len(ranked)>1 and all((number if spec['sort'].startswith('number_') else text)(ranked[0][spec['field']]) ==
                                 (number if spec['sort'].startswith('number_') else text)(ranked[1][spec['field']])
                                 for spec in r['order']):
            return None, dict(reason='第一名并列，需补充次排序字段')
        links = [x for x in model.links if x['param']==r['parameter']]
        expected = text(ranked[0][r['field']])
        if not links or not expected:
            return False, dict(reason='默认参数没有可验证的联动或首项为空')
        positions = [i for i, row in enumerate(ranked,1) if text(row[r['field']]) == links[0]['default']]
        return all(x['default']==expected for x in links), dict(actual_rank=positions[0] if positions else None)
    if kind == 'order':
        buckets = defaultdict(list)
        for row in rows:
            buckets[key(row, by)].append(row)
        bad = sum(group != ordered(group, r['order']) for group in buckets.values())
        return not bad, dict(groups=len(buckets), unordered=bad)
    f = r['value']
    if kind == 'status':
        def matches(row):
            value, limit = number(row[f]), number(r['threshold'])
            good = value >= limit if r.get('direction','ge')=='ge' else value <= limit
            return text(row[r['field']]) == r['good' if good else 'bad']
        bad = sum(not matches(row) for row in rows)
        return not bad, dict(mismatches=bad)
    groups = defaultdict(list)
    for row in rows:
        groups[key(row, by)].append(row)
    targets = {key(row, by):row for row in other}
    if len(targets)!=len(other):
        return False, dict(reason='目标键不唯一，汇总或上限会重复')
    if kind == 'capacity':
        violations = []
        indices = []
        for group_index,(k, items) in enumerate(groups.items(),1):
            if k not in targets:
                continue
            vals = [number(v[f]) for v in items]
            limit = number(targets[k][r['limit']])
            unit = number(targets[k][r['unit']]) if 'unit' in r else Decimal(1)
            if min(vals)<0 or limit<0 or unit<=0:
                raise ValueError('用量及上限不能为负，换算单位必须为正')
            used = sum(vals)
            if used*unit > limit:
                indices.append(group_index)
                violations.append(used-(limit//unit if 'unit' in r else limit))
        missing = len(groups.keys()-targets.keys())
        return not violations and not missing, dict(over_groups=len(violations), missing_limits=missing,
                                                     excess=str(sum(violations)),group_positions=indices[:20])
    result = r.get('result',f)
    calculated = []
    for k, items in groups.items():
        if kind=='ratio':
            den = sum(number(row[r['denominator']]) for row in items)
            if not den:
                raise ValueError('分母汇总为零')
            value = sum(number(row[f]) for row in items)/den
            value = ((1-value if r.get('complement') else value)*number(r.get('scale',1))).quantize(
                Decimal(1).scaleb(-r.get('places',2)), rounding=ROUND_HALF_UP)
        else:
            fn = r.get('function','sum')
            vals = [row[f] for row in items]
            value = len(vals) if fn=='count' else {'sum':sum,'min':min,'max':max}[fn](map(number,vals))
        entry = dict(zip(by,k))
        entry[result] = value
        calculated.append(entry)
    order = r.get('order')
    if order:
        calculated = ordered(calculated, order)[:r.get('top')]
    wanted = [key(row,by) for row in calculated]
    missing = len(set(wanted)-targets.keys())
    extra = len(targets.keys()-set(wanted))
    bad = [i for i,(k,row) in enumerate(zip(wanted,calculated),1) if k in targets and
           abs(number(targets[k][result])-row[result])>number(r.get('tolerance',0))]
    wrong = bool(order) and wanted!=list(targets)
    return not (missing or extra or bad or wrong), dict(missing=missing, extra=extra, mismatches=len(bad),
                                                          positions=bad[:20], order_mismatch=wrong)


def evaluate(model, rules, reference=None, previous=None):
    validate(rules, reference)
    refs = {ds:[dict(zip(t['columns'],map(text,row))) for row in t['rows']] for ds,t in (reference or {}).items()}
    checks = []
    with localcontext() as ctx:
        ctx.prec = 320
        for i,r in enumerate(rules):
            try:
                match, counts = _test(model, r, refs, previous)
            except (KeyError, ValueError, ArithmeticError):
                match, counts = False, dict(reason='字段、键、数值、分母或单位无效')
            checks.append(dict(index=i,kind=r['kind'],dataset=r['dataset'],
                               status='passed' if match else 'unknown' if match is None else 'failed',**counts))
    return checks


def compare(model, previous):
    old = previous.snapshots
    changed = sorted(k for k,v in model.snapshots.items() if k in old and v!=old[k])
    def titles(m):
        return {w['name']:_value(w['props']) for w in m.g.widgets.values() if w['type']=='d-text-title'}
    before = titles(previous)
    stale = [k for k,v in titles(model).items() if isinstance(v,str) and before.get(k)==v and any(c.isdigit() for c in v)]
    return dict(changed=changed,removed=sorted(old.keys()-model.snapshots.keys()),
                added=sorted(model.snapshots.keys()-old.keys()),
                unchanged=sorted(k for k,v in model.snapshots.items() if old.get(k)==v),
                review_numeric_titles=stale if changed else [],
                unchanged_defaults=[l['param'] for l in model.links if l['source_dataset'] in changed and
                                    any(o['param']==l['param'] and o['default']==l['default'] for o in previous.links)])


def fr_check_fvs_consistency(viewlet:str, rules:list[dict], reference:dict|None=None,
                             previous_viewlet:str|None=None) -> dict:
    """跨数据集对账。rules 每项含 kind,dataset。keys 用 by 列名数组，可加 target 检缺漏多余。
    aggregate 用 value,target，可加 by,result,function(sum/count/min/max),tolerance,order,top。
    capacity 用 by,value,target,limit，可加 unit 换算列。ratio 用 value,denominator,target,result，可加 by,scale,places,complement。
    order 用 order=[{field,sort}]，sort 为 number_desc/number_asc/asc/desc，可加 by。default 用 parameter,field,order。
    status 用 value,threshold,field,good,bad 及 direction=ge/le。changed 用 previous_viewlet，可指定 columns。
    target 用内置表名或 @表名 指向 reference={表名:{columns,rows}}。不执行 SQL，不签发独立验收分。"""
    _,path,board,meta = fvs_io.read(viewlet)
    model = Analysis(board)
    previous = None
    revision = {}
    if previous_viewlet:
        _,old,b,m = fvs_io.read(previous_viewlet)
        previous = Analysis(b)
        revision = dict(compare(model,previous), previous_sha256=m['source_sha256'])
    try:
        checks = evaluate(model,rules,reference,previous)
    except ValueError as exc:
        raise InputIssue(str(exc)) from None
    if sha256(path.read_bytes()).hexdigest()!=meta['source_sha256'] or (
            previous and sha256(old.read_bytes()).hexdigest()!=m['source_sha256']):
        raise InputIssue('P002 检查期间文件变化')
    failed = any(c['status']=='failed' for c in checks)
    unknown = any(c['status']=='unknown' for c in checks)
    return dict(**meta,checks=checks,revision=revision,passed=not failed and not unknown,
                status='blocked' if failed else 'partial' if unknown else 'passed',independent=False,
                scope='仅检查所列规则。未验证渲染和未声明的业务要求。')
