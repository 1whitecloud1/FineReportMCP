"""Synthetic CPT pairs, independent from a Designer installation or a real DSN."""
import asyncio
from contextlib import closing
from hashlib import sha256
import sqlite3

from fastmcp import Client
from lxml import etree as X
import pytest

from finereport_mcp import server, tool_guide
from finereport_mcp.production_audit import (
    fr_check_param_expressions, fr_check_dictionary_quality, fr_audit_precision, fr_reconcile_reports)
from finereport_mcp.production_pages import fr_set_production_pagination, fr_set_writeback_page
from finereport_mcp.layout_tools import fr_check_pagination
from finereport_mcp.param_scenarios import _bind, Unsupported
from finereport_mcp.pagination import estimate

A,B='a.cpt','b.cpt'
CAT='${if(len(cat)==0,"","AND d.cat = "+cat)}'
NEST='${if(len(ids)==0,"","AND d.sku IN (${ids})")}'
GOOD='${if(len(ids)==0,"","AND d.sku IN ("+ids+")")}'
OPTIONS=dict(price_column='price',quantity_column='qty',discount_column='rate',amount_column='net',keys=['id'])


@pytest.fixture
def home(tmp_path,monkeypatch):
    db=tmp_path/'in.db'
    for k,v in dict(FR_REPORTLETS_DIR=tmp_path,FR_DEMO_DB=db,FR_MCP_ENV_FILE=tmp_path/'none',
                    FR_BASE_URL='offline://test',FR_HOME=tmp_path).items():
        monkeypatch.setenv(k,str(v))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute('CREATE TABLE sales(id,cat,sku,label,price,qty,rate,net,other)')
        conn.executemany('INSERT INTO sales VALUES(?,?,?,?,?,?,?,?,?)',[
            (1,6,29,'鸭肉',13.9,35,0.15,413.52,413.53),
            (2,6,55,'鸭肉',13.9,-35,0.15,-413.52,-413.53),
            (3,7,56,'其他',10,3,0,30,30)])
        conn.commit()
    for fname,projection in [(A,'d.id,d.net,d.price,d.qty,d.rate'),(B,'d.other AS net')]:
        datasets=[dict(name='detail',database_name='FRDemo',params=['cat','ids'],
                       sql=f'SELECT d.sku,{projection} FROM sales d WHERE d.id>0 '+CAT+' '+GOOD),
                  dict(name='choices',database_name='FRDemo',params=['cat'],
                       sql='SELECT d.sku,d.label FROM sales d WHERE d.id>0 '+CAT)]
        cells=[dict(coord='A1',text='商品'),dict(coord='A2',ds_col='detail.sku',mode='list',expand='vertical'),
               dict(coord='B2',ds_col='detail.net',mode='list',left_parent='A2')]
        panel=dict(rows=[[dict(name='cat',type='text'),dict(name='ids',type='combo_checkbox',
                                                            dataset='choices',key='sku',value='label')]])
        made=server.fr_build_cpt(fname,dict(datasets=datasets,cells=cells,param_panel=panel))
        assert made['ok'],made
    return tmp_path


def mutate(home,filename,xpath,value):
    path=home/filename
    root=X.fromstring(path.read_bytes())
    root.find(xpath).text=X.CDATA(value)
    path.write_bytes(X.tostring(root,encoding='utf-8'))


def test_optional_predicates_and_nested_in():
    sql='SELECT id FROM sales d WHERE 1=1 '+CAT+' '+GOOD
    assert fr_check_param_expressions(sql=sql)['passed']
    for template in [sql,sql.replace(GOOD,NEST)]:
        q,args=_bind(template,dict(cat=[6],ids=[29,55]),{})
        assert q.endswith('AND d.cat = ? AND d.sku IN (?,?)') and args==[6,29,55]
        assert _bind(template,dict(cat=[],ids=[]),{})[1]==[]
    result=fr_check_param_expressions(sql=NEST)
    assert not result['passed'] and result['issues'][0]['code']=='PX01'
    assert fr_check_param_expressions(sql='${if(x)}')['status']=='not_verified'
    for bad in [GOOD.replace('+ids+','+wrong+'),NEST.replace('${ids}','${other}'),'${oops']:
        assert not fr_check_param_expressions(sql=bad)['passed']
        with pytest.raises(Unsupported):
            _bind('SELECT 1 '+bad,dict(ids=[],wrong=[],other=[]),{})


