"""Independent structural scoring for the synthetic crosstab in test_layout_review."""
import re
from finereport_mcp.data_columns import aggregation_from_o, mode_from_o, parse_binding
from finereport_mcp.grid_units import FONT_SCALE, FU, read_diagonal
from finereport_mcp.pagination import axes, estimate
from finereport_mcp.storage import parse_xml
from finereport_mcp.validators.sql_validator import simple_sql_issue, strip_comments
from finereport_mcp.xml_engine import to_a1

def compact(s):
    return re.sub(r'\s+', '', s or '').strip('：:')


def structure(root, ref, details=None):
    checks = []
    critical = []
    def check(points, ok, label, *, required=False):
        checks.append((points, bool(ok), label))
        if required and not ok:
            critical.append(label)

    reports = root.findall('Report')
    ds = root.findall('TableDataMap/TableData')
    if root.tag != 'WorkBook' or not reports:
        raise ValueError('未找到普通报表工作表')
    cells = {}
    for cell in reports[0].findall('CellElementList/C'):
        addr = to_a1(int(cell.get('c', 0)), int(cell.get('r', 0)))
        if addr in cells:
            raise ValueError('重复的单元格 ' + addr)
        cells[addr] = cell
    empty = parse_xml(b'<Empty/>')
    def node(addr, path):
        found = cells.get(addr, empty).find(path)
        return found if found is not None else empty
    def title(addr):
        return compact(''.join(node(addr, 'O').itertext()))
    def span(addr):
        c = cells.get(addr, empty)
        return int(c.get('cs', 1)), int(c.get('rs', 1))
    def parent(addr, axis, expected):
        e = node(addr, 'Expand')
        if e.get(axis):
            return e.get(axis).upper() == expected
        return expected is None or e.get(axis+'ParentDefault') != 'false'
    def direction(addr):
        return node(addr, 'Expand').get('dir')
    def formula(addr):
        o = node(addr, 'O')
        if o.get('class') != 'com.fr.base.Formula' and o.get('t') != 'Formula':
            return ''
        return compact(''.join(o.itertext())).upper().lstrip('=').replace('$','')
    table = ds[0] if ds else empty
    name = table.get('name')
    def bind(addr, field):
        return parse_binding(node(addr, 'O')) == (name, field)
    def group(addr, field, axis):
        return bind(addr, field) and mode_from_o(node(addr,'O')) == 'group' and direction(addr) == axis
    def summed(addr):
        return bind(addr, '销量') and aggregation_from_o(node(addr, 'O')) == 'sum'

    dim = ref['dim']
    sql = strip_comments(table.findtext('Query', '')).strip().rstrip(';')
    sql = re.sub(r'["\[\]\x60]', '', sql)
    proj = re.match(r'(?is)^\s*SELECT\s+(.*?)\s+FROM\s+(?:PUBLIC\.)?销量(?:\s|$)', sql)
    fields = {part.strip().split('.')[-1] for part in proj[1].split(',')} if proj else set()
    check(4, len(reports)==len(ds)==1 and name and table.findtext('Connection/DatabaseName','').strip().lower()=='frdemo' and proj,
          '单工作表和一个 FRDemo 销量明细数据集')
    check(6, fields == {'地区', '销售员', dim, '销量'} and len(proj[1].split(','))==4 and not simple_sql_issue(sql)
          and re.fullmatch(r'(?is)\s*(?:WHERE\s+1\s*=\s*1\s*)?(?:ORDER\s+BY\s+[\w\s.,]+)?',sql[proj.end():]),
          '只投影所需四字段，保留全部明细，无透视或预聚合', required=True)
    check(3, title('A1') == ref['name'].split('_',1)[1] and span('A1')==(4,2), '标题和合并范围')
    diagonal = read_diagonal(node('A3','O'))
    labels = diagonal['labels'] if diagonal else re.split(r'[|/、，,\s]+', ''.join(node('A3','O').itertext()).strip())
    check(3, span('A3') == span('A5') == (2,1) and sorted(map(compact,labels)) == sorted(['地区','销售员',dim])
          and title('D3')=='销售总量' and title('A5')=='总计', '维度表头和合计标签')
    styles = root.findall('StyleList/Style')
    def style(addr):
        idx = int(cells.get(addr, empty).get('s', '-1'))
        return styles[idx] if 0 <= idx < len(styles) else empty
    font = style('A1').find('FRFont')
    pts = int(font.get('size','0')) / FONT_SCALE if font is not None else None
    check(2, pts == 15 and int(font.get('style','0')) & 1
          and style('A1').get('horizontal_alignment')=='0', '标题 15 磅加粗居中')
    def black(edge):
        if edge is None or int(edge.get('style','0')) <= 0:
            return False
        color = edge.find('color/FineColor')
        return (color if color is not None else edge).get('color','-16777216') in ('-16777216','0')
    addresses = ('A1','A3','C3','D3','A4','B4','C4','D4','A5','C5','D5')
    check(2, all(black(style(a).find('Border/'+side)) for a in addresses for side in ('Top','Bottom','Left','Right'))
          and all(style(a).get('horizontal_alignment')=='0' for a in addresses if a!='A3' or not diagonal),
          '表格居中和四边黑色实线')
    widths, heights, _ = axes(reports[0])
    # The four design columns of the local NewbieGuide cross-tab, in native units.
    original = (3022600,3239588,2926080,3556000)
    check(4, len(widths)==4 and all(base/2 <= n <= base*2 for n,base in zip(widths,original)),
          '四列宽度在官方样例的 0.5 至 2 倍以内')
    check(2, len(heights)==5 and 26 <= sum(heights[:2])/FU['px'] <= 150
          and all(16 <= n/FU['px'] <= 100 for n in heights[2:]), '标题、表头、明细与合计行高')
    pages = None
    if len(widths)>=3 and len(heights)>=4:
        pages = estimate(reports[0],reports[0],{'C':len(ref['labels'])},{'4':len(ref['rows'])},True)
    check(4, pages and pages['passed'] and pages['estimated_pages']==1 and
          max(pages['paper']['width_mm'],pages['paper']['height_mm']) <= 420,
          '按参考数据展开后在常规纸幅内单页显示', required=True)
    check(3, group('A4','地区','0'), '地区纵向分组')
    check(3, group('B4','销售员','0') and parent('B4','left','A4'), '销售员按地区纵向分组')
    check(3, group('C3', dim, '1'), dim+'横向分组')
    check(3, bind('C4','销量') and direction('C4') not in ('0','1')
          and parent('C4','left','B4') and parent('C4','up','C3'), '交叉格绑定和父格', required=True)
    check(4, summed('C4') or (dim == '产品' and bind('C4','销量') and mode_from_o(node('C4','O')) in ('list','group')),
          'C4 按产品类型汇总求和' if dim=='产品类型' else 'C4 单值或求和', required=True)
    check(6, (summed('D4') or formula('D4') == 'SUM(C4)') and parent('D4','left','B4')
          and parent('D4','up',None) and direction('D4') not in ('0','1'), '销售员行总量')
    check(4, (formula('C5') == 'SUM(C4)' or summed('C5')) and parent('C5','up','C3')
          and parent('C5','left',None), '列合计')
    check(4, (formula('D5') in ('SUM(D4)','SUM(C5)','SUM(C4)') or summed('D5')) and
          parent('D5','left',None) and parent('D5','up',None), '全部销量总计')
    if details is not None:
        details.update(critical=critical, diagonal=diagonal, pages=pages, pts=pts,
                       widths=[round(n/FU['px'],1) for n in widths[:4]])
    return checks
