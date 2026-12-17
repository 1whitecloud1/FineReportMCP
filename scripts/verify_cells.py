"""Exercise cell codecs in a throwaway workspace with FineReport's own readers."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from lxml import etree as XML
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from finereport_mcp import cells, cell_widgets, cell_rules, floats, datasets
from finereport_mcp.config import Settings
from finereport_mcp.storage import parse_xml


def fixtures(folder):
    src = 'base.cpt'
    (folder / src).write_bytes(b'<WorkBook><TableDataMap/><Report name="test"><CellElementList/></Report></WorkBook>')

    def edit(fn, *args, **kwargs):
        nonlocal src
        before = (folder / src).read_bytes()
        result = fn(src, *args, **kwargs)
        assert result['ok'] and result['output_viewlet'] != src and (folder / src).read_bytes() == before
        src = result['output_viewlet']
        return parse_xml((folder / src).read_bytes())

    def save(name, node):
        (folder / (name + '.xml')).write_bytes(XML.tostring(node, encoding='utf-8', with_tail=False))

    edit(datasets.fr_create_dataset, 'ds', 'embedded', {'columns':['id','label'], 'rows':[['1','甲']]})
    for i, kind in enumerate(cell_widgets.WIDGETS, 1):
        options = {'text':{'watermark':'输入'}, 'file':{'max_files':3}, 'button':{'label':'按钮'},
                   'tree':{'leaf_only':True,'full_path':True}}.get(kind, {})
        address = 'A' + str(i)
        root = edit(cell_widgets.fr_set_cell_widget, address, kind, dict(options, name=kind))
        if kind not in ('checkbox', 'button'):
            rules = {'required':True, 'message':'必填'}
            if kind in ('text', 'textarea'):
                rules['regex'] = '^[0-9]{6}$'
            if kind == 'number':
                rules.update(min=1.5, max=99, decimal_places=2, integer_digits=4, allow_negative=False)
            root = edit(cell_widgets.fr_set_widget_validation, address, rules)
        table = {'dataset':'ds', 'key':'id', 'value':'label'}
        custom = {'items':[{'key':'1','value':'甲'}]}
        if kind in cell_widgets.CHOICE:
            d = {'combo':table, 'radio':custom, 'tree':{'levels':[table,table]},
                 'tree_combo':{'levels':[table]}}.get(kind, custom)
            root = edit(cell_widgets.fr_set_widget_dictionary, address, d)
        save(kind, root.find(f".//C[@r='{i-1}']/Widget"))
    root = edit(cell_widgets.fr_set_widget_dictionary, 'A8', {'formula':'=A1'})
    save('formula-dict',root.find(".//C[@r='7']/Widget/Dictionary"))
    root = edit(cells.fr_set_cell_style, 'B2', {'fg':'#123456','bold':True, 'italic':True, 'underline':True,
                 'date_format':'yyyy-MM-dd', 'borders':{'bottom':{'style':2,'color':'#654321'}}})
    save('style',root.find('StyleList/Style'))
    root = edit(cells.fr_set_cell_properties, 'B2', {'expand':'horizontal', 'left_parent':'A2', 'top_parent':'none',
                'vertical_stretch':False,'horizontal_stretch':True,'multiple':3, 'tooltip':'提示', 'adjust':'height',
                'print_zero':False,'hide_overflow':True,'page_before':True})
    for tag in ('Expand','CellGUIAttr','CellPageAttr'):
        save(tag, root.find(".//C[@c='1']/"+tag))
    for kind, opts in [('formula', {'formula':'=A2+1'}), ('dictionary',custom), ('currency',{})]:
        root = edit(cells.fr_set_cell_display, 'B2', kind, opts)
        save('show-'+kind, root.find('.//Present'))
    for kind in ('html', 'image', 'default'):
        root = edit(cells.fr_set_cell_display, 'B2', kind)
        save('gui-'+kind,root.find(".//C[@c='1']/CellGUIAttr"))
    links = [{'type':'report','reportlet':'base.cpt','target':'_dialog','width':600,'dialog_title':'详情','params':{'p':'=A1'}},
             {'type':'web','url':'https://example.org/','target':'_dialog','width':750}, {'type':'js','code':'var x = [1];'}]
    root = edit(cell_rules.fr_manage_hyperlinks, 'B2', [{'op':'add','name':s['type'],'spec':s} for s in links])
    save('links',root.find('.//NameJavaScriptGroup'))
    rules = [{'op':op, 'value':2} for op in ('=','!=','>','>=','<','<=')]
    rules.extend([{'all':[rules[2],{'op':'<','value':4}]}, {'any':[rules[2],rules[4]]}])
    actions = {'fg':'#123456','bg':'#eeeeee','row_height':20,'hide_column':True, 'border':1}
    root = edit(cell_rules.fr_manage_cell_conditions, 'B2', [{'op':'add','name':str(i), 'spec':{
        'when':when,'actions':actions}} for i,when in enumerate(rules)])
    for i, node in enumerate(root.findall('.//Highlight')):
        save('rule'+str(i),node)
    root = edit(cell_rules.fr_manage_cell_conditions, 'B2', [{'op':'add', 'name':'公式', 'spec':{
        'when':{'formula':'=A1>0'}, 'actions':{'bold':True, 'italic':True, 'fg':'#234567'}}}])
    save('rule-formula', root.findall('.//Highlight')[-1])
    Image.new('RGBA', (31, 17), (25, 126, 75, 255)).save(folder / '图.png')
    edit(floats.fr_add_float_element, 'photo', 'image', {'image_path':'图.png','width':31})
    root = edit(floats.fr_add_float_element, 'note', 'text', {'text':'中文]文本', 'position':1})
    for node in root.findall('Report/FloatElementList/*'):
        save(node.find('FloatElementName').get('name'), node)


def main():
    home = Settings.load().fr_home
    lib = str(home / 'webapps/webroot/WEB-INF/lib/*')
    with tempfile.TemporaryDirectory() as tmp:
        os.environ['FR_REPORTLETS_DIR'] = tmp
        fixtures(Path(tmp))
        subprocess.run(['javac','--release','8','-encoding','UTF-8','-proc:none','-cp',lib,'-d',tmp,
                        str(ROOT/'scripts/CheckNativeCells.java')],check=True,cwd=tmp,timeout=45)
        subprocess.run([str(home/'jre/bin/java.exe'),'-Djava.awt.headless=true','-Dfile.encoding=UTF-8',
                        '-cp','.'+os.pathsep+lib,'CheckNativeCells'],check=True,cwd=tmp,timeout=60)


if __name__ == '__main__':
    main()
