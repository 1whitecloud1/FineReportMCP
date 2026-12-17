"""Regression tests for v0.8. All writes are checked against immutable inputs."""
import base64
from io import BytesIO
import shutil
import zlib

from lxml import etree as XML
from PIL import Image
import pytest

from finereport_mcp import cells, cell_rules as rules, cell_widgets as widgets, datasets, floats
from finereport_mcp.storage import parse_xml


BASE = '''<WorkBook><TableDataMap/><Report name="主表"><CellElementList>
<C c="0" r="0" s="0"><O>标题</O><Expand/></C><C c="1" r="0" s="0"><O>共享</O><Expand/></C>
<C c="0" r="1"><O>组</O><Expand dir="0"/></C>
<C c="1" r="1"><O t="XMLable" class="com.fr.base.Formula"><Attributes><![CDATA[=A2+IF(A1="C8",$D$3,0)]]></Attributes></O><Expand/></C>
<C c="2" r="0" cs="2" rs="2"><O>合并</O><Expand/></C>
<C c="0" r="3"><O t="CC"><OneValueCDDefinition seriesName="类别" valueName="金额"><TableData><Name>ds</Name></TableData><CategoryName value="地区"/></OneValueCDDefinition></O></C>
</CellElementList></Report><Report name="分块"><Block><CellElementList><C c="0" r="0"><O>区域</O></C></CellElementList></Block></Report>
<StyleList><Style><FRFont name="Arial" size="72" style="0"/><Background name="NullBackground"/><Border/></Style></StyleList></WorkBook>'''
TABLE = {'dataset':'ds','key':'id','value':'地区'}
CUSTOM = {'items':[{'key':1,'value':'华东'},{'key':2,'value':'华北'}]}


class Library:
    def __init__(self, root):
        self.root, self.src = root, '测试.cpt'
        (root/self.src).write_bytes(BASE.encode())

    @property
    def xml(self):
        return parse_xml((self.root/self.src).read_bytes())

    def fixture_copy(self, root):
        self.src = 'fixture.cpt'
        with (self.root/self.src).open('xb') as dest:
            dest.write(XML.tostring(root, encoding='utf-8'))

    def change(self, fn, *args, **kw):
        before = {p:p.read_bytes() for p in self.root.rglob('*.cpt')}
        try:
            result = fn(self.src, *args, **kw)
        except Exception:
            assert set(self.root.rglob('*.cpt'))==set(before)
            raise
        finally:
            assert all(p.read_bytes()==data for p,data in before.items())
        assert result['ok'] and result['source_viewlet']==self.src
        self.src = result['output_viewlet']
        assert set(self.root.rglob('*.cpt'))-set(before)=={self.root/self.src}
        assert self.xml.tag=='WorkBook'
        return result

    def inspect(self, coord='A1', **kw):
        return cells.fr_inspect_cell_properties(self.src,coord,**kw)

    def dataset(self):
        self.change(datasets.fr_create_dataset,'ds','embedded',{'columns':['id','地区','金额','类别'],'rows':[['1','华东','12','甲']]})


@pytest.fixture
def lib(tmp_path,monkeypatch):
    root = tmp_path/'templates'
    root.mkdir()
    monkeypatch.setenv('FR_REPORTLETS_DIR',str(root))
    monkeypatch.setenv('FR_EXCEL_DIR',str(tmp_path/'imports'))
    monkeypatch.setenv('FR_MCP_ENV_FILE',str(tmp_path/'none'))
    return Library(root)


