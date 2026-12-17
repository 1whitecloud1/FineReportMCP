"""Exercise all v0.8 tools on a copy of an installed, clickable sort example."""
import asyncio
import json
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from lxml import etree as XML
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from finereport_mcp.config import Settings
from finereport_mcp.storage import dump_xml, parse_xml

EXPECTED = {'fr_' + name for name in '''inspect_cell_properties set_cell_properties set_cell_style
set_cell_display set_cell_sort manage_hyperlinks list_float_elements add_float_element edit_float_element
delete_float_element set_cell_widget set_widget_dictionary set_widget_validation manage_cell_conditions
inspect_cell_interactions'''.split()}


def launch(folder):
    command, args = sys.executable, ['-B', '-X', 'utf8', str(ROOT/'run_mcp.py')]
    if '--registered' in sys.argv:
        cfg = json.loads(subprocess.check_output(['codex.cmd','mcp','get','finereport','--json'],encoding='utf8'))
        t = cfg['transport']
        assert cfg['enabled'] and t['type'] == 'stdio'
        command, args = t['command'], t['args']
        assert Path(command).samefile(ROOT/'.venv/Scripts/python.exe')
        assert any(Path(a).samefile(ROOT/'run_mcp.py') for a in args if a.endswith('run_mcp.py'))
    print('stdio', command, 'run_mcp.py', flush=True)
    return StdioServerParameters(command=command,args=args,cwd=str(folder),env={'FR_REPORTLETS_DIR':str(folder), 'FR_HOME': str(folder),
        'FR_MCP_ENV_FILE': str(folder/'offline.env'), 'FR_BASE_URL':'offline://not-authorized'})


def sort_xml(root):
    node = root.find("Report/CellElementList/C[@c='0'][@r='1']/Expand/cellSortAttr")
    assert node is not None
    return XML.tostring(XML.fromstring(XML.tostring(node),XML.XMLParser(remove_blank_text=True)),method='c14n')


async def check_guide(folder, call):
    """Replay the exact tools/call params published in the Chinese guide."""
    guide = (ROOT / 'CELL_TOOLS_GUIDE.md').read_text(encoding='utf8')
    examples = [json.loads(block) for block in re.findall(r'```json\n(.*?)\n```', guide, re.S)]
    assert len(examples) == 16 and {e['name'] for e in examples} == EXPECTED | {'fr_build_cpt'}
    saved = 0
    for example in examples:
        before = {f: f.read_bytes() for f in folder.glob('*.cpt')}
        args = example['arguments']
        result = await call(example['name'], **args)
        assert all(f.read_bytes() == data for f, data in before.items())
        created = set(folder.glob('*.cpt')) - set(before)
        if 'output_viewlet' in args:
            assert result['ok'] and result['output_viewlet'] == args['output_viewlet']
            dest = folder / result['output_viewlet']
            assert created == {dest} and parse_xml(dest.read_bytes()).tag == 'WorkBook'
            saved += 1
        else:
            assert not created
        if example['name'] == 'fr_inspect_cell_interactions':
            assert result['references'] == ['A2', 'C2'] and result['hyperlinks'][0]['local_target_exists']
    assert saved == 13
    assert (await call('fr_validate_template', viewlet='单格12.cpt'))['passed']
    state = await call('fr_inspect_cell_properties', viewlet='单格12.cpt', coord='C2')
    assert state['widget']['required'] and state['widget']['dictionary']['item_count'] == 2
    assert (await call('fr_list_float_elements', viewlet='单格12.cpt'))['count'] == 0
    print('OK guide:', len(examples), 'calls,', saved, 'files checked, final template validated')


