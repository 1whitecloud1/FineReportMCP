"""Shared CPT editing context. All mutations are private until a checked save-as."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
import re
from lxml import etree as XML

from .input_checks import InputIssue
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .grid_engine import _grid, _sheet, _parse_color
from .storage import child, dump_xml, parse_xml, publish, unique
from .xml_engine import check_xml_semantics, next_version_viewlet, parse_a1, to_a1

FU_PER_PIXEL = 38100  # FineReport FU.valueOfPix(1, 96)


def keys(spec, allowed, label='配置', *, empty=False):
    if not isinstance(spec, dict) or (not empty and not spec):
        raise ValueError(f'{label}需要非空对象')
    extra = spec.keys() - set(allowed)
    if extra:
        raise ValueError(f'{label}有未知字段 ' + ', '.join(sorted(extra)))


def named(value, label='名称'):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f'{label}不能为空、带控制字符或首尾空白')
    return value


def boolean(value):
    if type(value) is not bool:
        raise ValueError('请传布尔值 true 或 false')
    return str(value).lower()


def string(value, label):
    if not isinstance(value, str):
        raise ValueError(f'{label}需要字符串')
    return value


def formula(value, label):
    body = named(value, label).removeprefix('=').strip()
    return '=' + named(body, label)


def number(value, low=0, high=100000, *, integer=False):
    if type(value) not in (int, float) or (integer and type(value) is not int) or not low <= value <= high or not isfinite(value):
        raise ValueError(f'数值应在 {low} 到 {high} 之间' + ('且为整数' if integer else ''))
    return value


def pixels(value, *, positive=False):
    return str(round(number(value, 1 if positive else 0, 50000) * FU_PER_PIXEL))


def color(value):
    if type(value) is not int and not (isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value)):
        raise ValueError('请使用 #RRGGBB 或有符号颜色整数')
    n = _parse_color(value)
    if n is None or isinstance(value, bool) or not -(2 ** 31) <= n <= 2 ** 31 - 1:
        raise ValueError('请使用 #RRGGBB 或有符号颜色整数')
    return str(n)


def put(parent, tag, value):
    if value is None:
        drop(parent, tag)
    else:
        child(parent, tag).text = XML.CDATA(str(value).replace(']', ']A'))


def text(node, path):
    return node.findtext(path, '').strip().replace(']A', ']')


def drop(parent, *tags):
    for sub in list(parent):
        if sub.tag in tags:
            parent.remove(sub)


def address(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z]{1,3}[1-9][0-9]{0,9}', value.strip()):
        raise InputIssue('coord 应传 A1 格式的单个坐标，例如 F3')
    x, y = parse_a1(value)
    if y >= 2**31 - 1:
        raise ValueError('行号超出原生整数范围')
    return to_a1(x, y)


def coord_of(c):
    return to_a1(int(c.get('c')), int(c.get('r')))


def position(value, length):
    return number(value, 1, length, integer=True) - 1


def attrs(node, path):
    sub = node.find(path)
    return dict(sub.attrib) if sub is not None else {}


def grid_cell(group, coord, create=False, *, inspection=None):
    x, y = parse_a1(address(coord))
    if group is None:
        raise InputIssue('当前 sheet 或 block 没有单元格网格，请用 fr_inspect_grid 查看结构')
    found = []
    for c in group.findall('C'):
        i, j = int(c.get('c')), int(c.get('r'))
        if i <= x < i + int(c.get('cs', 1)) and j <= y < j + int(c.get('rs', 1)):
            anchor = coord_of(c)
            end = to_a1(i + int(c.get('cs', 1)) - 1, j + int(c.get('rs', 1)) - 1)
            if inspection is not None:
                inspection.update(requested_coord=to_a1(x, y), anchor_coord=anchor,
                                  merged_range=f"{anchor}:{end}" if anchor != end else None)
            elif (i, j) != (x, y):
                raise InputIssue(f'coord {to_a1(x,y)} 位于合并区域 {anchor}:{end}，请使用左上角 {anchor}')
            found.append(c)
    if not found and create:
        c = XML.SubElement(group, 'C', c=str(x), r=str(y))
        child(c, 'PrivilegeControl')
        child(c, 'Expand')
        return c
    if not found:
        raise InputIssue(f'coord {to_a1(x,y)} 在此工作表和分块没有已定义的单元格，请用 fr_inspect_grid 核对')
    if len(found) > 1:
        raise InputIssue(f'coord {to_a1(x,y)} 存在重叠单元格，请先检查合并区域')
    return found[0]


class CPT:
    def __init__(self, viewlet, sheet=None, block=0, *, floats=False):
        self.cfg = Settings.load()
        src = resolve_viewlet_path(viewlet, self.cfg, must_exist=True)
        if src.suffix.lower() != '.cpt':
            raise ValueError('仅支持 .cpt 模板')
        self.rel = to_viewlet_relpath(src, self.cfg)
        self.src, self.raw = src, src.read_bytes()
        self.root = parse_xml(self.raw)
        if self.root.tag != 'WorkBook':
            raise ValueError('模板没有 WorkBook 根节点')
        try:
            self.report = _sheet(self.root, sheet)
        except ValueError:
            raise InputIssue('sheet 未匹配唯一工作表，请用 fr_inspect_grid 核对工作表名') from None
        if self.report is None:
            raise ValueError('没有可用工作表')
        self.sheet = self.report.get('name', '')
        try:
            self.block = number(block, 0, 2**31-1, integer=True)
            self.grid = self.report if floats else _grid(self.report, block)
        except ValueError:
            raise InputIssue('block 应为从 0 开始的已有网格编号，请用 fr_inspect_grid 核对') from None
        self.cells = self.grid.find('CellElementList')
        self.datasets = {n.get('name') for n in self.root.findall('TableDataMap/TableData')}
        self.warnings = []

    def cell(self, coord, create=False, *, inspection=None):
        return grid_cell(self.cells, coord, create, inspection=inspection)

    def style(self, index):
        styles = self.root.findall('StyleList/Style')
        if not 0 <= int(index) < len(styles):
            raise ValueError('样式索引无效')
        return styles[int(index)]

    def register_style(self, style):
        table = child(self.root, 'StyleList')
        key = XML.tostring(style, with_tail=False)
        for i, item in enumerate(table.findall('Style')):
            if XML.tostring(item, with_tail=False) == key:
                return str(i)
        index = len(table.findall('Style'))
        table.append(deepcopy(style))
        return str(index)

    def save(self, output_viewlet, *, dry_run=False, **result):
        output = (next_version_viewlet(self.rel, self.cfg.reportlets_dir) if output_viewlet is None
                  else named(output_viewlet, '输出路径'))
        dst = resolve_viewlet_path(output, self.cfg)
        if dst.suffix.lower() != '.cpt':
            raise ValueError('输出需要 .cpt 后缀')
        if dst.exists():
            raise FileExistsError('目标已存在，拒绝覆盖')
        data = dump_xml(self.root)
        checked = parse_xml(data)
        if XML.tostring(checked) != XML.tostring(self.root):
            raise ValueError('另存回读不一致')
        report = check_xml_semantics(data.decode('utf8'), checked, reportlets_dir=self.cfg.reportlets_dir)
        if not report['passed']:
            raise ValueError('模板语义检查失败 ' + str([i for i in report['issues'] if i['level'] == 'FAIL'][:3]))
        self.warnings.extend(f"{i['code']} {i['title']}" for i in report['issues'] if i['level'] == 'WARN')
        if (resolve_viewlet_path(self.rel, self.cfg, must_exist=True) != self.src
                or self.src.read_bytes() != self.raw):
            return dict(ok=False, status='blocked', code='P002', error='单元格操作期间源模板已发生变化')
        if dry_run:
            result.update(dry_run=True, bytes_written=0)
        else:
            publish(dst, data)
        return dict(ok=True, source_viewlet=self.rel, output_viewlet=to_viewlet_relpath(dst, self.cfg),
                    sheet=self.sheet, block=self.block, warnings=list(dict.fromkeys(self.warnings)), **result)