@pytest.mark.parametrize('h,v,bits',[(True,True,'0'),(False,True,'1'),(True,False,'2'),(False,False,'3')])
def test_independent_expansion_flags(lib,h,v,bits):
    lib.change(cells.fr_set_cell_properties,'B2',{'expand':'vertical','left_parent':'A2','top_parent':'B1',
               'horizontal_stretch':h,'vertical_stretch':v,'multiple':3,'adjust':'width','tooltip':'提示]',
               'print_content':False,'preview_content':True,'hide_overflow':True,'page_after':True})
    lib.change(cells.fr_set_cell_properties,'B2',{'expand':'horizontal'})
    p=lib.inspect('B2')['properties']
    assert p['expand']=='horizontal' and p['multiple']==3 and p['adjust']=='width'
    assert p['horizontal_stretch']==h and p['vertical_stretch']==v and p['tooltip']=='提示]'
    assert p['left_parent']=='A2' and p['top_parent']=='B1' and p['page']['pageAfterRow']=='true'
    assert lib.xml.find(".//C[@c='1'][@r='1']/Expand").get('extendable')==bits
    with pytest.raises(ValueError,match='循环'):
        lib.change(cells.fr_set_cell_properties,'A2',{'top_parent':'B2'})
    lib.change(cells.fr_set_cell_properties,'B2',{'expand':'none','left_parent':'none','top_parent':'default','tooltip':None})
    p=lib.inspect('B2')['properties']
    assert (p['left_parent'],p['top_parent'],p['expand'],p['tooltip'])==('none','default','none','')


def test_private_style_and_format(lib):
    peer = lib.inspect('B1')
    spec={'font':'宋体','size':84,'bold':True,'italic':True,'underline':True,'align':'right','valign':'top',
          'fg':'#234567','bg':'#DDDDEE','format':'currency','borders':{'bottom':{'style':2,'color':'#00AA00'}}}
    lib.change(cells.fr_set_cell_style,'A1',spec)
    s=lib.inspect()['style']
    assert s['bold'] and s['italic'] and s['font']['underline']=='1' and s['format']=='#,##0.00'
    assert s['border']['Bottom']['style']=='2' and s['fg']==str(0x234567-2**24)
    assert s['attributes']['horizontal_alignment']=='4' and s['attributes']['vertical_alignment']=='1'
    lib.change(cells.fr_set_cell_style,'A1',{'bold':False,'date_format':'yyyy-MM-dd'})
    s=lib.inspect()['style']
    assert s['italic'] and not s['bold'] and s['format_class']=='java.text.SimpleDateFormat'
    assert lib.inspect('B1')=={**peer,'viewlet':lib.src}
    lib.change(cells.fr_set_cell_style,'A1',{'date_format':'yyyy-MM-dd'})
    assert len(lib.xml.findall('StyleList/Style'))==3


def test_display_switch_preserves_input(lib):
    for kind,options in [('html',{}),('image',{}),('formula',{'formula':'A2+1'}),('dictionary',CUSTOM),
                         ('currency',{'int_part':8,'deci_part':3}),('default',{})]:
        lib.change(cells.fr_set_cell_display,'A1',kind,options)
        info=lib.inspect()
        assert info['display']['kind']==kind and info['content']['text']=='标题'
        assert len(lib.xml.findall('.//Present'))==int(kind in ('formula','dictionary','currency'))
    assert lib.inspect()['properties']['gui']=={'showAsDefault':'true'}


def test_sort_interactions(lib):
    lib.change(cells.fr_set_cell_sort,'A2',[{'coord':'B2','order':'desc'},{'coord':'A2'}],header='B1',clickable=True)
    s=lib.inspect('A2')['sort']
    assert s['clickable'] and s['header']=='B1' and [r['order'] for r in s['rules']]==['desc','asc']
    links=cells.fr_inspect_cell_interactions(lib.src,'B2')
    assert links['references']==['A1','A2','D3'] and links['unlisted_cells']==['D3'] and links['referenced_by']==['A2']
    assert links['formula'].startswith('=A2')
    lib.change(cells.fr_set_cell_sort,'A2',[])
    assert not lib.inspect('A2')['sort']['rules'] and lib.xml.find('.//cellSortAttr') is None


@pytest.mark.parametrize('kind',widgets.WIDGETS)
def test_widget_types(lib,kind):
    lib.change(widgets.fr_set_cell_widget,'B2',kind,{'name':'control','description':'示例'})
    assert lib.inspect('B2')['widget']['type']==kind
    with pytest.raises(ValueError):
        lib.change(widgets.fr_set_cell_widget,'A2','text',{'name':'CONTROL'})
    with pytest.raises(ValueError):
        lib.change(widgets.fr_set_cell_widget,'B2','none')
    lib.change(widgets.fr_set_cell_widget,'B2','none',replace=True)
    assert lib.inspect('B2')['widget'] is None


