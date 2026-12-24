"""CPT properties, presentation, sort definitions and interaction inspection."""
from __future__ import annotations

import re
from typing import Any
from lxml import etree as XML

from .cell_io import CPT, address, attrs, boolean, child, color, coord_of, drop, formula, keys, named, number, put, string, text
from .grid_engine import _replace, _style_xml, _patch_style, StyleRegistry
from .storage import parse_xml
from .cell_widgets import build_dictionary, describe_widget, describe_dictionary
from .cell_rules import describe_rules
from .dataset_io import _formula
from .data_columns import column_summary
from .grid_units import FONT_SCALE, normalize_style, read_diagonal

GUI = {'preview_content': 'previewContent', 'print_content': 'printContent', 'print_zero': 'printZeroValue',
       'preview_background': 'previewBackground', 'print_background': 'printBackground',
       'hide_overflow': 'hideTextWhenOverflow'}
ADJUST = {'none': '0', 'height': '1', 'width': '2', 'default': '3'}
EXPAND = {'none': None, 'vertical': '0', 'horizontal': '1'}
PARENTS = [('left_parent', 'left'), ('top_parent', 'up')]
SORT = {'asc': '升序', 'desc': '降序', 'none': '不排序'}


def _inverse(mapping, value):
    return next((k for k, v in mapping.items() if v == value), value)


def _sort(c):
    path = 'Expand/cellSortAttr/'
    header = attrs(c, path + 'sortHeader')
    return dict(rules=[{'kind': el.tag, 'coord': el.get('sortArea'), 'order': _inverse(SORT, el.get('sortRule'))}
                       for el in c.findall(path + 'sortExpressions/*')],
                header=header.get('headerArea'), sort_area=header.get('sortArea'),
                clickable=c.find(path + 'sortHeader/sortItem') is not None,
                legacy_order=attrs(c, 'Expand').get('order'), legacy_formula=text(c, 'Expand/SortFormula'))


def _properties(c):
    exp, gui = attrs(c, 'Expand'), attrs(c, 'CellGUIAttr')
    flag = int(exp.get('extendable', '0'))
    result = dict(expand=_inverse(EXPAND, exp.get('dir')), horizontal_stretch=not bool(flag & 1),
                  vertical_stretch=not bool(flag & 2), multiple=int(exp.get('multiNumber', 1)),
                  adjust=_inverse(ADJUST, gui.get('adjustmode', '3')), tooltip=text(c, 'CellGUIAttr/ToolTipText'),
                  gui=gui, page=attrs(c, 'CellPageAttr'))
    for key, attr in PARENTS:
        result[key] = exp.get(attr, 'none' if exp.get(attr + 'ParentDefault') == 'false' else 'default')
    return result


def check_parent_cycle(cells, c):
    graph = {coord_of(node): [address(e.get(k)) for e in node.findall('Expand') for k in ('left', 'up') if e.get(k)]
             for node in cells.findall('C')}
    done, visiting = set(), set()

    def visit(key):
        if key in visiting:
            raise ValueError('父格存在循环引用 ' + key)
        if key in done:
            return
        visiting.add(key)
        for target in graph.get(key, []):
            visit(target)
        visiting.remove(key)
        done.add(key)
    visit(coord_of(c))