def test_strict_static_check(home):
    mutate(home,A,'TableDataMap/TableData/Query','SELECT sku, net FROM sales d WHERE 1=1 '+CAT+' '+NEST)
    result=server.fr_validate_template(A)
    assert not result['passed'] and result['param_expressions']['issues'][0]['parameter']=='ids'


def test_precision_and_negative_ties(home):
    r=fr_audit_precision(A,**OPTIONS)
    assert r['mismatch_count']==r['halfway_rows']==2 and not r['passed']
    assert r['delta']=='0.00' and r['absolute_delta']=='0.02'
    assert [x['expected'] for x in r['samples']]==['413.53','-413.53']
    r=fr_audit_precision(B,amount_column='net',price_column='d.price',quantity_column='d.qty',
                         discount_column='d.rate',params={'cat':6,'ids':[55]})
    assert r['passed'] and r['rows']==1 and r['expected_total']=='-413.53'


def test_reconcile_opposite_signs_and_missing(home):
    r=fr_reconcile_reports(B,A,['d.id'],reference_keys=['id'],amount_column='net')
    assert r['delta']=='0.00' and r['amount_mismatches']==2 and r['absolute_delta']=='0.02'
    assert not r['passed'] and r['source']['added_fields']==['d.id']
    mutate(home,B,'TableDataMap/TableData/Query','SELECT id,net FROM sales WHERE id>1')
    r=fr_reconcile_reports(A,B,['id'],amount_column='net')
    assert r['source_only']==1 and r['samples'][0]['reason']=='source_only'
    assert fr_reconcile_reports(B,A,['id'],amount_column='net')['reference_only']==1


def test_duplicate_keys_and_aggregate(home):
    r=fr_reconcile_reports(A,A,['d.cat'],amount_column='net')
    assert not r['passed'] and r['source']['duplicate_keys']==1
    assert fr_reconcile_reports(A,A,['d.cat'],amount_column='net',aggregate=True)['passed']
    mutate(home,B,'TableDataMap/TableData/Query','SELECT DISTINCT cat,net FROM sales d WHERE id>0')
    assert fr_reconcile_reports(A,B,['d.cat'],amount_column='net')['status']=='not_verified'


@pytest.mark.parametrize('sql',['SELECT price,qty,rate,net,id FROM sales WHERE 1=0',
    'SELECT id,price,qty,rate,NULL AS net FROM sales',
    'SELECT id,price,qty,rate,load_extension(net) AS net FROM sales',
    'SELECT id,price,qty,rate,net FROM sales; DELETE FROM sales',
    'SELECT a.id,a.price,a.qty,a.rate,a.net FROM sales a,sales b,sales c,sales d,sales e,sales f,sales g,sales h'])
def test_no_false_pass_on_unavailable_results(home,sql):
    mutate(home,A,'TableDataMap/TableData/Query',sql)
    raw=(home/'in.db').read_bytes()
    assert fr_audit_precision(A,**OPTIONS)['status']=='not_verified'
    assert (home/'in.db').read_bytes()==raw


def test_wrong_source_or_filter(home):
    mutate(home,B,'TableDataMap/TableData/Connection/DatabaseName','remote')
    assert fr_reconcile_reports(B,A,['sku'],amount_column='net')['status']=='not_verified'
    assert fr_audit_precision(A,params={'wrong':1},**OPTIONS)['status']=='not_verified'


