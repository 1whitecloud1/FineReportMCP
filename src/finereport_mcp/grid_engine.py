"""通用语义网格报表构建与增量编辑引擎（屏蔽 FineReport 原始 XML 细节）。"""
from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from copy import deepcopy
from lxml import etree as XML
from . import charts
from . import grid_units as units
from .pagination import audit_pagination, axes, sizing
from .input_checks import InputIssue, normalize_build
from .storage import child, dump_xml, parse_xml, unique
from .config import Settings, resolve_viewlet_path
from .gates import run_js_gate, run_sql_gate
from .sql_layout import format_dataset_sql
from .data_columns import (
    AGGREGATIONS,
    DEFAULT_SUM,
    BindingConflict,
    build_ds_column,
    column_summary,
    merge_ds_column as _merge_ds_column,
    split_binding,
    validate_binding,
)
from .xml_engine import (
    _extract_sql_params,
    _safe_cdata_payload,
    _write_lf_utf8,
    check_xml_semantics,
    parse_a1,
    to_a1,
)

TZ8 = timezone(timedelta(hours=8))
DEFAULT_ROW_HEIGHT_EMU = units.DEFAULT_HEIGHT
DEFAULT_COL_WIDTH_EMU = units.DEFAULT_WIDTH
EMU_PER_CHAR = units.FU['ch']
EMU_PER_PT = units.FU['px']  # legacy public constant, historically a pixel at 96 dpi

OP_CODE_MAP = {
    "==": "0",
    "=": "0",
    "!=": "1",
    "<>": "1",
    ">": "2",
    ">=": "3",
    "<": "4",
    "<=": "5",
}

ALIGN_MAP = units.ALIGN_MAP
VALIGN_MAP = units.VALIGN_MAP

FORMAT_PRESETS = {
    "int": "#,##0",
    "integer": "#,##0",
    "currency": "#,##0.00",
    "decimal": "#,##0.00",
    "percent_1": "0.0%",
    "percent_2": "0.00%",
    "percent_0": "0%",
}


def _cdata(text: str) -> str:
    return f"<![CDATA[{_safe_cdata_payload(text)}]]>"


def _parse_color(color: Any, default: int | None = None) -> int | None:
    if color is None or color == "":
        return default
    if isinstance(color, int):
        return color
    s = str(color).strip()
    if s.startswith("#"):
        hex_part = s[1:]
        if len(hex_part) == 8:
            hex_part = hex_part[2:]
        if len(hex_part) != 6:
            raise ValueError(f"非法颜色值: {color!r}（需要 #RRGGBB）")
        return int(hex_part, 16) - (1 << 24)
    try:
        return int(s)
    except ValueError as exc:
        raise ValueError(f"非法颜色值: {color!r}") from exc


def _resolve_format(fmt: str | None) -> str | None:
    if not fmt:
        return None
    return FORMAT_PRESETS.get(fmt.strip().lower(), fmt.strip())


def _date_str_to_ms(date_str: str) -> str:
    s = date_str.strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if not m:
        raise ValueError(f"日期默认值必须为 YYYY-MM-DD 格式: {date_str!r}")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    dt = datetime(y, mo, d, 0, 0, 0, tzinfo=TZ8)
    return str(int(dt.timestamp() * 1000))


def _parse_coord_or_range(spec: dict[str, Any]) -> tuple[int, int, int, int]:
    """从 {'coord': 'A5:C6'} 或 {'c': 0, 'r': 4, 'cs': 1, 'rs': 1} 解析 0-based (c, r, cs, rs)。"""
    coord = spec.get("coord")
    if coord is not None:
        s = str(coord).strip()
        if ":" in s:
            left, right = s.split(":", 1)
            c1, r1 = parse_a1(left)
            c2, r2 = parse_a1(right)
            if c2 < c1 or r2 < r1:
                raise ValueError(f"非法区域范围（右下角不能小于左上角）: {s!r}")
            return c1, r1, c2 - c1 + 1, r2 - r1 + 1
        c1, r1 = parse_a1(s)
        return c1, r1, max(1, int(spec.get("cs", 1))), max(1, int(spec.get("rs", 1)))
    if "c" in spec and "r" in spec:
        c0 = int(spec["c"])
        r0 = int(spec["r"])
        cs = max(1, int(spec.get("cs", 1)))
        rs = max(1, int(spec.get("rs", 1)))
        if c0 < 0 or r0 < 0:
            raise ValueError(f"c/r 不能为负数: c={c0}, r={r0}")
        return c0, r0, cs, rs
    raise ValueError(f"单元格缺少 coord 或 c/r 定位信息: {spec!r}")


def _col_letter_to_idx(col_str: str) -> int:
    if not re.fullmatch('[A-Za-z]{1,3}', col_str.strip()):
        raise InputIssue('列号应为字母，如 A 或 AB')
    c, _ = parse_a1(f"{col_str.strip()}1")
    return c


def _shift_formula_cols(formula: str, at_col: int, delta: int = 1) -> str:
    """将公式中 >= at_col 的单元格引用向右平移 delta 列（如 E5 -> F5），保留跨表/参数与字符串。"""
    # Tokenize quoted literals, parameters and fully qualified foreign ranges
    # before looking for local A1 references. LOG10(...) is a function name.
    ref = r"\$?[A-Z]{1,3}\$?[1-9]\d*"
    tokens = re.compile(
        r'"(?:\\.|""|[^"\\])*"|\$\{[^{}]*\}|'
        rf"(?:'(?:''|[^'])*'|[\w.]+)!\s*{ref}(?:\s*:\s*{ref})?|"
        r"(?<![\w.$!])(\$?)([A-Z]{1,3})(\$?[1-9]\d*)(?![\w.!]|\s*\()"
    )

    def move(match: re.Match[str]) -> str:
        if match[2] is None:
            return match[0]
        idx, _ = parse_a1(match[2] + "1")
        if idx < at_col:
            return match[0]
        return match[1] + to_a1(idx + delta, 0)[:-1] + match[3]

    return tokens.sub(move, formula)


def _shift_a1_ref(ref: str, at_col: int, delta: int = 1) -> str:
    c, r = parse_a1(ref)
    if c >= at_col:
        return to_a1(c + delta, r)
    return ref


def _style_xml(style_spec: dict[str, Any] | None) -> tuple[tuple[Any, ...], str]:
    st = units.normalize_style(style_spec if style_spec is not None else {})
    if not isinstance(st, dict):
        raise ValueError('style 应为对象')
    extra = set(st) - {'font', 'size', 'align', 'valign', 'bold', 'underline', 'fg', 'bg', 'format', 'border', 'border_color', 'borders'}
    if extra:
        raise ValueError('未知样式字段 ' + ', '.join(sorted(extra)))
    align_raw = st.get("align", "center")
    align = ALIGN_MAP.get(str(align_raw).lower(), align_raw) if not isinstance(align_raw, int) else align_raw
    valign_raw = st.get("valign")
    valign = (
        VALIGN_MAP.get(str(valign_raw).lower(), valign_raw)
        if valign_raw is not None and not isinstance(valign_raw, int)
        else valign_raw
    )
    if align not in ALIGN_MAP.values() or (valign is not None and valign not in VALIGN_MAP.values()):
        raise ValueError('align 使用 left/center/right，valign 使用 top/middle/bottom')
    bold = bool(st.get("bold", False))
    underline = bool(st.get("underline", False))
    size = int(st.get("size", 72))
    fg = _parse_color(st.get("fg"))
    bg = _parse_color(st.get("bg"))
    fmt = _resolve_format(st.get("format"))
    border = bool(st.get("border", True))
    border_color = _parse_color(st.get("border_color"), default=-4144960)
    font_name = str(st.get("font", "Microsoft YaHei UI"))

    sides = st.get("borders", {})
    if (not isinstance(sides, dict) or sides.keys() - {"top", "bottom", "left", "right"}
            or (sides and not border)):
        raise InputIssue("style.borders 需为 top/bottom/left/right 对象，不能与 border=false 同用")
    edges = []
    for side in ("top", "bottom", "left", "right"):
        opts = sides.get(side, {})
        if not isinstance(opts, dict) or opts.keys() - {"style", "color"}:
            raise InputIssue(f"style.borders.{side} 只接受 style、color")
        line = opts.get("style", 1)
        if type(line) is not int or not 0 <= line <= 13:
            raise InputIssue(f"style.borders.{side}.style 需为 0–13 的整数")
        try:
            edge_color = _parse_color(opts.get("color"), default=border_color)
        except ValueError:
            raise InputIssue(f"style.borders.{side}.color 需为 #RRGGBB 或整数") from None
        edges.append((side.title(), line, edge_color))
    key = (font_name, align, valign, bold, underline, size, fg, bg, fmt, border, tuple(edges))
    v_attr = f' vertical_alignment="{valign}"' if valign is not None else ""
    lines = [f'<Style horizontal_alignment="{align}"{v_attr} imageLayout="1">']
    if fmt is not None:
        lines.append('<Format class="com.fr.base.CoreDecimalFormat" roundingMode="6">')
        lines.append(_cdata(fmt))
        lines.append("</Format>")
    style_bit = "1" if bold else "0"
    ul_attr = ' underline="1"' if underline else ""
    fg_attr = f' foreground="{fg}"' if fg is not None else ""
    safe_font = xml_escape(font_name, {'"': "&quot;"})
    lines.append(f'<FRFont name="{safe_font}" style="{style_bit}" size="{size}"{fg_attr}{ul_attr}/>')
    if bg is not None:
        lines.append('<Background name="ColorBackground">')
        lines.append(f'<color><FineColor color="{bg}" hor="-1" ver="-1"/></color>')
        lines.append("</Background>")
    else:
        lines.append('<Background name="NullBackground"/>')
    if border:
        lines.append("<Border>")
        for side, line, edge_color in edges:
            lines.append(
                f'<{side} style="{line}"><color><FineColor color="{edge_color}" hor="-1" ver="-1"/></color></{side}>'
            )
        lines.append("</Border>")
    else:
        lines.append("<Border/>")
    lines.append("</Style>")
    return key, "\n".join(lines)


class StyleRegistry:
    def __init__(self, initial_styles: list[str] | None = None) -> None:
        self._map: dict[tuple[Any, ...], int] = {}
        self.styles: list[str] = list(initial_styles or [])

    def register(self, style_spec: dict[str, Any] | None = None) -> int:
        key, xml = _style_xml(style_spec)
        if key not in self._map:
            idx = len(self.styles)
            self._map[key] = idx
            self.styles.append(xml)
        return self._map[key]


