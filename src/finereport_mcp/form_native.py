"""FineReport 11 native form behavior. Only modify explicitly selected cells and controls."""
from __future__ import annotations

import re
from typing import Any
from lxml import etree as X
from .cell_io import address, child, drop, keys, named, number, put, text
from .cpt_changes import source
from .storage import unique
from .writeback_model import cell_index, label, visitors
from .xml_engine import parse_a1, to_a1


def image_preview(widget,enabled):
    # Scope the file event to this editor. Never read another file input or send the image elsewhere.
    old=widget.findall("Listener[@event='afterinit']")
    if old:
        node=unique(old,'afterinit')
        if not text(node,'JavaScript/Content').startswith('// frImagePreview'):
            raise ValueError('已有自定义 afterinit，不能替换')
        widget.remove(node)
    if not enabled:
        return
    attr=child(widget,'FileAttr')
    if not attr.get('accept'):
        attr.set('accept','jpg|jpeg|png|gif|webp')
    limit=int(float(attr.get('maxSize','0'))*1024)
    script="""// frImagePreview
var host=this.element || this.el || this.$el;
var box=host && (host[0] || host);
if(box && box.addEventListener && !box._frThumb){
 var img=document.createElement("img");
 img.style.cssText="max-width:100%;max-height:100%;object-fit:contain;display:none";
 box.appendChild(img);
 box._frThumb=img;
 box.addEventListener("change",function(e){
  var f=e.target.files && e.target.files[0];
  img.style.display="none";
  img.removeAttribute("src");
  if(!f || !/^image[/](png|jpeg|gif|webp|bmp)$/.test(String(f.type).toLowerCase()) || (LIMIT>0 && f.size>LIMIT)){return;}
  var u=URL.createObjectURL(f);
  img.onload=img.onerror=function(){URL.revokeObjectURL(u);};
  img.src=u;
  img.style.display="block";
 },true);
}""".replace('LIMIT',str(limit))
    listener=X.SubElement(widget,'Listener',event='afterinit')
    action=X.SubElement(listener,'JavaScript',{'class':'com.fr.js.JavaScriptImpl'})
    X.SubElement(action,'Parameters')
    put(action,'Content',script)


def set_policy(c,spec):
    if isinstance(spec,str):
        spec={'mode':spec}
    keys(spec,{'mode','value','formula'},'insert_policy')
    mode=spec.get('mode')
    if mode not in ('empty','original','default'):
        raise ValueError('insert_policy 使用 empty、original 或 default')
    old=c.findall('CellInsertPolicy')
    if len(old)>1 or any(x.tag not in ('InsertPolicy','O') for n in old for x in n):
        raise ValueError('原插入行策略有未知扩展')
    if mode!='default' and len(spec)!=1:
        raise ValueError('仅 default 策略支持 value 或 formula')
    drop(c,'CellInsertPolicy')
    policy=child(c,'CellInsertPolicy')
    if mode=='original':
        put(policy,'InsertPolicy','copy')
    if mode=='default':
        if ('value' in spec)==('formula' in spec):
            raise ValueError('默认值需要 value 或 formula 二选一')
        put(policy,'InsertPolicy','default')
        if 'formula' in spec:
            from .form_expression import parse
            code=named(spec['formula']).removeprefix('=')
            parse(code)
            node=X.SubElement(policy,'O',{'t':'XMLable','class':'com.fr.base.Formula'})
            put(node,'Attributes','='+code)
        else:
            v=spec['value']
            if type(v) in (float,int):
                put(policy,'O',str(number(v,-1e15,1e15)))
                child(policy,'O').set('t','N')
            elif isinstance(v,str) and len(v)<=1000:
                put(policy,'O',v)
            else:
                raise ValueError("默认值使用文本或数值")


def policy_of(c):
    mode=text(c,'CellInsertPolicy/InsertPolicy')
    return {'copy':'original','default':'default','':'empty','null':'empty'}.get(mode,'unknown')


def _axis(report,items,columns):
    if not isinstance(items,list) or len(items)>10000:
        raise ValueError("隐藏行列应为位置数组")
    tag='ColumnWidth' if columns else 'RowHeight'
    node=child(report,tag)
    sizes=[int(s) for s in (node.text or '').split(',') if s.strip()]
    default=int(node.get('defaultValue',2743200 if columns else 723900))
    for item in items:
        if columns:
            if not isinstance(item,str) or not re.fullmatch('[A-Za-z]{1,3}',item):
                raise ValueError("hide_columns 使用列名数组")
            i=parse_a1(address(item+'1'))[0]
        else:
            i=number(item,1,100000,integer=True)-1
        if i>=len(sizes):
            sizes.extend([default]*(i+1-len(sizes)))
        sizes[i]=0
    node.text=X.CDATA(','.join(map(str,sizes)))