def test_dictionary(home):
    result=fr_check_dictionary_quality(A,'ids',{'cat':6})
    assert result['dictionaries'][0]['samples']==[dict(label='鸭肉',keys=[29,55])]
    assert not result['passed']
    assert fr_check_dictionary_quality(A,'ids',{'cat':7})['passed']
    with closing(sqlite3.connect(home/'in.db')) as conn:
        conn.executemany('INSERT INTO sales(cat,sku,label,id) VALUES(7,?,?,4)',[(56,'X'),(None,'Y'),(99,' ')])
        conn.commit()
    r=fr_check_dictionary_quality(A,'ids',{'cat':7})['dictionaries'][0]
    assert r['empty_keys']==r['empty_labels']==r['duplicate_keys']==r['conflicting_keys']==1


def test_print_pages_and_fixed_rows(home):
    opts=dict(fixed_rows=5,first_page_number=3,page_order=1,horizontal_center=True,vertical_center=False,
              header_mm=10,footer_mm=7,output_viewlet='new.cpt')
    r=fr_set_production_pagination(A,**opts)
    assert r['ok'] and r['dry_run'] and not (home/'new.cpt').exists()
    assert fr_set_production_pagination(A,dry_run=False,**opts)['ok']
    saved=fr_set_production_pagination('new.cpt')['settings']
    assert all(saved[k]==v for k,v in opts.items() if k!='output_viewlet')
    pg=fr_check_pagination('new.cpt',row_counts={'2':11})
    assert pg['web_pagination']['estimated_pages']==3 and pg['estimated_pages']==1
    assert not fr_set_production_pagination(A,fixed_rows=-1)['ok']
    assert not fr_set_production_pagination(A,header_mm=500)['ok']
    assert not fr_set_production_pagination(A,fixed_rows=4,expected_source_sha256='old')['ok']


def test_forced_breaks():
    report=X.fromstring('<Report><CellElementList><C c="0" r="0"><CellPageAttr pageBeforeRow="true" pageAfterColumn="true"/></C>'
                        '<C c="1" r="1"><CellPageAttr pageAfterRow="true" pageBeforeColumn="true"/></C>'
                        '<C c="1" r="2"><CellPageAttr pageBeforeRow="true" pageAfterRow="true"/></C></CellElementList></Report>')
    r=estimate(report,report,row_counts={'2':3})
    assert r['horizontal']['pages']==2 and r['vertical']['pages']==4 and r['estimated_pages']==8
    assert r['vertical']['break_after']==['2','3']


def test_writeback_page_and_controls(home):
    opts=dict(auto_stash=True,show_widgets=True,highlight_row=True,row_color='#99CCFF',unload_check=False,
              toolbar=dict(append=True,delete=True),
              row_buttons=[dict(coord='C2',target='A2',action='append'),dict(coord='D2',target='A2',action='delete')])
    original=(home/A).read_bytes()
    dry=fr_set_writeback_page(A,**opts)
    assert dry['ok'],dry
    res=fr_set_writeback_page(A,dry_run=False,output_viewlet='new.cpt',**opts)
    assert res['ok'] and (home/A).read_bytes()==original
    saved=fr_set_writeback_page('new.cpt')['settings']
    assert not saved['submit_executed'] and all(saved[k]==v for k,v in opts.items())
    assert not fr_set_writeback_page('new.cpt',**opts)['ok']
    assert fr_set_writeback_page('new.cpt',toolbar={'delete':False})['validation']['settings']['toolbar']==dict(append=True,delete=False)
    for coord,target in [('B2','A2'),('C1','A1'),('C2','B2'),('C2','A1')]:
        assert not fr_set_writeback_page(A,row_buttons=[dict(coord=coord,target=target,action='append')])['ok']


def test_mcp_publication(home):
    async def run():
        async with Client(server.mcp) as client:
            for name,payload in [('fr_check_param_expressions',{}),('fr_check_dictionary_quality',{}),
                ('fr_audit_precision',OPTIONS),('fr_reconcile_reports',dict(reference_viewlet=B,keys=['sku'],amount_column='net')),
                ('fr_set_writeback_page',dict(show_widgets=True,output_viewlet='w.cpt',dry_run=False)),
                ('fr_set_production_pagination',dict(fixed_rows=12,output_viewlet='p.cpt',dry_run=False))]:
                assert tool_guide.fr_tool_help(name,tool_guide.EXAMPLES[name])['valid']
                response=await client.call_tool(name,dict(viewlet=A,**payload))
                r=response.structured_content
                assert r['source_sha256']==sha256((home/A).read_bytes()).hexdigest()
                if name.startswith('fr_set'):
                    assert r['ok'] and r['change_set']['published']
                else:
                    assert r['status']!='not_verified'
    asyncio.run(run())


