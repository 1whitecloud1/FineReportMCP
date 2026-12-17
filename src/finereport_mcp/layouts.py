"""CPT-only layout operations. Desktop widgets, paper settings and mobile ordering are separate domains."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from lxml import etree as X

from . import cpt_changes as changes
from . import param_model, report_links, sheet_model
from .cell_io import boolean, keys, number
from .print_tools import _one, _work
from .sheet_refs import MAXCOL, MAXROW
from .storage import unique

_RANGES = {"header_rows": "HR", "footer_rows": "FR", "header_columns": "HC", "footer_columns": "FC"}


def fr_manage_pagination(viewlet: str, ranges: dict[str, list[int]] | None = None, sheet: str | None = None,
                         output_viewlet: str | None = None, dry_run: bool = False,
                         expected_source_sha256: str | None = None) -> dict:
    """查看或局部设置重复标题/结尾。header_rows、footer_rows、header_columns、footer_columns 为 1 起始闭区间 [from,to]。"""
    def edit(node):
        if ranges is not None:
            keys(ranges, _RANGES, "分页范围")
        result = {}
        for field, tag in _RANGES.items():
            cap = MAXROW if tag.endswith("R") else MAXCOL
            if ranges is not None and field in ranges:
                bounds = ranges[field]
                if not isinstance(bounds, list) or len(bounds) != 2:
                    raise ValueError("需要起止两个整数")
                first = number(bounds[0], 1, cap, integer=True)
                last = number(bounds[1], first, cap, integer=True)
                _one(node, tag).attrib.update({"F": str(first-1), "T": str(last-1)})
            parts = node.findall(tag)
            if parts:
                part = unique(parts, tag)
                if "F" in part.attrib or "T" in part.attrib:
                    start, end = int(part.get("F")), int(part.get("T"))
                    if (start, end) == (-1, -1):
                        continue
                    if not 0 <= start <= end < cap:
                        raise ValueError("原有分页区间无效")
                    result[field] = [start+1, end+1]
        for axis in ("rows", "columns"):
            head, tail = result.get("header_" + axis), result.get("footer_" + axis)
            if head and tail and head[1] >= tail[0]:
                raise ValueError("重复标题与结尾区间重叠或顺序颠倒")
        return dict(ranges=result)
    return _work(viewlet, sheet, "ReportPageAttr", ranges is None, edit, output_viewlet, dry_run, expected_source_sha256)


_PAGE = "com.fr.base.headerfooter.PageNumberHFElement"
_TOTAL = "com.fr.base.headerfooter.NumberOfPageHFElement"
_TEXT = "com.fr.base.headerfooter.TextHFElement"
_MODES = {"current": (_PAGE,), "total": (_TOTAL,), "current_total": (_PAGE, _TEXT, _TOTAL)}


def _mode(slot):
    if slot is None or not len(slot):
        return "empty"
    classes = tuple(n.get("className") for n in slot)
    for mode, path in _MODES.items():
        if classes == path:
            for item in slot:
                if (item.tag != "HFElement" or set(item.attrib) != {"className"} or len(item) != 1
                        or item[0].tag != "FRFont" or (item.text or "").strip() or len(item[0])):
                    return "protected"
                tail = (item[0].tail or "").strip()
                if tail != ("/" if item.get("className") == _TEXT else ""):
                    return "protected"
            return mode
    return "protected"


def fr_set_page_numbers(viewlet: str, mode: str | None = None, area: str = "footer", position: str = "right",
                        sheet: str | None = None, output_viewlet: str | None = None, dry_run: bool = False,
                        expected_source_sha256: str | None = None) -> dict:
    """读取或设置原生页码 current、total、current_total。仅处理默认 header/footer 的空白或已知页码位置。"""
    def edit(node):
        if area not in ("header", "footer") or position not in ("left", "center", "right"):
            raise ValueError("页码位置无效")
        tag, field = area.title(), position.title() + "List"
        sections = [n for n in node.findall(tag) if n.get("reportPageType", "0") == "0"]
        section = unique(sections, area) if sections else None
        slots = section.findall(field) if section is not None else []
        slot = unique(slots, field) if slots else None
        before = _mode(slot)
        if mode is not None:
            if before == "protected" or mode not in _MODES:
                raise ValueError("拒绝覆盖非页码内容，或页码格式无效")
            if section is None:
                section = X.SubElement(node, tag, reportPageType="0")
                X.SubElement(section, "Background", name="NullBackground")
                for loc in ("LeftList", "CenterList", "RightList"):
                    X.SubElement(section, loc)
            slot = _one(section, field)
            if mode != before:
                font = deepcopy(slot[0][0]) if len(slot) else X.Element("FRFont", name="宋体", style="0", size="80")
                del slot[:]
                for kind in _MODES[mode]:
                    element = X.SubElement(slot, "HFElement", className=kind)
                    element.append(deepcopy(font))
                    element[0].tail = X.CDATA(" / ") if kind == _TEXT else None
        return dict(area=area, position=position, mode=_mode(slot))
    return _work(viewlet, sheet, "ReportAttrSet", mode is None, edit, output_viewlet, dry_run, expected_source_sha256)


_MOBILE = {"horizontal": "horizontal", "vertical": "vertical", "zoom": "zoom", "canvas": "isMobileCanvasSize",
           "full_screen": "allowFullScreen", "double_tap": "allowDoubleClickOrZoom"}


def _mobile(root, settings, order):
    stages = []
    old = root.findall("ElementCaseMobileAttr")
    source = unique(old, "移动端配置") if old else None
    candidate = deepcopy(source) if source is not None else X.Element("ElementCaseMobileAttr")
    attr = _one(candidate, "ElementCaseMobileAttrProvider")
    if settings is not None:
        keys(settings, _MOBILE, "移动端配置")
        for key, val in settings.items():
            if key in ("horizontal", "vertical"):
                attr.set(_MOBILE[key], str(number(val, 0, 4, integer=True)))
            else:
                attr.set(_MOBILE[key], boolean(val))
        stages.append(changes.Replacement(root, source, candidate, dict(mobile=settings)))
    values = {}
    for key, name in _MOBILE.items():
        if name not in attr.attrib:
            continue
        val = attr.get(name)
        if key in ("horizontal", "vertical"):
            values[key] = int(val)
        elif val in ("true", "false"):
            values[key] = val == "true"
        else:
            raise ValueError("未知移动端开关，拒绝推断")
    grid = param_model.layout(root)
    names = [param_model.wname(w) for w in param_model.widgets(grid)]
    lists = grid.findall("MobileWidgetList") if grid is not None else []
    previous = unique(lists, "移动端控件顺序") if lists else None
    mobile = deepcopy(previous) if previous is not None else X.Element("MobileWidgetList")
    current = [w.get("widgetName") for w in mobile.findall("Widget")]
    if order is not None:
        expected = current if previous is not None else names
        if (grid is None or grid.get("class", "").split(".")[-1] != "WParameterLayout"
                or not isinstance(order, list) or not order or len(order) != len(expected)
                or len(set(order)) != len(order) or set(order) != set(expected)
                or any(not n or names.count(n) != 1 for n in order)
                or len(mobile) != len(current)):
            raise ValueError("仅允许对原有可见移动控件做完整、无重名的重排")
        pool = {n.get("widgetName"): n for n in mobile}
        mobile[:] = [pool[n] if n in pool else X.Element("Widget", widgetName=n) for n in order]
        stages.append(changes.Replacement(grid, previous, mobile, dict(widget_order=order)))
    return stages, dict(settings=values, widget_order=order if order is not None else current,
                        desktop_modified=False, mobile_preview="not_verified")


def fr_manage_mobile_layout(viewlet: str, settings: dict[str, Any] | None = None, widget_order: list[str] | None = None,
                            output_viewlet: str | None = None, dry_run: bool = False,
                            expected_source_sha256: str | None = None) -> dict:
    """读取或调整 CPT 手机画布 canvas、zoom、full_screen、double_tap 与 horizontal/vertical 适配编号及参数顺序。不改桌面坐标、纸张或单元格。"""
    if settings is None and widget_order is None:
        if output_viewlet is not None:
            raise ValueError("只读检查不指定输出")
        _, _, _, root, meta = changes.source(viewlet)
        _, state = _mobile(root, None, None)
        return dict(ok=True, **meta, **state)

    def prepare(root, *_):
        return _mobile(root, settings, widget_order)
    return changes.save(viewlet, output_viewlet, dry_run, expected_source_sha256, "V001", prepare)


def fr_inspect_subreports(viewlet: str) -> dict:
    """沿 CPT 链接检查目标、传参、重复参数、循环与依赖哈希。未知动态参数只诊断不猜测。"""
    try:
        cfg, src, raw, root, meta = changes.source(viewlet)
        edges, data = report_links.resolve_graph(cfg, src, root)
        if src.read_bytes() != raw or any(p.read_bytes() != pair[0] for p, pair in data.items()):
            return dict(ok=False, status="blocked", code="P002")
        return dict(ok=True, status="passed", **meta, edges=edges, preview="not_verified")
    except report_links.LinkError as exc:
        return dict(ok=False, status="blocked", code="R003", diagnostic=exc.details)
    except (ValueError, OSError, TypeError, X.XMLSyntaxError):
        return dict(ok=False, status="blocked", code="R003", diagnostic={"reason": "invalid_template"})


def fr_locate_report_block(viewlet: str, sheet: str, x: int, y: int) -> dict:
    """按原生 FU 坐标匹配聚合分块，左上包含、右下不含。重合时全部列出，不猜测编辑目标。"""
    number(x, 0, 2147483647, integer=True)
    number(y, 0, 2147483647, integer=True)
    _, _, _, root, meta = changes.source(viewlet)
    report = sheet_model.get_sheet(root, sheet, ordinary=False)
    if not sheet_model.is_poly(report):
        raise ValueError("不是聚合工作表")
    matches, unknown = [], []
    for block in sheet_model.blocks(report):
        b = block["bounds"]
        try:
            left, top, width, height = (int(b[k]) for k in ("x", "y", "width", "height"))
            if min(width, height) <= 0:
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            unknown.append(block["index"])
            continue
        if left <= x < left + width and top <= y < top + height:
            matches.append(block)
    return dict(ok=True, **meta, matches=matches, unknown_bounds=unknown,
                unique=len(matches) == 1 and not unknown, status="partial" if unknown else "passed")


TOOLS = (fr_manage_pagination, fr_set_page_numbers, fr_manage_mobile_layout, fr_inspect_subreports, fr_locate_report_block)
