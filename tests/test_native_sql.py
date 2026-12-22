"""Native first CASE advice, explicit business explanations and writer compatibility."""
import asyncio
from contextlib import closing
import json
import sqlite3

from fastmcp import Client
import pytest

from finereport_mcp import server, tool_guide
from finereport_mcp.audit_tools import fr_validate_sql_simplicity
from finereport_mcp.data_columns import _select_columns
from finereport_mcp.param_scenarios import _bind, Unsupported
from finereport_mcp.sql_layout import format_dataset_sql
from finereport_mcp.storage import parse_xml
from finereport_mcp.validators.native_sql import case_review, without_case_notes
from finereport_mcp.validators.sql_validator import validate_sql


NOTE = '/* 保留理由：统一跨报表地区分组键，避免空地区拆成多组 */'
REGION = "CASE WHEN region IS NULL OR TRIM(region)='' THEN '未分区' ELSE region END"
SQL = f"SELECT id, {REGION} AS 地区 FROM sales WHERE id>0"
EXPLAINED = SQL.replace('CASE', 'CASE '+NOTE)


@pytest.mark.parametrize('expr,category,tool', [
    ("CASE status WHEN 'Y' THEN '有效' ELSE '停用' END", 'mapping', 'fr_set_cell_display'),
    ("case when state='T' then '通过' else '未通过' end", 'mapping', 'fr_set_cell_display'),
    ("CASE color WHEN 'red' THEN N'暖色' ELSE N'冷色' END", 'mapping', 'fr_set_cell_display'),
    ("CASE WHEN amt>=100 THEN '大额' ELSE '常规' END", 'bucket', 'fr_set_data_group'),
    ("CASE WHEN rate<0.3 THEN '#FF0000' ELSE '#000000' END", 'format', 'fr_manage_cell_conditions'),
    (REGION, 'normalize', 'fr_set_data_group'),
    ("SUM(CASE WHEN status=1 THEN amount ELSE 0 END)", 'aggregate', 'fr_set_data_filter'),
    ("CASE WHEN qty=0 THEN NULL ELSE price/qty END", 'calculation', 'fr_validate_formula'),
    ("CASE WHEN qty IS NULL OR qty=0 THEN 0 ELSE price/qty END", 'calculation', 'fr_validate_formula'),
])
def test_advice_is_specific_and_registered(expr,category,tool):
    result = fr_validate_sql_simplicity(f'SELECT {expr} AS v FROM t WHERE x>0')
    assert not result['passed'] and result['missing_reasons']==1
    item, = result['cases']
    assert item['category']==category and tool in item['tools']
    assert all(t in tool_guide.CATALOG for t in item['tools'])
    assert any(i['code']=='S16' and tool in i['detail'] for i in result['issues'])


def test_query_context_and_multiple_independent_reasons():
    q = ("SELECT CASE "+NOTE+" WHEN id=0 THEN 'N' ELSE 'Y' END AS v FROM t\n"
         "WHERE CASE WHEN is_owner=1 THEN 1 ELSE 0 END=1\n"
         "ORDER BY CASE priority WHEN 'P' THEN 0 ELSE 1 END")
    r = fr_validate_sql_simplicity(q)
    assert [v['category'] for v in r['cases']]==['mapping','query','sort']
    assert [v['line'] for v in r['cases']]==[1,2,3]
    assert r['missing_reasons']==2
    assert '权限' in r['cases'][1]['advice']
    nested = f'SELECT CASE {NOTE} WHEN flag=1 THEN {REGION} ELSE region END AS tag FROM t WHERE id>0'
    r = fr_validate_sql_simplicity(nested)
    assert [v['reason_provided'] for v in r['cases']]==[True,False]
    assert not r['passed'] and r['missing_reasons']==1


def test_literals_comments_identifiers_and_parameters_are_inert():
    sql = """SELECT 'CASE WHEN x THEN ''CASE'' END', "CASE WHEN", [CASE], `CASE`,
    $$CASE WHEN a THEN 0 END$$, $q$CASE x WHEN 0 THEN 1 END$q$
    FROM t /* CASE WHEN x THEN 1 END */
    WHERE id>0 -- CASE WHEN a THEN 1 END
    ${if(len(code)==0,""," AND tag='CASE WHEN X END'")}"""
    assert not case_review(sql)
    assert not case_review("SELECT CASE_ID, 'CASE WHEN hidden THEN 1 END' FROM t")
    assert without_case_notes("SELECT 'CASE "+NOTE+" WHEN y END'") == "SELECT 'CASE "+NOTE+" WHEN y END'"
    assert not fr_validate_sql_simplicity(sql='SELECT 1 AS v FROM t WHERE x>0')['cases']


@pytest.mark.parametrize('marker', [
    '/* 保留理由： */','/* 保留理由：业务需要 */','/* 保留理由：说明具体业务影响 */',
    '/* random */','/* 保留理由：TODO */','/* 保留理由：password=hidden-secret */','/* 保留理由：123456 */',
])
def test_no_filler_or_secret_in_diagnostic(marker):
    submitted=SQL.replace('CASE','CASE '+marker)
    result=fr_validate_sql_simplicity(submitted)
    assert not result['passed'] and result['missing_reasons']==1
    assert 'hidden-secret' not in repr(result)
    assert without_case_notes(submitted)==submitted


