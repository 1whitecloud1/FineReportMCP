"""Regression cases for choice conversion, linkage and paper-size isolation."""
import json

import pytest
from lxml import etree as X

from finereport_mcp import grid_engine as grid, param_model as model, param_tools as panel
from finereport_mcp import server
from finereport_mcp.publication import ChangeSet, Blocked
from finereport_mcp.storage import parse_xml, dump_xml


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv('FR_HOME', str(tmp_path))
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(tmp_path))
    monkeypatch.setenv('FR_BASE_URL', 'offline://not-authorized')
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path/'absent.env'))
    put(tmp_path, 'seed.cpt', b"""<WorkBook xmlVersion="20211223"><TableDataMap>
    <TableData name="area"><ColumnNames>id,,.,,label</ColumnNames></TableData>
    <TableData name="province"><Query><![CDATA[SELECT id,label FROM provinces WHERE area IN ('${area}') AND id IS NOT NULL]]></Query></TableData>
    <TableData name="city"><Query><![CDATA[SELECT id,label FROM cities WHERE state IN ('${province}') AND id IS NOT NULL]]></Query></TableData>
    </TableDataMap><Report name="Data"><ColumnWidth>13300000,13260000</ColumnWidth>
    <CellElementList><C c="0" r="0"><O>Test</O></C></CellElementList>
    <ReportAttrSet><ReportSettings><PaperSetting orientation="1">
    <PaperSize width="21312000" height="30240000" custom="1"/>
    <Margin left="880000" top="880000"/></PaperSetting></ReportSettings></ReportAttrSet>
    </Report></WorkBook>""")
    return tmp_path


def put(folder, name, data):
    with (folder/name).open('xb') as f:
        f.write(data)
    return name


def good(result):
    assert result['ok'], result
    return result['output_viewlet']


def read(folder, name):
    return parse_xml((folder/name).read_bytes())


def widget(name, key='p_ids'):
    return panel.fr_inspect_param_panel(name, key)['widgets'][0]


def seed(kind='checkbox_group', **opts):
    return good(panel.fr_add_param_widget('seed.cpt','p_ids',kind,options=opts))


def levels():
    return [dict(name=n,dataset=n,key='id',value='label',widget_type='combo_checkbox',
                 return_format={'is_array':False,'delimiter':"','"},default=['A','B'])
            for n in ('area','province','city')]


def test_two_sheets_a5_repeat_independent_readback(work):
    from copy import deepcopy
    from xml.etree import ElementTree as ET
    doc=read(work,'seed.cpt')
    first=doc.find('Report')
    second=deepcopy(first)
    second.set('name','Other')
    second.find('.//PaperSetting').set('orientation','0')
    second.find('.//Margin').set('left','123456')
    doc.append(second)
    src=put(work,'dual.cpt',dump_xml(doc))
    op=dict(op='set_page_layout',sheet='Data',repeat_rows='1:2')
    with ChangeSet('fr_edit_cpt_grid',dict(viewlet=src,operations=[op],output_viewlet='t.cpt')) as change:
        out=good(server.fr_edit_cpt_grid(src,[op],'t.cpt'))
        assert change.published
    # A distinct XML implementation, not the report editor's projection or fingerprint.
    orig=ET.parse(work/src).getroot()
    updated=ET.parse(work/out).getroot()
    for sheet in ('Data','Other'):
        key='Report[@name="'+sheet+'"]'
        before=orig.find(key)
        after=updated.find(key)
        assert ET.tostring(before.find('.//PaperSetting'))==ET.tostring(after.find('.//PaperSetting'))
        assert after.find('.//PaperSize').get('width')=='21312000'
        if sheet=='Other':
            assert ET.tostring(before)==ET.tostring(after)
        else:
            assert dict(after.find('.//HR').attrib)=={'F':'0','T':'1'}
    fit=good(server.fr_edit_cpt_grid(src,[dict(op,auto_fit_paper=True)]))
    fitted=ET.parse(work/fit).getroot()
    assert fitted.find('Report[@name="Data"]//PaperSize').get('width')=='28560000'
    assert ET.tostring(fitted.find('Report[@name="Other"]'))==ET.tostring(orig.find('Report[@name="Other"]'))


def test_fr11_indented_cdata_empty_not_an_extra_id(work):
    doc=read(work,seed('combo_checkbox',return_format={'is_array':False,'delimiter':"','"}))
    w=model.find(model.layout(doc),'p_ids')
    w.find('widgetValue/O').text='\n'
    assert model.describe(w)['default']==[]
    w.find('widgetValue/O').text="\nA','B"
    assert model.describe(w)['default']==['A','B']


