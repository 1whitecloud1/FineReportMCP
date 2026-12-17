"""Bounded multi-domain editing in a task-local staging directory. One final checked publication."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from . import chart_tools,column_tools,datasets,param_tools,print_tools
from .cell_io import boolean,keys,named
from .chart_model import resource_conflicts
from .config import Settings,_scoped_settings,resolve_viewlet_path,to_viewlet_relpath
from .fvs import Board
from .fvs_io import audit
from .grid_engine import edit_cpt_grid
from .storage import parse_xml,publish
from .template_diff import diff, snapshot
from .xml_engine import inspect_xml_bytes
from .xml_validation import validate_xml_info

_ALLOWED={fn.__name__:fn for fn in (
    datasets.fr_create_dataset,datasets.fr_update_dataset,datasets.fr_edit_embedded_data,
    column_tools.fr_manage_data_column_batch,
    param_tools.fr_add_param_widget,param_tools.fr_edit_param_widget,param_tools.fr_set_param_dictionary,
    param_tools.fr_set_param_layout,param_tools.fr_set_param_linkage,
    chart_tools.fr_create_chart,chart_tools.fr_edit_chart,chart_tools.fr_set_chart_data,chart_tools.fr_set_chart_style,
    chart_tools.fr_set_chart_axis,chart_tools.fr_set_chart_effect,
    print_tools.fr_set_print_settings,print_tools.fr_set_header_footer,print_tools.fr_set_watermark)}
_CONTROL={"viewlet","source_viewlet","target_viewlet","output_viewlet","expected_source_sha256",
          "dry_run","related_fvs","file_path","settings","cfg"}


@contextmanager
def _staging(cfg):
    with TemporaryDirectory(prefix="fr-changeset-") as base:
        folder=Path(base).resolve()
        if folder.is_relative_to(cfg.reportlets_dir.resolve()):
            raise ValueError("临时目录与模板目录重叠")
        staging=replace(cfg,reportlets_dir=folder,excel_dir=folder,base_url="offline://private",
                        demo_db=None,readonly_dsn="",fr_username="",fr_password="",export_dir=None,export_token="")
        token=_scoped_settings.set(staging)
        try:
            yield staging
        finally:
            _scoped_settings.reset(token)


def _run(cfg,step,src,dst):
    keys(step,{"tool","args"},"操作")
    tool=named(step.get("tool"))
    args=step.get("args")
    if not isinstance(args,dict) or _CONTROL.intersection(args):
        raise ValueError("步骤不得指定读写路径或跳过统一门禁")
    if tool=="fr_edit_cpt_grid":
        keys(args,{"operations","sheet"},"网格操作")
        ops=args["operations"]
        if not isinstance(ops,list) or not 1<=len(ops)<=500 or any(
                not isinstance(o,dict) or _CONTROL.intersection(o) for o in ops):
            raise ValueError("仅允许当前模板内的网格操作")
        result=edit_cpt_grid(src,dst,ops,settings=cfg,sheet=args.get("sheet"))
    else:
        if tool not in _ALLOWED:
            raise ValueError("不支持的步骤")
        if tool=="fr_create_dataset" and args.get("kind") not in ("embedded","sql","tree","relation","union"):
            raise ValueError("批次只支持内置、SQL 配置及本地派生数据集")
        if tool=="fr_update_dataset" and datasets.kind(datasets.Template(src.name).get(args["dataset_name"])) not in (
                "embedded","sql","tree","relation","union"):
            raise ValueError("该类型不允许批量更新")
        result=_ALLOWED[tool](src.name,output_viewlet=dst.name,**args)
    if not result.get("ok") or not dst.is_file():
        raise ValueError(str(result.get("code","V001")))
    return tool


def _record_step(before, after, tool, index, origins):
    # Every step has already passed its own field-level contract. Also keep a cross-domain
    # boundary so, e.g., a print change cannot authorize an unrelated cell or chart edit.
    grid = tool in ("fr_edit_cpt_grid", "fr_manage_data_column_batch")
    chart = tool.startswith("fr_") and "_chart" in tool
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        category, field, _ = key
        if ((category == "cell" and not (grid or chart and field in ("value", "style")))
                or (category == "chart" and not (grid or chart))
                or (category == "dataset" and tool not in ("fr_create_dataset", "fr_update_dataset",
                                                          "fr_edit_embedded_data", "fr_set_param_linkage"))
                or (category == "sheet" and field == "print" and tool not in (
                    "fr_set_print_settings", "fr_set_header_footer"))
                or (category == "template" and field == "watermark" and tool != "fr_set_watermark")
                or (category == "parameter" and not (grid or "_param_" in tool))
                or (category == "event" and not grid)
                or category == "resource"):
            raise ValueError("跨模块步骤意外改变了不属于该操作的字段")
        origins.setdefault(key, []).append(index)


def _paths(viewlet,output_viewlet,expected):
    cfg=Settings.load()
    src=resolve_viewlet_path(named(viewlet),cfg,must_exist=True)
    dst=resolve_viewlet_path(named(output_viewlet),cfg)
    if src.suffix.lower()!=dst.suffix.lower() or dst.exists() or dst.is_symlink():
        raise ValueError("仅允许同类模板另存为全新文件")
    raw=src.read_bytes()
    digest=sha256(raw).hexdigest()
    if expected is not None and expected!=digest:
        raise ValueError("源版本已变化")
    return cfg,src,dst,raw,digest


def _finish(cfg,viewlet,output,src,dst,raw,candidate,dry):
    if (resolve_viewlet_path(viewlet,cfg,must_exist=True)!=src or src.read_bytes()!=raw
            or resolve_viewlet_path(output,cfg)!=dst or dst.exists() or dst.is_symlink()):
        raise ValueError("源版本或目标路径已变化")
    if dry:
        return {}
    publish(dst,candidate)
    return dict(output_viewlet=to_viewlet_relpath(dst,cfg),bytes_written=len(candidate),
                output_sha256=sha256(candidate).hexdigest())


def fr_apply_changeset(viewlet:str,steps:list[dict[str,Any]],output_viewlet:str,dry_run:bool=True,
                       expected_source_sha256:str|None=None,expected_plan_sha256:str|None=None) -> dict:
    """CPT 跨模块原子另存。steps=[{tool,args}] 按序预检，实际写入须 dry_run=false 并回传源和计划两项哈希。"""
    idx=None
    try:
        boolean(dry_run)
        cfg,src,dst,raw,digest=_paths(viewlet,output_viewlet,expected_source_sha256)
        if src.suffix.lower()!=".cpt" or not isinstance(steps,list) or not 1<=len(steps)<=32:
            raise ValueError("仅支持 1 至 32 步 CPT 操作")
        request=json.dumps([digest,viewlet,output_viewlet,steps],ensure_ascii=False,sort_keys=True,allow_nan=False).encode()
        if len(request)>2_000_000:
            raise ValueError("请求过大")
        plan=sha256(request).hexdigest()
        if not dry_run and (expected_source_sha256!=digest or expected_plan_sha256!=plan):
            return dict(ok=False,status="blocked",code="P002",error="请先预检同一源版本、目标和完整步骤")
        completed=[]
        origins={}
        previous=snapshot(raw,".cpt")
        with _staging(cfg) as local:
            current=local.reportlets_dir/"input.cpt"
            with current.open("xb") as stream:
                stream.write(raw)
            for idx,step in enumerate(steps):
                following=local.reportlets_dir/f"step-{idx}.cpt"
                completed.append(_run(local,step,current,following))
                projected=snapshot(following.read_bytes(),".cpt")
                _record_step(previous,projected,completed[-1],idx,origins)
                previous=projected
                current=following
            candidate=current.read_bytes()
        idx=None
        root=parse_xml(candidate)
        if resource_conflicts(root,cfg,src,dst):
            raise ValueError("存在不能证明有效的资源引用")
        if src.parent!=dst.parent and (root.find(".//O[@t='SubReport']") is not None or
                                       root.find(".//ExcelTableDataAttr") is not None):
            raise ValueError("相对路径依赖不允许跨目录迁移")
        checked,validation=column_tools._validate_candidate(root,dst,cfg)
        if not validation["passed"]:
            raise ValueError("静态检查失败")
        if snapshot(checked,".cpt")!=previous:
            raise ValueError("最终输出与已批准步骤不一致")
        delta=diff(raw,checked,".cpt",origins=origins)
        if delta["unrequested_count"]:
            raise ValueError("结果包含不属于任何步骤的差异")
        output=_finish(cfg,viewlet,output_viewlet,src,dst,raw,checked,dry_run)
        return dict(ok=True,status="passed",dry_run=dry_run,source_sha256=digest,plan_sha256=plan,
                    validation=validation,steps=completed,diff_counts=delta["counts"],changes=delta["changes"],
                    truncated=delta["truncated"],changed_outside_request=[],preview="not_verified",**output)
    except (OSError,KeyError,TypeError,ValueError,ArithmeticError,SyntaxError,IndexError,AttributeError):
        return dict(ok=False,status="blocked",code="V001",failed_index=idx,
                    error="批次未通过。请检查步骤、字段依赖、计划哈希或输出位置；未发布。")


def fr_restore_as_copy(viewlet:str,output_viewlet:str,expected_source_sha256:str,dry_run:bool=False) -> dict:
    """按原 SHA-256 校验 CPT/FVS 历史副本和当前门禁后字节级恢复到新路径；禁止覆盖。"""
    try:
        boolean(dry_run)
        cfg,src,dst,raw,digest=_paths(viewlet,output_viewlet,named(expected_source_sha256))
        if src.parent!=dst.parent:
            raise ValueError("仅支持同目录恢复，避免更改相对引用")
        if src.suffix.lower()==".fvs":
            ok=audit(Board(raw))["passed"]
        elif src.suffix.lower()==".cpt":
            info=inspect_xml_bytes(dst,raw,cfg.reportlets_dir)
            ok=("error" not in info and validate_xml_info(info,dst,cfg)["passed"] and
                not resource_conflicts(parse_xml(raw),cfg,src,dst))
        else:
            ok=False
        if not ok:
            raise ValueError("静态检查失败")
        return dict(ok=True,status="passed",source_sha256=digest,preview="not_verified",dry_run=dry_run,
                    **_finish(cfg,viewlet,output_viewlet,src,dst,raw,raw,dry_run))
    except (OSError,ValueError,KeyError,TypeError,IndexError,SyntaxError):
        return dict(ok=False,status="blocked",error="源模板、哈希、静态门禁或目标位置不满足恢复条件")


TOOLS=(fr_apply_changeset,fr_restore_as_copy)