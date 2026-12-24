"""Static, connection-specific SQL checks. No SQL execution or schema changes."""
from __future__ import annotations

from collections import Counter
import re

from .cpt_changes import source
from .cell_io import text
from .form_audit import issue
from .domestic_sql import profile, inspect_sql, EXAMPLES

UNRESOLVED={'DB140','DB145','DB146','DB147','DB148'}

DIALECTS={'sqlserver':'tsql','oracle':'oracle','mysql':'mysql','postgres':'postgres','sqlite':'sqlite'}
VERSIONS={'sqlserver':{9:2005,10:2008,11:2012,12:2014,13:2016,14:2017,15:2019,16:2022,17:2025}}


def target(value):
    if p:=profile(value):
        return p['product'],int((p['version'] or '0').split('.')[0])
    if not isinstance(value,str):
        raise ValueError('数据库版本使用字符串，如 oracle19c、sqlserver2008、mysql8')
    m=re.fullmatch(r'(oracle|sqlserver|mysql|postgres(?:ql)?|sqlite)[ _-]?(\d{1,4})(?:\.\d+)*(?:c|g|i|r2)?',value.lower())
    if not m or int(m[2])<1:
        raise ValueError('请传数据库类型与主版本，如 sqlserver2008、oracle19c、mysql8、postgres15、sqlite3、'+EXAMPLES)
    kind=m[1].replace('postgresql','postgres')
    ver=int(m[2])
    return kind,VERSIONS.get(kind,{}).get(ver,ver)


def scan(sql,version,location):
    import sqlglot
    from sqlglot import exp
    kind,v=target(version)
    domestic=profile(version)
    if not sql or len(sql)>120000:
        return [issue('DB140',location,'缺 SQL 或超过静态分析上限','核实 SQL')]
    found=[]
    def add(code,why,fix,level='FAIL'):
        found.append(issue(code,location,why,fix,level))
    # Retain empty literals for Oracle null semantics but ignore quoted/commented-out calls.
    stripped=re.sub(r"""'(?:''|[^'])*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/""",
                    lambda m:"''" if m[0]=="''" else "'v'" if m[0][0]=="'" else ' ',sql,flags=re.S)
    if domestic:
        inspect_sql(domestic,stripped,add)
    if kind=='oracle' and re.search(r"(?:<>|!=|(?<![<>])=)\s*''|''\s*(?:<>|!=|=)",stripped):
        add('DB141','Oracle 把空串作为 NULL，空串比较结果不为真','改用 IS NULL / IS NOT NULL，已有等值筛选时删除冗余空串判断')
    if kind=='sqlserver':
        for until,funcs in [(2012,'CONCAT|IIF|FORMAT|TRY_CAST|TRY_CONVERT|DATEFROMPARTS|EOMONTH|LAG|LEAD'),
                            (2016,'STRING_SPLIT|JSON_VALUE|JSON_QUERY'),(2017,'TRIM|STRING_AGG|CONCAT_WS'),
                            (2022,'DATETRUNC|GREATEST|LEAST')]:
            for fn in sorted(set(re.findall(r'\b('+funcs+r')\s*\(',stripped.upper()))):
                if v<until:
                    add('DB142',f'SQL Server {v} 不支持 {fn}，至少需要 {until}',
                        '使用显式 CAST 后用 + 拼接或用数据字典显示' if fn=='CONCAT' else '按目标版本选择替代函数')
        if v<2012 and re.search(r'\bOFFSET\b.*\bROWS?\b',stripped,re.I|re.S):
            add('DB143','该版本不支持 OFFSET 分页','使用 ROW_NUMBER 或 TOP')
    if kind=='oracle' and v<12 and re.search(r'\bFETCH\s+(?:FIRST|NEXT)',stripped,re.I):
        add('DB143','此版本不支持 FETCH FIRST','使用 ROWNUM')
    if kind in ('oracle','sqlserver') and re.search(r'\bLIMIT\s+(?:\d+|\?)',stripped,re.I):
        add('DB143','分页语法不兼容','使用该版本支持的 TOP、FETCH 或 ROWNUM')
    if kind=='mysql' and v<8 and re.search(r'\bWITH\b|\bOVER\s*\(',stripped,re.I):
        add('DB143','MySQL 8 之前不支持 CTE 或窗口函数','改写为派生表或连接')
    for dbs,funcs in [(('sqlserver','postgres','sqlite'),'NVL|TO_DATE' if kind!='postgres' else 'NVL'),
                      (('oracle','postgres','sqlserver'),'IFNULL|DATE_FORMAT'),
                      (('oracle','postgres','sqlite','mysql'),'GETDATE|ISNULL' if kind!='mysql' else 'GETDATE')]:
        if kind in dbs and (hit:=re.search(r'\b('+funcs+r')\s*\(',stripped,re.I)):
            add('DB144',f'目标库默认不支持 {hit[1]}','核实日期函数与空值处理')
    if re.search(r'\$\{[^}]*[()]',sql):
        add('DB145','动态拼接分支未展开','逐分支提供最终查询再检查','WARN')
    try:
        dialect=(domestic['parser'] or None) if domestic else DIALECTS[kind]
        parsed=sqlglot.parse(re.sub(r'\$\{[^{}]*\}','1',sql),read=dialect)
        if len(parsed)!=1 or not isinstance(parsed[0],exp.Query):
            raise ValueError
        tree=parsed[0]
        if kind=='oracle' and any(len(list(t.iter_expressions()))>2 for t in tree.find_all(exp.Concat)):
            add('DB144','Oracle CONCAT 仅支持两个参数','使用 || 或嵌套 CONCAT')
        if tree.find(exp.Table):
            selective=False
            for cond in tree.find_all(exp.Where):
                if any(True for _ in cond.find_all(exp.Column)) and not re.fullmatch(
                    r'WHERE\s+(?:NOT\s+)?(?:\w+\.)?\w+\s+IS\s+(?:NOT\s+)?NULL',cond.sql(),re.I):
                    selective=True
            if not selective and not tree.args.get('limit'):
                add('PERF01','可能全表读取或仅排除空值','核实字典规模，按单据或业务范围过滤，历史占用优先按键汇总','WARN')
    except (ValueError,sqlglot.errors.SqlglotError,RecursionError,TypeError):
        add('DB146','无法静态解析此方言或动态 SQL','补充最终 SQL 并在隔离环境复核','WARN')
    return found


