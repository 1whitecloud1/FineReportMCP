"""Read the bundled FRDemo HSQLDB snapshot without opening or locking the live DB."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import threading

_IDENT = r'"(?:[^"]|"")*"|[A-Za-z_][A-Za-z_0-9]*'
_CREATE = re.compile(rf'CREATE MEMORY TABLE PUBLIC\.({_IDENT})\((.*)\)')
_COLUMN = re.compile(rf'({_IDENT}) (VARCHAR|INTEGER|DOUBLE|SMALLINT|BIGINT|BLOB|BOOLEAN)\b')
_ROW = re.compile(rf'INSERT INTO ({_IDENT}) VALUES\((.*)\)')
_VALUE = re.compile(r"('(?:[^']|'')*'|NULL|TRUE|FALSE|[-+0-9.E]+)(?:,|$)")
_UNICODE = re.compile(r'\\u([0-9A-Fa-f]{4})')
_LOCK = threading.Lock()


def _decode(s):
    return _UNICODE.sub(lambda m: chr(int(m[1], 16)), s)


def _identifier(value):
    plain = value[1:-1].replace('""', '"') if value.startswith('"') else value
    return '"' + _decode(plain).replace('"', '""') + '"'


def _values(data, types):
    position = 0
    result = []
    for kind in types:
        match = _VALUE.match(data, position)
        if match is None:
            raise ValueError('无法解析 FRDemo 行数据')
        token = match[1]
        position = match.end()
        if kind == 'BLOB' or token == 'NULL':
            result.append(None)  # HSQL system LOB ids are not image data.
        elif token.startswith("'"):
            result.append(_decode(token[1:-1].replace("''", "'")))
        elif token in ('TRUE', 'FALSE'):
            result.append(token == 'TRUE')
        else:
            result.append(float(token) if '.' in token or 'E' in token else int(token))
    if position != len(data):
        raise ValueError('FRDemo 行列数不匹配')
    return result


@lru_cache(maxsize=1)
def _snapshot(path, mtime, size):
    db = sqlite3.connect(':memory:', check_same_thread=False)
    schema = None
    tables = {}
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            line = line.rstrip('\n')
            if line.startswith('SET SCHEMA '):
                schema = line.split()[-1]
            elif (ddl := _CREATE.fullmatch(line)):
                cols, types = [], []
                for piece in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', ddl[2]):
                    column = _COLUMN.match(piece)
                    if column is None:
                        raise ValueError('不支持的 FRDemo 字段类型')
                    cols.append(f'{_identifier(column[1])} {column[2]}')
                    types.append(column[2])
                name = _identifier(ddl[1])
                db.execute(f"CREATE TABLE {name} ({','.join(cols)})")
                tables[ddl[1]] = (f"INSERT INTO {name} VALUES ({','.join('?' * len(cols))})", types)
            elif schema == 'PUBLIC' and line.startswith('INSERT INTO '):
                row = _ROW.fullmatch(line)
                if row is None or row[1] not in tables:
                    raise ValueError('无法识别 FRDemo 表')
                insert, types = tables[row[1]]
                db.execute(insert, _values(row[2], types))
    if not tables or path.stat().st_mtime_ns != mtime:
        raise ValueError('FRDemo 快照为空或正被更新，请重试')
    db.commit()
    db.execute('PRAGMA query_only=ON')
    return db


def connection(path: Path):
    stat = path.stat()
    db = sqlite3.connect(':memory:')
    with _LOCK:
        _snapshot(path, stat.st_mtime_ns, stat.st_size).backup(db)
    db.execute('PRAGMA query_only=ON')
    return db
