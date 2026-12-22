"""FineReport 11 grid lengths, template font sizes and native diagonal headers."""
from __future__ import annotations

import re
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from lxml import etree as XML

from .input_checks import InputIssue
from .storage import child

# Confirmed with FU.valueOfPix(1, 96), PT.valueOf(1), and FRFont.SCALE_TO_FRSIZE.
# "ch" is the surviving MCP character-width convention, not a font measurement.
FU = {'fu': 1, 'px': 38100, 'pt': 50800, 'mm': 144000, 'cm': 1440000,
      'in': 3657600, 'ch': 290000}
FONT_SCALE = 8
DEFAULT_WIDTH = 2743200
DEFAULT_HEIGHT = 723900
PAPERS = {'A3': (297, 420), 'A4': (210, 297), 'A5': (148, 210),
          'letter': (215.9, 279.4), 'legal': (215.9, 355.6)}
SIDES = ('top', 'left', 'bottom', 'right')
# new PaperSetting() in the local 11.x engine, before any explicit Margin override.
DEFAULT_MARGINS = dict(top=987552, bottom=987552, left=2743200, right=2743200)
MAX_FU = 2147483647
_MEASURE = re.compile(r'(\+?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?)\s*([a-zA-Z]*)')


def length(value, default_unit=None, *, field='尺寸', allow_zero=True):
    """Numeric old calls retain their original unit. New strings have a unit suffix."""
    match = _MEASURE.fullmatch(str(value).strip()) if type(value) in (int, float, str) and len(str(value)) < 64 else None
    unit = (match[2].lower() or default_unit) if match else None
    if unit not in FU:
        raise InputIssue(f'{field} 需要非负尺寸，可写 90px、15pt、20mm、2cm、1in、10ch 或 38100fu')
    n = Decimal(match[1]) * FU[unit]
    if n > MAX_FU or (n < 1 and (n != 0 or not allow_zero)):
        raise InputIssue(f'{field} 超出有效范围，请核对数值与单位')
    return int(n.to_integral_value(rounding=ROUND_HALF_UP))


def measure(fu):
    return {key: round(fu / scale, 5) if scale != 1 else fu for key, scale in FU.items()}


ALIGN_MAP = {"center": 0, "left": 2, "right": 4}
VALIGN_MAP = {"middle": 0, "top": 1, "bottom": 3}


def normalize_style(spec, *, conditional=False):
    if not isinstance(spec, dict):
        raise InputIssue('style 应为对象')
    st = dict(spec)
    for key, values in (('align', ALIGN_MAP), ('valign', VALIGN_MAP)):
        if key not in st:
            continue
        value = st[key]
        if isinstance(value, str):
            value = value.strip().lower()
            if key == 'valign' and value == 'center':
                value = 'middle'
            if value in values:
                st[key] = value
                continue
        if type(value) is int and value in values.values():
            continue
        choices = 'left/center/right' if key == 'align' else 'top/middle/bottom（center 等同 middle）'
        raise InputIssue(f'style.{key} 可选 {choices}。需要默认对齐时省略该字段，不传 default')
    for key in ('bold', 'underline', 'italic', 'border'):
        if conditional and key == 'border':
            continue
        if key in st and type(st[key]) is not bool:
            raise InputIssue(f'style.{key} 应为布尔值 true 或 false')
    if not conditional and st.get('border') is False and 'border_color' in st:
        raise InputIssue('style.border=false 时请省略 border_color')
    for key in ('fg', 'bg', 'border_color'):
        value = st.get(key)
        if value is not None and type(value) is not int and not (
                isinstance(value, str) and re.fullmatch(r"(?:#(?:[a-fA-F0-9]{6}|[a-fA-F0-9]{8})|-?\d+)?", value.strip())):
            raise InputIssue(f"style.{key} 应为 #RRGGBB 或原生颜色整数")
    if 'font_size_pt' in st:
        if 'size' in st:
            raise InputIssue('style.font_size_pt 与原生 size 只能传一项')
        pts = st.pop('font_size_pt')
        if type(pts) not in (int, float):
            raise InputIssue('style.font_size_pt 应传磅数，如 15')
        st['size'] = str(pts) + 'pt'
    if 'size' in st:
        value = st['size']
        if isinstance(value, str) and value.strip().lower().endswith(('pt','px')):
            fu = length(value, field='style.size', allow_zero=False)
            if fu * FONT_SCALE % FU['pt']:
                raise InputIssue('style.size 须能精确表示为 1/8 磅的整数倍，如 15pt 或 16px')
            value = fu * FONT_SCALE // FU['pt']
        elif isinstance(value, str) and re.fullmatch(r'[0-9]{1,4}',value):
            value = int(value)
        if type(value) is not int or not 1 <= value <= 6000:
            raise InputIssue('style.size 应为 1–6000 的原生整数或带 pt、px 的字号，也可用 font_size_pt')
        st['size'] = value
    return st


