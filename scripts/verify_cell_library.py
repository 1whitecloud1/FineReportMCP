"""Round-trip a cell change in every available CPT, never publish in the real library."""
from collections import Counter
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from lxml import etree as XML

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from finereport_mcp import cells, floats, charts
from finereport_mcp.cell_io import coord_of
from finereport_mcp.config import Settings
from finereport_mcp.storage import parse_xml
from finereport_mcp.xml_engine import check_xml_semantics


def signature(node):
    return XML.tostring(XML.fromstring(XML.tostring(node), XML.XMLParser(remove_blank_text=True)),method='c14n')


def verify(src, tmp, stats):
    before = src.read_bytes()
    base = parse_xml(before)
    sample = tmp/'source.cpt'
    sample.write_bytes(before)
    sheets = [r for r in base.findall('Report') if r.find('CellElementList') is not None or r.find('Block/CellElementList') is not None]
    if not sheets:
        stats['no_grid'] += 1
        return
    report = sheets[0]
    sheet = report.get('name') if report is not base.find('Report') else None
    blocks = report.findall('Block') or [report]
    i, grid = next((i,g) for i,g in enumerate(blocks) if g.find('CellElementList') is not None)
    first = grid.find('CellElementList/C')
    addr = coord_of(first) if first is not None else 'A1'
    kw = dict(sheet=sheet,block=i)
    expected = check_xml_semantics(before.decode('utf-8-sig'),base)
    if not expected['passed']:
        try:
            cells.fr_set_cell_properties(sample.name,addr,{'tooltip':'测试'},**kw)
        except ValueError as exc:
            assert not (tmp/'source_v2.cpt').exists() and sample.read_bytes()==before==src.read_bytes()
            assert 'C02' in str(exc) or '合并区域' in str(exc) or '需要唯一' in str(exc), str(exc)
            stats['blocked_C02'] += 1
            print('blocked C02',src.name,flush=True)
            return
        raise AssertionError('accepted invalid input')
    if first is not None:
        info = cells.fr_inspect_cell_properties(sample.name,addr,**kw)
    result = cells.fr_set_cell_properties(sample.name,addr,{'tooltip':'测试'},**kw)
    dst = result['output_viewlet']
    assert result['ok'] and dst != sample.name and sample.read_bytes()==before==src.read_bytes()
    after = cells.fr_inspect_cell_properties(dst,addr,**kw)
    assert after['properties']['tooltip']=='测试'
    if first is not None:
        for field in ('content','style','display','sort','conditions','hyperlinks','widget'):
            assert info[field]==after[field],field
    stats['saved']+=1
    if first is None:
        stats['empty_grid']+=1
    if report.find('FloatElementList') is not None:
        stats['floats'] += floats.fr_list_float_elements(dst,sheet)['count']
    for node in grid.findall('CellElementList/C'):
        sort = node.find('Expand/cellSortAttr')
        if sort is not None and sort.find('sortHeader/sortItem') is not None:
            a = coord_of(node)
            old = cells.fr_inspect_cell_properties(sample.name,a,**kw)['sort']
            rules = [dict(coord=x['coord'],order=x['order']) for x in old['rules']]
            result = cells.fr_set_cell_sort(sample.name,a,rules,old['header'],True,**kw)
            new = parse_xml((tmp/result['output_viewlet']).read_bytes())
            copied = new.getroottree().xpath(base.getroottree().getpath(sort))[0]
            assert signature(sort)==signature(copied) and sample.read_bytes()==before
            stats['clickable_matched']+=1
        chart = node.find("O[@t='CC']")
        if chart is not None and not stats['chart_copy']:
            bindings = charts.bindings(chart)
            if not bindings or not all(b['dataset'] in {d.get('name') for d in base.findall('TableDataMap/TableData')} for b in bindings):
                continue
            if grid is not report:
                continue
            result = floats.fr_add_float_element(sample.name,'MCPchart','chart',{'source_coord':coord_of(node)},sheet)
            target = result['output_viewlet']
            assert floats.fr_list_float_elements(target,sheet)['elements'][-1]['bindings']==bindings
            assert sample.read_bytes()==before==src.read_bytes()
            stats['chart_copy']+=1


def main():
    library = Settings.load().reportlets_dir
    stats = Counter(failed=0, no_grid=0, blocked_C02=0)
    with TemporaryDirectory() as tmp:
        os.environ['FR_REPORTLETS_DIR'] = tmp
        for src in library.rglob('*.cpt'):
            stats['total']+=1
            try:
                verify(src,Path(tmp),stats)
            except Exception as exc:
                stats['failed']+=1
                if stats['failed']<10:
                    print('FAIL', src.name, type(exc).__name__,str(exc)[:150],flush=True)
            finally:
                for item in Path(tmp).glob('source*.cpt'):
                    item.unlink()
    print(dict(stats))
    assert stats['saved'] and not stats['failed'] and stats['clickable_matched'] and stats['chart_copy']
    assert stats['saved']+stats['blocked_C02']+stats['no_grid']==stats['total']


if __name__=='__main__':
    main()
