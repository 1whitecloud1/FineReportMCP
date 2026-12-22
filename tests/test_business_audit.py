"""Regression tests for DS-style CPTs. No designer, network, or user database required."""
from contextlib import closing
import asyncio
from hashlib import sha256
import sqlite3

import pytest
from fastmcp import Client
from lxml import etree as ET

from finereport_mcp import audit_tools as tools, param_model, param_tools, preview_client, server, tool_guide
from finereport_mcp.linkage_events import actions
from finereport_mcp.validators.sql_validator import validate_sql

FILE = 'exercise.cpt'
PARENT = '''${if(len(group_id)==0,""," AND CLASSNO='" + group_id + "'")}'''
CHILD = '''${if(len(ids)==0,""," AND STUDENTNO IN (" + ids + ")")}'''
QUERY = 'SELECT CLASSNO, STUDENTNO, NAME, COURSE, GRADE FROM scores WHERE 1=1 ' + PARENT + ' ' + CHILD
RESET = '_g().getParameterContainer().getWidgetByName("ids").setValue("", false);'
COMMIT = '_g().parameterCommit();'
LEVELS = [dict(name="group_id", dataset="classes", key="CLASSNO", value="CLASSNO"),
          dict(name="ids", dataset="numbers", key="STUDENTNO", value="STUDENTNO")]


@pytest.fixture
def home(tmp_path, monkeypatch):
    db = tmp_path / 'scores.sqlite'
    monkeypatch.setenv('FR_REPORTLETS_DIR', str(tmp_path))
    monkeypatch.setenv('FR_MCP_ENV_FILE', str(tmp_path / 'missing.env'))
    monkeypatch.setenv('FR_BASE_URL', 'offline://no-preview')
    monkeypatch.setenv('FR_DEMO_DB', str(db))
    monkeypatch.setenv('FR_HOME', '')
    with closing(sqlite3.connect(db)) as conn:
        conn.execute('CREATE TABLE scores(CLASSNO TEXT, STUDENTNO REAL, NAME TEXT, COURSE TEXT, GRADE INT)')
        conn.executemany("INSERT INTO scores VALUES (?, ?, 'sample', ?, 80)",
                         [(c, i, subject) for c, ids in [('A', (1, 2, 3)), ('B', (4, 5, 6))]
                          for i in ids for subject in ('Math', 'English')])
        conn.commit()
    data = [dict(name='detail', database_name='FRDemo', params=['group_id', 'ids'], sql=QUERY),
            dict(name='classes', database_name='FRDemo', sql='SELECT DISTINCT CLASSNO FROM scores WHERE 1=1'),
            dict(name='numbers', database_name='FRDemo', params=['group_id'],
                 sql='SELECT DISTINCT CAST(STUDENTNO AS INTEGER) AS STUDENTNO FROM scores WHERE 1=1 '+PARENT)]
    panel = dict(delay_playing=True, rows=[[
        dict(name='group_id', type='combo', dataset='classes', key='CLASSNO', clear_on_change=['ids']),
        dict(name='ids', type='combo_checkbox', dataset='numbers', key='STUDENTNO')]])
    cells = [dict(coord='A1', text='姓名'), dict(coord='A2', ds_col='detail.NAME', mode='list', expand='vertical'),
             dict(coord='B2', ds_col='detail.GRADE', mode='list', left_parent='A2')]
    made = server.fr_build_cpt(FILE, dict(datasets=data, cells=cells, param_panel=panel))
    assert made['ok'], made
    return tmp_path


def edit(home, change):
    root = ET.fromstring((home / FILE).read_bytes())
    change(root)
    (home / FILE).write_bytes(ET.tostring(root, encoding='utf-8'))


def change_sql(home, sql):
    edit(home, lambda r: setattr(r.find('TableDataMap/TableData/Query'), 'text', ET.CDATA(sql)))


