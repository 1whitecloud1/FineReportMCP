"""Location-aware CPT A1 references, with conservative refusal for ambiguous expressions."""
from __future__ import annotations

from dataclasses import dataclass
import re

from lxml import etree as X

from .cell_io import address
from .cpt_changes import Conflict
from .xml_engine import parse_a1, to_a1

TOKEN=re.compile(
    r"(?<![\w.$!'@])(?:(?P<sheet>'(?:[^']|'')+'|[\w]+)!)?"
    r"(?P<a>\$?[A-Za-z]{1,3}\$?[1-9]\d{0,8})(?::(?P<b>\$?[A-Za-z]{1,3}\$?[1-9]\d{0,8}))?"
    r"(?![\w.$!(])")
DYNAMIC=re.compile(r'\b(?:INDIRECT|OFFSET|EVALUATE|CELL|ADDRESS|GETCELLVALUE)\s*\(|'
                   r'\bR\d+C\d+\b|(?<!\w)(?:\$?[a-zA-Z]{1,3}:\$?[a-zA-Z]{1,3}|\d+:\d+)(?!\w)|'
                   r'\[[^]]+\][^!]*!|#REF!',re.I)
FIELDS={'left','up','columnrow','sortarea','headerarea','cell','cellref','celladdress','coord','range',
        'cellrange','formula','expression','ref','targetcell','realatevalue','cellposition','sourcecell','area'}
TAGS={'attributes','formula','condition','cell','columnrow','ref','range','cellrange','columnrowrange',
      'sortarea','headerarea','expression','formuladict','eformuladict','celladdress','targetcell','cellref'}
LINKS={'hyperlink','link','reportlethyperlink'}
MAXCOL=18278
MAXROW=1000000


def coords(value):
    c,r=parse_a1(address(value.replace('$','')))
    if c>=MAXCOL or r>=MAXROW:
        raise ValueError('超出支持的工作表坐标范围')
    return c,r


def box(value):
    if not isinstance(value,str) or value.count(':')>1:
        raise ValueError('区域需为 A1 或 A1:B5')
    p=value.split(':')
    a,b=coords(p[0]),coords(p[-1])
    if a[0]>b[0] or a[1]>b[1]:
        raise ValueError('区域起点必须是左上角')
    return (*a,*b)


def overlaps(a,b):
    return a[0]<=b[2] and b[0]<=a[2] and a[1]<=b[3] and b[1]<=a[3]


def contains(a,b):
    return a[0]<=b[0]<=b[2]<=a[2] and a[1]<=b[1]<=b[3]<=a[3]


def _render(value,c,r):
    if not 0<=c<MAXCOL or not 0<=r<MAXROW:
        raise ValueError('公式移位越界')
    new=to_a1(c,r)
    if value.startswith('$'):
        new='$'+new
    if re.search(r'\$\d+$',value):
        new=re.sub(r'(\d+)$',r'$\1',new)
    return new


def literal(name):
    return name if re.fullmatch(r'[^\W\d]\w*',name) else "'"+name.replace("'","''")+"'"


def unquote(name):
    return name[1:-1].replace("''","'") if name and name[0]=="'" else name


@dataclass(frozen=True)
class Shift:
    axis:int
    start:int
    delta:int

    def index(self,pos):
        if pos<self.start:
            return pos
        if self.delta<0 and pos<self.start-self.delta:
            return None
        return pos+self.delta

    def apply(self,ref):
        p=list(coords(ref))
        p[self.axis]=self.index(p[self.axis])
        if p[self.axis] is None:
            raise ValueError('删除区域仍被引用：'+ref)
        return _render(ref,*p)


@dataclass(frozen=True)
class Translate:
    dx:int
    dy:int
    moving:tuple | None=None

    def apply(self,ref):
        x,y=coords(ref)
        if self.moving and not contains(self.moving,(x,y,x,y)):
            return ref
        dx=self.dx if self.moving or not ref.startswith('$') else 0
        dy=self.dy if self.moving or not re.search(r'\$\d+$',ref) else 0
        return _render(ref,x+dx,y+dy)


