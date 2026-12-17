"""Public API contracts, all data and writes confined to an isolated reportlets root."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from finereport_mcp.storage import parse_xml


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv('FR_HOME', str(tmp_path))
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(tmp_path))
    monkeypatch.setenv('FR_BASE_URL', 'offline://not-authorized')
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path/'no.env'))
    return tmp_path


def put(folder, content, name='src.cpt'):
    with (folder/name).open('xb') as out:
        out.write(content if isinstance(content,bytes) else content.encode())
    return name


def good(result):
    assert result['ok'], result
    assert result['validation']['passed']
    assert result['validation']['preview']=='not_verified'
    return result['output_viewlet']


def block(result, work, code=None):
    assert not result['ok'] and result['status']=='blocked', result
    assert 'output_viewlet' not in result and not (work/'unsafe.cpt').exists() and not (work/'unsafe.fvs').exists()
    if code:
        assert result['code']==code, result


def basic(work):
    return put(work,'''<WorkBook><TableDataMap>
    <TableData name="province"><ColumnNames>id,,.,,label</ColumnNames></TableData>
    <TableData name="city"><Parameters><Parameter>
    <Attributes name="province"/><O>old</O></Parameter></Parameters>
    <Query><![CDATA[SELECT id,label FROM cities WHERE province_id = '${province}' AND id IS NOT NULL]]></Query></TableData>
    <TableData name="district"><Parameters><Parameter>
    <Attributes name="city"/><O>old</O></Parameter></Parameters>
    <Query><![CDATA[SELECT id,label FROM districts WHERE city_id = '${city}' AND id IS NOT NULL]]></Query></TableData>
    </TableDataMap><Report name="Data"><CellElementList><C c="0" r="0">
    <O t="Formula" class="Formula"><Attributes>=$province</Attributes></O>
    <HyperLink url="go?filter=$province"/><Chart><Formula>=$province</Formula></Chart>
    </C></CellElementList></Report><Unknown test="preserve"/></WorkBook>''')


def test_cascade_rename_and_delete(work):
    from finereport_mcp import param_tools as t
    inp=basic(work)
    initial=(work/inp).read_bytes()
    levels=[dict(name=n,dataset=n,key='id',value='label',default=v)
            for n,v in [('province','JS'),('city','NJ'),('district','XL')]]
    linked=good(t.fr_set_param_linkage(inp,levels))
    assert (work/inp).read_bytes()==initial
    panel=t.fr_inspect_param_panel(linked)
    assert [w['name'] for w in panel['widgets'] if w['type']=='combo']==['province','city','district']
    assert [w['default'] for w in panel['widgets'] if w['type']=='combo']==['JS','NJ','XL']
    assert parse_xml((work/linked).read_bytes()).findtext('TableDataMap/TableData[@name="city"]/Parameters/Parameter/O')=='JS'
    denied=t.fr_delete_param_widget(linked,'province',output_viewlet='unsafe.cpt')
    block(denied,work)
    assert {'sql','formula','chart','link'}<={r['kind'] for r in denied['references']}
    block(t.fr_rename_param(linked,'province','city',output_viewlet='unsafe.cpt'),work)
    renamed=good(t.fr_rename_param(linked,'province','region',expected_source_sha256=panel['source_sha256']))
    s=(work/renamed).read_text('utf-8')
    assert '$'+'{region}' in s and '=$region' in s and 'filter=$region' in s and '$province' not in s
    assert 'Unknown test="preserve"' in s and 'TableData name="province"' in s
    block(t.fr_rename_param(renamed,'region','area',expected_source_sha256='0'*64),work,'P002')


def test_sheet_transformations(work):
    from finereport_mcp import sheet_tools as t
    src=put(work,'''<WorkBook><Report name="Data"><ColumnWidth defaultValue="12">11,22,33</ColumnWidth>
    <CellElementList><C c="0" r="0" cs="2"><O>origin</O></C><C c="2" r="0"><O>other</O></C>
    <C c="3" r="0"><O t="Formula"><Attributes>=C1+$C$1</Attributes></O><Expand left="C1"/>
    <sortHeader sortArea="C1"/><Condition formula="=C1"/><HyperLink formula="=C1"/>
    <Chart><Formula>=C1:C2</Formula></Chart></C></CellElementList></Report>
    <Report name="Detail"><CellElementList><C c="0" r="0"><O t="Formula">
    <Attributes>=Data!C1</Attributes></O></C></CellElementList></Report></WorkBook>''')
    assert len(t.fr_manage_sheets(src)['sheets'])==2
    inserted=good(t.fr_insert_columns(src,2,1,sheet='Data'))
    root=parse_xml((work/inserted).read_bytes())
    assert root.find('.//C').get('cs')=='3'
    assert root.find('.//Expand').get('left')=='D1'
    assert root.find('.//sortHeader').get('sortArea')=='D1'
    assert root.find('.//Condition').get('formula')=='=D1'
    assert root.find('.//HyperLink').get('formula')=='=D1'
    assert root.findtext('.//Chart/Formula')=='=D1:D2'
    assert root.findtext('.//O/Attributes')=='=D1+$D$1'
    assert root.findall('.//O/Attributes')[1].text=='=Data!D1'
    block(t.fr_delete_columns(inserted,4,1,sheet='Data',output_viewlet='unsafe.cpt'),work)
    copy=good(t.fr_manage_sheets(inserted,'copy',sheet='Data',name='Clone'))
    renamed=good(t.fr_manage_sheets(copy,'rename',sheet='Data',name='Sales'))
    assert '=Sales!D1' in (work/renamed).read_text('utf8')
    block(t.fr_manage_sheets(renamed,'delete',sheet='Sales',output_viewlet='unsafe.cpt'),work)


def test_fvs_independent_pages(work):
    from finereport_mcp import fvs_tools as t
    from finereport_mcp.fvs import Board
    src=good(t.fr_create_blank_fvs('blank.fvs'))
    with_title=good(t.fr_add_fvs_widget(src,'title','hello',{'text':'A'}))
    with_copy=good(t.fr_manage_fvs_pages(with_title,'copy',name='Copy'))
    modified=good(t.fr_set_fvs_layout(with_copy,'hello',{'x':310,'y':51},page='Copy'))
    board=Board(work/modified)
    assert board.validate()['passed']
    a,b=[p['widgets'][0] for p in board.pages]
    assert a['id']!=b['id'] and a['states']['matrix'][4]!=310 and b['states']['matrix'][4]==310
    with ZipFile(work/modified) as z:
        assert z.testzip() is None and json.loads(z.read('store.json'))==board.store
    block(t.fr_create_blank_fvs('blank.fvs'),work,'P001')
    block(t.fr_manage_fvs_pages(src,'delete',output_viewlet='unsafe.fvs'),work)


@pytest.mark.parametrize('kind,options,value',[
    ('text',{'default':'江苏'},'江苏'),
    ('number',{'default':0},0),
    ('date',{'default':'2024-02-29','date_format':'yyyy-MM-dd'},'2024-02-29'),
    ('combo',{'default':'A','dictionary':{'items':[{'key':'A','value':'Alpha'}]}},'A'),
    ('combo_checkbox',{'default':['A','B']},['A','B']),
    ('checkbox_group',{'default':['A']},['A']),
    ('checkbox',{'default':False},False),
    ('button_group',{'columns':3},''),
    ('radio',{'dictionary':{'formula':'=range(1,8)'}},''),
    ('tree',{'dictionary':{'levels':[{'formula':'=range(1,8)'}]}},''),
    ('tree_combo',{'tree':{'leaf_only':True,'multiple':True}},''),
])
def test_param_controls(work,kind,options,value):
    from finereport_mcp import param_tools as t
    src=put(work,'<WorkBook><Report name="Demo"><CellElementList/></Report></WorkBook>')
    out=good(t.fr_add_param_widget(src,'p',kind,options))
    panel=t.fr_inspect_param_panel(out,'p')
    assert panel['widgets'][0]['default']==value
    assert panel['widgets'][0]['mobile']
    assert (work/src).exists()


@pytest.mark.parametrize('kind,options',[
    ('date',{'default':'2025-02-29'}),('date',{'date_format':'YY'}),('number',{'default':True}),
    ('checkbox',{'default':'yes'}),('combo_checkbox',{'default':'A,B'}),
    ('combo_checkbox',{'default':['A','A']}),('tree',{'dictionary':{'levels':[]}}),
    ('text',{'default':'=SQL("test")'}),('text',{'allow_blank':'false'}),('text',{'xml':'<Bad/>'}),
    ('combo',{'dictionary':{'formula':'=SQL("select x")'}}),('combo',{'dictionary':{'dataset':'x','key':'y','value':'z'}}),
    ('text',{'bounds':{'width':-2}}),
])
def test_param_invalid(work,kind,options):
    from finereport_mcp import param_tools as t
    src=put(work,'<WorkBook><Report name="Demo"><CellElementList/></Report></WorkBook>')
    block(t.fr_add_param_widget(src,'p',kind,options,output_viewlet='unsafe.cpt'),work,'V001')


def test_param_layout_and_events(work):
    from finereport_mcp import param_tools as t
    src=put(work,'<WorkBook><Report name="Demo"><CellElementList/></Report></WorkBook>')
    one=good(t.fr_add_param_widget(src,'p','combo'))
    two=good(t.fr_set_param_dictionary(one,'p',dict(items=[{'key':'x','value':'X'}])))
    three=good(t.fr_edit_param_widget(two,'p',dict(default='x',visible=False,allow_blank=False)))
    four=good(t.fr_set_param_layout(three,dict(width=900,height=180,order=['p','formSubmit0'],
                             widgets=[dict(name='p',bounds=dict(x=33,y=7),mobile=False)])))
    panel=t.fr_inspect_param_panel(four)
    assert panel['widgets'][0]['bounds']['x']=='33'
    assert not panel['widgets'][0]['allow_blank'] and not panel['widgets'][0]['visible']
    assert panel['mobile_order']==['formSubmit0']
    five=good(t.fr_manage_param_events(four,'p','stopedit','add','var value = this.getValue();'))
    assert t.fr_inspect_param_panel(five,'p')['widgets'][0]['events']==['stopedit']
    block(t.fr_delete_param_widget(five,'p'),work)
    block(t.fr_manage_param_events(five,'p','stopedit','edit','var = ;'),work)
    six=good(t.fr_manage_param_events(five,'p','stopedit','delete'))
    seven=good(t.fr_delete_param_widget(six,'p'))
    assert not t.fr_inspect_param_panel(seven,'p')['widgets']


def test_param_layer_scopes(work):
    from finereport_mcp.server import fr_upsert_param
    from finereport_mcp import param_tools as t
    src=put(work,'<WorkBook><TableDataMap><TableData name="d"/></TableDataMap><Report name="Demo"><CellElementList/></Report></WorkBook>')
    p=good(fr_upsert_param(src,'p','A',layers=['dataset'],dataset_name='d'))
    assert [x['layer'] for x in t.fr_inspect_param_panel(p)['definitions']]==['dataset']
    x=good(fr_upsert_param(p,'p','B',layers=['template']))
    y=good(fr_upsert_param(x,'p','C',layers=['widget']))
    root=parse_xml((work/y).read_bytes())
    assert root.findtext('TableDataMap/TableData/Parameters/Parameter/O')=='A'
    assert root.findtext('ReportParameterAttr/Parameter/O')=='B'
    assert t.fr_inspect_param_panel(y,'p')['widgets'][0]['default']=='C'
    assert fr_upsert_param(y,'p','D',dry_run=True,output_viewlet='unsafe.cpt')['ok']
    assert not (work/'unsafe.cpt').exists()
    block(fr_upsert_param(y,'p','D',layers=['unknown']),work)
    block(fr_upsert_param(y,'p','D',output_viewlet=y),work,'P001')


def test_refuses_ambiguous_linkage(work):
    from finereport_mcp import param_tools as t
    src=basic(work)
    first=dict(name='province',dataset='province',key='id',value='label')
    lower=dict(name='district',dataset='district',key='id',value='label')
    block(t.fr_set_param_linkage(src,[first,lower]),work)
    block(t.fr_set_param_linkage(src,[first,first]),work)
    source='<WorkBook><Report name="Demo"><CellElementList/></Report></WorkBook>'
    clean=put(work,source,'x.cpt')
    with_widget=good(t.fr_add_param_widget(clean,'foo'))
    event=good(t.fr_manage_param_events(with_widget,'foo','stopedit','add','var n = "foo";'))
    bad=t.fr_rename_param(event,'foo','bar')
    block(bad,work)
    assert any(r['ambiguous'] for r in bad['references'])


def test_range_shift_and_anchors(work):
    from finereport_mcp import sheet_tools as t
    src=put(work,'''<WorkBook><Report name="Demo"><CellElementList>
    <C c="0" r="0"><O>North</O></C><C c="1" r="0" s="0"><O t="Formula"><Attributes>=A1+$A$1+"A1"</Attributes></O>
    <Expand left="A1"/></C><C c="2" r="0"><O t="Formula"><Attributes>=A1:B1</Attributes></O></C>
    </CellElementList></Report><StyleList><Style/></StyleList></WorkBook>''')
    copied=good(t.fr_copy_range(src,'A1:B1','A3',['value','expand']))
    root=parse_xml((work/copied).read_bytes())
    clone=root.find(".//C[@c='1'][@r='2']")
    assert clone.findtext('O/Attributes')=='=A3+$A$1+"A1"'
    assert clone.find('Expand').get('left')=='A3' and 's' not in clone.attrib
    block(t.fr_copy_range(copied,'A1','A3',['value']),work)
    block(t.fr_move_range(copied,'A1','A5'),work)
    moved=good(t.fr_move_range(copied,'A1:B1','A5'))
    root=parse_xml((work/moved).read_bytes())
    assert root.find(".//C[@c='1'][@r='4']/Expand").get('left')=='A5'
    assert root.findtext(".//C[@c='2']/O/Attributes")=='=A5:B5'
    assert root.findtext(".//C[@c='1'][@r='2']/O/Attributes")=='=A3+$A$5+"A1"'
    assert len(t.fr_find_replace(moved,'North')['matches'])==2
    replaced=good(t.fr_find_replace(moved,'North','East',region='A3'))
    assert len(t.fr_find_replace(replaced,'North')['matches'])==1
    cleared=good(t.fr_clear_range(replaced,'A3'))
    assert not t.fr_find_replace(cleared,'East')['matches']
    inserted=good(t.fr_insert_rows(cleared,1,2))
    assert '=A7:B7' in (work/inserted).read_text('utf8')
    deleted=good(t.fr_delete_rows(inserted,1,2))
    assert '=A5:B5' in (work/deleted).read_text('utf8')


@pytest.mark.parametrize('bad',['<Foreign anchor="A2"/>','<O t="Formula"><Attributes>=INDIRECT("A2")</Attributes></O>',
    '<O t="Formula"><Attributes>=SUM(A:B)</Attributes></O>','<O t="Formula"><Attributes>=OFFSET(A1,1,0)</Attributes></O>'])
def test_unknown_reference_refuses_save(work,bad):
    from finereport_mcp import sheet_tools as t
    src=put(work,'<WorkBook><Report name="Data"><CellElementList><C c="0" r="0">'+bad+'</C></CellElementList></Report></WorkBook>')
    block(t.fr_insert_rows(src,1,output_viewlet='unsafe.cpt'),work,'V001')


def test_sheet_operations_and_dependencies(work):
    from finereport_mcp import sheet_tools as t
    dataset='<TableDataMap><TableData name="same"><ColumnNames>name</ColumnNames></TableData></TableDataMap>'
    header='<WorkBook>'+dataset+'<Report name="Data"><CellElementList>'
    footer='</CellElementList></Report><StyleList><Style color="red"/></StyleList></WorkBook>'
    src=put(work,header+footer)
    row='<C c="0" r="0" s="0"><O t="DSColumn"><Attributes dsName="same" columnName="name"/></O></C>'
    origin=put(work,header+row+footer,'from.cpt')
    foreign=put(work,header.replace('>name<','>other<')+row+footer,'wrong.cpt')
    wrong_style=put(work,header+row+footer.replace('red','blue'),'wrong-style.cpt')
    for bad in [foreign,wrong_style]:
        block(t.fr_copy_range(src,'A1','B1',['value','style'],source_viewlet=bad),work)
    copied=good(t.fr_copy_range(src,'A1','B1',['value','style'],source_viewlet=origin))
    added=good(t.fr_manage_sheets(copied,'add',name='More'))
    original_id=t.fr_manage_sheets(added)['sheets'][0]['id']
    renamed=good(t.fr_manage_sheets(added,'rename',sheet=original_id,name='First'))
    assert t.fr_manage_sheets(renamed)['sheets'][0]['id']==original_id
    ordered=good(t.fr_manage_sheets(renamed,'reorder',order=['More','First']))
    assert [s['name'] for s in t.fr_manage_sheets(ordered)['sheets']]==['More','First']
    shortened=good(t.fr_manage_sheets(ordered,'delete',sheet='More'))
    block(t.fr_manage_sheets(shortened,'delete',sheet='First'),work)
    block(t.fr_manage_sheets(shortened,'add',name='first'),work)
    block(t.fr_manage_sheets(shortened,'add',name='X',expected_source_sha256='old'),work,'P002')
    block(t.fr_insert_columns(shortened,1,output_viewlet=src),work,'P001')
    block(t.fr_insert_columns(shortened,1,output_viewlet='../bad.cpt'),work,'P001')
    assert t.fr_insert_rows(shortened,1,dry_run=True,output_viewlet='unsafe.cpt')['ok']
    assert not (work/'unsafe.cpt').exists()


def test_aggregate_subreport_and_columns(work):
    from finereport_mcp import sheet_tools as t
    poly=put(work,'''<WorkBook><Report name="Poly" class="com.fr.report.poly.PolyWorkSheet">
    <Block class="com.fr.report.poly.PolyECBlock"><CellElementList/><PECBAttr blockName="b"/></Block>
    </Report></WorkBook>''','poly.cpt')
    assert len(t.fr_manage_report_blocks(poly,'Poly')['blocks'])==1
    block(t.fr_insert_columns(poly,1),work)
    b=good(t.fr_manage_report_blocks(poly,'Poly','copy',block='b',name='b2',bounds=dict(x=10,y=20,width=30,height=40)))
    assert len(t.fr_manage_report_blocks(b,'Poly')['blocks'])==2
    b=good(t.fr_manage_report_blocks(b,'Poly','rename',block='b2',name='clone'))
    b=good(t.fr_manage_report_blocks(b,'Poly','delete',block='b'))
    assert t.fr_manage_report_blocks(b,'Poly')['blocks'][0]['bounds']['blockName']=='clone'
    sub=put(work,'''<WorkBook><Report name="Q"><CellElementList/></Report><ReportParameterAttr>
    <Parameter><Attributes name="id"/></Parameter></ReportParameterAttr></WorkBook>''','sub.cpt')
    main=put(work,'''<WorkBook><Report name="Details"><CellElementList><C c="0" r="0"><O>id</O></C>
    <C c="1" r="0"><O t="SubReport"><SubReportAttr/><packee class="com.fr.main.impl.LinkWorkBookTemplate">
    <Path>sub.cpt</Path></packee><KVS/></O></C></CellElementList></Report></WorkBook>''')
    assert t.fr_set_subreport(main,'B1')['subreport']['target']==sub
    bound=good(t.fr_set_subreport(main,'B1',target=sub,parameters={'id':{'cell':'A1'}}))
    assert t.fr_set_subreport(bound,'B1')['subreport']['parameters'][0]['value']=='=A1'
    block(t.fr_set_subreport(main,'A1',target=sub),work)
    block(t.fr_set_subreport(main,'B1',parameters={'missing':{'value':'x'}}),work)
    layout=good(t.fr_set_report_columns(bound,dict(direction=1,start=1,end=2,max=3)))
    assert t.fr_manage_sheets(layout)['sheets'][0]['columns']['maxRowOrColumn']=='3'


def picture():
    from base64 import b64encode
    from PIL import Image
    buf=BytesIO()
    Image.new('RGBA',(3,3),(0,128,192,150)).save(buf,'PNG')
    return b64encode(buf.getvalue()).decode()


def test_fvs_all_widget_families_and_groups(work):
    from finereport_mcp import fvs_tools as t
    from finereport_mcp.fvs import Board
    from finereport_mcp.datasets import fr_create_dataset
    src=good(t.fr_create_blank_fvs('中文.fvs'))
    asset=t.fr_manage_fvs_resources(src,'add_image',image_base64=picture())
    src=good(asset)
    id=asset['changed'][0]['resource']
    src=fr_create_dataset(src,'sales','embedded',dict(columns=['area',{'name':'amount','type':'int'}],
                          rows=[['A',1],['B',2]]))['output_viewlet']
    for typ,options in (
        ('title',dict(text='Title')),
        ('rich_text',dict(runs=[dict(text='ABC',color='#00CC88',bold=True)])),
        ('image',dict(resource=id)),('indicator',dict(value=42,unit='人')),
        ('table',dict(rows=[['Area','Amount'],['A',2]])),
        ('query',dict(default='A')),('query_button',{}),('tab',dict(tabs=['East','West'])),
        ('chart',dict(chart_type='column',data=dict(dataset='sales',category='area',values=['amount']))),
    ):
        src=good(t.fr_add_fvs_widget(src,typ,typ,options,layout={'x':3,'y':2}))
    block(t.fr_manage_fvs_resources(src,'delete',resource=id),work,'F002')
    tab=good(t.fr_add_fvs_widget(src,'title','inside',{'text':'nested'},parent='tab · East'))
    block(t.fr_delete_fvs_widget(tab,'tab'),work,'F002')
    cp=good(t.fr_copy_fvs_widget(tab,'tab','copied'))
    cloned=Board(work/cp)
    assert len(cloned.pages[0]['widgets'])==16
    assert len({w['id'] for w in cloned.pages[0]['widgets']})==16
    grp=good(t.fr_manage_fvs_groups(cp,'group','g',['title','rich_text']))
    ungroup=good(t.fr_manage_fvs_groups(grp,'ungroup','g'))
    styled=good(t.fr_set_fvs_style(ungroup,'title',{'font_size':22,'bold':True,'background':'#333333'}))
    assert Board(work/styled).pages[0]['widgets'][0]['states']['matrix'][4:]==[3,2]
    copy=good(t.fr_manage_fvs_pages(styled,'copy',name='other'))
    refs=t.fr_manage_fvs_resources(copy)
    assert len(set(refs['configs'].values()))==4 and len(refs['charts'])==2
    clone=Board(work/copy)
    left,right=clone.pages
    assert set(w['id'] for w in left['widgets']).isdisjoint(w['id'] for w in right['widgets'])
    for key in ('table','chart'):
        a,b=(next(w for w in p['widgets'] if w['name']==key) for p in (left,right))
        orig,dup=refs['configs'][a['id']],refs['configs'][b['id']]
        assert orig!=dup and clone.read(orig)==clone.read(dup)
    moved=good(t.fr_manage_fvs_pages(copy,'reorder',order=['other','首页']))
    assert Board(work/moved).store['currentStory']==1
    renamed=good(t.fr_manage_fvs_pages(moved,'rename','other','new'))
    result=t.fr_delete_fvs_widget(renamed,'chart',page='new')
    assert result['changed'][0]['references']['charts']
    removed=good(result)
    assert len(t.fr_manage_fvs_resources(removed)['charts'])==1
    single=good(t.fr_manage_fvs_pages(removed,'delete','new'))
    final=good(t.fr_delete_fvs_widget(single,'image'))
    final=good(t.fr_manage_fvs_resources(final,'delete',resource=id))
    assert id not in Board(work/final).store['resources']


def special_fvs(work, *, sql=None,broken=False,dup=False,dual=False):
    from finereport_mcp.fvs import Board
    from finereport_mcp.fvs_io import blank
    from lxml import etree as X
    b=blank('test',1400,800,'one')
    if sql:
        d=X.SubElement(b.root.find('TableDataMap'),'TableData',name='d')
        X.SubElement(d,'Query').text=sql
    b.pages[0]['widgets']=[
        {'id':'src','type':'d-text-title','name':'source','props':{'value':'source'},
         'events':[{'id':'event1','actions':[{'type':'widgetLink','body':{'widgets':['missing' if broken else 'dst']}}]}]},
        {'id':'src' if dup else 'dst','type':'d-workbook','name':'target','props':{'configFile':'asset'}}]
    b.store['resources']={'asset':{'id':'asset','name':'/table.cpt','payload':{'isPrivate':True}}}
    b.changed['table.cpt']=b'<WorkBook><Report name="One"><CellElementList/></Report></WorkBook>'
    b.changed['precomputeAttributes.json']=b'{}'
    b.changed['opaque.bin']=b'\xfe\xfe\x00'
    raw=b.encode()
    if dual:
        buf=BytesIO()
        with ZipFile(BytesIO(raw)) as z,ZipFile(buf,'w') as out:
            for k in z.namelist():
                out.writestr(k,z.read(k) if k!='store.json' else b'{}')
        raw=buf.getvalue()
    return put(work,raw,'special.fvs')


def test_links_cloned_and_delete_guarded(work):
    from finereport_mcp import fvs_tools as t
    from finereport_mcp.fvs import Board
    src=special_fvs(work)
    result=t.fr_manage_fvs_pages(src,'copy',name='two')
    cp=good(result)
    assert any('precomputeAttributes.json' in w for w in result['warnings'])
    b=Board(work/cp)
    assert b.read('opaque.bin')==b'\xfe\xfe\x00'
    a,c=b.pages[1]['widgets']
    assert a['events'][0]['id']!='event1'
    assert a['events'][0]['actions'][0]['body']['widgets']==[c['id']]
    assert c['props']['configFile']!='asset'
    refs=t.fr_manage_fvs_resources(cp)
    assert len(set(refs['configs'].values()))==2
    refusal=t.fr_delete_fvs_widget(cp,'target',page='two')
    block(refusal,work,'F002')
    assert refusal['references']['incoming'][0]['owner']==a['id']
    assert t.fr_manage_fvs_pages(cp,'copy',name='third',dry_run=True,output_viewlet='unsafe.fvs')['ok']
    assert not (work/'unsafe.fvs').exists()
    block(t.fr_manage_fvs_pages(cp,'add',name='third',expected_source_sha256='bad'),work,'P002')


@pytest.mark.parametrize('opts,code',[
    ({'sql':'SELECT * FROM live_table'},'V001'),({'broken':True},'F002'),({'dup':True},'F001'),
    ({'dual':True},'P001')])
def test_no_publication_invalid_fvs(work,opts,code):
    from finereport_mcp import fvs_tools as t
    src=special_fvs(work,**opts)
    pre=sha256((work/src).read_bytes()).digest()
    denied=t.fr_manage_fvs_pages(src,'copy',name='blocked',output_viewlet='unsafe.fvs')
    block(denied,work,code)
    assert sha256((work/src).read_bytes()).digest()==pre


def test_bad_widget_or_asset_input(work):
    from finereport_mcp import fvs_tools as t
    b=good(t.fr_create_blank_fvs('示例.fvs'))
    block(t.fr_add_fvs_widget(b,'table','a',{'rows':[['A'],['B','C']]}),work)
    block(t.fr_add_fvs_widget(b,'image','b',{'resource':'not-a-local-resource'}),work)
    block(t.fr_add_fvs_widget(b,'title','bad',{'text':'x','xml':'<X/>'}),work)
    block(t.fr_add_fvs_widget(b,'chart','bad',{'chart_type':'line','data':{'dataset':'x','category':'a','values':['b']}}),work)
    block(t.fr_manage_fvs_resources(b,'add_image',image_base64='aGVsbG8='),work)
    block(t.fr_create_blank_fvs('../escape.fvs'),work,'P001')
    block(t.fr_create_blank_fvs('bad.cpt'),work,'P001')
    block(t.fr_manage_fvs_pages(b,'reorder',order=['bad']),work)

def test_mixed_reference_conflict(work):
    from finereport_mcp import param_tools as t
    doc=put(work,'<WorkBook><Report name="Data"><CellElementList/></Report></WorkBook>')
    doc=good(t.fr_add_param_widget(doc,'p'))
    js='var n = this.getWidgetByName("p"); var other = "p";'
    doc=good(t.fr_manage_param_events(doc,'p','stopedit','add',js))
    result=t.fr_rename_param(doc,'p','region',output_viewlet='unsafe.cpt')
    block(result,work)
    assert any(r['ambiguous'] for r in result['references'])


def test_param_fvs_scope_and_typed_layer_sync(work):
    from finereport_mcp import param_tools as p,fvs_tools as f
    from finereport_mcp.server import fr_upsert_param
    doc=put(work,'<WorkBook><Report name="Data"><CellElementList/></Report></WorkBook>')
    doc=good(fr_upsert_param(doc,'省份',['江苏','上海'],layers=['widget'],widget_type='combo_checkbox'))
    assert p.fr_inspect_param_panel(doc,'省份')['widgets'][0]['default']==['江苏','上海']
    board=good(f.fr_create_blank_fvs('related.fvs'))
    board=good(f.fr_add_fvs_widget(board,'query','省份',{}))
    refs=p.fr_inspect_param_panel(doc,'省份',related_fvs=[board])['references']
    assert next(r for r in refs if r['kind']=='fvs')['viewlet']==board
    for result in (p.fr_rename_param(doc,'省份','地区',[board]),p.fr_delete_param_widget(doc,'省份',[board])):
        block(result,work,'V001')
        assert any(r['kind']=='fvs' for r in result['references'])


def test_unicode_sql_parameters():
    from finereport_mcp.xml_engine import _extract_sql_params
    assert _extract_sql_params('select id from demo where area=\'$'+'{省份}\'')==['省份']
    assert _extract_sql_params('$'+'{if(len(地区)>0,地区+"市","")}')==['地区']


def test_sheet_param_ambiguity_and_quoted_text(work):
    from finereport_mcp import sheet_tools as t
    src=put(work,'''<WorkBook><Report name="Data"><CellElementList>
        <C c="0" r="0"><O t="Formula"><Attributes>=A2+"13:00"</Attributes></O></C>
        <C c="0" r="1"><O>B</O></C></CellElementList></Report></WorkBook>''')
    shifted=good(t.fr_insert_columns(src,1))
    assert parse_xml((work/shifted).read_bytes()).findtext('.//O/Attributes')=='=B2+"13:00"'
    ambiguous=put(work,'''<WorkBook><ReportParameterAttr><Parameter><Attributes name="P1"/></Parameter></ReportParameterAttr>
        <Report name="Data"><CellElementList><C c="0" r="0"><O t="Formula"><Attributes>=$P1</Attributes></O></C>
        </CellElementList></Report></WorkBook>''','p.cpt')
    result=t.fr_insert_columns(ambiguous,1,output_viewlet='unsafe.cpt')
    block(result,work,'V001')
    assert '歧义' in result['error']


def test_fvs_native_indicator_bindings_and_invalid_projection(work):
    from finereport_mcp import fvs_tools as f
    from finereport_mcp.datasets import fr_create_dataset
    from finereport_mcp.fvs import Board
    src=good(f.fr_create_blank_fvs('kpi.fvs'))
    src=fr_create_dataset(src,'sales','embedded',dict(columns=['area',{'name':'amount','type':'int'}],
                          rows=[['A',1],['B',2]]))['output_viewlet']
    for data in (dict(dataset='sales',category='area',values=['missing']),
                 dict(dataset='sales',category='area',values=['amount'],aggregation='invalid')):
        block(f.fr_add_fvs_widget(src,'indicator','kpi',dict(data=data)),work)
    data=dict(dataset='sales',category='area',values=['amount'],aggregation='sum')
    doc=good(f.fr_add_fvs_widget(src,'indicator','kpi',dict(data=data,title='Sales')))
    clone=good(f.fr_manage_fvs_pages(doc,'copy',name='Cloned'))
    refs=f.fr_manage_fvs_resources(clone)
    assert len(refs['charts'])==2 and len(set(refs['configs'].values()))==2
    for id,info in refs['charts'].items():
        assert info==[dict(index=0,kind='kpi',dataset='sales',category='area',values=['amount'])]
        xml=parse_xml(Board(work/clone).read(refs['configs'][id]))
        assert xml.find('Chart').get('chartClass').endswith('.KPIElectronChart')
        assert xml.find('.//value/ColumnField/attr').get('function').endswith('.SumFunction')

def test_fvs_same_page_sibling_guard(work,monkeypatch):
    from finereport_mcp import fvs_tools as t
    src=good(t.fr_create_blank_fvs('guard.fvs'))
    src=good(t.fr_add_fvs_widget(src,'title','first',{'text':'A'}))
    src=good(t.fr_add_fvs_widget(src,'title','second',{'text':'B'}))
    real=t.io.read
    def injected(viewlet):
        args=real(viewlet)
        second=args[2].pages[0]['widgets'][1]
        change=t.build.set_layout
        def bad(w,spec):
            change(w,spec)
            second['props']['value']='unrequested'
        monkeypatch.setattr(t.build,'set_layout',bad)
        return args
    monkeypatch.setattr(t.io,'read',injected)
    r=t.fr_set_fvs_layout(src,'first',{'x':23},output_viewlet='unsafe.fvs')
    block(r,work,'V001')
    assert r['changed_outside_request']


def test_fvs_object_link_targets_and_literal_ids(work):
    from finereport_mcp.fvs_io import blank
    from finereport_mcp import fvs_tools as t
    from finereport_mcp.fvs import Board
    from finereport_mcp.fvs_widgets import make
    board=blank('test',1200,770,'one')
    a,b=make('A','title'),make('B','title')
    a['props']['value']=b['id']
    a['events']=[{'id':'e','actions':[{'type':'widgetLink','body':{'widgets':[{'id':b['id']}]}}]}]
    board.pages[0]['widgets'].extend([a,b])
    src=put(work,board.encode(),'obj.fvs')
    block(t.fr_delete_fvs_widget(src,'B'),work,'F002')
    wcopy=good(t.fr_copy_fvs_widget(src,'A','other'))
    assert Board(work/wcopy).pages[0]['widgets'][-1]['events'][0]['actions'][0]['body']['widgets']==[{'id':b['id']}]
    pcopy=good(t.fr_manage_fvs_pages(src,'copy',name='two'))
    x,y=Board(work/pcopy).pages[1]['widgets']
    assert x['events'][0]['actions'][0]['body']['widgets']==[{'id':y['id']}]
    assert x['props']['value']==b['id']


def test_linkage_simulated_change_with_generated_handlers(work):
    """Run only callbacks generated locally from this synthetic fixture, never a user's JS."""
    import shutil
    import subprocess
    from finereport_mcp import param_tools as t
    node=shutil.which('node')
    if not node:
        pytest.skip('Node.js unavailable: runtime simulation not_verified')
    doc=basic(work)
    levels=[dict(name=n,dataset=n,key='id',value='label',default=v)
             for n,v in [('province','JS'),('city','NJ'),('district','XL')]]
    doc=good(t.fr_set_param_linkage(doc,levels))
    doc=good(t.fr_set_param_linkage(doc,levels))
    root=parse_xml((work/doc).read_bytes())
    code={}
    for w in root.findall('ReportParameterAttr/ParameterUI/Layout/Widget/InnerWidget'):
        name=w.find('WidgetName').get('name')
        if name not in ('province','city'):
            continue
        assert len(w.findall('Listener[@event="stopedit"]'))==1
        code[name]=w.findtext('Listener/JavaScript/Content')
    js="""
        const vm = require('node:vm');
        const source = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
        const values = {province:'ZJ', city:'NJ', district:'XL'};
        const param = {getWidgetByName(name) { return {setValue(value) { values[name]=value; }}; }};
        const env = {_g:()=>({getParameterContainer:()=>param})};
        vm.runInNewContext(source.province, env, {timeout:500});
        if (values.province!=='ZJ' || values.city!=='' || values.district!=='') throw Error('province');
        values.city='HZ'; values.district='XL';
        vm.runInNewContext(source.city, env, {timeout:500});
        if (values.province!=='ZJ' || values.city!=='HZ' || values.district!=='') throw Error('city');
    """
    subprocess.run([node,'-e',js],input=json.dumps(code),text=True,cwd=work,check=True,timeout=12)

