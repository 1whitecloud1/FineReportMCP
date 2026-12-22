"""Print estimates, editable headers and assessment against a known local snapshot."""
import asyncio
from contextlib import closing
from copy import deepcopy
from layout_rubric import structure
import sqlite3

import pytest
from fastmcp import Client
from lxml import etree as XML

from finereport_mcp import server
from finereport_mcp.audit_tools import fr_validate_requirements
from finereport_mcp.cells import fr_inspect_cell_properties, fr_set_cell_style
from finereport_mcp.grid_units import FU, fr_convert_units, length, normalize_style
from finereport_mcp.input_checks import InputIssue
from finereport_mcp.layout_tools import fr_check_crosstab, fr_check_pagination, fr_compare_layout
from finereport_mcp.pagination import estimate
from finereport_mcp.storage import parse_xml
from finereport_mcp.tool_guide import EXAMPLES, fr_tool_help

NATIVE = {'labels':['产品类型','销售员','地区'],'backslash':True}


@pytest.fixture
def local(tmp_path, monkeypatch):
    db = tmp_path/'demo.db'
    with closing(sqlite3.connect(db)) as conn:
        conn.execute('CREATE TABLE 销量(地区, 销售员, 产品类型, 产品, 销量)')
        conn.executemany('INSERT INTO 销量 VALUES(?,?,?,?,?)', [
            ('北','甲','饮料','茶',14), ('北','甲','饮料','水',10),
            ('北','甲','点心','饼',2), ('南','乙','点心','饼',5)])
        conn.commit()
    for k,v in dict(FR_REPORTLETS_DIR=tmp_path, FR_HOME=tmp_path, FR_DEMO_DB=db,
                    FR_MCP_ENV_FILE=tmp_path/'absent', FR_BASE_URL='offline://test').items():
        monkeypatch.setenv(k,str(v))
    return tmp_path


def sales(dim='产品类型', extra=''):
    def cell(coord, **fields):
        return dict(coord=coord,style=dict(border_color='#000000',align='center'),**fields)
    return {
        'datasets':[dict(name='ds',database_name='FRDemo',sql=f'SELECT 地区, 销售员, {dim}, 销量 FROM 销量 WHERE 1=1'+extra)],
        'cells':[dict(coord='A1:D2',text='类别销售概况',style=dict(size=90,bold=True,border_color='#000000')),
                 cell('A3:B3',text='产品|销售员|地区'), cell('D3',text='销售总量'),
                 cell('A4',ds_col='ds.地区',expand='vertical',mode='group'),
                 cell('B4',ds_col='ds.销售员',expand='vertical',mode='group',left_parent='A4'),
                 cell('C3',ds_col='ds.'+dim,expand='horizontal',mode='group'),
                 cell('C4',ds_col='ds.销量',mode='group',left_parent='B4',top_parent='C3'),
                 cell('D4',ds_col='ds.销量',mode='summary',aggregation='sum',left_parent='B4'),
                 cell('A5:B5',text='总计'),cell('C5',formula='=SUM(C4)',top_parent='C3'),
                 cell('D5',formula='=SUM(D4)')],
        'col_widths':[90,90,90,100],'row_heights':[30,30,30,28,28]
    }


def test_native_scales_and_legacy_numbers():
    assert [length(x) for x in ('1in','2.54cm','25.4mm','72pt','96px','3657600fu')] == [3657600]*6
    assert length('90px')==3429000 and length(90,'ch')==26100000
    assert fr_convert_units(15,'pt')['font_raw']==120
    assert fr_convert_units(90,'font_raw')['pt']==11.25
    assert not fr_convert_units(1,'mm')['font_exact']
    assert normalize_style({'size':'16px'})==normalize_style({'font_size_pt':12})=={'size':96}
    assert normalize_style({'size':72})=={'size':72}


@pytest.mark.parametrize('bad',[True, -1, '2em', '3pxmm', 2200000000, float('nan'), '1e500px'])
def test_unit_bounds(bad):
    with pytest.raises(InputIssue):
        length(bad,'fu')


@pytest.mark.parametrize('args',[
    {'op':'set_cell','coord':'A1','style':{'size':96,'font_size_pt':12}},
    {'op':'set_cell','coord':'A1','style':{'font_size_pt':12.1}},
    {'op':'set_cell','coord':'A1','diagonal_header':{'labels':['a|b','c']}},
    {'op':'set_cell','coord':'A1','diagonal_header':NATIVE,'formula':'=1'},
    {'op':'set_dimensions','row_heights':{'0':'14pt'}},
    {'op':'set_dimensions','col_widths':{'B':'3foo'}},
    {'op':'set_page_layout','paper':'A4','paper_width':'215mm'},
    {'op':'set_page_layout','paper':'A4','margins_mm':{'right':210}},
    {'op':'set_page_layout','orientation':'horizontal'},
    {'op':'set_page_layout','paper':'A4','width_px':300},
])
def test_preflight_explains_without_file(args):
    res=fr_tool_help('fr_edit_cpt_grid',{'viewlet':'no.cpt','operations':[args]})
    assert not res['valid'] and 'operations[0]' in res['error']