def _field(n,key,v):
    """literal, expression, opaque, or name. Never reinterpret literal user data as a reference."""
    tag=n.tag.lower()
    a=(key or '').lower()
    if tag in ('query','columnnames','columnnameslist','tabledata','style','frfont','finecolor'):
        return 'literal'
    if a in ('sheet','sheetname','targetsheet','sourcesheet'):
        return 'name'
    if tag=='content' and n.getparent() is not None and n.getparent().tag=='JavaScript':
        return 'script'
    if tag=='o' and not key and n.get('t') not in ('Formula','XMLable'):
        return 'literal'
    if a in ('class','id','widgetname','tablename','name','customname','columnname','key','value','column','label') and not v.strip().startswith('='):
        return 'literal'
    if a in FIELDS or tag in TAGS and not key or tag in LINKS and a in ('url','target','href'):
        return 'expression'
    if tag in ('text','name','title','label','columnname','seriesname','reportletname','path','databasename'):
        return 'literal'
    if not key and tag in ('rowheight','columnwidth','sql','columnnames','data','config'):
        return 'literal'
    if v.lstrip().startswith('=') and (tag in ('o','chart','hyperlink','condition') or a.endswith('formula')):
        return 'expression'
    return 'opaque'


def _owner(n):
    return next((p for p in (n,*n.iterancestors()) if p.tag=='Report'),None)


def slots(root):
    for n in root.iter():
        if not isinstance(n.tag,str):
            continue
        for k,v in [(None,n.text),*n.attrib.items()]:
            if not v or not v.strip():
                continue
            kind=_field(n,k,v)
            if kind=='literal':
                continue
            if kind!='name' and not ('!' in v or TOKEN.search(v) or kind in ('expression','script') and DYNAMIC.search(v)):
                continue
            owner=_owner(n)
            yield n,k,v,kind,owner.get('name') if owner is not None else None


def require_movable_order(root):
    # Reordering changes numeric indices, not just sheet names. Do not guess which
    # vendor/plugin references are zero-based, one-based or resolved dynamically.
    numeric={'sheetindex','reportindex','targetsheetindex','sourcesheetindex','activesheetindex'}
    for n in root.iter():
        if not isinstance(n.tag,str):
            continue
        if n.tag.lower() in numeric or any(k.lower() in numeric for k in n.attrib) or (
                n.tag in ('Content','Formula','Attributes') and
                re.search(r'\b(?:getSheetByIndex|getReportByIndex|getSheet|getReport|SHEETINDEX)\s*\(',
                          n.text or '',re.I)):
            raise Conflict('V001','存在按序号定位的工作表引用',path=root.getroottree().getpath(n))


def inventory(root):
    refs=[]
    for node,prop,value,kind,owner in slots(root):
        location=root.getroottree().getpath(node)
        if kind=='name':
            refs.append(dict(sheet=owner,target=value,path=location,field=prop,kind='name'))
            continue
        for match in TOKEN.finditer(value):
            sheet=unquote(match['sheet'])
            if sheet is not None:
                refs.append(dict(sheet=owner,target=sheet,path=location,field=prop or '#text',
                                 kind=kind,ref=match[0]))
        if kind=='expression' and DYNAMIC.search(value):
            refs.append(dict(sheet=owner,target=None,path=location,field=prop or '#text',kind='dynamic'))
    return refs


def _writeback_coords(root,target,shift):
    """Native DML fields use zero-based numeric ColumnRow, not formula text.

    Shift both individual fields and groups, including nested submit jobs. Never
    let a neighbouring occupied cell mask a stale mapping after an insert/delete.
    """
    changes=[]
    for report in root.findall('Report'):
        if report.get('name')!=target:
            continue
        for node in report.findall('ReportWriteAttr//ColumnRow'):
            location=root.getroottree().getpath(node)
            parent=node.getparent()
            if parent.tag=='ColumnRowGroup':
                parent=parent.getparent()
            if (parent.tag!='ColumnConfig' or len(node) or set(node.attrib)!={'row','column'}
                    or not all(re.fullmatch('[0-9]+',n) for n in node.attrib.values())):
                raise Conflict('V001','填报坐标包含未知结构，无法安全移动',path=location)
            col,row=int(node.get('column')),int(node.get('row'))
            if col>=MAXCOL or row>=MAXROW:
                raise Conflict('V001','填报坐标越界',path=location)
            old=to_a1(col,row)
            try:
                new=shift.apply(old)
            except ValueError as exc:
                raise Conflict('V001','填报字段仍引用待删除或无效坐标 '+old,path=location) from exc
            if new!=old:
                x,y=coords(new)
                node.set('column',str(x))
                node.set('row',str(y))
                changes.append(dict(path=location,field='ColumnRow',before=old,after=new))
    return changes


