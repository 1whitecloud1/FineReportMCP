"""Real offline MCP initialize, list and calls for all structural tools; temporary paths only."""
import asyncio
import json
import re
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT=Path(__file__).resolve().parents[1]
EXPECTED={
    'fr_inspect_param_panel',
    'fr_add_param_widget',
    'fr_edit_param_widget',
    'fr_delete_param_widget',
    'fr_rename_param',
    'fr_set_param_dictionary',
    'fr_manage_param_events',
    'fr_set_param_linkage',
    'fr_set_param_layout',
    'fr_manage_sheets',
    'fr_insert_rows',
    'fr_insert_columns',
    'fr_delete_rows',
    'fr_delete_columns',
    'fr_copy_range',
    'fr_move_range',
    'fr_clear_range',
    'fr_find_replace',
    'fr_set_subreport',
    'fr_manage_report_blocks',
    'fr_set_report_columns',
    'fr_create_blank_fvs',
    'fr_manage_fvs_pages',
    'fr_add_fvs_widget',
    'fr_delete_fvs_widget',
    'fr_copy_fvs_widget',
    'fr_manage_fvs_groups',
    'fr_set_fvs_layout',
    'fr_set_fvs_style',
    'fr_manage_fvs_resources',
}


async def exercise(folder):
    def put(path,data):
        with (folder/path).open('xb') as f:
            f.write(data.encode())
    put('base.cpt','''<WorkBook><TableDataMap>
        <TableData name="province"><ColumnNames>id,,.,,label</ColumnNames></TableData>
        <TableData name="city"><Parameters><Parameter><Attributes name="province"/><O>JS</O></Parameter></Parameters>
        <Query><![CDATA[SELECT id,label FROM cities WHERE province_id = '${province}' AND id IS NOT NULL]]></Query></TableData>
        <TableData name="district"><Parameters><Parameter><Attributes name="city"/><O>NJ</O></Parameter></Parameters>
        <Query><![CDATA[SELECT id,label FROM districts WHERE city_id = '${city}' AND id IS NOT NULL]]></Query></TableData>
        </TableDataMap><Report name="Data"><CellElementList><C c="0" r="0"><O>East</O></C>
        <C c="1" r="0"><O>West</O></C></CellElementList></Report></WorkBook>''')
    put('poly.cpt','''<WorkBook><Report name="Poly" class="com.fr.report.poly.PolyWorkSheet">
        <Block class="com.fr.report.poly.PolyECBlock"><CellElementList/><PECBAttr blockName="b"/></Block>
        </Report></WorkBook>''')
    put('sub.cpt','<WorkBook><Report name="One"><CellElementList/></Report><ReportParameterAttr><Parameter><Attributes name="id"/></Parameter></ReportParameterAttr></WorkBook>')
    put('master.cpt','''<WorkBook><Report name="One"><CellElementList>
        <C c="0" r="0"><O>East</O></C><C c="1" r="0"><O t="SubReport"><SubReportAttr/>
        <packee class="com.fr.main.impl.LinkWorkBookTemplate"><Path>sub.cpt</Path></packee>
        <KVS/></O></C></CellElementList></Report></WorkBook>''')
    server=StdioServerParameters(command=sys.executable,args=['-B','-X','utf8',str(ROOT/'run_mcp.py')],
        cwd=str(folder),env={'FR_HOME':str(folder),'FR_REPORTLETS_DIR':str(folder),
        'FR_MCP_ENV_FILE':str(folder/'offline.env'),'FR_BASE_URL':'offline://not-authorized'})
    seen=set()
    async with stdio_client(server) as (reader,writer), ClientSession(reader,writer) as client:
        init=await client.initialize()
        tools={t.name for t in (await client.list_tools()).tools}
        assert init.serverInfo.version=='1.1.0' and len(tools)==179 and EXPECTED<=tools
        assert len((await client.list_resources()).resources)==5

        async def call(tool, **kwargs):
            reply=await client.call_tool(tool,arguments=kwargs)
            assert not reply.isError, (tool,reply.content)
            seen.add(tool)
            return reply.structuredContent

        assert len(EXPECTED)==30
        outputs=[]
        async def save(tool,src,**kwargs):
            before=(folder/src).read_bytes()
            out=f'struct{len(outputs):02d}'+Path(src).suffix
            assert not (folder/out).exists()
            r=await call(tool,viewlet=src,output_viewlet=out,**kwargs)
            assert r['ok'] and r['output_viewlet']==out,(tool,r)
            assert r['validation']['passed'] and r['validation']['preview']=='not_verified'
            assert (folder/out).is_file() and before==(folder/src).read_bytes()
            outputs.append(out)
            return out

        typed=await save('fr_upsert_param','base.cpt',param_name='states',widget_type='combo_checkbox',
                         default_value=['江苏','上海'],layers=['widget'])
        assert (await call('fr_inspect_param_panel',viewlet=typed,name='states'))['widgets'][0]['default']==['江苏','上海']
        src='base.cpt'
        levels=[dict(name=n,dataset=n,key='id',value='label',default=x)
                for n,x in [('province','JS'),('city','NJ'),('district','XL')]]
        origin=await call('fr_inspect_param_panel',viewlet=src)
        src=await save('fr_set_param_linkage',src,levels=levels,expected_source_sha256=origin['source_sha256'])
        # One CPT through the 0.10–0.13 feature chain. No submit or SQL execution.
        combined=await save('fr_manage_sheets',src,action='copy',sheet='Data',name='Detail')
        combined=await save('fr_create_chart',combined,sheet='Data',coord='A3',chart_type='column',
                            data=dict(source='cells',category='A1',values=['B1']))
        catalog=[dict(connection='Demo',table='orders',columns=['id','area'],primary_key=['id']),
                 dict(connection='Demo',table='lines',columns=['id','item'],primary_key=['id','item'])]
        head=dict(name='save',connection='Demo',table='orders',mode='insert',keys=['id'],
                  fields=[dict(column='id',cell='B1'),dict(column='area',cell='A1')])
        tail=dict(name='save',connection='Demo',table='lines',mode='insert',keys=['id','item'],
                  fields=[dict(column='id',master_cell={'sheet':'Data','cell':'B1'}),dict(column='item',cell='B1')])
        relations=[dict(master=dict(sheet='Data',submitter='save',column='id'),
                        detail=dict(sheet='Detail',submitter='save',column='id'))]
        combined=await save('fr_set_writeback',combined,catalog=catalog,relations=relations,
                            sheets=[dict(sheet='Data',submitters=[head]),dict(sheet='Detail',submitters=[tail])])
        combined=await save('fr_insert_columns',combined,sheet='Data',start=2)
        combined=await save('fr_insert_rows',combined,sheet='Data',start=1)
        chart=(await call('fr_inspect_chart',viewlet=combined,sheet='Data',coord='A4'))['charts'][0]
        assert chart['sources'][0]['category']=='A2' and chart['sources'][0]['values']==['C2'],chart['sources']
        cfg=await call('fr_validate_writeback',viewlet=combined,catalog=catalog,relations=relations)
        assert cfg['passed'] and not cfg['submit_executed'],cfg
        data=(await call('fr_inspect_writeback',viewlet=combined))['sheets']
        assert data[0]['submitters'][0]['fields'][0]['cell']=='C2',data[0]['submitters'][0]['fields']
        tail_fields=data[1]['submitters'][0]['fields']
        assert tail_fields[0]['master_cell']=={'sheet':'Data','cell':'C2'} and tail_fields[1]['cell']=='B1',tail_fields
        controls=(await call('fr_inspect_param_panel',viewlet=combined))['widgets']
        assert [w['default'] for w in controls if w['type']=='combo']==['JS','NJ','XL']
        assert (await call('fr_validate_template',viewlet=combined))['passed']
        print('PASS combined multi-sheet cascade, chart and master/detail bindings after column + row insert')
        denied=await call('fr_delete_param_widget',viewlet=src,name='province',output_viewlet='bad.cpt')
        assert denied['status']=='blocked' and denied['references'] and not (folder/'bad.cpt').exists()
        src=await save('fr_rename_param',src,name='province',new_name='region')
        src=await save('fr_add_param_widget',src,name='temp',widget_type='combo')
        src=await save('fr_set_param_dictionary',src,name='temp',dictionary=dict(items=[dict(key='A',value='a')]))
        src=await save('fr_edit_param_widget',src,name='temp',changes={'default':'A'})
        src=await save('fr_set_param_layout',src,layout={'width':1100,'widgets':[dict(name='temp',visible=False)]})
        src=await save('fr_manage_param_events',src,name='temp',event='stopedit',action='add',js='var x = this.getValue();')
        src=await save('fr_manage_param_events',src,name='temp',event='stopedit',action='delete')
        src=await save('fr_delete_param_widget',src,name='temp')
        src=await save('fr_upsert_param',src,param_name='extra',layers=['template'])
        assert (await call('fr_validate_template',viewlet=src))['passed']
        src='base.cpt'
        for action in ('insert_rows','delete_rows','insert_columns','delete_columns'):
            src=await save('fr_'+action,src,start=1,count=1)
        src=await save('fr_manage_sheets',src,action='add',name='Another')
        src=await save('fr_copy_range',src,region='A1:B1',destination='A3',parts=['value'])
        src=await save('fr_move_range',src,region='A3:B3',destination='A4')
        src=await save('fr_find_replace',src,find='East',replace='South')
        src=await save('fr_clear_range',src,region='A4:B4')
        src=await save('fr_set_report_columns',src,columns=dict(direction=0,start=1,end=2,max=3))
        await save('fr_set_subreport','master.cpt',coord='B1',parameters={'id':{'cell':'A1'}})
        await save('fr_manage_report_blocks','poly.cpt',sheet='Poly',action='rename',block='b',name='b2')
        assert (await call('fr_validate_template',viewlet=src))['passed']
        blank=await call('fr_create_blank_fvs',output_viewlet='board.fvs')
        assert blank['ok'],blank
        src=await save('fr_add_fvs_widget','board.fvs',name='first',widget_type='title',content={'text':'ABC'})
        src=await save('fr_copy_fvs_widget',src,widget='first',name='second',layout={'x':386})
        src=await save('fr_manage_fvs_groups',src,action='group',group='group1',widgets=['first','second'])
        src=await save('fr_manage_fvs_pages',src,action='copy',name='copy')
        src=await save('fr_set_fvs_layout',src,widget='first',page='copy',layout={'x':77})
        src=await save('fr_set_fvs_style',src,widget='first',page='copy',style={'text':'DEF','color':'#FFBB00'})
        result=await call('fr_inspect_fvs',viewlet=src,page='copy',widget='first')
        assert result['widgets'][0]['text']=='DEF' and result['widgets'][0]['x']==77
        assert (await call('fr_inspect_fvs',viewlet=src,page='首页',widget='first'))['widgets'][0]['text']=='ABC'
        assert (await call('fr_manage_fvs_resources',viewlet=src))['index']['widgets']==6
        # Check both writer paths, not just the read-only inventory response.
        from base64 import b64encode
        from io import BytesIO
        from PIL import Image
        image = BytesIO()
        Image.new("RGBA", (3, 3), (0, 128, 192, 150)).save(image, "PNG")
        asset = await call("fr_manage_fvs_resources", viewlet=src, output_viewlet="image.fvs",
                           action="add_image", image_base64=b64encode(image.getvalue()).decode())
        assert asset["ok"] and asset["change_set"]["published"]
        ident = asset["changed"][0]["resource"]
        copied = await call("fr_manage_fvs_resources", viewlet="image.fvs", resource=ident)
        assert copied["resources"][0]["id"] == ident
        removed = await call("fr_manage_fvs_resources", viewlet="image.fvs", output_viewlet="removed.fvs",
                             action="delete", resource=ident)
        assert removed["ok"] and removed["change_set"]["published"] and removed["removed_entries"]
        assert not any(r["id"] == ident for r in
                       (await call("fr_manage_fvs_resources", viewlet="removed.fvs"))["resources"])
        deny=await call('fr_delete_fvs_widget',viewlet=src,widget='group1',output_viewlet='bad.fvs')
        assert deny['code']=='F002' and not (folder/'bad.fvs').exists()
        src=await save('fr_delete_fvs_widget',src,widget='group1',page='copy',cascade=True)
        report=await call('fr_validate_template',viewlet=src)
        assert report['passed'] and report['preview']=='not_verified'
        complex_tools = set(["fr_manage_pagination","fr_set_page_numbers","fr_manage_mobile_layout","fr_inspect_subreports","fr_locate_report_block","fr_probe_file_dataset","fr_import_file_dataset","fr_audit_frm","fr_diff_frm_to_fvs"])
        assert complex_tools <= tools
        assert (await call("fr_inspect_subreports", viewlet="master.cpt"))["edges"][0]["target"] == "sub.cpt"
        poly = await save("fr_manage_report_blocks", "poly.cpt", sheet="Poly", action="copy", block="b",
                          name="clone", bounds=dict(x=20, y=0, width=15, height=10))
        assert (await call("fr_locate_report_block", viewlet=poly, sheet="Poly", x=21, y=4))["matches"]
        copy = await save("fr_manage_pagination", "base.cpt", ranges={"header_rows":[1,2]})
        copy = await save("fr_set_page_numbers", copy, mode="current_total")
        copy = await save("fr_manage_mobile_layout", copy, settings=dict(canvas=True, zoom=False))
        assert (await call("fr_set_page_numbers", viewlet=copy))["mode"] == "current_total"
        put("data.csv", "code,quantity\n001,3\n002,9\n")
        probed = await call("fr_probe_file_dataset", file_path="data.csv")
        assert probed["ok"] and probed["row_count"] == 2
        copy = await save("fr_import_file_dataset", copy, dataset_name="snapshot", file_path="data.csv",
                          expected_file_sha256=probed["file_sha256"])
        assert (await call("fr_manage_mobile_layout", viewlet=copy))["settings"]["canvas"]
        with (folder/"legacy.frm").open("xb") as handle:
            handle.write((ROOT/"tests/fixtures/sample.frm").read_bytes())
        audit = await call("fr_audit_frm", viewlet="legacy.frm")
        assert audit["ok"] and audit["js"]["checked"] >= 1
        comparison = await call("fr_diff_frm_to_fvs", frm_viewlet="legacy.frm", fvs_viewlet=src)
        assert comparison["preview"] == "not_verified" and len(comparison["differences"]) == 4
        assert complex_tools <= seen, complex_tools-seen
        print("PASS 9/9 complex tools, fixture FRM/FVS only")
        assert EXPECTED<=seen,EXPECTED-seen
        # Replay the checked-in cookbook against the same isolated entry point.
        examples=0
        for guide in ('STRUCTURE_GUIDE.md','FVS_GUIDE.md'):
            rendered=(ROOT/guide).read_text(encoding='utf8')
            batches=re.findall(r'```json\s+(.*?)\s*```',rendered,re.S)
            assert len(batches)==1,guide
            for row in json.loads(batches[0]):
                name=row['tool']
                args=row['arguments']
                assert name in EXPECTED|{'fr_validate_template','fr_create_dataset'}
                if name=='fr_create_dataset':
                    assert args['kind']=='embedded'
                out=args.get('output_viewlet')
                if out:
                    assert re.fullmatch(r'guide_\w+\.(cpt|fvs)',out) and not (folder/out).exists()
                if 'viewlet' in args:
                    assert args['viewlet']=='base.cpt' or re.fullmatch(r'guide_\w+\.(cpt|fvs)',args['viewlet'])
                result=await call(name,**args)
                assert result.get('ok',result.get('passed')), (name,result)
                if out:
                    assert result['output_viewlet']==out and (folder/out).exists()
                if name=='fr_find_replace':
                    assert {x['coord'] for x in result['matches']}=={'A1','A2'}
                if name=='fr_manage_fvs_resources':
                    assert len(set(result['configs'].values()))==4 and len(result['charts'])==2
                examples+=1
        assert examples==18
        for page,title in [('总览','销售总览'),('分区','分区销售')]:
            detail=await call('fr_inspect_fvs',viewlet='guide_final.fvs',page=page,widget='标题')
            assert detail['widgets'][0]['text']==title
        print('PASS 18/18 guide calls, independent pages and private configs')
        print('PASS',init.serverInfo.version,len(tools),'tools, 5 resources, 30/30 structure calls,',
              len(outputs),'verified copies; preview=not_verified')


if __name__=='__main__':
    with TemporaryDirectory(prefix='fr-structure-stdio-') as tmp:
        asyncio.run(exercise(Path(tmp)))
