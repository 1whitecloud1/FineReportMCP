"""CPT print estimates at design time. Does not run a report or expand template formulas."""
from __future__ import annotations

import re

from .grid_units import DEFAULT_HEIGHT, DEFAULT_WIDTH, FU, MAX_FU, measure, paper_values
from .input_checks import InputIssue
from .xml_engine import parse_a1, to_a1


def axis_name(index, columns):
    return to_a1(index, 0)[:-1] if columns else str(index+1)


def _index(key, columns):
    if columns and re.fullmatch('[A-Za-z]{1,3}', str(key)):
        return parse_a1(key+'1')[0]
    if not columns and re.fullmatch('[1-9][0-9]{0,5}', str(key)):
        return int(key)-1
    raise InputIssue('column_counts 用列字母如 C，row_counts 用行号如 "4"')


def counts(mapping, columns):
    if mapping is None:
        return {}
    if not isinstance(mapping, dict) or len(mapping) > 256:
        raise InputIssue('每个方向最多指定 256 个扩展位置')
    result = {}
    for key, value in mapping.items():
        index = _index(key, columns)
        if type(value) is not int or not 1 <= value <= 100000 or index in result:
            raise InputIssue('扩展数量是含原行列的总次数，应传 1 至 100000 的整数且位置不能重复')
        result[index] = value
    return result


def _axis(grid, n, columns):
    node = grid.find('ColumnWidth' if columns else 'RowHeight')
    default = DEFAULT_WIDTH if columns else DEFAULT_HEIGHT
    values = []
    if node is not None:
        default = int(node.get('defaultValue', default))
        values = [int(s) for s in (node.text or '').split(',', n)[:n] if s.strip()]
    values.extend([default]*(n-len(values)))
    if any(x < 0 or x > MAX_FU for x in values):
        raise InputIssue('存在无效的原生行高或列宽')
    return values


def axes(grid):
    nx = ny = 0
    dynamic = [set(), set()]
    for c in grid.findall('CellElementList/C'):
        x,y = int(c.get('c',0)), int(c.get('r',0))
        w,h = int(c.get('cs',1)), int(c.get('rs',1))
        if min(x,y)<0 or min(w,h)<1 or x+w>18278 or y+h>100001:
            raise InputIssue('行列超出分页估算范围，最多 ZZZ 列、100001 行')
        nx,ny = max(nx,x+w), max(ny,y+h)
        exp = c.find('Expand')
        if exp is not None and exp.get('dir') in ('0','1'):
            if exp.get('dir')=='1':
                dynamic[0].add(x)
            else:
                dynamic[1].add(y)
    return _axis(grid,nx,True), _axis(grid,ny,False), dynamic


def sizing(values, columns, start=0, end=None):
    end = len(values) if end is None else min(len(values),end)
    return {axis_name(i,columns): measure(values[i]) for i in range(max(0,start),end)}


def page_info(report):
    cfg = report.find('ReportAttrSet/ReportSettings')
    paper = cfg.find('PaperSetting') if cfg is not None else None
    w,h,landscape,margins = paper_values(paper)
    if landscape:
        w,h = h,w
    header,footer = (int(cfg.get(k,0)) if cfg is not None else 0 for k in ('headerHeight','footerHeight'))
    if min(w,h)<=0 or min(header,footer,*margins.values()) < 0:
        raise InputIssue('纸幅、边距或页眉页脚高度无效')
    aw,ah = w-margins['left']-margins['right'], h-margins['top']-margins['bottom']-header-footer
    return dict(orientation='landscape' if landscape else 'portrait',
                width_mm=measure(w)['mm'], height_mm=measure(h)['mm'],
                margins_mm={k:measure(v)['mm'] for k,v in margins.items()},
                default_paper=paper is None or paper.find('PaperSize') is None,
                default_margins=paper is None or paper.find('Margin') is None,
                header_mm=measure(header)['mm'],footer_mm=measure(footer)['mm'],
                available_width_mm=measure(aw)['mm'], available_height_mm=measure(ah)['mm']), aw,ah


