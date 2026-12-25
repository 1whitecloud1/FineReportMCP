"""A field-level contract between a CPT edit request and the serialized candidate.

The editor mutates a workbook. This module independently projects the request
onto semantic fields of the source. No cell, inserted column or DSColumn is
exempt from comparison, and opaque data is included rather than ignored.
"""
from __future__ import annotations

from .storage import is_formula, formula_node
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import re
from typing import Any

from lxml import etree as XML

from . import charts
from .config import Settings, resolve_viewlet_path
from .data_columns import (
    CLASS_TO_AGGREGATION, GROUP_CLASSES, GROUP_PREFIX, REFERENCE_TAGS,
    aggregation_from_o, build_ds_column, canonical_xml, mode_from_o, parse_binding, split_binding,
)
from .storage import child, parse_xml
from .xml_engine import parse_a1, to_a1

Key = tuple[str, int, str]
_CELL_REF = re.compile(r"(?<![\w.!])\$?([A-Za-z]{1,3})\$?([1-9]\d*)(?![\w.(])")
_PARENT = {"left_parent": ("left", "leftParentDefault"), "top_parent": ("up", "upParentDefault")}
_NODES = {"highlights": "HighlightList", "hyperlinks": "NameJavaScriptGroup", "widget": "Widget"}


def _style_fields(style) -> dict[str, Any]:
    """Preserve unknown attributes, font flags, children, and conditional styles."""
    from .grid_engine import _style_xml
    if style is None:
        style = parse_xml(_style_xml({})[1])
    font = style.find("FRFont")
    mask = int(font.get("style", "0")) if font is not None else 0
    border = deepcopy(style.find("Border"))
    colors = {}
    if border is not None:
        for side in border:
            if side.tag not in {"Top", "Bottom", "Left", "Right"}:
                continue
            fine = side.find("color/FineColor")
            colors[side.tag] = (side.attrib.pop("color", None), fine.attrib.pop("color", None) if fine is not None else None)
    fields = {
        "align": style.get("horizontal_alignment"), "valign": style.get("vertical_alignment"),
        "bold": bool(mask & 1), "italic": bool(mask & 2), "other_bits": mask & ~3,
        "font": font.get("name") if font is not None else None,
        "size": font.get("size") if font is not None else None,
        "underline": font.get("underline", "0") if font is not None else "0",
        "fg": (font.get("foreground"), canonical_xml(font.find("foreground"))) if font is not None else (None, ""),
        "format": canonical_xml(style.find("Format")),
        "bg": canonical_xml(style.find("Background")),
        "border": canonical_xml(border), "border_color": colors,
    }
    extra = deepcopy(style)
    for attr in ("horizontal_alignment", "vertical_alignment"):
        extra.attrib.pop(attr, None)
    for tag in ("Background", "Border", "Format"):
        node = extra.find(tag)
        if node is not None:
            extra.remove(node)
    font = extra.find("FRFont")
    if font is not None:
        for attr in ("name", "size", "style", "foreground", "underline"):
            font.attrib.pop(attr, None)
        if font.find("foreground") is not None:
            font.remove(font.find("foreground"))
        if not font.attrib and not len(font) and not (font.text or "").strip():
            extra.remove(font)
    fields["extensions"] = canonical_xml(extra)
    return {"style:" + k: v for k, v in fields.items()}


def _style_signature(styles, index):
    if index is None:
        return _style_fields(None)
    try:
        if int(index) >= 0:
            return _style_fields(styles[int(index)])
    except (ValueError, IndexError):
        pass
    return {"style:invalid_index": index}


def _formula_fields(formula: str) -> dict[str, Any]:
    value = formula.strip()
    return {"formula": value, "formula_references": [m[0] for m in _CELL_REF.finditer(value)]}


def _without(node, *attrs):
    extra = deepcopy(node)
    for key in attrs:
        extra.attrib.pop(key, None)
    return canonical_xml(extra) if extra.attrib or len(extra) or (extra.text or "").strip() else ""


