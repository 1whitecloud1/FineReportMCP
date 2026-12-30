"""Prepare all snapshots before publishing one FVS copy. No script execution or live file links."""
from __future__ import annotations

from hashlib import sha256
from lxml import etree as XML

from . import datasets, tabular, fvs_tables, fvs_graph, interactions
from .dataset_io import Template
from .file_datasets import _snapshot, _path, _read, FileIssue, _ERRORS, _bad
from .fvs import Board
from .fvs_business import _rect
from .input_checks import InputIssue
from .storage import dump_xml


def fr_import_fvs_snapshots(viewlet:str, files:list[dict], output_viewlet:str|None=None,
                            dry_run:bool=False, expected_source_sha256:str|None=None) -> dict:
    """将 1–20 份已算好的 CSV 一次写到 FVS 副本。files 每项 dataset、file_path，可选 options.types、keys、expected_file_sha256。
    已有内置表需 replace=true 且列名、顺序、类型不变。先 dry_run，再附文件和源摘要。核对序列化后的全部行，不运行脚本。"""
    if not isinstance(files,list) or not 1<=len(files)<=20:
        raise InputIssue('files 接收 1–20 份 CSV')
    checks = []
    guards = []
    wanted = {}
    try:
        doc = Template(viewlet)
        if not doc.board:
            raise InputIssue('只支持 FVS')
        if expected_source_sha256 is not None and doc.source_sha256 != expected_source_sha256:
            raise FileIssue('P002')
        for index,item in enumerate(files):
            if (not isinstance(item,dict) or set(item)-{'dataset','file_path','replace','keys','options','expected_file_sha256'}
                    or not all(isinstance(item.get(k),str) and item[k].strip() for k in ('dataset','file_path'))
                    or not item['file_path'].lower().endswith('.csv') or type(item.get('replace',False)) is not bool
                    or not isinstance(item.get('options',{}),dict)):
                raise InputIssue(f'files[{index}] 需要 dataset、file_path(.csv)，可选 replace、keys、options、expected_file_sha256')
            name, path = item['dataset'],item['file_path']
            if name in wanted:
                raise FileIssue('duplicate_dataset')
            info,rows,p = _snapshot(doc.cfg,path,item.get('options'))
            if 'expected_file_sha256' in item and item['expected_file_sha256']!=info['file_sha256']:
                raise FileIssue('P002')
            guards.append((p,path,info['file_sha256']))
            cols = info['columns']
            types = [tabular.TYPES[t] for t in info['column_types']]
            if len(rows)>20000 or sum(a['row_count'] for a in checks)+len(rows)>100000:
                raise FileIssue('too_many_rows')
            old = [t for t in doc.mapping.findall('TableData') if t.get('name')==name]
            if old:
                if not item.get('replace') or len(old)!=1 or datasets.kind(old[0])!='embedded':
                    raise FileIssue('requires_explicit_embedded_replace')
                if tabular.fields(old[0])!=(cols,types):
                    raise FileIssue('schema_changed')
                td = old[0]
            else:
                if item.get('replace'):
                    raise FileIssue('missing_dataset')
                doc.available(name)
                td = XML.SubElement(doc.mapping,'TableData',{'name':name,'class':datasets.CLASSES['embedded']})
                XML.SubElement(td,'Desensitizations',desensitizeOpen='false')
            spec = dict(columns=[dict(name=k,type=t) for k,t in zip(cols,types)],rows=rows)
            datasets._apply(doc,td,spec,not old)
            decoded = [[tabular.typed(v,t) or None for v,t in zip(row,types)] for row in rows]
            keys = item.get('keys',[])
            if not isinstance(keys,list) or any(k not in cols for k in keys) or len(set(keys))!=len(keys):
                raise FileIssue('invalid_key')
            if keys:
                pos = [cols.index(k) for k in keys]
                ids = {tuple(str(row[i] or '').strip() for i in pos) for row in decoded}
                if len(ids)!=len(rows) or any('' in v for v in ids):
                    raise FileIssue('duplicate_or_empty_key')
            wanted[name] = (tabular.fields(td),decoded)
            checks.append(dict(dataset=name,file_sha256=info['file_sha256'],row_count=len(rows),columns=cols,
                               replaced=bool(old)))
        after = Board(doc.board.encode())
        for name,(schema,rows) in wanted.items():
            saved = [t for t in after.datasets if t.get('name')==name]
            if len(saved)!=1 or tabular.fields(saved[0])!=schema or tabular.read_rows(saved[0])!=rows:
                raise FileIssue('lossy_roundtrip')
        def guard():
            for file, path, digest in guards:
                if _path(doc.cfg,path)!=file or sha256(_read(file)).hexdigest()!=digest:
                    raise FileIssue('P002')
        return doc.save(output_viewlet,dry_run=dry_run,guard=guard,strict=True,snapshots=checks,roundtrip=True)
    except InputIssue:
        raise
    except _ERRORS as exc:
        return dict(_bad(exc),file_index=len(checks) if len(checks)<len(files) else None)


