"""Use only private CPT copies, no installed environment, preview or DB."""
from copy import deepcopy

from lxml import etree as XML
import pytest

from finereport_mcp import column_tools as c
from finereport_mcp.data_columns import canonical_xml
from finereport_mcp.datasets import fr_check_dataset_dependencies
from finereport_mcp.storage import parse_xml


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv('FR_HOME', str(tmp_path))
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(tmp_path))
    monkeypatch.setenv('FR_BASE_URL', 'offline://not-authorized')
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path/'no.env'))
    with (tmp_path/'source.cpt').open('xb') as fp:
        fp.write('''<WorkBook><TableDataMap>
          <TableData name="ds"><ColumnNames>地区,,.,,销售额,,.,,日期</ColumnNames></TableData>
          <TableData name="other"><ColumnNames>城市,,.,,销售额</ColumnNames></TableData>
        </TableDataMap>
        <ReportParameterAttr><Parameter><Attributes name="area"/><O>East</O></Parameter></ReportParameterAttr>
        <Report name="数据"><CellElementList>
          <C c="0" r="0"><O t="DSColumn"><Attributes dsName="other" columnName="城市"/><Complex/><RG class="com.fr.report.cell.cellattr.core.group.FunctionGrouper"/><Parameters/></O><Expand dir="0"/></C>
          <C c="1" r="0"><O t="DSColumn"><Attributes dsName="ds" columnName="销售额"/>
            <Complex reselect="true"/><RG class="com.fr.report.cell.cellattr.core.group.SummaryGrouper">
            <FN>com.fr.data.util.function.AverageFunction</FN></RG><Parameters/>
            <Condition class="com.fr.data.condition.CommonCondition"><CNUMBER>0</CNUMBER><CNAME>地区</CNAME><Compare op="0"><O>East</O></Compare></Condition>
            <Result>$$$</Result><SelectCount count="3"/>
            <cellSortAttr><sortExpressions><cellSortExpression sortRule="降序" sortArea="日期"/></sortExpressions></cellSortAttr>
            <Vendor keep="1">  preserve  </Vendor>
          </O><Expand leftParentDefault="false" left="A1" dir="0"/></C>
          <C c="2" r="0"><O t="XMLable" class="com.fr.base.Formula"><Attributes>=B1+1</Attributes></O><Expand/></C>
          <C c="3" r="0"><O>标题</O><Expand/></C>
        </CellElementList></Report>
        <Report name="分块"><Block><CellElementList><C c="0" r="0"><Expand/></C></CellElementList></Block></Report>
        </WorkBook>'''.encode('utf-8'))
    return tmp_path


def read(name='source.cpt', **kw):
    return c.fr_inspect_data_column(name, 'B1', **kw)['data_column']


def element(folder, name, path=''):
    return parse_xml((folder / name).read_bytes()).find("Report/CellElementList/C[@c='1']" + path)


def test_inspect_ownership_and_read_only_extensions(folder):
    obj = read()
    assert (obj['dataset'], obj['column'], obj['mode'], obj['aggregation']) == ('ds','销售额','summary','average')
    assert obj['filter']['value'] == 'East' and obj['filter']['column_index'] == 0
    assert obj['parents']['left'] == 'A1' and obj['parents']['up'] == 'default'
    assert obj['sort']['rules'] == [{'column': '日期', 'order': 'desc'}]
    assert obj['result_filter'] == {'kind': 'top', 'count': 3}
    assert any(x['path'].endswith('Vendor') and x['read_only'] for x in obj['raw_extensions'])
    assert not list(folder.glob('*_v*.cpt'))


