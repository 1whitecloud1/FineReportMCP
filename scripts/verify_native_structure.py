"""Native XML readers on synthetic templates in a temporary, offline home. No preview or database."""
import os
from pathlib import Path
import sys
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'.venv/Lib/site-packages')]
from finereport_mcp.config import Settings
from finereport_mcp.datasets import fr_create_dataset
from finereport_mcp.fvs import Board
from finereport_mcp.fvs_tools import fr_add_fvs_widget, fr_create_blank_fvs, fr_manage_fvs_pages
from finereport_mcp.sheet_tools import fr_insert_columns, fr_manage_sheets
from finereport_mcp.param_tools import fr_add_param_widget, fr_set_param_linkage


def fixture(folder):
    def checked(result):
        assert result['ok'],result
        return result['output_viewlet']
    with (folder/'seed.cpt').open('xb') as f:
        f.write(b'''<WorkBook xmlVersion="20211223"><TableDataMap>
        <TableData class="com.fr.data.impl.DBTableData" name="province"><Query>SELECT id,label FROM provinces WHERE id IS NOT NULL</Query></TableData>
        <TableData class="com.fr.data.impl.DBTableData" name="city"><Parameters><Parameter><Attributes name="province"/><O>JS</O></Parameter></Parameters>
        <Query><![CDATA[SELECT id,label FROM cities WHERE province_id='${province}' AND id IS NOT NULL]]></Query></TableData>
        <TableData class="com.fr.data.impl.DBTableData" name="district"><Parameters><Parameter><Attributes name="city"/><O>NJ</O></Parameter></Parameters>
        <Query><![CDATA[SELECT id,label FROM districts WHERE city_id='${city}' AND id IS NOT NULL]]></Query></TableData>
        </TableDataMap><Report name="Data" class="com.fr.report.worksheet.WorkSheet"><CellElementList>
        <C c="0" r="0"><O>A</O></C></CellElementList></Report></WorkBook>''')
    levels=[dict(name=n,dataset=n,key='id',value='label',default=v)
            for n,v in [('province','JS'),('city','NJ'),('district','XL')]]
    src='seed.cpt'
    static=dict(items=[dict(key='A',value='A'),dict(key='B',value='B')])
    for name,t,opts in [
        ('txt','text',dict(default='ABC',allow_blank=False)),('num','number',dict(default=12)),
        ('day','date',dict(default='2026-12-16',date_format='yyyy-MM-dd')),
        ('multi','combo_checkbox',dict(default=['A','B'],dictionary=static)),
        ('drop','tree_combo',dict(dictionary={'levels':[static,static]})),
        ('view','tree',dict(dictionary={'levels':[static,static]})),
        ('radio','radio',dict(dictionary=static)),('check','checkbox',dict(default=True)),
        ('group','button_group',dict(dictionary=static,columns=3)),
        ('buttons','checkbox_group',dict(dictionary=static,default=['A','B'])),
    ]:
        src=checked(fr_add_param_widget(src,name,t,opts))
    src=checked(fr_set_param_linkage(src,levels,output_viewlet='panel.cpt'))
    src=checked(fr_insert_columns(src,1))
    src=checked(fr_manage_sheets(src,'copy',sheet='Data',name='Detail'))
    src=checked(fr_manage_sheets(src,'rename',sheet='Data',name='Renamed'))
    checked(fr_manage_sheets(src,'reorder',order=['Detail','Renamed'],output_viewlet='sheets.cpt'))

    src=checked(fr_create_blank_fvs('board.fvs'))
    src=fr_create_dataset(src,'sales','embedded',dict(columns=['area',{'name':'amount','type':'int'}],
                                                        rows=[['A',1],['B',2]]))['output_viewlet']
    src=checked(fr_add_fvs_widget(src,'chart','Totals',dict(chart_type='column',title='Native chart',
                                     data=dict(dataset='sales',category='area',values=['amount']))))
    src=checked(fr_add_fvs_widget(src,'indicator','KPI',dict(title='Sales',
                                     data=dict(dataset='sales',category='area',values=['amount']))))
    src=checked(fr_add_fvs_widget(src,'table','Table',dict(rows=[['Region','Sales'],['East',42]])))
    src=checked(fr_manage_fvs_pages(src,'copy',name='Review'))
    board=Board(folder/src)
    with (folder/'editor.xml').open('xb') as file:
        file.write(board.read('editor.tpl'))
    with (folder/'store.json').open('xb') as file:
        file.write(board.read('store.json'))
    tables=sorted(k for k in board.names if k.endswith('.ec'))
    assert len(tables)==2
    for i,key in enumerate(tables):
        with (folder/('table%d.xml'%i)).open('xb') as file:
            file.write(board.read(key))
    files=sorted(k for k in board.names if k.endswith('.chart'))
    assert len(files)==4
    for label in ('chart','kpi'):
        group=[board.read(key) for key in files if (b'KPIElectronChart' in board.read(key))==(label=='kpi')]
        assert len(group)==2
        for i,payload in enumerate(group):
            with (folder/(label+str(i)+'.xml')).open('xb') as file:
                file.write(payload)


def run_reader(fixture,checker='CheckNativeStructure'):
    home=Settings.load().fr_home
    if not home:
        raise SystemExit('native_reader=not_verified: missing FR_HOME')
    lib=home/'webapps/webroot/WEB-INF/lib/*'
    java=home/'jre/bin/java.exe'
    plugins=list((home/'webapps/webroot/WEB-INF/plugins').glob('plugin-com.fr.plugin.wysiwyg.v11-*'))
    plugin_test=len(plugins)==1
    classpath=[str(lib)]+([str(plugins[0]/'*')] if plugin_test else [])
    with tempfile.TemporaryDirectory(prefix='fr-native-structure-') as tmp:
        folder=Path(tmp)
        os.environ.update(FR_HOME=tmp,FR_REPORTLETS_DIR=tmp,FR_BASE_URL='offline://not-authorized',
                          FR_MCP_ENV_FILE=str(folder/'no.env'))
        fixture(folder)
        subprocess.run(['javac','--release','8','-Xlint:-options','-encoding','UTF-8','-proc:none','-cp',os.pathsep.join(classpath),
                       '-d',tmp,str(ROOT/'scripts/CheckNativeStructure.java'),
                        *([str(ROOT/'scripts'/(checker+'.java'))] if checker!='CheckNativeStructure' else [])],cwd=tmp,check=True,timeout=75)
        subprocess.run([str(java),'-Djava.awt.headless=true','-Dfile.encoding=UTF-8','-Duser.home='+tmp,
                       '-Djava.io.tmpdir='+tmp,'-cp',os.pathsep.join(['.',*classpath,str(home/'lib/*'),str(home/'server/lib/servlet-api.jar'),str(home/'jre/lib/tools.jar')]),
                       checker,'kpi' if plugin_test else 'base'],
                       cwd=tmp,check=True,timeout=90)


if __name__=='__main__':
    run_reader(fixture)