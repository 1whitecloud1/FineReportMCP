"""CPT worksheet float elements. Distances in public arguments are 96-dpi pixels."""
from __future__ import annotations
from copy import deepcopy
from pathlib import Path
from typing import Any
from io import BytesIO
import base64
from lxml import etree as XML

from . import charts
from .cells import patch_style
from .cell_io import CPT, FU_PER_PIXEL, attrs, child, drop, keys, named, number, pixels, position, put, text
from .storage import unique
from .tabular import _pack

FLOAT = 'com.fr.report.cell.FloatElement'
DIMENSIONS = dict(x='leftDistance', y='topDistance', width='width', height='height')


def _group(doc):
    group = doc.report.find('FloatElementList')
    if group is None:
        group = XML.Element('FloatElementList')
        grid = doc.report.find('CellElementList')
        if grid is None:
            raise ValueError('该工作表不支持悬浮元素')
        doc.report.insert(doc.report.index(grid)+1, group)
    return group


def _name(node):
    return attrs(node, 'FloatElementName').get('name', '')


def _find(doc, name):
    named(name, '悬浮元素名称')
    return unique((n for n in _group(doc).findall(FLOAT) if _name(n) == name), f'悬浮元素 {name}')


def _info(node):
    loc = attrs(node,'Location')
    obj = node.find('O')
    kind = {'Image':'image', 'CC':'chart', None:'text'}.get(obj.get('t'),'other') if obj is not None else 'empty'
    index = 1 + sum(1 for _ in node.itersiblings(tag=FLOAT, preceding=True))
    result = dict(name=_name(node), kind=kind, position=index,
                  style_idx=attrs(node,'Style').get('index'),
                  **{k:int(loc.get(a,0))/FU_PER_PIXEL for k,a in DIMENSIONS.items()})
    if kind == 'chart':
        result['bindings'] = charts.bindings(obj)
    if kind == 'text':
        result['text'] = text(node,'O')[:4096]
    result['hyperlinks'] = [n.get('name') for n in node.findall('NameJavaScriptGroup/NameJavaScript')]
    return result


def _image(doc, filename):
    from PIL import Image
    raw = named(filename, '图片路径')
    path = Path(raw)
    if '..' in path.parts or raw.startswith(('\\\\','//')) or ':' in raw[len(path.drive):]:
        raise ValueError('图片路径无效')
    root = doc.cfg.reportlets_dir.resolve()
    path = (root / path).resolve()
    if not path.is_relative_to(root) and not (doc.cfg.excel_dir and path.is_relative_to(doc.cfg.excel_dir.resolve())):
        raise ValueError('图片需在 reportlets 或 FR_EXCEL_DIR 中')
    if not path.is_file() or path.suffix.lower() not in ('.jpg','.jpeg','.png') or path.stat().st_size > 6*1024*1024:
        raise ValueError('请使用 6 MiB 以内的 PNG 或 JPEG')
    with Image.open(path, formats=['PNG','JPEG']) as im:
        if im.width * im.height > 16000000:
            raise ValueError('图片超过 1600 万像素')
        out = BytesIO()
        im.convert('RGBA').save(out, format='PNG')
    encoded = base64.a85encode(_pack(out.getvalue()), wrapcol=72).decode('ascii').replace(']', ']A')
    if len(encoded) > 8000000:
        raise ValueError('图片编码过大，请缩小图片')
    obj = XML.Element('O', t='Image')
    child(obj,'IM').text = XML.CDATA(encoded + '~\n')
    return obj


def _rename(doc, node, name):
    named(name, '悬浮元素名称')
    if any(_name(n).casefold() == name.casefold() and n is not node for n in _group(doc).findall(FLOAT)):
        raise ValueError('悬浮元素重名')
    child(node, 'FloatElementName').set('name', name)


def _patch(doc, node, spec, adding=False):
    group = _group(doc)
    if 'new_name' in spec:
        _rename(doc, node, spec['new_name'])
        doc.warnings.append('请复核按原悬浮元素名称引用的脚本和图表联动')
    loc = child(node,'Location')
    for k, key in DIMENSIONS.items():
        if k in spec:
            value = pixels(spec[k], positive=k in ('width','height'))
            loc.set(key, value)
            if k in ('x','y') and key+'_inClippedPage' in loc.attrib:
                loc.set(key+'_inClippedPage', value)
    if 'position' in spec:
        layers = group.findall(FLOAT)
        idx = position(spec['position'], len(layers))
        layers.remove(node)
        if layers:
            group.remove(node)
            if idx == len(layers):
                layers[-1].addnext(node)
            else:
                layers[idx].addprevious(node)
    obj = node.find('O')
    if 'text' in spec:
        if obj is not None and obj.get('t') is not None:
            raise ValueError('仅文本悬浮元素可设置 text')
        if not isinstance(spec['text'], str):
            raise ValueError('text 须为字符串')
        put(node,'O',spec['text'])
    if 'image_path' in spec:
        if obj is not None and obj.get('t') != 'Image':
            raise ValueError('仅图片悬浮元素可替换图片')
        image = _image(doc, spec['image_path'])
        if obj is None:
            node.append(image)
        else:
            node.replace(obj, image)
    if 'binding' in spec:
        if obj is None or obj.get('t') != 'CC':
            raise ValueError('仅图表支持 binding')
        keys(spec['binding'], {'index','dataset','category','series','values'})
        binding = spec['binding']
        if 'index' in binding:
            number(binding['index'], integer=True)
        for field in {'dataset','category','series'} & binding.keys():
            named(binding[field], field)
        charts.bind(obj, binding, doc.datasets)
    if obj is not None and obj.get('t') == 'CC' and (adding or 'binding' in spec):
        if any(b['dataset'] not in doc.datasets for b in charts.bindings(obj)):
            raise ValueError('图表引用目标模板中不存在的数据集')
    if 'style_idx' in spec and 'style' in spec:
        raise ValueError('style 与 style_idx 二选一')
    if 'style_idx' in spec:
        idx = number(spec['style_idx'], integer=True)
        doc.style(idx)
        child(node,'Style').set('index', str(idx))
    if 'style' in spec:
        temp = XML.Element('C')
        old = attrs(node,'Style').get('index')
        if old is not None:
            temp.set('s', old)
        patch_style(doc, temp, spec['style'])
        child(node,'Style').set('index', temp.get('s'))
    if node.find('Style') is None:
        if doc.root.find('StyleList/Style') is not None:
            child(node,'Style').set('index', '0')
        else:
            temp = XML.Element('C')
            patch_style(doc, temp, {'border':False})
            child(node,'Style').set('index', temp.get('s'))


