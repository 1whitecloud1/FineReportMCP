"""Separate static, result-set, native-reader, preview and visual evidence."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from typing import Any
from zipfile import BadZipFile
from PIL import Image,ImageChops

from . import chart_tools,datasets,native_reader,preview_client,reconciliation,template_diff
from .cell_io import boolean,number
from .config import Settings,resolve_viewlet_path
from .data_columns import _schema
from .delivery_formats import image_info,MAX_BYTES
from .exports import export_dir
from .fvs import Board
from .fvs_graph import Index
from .storage import parse_xml
from .tabular import read_rows
from .xml_engine import to_a1

_FAILURES=(ValueError,KeyError,IndexError,TypeError,ArithmeticError,AttributeError,OSError,SyntaxError,BadZipFile)


def _blocked():
    return dict(ok=False,status="blocked",error="模板、字段或输入不满足安全检查，未执行或发布")


def fr_diff_template(source_viewlet:str,candidate_viewlet:str,requested:list[dict[str,Any]]|None=None) -> dict:
    """比较 CPT 或 FVS 语义差异。requested 指定 category 和 field，可细化 sheet/block/coord/page/widget/name/entry。"""
    try:
        return template_diff.compare(source_viewlet,candidate_viewlet,requested)
    except _FAILURES:
        return _blocked()


def fr_compare_data(left:list[dict[str,Any]]|dict[str,Any],right:list[dict[str,Any]]|dict[str,Any],
                    primary_key:list[str],totals:list[str]|None=None,group_by:list[str]|None=None,
                    columns:list[str]|None=None) -> dict:
    """按唯一主键比对两份已取得的 SQL/模板结果，比较字段、缺行、精确总计和分组总计；不执行 SQL。"""
    try:
        return reconciliation.compare(left,right,primary_key,totals,group_by,columns)
    except _FAILURES:
        return _blocked()


def fr_test_filters(baseline:list[dict[str,Any]],field:str,primary_key:list[str],cases:list[dict[str,Any]]) -> dict:
    """以真实传入的 rows 对照全集；各 case 指定 kind=all/single/null/nonexistent、value、rows。"""
    try:
        return reconciliation.filters(baseline,field,primary_key,cases)
    except _FAILURES:
        return _blocked()


def _load(viewlet):
    cfg=Settings.load()
    path=resolve_viewlet_path(viewlet,cfg,must_exist=True)
    ext=path.suffix.lower()
    if ext not in (".cpt",".fvs"):
        raise ValueError("仅支持 CPT/FVS")
    raw=path.read_bytes()
    board=Board(raw) if ext==".fvs" else None
    root=board.root if board else parse_xml(raw)
    if not board and root.tag!="WorkBook":
        raise ValueError("工作簿类型错误")
    return cfg,path,raw,root,board


def _formula_issue(value):
    value=value.strip().removeprefix("=").strip()
    if not value:
        return "empty"
    stripped=re.sub(r'''("(?:[^"\\]|\\.|"")*"|'(?:[^'\\]|\\.|'')*')''',"",value)
    if "'" in stripped or '"' in stripped:
        return "unclosed_string"
    if re.search(r"#(?:REF!|DIV/0!|VALUE!|NAME\?|NUM!|NULL!|N/A|SPILL!|CALC!)",stripped,re.I):
        return "invalid_reference_or_value"
    depth=0
    for c in stripped:
        depth+=(c=="(")-(c==")")
        if depth<0:
            return "unbalanced"
    if depth:
        return "unbalanced"
    if re.search(r"[*/+^=<>,-]\s*$",value):
        return "incomplete_expression"
    return None


def _formulas(root,board):
    roots=[("editor" if board else "workbook",root)]
    if board:
        roots.extend((name,parse_xml(board.read(name))) for name in sorted(board.names) if name.endswith((".ec",".chart",".cpt")))
    count=0
    issues=[]
    for name,doc in roots:
        for node in doc.iter():
            if node.tag=="O" and (node.get("t")=="Formula" or node.get("class","").endswith(".Formula")):
                value=node.findtext("Attributes") or node.text or ""
            elif node.tag=="Formula":
                value=node.get("content") or node.text or node.findtext("Attributes") or ""
            else:
                continue
            count+=1
            problem=_formula_issue(value.replace("]A","]"))
            if problem:
                cell=next((n for n in node.iterancestors("C") if "c" in n.attrib and "r" in n.attrib),None)
                coord=to_a1(int(cell.get("c")),int(cell.get("r"))) if cell is not None else None
                parent=node.getparent()
                issues.append(dict(entry=name,coord=coord,context=parent.tag if parent is not None else None,
                                   reason=problem))
    return dict(count=count,issues=issues[:100],error_count=len(issues))


def _preview(viewlet,csv=False):
    r=preview_client.preview_check(viewlet,fmt="csv" if csv else "html")
    if r.get("requires_login") or r.get("redirected_to_login"):
        return "requires_login"
    if r.get("has_formula_errors"):
        return "formula_error"
    return "passed" if r.get("ok") else "service_error"


def fr_validate_formula(viewlet:str,preview:bool=False) -> dict:
    """静态检查公式结构、引号与已知错误值。显式 preview=true 才另用 CPT CSV 核验公式输出。"""
    try:
        boolean(preview)
        cfg,path,raw,root,b=_load(viewlet)
        report=_formulas(root,b)
        stage="formula_error" if report["error_count"] else "passed"
        live="not_verified"
        if preview and not b and stage=="passed":
            if not preview_client.validation_for_delivery(cfg,path,raw)["passed"] or path.read_bytes()!=raw:
                return _blocked()
            live=_preview(viewlet,True)
            if path.read_bytes()!=raw:
                return _blocked()
        status=stage if not preview or stage!="passed" else "partial" if live=="not_verified" else live
        return dict(ok=status=="passed",status=status,static=stage,preview=live,**report)
    except _FAILURES:
        return _blocked()


def _chart_data(root,spec,results):
    name=spec.get("dataset")
    category=spec.get("category")
    values=spec.get("values")
    summary=dict(dataset=name,row_count=None,evidence="not_verified")
    def done(state):
        return dict(summary,status=state)
    if spec.get("source","dataset")!="dataset":
        return done("not_verified")
    if not name or not values or not all(values):
        return done("missing_binding")
    if not category:
        return done("empty_category")
    schema=_schema(root,name)
    if schema is None:
        return done("unproven_binding")
    if any(v not in schema for v in values):
        return done("missing_value")
    if category not in schema:
        return done("empty_category")
    if spec.get("series") and spec["series"] not in schema:
        return done("missing_series")
    if results is not None and name in results:
        data=reconciliation.rows(results[name])
        summary["evidence"]="provided_results"
    else:
        nodes=[x for x in root.findall("TableDataMap/TableData") if x.get("name")==name]
        if len(nodes)!=1 or datasets.kind(nodes[0])!="embedded":
            return done("not_verified")
        data=[dict(zip(schema,row)) for row in read_rows(nodes[0])]
        summary["evidence"]="embedded"
    summary["row_count"]=len(data)
    if not data:
        return done("empty_chart")
    if any(row.get(category) is None or not str(row[category]).strip() for row in data):
        return done("empty_category")
    if any(any(v not in row for v in values) for row in data) or any(
            not any(row.get(v) is not None and str(row[v]).strip() for row in data) for v in values):
        return done("missing_value")
    return done("passed")


def fr_validate_chart(viewlet:str,results:dict[str,Any]|None=None,sheet:str|None=None,coord:str|None=None,
                      widget:str|None=None) -> dict:
    """核对 CPT/FVS 图表绑定、分类、值列及有效行，数据来自内置数据集或显式传入的结果集，不执行查询。"""
    try:
        cfg,path,_,root,b=_load(viewlet)
        checks=[]
        if b:
            if coord is not None or sheet is not None:
                raise ValueError
            g=Index(b)
            for key,w in g.widgets.items():
                if w.get("widgetType")!="chart" or widget is not None and widget not in (key,w.get("name")):
                    continue
                for entry in g.chart_refs.get(key) or [{}]:
                    checks.append(dict(widget=key,**_chart_data(root,entry,results)))
        else:
            if widget is not None:
                raise ValueError
            for chart in chart_tools.inspect_all(root,cfg,path,sheet=sheet,coord=coord):
                for entry in chart["sources"] or [{}]:
                    checks.append(dict(sheet=chart["sheet"],coord=chart["coord"],**_chart_data(root,entry,results)))
        state=next((r["status"] for r in checks if r["status"] not in ("passed","not_verified")),None)
        if not state:
            state="empty_chart" if not checks else "partial" if any(r["status"]=="not_verified" for r in checks) else "passed"
        return dict(ok=state=="passed",status=state,checks=checks,rendering="not_verified",sql_executed=False)
    except _FAILURES:
        return _blocked()


def fr_validate_native(viewlet:str,native:bool=False,preview:bool=False) -> dict:
    """分别报告 Python 静态、已批准 SHA-256 的 Java 读取、显式 HTML 预览。FVS Java JSON 读取不等同完整平台加载。"""
    try:
        boolean(native)
        boolean(preview)
        cfg,path,raw,root,b=_load(viewlet)
        report=preview_client.validation_for_delivery(cfg,path,raw,b)
        formulas=_formulas(root,b)
        static="formula_error" if formulas["error_count"] else "passed" if report["passed"] else "blocked"
        java,detail="not_verified","not_requested"
        live="not_verified"
        status=static
        if static=="passed":
            if native:
                java,detail=native_reader.check(cfg,raw,path.suffix.lower())
                if java!="passed" or detail=="fr_json_only":
                    status="partial" if java!="failed" else "native_error"
            if preview:
                if path.read_bytes()!=raw:
                    return _blocked()
                live=_preview(viewlet)
                if live!="passed":
                    status=live
        if path.read_bytes()!=raw:
            return _blocked()
        return dict(ok=status=="passed",status=status,static=static,native=java,native_scope=detail,
                    preview=live,formula_check=formulas,source_sha256=sha256(raw).hexdigest())
    except _FAILURES:
        return dict(**_blocked(),static="blocked",native="not_verified",preview="not_verified")


def fr_batch_validate(viewlets:list[str],native:bool=False,preview:bool=False) -> dict:
    """独立校验 1 至 50 份本地模板；单项异常不终止其余检查，不执行提交或批改。"""
    if not isinstance(viewlets,list) or not 1<=len(viewlets)<=50:
        return _blocked()
    reports=[]
    for i,name in enumerate(viewlets):
        try:
            result=fr_validate_native(name,native,preview)
        except Exception:
            result=dict(ok=False,status="failed",static="failed",native="not_verified",preview="not_verified")
        reports.append(dict(index=i,viewlet=name,**result))
    passed=sum(r["ok"] for r in reports)
    return dict(ok=passed==len(reports),status="passed" if passed==len(reports) else "partial" if passed else "failed",
                results=reports,passed=passed,total=len(reports))


def fr_visual_compare(before_file:str,after_file:str,threshold:int=0) -> dict:
    """比较 FR_EXPORT_DIR 内两个同尺寸截图，各通道差异超过阈值即计数。仅为视觉证据，不核对数据。"""
    def open_local(root,name):
        if Path(name).name!=name or any(c in name for c in "/\\:") or Path(name).suffix.lower() not in (".png",".jpg",".jpeg"):
            raise ValueError
        p=root/name
        if p.resolve()!=p or not p.is_file() or p.stat().st_size>MAX_BYTES:
            raise ValueError
        raw=p.read_bytes()
        image_info(raw)
        with Image.open(BytesIO(raw)) as im:
            return im.convert("RGBA")
    try:
        number(threshold,0,255,integer=True)
        root=export_dir(Settings.load())
        x,y=open_local(root,before_file),open_local(root,after_file)
        if x.size!=y.size:
            return dict(ok=False,status="size_mismatch",data_verified=False)
        channels=ImageChops.difference(x,y).split()
        result=channels[0]
        for c in channels[1:]:
            result=ImageChops.lighter(result,c)
        total=x.width*x.height
        n=sum(result.histogram()[threshold+1:])
        return dict(ok=True,status="passed" if n==0 else "different",changed_pixels=n,total=total,ratio=n/total,
                    bounds=result.point(lambda v:255 if v>threshold else 0).getbbox(),data_verified=False)
    except _FAILURES:
        return _blocked()


TOOLS=(fr_diff_template,fr_compare_data,fr_test_filters,fr_validate_formula,fr_validate_chart,fr_validate_native,
       fr_batch_validate,fr_visual_compare)