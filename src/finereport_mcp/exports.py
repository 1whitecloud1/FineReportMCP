"""No-clobber delivery of checked exports, separate from template publication."""
from __future__ import annotations

from hashlib import sha256
import os
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Any

from . import preview_client
from .cell_io import keys,named,number
from .config import Settings,resolve_viewlet_path,to_viewlet_relpath
from .delivery_formats import MIME,validate
from .read_transport import trusted_base
from .publication import checkpoint

_FORMAT={"xlsx":"excel","docx":"word","csv":"csv","pdf":"pdf","png":"image","jpg":"image"}
_ALIASES={"excel":"xlsx","word":"docx","image":"png","jpeg":"jpg"}
_SECRET=re.compile("token|password|passwd|secret|authorization|cookie|session|credential|密钥|密码|口令|凭据|api_?key",re.I)
_RESERVED={"op","viewlet","format","extype","sheets","merge","scale","delay","reportlet","__filename__",
           "isexcel2003","callback","redirect","url","username","ticket","cmd","action"}


def export_dir(cfg):
    if cfg.export_dir is None or not cfg.export_dir.is_absolute() or not cfg.export_dir.is_dir():
        raise ValueError("请先配置已存在、专用于交付的绝对目录 FR_EXPORT_DIR")
    root=cfg.export_dir.resolve(strict=True)
    if cfg.reportlets_dir and (root.is_relative_to(cfg.reportlets_dir.resolve()) or
                               cfg.reportlets_dir.resolve().is_relative_to(root)):
        raise ValueError("交付目录必须与模板目录分离")
    return root


def output_path(root,name,suffixes):
    name=named(name,"输出文件名")
    if (len(name)>160 or name.endswith(".") or Path(name).is_reserved() or Path(name).name!=name
            or any(c in name for c in '/\\:*?"<>|') or name.startswith(".") or
            Path(name).suffix.lower()[1:] not in suffixes):
        raise ValueError("只接受与格式一致的普通文件名，不能包含目录")
    dst=root/name
    if dst.is_symlink() or dst.exists() or dst.resolve()!=dst:
        raise ValueError("目标已存在或不是独立文件")
    return dst


def _query(spec,cfg,root):
    keys(spec,{"viewlet","format","output_file","params","sheets","excel_mode"},"导出任务")
    src=resolve_viewlet_path(named(spec.get("viewlet")),cfg,must_exist=True)
    viewlet=to_viewlet_relpath(src,cfg)
    fmt=named(spec.get("format")).lower()
    fmt=_ALIASES.get(fmt,fmt)
    if src.suffix.lower()==".fvs" and fmt!="png":
        raise ValueError("FVS 此版本仅支持 HTML 预览检查和单张 PNG 导出；不把 HTML、ZIP 或多页响应保存为图片")
    if src.suffix.lower() not in (".cpt",".fvs") or fmt not in MIME:
        raise ValueError("CPT 导出支持 xlsx、pdf、docx、csv、png、jpg")
    dst=output_path(root,spec.get("output_file"),{fmt,"jpeg"} if fmt=="jpg" else {fmt})
    query={"viewlet":viewlet,"format":_FORMAT[fmt]}
    if src.suffix.lower()==".fvs":
        query.update(op="export",merge="true")
    elif fmt in ("png","jpg"):
        query["extype"]=fmt.upper()
    if "sheets" in spec:
        sheets=spec["sheets"]
        if src.suffix.lower()!=".cpt" or not isinstance(sheets,list) or not 1<=len(sheets)<=64:
            raise ValueError("仅 CPT 允许 sheets 数组")
        indices=[str(number(x,0,1023,integer=True)) for x in sheets]
        if len(set(indices))!=len(indices):
            raise ValueError("sheets 不能重复")
        query["sheets"]="["+",".join(indices)+"]"
    if "excel_mode" in spec:
        if fmt!="xlsx" or spec["excel_mode"] not in ("simple","sheet","page"):
            raise ValueError("Excel 导出模式仅允许 simple、sheet、page")
        query["extype"]=spec["excel_mode"]
    params=spec.get("params",{})
    if not isinstance(params,dict) or len(params)>32:
        raise ValueError("参数应为有限的键值表")
    for k,v in params.items():
        if (not isinstance(k,str) or not re.fullmatch(r"[^\W\d]\w{0,63}",k)
                or k.casefold() in _RESERVED or _SECRET.search(k) or k not in cfg.export_parameters
                or type(v) not in (str,int,float,bool) or isinstance(v,float) and not math.isfinite(v)
                or len(str(v))>512 or any(ord(c)<32 for c in str(v))):
            raise ValueError("只接受 FR_EXPORT_PARAMETERS 授权的非敏感普通参数")
        query[k]=str(v)
    raw=src.read_bytes()
    try:
        passed=preview_client.validation_for_delivery(cfg,src,raw)["passed"]
    except Exception as exc:
        raise ValueError("无法确认模板结构、SQL 与 JS 门禁") from exc
    if not passed:
        raise ValueError("模板未通过静态门禁，未发出导出请求")
    return src,sha256(raw).digest(),query,dst,fmt