async def check_rebind(folder, call, client):
    """Use real tools/call for both read paths, a batch rejection, and no-clobber."""
    template = 'column-seed.cpt'
    sql = 'SELECT region, amount FROM sales WHERE region IS NOT NULL'
    spec = {'datasets': [{'name': 'ds1', 'sql': sql},
                         {'name': 'ds2', 'sql': 'SELECT amount FROM sales WHERE amount IS NOT NULL'}],
            'cells': [{'coord': 'A1', 'ds_col': 'ds1.amount', 'mode': 'summary', 'aggregation': 'count'},
                      {'coord': 'B1', 'formula': '=A1+1'}]}
    made = await call('fr_build_cpt', output_viewlet=template, spec=spec)
    assert made['ok'], made
    root = parse_xml((folder/template).read_bytes())
    o = root.find("Report/CellElementList/C[@c='0']/O")
    cond = XML.SubElement(o, 'Condition', {'class': 'com.fr.data.condition.CommonCondition'})
    XML.SubElement(cond, 'CNAME').text = XML.CDATA('region')
    XML.SubElement(XML.SubElement(cond, 'Compare', op='0'), 'O').text = XML.CDATA('east')
    XML.SubElement(o, 'VendorExt', marker='keep')
    seed = dump_xml(root)
    with (folder/'column.cpt').open('xb') as stream:
        stream.write(seed)
    op = {'op': 'set_cell', 'coord': 'A1', 'ds_col': {'dataset': 'ds1', 'column': 'amount'}}
    res = await call('fr_edit_cpt_grid', viewlet='column.cpt', operations=[op], output_viewlet='copy.cpt')
    assert res['ok'] and res['output_viewlet'] == 'copy.cpt'
    props = await call('fr_inspect_cell_properties', viewlet='copy.cpt', coord='A1')
    grid = await call('fr_inspect_grid', viewlet='copy.cpt')
    summary = grid['cells'][0]['data_column']
    assert summary == props['data_column'] and summary['aggregation'] == 'count'
    assert summary['filter']['references'] == [{'dataset': 'ds1', 'column': 'region'}]
    assert summary['unknown_nodes'][0]['tag'] == 'VendorExt' and not props['conditions']
    for fn in ('count', 'sum', 'average', 'min', 'max'):
        change = {'op': 'set_cell', 'coord': 'A1', 'aggregation': fn}
        saved = await call('fr_edit_cpt_grid', viewlet='copy.cpt', operations=[change], output_viewlet=fn+'.cpt')
        assert saved['ok'], saved
        read = await call('fr_inspect_cell_properties', viewlet=fn+'.cpt', coord='A1')
        assert read['content']['aggregation'] == fn and read['data_column']['filter'] == summary['filter']
    blocked = await call('fr_edit_cpt_grid', viewlet='column.cpt', output_viewlet='never.cpt',
                         operations=[{'op': 'set_cell', 'coord': 'B1', 'formula': '=A1+2'},
                                     dict(op, ds_col='ds2.amount')])
    assert blocked['code'] == 'D002' and 'output_viewlet' not in blocked and not (folder/'never.cpt').exists()
    assert blocked['conflict']['coord'] == 'A1' and blocked['conflict']['conflicting_fields'][0]['column'] == 'region'
    # A plain text edit does not authorize discarding a DSColumn's filter or aggregation.
    protected = await call('fr_edit_cpt_grid', viewlet='column.cpt', output_viewlet='drift.cpt',
                           operations=[{'op': 'set_cell', 'coord': 'B1', 'style': {'bold': True}},
                                       {'op': 'set_cell', 'coord': 'A1', 'text': 'not a binding'}])
    assert protected['code'] == 'V001' and 'output_viewlet' not in protected and not (folder/'drift.cpt').exists()
    drift = {d['field']: d for d in protected['changed_outside_request'] if d['coord'] == 'A1'}
    assert drift['aggregation']['code'] == 'D003' and drift['aggregation']['before'] == 'count'
    assert drift['filter']['before'] and not drift['filter']['after']
    copy = (folder/'copy.cpt').read_bytes()
    existing = await client.call_tool('fr_edit_cpt_grid', arguments={
        'viewlet': 'column.cpt', 'output_viewlet': 'copy.cpt', 'operations': [op]})
    assert existing.isError and (folder/'copy.cpt').read_bytes() == copy
    assert (folder/'column.cpt').read_bytes() == seed
    print('OK stdio: DSColumn round-trip, both inspections, 5 aggregations, D002 and V001/D003 batches, exclusive target')


