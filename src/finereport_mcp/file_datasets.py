"""Read-only tabular probes and snapshot imports. No live CSV/XML connectors or remote paths."""
from __future__ import annotations

from hashlib import sha256
from io import StringIO
from pathlib import Path
import csv
import re
from typing import Any
from zipfile import BadZipFile, ZipFile

from lxml import etree as XML

from . import datasets, tabular
from .cell_io import boolean, keys, named
from .config import Settings
from .dataset_io import Template
from .storage import parse_xml

_EXCEL = (".xlsx", ".xls")
_ENCODINGS = {"utf-8", "utf-8-sig", "utf-16", "gb18030", "gbk", "big5"}
_ERRORS = (ValueError, OSError, TypeError, OverflowError, KeyError, IndexError, UnicodeError,
           csv.Error, XML.XMLSyntaxError, BadZipFile, RuntimeError)


class FileIssue(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _path(cfg, file):
    value = named(file)
    if value.startswith(("\\", "//")) or cfg.reportlets_dir is None:
        raise FileIssue("invalid_file_path")
    p = Path(value)
    if (":" in value[len(p.drive):] or ".." in p.parts or p.is_reserved()
            or any(x.endswith((" ", ".")) for x in p.parts)):
        raise FileIssue("invalid_file_path")
    base = cfg.reportlets_dir.resolve()
    path = (p if p.is_absolute() else base / p).resolve()
    if not path.is_relative_to(base) and not (cfg.excel_dir and path.is_relative_to(cfg.excel_dir.resolve())):
        raise FileIssue("invalid_file_path")
    if path.suffix.lower() not in (".txt", ".csv", ".xml", *_EXCEL) or not path.is_file():
        raise FileIssue("unsupported_file")
    if path.stat().st_size > tabular.MAX_BYTES:
        raise FileIssue("file_too_large")
    return path


def _read(file):
    with file.open("rb") as stream:
        raw = stream.read(tabular.MAX_BYTES + 1)
    if len(raw) > tabular.MAX_BYTES:
        raise FileIssue("file_too_large")
    return raw


def _header(names):
    if not names or not all(names):
        raise FileIssue("blank_column")
    if len({v.casefold() for v in names}) != len(names):
        raise FileIssue("duplicate_column")
    tabular.validate_names(names)


def _text(raw, opts, suffix):
    keys(opts, {"encoding", "delimiter", "header", "types"}, empty=True)
    codec = opts.get("encoding", "utf-8-sig")
    delimiter = opts.get("delimiter", "\t" if suffix == ".txt" else ",")
    header = opts.get("header", True)
    boolean(header)
    if codec not in _ENCODINGS or delimiter not in (",", "\t", ";", "|"):
        raise FileIssue("invalid_encoding_or_separator")
    decoded = raw.decode(codec, errors="strict")
    if "\x00" in decoded:
        raise FileIssue("invalid_text")
    reader = csv.reader(StringIO(decoded, newline=""), delimiter=delimiter, strict=True)
    names, rows = [], []
    for i, record in enumerate(reader):
        if i == 0:
            names = [v.strip() for v in record] if header else [f"列{j+1}" for j in range(len(record))]
            _header(names)
            if header:
                continue
        if len(record) != len(names):
            raise FileIssue("inconsistent_row")
        if (len(rows) + 1) * len(names) > tabular.MAX_CELLS:
            raise FileIssue("cell_limit")
        rows.append(record)
    return names, rows


def _xml(raw, opts):
    keys(opts, {"row_path", "types"}, empty=True)
    field = opts.get("row_path", "row")
    if (not isinstance(field, str) or len(field) > 300 or len(field.split("/")) > 10 or
            any(not re.fullmatch(r"[^\W\d][\w.-]*", part) for part in field.split("/"))):
        raise FileIssue("invalid_row_path")
    root = parse_xml(raw)
    if root.getroottree().docinfo.doctype:
        raise FileIssue("unsupported_xml")
    names, rows = [], []
    for item in root.iterfind(field):
        if item.attrib or (item.text or "").strip() or not len(item):
            raise FileIssue("non_tabular_xml")
        row = {}
        for cell in item:
            if (not isinstance(cell.tag, str) or cell.tag.startswith("{") or cell.attrib or len(cell)
                    or (cell.tail or "").strip() or cell.tag in row):
                raise FileIssue("non_tabular_xml")
            row[cell.tag] = cell.text
        if not names:
            names = list(row)
            _header(names)
        if set(row) != set(names):
            raise FileIssue("inconsistent_row")
        if (len(rows)+1)*len(names) > tabular.MAX_CELLS:
            raise FileIssue("cell_limit")
        rows.append([row[n] for n in names])
    return names, rows


def _excel(path, opts):
    keys(opts, {"sheet", "header", "types"}, empty=True)
    header = opts.get("header", True)
    boolean(header)
    sheet = opts.get("sheet")
    if sheet is not None:
        named(sheet)
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        with ZipFile(path) as z:
            if len(z.infolist()) > 5000 or sum(x.file_size for x in z.infolist()) > 128 * 1024**2:
                raise FileIssue("excel_limit")
        wb = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            sheets = [s.title for s in wb.worksheets]
        finally:
            wb.close()
    else:
        import xlrd
        try:
            with xlrd.open_workbook(str(path), on_demand=True) as wb:
                sheets = wb.sheet_names()
        except xlrd.XLRDError:
            raise FileIssue("invalid_excel") from None
    if not sheets or sheet is not None and sheet not in sheets:
        raise FileIssue("missing_sheet")
    try:
        names, types, rows = tabular.read_excel(path, sheet, header)
    except ValueError as exc:
        if "字段名重复" in str(exc):
            raise FileIssue("duplicate_column") from None
        if "字段名须非空" in str(exc) or "表头缺少列" in str(exc):
            raise FileIssue("blank_column") from None
        raise
    return names, types, rows, dict(sheets=sheets, selected_sheet=sheet or sheets[0],
                                    native_link="first_sheet_only", cache_values_only=True)


def _snapshot(cfg, file_path, options):
    opts = {} if options is None else options
    p = _path(cfg, file_path)
    suffix = p.suffix.lower()
    raw = _read(p)
    digest = sha256(raw).hexdigest()
    if suffix in _EXCEL:
        names, kinds, rows, info = _excel(p, opts)
    else:
        names, rows = _xml(raw, opts) if suffix == ".xml" else _text(raw, opts, suffix)
        kinds = [tabular.TYPES["string"]] * len(names)
        info = dict(sheets=[], native_link="unsupported",
                    plugin="not_verified" if suffix == ".csv" else "not_required_for_snapshot")
    if not names or not rows:
        raise FileIssue("empty_table")
    _header(names)
    overrides = opts.get("types", {})
    keys(overrides, names, "列类型", empty=True)
    for name, val in overrides.items():
        if val not in tabular.TYPES or val == "primitive":
            raise FileIssue("invalid_type")
        kinds[names.index(name)] = tabular.TYPES[val]
    # Validate the actual native codec, including collisions with reserved escape sequences.
    fixture = XML.Element("TableData")
    tabular.write_rows(fixture, names, list(kinds), rows)
    decoded = tabular.read_rows(fixture)
    if any([tabular.typed(v, t) or None for v, t in zip(row, kinds)] != copy
           for row, copy in zip(rows, decoded)):
        raise FileIssue("lossy_roundtrip")
    if _path(cfg, file_path) != p or sha256(_read(p)).hexdigest() != digest:
        raise FileIssue("P002")
    return dict(file_sha256=digest, columns=names, column_types=[tabular.SHORT[t] for t in kinds],
                row_count=len(rows), format=suffix[1:], **info), rows, p


def _bad(exc):
    code = exc.code if isinstance(exc, FileIssue) else "P001" if isinstance(exc, FileExistsError) else "invalid_file"
    return dict(ok=False, status="blocked", code=code, error="文件路径、格式、列定义、版本或目标未通过检查；没有生成模板。")


def fr_probe_file_dataset(file_path: str, options: dict[str, Any] | None = None) -> dict:
    """只探查 CSV/TXT/XML/XLS/XLSX 列、类型、行数、哈希和工作表，不返回数据行。选项：encoding、delimiter、header、types、row_path、sheet，按格式适用。"""
    try:
        meta, _, _ = _snapshot(Settings.load(), file_path, options)
        return dict(ok=True, status="passed", **meta, mode="snapshot", preview="not_verified")
    except _ERRORS as exc:
        return _bad(exc)


def fr_import_file_dataset(viewlet: str, dataset_name: str, file_path: str, options: dict[str, Any] | None = None,
                           output_viewlet: str | None = None, dry_run: bool = False,
                           expected_file_sha256: str | None = None, expected_source_sha256: str | None = None) -> dict:
    """向 CPT/FVS 副本新增内置快照；文件只读，不建立在线链接。可先 dry_run，再带模板与文件两项哈希另存。"""
    try:
        boolean(dry_run)
        doc = Template(viewlet)
        if doc.src.suffix.lower() not in (".cpt", ".fvs"):
            raise FileIssue("unsupported_template")
        if expected_source_sha256 is not None and doc.source_sha256 != expected_source_sha256:
            raise FileIssue("P002")
        doc.available(dataset_name)
        meta, rows, file = _snapshot(doc.cfg, file_path, options)
        if expected_file_sha256 is not None and expected_file_sha256 != meta["file_sha256"]:
            raise FileIssue("P002")
        cols = [dict(name=name, type=t) for name, t in zip(meta["columns"], meta["column_types"])]
        if meta["format"] in ("xlsx", "xls"):
            doc.warnings.append(datasets.EXCEL_NOTICE)
        def guard():
            if _path(doc.cfg, file_path) != file or sha256(_read(file)).hexdigest() != meta["file_sha256"]:
                raise FileIssue("P002")
        return datasets._create(doc, dataset_name, "embedded", dict(columns=cols, rows=rows), output_viewlet,
                                dry_run=dry_run, guard=guard, strict=True, mode="snapshot", **meta)
    except _ERRORS as exc:
        return _bad(exc)


TOOLS = (fr_probe_file_dataset, fr_import_file_dataset)