def audit(root,targets):
    if not isinstance(targets,dict) or not targets or len(targets)>128:
        raise ValueError("targets 使用连接名到数据库版本的映射")
    for version in targets.values():
        target(version)
    records=[]; findings=[]; seen={}
    for d in root.findall('TableDataMap/TableData'):
        sql=text(d,'Query')
        if not sql:
            continue
        name=d.get('name','')
        conn=text(d,'Connection/DatabaseName')
        version=targets.get(conn,targets.get('*'))
        if not version:
            findings.append(issue('DB140',name,'未声明连接的目标库版本','核对 targets 中的连接名'))
        else:
            findings.extend(scan(sql,version,name))
        key=conn,re.sub(r'\s+',' ',sql).strip()
        if key in seen:
            findings.append(issue('PERF02',name,'重复查询 '+seen[key],'复用同一数据集','WARN'))
        seen[key]=name
        records.append(dict(dataset=name,connection=conn,version=version,profile=profile(version)))
    counts=Counter()
    for node in root.findall('Report/CellElementList/C/O/Attributes'):
        for k in re.findall(r'(\w+)\.select\s*\(',node.text or '',re.I):
            counts[k]+=1
    for k,n in counts.items():
        if n>=3:
            findings.append(issue('PERF03',k,f'明细公式重复查找 {n} 次','考虑预关联或复用辅助格','WARN'))
    if not records:
        findings.append(issue('DB140','datasets','没有 SQL 数据集可核验','核实数据集类型','WARN'))
    fail=any(x['level']=='FAIL' for x in findings)
    missing=any(x['code'] in UNRESOLVED for x in findings)
    return dict(passed=not fail and not missing,status='blocked' if fail else 'incomplete' if missing else 'passed',
                datasets=records,findings=findings,scope='按目标库版本静态检查，不执行查询，不证明真实库可运行')


def fr_audit_datasource_sql(targets: dict[str,str],viewlet: str | None=None,sql: str | None=None) -> dict:
    """静态核对函数、空值、日期、分页、全表扫描和重复查询。传 viewlet 和 targets={"连接名":"dm8:oracle"}，或 sql 和 {"*":"sqlserver2008"}。支持 oracle、sqlserver、mysql、postgres、sqlite 加版本。国产库用 dm8:oracle（也支持 native/mysql/sqlserver）、kingbase8:pg（或 oracle/mysql）、oceanbase4:mysql（或 oracle）、opengauss6:a、gaussdb8:a、tidb8。兼容模式按实例填写，未确认时不计通过。"""
    if (viewlet is None)==(sql is None):
        raise ValueError('viewlet 和 sql 二选一')
    if sql is not None:
        if set(targets)!={'*'}:
            raise ValueError('直接检查 SQL 请传 targets={"*":"数据库版本"}')
        hits=scan(sql,targets['*'],'SQL')
        fail=any(f['level']=='FAIL' for f in hits)
        missing=any(f['code'] in UNRESOLVED for f in hits)
        return dict(passed=not fail and not missing,status='blocked' if fail else 'incomplete' if missing else 'passed',
                    findings=hits,executed=False,profile=profile(targets['*']))
    _,_,_,root,meta=source(viewlet)
    return dict(**meta,**audit(root,targets),executed=False)
