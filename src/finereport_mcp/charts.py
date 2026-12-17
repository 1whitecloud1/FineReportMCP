"""Shared, narrowly scoped changes to FineReport chart definitions."""
from copy import deepcopy
from lxml import etree as XML

from .storage import child


def definitions(root):
    return [element for element in root.iter()
            if element.tag in ('MoreNameCDDefinition', 'OneValueCDDefinition') and element.find('TableData/Name') is not None]


def bindings(root):
    entries = [{'index': i, 'dataset': d.findtext('TableData/Name', '').strip(),
             'category': d.find('CategoryName').get('value') if d.find('CategoryName') is not None else None,
             'series': d.get('seriesName'),
             'values': ([d.get('valueName')] if d.tag == 'OneValueCDDefinition' else
                        [n.get('name') for n in d.findall('ChartSummaryColumn')])}
               for i, d in enumerate(definitions(root))]
    # FVS KPI2 uses the chartx field collection, not a legacy MoreNameCDDefinition.
    # It is a read-only binding here; bind() only edits the original two types.
    for provider in root.iter("ChartDataDefinitionProvider"):
        fields = provider.find("AbstractColumnFieldCollection")
        if fields is None or not fields.get("class", "").endswith(".KPIColumnFieldCollection"):
            continue
        display = fields.find("display/ColumnField/attr")
        value = fields.find("value/ColumnField/attr")
        entries.append(dict(index=len(entries), kind="kpi", dataset=provider.findtext("TableData/Name"),
                            category=display.get("fieldName") if display is not None else None,
                            values=[value.get("fieldName")] if value is not None else []))
    return entries


def bind(root, spec, datasets):
    defs = definitions(root)
    index = int(spec.get('index', 0))
    if not 0 <= index < len(defs):
        raise ValueError('找不到目标绑定，仅支持 MoreNameCDDefinition 或 OneValueCDDefinition')
    d = defs[index]
    if not any(k in spec for k in ('dataset', 'category', 'series', 'values')):
        raise ValueError('请指定 dataset/category/series/values')
    if 'dataset' in spec:
        if spec['dataset'] not in datasets:
            raise ValueError('目标数据集不存在')
        d.find('TableData/Name').text = XML.CDATA(spec['dataset'])
    if 'category' in spec:
        child(d, 'CategoryName').set('value', spec['category'])
    if 'series' in spec:
        if d.tag != 'OneValueCDDefinition':
            raise ValueError('当前图表的系列由多个度量列确定')
        d.set('seriesName', spec['series'])
    if 'values' not in spec:
        return
    values = spec['values']
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
        raise ValueError('values 必须是非空字段名数组')
    if d.tag == 'OneValueCDDefinition':
        if len(values) != 1:
            raise ValueError('单值图只接受一个度量')
        d.set('valueName', values[0])
        return
    cols = d.findall('ChartSummaryColumn')
    if not cols:
        raise ValueError('图表未包含可重用的度量列')
    for i, name in enumerate(values):
        if i < len(cols):
            col = cols[i]
        else:
            col = deepcopy(cols[-1])
            d.insert(d.index(cols[0]) + i, col)
        col.set('name', name)
        col.set('customName', name)
    for col in cols[len(values):]:
        d.remove(col)