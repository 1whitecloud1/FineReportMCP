"""Regression cases use private, disposable templates; no server is contacted."""
import hashlib
from pathlib import Path

from lxml import etree as XML
import pytest

from finereport_mcp import chart_tools as t
from finereport_mcp.data_columns import canonical_xml
from finereport_mcp.storage import parse_xml


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for k in ('FR_HOME', 'FR_REPORTLETS_DIR'):
        monkeypatch.setenv(k, str(tmp_path))
    monkeypatch.setenv('FR_BASE_URL', 'offline://not-authorized')
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path/'no.env'))
    with (tmp_path/'source.cpt').open('xb') as writer:
        writer.write(b"""<WorkBook><TableDataMap>
        <TableData name="sales"><ColumnNames>area,,.,,amount,,.,,cost,,.,,series</ColumnNames></TableData>
        <TableData name="bad"><ColumnNames>area,,.,,amount</ColumnNames></TableData>
        <TableData name="new"><ColumnNames>area,,.,,amount,,.,,cost,,.,,series</ColumnNames></TableData>
        </TableDataMap><Report name="one"><CellElementList>
        <C c="0" r="0"><O>North</O></C><C c="1" r="0"><O t="N">20</O></C>
        <C c="2" r="0"><O t="N">18</O></C></CellElementList></Report>
        <Report name="two"><CellElementList/></Report><Private keep="yes"/></WorkBook>""")
    return tmp_path


TYPES = ['column','bar','line','area','pie','doughnut','combo','dual_axis','gauge','radar']
DATA = {'dataset':'sales','category':'area','values':['amount']}
TWO = dict(DATA,values=['amount','cost'])


def make(kind='column', data=DATA, **opts):
    return t.fr_create_chart('source.cpt','A3',kind,data,output_viewlet='chart.cpt',**opts)


def changed(folder, fn):
    root = parse_xml((folder/'chart.cpt').read_bytes())
    fn(root.find(".//C/O[@t='CC']/Chart/Chart"))
    with (folder/'extra.cpt').open('xb') as writer:
        writer.write(XML.tostring(root))


@pytest.mark.parametrize('kind', TYPES)
def test_create_and_read(folder, kind):
    source = (folder/'source.cpt').read_bytes()
    values = TWO if kind in ('combo','dual_axis') else DATA
    result = make(kind,values,title='Native chart',sheet='two')
    assert result['ok'], result
    assert result['validation']['preview'] == 'not_verified'
    assert result['source_sha256'] == hashlib.sha256(source).hexdigest()
    assert (folder/'source.cpt').read_bytes() == source
    item = t.fr_inspect_chart('chart.cpt','A3',sheet='two')['charts'][0]
    assert item['type']==kind and item['recognition']=='recognized'
    assert item['style']['title']=='Native chart'
    assert item['sources'][0]['dataset']=='sales'
    assert t.fr_inspect_chart('chart.cpt')['count']==1
    assert make(kind,values)['code']=='P001'


@pytest.mark.parametrize('data', [
    {}, dict(DATA,category='无'), dict(DATA,series='无'), dict(DATA,dataset='missing'), dict(DATA,values=['ghost']), dict(DATA,category='ghost'),
    dict(DATA,series='ghost'), dict(DATA,xml='<script/>'), dict(DATA,aggregation='execute'),
    dict(DATA,values=[]), dict(DATA,values='amount'), dict(DATA,values=['amount','amount']),
    {'source':'cells','category':'A1','values':['X1']},
])
def test_unproven_binding_is_not_published(folder,data):
    result = make(data=data)
    assert not result['ok'] and result['code']=='C001' and 'output_viewlet' not in result
    assert not (folder/'chart.cpt').exists()


def test_preflight_conflicts_and_cell_sources(folder):
    cells={'source':'cells','category':'A1','values':['B1']}
    assert make(data=cells,dry_run=True)['ok'] and not (folder/'chart.cpt').exists()
    assert make(data=cells,expected_source_sha256='a'*64)['code']=='P002'
    assert make(data=cells)['ok']
    ref=t.fr_inspect_chart('chart.cpt','A3')['charts'][0]['sources'][0]
    assert ref['source']=='cells' and not ref.get('dataset') and ref['values']==['B1']
    assert t.fr_set_chart_data('chart.cpt','A3',{'values':['C1']},dry_run=True)['ok']
    assert t.fr_set_chart_data('chart.cpt','A3',{'dataset':'sales'},dry_run=True)['code']=='C001'
    assert not t.fr_create_chart('source.cpt','A1','pie',DATA,dry_run=True)['ok']