def test_filter_only_then_aggregation_only(folder):
    old = (folder / 'source.cpt').read_bytes()
    a = c.fr_set_data_filter('source.cpt','B1',[
        {'column':'地区','operator':'=','parameter':'area'},
        {'column':'销售额','operator':'>','value':10}], logic='and')
    assert a['ok'], a
    first = a['output_viewlet']
    assert a['validation']['preview'] == 'not_verified' and a['validation']['passed']
    assert read(first)['filter']['conditions'][0]['parameter']=='area'
    before, after = (element(folder, name) for name in ('source.cpt', first))
    for path in ('O/RG','O/cellSortAttr','O/Parameters','O/Complex','O/Result','O/SelectCount','O/Vendor','Expand'):
        assert canonical_xml(before.find(path)) == canonical_xml(after.find(path))
    b = c.fr_set_data_column(first, 'B1', {'aggregation':'count'})
    assert b['ok'], b
    last = b['output_viewlet']
    assert read(last)['aggregation']=='count'
    for path in ('O/Condition','O/cellSortAttr','Expand','O/Vendor'):
        assert canonical_xml(after.find(path)) == canonical_xml(element(folder,last,'/'+path))
    assert (folder / 'source.cpt').read_bytes() == old


@pytest.mark.parametrize('term', [
    {'column':'地区','operator':'=','value':'  A]B  '},
    {'column':'地区','operator':'=','value':''},
    {'column':'销售额','operator':'<=','value':1.25},
    {'column':'销售额','operator':'!=','value':False},
    {'column':'地区','operator':'=','parent':'A1'},
    {'column':'地区','operator':'=','related':{'dataset':'other','column':'城市'}},
    {'column':'地区','operator':'=','parameter':'area'},
    {'column':'地区','operator':'=','value_formula':'IF(LEN($area)=0,nofilter,$area)'},
    {'formula':'LEN(地区)>0 && 销售额>=2'},
    {'formula':'IF(地区="SQL(text)",销售额,0)>0'},
    {'logic':'or','conditions':[{'formula':'销售额>1'}, {'column':'地区','operator':'=','value':'East'}]},
])
def test_condition_semantic_roundtrip(folder,term):
    r = c.fr_set_data_filter('source.cpt','B1',[term])
    assert r['ok'], r
    path = r['output_viewlet']
    ast = read(path)['filter']
    for k,v in term.items():
        if k != 'conditions':
            assert ast[k]==v
    same = c.fr_set_data_filter(path,'B1',[ast])
    assert same['ok'], same
    assert canonical_xml(element(folder,path,'/O/Condition')) == canonical_xml(
        element(folder,same['output_viewlet'],'/O/Condition'))


@pytest.mark.parametrize('spec', [
    {'conditions':[{'column':'缺列','operator':'=','value':'x'}]},
    {'conditions':[{'column':'地区','operator':'=','parameter':'missing'}]},
    {'conditions':[{'column':'地区','operator':'=','parent':'Z8'}]},
    {'conditions':[{'column':'地区','operator':'=','parent':'B1'}]},
    {'conditions':[{'column':'地区','operator':'=','related':{'dataset':'other','column':'不存在'}}]},
    {'conditions':[{'column':'地区','operator':'=','value':2,'parameter':'area'}]},
    {'conditions':[{'formula':'SQL("db","select * from users")'}]},
    {'conditions':[{'formula':'销售额 > 0; DROP TABLE t'}]},
    {'conditions':[{'formula':'if((销售额 > 0'}]},
    {'conditions':[{'formula':'missing>1'}]},
    {'conditions':[{'formula':'$'+'{area}'}]},
    {'conditions':[{'xml':'<Condition/>'}]},
    {'sort':{'rules':[{'column':'wrong', 'order':'desc'}]}},
    {'result_filter':{'kind':'top','count':True}},
    {'mode':'list','aggregation':'sum'}, {'left_parent':'B1'}, {'raw_extensions':[]},
    {'column':'invalid'}, {'dataset':'other'}, {'logic':'or'},
])
def test_invalid_requests_do_not_publish(folder,spec):
    r = c.fr_set_data_column('source.cpt','B1',spec,output_viewlet='bad.cpt')
    assert not r['ok'] and r['status']=='blocked' and 'output_viewlet' not in r, r
    assert sorted(p.name for p in folder.iterdir())==['source.cpt']


