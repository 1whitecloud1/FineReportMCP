"""Product-level check profiles. A compatibility mode is not a driver or a product version."""
from __future__ import annotations
import re

# Do not infer compatible-mode switches from a connection alias or a vendor name.
ALIASES={'达梦':'dm','达梦dm':'dm','dameng':'dm','金仓':'kingbase','人大金仓':'kingbase','kingbasees':'kingbase',
         'ob':'oceanbase','华为gaussdb':'gaussdb','高斯':'gaussdb'}
MODES={
    'dm':{'native':'','oracle':'oracle','mysql':'mysql','sqlserver':'tsql','sql92':''},
    'kingbase':{'oracle':'oracle','pg':'postgres','mysql':'mysql'},
    'oceanbase':{'oracle':'oracle','mysql':'mysql'},
    'opengauss':{'a':'postgres','b':'postgres','pg':'postgres','c':'postgres'},
    'gaussdb':{'a':'postgres','b':'postgres','mysql':'postgres','pg':'postgres'},
    'tidb':{'mysql':'mysql'}}
SETTINGS={'dm':'COMPATIBLE_MODE','kingbase':'database_mode / 初始化模式',
          'oceanbase':'ob_compatibility_mode','opengauss':'sql_compatibility',
          'gaussdb':'DBCOMPATIBILITY','tidb':'sql_mode'}
EXAMPLES='dm8:oracle、kingbase8:pg、oceanbase4:mysql、opengauss6:a、gaussdb8:a、tidb8'
MODE_ALIAS={'dm':{'0':'native','1':'sql92','2':'oracle','3':'sqlserver','4':'mysql'},
            'kingbase':{'0':'pg','1':'oracle','2':'mysql'},
            'opengauss':{'oracle':'a','mysql':'b'},'gaussdb':{'oracle':'a'}}
PATTERN=re.compile(r'('+'|'.join(sorted([*ALIASES,*MODES],key=len,reverse=True))+
                   r')(?:[-_]?v?([1-9]\d{0,2}(?:\.\d+)*))?(?:[:/_-]([a-z0-9]+))?')


def profile(value):
    if not isinstance(value,str):
        return None
    key=re.sub(r'\s+','',value.lower()).replace('：',':')
    m=PATTERN.fullmatch(key)
    if not m:
        if any(key.startswith(k) for k in (*MODES,*ALIASES)):
            raise ValueError('国产数据库请按产品、版本和兼容模式填写，如 '+EXAMPLES)
        return None
    product=ALIASES.get(m[1],m[1])
    mode=m[3] or ('mysql' if product=='tidb' else None)
    if mode in ('postgres','postgresql'):
        mode='pg'
    mode=MODE_ALIAS.get(product,{}).get(mode,mode)
    if mode and mode not in MODES[product]:
        raise ValueError(f'{product} 支持的静态检查模式为 '+ '/'.join(MODES[product]))
    return dict(product=product,version=m[2],mode=mode,setting=SETTINGS[product],
                parser=MODES[product].get(mode) or '',scope='兼容模式静态规则，未连接国产数据库')


def inspect_sql(profile,sql,add):
    kind=profile['product']
    mode=profile['mode']
    if not mode or not profile['version']:
        add('DB147','缺少产品版本或兼容模式，无法判定 '+profile['setting'],'按实际配置指定 '+EXAMPLES,'WARN')
        return
    if re.search(r"(?:<>|!=|(?<![<>])=)\s*''|''\s*(?:<>|!=|=)",sql) and mode in ('oracle','a'):
        conditional=kind in ('kingbase','oceanbase')
        advice='改用 IS NULL / IS NOT NULL 或删除冗余空串条件'
        if kind=='kingbase':
            advice+='，核实 ora_input_emptystr_isnull'
        add('DB148' if conditional else 'DB141',kind+' '+mode+' 模式存在空字符串按 NULL 处理的风险',
            advice,'WARN' if conditional else 'FAIL')
    if mode in ('mysql','b') and '||' in sql:
        add('DB148','双竖线的逻辑或与拼接语义取决于兼容配置','核对 SQL 模式或使用 CONCAT','WARN')
    if mode=='a' and re.search(r'\bAS\s+DATE\s*\)',sql,re.I):
        add('DB149','A 模式需核实日期类型是否保留时分秒','按目标版本确认日期截断和日期边界','WARN')
    if kind=='opengauss' and mode!='pg' and re.search(r'\b(?:VAR)?CHAR\s*\(\s*\d',sql,re.I):
        add('DB149','字符列宽可能按字节生效','用中文样本检查字节长度与截断','WARN')
    if kind=='tidb' and re.search(r'\b(?:SQL_CALC_FOUND_ROWS|FOUND_ROWS)\b',sql,re.I):
        add('DB148','分页总数语义需要复核','使用同条件的 COUNT 查询并比对分页总数','WARN')
    markers={'oracle':r'\b(?:IFNULL|GETDATE|DATE_FORMAT)\s*\(|\bLIMIT\s+\d',
             'mysql':r'\b(?:NVL|TO_DATE|GETDATE)\s*\(|\bROWNUM\b',
             'pg':r'\b(?:IFNULL|GETDATE|DATE_FORMAT)\s*\(|\bROWNUM\b',
             'sqlserver':r'\b(?:NVL|TO_DATE|IFNULL)\s*\(|\bLIMIT\s+\d'}
    pattern=markers.get({'a':'oracle','b':'mysql'}.get(mode,mode))
    if pattern and re.search(pattern,sql,re.I):
        add('DB148','发现跨方言函数或分页方式，产品兼容范围待核实','按实际产品版本核对函数、扩展和分页支持','WARN')


def metadata_dialect(p):
    if p['product']=='dm':
        return 'oracle'
    if p['product']=='oceanbase':
        if not p['mode']:
            raise ValueError('OceanBase 需指明租户模式，使用 oceanbase4:mysql 或 oceanbase4:oracle')
        return p['mode']
    return 'mysql' if p['product']=='tidb' else 'postgresql'


def review_query(p,action,schema,table):
    """Produce SQL for an external database client. Never guess the identity of a live DSN."""
    if action not in ('tables','columns'):
        raise ValueError('国产库参考 SQL 当前支持 tables 和 columns，其他操作需使用对应只读连接')
    oracle=metadata_dialect(p)=='oracle'
    owner='OWNER' if oracle else 'TABLE_SCHEMA'
    source=('ALL_TAB_COLUMNS' if action=='columns' else 'ALL_TABLES') if oracle else 'information_schema.'+action
    names='TABLE_NAME'
    if action=='columns':
        names+=', COLUMN_NAME, DATA_TYPE, '+('NULLABLE' if oracle else 'IS_NULLABLE')
    scope=schema or '<DB_SCHEMA>'
    where=f"{owner} = '{scope}'"
    if table:
        where+=f"\n  AND TABLE_NAME = '{table}'"
    order='TABLE_NAME'+((', COLUMN_ID' if oracle else ', ORDINAL_POSITION') if action=='columns' else '')
    return f'SELECT {owner}, {names}\nFROM {source}\nWHERE {where}\nORDER BY {order}'