def test_examples_and_count_preflight():
    for name in ['fr_convert_units','fr_edit_cpt_grid','fr_check_pagination','fr_compare_layout','fr_check_crosstab']:
        assert fr_tool_help(name,EXAMPLES[name])['valid']
    assert not fr_tool_help('fr_check_pagination',{'viewlet':'x.cpt','column_counts':{'C':0}})['valid']
    assert not fr_tool_help('fr_convert_units',{'unit':'em','value':5})['valid']


def test_diagonal_build_read_edit_replace(local):
    original={'cells':[{'coord':'A1:B1','diagonal_header':NATIVE,'style':{'font_size_pt':15}}],
              'col_widths':{'A':'90px','B':'3cm'},'row_heights':{'1':'36pt'},
              'page':{'paper':'A4','orientation':'landscape','margins_mm':{'left':9}}}
    before=deepcopy(original)
    server.fr_build_cpt('base.cpt',original)
    assert before==original
    buf=(local/'base.cpt').read_bytes()
    ob=parse_xml(buf).find('Report/CellElementList/C/O')
    assert ob.get('t')=='BiasTextPainter' and ob.find('IsBackSlash').tail=='产品类型|销售员|地区'
    grid=server.fr_inspect_grid('base.cpt')
    assert grid['cells'][0]['diagonal_header']==NATIVE
    assert grid['cells'][0]['style']['font_size_pt']==15
    assert grid['layout']['col_widths']['A']['px']==90
    assert grid['layout']['row_heights']['1']['px']==48
    assert fr_validate_requirements('base.cpt',required_headers=NATIVE['labels'])['passed']
    assert fr_inspect_cell_properties('base.cpt','A1')['content']['diagonal_header']==NATIVE
    font=fr_set_cell_style('base.cpt','A1',{'font_size_pt':14},output_viewlet='font.cpt')['style']['font']
    assert font['size']=='112' and font['font_size_pt']==14
    assert fr_compare_layout('base.cpt','base.cpt')['matched']
    ops=[dict(op='set_cell',coord='A1',diagonal_header={'labels':['列','行']}),
         dict(op='set_dimensions',col_widths={'B':'31mm'}),
         dict(op='set_page_layout',margins_mm={'right':7})]
    server.fr_edit_cpt_grid('base.cpt',ops,'new.cpt')
    assert (local/'base.cpt').read_bytes()==buf
    p=fr_check_pagination('new.cpt')['paper']
    assert p['available_width_mm']==281 and p['height_mm']==210
    diff=fr_compare_layout('new.cpt','base.cpt',limit=1)
    assert diff['truncated'] and diff['counts']=={'diagonal':1,'margins_mm':1}
    assert fr_compare_layout('new.cpt','base.cpt',tolerance_pct=0)['counts']['col_width']==1
    server.fr_edit_cpt_grid('new.cpt',[dict(op='set_cell',coord='A1',text='文字')],'plain.cpt')
    assert server.fr_inspect_grid('plain.cpt')['cells'][0]['value']=='文字'


def test_no_diagonal_loss_on_complex_cell(local):
    server.fr_build_cpt('base.cpt',{'cells':[{'coord':'A1','formula':'=1'},{'coord':'B1','diagonal_header':NATIVE}]})
    root=parse_xml((local/'base.cpt').read_bytes())
    XML.SubElement(root.find('.//O[@t="BiasTextPainter"]'),'Extra')
    (local/'extended.cpt').write_bytes(XML.tostring(root))
    for coord in ('A1','B1'):
        with pytest.raises(InputIssue):
            server.fr_edit_cpt_grid('extended.cpt',[dict(op='set_cell',coord=coord,diagonal_header=NATIVE)],'wrong.cpt')
        assert not (local/'wrong.cpt').exists()


def test_repeated_ranges_headers_hidden_and_physical_paper(local):
    server.fr_build_cpt('p.cpt',{'cells':[{'coord':'A1','text':'a'},{'coord':'D4','text':'d'}],
        'col_widths':['20mm',0,'50mm','40mm'],'row_heights':['20mm','30mm','30mm','10mm'],
        'page':{'paper_width':'105mm','paper_height':'105mm','repeat_cols':'A','repeat_rows':'1'}})
    r=parse_xml((local/'p.cpt').read_bytes()).find('Report')
    attrs=r.find('ReportAttrSet/ReportSettings')
    for k in ('headerHeight','footerHeight'):
        attrs.set(k,str(10*FU['mm']))
    pages=estimate(r,r,{'C':3},require_single_width=True)
    assert pages['paper']['available_height_mm']==80
    assert pages['horizontal']['repeated_mm']==pages['vertical']['repeated_mm']==20
    assert pages['horizontal']['expanded_mm']==210
    assert pages['horizontal']['pages']==4 and pages['vertical']['pages']==2
    assert pages['estimated_pages']==8 and not pages['passed']
    assert {'PG06','PG07','PG09'}<={i['code'] for i in pages['issues']}
    attrs.set('headerHeight',str(95*FU['mm']))
    assert estimate(r,r)['vertical']['pages'] is None


