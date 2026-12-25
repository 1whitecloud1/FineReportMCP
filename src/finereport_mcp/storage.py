"""Shared template I/O. Publish a checked file without replacing a concurrent edit."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from lxml import etree as XML

MAX_XML = 64 * 1024 * 1024
MAX_JSON = 32 * 1024 * 1024
MAX_ARCHIVE = 256 * 1024 * 1024


def bounded_json(data):
    """Strict JSON for untrusted templates and JSON-in-string arguments."""
    if not isinstance(data, (bytes, str)) or len(data) > MAX_JSON:
        raise ValueError('JSON 缺失或超过 32 MiB')
    if isinstance(data, str) and len(data.encode('utf8')) > MAX_JSON:
        raise ValueError('JSON 超过 32 MiB')

    def obj(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('JSON 属性重复')
        return result

    def invalid(_):
        raise ValueError('JSON 数据不是有限数值')

    def finite(value):
        import math
        number = float(value)
        return number if math.isfinite(number) else invalid(value)

    try:
        return json.loads(data, object_pairs_hook=obj, parse_constant=invalid, parse_float=finite)
    except RecursionError:
        raise ValueError('JSON 嵌套过深') from None


def publish(dst: Path, data: bytes) -> None:
    if dst.suffix.lower() not in ('.cpt', '.frm', '.fvs'):
        raise ValueError('仅可输出报表模板')
    if dst.exists():
        raise FileExistsError(f'目标已存在，拒绝覆盖 {dst.name}')
    from .publication import active_change
    change = active_change(dst)
    if change is not None:
        change.inspect(dst, data)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dst.parent, prefix='.fr-', delete=False) as tmp:
        staging = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            staging.unlink(missing_ok=True)
            raise
    try:
        if change is not None:
            change.recheck(dst, staging)
        if os.name == 'nt':
            os.rename(staging, dst)  # Windows rename fails if the target already exists.
        else:
            os.link(staging, dst)
        if change is not None:
            change.published = True
    finally:
        staging.unlink(missing_ok=True)


def parse_xml(data: bytes | str):
    if isinstance(data, str):
        data = data.encode('utf-8')
    if len(data) > MAX_XML:
        raise ValueError('XML 模板超过 64 MiB')
    if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
        raise ValueError('模板不能含外部实体或文档类型声明')
    parser = XML.XMLParser(strip_cdata=False, resolve_entities=False, no_network=True)
    root = XML.fromstring(data, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError('模板不能含文档类型声明')
    return root


def dump_xml(root) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + XML.tostring(root, encoding='utf-8') + b'\n'


def child(parent, tag):
    node = parent.find(tag)
    return node if node is not None else XML.SubElement(parent, tag)


def unique(nodes, label):
    items = list(nodes)
    if len(items) != 1:
        raise ValueError(f'{label} 匹配到 {len(items)} 项，需要唯一的名称或 ID')
    return items[0]


def is_formula(obj):
    """Recognize both the full class name and FineReport's compact class alias."""
    return obj is not None and (obj.get('class') == 'com.fr.base.Formula' or
                                (obj.get('t'), obj.get('class')) == ('Formula', 'Formula'))


def formula_node(cell, *, attributes=False):
    obj = cell.find('O') if cell is not None else None
    if is_formula(obj):
        return obj.find('Attributes') if attributes else obj
    return None
