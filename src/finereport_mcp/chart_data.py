"""Chart source definitions: explicit columns or direct cell references, never inferred SQL."""
from __future__ import annotations

from lxml import etree as XML

from .cell_io import address, grid_cell, keys, named, number, put
from .chart_model import COMMON, FUNCTIONS, data_parts, empty_pie_category, source_model
from .data_columns import _schema
from .storage import child, unique

BINDING = {'source','dataset','category','series','values','aggregation'}


def _values(values):
    if not isinstance(values,list) or not 1 <= len(values) <= 128:
        raise ValueError('values 应为 1 到 128 列的数组')
    names = [named(v,'值字段') for v in values]
    if len(set(names)) != len(names):
        raise ValueError('值字段重复')
    return names


def _function(value):
    if not isinstance(value,str) or value not in FUNCTIONS:
        raise ValueError('汇总仅支持 none/sum/count/average/min/max')
    return FUNCTIONS[value]


def _formula(node, ref):
    if node.get('t') not in (None,'Formula','XMLable') or node.get('class') not in (None,'Formula','com.fr.base.Formula'):
        raise ValueError('未知公式对象')
    if len(node.findall('Attributes'))>1 or any(c.tag!='Attributes' for c in node):
        raise ValueError('单元格引用包含未知扩展')
    node.set('t','Formula')
    node.set('class','Formula')
    node.text=None
    put(node,'Attributes','='+address(ref))


def _top(node):
    XML.SubElement(node,'Top',topCate='-1',topValue='-1',isDiscardOtherCate='false',
                   isDiscardOtherSeries='false',isDiscardNullCate='false',isDiscardNullSeries='false')


def create_data(container, kind, spec):
    keys(spec,BINDING,'图表数据')
    values = _values(spec.get('values'))
    category = named(spec.get('category'),'分类字段或单元格')
    if kind in ('combo','dual_axis') and (len(values)!=2 or 'series' in spec):
        raise ValueError('组合图和双轴图需要两个值列，不接受另一个系列字段')
    if kind=='combo':
        maps=XML.SubElement(XML.SubElement(container,'CustomDefinition'),'DefinitionMapList')
        for layer, name in zip(('column','line'),values):
            group=XML.SubElement(maps,'DefinitionMap',key=layer)
            create_data(group,layer,dict(spec,values=[name]))
        return
    if spec.get('source','dataset')=='cells':
        if {'dataset','series','aggregation'} & spec.keys():
            raise ValueError('单元格图只接受 category、values 引用')
        node=XML.SubElement(container,'NormalReportDataDefinition')
        series=XML.SubElement(node,'Series')
        for label in values:
            item=XML.SubElement(series,'SeriesDefinition')
            put(child(item,'SeriesName'),'O',address(label))
            _formula(child(child(item,'SeriesValue'),'O'),label)
        _formula(child(child(node,'Category'),'O'),category)
        _top(node)
        return
    if spec.get('source','dataset')!='dataset':
        raise ValueError('source 只能是 dataset 或 cells')
    ds=named(spec.get('dataset'),'数据集')
    one='series' in spec
    if one and len(values)!=1:
        raise ValueError('含系列字段的图表必须有且只有一个值列')
    fun=_function(spec.get('aggregation','none'))
    node=XML.SubElement(container,'OneValueCDDefinition' if one else 'MoreNameCDDefinition')
    if one:
        node.attrib.update(dict(seriesName=named(spec['series']),valueName=values[0],function=fun))
    _top(node)
    table=XML.SubElement(node,'TableData',{'class':'com.fr.data.impl.NameTableData'})
    put(table,'Name',ds)
    XML.SubElement(node,'CategoryName',value=category)
    if not one:
        for value in values:
            XML.SubElement(node,'ChartSummaryColumn', name=value, customName=value, function=fun)


def _require_size(values, nodes):
    if not nodes or len(values)!=len(nodes):
        raise ValueError('局部重绑必须保留原有系列数量、汇总与样式；增减系列请创建新图')


