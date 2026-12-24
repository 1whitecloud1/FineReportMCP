"""Editors and value dictionaries for CPT cells, separate from parameter-panel widgets."""
from __future__ import annotations
from typing import Any
import re
from lxml import etree as XML

from .input_checks import InputIssue
from .cell_io import CPT, attrs, boolean, child, coord_of, drop, formula, keys, named, number, put, string, text
from .grid_engine import _replace
from .tabular import fields

WIDGETS = dict(text='TextEditor', textarea='TextArea', number='NumberEditor', date='DateEditor',
               combo='ComboBox', combo_check='ComboCheckBox', checkbox='CheckBox', radio='RadioGroup',
               checkbox_group='CheckBoxGroup', tree_combo='TreeComboBoxEditor', tree='TreeEditor',
               file='MultiFileEditor', button='FreeButton')
TREES = {'tree', 'tree_combo'}
CHOICE = {'combo', 'combo_check', 'radio', 'checkbox_group'} | TREES
TEXT = {'text', 'textarea'}
NUMERIC = {'min':'minValue', 'max':'maxValue', 'allow_negative':'allowNegative', 'allow_decimals':'allowDecimals',
           'decimal_places':'maxDecimalLength', 'integer_digits':'maxIntegerLength'}


def build_dictionary(doc, spec, *, server_fields=None):
    keys(spec, {'dataset', 'key', 'value', 'items', 'formula'}, '数据字典')
    elem = XML.Element('Dictionary')
    if 'items' in spec:
        keys(spec, {'items'})
        elem.set('class', 'com.fr.data.impl.CustomDictionary')
        entries = child(elem, 'CustomDictAttr')
        items = spec['items']
        if not isinstance(items, list) or not items:
            raise InputIssue('dictionary items 应为非空的 [{key,value}] 数组')
        seen = set()
        for item in items:
            keys(item, {'key', 'value'})
            if any(type(item.get(k)) not in (str, int, float) for k in ('key', 'value')):
                raise InputIssue('dictionary 每项需提供 key 和 value')
            k = named(str(item['key']), '字典键')
            if k in seen:
                raise InputIssue('dictionary 字典键重复')
            seen.add(k)
            XML.SubElement(entries, 'Dict', key=k, value=str(item['value']))
    elif 'formula' in spec:
        keys(spec, {'formula'})
        elem.set('class', 'com.fr.data.impl.FormulaDictionary')
        put(elem, 'FormulaDict', formula(spec['formula'], '字典公式'))
    else:
        ds = named(spec.get('dataset'), '数据集名')
        matches = [t for t in doc.root.findall('TableDataMap/TableData') if t.get('name') == ds]
        remote = (server_fields or {}).get(ds)
        if (remote and matches) or (not remote and len(matches) != 1):
            raise InputIssue('dictionary.dataset 不存在或重名，请用 fr_list_datasets 核对')
        k = named(spec.get('key'), '实际值字段')
        v = named(spec.get('value'), '显示值字段')
        if remote:
            if k not in remote or v not in remote:
                raise InputIssue('dictionary 服务器数据集不含所需字段')
        elif matches[0].get('class','').endswith('.EmbeddedTableData'):
            cols = fields(matches[0])[0]
            if any(cols.count(n) != 1 for n in (k, v)):
                raise InputIssue('dictionary 内置表字典字段缺失或有重名')
        elem.set('class', 'com.fr.data.impl.TableDataDictionary')
        XML.SubElement(elem, 'FormulaDictAttr', kiName=k, viName=v)
        table = XML.SubElement(child(elem, 'TableDataDictAttr'), 'TableData', {'class':'com.fr.data.impl.NameTableData'})
        put(table, 'Name', ds)
    return elem


def describe_dictionary(node):
    d = node.find('Dictionary')
    if d is None:
        return None
    return {'class': d.get('class'), 'dataset': text(d, 'TableDataDictAttr/TableData/Name'),
            'fields': attrs(d, 'FormulaDictAttr'), 'formula': text(d, 'FormulaDict'),
            'item_count': len(d.findall('CustomDictAttr/Dict')),
            'items': [dict(e.attrib) for e in d.findall('CustomDictAttr/Dict')[:100]]}


def widget_kind(w):
    return next((k for k, v in WIDGETS.items() if w.get('class') == 'com.fr.form.ui.' + v), 'other')


def describe_widget(c):
    w = c.find('Widget')
    if w is None:
        return None
    return dict(type=widget_kind(w), **{'class': w.get('class')}, name=attrs(w, 'WidgetName').get('name'),
                label=text(w, 'Text'), watermark=text(w, 'watermark'), widget_attr=attrs(w, 'WidgetAttr'),
                required=(text(w, 'allowBlank') or attrs(w, 'TextAttr').get('allowBlank')) == 'false',
                message=text(w, 'EMSG'), number=attrs(w, 'NumberAttr'), tree=attrs(w, 'TreeAttr'),
                file=attrs(w, 'FileAttr'), regex=attrs(w, 'Reg/CusReg').get('ct'),
                dictionary=describe_dictionary(w), levels=[describe_dictionary(n) for n in w.findall('TreeNodeAttr')],
                events=[lst.get('event') for lst in w.findall('Listener')])


