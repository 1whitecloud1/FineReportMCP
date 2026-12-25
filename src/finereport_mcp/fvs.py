"""FineReport Duchamp templates. Never unpack a report into the filesystem."""
from __future__ import annotations

from collections import Counter
from copy import copy, deepcopy
from io import BytesIO
import json
import math
from pathlib import Path, PurePosixPath
import re
import uuid
from zipfile import ZipFile

from lxml import etree as XML

from . import charts
from .gates import run_sql_gate
from .storage import bounded_json, MAX_ARCHIVE, MAX_XML, MAX_JSON, dump_xml, parse_xml, publish, unique


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _number(x, positive=False):
    if type(x) not in (int, float) or not math.isfinite(x) or (positive and x <= 0):
        raise ValueError('尺寸必须为正数，坐标必须为有限数字')
    return x


def _color(value):
    if not re.fullmatch(r'#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?', value):
        raise ValueError('颜色格式为 #RRGGBB 或 #RRGGBBAA')
    return value


def _select(items, ref, label):
    by_id = [x for x in items if x.get('id') == ref]
    return unique(by_id or [x for x in items if x.get('name') == ref], label)


def _value(props):
    return props.get('values') if props.get('values') is not None else props.get('value')


def _static_title(widget, text):
    """Duchamp 4.15 reads props.values before the first render, even for plain labels."""
    props = widget['props']
    widget['version'] = '0.0.2'
    props.pop('value', None)
    props['values'] = text
    props.setdefault('fontFamily', 'Microsoft YaHei')
    props.setdefault('textShadow', {'enabled': False, 'boxShadow': []})
    props.setdefault('textRank', 'horizontal-tb')
    props.setdefault('letterSpacing', 0)
    props.setdefault('wordSpacing', 0)
    props.setdefault('marquee', {'direction': 'left', 'speed': 50, 'stay': {'type': 'second', 'value': 1}})
    props.setdefault('fontLineHeight', 'normal')


def _set_text(props, op):
    key = 'values' if props.get('values') is not None else 'value'
    val = props.get(key)
    new = op['text']
    if not isinstance(new, str):
        raise ValueError('text 必须为字符串')
    if isinstance(val, str):
        props[key] = new
    elif isinstance(val, list):
        indexes = [i for i, part in enumerate(val) if isinstance(part.get('insert'), str)
                   and part['insert'].strip()]
        if len(indexes) != 1 and 'run' not in op:
            raise ValueError(f'请用 run 明确选择富文本片段编号 {indexes}')
        idx = op['run'] if 'run' in op else indexes[0]
        if idx not in indexes:
            raise ValueError('不能以纯文本替换公式或换行片段')
        val[idx]['insert'] = new + ('\n' if val[idx]['insert'].endswith('\n') else '')
    else:
        raise ValueError('非静态文本，不能直接覆盖其公式或数据绑定')


_WIDGET_FIELDS = {'name', 'text', 'x', 'y', 'width', 'height', 'color', 'font_size', 'bold', 'hide', 'image_from'}
# (required arguments, optional selectors, supported changes)
_OPERATIONS = {
    'set_canvas': (set(), set(), {'width', 'height', 'theme'}),
    'set_page': (set(), {'page'}, {'name', 'background'}),
    'set_widget': ({'widget'}, {'page', 'run'}, _WIDGET_FIELDS),
    'copy_widget': ({'widget', 'name'}, {'page', 'run'}, _WIDGET_FIELDS),
    'set_dataset': ({'dataset', 'sql'}, set(), {'sql', 'database_name'}),
    'bind_chart': ({'widget'}, {'page', 'index'}, {'dataset', 'category', 'series', 'values'}),
}


