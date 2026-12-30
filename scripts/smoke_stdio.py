"""Smoke-test a real stdio child. --examples writes two new reportlets explicitly."""
import asyncio
from pathlib import Path
import sys
from time import monotonic

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    start = monotonic()
    offline = '--offline' in sys.argv
    if offline and '--examples' in sys.argv:
        raise ValueError('--offline does not write examples')
    params = StdioServerParameters(command=sys.executable, args=['-B', '-X', 'utf8', str(ROOT / 'run_mcp.py')],
                                   cwd=str(ROOT.parent),
                                   env={'FR_MCP_TOOL_PROFILE':'full','FR_BASE_URL': 'offline://not-authorized'} if offline else {"FR_MCP_TOOL_PROFILE":"full"})
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        init = await session.initialize()
        assert init.serverInfo.version == '1.8.0', init.serverInfo
        tools = await session.list_tools()
        assert len(tools.tools) == 217
        assert len((await session.list_resources()).resources) == 5
        print('MCP ready', init.serverInfo.version, len(tools.tools), 'tools in', round(monotonic()-start, 2), 's')

        async def call(name, **kwargs):
            res = await session.call_tool(name, arguments=kwargs)
            if res.isError:
                raise RuntimeError(res.content[0].text[:500])
            return res.structuredContent

        env = await call('fr_env_status')
        assert env['reportlets_exists'] and env['mcp_version'] == init.serverInfo.version
        if offline:
            assert env['preview_service']['url'].startswith('offline://')
            print('real preview: not_verified (offline copy-only run)')
        print(env['reportlets_dir'], env['demo_mode'], 'preview online', env['preview_service']['online'])
        result = await call('fr_search_templates', query='销售', ext='fvs', limit=2)
        print('index', result['indexed'], 'errors', result['error_count'])
        assert not result['error_count'] and result['total'] > 0
        sql = 'SELECT 地区, SUM(销量) AS 合计销量 FROM 销量 WHERE 销量 IS NOT NULL GROUP BY 地区 ORDER BY 合计销量 DESC'
        data = await call('fr_db_dry_run', sql=sql)
        print('summary', data['columns'], data['row_count'])
        assert data['row_count'] > 0
        cpt, fvs = 'MCP示例/地区销量汇总.cpt', 'MCP示例/区域销售看板_v2.fvs'
        if '--examples' in sys.argv:
            header = {'bg': '#E0ECF3', 'size': 84, 'bold': True, 'fg': '#153F65', 'border_color': '#BED1E2'}
            title = {'bg': '#153F65', 'fg': '#FFFFFF', 'size': 120, 'bold': True, 'border': False}
            cells = [{'coord': 'A1:B1', 'text': '地区销量汇总', 'style': title},
                     {'coord': 'A2', 'text': '销售地区', 'style': header},
                     {'coord': 'B2', 'text': '销量合计', 'style': header},
                     {'coord': 'A3', 'ds_col': 'ds.地区', 'expand': 'vertical',
                      'style': {'size': 84, 'border_color': '#D9E4ED'}},
                     {'coord': 'B3', 'ds_col': 'ds.合计销量', 'expand': 'vertical', 'left_parent': 'A3',
                      'style': {'format': 'int', 'size': 84, 'fg': '#00695C', 'border_color': '#D9E4ED'}}]
            if not (Path(env['reportlets_dir']) / cpt).exists():
                r = await call('fr_build_cpt', output_viewlet=cpt, spec={'datasets': [{'name': 'ds', 'sql': sql}],
                    'cells': cells, 'col_widths': [28, 32], 'row_heights': [38, 26, 24], 'page': {'freeze': 'A3'}})
                assert r['ok'], r
            if not (Path(env['reportlets_dir']) / fvs).exists():
                columns = '地区, 销售员, 产品类型, 产品, 销量, 英文简称'
                detail = f'SELECT {columns} FROM 销量 WHERE 地区 IS NOT NULL'
                filtered = detail + ''' ${if(len(area) == 0,"","AND 地区 = '" + area + "'")}'''
                # Check all six source columns and the original area filter on the demo snapshot.
                original = await call('fr_db_dry_run', sql=f'SELECT {columns} FROM 销量', limit=50)
                clean = await call('fr_db_dry_run', sql=detail, limit=50)
                assert original['rows'] == clean['rows'] and original['row_count'] < 50
                for area in {row['地区'] for row in clean['rows']}:
                    check = await call('fr_db_dry_run', sql=detail + " AND 地区 = '${area}'", params={'area': area}, limit=50)
                    assert check['rows'] == [row for row in original['rows'] if row['地区'] == area]
                print('verified sales rows', clean['row_count'])
                r = await call('fr_build_fvs', source_viewlet='第一张FVS模板.fvs', output_viewlet=fvs,
                               operations=[{'op': 'set_widget', 'widget': '区域总销量', 'text': '区域销量总览'},
                                           {'op': 'set_page', 'name': '区域销售看板'},
                                           {'op': 'set_dataset', 'dataset': 'ds1', 'sql': detail},
                                           {'op': 'set_dataset', 'dataset': 'ds2', 'sql': filtered}])
                assert r['ok'], r
        for f in (cpt, fvs):
            if not (Path(env['reportlets_dir']) / f).exists():
                print(f, 'not_verified: sample absent')
                continue
            r = await call('fr_validate_template', viewlet=f)
            print(f, 'validated', r['passed'], 'sql_passed', r.get('sql_passed', True))
            assert r['passed']
            if f == cpt:
                grid = await call('fr_inspect_grid', viewlet=f)
                assert grid['cells'][0]['span'] == '2x1' and grid['layout']['freeze'] == 'A3'
            else:
                board = await call('fr_inspect_fvs', viewlet=f, widget='区域总销量')
                assert board['widgets'][0]['text'] == '区域销量总览'
                master = await call('fr_inspect_fvs', viewlet='第一张FVS模板.fvs')
                saved = await call('fr_inspect_fvs', viewlet=fvs)
                assert [w.get('bindings') for w in saved['widgets']] == [w.get('bindings') for w in master['widgets']]
            if offline:
                continue
            preview = await call('fr_preview_check', viewlet=f, format='csv' if f == cpt else 'html')
            print('preview', preview['ok'], 'requires_login', preview.get('requires_login'))


if __name__ == '__main__':
    asyncio.run(main())