def fr_set_cell_properties(viewlet: str, coord: str, properties: dict[str, Any], sheet: str | None = None,
                           block: int = 0, output_viewlet: str | None = None) -> dict:
    """另存 CPT。properties 可设 expand(none/vertical/horizontal)、left_parent/top_parent(坐标/default/none)、
    horizontal_stretch/vertical_stretch、multiple、adjust(default/none/height/width)、tooltip、preview_content、
    print_content、print_zero、preview_background、print_background、hide_overflow、行分页 page_before/page_after、
    列分页 page_before_column/page_after_column，insert_policy 支持 original、empty、{mode:"default",value:1}。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord, True)
    p = properties
    flags = {'horizontal_stretch': 1, 'vertical_stretch': 2}
    pages = {'page_before': 'pageBeforeRow', 'page_after': 'pageAfterRow',
             'page_before_column':'pageBeforeColumn','page_after_column':'pageAfterColumn'}
    keys(p, {*flags, *pages, *GUI, 'expand', 'multiple', 'left_parent', 'top_parent', 'adjust', 'tooltip','insert_policy'})
    if 'insert_policy' in p:
        from .form_native import set_policy
        set_policy(c,p['insert_policy'])
    exp = child(c, 'Expand')
    if 'expand' in p:
        if p['expand'] not in EXPAND:
            raise ValueError('expand 使用 none/vertical/horizontal')
        exp.attrib.pop('dir', None)
        if p['expand'] != 'none':
            exp.set('dir', EXPAND[p['expand']])
    if 'multiple' in p:
        exp.set('multiNumber', str(number(p['multiple'], 1, 10000, integer=True)))
    for key, mask in flags.items():
        if key in p:
            boolean(p[key])
            f = int(exp.get('extendable', 0))
            exp.set('extendable', str(f & ~mask if p[key] else f | mask))
    for key, attr in PARENTS:
        if key in p:
            exp.attrib.pop(attr, None)
            exp.attrib.pop(attr + 'ParentDefault', None)
            if p[key] != 'default':
                exp.set(attr + 'ParentDefault', 'false')
                if p[key] != 'none':
                    ref = address(p[key])
                    doc.cell(ref)
                    exp.set(attr, ref)
    if {'left_parent', 'top_parent'} & p.keys():
        check_parent_cycle(doc.cells, c)
    for key in GUI.keys() & p.keys():
        child(c, 'CellGUIAttr').set(GUI[key], boolean(p[key]))
    for key in pages.keys() & p.keys():
        child(c, 'CellPageAttr').set(pages[key], boolean(p[key]))
    if 'adjust' in p:
        if p['adjust'] not in ADJUST:
            raise ValueError('adjust 使用 default/none/height/width')
        child(c, 'CellGUIAttr').set('adjustmode', ADJUST[p['adjust']])
    if 'tooltip' in p:
        if p['tooltip'] is not None:
            string(p['tooltip'], 'tooltip')
        put(child(c, 'CellGUIAttr'), 'ToolTipText', p['tooltip'])
    return doc.save(output_viewlet, coord=coord_of(c), properties=_properties(c))


def _style_info(s):
    font = attrs(s, 'FRFont')
    if font.get('size', '').isdigit():
        font['font_size_pt'] = int(font['size']) / FONT_SCALE
    mask = int(font.get('style', 0))
    return dict(attributes=dict(s.attrib), font=font, bold=bool(mask & 1), italic=bool(mask & 2),
                fg=attrs(s, 'FRFont/foreground/FineColor').get('color', font.get('foreground')),
                bg=attrs(s, 'Background/color/FineColor').get('color', attrs(s, 'Background').get('color')),
                format=text(s, 'Format'), format_class=attrs(s, 'Format').get('class'),
                border={n.tag: dict(n.attrib, color=attrs(n, 'color/FineColor').get('color')) for n in s.findall('Border/*')})


def validate_style(spec):
    spec = normalize_style(spec)
    allowed = {'font', 'size', 'align', 'valign', 'bold', 'italic', 'underline', 'fg', 'bg', 'border',
               'border_color', 'format', 'borders', 'date_format'}
    keys(spec, allowed, '样式')
    for k in {'bold', 'italic', 'underline', 'border'} & spec.keys():
        boolean(spec[k])
    for k in {'fg', 'bg', 'border_color'} & spec.keys():
        if k != 'bg' or spec[k] is not None:
            color(spec[k])
    if 'font' in spec:
        named(spec['font'], '字体')
    if 'format' in spec and spec['format'] is not None:
        named(spec['format'], '数字格式')
    if spec.get('border') is False and 'border_color' in spec:
        raise ValueError('关闭边框时不能指定 border_color')
    for k in ('align', 'valign'):
        if k in spec and type(spec[k]) not in (str, int):
            raise ValueError('对齐方式无效')
    if 'size' in spec:
        number(spec['size'], 1, 6000, integer=True)
    if 'format' in spec and 'date_format' in spec:
        raise ValueError('数字格式与日期格式不能同时设置')
    if 'date_format' in spec:
        named(spec['date_format'], '日期格式')
    _style_xml({k: v for k, v in spec.items() if k not in ('italic', 'date_format')})
    return spec


def patch_style(doc, c, spec):
    spec = validate_style(spec)
    # Work on a private copy of the selected style. Reuse the existing grid style codec.
    original = doc.style(c.get('s')) if c.get('s') is not None else parse_xml(_style_xml({})[1])
    reg = StyleRegistry([XML.tostring(original, encoding='unicode', with_tail=False)])
    temp = XML.Element('C', s='0')
    core = {k: v for k, v in spec.items() if k not in ('italic', 'borders', 'date_format')}
    if core:
        _patch_style(temp, {'style': core}, reg)
    s = parse_xml(reg.styles[int(temp.get('s'))])
    if 'italic' in spec:
        font = child(s, 'FRFont')
        font.set('style', str((int(font.get('style', '0')) & ~2) | (2 if spec['italic'] else 0)))
    if 'date_format' in spec:
        fmt = XML.Element('Format', {'class': 'java.text.SimpleDateFormat'})
        fmt.text = XML.CDATA(named(spec['date_format'], '日期格式'))
        _replace(s, 'Format', fmt, first=True)
    if 'borders' in spec:
        keys(spec['borders'], ('top', 'bottom', 'left', 'right'), '边框')
        for side, options in spec['borders'].items():
            keys(options, ('style', 'color'))
            line = child(child(s, 'Border'), side.title())
            if 'style' in options:
                line.set('style', str(number(options['style'], 0, 13, integer=True)))
            if 'color' in options:
                line.attrib.pop('color', None)
                child(child(line, 'color'), 'FineColor').attrib.update({'color': color(options['color']), 'hor':'-1', 'ver':'-1'})
    c.set('s', doc.register_style(s))
    return _style_info(s)


def fr_set_cell_style(viewlet: str, coord: str, style: dict[str, Any], sheet: str | None = None,
                      block: int = 0, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """另存 CPT 单元格样式。align 用 left/center/right，valign 用 top/middle/bottom，兼容 center。dry_run=true 校验但不写文件。。支持 font,font_size_pt(磅) 或 size(原生整数每磅 8 单位，或 "15pt"),bold,italic,underline,align,valign,fg,bg,format,date_format,
    border,border_color,borders。如 {"bold":true,"borders":{"bottom":{"style":1,"color":"#336699"}}}。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord, True)
    return doc.save(output_viewlet, dry_run=dry_run, coord=coord_of(c), style=patch_style(doc, c, style))