def _check_operation(op):
    if not isinstance(op, dict) or op.get('op') not in _OPERATIONS:
        raise ValueError('请选择支持的 FVS 操作 ' + ', '.join(_OPERATIONS))
    required, selectors, changes = _OPERATIONS[op['op']]
    extra = set(op) - {'op'} - required - selectors - changes
    if extra:
        raise ValueError('未知操作字段 ' + ', '.join(sorted(extra)))
    missing = required - op.keys()
    if missing:
        raise ValueError('缺少操作字段 ' + ', '.join(sorted(missing)))
    if not changes.intersection(op):
        raise ValueError('请指定需要修改的字段')
    for key in ('name', 'dataset', 'widget', 'page', 'sql'):
        if key in op and (not isinstance(op[key], str) or not op[key].strip()):
            raise ValueError(key + ' 必须为非空字符串')
    if 'theme' in op and (not isinstance(op['theme'], dict) or not op['theme']):
        raise ValueError('theme 必须是非空对象')
    if 'run' in op and ('text' not in op or type(op['run']) is not int):
        raise ValueError('run 必须为富文本片段编号并同时指定 text')
    if 'bold' in op and type(op['bold']) is not bool:
        raise ValueError('bold 应为布尔值')


class Board:
    def __init__(self, source: Path | bytes):
        if (len(source) if isinstance(source, bytes) else source.stat().st_size) > MAX_ARCHIVE:
            raise ValueError('FVS 压缩文件超过 256 MiB')
        self.raw = source if isinstance(source, bytes) else source.read_bytes()
        self.changed = {}
        self.removed = set()
        with ZipFile(BytesIO(self.raw)) as archive:
            infos = archive.infolist()
            self.names = set(archive.namelist())
            if len(infos) != len(self.names) or len(infos) > 5000:
                raise ValueError('FVS 资源重复或数量过多')
            if sum(i.file_size for i in infos) > 512 * 1024 * 1024:
                raise ValueError('FVS 解压总量超过 512 MiB')
            for n in self.names:
                if (n.startswith('/') and not n.startswith('/geo/')) or '\\' in n or ':' in n or '..' in PurePosixPath(n).parts:
                    raise ValueError('FVS 资源名无效')
            if 'editor.tpl' not in self.names:
                raise ValueError('缺少 editor.tpl')
            for item in infos:
                size = MAX_JSON if item.filename.endswith('.json') else MAX_XML
                if item.file_size > size:
                    raise ValueError('FVS 单一资源超过解析容量上限')
            self.root = parse_xml(archive.read('editor.tpl'))
            self.attr = unique(self.root.findall('DuchampTemplateAttr'), 'DuchampTemplateAttr')
            self.store = bounded_json(self.attr.get('store'))
            if 'store.json' in self.names and bounded_json(archive.read('store.json')) != self.store:
                raise ValueError('store.json 与 editor.tpl 不一致，无法确定基线')
        self.pages = self.store['stories'] + self.store.get('backgroundStories', [])
        self.datasets = self.root.findall('TableDataMap/TableData')
        self.warnings = []

    def read(self, name):
        if name in self.changed:
            return self.changed[name]
        with ZipFile(BytesIO(self.raw)) as archive:
            return archive.read(name)

    def chart(self, widget):
        props = widget.get('props') or {}
        ref = props.get('configFile')
        resource = self.store.get('resources', {}).get(ref, {})
        path = (resource.get('name') or '').lstrip('/')
        for key in (path, f'{ref}.chart', widget['id'] + '.chart'):
            if key in self.names and key.endswith('.chart'):
                return key, parse_xml(self.read(key))
        if props.get('stringChartCollection'):
            return None, parse_xml(props['stringChartCollection'])
        return None, None

    def validate(self):
        if self.root.tag != 'Duchamp' or not self.store.get('stories'):
            raise ValueError('无有效大屏页面')
        ids = [node.get('TemplateId') for node in self.root.findall('TemplateIdAttMark/TemplateIdAttMark')]
        if not ids or not all(ids):
            self.warnings.append('母版缺少模板 ID，建议使用 fr_build_fvs 生成新模板')
        elif len(set(ids)) != 1:
            self.warnings.append('模板中存在不一致的模板 ID')
        datasets = {node.get('name') for node in self.datasets}
        for seq in [self.pages] + [p['widgets'] for p in self.pages]:
            ids = [x.get('id') for x in seq]
            if not all(ids) or len(ids) != len(set(ids)):
                raise ValueError('页面或组件缺少唯一 ID')
        with ZipFile(BytesIO(self.raw)) as archive:
            if archive.testzip() is not None:
                raise ValueError('FVS CRC 校验失败')
            for name in self.names:
                if name.endswith(('.chart', '.ec', '.cpt')):
                    parse_xml(archive.read(name))
        for page in self.pages:
            for w in page['widgets']:
                if w.get('widgetType') == 'chart':
                    key, chart = self.chart(w)
                    if chart is not None:
                        for binding in charts.bindings(chart):
                            if binding['dataset'] not in datasets:
                                self.warnings.append(f"图表 {w.get('name')} 引用非本地数据集 {binding['dataset']}，请确认服务器连接")
                    else:
                        if w.get('props', {}).get('configFile'):
                            raise ValueError(f"图表资源不存在 {w['id']}")
                        self.warnings.append(f"{w.get('name')} 无可编辑图表定义")
        return {'passed': True, 'format': 'fvs', 'pages': len(self.pages),
                'widgets': sum(len(p['widgets']) for p in self.pages), 'entries': len(self.names),
                'warnings': list(dict.fromkeys(self.warnings)), 'validation': 'ZIP/CRC、XML、页面和组件 ID、图表资源、双存储一致性'}

    def _dataset(self, op):
        td = unique((d for d in self.datasets if d.get('name') == op['dataset']), '数据集')
        query = unique(td.findall('Query'), 'SQL Query')
        names = [a.get('name') for a in td.findall('Parameters/Parameter/Attributes')]
        gate = run_sql_gate(op['sql'], params=names or None)
        if not gate['passed']:
            raise ValueError('SQL 门禁未通过 ' + ','.join(i['code'] for i in gate['checks'] if i['level'] == 'FAIL'))
        query.text = XML.CDATA(op['sql'])
        if op.get('database_name'):
            db = unique(td.findall('Connection/DatabaseName'), '数据连接')
            db.text = XML.CDATA(op['database_name'])

    def apply(self, op):
        _check_operation(op)
        kind = op['op']
        if kind == 'set_dataset':
            self._dataset(op)
            if 'precomputeAttributes.json' in self.names:
                self.warnings.append('数据集存在预计算信息，请在设计器中重新保存并预览数据绑定')
            return
        if kind == 'set_canvas':
            for key in ('width', 'height'):
                if key in op:
                    self.store[key] = _number(op[key], True)
            if 'theme' in op:
                style = self.store.get('styleConfig', {}).get('theme_config')
                if not style:
                    raise ValueError('当前母版没有主题配置')
                for k, v in op['theme'].items():
                    if k == 'colors' and isinstance(v, list) and v:
                        style.setdefault('groupColor', {}).update(palette='custom', colors=[_color(x) for x in v])
                    elif k in ('textColor', 'backgroundColor'):
                        style[k] = _color(v)
                        if k == 'backgroundColor':
                            style['background'] = {'type': 'color', 'value': v}
                    else:
                        raise ValueError('主题仅支持 colors、textColor、backgroundColor')
            return
        page = _select(self.pages, op['page'], '页面') if 'page' in op else self.pages[0]
        if kind == 'set_page':
            if 'name' in op:
                page['name'] = op['name']
            if 'background' in op:
                page['background'] = {'type': 'color', 'value': _color(op['background'])}
            return
        w = _select(page['widgets'], op['widget'], '组件')
        if kind == 'copy_widget':
            if w.get('children') or w.get('parent') or w['type'] not in ('d-text-title', 'd-image'):
                raise ValueError('复制仅支持独立的静态标题、图片组件')
            if w['type'] == 'd-text-title' and not isinstance(_value(w['props']), str):
                raise ValueError('不能复制动态标题')
            if any(w.get(k) for k in ('widgetEvents','events','actions','triggers')):
                raise ValueError('请使用 fr_copy_fvs_widget 复制带事件的组件并重建 ID')
            w = deepcopy(w)
            w['id'] = str(uuid.uuid4())
            if '$modelId' in w:
                w['$modelId'] = w['id']
            w['name'] = op['name']
            page['widgets'].append(w)
            kind = 'set_widget'
        if kind == 'bind_chart':
            key, chart = self.chart(w)
            if chart is None:
                raise ValueError('没有可编辑的图表')
            charts.bind(chart, op, {d.get('name') for d in self.datasets})
            if key:
                self.changed[key] = dump_xml(chart)
            else:
                w['props']['stringChartCollection'] = dump_xml(chart).decode('utf8')
            if 'precomputeAttributes.json' in self.names:
                self.warnings.append('图表存在预计算信息，请在设计器中重新保存并预览数据绑定')
            return
        if kind != 'set_widget':
            raise ValueError(f'不支持的大屏操作 {kind}')
        props, states = w.get('props'), w.get('states')
        if not isinstance(props, dict) and {'image_from', 'color', 'font_size', 'bold', 'text'}.intersection(op):
            raise ValueError('该组件不支持内容或样式修改')
        if not isinstance(states, dict) and {'x', 'y', 'width', 'height'}.intersection(op):
            raise ValueError('该组件缺少布局信息')
        if ('x' in op or 'y' in op) and len(states.get('matrix') or []) < 6:
            raise ValueError('该组件没有可编辑的变换矩阵')
        if 'text' in op:
            if w['type'] not in ('d-text-title', 'd-text'):
                raise ValueError('请选择标题或富文本组件')
            # Repair old unversioned MCP titles only when the caller explicitly edits text.
            migrate = (w['type'] == 'd-text-title' and not w.get('version')
                       and w.get('$modelType') == 'duchamp/Widget' and 'values' not in props
                       and isinstance(props.get('value'), str) and not props['value'].lstrip().startswith('='))
            _set_text(props, op)
            if migrate:
                _static_title(w, props['value'])
        for name, pos in [('x', 4), ('y', 5)]:
            if name in op:
                states['matrix'][pos] = _number(op[name])
        for k in ('width', 'height'):
            if k in op:
                states[k] = _number(op[k], True)
        if 'name' in op:
            w['name'] = op['name']
        if 'hide' in op:
            if type(op['hide']) is not bool:
                raise ValueError('hide 应为布尔值')
            w['hide'] = op['hide']
        if 'image_from' in op:
            source = _select(page['widgets'], op['image_from'], '图片来源')
            if w['type'] != 'd-image' or source['type'] != 'd-image':
                raise ValueError('image_from 与目标必须是图片')
            props['asset'] = deepcopy(source['props']['asset'])
        if 'color' in op or 'font_size' in op or 'bold' in op:
            if w['type'] != 'd-text-title':
                raise ValueError('标题样式仅适用于 d-text-title')
            if 'color' in op:
                props['color'] = _color(op['color'])
            if 'font_size' in op:
                props.setdefault('style', {})['fontSize'] = _number(op['font_size'], True)
            if 'bold' in op:
                props.setdefault('style', {})['fontWeight'] = 'bold' if op['bold'] else 'normal'

    def encode(self):
        store_text = _json(self.store)
        self.attr.set('store', store_text)
        self.changed['editor.tpl'] = dump_xml(self.root)
        if 'store.json' in self.names:
            self.changed['store.json'] = store_text.encode('utf8')
        buf = BytesIO()
        with ZipFile(BytesIO(self.raw)) as src, ZipFile(buf, 'w') as dst:
            dst.comment = src.comment
            for info in src.infolist():
                if info.filename in self.removed:
                    continue
                data = self.changed.get(info.filename)
                dst.writestr(copy(info), src.read(info) if data is None else data)
            for name in sorted(self.changed.keys() - self.names - self.removed):
                dst.writestr(name, self.changed[name], compress_type=8)
        return buf.getvalue()