def _build_highlights_xml(highlights: list[dict[str, Any]] | None) -> str:
    if not highlights:
        return ""
    items: list[str] = []
    for idx, hl in enumerate(highlights, 1):
        op_raw = str(hl.get("op", "<")).strip()
        op_code = OP_CODE_MAP.get(op_raw, op_raw if op_raw in OP_CODE_MAP.values() else None)
        if op_code is None:
            raise ValueError(f"不支持的高亮比较符: {op_raw!r}（可选 <, <=, >, >=, ==, !=）")
        val = hl.get("value", 0)
        if isinstance(val, bool):
            val_tag = f'<O t="B">\n{_cdata(str(val).lower())}</O>'
        elif isinstance(val, int):
            val_tag = f'<O t="I">\n{_cdata(str(val))}</O>'
        elif isinstance(val, float):
            val_tag = f'<O t="D">\n{_cdata(str(val))}</O>'
        else:
            val_tag = f"<O>\n{_cdata(str(val))}</O>"
        name = str(hl.get("name") or f"条件属性{idx}")
        actions: list[str] = []
        fg = _parse_color(hl.get("fg"))
        bg = _parse_color(hl.get("bg"))
        if fg is not None:
            actions.append(
                '<HighlightAction class="com.fr.report.cell.cellattr.highlight.ForegroundHighlightAction">\n'
                f'<Foreground color="{fg}"/>\n'
                "</HighlightAction>"
            )
        if bg is not None:
            actions.append(
                '<HighlightAction class="com.fr.report.cell.cellattr.highlight.BackgroundHighlightAction">\n'
                '<Scope val="1"/>\n'
                f'<Background name="ColorBackground" color="{bg}"/>\n'
                "</HighlightAction>"
            )
        if not actions:
            fg = _parse_color("#DC2626")
            actions.append(
                '<HighlightAction class="com.fr.report.cell.cellattr.highlight.ForegroundHighlightAction">\n'
                f'<Foreground color="{fg}"/>\n'
                "</HighlightAction>"
            )
        items.append(
            "<Highlight class=\"com.fr.report.cell.cellattr.highlight.DefaultHighlight\">\n"
            f"<Name>\n{_cdata(name)}</Name>\n"
            "<Condition class=\"com.fr.data.condition.ObjectCondition\">\n"
            f"<Compare op=\"{op_code}\">\n{val_tag}\n</Compare>\n"
            "</Condition>\n"
            + "\n".join(actions)
            + "\n</Highlight>"
        )
    return "<HighlightList>\n" + "\n".join(items) + "\n</HighlightList>"


def _build_hyperlinks_xml(hyperlinks: list[dict[str, Any]] | None) -> str:
    if not hyperlinks:
        return ""
    entries: list[str] = []
    for item in hyperlinks:
        name = xml_escape(str(item.get("name", "钻取详情")), {'"': "&quot;"})
        reportlet = str(item.get("reportlet", "")).strip()
        if not reportlet:
            raise ValueError(f"超链 '{name}' 缺少目标 reportlet 路径")
        if not reportlet.startswith("/"):
            reportlet = "/" + reportlet
        target = str(item.get("target", "_blank")).strip() or "_blank"
        show_pi = "true" if item.get("show_pi", True) else "false"
        is_dialog = target == "_dialog"
        w = int(item.get("width", 1280 if is_dialog else 900))
        h = int(item.get("height", 760 if is_dialog else 600))
        params_dict = item.get("params") or {}
        if params_dict:
            p_xml_list: list[str] = []
            for pk, pv in params_dict.items():
                pk_safe = xml_escape(str(pk).strip(), {'"': "&quot;"})
                pv_str = str(pv)
                if pv_str.startswith("="):
                    val_block = (
                        '<O t="XMLable" class="com.fr.base.Formula">\n'
                        f"<Attributes>\n{_cdata(pv_str)}</Attributes>\n</O>"
                    )
                else:
                    val_block = f"<O>\n{_cdata(pv_str)}</O>"
                p_xml_list.append(f'<Parameter>\n<Attributes name="{pk_safe}"/>\n{val_block}\n</Parameter>')
            params_xml = "<Parameters>\n" + "\n".join(p_xml_list) + "\n</Parameters>"
        else:
            params_xml = "<Parameters/>"

        dialog_block = ""
        if is_dialog:
            d_title = str(item.get("dialog_title", item.get("name", "")))
            dialog_block = (
                "\n<Attr>\n"
                '<DialogAttr class="com.fr.js.ReportletHyperlinkDialogAttr">\n'
                f"<O>\n{_cdata(d_title)}</O>\n"
                '<Location center="true"/>\n'
                "</DialogAttr>\n"
                "</Attr>"
            )

        # 严格禁止 </ReportletName> 后出现空行，否则 FineReport 11.x StAX 解析器报错
        entries.append(
            f'<NameJavaScript name="{name}">\n'
            '<JavaScript class="com.fr.js.ReportletHyperlink">\n'
            '<JavaScript class="com.fr.js.ReportletHyperlink">\n'
            f"{params_xml}\n"
            f"<TargetFrame>\n{_cdata(target)}</TargetFrame>\n"
            f'<Features width="{w}" height="{h}"/>\n'
            f'<ReportletName showPI="{show_pi}">\n{_cdata(reportlet)}</ReportletName>{dialog_block}\n'
            "</JavaScript>\n"
            "</JavaScript>\n"
            "</NameJavaScript>"
        )
    return "<NameJavaScriptGroup>\n" + "\n".join(entries) + "\n</NameJavaScriptGroup>"


def _build_cell_widget_xml(widget_spec: dict[str, Any] | str | None) -> str:
    if not widget_spec:
        return ""
    if isinstance(widget_spec, str):
        wt = widget_spec.lower().strip()
        spec: dict[str, Any] = {"type": wt}
    else:
        spec = widget_spec
        wt = str(spec.get("type", "text")).lower().strip()
    cls_map = {
        "text": "com.fr.form.ui.TextEditor",
        "number": "com.fr.form.ui.NumberEditor",
        "date": "com.fr.form.ui.DateEditor",
        "combo": "com.fr.form.ui.ComboBox",
    }
    w_cls = cls_map.get(wt)
    if not w_cls:
        raise ValueError(f"不支持的单元格填报控件类型: {wt!r}（可选 text/number/date/combo）")
    extra = "<DateAttr/>\n" if wt == "date" else ""
    return (
        f'<Widget class="{w_cls}">\n'
        "<WidgetAttr description=\"\">\n<PrivilegeControl/>\n</WidgetAttr>\n"
        f"{extra}<widgetValue/>\n"
        "</Widget>"
    )


def _check_cell(spec, datasets, *, editing=False):
    fields = {'coord', 'c', 'r', 'cs', 'rs', 'style', 'style_idx', 'text', 'formula', 'ds_col', 'mode', 'diagonal_header',
              'aggregation', 'highlights', 'hyperlinks', 'widget', 'expand', 'left_parent', 'top_parent'}
    extra = set(spec) - fields - ({'op', 'sheet', 'block', 'row'} if editing else set())
    if extra:
        raise ValueError('未知单元格字段 ' + ', '.join(sorted(extra)))
    if editing and not (fields - {'coord', 'c', 'r'}).intersection(spec) and ':' not in spec.get('coord', ''):
        raise ValueError('请指定需要修改的单元格属性')
    if sum(k in spec for k in ('text', 'formula', 'ds_col', 'diagonal_header')) > 1:
        raise InputIssue('text/formula/ds_col/diagonal_header 只能指定一个')
    if 'diagonal_header' in spec:
        units.diagonal(spec['diagonal_header'])
        if 'mode' in spec or 'aggregation' in spec:
            raise InputIssue('diagonal_header 不支持 mode 或 aggregation')
    if 'style' in spec and 'style_idx' in spec:
        raise InputIssue('style 和 style_idx 只能指定一个')
    if 'mode' in spec and spec['mode'] not in ('list', 'group', 'summary'):
        raise InputIssue('mode 取值为 list/group/summary')
    if ('mode' in spec or 'aggregation' in spec) and 'ds_col' not in spec:
        if not editing or 'text' in spec or 'formula' in spec:
            raise ValueError('mode/aggregation 需要已有数据列或显式 ds_col')
    if 'aggregation' in spec:
        if not isinstance(spec['aggregation'], str) or spec['aggregation'] not in AGGREGATIONS:
            raise InputIssue('aggregation 需为 sum/count/average/min/max')
        if spec.get('mode') not in (None, 'summary'):
            raise InputIssue('aggregation 只适用于 summary 模式')
    if str(spec.get('expand', 'none')).lower().strip() not in ('none', 'vertical', 'horizontal', 'v', 'h', '0', '1'):
        raise ValueError('expand 需为 none/vertical/horizontal')
    if 'ds_col' in spec:
        name, _ = split_binding(spec['ds_col'])
        if name not in datasets:
            raise ValueError(f'模板不存在数据集 {name}')