def filter_fields(dml):
    """Only allow exactly our bounded, non-empty row predicate on mapped cells."""
    conditions=dml.findall('Condition')
    if len(conditions)!=1:
        return []
    n=conditions[0]
    if (dict(n.attrib)!={'class':'com.fr.data.condition.FormulaCondition'} or len(n)!=1 or
            n[0].tag!='Formula' or len(n[0]) or n[0].attrib):
        return []
    s=text(n,'Formula')
    fields=re.findall(r'LEN\(TRIM\(([A-Z]{1,3}\d+)\)\)>0',s)
    if not fields or len(set(fields))!=len(fields) or s!=predicate(fields):
        return []
    try:
        row=parse_a1(fields[0])[1]
        mapped={to_a1(int(c.get('column')),row) for n in dml.findall('ColumnConfig')
                if n.get('isKey')!='true' for c in n.findall('ColumnRow') if int(c.get('row'))==row}
    except (TypeError,ValueError):
        return []
    return fields if set(fields)==mapped else []


def predicate(fields):
    terms=[f'LEN(TRIM({k}))>0' for k in fields]
    return 'OR('+','.join(terms)+')' if len(terms)>1 else terms[0]


def _filter(doc,spec):
    keys(spec,{'submitter','fields'},'row_filter')
    sub=unique([v for v in visitors(doc.report.find('ReportWriteAttr')) if label(v)==spec.get('submitter')],'明细提交器')
    dml=unique(sub.findall('DMLConfig'),'明细 DML')
    attrs=spec.get('fields')
    if not isinstance(attrs,list) or not 1<=len(attrs)<=30:
        raise ValueError('fields 传 1–30 个明细业务格，不能包含行号')
    fields=[address(k) for k in attrs]
    if len({parse_a1(k)[1] for k in fields})!=1:
        raise ValueError('明细业务格应同行')
    row=parse_a1(fields[0])[1]
    if not any(n.get('r')==str(row) and n.find('Expand[@dir="0"]') is not None for n in doc.report.findall('CellElementList/C')):
        raise ValueError('仅能筛选纵向扩展明细')
    nonkeys={to_a1(int(c.get('column')),int(c.get('row'))) for n in dml.findall('ColumnConfig')
             if n.get('isKey')!='true' for c in n.findall('ColumnRow') if int(c.get('row'))==row}
    if nonkeys!=set(fields):
        raise ValueError('fields 应完整覆盖明细行的非键写入格，不得含键或遗漏可写列')
    cond=child(dml,'Condition')
    if (len(cond) or cond.get('class','com.fr.data.condition.ListCondition')!='com.fr.data.condition.ListCondition') and not filter_fields(dml):
        raise ValueError("已有自定义提交条件，禁止覆盖")
    cond.set('class','com.fr.data.condition.FormulaCondition')
    put(cond,'Formula',predicate(fields))
    if filter_fields(dml)!=fields:
        raise ValueError('未能确认明细筛选来源')


def _message(doc,item):
    from .form_expression import checked_rule
    keys(item,{'coord','rule','unit'},'group_messages')
    rule=item['rule']
    if rule.get('operator')!='group_sum':
        raise ValueError('动态额度提示使用 group_sum')
    checked_rule(rule,cell_index(doc.report))
    dest=address(item['coord'])
    if parse_a1(dest)[1]!=parse_a1(rule['cell'])[1]:
        raise ValueError('提示格与明细必须同行')
    unit=item.get('unit','')
    if not isinstance(unit,str) or not re.fullmatch(r'[\w% ]{0,12}',unit):
        raise ValueError('单位只支持简短文字')
    g=address(rule['group'])
    cell=doc.cell(dest,True)
    if cell.find('O') is not None or cell.find('Widget') is not None:
        raise ValueError('动态提示需空白目标格')
    run=checked_rule(rule,cell_index(doc.report))[1:]
    lhs,rhs=run.split('<=')
    formula=f'=IF(LEN({g})=0,"",IF({run},"",{g}&" 超出 "&({lhs}-{rhs})&"{unit}"))'
    obj=X.Element('O',{'t':'XMLable','class':'com.fr.base.Formula'})
    put(obj,'Attributes',formula)
    cell.insert(0,obj)
    child(cell,'Expand').attrib.update(dict(leftParentDefault='false',left=g))
    set_policy(cell,'original')


