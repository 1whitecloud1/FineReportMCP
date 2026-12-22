"""Ordered CPT hyperlink and highlight lists, retaining unedited native nodes."""
from __future__ import annotations
from copy import deepcopy
from typing import Any
from math import isfinite
from urllib.parse import urlsplit
from lxml import etree as XML

from .cell_io import CPT, attrs, boolean, child, color, coord_of, drop, keys, named, number, pixels, position, put, text
from .grid_units import normalize_style
from .config import resolve_viewlet_path
from .gates import run_js_gate
from .grid_engine import OP_CODE_MAP, _build_highlights_xml, _build_hyperlinks_xml
from .storage import parse_xml, unique

PREFIX = 'com.fr.report.cell.cellattr.highlight.'
LINKS = {'report': 'com.fr.js.ReportletHyperlink', 'web': 'com.fr.js.WebHyperlink', 'js': 'com.fr.js.JavaScriptImpl'}


def _check_js(doc, code):
    if not isinstance(code, str) or not code.strip():
        raise ValueError('请输入 JavaScript')
    gate = run_js_gate(code, settings=doc.cfg)
    if not gate['passed']:
        raise ValueError('JS 检查失败 ' + ','.join(x['code'] for x in gate['checks'] if x['level'] == 'FAIL'))
    doc.warnings.extend(x['code'] + ' ' + x['title'] for x in gate['checks'] if x['level'] == 'WARN')


def _link(doc, name, spec):
    kind = spec.get('type', 'report')
    common = {'type', 'params'}
    if kind not in LINKS:
        raise ValueError('链接类型使用 report、web 或 js')
    if kind == 'js':
        keys(spec, common | {'code'})
        code = spec.get('code')
        _check_js(doc, code)
    else:
        keys(spec, common | {'target', 'width', 'height', 'dialog_title'} | ({'url'} if kind == 'web' else {'reportlet','show_pi'}))
        for field in ('width', 'height'):
            if field in spec:
                number(spec[field], 1, 30000, integer=True)
        if 'show_pi' in spec:
            boolean(spec['show_pi'])
        if spec.get('target', '_blank') not in ('_blank', '_self', '_dialog', '_parent', '_top'):
            raise ValueError('不支持的链接打开方式')
        if 'dialog_title' in spec:
            named(spec['dialog_title'], '弹窗标题')
            if kind != 'report' or spec.get('target') != '_dialog':
                raise ValueError('dialog_title 仅适用于报表链接的 _dialog')
        if kind == 'web':
            url = named(spec.get('url'), '网址')
            parsed = urlsplit(url)
            if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username is not None or parsed.password is not None or any(c.isspace() for c in url):
                raise ValueError('网址需为不含账号信息的 HTTP/HTTPS 链接')
        else:
            path = named(spec.get('reportlet'), '目标报表')
            target = resolve_viewlet_path(path, doc.cfg)
            if target.suffix.lower() not in ('.cpt','.frm','.fvs'):
                raise ValueError('请提供目标模板路径')
            if not target.is_file():
                doc.warnings.append('目标模板在本地不存在，请确认部署路径')
    params = spec.get('params', {})
    if not isinstance(params, dict) or any(type(v) not in (str,int,float,bool) for v in params.values()):
        raise ValueError('params 使用参数名与标量值的对象')
    for k, value in params.items():
        named(k, '参数名')
        if isinstance(value, float) and not isfinite(value):
            raise ValueError('链接参数不能是非有限数字')
    # Reuse the native reportlet writer for parameter objects and dialog metadata.
    data = dict(spec, name=name, reportlet=spec.get('reportlet', 'template.cpt'))
    data['params'] = {k: str(v).replace(']', ']A') for k,v in params.items()}
    node = parse_xml(_build_hyperlinks_xml([data]))[0]
    outer = node.find('JavaScript')
    inner = outer.find('JavaScript')
    if kind == 'js':
        outer.set('class', LINKS[kind])
        outer.append(inner.find('Parameters'))
        outer.remove(inner)
        put(outer, 'Content', code)
    elif kind == 'web':
        # The native dialog attribute belongs to ReportletHyperlink only.
        drop(inner, 'Attr')
        for e in (outer, inner):
            e.set('class', LINKS[kind])
        dest = inner.find('ReportletName')
        dest.tag = 'URL'
        dest.attrib.clear()
        put(inner, 'URL', url)
    return node


