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
    return list(found.values())


def fr_audit_writeback(viewlet: str, catalog: list[dict[str,Any]] | None=None,
                       relations: list[dict[str,Any]] | None=None) -> dict:
    """只读扫描按钮、动态行、合计回写、异常放行、联动误清及主从映射。WB01–WB09 是静态风险，未执行脚本。"""
    from .writeback_tools import fr_validate_writeback
    result = fr_validate_writeback(viewlet,catalog,relations)
    return result


def fr_score_writeback(viewlet: str, catalog: list[dict[str,Any]], relations: list[dict[str,Any]] | None=None,
                       detail_rows: int=100) -> dict:
    """填报独立技术评分。静态 50 分，实测 50 分保留待评。仅用于主从填报，不接受自行声明实测通过。"""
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
    buttons={n.get('class','').split('.')[-1] for n in root.iter('Widget')}
    sheet=root.find('Report')
    pages=fr_check_pagination(viewlet, sheet=sheet.get('name'), row_counts=rows or None,require_single_width=True)
    if any(x.get('source_sha256')!=meta['source_sha256'] for x in (pages,check)):
        raise ValueError("评分时版本已变化")
    tests=[
        ("主从映射与完整键",15,bool(catalog and relations and len(jobs)>=2 and check.get('mapping_passed'))),
        ("增删行定位",5,bool(rows and {'AppendRowButton','DeleteRowButton'}<=buttons and
                       not info["page_checks"]["unverified_row_targets"])),
        ("提交和校验入口",5,{'Submit','Verify'}<=buttons and not any(b['fail_verify_submit'] for b in info['buttons'])),
        ("离开提示",3,root.find('ReportWebAttr/WebWriteContent/UnloadCheck[@check="true"]') is not None),
        ("原生校验器",5,root.find('Report/ReportWriteAttr/TopVerifier') is not None),
        ("条件控件",4,any('WidgetHighlightAction' in a.get('class','') for a in root.iter('HighlightAction'))),
        ("横向一页",3,pages.get('passed') and not pages.get('incomplete')),
        ("脚本与扩展风险",10,bool(jobs and check.get('passed') and not check.get('business_risks')))]
    return dict(**meta,static_score=sum(n for _,n,y in tests if y),static_max=50,
                rubric=[dict(item=k,points=n,earned=n if ok else 0) for k,n,ok in tests],
                runtime_score=None,runtime_max=50,accepted=False,submit_executed=False,
                status='pending_runtime' if check.get('passed') else 'blocked',
                issues=check.get('issues',[]),warnings=check.get('warnings',[]),
                scope="技术检查，未验证页面交互和数据库结果，不代替业务阅卷")