def inspect_fvs(path, *, page=None, widget=None, offset=0, limit=60, design=False):
    board = Board(path)
    result = {'file': path.name, 'template_kind': 'fvs', 'root_tag': board.root.tag,
              'release_version': board.root.get('releaseVersion'),
              'canvas': {k: board.store.get(k) for k in ('width', 'height', 'adaptiveMode')},
              'pages': [{'id': p['id'], 'name': p.get('name'), 'widgets': len(p['widgets']),
                         'background': p.get('background')} for p in board.pages],
              'datasets': [{'name': d.get('name'), 'class': d.get('class'), 'sql': d.findtext('Query', '').strip(),
                            'database': d.findtext('Connection/DatabaseName', '').strip(),
                            'params': [n.get('name') for n in d.findall('Parameters/Parameter/Attributes')]}
                           for d in board.datasets],
              'resources': dict(Counter(PurePosixPath(n).suffix for n in board.names)), 'widgets': []}
    pages = [_select(board.pages, page, '页面')] if page is not None else board.pages
    if design:
        from .fvs_design import layout
        result['design']=layout(board,pages)
    widgets = [(p, w) for p in pages for w in p['widgets']]
    if widget is not None:
        selected = _select([w for _, w in widgets], widget, '组件')
        widgets = [(p, w) for p, w in widgets if w is selected]
    result['total_widgets'] = len(widgets)
    offset = max(0, offset)
    for p, w in widgets[offset:offset + max(1, min(limit, 200))]:
        state, props = w.get('states') or {}, w.get('props') or {}
        matrix = state.get('matrix', [1, 0, 0, 1, 0, 0])
        item = {k: w.get(k) for k in ('id', 'name', 'type', 'parent', 'hide')}
        item.update(page=p['id'], x=matrix[4], y=matrix[5], width=state.get('width'), height=state.get('height'))
        if design:
            style=props.get('style') or {}
            bg=w.get('border') or {}
            item['design']=dict(font=props.get('fontFamily'),color=props.get('color'),align=props.get('textAlign'),
                                background=bg.get('value') if isinstance(bg,dict) and bg.get('type')=='color' else None,
                                **{k:style[k] for k in ('fontSize','fontWeight') if isinstance(style,dict) and k in style})
        if w['type'] in ('d-text', 'd-text-title'):
            value = _value(props)
            if isinstance(value, list):
                item['runs'] = {i: x['insert'] for i, x in enumerate(value) if isinstance(x.get('insert'), str)}
            elif isinstance(value, str):
                item['text'] = value
            else:
                item['dynamic'] = True
        if w.get('widgetType') == 'chart':
            key, chart = board.chart(w)
            links = charts.inspect_bindings(chart) if chart is not None else []
            item.update(resource=key, bindings=links,
                        binding_status='unresolved' if not links else
                        'read_only' if any(v.get('read_only') or v.get('kind')=='kpi' for v in links) else 'recognized')
        result['widgets'].append(item)
    return result


