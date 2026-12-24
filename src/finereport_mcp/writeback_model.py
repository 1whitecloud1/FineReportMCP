"""Read-only FineReport writeback model. Identifiers and metadata, not submitted row values."""
from __future__ import annotations

import re

from .cell_io import attrs, coord_of, text
from .xml_engine import to_a1

NAMESPACE='com.fr.report.write.'
BUILTIN=NAMESPACE+'BuiltInSQLSubmiter'
VERIFIER=NAMESPACE+'ValueVerifier'
JOB='com.fr.write.DMLConfigJob'
SUBMITTERS=('SubmitVisitor','Submiter')
VERIFIERS=('TopVerifier','Verifier')
MODES={'insert':'InsertConfig','update':'UpdateConfig','delete':'DeleteConfig','intelligent':'IntelliDMLConfig'}
COORD=r'[A-Za-z]{1,3}[1-9][0-9]{0,9}'
CROSS=re.compile(rf"=(?:'([^']+)'|([\w]+))!({COORD})")
PARAM=re.compile(r'=\$([^\W\d]\w{0,127})')


def visitors(node):
    return [v for v in node if v.tag in SUBMITTERS]


def label(node):
    return node.get('name') or text(node,'Name') or text(node,'name')


def mode_of(config):
    cls=config.get('class','')
    for mode,kind in MODES.items():
        if cls in ('com.fr.write.config.'+kind,'com.fr.report.write.config.'+kind,'com.fr.base.write.config.'+kind):
            return mode
    return 'unknown'


def cell_index(report):
    """Block coordinates are ambiguous for a worksheet-scoped writeback."""
    cells={}
    for node in report.findall('CellElementList/C'):
        try:
            key=coord_of(node)
        except (ValueError,TypeError):
            continue
        cells[key]=None if key in cells else node
    return cells


def _coord(node):
    try:
        x,y=int(node.get('column')),int(node.get('row'))
        if 0<=x<18278 and 0<=y<2**31-1:
            return to_a1(x,y)
    except (TypeError, ValueError):
        pass
    return None


def _cell_source(ref, cells):
    cell=cells.get(ref)
    if cell is None:
        return dict(cell=ref,exists=False)
    ds=attrs(cell,"O[@t='DSColumn']/Attributes")
    widget=attrs(cell,'Widget/WidgetName').get('name')
    return dict(cell=ref,exists=True,template_field=ds.get('columnName') or widget,
                dataset=ds.get('dsName'),widget=widget,
                ambiguous=(len(cell.findall('O'))>1 or len(cell.findall('Widget'))>1
                           or cell.find("O[@t='CC']") is not None
                           or (cell.find("O[@t='DSColumn']") is not None and
                               (not ds.get('dsName') or not ds.get('columnName')
                                or len(cell.findall("O[@t='DSColumn']/Attributes"))!=1))))


def _mapping(col, cells):
    row=dict(column=col.get('name'), key=col.get('isKey')=='true',
             skip_unmodified=col.get('skipUnmodified')=='true',source='unknown')
    physical=[n for n in col if n.tag in ('ColumnRow','O','ColumnRowGroup')]
    if len(physical)!=1 or any(isinstance(n.tag,str) and n not in physical for n in col):
        return row
    source=physical[0]
    if source.tag=='ColumnRow':
        if not len(source) and not set(source.attrib)-{'column','row'}:
            row.update(source='cell',**_cell_source(_coord(source),cells))
    elif source.tag=='ColumnRowGroup':
        if source.attrib or any(n.tag!='ColumnRow' or len(n) or set(n.attrib)-{'column','row'} for n in source):
            return row
        refs=[_coord(c) for c in source]
        group=[_cell_source(ref,cells) for ref in refs]
        row.update(source='group',cells=refs,members=group,
                   exists=bool(refs) and len(set(refs))==len(refs) and all(c['exists'] for c in group))
    else:
        if len(source) and ([n.tag for n in source]!=['Attributes'] or len(source[0]) or source[0].attrib
                            or source.get('t') not in ('Formula','XMLable')
                            or source.get('class') not in ('Formula','com.fr.base.Formula')):
            return row
        expression=text(source,'Attributes')
        param=PARAM.fullmatch(expression)
        cross=CROSS.fullmatch(expression)
        if param:
            row.update(source='parameter',parameter=param[1])
        elif cross:
            row.update(source='master_cell',master_cell={'sheet':cross[1] or cross[2],'cell':cross[3].upper()})
        elif expression.startswith('='):
            row.update(source='formula',parameters=re.findall(r'\$([^\W\d]\w*)',expression))
        else:
            row.update(source='literal',value_type=source.get('t'))
    return row


