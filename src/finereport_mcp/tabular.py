"""FineReport 11 embedded table codec and local Excel sources. No Java object loading."""
from __future__ import annotations

import base64
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile
import math
import zlib

from lxml import etree as XML

from .storage import child

SEP = ',,.,,'
TYPES = {'string': 'java.lang.String', 'int': 'java.lang.Integer', 'long': 'java.lang.Long',
         'double': 'java.lang.Double', 'float': 'java.lang.Float', 'decimal': 'java.math.BigDecimal',
         'bigint': 'java.math.BigInteger', 'boolean': 'java.lang.Boolean', 'date': 'java.sql.Date',
         'datetime': 'java.util.Date', 'timestamp': 'java.sql.Timestamp', 'primitive': 'com.fr.stable.Primitive'}
SHORT = {v: k for k, v in TYPES.items()}
# The installed native reader returns strings for Long, BigInteger and Float.
# Validate their input ranges, then store new columns in native numeric classes.
NATIVE_NUMERIC = {TYPES['long']: TYPES['decimal'], TYPES['bigint']: TYPES['decimal'],
                  TYPES['float']: TYPES['double']}
MAX_CELLS = 1_000_000
MAX_BYTES = 32 * 1024 * 1024


def fields(td):
    names = td.findtext('ColumnNames', '').strip()
    types = td.findtext('ColumnTypes', '').strip()
    return (names.split(SEP) if names else [], types.split(',') if types else [])


def read_rows(td):
    names, types = fields(td)
    if len(names) != len(types):
        raise ValueError('原内置数据集的列名与类型数量不符，拒绝推测列对应关系')
    encoded = td.findtext('RowData', '').strip()
    if not encoded:
        return []
    if not encoded.endswith('~') or len(encoded) > MAX_BYTES * 2:
        raise ValueError('RowData 编码无效或过大')
    packed = base64.a85decode(encoded[:-1].replace(']A', ']'))
    decompressor = zlib.decompressobj(-15)
    data = decompressor.decompress(packed, MAX_BYTES + 1)
    if len(data) > MAX_BYTES or not decompressor.eof or decompressor.unused_data:
        raise ValueError('RowData 数据损坏或解压后超过 32 MiB')
    if not data:
        return []
    if (data.count(b'\n') + 1) * max(1, len(names)) > MAX_CELLS:
        raise ValueError('内置数据集超过 100 万单元格')
    rows = []
    for line in data.decode('utf8').split('\n'):
        row = [v.replace('&t;', '\t').replace('&n;', '\n') if v else None for v in line.split('\t')]
        if len(row) > len(names):
            raise ValueError('内置数据行比字段数长，拒绝截断')
        rows.append(row + [None] * (len(names) - len(row)))
    return rows


def typed(value, kind, *, display=False):
    if value is None or value == '':
        return None
    kind = SHORT.get(kind, kind)
    text = str(value)
    if kind in ('string', 'primitive'):
        if not display and ('&n;' in text or '&t;' in text):
            raise ValueError('FR 原生行格式保留 &n; 和 &t;，无法原样保存该文本')
        return text
    if kind in ('int', 'long', 'bigint'):
        number = int(text)
        bits = {'int': 32, 'long': 64}.get(kind)
        if bits and not -(2 ** (bits-1)) <= number < 2 ** (bits-1):
            raise ValueError('整数超出字段范围')
        return number if display and abs(number) < 2**53 else str(number)
    if kind in ('double', 'float', 'decimal'):
        try:
            number = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError('字段需要数字') from exc
        if not number.is_finite() or (kind != 'decimal' and not math.isfinite(float(number))):
            raise ValueError('数值超出范围')
        if display and kind != 'decimal':
            return float(number)
        return text
    if kind == 'boolean':
        if text.lower() not in ('true', 'false'):
            raise ValueError('布尔字段需要 true/false')
        return text.lower() == 'true' if display else text.lower()
    if kind == 'date':
        return date.fromisoformat(text).isoformat()
    if kind in ('datetime', 'timestamp'):
        dt = datetime.fromisoformat(text)
        if dt.tzinfo or dt.microsecond:
            raise ValueError('时间精度为秒，不可带时区')
        return dt.isoformat(' ')
    raise ValueError(f'不支持的数据类型 {kind}')


def validate_names(names):
    if not names or not all(isinstance(n, str) and n.strip() == n and n and SEP not in n and '\n' not in n for n in names):
        raise ValueError('字段名须非空且不能包含分隔符或首尾空格')
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError('字段名重复')


