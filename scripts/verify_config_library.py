"""Copy-only inventory of CPTs. No URLs, database, login, SQL execution or publishing.

Only counts and fingerprints are printed. Run with the normal FR_HOME and
FR_REPORTLETS_DIR. Re-read every original to detect a concurrent change.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from finereport_mcp.chart_tools import inspect_all, fr_set_chart_style
from finereport_mcp.chart_model import PROFILES
from finereport_mcp.charts import bindings
from finereport_mcp.config import Settings
from finereport_mcp.storage import parse_xml
from finereport_mcp.data_columns import canonical_xml
from finereport_mcp.xml_engine import to_a1
from finereport_mcp.writeback_model import BUILTIN, inspect
from finereport_mcp.writeback_checks import review


def scan_writeback(root, counts):
    reports=root.findall('Report')
    if len(reports)<2 and root.find('.//ReportWriteAttr') is None:
        return
    data=inspect(root)
    checked=review(root)
    assert len(data['sheets'])==len(checked['sheets'])==len(reports)
    built=False
    if len(reports)>1:
        counts['multi_sheet_files']+=1
        counts['sheets_in_multi']+=len(reports)
    if root.find('.//ReportWriteAttr') is not None:
        counts['writeback_files']+=1
        counts['writeback_static_'+('pass' if checked['passed'] else 'conflict')]+=1
    for idx,s in enumerate(data['sheets']):
        report=reports[idx]
        nodes=report.findall('ReportWriteAttr')
        assert s['index']==idx and s['sheet']==report.get('name') and s['configured']==bool(nodes)
        if len(reports)>1:
            counts['multi_configured' if nodes else 'multi_unconfigured']+=1
        attrs=[n for node in nodes for n in node if n.tag in ('Submiter','SubmitVisitor')]
        assert len(s['submitters'])==len(attrs)
        counts['validators']+=len(s['validators'])
        for order,(xml,model) in enumerate(zip(attrs,s['submitters'])):
            assert model['order']==order
            assert model['name']==(xml.get('name') or xml.findtext('Name','').strip().replace(']A',']'))
            if xml.get('class')!=BUILTIN:
                counts['custom_submitters']+=1
                continue
            built=True
            counts['builtin_submitters']+=1
            assert model['connection']==xml.find('Attributes').get('dsName')
            assert model['table']==xml.find('DMLConfig/Table').get('name')
            assert model['schema']==xml.find('DMLConfig/Table').get('schema','')
            assert model['mode']!='unknown'
            fields=xml.findall('DMLConfig/ColumnConfig')
            assert [v['column'] for v in model['fields']]==[c.get('name') for c in fields]
            assert model['keys']==[c.get('name') for c in fields if c.get('isKey')=='true']
            counts['field_mappings']+=len(fields)
            counts['submitters_no_fields']+=not fields
            counts['submitters_no_keys']+=not model['keys']
            for physical,col in zip(fields,model['fields']):
                counts['mapping_'+col['source']]+=1
                if physical.find('ColumnRow') is not None:
                    ref=physical.find('ColumnRow')
                    assert col['cell']==to_a1(int(ref.get('column')),int(ref.get('row')))
                elif physical.find('ColumnRowGroup') is not None:
                    assert col['cells']==[to_a1(int(ref.get('column')),int(ref.get('row')))
                                          for ref in physical.findall('ColumnRowGroup/ColumnRow')]
                elif physical.find('O') is not None:
                    assert col['source'] in ('literal','parameter','formula','master_cell')
            counts['submit_events']+=len(model['events'])
    counts['built_in_files']+=built


def check_official_copy(root, path, rel, record):
    """A real template either round-trips a single flag or is explicitly blocked."""
    original=path.read_bytes()
    dest=path.with_name('__mcp_qa_'+record['type']+'_'+sha256(original).hexdigest()[:12]+'.cpt')
    assert not dest.exists()
    visible=not record['style'].get('title_visible')
    result=fr_set_chart_style(rel.as_posix(),record['coord'],{'title_visible':visible},
        sheet=record['sheet'],block=record['block'],index=record['index'],
        output_viewlet=rel.with_name(dest.name).as_posix(),expected_source_sha256=sha256(original).hexdigest())
    assert path.read_bytes()==original
    if not result['ok']:
        assert not dest.exists() and result['status']=='blocked'
        v=result.get('validation',{})
        failed=[key for key in ('sql_gates','js_gates') if any(not x['passed'] for x in v.get(key,()))]
        if v and not v['xml_semantics']['passed']:
            failed.append('xml_semantics')
        if result['code']=='C001' and result.get('error','').startswith('无法从模板证明数据集字段'):
            failed.append('unproven_projection')
        return dict(status='blocked',code=result['code'],failed=failed)
    target=parse_xml(dest.read_bytes())
    # Compare the whole candidate against a separately constructed one-attribute change.
    from finereport_mcp.cell_io import grid_cell
    sheet=next(s for s in root.findall('Report') if s.get('name')==record['sheet'])
    grid=(sheet.findall('Block') or [sheet])[record['block']]
    wrapper=grid_cell(grid.find('CellElementList'),record['coord']).findall("O[@t='CC']/Chart")[record['index']]
    flag=wrapper.find('Chart/Title4VanChart/Title/TitleVisible')
    assert flag is not None
    flag.set('value',str(visible).lower())
    assert canonical_xml(root)==canonical_xml(target)
    return dict(status='passed',outside_request=0)


def main():
    cfg=Settings.load()
    base=cfg.reportlets_dir.resolve()
    counts,types,files,legacy,coverage,raw= (Counter() for _ in range(6))
    fingerprints={}
    masters=set()
    real_edits={}
    alternatives={}
    attempts=Counter()
    with tempfile.TemporaryDirectory(prefix='fr-config-library-') as tmp:
        os.environ.update(FR_REPORTLETS_DIR=tmp, FR_HOME=str(cfg.fr_home or tmp),
                          FR_BASE_URL='offline://not-authorized',FR_MCP_ENV_FILE=str(Path(tmp)/'no.env'))
        for src in sorted(base.rglob('*.cpt')):
            if not src.resolve().is_relative_to(base):
                raise ValueError('source outside reportlets')
            rel=src.relative_to(base)
            path=Path(tmp)/rel
            path.parent.mkdir(parents=True,exist_ok=True)
            data=src.read_bytes()
            fingerprints[src]=sha256(data).hexdigest()
            with path.open('xb') as stream:
                stream.write(data)
            copied=path.read_bytes()
            assert sha256(copied).hexdigest()==fingerprints[src]
            root=parse_xml(copied)
            counts['cpt']+=1
            scan_writeback(root,counts)
            cells=root.findall(".//C/O[@t='CC']")
            if not cells:
                continue
            # Only resolve references against their original logical location.
            # No resource is executed or downloaded.
            records=inspect_all(root,cfg,src)
            expected=sum(max(1,len(c.findall('Chart'))) for c in cells)
            assert len(records)==expected,('chart coverage',len(records),expected)
            counts.update(chart_files=1,chart_cells=len(cells),chart_layers=len(records))
            matched=sum(bool(bindings(c)) for c in cells)
            counts['legacy_cells_with_binding']+=matched
            labels={n['recognition'] for n in records}
            state='recognized' if labels=={'recognized'} else ('unknown' if labels=={'unknown'} else 'partial')
            files[state]+=1
            types.update(n['type'] for n in records)
            for rec in records:
                counts['layer_'+rec['recognition']]+=1
                if rec['type'] in PROFILES:
                    template='doc/Chart/'+PROFILES[rec['type']][1]+'.cpt'
                    if rel.as_posix()==template:
                        masters.add(rec['type'])
                        if rec['type'] not in real_edits and rec['style'].get('title_visible') is not None:
                            real_edits[rec['type']]=check_official_copy(parse_xml(copied),path,rel,rec)
                    elif (rec['type'] in ('gauge','bar','column') and rec['type'] not in alternatives
                          and rec['editable'] and rec['style'].get('title_visible') is not None
                          and rel.as_posix().startswith('doc/Chart/')):
                        outcome=check_official_copy(parse_xml(copied),path,rel,rec)
                        attempts[outcome.get('code','passed')]+=1
                        if outcome['status']=='passed':
                            alternatives[rec['type']]=outcome
                if rec['recognition']=='unknown':
                    assert rec['unknown_nodes'] and 'resources' in rec
            if matched:
                continue
            counts['legacy_unmatched_files']+=1
            legacy[state]+=1
            seen={n.tag for c in cells for n in c.iter()
                  if isinstance(n.tag,str) and n.tag.endswith('Definition')}
            raw.update(seen)
            covered={s['definition'] for n in records for s in n['sources'] if s['source']!='unknown'}
            coverage.update(covered)
            counts['unmatched_with_source']+=bool(covered)
    for path,digest in fingerprints.items():
        assert sha256(path.read_bytes()).hexdigest()==digest, 'source changed, discard this run'
    counts['originals_unchanged']=len(fingerprints)
    print(json.dumps(dict(official_style_trials=real_edits,additional_style_passes=alternatives,
                          additional_attempts=attempts,counts=counts,types=types,chart_files=files,legacy_files=legacy,
                          raw_definitions=raw,parsed_definitions=coverage,official_profiles=sorted(masters),
                          preview='not_verified',submit_executed=False),sort_keys=True,ensure_ascii=False))


if __name__=='__main__':
    main()