def _display(c):
    present = c.find('Present')
    if present is not None:
        kind = {'FormulaPresent':'formula', 'CurrencyLinePresent':'currency', 'DictPresent':'dictionary'}
        return {'kind': kind.get(present.get('class','').split('.')[-1], 'other'),
                'class': present.get('class'), 'formula': text(present, 'Content'),
                'dictionary': describe_dictionary(present), 'currency': attrs(present, 'CurrencyLineAttr')}
    return {'kind': next((k for k, tag in DISPLAY.items() if attrs(c, 'CellGUIAttr').get(tag) == 'true'), 'default')}


DISPLAY = {'html': 'showAsHTML', 'image': 'showAsImage', 'default': 'showAsDefault'}


def fr_set_cell_display(viewlet: str, coord: str, kind: str, options: dict[str, Any] | None = None,
                        sheet: str | None = None, block: int = 0, output_viewlet: str | None = None) -> dict:
    """设置 CPT 单元格形态，不改原值。kind 为 default/html/image/formula(options.formula)、currency(int_part,deci_part)
    或 dictionary（options 用 fr_set_widget_dictionary 的 dictionary 格式）。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord, True)
    opts = {} if options is None else options
    gui = child(c, 'CellGUIAttr')
    for tag in (*DISPLAY.values(), 'showAsDownload'):
        gui.attrib.pop(tag, None)
    drop(c, 'Present')
    if kind in DISPLAY:
        keys(opts, (), empty=True)
        gui.set(DISPLAY[kind], 'true')
    elif kind == 'formula':
        keys(opts, {'formula'})
        put(XML.SubElement(c, 'Present', {'class':'com.fr.base.present.FormulaPresent'}), 'Content',
            formula(opts.get('formula'), '形态公式'))
    elif kind == 'currency':
        keys(opts, {'int_part', 'deci_part'}, empty=True)
        present = XML.SubElement(c, 'Present', {'class':'com.fr.report.cell.cellattr.CurrencyLinePresent'})
        XML.SubElement(present, 'CurrencyLineAttr', intPart=str(number(opts.get('int_part', 5), 1, 30, integer=True)),
                       deciPart=str(number(opts.get('deci_part', 2), 0, 12, integer=True)))
    elif kind == 'dictionary':
        XML.SubElement(c, 'Present', {'class':'com.fr.base.present.DictPresent'}).append(build_dictionary(doc, opts))
    else:
        raise ValueError('不支持的形态')
    return doc.save(output_viewlet, coord=coord_of(c), display=_display(c))


def apply_expanded_sort(c, rules, header, clickable, lookup):
    """One writer for the legacy cell API and typed column batches."""
    coord = coord_of(c)
    exp = child(c, 'Expand')
    drop(exp, 'cellSortAttr', 'SortFormula')
    exp.attrib.pop('order', None)
    boolean(clickable)
    if not isinstance(rules, list):
        raise ValueError('rules 需要数组')
    if header is not None:
        header = address(header)
    if clickable and not header:
        raise ValueError('允许点击排序时请指定表头 header')
    if rules or header:
        sort = child(exp, 'cellSortAttr')
        expressions = child(sort, 'sortExpressions')
        seen = set()
        for rule in rules:
            keys(rule, {'coord', 'order'})
            area = address(rule.get('coord', coord))
            lookup(area)
            order = rule.get('order', 'asc')
            if area in seen or order not in ('asc', 'desc'):
                raise ValueError('排序列重复或方向无效')
            seen.add(area)
            XML.SubElement(expressions, 'cellSortExpression', sortRule=SORT[order], sortArea=area)
        h = XML.SubElement(sort, 'sortHeader', sortArea=coord_of(c))
        if header:
            lookup(header)
            h.set('headerArea', address(header))
        if clickable:
            for order in SORT.values():
                XML.SubElement(XML.SubElement(h, 'sortItem', sortRule=order), 'FineColor', color='-14606046', hor='-1', ver='-1')


def fr_set_cell_sort(viewlet: str, coord: str, rules: list[dict[str, str]], header: str | None = None,
                     clickable: bool = False, sheet: str | None = None, block: int = 0,
                     output_viewlet: str | None = None) -> dict:
    """替换扩展后排序，rules 按优先级传 [{"coord":"B2","order":"desc"}]，支持 asc/desc。header 为表头坐标，
    clickable 开启点击排序。空 rules 且省略 header 则清除。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord)
    apply_expanded_sort(c, rules, header, clickable, doc.cell)
    return doc.save(output_viewlet, coord=coord_of(c), sort=_sort(c))