def test_subpixel_paper_boundary_and_disabled_repeats():
    r=parse_xml('<Report><ColumnWidth>24765000</ColumnWidth><CellElementList><C/></CellElementList>'
                '<ReportPageAttr><HR F="-1" T="-1"/></ReportPageAttr></Report>')
    p=estimate(r,r)
    assert p['passed'] and p['incomplete'] and p['estimated_pages'] is None
    assert {i['code'] for i in p['issues']}=={'PG01','PG12'}
    assert not estimate(r,r,require_single_width=True)['passed']
    r.find('ColumnWidth').text='25000000'
    assert not estimate(r,r)['passed']


def test_distinguish_detail_counts_without_executing_template_sql(local):
    params=dict(row_cells=['A4','B4'],column_cell='C3',value_cell='C4')
    for v,report in [('simple',sales('产品')),('multi',sales()),('filtered',sales(extra=' AND 销量>3'))]:
        server.fr_build_cpt(v+'.cpt',report)
    assert fr_check_crosstab('simple.cpt',**params)['passed']
    issue=fr_check_crosstab('multi.cpt',**params)
    assert issue['multiple_records']==1 and issue['records']==4 and issue['intersections']==3
    assert issue['issues'][0]['code']=='X04' and issue['pagination']['estimated_pages']==2
    assert fr_check_crosstab('filtered.cpt',**params)['status']=='not_verified'
    assert not server.fr_validate_template('multi.cpt')['passed']
    p=fr_check_pagination('multi.cpt')
    assert p['estimated_pages'] is None and p['incomplete']
    assert p['horizontal']['unresolved']==['C'] and p['vertical']['unresolved']==['4']
    assert 'PG10' in {i['code'] for i in p['issues']}


def test_legacy_projection_condition_and_group_parent(local):
    server.fr_build_cpt('base.cpt',sales('产品'))
    r=parse_xml((local/'base.cpt').read_bytes())
    r.find('TableDataMap/TableData/Query').text='SELECT * FROM 销量'
    obj=r.find('.//C[@c="1"][@r="3"]/O')
    cond=XML.SubElement(obj,'Condition',{'class':'com.fr.data.condition.ListCondition'})
    def audit():
        (local/'check.cpt').write_bytes(XML.tostring(r))
        return fr_check_crosstab('check.cpt',['A4','B4'],'C3','C4')
    assert audit()['passed']
    obj.getparent().find('Expand').set('left','C3')
    assert audit()['issues'][0]['code']=='X03'
    XML.SubElement(cond,'Filter')
    assert audit()['status']=='not_verified'


def test_marking_roundtrip_via_mcp(local):
    reference = dict(name="DS02_类别销售概况", dim="产品类型", labels=range(2), rows=range(9))
    repair = dict(viewlet="sample.cpt", output_viewlet="fixed.cpt", operations=[
        dict(op="set_cell",coord="A1",style=dict(font_size_pt=15)),
        dict(op="set_cell",coord="A3",diagonal_header=dict(labels=NATIVE["labels"])),
        dict(op="set_cell",coord="C4",mode="summary",aggregation="sum"),
        dict(op="set_dimensions",col_widths=["90px","90px","90px","100px"],row_heights={"3":"48px"}),
        dict(op="set_page_layout",paper="A4",orientation="landscape",
             margins_mm=dict(left=8,right=8,top=8,bottom=8))])
    old,new=repair['viewlet'],repair['output_viewlet']
    def score(name):
        detail={}
        checks=structure(parse_xml((local/name).read_bytes()),reference,detail)
        assert sum(k for k,_,_ in checks)==60
        return sum(k for k,ok,_ in checks if ok),detail['critical']
    async def run():
        async with Client(server.mcp) as client:
            await client.call_tool('fr_build_cpt',{'output_viewlet':old,'spec':sales()})
            orig=(local/old).read_bytes()
            assert score(old)[0]==43 and score(old)[1]
            await client.call_tool('fr_edit_cpt_grid',repair)
            assert orig==(local/old).read_bytes()
            assert score(new)==(60,[])
            res=await client.call_tool('fr_check_crosstab',dict(EXAMPLES['fr_check_crosstab'],viewlet=new))
            data=res.structured_content
            assert data['passed'] and data['aggregation']=='sum'
            assert data['pagination']['estimated_pages']==1
            assert data['preview']=='not_verified'
    asyncio.run(run())
