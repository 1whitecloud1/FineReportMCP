"""FineReport 11 page options. Detached XML changes only, never execute a submit."""
from __future__ import annotations

from copy import deepcopy

from lxml import etree as X

from . import cpt_changes as changes
from .cell_io import boolean, color, keys, named, number, put
from .grid_engine import _sheet
from .grid_units import FU
from .pagination import page_info
from .print_tools import _one
from .storage import unique
from .xml_engine import parse_a1, to_a1


def _copy(parent, tag):
    matches = parent.findall(tag)
    old = unique(matches,tag) if matches else None
    return old, deepcopy(old) if old is not None else X.Element(tag)


def _report(root,sheet):
    report = _sheet(root,sheet)
    if report is None or report.find('Block') is not None:
        raise ValueError('请指定普通工作表')
    return report


def _flag(el, tag, key, default=False):
    node = el.find(tag)
    return node.get(key,str(default).lower())=='true' if node is not None else default


def _page_state(web, report):
    node = web.find('WebPageContent/WebPage')
    attr = {} if node is None else node.attrib
    settings = report.find('ReportAttrSet/ReportSettings')
    cfg = {} if settings is None else settings.attrib
    paper,w,h = page_info(report)
    return dict(sheet=report.get('name'),web_scope='workbook',paper_scope='sheet',
                fixed_rows=int(attr.get('pageFixedRowCount',0)) if attr.get('pageFixedRow')=='true' else 0,
                first_page_number=int(cfg.get('firstPageNumber',1)),page_order=int(cfg.get('pageOrder',0)),
                horizontal_center=cfg.get('isHorizontalCenterOnPage')=='true',
                vertical_center=cfg.get('isVerticalCenterOnPage')=='true',
                header_mm=paper['header_mm'],footer_mm=paper['footer_mm'],
                printable=w>0 and h>0)


def fr_set_production_pagination(viewlet: str, sheet: str | None = None, fixed_rows: int | None = None,
                                 first_page_number: int | None = None, page_order: int | None = None,
                                 horizontal_center: bool | None = None, vertical_center: bool | None = None,
                                 header_mm: float | None = None, footer_mm: float | None = None,
                                 output_viewlet: str | None = None, dry_run: bool = True,
                                 expected_source_sha256: str | None = None) -> dict:
    """读或另存普通 CPT。fixed_rows 1–500 作用于整本 Web 分页，0 关闭。首号、原生 page_order 0/1、居中、页眉页脚高度按工作表。
    无变更参数时只读。默认预检，另存需 dry_run=false。重复区域用 fr_manage_pagination，强制分页用 fr_set_cell_properties。"""
    paper_edit = any(v is not None for v in (first_page_number,page_order,horizontal_center,vertical_center,
                                             header_mm,footer_mm))
    if not paper_edit and fixed_rows is None:
        if output_viewlet is not None:
            raise ValueError('请先给出分页设置')
        _,_,_,root,meta = changes.source(viewlet)
        _,web = _copy(root,'ReportWebAttr')
        return dict(**meta,ok=True,settings=_page_state(web,_report(root,sheet)),preview='not_verified')

    def prepare(root,cfg,src,dst,warnings):
        report = _report(root,sheet)
        candidate = deepcopy(report)
        old_web,web = _copy(root,'ReportWebAttr')
        patches = []
        if fixed_rows is not None:
            number(fixed_rows,0,500,integer=True)
            content = _one(web,'WebPageContent')
            page = _one(content,'WebPage')
            page.set('pageFixedRow',boolean(fixed_rows>0))
            if fixed_rows:
                page.set('pageFixedRowCount',str(fixed_rows))
            patches.append(changes.Replacement(root,old_web,web,dict(field='web_fixed_rows',value=fixed_rows)))
            warnings.append('固定行数影响整本 Web 分页。请分别核对打印与网页预览及继承的工具栏。')
        if paper_edit:
            old,new = _copy(report,'ReportAttrSet')
            settings = _one(new,'ReportSettings')
            if first_page_number is not None:
                settings.set('firstPageNumber',str(number(first_page_number,1,1000000,integer=True)))
            if page_order is not None:
                settings.set('pageOrder',str(number(page_order,0,1,integer=True)))
            for attr,v in (('isHorizontalCenterOnPage',horizontal_center),('isVerticalCenterOnPage',vertical_center)):
                if v is not None:
                    settings.set(attr,boolean(v))
            for attr,v in (('headerHeight',header_mm),('footerHeight',footer_mm)):
                if v is not None:
                    settings.set(attr,str(round(number(v,0,1000)*FU['mm'])))
            if old is not None:
                candidate.remove(candidate.find('ReportAttrSet'))
            candidate.append(deepcopy(new))
            patches.append(changes.Replacement(report,old,new,dict(field='print_settings',sheet=report.get('name'))))
        state = _page_state(web,candidate)
        if not state['printable']:
            raise ValueError('页眉页脚、边距超过可用纸幅，请先调整纸张设置')
        return patches,dict(settings=state,preview='not_verified')
    return changes.save(viewlet,output_viewlet,dry_run,expected_source_sha256,'V001',prepare)


