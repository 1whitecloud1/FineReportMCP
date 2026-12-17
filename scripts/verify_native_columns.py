"""Read synthetic column fragments using local FineReport jars. No Web, SQL or login."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from lxml import etree as XML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from finereport_mcp.config import Settings
from finereport_mcp.datasets import fr_create_dataset
from finereport_mcp.column_tools import fr_set_data_column
from finereport_mcp.storage import parse_xml


def fixture(folder):
    with (folder / 'test.cpt').open('xb') as f:
        f.write(b'<WorkBook><TableDataMap/><ReportParameterAttr><Parameter><Attributes name="area"/>'
                b'<O>East</O></Parameter></ReportParameterAttr><Report name="test"><CellElementList/>'
                b'</Report></WorkBook>')
    src = fr_create_dataset('test.cpt', 'sales', 'embedded', {
        'columns': ['region', {'name': 'amount', 'type': 'int'}],
        'rows': [['East', 10], ['West', 15], ['East', 20], ['North', 40]],
    })['output_viewlet']
    with (folder / 'table.xml').open('xb') as f:
        f.write(XML.tostring(parse_xml((folder / src).read_bytes()).find('TableDataMap/TableData'),
                              encoding='utf8', with_tail=False))
    base = fr_set_data_column(src, 'A1', {'dataset':'sales','column':'region','mode':'group'})
    assert base['ok'], base
    src = base['output_viewlet']
    original = (folder / src).read_bytes()
    def generate(name, **kwargs):
        spec = dict(dataset='sales', column='amount')
        spec.update(kwargs)
        result = fr_set_data_column(src, 'B1', spec)
        assert result['ok'] and (folder/src).read_bytes() == original, result
        root = parse_xml((folder/result['output_viewlet']).read_bytes())
        node = root.find("Report/CellElementList/C[@c='1']/O")
        with (folder / (name + '.xml')).open('xb') as stream:
            stream.write(XML.tostring(node, encoding='utf8', with_tail=False))

        if name == 'value-formula':
            operand = node.find('Condition/Compare/O')
            assert operand.get('t') == 'XMLable' and operand.get('class') == 'com.fr.base.Formula'
            with (folder / 'formula-operand.xml').open('xb') as target:
                target.write(XML.tostring(operand, encoding='utf8', with_tail=False))
    east = {'column':'region','operator':'=','value':'East'}
    generate('all')
    generate('east', conditions=[east])
    generate('empty', conditions=[dict(east,value='missing')])
    generate('and', conditions=[east,{'column':'amount','operator':'>','value':12}])
    generate('or', conditions=[east,dict(east,value='West')], logic='or')
    generate('formula', conditions=[{'formula':'LEN(region)>0'}])
    generate('parent', conditions=[{'column':'region','operator':'=','parent':'A1'}])
    generate('related', conditions=[{'column':'region','operator':'=','related':{'dataset':'sales','column':'region'}}])
    generate('parameter', conditions=[{'column':'region','operator':'=','parameter':'area'}])
    generate('value-formula', conditions=[{'column':'amount','operator':'>','value_formula':'10+2'}])
    generate('custom', group={'mode':'custom','groups':[{'display':'east','conditions':[east]}],
                              'other':'together','other_display':'other','more':True,'force':True})
    generate('computed', group={'mode':'formula','formula':'ROUND($$$,0)'})
    for fun in ('sum','count','average','min','max'):
        generate(fun, mode='summary', aggregation=fun, conditions=[east])
    for select in ({'kind':'top','count':2},{'kind':'bottom','count':2},
                   {'kind':'odd'},{'kind':'even'},{'kind':'serial','indices':[1,3]}):
        generate(select['kind'],result_filter=select)
    generate('ascending', sort={'rules':[{'formula':'amount','order':'asc'}]})
    generate('descending', sort={'rules':[{'formula':'amount','order':'desc'}]})
    generate('multi', sort={'rules':[{'column':'region','order':'asc'},{'column':'amount','order':'desc'}]})


def main():
    home = Settings.load().fr_home
    if not home:
        raise SystemExit('native_reader=not_verified: missing FR_HOME')
    lib = home / 'webapps/webroot/WEB-INF/lib/*'
    java = home / 'jre/bin/java.exe'
    with tempfile.TemporaryDirectory(prefix='fr-native-columns-') as tmp:
        folder = Path(tmp)
        os.environ['FR_REPORTLETS_DIR'] = tmp
        fixture(folder)
        subprocess.run(['javac', '--release', '8', '-encoding', 'UTF-8', '-proc:none',
                        '-cp', str(lib), '-d', tmp, str(ROOT / 'scripts/CheckNativeColumns.java')],
                       cwd=tmp, check=True, timeout=60)
        subprocess.run([str(java), '-Djava.awt.headless=true', '-Dfile.encoding=UTF-8',
                        '-Duser.home=' + tmp, '-Djava.io.tmpdir=' + tmp,
                        '-cp', '.' + os.pathsep + str(lib), 'CheckNativeColumns'],
                       cwd=tmp, check=True, timeout=60)


if __name__ == '__main__':
    main()