def _publish(pending):
    # Link to a private, complete file. The retained hard link serves as a rollback identity.
    created=[]
    try:
        for staging,dst in pending:
            if dst.is_symlink():
                raise FileExistsError
            os.link(staging,dst)
            created.append((staging,dst))
    except OSError:
        errors=0
        for staging,dst in reversed(created):
            try:
                if not dst.is_symlink() and os.path.samestat(staging.stat(),dst.stat()):
                    dst.unlink()
            except OSError:
                errors+=1
        if errors:
            raise RuntimeError("rollback_incomplete") from None
        raise


def _failure(reason,kind="blocked",idx=None,code=None):
    return dict(**({"code":code} if code else {}),ok=False,status=kind,requires_login=kind=="requires_login",error=reason,
                failed_index=idx,generated=[],preview="not_verified")


def fr_batch_export(jobs:list[dict[str,Any]],timeout_sec:int=15) -> dict:
    """导出 1 至 10 份文件。每项指定 viewlet、format、output_file，可选 params、sheets、excel_mode；全批通过才交付。"""
    staged=[]
    items=[]
    idx=None
    try:
        cfg=Settings.load()
        number(timeout_sec,1,60,integer=True)
        trusted_base(cfg.base_url)
        root=export_dir(cfg)
        if not isinstance(jobs,list) or not 1<=len(jobs)<=10:
            raise ValueError("导出任务应为 1 至 10 项")
        plans=[]
        paths=set()
        for idx,job in enumerate(jobs):
            plan=_query(job,cfg,root)
            key=plan[3].name.casefold()
            if key in paths:
                raise ValueError("批次内目标名重复")
            paths.add(key)
            plans.append(plan)
        for idx,(src,digest,query,dst,fmt) in enumerate(plans):
            if resolve_viewlet_path(query["viewlet"],cfg,must_exist=True)!=src or sha256(src.read_bytes()).digest()!=digest:
                return _failure("导出前源模板已变化","blocked",idx,"P002")
            try:
                status,mime,raw=preview_client.fetch_delivery(cfg,query,timeout_sec)
            except TimeoutError:
                return _failure("导出请求超时","timeout",idx)
            except Exception:
                return _failure("导出服务不可用、响应超限或未完整返回","service_error",idx)
            kind=preview_client.response_kind(status,mime,raw)
            if kind=="requires_login":
                return _failure("需要登录或无导出权限，未交付文件",kind,idx)
            if kind not in ("binary","csv") or status!=200:
                return _failure("响应不是可交付文件","service_error" if kind=="service_error" else "invalid_response",idx)
            try:
                summary=validate(fmt,mime,raw)
            except Exception:
                return _failure("类型、结构、页树或有效数据未通过校验；不交付损坏或不支持的文件","invalid_file",idx)
            with NamedTemporaryFile(dir=root,prefix=".fr-export-",delete=False) as f:
                staged.append((Path(f.name),dst))
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            items.append(dict(ok=True,status="passed",format=fmt,path=str(dst),size=len(raw),summary=summary,
                              source_sha256=digest.hex(), baseline_sha256=digest.hex(),
                              sha256=sha256(raw).hexdigest(),requires_login=False))
        if export_dir(cfg)!=root:
            return _failure("导出目录变化")
        for idx,(src,digest,query,dst,fmt) in enumerate(plans):
            if (resolve_viewlet_path(query["viewlet"],cfg,must_exist=True)!=src or
                    sha256(src.read_bytes()).digest()!=digest):
                return _failure("模板发生变化","blocked",idx,"P002")
            if output_path(root,dst.name,{fmt,"jpeg"})!=dst:
                return _failure("交付路径发生变化","blocked",idx,"P001")
            if sha256(staged[idx][0].read_bytes()).hexdigest()!=items[idx]["sha256"]:
                return _failure("暂存文件内容改变","blocked",idx)
        checkpoint()
        _publish(staged)
        return dict(ok=True,status="passed",generated=items,requires_login=False)
    except RuntimeError:
        return _failure("交付回滚未完成，请核对目标目录","rollback_incomplete",idx)
    except (OSError,TypeError,OverflowError,KeyError):
        return _failure("模板、配置或排他交付失败，检查目录与硬链接支持","blocked",idx)
    except ValueError as exc:
        return _failure(str(exc),"blocked",idx)
    finally:
        for path,_ in staged:
            path.unlink(missing_ok=True)


