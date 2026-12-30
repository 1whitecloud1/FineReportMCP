"""Run patched MCP stdio with two installed demo inputs. No preview, SQL execution or output in the installation."""
import argparse
import asyncio
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
LIB=ROOT/'.venv/Lib/site-packages'
sys.path[:0]=[str(ROOT/'src'),str(LIB)]
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from finereport_mcp.config import Settings
from finereport_mcp.storage import parse_xml, dump_xml


def prepare(root, work):
    paths=[root/'FRDemo_Stscore.cpt',root/'doc/Parameter/下拉复选框参数联动.cpt']
    inputs={}
    def write(name,data):
        with (work/name).open('xb') as f:
            f.write(data)

    for path,alias in zip(paths,['scores.cpt','official.cpt']):
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError('outside reportlets')
        data=path.read_bytes()
        inputs[path]=sha256(data).hexdigest()
        write(alias,data)
    # The installed demo intentionally has two statements rejected by the production gate.
    # A second, separate fixture changes only the projection and missing WHERE clause.
    original=parse_xml((work/'official.cpt').read_bytes())
    query=original.find('TableDataMap/TableData[@name="ds1"]/Query')
    assert query.text.count('SELECT * FROM 订单')==1
    query.text=query.text.replace('SELECT * FROM 订单',
                  'SELECT 订单ID,订购日期,发货日期,运货商,货主名称,货主地址,货主城市,货主省份,货主地区 FROM 订单')
    query=original.find('TableDataMap/TableData[@name="地区选项"]/Query')
    assert query.text.strip()=='select distinct 货主地区 from 订单'
    query.text=query.text.strip()+' WHERE 货主地区 IS NOT NULL'
    write('explicit.cpt',dump_xml(original))
    dual=parse_xml(b"""<WorkBook xmlVersion="20211223"><Report name="A5">
        <ColumnWidth>13300000,13260000</ColumnWidth><CellElementList><C c="0" r="0"><O>Test</O></C></CellElementList>
        <ReportAttrSet><ReportSettings><PaperSetting orientation="1">
        <PaperSize width="21312000" height="30240000"/><Margin left="720000" right="720000" top="720000" bottom="720000"/>
        </PaperSetting></ReportSettings></ReportAttrSet></Report></WorkBook>""")
    other=deepcopy(dual.find('Report'))
    other.set('name','Second')
    other.find('.//PaperSetting').set('orientation','0')
    dual.append(other)
    write('dual.cpt',dump_xml(dual))
    return inputs


