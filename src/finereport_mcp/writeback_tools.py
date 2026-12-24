"""Configuration-only writeback tools. SQL, scripts and real submission are not tool inputs."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from lxml import etree as XML

from .cell_io import keys, named
from .cpt_changes import Conflict, Replacement, save, source
from .storage import unique
from .writeback_checks import review
from .writeback_edit import patch_sheet
from .writeback_model import inspect, label, visitors


def fr_inspect_writeback(viewlet: str, sheet: str | None=None) -> dict:
    """读取每个工作表的填报连接、提交顺序、键、字段与控件映射、校验器、按钮和提交事件。不会连接数据库。"""
    _,_,_,root,meta=source(viewlet)
    result=inspect(root,sheet)
    partial=any(s['unknown_nodes'] or any(t['kind']!='builtin' or t['mode']=='unknown'
                for t in s['submitters']) for s in result['sheets'])
    return dict(ok=True,status='partial' if partial else 'passed',**meta,**result,submit_executed=False)


def fr_validate_writeback(viewlet: str, catalog: list[dict[str,Any]] | None=None,
                          relations: list[dict[str,Any]] | None=None) -> dict:
    """静态核对每张表的字段、键、参数、按钮、主明细及 writeback 门禁。catalog 为空时数据库字段未核实。关注 W101–W104 数据范围和主从键提示。W107 表示没有可核实的填报提交器。同表关联传 relations，明细外键与主键引用同一 cell。"""
    _,_,_,root,meta=source(viewlet)
    try:
        report=review(root,catalog,relations)
        if not any(s["submitters"] for s in inspect(root)["sheets"]):
            message = "W107 当前模板没有填报提交器。页面控件不能代替字段映射，请用 fr_set_writeback 配置后复验"
            if catalog or relations:
                report["issues"].append(message)
                report.update(passed=False,status="blocked",code="W001")
            else:
                report["warnings"].append(message)
                if report["passed"]:
                    report.update(passed=False,status="not_verified" if report["status"]=="passed" else "partial")
        from .writeback_audit import risks
        report['mapping_passed']=report['passed']
        report['business_risks']=risks(root)
        for item in report['business_risks']:
            fatal=item['level']=='FAIL'
            report['issues' if fatal else 'warnings'].append(
                "{code} {location} {reason}。{fix}".format(**item))
            if fatal:
                report.update(passed=False,status='blocked',code='W001')
            elif report["status"]=="passed":
                report["status"]="partial"
        return dict(ok=report['passed'],**meta,**report)
    except (ValueError,TypeError) as exc:
        return dict(ok=False,passed=False,status='blocked',code='W001',error=str(exc),**meta,submit_executed=False)


def _no_execution(value):
    if isinstance(value,dict):
        if any(k in value for k in ('execute','submit','run_sql','commit','apply_to_db')):
            raise Conflict('W002','此工具仅生成配置，不允许执行任何提交')
        for element in value.values():
            _no_execution(element)
    elif isinstance(value,list):
        for element in value:
            _no_execution(element)


def _save(viewlet,sheets,catalog,relations,output_viewlet,dry_run,expected_source_sha256,*,batch=False):
    def prepare(root,cfg,src,dst,warnings):
        _no_execution(sheets)
        if catalog is None:
            raise ValueError('配置变更需要明确的离线表声明')
        if not isinstance(sheets,list) or not 1<=len(sheets)<=128:
            raise ValueError('请提供 1 到 128 张待配置的工作表')
        replacements=[]
        overrides={}
        reports=root.findall('Report')
        for spec in sheets:
            if batch:
                keys(spec,{'sheet','submitters','order','validators'},'工作表')
            sheet=named(spec.get('sheet'))
            index=unique([i for i,r in enumerate(reports) if r.get('name')==sheet],'工作表 '+sheet)
            if index in overrides:
                raise ValueError('一个批次中每张工作表只能出现一次')
            report=reports[index]
            attrs=report.findall('ReportWriteAttr')
            old=unique(attrs,'ReportWriteAttr') if attrs else None
            new=deepcopy(old) if old is not None else XML.Element('ReportWriteAttr')
            patch_sheet(new,report,spec)
            overrides[index]=new
            change=dict(sheet=sheet,fields=sorted(set(spec)-{'sheet','target'}),
                        order_before=[label(n) for n in visitors(old)] if old is not None else [],
                        order_after=[label(n) for n in visitors(new)])
            if 'target' in spec:
                change['submitter']=spec['target']
            replacements.append(Replacement(report,old,new,change))
        result=review(root,catalog,relations,overrides)
        warnings.extend(result['warnings'])
        if not result['passed']:
            raise Conflict('W001','填报配置存在冲突；整批取消另存',writeback=result)
        return replacements,dict(writeback=result,submit_executed=False,database='not_verified')
    return save(viewlet,output_viewlet,dry_run,expected_source_sha256,'W001',prepare)


def fr_set_writeback(viewlet: str, sheets: list[dict[str,Any]], catalog: list[dict[str,Any]],
                     relations: list[dict[str,Any]] | None=None, output_viewlet: str | None=None,
                     dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """合并配置，不提交。sheets=[{sheet,submitters:[{name,connection,table,mode,keys,fields:[{column,cell}]}],
    order?,validators?}]；catalog=[{connection,table,columns,primary_key?,unique_keys?}]。同一工作表的主从键使用相同 cell 或参数，新增先主后明细，跨表才用 master_cell。relations 每项含 master、detail，均传 sheet、submitter、column。复合主键逐列声明。
    mode 为 insert/update/delete/intelligent。仅改目标 ReportWriteAttr；任一处校验失败则整批无输出。"""
    return _save(viewlet,sheets,catalog,relations,output_viewlet,dry_run,expected_source_sha256,batch=True)


def fr_manage_writeback_fields(viewlet: str, sheet: str, submitter: str, changes: list[dict[str,Any]],
                       catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                       dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """逐字段 add/update/remove：{action,column,cell?|cells?|parameter?|master_cell?,template_field?,skip_unmodified?}。"""
    op=dict(sheet=sheet,target=submitter,fields=changes)
    return _save(viewlet,[op],catalog,None,output_viewlet,dry_run,expected_source_sha256)


def fr_set_writeback_keys(viewlet: str, sheet: str, submitter: str, keys: list[str],
                       catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                       dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """设置内置 SQL 的匹配键。必须为 catalog 声明的完整主键或唯一键，不修改数据库约束。"""
    op=dict(sheet=sheet,target=submitter,keys=keys)
    return _save(viewlet,[op],catalog,None,output_viewlet,dry_run,expected_source_sha256)


def fr_set_writeback_type(viewlet: str, sheet: str, submitter: str, mode: str,
                       catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                       dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """只改指定提交器类型：insert、update、delete、intelligent；不执行提交。"""
    op=dict(sheet=sheet,target=submitter,mode=mode)
    return _save(viewlet,[op],catalog,None,output_viewlet,dry_run,expected_source_sha256)


def fr_set_report_validation(viewlet: str, sheet: str, rules: list[dict[str,Any]],
                       catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                       dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """配置原生校验 {name,cell,operator,message}。比较可传 value 或 other 格。required_if/empty_if 传 when={cell,op,value}，date_range 传 start 格、end 格或 today。normalized、not_empty、allowed 加 values、block_if 加 op 和 value、belongs_to 传 dataset、field、parent 格和 parent_field，group_sum/unique/sum_limit 见 fr_set_group_validation。按名移除用 action=remove。"""
    op=dict(sheet=sheet,validators=rules)
    return _save(viewlet,[op],catalog,None,output_viewlet,dry_run,expected_source_sha256)


def fr_manage_submit_events(viewlet: str, sheet: str, submitter: str, event: dict[str,Any],
                       catalog: list[dict[str,Any]], output_viewlet: str | None=None,
                       dry_run: bool=False, expected_source_sha256: str | None=None) -> dict:
    """提交后事件仅支持结构化 DMLConfigJob：{action:add,name,job}、{action:remove,name}、{action:reorder,order}。"""
    op=dict(sheet=sheet,target=submitter,event=event)
    return _save(viewlet,[op],catalog,None,output_viewlet,dry_run,expected_source_sha256)


TOOLS=(fr_inspect_writeback,fr_set_writeback,fr_manage_writeback_fields,fr_set_writeback_keys,
       fr_set_writeback_type,fr_set_report_validation,fr_manage_submit_events,fr_validate_writeback)