def test_existing_panel_layer_defaults_are_not_stale(work):
    from finereport_mcp import param_tools as p
    from finereport_mcp.server import fr_upsert_param
    from finereport_mcp.storage import dump_xml
    from lxml import etree as X
    src=put(work,'<WorkBook><Report name="Data"><CellElementList/></Report></WorkBook>')
    first=good(fr_upsert_param(src,'p','old'))
    root=parse_xml((work/first).read_bytes())
    holder=root.find('ReportParameterAttr/ParameterUI/Parameters')
    param=X.SubElement(holder,'Parameter')
    X.SubElement(param,'Attributes',name='p')
    X.SubElement(param,'O').text='old'
    src=put(work,dump_xml(root),'panel.cpt')
    changed=good(fr_upsert_param(src,'p','new',layers=['widget']))
    root=parse_xml((work/changed).read_bytes())
    assert root.findtext('ReportParameterAttr/Parameter/O')=='old'
    assert root.findtext('ReportParameterAttr/ParameterUI/Parameters/Parameter/O')=='new'
    assert p.fr_inspect_param_panel(changed,'p')['widgets'][0]['default']=='new'


def test_ordinal_sheet_reference_blocks_reorder(work):
    from finereport_mcp import sheet_tools as t
    source=put(work,'<WorkBook><Report name="A"><CellElementList/></Report><Report name="B"><CellElementList/></Report><Extension sheetIndex="1"/></WorkBook>')
    rejected=t.fr_manage_sheets(source,'reorder',order=['B','A'],output_viewlet='unsafe.cpt')
    block(rejected,work,'V001')
    assert '序号' in rejected['error']


