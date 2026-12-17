"""Dataset tests use a private reportlets folder and a generated demo database."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
from zipfile import ZipFile

from lxml import etree as XML
from openpyxl import Workbook
import pytest

from finereport_mcp import datasets as ds
from finereport_mcp.dataset_io import _formula
from finereport_mcp.fvs import Board
from finereport_mcp.storage import parse_xml
from finereport_mcp.tabular import read_rows
from finereport_mcp.server import fr_validate_template


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path/'reportlets'
    root.mkdir()
    monkeypatch.setenv('FR_HOME', str(tmp_path))
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(root))
    monkeypatch.setenv('FR_EXCEL_DIR', str(tmp_path/'imports'))
    monkeypatch.setenv('FR_DEMO_DB', str(tmp_path/'demo.db'))
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path/'missing.env'))
    with closing(sqlite3.connect(tmp_path/'demo.db')) as db:
        db.executescript('''CREATE TABLE 销量(地区 TEXT,数量 INTEGER);
        INSERT INTO 销量 VALUES ('华东', 4), ('华南', 7);
        CREATE TABLE 预算(地区 TEXT,金额 INTEGER);
        INSERT INTO 预算 VALUES ('华东', 111);''')
    (root/'base.cpt').write_bytes(b'<WorkBook><Report name="sheet"><CellElementList/></Report></WorkBook>')
    (root/'target.frm').write_bytes(b'<Form><TableDataMap/></Form>')
    return root


def build(name='组织', columns=None, rows=None, file='base.cpt'):
    spec = {'columns': columns or ['部门', '上级'], 'rows': [['a',None],['b','a']] if rows is None else rows}
    return ds.fr_create_dataset(file, name, 'embedded', spec)['output_viewlet']


def test_existing_native_codec_and_preservation(library):
    node = parse_xml(r'''<TableData><ColumnNames>c1,,.,,c2,,.,,c3,,.,,c4,,.,,c5</ColumnNames>
    <ColumnTypes>java.lang.String,java.lang.Integer,java.lang.String,java.lang.Double,java.lang.Boolean</ColumnTypes>
    <RowData><![CDATA[92mFH:/]A9A:?FAfiWR]A"`d3@dS0^V#WEbs`$47LT$CmW#M)iPS!!~
]]></RowData></TableData>''')
    assert read_rows(node) == [['a\tb\nc', '42', '\n', '3.14', 'true'],[None,None,'  x  ',None,'false']]
    node.find('RowData').text='bad'
    with pytest.raises(ValueError):
        read_rows(node)
    node.find('ColumnNames').text='bad'
    with pytest.raises(ValueError, match='数量不符'):
        read_rows(node)


def test_embedded_edit_types_and_atomic_output(library):
    columns = ['城市', {'name':'金额','type':'decimal'}, {'name':'日期','type':'date'}, {'name':'有效','type':'boolean'}]
    data = [['南\n京\t市', '123456789.123456', '2026-12-15', True]]
    src = build('数据', columns, data)
    old = (library/src).read_bytes()
    assert ds.fr_preview_dataset(src,'数据')['rows'][0] == dict(zip(['城市','金额','日期','有效'],data[0]))
    ops = [{'op':'insert_row','row':1,'values':['苏州',1,None,False]}, {'op':'delete_row','row':2},
           {'op':'set_row','row':1,'values':{'城市':'上海','金额':'5.53'}},
           {'op':'add_column','name':'ID','type':'int','default':1}, {'op':'rename_column','column':'有效','name':'状态'},
           {'op':'set_cell','column':'状态','row':1,'value':True}, {'op':'delete_column','column':'日期'}]
    revised = ds.fr_edit_embedded_data(src,'数据',ops)['output_viewlet']
    assert ds.fr_preview_dataset(revised,'数据')['rows']==[{'城市':'上海','金额':'5.53','状态':True,'ID':1}]
    assert (library/src).read_bytes()==old
    with pytest.raises(ValueError):
        ds.fr_edit_embedded_data(src,'数据',ops+[{'op':'set_cell','row':1,'column':'ID','value':'x'}], 'bad.cpt')
    assert not (library/'bad.cpt').exists()
    with pytest.raises(ValueError):
        ds.fr_edit_embedded_data(src,'数据',[{'op':'delete_row','row':0}])
    empty = ds.fr_edit_embedded_data(src,'数据',[{'op':'replace_rows','rows':[]}])['output_viewlet']
    assert ds.fr_preview_dataset(empty,'数据')['rows']==[]


def test_sql_parameters_guards_and_join(library):
    spec = {'sql': "SELECT 地区,数量 FROM 销量 WHERE 地区='${area}'", 'params':[{'name':'area','default':'华东'}]}
    first = ds.fr_create_dataset('base.cpt','a','sql',spec)['output_viewlet']
    assert ds.fr_preview_dataset(first,'a')['rows'][0]['数量']==4
    assert ds.fr_preview_dataset(first,'a',{'area':'华南'})['rows'][0]['数量']==7
    report = ds.fr_inspect_dataset(first,'a',True)
    assert report['parameters']==[{'name':'area','default':'华东'}] and report['result_columns']==['地区','数量']
    for sql in ['SELECT * FROM 销量','DELETE FROM 销量 WHERE 数量>0']:
        with pytest.raises(ValueError):
            ds.fr_update_dataset(first,'a',{'sql':sql},'bad.cpt')
    assert not (library/'bad.cpt').exists()
    second = ds.fr_update_dataset(first,'a',{'sql':'SELECT 地区,数量 FROM 销量 WHERE 数量>0','params':[]})['output_viewlet']
    third = ds.fr_create_dataset(second,'b','sql',{'sql':'SELECT 地区,金额 FROM 预算 WHERE 金额>0'})['output_viewlet']
    for join, count in [('left',2),('inner',1)]:
        out=ds.fr_create_relation_dataset(third,'结合',['a','b'],join_type=join,left_key='地区',right_key='地区')
        assert out['mode']=='sql_join'
        assert ds.fr_preview_dataset(out['output_viewlet'],'结合')['row_count']==count
    demo=ds.fr_create_dataset(third,'测试样本','example',{'table':'销量','limit':1})['output_viewlet']
    assert ds.fr_preview_dataset(demo,'测试样本')['rows']==[{'地区':'华东','数量':4}]


def test_tree_union_copy_delete(library):
    first=build()
    second=build('分部',rows=[['c','a']],file=first)
    third=ds.fr_create_relation_dataset(second,'合并',['组织','分部'])['output_viewlet']
    assert ds.fr_preview_dataset(third,'合并')['row_count']==3
    tree=ds.fr_create_tree_dataset(third,'树','合并','部门','上级')['output_viewlet']
    assert ds.fr_preview_dataset(tree,'树')['rows'][2]['__parent']=='a'
    assert ds.fr_delete_dataset(tree,'合并')['blocked_by_dependencies']
    assert ds.fr_check_dataset_dependencies(tree)['unused_candidates']==['树']
    with pytest.raises(ValueError):
        ds.fr_copy_dataset(tree,'target.frm','树',include_dependencies=False)
    with pytest.raises(ValueError):
        ds.fr_update_dataset(tree,'合并',{'sources':['树','分部']})
    with pytest.raises(ValueError):
        ds.fr_edit_embedded_data(tree,'组织',[{'op':'delete_column','column':'上级'}])
    copied=ds.fr_copy_dataset(tree,'target.frm','树',new_name='组织树')
    assert copied['copied']==['组织','分部','合并','组织树']
    assert ds.fr_preview_dataset(copied['output_viewlet'],'组织树')['row_count']==3
    changed=ds.fr_rename_dataset(tree,'组织','总公司')['output_viewlet']
    assert ds.fr_inspect_dataset(changed,'合并')['sources']==['总公司','分部']
    out=ds.fr_delete_dataset(tree,'树')['output_viewlet']
    assert ds.fr_list_datasets(out)['count']==3
    with pytest.raises(FileExistsError):
        ds.fr_delete_dataset(tree,'树',out)
    with pytest.raises(ValueError):
        ds.fr_rename_dataset(tree,'树','合并')
    with pytest.raises(ValueError):
        ds.fr_rename_dataset(tree,'树','树2','other.fvs')


def test_rename_does_not_change_literals(library):
    text='=IF(A1="sales",value("sales", "sales"),sales.select(数量))+sales2.sum(数量)'
    revised,n=_formula(text,'sales','数据')
    assert n==2 and revised=='=IF(A1="sales",value("数据", "sales"),数据.select(数量))+sales2.sum(数量)'
    src=library/'refs.cpt'
    src.write_text(f'''<WorkBook><TableDataMap><TableData name="sales" class="com.fr.data.impl.DBTableData">
    <Query><![CDATA[SELECT x FROM sales WHERE x>0]]></Query></TableData></TableDataMap>
    <Report name="明细"><CellElementList><C c="0" r="0"><O t="DSColumn"><Attributes dsName="sales" columnName="x"/></O></C>
    <C c="1" r="0"><O class="com.fr.base.Formula"><Attributes><![CDATA[{text}]]></Attributes></O></C>
    <C c="2" r="0"><O><![CDATA[sales]]></O></C></CellElementList></Report>
    <InnerWidget><WidgetName name="sales"/><DBDictAttr tableName="sales"/></InnerWidget></WorkBook>''',encoding='utf8')
    dst=ds.fr_rename_dataset('refs.cpt','sales','数据')
    assert dst['updated_count']==3
    root=parse_xml((library/dst['output_viewlet']).read_bytes())
    assert root.find('.//DBDictAttr').get('tableName')=='数据'
    assert root.find('.//WidgetName').get('name')=='sales'
    assert root.find('.//Query').text=='SELECT x FROM sales WHERE x>0'
    assert root.find(".//C[@c='2']/O").text=='sales'
    assert root.find(".//C[@c='1']/O/Attributes").text==revised


def test_fvs_rename_all_resources_and_nested_scope(library):
    chart='<Chart><TableData><Name>sales</Name></TableData></Chart>'
    sheet='<WorkBook><TableDataMap><TableData name="sales"/></TableDataMap><Attributes dsName="sales"/></WorkBook>'
    store={'stories':[{'id':'p','widgets':[{'id':'w','name':'sales','type':'d-chart','widgetType':'chart',
            'props':{'stringChartCollection':chart,'dataDictionaryConfig':{'datasetName':'sales'},'formula':'=sales.select(x)'}}]}]}
    root=XML.fromstring(b'<Duchamp><TableDataMap><TableData name="sales" class="com.fr.data.impl.DBTableData"/></TableDataMap></Duchamp>')
    XML.SubElement(root,'DuchampTemplateAttr',store=json.dumps(store))
    with ZipFile(library/'src.fvs','w') as z:
        z.writestr('editor.tpl',XML.tostring(root))
        z.writestr('store.json',json.dumps(store))
        z.writestr('graph.chart',chart)
        z.writestr('part.ec','<Cell><Attributes dsName="sales"/></Cell>')
        z.writestr('nested.cpt',sheet)
        z.writestr('precomputeAttributes.json','{"dataSet":"sales"}')
    assert ds.fr_delete_dataset('src.fvs','sales')['blocked_by_dependencies']
    result=ds.fr_rename_dataset('src.fvs','sales','销售')
    assert result['updated_count']==6 and result['warnings']
    b=Board(library/result['output_viewlet'])
    assert b.validate()['passed'] and b.read('nested.cpt').decode()==sheet
    widget=b.pages[0]['widgets'][0]
    assert widget['name']=='sales' and '销售' in widget['props']['stringChartCollection']
    assert '销售' in b.read('graph.chart').decode() and '销售' in b.read('part.ec').decode()
    assert json.loads(b.read('precomputeAttributes.json'))=={'dataSet':'销售'}


def test_excel_link_and_import_paths(library):
    path=library/'数据.xlsx'
    def save(value):
        x=Workbook()
        x.active.append(['类型','数量'])
        x.active.append(['a',value])
        other=x.create_sheet('明细')
        other.append(['记录','时间'])
        other.append([42,datetime(2026,12,15,8,0)])
        x.save(path)
        x.close()
    save(3)
    link=ds.fr_import_excel('base.cpt','链接','数据.xlsx','link')['output_viewlet']
    snapshot=ds.fr_import_excel(link,'快照','数据.xlsx')['output_viewlet']
    save(5)
    assert ds.fr_preview_dataset(snapshot,'链接')['rows'][0]['数量']==5
    assert ds.fr_preview_dataset(snapshot,'快照')['rows'][0]['数量']==3
    folder=library.parent/'imports'
    folder.mkdir()
    external=folder/path.name
    external.write_bytes(path.read_bytes())
    picked=ds.fr_import_excel(snapshot,'明细',str(external),sheet='明细')['output_viewlet']
    assert ds.fr_preview_dataset(picked,'明细')['rows'][0]['时间']=='2026-12-15 08:00:00'
    for file in ['../imports/数据.xlsx',str(external),'base.cpt']:
        with pytest.raises(ValueError):
            ds.fr_import_excel(snapshot,'违规',file,'link')


def test_server_snapshot_filters_metadata_only(library):
    path=library.parent/'webapps/webroot/WEB-INF/embed/finedb'
    path.mkdir(parents=True)
    (path/'db.script').write_text(r'''INSERT INTO FINE_CONF_CLASSNAME VALUES('TableDataConfig.tableDatas.\u90e8\u95e8','com.fr.data.impl.DBTableData')
INSERT INTO FINE_CONF_ENTITY VALUES('TableDataConfig.tableDatas','\u90e8\u95e8,,staff')
INSERT INTO FINE_CONF_ENTITY VALUES('TableDataConfig.tableDatas.staff.query','PRIVATE')
''',encoding='utf8')
    assert ds.fr_list_server_datasets('部门')['datasets']==[{'name':'部门','class':'com.fr.data.impl.DBTableData'}]
    result=ds.fr_list_server_datasets()
    assert not result['live'] and result['count']==2 and 'PRIVATE' not in str(result)


def test_no_program_or_procedure_execution(library):
    p=ds.fr_create_dataset('base.cpt','过程','procedure',{'sql':'{call demo(?)}','params':[{'name':'id','type':4}]})['output_viewlet']
    p=ds.fr_create_dataset(p,'程序','program',{'class_name':'example.Data'})['output_viewlet']
    assert fr_validate_template(p)['passed']
    for name in ['程序','过程']:
        with pytest.raises(ValueError,match='不在本机执行'):
            ds.fr_preview_dataset(p,name)
    with pytest.raises(ValueError):
        ds.fr_update_dataset(p,'过程',{'sql':'CALL demo(?,?)'})
    with pytest.raises(ValueError):
        ds.fr_update_dataset(p,'过程',{'sql':'DELETE FROM x'})


def test_large_preview_is_bounded(library):
    p=build('示例',['支付单号'],[[str(i)] for i in range(90)])
    assert ds.fr_preview_dataset(p,'示例',limit=100)['row_count']==50
    with pytest.raises(ValueError):
        ds.fr_create_dataset(p,'重复','embedded',{'columns':['a','A'],'rows':[]})
    with pytest.raises(ValueError):
        ds.fr_create_dataset(p,'未知','embedded',{'columns':['a'],'wrong':[]})


@pytest.mark.parametrize('header', [['', '列1', '值'], ['计划', '计划', '计划_2']])
def test_legacy_column_positions_are_lossless(library, header):
    src = build('旧数据', ['a', 'b', 'c'], [['a', 'b', 'c']])
    old = library / src
    old.write_text(old.read_text(encoding='utf8').replace('a,,.,,b,,.,,c', ',,.,,'.join(header)), encoding='utf8')
    original = old.read_bytes()
    preview = ds.fr_preview_dataset(src, '旧数据')
    assert [c['name'] for c in preview['column_map']] == header
    assert [c['column'] for c in preview['column_map']] == [1, 2, 3]
    assert list(preview['rows'][0].values()) == ['a', 'b', 'c']
    assert preview['columns'][2] == header[2]
    for op in [{'op': 'set_cell', 'row': 1, 'column': header[0], 'value': 'x'},
               {'op': 'delete_column', 'column': 0},
               {'op': 'append_rows', 'rows': [{header[0]: 'x'}]}]:
        with pytest.raises(ValueError):
            ds.fr_edit_embedded_data(src, '旧数据', [op], 'bad.cpt')
    assert not (library / 'bad.cpt').exists()
    out = ds.fr_edit_embedded_data(src, '旧数据', [
        {'op': 'set_cell', 'row': 1, 'column': 2, 'value': '改'},
        {'op': 'append_rows', 'rows': [['d', 'e', 'f']]}])
    assert out['columns'] == header and old.read_bytes() == original
    saved = ds.fr_preview_dataset(out['output_viewlet'], '旧数据')
    assert [list(row.values()) for row in saved['rows']] == [['a', '改', 'c'], ['d', 'e', 'f']]
    repaired = ds.fr_edit_embedded_data(src, '旧数据', [{'op': 'rename_column', 'column': 1, 'name': '修正'}])
    assert repaired['columns'] == ['修正', *header[1:]]
    with pytest.raises(ValueError):
        build('新数据', header, [])


def test_column_count_mismatch_blocks_mutations(library):
    src = build('异常')
    path = library / src
    path.write_text(path.read_text(encoding='utf8').replace('部门,,.,,上级', '部门'), encoding='utf8')
    original = path.read_bytes()
    assert '数量不符' in ds.fr_inspect_dataset(src, '异常')['read_error']
    with pytest.raises(ValueError, match='数量不符'):
        ds.fr_update_dataset(src, '异常', {'columns': ['a', 'b'], 'rows': [['x', 'y']]}, 'bad.cpt')
    assert original == path.read_bytes() and not (library / 'bad.cpt').exists()


def test_excel_formulas_use_cached_values_only(library):
    book = Workbook()
    book.active.append(['部门', '数量'])
    book.active.append(['研发', '=1+2'])
    book.save(library / '公式.xlsx')
    book.close()
    for mode in ('link', 'embedded'):
        result = ds.fr_import_excel('base.cpt', '公式', '公式.xlsx', mode=mode)
        assert any('未缓存' in warning for warning in result['warnings'])
        preview = ds.fr_preview_dataset(result['output_viewlet'], '公式')
        assert preview['rows'] == [{'部门': '研发', '数量': None}]
        if mode == 'link':
            assert any('未缓存' in warning for warning in preview['warnings'])


def test_numeric_storage_types_read_by_native_designer(library):
    inputs = ['long', 'bigint', 'float', 'int']
    data = [['9223372036854775807', '123456789123456789123', 1.25, 7]]
    out = build('数值', [{'name': k, 'type': k} for k in inputs], data)
    info = ds.fr_inspect_dataset(out, '数值')
    assert [c['type'] for c in info['columns']] == ['decimal', 'decimal', 'double', 'int']
    assert list(ds.fr_preview_dataset(out, '数值')['rows'][0].values()) == data[0]
    with pytest.raises(ValueError):
        build('越界', [{'name': '大数', 'type': 'long'}], [[str(2**63)]])


def test_referenced_schema_and_sql_parameters(library):
    a = build()
    b = build('其他', file=a)
    combined = ds.fr_create_relation_dataset(b, '合并', ['组织', '其他'])['output_viewlet']
    with pytest.raises(ValueError, match='纵向合并'):
        ds.fr_edit_embedded_data(combined, '组织', [{'op': 'add_column', 'name': '位置'}])
    with pytest.raises(ValueError, match='已有引用'):
        ds.fr_update_dataset(combined, '组织', {'columns': ['部门', {'name': '上级', 'type': 'int'}]})
    src = ds.fr_create_dataset(a, '查询', 'sql', {'sql': 'SELECT 数量 FROM 销量 WHERE 数量>1'})['output_viewlet']
    sql = "SELECT 数量 FROM 销量 WHERE 地区='${area}'"
    with pytest.raises(ValueError, match='params'):
        ds.fr_update_dataset(src, '查询', {'sql': sql})
    result = ds.fr_update_dataset(src, '查询', {'sql': sql, 'params': ['area']})
    assert result['dataset']['parameters'][0]['name'] == 'area'


def test_cpt_column_impact_before_field_changes(library):
    """CNAME, sort and aggregate are column uses, not just dataset occurrences."""
    src = build('sales', ['amount', 'region', 'rank'], [['3', 'East', '1']])
    root = parse_xml((library / src).read_bytes())
    root.find('Report/CellElementList').append(parse_xml('''
    <C c="2" r="1"><O t="DSColumn">
      <Attributes dsName="sales" columnName="amount"/><Complex/>
      <RG class="com.fr.report.cell.cellattr.core.group.SummaryGrouper">
        <FN>com.fr.data.util.function.AverageFunction</FN>
      </RG><Parameters/>
      <Condition class="com.fr.data.condition.CommonCondition">
        <CNAME>region</CNAME><Compare op="0"><O>East</O></Compare>
      </Condition>
      <cellSortAttr><sortExpressions><cellSortExpression sortRule="降序" sortArea="rank"/></sortExpressions></cellSortAttr>
    </O><Expand/></C>'''))
    with (library / 'impact.cpt').open('xb') as f:
        f.write(XML.tostring(root, encoding='utf8'))
    info = ds.fr_check_dataset_dependencies('impact.cpt', 'sales')['datasets'][0]
    refs = info['column_dependencies']
    assert {(ref['column'], ref['role']) for ref in refs} >= {
        ('amount', 'binding'), ('amount', 'aggregation'), ('region', 'filter'), ('rank', 'sort')}
    assert all(r['coord'] == 'C2' and r['sheet'] == 'sheet' for r in refs)
    assert ds.fr_check_dataset_dependencies('impact.cpt', 'sales', column='rank')[
        'datasets'][0]['affected_columns'] == [r for r in refs if r['column'] == 'rank']
    for operation in [{'op':'delete_column','column':'region'},
                      {'op':'rename_column','column':'rank','name':'new_rank'}]:
        with pytest.raises(ValueError, match='C2'):
            ds.fr_edit_embedded_data('impact.cpt','sales',[operation], 'unsafe.cpt')
    assert not (library/'unsafe.cpt').exists()


def test_cpt_projection_changes_check_sort_fields_in_both_entry_points(library):
    from finereport_mcp.column_tools import fr_set_data_column
    from finereport_mcp.server import fr_patch_dataset_sql
    t = ds.fr_create_dataset('base.cpt', 'sales', 'sql', {'sql':'SELECT 地区,数量 FROM 销量 WHERE 数量>1'})
    col = fr_set_data_column(t['output_viewlet'], 'A1', {
        'dataset':'sales','column':'数量','sort':{'rules':[{'column':'地区','order':'desc'}]}})
    assert col['ok'], col
    src, out, sql = col['output_viewlet'], 'unsafe.cpt', 'SELECT 数量 FROM 销量 WHERE 数量>1'
    with pytest.raises(ValueError, match='A1.*地区'):
        ds.fr_update_dataset(src, 'sales', {'sql':sql}, out)
    response = fr_patch_dataset_sql(src, 'sales', sql, output_viewlet=out)
    assert not response['ok'] and response['code'] == 'D002'
    assert response['conflicts'][0]['role']=='sort' and not (library / out).exists()
    good = fr_patch_dataset_sql(src, 'sales', 'SELECT 地区,数量 FROM 销量 WHERE 数量>0')
    assert good['ok'] and (library / good['output_viewlet']).exists()


def test_qualified_result_is_tracked_for_delete_and_rename(library):
    from finereport_mcp.column_tools import fr_set_data_column, fr_inspect_data_column
    src = build('sales', ['amount'], [['10']])
    both = build('other', ['rate'], [['20']], file=src)
    col = fr_set_data_column(both, 'A1', {'dataset':'sales','column':'amount',
                                         'result_formula':'other.rate+1'})
    assert col['ok'], col
    orig = col['output_viewlet']
    assert ds.fr_delete_dataset(orig, 'other', 'unsafe.cpt')['blocked_by_dependencies']
    assert not (library / 'unsafe.cpt').exists()
    changed = ds.fr_rename_dataset(orig, 'other', 'tax')
    assert fr_inspect_data_column(changed['output_viewlet'], 'A1')['data_column']['result_formula']=='tax.rate+1'