def _column_fields(o) -> dict[str, Any]:
    """Remove only explicitly modelled attributes from the residual fingerprint."""
    rg = o.find("RG")
    fields = {
        "binding": parse_binding(o), "mode": mode_from_o(o),
        "aggregation": aggregation_from_o(o), "grouping_class": rg.get("class") if rg is not None else None,
        "filter": [canonical_xml(n) for n in o.findall("Condition")],
        "column_attributes": dict(o.attrib),
        "column_order": [str(n.tag) for n in o if n.tag != "RG" and isinstance(n.tag, str)],
        "attributes_extensions": [_without(n, "dsName", "columnName") if i == 0 else canonical_xml(n)
                                  for i, n in enumerate(o.findall("Attributes"))],
        "column_text": (o.text or "") if (o.text or "").strip() else "",
    }
    extension = []
    for n in o:
        if n.tag in {"Attributes", "Condition"}:
            continue
        if n is rg:
            rest = deepcopy(rg)
            rest.attrib.pop("class", None)
            fn = rest.find("FN")
            if fn is not None and (mode_from_o(o) == "summary" or (fn.text or "").strip() in CLASS_TO_AGGREGATION):
                if mode_from_o(o) != "summary":
                    fields["dormant_aggregation"] = CLASS_TO_AGGREGATION[fn.text.strip()]
                if not (fn.text or "").strip():
                    fields["empty_function"] = True
                fn.text = None
                if not fn.attrib and not len(fn):
                    rest.remove(fn)
            marker = rest.find("Attr")
            if marker is not None and marker.get("divideMode") is not None:
                fields["divide_mode"] = marker.attrib.pop("divideMode")
                if not marker.attrib and not len(marker) and not (marker.text or "").strip():
                    rest.remove(marker)
            if rest.attrib or len(rest) or (rest.text or "").strip():
                extension.append(canonical_xml(rest))
            continue
        label = {"Parameters": "parameters", "Dictionary": "dictionary", "Result": "result_filter",
                 "ResultFilter": "result_filter", "ResultSetFilter": "result_filter", "SelectCount": "result_filter",
                 "cellSortAttr": "sort", "SortFormula": "sort", "Complex": "complex"}.get(n.tag)
        if label:
            fields.setdefault(label, []).append(canonical_xml(n))
        else:
            extension.append(canonical_xml(n))
    fields["extensions"] = extension
    fields["column_tails"] = [(i, n.tail) for i, n in enumerate(o) if (n.tail or "").strip()]
    return fields


def _content(o):
    if o is None:
        return {"value_kind": "empty"}
    if parse_binding(o) is not None:
        return {"value_kind": "ds_col", **_column_fields(o)}
    if is_formula(o):
        clone = deepcopy(o)
        if clone.find("Attributes") is not None:
            clone.find("Attributes").text = None
        return {"value_kind": "formula", **_formula_fields(o.findtext("Attributes", "")),
                "formula_extensions": canonical_xml(clone)}
    if not o.attrib and not len(o):
        return {"value_kind": "text", "text": o.text or ""}
    return {"value_kind": o.get("t", "object"), "other_o": canonical_xml(o)}


def _cell_fields(cell, styles):
    fields = _content(cell.find("O"))
    fields.update(_style_signature(styles, cell.get("s")))
    fields.update({
        "cell_attributes": {k: v for k, v in cell.attrib.items() if k not in {"c", "r", "cs", "rs", "s"}},
        "cs": int(cell.get("cs", "1")), "rs": int(cell.get("rs", "1")),
        "expand": None, "left_parent": (None, None), "top_parent": (None, None), "expand_extensions": "",
        "cell_text": cell.text if (cell.text or "").strip() else "",
        "cell_tails": [(i, n.tail) for i, n in enumerate(cell) if (n.tail or "").strip()],
    })
    exp = cell.find("Expand")
    if exp is not None:
        fields["expand"] = exp.get("dir")
        for key, names in _PARENT.items():
            fields[key] = tuple(exp.get(name) for name in names)
        fields["expand_extensions"] = _without(exp, "dir", *sum(_PARENT.values(), ()))
    for node in cell:
        if node is not exp and node is not cell.find("O"):
            tag = node.tag if isinstance(node.tag, str) else "comment"
            fields.setdefault("cell_node:" + tag, []).append(canonical_xml(node))
    return fields