def test_named_story_blocks_delete_and_rename(work):
    from finereport_mcp import fvs_tools as t
    from finereport_mcp.fvs_io import blank,new_page
    b=blank('demo',1200,700,'one')
    b.store['stories'].append(new_page('second'))
    b.store['stories'][1]['events']=[{'targetPageName':'one'}]
    src=put(work,b.encode(),'named.fvs')
    block(t.fr_manage_fvs_pages(src,'delete','one'),work,'F002')
    block(t.fr_manage_fvs_pages(src,'rename','one','renamed'),work,'F002')

def test_writeback_physical_coords_follow_range_operations(work):
    from finereport_mcp import sheet_tools as t, writeback_tools as w
    src=put(work,'''<WorkBook><Report name="Data"><CellElementList>
        <C c="0" r="0"><O>A</O></C><C c="1" r="0"><O>B</O></C><C c="2" r="0"><O>C</O></C>
        </CellElementList></Report></WorkBook>''')
    catalog=[dict(connection='Demo',table='local',columns=['id','pair'],primary_key=['id'])]
    job=dict(name='save',connection='Demo',table='local',mode='insert',keys=['id'],
             fields=[dict(column='id',cell='B1'),dict(column='pair',cells=['B1','C1'])])
    form=good(w.fr_set_writeback(src,sheets=[dict(sheet='Data',submitters=[job])],catalog=catalog))
    def refs(path):
        fields=w.fr_inspect_writeback(path)['sheets'][0]['submitters'][0]['fields']
        return fields[0]['cell'],fields[1]['cells']
    # Old B1 is still occupied here, so existence checks alone cannot prevent data corruption.
    deleted=good(t.fr_delete_columns(form,1))
    assert refs(deleted)==('A1',['A1','B1'])
    moved=good(t.fr_move_range(deleted,'A1:B1','C4'))
    assert refs(moved)==('C4',['C4','D4'])
    block(t.fr_delete_columns(form,2,output_viewlet='unsafe.cpt'),work,'V001')
    assert refs(form)==('B1',['B1','C1'])


def test_unknown_columnrow_is_not_rewritten(work):
    from finereport_mcp import sheet_tools as t
    src=put(work,'''<WorkBook><Report name="Data"><CellElementList/>
        <ReportWriteAttr><Extension><ColumnRow column="1" row="0"/></Extension></ReportWriteAttr>
        </Report></WorkBook>''')
    result=t.fr_insert_columns(src,1,output_viewlet='unsafe.cpt')
    block(result,work,'V001')
    assert '未知结构' in result['error']

def test_legacy_widget_type_accepts_whitespace_and_case(work):
    from finereport_mcp.server import fr_upsert_param
    from finereport_mcp.param_tools import fr_inspect_param_panel
    src=put(work,'<WorkBook><Report name="Demo"><CellElementList/></Report></WorkBook>')
    out=good(fr_upsert_param(src,'province','JS',widget_type=' CoMbO '))
    item=fr_inspect_param_panel(out,'province')['widgets'][0]
    assert item['type']=='combo' and item['default']=='JS'