def test_dataset_patch_preserves_every_unrequested_property(folder):
    assert make(data=dict(DATA,series='series',aggregation='average'))['ok']
    def mark(chart):
        chart.set('private','unknown')
        XML.SubElement(chart.find('ChartDefinition/OneValueCDDefinition'),'Vendor',token='test')
    changed(folder,mark)
    assert t.fr_set_chart_data('extra.cpt','A3',{'dataset':'bad'},dry_run=True)['code']=='C001'
    r=t.fr_set_chart_data('extra.cpt','A3',{'dataset':'new'},output_viewlet='result.cpt')
    assert r['ok'] and r['validation']['preview']=='not_verified'
    a=parse_xml((folder/'extra.cpt').read_bytes())
    b=parse_xml((folder/'result.cpt').read_bytes())
    a.find('.//OneValueCDDefinition/TableData/Name').text='new'
    assert canonical_xml(a)==canonical_xml(b)


def test_style_axis_effect_events_preserve_data(folder):
    assert make()['ok']
    assert t.fr_set_chart_style('chart.cpt','A3',{'legend_visible':False,'title':'Localized'},output_viewlet='x.cpt')['ok']
    assert t.fr_set_chart_axis('x.cpt','A3',{'axis':'y','min':1,'max':44,'title':'Amount'},output_viewlet='y.cpt')['ok']
    assert t.fr_set_chart_effect('y.cpt','A3',{'zoom':True,'tooltip':False},output_viewlet='z.cpt')['ok']
    assert t.fr_manage_chart_events('z.cpt','A3',{'action':'add','name':'Link','target_cell':'A1',
            'parameters':{'area':'CATEGORY'}},output_viewlet='click.cpt')['ok']
    chart=t.fr_inspect_chart('click.cpt','A3')['charts'][0]
    assert chart['style']['title']=='Localized' and not chart['style']['legend_visible']
    assert chart['axes']['y'][0]['min']=='=1' and chart['axes']['y'][0]['max']=='=44'
    assert chart['effect']['zoom'] and not chart['effect']['tooltip']
    assert chart['events'][0]['target_cell']=='A1'
    assert t.fr_manage_chart_events('click.cpt','A3',{'action':'remove','name':'Link'},output_viewlet='done.cpt')['ok']
    assert not t.fr_inspect_chart('done.cpt','A3')['charts'][0]['events']
    before=parse_xml((folder/'chart.cpt').read_bytes()).find('.//ChartDefinition')
    after=parse_xml((folder/'done.cpt').read_bytes()).find('.//ChartDefinition')
    assert canonical_xml(before)==canonical_xml(after)
    assert not t.fr_set_chart_axis('y.cpt','A3',{'axis':'y','min':100},dry_run=True)['ok']
    assert not t.fr_edit_chart('y.cpt','A3',{'style':{'title':'Change'},'other':{}},dry_run=True)['ok']


def test_missing_image_and_unknown_plot(folder):
    assert make()['ok']
    changed(folder,lambda n:n.set('chartImagePath','missing.png'))
    r=t.fr_set_chart_style('extra.cpt','A3',{'title':'no'},output_viewlet='bad.cpt')
    assert r['code']=='C002' and not (folder/'bad.cpt').exists()
    root=parse_xml((folder/'chart.cpt').read_bytes())
    root.find('.//Plot').set('class','vendor.Unknown')
    with (folder/'alien.cpt').open('xb') as stream:
        stream.write(XML.tostring(root))
    chart=t.fr_inspect_chart('alien.cpt','A3')['charts'][0]
    assert chart['recognition']=='unknown' and chart['unknown_nodes'] and 'resources' in chart
    assert not t.fr_edit_chart('alien.cpt','A3',{'style':{'title':'no'}},dry_run=True)['ok']


def test_cell_series_formula_and_ambiguous_targets(folder):
    assert make(data={'source':'cells','category':'A1','values':['B1']})['ok']
    def mark(chart):
        name=chart.find('.//SeriesName/O')
        name.text=None
        name.attrib.update({'t':'Formula','class':'Formula'})
        XML.SubElement(name,'Attributes').text='=Z99'
    changed(folder,mark)
    result=t.fr_set_chart_style('extra.cpt','A3',{'title':'not yet'},dry_run=True)
    assert result['code']=='C001' and not result['ok']


def test_resource_lookup_cannot_change_on_save_as(folder):
    assert make()['ok']
    changed(folder,lambda n:XML.SubElement(n,'Resource',filePath='logo.png'))
    (folder/'out').mkdir()
    (folder/'logo.png').write_bytes(b'original')
    (folder/'out/logo.png').write_bytes(b'replacement')
    r=t.fr_set_chart_style('extra.cpt','A3',{'title':'stop'},output_viewlet='out/other.cpt')
    assert r['code']=='C002' and not (folder/'out/other.cpt').exists()
    assert t.fr_set_chart_style('extra.cpt','A3',{'title':'ok'},dry_run=True)['ok']