def _change_column(fields, op):
    """Turn only ds_col, mode and aggregation into expected field values."""
    if fields["value_kind"] != "ds_col":
        if fields["value_kind"] not in {"empty", "text"}:
            return  # Do not let an implicit conversion erase a formula or unknown object.
        fields.pop("text", None)
        fields.update(_content(build_ds_column(op)))
        return
    if "ds_col" in op:
        ds, col = split_binding(op["ds_col"])
        old_ds, _ = fields["binding"]
        fields["binding"] = (ds, col)
        if ds != old_ds:
            filters = []
            for raw in fields["filter"]:
                condition = parse_xml(raw)
                for n in condition.iter():
                    if n.tag in REFERENCE_TAGS and n.get("dsName") == old_ds:
                        n.set("dsName", ds)
                filters.append(canonical_xml(condition))
            fields["filter"] = filters
    prev = fields["mode"]
    mode = op.get("mode", prev)
    if mode != prev:
        cls = fields["grouping_class"] or ""
        fields["grouping_class"] = (cls[:cls.rfind(".") + 1] or GROUP_PREFIX) + GROUP_CLASSES[mode]
        fields["mode"] = mode
        if mode == "list":
            fields["divide_mode"] = "1"
        else:
            fields.pop("divide_mode", None)
        fields["aggregation"] = None
        if mode == "summary":
            fields["aggregation"] = fields.pop("dormant_aggregation", "sum")
    if "aggregation" in op:
        fields.pop("empty_function", None)
        fields["aggregation"] = op["aggregation"]


def _expected_chart(fields, op, settings, datasets):
    """Authorize a copied chart or requested bindings, not arbitrary chart mutations."""
    from .grid_engine import _cell, _grid, _sheet

    if fields["value_kind"] not in {"empty", "text", "CC"}:
        return
    if "source_viewlet" in op:
        path = resolve_viewlet_path(op["source_viewlet"], settings or Settings.load(), must_exist=True)
        sheet = _sheet(parse_xml(path.read_bytes()), op.get("source_sheet"))
        cells = _grid(sheet, op.get("source_block", 0)).find("CellElementList")
        chart = _cell(cells, *parse_a1(op["source_coord"])).find("O[@t='CC']")
    elif fields["value_kind"] == "CC":
        chart = parse_xml(fields["other_o"])
    else:
        return
    if "binding" in op:
        charts.bind(chart, op["binding"], datasets)
    fields.pop("text", None)
    fields.update(value_kind="CC", other_o=canonical_xml(chart))