def _build_cell_xml(spec: dict[str, Any], reg: StyleRegistry) -> str:
    c, r, cs, rs = _parse_coord_or_range(spec)
    style_idx = int(spec["style_idx"]) if "style_idx" in spec else reg.register(spec.get("style"))

    attrs = [f'c="{c}"', f'r="{r}"']
    if cs > 1:
        attrs.append(f'cs="{cs}"')
    if rs > 1:
        attrs.append(f'rs="{rs}"')
    attrs.append(f's="{style_idx}"')

    parts = [f'<C {" ".join(attrs)}>']

    formula = spec.get("formula")
    ds_col = spec.get("ds_col")
    text = spec.get("text")

    if formula is not None:
        f_str = str(formula).strip()
        if not f_str.startswith("="):
            f_str = "=" + f_str
        parts.append('<O t="XMLable" class="com.fr.base.Formula">')
        parts.append(f"<Attributes>\n{_cdata(f_str)}</Attributes>")
        parts.append("</O>")
    elif ds_col is not None:
        parts.append(XML.tostring(build_ds_column(spec), encoding='unicode'))
    elif 'diagonal_header' in spec:
        parts.append(XML.tostring(units.diagonal(spec['diagonal_header']), encoding='unicode'))
    elif text is not None:
        parts.append(f"<O>\n{_cdata(str(text))}</O>")

    parts.append("<PrivilegeControl/>")
    hl_xml = _build_highlights_xml(spec.get("highlights"))
    if hl_xml:
        parts.append(hl_xml)
    link_xml = _build_hyperlinks_xml(spec.get("hyperlinks"))
    if link_xml:
        parts.append(link_xml)
    widget_xml = _build_cell_widget_xml(spec.get("widget"))
    if widget_xml:
        parts.append(widget_xml)

    exp_raw = str(spec.get("expand", "none")).lower().strip()
    exp_attrs: list[str] = []
    if exp_raw in ("vertical", "v", "0"):
        exp_attrs.append('dir="0"')
    elif exp_raw in ("horizontal", "h", "1"):
        exp_attrs.append('dir="1"')

    lp = spec.get("left_parent")
    if lp is not None:
        lp_s = str(lp).strip()
        if lp_s.lower() == "none":
            exp_attrs.append('leftParentDefault="false"')
        elif lp_s.lower() != "default" and lp_s:
            parse_a1(lp_s)
            exp_attrs.append('leftParentDefault="false"')
            exp_attrs.append(f'left="{lp_s.upper()}"')

    tp = spec.get("top_parent")
    if tp is not None:
        tp_s = str(tp).strip()
        if tp_s.lower() == "none":
            exp_attrs.append('upParentDefault="false"')
        elif tp_s.lower() != "default" and tp_s:
            parse_a1(tp_s)
            exp_attrs.append('upParentDefault="false"')
            exp_attrs.append(f'up="{tp_s.upper()}"')

    parts.append(f'<Expand {" ".join(exp_attrs)}/>' if exp_attrs else "<Expand/>")
    parts.append("</C>")
    return "\n".join(parts)


def _node_depth(node: Any) -> int:
    if isinstance(node, dict) and node.get("children"):
        return 1 + max(_node_depth(ch) for ch in node["children"])
    return 1


def _node_leaf_count(node: Any) -> int:
    if isinstance(node, dict) and node.get("children"):
        return sum(_node_leaf_count(ch) for ch in node["children"])
    return 1


def _expand_header_tree(
    header_tree: dict[str, Any],
    col_widths_map: dict[int, int],
) -> list[dict[str, Any]]:
    start_row = max(1, int(header_tree.get("start_row", 1))) - 1
    start_col = _col_letter_to_idx(str(header_tree.get("start_col", "A")))
    nodes = header_tree.get("nodes") or []
    if not nodes:
        return []
    max_depth = max(_node_depth(n) for n in nodes)
    base_style = dict(header_tree.get("default_style") or {})
    base_style.setdefault("bold", True)
    base_style.setdefault("align", "center")
    base_style.setdefault("bg", "#DEDEDE")
    base_style.setdefault("border", True)

    out_cells: list[dict[str, Any]] = []

    def _walk(node_list: list[Any], cur_col: int, depth_offset: int, parent_bg: Any) -> int:
        c = cur_col
        for item in node_list:
            if isinstance(item, str):
                node_obj: dict[str, Any] = {"title": item}
            elif isinstance(item, dict):
                node_obj = item
            else:
                raise ValueError(f"header_tree 节点必须为字符串或字典: {item!r}")

            title = str(node_obj.get("title", ""))
            children = node_obj.get("children") or []
            cs = _node_leaf_count(node_obj)
            bg = node_obj.get("bg", parent_bg)
            st = dict(base_style)
            if bg is not None:
                st["bg"] = bg
            if "fg" in node_obj:
                st["fg"] = node_obj["fg"]
            if "style" in node_obj and isinstance(node_obj["style"], dict):
                st.update(node_obj["style"])

            if children:
                out_cells.append(
                    {"c": c, "r": start_row + depth_offset, "cs": cs, "rs": 1, "text": title, "style": st}
                )
                _walk(children, c, depth_offset + 1, bg)
            else:
                rs = max_depth - depth_offset
                out_cells.append(
                    {"c": c, "r": start_row + depth_offset, "cs": 1, "rs": rs, "text": title, "style": st}
                )
                if "width" in node_obj and c not in col_widths_map:
                    col_widths_map[c] = units.length(node_obj["width"], 'ch', field='header_tree.width')
            c += cs
        return c

    _walk(nodes, start_col, 0, base_style.get("bg"))
    return out_cells


def _clear_dependents(name, targets):
    lines = "\n".join(
        f'var w_{idx} = _g().getParameterContainer().getWidgetByName("{t}");\nif (w_{idx}) {{ w_{idx}.setValue(""); }}'
        for idx, t in enumerate(targets)
    )
    return f"// 事件类型：stopedit | 位置：{name}（cpt）\n{lines}"



