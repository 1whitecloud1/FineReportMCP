"""Compile a headless compatibility check against the locally installed FineReport libraries."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

from openpyxl import Workbook
from lxml import etree as XML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from finereport_mcp.config import Settings
from finereport_mcp.datasets import fr_create_dataset, fr_copy_dataset


def main():
    home = Settings.load().fr_home
    lib = home / 'webapps/webroot/WEB-INF/lib/*'
    java = home / 'jre/bin/java.exe'
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        os.environ.update(FR_REPORTLETS_DIR=tmp, FR_HOME=tmp, FR_BASE_URL='offline://not-authorized',
                          FR_MCP_ENV_FILE=str(folder/'no.env'))
        base = 'test.cpt'
        (folder/base).write_bytes(b'<WorkBook><TableDataMap/><Report><CellElementList/></Report></WorkBook>')
        x = Workbook()
        x.active.append(['id'])
        x.save(folder/'data.xlsx')
        x.close()
        specs = {
            'embedded': {'columns': ['城市', {'name':'编码','type':'int'}, {'name':'开','type':'boolean'}, {'name':'值','type':'double'}],
                         'rows': [[f'中文\t数据\n{i}',i,i%2==0,i+0.25] for i in range(60)]},
            'union': {'sources':['embedded','other']},
            'tree': {'source':'embedded', 'id_field':'编码','parent_field':'城市'},
            'relation': {'sources':['embedded','other'], 'conditions':['=1=1',None]},
            'excel': {'file_path':'data.xlsx'},
            'procedure': {'database_name':'Example','sql':'{call demo(?)}','params':[{'name':'area','type':12,'direction':'in','default':'A'}]},
            'program': {'class_name':'example.Demo'},
            'sql': {'sql':'SELECT id FROM sales WHERE id>0'}
        }
        for name, spec in specs.items():
            base = fr_create_dataset(base, name, name, spec)['output_viewlet']
            if name == 'embedded':
                base = fr_copy_dataset(base,base,'embedded','other')['output_viewlet']
        types = ['long', 'float', 'decimal', 'bigint', 'date', 'datetime', 'timestamp']
        values = ['123456789123', 1.5, '123.456789123', '123456789123456789123',
                  '2026-12-15', '2026-12-15 08:01:02', '2026-12-15 08:01:02']
        base = fr_create_dataset(base, 'types', 'embedded', {
            'columns': [{'name': k, 'type': k} for k in types], 'rows': [values]})['output_viewlet']
        for node in XML.parse(str(folder/base), XML.XMLParser(strip_cdata=False)).findall('TableDataMap/TableData'):
            (folder/(node.get('name')+'.xml')).write_bytes(XML.tostring(node, encoding='utf-8'))
        subprocess.run(['javac','--release','8','-encoding','UTF-8','-proc:none','-cp',str(lib),'-d',tmp,
                        str(ROOT/'scripts/CheckNative.java')],check=True,cwd=tmp,timeout=45)
        subprocess.run([str(java),'-Djava.awt.headless=true','-Dfile.encoding=UTF-8',
                        '-Duser.home='+tmp,'-Djava.io.tmpdir='+tmp,'-cp','.'+os.pathsep+str(lib),'CheckNative'],
                       check=True,cwd=tmp,timeout=45)


if __name__ == '__main__':
    main()