def fr_convert_units(value: float, unit: str) -> dict:
    """换算 CPT 长度或字号。unit 可选 px（96 dpi）、pt、mm、cm、in、fu、ch（旧列宽）、font_raw（模板字号）。
    返回各单位数值及最近可用的 XML 字号。例如 value=15、unit="pt" 对应 font_raw=120。"""
    unit = unit.strip().lower()
    if unit not in {*FU, 'font_raw'}:
        raise InputIssue('unit 可选 px、pt、mm、cm、in、fu、ch、font_raw')
    if unit == 'font_raw':
        if not float(value).is_integer() or not 1 <= value <= 6000:
            raise InputIssue('font_raw 为 1–6000 的原生整数字号')
        value, unit = value / FONT_SCALE, 'pt'
    raw = length(value, unit)
    size = round(raw * FONT_SCALE / FU['pt'])
    return dict(ok=True, **measure(raw), dpi=96, font_raw=size if 1 <= size <= 6000 else None,
                font_exact=1 <= size <= 6000 and raw * FONT_SCALE == size * FU['pt'])


def diagonal(spec):
    """Produce a simple BiasTextPainter with native mixed content, not an image."""
    if not isinstance(spec, dict) or spec.keys() - {'labels','backslash'}:
        raise InputIssue('diagonal_header 仅支持 labels 数组和可选 backslash 布尔值')
    parts = spec.get('labels')
    if (not isinstance(parts, list) or len(parts) not in (2, 3)
            or any(not isinstance(s, str) or not s.strip() or len(s) > 128 or
                   re.search(r'[|\x00-\x1f]|\]\]>', s) for s in parts)):
        raise InputIssue('diagonal_header.labels 传两个或三个非空标题，每项至多 128 字且不含竖线或换行')
    back = spec.get('backslash', False)
    if type(back) is not bool:
        raise InputIssue('diagonal_header.backslash 需要布尔值')
    obj = XML.Element('O', t='BiasTextPainter')
    slash = XML.SubElement(obj, 'IsBackSlash', value=str(back).lower())
    slash.tail = XML.CDATA('|'.join(parts))
    return obj


def read_diagonal(obj):
    if obj is None or obj.get('t') != 'BiasTextPainter':
        return None
    direction = obj.find('IsBackSlash')
    return dict(labels=''.join(obj.itertext()).strip('\r\n').split('|'),
                backslash=direction is not None and direction.get('value') == 'true')


def simple_diagonal(obj):
    """Do not flatten existing custom angles, colours, or other extensions."""
    return (read_diagonal(obj) is not None and set(obj.attrib) == {'t'} and len(obj) == 1
            and obj[0].tag == 'IsBackSlash' and not len(obj[0]) and set(obj[0].attrib) == {'value'}
            and obj[0].get('value') in ('true','false') and not (obj[0].text or '').strip()
            and not (obj.text or '').strip())


PAPER_KEYS = {'paper', 'paper_width', 'paper_height', 'orientation', 'margins_mm'}


def paper_values(paper):
    """Return physical width, height, orientation and margins, including native defaults."""
    if paper is None:
        paper = XML.Element('PaperSetting')
    size = paper.find('PaperSize')
    margin = paper.find('Margin')
    mode = paper.get('orientation', '0')
    if mode not in ('0', '1'):
        raise InputIssue('无法识别纸张方向')
    width, height = (int(size.get(k, '0')) if size is not None else n*FU['mm']
                     for k,n in zip(('width','height'), PAPERS['A4']))
    margins = {k: int(margin.get(k, v)) if margin is not None else v for k,v in DEFAULT_MARGINS.items()}
    return width, height, mode == '1', margins