def test_non_target_missing_resource_is_blocked(folder):
    assert make()['ok']
    changed(folder,lambda n:n.set('resourcePath','missing.png'))
    result=t.fr_create_chart('extra.cpt','A4','pie',DATA,output_viewlet='missing.cpt')
    assert result['code']=='C002' and not (folder/'missing.cpt').exists()


def test_chart_script_under_native_link_uses_js_gate(folder):
    assert make()['ok']
    def mark(chart):
        slot=XML.SubElement(chart.find('Plot'),'NameJavaScriptGroup')
        event=XML.SubElement(slot,'NameJavaScript',name='legacy')
        js=XML.SubElement(event,'JavaScript',{'class':'com.fr.js.JavaScriptImpl'})
        XML.SubElement(js,'Content').text="eval('1')"
    changed(folder,mark)
    r=t.fr_set_chart_style('extra.cpt','A3',{'title':'stop'},output_viewlet='bad.cpt')
    assert r['code']=='V001' and not r['validation']['js_gates'][0]['passed']
    assert not (folder/'bad.cpt').exists()


def test_projection_dependencies_include_chart_dimensions_and_values(folder):
    from finereport_mcp.column_refs import workbook_dependencies, validate_projection, ReferenceConflict
    from finereport_mcp.datasets import fr_check_dataset_dependencies
    assert make(data=dict(DATA,series='series'))['ok']
    hits=fr_check_dataset_dependencies('chart.cpt','sales')['datasets'][0]['column_dependencies']
    assert {(x['column'],x['scope'],x['coord']) for x in hits}=={
        ('area','chart','A3'),('series','chart','A3'),('amount','chart','A3')}
    root=parse_xml((folder/'chart.cpt').read_bytes())
    before=workbook_dependencies(root)
    root.find('.//TableData/ColumnNames').text='area,,.,,amount'
    with pytest.raises(ReferenceConflict):
        validate_projection(root,'sales',before)


@pytest.mark.parametrize('fault,code',[('source','P002'),('serializer','V001')])
def test_drift_blocks_save(folder,monkeypatch,fault,code):
    from finereport_mcp import cpt_changes
    real=cpt_changes._validate_candidate
    def tamper(root,*args):
        data,result=real(root,*args)
        if fault=='source':
            with (folder/'source.cpt').open('ab') as writer:
                writer.write(b'\n')
        else:
            data=data.replace(b'keep="yes"',b'keep="no"')
        return data,result
    monkeypatch.setattr(cpt_changes,'_validate_candidate',tamper)
    r=make()
    assert not r['ok'] and r['code']==code
    assert not (folder/'chart.cpt').exists()


def test_binding_patch_cannot_grant_itself_a_formula_or_aggregation_change(folder,monkeypatch):
    assert make(data=dict(DATA,aggregation='average'))['ok']
    patch=t.patch_data
    def unexpected(definition,changes):
        patch(definition,changes)
        col=definition.find("ChartSummaryColumn")
        col.set('function','com.fr.data.util.function.SumFunction')
        col.set('customName','unrequested')
    monkeypatch.setattr(t,'patch_data',unexpected)
    result=t.fr_set_chart_data('chart.cpt','A3',{'dataset':'new'},output_viewlet='no.cpt')
    assert result['code']=='V001' and not (folder/'no.cpt').exists()


def test_official_pie_no_category_marker_is_preserved_not_fabricated(folder):
    assert make('pie',dict(DATA,series='series'))['ok']
    changed(folder,lambda chart:chart.find('.//CategoryName').set('value','无'))
    result=t.fr_set_chart_style('extra.cpt','A3',{'title':'中文标题'},output_viewlet='新报表.cpt')
    assert result['ok'],result
    assert t.fr_inspect_chart('新报表.cpt')['charts'][0]['sources'][0]['category']=='无'
    assert t.fr_set_chart_data('extra.cpt','A3',{'category':'无'},dry_run=True)['code']=='C001'
    assert t.fr_create_chart('source.cpt','A3','pie',dict(DATA,series='series',category='无'),dry_run=True)['code']=='C001'


def test_legacy_grid_blocks_missing_chart_files(folder):
    from finereport_mcp.grid_engine import edit_cpt_grid
    assert make()['ok']
    changed(folder,lambda n:n.set('imagePath','gone.png'))
    op={'op':'set_chart','coord':'A3','binding':{'dataset':'new'}}
    result=edit_cpt_grid(folder/'extra.cpt',folder/'bad.cpt',[op])
    assert result['code']=='C002' and not (folder/'bad.cpt').exists()


def test_cannot_change_submit_or_chart_by_traversing(folder):
    desired='../unexpected.cpt'
    assert t.fr_create_chart('source.cpt','A3','pie',DATA,output_viewlet=desired)['code']=='P001'
    assert not (folder.parent/'unexpected.cpt').exists()