def test_validators_and_event_preservation(lib):
    lib.change(widgets.fr_set_cell_widget,'B2','text',{'watermark':'编号'})
    root = lib.xml
    listener = XML.SubElement(root.find('.//Widget'), 'Listener', event='afteredit')
    XML.SubElement(listener, 'JavaScript', {'class':'com.fr.js.JavaScriptImpl'}).append(XML.fromstring('<Content>var done = true;</Content>'))
    lib.fixture_copy(root)
    lib.change(widgets.fr_set_widget_validation,'B2',{'required':True,'message':'填编号','regex':r'^\d{6}$'})
    lib.change(widgets.fr_set_cell_widget,'B2','text',{'description':'编号'})
    w=lib.inspect('B2')['widget']
    assert cells.fr_inspect_cell_interactions(lib.src,'B2')['widget']['events']==['afteredit']
    assert lib.xml.findtext('.//Widget/Listener/JavaScript/Content')=='var done = true;'
    assert w['required'] and w['regex']==r'^\d{6}$' and w['watermark']=='编号' and w['message']=='填编号'
    lib.change(widgets.fr_set_widget_validation,'B2',{'required':False,'regex':None})
    assert lib.inspect('B2')['widget']['regex'] is None and not lib.inspect('B2')['widget']['required']
    with pytest.raises(ValueError):
        lib.change(widgets.fr_set_widget_validation,'B2',{'regex':'['})
    lib.change(widgets.fr_set_cell_widget,'B2','number',replace=True)
    lib.change(widgets.fr_set_widget_validation,'B2',{'min':0,'max':9,'allow_negative':False,'decimal_places':2})
    assert lib.inspect('B2')['widget']['number']['maxDecimalLength']=='2'
    for invalid in [{'min':10},{'decimal_places':-1},{'allow_negative':1},{'regex':'.*'}]:
        with pytest.raises(ValueError):
            lib.change(widgets.fr_set_widget_validation,'B2',invalid)


def test_dictionary_and_rename(lib):
    lib.dataset()
    lib.change(widgets.fr_set_cell_widget,'B1','tree_combo',{'full_path':True,'leaf_only':True})
    lib.change(widgets.fr_set_widget_dictionary,'B1',{'levels':[TABLE,TABLE]})
    lib.change(widgets.fr_set_cell_widget,'A2','combo')
    lib.change(widgets.fr_set_widget_dictionary,'A2',{'formula':'value("ds", 2, 1, B1)'})
    lib.change(cells.fr_set_cell_display,'B2','dictionary',TABLE)
    lib.change(rules.fr_manage_cell_conditions,'B2',[{'op':'add','name':'条件','spec':{
        'when':{'formula':'=ds.金额>0'},'actions':{'bg':'#000000'}}}])
    lib.change(datasets.fr_rename_dataset,'ds','新表')
    assert [x['dataset'] for x in lib.inspect('B1')['widget']['levels']]==['新表','新表']
    assert lib.inspect('B2')['display']['dictionary']['dataset']=='新表'
    assert lib.inspect('A2')['widget']['dictionary']['formula']=='=value("新表", 2, 1, B1)'
    assert lib.inspect('B2')['conditions'][0]['when']['formula']=='新表.金额>0'
    assert cells.fr_inspect_cell_interactions(lib.src,'A2')['datasets']==['新表']
    lib.change(widgets.fr_set_widget_dictionary,'B1',{'clear':True})
    assert not lib.inspect('B1')['widget']['levels']


def test_legacy_sort_and_dictionary_formulas_without_equals(lib):
    lib.dataset()
    lib.change(widgets.fr_set_cell_widget,'A2','combo')
    lib.change(widgets.fr_set_widget_dictionary,'A2',{'formula':'=A1'})
    root = lib.xml
    root.find('.//FormulaDict').text = 'value("ds",2,1,A1)'
    XML.SubElement(root.find('.//C[@c="0"][@r="1"]/Expand'), 'SortFormula').text='ds.金额'
    lib.fixture_copy(root)
    lib.change(datasets.fr_rename_dataset,'ds','明细')
    info = lib.inspect('A2')
    assert info['sort']['legacy_formula']=='明细.金额'
    assert info['widget']['dictionary']['formula']=='value("明细",2,1,A1)'
    assert cells.fr_inspect_cell_interactions(lib.src, 'A2')['datasets']==['明细']