def paper_config(op, existing=None, *, building=False, design_width=0):
    """Pure projection. Preserve vendor metadata and all unspecified sides during edits."""
    common = PAPER_KEYS | {'freeze','repeat_rows','repeat_cols','auto_fit_paper'}
    allowed = common | ({'paper_width_emu','paper_height_emu'} if building else {'op','sheet','block'})
    if op.keys() - allowed:
        raise InputIssue('页面设置含未知字段。支持 paper、paper_width、paper_height、orientation、margins_mm、freeze、repeat_rows、repeat_cols、auto_fit_paper')
    node = deepcopy(existing) if existing is not None else XML.Element('PaperSetting')
    if len(node.findall('PaperSize')) > 1 or len(node.findall('Margin')) > 1:
        raise InputIssue('纸幅或边距不唯一，无法安全编辑')
    width, height, landscape, margins = paper_values(node)
    if building:
        margins = dict.fromkeys(SIDES, 360000)
    fixed = {'paper_width', 'paper_height', 'paper_width_emu', 'paper_height_emu'}
    if 'paper' in op:
        if fixed.intersection(op) or not isinstance(op['paper'], str) or op['paper'] not in PAPERS:
            raise InputIssue('paper 请选择 A3、A4、A5、letter、legal，不可同时指定自定义纸幅')
        width, height = (round(n*FU['mm']) for n in PAPERS[op['paper']])
    if 'orientation' in op:
        if op['orientation'] not in ('portrait','landscape'):
            raise InputIssue('orientation 可选 portrait 或 landscape')
        landscape = op['orientation'] == 'landscape'
        node.set('orientation', '1' if landscape else '0')
    if 'margins_mm' in op:
        incoming = op['margins_mm']
        if not isinstance(incoming, dict) or not incoming or incoming.keys() - set(SIDES):
            raise InputIssue('margins_mm 需传 top、left、bottom、right 中的至少一项')
        for side, value in incoming.items():
            if type(value) not in (int, float):
                raise InputIssue('margins_mm 传非负毫米数')
            margins[side] = length(value, 'mm', field='margins_mm')
    for dim in ('paper_width','paper_height'):
        if dim in op and dim+'_emu' in op:
            raise InputIssue('同一方向的纸张尺寸不得重复指定')
        if dim in op or dim+'_emu' in op:
            raw = op.get(dim, op.get(dim+'_emu'))
            if dim == 'paper_width' and dim not in op and raw in (0, '0'):
                continue
            n = length(raw, None if dim in op else 'fu', field=dim, allow_zero=False)
            if dim == 'paper_width':
                width = n
            else:
                height = n
    fit = op.get('auto_fit_paper')
    if 'auto_fit_paper' in op and type(fit) is not bool:
        raise InputIssue('auto_fit_paper 必须是布尔值')
    if fit and ('paper' in op or 'paper_width' in op or 'paper_height' in op):
        raise InputIssue('固定纸幅与 auto_fit_paper=true 冲突，请只选一种')
    if building:
        # Old callers without a paper preset use the original grow-to-design-width rule.
        implicit = not (PAPER_KEYS & op.keys() or op.get('paper_width_emu'))
        if fit or (fit is None and implicit):
            d = design_width + max(2000000, margins['left'] + margins['right'])
            if landscape:
                height = max(height, d)
            else:
                width = max(d, 28560000, width if op.get('paper_width_emu') else 0)
    w,h = (height,width) if landscape else (width,height)
    if (max(w,h) > MAX_FU or min(margins.values()) < 0 or
            w <= margins['left']+margins['right'] or h <= margins['top']+margins['bottom']):
        raise InputIssue('纸张尺寸超出范围或边距占满可用纸幅')
    if building or {'paper','paper_width','paper_height'} & op.keys():
        child(node, 'PaperSize').attrib.update(dict(width=str(width),height=str(height)))
    if building or 'margins_mm' in op:
        for side in SIDES if building else op['margins_mm']:
            child(node, 'Margin').set(side, str(margins[side]))
    return node