def rewrite(root,target,*,sheet_name=None,delete=False,shift=None,only=None,scope=None,
            copy=False,available=None,excluded=None):
    """Rewrite a complete request in memory. Callers publish only after all edges succeed."""
    result=_writeback_coords(root,target,shift) if shift and not copy else []
    names={item.get('name') for item in root.findall('.//Parameter/Attributes')+root.findall('.//WidgetName')}
    for n,prop,value,kind,owner in slots(root):
        if scope is not None:
            owner=scope
        if excluded is not None and (excluded is n or any(p is excluded for p in n.iterancestors())):
            continue
        if only is not None and n is not only and all(a is not only for a in n.iterancestors()):
            continue
        location=root.getroottree().getpath(n)
        def refuse(reason):
            raise Conflict('V001',reason,path=location,field=prop or '#text',references=result)
        if kind=='name':
            if value!=target:
                continue
            if delete:
                refuse('工作表仍有名称引用')
            updated=sheet_name or value
        else:
            # Excel-style double-quoted literals are independent from formula syntax.
            parts=re.split(r'("(?:[^"]|"")*")',value)
            expression=' '.join(parts[::2])
            if kind=='expression' and DYNAMIC.search(expression) and (owner in (None,target) or target in value or delete or sheet_name):
                refuse('动态、外部或整行整列引用不能安全改写')
            if kind=='script' and (owner in (None,target) or target in value):
                refuse('脚本包含位置引用，需先在设计器确认')
            if kind=='opaque' and (sheet_name or delete) and target not in value:
                continue
            if '!' in expression and (literal(target)+'!' in expression or target+'!' in expression) and not any(
                unquote(mm['sheet'])==target for mm in TOKEN.finditer(expression)):
                refuse('无法解析工作表引用')
            def sub(mat):
                qualifier=unquote(mat['sheet'])
                if shift and any(ref and ref.startswith('$') and ref[1:] in names for ref in (mat['a'],mat['b'])):
                    refuse('参数名和绝对列坐标存在歧义')
                if qualifier and available is not None and qualifier not in available:
                    refuse('跨模板目标缺少引用工作表 '+qualifier)
                if qualifier is not None and qualifier!=target and not copy:
                    return mat[0]
                if qualifier is None and (owner!=target or shift is None):
                    if shift is not None and owner is None and kind=='expression':
                        refuse('引用无所属工作表')
                    return mat[0]
                if kind!='expression':
                    refuse('未知扩展含引用，无法安全调整')
                if delete:
                    refuse('其他区域仍引用待删除工作表')
                if qualifier and sheet_name:
                    return literal(sheet_name)+mat[0][len(mat['sheet']):]
                if shift is None:
                    return mat[0]
                if isinstance(shift,Translate) and shift.moving and mat['b']:
                    area=box(mat['a']+':'+mat['b'])
                    if overlaps(shift.moving,area) and not contains(shift.moving,area):
                        refuse('移动将切断区域公式')
                prefix=(mat['sheet']+'!') if qualifier else ''
                try:
                    return prefix+shift.apply(mat['a'])+(':'+shift.apply(mat['b']) if mat['b'] else '')
                except ValueError as e:
                    refuse(str(e))
            for i in range(0,len(parts),2):
                parts[i]=TOKEN.sub(sub,parts[i])
            updated=''.join(parts)
        if updated!=value:
            if prop is None:
                n.text=X.CDATA(updated)
            else:
                n.set(prop,updated)
            result.append(dict(path=location,field=prop or '#text'))
    return result