def fr_export_report(viewlet:str,format:str,output_file:str,params:dict[str,Any]|None=None,
                     timeout_sec:int=15,sheets:list[int]|None=None,excel_mode:str|None=None) -> dict:
    """CPT 支持 xlsx/pdf/docx/csv/png/jpg；FVS 仅 PNG。只在 FR_EXPORT_DIR 排他生成已校验文件。"""
    job=dict(viewlet=viewlet,format=format,output_file=output_file)
    for k,v in (("params",params),("sheets",sheets),("excel_mode",excel_mode)):
        if v is not None:
            job[k]=v
    result=fr_batch_export([job],timeout_sec)
    return result["generated"][0] if result["ok"] else result


def fr_export_excel(viewlet:str,output_file:str,params:dict[str,Any]|None=None,timeout_sec:int=15,
                    sheets:list[int]|None=None,excel_mode:str|None=None) -> dict:
    """导出 XLSX，逐工作表检查列头、数据及公式错误。"""
    return fr_export_report(viewlet,"xlsx",output_file,params,timeout_sec,sheets,excel_mode)


def fr_export_pdf(viewlet:str,output_file:str,params:dict[str,Any]|None=None,timeout_sec:int=15,
                  sheets:list[int]|None=None) -> dict:
    """导出 CPT 的 PDF，核对经典交叉引用表及可达页数，不支持加密或增量 PDF。"""
    return fr_export_report(viewlet,"pdf",output_file,params,timeout_sec,sheets)


def fr_export_word(viewlet:str,output_file:str,params:dict[str,Any]|None=None,timeout_sec:int=15) -> dict:
    """导出 DOCX 并校验 Word 文档关系及正文。"""
    return fr_export_report(viewlet,"docx",output_file,params,timeout_sec)


def fr_export_image(viewlet:str,output_file:str,params:dict[str,Any]|None=None,timeout_sec:int=15,
                    format:str="png") -> dict:
    """导出 PNG 或 JPG；校验格式、尺寸、颜色模式及解码完整性。"""
    if format not in ("png","jpg","jpeg"):
        return _failure("仅允许 png/jpg")
    return fr_export_report(viewlet,format,output_file,params,timeout_sec)


TOOLS=(fr_export_report,fr_export_excel,fr_export_word,fr_export_pdf,fr_export_image,fr_batch_export)