def _build_param_panel_xml(
    param_panel: dict[str, Any] | None,
    inferred_param_defaults: dict[str, str],
    settings: Settings,
) -> tuple[str, str]:
    """构建自动对齐的参数面板与模板级 <Parameter> 列表；返回 (ReportParameterAttr_xml, error_msg)。"""
    if not param_panel and not inferred_param_defaults:
        return "", ""

    panel = param_panel or {}
    rows = panel.get("rows")
    if rows is None:
        # 从推断参数自动生成 3 列一行的默认文本控件
        flat_widgets = [
            {"name": k, "label": k, "type": "text", "default": v}
            for k, v in inferred_param_defaults.items()
        ]
        rows = [flat_widgets[i : i + 3] for i in range(0, len(flat_widgets), 3)]

    if not rows:
        return "", ""

    submit_label = str(panel.get("submit_label", "查询"))
    delay_playing = "true" if panel.get("delay_playing", False) else "false"
    row_h = 26
    v_gap = 10
    top_pad = 12
    left_pad = 16
    lbl_w = 92
    col_gap = 20

    # 为每一列计算最大控件宽度以保证多行竖向严格对齐
    max_cols = max((len(r) for r in rows), default=0)
    col_widget_widths: list[int] = [150] * max_cols
    for row in rows:
        for ci, w in enumerate(row):
            wt = str(w.get("type", "text")).lower().strip()
            default_w = 180 if wt in ("combo_checkbox", "combo") else 148
            col_widget_widths[ci] = max(col_widget_widths[ci], int(w.get("width", default_w)))

    col_x_starts: list[int] = []
    cur_x = left_pad
    for ci in range(max_cols):
        col_x_starts.append(cur_x)
        cur_x += lbl_w + 4 + col_widget_widths[ci] + col_gap

    panel_height = max(60, top_pad * 2 + len(rows) * row_h + max(0, len(rows) - 1) * v_gap)
    submit_x = cur_x + 4
    submit_y = max(12, (panel_height - 30) // 2)
    design_width = max(960, submit_x + 110)

    bounds_widgets: list[str] = []
    mobile_widgets: list[str] = []
    tag_map: list[str] = []
    tpl_params: list[str] = []
    seen_param_names: set[str] = set()

    for ri, row in enumerate(rows):
        y = top_pad + ri * (row_h + v_gap)
        for ci, w in enumerate(row):
            name = str(w.get("name", "")).strip()
            if not name:
                raise ValueError(f"param_panel 第 {ri + 1} 行第 {ci + 1} 个控件缺少 name")
            wt = str(w.get("type", "text")).lower().strip()
            label = str(w.get("label", name)).strip()
            lbl_text = label if label.endswith((":", "：")) else f"{label}:"
            default_val = str(w.get("default", inferred_param_defaults.get(name, "")))
            wx = col_x_starts[ci]
            ww = col_widget_widths[ci]

            # Label
            safe_lname = xml_escape(f"L_{name}", {'"': "&quot;"})
            safe_wname = xml_escape(name, {'"': "&quot;"})
            safe_ltitle = xml_escape(lbl_text, {'"': "&quot;"})
            bounds_widgets.append(
                "<Widget class=\"com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget\">\n"
                "<InnerWidget class=\"com.fr.form.ui.Label\">\n"
                f'<WidgetName name="{safe_lname}"/>\n'
                "<WidgetAttr description=\"\">\n<PrivilegeControl/>\n</WidgetAttr>\n"
                f"<widgetValue>\n<O>\n{_cdata(lbl_text)}</O>\n</widgetValue>\n"
                '<LabelAttr verticalcenter="true" textalign="4" autoline="true"/>\n'
                '<FRFont name="Microsoft YaHei UI" style="0" size="72"/>\n'
                '<border style="0"><color><FineColor color="-723724" hor="-1" ver="-1"/></color></border>\n'
                "</InnerWidget>\n"
                f'<BoundsAttr x="{wx}" y="{y}" width="{lbl_w}" height="{row_h}"/>\n'
                "</Widget>"
            )

            # JS listeners
            listeners_xml: list[str] = []
            js_snippets: list[str] = []
            clear_targets = w.get("clear_on_change") or []
            if isinstance(clear_targets, str):
                clear_targets = [clear_targets]
            if clear_targets:
                js_snippets.append(_clear_dependents(name, clear_targets))

            validate_after = w.get("validate_after")
            if validate_after:
                js_snippets.append(
                    f"// 事件类型：stopedit | 位置：{name}（cpt）\n"
                    f'var s = _g().getParameterContainer().getWidgetByName("{validate_after}");\n'
                    "var e = this.getValue();\n"
                    "if (s && s.getValue() && e && e < s.getValue()) {\n"
                    '  FR.Msg.toast("结束日期不能早于起始日期");\n'
                    "  this.reset();\n"
                    "}"
                )

            if js_snippets:
                combined_js = "\n".join(js_snippets)
                gate = run_js_gate(combined_js, settings=settings)
                if not gate["passed"]:
                    raise ValueError(f"参数控件 {name} 自动生成 JS 门禁失败: {gate}")
                listeners_xml.append(
                    '<Listener event="stopedit">\n'
                    '<JavaScript class="com.fr.js.JavaScriptImpl">\n'
                    "<Parameters/>\n"
                    f"<Content>\n{_cdata(combined_js)}</Content>\n"
                    "</JavaScript>\n"
                    "</Listener>"
                )

            # Dictionary (for combo / combo_checkbox)
            dict_xml = ""
            if wt in ("combo", "combo_checkbox"):
                ds_dict = str(w.get("dataset", "")).strip()
                key_col = xml_escape(str(w.get("key_col", w.get("key", ""))).strip(), {'"': "&quot;"})
                val_col = xml_escape(str(w.get("value_col", w.get("value", key_col))).strip(), {'"': "&quot;"})
                if ds_dict and key_col:
                    dict_xml = (
                        '<Dictionary class="com.fr.data.impl.TableDataDictionary">\n'
                        f'<FormulaDictAttr kiName="{key_col}" viName="{val_col}"/>\n'
                        "<TableDataDictAttr>\n"
                        '<TableData class="com.fr.data.impl.NameTableData">\n'
                        f"<Name>\n{_cdata(ds_dict)}</Name>\n"
                        "</TableData>\n"
                        "</TableDataDictAttr>\n"
                        "</Dictionary>"
                    )

            if wt == "date":
                w_cls = "com.fr.form.ui.DateEditor"
                ms = _date_str_to_ms(default_val) if default_val else ""
                val_xml = f'<widgetValue>\n<O t="Date">\n{_cdata(ms)}</O>\n</widgetValue>' if ms else f"<widgetValue>\n<O>\n{_cdata('')}</O>\n</widgetValue>"
                tpl_o = f'<O t="Date">\n{_cdata(ms)}</O>' if ms else f"<O>\n{_cdata('')}</O>"
                extra = "<DateAttr/>"
            elif wt == "combo_checkbox":
                w_cls = "com.fr.form.ui.ComboCheckBox"
                val_xml = f"<widgetValue>\n<O>\n{_cdata(default_val)}</O>\n</widgetValue>"
                tpl_o = f"<O>\n{_cdata(default_val)}</O>"
                extra = '<RAAttr isArray="false"/>'
            elif wt == "combo":
                w_cls = "com.fr.form.ui.ComboBox"
                val_xml = f"<widgetValue>\n<O>\n{_cdata(default_val)}</O>\n</widgetValue>"
                tpl_o = f"<O>\n{_cdata(default_val)}</O>"
                extra = ""
            elif wt == "text":
                w_cls = "com.fr.form.ui.TextEditor"
                val_xml = f"<widgetValue>\n<O>\n{_cdata(default_val)}</O>\n</widgetValue>"
                tpl_o = f"<O>\n{_cdata(default_val)}</O>"
                extra = ""
            else:
                raise ValueError(f"不支持的参数控件类型: {wt!r}（可选 text/date/combo/combo_checkbox）")

            inner_parts = [f'<InnerWidget class="{w_cls}">']
            inner_parts.extend(listeners_xml)
            inner_parts.append(f'<WidgetName name="{safe_wname}"/>')
            inner_parts.append(f'<LabelName name="{safe_ltitle}"/>')
            inner_parts.append('<WidgetAttr description="">\n<PrivilegeControl/>\n</WidgetAttr>')
            if wt == "date":
                inner_parts.append(extra)
                if dict_xml:
                    inner_parts.append(dict_xml)
                inner_parts.append(val_xml)
            else:
                if dict_xml:
                    inner_parts.append(dict_xml)
                inner_parts.append(val_xml)
                if extra:
                    inner_parts.append(extra)
            inner_parts.append("</InnerWidget>")

            bounds_widgets.append(
                "<Widget class=\"com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget\">\n"
                + "\n".join(inner_parts)
                + f'\n<BoundsAttr x="{wx + lbl_w + 4}" y="{y}" width="{ww}" height="{row_h}"/>\n'
                "</Widget>"
            )
            mobile_widgets.append(f'<Widget widgetName="{safe_wname}"/>')
            tag_map.append(f'<NameTag name="{safe_wname}" tag="{safe_ltitle}"/>')
            if name not in seen_param_names:
                seen_param_names.add(name)
                tpl_params.append(f'<Parameter>\n<Attributes name="{safe_wname}"/>\n{tpl_o}\n</Parameter>')

    # 补齐数据集里声明了但未出现在 param_panel 的默认参数
    for k, v in inferred_param_defaults.items():
        if k not in seen_param_names:
            sk = xml_escape(k, {'"': "&quot;"})
            tpl_params.append(f'<Parameter>\n<Attributes name="{sk}"/>\n<O>\n{_cdata(v)}</O>\n</Parameter>')

    submit_widget = (
        '<Widget class="com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget">\n'
        '<InnerWidget class="com.fr.form.parameter.FormSubmitButton">\n'
        '<WidgetName name="formSubmit0"/>\n'
        '<WidgetAttr description="">\n<PrivilegeControl/>\n</WidgetAttr>\n'
        f"<Text>\n{_cdata(submit_label)}</Text>\n"
        f"<Hotkeys>\n{_cdata('enter')}</Hotkeys>\n"
        "</InnerWidget>\n"
        f'<BoundsAttr x="{submit_x}" y="{submit_y}" width="92" height="30"/>\n'
        "</Widget>"
    )
    mobile_widgets.append('<Widget widgetName="formSubmit0"/>')

    rpa_xml = (
        "\n<ReportParameterAttr>\n"
        f'<Attributes showWindow="true" delayPlaying="{delay_playing}" windowPosition="1" align="0" useParamsTemplate="true" currentIndex="0"/>\n'
        f"<PWTitle>\n{_cdata('参数')}</PWTitle>\n"
        '<ParameterUI class="com.fr.form.main.parameter.FormParameterUI">\n'
        "<Parameters/>\n"
        '<Layout class="com.fr.form.ui.container.WParameterLayout">\n'
        '<WidgetName name="para"/>\n'
        '<WidgetAttr description="">\n<PrivilegeControl/>\n</WidgetAttr>\n'
        '<Margin top="0" left="0" bottom="0" right="0"/>\n'
        '<Border><border style="0" borderRadius="0" type="0" borderStyle="0"><color><FineColor color="-723724" hor="-1" ver="-1"/></color></border></Border>\n'
        '<Background name="ColorBackground"><color><FineColor color="-526086" hor="-1" ver="-1"/></color></Background>\n'
        '<LCAttr vgap="0" hgap="0" compInterval="0"/>\n'
        + "\n".join(bounds_widgets)
        + "\n"
        + submit_widget
        + "\n<ShowBookmarks showBookmarks=\"false\"/>\n"
        "<Sorted sorted=\"false\"/>\n"
        "<MobileWidgetList>\n"
        + "\n".join(mobile_widgets)
        + "\n</MobileWidgetList>\n"
        "<FrozenWidgets/>\n"
        "<Display display=\"true\"/>\n"
        f'<DelayDisplayContent delay="{delay_playing}"/>\n'
        "<UseParamsTemplate use=\"true\"/>\n"
        "<Position position=\"0\"/>\n"
        f'<Design_Width design_width="{design_width}"/>\n'
        "<WidgetNameTagMap>\n"
        + "\n".join(tag_map)
        + "\n</WidgetNameTagMap>\n"
        "</Layout>\n"
        f'<DesignAttr width="{design_width}" height="{panel_height}"/>\n'
        "</ParameterUI>\n"
        + "\n".join(tpl_params)
        + "\n</ReportParameterAttr>"
    )
    return rpa_xml, ""


def _parse_range_pair(span_str: str, is_col: bool = False) -> tuple[int, int]:
    s = span_str.strip()
    if ":" in s:
        a, b = s.split(":", 1)
    else:
        a, b = s, s
    if is_col:
        first, last = _col_letter_to_idx(a), _col_letter_to_idx(b)
    else:
        first, last = int(a)-1, int(b)-1
    if not 0 <= first <= last <= 100000:
        raise InputIssue('重复范围必须按升序，行号从 1 开始')
    return first, last


def _check_build_cell(item, datasets, path):
    try:
        _parse_coord_or_range(item)
    except (TypeError, ValueError, OverflowError):
        raise InputIssue(f"{path}.coord 应为 A1 坐标或区域，也可传从 0 开始的 c、r") from None
    try:
        _check_cell(item, datasets)
    except InputIssue as exc:
        raise InputIssue(f'{path}.{exc}' + coord_hint(item)) from None
    except ValueError:
        if "ds_col" in item:
            try:
                name, _ = split_binding(item["ds_col"])
            except ValueError:
                raise InputIssue(f'{path}.ds_col 请传 "ds1.CLASSNO" 或包含 ds、col 的对象') from None
            if name not in datasets:
                raise InputIssue(f"{path}.ds_col 引用了未在 spec.datasets 声明的数据集") from None
        if sum(k in item for k in ("text", "formula", "ds_col")) > 1:
            raise InputIssue(f"{path} 只能指定 text、formula、ds_col 之一") from None
        if "mode" in item or "aggregation" in item:
            raise InputIssue(f"{path} 数据列需绑定 ds_col，mode 可选 group/list/summary，"
                             "aggregation 仅适用于汇总") from None
        raise InputIssue(f"{path} 存在无效字段。请核对 coord、text/formula/ds_col、style、expand 与父格") from None


def coord_hint(item):
    value = item.get("coord")
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z]{1,3}[1-9][0-9]{0,5}(:[A-Za-z]{1,3}[1-9][0-9]{0,5})?", value):
        return f"（{value.upper()}）"
    return ""


def check_build_shape(spec):
    """Check proposed calls without running SQL gates or touching a template."""
    parsed = normalize_build(spec)
    _dimension_map(parsed.get('col_widths', {}), True)
    _dimension_map(parsed.get('row_heights', {}), False)
    units.paper_config(parsed.get('page') or {}, building=True)
    datasets = {ds["name"] for ds in parsed["datasets"]}
    for i, item in enumerate(parsed["cells"]):
        path = f"spec.cells[{i}]"
        _check_build_cell(item, datasets, path)
        if "style" in item:
            try:
                _style_xml(item["style"])
            except InputIssue as exc:
                raise InputIssue(f"{path}.{exc}" + coord_hint(item)) from None
            except (ValueError, TypeError, AttributeError, OverflowError):
                raise InputIssue(f"{path}.style 请核对颜色、字体、对齐和边框字段") from None