def configure(doc,spec):
    from . import param_model as pm
    keys(spec,{'insert_policies','copy_formulas','hide_rows','hide_columns','panel',
               'group_messages','row_filter'},'behavior')
    for key in ('hide_rows','hide_columns'):
        if key in spec:
            _axis(doc.report,spec[key],key=='hide_columns')
    for idx in spec.get('copy_formulas',[]):
        row=number(idx,1,100000,integer=True)-1
        targets=[c for c in doc.report.findall('CellElementList/C')
                 if c.get('r')==str(row) and c.find('O[@class="com.fr.base.Formula"]') is not None]
        if not targets:
            raise ValueError('该行没有可继承公式')
        for c in targets:
            set_policy(c,'original')
    for k,v in spec.get('insert_policies',{}).items():
        set_policy(doc.cell(address(k)),v)
    for item in spec.get('panel',[]):
        keys(item,{'name','visible','enabled','label','bounds','mobile'},'panel')
        w=pm.find(pm.layout(doc.root),item['name'])
        pm.apply_widget(doc.root,w,{k:v for k,v in item.items() if k!='name'})
    if 'row_filter' in spec:
        if doc.report.find('ReportWriteAttr') is None:
            raise ValueError("请先配置提交器")
        _filter(doc,spec['row_filter'])
    for item in spec.get('group_messages',[]):
        _message(doc,item)


def behavior(report):
    cells=cell_index(report)
    active={c.get('r') for c in cells.values() if c is not None and c.find('Expand[@dir="0"]') is not None}
    policies={}
    missing=[]
    files=[]
    for k,c in cells.items():
        if c is None:
            continue
        if c.get('r') in active or c.find('CellInsertPolicy') is not None:
            policies[k]=policy_of(c)
            if c.get('r') in active and c.find('O[@class="com.fr.base.Formula"]') is not None and policies[k]!='original':
                missing.append(k)
        if c.find('Widget/FileAttr') is not None:
            attr=c.find('Widget/FileAttr')
            sample=X.Element('Widget')
            X.SubElement(sample,'FileAttr',dict(attr.attrib))
            try:
                image_preview(sample,True)
                handlers=c.findall("Widget/Listener[@event='afterinit']")
                preview=len(handlers)==1 and text(handlers[0],'JavaScript/Content')==text(sample,'Listener/JavaScript/Content')
            except (ValueError,OverflowError):
                preview=False
            files.append(dict(coord=k,**{k:v for k,v in attr.attrib.items() if k in ('accept','maxlength','maxSize')},
                              preview=preview))
    def hidden(tag):
        return [i for i,s in enumerate(report.findtext(tag,'').split(',')) if s.strip()=='0']
    filters={}
    for attr in report.findall('ReportWriteAttr'):
        for v in visitors(attr):
            dml=v.find('DMLConfig')
            if dml is not None and filter_fields(dml):
                filters[label(v)]=filter_fields(dml)
    panel=[dict(name=n.find('WidgetName').get('name'),visible=n.find('WidgetAttr[@invisible="true"]') is None)
           for n in report.getroottree().getroot().findall('.//ReportParameterAttr//InnerWidget') if n.find('WidgetName') is not None]
    return dict(insert_policies=policies,missing_formula_copy=missing,
                hidden_rows=[x+1 for x in hidden('RowHeight')],hidden_columns=[to_a1(x,0)[:-1] for x in hidden('ColumnWidth')],
                row_filters=filters,files=files,panel=panel)


def fr_inspect_form_behavior(viewlet: str,sheet: str | None=None) -> dict:
    """读取插入策略、缺少公式继承的格、真正隐藏的行列、附件限制、参数面板及空行筛选。"""
    from .form_rules import sheet_of
    _,_,_,root,meta=source(viewlet)
    return dict(**meta,**behavior(sheet_of(root,sheet)),submit_executed=False)


def fr_configure_form_behavior(viewlet: str,behavior: dict[str,Any],sheet: str | None=None,
                               catalog: list[dict[str,Any]] | None=None,output_viewlet: str | None=None,
                               dry_run: bool=True,expected_source_sha256: str | None=None) -> dict:
    """另存填报行为，默认预检。behavior={copy_formulas:[6],insert_policies:{D6:"empty",G6:{mode:"default",value:1}},hide_rows:[4],hide_columns:["P"],panel:[{name:"L_mode",visible:false}],row_filter:{submitter:"lines",fields:["B6","D6","G6"]},group_messages:[{coord:"S6",rule:分组规则,unit:"件"}]}。row_filter 只过滤全空业务行，旧行须显式删除，另做有效明细数校验。"""
    from .writeback_builder import fr_build_writeback
    return fr_build_writeback(output_viewlet,{'behavior':behavior},viewlet=viewlet,sheet=sheet,
                              catalog=catalog,dry_run=dry_run,expected_source_sha256=expected_source_sha256)