async def exercise(folder):
    original = next(Settings.load().reportlets_dir.rglob('多列动态扩展后排序.cpt'))
    source = original.read_bytes()
    current = '母版.cpt'
    (folder/current).write_bytes(source)
    Image.new('RGB',(11,9),'orange').save(folder/'logo.png')
    called, outputs = set(), []
    async with stdio_client(launch(folder)) as (r,w), ClientSession(r,w) as client:
        init = await client.initialize()
        tools = {t.name for t in (await client.list_tools()).tools}
        uris = {str(x.uri) for x in (await client.list_resources()).resources}
        assert init.serverInfo.version == '1.0.0' and len(tools)==155 and EXPECTED <= tools
        assert uris == {'finereport://env/datasources','finereport://templates/catalog', 'finereport://online/templates',
                        'finereport://online/connections', 'finereport://online/datasets'}
        print(init.serverInfo.version, len(tools), 'tools', len(uris), 'resources')

        async def call(tool, **kwargs):
            res = await client.call_tool(tool, arguments=kwargs)
            assert not res.isError, (tool, res.content)
            called.add(tool)
            return res.structuredContent

        env = await call('fr_env_status')
        assert Path(env['reportlets_dir']).samefile(folder), 'Unexpected template directory'

        async def inspect(coord):
            return await call('fr_inspect_cell_properties',viewlet=current,coord=coord)

        async def write(tool, **kwargs):
            nonlocal current
            before = (folder/current).read_bytes()
            dest = f'step{len(outputs)+1}.cpt'
            assert not (folder/dest).exists()
            result = await call(tool,viewlet=current,output_viewlet=dest,**kwargs)
            assert result['ok'] and result['output_viewlet']==dest and result['source_viewlet']==current
            assert (folder/current).read_bytes()==before
            current = dest
            root = parse_xml((folder/current).read_bytes())
            assert root.tag=='WorkBook'
            outputs.append(current)
            if 'coord' in kwargs:
                read = await inspect(kwargs['coord'])
                for key in ('sort','properties','style','widget','display'):
                    if key in result:
                        assert result[key]==read[key], (tool,key)
                if 'items' in result:
                    assert result['items']==read['hyperlinks' if tool=='fr_manage_hyperlinks' else 'conditions']
            else:
                items = (await call('fr_list_float_elements',viewlet=current))['elements']
                if 'element' in result:
                    assert result['element'] in items
                else:
                    assert result['deleted'] not in [x['name'] for x in items]
            return root

        for invalid in ({'style':{'bold':True},'unexpected':1}, {'style':{'bold':True,'unexpected':1}}):
            args = dict(viewlet=current, coord='A1', output_viewlet='must-not-exist.cpt', **invalid)
            rejected = await client.call_tool('fr_set_cell_style', arguments=args)
            assert rejected.isError and 'unexpected' in str(rejected.content), rejected.content
            assert not (folder/args['output_viewlet']).exists() and (folder/current).read_bytes()==source
        print('OK rejected unknown top-level and nested parameters without writing')
        baseline = await call('fr_validate_template',viewlet=current)
        peer = await inspect('B1')
        await write('fr_set_cell_properties',coord='B2',properties={'left_parent':'A2','horizontal_stretch':False,
                    'vertical_stretch':True,'adjust':'height','tooltip':'单价','print_zero':False})
        await write('fr_set_cell_style',coord='A1',style={'bold':True,'italic':True,'bg':'#DEEBFF',
                    'borders':{'bottom':{'style':2,'color':'#134A81'}}})
        assert (await inspect('B1'))['style']==peer['style']
        await write('fr_set_cell_display',coord='B2',kind='formula',options={'formula':'=A2+1'})
        root = await write('fr_set_cell_sort',coord='A2',rules=[{'coord':'C2','order':'desc'},
                           {'coord':'F2','order':'asc'}],header='C1',clickable=True)
        assert sort_xml(root)==sort_xml(parse_xml(source)), 'native multi-field sort mismatch'
        links = [{'type':'report','reportlet':'母版.cpt','target':'_dialog','params':{'key':'=A2'}},
                 {'type':'web','url':'https://example.org/'},{'type':'js','code':'var total = 1;'}]
        await write('fr_manage_hyperlinks',coord='B2',operations=[{'op':'add','name':s['type'],'spec':s} for s in links])
        await write('fr_set_cell_widget',coord='C2',widget_type='combo',options={'name':'地区'})
        await write('fr_set_widget_dictionary',coord='C2',dictionary={'items':[{'key':'1','value':'华东'}]})
        await write('fr_set_widget_validation',coord='C2',validation={'required':True,'message':'请选择地区'})
        await write('fr_manage_cell_conditions',coord='B2',operations=[{'op':'add','name':'警示', 'spec':{
                    'when':{'any':[{'op':'<','value':0},{'formula':'=F2>100'}]},'actions':{'fg':'#990000'}}}])
        interactions = await call('fr_inspect_cell_interactions',viewlet=current,coord='B2')
        assert {'A2','F2'} <= set(interactions['references']) and interactions['hyperlinks'][0]['local_target_exists']
        await write('fr_add_float_element',name='说明',kind='text',spec={'text':'销售','width':150})
        await write('fr_add_float_element',name='图标',kind='image',spec={'image_path':'logo.png','position':1})
        await write('fr_edit_float_element',name='说明',changes={'new_name':'备注','text':'销售额','position':1,'y':7})
        await write('fr_delete_float_element',name='图标')
        report = await call('fr_validate_template',viewlet=current)
        assert report['hygiene']['healthy'] and report['xml_semantics']['passed']
        assert report['sql_gates']==baseline['sql_gates'] and report['passed']==baseline['passed']
        assert XML.tostring(parse_xml(source).find('TableDataMap'))==XML.tostring(parse_xml((folder/current).read_bytes()).find('TableDataMap'))
        print('Original SQL failures unchanged:', [i['code'] for g in report['sql_gates'] for i in g['issues'] if i['level']=='FAIL'])
        current = 'control.cpt'
        assert (await call('fr_build_cpt',output_viewlet=current,spec={'cells':[{'coord':'A1','text':'对照'}]}))['ok']
        await write('fr_set_cell_style', coord='A1', style={'italic':True})
        assert (await call('fr_validate_template',viewlet=current))['passed']
        assert EXPECTED <= called and (folder/'母版.cpt').read_bytes()==source==original.read_bytes()
        print('OK', len(EXPECTED), 'cell tools,', len(outputs), 'verified save-as operations, native clickable sort XML matched')
        print(' '.join(sorted(EXPECTED & called)))
        await check_guide(folder, call)
        await check_rebind(folder, call, client)


if __name__=='__main__':
    with TemporaryDirectory() as tmp:
        asyncio.run(exercise(Path(tmp)))
