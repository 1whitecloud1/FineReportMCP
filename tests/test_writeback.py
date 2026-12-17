"""Writeback config only; no connection setup, DDL, real write or submit."""
from copy import deepcopy
from hashlib import sha256
from lxml import etree as XML
import pytest

from finereport_mcp import writeback_tools as t
from finereport_mcp.data_columns import canonical_xml
from finereport_mcp.storage import parse_xml
from finereport_mcp.gates import run_sql_gate


@pytest.fixture
def folder(tmp_path,monkeypatch):
    for name in ('FR_HOME','FR_REPORTLETS_DIR'):
        monkeypatch.setenv(name,str(tmp_path))
    monkeypatch.setenv('FR_MCP_ENV_FILE',str(tmp_path/'no.env'))
    monkeypatch.setenv('FR_BASE_URL','offline://not-authorized')
    with (tmp_path/'base.cpt').open('xb') as stream:
        stream.write(b"""<WorkBook><ReportParameterAttr><Parameter><Attributes name="city"/></Parameter></ReportParameterAttr>
          <TableDataMap><TableData name="lines"><ColumnNames>sku,,.,,price</ColumnNames></TableData></TableDataMap>
          <Report name="master"><CellElementList><C c="0" r="0"><O t="N">10</O></C>
          <C c="1" r="0"><Widget class="com.fr.form.ui.TextEditor"><WidgetName name="client"/></Widget></C>
          <C c="2" r="0"><O t="N">30</O></C></CellElementList><Vendor keep="test"/></Report>
          <Report name="detail"><CellElementList><C c="0" r="0"><O t="N">10</O></C>
          <C c="1" r="0"><O t="DSColumn"><Attributes dsName="lines" columnName="sku"/></O></C>
          <C c="2" r="0"><O t="N">15</O></C></CellElementList></Report>
          <Report name="empty"><CellElementList/></Report></WorkBook>""")
    return tmp_path


CATALOG=[
    {'connection':'Demo','table':'orders','columns':['id','buyer','amount','city'],'primary_key':['id'],'unique_keys':[['buyer']]},
    {'connection':'Demo','table':'lines','columns':['order_id','sku','price'],'primary_key':['order_id','sku']},
]
ORDER={'name':'save','connection':'Demo','table':'orders','mode':'update','keys':['id'],
       'fields':[{'column':'id','cell':'A1'},{'column':'buyer','cell':'B1','template_field':'client'},
                 {'column':'city','parameter':'city'}]}
DETAIL={'name':'save','connection':'Demo','table':'lines','mode':'insert','keys':['order_id','sku'],
        'fields':[{'column':'order_id','master_cell':{'sheet':'master','cell':'A1'}},{'column':'sku','cell':'B1','template_field':'sku'},
                  {'column':'price','cell':'C1'}]}
SHEETS=[{'sheet':'master','submitters':[ORDER]},{'sheet':'detail','submitters':[DETAIL]}]
REL=[{'master':{'sheet':'master','submitter':'save','column':'id'},
      'detail':{'sheet':'detail','submitter':'save','column':'order_id'}}]


def save(sheets=SHEETS, **opts):
    return t.fr_set_writeback('base.cpt',sheets, CATALOG,output_viewlet='new.cpt',**opts)


def test_multisheet_isolated_config_and_roundtrip(folder):
    before=(folder/'base.cpt').read_bytes()
    pre=save(relations=REL,dry_run=True)
    assert pre['ok'] and not (folder/'new.cpt').exists(),pre
    assert save(relations=REL,expected_source_sha256='x')['code']=='P002'
    saved=save(relations=REL,expected_source_sha256=pre['source_sha256'])
    assert saved['ok'] and not saved['validation']['submit_executed'],saved
    assert saved['validation']['preview']=='not_verified'
    current=t.fr_inspect_writeback('new.cpt')['sheets']
    assert len(current)==3 and not current[2]['configured']
    head=current[0]['submitters'][0]
    assert head['mode']=='update' and head['keys']==['id']
    assert head['fields'][1]['template_field']=='client' and head['fields'][2]['parameter']=='city'
    line=current[1]['submitters'][0]
    assert line['table']=='lines' and line['fields'][1]['template_field']=='sku'
    assert line['fields'][1]['dataset']=='lines'
    assert line['fields'][0]['master_cell']=={'sheet':'master','cell':'A1'}
    assert t.fr_validate_writeback('new.cpt',CATALOG,relations=REL)['passed']
    new=parse_xml((folder/'new.cpt').read_bytes())
    for node in new.findall('Report/ReportWriteAttr'):
        node.getparent().remove(node)
    assert canonical_xml(new)==canonical_xml(parse_xml(before))
    assert (folder/'base.cpt').read_bytes()==before
    assert save()['code']=='P001'


