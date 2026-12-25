"""Bounded, non-executable subset of native validation and disabled conditions."""
from __future__ import annotations

from .storage import formula_node
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import operator
import re

from .cell_io import address, keys, named, number

OPS = {"=":operator.eq, "<>":operator.ne, "<":operator.lt, "<=":operator.le,
       ">":operator.gt, ">=":operator.ge}
TOKEN = re.compile(r'''(?:\s+|"[^"]*"|'[^']*'|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\w+\.select|\$?\w+|<=|>=|<>|&&|\|\||[&=<>+*/(),-])''',re.I)
PREC = {'||':1,'&&':2,**dict.fromkeys(OPS,3),'+':4,'-':4,'&':4,'*':5,'/':5}
REF = re.compile(r"[A-Z]{1,3}[1-9]\d{0,9}$")
FUNCS = dict(AND=(2,32), OR=(2,32), NOT=(1,1), LEN=(1,1), UPPER=(1,1), TRIM=(1,1),
             TODAY=(0,0), SUM=(1,1), GREPARRAY=(2,2), INDEXOFARRAY=(2,2), EXACT=(2,2),
             IF=(3,3), NVL=(2,2), ROUND=(2,2), SEQ=(0,0), COUNT=(1,1), ISNUMBER=(1,1))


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

    selecting=False
    def expr(depth=0, precedence=0):
        nonlocal selecting
        if depth>24:
            raise ValueError("公式层级过深")
        t=pop()
        upper=t.upper()
        if t=='(':
            tree=expr(depth+1)
            if pop()!=')':
                raise ValueError("缺少右括号")
        elif t=='-':
            tree=('-',('num',Decimal(0)),expr(depth+1,5))
        elif upper.endswith('.SELECT') and token=='(' and not selecting:
            pop()
            field=pop()
            if not re.fullmatch(r'\w+',field) or pop()!=',':
                raise ValueError('select 需要字段和筛选条件')
            selecting=True
            tree=('select',t[:-7],field,expr(depth+1))
            selecting=False
            if pop()!=')':
                raise ValueError('select 缺少右括号')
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
        elif t[0].isdigit():
            tree=('num',numeric(t))
        elif REF.fullmatch(upper):
            tree=('cell',upper)
        elif upper in ('ITEM','INDEX'):
            tree=(upper,)
        elif t.startswith('$'):
            tree=('param',t[1:])
        elif selecting and re.fullmatch(r'\w+',t):
            tree=('field',t)
        else:
            raise ValueError("未支持的函数或标识符")
        while token in PREC:
            p=PREC[token]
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
        'allowed':{'values'}, 'block_if':{'op','value','other'},
        'belongs_to':{'dataset','field','parent','parent_field'}}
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
        elif kind=='belongs_to':
            ds,field,parent=(spec.get(k,'') for k in ('dataset','field','parent_field'))
            if any(not re.fullmatch(r'[^\W\d]\w*',s) or REF.fullmatch(s.upper()) for s in (ds,field,parent)):
                raise ValueError('归属检查需要数据集名称及两个字段名')
            result=f'LEN({ds}.select({field},{field}={c} && {parent}={address(spec["parent"])}))>0'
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
        raise ValueError("operator 支持数值或跨格比较、not_empty、required_if、empty_if、date_range、normalized、group_sum、sum_limit、unique、allowed、block_if、belongs_to")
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
    if REF.fullmatch(s) and formula_node(node) is not None:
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
        if hasattr(values,'resolve'):
            return values.resolve(args[0])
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
    if op=='field':
        row=(params or {}).get(None,{})
        if args[0] not in row:
            raise ValueError('缺少样本字段 '+args[0])
        return row[args[0]]
    if op=='select':
        name,field,cond=args
        records=getattr(values,'datasets',{}).get(name)
        if not isinstance(records,list):
            raise ValueError('缺少样本数据集 '+name)
        result=[]
        for row in records:
            if not isinstance(row,dict) or field not in row:
                raise ValueError('缺少样本字段 '+name+'.'+field)
            if flag(evaluate(cond,values,arrays,{**(params or {}),None:row},today,budget=budget)):
                result.append(row[field])
        return result
    if op=='SEQ':
        if not hasattr(values,'ordinal'):
            raise ValueError('缺少扩展行序号')
        return values.ordinal
    if op in ('SUM','COUNT') and args[0][0]=='cell' and hasattr(values,'aggregate') and args[0][1] not in (arrays or {}):
        a=values.aggregate(args[0][1])
    else:
        a=run(args[0])
    if op=='IF':
        return run(args[1] if flag(a) else args[2])
    if op=='NVL':
        return run(args[1]) if a in (None,'',[]) else a
    if op=='ISNUMBER':
        return type(a) in (int,float,Decimal)
    if op=='GREPARRAY':
        if not isinstance(a,list) or index is not None:
            raise ValueError("需要一维数组")
        return [v for i,v in enumerate(a) if flag(run(args[1],v,i))]
    if op=='INDEXOFARRAY':
        if not isinstance(a,list) or args[1]!=('INDEX',) or index is None:
            raise ValueError("缺少对应行")
        return a[index]
    if op in ('SUM','COUNT'):
        if not isinstance(a,list):
            raise ValueError("不能证明跨行汇总范围")
        items=[v for v in a if v not in (None,'')]
        return sum(map(numeric,items),Decimal(0)) if op=='SUM' else len(items)
    if op=='LEN':
        return Decimal(len(a if isinstance(a,list) else '' if a is None else str(a)))
    if op in ('TRIM','UPPER'):
        s='' if a is None else str(a)
        return s.strip() if op=='TRIM' else s.upper()
    if op=='NOT':
        return not flag(a)
    if op in ('AND','OR','&&','||'):
        flags=[flag(a)]+[flag(run(x)) for x in args[1:]]
        return all(flags) if op in ('AND','&&') else any(flags)
    b=run(args[1])
    if op=='&':
        return ''.join('' if x is None else str(x) for x in (a,b))
    if op=='ROUND':
        places=numeric(b)
        if not -12<=places<=12 or places!=int(places):
            raise ValueError('精度超出范围')
        return numeric(a).quantize(Decimal(1).scaleb(-int(places)),rounding=ROUND_HALF_UP)
    if op=='-':
        return numeric(a)-numeric(b)
    if op=='*':
        return numeric(a)*numeric(b)
    if op=='/':
        return numeric(a)/numeric(b)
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
