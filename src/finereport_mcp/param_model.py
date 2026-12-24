"""FineReport's three parameter layers. XML writers operate on a private workbook only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import isfinite
import re
from types import SimpleNamespace

from lxml import etree as X

from .cell_io import attrs, boolean, child, drop, keys, named, number, put, text
from .cell_widgets import build_dictionary, describe_dictionary
from .data_columns import _schema
from .storage import unique
from .param_values import ReturnFormat
from .xml_engine import _extract_sql_params

# ButtonGroup itself is abstract in FR 11.5. Instantiate a native concrete button group.
TYPES = dict(text='TextEditor', number='NumberEditor', date='DateEditor', combo='ComboBox',
             combo_checkbox='ComboCheckBox', tree_combo='TreeComboBoxEditor', tree='TreeEditor',
             radio='RadioGroup', checkbox='CheckBox', checkbox_group='CheckBoxGroup',
             button_group='RadioGroup', button='FreeButton')
DATES = {'yyyy-MM-dd':'%Y-%m-%d', 'yyyy-MM':'%Y-%m', 'yyyy':'%Y',
         'yyyy-MM-dd HH:mm:ss':'%Y-%m-%d %H:%M:%S', 'yyyy/MM/dd':'%Y/%m/%d'}
TREES = {'tree','tree_combo'}
ARRAY = {'checkbox_group','combo_checkbox'}
CHOICES = {'combo','radio','button_group'} | ARRAY | TREES
LAYERS = ('dataset','template','widget')
TZ = timezone(timedelta(hours=8))
BASIC = {'name','label','type','default','allow_blank','date_format','bounds','visible','enabled',
         'tree','dictionary','mobile','columns','return_format'}
LOCATION = {'x','y','width','height'}


def ident(value):
    if not re.fullmatch(r'[^\W\d]\w{0,127}', named(value,'参数名')):
        raise ValueError('参数名需由字母、汉字、数字或下划线组成且不能以数字开头')
    return value


def kind(w):
    clazz = w.get('class','')
    return next((k for k,v in TYPES.items() if clazz=='com.fr.form.ui.'+v),'other')


def wname(w):
    return attrs(w,'WidgetName').get('name','')


def layout(root, create=False):
    ap = root.findall('ReportParameterAttr')
    if len(ap)>1:
        raise ValueError('多个参数面板，拒绝猜测')
    if not ap and not create:
        return
    attr = child(root,'ReportParameterAttr')
    if not ap or create and attr.find('Attributes') is None:
        X.SubElement(attr,'Attributes',showWindow='true',delayPlaying='true',windowPosition='1',
                     align='0',useParamsTemplate='true',currentIndex='0')
        if attr.find('PWTitle') is None:
            put(attr,'PWTitle','参数')
    ui = attr.find('ParameterUI')
    if ui is None and create:
        ui = X.SubElement(attr,'ParameterUI',{'class':'com.fr.form.main.parameter.FormParameterUI'})
        X.SubElement(ui,'Parameters')
        grid = X.SubElement(ui,'Layout',{'class':'com.fr.form.ui.container.WParameterLayout'})
        X.SubElement(grid,'WidgetName',name='para')
        X.SubElement(child(grid,'WidgetAttr'),'PrivilegeControl')
        X.SubElement(grid,'LCAttr',vgap='0',hgap='0',compInterval='0')
        submit = _new(grid,'formSubmit0','com.fr.form.parameter.FormSubmitButton')
        put(submit,'Text','查询')
        put(submit,'Hotkeys','enter')
        set_bounds(submit,dict(x=740,y=12,width=92,height=30))
        X.SubElement(child(grid,'MobileWidgetList'),'Widget',widgetName='formSubmit0')
        X.SubElement(grid,'Display',display='true')
        X.SubElement(grid,'Design_Width',design_width='960')
        X.SubElement(ui,'DesignAttr',width='960',height='60')
    if ui is None:
        return
    if create and (len(attr.findall('ParameterUI'))!=1 or len(ui.findall('Layout'))!=1):
        raise ValueError('无法唯一识别面板布局')
    grid=ui.find('Layout')
    if create and grid.get('class','').split('.')[-1] not in ('WParameterLayout','WAbsoluteLayout',''):
        raise ValueError('只支持参数面板和绝对布局')
    return grid


def widgets(grid):
    return grid.findall('Widget/InnerWidget') if grid is not None else []


def find(grid,name):
    return unique([w for w in widgets(grid) if wname(w)==name], '参数控件 '+named(name))


def _new(grid,name,clazz):
    box=X.Element('Widget',{'class':'com.fr.form.ui.container.WAbsoluteLayout$BoundsWidget'})
    other=grid.findall('Widget')
    grid.insert(grid.index(other[-1])+1 if other else len(grid),box)
    w=X.SubElement(box,'InnerWidget',{'class':clazz})
    X.SubElement(w,'WidgetName',name=name)
    X.SubElement(child(w,'WidgetAttr'),'PrivilegeControl')
    return w


def set_bounds(w,spec):
    keys(spec,LOCATION,'控件坐标')
    b=child(w.getparent(),'BoundsAttr')
    for key,v in spec.items():
        b.set(key,str(number(v,int(key in ('width','height')),100000,integer=True)))


def set_mobile(grid,name,show):
    boolean(show)
    mobile=child(grid,'MobileWidgetList')
    old=mobile.findall('Widget')
    matches=[x for x in old if x.get('widgetName')==name]
    if not show:
        for item in matches:
            mobile.remove(item)
    elif not matches:
        item=X.SubElement(mobile,'Widget',widgetName=name)
        before=next((i for i,x in enumerate(old) if x.get('widgetName')=='formSubmit0'),None)
        if before is not None:
            mobile.insert(before,item)


def default_node(t, value,fmt=None,return_format=None):
    if t not in TYPES:
        raise ValueError('不支持的类型 '+str(t))
    if fmt is not None and (t!='date' or fmt not in DATES):
        raise ValueError('日期格式需为 '+', '.join(DATES))
    o=X.Element('O')
    if value is None or value=='':
        raw=''
    elif t=='number':
        if type(value) not in (float,int) or not isfinite(value):
            raise ValueError('数字默认值需为有限数字')
        o.set('t','D')
        raw=str(value)
    elif t=='date':
        date=datetime.strptime(named(value),DATES[fmt or 'yyyy-MM-dd'])
        if date.strftime(DATES[fmt or 'yyyy-MM-dd'])!=value:
            raise ValueError('日期默认值与格式不一致')
        raw=str(int(date.replace(tzinfo=TZ).timestamp()*1000))
        o.set('t','Date')
    elif t in ARRAY:
        raw=(return_format or ReturnFormat()).encode(value)
    elif t=='checkbox':
        raw=boolean(value)
        o.set('t','B')
    elif not isinstance(value,str) or value.startswith('='):
        raise ValueError('默认值须为普通字符串，禁止注入公式')
    else:
        raw=value
    o.text=X.CDATA(raw.replace(']',']A'))
    return o


def _set_value(holder,t,value,fmt,return_format=None):
    old=holder.findall('O')
    if len(old)>1 or old and (len(old[0]) or set(old[0].attrib)-{'t'}):
        raise ValueError('原默认值为公式或带未知扩展，不自动覆盖')
    new=default_node(t,value,fmt,return_format)
    if old:
        new.tail=old[0].tail
        holder.replace(old[0],new)
    else:
        holder.append(new)


def get_default(parent,t,fmt=None,return_format=None):
    if parent is None or parent.find('O') is None:
        return None
    o=parent.find('O')
    value=text(parent,'O')
    if len(o):
        return {'type':o.get('t'),'formula':text(o,'Attributes')}
    if t in ARRAY:
        if return_format is None and parent.tag == 'widgetValue' and parent.getparent() is not None:
            return_format = ReturnFormat.read(parent.getparent())
        # Vendor writers may put a newline just before CDATA. Spaces in delimiters are significant.
        return (return_format or ReturnFormat()).split((o.text or '').strip('\r\n').replace(']A', ']'))
    try:
        if o.get('t')=='Date' and value:
            return datetime.fromtimestamp(int(value)/1000,TZ).strftime(DATES.get(fmt,'%Y-%m-%d'))
        if o.get('t') in ('I','D','N') and value:
            n=float(value)
            return n if isfinite(n) else value
        if o.get('t')=='B':
            return value.lower()=='true'
    except (ValueError,OverflowError,OSError):
        pass
    return value


def dictionary(root,w,spec):
    t=kind(w)
    if t not in CHOICES:
        raise ValueError('该控件不支持数据字典')
    keys(spec,{'levels','items','dataset','server_dataset','key','value','formula','clear'},'字典')
    if 'clear' in spec:
        if spec!={'clear':True} or type(spec['clear']) is not bool:
            raise ValueError('清除字典请只传 clear=true')
        levels=[]
    elif 'levels' in spec:
        levels=spec['levels']
        if len(spec)!=1 or t not in TREES or not isinstance(levels,list) or not 1<=len(levels)<=16:
            raise ValueError('树控件 levels 需为 1–16 项字典')
    else:
        if t in TREES and 'dataset' not in spec:
            raise ValueError('树字典需要树数据集或 levels')
        levels=[spec]
    for node in w.findall('Dictionary')+w.findall('TreeNodeAttr/Dictionary'):
        if node.get('class','').split('.')[-1] not in ('CustomDictionary','FormulaDictionary','TableDataDictionary'):
            raise ValueError('无法安全覆盖非标准字典')
        allowed={'CustomDictAttr','FormulaDict','EFormulaDict','FormulaDictAttr','TableDataDictAttr'}
        if any(n.tag not in allowed for n in node):
            raise ValueError('原数据字典含未识别扩展')
    drop(w,'Dictionary','TreeNodeAttr')
    from .online_tools import resolve_binding
    for raw in levels:
        spec0,server_fields=resolve_binding(root,raw)
        new=build_dictionary(SimpleNamespace(root=root),spec0,server_fields=server_fields)
        if 'dataset' in spec0:
            cols=server_fields.get(spec0['dataset']) or _schema(root,spec0['dataset'])
            if cols is not None and not {spec0['key'],spec0['value']}<=set(cols):
                raise ValueError('数据字典引用不存在的字段')
            if cols is None:
                table=unique((d for d in root.findall('TableDataMap/TableData') if d.get('name')==spec0['dataset']),'数据集')
                if 'Tree' not in table.get('class',''):
                    raise ValueError('无法证明数据字典字段有效')
        if 'formula' in spec0:
            body=spec0['formula']
            if re.search(r'\b(?:sql|exec|eval|run|script|class|file)\s*\(|[;{}]',body,re.I):
                raise ValueError('字典公式不支持脚本、SQL 或外部调用')
        if 'levels' in spec:
            level=X.Element('TreeNodeAttr')
            level.append(new)
            new=level
        anchor=w.find('widgetValue')
        w.insert(w.index(anchor) if anchor is not None else len(w),new)


def _convert_choice(w, target):
    """Retain the native widget and all shared state. Only migrate proven, compatible types."""
    source = kind(w)
    if source == target or (target == 'button_group' and source == 'radio'):
        return
    if source not in ARRAY or target not in ARRAY:
        raise ValueError(f'无法无损换型：{source} → {target}，未修改')
    common = {'WidgetName','WidgetAttr','LabelName','Dictionary','widgetValue','allowBlank',
              'RAAttr','Listener','EMSG','FRFont','border','Background'}
    group = w.findall('BGAttr')
    if source == 'checkbox_group':
        common.add('BGAttr')
    if (any(n.tag not in common for n in w) or len(group)>1 or
            any(len(n) or (n.text or '').strip() or set(n.attrib)-{'columnsInRow'} for n in group)):
        raise ValueError('复选控件含无法确定迁移方式的专属属性，拒绝换型')
    for n in group:
        w.remove(n)
    w.set('class', 'com.fr.form.ui.' + TYPES[target])



def apply_widget(root,w,opts):
    keys(opts,BASIC,'参数控件')
    grid=w.getparent().getparent()
    name=wname(w)
    t=kind(w)
    if t=='other':
        known={'com.fr.form.ui.Label':'label','com.fr.form.parameter.FormSubmitButton':'button'}
        t=known.get(w.get('class'))
        if not t:
            raise ValueError('未识别的控件不自动改写')
        keys(opts,{'visible','enabled','label','bounds','mobile'},'默认查询按钮或标签')
    if 'return_format' in opts:
        if t not in ARRAY or ReturnFormat.requested(opts['return_format']) != ReturnFormat.read(w):
            raise ValueError('现有控件的返回约定不得隐式改变')
    if 'bounds' in opts:
        set_bounds(w,opts['bounds'])
    for k,a in [('visible','invisible'),('enabled','disabled')]:
        if k in opts:
            boolean(opts[k])
            child(w,'WidgetAttr').set(a,boolean(not opts[k]))
    if 'mobile' in opts:
        set_mobile(grid,name,opts['mobile'])
    if 'label' in opts:
        lbl=named(opts['label'],'控件标签')
        if t=='label':
            put(child(w,'widgetValue'),'O',lbl)
            return
        child(w,'LabelName').set('name',lbl)
        if t=='button':
            put(w,'Text',lbl)
        tagmap=child(grid,'WidgetNameTagMap')
        existing=[x for x in tagmap.findall('NameTag') if x.get('name')==name]
        tag=unique(existing,'标签') if existing else X.SubElement(tagmap,'NameTag',name=name)
        tag.set('tag',lbl)
        for l in widgets(grid):
            if wname(l)=='L_'+name and l.get('class','').endswith('.Label'):
                put(child(l,'widgetValue'),'O',lbl)
    if 'allow_blank' in opts:
        allow=boolean(opts['allow_blank'])
        put(w,'allowBlank',allow)
        if t=='text':
            child(w,'TextAttr').set('allowBlank',allow)
    if 'date_format' in opts:
        if t!='date' or opts['date_format'] not in DATES:
            raise ValueError('不支持的日期格式')
        child(w,'DateAttr').set('format',opts['date_format'])
    if 'columns' in opts:
        if t not in ('radio','checkbox_group'):
            raise ValueError('只有按钮组可设置列数')
        child(w,'BGAttr').set('columnsInRow',str(number(opts['columns'],1,50,integer=True)))
    if 'tree' in opts:
        if t not in TREES:
            raise ValueError('tree 仅用于树控件')
        options=opts['tree']
        fields=dict(multiple='mutiSelect',full_path='returnFullPath',leaf_only='selectLeafOnly')
        keys(options,fields,'树控件属性')
        for attr,v in options.items():
            child(w,'TreeAttr').set(fields[attr],boolean(v))
    if 'dictionary' in opts:
        dictionary(root,w,opts['dictionary'])
    if 'default' in opts:
        vals=opts['default']
        wire=ReturnFormat.read(w) if t in ARRAY else None
        parent=child(w,'NumberAttr') if t=='number' else w
        _set_value(child(parent,'widgetValue'),t,vals,attrs(w,'DateAttr').get('format'),wire)
    d=w.find('Dictionary/CustomDictAttr')
    if d is not None:
        values=get_default(w.find('widgetValue'),t)
        choices={x.get('key') for x in d.findall('Dict')}
        if values and not isinstance(values,dict) and any(x not in choices for x in (values if isinstance(values,list) else [values])):
            raise ValueError('默认值不在静态字典中')


def add(root,name,t,opts):
    grid=layout(root,True)
    ident(name)
    if t not in TYPES:
        raise ValueError('支持类型：'+', '.join(TYPES))
    if any(wname(w).casefold()==name.casefold() for w in widgets(grid)):
        raise ValueError('控件名称重复')
    index=sum(kind(w)!='other' for w in widgets(grid))
    bounds=dict(x=16+235*(index%3),y=12+36*(index//3),width=210,height=26)
    custom=opts.get('bounds',{})
    keys(custom,LOCATION,'控件坐标',empty=True)
    bounds.update(custom)
    w=_new(grid,name,'com.fr.form.ui.'+TYPES[t])
    if t in TREES:
        child(w,'TreeAttr')
        child(w,'isAutoBuild').set('autoBuild','false')
    if t=='date':
        child(w,'DateAttr')
    if t=='button_group':
        opts.setdefault('columns',3)
    if t in ARRAY:
        fmt=ReturnFormat.requested(opts['return_format']) if 'return_format' in opts else ReturnFormat()
        X.SubElement(w,'RAAttr',fmt.attributes())
    apply_widget(root,w,{'label':name,'default':None,'mobile':True,**opts,'bounds':bounds})
    design=child(grid.getparent(),'DesignAttr')
    for dim,pos in (('width','x'),('height','y')):
        design.set(dim,str(max(int(design.get(dim,'0')),bounds[pos]+bounds[dim]+12)))
    child(grid,'Design_Width').set('design_width',design.get('width'))
    return w


def describe(w):
    t=kind(w)
    fmt=attrs(w,'DateAttr').get('format')
    attr=attrs(w,'WidgetAttr')
    return dict(name=wname(w),type=t,widget_class=w.get('class'),label=attrs(w,'LabelName').get('name'),
                return_format=ReturnFormat.read(w).describe() if t in ARRAY else None,
                default=get_default(w.find('NumberAttr/widgetValue' if t=='number' else 'widgetValue'),t,fmt),
                date_format=fmt,allow_blank=text(w,'allowBlank')!='false',
                bounds=attrs(w.getparent(),'BoundsAttr'),visible=attr.get('invisible')!='true',
                enabled=attr.get('disabled')!='true',dictionary=describe_dictionary(w),tree=attrs(w,'TreeAttr'),
                levels=[describe_dictionary(x) for x in w.findall('TreeNodeAttr')],
                events=[l.get('event') for l in w.findall('Listener')])


def declared(root,name):
    return [n for path in ('TableDataMap/TableData/Parameters/Parameter/Attributes',
                           'ReportParameterAttr/Parameter/Attributes',
                           'ReportParameterAttr/ParameterUI/Parameters/Parameter/Attributes')
            for n in root.findall(path) if n.get('name')==name]


def sync(root,name,value,t,layers=None,dataset=None,opts=None,*,preserve_default=False,linkage=False):
    if layers is None:
        layers=list(LAYERS)
    if not isinstance(layers,list) or not layers or any(l not in LAYERS for l in layers) or len(set(layers))!=len(layers):
        raise ValueError('layers 必须是不重复的 dataset/template/widget 列表')
    ident(name)
    opts=dict(opts or {})
    grid=layout(root)
    existing=[w for w in widgets(grid) if wname(w)==name]
    present=unique(existing,'参数控件') if existing else None
    previous=kind(present) if present is not None else None
    t=t or previous or 'text'
    expected_type='radio' if t=='button_group' else t
    if expected_type not in TYPES:
        raise ValueError('无法确定控件类型，拒绝自动改写')
    wire=ReturnFormat.read(present) if previous in ARRAY else None
    if present is not None:
        if 'widget' in layers:
            _convert_choice(present,t)
            if kind(present)!=expected_type:
                raise ValueError('控件换型未生效，拒绝另存')
            t=expected_type
        if t=='date' and attrs(present,'DateAttr').get('format'):
            opts.setdefault('date_format',attrs(present,'DateAttr')['format'])
    if t in ARRAY and wire is None:
        wire=ReturnFormat.requested(opts['return_format']) if 'return_format' in opts else ReturnFormat()
    elif t not in ARRAY:
        wire=None
    fmt=opts.get('date_format')
    if preserve_default and present is not None:
        value=describe(present)['default']
    else:
        opts['default']=value
    result=dict(param_name=name,default_value=value,widget_type=t,updated_datasets=[],
                previous_widget_type=previous,return_format=wire.describe() if wire else None,
                template_param_action='skipped',widget_action='skipped')
    def write(container):
        matches=[p for p in container.findall('Parameter') if attrs(p,'Attributes').get('name')==name]
        if matches:
            p=unique(matches,'参数定义')
            if preserve_default:
                return 'preserved'
        else:
            p=X.SubElement(container,'Parameter')
            X.SubElement(p,'Attributes',name=name)
        _set_value(p,t,value,fmt,wire)
        return 'updated' if matches else 'inserted'
    if 'dataset' in layers:
        tables=root.findall('TableDataMap/TableData')
        if dataset is not None:
            tables=[unique([d for d in tables if d.get('name')==named(dataset)],'数据集')]
        else:
            def uses(d):
                return (name in _extract_sql_params(text(d,'Query')) or
                        any(n.get('name')==name for n in d.findall('Parameters/Parameter/Attributes')))
            selected=[d for d in tables if uses(d)]
            tables=selected or (tables if len(tables)==1 and not linkage and not opts.get('dictionary') else [])
        if not tables and layers==['dataset']:
            raise ValueError('没有匹配数据集，请显式传 dataset_name')
        for d in tables:
            action=write(child(d,'Parameters'))
            result['updated_datasets'].append(dict(dataset=d.get('name'),action=action))
    if 'template' in layers:
        result['template_param_action']=write(child(root,'ReportParameterAttr'))
    if 'widget' in layers:
        # Existing UI-level declarations shadowing template defaults travel with this layer.
        panel=root.find('ReportParameterAttr/ParameterUI/Parameters')
        if panel is not None and any(p.get('name')==name for p in panel.findall('Parameter/Attributes')):
            write(panel)
        if existing:
            if opts:
                apply_widget(root,present,opts)
            result['widget_action']='converted' if previous!=t else 'updated'
        else:
            present=add(root,name,t,opts)
            result['widget_action']='inserted'
        if kind(present)!=expected_type or (wire is not None and ReturnFormat.read(present)!=wire):
            raise ValueError('控件换型或返回格式回读不一致，拒绝另存')
    return result
