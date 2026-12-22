"""Regression tests for local CPT/Duchamp behavior, isolated from installed templates."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from zipfile import ZipFile

from lxml import etree as XML
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from finereport_mcp import preview_client, server
from finereport_mcp.catalog import search
from finereport_mcp.config import Settings, resolve_viewlet_path
from finereport_mcp.demo_snapshot import connection
from finereport_mcp.fvs import Board, edit_fvs, inspect_fvs
from finereport_mcp.grid_engine import build_cpt_from_spec, edit_cpt_grid, inspect_grid
from finereport_mcp.storage import dump_xml, parse_xml


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(tmp_path))
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path / 'unused.env'))
    monkeypatch.setenv('FR_RELEASE_VERSION', '11.5.0')
    for k in ['FR_USERNAME', 'FR_PASSWORD']:
        monkeypatch.delenv(k, raising=False)
    return Settings.load()


CHART = '''<ChartCollection><MoreNameCDDefinition><TableData><Name>sales</Name></TableData>
<CategoryName value="地区"/><ChartSummaryColumn name="销量" summary="sum"/></MoreNameCDDefinition>
<OneValueCDDefinition valueName="销量" seriesName="地区"><TableData><Name>sales</Name></TableData>
</OneValueCDDefinition></ChartCollection>'''


def board_file(path, *, inline=False, dual=True, mismatch=False, sql='SELECT 地区,销量 FROM 销量 WHERE 地区 IS NOT NULL'):
    root = XML.Element('Duchamp', releaseVersion='11.5.0')
    td = XML.SubElement(XML.SubElement(root, 'TableDataMap'), 'TableData', name='sales')
    XML.SubElement(td, 'Query').text = XML.CDATA(sql)
    XML.SubElement(XML.SubElement(td, 'Connection'), 'DatabaseName').text = 'FRDemo'
    props = {'stringChartCollection': CHART} if inline else {'configFile': 'graph'}
    widgets = [
        {'id': 't', 'type': 'd-text-title', 'name': '标题', 'props': {'value': '原题'},
         'states': {'matrix': [1, 0, 0, 1, 4, 6], 'width': 120}},
        {'id': 'r', 'type': 'd-text', 'name': '说明', 'props': {'values': [
            {'insert': '总额'}, {'insert': {'formula': 'SUM(A2)'}}, {'insert': '元\n'}]}},
        {'id': 'c', 'type': 'd-chart', 'widgetType': 'chart', 'name': '图', 'props': props},
        {'id': 'g', 'type': 'd-group', 'name': '分组'},
    ]
    store = {'width': 900, 'styleConfig': {'theme_config': {'textColor': '#ffffff'}},
             'stories': [{'id': 'p', 'name': '首页', 'widgets': widgets}]}
    body = json.dumps(store, ensure_ascii=False)
    XML.SubElement(root, 'DuchampTemplateAttr', store=body)
    with ZipFile(path, 'w') as z:
        z.writestr('editor.tpl', dump_xml(root))
        if dual:
            z.writestr('store.json', '{}' if mismatch else body)
        if not inline:
            z.writestr('graph.chart', CHART)
        z.writestr('/geo/keep.bin', b'\x00\xffbinary')
        z.writestr('precomputeAttributes.json', '{}')
    return path


def test_mcp_fvs_sql_layout(tmp_path, cfg):
    board_file(tmp_path/'input.fvs')
    ops = [dict(op='set_dataset', dataset='sales', sql='SELECT 地区, 销量 FROM 销量 WHERE 销量>0')]
    assert server.fr_build_fvs('input.fvs', 'new.fvs', json.dumps(ops))['ok']
    assert server.fr_edit_fvs('input.fvs', ops, output_viewlet='edit.fvs')['ok']
    for name in ['new.fvs','edit.fvs']:
        assert inspect_fvs(tmp_path/name)['datasets'][0]['sql']=='SELECT 地区, 销量\nFROM 销量\nWHERE 销量>0'
    assert '\n' not in ops[0]['sql']
    assert '\n' not in inspect_fvs(tmp_path/'input.fvs')['datasets'][0]['sql']


def test_cpt_preserve_cell_and_sheet(tmp_path, cfg):
    src, dst = tmp_path / '源.cpt', tmp_path / '改.cpt'
    src.write_bytes('''<WorkBook releaseVersion="10.0.0"><Report name="封面"><CellElementList>
<C c="0" r="0"><O>封面</O></C></CellElementList></Report><Report name="明细"><Block>
<CellElementList><C c="0" r="0"><O>保留</O></C></CellElementList></Block><Block><CellElementList>
<C c="0" r="0"><O>父</O></C><C c="1" r="0" cs="2" s="0"><O><![CDATA[旧]]></O><Widget class="custom"/>
<Expand left="A1" dir="0"><Keep/></Expand></C></CellElementList></Block></Report>
<StyleList><Style><FRFont name="宋体" style="2" size="80"/></Style></StyleList></WorkBook>'''.encode())
    original = src.read_bytes()
    op = {'op': 'set_cell', 'sheet': '明细', 'block': 1, 'coord': 'B1', 'text': '新<&>题'}
    assert edit_cpt_grid(src, dst, [op], settings=cfg)['ok']
    assert original == src.read_bytes()
    assert inspect_grid(dst)['cells'][0]['value'] == '封面'
    assert inspect_grid(dst, sheet='明细')['cells'][0]['value'] == '保留'
    changed = inspect_grid(dst, sheet='明细', block=1)['cells'][1]
    assert (changed['span'], changed['value'], changed['left_parent'], changed['expand']) == ('2x1', '新<&>题', 'A1', 'vertical')
    root = parse_xml(dst.read_bytes())
    assert root.get('releaseVersion') == '10.0.0'
    cell = root.find(".//C[@c='1']")
    assert cell.get('s') == '0' and cell.find('Expand/Keep') is not None and cell.find('Widget').get('class') == 'custom'
    assert '<![CDATA[新<&>题]]>' in dst.read_text('utf8')
    out = tmp_path / '样式.cpt'
    assert edit_cpt_grid(dst, out, [dict(op, style={'bold': True})], settings=cfg)['ok']
    fonts = parse_xml(out.read_bytes()).findall('StyleList/Style/FRFont')
    assert [f.get('style') for f in fonts] == ['2', '3'] and fonts[1].get('name') == '宋体'


def test_cpt_empty_styles_dimensions_merge_and_block(tmp_path, cfg):
    src, dst, done = [tmp_path / (name + '.cpt') for name in ('a', 'b', 'c')]
    src.write_bytes(b'<WorkBook><Report name="A"><CellElementList><C c="0" r="0"><O>Title</O></C></CellElementList></Report></WorkBook>')
    ops = [{'op': 'set_cell', 'coord': 'A1', 'style': {'bold': True}}, {'op': 'merge', 'coord': 'A1:C1'},
           {'op': 'set_dimensions', 'col_widths': {'B': 20}, 'row_heights': {'2': 28}}]
    assert edit_cpt_grid(src, dst, ops, settings=cfg)['ok']
    grid = inspect_grid(dst)
    assert grid['cells'][0]['span'] == '3x1' and grid['cells'][0]['style']['bold']
    assert grid['layout']['row_height_count'] == 2
    bad = edit_cpt_grid(dst, done, [{'op': 'set_cell', 'coord': 'C1', 'text': '重叠'}], settings=cfg)
    assert bad['blocked_by_semantics'] and not done.exists()
    assert edit_cpt_grid(dst, done, [{'op': 'unmerge', 'coord': 'A1'}], settings=cfg)['ok']
    assert 'span' not in inspect_grid(done)['cells'][0]
    with pytest.raises(FileExistsError):
        edit_cpt_grid(src, dst, ops, settings=cfg)


@pytest.mark.parametrize('invalid', [{'txt': '拼写'}, {'ds_col': '不存在.数量'}, {'style': {'weight': 600}},
                                      {'text': 'a', 'formula': '1'}, {'expand': 'wrong'}])
def test_invalid_cells_do_not_publish(invalid, tmp_path, cfg):
    dst = tmp_path / 'invalid.cpt'
    with pytest.raises(ValueError):
        build_cpt_from_spec(dst, {'cells': [dict(coord='A1', **invalid)]}, settings=cfg)
    assert not dst.exists()


def test_cpt_chart_only_from_donor(tmp_path, cfg):
    (tmp_path / '母版.cpt').write_text(f'<WorkBook><Report><CellElementList><C c="0" r="0"><O t="CC">{CHART}</O></C></CellElementList></Report></WorkBook>', encoding='utf8')
    spec = {'datasets': [{'name': 'sales', 'sql': 'SELECT 地区,金额 FROM 销量 WHERE 地区 IS NOT NULL'}],
            'charts': [{'coord': 'A1:C4', 'source_coord': 'A1', 'source_viewlet': '母版.cpt', 'binding': {'values': ['金额']}}]}
    dst = tmp_path / '图.cpt'
    result = build_cpt_from_spec(dst, spec, settings=cfg)
    assert result['ok'] and result['cell_count'] == 1
    assert parse_xml(dst.read_bytes()).get('releaseVersion') == cfg.release_version
    chart = inspect_grid(dst)['cells'][0]
    assert chart['span'] == '3x4' and chart['bindings'][0]['values'] == ['金额']


@pytest.mark.parametrize('inline,dual', [(True, False), (False, True)])
def test_board_roundtrip(tmp_path, cfg, inline, dual):
    src = board_file(tmp_path / '母版.fvs', inline=inline, dual=dual)
    original = src.read_bytes()
    dst = tmp_path / '成品.fvs'
    ops = [{'op': 'set_canvas', 'width': 1024, 'theme': {'colors': ['#abcdef'], 'textColor': '#121212'}},
           {'op': 'set_page', 'name': '销售看板'},
           {'op': 'set_widget', 'widget': '标题', 'text': '本月', 'color': '#ffffff', 'x': 44, 'bold': True},
           {'op': 'set_widget', 'widget': '分组', 'hide': True},
           {'op': 'copy_widget', 'widget': 't', 'name': '新标题', 'text': '本季'},
           {'op': 'set_widget', 'widget': '说明', 'run': 2, 'text': '万元'},
           {'op': 'bind_chart', 'widget': '图', 'category': '月份', 'values': ['金额', '数量']},
           {'op': 'bind_chart', 'widget': '图', 'index': 1, 'series': '城市', 'values': ['金额']},
           {'op': 'set_dataset', 'dataset': 'sales', 'sql': 'SELECT 月份,城市,金额,数量 FROM 统计 WHERE 月份 IS NOT NULL'}]
    res = edit_fvs(src, dst, ops, new_template=True)
    assert src.read_bytes() == original and res['ok']
    assert ('store.json' in res['changed_entries']) is dual
    assert ('graph.chart' in res['changed_entries']) is not inline
    b = Board(dst)
    assert b.validate()['passed'] and b.read('/geo/keep.bin') == b'\x00\xffbinary'
    assert b.root.find('TemplateIdAttMark/TemplateIdAttMark').get('TemplateId')
    assert b.store['styleConfig']['theme_config']['groupColor']['colors'] == ['#abcdef']
    assert b.pages[0]['widgets'][1]['props']['values'][1]['insert']['formula'] == 'SUM(A2)'
    info = inspect_fvs(dst)
    assert info['pages'][0]['name'] == '销售看板' and info['canvas']['width'] == 1024
    title, rich, chart, group, new = info['widgets']
    assert title['text'] == '本月' and title['x'] == 44 and group['hide']
    assert rich['runs'][2] == '万元\n' and new['text'] == '本季' and new['id'] != title['id']
    assert chart['bindings'][0]['values'] == ['金额', '数量'] and chart['bindings'][1]['series'] == '城市'
    assert info['datasets'][0]['sql'] == ops[-1]['sql']
    assert any('预计算' in warning for warning in res['warnings'])
    with pytest.raises(FileExistsError):
        edit_fvs(src, dst, ops)


@pytest.mark.parametrize('op', [{'op': 'set_canvas'}, {'op': 'set_page', 'titel': '标题'},
                                {'op': 'set_widget', 'widget': 't'}, {'op': 'set_widget', 'widget': 'r', 'run': 1, 'text': '替换'},
                                {'op': 'bind_chart', 'widget': 'c', 'dataset': 'missing'},
                                {'op': 'set_dataset', 'dataset': 'sales', 'sql': 'SELECT * FROM 销量'}])
def test_fvs_failures_atomic(tmp_path, op):
    src, dst = board_file(tmp_path / 'a.fvs'), tmp_path / 'b.fvs'
    with pytest.raises(ValueError):
        edit_fvs(src, dst, [{'op': 'set_page', 'name': '改名'}, op])
    assert not dst.exists() and Board(src).pages[0]['name'] == '首页'


def test_inconsistent_store_and_inherited_sql(tmp_path, cfg):
    with pytest.raises(ValueError, match='不一致'):
        Board(board_file(tmp_path / 'broken.fvs', mismatch=True))
    board_file(tmp_path / 'old.fvs', sql='SELECT * FROM sales')
    report = server.fr_validate_template('old.fvs')
    assert report['structure_passed'] and not report['sql_passed'] and not report['passed']
    for name in ('old.fvs', 'a.cpt'):
        if name.endswith('.cpt'):
            (tmp_path / name).write_bytes(b'<WorkBook/>')
        with pytest.raises(ValueError):
            server.fr_upsert_param(name, 'area', output_viewlet='b.fvs')
        with pytest.raises(ValueError):
            server.fr_patch_js_event(name, 't', 'click', '', output_viewlet='b.fvs')
    assert not (tmp_path / 'b.fvs').exists()


def test_incremental_catalog_and_paths(tmp_path, cfg):
    cache = tmp_path / 'cache'
    src = board_file(tmp_path / '看板.fvs')
    assert search('看板 标题', settings=cfg, cache_dir=cache)['total'] == 1
    assert search(settings=cfg, cache_dir=cache)['updated'] == 0
    file = tmp_path / '明细.cpt'
    file.write_bytes(b'<WorkBook><Report name="first"/></WorkBook>')
    assert search('first', settings=cfg, cache_dir=cache)['updated'] == 1
    file.write_bytes(b'<WorkBook><Report name="second"/></WorkBook>')
    assert search('second', settings=cfg, cache_dir=cache)['total'] == 1
    src.unlink()
    assert search(settings=cfg, cache_dir=cache)['indexed'] == {'cpt': 1}
    for invalid in ('../a.cpt', '/a.cpt', 'D:/x.cpt', 'data.txt'):
        with pytest.raises(ValueError):
            resolve_viewlet_path(invalid, cfg)


def test_hsql_snapshot_readonly(tmp_path):
    src = tmp_path / 'FRDemo.script'
    src.write_text(r'''CREATE MEMORY TABLE PUBLIC.SALES("\u5730\u533a" VARCHAR(30),AMOUNT DOUBLE,IMAGE BLOB)
SET SCHEMA PUBLIC
INSERT INTO SALES VALUES('\u4e1c',12.5,1)
SET SCHEMA OTHER
INSERT INTO SALES VALUES('ignore',1,3)
''', encoding='utf8')
    original = src.read_bytes()
    with closing(connection(src)) as db:
        assert db.execute('SELECT 地区, AMOUNT, IMAGE FROM SALES').fetchall() == [('东', 12.5, None)]
        with pytest.raises(sqlite3.OperationalError):
            db.execute('UPDATE SALES SET AMOUNT=0')
    assert src.read_bytes() == original


def test_preview_requires_actual_data(tmp_path, cfg, monkeypatch):
    from dataclasses import replace
    cfg = replace(cfg, base_url='http://localhost/decision')  # _fetch_report is mocked below
    assert '/view/duchamp?' in preview_client._preview_url(cfg.base_url, {'viewlet': '看板.fvs'})
    (tmp_path / 'a.cpt').write_bytes(b'<WorkBook/>')
    for url, requires_login in [('http://localhost/decision/login', True), ('http://localhost/view/report', False)]:
        monkeypatch.setattr(preview_client, '_fetch_report', lambda *args, **kwargs: (200, url, b'<html>redirect</html>'))
        report = preview_client.preview_check('a.cpt', fmt='csv', settings=cfg)
        assert not report['ok'] and bool(report.get('requires_login')) is requires_login
        assert 'csv_summary' not in report


def test_stdio_edits_in_isolated_directory(tmp_path):
    board_file(tmp_path / '看板.fvs')
    runner = Path(__file__).resolve().parents[1] / 'run_mcp.py'
    params = StdioServerParameters(command=sys.executable, args=['-B', '-X', 'utf8', str(runner)], cwd=str(tmp_path),
                                   env={'FR_REPORTLETS_DIR': str(tmp_path), 'FR_MCP_ENV_FILE': str(tmp_path / 'unused.env')})

    async def exercise():
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()

            async def call(name, **kwargs):
                result = await client.call_tool(name, arguments=kwargs)
                assert not result.isError, result.content
                return result.structuredContent

            r = await call('fr_build_cpt', output_viewlet='报表.cpt', spec={'cells': [{'coord': 'A1:B1', 'text': '首版'}]})
            assert r['ok']
            r = await call('fr_edit_cpt_grid', viewlet='报表.cpt', operations=[{'op': 'set_cell', 'coord': 'A1', 'text': '修订'}])
            assert r['output_viewlet'] == '报表_v2.cpt'
            cell = (await call('fr_inspect_grid', viewlet=r['output_viewlet']))['cells'][0]
            assert cell['span'] == '2x1' and cell['value'] == '修订'
            r = await call('fr_edit_fvs', viewlet='看板.fvs', operations=[{'op': 'set_page', 'name': '新版'}])
            assert r['output_viewlet'] == '看板_v2.fvs'
            assert (await call('fr_inspect_fvs', viewlet=r['output_viewlet']))['pages'][0]['name'] == '新版'
            assert (await call('fr_validate_template', viewlet=r['output_viewlet']))['passed']

    asyncio.run(exercise())