def test_unknown_predicate_is_not_silently_replaced(folder):
    raw = (folder/'source.cpt').read_bytes().replace(b'<Compare op="0">',b'<Compare op="0" vendor="x">')
    with (folder/'legacy.cpt').open('xb') as f:
        f.write(raw)
    obj = read('legacy.cpt')
    assert obj['raw_extensions'] and not obj['filter']['editable']
    blocked = c.fr_set_data_filter('legacy.cpt','B1',[],output_viewlet='bad.cpt')
    assert not blocked['ok'] and not (folder/'bad.cpt').exists()
    ok = c.fr_set_data_column('legacy.cpt','B1',{'aggregation':'min'})
    assert ok['ok'] and read(ok['output_viewlet'])['aggregation']=='min'
    assert element(folder,ok['output_viewlet'],'/O/Condition/Compare').get('vendor')=='x'


def test_multisheet_batch_dry_run_and_rollback(folder):
    ops = [{'coord':'B1','changes':{'aggregation':'max'}}, {'sheet':'分块','block':0,'coord':'A1',
           'changes':{'dataset':'ds','column':'地区','mode':'group'}}]
    original = deepcopy(ops)
    dry = c.fr_manage_data_column_batch('source.cpt',ops,dry_run=True,output_viewlet='out.cpt')
    assert dry['ok'] and len(dry['impact'])==2 and 'output_viewlet' not in dry
    assert not (folder/'out.cpt').exists()
    bad = c.fr_manage_data_column_batch('source.cpt',ops+[{'coord':'C1','changes':{'column':'地区'}}],
                                        output_viewlet='out.cpt')
    assert not bad['ok'] and not (folder/'out.cpt').exists()
    assert not c.fr_manage_data_column_batch('source.cpt',ops+ops,output_viewlet='out.cpt')['ok']
    done = c.fr_manage_data_column_batch('source.cpt',ops,output_viewlet='out.cpt')
    assert done['ok'] and done['impact']==dry['impact'] and ops==original
    assert read('out.cpt')['aggregation']=='max'
    assert c.fr_inspect_data_column('out.cpt','A1',sheet='分块')['data_column']['column']=='地区'
    old = (folder/'out.cpt').read_bytes()
    assert not c.fr_manage_data_column_batch('source.cpt',ops,output_viewlet='out.cpt')['ok']
    assert (folder/'out.cpt').read_bytes()==old
    assert not c.fr_manage_data_column_batch('source.cpt',ops,output_viewlet='../outside.cpt')['ok']
    assert not (folder.parent/'outside.cpt').exists()


def test_custom_group_sort_and_result_are_independent(folder):
    group = {'mode':'custom','groups':[{'display':'东部','conditions':[
        {'column':'地区','operator':'=','value':'East'}]}],'other':'together','other_display':'其他'}
    a = c.fr_set_data_group('source.cpt','B1',group)
    assert a['ok'], a
    b = c.fr_set_data_sort(a['output_viewlet'],'B1',[{'column':'销售额','order':'asc'},{'column':'日期','order':'desc'}])
    assert b['ok'], b
    d = c.fr_set_data_sort(b['output_viewlet'],'B1',[{'coord':'A1','order':'desc'}],stage='expanded',header='D1',clickable=True)
    assert d['ok'], d
    assert b['validation']['sort_runtime'] == d['validation']['sort_runtime'] == 'not_verified'
    assert any('排序' in msg for msg in b['warnings'])
    k = c.fr_set_result_filter(d['output_viewlet'],'B1',{'kind':'top','count':8})
    assert k['ok'], k
    obj = read(k['output_viewlet'])
    assert obj['group']['groups'][0]['display']=='东部'
    assert [i['column'] for i in obj['sort']['rules']]==['销售额','日期']
    assert obj['expanded_sort']['rules'][0]['coord']=='A1' and obj['expanded_sort']['clickable']
    assert obj['result_filter']['count']==8 and obj['result_formula']=='$$$'
    deps = fr_check_dataset_dependencies(k['output_viewlet'],'ds')['datasets'][0]['column_dependencies']
    assert {'sort','group','filter','binding'} <= {r['role'] for r in deps}