_PREFIX = 'com.fr.report.web.button.write.'
_BAR = {'append':('AppendColumnRow','新增记录','appendrow'),'delete':('DeleteColumnRow','删除记录','deleterow'),
        'submit':('Submit','提交','submit'),'verify':('Verify','数据校验','verify')}
_ROW = {'append':('AppendRowButton','插入行','add'),'delete':('DeleteRowButton','删除行','delete')}


def _button(entry):
    cls,title,icon = entry
    node = X.Element('Widget',{'class':_PREFIX+cls})
    attr = X.SubElement(node,'WidgetAttr',description='')
    X.SubElement(attr,'MobileBookMark',useBookMark='false',bookMarkName='',frozen='false')
    X.SubElement(attr,'PrivilegeControl')
    put(node,'Text',title)
    put(node,'IconName',icon)
    if cls=='Submit':
        X.SubElement(node,'Verify',failVerifySubmit='false',value='true')
        X.SubElement(node,'Sheet',onlySubmitSelect='false')
    return node


def _toolbar(content, options):
    keys(options,_BAR,'toolbar')
    for op, enabled in options.items():
        boolean(enabled)
        cls = _BAR[op][0]
        found = [n for n in content.findall('ToolBars/ToolBarManager/ToolBar/Widget')
                 if n.get('class','').split('.')[-1]==cls]
        if found:
            widget = unique(found,'工具栏按钮')
            if enabled and op=='submit':
                check=_one(widget,'Verify')
                check.set('failVerifySubmit','false')
                check.set('value','true')
            if not enabled:
                if (widget.find('.//Listener') is not None or widget.find('.//JavaScript') is not None or
                        widget.find('.//PrivilegeControl/*') is not None or widget.get('class')!=_PREFIX+cls):
                    raise ValueError('已有自定义按钮或权限设置，请单独核对')
                widget.getparent().remove(widget)
        elif enabled:
            bars = _one(content,'ToolBars')
            managers = bars.findall('ToolBarManager')
            if managers:
                top = [m for m in managers if m.find('Location/Embed[@position="1"]') is not None]
                manager = unique(top or managers,'工具栏')
            else:
                manager = X.SubElement(bars,'ToolBarManager')
                X.SubElement(X.SubElement(manager,'Location'),'Embed',position='1')
            _one(manager,'ToolBar').append(_button(_BAR[op]))


def _coord(name):
    x,y = parse_a1(named(name,'坐标'))
    if y<0 or y>100000:
        raise ValueError('行号范围为 1–100001')
    return x,y


def _buttons(cells, specs):
    if not isinstance(specs,list) or not 1<=len(specs)<=32:
        raise ValueError('row_buttons 需要 1–32 个按钮配置')
    used = set()
    for spec in specs:
        keys(spec,('coord','action','target','replace'),'行按钮')
        action = spec.get('action')
        if action not in _ROW:
            raise ValueError('action 仅支持 append 或 delete')
        replace=spec.get('replace',False)
        boolean(replace)
        x,y = _coord(spec.get('coord'))
        tx,ty = _coord(spec.get('target'))
        if (x,y) in used or (x,y)==(tx,ty) or y!=ty:
            raise ValueError('按钮需与扩展目标同一行且坐标不可重复')
        used.add((x,y))
        target = unique(cells.findall(f"C[@c='{tx}'][@r='{ty}']"),'行按钮目标')
        if target.find('Expand[@dir="0"]') is None:
            raise ValueError('行按钮 target 应是纵向扩展的单元格')
        at = []
        for c in cells.findall('C'):
            i,j = int(c.get('c',0)),int(c.get('r',0))
            if i<=x<i+int(c.get('cs',1)) and j<=y<j+int(c.get('rs',1)):
                if (i,j)!=(x,y) or c.get('cs','1')!='1' or c.get('rs','1')!='1':
                    raise ValueError('按钮不能覆盖合并区域')
                at.append(c)
        if at:
            cell = unique(at,'按钮位置')
            if replace:
                if cell.find('O[@t]') is not None or cell.find('O/*') is not None:
                    raise ValueError('行按钮只允许替换普通文本及其超链接，禁止覆盖公式或字段')
                for tag in ('O','NameJavaScriptGroup'):
                    for old in cell.findall(tag):
                        cell.remove(old)
            if any(cell.find(t) is not None for t in ('O','Widget','Listener','HyperLink','NameJavaScriptGroup')) or cell.find('Expand[@dir]') is not None:
                raise ValueError('按钮只写入空白位置，请保留原内容和控件')
        else:
            cell = X.SubElement(cells,'C',c=str(x),r=str(y))
            X.SubElement(cell,'PrivilegeControl')
        node = _button(_ROW[action])
        X.SubElement(node,'FixCell',row=str(ty),col=str(tx))
        expand=_one(cell,'Expand')
        expand.set('leftParentDefault','false')
        expand.set('left',to_a1(tx,ty))
        cell.insert(cell.index(expand),node)