def build_cpt_from_spec(
    dst: Path,
    spec: dict[str, Any],
    *,
    settings: Settings | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """根据通用语义 Spec（datasets + header_tree + cells + param_panel + page）生成 FineReport 11.x .cpt。"""
    if dst.exists():
        raise FileExistsError(f"目标文件已存在，严禁覆盖旧版: {dst}")

    cfg = settings or Settings.load()
    if dst.suffix.lower() != '.cpt':
        raise ValueError('普通报表必须以 .cpt 结尾')
    spec = normalize_build(spec)
    datasets_spec = spec["datasets"]
    datasets = {str(d.get('name', '')).strip() for d in datasets_spec}

    # 1. SQL 门禁预检 + 构建 <TableDataMap>
    td_blocks: list[str] = []
    inferred_param_defaults: dict[str, str] = {}
    for ds in datasets_spec:
        ds_name = str(ds.get("name", "")).strip()
        sql = format_dataset_sql(str(ds.get("sql", "")).strip())
        db_name = str(ds.get("database_name", "FRDemo")).strip()

        raw_params = ds.get("params")
        if raw_params is None:
            param_names = [p for p in _extract_sql_params(sql) if not p.startswith("fine_")]
            param_objs = [{"name": p, "default": ""} for p in param_names]
        else:
            param_objs = raw_params
            param_names = [p["name"] for p in param_objs]

        gate = run_sql_gate(
            sql,
            params=param_names or None,
            mode="dataset",
            allow_placeholders=bool(ds.get("allow_placeholders", False)),
            settings=cfg,
        )
        if not gate["passed"]:
            return {
                "ok": False,
                "blocked_by_gate": True,
                "dataset": ds_name,
                "gate": {
                    "passed": False,
                    "fail_count": gate["fail_count"],
                    "issues": [c for c in gate["checks"] if c["level"] in ("FAIL", "WARN")],
                },
                "next_action": f"修复数据集 {ds_name} 的 SQL FAIL 项后重新调用 fr_build_cpt",
            }

        for p in param_objs:
            inferred_param_defaults.setdefault(p["name"], p["default"])

        if param_objs:
            quote_escape = {'"': '&quot;'}
            p_xml = "<Parameters>\n" + "\n".join(
                f'<Parameter>\n<Attributes name="{xml_escape(p["name"], quote_escape)}"/>\n<O>\n{_cdata(p["default"])}</O>\n</Parameter>'
                for p in param_objs
            ) + "\n</Parameters>"
        else:
            p_xml = "<Parameters/>"

        safe_ds = xml_escape(ds_name, {'"': "&quot;"})
        td_blocks.append(
            f'<TableData name="{safe_ds}" class="com.fr.data.impl.DBTableData">\n'
            '<Desensitizations desensitizeOpen="false"/>\n'
            f"{p_xml}\n"
            '<Attributes maxMemRowCount="-1"/>\n'
            '<Connection class="com.fr.data.impl.NameDatabaseConnection">\n'
            f"<DatabaseName>\n{_cdata(db_name)}</DatabaseName>\n"
            "</Connection>\n"
            f"<Query>\n{_cdata(sql)}</Query>\n"
            f"<PageQuery>\n{_cdata('')}</PageQuery>\n"
            "</TableData>"
        )

    # 2. 收集列宽 & 展开 header_tree + cells
    col_widths_map = _dimension_map(spec.get("col_widths", {}), True)

    all_cell_specs: list[dict[str, Any]] = []
    header_tree = spec.get("header_tree")
    if header_tree:
        all_cell_specs.extend(_expand_header_tree(header_tree, col_widths_map))
    header_count = len(all_cell_specs)
    all_cell_specs.extend(spec["cells"])

    if not all_cell_specs and not spec.get('charts'):
        raise ValueError("spec 至少需提供 header_tree、cells 或 charts")

    reg = StyleRegistry()
    cell_xmls = []
    for n, item in enumerate(all_cell_specs):
        path = "spec.header_tree" if n < header_count else f"spec.cells[{n-header_count}]"
        _check_build_cell(item, datasets, path)
        try:
            if 'style_idx' in item and not 0 <= int(item['style_idx']) < len(reg.styles):
                raise InputIssue("style_idx 超出已有样式范围")
            cell_xmls.append(_build_cell_xml(item, reg))
        except InputIssue as exc:
            raise InputIssue(f"{path}.{exc}" + coord_hint(item)) from None
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise InputIssue(f"{path} 请检查 coord、style 和内容。text/formula/ds_col/diagonal_header 四选一，"
                             "数据列需引用已声明的数据集，mode 为 group/list/summary") from exc

    # 计算总行列范围
    max_col = max([0] + list(col_widths_map.keys()))
    max_row = 0
    for cs_item in all_cell_specs + (spec.get('charts') or []):
        c0, r0, cs, rs = _parse_coord_or_range(cs_item)
        max_col = max(max_col, c0 + cs - 1)
        max_row = max(max_row, r0 + rs - 1)

    col_w_list = [col_widths_map.get(i, DEFAULT_COL_WIDTH_EMU) for i in range(max_col + 1)]
    col_widths_str = ",".join(str(w) for w in col_w_list)

    row_h_map = _dimension_map(spec.get("row_heights", {}), False)
    max_row = max(max_row, max(row_h_map, default=0))
    row_heights_str = ",".join(str(row_h_map.get(r, DEFAULT_ROW_HEIGHT_EMU)) for r in range(max_row + 1))

    # 3. 页面布局（冻结、重复表头、自适应纸张）
    page = spec.get("page") or {}
    freeze = str(page.get("freeze", "")).strip()
    repeat_rows = str(page.get("repeat_rows", "")).strip()
    repeat_cols = str(page.get("repeat_cols", "")).strip()

    hr_xml = "<HR/>"
    hc_xml = "<HC/>"
    upfcr_row = "false"
    upfcr_col = "false"

    if freeze:
        fc, fr = parse_a1(freeze)
        freeze = to_a1(fc, fr)
        if fr > 0 and not repeat_rows:
            hr_xml = f'<HR F="0" T="{fr - 1}"/>'
        if fc > 0 and not repeat_cols:
            hc_xml = f'<HC F="0" T="{fc - 1}"/>'
        upfcr_row = "true" if fr > 0 else "false"
        upfcr_col = "true" if fc > 0 else "false"

    if repeat_rows:
        r1, r2 = _parse_range_pair(repeat_rows, is_col=False)
        hr_xml = f'<HR F="{r1}" T="{r2}"/>'
    if repeat_cols:
        c1, c2 = _parse_range_pair(repeat_cols, is_col=True)
        hc_xml = f'<HC F="{c1}" T="{c2}"/>'

    freeze_tag = f'<FrozenColumnRow columnrow="{freeze}"/>\n' if freeze else ""
    total_col_emu = sum(w for w in col_w_list if w > 0)
    paper = units.paper_config(page, building=True, design_width=total_col_emu)
    paper_xml = XML.tostring(paper, encoding='unicode')

    # 4. 参数面板
    param_attr_xml, _ = _build_param_panel_xml(spec.get("param_panel"), inferred_param_defaults, cfg)

    tpl_id = str(uuid.uuid4())
    fork_id = str(uuid.uuid4())
    sheet_name = xml_escape(str(spec.get("sheet_name", "sheet1")), {'"': "&quot;"})

    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<WorkBook xmlVersion="20211223" releaseVersion="{cfg.release_version}">\n'
        "<TableDataMap>\n"
        + "\n".join(td_blocks)
        + "\n</TableDataMap>\n"
        "<ElementCaseMobileAttr>\n"
        '<ElementCaseMobileAttrProvider horizontal="1" vertical="1" zoom="true" refresh="false" isUseHTML="false" isMobileCanvasSize="false" appearRefresh="false" allowFullScreen="false" allowDoubleClickOrZoom="true" functionalWhenUnactivated="false"/>\n'
        "</ElementCaseMobileAttr>\n"
        f'<Report class="com.fr.report.worksheet.WorkSheet" name="{sheet_name}">\n'
        "<ReportPageAttr>\n"
        f"{hr_xml}\n<FR/>\n{hc_xml}\n<FC/>\n"
        f'<UPFCR COLUMN="{upfcr_col}" ROW="{upfcr_row}"/>\n'
        "</ReportPageAttr>\n"
        "<ColumnPrivilegeControl/>\n<RowPrivilegeControl/>\n"
        f"<RowHeight defaultValue=\"{DEFAULT_ROW_HEIGHT_EMU}\">\n{_cdata(row_heights_str)}</RowHeight>\n"
        f"<ColumnWidth defaultValue=\"{DEFAULT_COL_WIDTH_EMU}\">\n{_cdata(col_widths_str)}</ColumnWidth>\n"
        "<CellElementList>\n"
        + "\n".join(cell_xmls)
        + "\n</CellElementList>\n"
        "<ReportAttrSet>\n"
        '<ReportSettings headerHeight="0" footerHeight="0">\n'
        f"{freeze_tag}"
        f"{paper_xml}\n"
        '<Background name="ColorBackground"><color><FineColor color="-1" hor="-1" ver="-1"/></color></Background>\n'
        "</ReportSettings>\n"
        '<Header reportPageType="0"><Background name="NullBackground"/><LeftList/><CenterList/><RightList/></Header>\n'
        '<Footer reportPageType="0"><Background name="NullBackground"/><LeftList/><CenterList/><RightList/></Footer>\n'
        "</ReportAttrSet>\n"
        "<PrivilegeControl/>\n"
        "</Report>"
        + param_attr_xml
        + "\n<StyleList>\n"
        + "\n".join(reg.styles)
        + "\n</StyleList>\n"
        "<DesensitizationList/>\n"
        '<DesignerVersion DesignerVersion="LAA"/>\n'
        '<PreviewType PreviewType="0"/>\n'
        '<TemplateThemeAttrMark class="com.fr.base.iofile.attr.TemplateThemeAttrMark">\n'
        '<TemplateThemeAttrMark name="经典浅灰" dark="false"/>\n'
        "</TemplateThemeAttrMark>\n"
        f'<ForkIdAttrMark class="com.fr.base.iofile.attr.ForkIdAttrMark"><ForkIdAttrMark forkId="{fork_id}"/></ForkIdAttrMark>\n'
        f'<TemplateIdAttMark class="com.fr.base.iofile.attr.TemplateIdAttrMark"><TemplateIdAttMark TemplateId="{tpl_id}"/></TemplateIdAttMark>\n'
        "</WorkBook>\n"
    )

    if spec.get('charts'):
        book = parse_xml(xml_text)
        for chart in spec['charts']:
            blocked = _chart(book, book.find('Report/CellElementList'), chart, cfg, dst, dst)
            if blocked:
                return blocked
        xml_text = dump_xml(book).decode('utf8')
    root_parsed = parse_xml(xml_text)
    warnings = []
    for index, item in enumerate(all_cell_specs):
        if 'ds_col' not in item:
            continue
        valid, _ = validate_binding(root_parsed, *split_binding(item['ds_col']))
        if not valid:
            path = "spec.header_tree" if index < header_count else f"spec.cells[{index-header_count}]"
            raise InputIssue(f"{path}.ds_col{coord_hint(item)} 未匹配数据集输出字段。请核对 SELECT 别名和数据列绑定")
        if item.get('mode') == 'summary' and 'aggregation' not in item:
            warnings.append(DEFAULT_SUM)
    semantics = check_xml_semantics(xml_text, root_parsed, reportlets_dir=cfg.reportlets_dir)
    if not semantics["passed"]:
        return {
            "ok": False,
            "blocked_by_semantics": True,
            "semantics": semantics,
            "next_action": "请根据 semantics.issues 修复坐标重叠或无效父格后重试",
        }

    layout_report = audit_pagination(root_parsed)
    warnings.extend(i['detail'] for i in layout_report['issues'] if i['code'] != 'PG05')
    hygiene = _write_lf_utf8(dst, xml_text, dry_run=True) if dry_run else _write_lf_utf8(dst, xml_text)
    return {
        "ok": True,
        "pagination": layout_report,
        "bytes_written": 0 if dry_run else dst.stat().st_size,
        "dry_run": dry_run,
        "warnings": list(dict.fromkeys(warnings)),
        "datasets": [d["name"] for d in datasets_spec],
        "cell_count": len(root_parsed.findall("Report/CellElementList/C")),
        "style_count": len(reg.styles),
        "grid_bounds": {"rows": max_row + 1, "cols": max_col + 1},
        "hygiene": hygiene,
        "semantics": semantics,
        "next_action": "试跑通过，未写文件" if dry_run else "建议运行 fr_preview_check(format='csv') 校验实时计算与零异常单元格",
    }