def test_convert_only_changes_type_and_group_layout(work):
    start=seed(columns=14,default=['001','002'],return_format={'is_array':False},
               dictionary=dict(dataset='area',key='id',value='label'),
               bounds=dict(x=105,y=31,width=203,height=35),label='ID',allow_blank=False)
    original=(work/start).read_bytes()
    args=dict(viewlet=start,param_name='p_ids',widget_type='combo_checkbox',layers=['widget'])
    result=server.fr_upsert_param(**args,output_viewlet='dry.cpt',dry_run=True)
    assert result['ok'] and not (work/'dry.cpt').exists()
    assert result['param_sync']['widget_action']=='converted'
    after=good(server.fr_upsert_param(**args))
    a,b=widget(start),widget(after)
    assert a['type']=='checkbox_group' and b['type']=='combo_checkbox'
    assert b['widget_class']=='com.fr.form.ui.ComboCheckBox'
    assert b['default']==['001','002']
    for field in ['label','default','bounds','dictionary','return_format','mobile','allow_blank']:
        assert b[field]==a[field]
    w=model.find(model.layout(read(work,after)),'p_ids')
    assert w.find('BGAttr') is None
    assert w.findtext('widgetValue/O')=='001,002' and w.find('RAAttr').get('isArray')=='false'
    assert (work/start).read_bytes()==original
    back=good(server.fr_upsert_param(after,'p_ids',widget_type='checkbox_group',layers=['widget']))
    assert widget(back)['type']=='checkbox_group' and widget(back)['default']==b['default']


def test_convert_refuses_silent_noop_and_unsupported(work,monkeypatch):
    start=seed()
    for t in ['text','radio','combo']:
        assert not server.fr_upsert_param(start,'p_ids',widget_type=t,output_viewlet='bad.cpt')['ok']
    monkeypatch.setattr(model,'_convert_choice',lambda w,t: None)
    result=server.fr_upsert_param(start,'p_ids',widget_type='combo_checkbox',output_viewlet='bad.cpt')
    assert not result['ok'] and not (work/'bad.cpt').exists()


def test_unknown_extras_refuse_conversion_but_not_ordinary_update(work):
    doc=read(work,seed())
    w=model.find(model.layout(doc),'p_ids')
    X.SubElement(w,'BGAttr',vendor='extra')
    src=put(work,'vendor.cpt',dump_xml(doc))
    assert not server.fr_upsert_param(src,'p_ids',widget_type='combo_checkbox')['ok']
    out=good(server.fr_upsert_param(src,'p_ids',['A'],layers=['widget']))
    assert widget(out)['type']=='checkbox_group'
    assert read(work,out).find('.//BGAttr').get('vendor')=='extra'


@pytest.mark.parametrize('kind',['checkbox_group','combo_checkbox'])
@pytest.mark.parametrize('fmt,items,raw',[
    ({'is_array':True},['A','B'],'A,B'),
    ({'is_array':False},['001','002'],'001,002'),
    ({'is_array':False,'delimiter':"','"},['A,B','C'],"A,B','C"),
    ({'is_array':False,'delimiter':'||','start':'(','end':')'},['A','B,C'],'(A||B,C)'),
    ({'is_array':False,'delimiter':';','start':'[ ','end':' ]'},['A','B'],'[ A;B ]'),
])
def test_default_updates_roundtrip_on_all_layers(work,kind,fmt,items,raw):
    start=seed(kind,return_format=fmt)
    old=widget(start)['return_format']
    changed=good(panel.fr_edit_param_widget(start,'p_ids',{'default':items}))
    assert widget(changed)['return_format']==old and widget(changed)['default']==items
    assert read(work,changed).findtext('.//InnerWidget/widgetValue/O')==raw.replace(']',']A')
    out=good(server.fr_upsert_param(start,'p_ids',items,dataset_name='city'))
    doc=read(work,out)
    for holder in ('TableDataMap/TableData[@name="city"]/Parameters/Parameter',
                   'ReportParameterAttr/Parameter','ReportParameterAttr/ParameterUI/Layout/Widget/InnerWidget/widgetValue'):
        assert doc.findtext(holder+'/O')==raw.replace(']',']A')
    assert widget(out)['type']==kind and widget(out)['return_format']==old
    cleared=good(server.fr_upsert_param(out,'p_ids','',dataset_name='city'))
    assert widget(cleared)['default']==[] and widget(cleared)['return_format']==old


@pytest.mark.parametrize('invalid',[['one|two'],['A','A'],['=BAD'],[''],[1],False,'A|B'])
def test_ambiguous_string_defaults_blocked(work,invalid):
    src=seed(return_format={'is_array':False,'delimiter':'|','start':'(','end':')'})
    result=panel.fr_edit_param_widget(src,'p_ids',{'default':invalid},output_viewlet='bad.cpt')
    assert not result['ok'] and not (work/'bad.cpt').exists()


def test_preserve_format_on_omission_and_refuse_implicit_retype(work):
    doc=read(work,seed())
    w=model.find(model.layout(doc),'p_ids')
    w.remove(w.find('RAAttr'))
    start=put(work,'implicit.cpt',dump_xml(doc))
    changed=good(server.fr_upsert_param(start,'p_ids',['A','B'],layers=['widget']))
    assert widget(changed)['return_format']['is_array']
    assert model.find(model.layout(read(work,changed)),'p_ids').find('RAAttr') is None
    assert not panel.fr_edit_param_widget(start,'p_ids',{'return_format':{'is_array':False}})['ok']