def _pack(sizes, repeat, capacity, breaks=None):
    """Greedy whole row/column packing with repeated headers and footers reserved."""
    usable = capacity-repeat
    if usable < 0 or any(size>usable for size,count in sizes):
        return None
    remaining, pages = usable, 1
    pending, occupied = False, False
    for i,(size,n) in enumerate(sizes):
        if not size:
            continue
        before, after = breaks[i] if breaks else (False,False)
        if occupied and (pending or before):
            remaining = usable
            pages += 1
        occupied, pending = True, after
        if (before or after) and n>1:
            # First copy may still fit on the preceding page. Each following
            # copy begins a fresh page. No blank page after the final break.
            pages += n-1 + int(size>remaining)
            remaining = usable-size
            continue
        take = min(n, remaining//size)
        remaining -= take*size
        n -= take
        if n:
            per = usable//size
            pages += (n+per-1)//per
            remaining = usable - ((n-1)%per+1)*size
    return pages


def _fixed_pages(body, breaks, limit, repeat, available):
    """First split into row-count batches, then apply paper and explicit breaks."""
    batch, flags, used, total = [], [], 0, 0
    for (size,count),marker in zip(body,breaks):
        if not size:
            continue
        while count:
            if not used and count>=limit:
                batches,count = divmod(count,limit)
                total += batches*_pack([(size,limit)],repeat,available,[marker])
                continue
            take = min(limit-used,count)
            batch.append((size,take))
            flags.append(marker)
            used += take
            count -= take
            if used==limit:
                total += _pack(batch,repeat,available,flags)
                batch,flags,used = [],[],0
    return total+(_pack(batch,repeat,available,flags) if batch else 0)


def _estimate(grid, values, columns, mapping, dynamic, available, issue, fixed_rows=None):
    axis = '列' if columns else '行'
    tags = ('HC','FC') if columns else ('HR','FR')
    copies = counts(mapping, columns)
    if any(k>=len(values) for k in copies):
        raise InputIssue('扩展位置超出当前模板的有效范围，请用 fr_inspect_grid 核对')
    repeated, ranges = set(), {}
    for tag in tags:
        el = grid.find('ReportPageAttr/'+tag)
        if el is None or ('F' not in el.attrib and 'T' not in el.attrib):
            continue
        a,b = int(el.get('F','-1')), int(el.get('T','-1'))
        if (a,b)==(-1,-1) and 'F' in el.attrib and 'T' in el.attrib:
            continue  # Native "no repeat" sentinel.
        if not 0 <= a <= b < len(values) or repeated and a<=max(repeated):
            issue('PG04', '重复范围越界、重叠或顺序颠倒，请检查 '+tag, True)
            continue
        repeated.update(range(a,b+1))
        ranges[tag] = [axis_name(a,columns), axis_name(b,columns)]
    unresolved = sorted(dynamic - copies.keys())
    multiples, padding = {}, {}
    for c in grid.findall('CellElementList/C'):
        exp = c.find('Expand')
        if exp is None or exp.get('dir')!=('1' if columns else '0'):
            continue
        i = int(c.get('c' if columns else 'r',0))
        multiple = int(exp.get('multiNumber',1))
        if multiple<=1:
            continue
        if multiple>10000 or i in multiples and multiples[i]!=multiple:
            issue('PG16','数据倍数冲突或超出可估算范围，请核对扩展格',False)
            continue
        multiples[i]=multiple
    for i,multiple in multiples.items():
        if i in copies:
            padding[axis_name(i,columns)] = (-copies[i])%multiple
            copies[i] += padding[axis_name(i,columns)]
    if unresolved:
        issue('PG05', f'未给出动态{axis}的展开数，暂按一次估算。请提供'+
              (' column_counts' if columns else ' row_counts'), False)
    wide = [i for i,n in enumerate(values) if n > (480 if columns else 240)*FU['px']]
    if wide:
        locations = ','.join(axis_name(i,columns) for i in wide[:8])
        issue('PG01' if columns else 'PG02', f'{locations} 的{axis}尺寸异常大，请核对单位。' +
              ('裸数字按字符宽处理，90 像素请传 "90px"' if columns else '裸数字按像素处理，磅值请带 pt'), False)
    fixed = sum(values[i]*copies.get(i,1) for i in repeated)
    indices = [i for i in range(len(values)) if i not in repeated]
    body = [(values[i],copies.get(i,1)) for i in indices]
    before, after = set(), set()
    suffix = 'Column' if columns else 'Row'
    for cell in grid.findall('CellElementList/C'):
        attr = cell.find('CellPageAttr')
        if attr is None:
            continue
        i = int(cell.get('c' if columns else 'r',0))
        span = int(cell.get('cs' if columns else 'rs',1))
        if attr.get('pageBefore'+suffix)=='true':
            before.add(i)
        if attr.get('pageAfter'+suffix)=='true':
            after.add(i+span-1)
    if repeated & (before|after):
        issue('PG13','重复区内有强制分页，请在原生预览核对分页位置',False)
    breaks = [(i in before,i in after) for i in indices]
    expanded = fixed + sum(v*n for v,n in body)
    pages = _pack(body, fixed, available, breaks) if available > 0 else None
    web_pages = (_fixed_pages(body,breaks,fixed_rows,fixed,available)
                 if fixed_rows and pages and not unresolved else None)
    if pages is None:
        excess=fixed+max((size for size,_ in body),default=0)-available
        if available>0 and 0 < excess < FU['px']:
            issue('PG12', f'完整{axis}连同重复区域超出纸幅不足一个像素，需预览确认取整效果', False)
        else:
            issue('PG03', f'可用纸幅不足以放下完整的{axis}或重复区域，请核对边距、纸张方向与尺寸', True)
    elif pages > 1:
        issue('PG06' if columns else 'PG07', ('横向' if columns else '纵向') +
              f'预计分为 {pages} 页，已计入重复区域', False)
    return dict(design_mm=measure(sum(values))['mm'], expanded_mm=measure(expanded)['mm'],
                expanded_fu=expanded, available_fu=available, repeated_mm=measure(fixed)['mm'],
                repeat_ranges=ranges, pages=pages, count=len(values),
                padded=padding, web_pages=web_pages,
                break_before=[axis_name(i,columns) for i in sorted(before)[:50]],
                break_after=[axis_name(i,columns) for i in sorted(after)[:50]],
                body_count=sum(n for v,n in body if v),
                expanded_count=len(values)+sum(n-1 for n in copies.values()),
                unresolved=[axis_name(i,columns) for i in unresolved[:50]],
                oversized=[axis_name(i,columns) for i in wide[:50]], oversized_count=len(wide),
                counts={axis_name(i,columns):n for i,n in copies.items()})


def estimate(report, grid, column_counts=None, row_counts=None, require_single_width=False, *, workbook=None):
    issues=[]
    def issue(code, detail, fail):
        issues.append(dict(code=code,level='FAIL' if fail else 'WARN',detail=detail))
    widths, heights, dynamic = axes(grid)
    paper,aw,ah = page_info(report)
    if not widths or not heights or not any(widths) or not any(heights):
        issue('PG08','未找到完整可见网格，无法估算实际页面',False)
    x = _estimate(grid,widths,True,column_counts,dynamic[0],aw,issue)
    if workbook is None and hasattr(report,'getroottree'):
        workbook = report.getroottree().getroot()
    web = workbook.find('ReportWebAttr/WebPageContent/WebPage') if workbook is not None else None
    fixed = web is not None and web.get('pageFixedRow')=='true'
    web_count = web.get('pageFixedRowCount','') if fixed else ''
    limit = int(web_count) if re.fullmatch(r'[1-9]\d{0,2}',web_count) and int(web_count)<=500 else None
    y = _estimate(grid,heights,False,row_counts,dynamic[1],ah,issue,limit)
    if require_single_width and (x['pages']!=1 or x['unresolved'] or not any(widths)):
        issue('PG09','要求横向一页，当前尺寸超限或缺少展开数量',True)
    if x['oversized_count'] >= 3 and x['oversized_count']*2 >= len(widths):
        issue('PG10','至少一半且不少于三列超过 480px，疑似把像素数当成了字符宽。请确认是否确需超宽版面',True)
    if paper['width_mm']>420 or paper['height_mm']>420:
        issue('PG11','纸幅超过 A3 长边，建议核对是否由过大列宽导致自动扩纸',False)
    web_pages = y.pop('web_pages')
    x.pop('web_pages')
    batches = None
    if fixed:
        if not limit:
            issue('PG14','Web 固定行数有效范围为 1–500，请核对 pageFixedRowCount',True)
        elif y['body_count'] and not y['unresolved']:
            batches = (y['body_count']+limit-1)//limit
            if web_pages and web_pages>batches:
                issue('PG15','纸面空间或强制分页导致 Web 页数多于固定行数分段数',False)
        if dynamic[0]:
            issue('PG17','存在横向扩展，请核对列分组是否导致固定行数失效',False)
    failures=sum(i['level']=='FAIL' for i in issues)
    incomplete=bool(x['unresolved'] or y['unresolved'] or not any(widths) or not any(heights)
                    or any(i['code'] in ('PG03','PG04','PG12','PG13','PG16') for i in issues))
    total = x['pages']*y['pages'] if x['pages'] and y['pages'] and not incomplete else None
    return dict(passed=not failures,issues=issues,fail_count=failures,warn_count=len(issues)-failures,
                sheet=report.get('name'), paper=paper, horizontal=x,vertical=y,estimated_pages=total,
                web_pagination=dict(fixed=fixed,rows_per_page=limit,row_batches=batches,
                                    estimated_pages=web_pages*x['pages'] if web_pages and total else None),
                incomplete=incomplete,preview='not_verified',
                scope='纸面计入数据倍数补齐和强制分页。Web 先按可见非重复行分段，再按纸面和强制分页估算。自动行高、缩放、跨页合并和嵌套分组须预览。')


def audit_pagination(root):
    """Bound the per-sheet output of general inspection, including legacy report types."""
    results=[]
    skipped=0
    for report in root.findall('Report'):
        if report.find('Block') is not None or report.find('CellElementList/C') is None:
            skipped+=1
            continue
        try:
            results.append(estimate(report,report,workbook=root))
        except (ValueError,OverflowError,TypeError):
            skipped+=1
    fail=sum(r['fail_count'] for r in results)
    warn=sum(r['warn_count'] for r in results)
    issues=[dict(sheet=r['sheet'],**i) for r in results for i in r['issues']]
    return dict(passed=not fail,fail_count=fail,warn_count=warn,issues=issues[:50],
                checked=len(results),skipped=skipped,sheets=results[:8],preview='not_verified')