@pytest.mark.parametrize('patch',[
    {'keys':[]},{'keys':['not_here']},{'keys':['city']},{'table':'unknown'},{'mode':'magic'},
    {'table':'orders;DROP TABLE t'},{'connection':'Prod'},{'connection':'Demo\n'},
    {'fields':[]},{'fields':[{'column':'id','cell':'R5'}]},
    {'fields':[{'column':'id','cell':'A1'},{'column':'extra','cell':'B1'}]},
    {'fields':[{'column':'id','cell':'A1'},{'column':'buyer','parameter':'missing'}]},
    {'fields':[{'column':'id','cell':'A1'},{'column':'buyer','cell':'B1','template_field':'wrong'}]},
    {'fields':[{'column':'id','cell':'A1'},{'column':'id','cell':'B1'}]},
    {'sql':'DROP TABLE orders'},{'sql':'UPDATE orders SET city=${x} WHERE id=?'},
    {'execute':True},{'params':['bad']},{'xml':'<unsafe/>'},
])
def test_bad_second_sheet_leaves_no_partial_output(folder,patch):
    sheets=deepcopy(SHEETS)
    sheets.reverse()
    sheets[1]['submitters'][0].update(patch)
    bad=save(sheets)
    assert not bad['ok'] and bad['code'] in ('W001','W002') and 'output_viewlet' not in bad,bad
    assert not (folder/'new.cpt').exists()


def test_ordered_visitors_and_local_edits(folder):
    sheets=[{'sheet':'master','submitters':[ORDER,dict(ORDER,name='old',mode='insert')],'order':['old','save']}]
    assert save(sheets)['ok']
    assert [s['name'] for s in t.fr_inspect_writeback('new.cpt')['sheets'][0]['submitters']]==['old','save']
    opts={'sheet':'master','submitter':'save','catalog':CATALOG}
    r=t.fr_manage_writeback_fields('new.cpt',changes=[{'action':'add','column':'amount','cell':'C1'}],
                                   output_viewlet='a.cpt',**opts)
    assert r['ok'],r
    assert t.fr_set_writeback_keys('a.cpt',keys=['buyer'],output_viewlet='b.cpt',**opts)['ok']
    assert t.fr_set_writeback_type('b.cpt',mode='delete',output_viewlet='c.cpt',**opts)['ok']
    changed=t.fr_inspect_writeback('c.cpt')['sheets'][0]['submitters']
    assert changed[0]['mode']=='insert' and changed[0]['keys']==['id']
    assert changed[1]['mode']=='delete' and changed[1]['keys']==['buyer']
    assert changed[1]['fields'][-1]['column']=='amount'
    result=t.fr_manage_writeback_fields('c.cpt',changes=[{'action':'remove','column':'buyer'}],dry_run=True,**opts)
    assert result['code']=='W001'
    assert not t.fr_set_writeback('new.cpt',[{'sheet':'master','order':['save']}],CATALOG,dry_run=True)['ok']


def test_validation_and_submit_events(folder):
    assert save()['ok']
    rules=[{'name':'positive','cell':'C1','operator':'>','value':0,'message':'Must be positive'}]
    r=t.fr_set_report_validation('new.cpt','master',rules,CATALOG,output_viewlet='valid.cpt')
    assert r['ok'],r
    assert t.fr_inspect_writeback('valid.cpt')['sheets'][0]['validators'][0]['rules'][0]['message']=='Must be positive'
    event={'action':'add','name':'after','job':dict(ORDER,mode='insert')}
    r=t.fr_manage_submit_events('valid.cpt','master','save',event,CATALOG,output_viewlet='event.cpt')
    assert r['ok'],r
    item=t.fr_inspect_writeback('event.cpt')['sheets'][0]['submitters'][0]['events'][0]
    assert item['name']=='after' and item['job']['table']=='orders'
    remove={'action':'remove','name':'after'}
    assert t.fr_manage_submit_events('event.cpt','master','save',remove,CATALOG,output_viewlet='done.cpt')['ok']
    assert not t.fr_inspect_writeback('done.cpt')['sheets'][0]['submitters'][0]['events']
    assert not t.fr_set_report_validation('new.cpt','master',[dict(rules[0],cell='Z9')],CATALOG,dry_run=True)['ok']
    bad=dict(event,job=dict(ORDER,keys=[]))
    assert not t.fr_manage_submit_events('new.cpt','master','save',bad,CATALOG,dry_run=True)['ok']