def fr_list_float_elements(viewlet: str, sheet: str | None = None) -> dict:
    """按工作表列出 CPT 悬浮文本、图片、图表的名称、位置尺寸(像素)、层次顺序（1 为最底层）、样式索引和图表绑定。"""
    doc = CPT(viewlet, sheet, floats=True)
    items = [_info(n) for n in doc.report.findall('FloatElementList/' + FLOAT)]
    return dict(viewlet=doc.rel, sheet=doc.sheet, count=len(items), elements=items)


def fr_add_float_element(viewlet: str, name: str, kind: str, spec: dict[str, Any], sheet: str | None = None,
                         output_viewlet: str | None = None) -> dict:
    """添加 CPT 悬浮元素。kind=text(text)、image(image_path)、chart(source_coord 或 source_name)、copy(source_name)。
    spec 可传 x,y,width,height(像素),position(从1),style 或 style_idx。图表和复制可给 source_viewlet/source_sheet、binding。"""
    doc = CPT(viewlet, sheet, floats=True)
    group = _group(doc)
    allowed = {'text':{'text'}, 'image':{'image_path'}, 'copy':{'source_name','source_sheet','source_viewlet','binding'},
               'chart':{'source_coord','source_name','source_sheet','source_viewlet','binding','source_block'}}
    if kind not in allowed:
        raise ValueError('kind 使用 text/image/chart/copy')
    keys(spec, allowed[kind] | set(DIMENSIONS) | {'position','style','style_idx'})
    node = XML.Element(FLOAT)
    child(node, 'FloatElementName')
    child(node, 'PrivilegeControl')
    child(node, 'Location')
    if kind in ('chart','copy'):
        if ('source_name' in spec) == ('source_coord' in spec):
            raise ValueError('请提供 source_name 或 source_coord 其中之一')
        if 'source_name' in spec and 'source_block' in spec:
            raise ValueError('source_block 仅适用于 source_coord')
        source = CPT(spec.get('source_viewlet',viewlet), spec.get('source_sheet', sheet if 'source_viewlet' not in spec else None),
                     spec.get('source_block',0), floats='source_name' in spec)
        if 'source_name' in spec:
            node = deepcopy(_find(source, spec['source_name']))
            idx = attrs(node,'Style').get('index')
            if idx is not None and source.rel != doc.rel:
                child(node,'Style').set('index', doc.register_style(source.style(idx)))
        else:
            chart = source.cell(spec['source_coord']).find("O[@t='CC']")
            if chart is None:
                raise ValueError('源单元格没有图表')
            node.append(deepcopy(chart))
        if kind == 'chart' and node.find("O[@t='CC']") is None:
            raise ValueError('请选择图表来源')
    elif not (allowed[kind] & spec.keys()):
        raise ValueError('缺少文本或图片路径')
    _rename(doc, node, name)
    group.append(node)
    if 'source_name' not in spec:
        spec = dict({'x':0,'y':0,'width':240,'height':80}, **spec)
    _patch(doc, node, spec, True)
    return doc.save(output_viewlet, element=_info(node))


def fr_edit_float_element(viewlet: str, name: str, changes: dict[str, Any], sheet: str | None = None,
                          output_viewlet: str | None = None) -> dict:
    """按名称编辑悬浮元素并另存。changes 支持 new_name,x,y,width,height,position(从1),text,image_path,style,style_idx,binding。"""
    doc = CPT(viewlet, sheet, floats=True)
    node = _find(doc, name)
    keys(changes, {*DIMENSIONS,'new_name','position','text','image_path','binding','style','style_idx'})
    _patch(doc, node, changes)
    return doc.save(output_viewlet, element=_info(node))


def fr_delete_float_element(viewlet: str, name: str, sheet: str | None = None,
                            output_viewlet: str | None = None) -> dict:
    """按工作表和唯一名称移除一个悬浮元素，另存。需复核跨表脚本引用。"""
    doc = CPT(viewlet, sheet, floats=True)
    group = _group(doc)
    group.remove(_find(doc, name))
    if not len(group):
        doc.report.remove(group)
    doc.warnings.append('请复核指向该悬浮元素的脚本和联动')
    return doc.save(output_viewlet, deleted=name)