async def exercise(work,exe):
    env=dict(FR_HOME=str(work),FR_REPORTLETS_DIR=str(work),FR_BASE_URL='offline://not-authorized',
             FR_MCP_ENV_FILE=str(work/'missing.env'),FR_USERNAME='',FR_PASSWORD='',FR_READONLY_DSN='')
    if exe is None:
        command=sys.executable
        args=['-B','-X','utf8',str(ROOT/'run_mcp.py')]
        env['PYTHONPATH']=str(LIB)
    else:
        command=str(exe.resolve(strict=True))
        args=['--serve']
    config=StdioServerParameters(command=command,args=args,env=dict(env,FR_MCP_TOOL_PROFILE="full"),cwd=str(work))
    print('MCP stdio:',command,' '.join(args),flush=True)
    async with stdio_client(config) as streams, ClientSession(*streams) as client:
        info=await client.initialize()
        assert info.serverInfo.version=='1.8.0'
        tools=(await client.list_tools()).tools
        assert len(tools)==217
        print('Catalog OK:',len(tools),info.serverInfo.version,flush=True)

        async def call(tool,blocked=False,**kw):
            obj=await client.call_tool(tool,arguments=kw)
            assert not obj.isError, (tool,'transport error')
            data=obj.structuredContent
            assert data['ok']==(not blocked), (tool,data.get('code'),data.get('error'),data.get('status'))
            dest=kw.get('output_viewlet')
            if dest and (blocked or kw.get('dry_run')):
                assert not (work/dest).exists()
            elif dest:
                assert data['change_set']['published']
                assert data['change_set']['output_sha256']==sha256((work/dest).read_bytes()).hexdigest()
            return data

        async def widget(viewlet,key):
            return (await call('fr_inspect_param_panel',viewlet=viewlet,name=key))['widgets'][0]

        def read(name):
            return ET.parse(work/name).getroot()

        ids=dict(param_name='p_ids',layers=['widget'])
        before=await widget('scores.cpt','p_ids')
        assert before['type']=='checkbox_group' and before['default']==[]
        assert before['return_format']==dict(is_array=False,delimiter=',',start='',end='')
        r=await call('fr_upsert_param',viewlet='scores.cpt',widget_type='combo_checkbox',
                     dry_run=True,output_viewlet='dry.cpt',**ids)
        assert r['param_sync']['widget_action']=='converted'
        await call('fr_upsert_param',viewlet='scores.cpt',widget_type='combo_checkbox',
                   expected_source_sha256=r['source_sha256'],output_viewlet='converted.cpt',**ids)
        after=await widget('converted.cpt','p_ids')
        assert after['type']=='combo_checkbox' and after['widget_class']=='com.fr.form.ui.ComboCheckBox'
        for field in ('return_format','bounds','dictionary','default','mobile','label','events'):
            assert before[field]==after[field],field
        assert read('converted.cpt').find('.//InnerWidget[@class="com.fr.form.ui.ComboCheckBox"]/BGAttr') is None
        await call('fr_upsert_param',viewlet='converted.cpt',widget_type='text',
                   blocked=True,output_viewlet='denied.cpt',**ids)
        print('PASS Stscore: dry run, CheckBoxGroup -> ComboCheckBox, CSV, dictionary, no unsafe retype',flush=True)
        grade=[dict(name='p_class',dataset='Classes',key='CLASSNO',value='CLASSNO'),
               dict(name='p_ids',dataset='Students',key='SID',value='SID')]
        await call('fr_set_param_linkage',viewlet='converted.cpt',levels=grade,output_viewlet='linked.cpt')
        await call('fr_upsert_param',viewlet='linked.cpt',param_name='p_ids',
                   default_value=['1001','1002'],output_viewlet='defaults.cpt')
        await call('fr_upsert_param',viewlet='defaults.cpt',label='学号',output_viewlet='label.cpt',**ids)
        r=await widget('label.cpt','p_ids')
        assert r['type']=='combo_checkbox' and r['default']==['1001','1002']
        assert r['return_format']==before['return_format']
        root=read('label.cpt')
        assert root.findtext('.//InnerWidget[@class="com.fr.form.ui.ComboCheckBox"]/widgetValue/O')=='1001,1002'
        for tag in ('ReportParameterAttr','TableDataMap/TableData[@name="Scores"]/Parameters'):
            assert [n.findtext('O') for n in root.findall(tag+'/Parameter')
                    if n.find('Attributes').get('name')=='p_ids']==['1001,1002']
        assert [q.text for q in read('scores.cpt').findall('TableDataMap/TableData/Query')]==[
                 q.text for q in root.findall('TableDataMap/TableData/Query')]
        await call('fr_upsert_param',viewlet='label.cpt',default_value='',output_viewlet='empty.cpt',**ids)
        assert (await widget('empty.cpt','p_ids'))['default']==[]
        print('PASS class -> IDs: unchanged SQL, all three layers 1001,1002; omitted vs empty defaults',flush=True)
        levels=[dict(name=n,dataset=d+'选项',key='货主'+d,value='货主'+d)
                for n,d in zip(['area','province','city'],['地区','省份','城市'])]
        r=await call('fr_set_param_linkage',blocked=True,viewlet='official.cpt',levels=levels,
                     dry_run=True,output_viewlet='no.cpt')
        assert [x['widget_type'] for x in r['changed'][0]['levels']]==['combo_checkbox']*3
        gates={problem['code'] for item in r['validation']['sql_gates'] for problem in item['issues']
               if problem['level']=='FAIL'}
        assert gates=={'S01','S02'} and r['validation']['xml_semantics']['passed']
        print('PASS installed demo types: native three-level preflight reaches unchanged S01/S02 gate',flush=True)
        await call('fr_set_param_linkage',viewlet='explicit.cpt',levels=levels,output_viewlet='chain.cpt')
        await call('fr_set_param_linkage',viewlet='chain.cpt',levels=levels,output_viewlet='again.cpt')
        for i,level in enumerate(levels):
            ctl=await widget('again.cpt',level['name'])
            assert ctl['type']=='combo_checkbox' and ctl['return_format']['delimiter']=="','"
            assert ctl['events'].count('stopedit')==int(i<2)
        await call('fr_edit_param_widget',viewlet='again.cpt',name='city',changes={'default':['A,B','C']},
                   output_viewlet='city.cpt')
        ctl=await widget('city.cpt','city')
        assert ctl['default']==['A,B','C'] and not ctl['return_format']['is_array']
        assert any(n.text=="A,B','C" for n in read('city.cpt').findall('.//widgetValue/O'))
        print('PASS explicit-projection fixture: 3 linked ComboCheckBoxes twice, custom delimiter',flush=True)
        op=dict(op='set_page_layout',repeat_rows='1:2',sheet='A5')
        await call('fr_edit_cpt_grid',viewlet='dual.cpt',operations=[op],output_viewlet='repeat.cpt')
        await call('fr_edit_cpt_grid',viewlet='dual.cpt',operations=[dict(op,auto_fit_paper=True)],
                   output_viewlet='fit.cpt')
        before,after,fit=[read(n) for n in ('dual.cpt','repeat.cpt','fit.cpt')]
        assert ET.tostring(before.find('.//PaperSetting'))==ET.tostring(after.find('.//PaperSetting'))
        assert after.find('.//HR').attrib==dict(F='0',T='1')
        assert fit.find('.//PaperSize').get('width')=='28560000'
        for out in (after,fit):
            assert ET.tostring(before[1])==ET.tostring(out[1])
        print('PASS 2 sheets: repeat only 148 mm, explicit fit 198.33 mm; second sheet untouched',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',type=Path)
    args=parser.parse_args()
    original=Settings.load().reportlets_dir
    if not original:
        raise SystemExit('not_verified: missing installation')
    with TemporaryDirectory(prefix='fr-param-stdio-') as tmp:
        work=Path(tmp)
        hashes=prepare(original,work)
        try:
            asyncio.run(exercise(work,args.exe))
        finally:
            for path,orig in hashes.items():
                assert orig==sha256(path.read_bytes()).hexdigest()
                print('Unchanged',path.name,orig)
    print('Offline only: native rendering, live preview and database execution not_verified')


if __name__=='__main__':
    main()