def preview_keys(names):
    """Reserve real names so a generated key never hides a subsequent column."""
    reserved = {name.casefold() for name in names}
    used, keys = set(), []
    for index, name in enumerate(names, 1):
        key = name
        if not name.strip() or name.casefold() in used:
            stem = name or f'列{index}'
            key = stem
            suffix = 2
            while key.casefold() in reserved or key.casefold() in used:
                key = f'{stem}_{suffix}'
                suffix += 1
        keys.append(key)
        used.add(key.casefold())
    return keys


def _column_index(names, column):
    if type(column) is int and 1 <= column <= len(names):
        return column - 1
    if isinstance(column, str) and column.strip() and names.count(column) == 1:
        return names.index(column)
    raise ValueError('字段不存在、为空或有重名，请使用从 1 开始的整数列号')


def column_spec(columns):
    if not isinstance(columns, list):
        raise ValueError('columns 必须为数组')
    names, types = [], []
    for item in columns:
        if isinstance(item, str):
            item = {'name': item}
        if not isinstance(item, dict) or set(item) - {'name', 'type'}:
            raise ValueError('列定义格式为 {name, type}')
        kind = item.get('type', 'string')
        if kind not in TYPES and kind not in SHORT:
            raise ValueError('不支持的数据类型 ' + str(kind))
        names.append(item.get('name'))
        types.append(TYPES.get(kind, kind))
    validate_names(names)
    return names, types


def as_row(row, names):
    if isinstance(row, dict) and not set(row) - set(names):
        validate_names(names)
        return [row.get(n) for n in names]
    if isinstance(row, list) and len(row) == len(names):
        return row.copy()
    raise ValueError('行字段不匹配，请提供等宽数组或以字段名为键的对象')


def write_rows(td, names, types, rows):
    old_names, old_types = fields(td)
    if len(old_names) != len(old_types):
        raise ValueError('原内置数据集的列名与类型数量不符，拒绝推测列对应关系')
    # Some designer templates already have blank/duplicate headers. Retain them
    # only for positional edits with the original schema.
    if not names or names != old_names or types != old_types:
        validate_names(names)
    if len(types) != len(names) or not isinstance(rows, list) or len(rows) * len(names) > MAX_CELLS:
        raise ValueError('列定义不一致或超过 100 万单元格')
    lines = []
    for i, row in enumerate(rows):
        values = []
        for name, kind, value in zip(names, types, as_row(row, names)):
            if isinstance(value, (dict, list)):
                raise ValueError('仅可写入标量')
            try:
                text = typed(value, kind) or ''
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError(f'第 {i+1} 行的 {name} 与 {kind} 不兼容') from exc
            values.append(text.replace('\t', '&t;').replace('\n', '&n;'))
        lines.append('\t'.join(values))
    raw = '\n'.join(lines).encode('utf8')
    if len(raw) > MAX_BYTES or (rows and not raw):
        raise ValueError('数据超过 32 MiB 或仅有单个空值，无法无损保存')
    existing = set(zip(old_names, old_types))
    types = [t if (n, t) in existing else NATIVE_NUMERIC.get(t, t) for n, t in zip(names, types)]
    child(td, 'ColumnNames').text = XML.CDATA(SEP.join(names))
    child(td, 'ColumnTypes').text = XML.CDATA(','.join(types))
    if rows:
        packed = _pack(raw)
        payload = base64.a85encode(packed, wrapcol=72).decode('ascii').replace(']', ']A')
        node = child(td, 'RowData')
        node.set('ColumnTypes', ','.join(types))
        node.text = XML.CDATA(payload + '~\n')
    elif td.find('RowData') is not None:
        td.remove(td.find('RowData'))
    if fields(td) != (names, types) or len(read_rows(td)) != len(rows):
        raise ValueError('RowData 回读失败')


def _pack(raw):
    encoder = zlib.compressobj(6, wbits=-15)
    return encoder.compress(raw) + encoder.flush()