def _extract_style_summary(st_el: ET.Element) -> dict[str, Any]:
    info: dict[str, Any] = {}
    fmt_el = st_el.find("Format")
    if fmt_el is not None and fmt_el.text:
        info["format"] = fmt_el.text.strip()
    font_el = st_el.find("FRFont")
    if font_el is not None and font_el.get('size','').isdigit():
        info['font_size_pt'] = int(font_el.get('size')) / units.FONT_SCALE
    if font_el is not None and font_el.attrib.get("style") == "1":
        info["bold"] = True
    return info


def inspect_grid(
    path: Path,
    *,
    row_start: int = 1,
    row_end: int = 40,
    col_start: str = "A",
    col_end: str = "Z",
    sheet: str | None = None,
    block: int = 0,
) -> dict[str, Any]:
    """将现有 .cpt 的网格、公式、字段绑定、父子格与页面设置解析为紧凑 JSON。"""
    from .publication import checkpoint
    checkpoint()
    root = parse_xml(path.read_bytes())

    c_start = _col_letter_to_idx(col_start)
    c_end = _col_letter_to_idx(col_end)
    r_start = max(0, row_start - 1)
    r_end = max(r_start, row_end - 1)

    style_map: dict[str, dict[str, Any]] = {}
    for idx, st_el in enumerate(root.findall("./StyleList/Style")):
        style_map[str(idx)] = _extract_style_summary(st_el)

    rpt = _sheet(root, sheet)
    if rpt is None:
        return {"file": path.name, "error": "模板不是普通 .cpt 网格报表（未找到 <Report> 节点）"}

    grid = _grid(rpt, block)
    cw_el = grid.find("ColumnWidth")
    widths = [int(x.strip()) for x in (cw_el.text or "").split(",") if x.strip()] if cw_el is not None else []
    rh_el = grid.find("RowHeight")
    heights = [int(x.strip()) for x in (rh_el.text or "").split(",") if x.strip()] if rh_el is not None else []

    ps_el = rpt.find("./ReportAttrSet/ReportSettings/PaperSetting/PaperSize")
    fcr_el = rpt.find("./ReportAttrSet/ReportSettings/FrozenColumnRow")
    hr_el = grid.find("./ReportPageAttr/HR")
    hc_el = grid.find("./ReportPageAttr/HC")

    cel = grid.find("CellElementList")
    max_c, max_r = 0, 0
    cells_out: list[dict[str, Any]] = []
    if cel is not None:
        for cell_index, c_el in enumerate(cel.findall("C")):
            if cell_index % 256 == 0:
                checkpoint()
            c0 = int(c_el.attrib.get("c", "0"))
            r0 = int(c_el.attrib.get("r", "0"))
            cs = int(c_el.attrib.get("cs", "1"))
            rs = int(c_el.attrib.get("rs", "1"))
            max_c = max(max_c, c0 + cs - 1)
            max_r = max(max_r, r0 + rs - 1)
            if not (c_start <= c0 <= c_end and r_start <= r0 <= r_end):
                continue

            coord = to_a1(c0, r0)
            entry: dict[str, Any] = {"coord": coord}
            if cs > 1 or rs > 1:
                entry["span"] = f"{cs}x{rs}"

            o_el = c_el.find("O")
            if o_el is None:
                entry["kind"] = "empty"
            elif o_el.get('t') == 'BiasTextPainter':
                entry.update(kind='diagonal_header', diagonal_header=units.read_diagonal(o_el))
            elif o_el.get('t') == 'CC':
                entry.update(kind='chart', bindings=charts.bindings(o_el))
            elif o_el.attrib.get("class") == "com.fr.base.Formula":
                attr_el = o_el.find("Attributes")
                entry["kind"] = "formula"
                entry["value"] = (attr_el.text or "").strip() if attr_el is not None else ""
            elif o_el.attrib.get("t") == "DSColumn":
                summary = column_summary(c_el)
                entry.update(kind="ds_col", value=summary["binding"], mode=summary["mode"],
                             aggregation=summary["aggregation"], data_column=summary)
            else:
                entry["kind"] = "text"
                entry["value"] = (o_el.text or "").strip()

            exp_el = c_el.find("Expand")
            if exp_el is not None:
                d = exp_el.attrib.get("dir", "")
                if d == "0":
                    entry["expand"] = "vertical"
                elif d == "1":
                    entry["expand"] = "horizontal"
                if exp_el.attrib.get("left"):
                    entry["left_parent"] = exp_el.attrib["left"]
                elif exp_el.attrib.get("leftParentDefault") == "false":
                    entry["left_parent"] = "none"
                if exp_el.attrib.get("up"):
                    entry["top_parent"] = exp_el.attrib["up"]
                elif exp_el.attrib.get("upParentDefault") == "false":
                    entry["top_parent"] = "none"

            s_id = c_el.attrib.get("s")
            if s_id and s_id in style_map and style_map[s_id]:
                entry["style"] = style_map[s_id]

            if c_el.find("HighlightList") is not None:
                entry["has_highlight"] = True
            links = [n.attrib.get("name", "") for n in c_el.findall("./NameJavaScriptGroup/NameJavaScript")]
            if links:
                entry["hyperlinks"] = links

            if len(cells_out) >= 10000:
                raise ValueError("单次最多 10000 个有效单元格，请缩小行列窗口分页读取")
            cells_out.append(entry)

    dimensions = {}
    try:
        used_cols,used_rows,_ = axes(grid)
        dimensions = dict(col_widths=sizing(used_cols,True,c_start,min(c_end+1,c_start+256)),
                          row_heights=sizing(used_rows,False,r_start,min(r_end+1,r_start+256)),
                          dimensions_truncated=min(c_end+1,len(used_cols))>c_start+256 or
                                               min(r_end+1,len(used_rows))>r_start+256)
    except (ValueError,OverflowError):
        dimensions = dict(dimensions_unavailable=True)
    return {
        "file": path.name,
        "sheet": rpt.get('name'),
        "block": block,
        "block_count": len(rpt.findall('Block')),
        "sheets": [x.get('name') for x in root.findall('Report')],
        "bounds": {"total_rows": max_r + 1, "total_cols": max_c + 1, "window": f"{col_start.upper()}{row_start}:{col_end.upper()}{row_end}"},
        "layout": {
            **dimensions,
            "freeze": fcr_el.attrib.get("columnrow", "") if fcr_el is not None else "",
            "repeat_rows": f"{int(hr_el.attrib['F']) + 1}:{int(hr_el.attrib['T']) + 1}" if hr_el is not None and "F" in hr_el.attrib else "",
            "repeat_cols": f"{to_a1(int(hc_el.attrib['F']), 0)[:-1]}:{to_a1(int(hc_el.attrib['T']), 0)[:-1]}" if hc_el is not None and "F" in hc_el.attrib else "",
            "paper_width_emu": int(ps_el.attrib.get("width", "0")) if ps_el is not None else 0,
            "total_col_width_emu": sum(w for w in widths if w > 0),
            "row_height_count": len(heights),
        },
        "cells": cells_out,
    }



def _sheet(root, name):
    if name is None:
        return root.find('Report')
    return unique((x for x in root.findall('Report') if x.get('name') == name), f'Sheet {name}')


def _grid(report, block):
    blocks = report.findall('Block')
    if not blocks and block == 0:
        return report
    if block < 0 or block >= len(blocks) or blocks[block].find('CellElementList') is None:
        raise ValueError('分块编号无效或分块没有网格')
    return blocks[block]


def _cell(cells, c, r):
    return cells.find(f"C[@c='{c}'][@r='{r}']")


def _replace(parent, tag, node, *, first=False):
    old = parent.find(tag)
    if old is not None:
        if node is None:
            parent.remove(old)
        else:
            node.tail = old.tail
            parent.replace(old, node)
    elif node is not None:
        anchor = parent.find('Expand')
        parent.insert(0 if first else parent.index(anchor) if anchor is not None else len(parent), node)


