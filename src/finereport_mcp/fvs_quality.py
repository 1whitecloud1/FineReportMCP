"""Native geometry diagnostics plus text runs sampled against the actual preview pixels."""
import re
import unicodedata
from collections import Counter

from . import fvs_tables
from .fvs_business import _rect, numeric
from .fvs import _value


def _rgb(value):
    if isinstance(value,str) and re.fullmatch('#[0-9a-fA-F]{6}',value):
        return tuple(bytes.fromhex(value[1:]))
    if isinstance(value,str) and re.fullmatch('-?[0-9]{1,12}',value):
        return tuple((int(value)>>i)&255 for i in (16,8,0))


def contrast(a,b):
    def luminance(rgb):
        def lin(c):
            v=c/255
            return v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4
        return sum(lin(c)*w for c,w in zip(rgb,(.2126,.7152,.0722)))
    x,y=sorted([luminance(a),luminance(b)])
    return (y+.05)/(x+.05)


def _table(m,w,t,page):
    if t.get('read_only') or not t.get('bindings'):
        return
    _,root,body=fvs_tables._ec(m.g,w,False)
    box=_rect(w)
    width=sum(c['width_fu'] for c in t['columns'] if c['visible'])/38100
    heights=[int(v)/38100 for v in (body.findtext('RowHeight') or '').strip(',').split(',') if v.isdigit()]
    if box and width and heights and t.get('page_rows') and t.get('fit_mode') in ('width','none'):
        factor=box[2]/width if t['fit_mode']=='width' else 1
        need=(heights[0]+heights[min(1,len(heights)-1)]*t['page_rows'])*factor+32
        if need>box[3]+4 or t['fit_mode']=='none' and width>box[2]+2:
            m.flag('FV53',w,'分页行高或列宽超出组件。用 fr_fit_fvs_table 减少行数或调整列宽后实测',
                   'FAIL' if need>box[3]*1.15 or width>box[2]*1.15 else 'WARN',
                   scale=round(factor,3),required_height=round(need),available_height=box[3])
    bg=w.get('background') or page.get('background') or {}
    if not isinstance(bg,dict) or bg.get('type')!='color':
        return
    styles=root.findall('ElementCaseEditor/StyleList/Style')
    for cell in body.findall("CellElementList/C[@r='1']"):
        s=cell.get('s','')
        if not s.isdigit() or int(s)>=len(styles):
            continue
        style=styles[int(s)]
        fore=style.find('FRFont/foreground/FineColor')
        back=style.find('Background/color/FineColor')
        a=_rgb(fore.get('color')) if fore is not None else (0,0,0)
        b=_rgb(back.get('color') if back is not None else bg.get('value'))
        if a and b and contrast(a,b)<3:
            m.flag('FV54',w,'表格正文与底色对比不足。指定正文 color 并用真实截图核对',
                   'WARN',estimated_contrast=round(contrast(a,b),2),implicit=fore is None)
            break


