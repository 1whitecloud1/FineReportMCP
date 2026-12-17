"""Read installed templates and round-trip embedded rows entirely in memory."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from finereport_mcp.config import Settings
from finereport_mcp.dataset_io import Template
from finereport_mcp.datasets import kind
from finereport_mcp.tabular import fields, read_rows, write_rows
from finereport_mcp.storage import dump_xml, parse_xml


def main():
    cfg = Settings.load()
    result = Counter()
    for ext in ('cpt','frm','fvs'):
        for src in cfg.reportlets_dir.rglob('*.' + ext):
            doc = Template(src.relative_to(cfg.reportlets_dir).as_posix(), cfg)
            result[ext] += 1
            for td in doc.items:
                result['datasets'] += 1
                result['reference_hits'] += len(doc.refs(td.get('name')))
                if kind(td) != 'embedded':
                    continue
                result['embedded'] += 1
                names, types = fields(td)
                if len(names) != len(types):
                    try:
                        read_rows(td)
                    except ValueError as exc:
                        assert '数量不符' in str(exc)
                        print(src.name, 'blocked: mismatched columns', len(names), len(types))
                        result['blocked_column_count'] += 1
                        continue
                    raise AssertionError('ambiguous original column mapping accepted')
                try:
                    rows = read_rows(td)
                    result['decoded'] += 1
                    copy = deepcopy(td)
                    write_rows(copy, names, types, rows)
                    reloaded = parse_xml(dump_xml(copy))
                    if fields(reloaded) != (names, types) or rows != read_rows(reloaded):
                        raise AssertionError('changed data')
                    result['roundtrip'] += 1
                except Exception as exc:
                    code = type(exc).__name__
                    if result[code] < 4:
                        print(src.name, code, str(exc)[:85], flush=True)
                    result[code] += 1
    print(dict(result), flush=True)
    assert result['datasets'] and result['roundtrip'] + result['blocked_column_count'] == result['embedded']


if __name__ == '__main__':
    main()
