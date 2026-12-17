"""Reproducible read-only installation inventory and temporary FVS round trips.

Run from the project root, with FR_HOME / FR_REPORTLETS_DIR configured normally.
Only aggregate counts, assertion names and the corpus fingerprint are emitted.
Original template names, SQL, widget text, field names and scripts are never printed.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'.venv/Lib/site-packages')]
from finereport_mcp import __version__
from finereport_mcp.config import Settings
from finereport_mcp.cpt_changes import Conflict
from finereport_mcp.fvs import Board,inspect_fvs
from finereport_mcp.fvs_graph import Index,clone
from finereport_mcp.fvs_io import audit,encode_checked
from finereport_mcp.fvs_tools import fr_manage_fvs_pages
from finereport_mcp.fvs_widgets import set_layout
from finereport_mcp.param_tools import fr_inspect_param_panel
from finereport_mcp.sheet_tools import fr_manage_sheets
from finereport_mcp.storage import parse_xml


def cpt(path,counts):
    root=parse_xml(path.read_bytes())
    counts['cpt']+=1
    sheets=root.findall('Report')
    if len(sheets)>1:
        data=fr_manage_sheets(path.name)
        assert len(data['sheets'])==len(sheets)
        assert [d['name'] for d in data['sheets']]==[n.get('name') for n in sheets]
        assert len({r['id'] for r in data['sheets']})==len(sheets)
        counts['multi_sheet_cpt']+=1
        counts['sheets_in_multi']+=len(sheets)
        counts['cross_sheet_references']+=len(data['references'])
    if root.find('ReportParameterAttr/ParameterUI') is not None:
        result=fr_inspect_param_panel(path.name)
        assert len(result['widgets'])==len(root.findall('ReportParameterAttr/ParameterUI/Layout/Widget/InnerWidget'))
        counts['panels']+=1
        counts['panel_widgets']+=len(result['widgets'])
    counts['subreports']+=len(root.findall(".//C/O[@t='SubReport']"))
    counts['aggregate_blocks']+=len(root.findall('Report/Block'))


def fvs(path,counts,problems):
    b=Board(path)
    before=b.validate()
    count=before['widgets']
    pages=b.store['stories']
    parsed=[]
    for offset in range(0,max(1,count),200):
        parsed+=inspect_fvs(path,offset=offset,limit=200)['widgets']
    assert len(parsed)==count
    assert [r['id'] for r in parsed]==[w['id'] for p in b.pages for w in p['widgets']]
    counts['fvs']+=1
    counts['stories']+=len(pages)
    counts['widgets_read']+=len(parsed)
    counts['empty_chart_placeholders']+=sum(
       (w.get('props') or {}).get('stringChartCollection')=='' for p in pages for w in p['widgets'])
    try:
        graph=Index(b)
        counts['indexes_passed']+=1
    except Conflict as e:
        if len(pages)>1:
            raise
        counts['index_conflicts']+=1
        path=e.details.get('path',())
        known={'widgetId','targetWidgetId','pageId','targetId','storyId','widgets','targetPageId','targetStoryId'}
        slot=next((k for k in reversed(path) if k in known),'other')
        problems[e.code+': '+str(e)+' ['+slot+']']+=1
        return
    if len(pages)<=1:
        return
    counts['multi_fvs']+=1
    initial=audit(b)
    primary=pages[0]
    snapshot=deepcopy(primary)
    # Check mutation/independence in memory even when inherited SQL prevents publication.
    copied,info=clone(b,graph,primary,story=True)
    copied['name']='verify-'+copied['id']
    assert set(info['ids']).isdisjoint(info['ids'].values())
    assert all(a!=z and b.read(a)==b.read(z) for a,z in info['resources'].items())
    counts['private_entries_copied']+=len(info['resources'])
    eligible=[w for w in copied['widgets'] if len((w.get('states') or {}).get('matrix') or [])==6]
    assert eligible
    obj=eligible[0]
    new_x=obj['states']['matrix'][4]+17
    set_layout(obj,{'x':new_x})
    assert primary==snapshot
    pages.append(copied)
    pages.reverse()
    blob,review=encode_checked(b)
    saved=Board(blob)
    saved.validate()
    reread=Index(saved)
    assert saved.pages[-1]==snapshot
    assert saved.pages[0]==copied and reread.widgets[obj['id']]['states']['matrix'][4]==new_x
    assert len(saved.pages)==before['pages']+1
    assert len(reread.widgets)==count+len(primary['widgets'])
    counts['copy_reorder_independent']+=1
    counts['zip_xml_dual_storage_ok']+=1
    for key in ['sql','js']:
        # Duplicating a page can repeat findings, but must never create a new failure type.
        def issues(result):
            return {i for group in result[key+'_review'] for i in group['issues']}
        assert issues(initial)==issues(review)
        assert initial[key+'_passed']==review[key+'_passed']
        for code in sorted(issues(initial)):
            counts['inherited_'+key+'_'+code]+=1
    if not review['sql_passed']:
        counts['multi_sql_block']+=1
    if not review['js_passed']:
        counts['multi_js_block']+=1
    # Public interface must correctly deny publishing unverified or inherited bad content.
    output=path.with_name('save-'+path.name)
    order=[p['id'] for p in b.store['stories'] if p['id']!=copied['id']]
    for op,options in [('copy',dict(name='check-copy')),('reorder',dict(order=order))]:
        target=op+'-'+output.name
        assert not (path.parent/target).exists()
        response=fr_manage_fvs_pages(path.name,op,output_viewlet=target,**options)
        if response['ok']:
            assert initial['passed']
            out=path.parent/response['output_viewlet']
            assert out.name==target and out.is_file()
            check=Board(out)
            check.validate()
            Index(check)
            if op=='copy':
                assert len(check.pages)==before['pages']+1 and check.pages[0]==snapshot
            else:
                assert [p['id'] for p in check.store['stories']]==order
            counts[op+'_published_temp']+=1
        else:
            assert not (path.parent/target).exists()
            gate=response.get('validation',{})
            assert response['code']=='V001' and gate.get('structure_passed') and not gate.get('passed'),response.get('code')
            assert not initial['passed']
            assert not gate['sql_passed'] or not gate['js_passed']
            counts[op+'_blocked_by_static_gate']+=1


def main():
    base=Settings.load().reportlets_dir
    if base is None or not base.is_dir():
        raise SystemExit('real_samples=not_verified')
    base=base.resolve()
    counts,problems,errors=Counter(),Counter(),Counter()
    manifest={}
    with tempfile.TemporaryDirectory(prefix='fr-structure-sample-') as tmp:
        folder=Path(tmp)
        assert not folder.resolve().is_relative_to(base)
        os.environ.update(FR_HOME=tmp,FR_REPORTLETS_DIR=tmp,FR_BASE_URL='offline://not-authorized',
                          FR_MCP_ENV_FILE=str(folder/'no.env'))
        assert Settings.load().reportlets_dir.resolve()==folder.resolve()
        paths=sorted(p for p in base.rglob('*') if p.is_file() and p.suffix.lower() in ('.cpt','.fvs'))
        for i,src in enumerate(paths):
            if not src.resolve().is_relative_to(base):
                counts['skipped_symlinks']+=1
                continue
            raw=src.read_bytes()
            manifest[src]=sha256(raw).digest()
            path=folder/(str(i)+src.suffix.lower())
            with path.open('xb') as f:
                f.write(raw)
            try:
                if path.suffix=='.cpt':
                    cpt(path,counts)
                else:
                    fvs(path,counts,problems)
            except Exception as exc:
                last=traceback.extract_tb(exc.__traceback__)[-1]
                code=getattr(exc,'code','')
                label=type(exc).__name__+':'+code+'@'+Path(last.filename).name+':'+str(last.lineno)
                if isinstance(exc,Conflict):
                    label+=' '+str(exc)
                errors[label]+=1
            assert sha256(path.read_bytes()).digest()==manifest[src]
            if (i+1)%250==0:
                print('inventory',i+1,'errors',sum(errors.values()),flush=True)
        assert not list(folder.glob('.fr-*'))
    counts['source_hashes']=len(manifest)
    counts['source_changed']=sum(sha256(src.read_bytes()).digest()!=d for src,d in manifest.items())
    fingerprint=sha256(b''.join(sorted(manifest.values()))).hexdigest()
    print(json.dumps(dict(version=__version__,counts=counts,prior_conflicts=problems,errors=errors,
                          input_sha256=fingerprint,preview='not_verified',sql_executed=False,
                          writeback_executed=False),ensure_ascii=False,sort_keys=True))
    assert not errors and not counts['source_changed'] and not counts['skipped_symlinks']


if __name__=='__main__':
    main()