def patch_data(definition, changes):
    keys(changes, BINDING | {'component'}, '图表数据')
    parts=data_parts(definition)
    if definition.tag=='CustomDefinition':
        # Component is an explicit index: never silently change the first layer.
        index=number(changes.get('component'),0,len(parts)-1,integer=True)
    elif 'component' in changes or len(parts)!=1:
        raise ValueError('仅组合图可指定 component')
    else:
        index=0
    d=parts[index]
    original=source_model(d)
    if not (set(changes)-{'source','component'}):
        raise ValueError('没有需要修改的绑定字段')
    if changes.get('source', original['source']) != original['source']:
        raise ValueError('局部重绑不能更换数据来源类型')
    values=_values(changes['values']) if 'values' in changes else None
    if original['source']=='cells':
        if {'dataset','series','aggregation'} & changes.keys():
            raise ValueError('单元格来源不接受数据集或汇总')
        cat='Category/O' if d.tag=='NormalReportDataDefinition' else 'meterDefinitionName/O'
        val='Series/SeriesDefinition/SeriesValue/O' if d.tag=='NormalReportDataDefinition' else 'meterDefinitionValue/O'
        if 'category' in changes:
            _formula(unique(d.findall(cat),'分类引用'),changes['category'])
        if values is not None:
            refs=d.findall(val)
            _require_size(values,refs)
            for ref,value in zip(refs,values):
                _formula(ref,value)
        return
    if d.tag not in COMMON or original['source']!='dataset':
        raise ValueError('定义仅支持读取')
    if 'dataset' in changes:
        table=unique(d.findall('TableData'),'数据源')
        unique(table.findall('Name'),'数据集')
        put(table,'Name',named(changes['dataset']))
    if d.tag=='MeterTableDefinition':
        if 'aggregation' in changes or 'series' in changes:
            raise ValueError('仪表盘字段只接受 category 和单值')
        meter=unique(d.findall('MeterTable201109'),'仪表盘字段')
        if 'category' in changes:
            meter.set('name',named(changes['category']))
        if values is not None:
            _require_size(values,[meter])
            meter.set('value',values[0])
        return
    if 'category' in changes:
        if len(d.findall('CategoryName'))>1:
            raise ValueError('多分类定义只读')
        child(d,'CategoryName').set('value',named(changes['category']))
    if d.tag=='OneValueCDDefinition':
        cols=[d]
        if 'series' in changes:
            d.set('seriesName',named(changes['series']))
    else:
        cols=d.findall('ChartSummaryColumn')
        if 'series' in changes:
            raise ValueError('多值定义的系列由值列决定')
    if values is not None:
        _require_size(values,cols)
        for col,value in zip(cols,values):
            col.set('valueName' if col is d else 'name',value)
    if 'aggregation' in changes:
        for col in cols:
            col.set('function',_function(changes['aggregation']))


def validate_sources(definition, root, cells, own_coord, *, retained_kind=None, server_fields=None):
    parts=data_parts(definition)
    if not parts or any(p.tag not in COMMON for p in parts):
        raise ValueError('图表数据定义不可安全写回')
    if definition.tag=='CustomDefinition':
        maps=definition.findall('DefinitionMapList/DefinitionMap')
        if len(maps)!=len(parts) or any(len(m)!=1 or m[0] is not p for m,p in zip(maps,parts)):
            raise ValueError('组合图含未知系列定义')
    deps=[]
    for d in parts:
        src=source_model(d)
        if src['source']=='cells':
            refs=[*src['values']]
            if d.tag=='NormalReportDataDefinition':
                if len(d.findall('Series'))!=1 or len(d.findall('Category/O'))>1:
                    raise ValueError('无法证明单元格分类或系列唯一')
                for item in d.findall('Series/SeriesDefinition'):
                    unique(item.findall('SeriesValue/O'),'系列值')
                    labels=item.findall('SeriesName/O')
                    if labels:
                        label=unique(labels,'系列名')
                        if label.get('t') or len(label):
                            if label.get('class') not in ('Formula','com.fr.base.Formula'):
                                raise ValueError('未知的单元格系列名对象')
                            expr=unique(label.findall('Attributes'),'系列名公式').text or ''
                            if not expr.startswith('='):
                                raise ValueError('系列名不是单元格引用')
                            refs.append(expr[1:])
            else:
                unique(d.findall('meterDefinitionValue/O'),'仪表值')
                if len(d.findall('meterDefinitionName/O'))>1:
                    raise ValueError('仪表名不唯一')
            if src['category']:
                refs.append(src['category'])
            if not src['values']:
                raise ValueError('无单元格来源')
            for ref in refs:
                if address(ref)==own_coord:
                    raise ValueError('图表不允许引用自身')
                cell=grid_cell(cells,ref)
                if cell.find('O') is None or cell.find("O[@t='CC']") is not None:
                    raise ValueError('单元格引用没有可验证的值 '+ref)
            deps.append(dict(source='cells',cells=refs))
        else:
            if src['source']!='dataset' or len(d.findall('TableData/Name'))!=1 or len(d.findall('CategoryName'))>1:
                raise ValueError('未知或重复的数据集来源')
            table=unique(d.findall('TableData'),'数据集')
            if table.get('class')!='com.fr.data.impl.NameTableData' or len(table.find('Name')):
                raise ValueError('无法确认图表绑定的数据集类型')
            if d.tag=='MeterTableDefinition':
                unique(d.findall('MeterTable201109'),'仪表字段')
            fields=(server_fields or {}).get(src['dataset']) or _schema(root,src['dataset'])
            if not fields:
                raise ValueError('无法从模板证明数据集字段：'+src['dataset'])
            used=list(src['values'])
            if not used:
                raise ValueError('图表没有值列')
            for role in ('category','series'):
                if role=='category' and '无' not in fields and empty_pie_category(retained_kind,src):
                    continue
                if src[role] not in (None,''):
                    used.append(src[role])
            if any(not x or x not in fields for x in used):
                raise ValueError('分类、系列或值列不在数据集字段中：'+str(used))
            deps.append(dict(source='dataset',dataset=src['dataset'],fields=used))
    return deps