def test_padded_rows_and_breaks(home):
    from finereport_mcp.cells import fr_set_cell_properties
    assert fr_set_cell_properties(A,'A2',{'multiple':10},output_viewlet='pad.cpt')['ok']
    assert fr_set_production_pagination('pad.cpt',fixed_rows=10,dry_run=False,output_viewlet='fixed.cpt')['ok']
    r=fr_check_pagination('fixed.cpt',row_counts={'2':23})
    assert r['vertical']['padded']=={'2':7} and r['vertical']['expanded_count']==31
    assert r['web_pagination']['estimated_pages']==4  # Unrepeated heading counts as one row.
    assert not fr_set_production_pagination(A,fixed_rows=501)['ok']
    root=X.fromstring((home/'fixed.cpt').read_bytes())
    report=root.find('Report')
    attr=report.find('ReportPageAttr')
    if attr is None:
        attr=X.SubElement(report,'ReportPageAttr')
    for old in attr.findall('HR'):
        attr.remove(old)
    X.SubElement(attr,'HR',F='0',T='0')
    assert estimate(report,report,row_counts={'2':23})['web_pagination']['estimated_pages']==3
    cell=report.find('CellElementList/C[@c="0"][@r="1"]')
    X.SubElement(cell,'CellPageAttr',pageAfterRow='true')
    pg=estimate(report,report,row_counts={'2':23})
    assert pg['web_pagination']['estimated_pages']==30
    assert any(i['code']=='PG15' for i in pg['issues'])


def test_hotkey_preflight(home):
    from finereport_mcp.writeback_tools import fr_validate_writeback
    assert fr_set_writeback_page(A,toolbar={'append':True,'delete':True},dry_run=False,output_viewlet='w.cpt')['ok']
    file=home/'w.cpt'
    root=X.fromstring(file.read_bytes())
    for widget in root.findall('ReportWebAttr/WebWriteContent//Widget'):
        X.SubElement(widget,'Hotkeys').text='Ctrl + I'
    file.write_bytes(X.tostring(root,encoding='utf-8'))
    result=fr_validate_writeback('w.cpt')
    assert result['page_checks']['conflicting_shortcuts']==1
    assert result['status']=='partial' and not result['submit_executed']


def test_safe_projection_and_param_preflight(home):
    from finereport_mcp.data_columns import _select_columns
    sql=('SELECT d.sku, CASE WHEN d.cat IS NULL THEN 0 ELSE d.cat END AS cat, '
         'ROUND(ROUND(d.price,2)*d.qty,2) AS net FROM sales d WHERE d.id>0 '+CAT+' '+GOOD)
    assert _select_columns(sql)==('sku','cat','net')
    assert _select_columns(sql.replace('d.sku,','*, ')) is None
    assert _select_columns(sql.replace('d.sku,','${field},')) is None
    assert _select_columns(sql+' UNION SELECT sku,cat,net FROM sales') is None
    assert _select_columns(sql.replace('ROUND(d.price,2)','ROUND(d.price,2')) is None
    assert server.fr_patch_dataset_sql(A,'detail',sql,params=['cat','ids'],output_viewlet='ok.cpt')['ok']
    assert server.fr_patch_dataset_sql(A,'detail',sql.replace('AS net','AS changed'),params=['cat','ids'],
                                       output_viewlet='no.cpt')['code']=='D002'
    payload=dict(viewlet=A,dataset_name='detail',new_sql=sql.replace(GOOD,NEST))
    assert not tool_guide.fr_tool_help('fr_patch_dataset_sql',payload)['valid']