def inspect(m):
    visible=False
    for page in m.board.pages:
        items=[w for w in page['widgets'] if not w.get('hide') and w.get('opacity',100)!=0]
        visible |= bool(items)
        for w in items:
            box=_rect(w)
            if w['id'] in m.tables:
                _table(m,w,m.tables[w['id']],page)
            if w['type']=='d-text-title' and box:
                p=w['props']
                label=_value(p)
                size=numeric((p.get('style') or {}).get('fontSize'))
                if isinstance(label,str) and size and '\n' not in label and box[3]<float(size)*1.8:
                    width=sum(1 if unicodedata.east_asian_width(c) in ('F','W') else .5 for c in label)*float(size)
                    if width>box[2]+6:
                        m.flag('FV55',w,'标题宽度不足，建议分行或精简，须在实际画面检查两端文字','WARN',
                               estimated_width=round(width),available_width=box[2])
        for link in m.links:
            src=link['src']
            if src not in items:
                continue
            a=_rect(src)
            if not a or min(a[2:])<=0:
                continue
            for w in items:
                b=_rect(w)
                if not b or w==src or not w['type'].startswith(('d-chart-','d-workbook','d-text-title')):
                    continue
                dx,dy=(min(a[i]+a[i+2],b[i]+b[i+2])-max(a[i],b[i]) for i in (0,1))
                if min(dx,dy)>4 and dx*dy>=a[2]*a[3]*.02:
                    m.flag('FV52',src,'可点击图与其他组件重叠，移开后实测每个分类',
                           'FAIL' if dx*dy>=a[2]*a[3]*.10 else 'WARN',other=w['name'],
                           overlap_percent=round(100*dx*dy/(a[2]*a[3]),1))
    if not visible:
        m.flag('FV50',{},'空白或全隐藏大屏只能作为草稿，不能交付')
    for kpi in m.kpis:
        w=kpi['widget']
        cat=m.charts[w['id']].get('category')
        rows=m.snapshots.get(kpi['dataset']) or []
        if len(rows)!=1:
            continue
        color=m.board.chart(w)[1].find('.//KPIGraphic/value//FineColor')
        rgb=_rgb(color.get('color')) if color is not None else None
        if rgb and re.search(r'未达标|不合格|不达标|低于目标|未通过|\bfailed\b',rows[0].get(cat,''),re.I):
            if rgb[1]>max(rgb[0],rgb[2])*1.25:
                m.flag('FV56',w,'负向状态使用绿色，核对状态含义与配色约定','WARN')
        for table in m.tables.values():
            ds=table.get('dataset')
            if not any(x['dataset']==ds for x in m.links):
                continue
            detail=m.snapshots.get(ds)
            f=kpi['field']
            if not detail or len(detail)<2 or ds==kpi['dataset'] or f not in detail[0]:
                continue
            vals=[numeric(v[f]) for v in detail]
            total=numeric(rows[0].get(f))
            if total is not None and None not in vals and sum(vals)!=total:
                m.flag('FV57',w,'同名明细合计与指标不一致，请用 aggregate 确认范围和口径。非加总指标用 ratio',
                       'WARN',field=f,dataset=ds)


# Bound traces and never return raw rendered text. Colors are resolved by the browser.
RUNS=r"""() => {
 const runs=[],clipped=[],missing=[],overflow=[];
 let truncated=false;
 function add(id,kind,rect,color,font){
   if(runs.length>=4096){truncated=true;return}
   if(rect.width>0&&rect.height>0&&rect.right>0&&rect.bottom>0&&rect.left<innerWidth&&rect.top<innerHeight)
     runs.push([id,kind,rect.x,rect.y,rect.width,rect.height,color,font]);
 }
 for(const w of document.querySelectorAll('.duchamp-preview-widget[data-id]')){
   const id=w.dataset.id,b=w.getBoundingClientRect();
   if(!b.width||!b.height)continue;
   for(const e of w.querySelectorAll('svg text')){
     const s=getComputedStyle(e), r=e.getBoundingClientRect();
     if(e.textContent.trim()&&s.visibility==='visible'&&+s.opacity>0&&s.fill!=='none')
       add(id,'svg',r,s.fill,parseFloat(s.fontSize)*b.width/w.offsetWidth);
   }
   for(const c of w.querySelectorAll('canvas.sheet-table-canvas')){
     const r=c.getBoundingClientRect(),sx=r.width/c.width,sy=r.height/c.height;
     for(const p of window.__frPaintedRows(c)){
       if(!p.v||!p.f||!sx||!sy)continue;
       let rect=new DOMRect(r.x+p.l*sx,r.y+p.t*sy,p.w*sx,p.h*sy);
       if(rect.bottom>b.bottom+3||rect.right>b.right+3||rect.x<b.x-3||rect.y<b.y-3)overflow.push(id);
       add(id,'canvas',rect,p.c,p.f*sy);
     }
   }
   for(const n of w.querySelectorAll('*')){
     if(n.closest('svg,.page-button')||n.tagName==='CANVAS')continue;
     const s=getComputedStyle(n);
     if(s.visibility!=='visible'||+s.opacity===0)continue;
     for(const child of n.childNodes){
       if(child.nodeType!==3||!child.textContent.trim())continue;
       const range=document.createRange();range.selectNodeContents(child);
       const r=range.getBoundingClientRect();
       if(!r.width||!r.height)continue;
       if(r.left<b.left-3||r.right>b.right+3||r.top<b.top-4||r.bottom>b.bottom+4)clipped.push(id);
       add(id,'html',r,s.color,parseFloat(s.fontSize)*b.width/w.offsetWidth);
     }
   }
 }
 // Fixed banners can occlude ink even with pointer-events:none. Exclude
 // application shells, transparent positioning containers and hidden layers.
 const overlays=[];
 for(const e of document.querySelectorAll('body *')){
   if(e.closest('.duchamp-preview-widget')||e.querySelector('.duchamp-preview-widget'))continue;
   const r=e.getBoundingClientRect();
   if(r.width<4||r.height<4||r.right<=0||r.bottom<=0||r.x>=innerWidth||r.y>=innerHeight)continue;
   const s=getComputedStyle(e);
   if(s.position!=='fixed'||s.visibility!=='visible'||+s.opacity<.2||Number(s.zIndex)<=0)continue;
   if(e.checkVisibility&&!e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))continue;
   if(s.backgroundColor==='rgba(0, 0, 0, 0)'&&s.backgroundImage==='none'&&!e.matches('canvas,img,svg')&&
      ![...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim())&&!e.querySelector('img,svg,canvas'))continue;
   overlays.push([r.x,r.y,r.width,r.height]);
   if(overlays.length>=64){truncated=true;break}
 }
 return {runs,clipped:[...new Set(clipped)],overflow:[...new Set(overflow)],overlays,truncated};
}"""