def test_verifier_flags_and_old_style_are_read_only_until_proven(folder):
    assert save()['ok']
    r=parse_xml((folder/'new.cpt').read_bytes())
    head=r.find('Report/ReportWriteAttr/SubmitVisitor')
    head.tag='Submiter'
    head.set('name','legacy')
    head.remove(head.find('Name'))
    head.find('DMLConfig/ColumnConfig').set('isKey','false')
    XML.SubElement(head,'SQL').text='DELETE FROM t WHERE id=${unbound}'
    XML.SubElement(r,'Widget',{'class':'com.fr.report.web.button.write.Submit'}).append(
        XML.Element('Verify',failVerifySubmit='true'))
    with (folder/'invalid.cpt').open('xb') as writer:
        writer.write(XML.tostring(r))
    from finereport_mcp.server import fr_validate_template
    result=fr_validate_template('invalid.cpt')
    assert not result['passed'] and not result['writeback']['passed']
    assert result['writeback']['sheets'][0]['issues']
    assert t.fr_inspect_writeback('invalid.cpt')['sheets'][0]['submitters'][0]['name']=='legacy'


@pytest.mark.parametrize('sql', [
    'DROP TABLE orders WHERE id=?','CREATE TABLE x (id int) -- allow-full-scan',
    'DELETE FROM t -- allow-full-scan','UPDATE orders SET total=${if(len(x)>0,x,"")} WHERE id=?',
    'DELETE FROM t WHERE id=${undeclared}',"DELETE FROM t WHERE id='x' + ${x}",
    'DELETE FROM t WHERE 1=1', 'UPDATE t SET x=? WHERE id=?; DROP TABLE z',
])
def test_writeback_gate_rejects_unsafe_sql(sql):
    assert not run_sql_gate(sql,params=[],mode='writeback')['passed']


def test_dataset_rename_keeps_writeback_connection_and_table(folder):
    from finereport_mcp.dataset_io import _xml_refs
    assert save()['ok']
    root=parse_xml((folder/'new.cpt').read_bytes())
    before=[canonical_xml(node) for node in root.findall('.//ReportWriteAttr')]
    for name in ['Demo','orders','lines']:
        _xml_refs(root,'temp',name,'other',[])
    assert before==[canonical_xml(node) for node in root.findall('.//ReportWriteAttr')]
    assert root.find(".//O[@t='DSColumn']/Attributes").get('dsName')=='other'


@pytest.mark.parametrize('kind',['mapping','event','condition','validator','non_formula','duplicate','group'])
def test_unknown_or_unproven_writeback_nodes_block_without_loss(folder,kind):
    assert save()['ok']
    root=parse_xml((folder/'new.cpt').read_bytes())
    dml=root.find('.//DMLConfig')
    col=dml.find("ColumnConfig[@name='city']")
    if kind=='mapping':
        XML.SubElement(col.find('O/Attributes'),'Extra')
    if kind=='non_formula':
        col.find('O').set('class','vendor.Unknown')
    if kind=='event':
        XML.SubElement(dml,'SubmitJob',{'class':'custom.Unknown'})
    if kind=='condition':
        XML.SubElement(dml.find('Condition'),'Formula').text='=$not_declared'
    if kind=='duplicate':
        XML.SubElement(col,'ColumnRow',column='0',row='0')
    if kind=='validator':
        v=XML.SubElement(root.find('.//ReportWriteAttr'),'TopVerifier',{'class':'com.fr.report.write.ValueVerifier'})
        item=XML.SubElement(v,'VerifyItem',{'class':'com.fr.data.VerifyItem'})
        XML.SubElement(XML.SubElement(item,'O',{'t':'XMLable','class':'com.fr.base.Formula'}),'Attributes').text='=X99>0'
        XML.SubElement(item,'message').text='bad'
    if kind=='group':
        col.remove(col.find('O'))
        group=XML.SubElement(col,'ColumnRowGroup')
        XML.SubElement(group,'ColumnRow',column='0',row='0')
        XML.SubElement(group,'Vendor')
    source=XML.tostring(root)
    with (folder/'unknown.cpt').open('xb') as stream:
        stream.write(source)
    r=t.fr_set_writeback_type('unknown.cpt','master','save','insert',CATALOG,output_viewlet='bad.cpt')
    assert r['code']=='W001' and not r['ok']
    assert (folder/'unknown.cpt').read_bytes()==source and not (folder/'bad.cpt').exists()


def test_nested_event_must_reference_an_actual_master_key(folder):
    assert save()['ok']
    job=deepcopy(DETAIL)
    job['fields'][0]['master_cell']['cell']='C1'
    result=t.fr_manage_submit_events('new.cpt','detail','save',dict(action='add',name='bad',job=job),
                                     CATALOG,output_viewlet='bad.cpt')
    assert result['code']=='W001' and not (folder/'bad.cpt').exists()
