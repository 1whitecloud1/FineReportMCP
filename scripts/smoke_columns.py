"""Exercise all seven data-column tools over the real local stdio protocol.

The reportlet folder, XML sources and embedded rows are synthetic. The
endpoint is offline. No network request, SQL execution or real writeback.
"""
import asyncio
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from lxml import etree as XML

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"fr_inspect_data_column", "fr_set_data_column", "fr_set_data_filter", "fr_set_data_group",
         "fr_set_data_sort", "fr_set_result_filter", "fr_manage_data_column_batch"}


async def exercise(folder):
    base = folder/'base.cpt'
    with base.open('xb') as stream:
        stream.write(b'<WorkBook><TableDataMap/><ReportParameterAttr><Parameter><Attributes name="area"/>'
                     b'<O>East</O></Parameter></ReportParameterAttr><Report name="data">'
                     b'<CellElementList/></Report></WorkBook>')
    server = StdioServerParameters(command=sys.executable, args=['-B','-X','utf8',str(ROOT/'run_mcp.py')],
                                  cwd=str(folder), env={'FR_MCP_TOOL_PROFILE':'full','FR_HOME':str(folder),'FR_REPORTLETS_DIR':str(folder),
                                  'FR_MCP_ENV_FILE':str(folder/'offline.env'),'FR_BASE_URL':'offline://not-authorized'})
    seen = set()
    async with stdio_client(server) as (r,w), ClientSession(r,w) as client:
        init = await client.initialize()
        tools = {t.name for t in (await client.list_tools()).tools}
        assert init.serverInfo.version == '1.8.0' and len(tools)==217 and TOOLS <= tools
        assert len((await client.list_resources()).resources)==5

        async def call(tool, **kwargs):
            reply = await client.call_tool(tool, arguments=kwargs)
            assert not reply.isError, (tool, reply.content)
            seen.add(tool)
            return reply.structuredContent

        current = 'base.cpt'
        saved = []
        async def write(tool, **kwargs):
            nonlocal current
            before = (folder/current).read_bytes()
            dest = f'check_{len(saved)+1}.cpt'
            assert not (folder/dest).exists()
            result = await call(tool, viewlet=current, output_viewlet=dest, **kwargs)
            assert result['ok'] and result['output_viewlet']==dest and (folder/current).read_bytes()==before, result
            if tool in TOOLS:
                assert result['validation']['passed'] and result['validation']['preview']=='not_verified'
            assert (await call('fr_validate_template',viewlet=dest))['passed']
            current = dest
            saved.append(dest)

        await write('fr_create_dataset', dataset_name='sales',kind='embedded',
                    spec={'columns':['region',{'name':'amount','type':'int'}],
                          'rows':[['East',10],['West',15],['East',20],['North',40]]})
        await write('fr_set_data_column',coord='A1',spec={'dataset':'sales','column':'region','mode':'group'})
        await write('fr_set_data_column',coord='B1',spec={'dataset':'sales','column':'amount','mode':'list',
                    'expand':'vertical','left_parent':'A1'})
        rows = (await call('fr_preview_dataset',viewlet=current,dataset_name='sales'))['rows']
        assert len(rows)==4
        for value, expected in ((None,(4,85)),('East',(2,30)),('missing',(0,0))):
            conditions = [] if value is None else [{'column':'region','operator':'=','value':value}]
            await write('fr_set_data_filter',coord='B1',conditions=conditions)
            obj = (await call('fr_inspect_data_column',viewlet=current,coord='B1'))['data_column']
            raw = XML.parse(str(folder/current)).find("Report/CellElementList/C[@c='1']/O/Condition")
            assert obj['column']=='amount'
            if value is None:
                assert raw is None and obj['filter'] is None
                matching = rows
            else:
                assert obj['filter']['value']==value and raw.find('Compare').get('op')=='0'
                assert raw.findtext('CNAME')=='region' and raw.findtext('Compare/O')==value
                matching = [row for row in rows if row[raw.findtext('CNAME')]==raw.findtext('Compare/O')]
            assert (len(matching),sum(int(row[obj['column']]) for row in matching))==expected
            print('offline XML + embedded data',value,expected)

        await write('fr_set_data_filter',coord='B1',conditions=[{'column':'region','operator':'=','parameter':'area'}])
        await write('fr_set_data_sort',coord='B1',rules=[{'column':'amount','order':'desc'}])
        await write('fr_set_data_sort',coord='B1',stage='expanded',rules=[{'coord':'A1','order':'asc'}])
        await write('fr_set_result_filter',coord='B1',result_filter={'kind':'top','count':2})
        await write('fr_set_data_group',coord='B1',group={'mode':'summary','aggregation':'average'})
        ops = [{'coord':'B1','changes':{'aggregation':'count'}},
               {'coord':'A1','changes':{'conditions':[{'formula':'LEN(region)>0'}]}}]
        table_before = set(folder.glob('*.cpt'))
        preflight = await call('fr_manage_data_column_batch',viewlet=current,operations=ops,dry_run=True)
        assert preflight['ok'] and len(preflight['impact'])==2 and 'output_viewlet' not in preflight, preflight
        for change, code in (({'operations':ops + [{'coord':'B1','changes':{'conditions':[
                              {'column':'missing','operator':'=','value':0}]}}]}, 'D002'),
                             ({'operations':ops,'expected_source_sha256':'0'*64},'P002'),
                             ({'operations':ops,'output_viewlet':'base.cpt'},'P001')):
            failure = await call('fr_manage_data_column_batch',viewlet=current,**change)
            assert not failure['ok'] and failure['code']==code and 'output_viewlet' not in failure, failure
        assert set(folder.glob('*.cpt'))==table_before
        assert hashlib.sha256((folder/current).read_bytes()).hexdigest()==preflight['source_sha256']
        await write('fr_manage_data_column_batch',operations=ops,expected_source_sha256=preflight['source_sha256'])
        result = await call('fr_inspect_data_column',viewlet=current,coord='B1')
        model = result['data_column']
        assert model['aggregation']=='count' and model['filter']['parameter']=='area'
        assert model['parents']['left']=='A1' and model['sort']['rules'][0]['column']=='amount'
        assert model['expanded_sort']['rules'][0]['coord']=='A1' and model['result_filter']['count']==2
        dependency = await call('fr_check_dataset_dependencies',viewlet=current,dataset_name='sales',column='amount')
        assert {'binding','aggregation','sort'} <= {r['role'] for r in dependency['datasets'][0]['affected_columns']}
        assert TOOLS <= seen
        print('OK stdio:',len(TOOLS),'column tools,',len(saved),'copies, saved exactly one batch; preview=not_verified')


if __name__ == '__main__':
    with TemporaryDirectory(prefix='fr-column-stdio-') as tmp:
        asyncio.run(exercise(Path(tmp)))
