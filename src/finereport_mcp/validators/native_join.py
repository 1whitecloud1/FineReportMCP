"""Advisory SQL join review. No SQL rewrites, schema assumptions or gate exemptions."""
import re
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError


def join_review(sql, *, target=None):
    if not re.search(r'\bjoin\b',sql,re.I):
        return []
    if len(sql)>64000 or '$'+'{' in sql:
        return [_manual('包含动态片段或查询过长，请在参数展开前后分别核对关联条件。')]
    try:
        trees=parse(sql)
        if len(trees)!=1 or not isinstance(trees[0],exp.Query):
            return [_manual('需要单条可解析的查询。')]
        results=[]
        for select in trees[0].find_all(exp.Select):
            for join in select.args.get('joins') or []:
                results.append(_join(select,join,target))
                if len(results)==100:
                    return results+[_manual('仅逐项分析前 100 个关联。')]
        return results
    except (SqlglotError,ValueError,TypeError,RecursionError,KeyError,AttributeError,IndexError):
        return [_manual('方言或查询结构未识别，不能据此删去关联。')]


def _manual(reason):
    return dict(decision='review',reason=reason,advice='保留原查询，人工检查关联键、行数与过滤范围。',tools=[])


def _join(q,j,target):
    alias=j.this.alias_or_name
    side=(j.side or j.kind or 'INNER').upper()
    on=j.args.get('on')
    result=dict(alias=alias,join_type=side,decision='keep',tools=['fr_schema_columns'])
    def retain(reason):
        return dict(result,reason=reason,advice='保留必要关联。先按业务键核对两侧粒度，必要时先汇总明细再关联，复核行数和金额。')
    if isinstance(j.this,exp.Subquery):
        return retain('派生表可能已按业务键汇总或去重，拆开会改变明细粒度。')
    if not isinstance(j.this,exp.Table) or not alias or side not in ('INNER','LEFT') or j.kind not in ('','INNER','OUTER'):
        return retain('复杂连接可能改变保留行的范围。')
    if not isinstance(on,exp.EQ) or not all(isinstance(c,exp.Column) and c.table for c in (on.this,on.expression)):
        return retain('非单一明确的等值键，不能直接换成字典。')
    rhs=alias.casefold()
    is_right=lambda col:col.table.casefold()==rhs
    if is_right(on.this)==is_right(on.expression):
        return retain('无法确认左右关联键。')
    right,left=(on.this,on.expression) if is_right(on.this) else (on.expression,on.this)
    key=f'{left.table}.{left.name}'
    lookup=f'{right.table}.{right.name}'
    result.update(key=key,lookup=lookup)
    if any(q.args.get(k) is not None for k in ('where','group','having','order','qualify','distinct','limit','offset','windows')):
        for clause in ('where','group','having','order','qualify'):
            node=q.args.get(clause)
            if node is not None and any(not c.table or is_right(c) for c in node.find_all(exp.Column)):
                return retain('关联字段影响筛选、权限、分组或排序，显示字典无法保证同一结果。')
        if any(q.args.get(k) is not None for k in ('distinct','limit','offset','windows','group','having','qualify')):
            return retain('含去重、分页、窗口或分组，先确认结果粒度。')
    if q.find(exp.Subquery,exp.AggFunc,exp.Window,exp.Star) is not None:
        return retain('存在聚合、窗口、子查询或星号投影。跨表计算优先在数据库完成。')
    for other in q.args.get('joins') or []:
        if other is not j and (other.args.get('on') is None or any(
                not c.table or is_right(c) for c in other.find_all(exp.Column))):
            return retain('此表参与后续关联链，单独去掉会丢失关联键。')
    fields=[]
    for col in q.selects:
        node=col.this if isinstance(col,exp.Alias) else col
        if not isinstance(node,exp.Column) or not node.table:
            return retain('存在计算或未限定来源的列，无法证明仅供显示。')
        if is_right(node):
            fields.append(node.name)
    result['fields']=fields
    if side!='LEFT' or not fields:
        return retain('内连接会排除未匹配行，或关联本身会改变行数。仅在证明键唯一且完全匹配后考虑字典。')
    if target=='fvs':
        return retain('FVS 图表依赖数据集投影。可共用同粒度查询，不能直接套用 CPT 父子格。')
    if len(fields)==1 and fields[0]!=right.name:
        return dict(result,decision='dictionary_if_unique',reason='右表只输出一个显示字段，需核实它不参与后续计算。',
                    advice=f'CPT 保留原键 {key}，以 {lookup} 为实际值、{alias}.{fields[0]} 为显示值配置数据字典。'
                    '先验证右键唯一、缺失和空值的显示一致，并比对改前后行数和总额。FVS 图表先核对字段绑定。',
                    tools=['fr_set_cell_display','fr_set_widget_dictionary','fr_set_param_dictionary','fr_check_dictionary_quality'])
    return dict(result,decision='detail_if_display_only',reason='右表输出多列或键值，需核对是否只为主从排版。',
                advice=f'CPT 仅作主从展示时可分成两个数据集。主格按 {key} 分组向下扩展，明细格设置父格，'
                f'按 {lookup} 等于当前父格筛选。核对无明细的主记录和一对多行数。大表先限制查询范围，避免逐行访问数据库。',
                tools=['fr_set_data_column','fr_set_data_filter','fr_validate_grid_logic'])
