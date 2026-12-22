"""Dataset layout must survive a real MCP write and leave SQL tokens intact."""
import asyncio
from contextlib import closing
import json
import sqlite3

from fastmcp import Client
import pytest

from finereport_mcp import server, tool_guide
from finereport_mcp.audit_tools import fr_validate_sql_simplicity
from finereport_mcp.param_scenarios import _bind
from finereport_mcp.sql_layout import format_dataset_sql
from finereport_mcp.storage import parse_xml


FILTER = '${if(len(ids)==0,"","AND s.sku IN ("+ids+")")}'
QUERY = ("SELECT s.id, s.sku, CASE WHEN p.label IS NULL THEN '无, WHERE' ELSE p.label END AS 名称, "
         "ROUND(s.qty * COALESCE(s.price, 0), 2) AS 金额 FROM sales s LEFT JOIN product p ON s.sku = p.id "
         "WHERE s.qty BETWEEN 1 AND 10 AND s.id > 0 " + FILTER + " ORDER BY s.id")
LAYOUT = """SELECT
    s.id,
    s.sku,
    CASE
        WHEN p.label IS NULL THEN '无, WHERE'
        ELSE p.label
    END AS 名称,
    ROUND(s.qty * COALESCE(s.price, 0), 2) AS 金额
FROM sales s
LEFT JOIN product p
    ON s.sku = p.id
WHERE s.qty BETWEEN 1 AND 10
    AND s.id > 0
    """ + FILTER + """
ORDER BY s.id"""


def test_sql_layout_preserves_blank_single_and_multi():
    assert format_dataset_sql(QUERY) == LAYOUT
    assert format_dataset_sql(LAYOUT) == LAYOUT
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript("""CREATE TABLE sales(id,sku,qty,price);
            CREATE TABLE product(id,label);
            INSERT INTO sales VALUES (1,10,2,5),(2,20,4,6),(3,30,0,1);
            INSERT INTO product VALUES(10,'果汁');""")
        for ids in ([],[10],[10,20]):
            def run(sql):
                return db.execute(*_bind(sql,{'ids':ids},{})).fetchall()
            assert run(QUERY) == run(LAYOUT)
    note = 'CASE /* 保留理由：商品缺失时需要统一导出的分组名称 */'
    checked = fr_validate_sql_simplicity(QUERY.replace('CASE',note))
    assert checked['passed'] and checked['issues'][0]['code']=='S15'
    assert not fr_validate_sql_simplicity(LAYOUT.replace('CASE',note))['issues']
    assert {i['code'] for i in fr_validate_sql_simplicity(LAYOUT)['issues']} == {'S16'}


def test_comments_identifiers_literals_and_cte():
    sql = """WITH orders AS (SELECT id, sum(amount) AS total FROM items GROUP BY id HAVING sum(amount)>0)
SELECT /*+ example FROM, ORDER BY */ o.id, 'it''s FROM, AND' AS "from", [order by], `where` FROM orders o -- AND WHERE, FROM
WHERE o.id IN (SELECT id FROM valid WHERE enabled=1) AND o.total>0 ORDER BY o.id"""
    formatted = format_dataset_sql(sql)
    for part in [
        '/*+ example FROM, ORDER BY */', "'it''s FROM, AND' AS \"from\"", '[order by]', '`where`',
        '-- AND WHERE, FROM\nWHERE', '\n    GROUP BY id\n    HAVING', 'IN (\n    SELECT id\n    FROM valid',
        '\n)\n    AND o.total>0\nORDER BY o.id',
    ]:
        assert part in formatted
    assert format_dataset_sql(formatted) == formatted


@pytest.mark.parametrize('raw', [
    'CALL demo(?,?)', 'SELECT id FROM s WHERE id>0; DELETE FROM s',
    "SELECT $$x FROM text$$ FROM s WHERE id>0", "SELECT 'unterminated FROM t",
    "SELECT id FROM t WHERE id IN (1,2", 'SELECT a /* unfinished FROM t',
    'SELECT x FROM s WHERE id=${if(',
])
def test_do_not_guess_at_dialect_or_broken_tokens(raw):
    assert format_dataset_sql(raw) == raw


def test_case_with_existing_line_breaks_and_nested_functions():
    sql = "SELECT CASE WHEN a=1\nTHEN 'x'\nELSE 'y' END\nAS tag, count(*) OVER (PARTITION BY x ORDER BY y) AS n FROM s"
    result = format_dataset_sql(sql)
    assert "WHEN a=1 THEN 'x'\n        ELSE 'y'\n    END AS tag," in result
    assert 'OVER (PARTITION BY x ORDER BY y)' in result
    assert format_dataset_sql(result)==result


def test_cpt_sql_writers_and_changeset(tmp_path,monkeypatch):
    for key,value in dict(FR_REPORTLETS_DIR=tmp_path, FR_MCP_ENV_FILE=tmp_path/'absent',
                          FR_HOME=tmp_path, FR_BASE_URL='offline://test').items():
        monkeypatch.setenv(key,str(value))
    sql = 'SELECT region, amount FROM sales WHERE amount>0 ORDER BY region'
    expected = 'SELECT region, amount\nFROM sales\nWHERE amount>0\nORDER BY region'

    async def run():
        async with Client(server.mcp) as client:
            async def call(tool, **payload):
                r = (await client.call_tool(tool,payload)).structured_content
                assert r['ok'], r
                return r

            def read(filename, ds='ds1'):
                root = parse_xml((tmp_path/filename).read_bytes())
                return root.findtext(f'TableDataMap/TableData[@name="{ds}"]/Query').strip()

            await call('fr_create_cpt_from_sql', output_viewlet='first.cpt',sql=sql,columns=['region','amount'])
            assert read('first.cpt') == expected
            spec = dict(datasets=[dict(name='ds1',sql=sql)],cells=[dict(coord='A1',text='销量')])
            await call('fr_build_cpt',output_viewlet='second.cpt',spec=json.dumps(spec))
            assert read('second.cpt') == expected
            await call('fr_patch_dataset_sql',viewlet='second.cpt',dataset_name='ds1',new_sql=sql+' LIMIT 20',
                       output_viewlet='third.cpt')
            assert read('third.cpt') == expected+'\nLIMIT 20'
            await call('fr_create_dataset',viewlet='third.cpt',dataset_name='ds2',kind='sql',
                       spec={'sql':sql},output_viewlet='fourth.cpt')
            assert read('fourth.cpt','ds2') == expected
            await call('fr_update_dataset',viewlet='fourth.cpt',dataset_name='ds2',changes={'sql':sql+' LIMIT 10'},
                       output_viewlet='fifth.cpt')
            assert read('fifth.cpt','ds2') == expected+'\nLIMIT 10'
            step=dict(tool='fr_update_dataset',args=dict(dataset_name='ds2',changes={'sql':sql+' LIMIT 5'}))
            args=dict(viewlet='fifth.cpt',output_viewlet='sixth.cpt',steps=[step])
            plan=await call('fr_apply_changeset',**args)
            await call('fr_apply_changeset',**args,dry_run=False,expected_source_sha256=plan['source_sha256'],
                       expected_plan_sha256=plan['plan_sha256'])
            assert read('sixth.cpt','ds2') == expected+'\nLIMIT 5'
            assert read('sixth.cpt') == expected+'\nLIMIT 20'
    asyncio.run(run())
    assert all('合理换行' in tool_guide.fr_tool_help(tool)['description'] for tool in tool_guide.SQL_WRITERS)
