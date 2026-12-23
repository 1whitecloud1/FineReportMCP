"""Reference-aware edits for XML templates and Duchamp resource containers."""
from __future__ import annotations

import json
from hashlib import sha256
import re
from lxml import etree as XML

from .input_checks import InputIssue
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .fvs import Board
from .storage import dump_xml, parse_xml, publish, unique
from .xml_engine import next_version_viewlet, check_xml_semantics, to_a1

DS_KEYS = {'dsname', 'dataset', 'datasetname', 'tabledataname', 'tablename', 'datasourcename'}
FORMULA_KEYS = {'formula', 'formuladict', 'sortformula', 'fx', 'expression', 'fc', 'script', 'javascript'}


def checked_name(name):
    if not isinstance(name, str) or not name.strip() or name != name.strip() or re.search(r'[\x00-\x1f"\'\\]', name):
        raise ValueError('数据集名称不能为空或含引号、反斜线、首尾空白')
    return name


def sources(td):
    return [(e.text or '').strip() for e in td if e.tag in ('TDName', 'originalTableDataName')]


def _formula(text, name, replacement):
    # Recognize qualified formulas and named data functions. Leave display text alone.
    escaped = re.escape(name)
    # Tokenize quoted literals so e.g. IF(A1="sales",...) is never edited.
    pattern = (rf"(?P<func>\b(?:value|select|dsvalue|dataset|ds|lookup|tabledatafields)\s*\(\s*)"
               rf"(?P<quote>['\"]){escaped}(?P=quote)(?=\s*[,\)])"
               rf"|(?P<literal>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
               rf"|(?P<field>(?<![\w.]){escaped}(?=\s*\.))")
    count = 0

    def replace(m):
        nonlocal count
        if m['literal'] is not None:
            return m[0]
        count += 1
        quote = m['quote'] or ''
        return (m['func'] or '') + quote + (replacement if replacement is not None else name) + quote

    revised = re.sub(pattern, replace, text, flags=re.I)
    return revised, count


def _site(node, asset):
    owner = node
    location = {'asset': asset, 'node': str(node.tag)}
    while owner is not None:
        if owner.tag == 'C' and owner.get('c') is not None and owner.get('r') is not None:
            location['cell'] = to_a1(int(owner.get('c')), int(owner.get('r')))
        if owner.tag == 'Report':
            location['sheet'] = owner.get('name')
        if owner.tag == 'TableData' and owner.get('name'):
            location['owner'] = owner.get('name')
        if owner.tag in ('InnerWidget', 'Widget') and owner.find('WidgetName') is not None:
            location['widget'] = owner.find('WidgetName').get('name')
        owner = owner.getparent()
    return location


def _xml_refs(root, asset, name, new, hits):
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        parent = node.getparent()
        ptag = parent.tag if parent is not None else None
        for attr, value in list(node.attrib.items()):
            key = attr.lower()
            # DML targets and dsName in ReportWriteAttr are database identifiers,
            # not data-set aliases. Keep genuine expression references visible.
            if (key in DS_KEYS or key == 'name') and any(
                    ancestor.tag == 'ReportWriteAttr' for ancestor in node.iterancestors()):
                continue
            if (key in DS_KEYS or (key == 'name' and node.tag in ('Table', 'NameTableData'))) and value == name:
                hits.append(dict(_site(node, asset), kind='attribute', field=attr))
                if new is not None:
                    node.set(attr, new)
            elif key in FORMULA_KEYS or value.startswith('='):
                revised, count = _formula(value, name, new)
                if count:
                    hits.append(dict(_site(node, asset), kind='formula', field=attr))
                    if new is not None:
                        node.set(attr, revised)
        text = node.text or ''
        value = text.strip()
        if not value:
            continue
        if (node.tag in ('TDName', 'originalTableDataName', 'TableDataName', 'DataSetName') or
                (node.tag == 'Name' and ptag in ('TableData', 'NameTableData'))) and value == name:
            hits.append(dict(_site(node, asset), kind='reference'))
            if new is not None:
                node.text = XML.CDATA(new)
        elif (value.startswith('=') or node.tag.lower() in FORMULA_KEYS or
              (node.tag == 'Result' and ptag == 'O' and parent.get('t') == 'DSColumn') or
              (node.tag in ('Attributes', 'Content') and parent is not None and
               any(k in parent.get('class', '').lower() for k in ('formula', 'javascript')))):
            revised, count = _formula(text, name, new)
            if count:
                hits.append(dict(_site(node, asset), kind='formula'))
                if new is not None:
                    node.text = XML.CDATA(revised)