def fr_set_cell_widget(viewlet: str, coord: str, widget_type: str, options: dict[str, Any] | None = None,
                       sheet: str | None = None, block: int = 0, output_viewlet: str | None = None,
                       replace: bool = False, dry_run: bool = False) -> dict:
    """先用 fr_inspect_cell_properties 核对原控件和合并范围。dry_run=true 只试改。配置单元格控件。text,textarea,number,date,combo,combo_check,checkbox,radio,checkbox_group,tree_combo,tree,file,button。
    options 可传 name、description 以及适用的 label/watermark/leaf_only/full_path。文件控件可传 {max_files:1,image_types:["png","jpg"],max_size_kb:2048,image_preview:true}，预览需浏览器验证。更换类型或 none 移除要 replace=true。"""
    doc = CPT(viewlet, sheet, block)
    c = configure_widget(doc, coord, widget_type, options, replace)
    return doc.save(output_viewlet, dry_run=dry_run, coord=coord_of(c), widget=describe_widget(c))


def configure_widget(doc, coord, widget_type, options, replace):
    c = doc.cell(coord, True)
    old = c.find('Widget')
    kind = widget_type
    opts = {} if options is None else options
    boolean(replace)
    if kind not in WIDGETS and kind != 'none':
        raise InputIssue('widget_type 可选 ' + '、'.join(WIDGETS) + ' 或 none')
    if old is not None and widget_kind(old) != kind and not replace:
        raise InputIssue(f'coord {coord_of(c)} 已有 {widget_kind(old)} 控件，目标 widget_type={kind}。'
                         '更换或移除控件会移除旧事件和字典，请核对后明确传 replace=true')
    if kind == 'none':
        if old is None or opts:
            raise InputIssue('widget_type=none 仅用于移除已有控件，需 replace=true 且不传 options')
        drop(c, 'Widget')
        return c
    supported = {'name', 'description'}
    if kind == 'button':
        supported.add('label')
    if kind in TEXT | {'number'}:
        supported.add('watermark')
    if kind in TREES:
        supported.update(['leaf_only', 'full_path'])
    if kind == 'file':
        supported.update({'max_files','image_types','max_size_kb','image_preview'})
    if not isinstance(opts, dict) or opts.keys() - supported:
        raise InputIssue(f'options 与 {kind} 不匹配，允许字段 ' + '、'.join(sorted(supported)))
    if old is None or widget_kind(old) != kind:
        w = XML.Element('Widget', {'class':'com.fr.form.ui.' + WIDGETS[kind]})
        _replace(c, 'Widget', w)
        child(child(w, 'WidgetAttr'), 'PrivilegeControl')
        if kind in TEXT:
            child(w, 'TextAttr')
            child(w, 'Reg').set('class','com.fr.form.ui.reg.NoneReg')
        if kind == 'date':
            child(w, 'DateAttr')
        if kind in TREES:
            child(w, 'TreeAttr')
            child(w, 'isLayerBuild').set('isLayerBuild', 'false')
            child(w, 'isAutoBuild').set('autoBuild', 'false')
            child(w, 'isPerformanceFirst').set('performanceFirst', 'false')
        if kind == 'button':
            put(w, 'Text', '按钮')
        elif kind == 'file':
            child(w, 'FileAttr').set('maxlength', '1')
        else:
            child(child(w, 'NumberAttr') if kind == 'number' else w, 'widgetValue')
    else:
        w = old
    if 'name' in opts:
        name = named(opts['name'], '控件名')
        if any(n.get('name','').casefold() == name.casefold() and n.getparent() is not w for n in doc.root.iter('WidgetName')):
            raise InputIssue(f'coord {coord_of(c)} 控件名重复')
        if w.find('WidgetName') is None:
            w.insert(0, XML.Element('WidgetName'))
        w.find('WidgetName').set('name', name)
    if 'description' in opts:
        child(w, 'WidgetAttr').set('description', string(opts['description'], 'description'))
    if 'label' in opts:
        put(w, 'Text', string(opts['label'], 'label'))
    if 'watermark' in opts:
        put(w, 'watermark', string(opts['watermark'], 'watermark'))
    for k, attr in [('leaf_only', 'selectLeafOnly'), ('full_path', 'returnFullPath')]:
        if k in opts:
            child(w, 'TreeAttr').set(attr, boolean(opts[k]))
    if 'max_files' in opts:
        child(w, 'FileAttr').set('maxlength', str(number(opts['max_files'], 1, 100, integer=True)))
    if kind=='file':
        attr=child(w,'FileAttr')
        if 'image_types' in opts:
            types=opts['image_types']
            if not isinstance(types,list) or not types or any(t not in ('jpg','jpeg','png','gif','webp','bmp') for t in types):
                raise InputIssue('image_types 传 jpg/jpeg/png/gif/webp/bmp 数组')
            attr.set('accept','|'.join(dict.fromkeys(types)))
        if 'max_size_kb' in opts:
            attr.set('maxSize',str(float(number(opts['max_size_kb'],1,102400,integer=True))))
        if 'image_preview' in opts:
            boolean(opts['image_preview'])
            from .form_native import image_preview
            image_preview(w,opts['image_preview'])
    return c