def _patch_style(cell, spec, reg):
    if 'style_idx' in spec:
        idx = int(spec['style_idx'])
        if not 0 <= idx < len(reg.styles):
            raise ValueError('样式索引越界')
        cell.set('s', str(idx))
        return
    style = units.normalize_style(spec['style'])
    if not isinstance(style, dict):
        raise ValueError('style 应为对象')
    if 'borders' in style:
        raise InputIssue("编辑单边边框请使用 fr_set_cell_style 的 style.borders")
    if cell.get('s') is None:
        cell.set('s', str(reg.register(style)))
        return
    idx = int(cell.get('s'))
    if not 0 <= idx < len(reg.styles):
        raise ValueError('来源单元格引用了缺失的样式，无法局部修改')
    base = parse_xml(reg.styles[idx])
    new = parse_xml(_style_xml(style)[1])
    for k, attr in [('align', 'horizontal_alignment'), ('valign', 'vertical_alignment')]:
        if k in style:
            base.set(attr, new.get(attr))
    for k, attr in [('font', 'name'), ('size', 'size'), ('underline', 'underline'), ('fg', 'foreground')]:
        if k in style:
            font = child(base, 'FRFont')
            font.set(attr, new.find('FRFont').get(attr, '0'))
            if k == 'fg' and font.find('foreground') is not None:
                font.remove(font.find('foreground'))
    if 'bold' in style:
        font = child(base, 'FRFont')
        font.set('style', str((int(font.get('style', '0')) & ~1) | int(bool(style['bold']))))
    for k, tag in [('format', 'Format'), ('bg', 'Background')]:
        if k in style:
            _replace(base, tag, new.find(tag), first=(tag == 'Format'))
    border = base.find('Border')
    if 'border' in style and (not style['border'] or border is None or not len(border)):
        _replace(base, 'Border', new.find('Border'))
    elif 'border_color' in style:
        # A colour edit must not introduce four visible borders or reset widths.
        edges = [n for n in border if n.tag in ('Top', 'Bottom', 'Left', 'Right')] if border is not None else []
        if not edges:
            raise ValueError('没有可修改的边框，请显式指定 border=true')
        color = str(_parse_color(style['border_color'], default=-4144960))
        for side in edges:
            fine = side.find('color/FineColor')
            if fine is not None:
                fine.set('color', color)
            if 'color' in side.attrib or fine is None:
                side.set('color', color)
    xml = XML.tostring(base, encoding='unicode')
    if xml not in reg.styles:
        reg.styles.append(xml)
    cell.set('s', str(reg.styles.index(xml)))


def _set_cell(cells, spec, reg, datasets, root=None, column_warnings=None):
    _check_cell(spec, datasets, editing=True)
    c, r, cs, rs = _parse_coord_or_range(spec)
    old = _cell(cells, c, r)
    column_edit = any(k in spec for k in ('ds_col', 'mode', 'aggregation'))
    if column_edit and root is None:
        raise ValueError('无法验证数据集字段，阻止数据列写入')
    if old is None:
        if 'style_idx' in spec and not 0 <= int(spec['style_idx']) < len(reg.styles):
            raise ValueError('样式索引越界')
        if column_edit:
            if 'ds_col' not in spec:
                raise ValueError('新建单元格指定 mode/aggregation 时必须提供 ds_col')
            valid, reason = validate_binding(root, *split_binding(spec['ds_col']))
            if not valid:
                raise ValueError(reason)
            if spec.get('mode') == 'summary' and 'aggregation' not in spec and column_warnings is not None:
                column_warnings.append(DEFAULT_SUM)
        cells.append(parse_xml(_build_cell_xml(spec, reg)))
        return
    for key, value in [('cs', cs), ('rs', rs)]:
        if key in spec or ':' in str(spec.get('coord', '')):
            old.attrib.pop(key, None)
            if value > 1:
                old.set(key, str(value))
    if 'style' in spec or 'style_idx' in spec:
        _patch_style(old, spec, reg)
    if column_edit:
        previous = old.find('O')
        try:
            merged, warnings = _merge_ds_column(previous, spec, root)
        except BindingConflict as exc:
            exc.conflict['coord'] = to_a1(c, r)
            raise
        if previous is not merged:
            _replace(old, 'O', merged, first=True)
        if column_warnings is not None:
            column_warnings.extend(warnings)

    # Keep these independent of the DSColumn merge. An expand- or style-only
    # edit must never reconstruct a data column or silently drop a parent.
    if not {'text', 'formula', 'diagonal_header', 'highlights', 'hyperlinks', 'widget',
            'expand', 'left_parent', 'top_parent'}.intersection(spec):
        return
    fields = {k: v for k, v in spec.items() if k not in {'ds_col', 'mode', 'aggregation', 'style'}}
    fresh = parse_xml(_build_cell_xml(dict(fields, style_idx=0), reg))
    if 'text' in spec or 'formula' in spec or 'diagonal_header' in spec:
        original = old.find('O')
        if 'diagonal_header' in spec and original is not None and not (
                (not original.attrib and not len(original)) or units.simple_diagonal(original)):
            raise InputIssue('斜线表头只可写入空白、纯文字或普通斜线格，请先核实原单元格内容')
        formula = old.find("O[@class='com.fr.base.Formula']")
        if spec.get('formula') is not None and formula is not None:
            attrs = formula.findall('Attributes')
            if len(attrs) != 1 or len(attrs[0]):
                raise ValueError('公式结构不明确，拒绝覆盖未知节点')
            attrs[0].text = XML.CDATA(fresh.findtext('O/Attributes', ''))
        else:
            _replace(old, 'O', fresh.find('O'), first=True)
    for key, tag in [('highlights', 'HighlightList'), ('hyperlinks', 'NameJavaScriptGroup'), ('widget', 'Widget')]:
        if key in spec:
            _replace(old, tag, fresh.find(tag))
    for key, attrs in [('expand', ['dir']), ('left_parent', ['left', 'leftParentDefault']),
                       ('top_parent', ['up', 'upParentDefault'])]:
        if key in spec:
            expand = child(old, 'Expand')
            for attr in attrs:
                expand.attrib.pop(attr, None)
                if attr in fresh.find('Expand').attrib:
                    expand.set(attr, fresh.find('Expand').get(attr))


def _dimension_map(updates, column):
    field = 'col_widths' if column else 'row_heights'
    if isinstance(updates, list):
        entries = enumerate(updates)
    elif isinstance(updates, dict):
        entries = updates.items()
    else:
        raise InputIssue(f'{field} 需为对象或数组')
    result = {}
    for key, value in entries:
        if isinstance(updates, list):
            pos = key
        elif column:
            pos = _col_letter_to_idx(str(key))
        elif re.fullmatch(r'[0-9]{1,6}', str(key)):
            pos = int(key)-1
        else:
            raise InputIssue('row_heights 键应为从 1 开始的行号')
        if not 0 <= pos <= (18277 if column else 100000) or pos in result:
            raise InputIssue(f'{field} 行列序号越界或重复')
        result[pos] = units.length(value, 'ch' if column else 'px', field=field)
    return result


def _dimensions(report, tag, updates, insert=False):
    column = tag == 'ColumnWidth'
    node = child(report, tag)
    values = [int(v) for v in (node.text or '').split(',') if v.strip()]
    default = int(node.get('defaultValue', DEFAULT_COL_WIDTH_EMU if column else DEFAULT_ROW_HEIGHT_EMU))
    for pos, size in _dimension_map(updates, column).items():
        if insert and pos < len(values):
            values.insert(pos, size)
        else:
            values.extend([default] * (pos + 1 - len(values)))
            values[pos] = size
    node.text = XML.CDATA(','.join(map(str, values)))


def check_layout_op(op, *, preflight=False):
    """Only check fields independent of the source, leaving publication checks in place."""
    kind = op.get('op')
    if preflight and kind in ("merge", "unmerge", "set_cell"):
        try:
            if kind != "set_cell" and not isinstance(op.get("coord"), str):
                raise ValueError
            _, _, cs, rs = _parse_coord_or_range(op)
        except (ValueError, TypeError, OverflowError):
            raise InputIssue("coord 需要 A1 坐标或 A1:G2 区域") from None
        if kind == "merge" and cs == rs == 1:
            raise InputIssue("coord 合并需要多格区域，如 A1:G2")
    if kind == 'set_dimensions':
        if op.keys() - {'op','sheet','block','col_widths','row_heights'} or not (op.get('col_widths') or op.get('row_heights')):
            raise InputIssue('set_dimensions 用 col_widths 或 row_heights，如 {"col_widths":{"A":"90px"}}')
        if preflight:
            for key in ('col_widths','row_heights'):
                if key in op:
                    _dimension_map(op[key],key=='col_widths')
    elif kind == 'set_page_layout':
        if not op.keys() & (units.PAPER_KEYS | {'freeze','repeat_rows','repeat_cols','auto_fit_paper'}):
            raise InputIssue('set_page_layout 需传纸张、方向、边距、重复行列或冻结设置')
        if preflight:
            units.paper_config(op)
            try:
                _repeat_ranges(op)
            except (TypeError,AttributeError,ValueError):
                raise InputIssue('freeze 用 C3，repeat_rows 用 1:2，repeat_cols 用 A:B') from None
    elif kind == 'set_cell' and preflight:
        if 'style' in op:
            if isinstance(op['style'], dict) and 'borders' in op['style']:
                raise InputIssue("style.borders 编辑单边边框请使用 fr_set_cell_style")
            _style_xml(op['style'])
        if 'diagonal_header' in op:
            if {'text','formula','ds_col','mode','aggregation'} & op.keys():
                raise InputIssue('diagonal_header 不可同时设置文字、公式或数据列')
            units.diagonal(op['diagonal_header'])


def _repeat_ranges(op):
    ranges = {}
    if op.get('freeze'):
        col, row = parse_a1(op['freeze'])
        for n, tag in ((row, 'HR'), (col, 'HC')):
            if n > 0:
                ranges[tag] = (0, n - 1)
    for key, tag in (('repeat_rows', 'HR'), ('repeat_cols', 'HC')):
        if op.get(key):
            ranges[tag] = _parse_range_pair(op[key], is_col=(tag == 'HC'))
    return ranges


def _fitted_size(grid, paper):
    width = sum(int(v) for v in (grid.findtext('ColumnWidth') or '').split(',') if v.strip())
    # New reports use the builder's defaults. Existing forms may have smaller custom paper.
    return {'width': str(max(width + 2000000, int(paper.get('width', '30240000')))),
            'height': paper.get('height', '42768000')}


