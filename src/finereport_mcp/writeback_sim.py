"""Deterministic master/detail reference model. No SQL, template code or platform calls."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Any

from .cell_io import named, keys
from .cpt_changes import source
from .writeback_model import inspect
from .writeback_audit import risks


def _integer(value,low=0):
    if type(value) is not int or not low<=value<=999999999:
        raise ValueError(f"数量或行键应为 {low}–999999999 的整数")
    return value


def _index(items):
    if not isinstance(items,list) or len(items)>1000:
        raise ValueError("最多 1000 行")
    result={}
    for row in items:
        rid=_integer(row.get("id"),1)
        if rid in result:
            raise ValueError("重复持久行号")
        result[rid]=row.copy()
    return result


def _case(snapshot,case):
    keys(case,{"name","action","id","operations","expect","history_available"},"case")
    action=case.get('action')
    if action not in ('new','edit'):
        raise ValueError('action 仅支持 new 或 edit')
    doc=named(case.get('id'),'单号')
    existing=snapshot.get('documents',{})
    if not isinstance(existing,dict):
        raise ValueError('documents 需要单号到单据的映射')
    if action=='new' and doc in existing:
        raise ValueError("单号已占用，不能转为更新")
    if action=='edit' and doc not in existing:
        raise ValueError("编辑单不存在")
    prior=existing.get(doc,{'status':'D','rows':[]})
    if prior.get("status")!='D':
        raise ValueError("单据已锁定")
    originals=_index(prior.get("rows",[]))
    current={k:v.copy() for k,v in originals.items()}
    high=max([_integer(prior.get('max_id',0)),*current])
    ops=case.get("operations",[])
    if not isinstance(ops,list) or len(ops)>1000:
        raise ValueError("最多 1000 次操作")
    for op in ops:
        keys(op,{'op','id','values','after'},"行操作")
        kind=op.get('op')
        if kind=='add':
            if 'id' in op:
                raise ValueError("新增行号自动分配")
            high=_integer(high+1,1)
            rid=high
            current[rid]=dict(id=rid)
            if 'after' in op:
                after=_integer(op['after'],1)
                if after not in current or after==rid:
                    raise ValueError("插入位置无效")
                order=list(current)[:-1]
                order.insert(order.index(after)+1,rid)
                current={k:current[k] for k in order}
        elif kind in ('update','delete'):
            rid=_integer(op.get('id'),1)
            if rid not in current or 'after' in op:
                raise ValueError("找不到持久行号或操作位置无效")
            if kind=='delete':
                if 'values' in op:
                    raise ValueError('删除不接受 values')
                del current[rid]
                continue
        else:
            raise ValueError("行操作只支持 add/update/delete")
        values=op.get('values',{})
        keys(values,{'line','lot','qty','reject','reason'},'values',empty=True)
        if 'line' in values and values['line']!=current[rid].get('line'):
            current[rid]=dict(id=rid)
        current[rid].update(values)
    if case.get("history_available",True) is not True:
        raise ValueError("历史占用不可用，停止保存")
    lines=snapshot['lines']
    if not isinstance(lines,dict) or not lines:
        raise ValueError("lines 缺失")
    used={}; seen=set(); out=[]
    total=bad=0
    money=Decimal(0)
    for rid,row in current.items():
        if rid not in originals and all(not str(row.get(k) if row.get(k) is not None else "").strip()
                                        for k in ('line','lot','qty','reject','reason')):
            continue
        tag=f"行键 {rid} "
        line=named(row.get('line'),tag+"采购行")
        if line not in lines:
            raise ValueError(tag+"采购行不属于本单")
        lot=row.get('lot')
        if not isinstance(lot,str) or not 1<=len(lot.strip())<=20:
            raise ValueError(tag+"批次号为空或超长")
        lot=lot.strip().upper()
        if (line,lot) in seen:
            raise ValueError(tag+"同一采购行批次重复")
        seen.add((line,lot))
        try:
            qty=_integer(row.get('qty'),1)
            reject=_integer(row.get('reject'))
        except ValueError as exc:
            raise ValueError(tag+str(exc)) from None
        reason=row.get('reason') or ''
        if reject>qty or (reject and (not isinstance(reason,str) or not 1<=len(reason.strip())<=60)):
            raise ValueError(tag+"拒收超量或原因无效")
        info=lines[line]
        price=Decimal(str(info['price']))
        if not price.is_finite() or not 0<=price<=Decimal("999999999.999") or price.as_tuple().exponent < -3:
            raise ValueError(tag+"单价无效")
        used[line]=used.get(line,0)+qty
        net=qty-reject
        amount=(net*price).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
        total+=qty
        bad+=reject
        money+=amount
        out.append(dict(id=rid,sequence=len(out)+1,lot=lot,line=line,qty=qty,reject=reject,
                        reason=reason.strip() if reject else "",amount=str(amount),red=100*net<95*qty))
    if not out:
        raise ValueError("至少保留一条有效明细")
    for line,qty in used.items():
        limit=_integer(lines[line]["ordered"])
        taken=_integer(lines[line]["other"])
        for key,other in existing.items():
            if key!=doc:
                for row in other["rows"]:
                    if row['line']==line:
                        taken+=_integer(row['qty'],1)
        if qty+taken>limit:
            raise ValueError(f"{line} 超收 {qty+taken-limit} 件")
    return dict(allowed=True,rows=out,deleted=sorted(originals.keys()-current.keys()),
                added=[r['id'] for r in out if r['id'] not in originals],
                totals=dict(qty=total,reject=bad,accepted=total-bad,amount=str(money),
                            rate=str((Decimal(100)*(total-bad)/total).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))+"%"))


def fr_simulate_writeback(viewlet: str, snapshot: dict[str,Any], cases: list[dict[str,Any]]) -> dict:
    """主从收货类离线规则试算。snapshot={lines:{L11:{ordered:100,price:"12.345",other:40}},documents:{Q1:{status:"D",rows:[{id:10,line:"L11",lot:"A",qty:5,reject:0}]}}}。other 仅含未列入 documents 的占用。每个用例独立重置，cases=[{name,action:"new"或"edit",id:"Q1",expect:"allow"或"reject",operations:[{op:"update",id:10,values:{qty:61}}]}]。add 自动分配且可传 after，delete 按 id。可传 history_available=false。只试算规则并检查模板风险，不执行模板脚本或 SQL。"""
    _,_,_,root,meta=source(viewlet)
    keys(snapshot,{"lines","documents"},"snapshot")
    if not 1<=len(cases)<=100:
        raise ValueError("需要 1–100 组用例")
    findings=risks(root)
    from .writeback_checks import review
    model=review(root,None,None)
    mapped=False
    for sheet in inspect(root)["sheets"]:
        entries=sheet['submitters']
        for i,head in enumerate(entries):
            source_keys={f['column']:f.get('cell') for f in head['fields'] if f['key']}
            if not source_keys or not all(source_keys.values()):
                continue
            for detail in entries[i+1:]:
                child={f["column"]:f.get("cell") for f in detail["fields"] if f["key"]}
                if (head.get('connection')==detail.get('connection') and head.get('table')!=detail.get('table')
                        and source_keys.keys()<child.keys() and all(child.values())
                        and all(child.get(k)==v for k,v in source_keys.items())):
                    mapped=True
    mapped=mapped and model["passed"] and not any(str(w).startswith(("W103","W104")) for w in model["warnings"])
    lines=snapshot.get("lines")
    documents=snapshot.get("documents",{})
    if not isinstance(lines,dict) or not lines or not isinstance(documents,dict):
        raise ValueError("snapshot 需要 lines 和可选的 documents 对象")
    for line in lines.values():
        keys(line,{"other","ordered","price"},"lines")
        _integer(line.get("ordered"))
        _integer(line.get("other"))
        try:
            price=Decimal(str(line["price"]))
            if not price.is_finite() or not 0<=price<=Decimal("999999999.999") or price.as_tuple().exponent < -3:
                raise ValueError("price 无效")
        except (InvalidOperation, KeyError):
            raise ValueError("price 缺失或无效") from None
    for doc in documents.values():
        keys(doc,{"status","max_id","rows"},"documents")
        if doc.get("status") not in ("C","D") or 'rows' not in doc:
            raise ValueError("快照必须指定 status 和 rows")
        _index(doc["rows"])
    results=[]
    for index,case in enumerate(cases):
        keys(case,{"name","action","id","operations","expect","history_available"},"case")
        if (case.get("action") not in ("new","edit") or not case.get("id")
                or not isinstance(case.get('operations',[]),list)
                or type(case.get("history_available",True)) is not bool):
            raise ValueError("用例必须传 action、id，operations 为数组")
        for operation in case.get("operations",[]):
            keys(operation,{"op","values","id","after"},"operation")
            if operation.get("op") not in ("add","update","delete"):
                raise ValueError("op 只支持 add/update/delete")
            keys(operation.get("values",{}),{"line","lot","qty","reject","reason"},"values",empty=True)
        expected=case.get('expect')
        if expected not in ('allow','reject'):
            raise ValueError("用例需声明 expect=allow/reject")
        with localcontext() as ctx:
            ctx.prec=40
            try:
                result=_case(snapshot,case)
            except (KeyError,AttributeError,TypeError,InvalidOperation,OverflowError):
                result=dict(allowed=False,error="快照或操作字段缺失、类型不正确",invalid=True)
            except ValueError as exc:
                result=dict(allowed=False,error=str(exc))
        result.update(name=case.get('name',str(index+1)),matched=not result.get('invalid') and
                      result['allowed']==(expected=='allow'))
        results.append(result)
    ok=all(c['matched'] for c in results)
    return dict(**meta,reference_matched=ok,has_master_detail_keys=mapped,
                passed=False,template_verified=False,accepted=False,
                next_action="仅有参考结果，须用 fr_test_template_rules 回放实际公式，再用 fr_verify_writeback_runtime 回查",
                cases=results,business_risks=findings,status="offline_only",submit_executed=False,
                runtime_verified=False,scope="独立规则试算。未执行原模板事件、SQL、数据库事务或并发测试。")
