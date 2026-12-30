"""Test the live local stdio entry point in a temporary project, without preview or writes to a database."""
import asyncio
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT=Path(__file__).resolve().parents[1]
WRITE={'fr_inspect_writeback','fr_set_writeback','fr_manage_writeback_fields','fr_set_writeback_keys',
       'fr_set_writeback_type','fr_set_report_validation','fr_manage_submit_events','fr_validate_writeback'}
CHART={'fr_list_chart_types','fr_inspect_chart','fr_create_chart','fr_edit_chart',
       'fr_set_chart_data','fr_set_chart_style','fr_set_chart_axis','fr_set_chart_effect','fr_manage_chart_events'}


async def exercise(folder):
    base=folder/'base.cpt'
    with base.open('xb') as stream:
        stream.write(b'<WorkBook><TableDataMap/><Report name="data"><CellElementList>'
                     b'<C c="0" r="0"><O>East</O></C><C c="1" r="0"><O t="N">20</O></C>'
                     b'</CellElementList></Report><Report name="detail"><CellElementList>'
                     b'<C c="0" r="0"><O t="N">1</O></C><C c="1" r="0"><O>Detail</O></C>'
                     b'</CellElementList></Report></WorkBook>')
    server=StdioServerParameters(command=sys.executable,args=['-B','-X','utf8',str(ROOT/'run_mcp.py')],
        cwd=str(folder),env={'FR_MCP_TOOL_PROFILE':'full','FR_HOME':str(folder),'FR_REPORTLETS_DIR':str(folder),
        'FR_MCP_ENV_FILE':str(folder/'offline.env'),'FR_BASE_URL':'offline://not-authorized'})
    seen=set()
    async with stdio_client(server) as (reader,writer), ClientSession(reader,writer) as client:
        init=await client.initialize()
        tools={t.name for t in (await client.list_tools()).tools}
        assert init.serverInfo.version=='1.8.0' and len(tools)==217 and (CHART|WRITE)<=tools
        assert len((await client.list_resources()).resources)==5

        async def call(name, **kwargs):
            reply=await client.call_tool(name,arguments=kwargs)
            assert not reply.isError, (name,reply.content)
            seen.add(name)
            return reply.structuredContent

        current='base.cpt'
        outputs=[]

        async def save(name,**kwargs):
            nonlocal current
            before=(folder/current).read_bytes()
            dest=f'copy{len(outputs):02d}.cpt'
            assert not (folder/dest).exists()
            result=await call(name,viewlet=current,output_viewlet=dest,**kwargs)
            assert result['ok'] and result['output_viewlet']==dest,result
            assert before==(folder/current).read_bytes() and (folder/dest).is_file()
            if name in CHART|WRITE:
                assert result['source_sha256']==hashlib.sha256(before).hexdigest()
                assert result['validation']['passed'] and result['validation']['preview']=='not_verified'
            outputs.append(dest)
            current=dest
            return result

        assert len((await call('fr_list_chart_types'))['types'])==10
        await save('fr_create_dataset',dataset_name='sales',kind='embedded',spec={
            'columns':['area',{'name':'amount','type':'int'},{'name':'cost','type':'int'}],
            'rows':[['East',10,4],['West',20,6]]})
        await save('fr_create_chart',coord='A3',chart_type='column',
                   data={'dataset':'sales','category':'area','values':['amount']})
        await save('fr_set_chart_style',coord='A3',style={'title':'Sales','legend_visible':False})
        await save('fr_set_chart_data',coord='A3',data={'values':['cost']})
        await save('fr_set_chart_axis',coord='A3',axis={'axis':'y','min':0,'max':50})
        await save('fr_set_chart_effect',coord='A3',effect={'zoom':True})
        await save('fr_manage_chart_events',coord='A3',event={'action':'add','name':'link','target_cell':'B1'})
        await save('fr_edit_chart',coord='A3',changes={'style':{'title':'Cost'},'effect':{'tooltip':False}})
        chart=(await call('fr_inspect_chart',viewlet=current,coord='A3'))['charts'][0]
        assert chart['sources'][0]['values']==['cost'] and chart['style']['title']=='Cost'
        assert chart['effect']['zoom'] and not chart['effect']['tooltip'] and chart['events'][0]['target_cell']=='B1'
        bad=await call('fr_set_chart_data',viewlet=current,coord='A3',data={'series':'missing'},output_viewlet='bad.cpt')
        assert bad['code']=='C001' and not (folder/'bad.cpt').exists()
        assert (await call('fr_validate_template',viewlet=current))['passed']
        catalog=[dict(connection='Demo',table='orders',columns=['id','area','amount'],primary_key=['id'],
                      unique_keys=[['area'],['id','area']]),dict(connection='Demo',table='lines',columns=['id','item'],
                      primary_key=['id','item'])]
        head=dict(name='save',connection='Demo',table='orders',mode='insert',keys=['id'],
                  fields=[dict(column='id',cell='B1'),dict(column='area',cell='A1')])
        tail=dict(name='save',connection='Demo',table='lines',mode='insert',keys=['id','item'],
                  fields=[dict(column='id',master_cell={'sheet':'data','cell':'B1'}),dict(column='item',cell='B1')])
        sheets=[dict(sheet='data',submitters=[head]),dict(sheet='detail',submitters=[tail])]
        rel=[dict(master=dict(sheet='data',submitter='save',column='id'),
                  detail=dict(sheet='detail',submitter='save',column='id'))]
        pre=await call('fr_set_writeback',viewlet=current,sheets=sheets,catalog=catalog,relations=rel,dry_run=True)
        assert pre['ok'] and 'output_viewlet' not in pre and not pre['validation']['submit_executed'],pre
        await save('fr_set_writeback',sheets=sheets,catalog=catalog,relations=rel,expected_source_sha256=pre['source_sha256'])
        data=await call('fr_inspect_writeback',viewlet=current)
        assert len(data['sheets'])==2 and data['sheets'][1]['submitters'][0]['fields'][0]['master_cell']['cell']=='B1'
        args=dict(sheet='data',submitter='save',catalog=catalog)
        await save('fr_manage_writeback_fields',changes=[dict(action='add',column='amount',cell='B1')],**args)
        await save('fr_set_writeback_type',mode='update',**args)
        result=await save('fr_set_writeback_keys',keys=['id','area'],**args)
        assert result['changed']
        reloaded=await call('fr_inspect_writeback',viewlet=current,sheet='data')
        assert reloaded['sheets'][0]['submitters'][0]['keys']==['id','area']
        await save('fr_set_writeback_keys',keys=['id'],**args)
        await save('fr_set_report_validation',sheet='data',catalog=catalog,
                   rules=[dict(name='positive',cell='B1',operator='>',value=0,message='Positive only')])
        await save('fr_manage_submit_events',event=dict(action='add',name='audit',job=head),**args)
        result=await call('fr_validate_writeback',viewlet=current,catalog=catalog,relations=rel)
        assert result['passed'] and not result['submit_executed'] and len(result['sheets'])==2,result
        bad=await call('fr_set_writeback_keys',viewlet=current,keys=['area'],output_viewlet='bad.cpt',**args)
        assert bad['code']=='W001' and not (folder/'bad.cpt').exists()
        report=await call('fr_validate_template',viewlet=current)
        assert report['passed'] and report['writeback']['passed'] and not report['writeback']['submit_executed']
        assert (CHART|WRITE)<=seen
        assert len(list(folder.glob('*.cpt')))==len(outputs)+1
        assert (await call('fr_inspect_chart',viewlet=current))['charts'][0]==chart
        print('PASS',init.serverInfo.version,len(tools),'tools,',len(outputs),'temporary copies, preview=not_verified')


if __name__=='__main__':
    with TemporaryDirectory(prefix='fr-config-stdio-') as tmp:
        asyncio.run(exercise(Path(tmp)))