def fr_fit_fvs_table(viewlet:str, widget:str, page_rows:int, page:str|None=None, output_viewlet:str|None=None,
                     dry_run:bool=False,expected_source_sha256:str|None=None) -> dict:
    """将原生二行明细表可见列按比例铺满组件，保留隐藏列、字段、过滤和样式，预留翻页栏。page_rows 为每页数据行数，另存后须实测。"""
    if type(page_rows) is not int or not 1<=page_rows<=100:
        raise InputIssue('page_rows 需 1–100')
    def change(b,g):
        p = fvs_graph.page(b,page)
        w = fvs_graph.widget(p,widget)
        box = _rect(w)
        name, root, body = fvs_tables._ec(g,w,True)
        widths = fvs_tables._widths(body)
        visible = [i for i,v in enumerate(widths) if v>0]
        if (not box or not visible or {c.get('r') for c in body.findall('CellElementList/C')}!={'0','1'}
                or any(c.get('cs','1')!='1' or c.get('rs','1')!='1' for c in body.findall('CellElementList/C'))):
            raise InputIssue('仅支持无合并、无旋转的两行原生表格')
        total = sum(widths[i] for i in visible)
        goal = int(box[2]*38100)
        for i in visible:
            widths[i] = round(widths[i]*goal/total)
        widths[visible[-1]] += goal-sum(widths[i] for i in visible)
        height = min(64,int((box[3]-40)//(page_rows+1)))
        max_font = max([int(f.get('size','0'))/8 for f in root.findall('ElementCaseEditor/StyleList/Style/FRFont')]+[0])
        if height<max(28,max_font*1.5) or min(widths[i] for i in visible)<48*38100:
            raise InputIssue('空间不足，请减少每页行数、可见列或扩大组件')
        body.find('ColumnWidth').text = XML.CDATA(','.join(map(str,widths)))
        body.find('RowHeight').text = XML.CDATA(','.join([str(height*38100)]*2))
        old_rows = fvs_tables.page_info(body)['page_rows']
        if old_rows and old_rows!=page_rows:
            actions = body.findall(f".//HighlightAction[@class='{fvs_tables.BREAK}']")
            if len(actions)!=1:
                raise InputIssue('已有多个分页条件，不能自动改写')
            rule = actions[0].getparent()
            if ([n.tag for n in rule]!=['Name','Condition','HighlightAction'] or
                    rule.findtext('Condition/Formula')!=f'&A2 % {old_rows} = 0' or
                    rule.findtext('Name')!=f'每页{old_rows}行' or len(rule.find('Condition'))!=1):
                raise InputIssue('已有自定义分页条件，不能自动改写')
            rule.find('Condition/Formula').text = XML.CDATA(f'&A2 % {page_rows} = 0')
            rule.find('Name').text = XML.CDATA(f'每页{page_rows}行')
        fvs_tables._paginate(body,page_rows)
        fvs_tables._button(w,True)
        w['props']['fitState'] = fvs_tables.FIT['width']
        b.changed[name] = dump_xml(root)
        return dict(action='table',widget=w['id'],ec_entry=name,changed_pages=[p['id']],fit_changed=True,
                    row_height=height,visible_columns=len(visible),page_rows=page_rows)
    return interactions._save(viewlet,output_viewlet,dry_run,expected_source_sha256,change)