def afteredit(root):
    event = param_model.find(param_model.layout(root), 'group_id').find('Listener')
    event.set('event', 'afteredit')
    event.find('JavaScript/Content').text = ET.CDATA(RESET + COMMIT)


def codes(result):
    return {x['code'] for x in result['issues']}


def test_relink_reuses_clear_and_does_not_touch_original(home):
    edit(home, afteredit)
    before = (home/FILE).read_bytes()
    dry = param_tools.fr_set_param_linkage(FILE, LEVELS, 'out.cpt', dry_run=True)
    assert dry['ok'] and dry['changed'][0]['reused_resets'] == [{'parent': 'group_id', 'child': 'ids'}]
    assert not (home/'out.cpt').exists()
    written = param_tools.fr_set_param_linkage(FILE, LEVELS, 'out.cpt')
    assert written['ok'], written
    assert before == (home/FILE).read_bytes()
    root = ET.fromstring((home/'out.cpt').read_bytes())
    events = param_model.find(param_model.layout(root), 'group_id').findall('Listener')
    assert len(events) == 1 and events[0].findtext('JavaScript/Content') == RESET + COMMIT
    assert tools.fr_validate_param_linkage('out.cpt')['passed']
    assert 'L11' in codes(tools.fr_validate_param_linkage('out.cpt', submit_mode='manual'))


def test_comments_strings_aliases_and_empty_resets():
    assert actions('// '+RESET+'\n/* '+RESET+' */\n' + repr(RESET)) == ({}, 0)
    assert actions("var w=_g().getParameterContainer().getWidgetByName('ids');if(w){w.setValue('');}"+COMMIT) == ({'ids': 1}, 1)
    assert actions(RESET.replace('""', '"42"')) == ({}, 0)


def test_duplicate_reset_submit_and_missing_reset(home):
    def duplicate(root):
        w = param_model.find(param_model.layout(root), 'group_id')
        e = ET.SubElement(w, 'Listener', event='afteredit')
        ET.SubElement(ET.SubElement(e, 'JavaScript'), 'Content').text = RESET + COMMIT + COMMIT
    edit(home, duplicate)
    assert {'L04', 'L10'} <= codes(tools.fr_validate_param_linkage(FILE))
    assert not param_tools.fr_set_param_linkage(FILE, LEVELS, 'blocked.cpt')['ok']
    assert not (home/'blocked.cpt').exists()
    assert not server.fr_validate_template(FILE)['passed']


def test_audit_and_required_columns_distinguish_sql_only(home):
    report = server.fr_validate_template(FILE)
    assert report['passed'] and report['scenario_status'] == 'not_run'
    assert not {'L01', 'L03'} & codes(report['param_linkage'])
    assert 'G09' in codes(report['grid_logic'])
    assert 'S03' not in codes(report['sql_gates'][1])
    assert tools.fr_validate_requirements(FILE, ['detail.NAME'], ['姓名'], ['group_id','ids'])['passed']
    missing = tools.fr_validate_requirements(FILE, ['detail.STUDENTNO'], ['学号'], ['x'])
    assert not missing['passed'] and missing['missing'] == dict(columns=['detail.STUDENTNO'], headers=['学号'], widgets=['x'])
    assert not tools.fr_validate_requirements(FILE, required_columns=['NAME'], sheet='missing')['passed']
    assert not tools.fr_validate_param_linkage(FILE, 'group_id', 'typo')['passed']
    assert 'L05' in codes(tools.fr_validate_param_linkage(FILE, require_parent=True))


def test_grid_checks_cycles_and_missing_fields(home):
    def corrupt(root):
        cells = root.findall('Report/CellElementList/C')
        cells[1].find('Expand').set('up', 'B2')
        cells[2].find('O/Attributes').set('columnName', 'MISSING')
    edit(home, corrupt)
    assert {'G03', 'G05'} <= codes(tools.fr_validate_grid_logic(FILE))
    assert not server.fr_validate_template(FILE)['passed']