def test_pivot_remains_blocked_despite_reasons():
    pivot = ', '.join(f"MAX(CASE {NOTE} course WHEN '{name}' THEN grade END) AS {name}"
                      for name in ('English','Math','French'))
    sql = f'SELECT student, {pivot} FROM scores WHERE student>0 GROUP BY student'
    result=fr_validate_sql_simplicity(sql)
    assert result['case_count']==3 and result['missing_reasons']==0
    assert {f['category'] for f in result['cases']}=={'pivot'}
    assert not result['passed'] and 'S14' in {i['code'] for i in result['issues']}
    assert '父格' in result['cases'][0]['advice']
    args=dict(output_viewlet='deny.cpt',sql=sql,columns=['student'])
    assert not tool_guide.fr_tool_help('fr_create_cpt_from_sql',args)['valid']


def test_all_writers_declared_and_enforced():
    ops=[dict(op='set_dataset',dataset='ds',sql=SQL)]
    steps=[dict(tool='fr_update_dataset',args=dict(dataset_name='ds',changes=dict(sql=SQL)))]
    spec=dict(datasets=[dict(name='ds',sql=SQL)],cells=[dict(coord='A1',text='区域')])
    calls={
        'fr_create_cpt_from_sql':dict(output_viewlet='t.cpt',columns=['id'],sql=SQL),
        'fr_patch_dataset_sql':dict(viewlet='t.cpt',dataset_name='ds',new_sql=SQL),
        'fr_build_cpt':dict(output_viewlet='t.cpt',spec=json.dumps(spec)),
        'fr_create_dataset':dict(viewlet='t.cpt',dataset_name='ds',kind='sql',spec=dict(sql=SQL)),
        'fr_update_dataset':dict(viewlet='t.cpt',dataset_name='ds',changes=dict(sql=SQL)),
        'fr_apply_changeset':dict(viewlet='t.cpt',steps=steps,output_viewlet='out.cpt'),
        'fr_build_fvs':dict(source_viewlet='t.fvs',output_viewlet='out.fvs',operations=ops),
        'fr_edit_fvs':dict(viewlet='t.fvs',operations=json.dumps(ops)),
    }
    assert set(calls)==tool_guide.SQL_WRITERS
    for name,args in calls.items():
        r=tool_guide.fr_tool_help(name,args)
        assert not r['valid'] and 'S16' in r['error'] and '保留理由' in r['error']
        assert '原生功能优先' in r['description']
        assert '未分区' not in r['error']
        if name.endswith('fvs'):
            assert 'fr_edit_fvs_table' in r['error']
        corrected=json.loads(json.dumps(args).replace('CASE WHEN','CASE '+NOTE+' WHEN'))
        assert tool_guide.fr_tool_help(name,corrected)['valid'],name
    assert tool_guide.fr_tool_help('fr_db_dry_run',{'sql':SQL})['valid']


def test_comment_survives_layout_and_isolated_binding():
    sql=format_dataset_sql(EXPLAINED)
    assert NOTE in sql and format_dataset_sql(sql)==sql
    assert _select_columns(sql)==('id','地区')
    assert fr_validate_sql_simplicity(sql)['passed']
    assert not fr_validate_sql_simplicity(sql)['missing_reasons']
    assert any(c['code']=='S16' and c['level']=='WARN' for c in validate_sql(SQL)['checks'])
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript("CREATE TABLE sales(id,region); INSERT INTO sales VALUES (1,NULL),(2,'  '),(3,'华北');")
        assert db.execute(*_bind(sql,{},{})).fetchall()==db.execute(SQL).fetchall()
    with pytest.raises(Unsupported):
        _bind(sql+' /* other */',{},{})


def test_real_mcp_rejects_before_write_and_allows_inherited_sql(tmp_path,monkeypatch):
    for k,v in dict(FR_REPORTLETS_DIR=tmp_path,FR_MCP_ENV_FILE=tmp_path/'absent.env',FR_HOME=tmp_path,
                    FR_BASE_URL='offline://test').items():
        monkeypatch.setenv(k,str(v))
    async def run():
        async with Client(server.mcp) as client:
            args=dict(output_viewlet='t.cpt',columns=['id','地区'],sql=SQL)
            denied=await client.call_tool('fr_create_cpt_from_sql',args,raise_on_error=False)
            assert denied.is_error and 'S16' in str(denied.content)
            assert not (tmp_path/'t.cpt').exists()
            args['sql']=EXPLAINED
            made=await client.call_tool('fr_create_cpt_from_sql',args)
            assert made.structured_content['ok']
            raw=(tmp_path/'t.cpt').read_bytes()
            assert NOTE in parse_xml(raw).findtext('.//Query')
            (tmp_path/'legacy.cpt').write_bytes(raw.replace(NOTE.encode(),b''))
            result=await client.call_tool('fr_validate_template',{'viewlet':'legacy.cpt'})
            check=result.structured_content
            assert check['passed'] and check['sql_simplicity']['missing_reasons']==1
            changed=await client.call_tool('fr_set_cell_style',dict(viewlet='legacy.cpt',coord='A1',
                                              style=dict(bold=True),output_viewlet='style.cpt'))
            assert changed.structured_content['ok']
            assert parse_xml((tmp_path/'style.cpt').read_bytes()).findtext('.//Query')==parse_xml(
                (tmp_path/'legacy.cpt').read_bytes()).findtext('.//Query')
    asyncio.run(run())
