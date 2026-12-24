"""Read-only structural diagnostics. Do not evaluate template JavaScript or SQL."""
from __future__ import annotations

import re
from typing import Any

from .cell_io import coord_of
from .cpt_changes import source
from .writeback_model import inspect



def risks(root):
    found = {}
    writers = [n.text for n in root.iter("Content") if n.text and
               n.getparent().tag=="JavaScript" and re.search(r"(?:\.set|setCellValue)\s*\(", n.text)]

    def issue(code, where, reason, fix, level="FAIL"):
        found.setdefault((code,where), dict(code=code, level=level, location=where, reason=reason, fix=fix))

    for sheet in root.findall("Report"):
        cells = sheet.findall("CellElementList/C")
        active = {int(c.get("r")) for c in cells if c.find('Expand[@dir="0"]') is not None}
        targets={(t.get('c'),t.get('r')) for t in cells if t.find('Expand[@dir="0"]') is not None}
        for c in cells:
            for w in c.findall("Widget"):
                kind = w.get("class","").split(".")[-1]
                if kind in ("AppendRowButton","DeleteRowButton"):
                    f = w.find("FixCell")
                    if f is None or f.get("row") != c.get("r") or (f.get('col'),f.get('row')) not in targets:
                        issue("WB08", coord_of(c), "行按钮缺少同一行的纵向扩展目标", "用 row_buttons.target 指定同行扩展格")
        if not active or not writers:
            continue
        # A footer follows the expanded rows. Its design-time row cannot be used for runtime writes.
        for c in cells:
            pos = int(c.get('c')), int(c.get('r'))
            if pos[1] <= min(active) or c.find("O/Attributes") is None:
                continue
            formula = c.findtext("O/Attributes","")
            if re.search(r"(?i)\b(?:sum|count|average|max|min|if)\s*\(",formula):
                address = coord_of(c)
                pattern = (r"(?:\bsetCellValue\s*\(\s*(?:\d+\s*,\s*)?|\b\w+\.set\s*\(\s*)"
                           + rf"""(?:{pos[0]}\s*,\s*{pos[1]}|['"]{address}['"])\s*,""")
                for code in writers:
                    if re.search(pattern,code):
                        issue("WB01",address,"扩展区下方的公式被固定行号回写，多行时会覆盖明细","保留原生合计公式，移除固定地址写入")
                        break
    for node in root.iter('Content'):
        js = node.text or ''
        if not js.strip() or node.getparent().tag != 'JavaScript':
            continue
        owner = next((a for a in node.iterancestors() if a.tag in ('C','InnerWidget','WebWriteContent')),None)
        if owner is not None and owner.tag == "C":
            where = coord_of(owner)
        else:
            w = owner.find('WidgetName') if owner is not None else None
            where = w.get('name') if w is not None else 'WebWriteContent'
        if re.search(r"""\b(?:(?:addRow|delRow|deleteReportRC)\s*\(\s*(?:\d+|['"][A-Z]+\d+['"])|appendReportRC\s*\(\s*\d+\s*,\s*['"][A-Z]+\d+['"])""",js,re.I):
            issue("WB02",where,"行操作写死目标位置，展开后可能增删错行","用原生行按钮或当前控件位置")
        if re.search(r"""['"][A-Z]+['"]\s*\+\s*\w+\.row\b(?!\s*\+\s*1)""",js) and "deleteRows" in js:
            issue("WB03",where,"删除地址直接使用从零开始的行索引","使用控件 location 或把行索引加一后生成地址")
        if (re.search(r'(?:remoteEvaluate|fetch|ajax)\s*\(',js) and
                re.search(r'catch\s*\([^)]*\)\s*\{\s*return\s+0\b|return\s+Number\([^)]*\)\s*\|\|\s*0',js)):
            issue("WB04",where,"查询失败或结果无效时按零处理，可能放行超收","查询异常中止保存，区分有效的零值和无结果")
        reset = re.search(r'\bclearRow\s*=\s*function\s*\((\w+)\)\s*\{([^}]+)',js)
        if reset and re.search(r'(?:!==|!=).{0,80}\bclearRow\s*\(',js):
            col = re.search(r'\.set\(\s*(\d+)\s*,\s*'+re.escape(reset[1])+r"""\s*,\s*["']{2}""",reset[2])
            if col and re.search(r'\.cell\(\s*'+col[1]+r'\s*,',js):
                issue("WB05",where,"变更后清理函数同时清空了触发列","仅清理依赖列，保留新选择")
        if 'setInterval' in js:
            issue("WB06",where,"定时轮询可能在增删行时重复改值","用 stopedit、afterappend、afterdelete 和原生公式","WARN")
        if re.search(r'if\s*\(\s*\w+\.row\s*===?\s*Number\(\w+\)\s*\+\s*1',js) and 'appendReportRC' in js:
            issue("WB07",where,"插入后行号和行索引可能重复加一","采用原生插入按钮及 afterappend 事件")
        if len(js)>6000:
            issue("WB09",where,"单事件脚本过长","优先拆分为控件事件、条件属性和公式","WARN")
    if root.find('Report/ReportWriteAttr') is not None:
        from .form_audit import js_audit
        from .form_rules import guard_risks
        for item in guard_risks(root)+js_audit(root)['findings']:
            found.setdefault((item['code'],item['location'],item['reason']),item)
    return list(found.values())