def edit_fvs(src, dst, operations, *, new_template=False):
    if src.suffix.lower() != '.fvs' or dst.suffix.lower() != '.fvs':
        raise ValueError('大屏母版和输出必须是 .fvs')
    if dst.exists():
        raise FileExistsError('目标已存在，拒绝覆盖')
    if not operations and not new_template:
        raise ValueError('至少需要一个操作')
    from .fvs_graph import Index
    from .fvs_io import audit, edit_policy
    from .input_checks import InputIssue
    from .cpt_changes import Conflict
    board = Board(src)
    try:
        original_index = Index(board)
    except Conflict as exc:
        raise InputIssue(exc.code + '，请用 fr_inspect_fvs_events 查看事件目标和组件引用，先修复原模板') from None
    board.validate()
    if new_template:
        template_id = str(uuid.uuid4())
        marks = board.root.findall('TemplateIdAttMark')
        if not marks:
            marks = [XML.SubElement(board.root, 'TemplateIdAttMark', {'class': 'com.fr.base.iofile.attr.TemplateIdAttrMark'})]
        for mark in marks:
            for node in mark.findall('TemplateIdAttMark') or [XML.SubElement(mark, 'TemplateIdAttMark')]:
                node.set('TemplateId', template_id)
        board.store['name'] = dst.stem
    for op in operations:
        board.apply(op)
    data = board.encode()
    saved = Board(data)
    check = audit(saved)
    layout_only = bool(operations) and not new_template and all(
        op['op'] in {'set_page','set_canvas','set_widget'} for op in operations)
    if not edit_policy(check, layout_only):
        raise InputIssue(check['next_action'])
    if any(op.get('op') in ('bind_chart','set_dataset') for op in operations):
        Index(saved).check_link_fields(previous=original_index)
    if src.read_bytes()!=board.raw:
        raise ValueError('另存前源文件已变化')
    if saved.store != board.store:
        raise ValueError('大屏写后回读结果不一致')
    publish(dst, data)
    return {'ok': True, 'operations': len(operations), 'bytes_written': len(data),
            'changed_entries': sorted(board.changed), 'validation': check,
            'warnings': list(dict.fromkeys(board.warnings + check['warnings']))}