def _json_refs(obj, path, name, new, hits):
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            _json_refs(item, f'{path}[{i}]', name, new, hits)
    if not isinstance(obj, dict):
        return
    for key, value in obj.items():
        at = f'{path}.{key}'
        if isinstance(value, (dict, list)):
            _json_refs(value, at, name, new, hits)
        elif isinstance(value, str) and name.casefold() in value.casefold():
            if key.lower() in DS_KEYS and value == name:
                hits.append({'asset': at, 'kind': 'component'})
                if new is not None:
                    obj[key] = new
            elif key == 'stringChartCollection' and value.strip():
                chart = parse_xml(value)
                before = len(hits)
                _xml_refs(chart, at, name, new, hits)
                if new is not None and len(hits) > before:
                    obj[key] = dump_xml(chart).decode('utf8')
            elif key.lower() in FORMULA_KEYS or value.strip().startswith('='):
                revised, count = _formula(value, name, new)
                if count:
                    hits.append({'asset': at, 'kind': 'formula'})
                    if new is not None:
                        obj[key] = revised


class Template:
    def __init__(self, viewlet, cfg=None):
        self.cfg = cfg or Settings.load()
        self.src = resolve_viewlet_path(viewlet, self.cfg, must_exist=True)
        if self.src.suffix.lower() not in ('.cpt', '.frm', '.fvs'):
            raise ValueError('数据集工具仅支持 CPT、FRM 和 FVS 模板')
        self.rel = to_viewlet_relpath(self.src, self.cfg)
        raw = self.src.read_bytes()
        self.source_sha256 = sha256(raw).hexdigest()
        self.board = Board(raw) if self.src.suffix.lower() == '.fvs' else None
        self.root = self.board.root if self.board else parse_xml(raw)
        self.mapping = self.root.find('TableDataMap')
        if self.mapping is None:
            self.mapping = XML.Element('TableDataMap')
            self.root.insert(0, self.mapping)
        self.assets = {}
        self.warnings = []

    @property
    def items(self):
        return self.mapping.findall('TableData')

    def get(self, name):
        matches = [td for td in self.items if td.get('name') == name]
        if not matches:
            if isinstance(name, str) and any((td.get('name') or '').casefold() == name.casefold() for td in self.items):
                raise InputIssue('dataset_name 大小写与现有名称不一致，请用 fr_list_datasets 获取准确名称')
            raise InputIssue('dataset_name 在所选模板中不存在（匹配到 0 项）。先用 fr_list_datasets 核对版本及名称，'
                             '确需新增请改用 fr_create_dataset，传 kind 和 spec')
        if len(matches) > 1:
            raise InputIssue('dataset_name 在所选模板中重名，请先解决重复数据集名称')
        return matches[0]

    def available(self, name):
        checked_name(name)
        if any(td.get('name', '').casefold() == name.casefold() for td in self.items):
            raise InputIssue('数据集已存在（名称比较忽略大小写）。请换新名称，修改已有数据集请用 fr_update_dataset 的 changes')

    def refs(self, name, new=None):
        hits = []
        _xml_refs(self.root, self.src.name, name, new, hits)
        if self.board:
            _json_refs(self.board.store, 'store', name, new, hits)
            for key in sorted(self.board.names):
                if not key.endswith(('.chart', '.ec', '.cpt', '.json')) or key == 'store.json':
                    continue
                before = len(hits)
                if key not in self.assets:
                    if key.endswith('.json'):
                        try:
                            self.assets[key] = json.loads(self.board.read(key))
                        except (ValueError, UnicodeError):
                            self.warnings.append(f'无法解析附加资源 {key}')
                            continue
                    else:
                        self.assets[key] = parse_xml(self.board.read(key))
                obj = self.assets[key]
                if key.endswith('.json'):
                    _json_refs(obj, key, name, new, hits)
                else:
                    # An embedded workbook can define a different dataset with the same name.
                    if key.endswith('.cpt') and any(td.get('name') == name for td in obj.findall('TableDataMap/TableData')):
                        continue
                    _xml_refs(obj, key, name, new, hits)
                if len(hits) > before and new is not None:
                    self.board.changed[key] = (json.dumps(obj, ensure_ascii=False).encode('utf8')
                                               if key.endswith('.json') else dump_xml(obj))
        return hits

    def save(self, output, *, dry_run=False, guard=None, strict=False, **details):
        dst = resolve_viewlet_path(output or next_version_viewlet(self.rel, self.cfg.reportlets_dir), self.cfg)
        if dst.suffix.lower() != self.src.suffix.lower():
            raise InputIssue('output_viewlet 扩展名必须与源模板一致')
        if dst.exists():
            raise FileExistsError('目标已存在，拒绝覆盖')
        if self.board:
            if 'precomputeAttributes.json' in self.board.names:
                self.warnings.append('大屏含预计算信息，请在设计器重新保存并验证联动')
            data = self.board.encode()
            after = Board(data)
            self.warnings.extend(after.validate()['warnings'])
            if after.store != self.board.store:
                raise ValueError('大屏回读不一致')
            saved = after.root
        else:
            data = dump_xml(self.root)
            saved = parse_xml(data)
            sem = check_xml_semantics(data.decode('utf8'), saved, reportlets_dir=self.cfg.reportlets_dir)
            if not sem['passed']:
                raise ValueError('模板语义校验失败 ' + str(sem['issues'][:2]))
        if XML.tostring(saved.find('TableDataMap'), with_tail=False) != XML.tostring(self.mapping, with_tail=False):
            raise ValueError('数据集写后回读不一致')
        validation = {}
        if strict:
            from .preview_client import validation_for_delivery
            validation = validation_for_delivery(self.cfg, dst, data)
            if not validation["passed"]:
                raise ValueError("文件快照未通过静态门禁")
            validation["preview"] = "not_verified"
            details.update(validation=validation, dry_run=dry_run, status="passed", preview="not_verified")
        if dry_run:
            details.update(dry_run=True, bytes_written=0)
        if guard:
            guard()
        if (resolve_viewlet_path(self.rel, self.cfg, must_exist=True) != self.src
                or sha256(self.src.read_bytes()).hexdigest() != self.source_sha256):
            return dict(ok=False, status="blocked", code="P002", error="源模板已改变，未保存")
        if not dry_run:
            publish(dst, data)
            details["output_viewlet"] = to_viewlet_relpath(dst, self.cfg)
        return dict(ok=True, source_viewlet=self.rel, source_sha256=self.source_sha256,
                    warnings=list(dict.fromkeys(self.warnings)), **details)