def fr_audit_writeback(viewlet: str, catalog: list[dict[str,Any]] | None=None,
                       relations: list[dict[str,Any]] | None=None) -> dict:
    """只读扫描按钮、动态行、合计回写、异常放行、联动误清及主从映射。WB01–WB09 是静态风险，未执行脚本。"""
    from .writeback_tools import fr_validate_writeback
    result = fr_validate_writeback(viewlet,catalog,relations)
    return result


def fr_score_writeback(viewlet: str, catalog: list[dict[str,Any]], relations: list[dict[str,Any]] | None=None,
                       detail_rows: int=100, rules: list[dict[str,Any]] | None=None,
                       states: list[dict[str,Any]] | None=None, cases: list[dict[str,Any]] | None=None,
                       sheet: str | None=None) -> dict:
    """主从填报自检。自报证据不计独立验收分，正式阅卷用 fr_score_acceptance。rules、states、cases 对应 fr_validate_business_rules、fr_validate_edit_policy、fr_test_template_rules。缺证据不计分。拒绝用例指定 failed_rule 覆盖每条规则，至少一个正例。静态 50 分，实测 50 分保留待评。"""
    from .form_audit import js_audit
    from .form_rules import fr_validate_business_rules,fr_validate_edit_policy,fr_test_template_rules
    from .layout_tools import fr_check_pagination
    from .writeback_tools import fr_validate_writeback
    if not 1<=detail_rows<=10000:
        raise ValueError('detail_rows 1–10000')
    _,_,_,root,meta=source(viewlet)
    check=fr_validate_writeback(viewlet,catalog,relations)
    info=inspect(root)
    jobs=[s for sh in info['sheets'] for s in sh['submitters']]
    cells=root.findall('Report/CellElementList/C')
    rows={str(int(c.get("r"))+1):detail_rows for c in cells if c.find('Expand[@dir="0"]') is not None}
    selected=sheet or root.find('Report').get('name')
    buttons={n.get('class','').split('.')[-1] for n in
             root.findall('ReportWebAttr/WebWriteContent//Widget')+root.findall('Report/CellElementList/C/Widget')}
    pages=fr_check_pagination(viewlet, sheet=selected, row_counts=rows or None,require_single_width=True)
    if any(x.get('source_sha256')!=meta['source_sha256'] for x in (pages,check)):
        raise ValueError("评分时版本已变化")
    evidence={}
    missing=['reviewer_plan']
    failed=[]
    for key,data,fn in [('rules',rules,fr_validate_business_rules),('states',states,fr_validate_edit_policy),
                        ('cases',cases,fr_test_template_rules)]:
        if not data:
            missing.append(key)
            continue
        item=fn(viewlet,data,sheet)
        if item.get('source_sha256')!=meta['source_sha256']:
            raise ValueError("评分时版本已变化")
        evidence[key]=item
        if not item['passed']:
            failed.append(key)
    js=js_audit(root,syntax=True)
    if not js['passed']:
        failed.append('js')
    if not catalog or not relations or len(jobs)<2:
        missing.append('master_detail')
    if not all(t.get('constraints') for t in catalog) or check.get('mapping_findings'):
        missing.append('constraints')
    if any(str(msg).startswith(('W101','W102','W103','W104','W107')) for msg in check.get('warnings',[])):
        missing.append('document_scope')
    if cases and rules and not failed:
        covered={c.get('failed_rule') for c in cases if c.get('expect')=='reject'}
        if not any(c.get('expect')=='allow' for c in cases) or not {r['name'] for r in rules}<=covered:
            missing.append('rule_coverage')
    if states and (len(states)<2 or not all({'append','delete','submit'}<=s.keys() and
                  (s.get('locked') or s.get('editable')) for s in states)
                  or not any(s.get('submit') is True for s in states)
                  or not any(s.get('submit') is False for s in states)):
        missing.append('policy_coverage')
    if len(root.findall('Report/ReportWriteAttr'))>1:
        missing.append('multi_sheet_coverage')
    if info['page_checks']['unverified_row_targets'] or not check.get('passed') or failed:
        status='blocked'
    else:
        status='incomplete' if missing or check.get('business_risks') else 'pending_runtime'
    tests=[
        ("主从映射与完整键",15,bool(catalog and relations and len(jobs)>=2 and check.get('mapping_passed'))),
        ("增删行定位",5,bool(rows and {'AppendRowButton','DeleteRowButton'}<=buttons and
                       not info["page_checks"]["unverified_row_targets"])),
        ("提交和校验入口",5,{'Submit','Verify'}<=buttons and not any(b['fail_verify_submit'] for b in info['buttons'])),
        ("离开提示",3,root.find('ReportWebAttr/WebWriteContent/UnloadCheck[@check="true"]') is not None),
        ("业务规则与正反用例",5,all(evidence.get(k,{}).get('passed') for k in ('rules','cases')) and 'rule_coverage' not in missing),
        ("状态权限",4,evidence.get('states',{}).get('passed') and 'policy_coverage' not in missing),
        ("横向一页",3,pages.get('passed') and not pages.get('incomplete')),
        ("脚本与扩展风险",7,bool(jobs and js['passed'] and not check.get('business_risks'))),
        ("字段约束与证据覆盖",3,status=='pending_runtime')]
    points=sum(n for _,n,y in tests if y)
    if points<50 and status=='pending_runtime':
        status='incomplete'
    return dict(**meta,static_score=points,static_max=50,score_kind='self_check',independent=False,
                rubric=[dict(item=k,points=n,earned=n if ok else 0) for k,n,ok in tests],
                runtime_score=None,runtime_max=50,accepted=False,submit_executed=False,
                status=status,missing_evidence=missing,failed_evidence=failed,evidence=evidence,
                js=js,mapping_findings=check.get('mapping_findings',[]),
                issues=check.get('issues',[])+[i for sh in check.get('sheets',[]) for i in sh['issues']]
                       +([check['error']] if check.get('error') else []),warnings=check.get('warnings',[]),
                scope="自检分。调用方提供证据不计独立验收分，正式阅卷使用 fr_score_acceptance。未验证页面交互和数据库结果")