def _expected(fields, op, styles):
    """Compile declared paths, never grant a whole-cell wildcard."""
    from . import grid_engine as grid
    from .grid_units import diagonal, normalize_style, simple_diagonal

    if any(name in op for name in ("mode", "aggregation", "ds_col")):
        _change_column(fields, op)
    if "diagonal_header" in op or "text" in op:
        if fields["value_kind"] == "BiasTextPainter" and simple_diagonal(parse_xml(fields["other_o"])):
            fields.pop("other_o")
            fields.update(value_kind="empty")
        if "diagonal_header" in op and fields["value_kind"] in ("empty", "text"):
            fields.pop("text", None)
            fields.update(value_kind="BiasTextPainter", other_o=canonical_xml(diagonal(op["diagonal_header"])))
    if "formula" in op or "text" in op:
        if fields["value_kind"] in {"empty", "text"} or (fields["value_kind"] == "formula" and "formula" in op):
            extensions = fields.get("formula_extensions")
            for name in ("text", "formula", "formula_references", "formula_extensions"):
                fields.pop(name, None)
            if op.get("formula") is not None:
                formula = str(op["formula"]).strip()
                if not formula.startswith("="):
                    formula = "=" + formula
                fields.update(value_kind="formula", **_formula_fields(formula))
                fields["formula_extensions"] = extensions or canonical_xml(parse_xml(
                    '<O t="XMLable" class="com.fr.base.Formula"><Attributes/></O>'))
            elif op.get("text") is not None:
                # FineReport literal nodes include the writer's leading LF.
                fields.update(value_kind="text", text="\n" + str(op["text"]))
            else:
                fields.update(value_kind="empty")
    if "style_idx" in op:
        for key in list(fields):
            if key.startswith("style:"):
                del fields[key]
        fields.update(_style_signature(styles, op["style_idx"]))
    if "style" in op:
        spec = normalize_style(op["style"])
        requested = _style_fields(parse_xml(grid._style_xml(spec)[1]))
        for key in spec.keys() - {"border", "border_color"}:
            fields["style:" + key] = requested["style:" + key]
        if "border" in spec and (not spec["border"] or not fields.get("style:border_color")):
            fields["style:border"] = requested["style:border"]
            fields["style:border_color"] = requested["style:border_color"]
        elif "border_color" in spec:
            color = str(grid._parse_color(spec["border_color"], default=-4144960))
            fields["style:border_color"] = {
                side: (color if direct is not None or nested is None else None,
                       color if nested is not None else None)
                for side, (direct, nested) in fields["style:border_color"].items()
            }
    if "expand" in op:
        val = str(op["expand"]).lower().strip()
        fields["expand"] = "0" if val in ("vertical", "v", "0") else "1" if val in ("horizontal", "h", "1") else None
    for name in _PARENT:
        if name in op:
            ref = str(op[name] or "").strip().upper()
            fields[name] = ((None, None) if ref in ("", "DEFAULT") else
                            (None if ref == "NONE" else ref, "false"))
    for key, tag in _NODES.items():
        if key not in op:
            continue
        make = {"highlights": grid._build_highlights_xml, "hyperlinks": grid._build_hyperlinks_xml,
                "widget": grid._build_cell_widget_xml}[key]
        xml = make(op[key])
        k = "cell_node:" + tag
        if not xml:
            fields.pop(k, None)
        else:
            node = parse_xml(xml)
            if op.get("append") and fields.get(k):
                prior = parse_xml(fields[k][0])
                prior.extend(list(node))
                node = prior
            fields[k] = [canonical_xml(node)]
    for name in ("cs", "rs"):
        if name in op:
            fields[name] = int(op[name])


def _index(root):
    """Detach indexed cells so unmodelled workbook data can be compared too."""
    cells, reports = {}, {}
    for index, report in enumerate(root.findall("Report")):
        sheet = report.get("name") or f"#{index}"
        if sheet in reports:
            raise ValueError("工作表重名，无法证明差异范围")
        reports[sheet] = report
        for block, grid in enumerate(report.findall("Block") or [report]):
            node = grid.find("CellElementList")
            if node is None:
                continue
            for cell in node.findall("C"):
                c, r = int(cell.get("c", "0")), int(cell.get("r", "0"))
                if c < 0 or r < 0:
                    raise ValueError("负坐标，无法定位单元格")
                key = (sheet, block, to_a1(c, r))
                if key in cells:
                    raise ValueError("单元格重复，无法证明差异范围")
                cells[key] = cell
                if (cell.tail or "").strip():
                    raise ValueError("无法识别单元格后的混合文本")
                node.remove(cell)
            if not (node.text or "").strip():
                node.text = None
    return cells, reports


def _project_layout(report, area, op):
    """Project requested attributes, never run the mutating layout writer as its own oracle."""
    from .grid_engine import _repeat_ranges, _fitted_size
    from .grid_units import PAPER_KEYS, paper_config
    fit = op.get('auto_fit_paper') is True
    freeze = op.get('freeze')
    if freeze or fit or PAPER_KEYS.intersection(op):
        settings = child(child(report, 'ReportAttrSet'), 'ReportSettings')
    if freeze:
        col, row = parse_a1(freeze)
        if settings.find('FrozenColumnRow') is None:
            settings.insert(0, XML.Element('FrozenColumnRow'))
        settings.find('FrozenColumnRow').set('columnrow', to_a1(col, row))
        flags = child(child(area, 'ReportPageAttr'), 'UPFCR')
        flags.set('COLUMN', 'true' if col else 'false')
        flags.set('ROW', 'true' if row else 'false')
    for tag, (first, last) in _repeat_ranges(op).items():
        bounds = child(child(area, 'ReportPageAttr'), tag)
        bounds.set('F', str(first))
        bounds.set('T', str(last))
    if PAPER_KEYS.intersection(op):
        paper = child(settings, 'PaperSetting')
        expected = paper_config(op, paper)
        if 'orientation' in op:
            paper.set('orientation', expected.get('orientation'))
        if {'paper','paper_width','paper_height'}.intersection(op):
            size = child(paper, 'PaperSize')
            for dim in ('width','height'):
                size.set(dim, expected.find('PaperSize').get(dim))
        for key in op.get('margins_mm', {}):
            child(paper, 'Margin').set(key, expected.find('Margin').get(key))
    if fit:
        size = child(child(settings, 'PaperSetting'), 'PaperSize')
        size.attrib.update(_fitted_size(area, size))



