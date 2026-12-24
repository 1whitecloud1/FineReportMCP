"""Separate isolated SQL rehearsal from external read-only verification."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from decimal import Decimal
import os
import sqlite3
from typing import Any

from .cell_io import keys
from .config import default_env_path, _parse_env_file
from .cpt_changes import source
from .form_audit import value_error
from .form_expression import numeric
from .form_rules import sheet_of, replay
from .writeback_checks import review
from .writeback_model import inspect_sheet


def _columns(job):
    return {f['column']:f.get('cell') for f in job['fields']}


def _sample(job,values,schema):
    fields=_columns(job)
    if not all(c in values for c in fields.values()):
        raise ValueError('用例缺少映射格 '+','.join(c for c in fields.values() if c not in values))
    sample={col:values[c] for col,c in fields.items()}
    for col,value in sample.items():
        error=value_error(value,schema.get('constraints',{}).get(col,{}))
        if error or (col in job['keys'] and value in (None,'')):
            raise Rejected(col+' '+(error or '键为空'))
    return sample


class Rejected(ValueError):
    """An anticipated business rejection, distinct from invalid test data."""


def _key(job,row):
    return tuple(row[k] for k in job['keys'])


def _quota(db,job,quota):
    if quota is None:
        return
    keys(quota,{'group','quantity','limits','other'},'quota')
    group,amount=quota.get('group'),quota.get('quantity')
    if not {group,amount}<=_columns(job).keys() or not isinstance(quota.get('limits'),dict):
        raise ValueError("quota.group 和 quantity 传明细列名，limits 按组传上限")
    totals={}
    for key,qty in db.execute(f'SELECT "{group}","{amount}" FROM detail'):
        key=str(key)
        if key not in quota['limits']:
            raise ValueError('没有声明该组限额')
        if numeric(qty)<0:
            raise Rejected('数量为负')
        totals[key]=totals.get(key,Decimal(0))+numeric(qty)
    for k,total in totals.items():
        if total+numeric(quota.get('other',{}).get(k,0))>numeric(quota['limits'][k]):
            raise Rejected('分组累计超限')


def _save(db,table,job,row,action):
    # Columns and keys have already passed the closed catalog and identifier checks.
    if job['mode'] not in ('intelligent',action):
        raise ValueError('操作与提交器类型不一致')
    if action=='insert':
        cols=','.join(f'"{c}"' for c in row)
        qs=','.join('?' for _ in row)
        db.execute(f'INSERT INTO {table} ({cols}) VALUES ({qs})',tuple(row.values()))
        return
    where=' AND '.join(f'"{c}"=?' for c in job['keys'])
    if action=='delete':
        cur=db.execute(f'DELETE FROM {table} WHERE {where}',_key(job,row))
    else:
        mutable=[c for c in row if c not in job['keys']]
        if not mutable:
            raise ValueError('没有可更新字段')
        update=','.join(f'"{c}"=?' for c in mutable)
        cur=db.execute(f'UPDATE {table} SET {update} WHERE {where}',
                       tuple(row[c] for c in mutable)+_key(job,row))
    if cur.rowcount!=1:
        raise Rejected('旧记录不存在或键不唯一')


def _snapshot(db):
    return {t:db.execute(f'SELECT * FROM {t} ORDER BY rowid').fetchall() for t in ('head','detail')}


def _transaction(db,report,jobs,schemas,case,quota,links):
    keys(case,{'name','action','values','rows','expect','failed_rule','today','normalize','blank_fields','params','datasets'},'事务')
    expected=case.get('expect')
    action=case.get('action')
    if expected not in ('allow','reject') or action not in ('new','edit'):
        raise ValueError('需要 action new/edit 和 expect allow/reject')
    head,detail=jobs
    values=case.get('values')
    rows=case.get('rows')
    if not isinstance(values,dict) or not isinstance(rows,list) or not 1<=len(rows)<=500:
        raise ValueError("需要表头 values 和 1–500 条 rows")
    native_filter=detail.get('nonblank_fields',[])
    blank=case.get('blank_fields',[])
    normalize=case.get('normalize',[])
    available=set(_columns(detail).values())-set(_columns(head).values())
    if not set(blank+normalize)<=available:
        raise ValueError('blank_fields 和 normalize 只能指定明细格')
    before=_snapshot(db)
    tag=dict(name=case.get('name'),expected=expected,skipped=0,normalized=0)
    db.execute('BEGIN IMMEDIATE')
    try:
        parent=_sample(head,values,schemas[0])
        _save(db,'head',head,parent,'insert' if action=='new' else 'update')
        current=[]
        touched=set()
        for item in rows:
            keys(item,{'op','values'},'明细行')
            op=item.get('op')
            row=dict(item['values'])
            if op not in ('insert','update','delete') or (action=='new' and op!='insert'):
                raise ValueError('明细 op 为 insert/update/delete，新单只允许 insert')
            if set(values)&row.keys():
                raise ValueError('不允许明细覆盖表头')
            if native_filter and all(row.get(k) is None or not str(row[k]).strip() for k in native_filter):
                if op=='insert':
                    tag['skipped']+=1
                    continue
                if op=='update':
                    raise Rejected('不能用清空替代删除旧明细')
            if op=='insert' and blank and all(row.get(k) is None or not str(row[k]).strip() for k in blank):
                if any(str(v).strip() for c,v in row.items() if c in available and c not in blank
                       and c not in {_columns(detail)[k] for k in detail['keys']} and v is not None):
                    raise Rejected('半填行不能忽略')
                tag['skipped']+=1
                continue
            if op!='delete':
                if blank and any(row.get(k) is None or not str(row[k]).strip() for k in blank):
                    raise Rejected('明细填写不完整，删除旧行需显式 delete')
                for ref in normalize:
                    if isinstance(row.get(ref),str):
                        fixed=row[ref].strip().upper()
                        tag['normalized']+=int(fixed!=row[ref])
                        row[ref]=fixed
                current.append(row)
                record=_sample(detail,{**values,**row},schemas[1])
            else:
                record={c:{**values,**row}[_columns(detail)[c]] for c in detail['keys']}
            if _key(detail,record) in touched:
                raise Rejected('重复行键')
            touched.add(_key(detail,record))
            _save(db,'detail',detail,record,op)
        if not current:
            raise Rejected('至少保留一行明细')
        # An edit must contain every surviving row, so a partial snapshot cannot bypass totals.
        where=' AND '.join(f'"{b}"=?' for _,b in links)
        count=db.execute('SELECT COUNT(*) FROM detail WHERE '+where,tuple(parent[a] for a,_ in links)).fetchone()[0]
        if count!=len(current):
            raise ValueError('编辑用例需要传入整张单的所有保留行和显式删除行')
        if report.find('ReportWriteAttr/TopVerifier') is not None:
            payload=dict(values=values,rows=current,today=case.get('today'),params=case.get('params',{}),expect='allow')
            trial=replay(report,[payload])['cases'][0]
            if trial['unknown'] or 'datasets' in case:
                from .form_replay import run_cases
                trial=run_cases(report,[payload],case.get('datasets'))['cases'][0]
            if trial['unknown']:
                raise ValueError("存在无法回放的校验，不能用拒绝代替未验证")
            if trial['failures']:
                tag['failed_rules']=[f['rule'] for f in trial['failures']]
                raise Rejected('模板拒绝')
        _quota(db,detail,quota)
        db.commit()
        tag.update(actual='allow',committed=True,rolled_back=False)
    except (Rejected,sqlite3.IntegrityError) as e:
        db.rollback()
        tag.update(actual='reject',committed=False,rolled_back=_snapshot(db)==before,
                   reason='键或唯一约束冲突' if isinstance(e,sqlite3.IntegrityError) else str(e))
    tag.update(matched=tag['actual']==expected and (tag['committed'] or tag['rolled_back'])
               and ('failed_rule' not in case or case['failed_rule'] in tag.get('failed_rules',[])))
    return tag


def fr_test_writeback_transaction(viewlet: str, catalog: list[dict[str,Any]], relations: list[dict[str,Any]],
                                  cases: list[dict[str,Any]], sheet: str | None=None,
                                  quota: dict[str,Any] | None=None) -> dict:
    """按同页两个提交器真实映射，在全新 SQLite 内存库依次测试新增、重复提交、修改、删除、唯一键和失败回滚。cases=[{action:"new",values:{A1:"O1"},rows:[{op:"insert",values:{B2:1,C2:2}}],expect:"allow",blank_fields:["C2"],normalize:[]}]。edit 传全部保留行及删除键。可为每个用例提供 datasets、params、today 推导校验公式与分组占用。quota={group:"SKU",quantity:"QTY",limits:{A:100},other:{A:25}} 用提交后的全库合计检测多单抢占。不会连接业务库或执行 CPT 脚本。"""
    _,_,_,root,meta=source(viewlet)
    base=dict(**meta,submit_executed=False,runtime_verified=False,scope='SQLite 隔离事务。按顺序回查提交结果，不证明平台事务或并发锁')
    try:
        report=sheet_of(root,sheet)
        check=review(root,catalog,relations)
        jobs=inspect_sheet(report,0)['submitters']
        if (not check['passed'] or len(jobs)!=2 or not relations or not 1<=len(cases)<=50
                or any(j['kind']!='builtin' or not all(_columns(j).values()) or j['events']
                       or (j.get('conditional') and not j.get('nonblank_fields')) for j in jobs)):
            raise ValueError('需要通过映射审计的同页主从两个直接格提交器、完整 relations 和 1–50 组用例')
        links=[(r['master']['column'],r['detail']['column']) for r in relations
               if all(r[k]['sheet']==report.get('name') and r[k]['submitter']==jobs[i]['name']
                      for i,k in enumerate(('master','detail')))]
        if {a for a,_ in links}!=set(jobs[0]['keys']) or not {b for _,b in links}<=set(jobs[1]['keys']):
            raise ValueError('要求明细复合键覆盖主表键')
        schemas=[next(t for t in catalog if (t['table'],t['connection'],t.get('schema',''))==
                      (j['table'],j['connection'],j['schema'])) for j in jobs]
        with closing(sqlite3.connect(':memory:')) as db:
            for table,j,s in zip(('head','detail'),jobs,schemas):
                cols=_columns(j)
                # Use affinities to make numeric and textual representations of a key collide.
                ddl=[]
                for c in cols:
                    t=s.get('constraints',{}).get(c,{}).get('type')
                    kind='NUMERIC' if t in ('number','integer') else 'TEXT'
                    ddl.append(f'"{c}" {kind}'+(' NOT NULL' if c in j['keys'] else ''))
                for group in [j['keys'],*s.get('unique_keys',[]),s.get('primary_key',[])]:
                    if group and set(group)<=cols.keys():
                        ddl.append('UNIQUE('+','.join(f'"{c}"' for c in group)+')')
                db.execute('CREATE TABLE '+table+' ('+','.join(ddl)+')')
            results=[_transaction(db,report,jobs,schemas,case,quota,links) for case in cases]
            counts={k:len(v) for k,v in _snapshot(db).items()}
        return dict(**base,passed=all(r['matched'] for r in results),cases=results,counts=counts)
    except (TypeError,ValueError,KeyError,AttributeError,ArithmeticError,sqlite3.Error,OverflowError) as e:
        return dict(**base,passed=False,status='blocked',error=str(e)[:300])


def _readback(cfg,manifest,requests):
    from sqlalchemy import create_engine,select,table,column,and_
    configured=os.getenv('FR_WRITEBACK_LAB_CONNECTION') or _parse_env_file(default_env_path()).get('FR_WRITEBACK_LAB_CONNECTION')
    if not configured or not cfg.readonly_dsn:
        return dict(status='not_configured',hint='设置 FR_WRITEBACK_LAB_CONNECTION 和隔离库的 FR_READONLY_DSN')
    from .writeback_checks import identifier
    if not 1<=len(requests)<=16:
        raise ValueError("最多 16 个回查对象")
    engine=create_engine(cfg.readonly_dsn)
    results=[]
    try:
        with engine.connect() as conn:
            for req in requests:
                keys(req,{'submitter','where','expected'},'回查')
                jobs=[s for s in manifest if s['name']==req.get('submitter') and s.get('connection')==configured]
                if len(jobs)!=1 or jobs[0]['kind']!='builtin':
                    raise ValueError("目标必须是本工作表已声明的隔离连接和提交器")
                j=jobs[0]
                names=[identifier(n) for n in _columns(j)]
                t=table(identifier(j['table']),*[column(n) for n in names],
                        schema=identifier(j['schema']) if j['schema'] else None)
                where,expected=req['where'],req['expected']
                if (not isinstance(where,dict) or not where or not set(where)<=set(j['keys'])
                        or any(v is None or v=='' for v in where.values())
                        or not isinstance(expected,list) or len(expected)>100):
                    raise ValueError('where 需要单据键，expected 为最多100行的数组')
                cols=sorted(expected[0]) if expected else sorted(where)
                if (not cols or not set(cols)<=set(names) or any(set(r)!=set(cols) for r in expected)
                        or expected and not set(j['keys'])<=set(cols)|set(where)):
                    raise ValueError("回查需覆盖完整主键且每行字段一致")
                stmt=select(*(t.c[k] for k in cols)).where(and_(*(t.c[k]==v for k,v in where.items()))).limit(101)
                rows=conn.execute(stmt).fetchmany(101)
                def canon(row):
                    return tuple(None if v is None else str(v) for v in row)
                match=Counter(map(canon,rows))==Counter(canon(r[c] for c in cols) for r in expected)
                results.append(dict(submitter=j['name'],matched=match,expected_rows=len(expected),actual_rows=len(rows)))
            conn.rollback()
    finally:
        engine.dispose()
    return dict(status='matched' if all(r['matched'] for r in results) else 'mismatch',checks=results)


def fr_verify_writeback_runtime(viewlet: str, expected_source_sha256: str, sheet: str | None=None,
                                params: dict[str,Any] | None=None, preview: bool=True,
                                readback: list[dict[str,Any]] | None=None) -> dict:
    """用 Playwright 打开实际 op=write 填报页，检查渲染和脚本错误，按键自动回查隔离库已保存的数据。readback=[{submitter:"header",where:{ID:"T1"},expected:[{STATE:"D"}]}]。仅使用本机配置的 FR_WRITEBACK_LAB_CONNECTION 与 FR_READONLY_DSN。可单独回查，禁止代填、代提交和自报运行分。"""
    from .preview_client import preview_screenshot
    cfg,_,_,root,meta=source(viewlet)
    result=dict(**meta,accepted=False,submit_executed=False,runtime_score=None,
                preview='not_requested',database={'status':'not_requested'},passed=False)
    if meta['source_sha256']!=expected_source_sha256.lower():
        return dict(**result,code='P002',error='模板版本已变更')
    report=sheet_of(root,sheet)
    if preview:
        try:
            shot=preview_screenshot(viewlet,params=params,settings=cfg,writeback=True)
            if shot.get('ok') and shot.get('source_sha256')==meta['source_sha256']:
                result.update(preview='rendered',capture=shot['screenshot_path'])
            else:
                result.update(preview='not_verified',requires_login=shot.get('requires_login',False))
        except Exception:
            result.update(preview='not_verified',hint='核实填报服务、鉴权、Chromium 和模板数据连接')
    if readback:
        try:
            result['database']=_readback(cfg,inspect_sheet(report,0)['submitters'],readback)
        except Exception:
            result['database']=dict(status='not_verified',hint='核实隔离库、表字段、完整键和 expected 行结构')
    if source(viewlet)[-1]!=meta:
        return dict(**result,code='P002',error='检查期间模板变化，证据作废')
    result.update(passed=bool(preview or readback) and (not preview or result['preview']=='rendered')
                  and (not readback or result['database']['status']=='matched'),
                  scope='仅确认请求的渲染和只读回查，不能证明由本模板提交、回滚或并发正确')
    return result