def fr_writeback_delivery(viewlet: str, catalog: list[dict[str,Any]],
                          relations: list[dict[str,Any]] | None=None, rules: list[dict[str,Any]] | None=None,
                          states: list[dict[str,Any]] | None=None, cases: list[dict[str,Any]] | None=None,
                          sheet: str | None=None, expected_source_sha256: str | None=None) -> dict:
    """从最终文件生成带哈希的交付清单，列出工作表、数据集、真实按钮、字段映射和验收证据。参数同 fr_score_writeback。"""
    _,_,raw,root,meta=source(viewlet)
    if expected_source_sha256 and expected_source_sha256.lower()!=meta['source_sha256']:
        return dict(**meta,status='blocked',code='P002',error='交付版本已变化')
    score=fr_score_writeback(viewlet,catalog,relations,rules=rules,states=states,cases=cases,sheet=sheet)
    if score['source_sha256']!=meta['source_sha256'] or source(viewlet)[-1]!=meta:
        return dict(**meta,status='blocked',code='P002',error='生成清单期间版本已变化')
    info=inspect(root)
    buttons=[]
    for sh in root.findall('Report'):
        for w in sh.findall('CellElementList/C/Widget'):
            kind=w.get('class','').split('.')[-1]
            if 'Button' in kind:
                buttons.append(dict(sheet=sh.get('name'),cell=coord_of(w.getparent()),kind=kind))
    return dict(**meta,bytes=len(raw),sheets=info['sheets'],row_buttons=buttons,toolbar=info['buttons'],
                datasets=[d.get('name') for d in root.findall('TableDataMap/TableData')],
                status=score['status'],score=score,submit_executed=False,accepted=False,
                summary=f"共 {len(info['sheets'])} 张工作表、{len(buttons)} 个单元格按钮。自检 {score['static_score']}/50，运行待评。")