def _request_paths(source, operations, sheet):
    """Move the source projection forward, so inserted columns hide no old cells."""
    from . import grid_engine as grid
    before, reports = _index(source)
    styles = source.findall("StyleList/Style")
    plans = defaultdict(list)
    for op in operations:
        name = op.get("sheet") or sheet or next(iter(reports))
        block = int(op.get("block", 0))
        report = reports[name]
        area = grid._grid(report, block)
        kind = op["op"]
        if area.find("CellElementList") is None:
            XML.SubElement(area, "CellElementList")

        def add(spec):
            c, r, cs, rs = grid._parse_coord_or_range(spec)
            spec = dict(spec)
            if ":" in str(spec.get("coord", "")) or "cs" in spec:
                spec["cs"] = cs
            if ":" in str(spec.get("coord", "")) or "rs" in spec:
                spec["rs"] = rs
            plans[(name, block, to_a1(c, r))].append(spec)

        if kind == "set_cell":
            add(op)
        elif kind in {"merge", "unmerge"}:
            c, r, cs, rs = grid._parse_coord_or_range(op)
            add({"c": c, "r": r, "cs": cs if kind == "merge" else 1, "rs": rs if kind == "merge" else 1})
        elif kind in {"attach_hyperlink", "attach_highlight"}:
            key = "highlights" if kind == "attach_highlight" else "hyperlinks"
            for coord in op.get("coords") or [op["coord"]]:
                add({"coord": coord, key: op.get(key) or [op],
                     "append": kind == "attach_highlight" or not op.get("replace", True)})
        elif kind == "set_dimensions":
            for key, tag in (("col_widths", "ColumnWidth"), ("row_heights", "RowHeight")):
                if op.get(key):
                    grid._dimensions(area, tag, op[key])
        elif kind == "set_page_layout":
            _project_layout(report, area, op)
        elif kind == "set_chart":
            add(op)
        elif kind == "insert_column":
            keys = {k for k in before.keys() | plans.keys() if k[:2] == (name, block)}
            col = str(op.get("at_col", "end"))
            if col.lower() == "end":
                at = 0
                for k in keys:
                    span = int(before[k].get("cs", "1")) if k in before else 1
                    for step in plans.get(k, ()):
                        span = step.get("cs", span)
                    at = max(at, parse_a1(k[2])[0] + span)
            else:
                at = grid._col_letter_to_idx(col)
            for k in sorted(keys, key=lambda k: parse_a1(k[2])[0], reverse=True):
                c, r = parse_a1(k[2])
                dest = (name, block, to_a1(c + int(c >= at), r))
                if k in before:
                    old = before.pop(k)
                    if c < at < c + int(old.get("cs", "1")):
                        old.set("cs", str(int(old.get("cs")) + 1))
                    formula = formula_node(old, attributes=True)
                    if formula is not None and formula.text:
                        formula.text = grid._shift_formula_cols(formula.text, at)
                    exp = old.find("Expand")
                    for attr in ("left", "up"):
                        if exp is not None and exp.get(attr):
                            exp.set(attr, grid._shift_a1_ref(exp.get(attr), at))
                    before[dest] = old
                if k in plans:
                    steps = plans.pop(k)
                    for step in steps:
                        if step.get("formula"):
                            step["formula"] = grid._shift_formula_cols(str(step["formula"]), at)
                        if c < at < c + int(step.get("cs", 1)):
                            step["cs"] += 1
                        for attr in _PARENT:
                            if str(step.get(attr) or "").lower() not in {"", "none", "default"}:
                                step[attr] = grid._shift_a1_ref(str(step[attr]), at)
                    plans[dest] = steps
            for section in ("header", "detail", "total"):
                if op.get(section):
                    spec = dict(op[section])
                    if "coord" not in spec and "c" not in spec:
                        spec.update(c=at, r=int(spec["row"]) - 1)
                    add(spec)
            grid._dimensions(area, "ColumnWidth", {to_a1(at, 0)[:-1]: op.get("width", 11)}, insert=True)
            if op.get("auto_fit_paper") is True:
                _project_layout(report, area, {"auto_fit_paper": True})
    return before, plans, styles


