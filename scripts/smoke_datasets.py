"""All fourteen dataset tools via a stdio server in a throwaway template directory."""
import asyncio
from pathlib import Path
import json
import sys
import tempfile
from zipfile import ZipFile
from lxml import etree as XML
from openpyxl import Workbook
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {'fr_list_datasets', 'fr_inspect_dataset', 'fr_create_dataset', 'fr_update_dataset',
            'fr_delete_dataset', 'fr_rename_dataset', 'fr_copy_dataset', 'fr_preview_dataset',
            'fr_edit_embedded_data', 'fr_import_excel', 'fr_create_relation_dataset',
            'fr_create_tree_dataset', 'fr_list_server_datasets', 'fr_check_dataset_dependencies'}


def fixtures(folder):
    x = Workbook()
    x.active.append(['部门ID', '预算'])
    x.active.append(['a', 1200])
    x.save(folder / '预算.xlsx')
    x.close()
    doc = XML.Element('Duchamp', releaseVersion='11.5.0')
    XML.SubElement(doc, 'TableDataMap')
    store = json.dumps({'stories': [{'id': '1', 'name': '首页', 'widgets': []}]})
    XML.SubElement(doc, 'DuchampTemplateAttr', store=store)
    with ZipFile(folder / '目标.fvs', 'w') as archive:
        archive.writestr('editor.tpl', XML.tostring(doc, encoding='utf8'))
        archive.writestr('store.json', store)
        archive.writestr('assets/keep.bin', b'original')


async def exercise(folder, command=sys.executable, args=None):
    fixtures(folder)
    params = StdioServerParameters(command=command, args=args or ['-B', '-X', 'utf8', str(ROOT / 'run_mcp.py')],
                                   env={'FR_MCP_TOOL_PROFILE':'full','FR_REPORTLETS_DIR': str(folder), 'FR_HOME': str(folder),
                                        'FR_MCP_ENV_FILE': str(folder/'offline.env'),
                                        'FR_BASE_URL': 'offline://not-authorized'}, cwd=str(folder))
    called = set()
    async with stdio_client(params) as (r,w), ClientSession(r,w) as client:
        init = await client.initialize()
        assert init.serverInfo.version == '1.8.0', init.serverInfo
        tools = {t.name for t in (await client.list_tools()).tools}
        assert len(tools) == 217 and EXPECTED <= tools
        assert len((await client.list_resources()).resources) == 5
        async def call(tool, **kwargs):
            result = await client.call_tool(tool, arguments=kwargs)
            assert not result.isError, (tool, result.content)
            called.add(tool)
            return result.structuredContent
        directory = await call('fr_list_server_datasets')
        assert 'available' in directory
        print('MCP',init.serverInfo.version,'tools',len(tools),'server snapshot',directory.get('count'))
        src = '示例.cpt'
        await call('fr_build_cpt', output_viewlet=src, spec={'cells':[{'coord':'A1','text':'部门'}]})
        original = (folder/src).read_bytes()
        async def mutate(tool, **kwargs):
            nonlocal src
            result = await call(tool, viewlet=src, **kwargs)
            assert result['ok'],result
            src = result['output_viewlet']
            return result
        await mutate('fr_create_dataset', dataset_name='组织', kind='embedded', spec={
            'columns':['部门ID','上级ID','部门名称'], 'rows':[['a',None,'总部'],['b','a','研发']]})
        await mutate('fr_edit_embedded_data', dataset_name='组织', operations=[
            {'op':'set_cell','column':'部门名称','row':2,'value':'研发中心'},
            {'op':'append_rows','rows':[['c','a','生产部']]}])
        assert (await call('fr_inspect_dataset',viewlet=src,dataset_name='组织'))['row_count']==3
        await mutate('fr_create_tree_dataset', dataset_name='层级', source='组织', id_field='部门ID', parent_field='上级ID')
        await mutate('fr_import_excel', dataset_name='预算', file_path='预算.xlsx')
        await mutate('fr_create_relation_dataset', dataset_name='关联', sources=['组织','预算'],
                     join_type='left', left_key='部门ID', right_key='部门ID')
        data = await call('fr_preview_dataset',viewlet=src,dataset_name='关联')
        assert data['row_count']==3 and data['rows'][0]['预算']==1200 and data['rows'][1]['预算'] is None
        assert data['rows'][1]['部门名称']=='研发中心'
        await mutate('fr_update_dataset',dataset_name='预算',changes={'rows':[['a',1500]]})
        assert (await call('fr_preview_dataset',viewlet=src,dataset_name='预算'))['rows'][0]['预算']==1500
        await mutate('fr_rename_dataset',dataset_name='组织',new_name='部门')
        deps = await call('fr_check_dataset_dependencies',viewlet=src,dataset_name='部门')
        assert deps['datasets'][0]['reference_count']==1
        blocked = await call('fr_delete_dataset',viewlet=src,dataset_name='部门',output_viewlet='不可写.cpt')
        assert blocked['blocked_by_dependencies'] and not (folder/'不可写.cpt').exists()
        await mutate('fr_delete_dataset',dataset_name='预算')
        copied = await call('fr_copy_dataset',source_viewlet=src,target_viewlet='目标.fvs',dataset_name='层级')
        target = copied['output_viewlet']
        assert copied['copied']==['部门','层级']
        assert (await call('fr_list_datasets',viewlet=target))['count']==2
        assert (await call('fr_preview_dataset',viewlet=target,dataset_name='层级'))['rows'][1]['__parent']=='a'
        for name in (src, target):
            assert (await call('fr_validate_template',viewlet=name))['passed']
        assert (folder/'示例.cpt').read_bytes()==original
        with ZipFile(folder/target) as z:
            assert z.read('assets/keep.bin')==b'original'
        assert EXPECTED <= called
        print('Passed all',len(EXPECTED),'dataset tools. Temporary outputs only.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as td:
        if '--registered' in sys.argv:
            import subprocess
            cfg=json.loads(subprocess.check_output(['codex.cmd','mcp','get','finereport','--json'], encoding='utf8'))
            assert cfg['enabled'] and cfg['transport']['type']=='stdio'
            t=cfg['transport']
            asyncio.run(exercise(Path(td),t['command'],t['args']))
        else:
            asyncio.run(exercise(Path(td)))
