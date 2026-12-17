"""Exercise every installed file, publishing only into a temporary directory."""
from pathlib import Path
from tempfile import TemporaryDirectory
from collections import Counter
from zipfile import ZipFile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from finereport_mcp.config import Settings
from finereport_mcp.grid_engine import inspect_grid, edit_cpt_grid
from finereport_mcp.storage import parse_xml


def check_cpt(src, dst):
    before = parse_xml(src.read_bytes())
    status = edit_cpt_grid(src, dst, [{'op': 'set_page_layout', 'freeze': 'B2', 'auto_fit_paper': False}])
    if not status['ok']:
        assert not dst.exists()
        return 'blocked ' + ','.join(i['code'] for i in status['semantics']['issues'] if i['level'] == 'FAIL')
    assert inspect_grid(dst)['layout']['freeze'] == 'B2'
    after = parse_xml(dst.read_bytes())
    assert before.get('releaseVersion') == after.get('releaseVersion')
    assert [''.join(n.itertext()) for n in before.findall('.//CellElementList')] == [
        ''.join(n.itertext()) for n in after.findall('.//CellElementList')]
    return 'ok'


def check_fvs(src, dst):
    from finereport_mcp.fvs import Board, edit_fvs
    b = Board(src)
    b.validate()
    page = b.store['stories'][0]
    edit_fvs(src, dst, [{'op': 'set_page', 'page': page['id'], 'name': '回归测试'}])
    after = Board(dst)
    assert after.store['stories'][0]['name'] == '回归测试'
    with ZipFile(src) as old, ZipFile(dst) as new:
        assert old.namelist() == new.namelist()
        for n in old.namelist():
            if n not in ('editor.tpl', 'store.json'):
                assert old.read(n) == new.read(n)
    return 'ok'


if __name__ == '__main__':
    if sys.argv[1:] == ['--structure']:
        from verify_structure_library import main
        main()
        sys.exit(0)
    root = Settings.load().reportlets_dir
    for kind, exercise in [('cpt', check_cpt), ('fvs', check_fvs)]:
        if len(sys.argv) > 1 and sys.argv[1] != kind:
            continue
        stats = Counter()
        with TemporaryDirectory() as tmp:
            dst = Path(tmp) / ('check.' + kind)
            for src in root.rglob('*.' + kind):
                try:
                    result = exercise(src, dst)
                except Exception as exc:
                    result = type(exc).__name__ + ' ' + str(exc)[:90]
                if result != 'ok' and not stats[result]:
                    print(kind, src.name, result, flush=True)
                stats[result] += 1
                dst.unlink(missing_ok=True)
        print(kind, sum(stats.values()), stats.most_common(10), flush=True)
        if not stats or any(k != 'ok' and not k.startswith('blocked ') for k in stats):
            sys.exit(1)