def _condition(spec, depth=0):
    if depth > 8:
        raise ValueError('条件嵌套过深')
    keys(spec, {'formula', 'op', 'value', 'all', 'any'}, '条件')
    if 'formula' in spec:
        keys(spec, {'formula'})
        node = XML.Element('Condition', {'class':'com.fr.data.condition.FormulaCondition'})
        formula = named(spec['formula'], '条件公式').removeprefix('=')
        put(node, 'Formula', named(formula, '条件公式'))
        return node
    if 'all' in spec or 'any' in spec:
        key = 'all' if 'all' in spec else 'any'
        keys(spec, {key})
        if not isinstance(spec[key], list) or not spec[key]:
            raise ValueError('组合条件需要非空数组')
        node = XML.Element('Condition', {'class':'com.fr.data.condition.ListCondition'})
        for i, entry in enumerate(spec[key]):
            XML.SubElement(node, 'JoinCondition', join='1' if i and key == 'any' else '0').append(_condition(entry, depth+1))
        return node
    if spec.get('op') not in OP_CODE_MAP or type(spec.get('value')) not in (str, int, float, bool):
        raise ValueError('请提供比较符 op 和标量 value')
    compare = dict(spec)
    if type(compare['value']) is int:
        number(compare['value'], -(2**31), 2**31-1, integer=True)
    if isinstance(compare['value'], float) and not isfinite(compare['value']):
        raise ValueError('比较值须为有限数字')
    if isinstance(compare['value'], str):
        compare['value'] = compare['value'].replace(']', ']A')
    return parse_xml(_build_highlights_xml([compare])).find('Highlight/Condition')


def _highlight(doc, name, spec):
    keys(spec, {'when','actions'}, '条件属性')
    actions = normalize_style(spec.get('actions'), conditional=True)
    keys(actions, {'fg', 'bg', 'font', 'size', 'bold', 'italic', 'row_height', 'column_width',
                   'hide_row', 'hide_column', 'border', 'border_color'}, '条件动作')
    n = XML.Element('Highlight', {'class':PREFIX + 'DefaultHighlight'})
    put(n, 'Name', name)
    n.append(_condition(spec.get('when')))

    def action(kind):
        return XML.SubElement(n, 'HighlightAction', {'class': PREFIX + kind + 'HighlightAction'})

    if {'font', 'size', 'bold', 'italic'} & actions.keys():
        for key in ('bold','italic'):
            if key in actions:
                boolean(actions[key])
        mask = int(actions.get('bold', False)) + 2 * int(actions.get('italic', False))
        font = XML.SubElement(action('FRFont'), 'FRFont', name=named(actions.get('font','Microsoft YaHei UI')),
                              size=str(number(actions.get('size', 72), 1, 6000, integer=True)), style=str(mask))
        if 'fg' in actions:
            XML.SubElement(child(font,'foreground'), 'FineColor', color=color(actions['fg']), hor='-1', ver='-1')
    elif 'fg' in actions:
        XML.SubElement(action('Foreground'), 'Foreground', color=color(actions['fg']))
    if 'bg' in actions:
        bg = action('Background')
        XML.SubElement(bg, 'Scope', val='1')
        XML.SubElement(bg, 'Background', name='ColorBackground', color=color(actions['bg']))
    for key, hide, cls, tag in [('row_height','hide_row','RowHeight','RowHeight'),
                                 ('column_width','hide_column','ColWidth','ColumnWidth')]:
        if hide in actions or key in actions:
            if hide in actions and (actions[hide] is not True or key in actions):
                raise ValueError('隐藏使用 true 且不能同时指定尺寸')
            size = pixels(actions.get(key, 0))
            obj = action(cls)
            if size != '0':
                XML.SubElement(obj, tag, i=size)
    if 'border' in actions or 'border_color' in actions:
        b = child(action('Border'), 'Border')
        for side in ('top', 'bottom', 'left', 'right'):
            b.set(side+'Line', str(number(actions.get('border',1), 0, 13, integer=True)))
            b.set(side+'Color', color(actions.get('border_color', '#000000')))
    return n


def _name(node):
    return node.get('name','') if node.tag == 'NameJavaScript' else text(node,'Name')


def _read_condition(n):
    if n is None:
        return None
    if n.find('Formula') is not None:
        return {'formula':text(n, 'Formula')}
    if n.find('Compare') is not None:
        op = attrs(n, 'Compare').get('op')
        return {'op':next((k for k,v in OP_CODE_MAP.items() if v==op),op), 'value':text(n, 'Compare/O'),
                'value_type':attrs(n, 'Compare/O').get('t','string')}
    return {'class':n.get('class'), 'items':[{'join':j.get('join'), 'when':_read_condition(j.find('Condition'))}
                                             for j in n.findall('JoinCondition')]}


