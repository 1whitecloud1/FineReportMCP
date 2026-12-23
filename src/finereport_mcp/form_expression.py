"""Bounded, non-executable subset of native validation and disabled conditions."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import operator
import re

from .cell_io import address, keys, named, number

OPS = {"=":operator.eq, "<>":operator.ne, "<":operator.lt, "<=":operator.le,
       ">":operator.gt, ">=":operator.ge}
TOKEN = re.compile(r'''(?:\s+|"[^"]*"|'[^']*'|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\$?\w+|<=|>=|<>|[=<>+,()])''')
REF = re.compile(r"[A-Z]{1,3}[1-9]\d{0,9}$")
FUNCS = dict(AND=(2,32), OR=(2,32), NOT=(1,1), LEN=(1,1), UPPER=(1,1), TRIM=(1,1),
             TODAY=(0,0), SUM=(1,1), GREPARRAY=(2,2), INDEXOFARRAY=(2,2), EXACT=(2,2))


def parse(formula):
    """Parse once. No arbitrary FR function calls, JS, SQL or eval."""
    if not isinstance(formula,str) or len(formula)>2048:
        raise ValueError("公式为空或过长")
    raw=formula.strip().removeprefix('=')
    parts=TOKEN.findall(raw)
    if ''.join(parts)!=raw or len(parts)>500:
        raise ValueError("不支持的公式字符或长度")
    items=iter([s for s in parts if not s.isspace()]+[''])
    token=next(items)
    def pop():
        nonlocal token
        if not token:
            raise ValueError("公式不完整")
        old,token=token,next(items)
        return old

    def expr(depth=0, precedence=0):
        if depth>24:
            raise ValueError("公式层级过深")
        t=pop()
        upper=t.upper()
        if t=='(':
            tree=expr(depth+1)
            if pop()!=')':
                raise ValueError("缺少右括号")
        elif token=='(' and upper in FUNCS:
            pop()
            args=[]
            if token!=')':
                args.append(expr(depth+1))
                while token==',':
                    pop()
                    args.append(expr(depth+1))
            lo,hi=FUNCS[upper]
            if pop()!=')' or not lo<=len(args)<=hi:
                raise ValueError("函数参数不正确")
            tree=(upper,*args)
        elif t[0] in "\"'":
            tree=('str',t[1:-1])
        elif t[0].isdigit() or t.startswith('-'):
            tree=('num',numeric(t))
        elif REF.fullmatch(upper):
            tree=('cell',upper)
        elif upper in ('ITEM','INDEX'):
            tree=(upper,)
        elif t.startswith('$'):
            tree=('param',t[1:])
        else:
            raise ValueError("未支持的函数或标识符")
        while token in OPS or token=='+':
            p=2 if token=='+' else 1
            if p<=precedence:
                break
            op=pop()
            tree=(op,tree,expr(depth+1,p))
        return tree
    result=expr()
    if token:
        raise ValueError("公式末尾有未识别表达式")
    return result


def numeric(v):
    try:
        n=Decimal(str(v))
    except (ValueError,InvalidOperation):
        raise ValueError("数值缺失或非数字") from None
    if not n.is_finite() or abs(n.as_tuple().exponent)>60 or len(n.as_tuple().digits)>48:
        raise ValueError("数值超过离线计算范围")
    return n


def refs(tree):
    if tree[0]=='cell':
        return {tree[1]}
    return {c for x in tree[1:] if isinstance(x,tuple) for c in refs(x)}


def literal(value):
    if isinstance(value,str):
        if not re.fullmatch(r'[\w .:/-]{0,100}',value):
            raise ValueError("条件常量含特殊字符")
        return '"'+value+'"'
    return str(number(value,-1e15,1e15))


def comparison(rule):
    op=rule.get('op')
    if op not in OPS or ('value' in rule)==('other' in rule):
        raise ValueError("比较需 op 和 value 或 other 二选一")
    rhs=address(rule['other']) if 'other' in rule else literal(rule['value'])
    return address(rule.get('cell'))+op+rhs


def compile_rule(spec):
    """Generate only named formula shapes. Native arrays use separate non-expanding helper cells."""
    kind=spec.get('operator')
    common={'name','operator','message','cell','action'}
    c=address(spec.get('cell'))
    options={
        'not_empty':set(), 'normalized':set(), 'required_if':{'when'}, 'empty_if':{'when'},
        'date_range':{'start','end'}, 'group_sum':{'group','limit','used','arrays'},
        'unique':{'group','arrays'}, 'sum_limit':{'limit','array'},
        'allowed':{'values'}, 'block_if':{'op','value','other'}}
    if kind in OPS:
        keys(spec,common|{'value','other'})
        if 'value' in spec:
            number(spec['value'],-1e15,1e15)
        result=comparison(dict(spec,op=kind))
    elif kind in options:
        keys(spec,common|options[kind],kind)
        if kind=='not_empty':
            result=f'LEN({c})>0'
        elif kind=='normalized':
            result=f'EXACT({c},UPPER(TRIM({c})))'
        elif kind=='allowed':
            vals=spec.get('values')
            if not isinstance(vals,list) or not 1<=len(vals)<=24:
                raise ValueError("values 需要 1–24 个枚举值")
            tests=[c+'='+literal(v) for v in vals]
            result='OR('+','.join(tests)+')' if len(tests)>1 else tests[0]
        elif kind=='block_if':
            result='NOT('+comparison(spec)+')'
        elif kind.endswith('_if'):
            w=spec.get('when')
            keys(w,{'op','cell','value','other'},'when')
            result=f'OR(NOT({comparison(w)}),LEN(TRIM({c}))'+('>0)' if kind=='required_if' else '=0)')
        elif kind=='date_range':
            end=spec.get('end','today')
            upper='TODAY()' if end=='today' else address(end)
            result=f'AND({c}>={address(spec.get("start"))},{c}<={upper})'
        elif kind=='sum_limit':
            result=f'SUM({address(spec.get("array"))})<={address(spec.get("limit"))}'
        else:
            a=spec.get('arrays')
            g=address(spec.get('group'))
            if g==c or not isinstance(a,list) or len(a)!=2:
                raise ValueError("group 与 cell 不能相同，arrays 按分组列、数值列顺序传两个汇总区辅助格")
            ga,ca=map(address,a)
            if len({ga,ca,g,c})!=4:
                raise ValueError("辅助格和源格不能重复")
            pred=f'INDEXOFARRAY({ga},INDEX)={g}'
            if kind=='group_sum':
                used='+'+address(spec['used']) if 'used' in spec else ''
                result=f'SUM(GREPARRAY({ca},{pred})){used}<={address(spec.get("limit"))}'
            else:
                result=f'LEN(GREPARRAY({ca},AND({pred},UPPER(TRIM(ITEM))=UPPER(TRIM({c})))))<=1'
    else:
        raise ValueError("operator 支持数值或跨格比较、not_empty、required_if、empty_if、date_range、normalized、group_sum、sum_limit、unique、allowed、block_if")
    parse(result)
    return '='+result


def helper_map(rule):
    if rule.get('operator') in ('group_sum','unique'):
        return dict(zip(map(address,rule['arrays']),map(address,[rule['group'],rule['cell']])))
    if rule.get('operator')=='sum_limit':
        return {address(rule['array']):address(rule['cell'])}
    return {}


def helper_source(cells,coord):
    node=cells.get(coord)
    if node is None or node.find('Widget') is not None or node.find('Expand[@dir="0"]') is not None:
        return None
    s=node.findtext("O/Attributes","").strip().upper().removeprefix('=')
    if REF.fullmatch(s) and node.find('O[@class="com.fr.base.Formula"]') is not None:
        parent=node.find('Expand')
        if parent is not None and parent.get('left'):
            return None
        src=cells.get(s)
        if src is not None and int(node.get('r'))>int(src.get('r')):
            return s
    return None


def checked_rule(rule,cells):
    named(rule.get('name'),'规则名称')
    result=compile_rule(rule)
    missing=sorted(c for c in refs(parse(result))|{address(rule['cell'])} if cells.get(c) is None)
    if missing:
        raise ValueError("引用单元格不存在或不唯一 "+','.join(missing))
    if rule.get('operator') in ('group_sum','unique','sum_limit'):
        src=cells[address(rule['cell'])]
        if rule.get('group') and cells[address(rule['group'])].get('r')!=src.get('r'):
            raise ValueError('分组和数值列必须是同一明细行')
        if not any(n is not None and n.get('r')==src.get('r') and n.find("Expand[@dir='0']") is not None
                   for n in cells.values()):
            raise ValueError('汇总源行缺少纵向扩展格')
    for helper,src in helper_map(rule).items():
        if helper_source(cells,helper)!=src:
            raise ValueError(f"{helper} 应在明细下方，独立公式 ={src}，不能随行扩展")
    return result


def flag(x):
    if type(x) is not bool:
        raise ValueError("公式没有返回布尔结果")
    return x


def evaluate(tree,values,arrays=None,params=None,today=None,*,item=None,index=None,budget=None):
    """Evaluate a bounded AST against caller-supplied values, never workbook scripts."""
    if budget is None:
        budget=[100000]
    budget[0]-=1
    if budget[0]<0:
        raise ValueError("回放计算量过大，请缩小用例")
    op,*args=tree
    if op in ('num','str'):
        return args[0]
    if op=='cell':
        if args[0] in (arrays or {}):
            return arrays[args[0]]
        if args[0] not in values:
            raise ValueError("缺少格值 "+args[0])
        return values[args[0]]
    if op=='param':
        if args[0] not in (params or {}):
            raise ValueError("缺少参数 "+args[0])
        return params[args[0]]
    if op=='TODAY':
        return date.fromisoformat(today) if today else date.today()
    if op in ('ITEM','INDEX'):
        if index is None:
            raise ValueError("数组上下文缺失")
        return item if op=='ITEM' else index
    def run(a,v=item,i=index):
        return evaluate(a,values,arrays,params,today,item=v,index=i,budget=budget)
    a=run(args[0])
    if op=='GREPARRAY':
        if not isinstance(a,list) or index is not None:
            raise ValueError("需要一维数组")
        return [v for i,v in enumerate(a) if flag(run(args[1],v,i))]
    if op=='INDEXOFARRAY':
        if not isinstance(a,list) or args[1]!=('INDEX',) or index is None:
            raise ValueError("缺少对应行")
        return a[index]
    if op=='SUM':
        if not isinstance(a,list):
            raise ValueError("不能证明跨行汇总范围")
        return sum(map(numeric,a),Decimal(0))
    if op=='LEN':
        return Decimal(len(a if isinstance(a,list) else '' if a is None else str(a)))
    if op in ('TRIM','UPPER'):
        s='' if a is None else str(a)
        return s.strip() if op=='TRIM' else s.upper()
    if op=='NOT':
        return not flag(a)
    if op in ('AND','OR'):
        flags=[flag(a)]+[flag(run(x)) for x in args[1:]]
        return all(flags) if op=='AND' else any(flags)
    b=run(args[1])
    if op=='+':
        return numeric(a)+numeric(b)
    if op=='EXACT':
        return isinstance(a,str) and isinstance(b,str) and a==b
    if op in OPS:
        if isinstance(a,list) or isinstance(b,list):
            raise ValueError("不支持数组间直接比较")
        if isinstance(a,date) or isinstance(b,date) or (op not in ('=','<>') and
                any(isinstance(v,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',v) for v in (a,b))):
            a,b=date.fromisoformat(str(a)),date.fromisoformat(str(b))
        elif op not in ('=','<>') or any(isinstance(v,(int,float,Decimal)) for v in (a,b)):
            a,b=numeric(a),numeric(b)
        return OPS[op](a,b)
    raise ValueError("不支持的运算")