def server_datasets(cfg, query=''):
    if not cfg.fr_home:
        raise ValueError('请配置 FR_HOME')
    fn = cfg.fr_home / 'webapps/webroot/WEB-INF/embed/finedb/db.script'
    if not fn.is_file():
        return {'available': False, 'reason': '未发现本地 FineDB 快照', 'datasets': []}
    # Only read the directory and the type names. Never return rows, SQL or connection settings.
    classes, names = {}, None
    pattern = re.compile(r"^INSERT INTO FINE_CONF_(CLASSNAME|ENTITY) VALUES\('TableDataConfig\.tableDatas((?:[^']|'')*)','((?:[^']|'')*)'\)")
    with fn.open(encoding='utf8', errors='replace') as f:
        for line in f:
            if 'TableDataConfig.tableDatas' not in line:
                continue
            match = pattern.match(line)
            if match is None:
                continue
            kind, suffix, value = [re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), v.replace("''", "'")) for v in match.groups()]
            if kind == 'ENTITY' and not suffix:
                names = json.loads(value) if value.startswith('[') else value.split(',,')
            elif kind == 'CLASSNAME' and suffix.startswith('.') and '.' not in suffix[1:]:
                classes[suffix[1:]] = value
    result = [{'name': name, 'class': classes.get(name)} for name in (names if names is not None else classes)
              if name and name != '__EMPTY__' and query.casefold() in name.casefold()]
    return {'available': True, 'source': 'FineDB db.script', 'live': False, 'count': len(result), 'datasets': result}

