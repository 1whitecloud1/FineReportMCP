"""Compare materialized query/report rows. No connection, runtime SQL or credential access."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal,InvalidOperation
from hashlib import sha256
import json
import math

from .cell_io import named,keys


def _columns(columns,required=False):
    if not isinstance(columns,list) or len(columns)>128 or len(set(columns))!=len(columns) or (required and not columns):
        raise ValueError("列名必须唯一，主键不能为空")
    return [named(k) for k in columns]


def rows(value):
    if isinstance(value,dict):
        keys(value,{"rows","columns","source"},"结果集")
        if value.get("source","result") not in ("sql","template","result","embedded"):
            raise ValueError("只接收已取得的结果集")
        columns=_columns(value["columns"],True)
        data=value["rows"]
        if not isinstance(data,list) or len(data)>10000 or any(not isinstance(r,list) or len(r)!=len(columns) for r in data):
            raise ValueError("数据与列头不一致")
        value=[dict(zip(columns,r)) for r in data]
    if not isinstance(value,list) or len(value)>10000:
        raise ValueError("每组最多 10000 行")
    total=0
    for row in value:
        if not isinstance(row,dict) or len(row)>128:
            raise ValueError("结果行需为不超过 128 列的对象")
        for k,v in row.items():
            named(k)
            if v is not None and (type(v) not in (str,int,float,bool) or
                                  isinstance(v,float) and not math.isfinite(v)):
                raise ValueError("只接受有限值")
            total+=len(str(v))+len(k)
        if total>16_000_000:
            raise ValueError("结果集过大")
    return value


def _index(data,pk):
    result={}
    for row in data:
        if any(k not in row or row[k] is None or row[k]=="" for k in pk):
            raise ValueError("主键缺失或为空")
        key=json.dumps([row[k] for k in pk],ensure_ascii=False,allow_nan=False)
        if key in result:
            raise ValueError("主键重复，不能一对一对齐")
        result[key]=row
    return result


def _decimal(value):
    if value is None:
        return Decimal(0)
    try:
        d=Decimal(str(value))
        if not d.is_finite() or abs(d.adjusted())>100 or len(d.as_tuple().digits)>50:
            raise ValueError
        return d
    except (InvalidOperation,ValueError):
        raise ValueError("求和列含非数值或超出精度上限") from None


def _display(value):
    return format(value.normalize(),"f") if value else "0"


def _total(data,group,sums):
    result=defaultdict(lambda:{k:Decimal(0) for k in sums})
    for row in data:
        if any(k not in row for k in group+sums):
            raise ValueError("分组或求和列不存在")
        which=json.dumps([row[k] for k in group],ensure_ascii=False)
        dest=result[which]
        for field in sums:
            dest[field]+=_decimal(row[field])
    return result


def _compare_totals(lhs,rhs,sums):
    return {k:dict(left=_display(lhs.get(k,Decimal(0))),right=_display(rhs.get(k,Decimal(0))),
                   equal=lhs.get(k,0)==rhs.get(k,0)) for k in sums}


def compare(left,right,pk,totals=None,group_by=None,columns=None):
    from decimal import localcontext
    a,b=rows(left),rows(right)
    pk=_columns(pk,True)
    sums=_columns([] if totals is None else totals)
    group=_columns([] if group_by is None else group_by)
    ix,iy=_index(a,pk),_index(b,pk)
    ax=set(left["columns"]) if isinstance(left,dict) else {key for item in a for key in item}
    bx=set(right["columns"]) if isinstance(right,dict) else {key for item in b for key in item}
    for data,declared in ((left,ax),(right,bx)):
        if isinstance(data,dict) and not set(pk+group+sums+(columns or []))<=declared:
            raise ValueError("结果集缺少主键、比较、分组或数值字段")
    fields=sorted(ax|bx) if columns is None else _columns(columns,True)
    if columns and any(f not in row for row in a+b for f in fields):
        raise ValueError("指定对照列不存在")
    if columns:
        fields=sorted(set(fields+group+sums))
    changes=[]
    for k in sorted(ix.keys() & iy.keys()):
        x,y=ix[k],iy[k]
        keys_changed=[f for f in fields if (f in x)!=(f in y) or x.get(f)!=y.get(f) or
                      isinstance(x.get(f),bool)!=isinstance(y.get(f),bool)]
        if keys_changed:
            changes.append(dict(key_sha256=sha256(k.encode()).hexdigest(),columns=keys_changed))
    with localcontext() as ctx:
        ctx.prec=280
        overall=_compare_totals(_total(a,[],sums)["[]"],_total(b,[],sums)["[]"],sums)
        ga,gb=_total(a,group,sums),_total(b,group,sums)
        groups=[]
        if group:
            def counts(data):
                return Counter(json.dumps([r[k] for k in group],ensure_ascii=False) for r in data)
            ca,cb=counts(a),counts(b)
            for k in sorted(ga.keys()|gb.keys()):
                groups.append(dict(group_sha256=sha256(k.encode()).hexdigest(),left_present=k in ga,right_present=k in gb,
                                   left_rows=ca[k],right_rows=cb[k],totals=_compare_totals(ga.get(k,{}),gb.get(k,{}),sums)))
    equal=not changes and ix.keys()==iy.keys() and (columns is not None or ax==bx) and ga==gb
    return dict(ok=True,status="passed" if equal else "different",equal=equal,
                left_rows=len(a),right_rows=len(b),left_only=len(ix.keys()-iy.keys()),right_only=len(iy.keys()-ix.keys()),
                left_only_columns=sorted(ax-bx),right_only_columns=sorted(bx-ax),different=len(changes),
                differences=changes[:200],totals=overall,groups=groups[:200],group_count=len(groups),
                truncated=len(changes)>200 or len(groups)>200,source="provided_results")


def filters(baseline,field,pk,cases):
    source=rows(baseline)
    named(field)
    _index(source,_columns(pk,True))
    if any(field not in row for row in source) or not isinstance(cases,list) or not 1<=len(cases)<=32:
        raise ValueError("需要有效列与 1 至 32 组筛选结果")
    results=[]
    for case in cases:
        keys(case,{"kind","value","rows"},"筛选矩阵")
        kind=case["kind"]
        if kind=="all":
            expected=source
        elif kind=="null":
            expected=[r for r in source if r[field] is None]
        elif kind in ("single","nonexistent"):
            if "value" not in case or case["value"] is None:
                raise ValueError("单值及不存在值应显式提供 value")
            expected=[r for r in source if r[field]==case["value"]]
            if bool(expected)!=(kind=="single"):
                raise ValueError("筛选值与声明的场景不符")
        else:
            raise ValueError("未知筛选场景")
        observed=case["rows"]
        result=compare(expected,observed,pk)
        results.append(dict(kind=kind,ok=result["equal"],expected=result["left_rows"],actual=result["right_rows"],
                            missing=result["left_only"],extra=result["right_only"],different=result["different"]))
    ok=all(r["ok"] for r in results)
    return dict(ok=ok,status="passed" if ok else "different",cases=results,source="provided_results",
                preview="not_verified",sql_executed=False)