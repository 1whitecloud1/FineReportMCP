"""Read local synthetic workbooks or --installed demo copies in FR 11's JRE. No backend/DB access."""
import argparse
from hashlib import sha256
from verify_native_structure import run_reader
from finereport_mcp import param_tools as p, server


def fixture(folder,installed=None):
    def checked(result):
        assert result['ok'], result
        return result['output_viewlet']

    with (folder/'seed.cpt').open('xb') as f:
        f.write(b"""<WorkBook xmlVersion="20211223"><TableDataMap>
        <TableData class="com.fr.data.impl.DBTableData" name="area"><Query>SELECT id,label FROM areas WHERE id IS NOT NULL</Query></TableData>
        <TableData class="com.fr.data.impl.DBTableData" name="province"><Query>SELECT id,label FROM provinces WHERE area IN ('${area}') AND id IS NOT NULL</Query></TableData>
        <TableData class="com.fr.data.impl.DBTableData" name="city"><Query>SELECT id,label FROM cities WHERE province IN ('${province}') AND id IS NOT NULL</Query></TableData>
        </TableDataMap><Report name="Data" class="com.fr.report.worksheet.WorkSheet"><CellElementList>
        <C c="0" r="0"><O>A</O></C></CellElementList></Report></WorkBook>""")
    if installed is None:
        first=checked(p.fr_add_param_widget('seed.cpt','p_ids','checkbox_group',dict(
            default=['001','002'],columns=14,return_format={'is_array':False})))
    else:
        first=checked(server.fr_upsert_param('scores.cpt','p_ids',['001','002']))
    checked(server.fr_upsert_param(first,'p_ids',widget_type='combo_checkbox',layers=['widget'],
                                   output_viewlet='converted.cpt'))
    arr=checked(p.fr_add_param_widget('seed.cpt','arr','combo_checkbox',dict(default=['A','B'])))
    second=checked(p.fr_add_param_widget(arr,'custom','combo_checkbox',dict(
        return_format={'is_array':False,'delimiter':'||','start':'(','end':')'})))
    checked(p.fr_edit_param_widget(second,'custom',{'default':['A,B','C']},output_viewlet='edited.cpt'))
    levels=[dict(name=n,dataset=n,key='id',value='label',widget_type='combo_checkbox',
                 return_format={'is_array':False,'delimiter':"','"},default=['AA','BB'])
            for n in ('area','province','city')]
    if installed is not None:
        levels=[dict(name=n,dataset=d+'选项',key='货主'+d,value='货主'+d,default=['AA','BB'])
                for n,d in zip(('area','province','city'),('地区','省份','城市'))]
    checked(p.fr_set_param_linkage('seed.cpt' if installed is None else 'explicit.cpt',
                                   levels,output_viewlet='cascade.cpt'))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    which=parser.add_mutually_exclusive_group()
    which.add_argument('--installed',action='store_true',help='Read complete demo templates')
    which.add_argument('--installed-panels',action='store_true',help='Only test each actual parameter panel in a detached workbook')
    args=parser.parse_args()
    if args.installed or args.installed_panels:
        from smoke_param_compat import prepare, Settings
        installations=Settings.load().reportlets_dir
        hashes={}
        def copies(folder):
            hashes.update(prepare(installations,folder))
            fixture(folder,True)
            if args.installed_panels:
                from finereport_mcp.storage import parse_xml,dump_xml
                from lxml import etree as X
                (folder/'panel-only.flag').touch(exist_ok=False)
                for filename in ('converted.cpt','cascade.cpt'):
                    # Do not load unrelated report renderer providers in this panel-specific test.
                    src=folder/filename
                    saved=folder/('full-'+filename)
                    src.rename(saved)
                    data=parse_xml(saved.read_bytes())
                    target=X.Element('WorkBook',xmlVersion='20211223')
                    target.append(data.find('TableDataMap'))
                    target.append(data.find('ReportParameterAttr'))
                    with src.open('xb') as f:
                        f.write(dump_xml(target))
        try:
            run_reader(copies,'CheckNativeParamReturns')
        finally:
            assert all(sha256(p.read_bytes()).hexdigest()==h for p,h in hashes.items())
        print(('Installed panels ONLY' if args.installed_panels else 'Full installed copies')+
              ': scores, explicit-query demo OK; original hashes unchanged')
    else:
        run_reader(fixture,'CheckNativeParamReturns')