@pytest.mark.parametrize('bad',[{}, {'items':[]},{'items':[{'key':'1','value':'x'},{'key':1,'value':'y'}]},
    {'formula':'='},{'clear':1},{'levels':[TABLE]},{**TABLE,'dataset':'missing'},{**TABLE,'key':'missing'},
    {**TABLE,'unknown':1}])
def test_bad_dictionary(lib,bad):
    lib.dataset()
    lib.change(widgets.fr_set_cell_widget,'A1','combo')
    with pytest.raises(ValueError):
        lib.change(widgets.fr_set_widget_dictionary,'A1',bad)


@pytest.mark.parametrize('tool,field,spec',[
    (rules.fr_manage_hyperlinks,'hyperlinks',{'type':'web','url':'https://example.org/'}),
    (rules.fr_manage_cell_conditions,'conditions',{'when':{'op':'<','value':0},'actions':{'hide_row':True}})])
def test_ordered_operations_are_atomic(lib,tool,field,spec):
    lib.change(tool,'A1',[{'op':'add','name':'first','spec':spec},{'op':'copy','name':'first','new_name':'second'},
               {'op':'move','name':'second','position':1},{'op':'rename','name':'first','new_name':'third'}])
    assert [i['name'] for i in lib.inspect()[field]]==['second','third']
    with pytest.raises(ValueError,match='同名'):
        lib.change(tool,'A1',[{'op':'delete','name':'second'},{'op':'add','name':'THIRD','spec':spec}])
    lib.change(tool,'A1',[{'op':'update','name':'second','spec':spec},{'op':'delete','name':'third'}])
    assert len(lib.inspect()[field])==1
    lib.change(tool,'A1',[{'op':'clear'}])
    assert lib.inspect()[field]==[]


def add_rule(spec):
    return [{'op':'add','name':'操作','spec':spec}]


def test_copy_script_uses_js_gate(lib):
    lib.change(rules.fr_manage_hyperlinks,'A1',add_rule({'type':'js','code':'var a = 2;'}))
    root = lib.xml
    root.find('.//JavaScript/Content').text = 'eval("1");'
    lib.fixture_copy(root)
    with pytest.raises(ValueError,match='J04'):
        lib.change(rules.fr_manage_hyperlinks,'A1',[{'op':'copy','name':'操作','new_name':'副本'}])


def test_links_and_js_gate(lib):
    lib.change(rules.fr_manage_hyperlinks,'A2',add_rule({'type':'report','reportlet':lib.src,'show_pi':False,
               'params':{'标识':'=B1','地区':'华东'},'target':'_dialog','width':640,'height':480,'dialog_title':'详情'}))
    info=cells.fr_inspect_cell_interactions(lib.src,'A2')
    link=info['hyperlinks'][0]
    assert link['local_target_exists'] and link['dialog_title']=='详情' and link['show_pi']=='false'
    assert link['features']['width']=='640' and info['references']==['B1'] and link['parameters'][1]['value']=='华东'
    lib.change(rules.fr_manage_hyperlinks,'A1',add_rule({'type':'js','code':'var a = [2];','params':{'p':'=B2'}}))
    assert lib.inspect()['hyperlinks'][0]['has_script']
    with pytest.raises(ValueError,match='J04'):
        lib.change(rules.fr_manage_hyperlinks,'B1',add_rule({'type':'js','code':'eval("1");'}))
    if shutil.which('node'):
        with pytest.raises(ValueError,match='J01'):
            lib.change(rules.fr_manage_hyperlinks,'B1',add_rule({'type':'js','code':'var x = ;'}))
    out=lib.change(rules.fr_manage_hyperlinks,'B1',add_rule({'type':'report','reportlet':'未部署.cpt'}))
    assert out['warnings'] and not cells.fr_inspect_cell_interactions(lib.src,'B1')['hyperlinks'][0]['local_target_exists']