def fr_inspect_cell_properties(viewlet: str, coord: str, sheet: str | None = None, block: int = 0) -> dict:
    """合并区域只读检查自动返回左上角，requested_coord 是原坐标，anchor_coord 为编辑坐标，merged_range 为范围。按坐标查看 CPT 单元格的内容、扩展、父格、样式、形态、排序、控件、字典、校验、条件与超链接。"""
    doc = CPT(viewlet, sheet, block)
    location = {}
    c = doc.cell(coord, inspection=location)
    value = c.find('O')
    data_column = column_summary(c)
    content = {}
    if value is not None:
        content = dict(type=value.get('t','text'), binding=attrs(value,'Attributes'))
        if value.get('t') == 'DSColumn':
            content['group'] = attrs(value,'RG')
            content['aggregation'] = data_column['aggregation']
            content['mode'] = data_column['mode']
        elif value.get('class') == 'com.fr.base.Formula':
            content['formula'] = text(value,'Attributes')
        elif value.get('t') == 'BiasTextPainter':
            content['diagonal_header'] = read_diagonal(value)
        elif value.get('t') not in ('Image','CC','XMLable'):
            content['text'] = text(c, 'O')[:4096]
    return dict(viewlet=doc.rel, sheet=doc.sheet, block=block, coord=coord_of(c), cell=dict(c.attrib), content=content,
                **location, data_column=data_column,
                properties=_properties(c), sort=_sort(c), style=_style_info(doc.style(c.get('s'))) if 's' in c.attrib else None,
                display=_display(c), widget=describe_widget(c), conditions=describe_rules(c, False), hyperlinks=describe_rules(c, True))


_QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")
_REF = re.compile(r'(?<![\w.!])\$?([A-Za-z]{1,3})\$?([1-9]\d*)(?![\w.(])')


def _references(c, datasets):
    cells, names = set(), set()
    for n in c.iter():
        if not isinstance(n.tag, str):
            continue
        if n.tag == 'Expand':
            cells.update(n.get(k).upper() for k in ('left','up') if n.get(k))
        if n.tag in ('cellSortExpression','sortHeader'):
            cells.update(n.get(k).upper() for k in ('sortArea','headerArea') if n.get(k) and n.get(k) != '0')
        if n.get('dsName'):
            names.add(n.get('dsName'))
        if n.tag == 'TableData' and n.find('Name') is not None:
            names.add(text(n,'Name'))
        if n.tag not in ('Formula', 'FormulaDict', 'SortFormula', 'Content', 'Attributes'):
            continue
        parent = n.getparent()
        if n.tag in ('Attributes','Content') and 'Formula' not in parent.get('class',''):
            continue
        expr = (n.text or '').strip()
        cells.update((col+row).upper() for col, row in _REF.findall(_QUOTED.sub(' ', expr)))
        names.update(name for name in datasets if name and _formula(expr, name, None)[1])
    return cells, names


def fr_inspect_cell_interactions(viewlet: str, coord: str, sheet: str | None = None, block: int = 0) -> dict:
    """检查当前 CPT 网格的父格、公式、排序、条件、控件事件、字典、跳转、数据集及引用该格的单元格。仅静态分析。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord)
    coord = coord_of(c)
    deps, names = _references(c, doc.datasets)
    owners = [coord_of(n) for n in doc.cells.findall('C') if n is not c and coord in _references(n, set())[0]]
    links = describe_rules(c, True)
    for link in links:
        if link.get('reportlet'):
            from .config import resolve_viewlet_path
            try:
                # Native ReportletName starts with a single slash relative to reportlets.
                path = link['reportlet'].removeprefix('/')
                link['local_target_exists'] = resolve_viewlet_path(path, doc.cfg).is_file()
            except ValueError:
                link['local_target_exists'] = False
    known = {coord_of(n) for n in doc.cells.findall('C')}
    return dict(viewlet=doc.rel, sheet=doc.sheet, block=block, coord=coord, references=sorted(deps - {coord}),
                referenced_by=owners[:200], referenced_by_count=len(owners), unlisted_cells=sorted(deps - known),
                datasets=sorted(names), missing_local_datasets=sorted(names - doc.datasets), hyperlinks=links,
                properties=_properties(c), formula=text(c, 'O/Attributes') if attrs(c, 'O').get('class') == 'com.fr.base.Formula' else None,
                display=_display(c), widget=describe_widget(c), conditions=describe_rules(c, False), sort=_sort(c),
                scope='仅同一网格静态引用。范围只提取端点，空白格不一定缺失。跨表、动态脚本和插件联动需实机复核。')