def test_static_simplicity_applies_to_existing_files(home):
    pivot = ', '.join("MAX(CASE WHEN COURSE='%s' THEN GRADE END) AS S%d" % (n, n) for n in range(5))
    sql = 'SELECT CLASSNO, STUDENTNO, NAME, '+pivot+' FROM scores WHERE 1=1 GROUP BY CLASSNO, STUDENTNO, NAME'
    assert not tools.fr_validate_sql_simplicity(sql)['passed']
    assert not tools.fr_validate_sql_simplicity(sql.replace("CASE WHEN COURSE=", 'CASE "COURSE" WHEN '))['passed']
    assert tools.fr_validate_sql_simplicity(QUERY)['passed']
    change_sql(home, sql)
    assert 'S14' in codes(tools.fr_validate_sql_simplicity(viewlet=FILE))
    report = server.fr_validate_template(FILE)
    assert not report['passed'] and 'S14' in codes(report['sql_simplicity'])
    assert any(i['code']=='S03' and i['level']=='WARN' for i in validate_sql(QUERY)['checks'])


def test_reusing_legacy_sql_allows_panel_maintenance(home):
    pivot = ', '.join("MAX(CASE WHEN COURSE='%s' THEN GRADE END) AS S%d" % (n, n) for n in range(5))
    change_sql(home, QUERY.replace("COURSE, GRADE", pivot) + ' GROUP BY CLASSNO, STUDENTNO, NAME')
    edit(home, afteredit)
    result = param_tools.fr_set_param_linkage(FILE, LEVELS, 'planned.cpt', dry_run=True)
    assert result['ok'] and result['changed'][0]['reused_resets'] and result['warnings']
    assert not result['validation']['sql_simplicity']['passed']
    assert not server.fr_validate_template(FILE)['passed']
    assert not (home/'planned.cpt').exists()


def test_require_group_direction_and_merge_alias(home):
    def group(root):
        cells = root.findall('Report/CellElementList/C')
        cells[0].set('cs','2')
        cells[1].find('Expand').set('up','B1')
        cells[1].find('O/RG/Attr').set('divideMode','0')
    edit(home, group)
    assert tools.fr_validate_grid_logic(FILE)['passed']
    assert tools.fr_validate_requirements(FILE, required_groups={'NAME':'vertical'})['passed']
    assert not tools.fr_validate_requirements(FILE, required_groups={'NAME':'horizontal'})['passed']


def test_submit_order_and_multiselect_equality(home):
    edit(home, lambda r: setattr(r.find('.//Listener/JavaScript/Content'), 'text', COMMIT + RESET))
    assert 'L20' in codes(tools.fr_validate_param_linkage(FILE))
    change_sql(home, QUERY.replace(CHILD, "AND STUDENTNO='$"+"{ids}'"))
    assert 'L21' in codes(tools.fr_validate_param_linkage(FILE))


def test_snapshot_all_scenarios_readonly_and_not_a_preview(home):
    before = {p.name:sha256(p.read_bytes()).digest() for p in home.iterdir() if p.is_file()}
    result = tools.fr_test_param_scenarios(FILE)
    assert result['passed'] and result['tested_parents'] == 2, result
    assert result['preview'] == 'not_verified' and result['events'] == 'static_only'
    assert [x['rows'] for x in result['scenarios'] if x['scenario']=='multi'] == [4,4]
    assert result['scenarios'][-1] == dict(scenario='switch', index=2, stale_rows=0, reset_rows=6)
    assert before == {p.name:sha256(p.read_bytes()).digest() for p in home.iterdir() if p.is_file()}
    assert not tools.fr_test_param_scenarios(FILE, require_parent=True)['passed']