def _short(value):
    if isinstance(value, str) and len(value) > 1024:
        return {"sha256": sha256(value.encode()).hexdigest(), "characters": len(value)}
    if isinstance(value, list):
        return [_short(item) for item in value]
    return value


def compare_requested_changes(source: Any, candidate: Any, operations: list[dict[str, Any]], *,
                              sheet: str | None = None, settings: Settings | None = None) -> list[dict[str, Any]]:
    """Differences describe source/actual values, not a partially edited intermediate."""
    src, dst = deepcopy(source), deepcopy(candidate)
    before, requests, old_styles = _request_paths(src, operations, sheet)
    after, _ = _index(dst)
    new_styles = dst.findall("StyleList/Style")
    diffs = []

    def record(key, field, old, new, expected=None):
        item = {"sheet": key[0], "block": key[1], "coord": key[2], "field": field,
                "before": _short(old), "after": _short(new), "code": "D003" if field == "aggregation" else "V001"}
        if expected is not None and expected != old:
            item["expected"] = _short(expected)
        diffs.append(item)

    # Existing styles are immutable. Only append new private styles; each
    # referenced result is validated below, even for newly inserted cells.
    extra = new_styles[len(old_styles):]
    budget = sum("style" in step or (key not in before and i == 0 and "style_idx" not in step
                                     and step.get("op") != "set_chart")
                 for key, steps in requests.items() for i, step in enumerate(steps))
    if len(extra) > budget:
        record((None, None, None), "style:unrequested", len(old_styles), len(new_styles))
    for style in extra:
        style.getparent().remove(style)
    new_list = dst.find("StyleList")
    if new_list is not None and src.find("StyleList") is None and extra and not len(new_list) and not new_list.attrib:
        dst.remove(new_list)
    old_rest, new_rest = canonical_xml(src), canonical_xml(dst)
    if old_rest != new_rest:
        # Never disclose SQL, template data or parameters in a workbook-level diagnostic.
        record((None, None, None), "workbook", sha256(old_rest.encode()).hexdigest(), sha256(new_rest.encode()).hexdigest())
    for key in sorted(before.keys() | after.keys() | requests.keys()):
        original = before.get(key)
        actual = after.get(key)
        steps = requests.get(key, ())
        if actual is None or (original is None and not steps):
            record(key, "cell", original is not None, actual is not None)
            continue
        if original is not None and not steps:
            index = original.get("s", "")
            rebound = index.isdecimal() and len(old_styles) <= int(index) < len(new_styles)
            if not rebound and XML.tostring(original, with_tail=False) == XML.tostring(actual, with_tail=False):
                continue
        if original is None:
            base = parse_xml("<C><PrivilegeControl/><Expand/></C>")
        else:
            base = original
        left = _cell_fields(base, old_styles)
        right = _cell_fields(actual, new_styles)
        expected = dict(left)
        for step in steps:
            if step.get("op") == "set_chart":
                _expected_chart(expected, step, settings, {t.get("name") for t in src.findall("TableDataMap/TableData")})
                step = {name: step[name] for name in ("rs", "cs") if name in step}
            _expected(expected, step, new_styles)
        for field in sorted(expected.keys() | right.keys()):
            old, new, wanted = left.get(field), right.get(field), expected.get(field)
            if wanted != new:
                record(key, field, old if original is not None else None, new, wanted)
    return diffs