def test_nested_conditions_and_actions(lib):
    when={'all':[{'op':'>=','value':1},{'any':[{'op':'!=','value':'甲'},{'formula':'=A1>0'}]}]}
    actions={'font':'宋体','size':88,'bold':True,'italic':True,'fg':'#EE0000','bg':'#DDDDDD',
             'hide_row':True,'column_width':12,'border':2,'border_color':'#000000'}
    lib.change(rules.fr_manage_cell_conditions,'B1',add_rule({'when':when,'actions':actions}))
    info=lib.inspect('B1')['conditions'][0]
    assert info['when']['items'][1]['join']=='0' and info['when']['items'][1]['when']['items'][1]['join']=='1'
    assert len(info['actions'])==5 and lib.xml.find('.//ColumnWidth').get('i')==str(12*38100)
    assert cells.fr_inspect_cell_interactions(lib.src,'B1')['references']==['A1']


def test_images_copy_order_and_delete(lib):
    Image.new('RGBA',(80,20),(10,42,99,130)).save(lib.root/'样例.png')
    Image.new('RGB',(20,15),'red').save(lib.root/'新.jpg')
    lib.change(floats.fr_add_float_element,'注释','text',{'text':'备注]','style':{'italic':True}})
    lib.change(floats.fr_add_float_element,'图片','image',{'image_path':'样例.png','position':1})
    raw=lib.xml.findtext('.//IM').strip()
    assert raw.endswith('~')
    image=zlib.decompress(base64.a85decode(raw[:-1].replace(']A',']')),-15)
    with Image.open(BytesIO(image)) as im:
        assert im.size==(80,20) and im.getpixel((0,0))==(10,42,99,130)
    lib.change(floats.fr_edit_float_element,'图片',{'new_name':'徽标','position':2,'width':100,'x':1.5,'image_path':'新.jpg'})
    lib.change(floats.fr_add_float_element,'副本','copy',{'source_name':'注释','position':1,'style_idx':0})
    out=floats.fr_list_float_elements(lib.src)['elements']
    assert [e['name'] for e in out]==['副本','注释','徽标'] and out[0]['text']=='备注]'
    assert out[2]['position']==3 and out[2]['width']==100 and out[2]['x']==1.5
    with pytest.raises(ValueError):
        lib.change(floats.fr_edit_float_element,'副本',{'new_name':'注释'})
    with pytest.raises(ValueError):
        lib.change(floats.fr_delete_float_element,'未定义')
    lib.change(floats.fr_delete_float_element,'徽标')
    assert floats.fr_list_float_elements(lib.src)['count']==2


def test_charts_from_cell_and_float(lib):
    with pytest.raises(ValueError,match='数据集'):
        lib.change(floats.fr_add_float_element,'chart','chart',{'source_coord':'A4'})
    lib.dataset()
    lib.change(floats.fr_add_float_element,'chart','chart',{'source_coord':'A4','binding':{'category':'类别'}})
    lib.change(floats.fr_add_float_element,'chart2','chart',{'source_name':'chart'})
    lib.change(floats.fr_edit_float_element,'chart2',{'binding':{'dataset':'ds','series':'地区','values':['金额']}})
    out=floats.fr_list_float_elements(lib.src)['elements']
    assert [c['bindings'][0]['series'] for c in out]==['类别','地区']
    assert lib.xml.find('.//C/O/OneValueCDDefinition/CategoryName').get('value')=='地区'
    with pytest.raises(ValueError):
        lib.change(floats.fr_edit_float_element,'chart',{'binding':{'index':0.1,'category':'金额'}})


def test_other_sheet_and_block(lib):
    lib.change(cells.fr_set_cell_style,'A1',{'bold':True},sheet='分块',block=0,output_viewlet='另存/分块.cpt')
    assert lib.inspect('A1',sheet='分块')['style']['bold'] and not lib.inspect()['style']['bold']
    with pytest.raises(ValueError):
        lib.inspect(sheet='分块',block=1)
    with pytest.raises(ValueError):
        lib.inspect(sheet='不存在')