def _submit(node,cells,order,depth=0):
    cls=node.get('class','')
    name=label(node)
    item=dict(name=name,order=order,kind='custom',submitter_class=cls,fields=[],keys=[],events=[])
    if cls!=(BUILTIN if depth==0 else JOB):
        item.update(job_class=attrs(node,'SubmitTask/ClassAttr').get('className'),
                    properties=[_mapping(v,cells) for v in node.findall('SubmitTask/Property')])
        return item
    item.update(kind='builtin',connection=attrs(node,'Attributes').get('dsName'),mode='unknown')
    configs=node.findall('DMLConfig')
    if len(configs)!=1 or len(node.findall('Attributes'))!=1:
        return item
    config=configs[0]
    item['unknown_nodes']=[n.tag for parent,tags in (
        (node,{'Name','Attributes','DMLConfig'}),
        (config,{'Table','ColumnConfig','Condition','UpdateAttr','NameSubmitJob'}))
        for n in parent if isinstance(n.tag,str) and n.tag not in tags]
    item['conditional']=any(len(cond) or (cond.text or '').strip()
                            or cond.get('class')!='com.fr.data.condition.ListCondition'
                            for cond in config.findall('Condition'))
    if len(config.findall('Condition'))>1 or len(config.findall('UpdateAttr'))>1:
        item['unknown_nodes'].append('duplicate guards')
    if item['conditional']:
        from .form_native import filter_fields
        item['nonblank_fields']=filter_fields(config)
    table=attrs(config,'Table')
    fields=[_mapping(c,cells) for c in config.findall('ColumnConfig')]
    item.update(table=table.get('name') if len(config.findall('Table'))==1 else None,
                schema=table.get('schema',''),mode=mode_of(config),fields=fields,
                keys=[c['column'] for c in fields if c['key']],
                condition=attrs(config,'Condition').get('class'),update_status=attrs(config,'UpdateAttr').get('updateStatus'))
    for i,event in enumerate(config.findall('NameSubmitJob')):
        jobs=event.findall('SubmitJob')
        nested=(_submit(jobs[0],cells,i,depth+1) if len(jobs)==len(event)==1 and depth<8 and jobs[0].get('class')==JOB else None)
        item['events'].append(dict(name=event.get('name'),order=i,job=nested))
    return item


def _validator(n):
    rules=[]
    for v in list(n.findall('VerifyItem'))+list(n.findall('VV')):
        rules.append({'formula':text(v,'O/Attributes'),'message':text(v,'message') or text(v,'Message')})
    return {'name':label(n),'class':n.get('class'),'rules':rules,
            'job_class':attrs(n,'ClassVerifyJob/ClassAttr').get('className')}


def inspect_sheet(report,index,override=None):
    attrs_list=report.findall('ReportWriteAttr') if override is None else [override]
    cells=cell_index(report)
    submits,checks,unknown=[],[],[]
    for node in attrs_list:
        for entry in node:
            if entry.tag in SUBMITTERS:
                submits.append(_submit(entry,cells,len(submits)))
            elif entry.tag in VERIFIERS:
                checks.append(_validator(entry))
            elif isinstance(entry.tag,str):
                unknown.append({'tag':entry.tag,'class':entry.get('class')})
    return {'sheet':report.get('name'),'index':index,'configured':bool(attrs_list),'node_count':len(attrs_list),
            'submitters':submits,'validators':checks,'unknown_nodes':unknown}


def page_checks(root):
    """Preflight explicit button hotkeys only. Do not assume platform cursor bindings."""
    shortcuts,conflicts = {},set()
    for w in root.findall('ReportWebAttr/WebWriteContent//Widget')+root.findall('Report/CellElementList/C/Widget'):
        shortcut = ''.join(text(w,'Hotkeys').upper().split())
        if not shortcut:
            continue
        if shortcut in shortcuts:
            conflicts.add(shortcut)
        shortcuts[shortcut] = shortcuts.get(shortcut,0)+1
    targets = []
    for sheet in root.findall('Report'):
        cells = sheet.findall('CellElementList/C')
        active = {(c.get('c'),c.get('r')) for c in cells if c.find('Expand[@dir="0"]') is not None}
        for c in cells:
            for widget in c.findall('Widget'):
                if widget.get('class','').split('.')[-1] not in ('AppendRowButton','DeleteRowButton'):
                    continue
                fixed = widget.find('FixCell')
                if fixed is None or (fixed.get('col'),fixed.get('row')) not in active:
                    targets.append(dict(sheet=sheet.get('name'),coord=coord_of(c)))
    return dict(explicit_shortcuts=sum(shortcuts.values()),conflicting_shortcuts=len(conflicts),
                cursor_shortcuts='not_verified',unverified_row_targets=targets[:30])


def controls(root):
    buttons=[]
    listeners=[]
    for node in root.iter('Widget'):
        cls=node.get('class','')
        if cls.rsplit('.',1)[-1] in ('Submit','Verify','SubmitButton','SubmitAndRefresh'):
            buttons.append(dict(name=attrs(node,'WidgetName').get('name'),widget_class=cls,
                                fail_verify_submit=attrs(node,'Verify').get('failVerifySubmit')=='true'))
    for n in root.iter('Listener'):
        event=n.get('event','')
        if re.search(r'submit|writeback|verify',event,re.I):
            listeners.append({'event':event,'has_script':n.find('JavaScript') is not None})
    return dict(buttons=buttons,listeners=listeners,page_checks=page_checks(root))


def inspect(root, sheet=None):
    reports=[inspect_sheet(report,i) for i,report in enumerate(root.findall('Report'))
             if sheet is None or report.get('name')==sheet]
    if sheet is not None and len(reports)!=1:
        raise ValueError('找不到唯一的工作表')
    return dict(sheets=reports,**controls(root))