def pixels(image,runs,model):
    """Estimate effective foreground contrast using the modal background inside each measured glyph box."""
    tally=Counter()
    low=Counter()
    tiny=Counter()
    covered=Counter()
    unknown=0
    titles={w['id'] for w in model.g.widgets.values() if w['type']=='d-text-title'}
    def names(ids):
        return sorted({model.g.widgets[i]['name'] for i in ids if i in model.g.widgets})
    for wid,kind,x,y,w,h,color,font in runs['runs']:
        if wid not in model.g.widgets or kind=='html' and wid not in titles:
            continue
        for left,top,width,height in runs.get('overlays',[]):
            dx=min(x+w,left+width)-max(x,left)
            dy=min(y+h,top+height)-max(y,top)
            if dx>0 and dy>0 and dx*dy>=min(w,16)*h*.25:
                covered[wid]+=1
                break
        rgb=_rgb(color)
        if not rgb and isinstance(color,str) and color.startswith('rgb('):
            rgb=tuple(map(int,re.findall(r'\d+',color)[:3]))
        if not rgb or len(rgb)!=3 or w*h>500000 or not font:
            unknown+=1
            continue
        rect=(max(0,int(x)),max(0,int(y)),min(image.width,round(x+w)),min(image.height,round(y+h)))
        if rect[2]<=rect[0] or rect[3]<=rect[1]:
            unknown+=1
            continue
        # Include the inter-glyph margin. In a tight single-digit bounding box,
        # ink can outnumber the background pixels.
        rect=(max(0,rect[0]-5),max(0,rect[1]-3),min(image.width,rect[2]+5),min(image.height,rect[3]+3))
        patch=image.crop(rect).convert('RGB')
        patch.thumbnail((96,40))
        bg=max(patch.getcolors(4096),key=lambda pair:pair[0])[1]
        tally[kind]+=1
        if contrast(rgb,bg)<(3 if font>=18 else 4.5):
            low[wid]+=1
        if font<11.95:
            tiny[wid]+=1
    return dict(samples=dict(tally),obscured_text=names(covered),obscured_count=sum(covered.values()),
                low_contrast=names(low),low_contrast_count=sum(low.values()),
                tiny_text=names(tiny),clipped_titles=names(titles.intersection(runs['clipped'])),
                table_overflow=names(runs['overflow']),unmeasured=unknown,truncated=runs['truncated'])