def _layout(report, op, grid=None):
    grid = report if grid is None else grid
    fit = op.get('auto_fit_paper', False)
    if type(fit) is not bool:
        raise ValueError('auto_fit_paper 必须是布尔值')
    explicit = units.PAPER_KEYS.intersection(op)
    if op.get('freeze') or fit or explicit:
        settings = child(child(report, 'ReportAttrSet'), 'ReportSettings')
    if op.get('freeze'):
        col, row = parse_a1(op['freeze'])
        frozen = settings.find('FrozenColumnRow')
        if frozen is None:
            frozen = XML.Element('FrozenColumnRow')
            settings.insert(0, frozen)
        frozen.set('columnrow', to_a1(col, row))
        page = child(grid, 'ReportPageAttr')
        child(page, 'UPFCR').attrib.update({'COLUMN': str(col > 0).lower(), 'ROW': str(row > 0).lower()})
    for tag, (a, b) in _repeat_ranges(op).items():
        child(child(grid, 'ReportPageAttr'), tag).attrib.update({'F': str(a), 'T': str(b)})
    old = settings.find('PaperSetting') if explicit else None
    updated = units.paper_config(op, old)
    if explicit:
        if old is None:
            settings.append(updated)
        else:
            settings.replace(old, updated)
    if fit:
        paper = child(child(settings, 'PaperSetting'), 'PaperSize')
        paper.attrib.update(_fitted_size(grid, paper))


def _insert_column(report, cells, op, reg, datasets, root=None, column_warnings=None):
    end = max((int(c.get('c')) + int(c.get('cs', '1')) for c in cells.findall('C')), default=0)
    col = str(op.get('at_col', 'end'))
    at = end if col.lower() == 'end' else _col_letter_to_idx(col)
    for cell in cells.findall('C'):
        c, span = int(cell.get('c')), int(cell.get('cs', '1'))
        if c >= at:
            cell.set('c', str(c + 1))
        elif c + span > at:
            cell.set('cs', str(span + 1))
        formula = cell.find("O[@class='com.fr.base.Formula']/Attributes")
        if formula is not None and formula.text:
            formula.text = XML.CDATA(_shift_formula_cols(formula.text, at))
        exp = cell.find('Expand')
        for side in ('left', 'up'):
            if exp is not None and exp.get(side):
                exp.set(side, _shift_a1_ref(exp.get(side), at))
    for section in ('header', 'detail', 'total'):
        if op.get(section):
            spec = dict(op[section])
            if 'coord' not in spec and 'c' not in spec:
                spec.update(c=at, r=int(spec['row']) - 1)
            _set_cell(cells, spec, reg, datasets, root, column_warnings)
    _dimensions(report, 'ColumnWidth', {to_a1(at, 0)[:-1]: op.get('width', 11)}, insert=True)
    if 'auto_fit_paper' in op:
        _layout(report, {'auto_fit_paper': op['auto_fit_paper']})
    return at


def _chart(root, cells, op, cfg, source, dst):
    # Chart readers use cell_io, which imports the low-level grid selectors here.
    from .chart_model import resource_conflicts
    c, r, cs, rs = _parse_coord_or_range(op)
    cell = _cell(cells, c, r)
    if 'source_viewlet' in op:
        source = resolve_viewlet_path(op['source_viewlet'], cfg, must_exist=True)
        if source.suffix.lower() != '.cpt':
            raise ValueError('图表来源必须是 CPT')
        src = _sheet(parse_xml(source.read_bytes()), op.get('source_sheet'))
        if src is None:
            raise ValueError('图表来源缺少工作表')
        source_cells = _grid(src, op.get('source_block', 0)).find('CellElementList')
        if source_cells is None:
            raise ValueError('图表来源缺少单元格')
        donor = _cell(source_cells, *parse_a1(op['source_coord']))
        if donor is None or donor.find("O[@t='CC']") is None:
            raise ValueError('来源单元格没有图表')
        if cell is None:
            cell = XML.SubElement(cells, 'C', c=str(c), r=str(r))
            child(cell, 'PrivilegeControl')
            child(cell, 'Expand')
        _replace(cell, 'O', deepcopy(donor.find('O')), first=True)
        if ':' in op.get('coord', '') or 'cs' in op or 'rs' in op:
            cell.set('cs', str(cs))
            cell.set('rs', str(rs))
    if cell is None or cell.find("O[@t='CC']") is None:
        raise ValueError('目标单元格没有图表')
    datasets = {d.get('name') for d in root.findall('TableDataMap/TableData')}
    chart = cell.find('O')
    if 'binding' in op:
        charts.bind(chart, op['binding'], datasets)
    if any(b['dataset'] not in datasets for b in charts.bindings(chart)):
        raise ValueError('图表引用了缺失的数据集，请提供 binding')
    conflicts = resource_conflicts(root, cfg, source, dst, [chart])
    if conflicts:
        return {'ok': False, 'status': 'blocked', 'code': 'C002', 'resources': conflicts,
                'error': '该图表的资源引用缺失、已变更或无法确认'}


def edit_cpt_grid(src: Path, dst: Path, operations: list[dict[str, Any]], *,
                  settings: Settings | None = None, sheet: str | None = None,
                  dry_run: bool = False) -> dict[str, Any]:
    """Apply all operations to one in-memory workbook before publishing a new version."""
    if src.suffix.lower() != '.cpt' or dst.suffix.lower() != '.cpt':
        raise ValueError('网格工具仅适用 CPT')
    if dst.exists():
        raise FileExistsError('拒绝覆盖已有模板')
    if not operations:
        raise ValueError('operations 不能为空')
    cfg = settings or Settings.load()
    source_bytes = src.read_bytes()
    root = parse_xml(source_bytes)
    datasets = {d.get('name') for d in root.findall('TableDataMap/TableData')}
    styles = root.findall('StyleList/Style')
    reg = StyleRegistry([XML.tostring(s, encoding='unicode', with_tail=False) for s in styles])
    applied = []
    column_warnings: list[str] = []
    diff_operations: list[dict[str, Any]] = []
    # Never let the writer broaden its own authorization by mutating a
    # request (including nested binding, style and insert dictionaries).
    for requested in deepcopy(operations):
        op = deepcopy(requested)
        kind = op['op']
        check_layout_op(op)
        report = _sheet(root, op.get('sheet', sheet))
        if report is None:
            raise ValueError('缺少普通工作表')
        grid = _grid(report, op.get('block', 0))
        diff_operations.append(dict(requested, sheet=report.get('name'), block=int(requested.get('block', 0))))
        cells = child(grid, 'CellElementList')
        if kind == 'set_cell':
            try:
                _set_cell(cells, op, reg, datasets, root, column_warnings)
            except BindingConflict as exc:
                exc.conflict.update(sheet=report.get('name'), block=int(op.get('block', 0)))
                raise
        elif kind in ('merge', 'unmerge'):
            coord = op['coord']
            c, r, cs, rs = _parse_coord_or_range(op)
            if kind == 'merge' and (cs == 1 and rs == 1):
                raise ValueError('merge 需要合并区域')
            if kind == 'unmerge' and _cell(cells, c, r) is None:
                raise ValueError('请指定合并区域的左上角')
            _set_cell(cells, {'coord': coord.split(':')[0], 'cs': cs if kind == 'merge' else 1,
                              'rs': rs if kind == 'merge' else 1}, reg, datasets, root, column_warnings)
        elif kind == 'set_dimensions':
            for key, tag in [('col_widths', 'ColumnWidth'), ('row_heights', 'RowHeight')]:
                if key in op:
                    _dimensions(grid, tag, op[key])
        elif kind == 'set_chart':
            blocked = _chart(root, cells, op, cfg, src, dst)
            if blocked:
                return blocked
        elif kind == 'set_page_layout':
            _layout(report, op, grid)
        elif kind == 'insert_column':
            if grid is not report:
                raise ValueError('聚合报表暂不支持插列')
            try:
                _insert_column(report, cells, op, reg, datasets, root, column_warnings)
            except BindingConflict as exc:
                exc.conflict.update(sheet=report.get('name'), block=int(op.get('block', 0)))
                raise
        elif kind in ('attach_highlight', 'attach_hyperlink'):
            hl = kind == 'attach_highlight'
            coords = op.get('coords') or [op['coord']]
            for coord in coords:
                cell = _cell(cells, *parse_a1(coord))
                if cell is None:
                    raise ValueError(f'单元格不存在 {coord}')
                new = parse_xml(_build_highlights_xml(op.get('highlights') or [op]) if hl else
                                _build_hyperlinks_xml(op.get('hyperlinks') or [op]))
                old = cell.find(new.tag)
                if old is None or (not hl and op.get('replace', True)):
                    _replace(cell, new.tag, new)
                else:
                    old.extend(list(new))
        else:
            raise ValueError(f'未知网格操作 {kind}')
        applied.append(f"{report.get('name')}:{kind}")
    for style in reg.styles[len(styles):]:
        child(root, 'StyleList').append(parse_xml(style))
    text = dump_xml(root).decode('utf8').replace('\r\n', '\n').replace('\r', '\n')
    # Validate exactly the serialized candidate, not just its in-memory precursor.
    candidate = parse_xml(text)
    semantics = check_xml_semantics(text, candidate, reportlets_dir=cfg.reportlets_dir)
    if not semantics['passed']:
        return {'ok': False, 'blocked_by_semantics': True, 'semantics': semantics}
    from .diffing import compare_requested_changes
    source_root = parse_xml(source_bytes)
    changed_outside_request = compare_requested_changes(source_root, candidate, diff_operations, settings=cfg)
    if changed_outside_request:
        return {'ok': False, 'status': 'blocked', 'code': 'V001',
                'changed_outside_request': changed_outside_request,
                'applied_ops': applied, 'semantics': semantics}
    if src.read_bytes() != source_bytes:
        return {'ok': False, 'status': 'blocked', 'code': 'V001',
                'changed_outside_request': [{'sheet': None, 'block': None, 'coord': None,
                                             'field': 'source_modified', 'before': 'initial', 'after': 'changed'}]}
    layout_report = audit_pagination(candidate)
    column_warnings.extend(i['detail'] for i in layout_report['issues'] if i['code'] != 'PG05')
    hygiene = _write_lf_utf8(dst, text, dry_run=True) if dry_run else _write_lf_utf8(dst, text)
    return {'ok': True, 'applied_ops': applied, 'bytes_written': 0 if dry_run else dst.stat().st_size,
            'dry_run': dry_run, 'pagination': layout_report,
            'hygiene': hygiene, 'semantics': semantics,
            'warnings': list(dict.fromkeys(column_warnings))}