def describe_rules(c, links):
    nodes = c.findall('NameJavaScriptGroup/NameJavaScript' if links else 'HighlightList/Highlight')
    result = []
    for i, n in enumerate(nodes,1):
        item = {'index':i, 'name':_name(n)}
        if links:
            cls = attrs(n, 'JavaScript').get('class')
            js = n.find('JavaScript/JavaScript')
            if js is None:
                js = n.find('JavaScript')
            item['type'] = next((k for k,v in LINKS.items() if v==cls), cls)
            if js is not None:
                item.update(target=text(js,'TargetFrame'), reportlet=text(js,'ReportletName'), url=text(js,'URL'),
                            features=attrs(js,'Features'), show_pi=attrs(js,'ReportletName').get('showPI'),
                            dialog_title=text(js,'Attr/DialogAttr/O'), has_script=js.find('Content') is not None,
                            parameters=[{'name':attrs(p,'Attributes').get('name'),
                                         'formula':text(p, 'O/Attributes') or None,
                                         'value':text(p, 'O') if p.find('O/Attributes') is None else None} for p in js.findall('Parameters/Parameter')])
        else:
            item['when'] = _read_condition(n.find('Condition'))
            item['actions'] = [{'type':a.get('class','').split('.')[-1],
                                'settings':[{el.tag: dict(el.attrib)} for el in a.iterdescendants() if el.attrib]}
                               for a in n.findall('HighlightAction')]
        result.append(item)
    return result


def _manage(doc, coord, ops, output, links):
    c = doc.cell(coord, True)
    tag, entry, build = (('NameJavaScriptGroup','NameJavaScript',_link) if links else
                         ('HighlightList','Highlight',_highlight))
    if not isinstance(ops, list) or not ops:
        raise ValueError('operations 不能为空')
    group = child(c, tag)
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError('每个操作需为对象')
        action = named(op.get('op'), 'op')
        valid = {'add':{'name','spec'}, 'update':{'name','spec'}, 'delete':{'name'},
                 'move':{'name','position'}, 'copy':{'name','new_name'}, 'rename':{'name','new_name'}, 'clear':set()}
        if action not in valid:
            raise ValueError('使用 add/update/copy/rename/delete/move/clear')
        keys(op, valid[action] | {'op'})
        if action == 'clear':
            drop(group, entry)
            continue
        name = named(op.get('name'))
        nodes = group.findall(entry)
        if action in ('add','copy','rename'):
            dest = name if action == 'add' else named(op.get('new_name'))
            if any(_name(n).casefold() == dest.casefold() for n in nodes):
                raise ValueError('已存在同名项 ' + dest)
        if action != 'add':
            node = unique((n for n in nodes if _name(n) == name), name)
        if action in ('add','update'):
            if not isinstance(op.get('spec'),dict):
                raise ValueError('请提供完整的 spec')
            new = build(doc, name, op['spec'])
            if action == 'add':
                group.append(new)
            else:
                group.replace(node, new)
        elif action == 'delete':
            group.remove(node)
        elif action == 'move':
            index = position(op.get('position'), len(nodes))
            group.remove(node)
            group.insert(index, node)
        else:
            if action == 'copy':
                if links:
                    for js in node.iter('JavaScript'):
                        if js.get('class') == LINKS['js'] and js.find('JavaScript') is None:
                            _check_js(doc, text(js, 'Content'))
                node = deepcopy(node)
                group.append(node)
            if links:
                node.set('name', dest)
            else:
                put(node, 'Name', dest)
    if not len(group):
        c.remove(group)
    return doc.save(output, coord=coord_of(c), items=describe_rules(c, links))


def fr_manage_hyperlinks(viewlet: str, coord: str, operations: list[dict[str, Any]], sheet: str | None = None,
                         block: int = 0, output_viewlet: str | None = None) -> dict:
    """管理 CPT 超链接。每项 {op,name}，add/update 传完整 spec：type=report(reportlet,params,target,width,height,dialog_title,show_pi)、
    web(url,target,width,height,params) 或 js(code,params)，JS 只检查和保存。copy/rename 传 new_name，move 传 position(从1)，另有 delete/clear。"""
    return _manage(CPT(viewlet, sheet, block), coord, operations, output_viewlet, True)


def fr_manage_cell_conditions(viewlet: str, coord: str, operations: list[dict[str, Any]], sheet: str | None = None,
                              block: int = 0, output_viewlet: str | None = None) -> dict:
    """条件属性操作 add/update(name,完整spec)、copy/rename(name,new_name)、delete(name)、move(name,position从1)、clear。
    spec={when:{op:'<',value:0},actions:{fg:'#FF0000'}}。when 可用 formula、all/any 数组。actions 可设置 fg/bg/font/font_size_pt/size/bold/italic、
    hide_row/hide_column、row_height/column_width(像素)、border(线型编号)/border_color。"""
    return _manage(CPT(viewlet, sheet, block), coord, operations, output_viewlet, False)
