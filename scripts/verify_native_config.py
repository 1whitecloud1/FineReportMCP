"""Read synthetic native objects only, in a temporary home; do not execute SQL or preview."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from lxml import etree as XML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from finereport_mcp.config import Settings
from finereport_mcp.datasets import fr_create_dataset
from finereport_mcp.chart_model import PROFILES
from finereport_mcp.chart_tools import fr_create_chart
from finereport_mcp.storage import parse_xml
from finereport_mcp.writeback_tools import fr_set_writeback, fr_manage_submit_events


def fixture(folder):
    with (folder/'test.cpt').open('xb') as f:
        f.write(b'<WorkBook xmlVersion="20211223"><TableDataMap/><Report class="com.fr.report.worksheet.WorkSheet" name="test"><CellElementList>'
                b'<C c="0" r="0"><O>North</O></C><C c="1" r="0"><O t="N">20</O></C>'
                b'</CellElementList></Report></WorkBook>')
    src=fr_create_dataset('test.cpt', 'sales', 'embedded', {
        'columns':['area',{'name':'amount','type':'int'},{'name':'cost','type':'int'}],
        'rows':[['East',10,2],['West',15,7],['East',20,8]],
    })['output_viewlet']
    for kind in PROFILES:
        data={'dataset':'sales','category':'area',
              'values':['amount','cost'] if kind in ('combo','dual_axis') else ['amount']}
        result=fr_create_chart(src,'B3',kind,data,title='Native '+kind,output_viewlet=kind+'.cpt')
        assert result['ok'], result
        obj=parse_xml((folder/result['output_viewlet']).read_bytes()).find(".//C/O[@t='CC']")
        with (folder/(kind+'.xml')).open('xb') as f:
            f.write(XML.tostring(obj,encoding='utf8',with_tail=False))


    for name,data in (
        ('single',dict(dataset='sales',category='area',series='cost',values=['amount'],aggregation='average')),
        ('by-cell',dict(source='cells',category='A1',values=['B1']))):
        chart=fr_create_chart(src,'B3','line',data,output_viewlet=name+'.cpt')
        assert chart['ok'],chart

    catalog=[dict(connection='Demo',table='orders',columns=['id','area'],primary_key=['id'])]
    config=dict(connection='Demo',table='orders',fields=[dict(column='id',cell='B1'),
                dict(column='area',cell='A1')],keys=['id'])
    modes=['insert','update','delete','intelligent']
    sheets=[dict(sheet='test',submitters=[dict(config,name=m,mode=m) for m in modes],
                 validators=[dict(name='positive',cell='B1',operator='>',value=0,message='Positive only')])]
    wb=fr_set_writeback(src,sheets,catalog,output_viewlet='writeback.cpt')
    assert wb['ok'],wb
    event=fr_manage_submit_events('writeback.cpt','test','insert',
        dict(action='add',name='after',job=dict(config,mode='insert')),catalog,output_viewlet='event.cpt')
    assert event['ok'],event
    attr=parse_xml((folder/'event.cpt').read_bytes()).find('Report/ReportWriteAttr')
    with (folder/'writeback.xml').open('xb') as f:
        f.write(XML.tostring(attr,encoding='utf8',with_tail=False))

    # Read formulas and key mappings without starting an FR application or running a job.
    book=parse_xml((folder/src).read_bytes())
    parameter=XML.SubElement(XML.SubElement(book,'ReportParameterAttr'),'Parameter')
    XML.SubElement(parameter,'Attributes',name='area')
    detail=XML.SubElement(book,'Report',{'class':'com.fr.report.worksheet.WorkSheet','name':'detail'})
    XML.SubElement(detail,'CellElementList')
    with (folder/'two.cpt').open('xb') as f:
        f.write(XML.tostring(book,encoding='utf8'))
    line=dict(config,name='detail',mode='insert',fields=[
        dict(column='id',master_cell=dict(sheet='test',cell='B1')),
        dict(column='area',parameter='area')])
    duo=[dict(sheet='test',submitters=[dict(config,name='header',mode='insert')]),
         dict(sheet='detail',submitters=[line])]
    rel=fr_set_writeback('two.cpt',duo,catalog,output_viewlet='relation.cpt')
    assert rel['ok'],rel


def main():
    home=Settings.load().fr_home
    if not home:
        raise SystemExit('native_reader=not_verified: missing FR_HOME')
    lib=home/'webapps/webroot/WEB-INF/lib/*'
    java=home/'jre/bin/java.exe'
    with tempfile.TemporaryDirectory(prefix='fr-native-config-') as tmp:
        folder=Path(tmp)
        os.environ.update(FR_HOME=tmp,FR_REPORTLETS_DIR=tmp,FR_BASE_URL='offline://not-authorized',
                          FR_MCP_ENV_FILE=str(folder/'no.env'))
        fixture(folder)
        subprocess.run(['javac','--release','8','-Xlint:-options','-encoding','UTF-8','-proc:none','-cp',str(lib),
                       '-d',tmp,str(ROOT/'scripts/CheckNativeConfig.java')],cwd=tmp,check=True,timeout=75)
        subprocess.run([str(java),'-Djava.awt.headless=true','-Dfile.encoding=UTF-8','-Duser.home='+tmp,
                       '-Djava.io.tmpdir='+tmp,'-cp',os.pathsep.join(['.',str(lib),str(home/'lib/*'),str(home/'jre/lib/tools.jar')]),'CheckNativeConfig'],
                       cwd=tmp,check=True,timeout=90)


if __name__=='__main__':
    main()