@pytest.mark.parametrize('tool,args',[
    (cells.fr_set_cell_properties,('A0',{'expand':'none'})),
    (cells.fr_set_cell_properties,('A999999999999',{'multiple':1})),
    (cells.fr_set_cell_properties,('A1',{'left_parent':'A1'})),
    (cells.fr_set_cell_properties,('B2',{'top_parent':'F9'})),
    (cells.fr_set_cell_properties,('A1',{'print_zero':'true'})),
    (cells.fr_set_cell_properties,('A1',{'expand':'diagonal'})),
    (cells.fr_set_cell_properties,('A1',{'tooltip':12})),
    (cells.fr_set_cell_style,('D2',{'size':70})),
    (cells.fr_set_cell_style,('A1',{'date_format':'yyyy','format':'int'})),
    (cells.fr_set_cell_style,('A1',{'borders':{'left':{'style':14}}})),
    (cells.fr_set_cell_style,('A1',{'valign':None})),
    (cells.fr_set_cell_style,('A1',{'bold':1})),
    (cells.fr_set_cell_style,('A1',{'fg':'#00112233'})),
    (cells.fr_set_cell_style,('A1',{'made_up':True})),
    (cells.fr_set_cell_display,('B2','html',{'ignored':1})),
    (cells.fr_set_cell_display,('B2','formula',{'formula':'='})),
    (cells.fr_set_cell_sort,('A2',[{'coord':'A2'},{'coord':'a2'}])),
    (cells.fr_set_cell_sort,('A2',[{'coord':'G8'}])),
    (cells.fr_set_cell_sort,('A2',[{'coord':'A2','order':'random'}])),
    (cells.fr_set_cell_sort,('A2',[],None,True)),
    (rules.fr_manage_hyperlinks,('B1',add_rule({'type':'web','url':'file:///tmp'}))),
    (rules.fr_manage_hyperlinks,('B1',add_rule({'type':'web','url':'https://example.org/','dialog_title':'无效'}))),
    (rules.fr_manage_hyperlinks,('B1',add_rule({'type':'report','reportlet':'../outside.cpt'}))),
    (rules.fr_manage_hyperlinks,('B1',add_rule({'type':'web','url':'https://example.org/','target':'_dialog','dialog_title':'无效'}))),
    (rules.fr_manage_cell_conditions,('A1',add_rule({'when':{'all':[]},'actions':{'bold':True}}))),
    (rules.fr_manage_cell_conditions,('A1',add_rule({'when':{'op':'=','value':1},'actions':{'hide_row':True,'row_height':5}}))),
    (widgets.fr_set_cell_widget,('A2','button',{'max_files':5})),
    (widgets.fr_set_widget_validation,('A2',{'required':True})),
    (floats.fr_add_float_element,('a','text',{'text':'x','position':2})),
    (floats.fr_add_float_element,('a','image',{'image_path':'../other.png'})),
    (floats.fr_add_float_element,('a','copy',{'source_name':'missing'})),
    (floats.fr_add_float_element,('a','chart',{'source_name':'c','source_block':0})),
    (floats.fr_add_float_element,('a','text',{'text':'x','width':0})),
])
def test_reject_invalid_without_writing(lib,tool,args):
    with pytest.raises(ValueError):
        lib.change(tool,*args)


def test_paths_and_merge_conflicts(lib):
    for target in ('../escape.cpt','test.frm','测试.cpt','',str(lib.root.parent/'abs.cpt')):
        with pytest.raises((ValueError,FileExistsError)):
            lib.change(cells.fr_set_cell_style,'A1',{'italic':True},output_viewlet=target)
    assert not (lib.root.parent/'escape.cpt').exists() and not (lib.root.parent/'abs.cpt').exists()
    with pytest.raises(ValueError):
        cells.fr_inspect_cell_properties('../other.cpt','A1')
    (lib.root/'overlap.cpt').write_text(BASE.replace('<C c="0" r="3">','<C c="3" r="0"/><C c="0" r="3">'),encoding='utf8')
    lib.src='overlap.cpt'
    with pytest.raises(ValueError, match='C02'):
        lib.change(cells.fr_set_cell_style,'A1',{'italic':True})