def fr_set_widget_dictionary(viewlet: str, coord: str, dictionary: dict[str, Any], sheet: str | None = None,
                             block: int = 0, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """替换下拉、单复选组或树控件数据字典。传 {dataset,key,value}、{items:[{key,value}]}、{formula}。
    树可用 {levels:[字典,...]}。{clear:true} 清除。"""
    doc = CPT(viewlet, sheet, block)
    c = configure_dictionary(doc, coord, dictionary)
    return doc.save(output_viewlet, dry_run=dry_run, coord=coord_of(c), widget=describe_widget(c))


def configure_dictionary(doc, coord, dictionary):
    c = doc.cell(coord)
    w = c.find('Widget')
    if w is None or widget_kind(w) not in CHOICE:
        raise InputIssue(f'coord {coord_of(c)} 请先设置支持字典的选择控件')
    keys(dictionary, {'levels','clear','items','formula','dataset','key','value'}, '字典')
    drop(w, 'TreeNodeAttr', 'Dictionary')
    if 'levels' in dictionary:
        keys(dictionary, {'levels'})
        levels = dictionary['levels']
        if widget_kind(w) not in TREES or not isinstance(levels, list) or not levels:
            raise InputIssue('dictionary 仅树控件支持非空 levels 列表')
        for spec in levels:
            XML.SubElement(w, 'TreeNodeAttr').append(build_dictionary(doc, spec))
    elif 'clear' in dictionary:
        if len(dictionary) != 1 or dictionary['clear'] is not True:
            raise InputIssue('dictionary 清空字典请仅传 clear=true')
    else:
        if widget_kind(w) in TREES and 'dataset' not in dictionary:
            raise InputIssue('dictionary 树的单字典需要数据集，分层字典请使用 levels')
        d = build_dictionary(doc, dictionary)
        anchor = w.find('widgetValue')
        w.insert(w.index(anchor) if anchor is not None else len(w), d)
    return c


def fr_set_widget_validation(viewlet: str, coord: str, validation: dict[str, Any], sheet: str | None = None,
                             block: int = 0, output_viewlet: str | None = None, dry_run: bool = False) -> dict:
    """设置填报控件校验。required、message；文本 regex（null 清除）；数字 min/max、decimal_places、integer_digits、
    allow_negative、allow_decimals。模板只写入规则，不提交数据。"""
    doc = CPT(viewlet, sheet, block)
    c = doc.cell(coord)
    w = c.find('Widget')
    if w is None or widget_kind(w) in ('other', 'button', 'checkbox'):
        raise InputIssue(f'coord {coord_of(c)} 请先选择支持校验的填报控件')
    kind = widget_kind(w)
    allowed = {'required', 'message'}
    if kind == 'number':
        allowed.update(NUMERIC)
    if kind in TEXT:
        allowed.add('regex')
    keys(validation, allowed, '校验')
    if 'required' in validation:
        boolean(validation['required'])
        flag = boolean(not validation['required'])
        put(w, 'allowBlank', flag)
        if kind in TEXT:
            child(w, 'TextAttr').set('allowBlank', flag)
    if 'message' in validation:
        put(w, 'EMSG', string(validation['message'], 'message'))
    if 'regex' in validation:
        pattern = validation['regex']
        reg = XML.Element('Reg', {'class': 'com.fr.form.ui.reg.' + ('NoneReg' if pattern is None else 'CustomReg')})
        if pattern is not None:
            try:
                re.compile(named(pattern, '正则表达式'))
            except (re.error, OverflowError) as exc:
                raise InputIssue('validation.regex 正则表达式无效') from None
            XML.SubElement(reg, 'CusReg', ct=pattern)
        _replace(w, 'Reg', reg)
    if kind == 'number':
        n = child(w, 'NumberAttr')
        for k in NUMERIC.keys() & validation.keys():
            v = validation[k]
            if v is None:
                n.attrib.pop(NUMERIC[k], None)
            elif k.startswith('allow_'):
                n.set(NUMERIC[k], boolean(v))
            elif k in ('min', 'max'):
                n.set(NUMERIC[k], str(number(v, -1e308, 1e308)))
            else:
                n.set(NUMERIC[k], str(number(v, 0 if k == 'decimal_places' else 1, 30, integer=True)))
        if float(n.get('minValue', '-inf')) > float(n.get('maxValue', 'inf')):
            raise InputIssue(f'coord {coord_of(c)} min 不能超过 max')
        if n.get('allowNegative') == 'false' and float(n.get('maxValue', 'inf')) < 0:
            raise InputIssue(f'coord {coord_of(c)} 禁止负数时 max 不能小于 0')
    return doc.save(output_viewlet, dry_run=dry_run, coord=coord_of(c), widget=describe_widget(c))