@pytest.mark.parametrize('selection', [
    {'kind':'all'}, {'kind':'bottom','count':2}, {'kind':'odd'}, {'kind':'even'},
    {'kind':'serial','indices':[1,3,8]}, {'kind':'top','count_formula':'=1+2'},
])
def test_selection_independent_of_value_expression(folder,selection):
    result = c.fr_set_result_filter('source.cpt','B1',selection)
    assert result['ok'], result
    model = read(result['output_viewlet'])
    assert model['result_filter']==selection and model['result_formula']=='$$$'


def test_mixed_ast_and_parameter_defaults(folder):
    group = {'type':'list','logic':'mixed','joins':['or','or','and'],'conditions':[
        {'column':'地区','operator':'=','parameter':'area','default_formula':'IF(1=1,"East","West")'},
        {'column':'地区','operator':'=','parameter':'area','legacy_formula':True,'default_formula':'"East"'},
        {'column':'销售额','operator':'>=','value':1}]}
    result = c.fr_set_data_filter('source.cpt','B1',[group])
    assert result['ok'], result
    tree = read(result['output_viewlet'])['filter']
    assert tree['joins']==group['joins'] and tree['logic']=='mixed'
    assert tree['conditions'][0]['default_formula']==group['conditions'][0]['default_formula']
    assert tree['conditions'][1]['legacy_formula']
    group['conditions'][1]['default_formula']='SQL("x","select 1")'
    bad = c.fr_set_data_filter('source.cpt','B1',[group],output_viewlet='bad.cpt')
    assert not bad['ok'] and not (folder/'bad.cpt').exists()


@pytest.mark.parametrize('term', [
    {'column':'地区','column_index':2,'operator':'=','value':'East'},
    {'column':'销售额','operator':'=','value':float('nan')},
    {'column':'销售额','operator':'>','value':2**70},
    {'column':'地区','operator':'=','parameter':'area','default':1,'default_formula':'1+1'},
    {'column':'地区','operator':'=','related':{'dataset':'other','column':'城市','xml':'bad'}},
    {'formula':'OPENURL("https://example.invalid")'},
    {'formula':'IF(地区="East",2)'}, {'formula':'1 /* bad */ + 2'},
    {'formula':'"East" missing'}, {'formula':'$missing=1'}, {'formula':'B1=1'},
    {'conditions':[{'formula':'1=1'}],'logic':'wrong'},
    {'conditions':[{'formula':'1=1'}]*257},
])
def test_reject_incomplete_or_unbounded_ast(folder,term):
    r = c.fr_set_data_filter('source.cpt','B1',[term],output_viewlet='bad.cpt')
    assert not r['ok'] and 'output_viewlet' not in r and not (folder/'bad.cpt').exists()


def test_formula_and_related_dependencies(folder):
    result = c.fr_set_data_filter('source.cpt','B1', [
        {'formula':'LEN(地区)>1 && 销售额 > 1'},
        {'column':'地区','operator':'=','parent':'A1'},
        {'column':'地区','operator':'=','related':{'dataset':'other','column':'城市'}}])
    assert result['ok'], result
    deps = fr_check_dataset_dependencies(result['output_viewlet'])['datasets']
    assert any(r['role']=='filter' and r['column']=='销售额' for r in deps[0]['column_dependencies'])
    assert {'related','parent_filter'} <= {r['role'] for r in deps[1]['column_dependencies']}
    assert not any(r.get('column')=='East' for r in deps[0]['column_dependencies'])


