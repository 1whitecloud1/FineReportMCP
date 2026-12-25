"""Incremental template search. Index metadata only, not SQL, cell values or result sets."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from zipfile import BadZipFile

from .config import Settings, get_app_root
from .fvs import Board
from .storage import MAX_XML, parse_xml
from .publication import checkpoint


def _summary(path):
    tags = set()
    board = None
    if path.suffix.lower() == '.fvs':
        board = Board(path)
        doc = board.root
        labels = [p.get('name', '') for p in board.pages]
        for page in board.pages:
            for w in page['widgets']:
                tags.update(x for x in [w.get('type'), w.get('groupName'), w.get('name')] if x)
    else:
        if path.stat().st_size > MAX_XML:
            raise ValueError("XML 模板超过 64 MiB")
        doc = parse_xml(path.read_bytes())
        labels = [s.get('name', '') for s in doc.findall('Report')]
        if doc.find(".//O[@t='CC']") is not None:
            tags.add('图表')

        if doc.find(".//Expand[@dir='1']") is not None and doc.find(".//Expand[@dir='0']") is not None:
            tags.add('交叉表')
        for node in doc.findall('.//O/Attributes[@columnName]'):
            tags.add(node.get('columnName'))
    from .examples import extract
    try:
        features = extract(doc,board) if path.suffix.lower() in ('.cpt','.fvs') else {}
    except (ValueError,KeyError,TypeError,IndexError,AttributeError):
        features = dict(warnings=['功能识别不完整'])
    return {'version': doc.get('releaseVersion'), 'pages': labels,
            'features': features.get('features',{}), 'warnings':features.get('warnings',[]),
            'datasets': [d.get('name', '') for d in doc.findall('TableDataMap/TableData')],
            'tags': sorted(tags)}


def search(query='', ext='all', limit=15, offset=0, refresh=False, *, settings=None, cache_dir=None, library=False):
    cfg = settings or Settings.load()
    if not cfg.reportlets_dir or not cfg.reportlets_dir.is_dir():
        raise ValueError('请配置 reportlets 目录')
    root = cfg.reportlets_dir.resolve()
    folder = cache_dir or get_app_root() / ('cache' if os.environ.get('FR_MCP_HOME') else '.cache')
    folder.mkdir(parents=True, exist_ok=True)
    filename = hashlib.sha256(str(root).encode()).hexdigest()[:16] + '.sqlite3'
    counts = Counter()
    errors, matches = [], []
    terms = set(re.findall(r'[^\s,，]+', query.casefold()))
    ext = ext.lower().lstrip('.')
    if ext not in ('all', 'cpt', 'frm', 'fvs'):
        raise ValueError('ext 应为 all/cpt/frm/fvs')
    updated = 0
    with closing(sqlite3.connect(folder / filename, timeout=30)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS templates(path TEXT PRIMARY KEY, stamp TEXT, meta TEXT)')
        previous = {k: (v, s) for k, v, s in db.execute('SELECT path, stamp, meta FROM templates')}
        base = root / 'demo' if library else root
        for path in base.rglob('*'):
            checkpoint()
            kind = path.suffix.lower().lstrip('.')
            if kind not in ('cpt', 'frm', 'fvs') or not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            name = path.relative_to(root).as_posix()
            old = previous.pop(name, None)
            try:
                stat = path.stat()
                stamp = f'features-150.1:{stat.st_mtime_ns}:{stat.st_size}'
                if not refresh and old and old[0] == stamp:
                    meta = json.loads(old[1])
                else:
                    meta = _summary(path)
                    db.execute('INSERT OR REPLACE INTO templates VALUES (?,?,?)',
                               (name, stamp, json.dumps(meta, ensure_ascii=False)))
                    updated += 1
            except (OSError, ValueError, KeyError, SyntaxError, TypeError, IndexError, BadZipFile) as exc:
                errors.append({'viewlet': name, 'reason': type(exc).__name__})
                db.execute('DELETE FROM templates WHERE path=?', (name,))
                continue
            counts[kind] += 1
            if ext not in ('all', kind):
                continue
            fields = [path.stem, name, ' '.join(meta['datasets'] + meta['pages']), ' '.join(meta['tags'])]
            from .examples import ALIASES
            features = meta.get('features',{})
            exact = [ALIASES.get(t,t) for t in terms if ALIASES.get(t,t) in features]
            scores = [16 if ALIASES.get(t,t) in features else
                      sum(weight for weight, field in zip((8, 4, 2, 1), fields) if t in field.casefold()) for t in terms]
            if scores and not all(scores):
                continue
            matches.append({'viewlet': name, 'type': kind, 'score': sum(scores), 'version': meta['version'],
                            'datasets': meta['datasets'][:12], 'pages': meta['pages'][:10],
                            'features':features,'warnings':meta.get('warnings',[]),
                            'matched_tags': sorted(exact)+[t for t in meta['tags'] if any(q in t.casefold() for q in terms)][:5]})
        db.executemany('DELETE FROM templates WHERE path=?', [(n,) for n in previous if not library or n.lower().startswith('demo/')])
    matches.sort(key=lambda item: (-item['score'], item['viewlet']))
    offset = max(0, offset)
    return {'indexed': dict(counts), 'updated': updated, 'errors': errors[:10], 'error_count': len(errors),
            'total': len(matches), 'templates': matches if library else matches[offset:offset + min(100, max(1, limit))]}