def test_relink_three_levels_idempotent_and_preserves_defaults(work):
    chain=levels()
    initial=good(panel.fr_set_param_linkage('seed.cpt',chain))
    again=good(panel.fr_set_param_linkage(initial,[{k:v for k,v in x.items() if k in
               ('name','dataset','key','value')} for x in chain]))
    doc=read(work,again)
    for i,x in enumerate(chain):
        ctl=widget(again,x['name'])
        assert ctl['type']=='combo_checkbox' and ctl['default']==['A','B']
        assert ctl['events']==(['stopedit'] if i<2 else [])
        assert ctl['return_format']['delimiter']=="','"
        w=model.find(model.layout(doc),x['name'])
        assert w.findtext('widgetValue/O')=="A','B"
        assert all(n.getparent().findtext('O')=="A','B" for n in model.declared(doc,x['name']))
    assert model.find(model.layout(doc),'area').findtext('Listener/JavaScript/Content').count('setValue("")')==2


def test_mixed_linkage_preserves_control_types(work):
    a,b,c=levels()
    a=dict(name='area',dataset='area',key='id',value='label')
    b['widget_type']='checkbox_group'
    output=good(panel.fr_set_param_linkage('seed.cpt',[a,b,c]))
    assert [widget(output,n)['type'] for n in ('area','province','city')]==['combo','checkbox_group','combo_checkbox']
    b['widget_type']='combo_checkbox'
    assert not panel.fr_set_param_linkage(output,[a,b,c],output_viewlet='bad.cpt')['ok']
    assert not (work/'bad.cpt').exists()


def test_linkage_does_not_override_user_events_or_missing_parent(work):
    source=good(panel.fr_set_param_linkage('seed.cpt',levels()))
    doc=read(work,source)
    model.find(model.layout(doc),'area').find('Listener/JavaScript/Content').text='// custom'
    modified=put(work,'custom.cpt',dump_xml(doc))
    assert not panel.fr_set_param_linkage(modified,levels(),output_viewlet='bad.cpt')['ok']
    assert not panel.fr_set_param_linkage('seed.cpt',levels()[::2],output_viewlet='bad.cpt')['ok']
    assert not (work/'bad.cpt').exists()


@pytest.mark.parametrize('op',[
    dict(op='set_page_layout',repeat_rows='1:2'),
    dict(op='set_page_layout',repeat_cols='A:B'),
    dict(op='set_page_layout',freeze='C3'),
    dict(op='insert_column',at_col='B',width=13),
])
def test_grid_does_not_rescale_paper(work,op):
    original=read(work,'seed.cpt').find('.//PaperSetting')
    output=good(server.fr_edit_cpt_grid('seed.cpt',[op]))
    doc=read(work,output)
    paper=doc.find('.//PaperSetting')
    assert X.tostring(paper,with_tail=False)==X.tostring(original,with_tail=False)
    if 'repeat_rows' in op:
        assert dict(doc.find('.//HR').attrib)==dict(F='0',T='1')


def test_real_save_rejects_paper_changed_by_faulty_layout(work,monkeypatch):
    original=grid._layout
    def wrong(report,op,grid=None):
        original(report,op,grid)
        report.find('.//PaperSize').set('width','28560000')
    monkeypatch.setattr(grid,'_layout',wrong)
    result=server.fr_edit_cpt_grid('seed.cpt',[dict(op='set_page_layout',repeat_rows='1:2')],'bad.cpt')
    assert not result['ok'] and result['code']=='V001' and result['changed_outside_request']
    assert not (work/'bad.cpt').exists()


def test_final_serialized_guard_is_independent(work):
    op=dict(op='set_page_layout',repeat_rows='1:2')
    doc=read(work,'seed.cpt')
    doc.find('.//PaperSize').set('height','99999999')
    args=dict(viewlet='seed.cpt',output_viewlet='bad.cpt',operations=[op])
    with ChangeSet('fr_edit_cpt_grid',args) as change, pytest.raises(Blocked) as caught:
        change.inspect(work/'bad.cpt',dump_xml(doc))
    assert caught.value.code=='D002' and not (work/'bad.cpt').exists()


@pytest.mark.parametrize('as_json',[False,True])
def test_explicit_autofit_only(work,as_json):
    ops=[dict(op='set_page_layout',repeat_rows='1:2',auto_fit_paper=True)]
    args=dict(viewlet='seed.cpt',output_viewlet='new.cpt',operations=json.dumps(ops) if as_json else ops)
    with ChangeSet('fr_edit_cpt_grid',args) as change:
        output=good(server.fr_edit_cpt_grid(**args))
        assert change.published
    size=read(work,output).find('.//PaperSize')
    assert size.get('width')=='28560000' and size.get('height')=='30240000'
    with pytest.raises(ValueError):
        server.fr_edit_cpt_grid('seed.cpt',[dict(ops[0],auto_fit_paper='false')],'bad.cpt')
    assert not (work/'bad.cpt').exists()