@pytest.mark.parametrize('field', ['Condition','FN','Formula','Vendor','source'])
def test_batch_drift_is_rejected(folder,monkeypatch,field):
    source = folder/'source.cpt'
    prior = source.read_bytes()
    dump = c.dump_xml
    def faulty(root):
        if field == 'source':
            # Simulate an external editor on the disposable fixture only.
            with source.open('ab') as f:
                f.write(b'\n')
            return dump(root)
        obj = deepcopy(root)
        path = {'Condition':'.//Condition/CNAME','FN':'.//RG/FN',
                'Formula':".//O[@t='XMLable']/Attributes",'Vendor':'.//Vendor'}[field]
        obj.find(path).text = 'unrequested'
        return dump(obj)
    monkeypatch.setattr(c,'dump_xml',faulty)
    r = c.fr_set_result_filter('source.cpt','B1',{'kind':'even'},output_viewlet='new/bad.cpt')
    assert not r['ok'] and r['code']==('P002' if field=='source' else 'V001') and 'output_viewlet' not in r
    assert not (folder/'new').exists()
    if field != 'source':
        assert source.read_bytes()==prior


def test_batch_composition_and_source_pin(folder):
    ops = [{'coord':'B1','changes':{'aggregation':'sum'}}, {'coord':'B1','changes':{'conditions':[]}}]
    bad = c.fr_manage_data_column_batch('source.cpt',ops,expected_source_sha256='f'*64)
    assert bad['code']=='P002' and not bad['ok']
    preview = c.fr_manage_data_column_batch('source.cpt',ops,dry_run=True)
    assert len(preview['impact'])==1 and preview['ok']
    ok = c.fr_manage_data_column_batch('source.cpt',ops,expected_source_sha256=preview['source_sha256'])
    obj = read(ok['output_viewlet'])
    assert obj['aggregation']=='sum' and obj['filter'] is None and obj['parents']['left']=='A1'


def test_refuse_unsafe_sql_without_executing_it(folder):
    raw = (folder/'source.cpt').read_bytes().replace(b'<TableDataMap>',
        b'<TableDataMap><TableData name="hidden" class="com.fr.data.impl.DBTableData">'
        b'<Query>DELETE FROM never_execute</Query></TableData>')
    with (folder/'unsafe.cpt').open('xb') as out:
        out.write(raw)
    r = c.fr_set_data_column('unsafe.cpt','B1',{'aggregation':'sum'},output_viewlet='bad.cpt')
    assert not r['ok'] and not r['validation']['sql_gates'][0]['passed'] and not (folder/'bad.cpt').exists()


def test_scope_guard_rejects_writer_side_effects(folder,monkeypatch):
    from finereport_mcp import column_edits
    original = column_edits.merge_grouping
    def faulty(node,*args,**kwargs):
        old = original(node,*args,**kwargs)
        node.find('Condition/CNAME').text = 'bad'
        return old
    monkeypatch.setattr(column_edits,'merge_grouping',faulty)
    r = c.fr_set_data_column('source.cpt','B1',{'aggregation':'sum'},output_viewlet='bad.cpt')
    assert not r['ok'] and r['code']=='V001' and not (folder/'bad.cpt').exists()


def test_legacy_grid_and_advanced_tool_both_guard_sort_references(folder):
    from finereport_mcp.config import Settings
    from finereport_mcp.grid_engine import edit_cpt_grid
    root = parse_xml((folder / 'source.cpt').read_bytes())
    # Only the advanced sort key is missing in the proposed target projection.
    o = root.find("Report/CellElementList/C[@c='1']/O")
    for tag in ('Vendor', 'Condition'):
        o.remove(o.find(tag))
    src, dst = folder / 'sort.cpt', folder / 'unsafe.cpt'
    with src.open('xb') as f:
        f.write(XML.tostring(root, encoding='utf8'))
    advanced = c.fr_set_data_column(src.name, 'B1', {'dataset': 'other'}, output_viewlet=dst.name)
    assert advanced['code'] == 'D002'
    assert [(ref['role'], ref['column']) for ref in advanced['conflicts']] == [('sort', '日期')]
    assert not dst.exists()
    with pytest.raises(ValueError, match='D002.*日期'):
        edit_cpt_grid(src, dst, [{'op':'set_cell','coord':'B1','ds_col':'other.销售额'}],
                      settings=Settings.load())
    assert not dst.exists()