def test_snapshot_detects_bad_where_and_missing_resets(home):
    change_sql(home, QUERY.replace('STUDENTNO IN', 'GRADE IN'))
    result = tools.fr_test_param_scenarios(FILE)
    assert 'T06' in codes(result) and not result['passed']
    change_sql(home, QUERY)
    edit(home, lambda r: setattr(r.find('.//Listener/JavaScript/Content'), 'text', '// '+RESET))
    assert 'T08' in codes(tools.fr_test_param_scenarios(FILE))


@pytest.mark.parametrize('bad', [QUERY+'; DELETE FROM scores', QUERY+' AND ${unknown(x)}',
                                  QUERY.replace('NAME,', 'load_extension(NAME),')])
def test_snapshot_refuses_unverified_queries(home, bad):
    change_sql(home, bad)
    result = tools.fr_test_param_scenarios(FILE)
    assert not result['passed'] and result['status']=='not_verified'
    with closing(sqlite3.connect(home/'scores.sqlite')) as db:
        assert db.execute('SELECT COUNT(*) FROM scores').fetchone()[0] == 12


def test_wrong_source_never_falls_back(home, monkeypatch):
    from finereport_mcp import param_scenarios
    edit(home, lambda root: setattr(root.find('.//DatabaseName'), 'text', 'other'))
    monkeypatch.setattr(param_scenarios, '_connect_sqlite_ro', lambda *a: pytest.fail('wrong data source'))
    assert tools.fr_test_param_scenarios(FILE)['status'] == 'not_verified'


def test_return_format_does_not_pass_as_numeric_csv(home):
    edit(home, lambda root: root.find('.//RAAttr').set('isArray', 'true'))
    assert 'L19' in codes(tools.fr_validate_param_linkage(FILE))
    assert not tools.fr_test_param_scenarios(FILE)['passed']


def test_csv_verification(home, monkeypatch):
    assert tools.fr_preview_verify(FILE)['status']=='not_verified'
    monkeypatch.setenv('FR_BASE_URL', 'http://localhost:12344')
    monkeypatch.setenv('FR_USERNAME', '')
    monkeypatch.setenv('FR_PASSWORD', '')
    def respond(body):
        monkeypatch.setattr(preview_client, '_fetch_report', lambda *a, **kw:(200,'http://localhost/report', body.encode()))
    respond('班级,学号\nA,1\nA,2')
    assert tools.fr_preview_verify(FILE, expected_rows=3, expected_values={'学号':['1','2']})['passed']
    result = tools.fr_preview_verify(FILE, expected_rows=2, expected_values={'学号':['2']})
    assert not result['passed'] and codes(result)=={'P11','P14'}
    assert 'P12' in codes(tools.fr_preview_verify(FILE, expected_headers=['姓名']))
    respond('学号,姓名\n1,#DIV/0!')
    assert not tools.fr_preview_verify(FILE)['passed']
    respond('<html>Login</html>')
    assert tools.fr_preview_verify(FILE)['status']=='not_verified'


def test_mcp_contract_and_examples(home):
    async def exercise():
        async with Client(server.mcp) as client:
            for fn in tools.TOOLS:
                name = fn.__name__
                sample = tool_guide.EXAMPLES[name]
                assert tool_guide.fr_tool_help(name, sample)['valid']
                args = {'viewlet': FILE}
                if name=='fr_validate_requirements':
                    args.update(required_columns=['NAME'])
                reply = await client.call_tool(name, args, raise_on_error=False)
                assert not reply.is_error, reply.content
                assert reply.structured_content['passed'] == (name!='fr_preview_verify')
            for name, args in [('fr_validate_sql_simplicity',{}), ('fr_validate_requirements',{'viewlet':FILE}),
                               ('fr_test_param_scenarios',{'viewlet':FILE, 'max_parents':50}),
                               ('fr_validate_param_linkage',{'viewlet':FILE,'child':'ids'})]:
                assert not tool_guide.fr_tool_help(name,args)['valid']
                result = await client.call_tool(name, args, raise_on_error=False)
                assert result.is_error and 'V001' in str(result.content)
    asyncio.run(exercise())