def _write_state(web,cells):
    content = web.find('WebWriteContent')
    if content is None:
        content = X.Element('WebWriteContent')
    controls = [n.get('class','').split('.')[-1] for n in content.findall('ToolBars/ToolBarManager/ToolBar/Widget')]
    buttons = []
    for c in cells.findall('C'):
        for w in c.findall('Widget'):
            cls = w.get('class','').split('.')[-1]
            for op,(kind,_,_) in _ROW.items():
                if kind==cls:
                    fix = w.find('FixCell')
                    buttons.append(dict(action=op,coord=to_a1(int(c.get('c',0)),int(c.get('r',0))),
                                        target=to_a1(int(fix.get('col')),int(fix.get('row'))) if fix is not None else None))
    selected = content.find('SelectedColor/color/FineColor')
    if selected is None:
        selected = content.find('SelectedColor')
    value = selected.get('color') if selected is not None else None
    return dict(web_scope='workbook',configured=web.find('WebWriteContent') is not None,
                row_color=f'#{int(value)&0xffffff:06X}' if value and value.lstrip('-').isdigit() else None,
                auto_stash=_flag(content,'OtherAttr','autoStash',_flag(content,'OtherAttr','isAutoStash')),
                unload_check=_flag(content,'UnloadCheck','check',True),
                show_widgets=_flag(content,'ShowWidgets','show'),
                highlight_row=_flag(content,'EditRowColor','setColor'),
                toolbar={k:cls in controls for k,(cls,_,_) in _BAR.items() if k in ('append','delete') or cls in controls},
                row_buttons=buttons[:100],button_count=len(buttons),submit_executed=False)


def fr_set_writeback_page(viewlet: str, sheet: str | None = None, auto_stash: bool | None = None,
                          unload_check: bool | None = None, show_widgets: bool | None = None,
                          highlight_row: bool | None = None, row_color: str | None = None, toolbar: dict | None = None,
                          row_buttons: list[dict] | None = None, output_viewlet: str | None = None,
                          dry_run: bool = True, expected_source_sha256: str | None = None) -> dict:
    """读或另存 CPT 填报页。整本支持自动暂存、离开提示、显示控件、编辑行高亮和 toolbar={"append":true,"delete":true,"submit":true,"verify":true}。submit 开启校验且禁止校验失败后提交。
    工作表行按钮 row_buttons=[{"coord":"G2","action":"append","target":"A2"}]，target 为同一行纵向扩展格。核对后加 replace=true 可替换纯文本及其链接。
    row_color 传 #RRGGBB，默认同时开启高亮。无设置只读，默认预检，不提交、不入库。提交映射另用 fr_set_writeback。"""
    web_edit = any(v is not None for v in (auto_stash,unload_check,show_widgets,highlight_row,row_color,toolbar))
    if not web_edit and row_buttons is None:
        if output_viewlet is not None:
            raise ValueError('请先给出填报页设置')
        _,_,_,root,meta = changes.source(viewlet)
        _,web = _copy(root,'ReportWebAttr')
        report = _report(root,sheet)
        _,cells = _copy(report,'CellElementList')
        return dict(**meta,ok=True,sheet=report.get('name'),settings=_write_state(web,cells),preview='not_verified')

    def prepare(root,cfg,src,dst,warnings):
        report = _report(root,sheet)
        old_web,web = _copy(root,'ReportWebAttr')
        old_cells,cells = _copy(report,'CellElementList')
        patches = []
        if web_edit:
            if web.find('WebWriteContent') is None:
                warnings.append('新增模板级填报页配置，请在设计器核对继承的工具栏和提交入口')
            content = _one(web,'WebWriteContent')
            if toolbar is not None:
                _toolbar(content,toolbar)
            highlight = True if row_color is not None and highlight_row is None else highlight_row
            if row_color is not None:
                selected = _one(content,'SelectedColor')
                shade = color(row_color)
                if 'color' in selected.attrib:
                    selected.set('color',shade)
                fine = _one(_one(selected,'color'),'FineColor')
                fine.attrib.update(dict(color=shade,hor='-1',ver='-1'))
            for tag,key,v in (('EditRowColor','setColor',highlight),('UnloadCheck','check',unload_check),
                              ('ShowWidgets','show',show_widgets),('OtherAttr','autoStash',auto_stash)):
                if v is not None:
                    node = _one(content,tag)
                    node.set(key,boolean(v))
                    if key=='autoStash' and 'isAutoStash' in node.attrib:
                        node.set('isAutoStash',boolean(v))
            patches.append(changes.Replacement(root,old_web,web,dict(field='writeback_page')))
        if row_buttons is not None:
            _buttons(cells,row_buttons)
            patches.append(changes.Replacement(report,old_cells,cells,dict(field='row_buttons',sheet=report.get('name'))))
        warnings.append('仅配置界面。请用 fr_validate_writeback 检查提交映射、键和事件，并核对用户权限。')
        return patches,dict(settings=_write_state(web,cells),preview='not_verified',sheet=report.get('name'))
    return changes.save(viewlet,output_viewlet,dry_run,expected_source_sha256,'V001',prepare)


TOOLS = (fr_set_production_pagination,fr_set_writeback_page)