def edit_rows(td, operations):
    names, types = fields(td)
    rows = read_rows(td)
    if not operations:
        raise ValueError('请指定行列操作')
    for op in operations:
        action = op['op']
        row = op.get('row')
        if action in ('set_cell', 'delete_row', 'set_row') and (type(row) is not int or not 1 <= row <= len(rows)):
            raise ValueError('row 从 1 开始，必须在现有数据行内')
        if action == 'append_rows':
            rows.extend(as_row(v, names) for v in op['rows'])
        elif action == 'insert_row':
            if type(row) is not int or not 1 <= row <= len(rows) + 1:
                raise ValueError('插入位置超出范围')
            rows.insert(row - 1, as_row(op['values'], names))
        elif action == 'set_row':
            rows[row-1] = as_row(op['values'], names)
        elif action == 'delete_row':
            rows.pop(row-1)
        elif action == 'set_cell':
            rows[row-1][_column_index(names, op['column'])] = op['value']
        elif action == 'add_column':
            cols, kinds = column_spec([{'name': op['name'], 'type': op.get('type', 'string')}])
            names.extend(cols)
            types.extend(kinds)
            for record in rows:
                record.append(op.get('default'))
        elif action == 'delete_column':
            idx = _column_index(names, op['column'])
            names.pop(idx)
            types.pop(idx)
            for record in rows:
                record.pop(idx)
        elif action == 'rename_column':
            names[_column_index(names, op['column'])] = op['name']
        elif action == 'replace_rows':
            rows = [as_row(v, names) for v in op['rows']]
        else:
            raise ValueError(f'不支持的行列操作 {action}')
        if action in ('add_column', 'delete_column', 'rename_column'):
            validate_names(names)
    write_rows(td, names, types, rows)
    return len(rows)


def excel_path(cfg, value, *, linked=False):
    root = cfg.reportlets_dir.resolve()
    path = Path(value)
    if '..' in path.parts or str(value).startswith(('\\\\', '//')) or ':' in str(path)[len(path.drive):]:
        raise ValueError('Excel 路径不合法')
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not path.is_relative_to(root) and (linked or not cfg.excel_dir or not path.is_relative_to(cfg.excel_dir.resolve())):
        raise ValueError('链接文件须位于 reportlets，导入还可使用 FR_EXCEL_DIR 中的绝对路径')
    if path.suffix.lower() not in ('.xls', '.xlsx') or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError('请提供存在且不超过 32 MiB 的 .xls 或 .xlsx 文件')
    return path


def _excel_rows(path, sheet):
    if path.suffix.lower() == '.xls':
        import xlrd
        with xlrd.open_workbook(str(path), on_demand=True) as book:
            page = book.sheet_by_name(sheet) if sheet else book.sheet_by_index(0)
            for line in page.get_rows():
                row = []
                for cell in line:
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode)
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = bool(value)
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        raise ValueError('Excel 存在错误单元格')
                    row.append(value)
                yield row
    else:
        from openpyxl import load_workbook
        with ZipFile(path) as z:
            if sum(x.file_size for x in z.infolist()) > 128 * 1024 * 1024:
                raise ValueError('Excel 解压后超过 128 MiB')
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            page = book[sheet] if sheet else book.worksheets[0]
            if (page.max_column or 0) * (page.max_row or 0) > MAX_CELLS:
                raise ValueError('Excel 超过 100 万单元格')
            for row in page.iter_rows():
                if any(c.data_type == 'e' for c in row):
                    raise ValueError('Excel 存在错误单元格')
                yield [cell.value for cell in row]
        finally:
            book.close()


def read_excel(path, sheet=None, header=True):
    data = []
    width = 0
    for row in _excel_rows(path, sheet):
        width = max(width, len(row))
        if (len(data)+1)*width > MAX_CELLS:
            raise ValueError('Excel 超过 100 万单元格')
        data.append(row)
    if not width:
        raise ValueError('工作表为空')
    names = [str(v).strip() if v is not None else '' for v in data.pop(0)] if header else [f'列{i+1}' for i in range(width)]
    validate_names(names)
    if len(names) != width:
        raise ValueError('表头缺少列')
    for row in data:
        row.extend([None] * (width-len(row)))
    columns = infer_columns(names, data)
    return names, [col['type'] for col in columns], data


def infer_columns(names, data):
    types = []
    for i in range(len(names)):
        kinds = {type(row[i]) for row in data if row[i] is not None}
        kind = 'string'
        if kinds == {bool}:
            kind = 'boolean'
        elif kinds == {int}:
            kind = 'int' if all(row[i] is None or -(2**31) <= row[i] < 2**31 for row in data) else 'decimal'
        elif kinds and kinds <= {int, float}:
            kind = 'double'
        elif kinds == {datetime}:
            kind = 'datetime'
        elif kinds == {date}:
            kind = 'date'
        types.append(TYPES[kind])
    return [{'name': name, 'type': t} for name, t in zip(names, types)]
