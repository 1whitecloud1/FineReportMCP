"""Bounded native FineVis playback. No locations or browser code are supplied by callers."""
from __future__ import annotations

from hashlib import sha256
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from time import monotonic
import re

from . import fvs_io
from .fvs_business import Analysis, numeric, text, validate_expected
from .input_checks import InputIssue

# Observe only text actually painted into each live sheet canvas. Weak keys stop
# replaced canvases (including old result pages) from contributing to evidence.
_PAINT = r"""(() => {
 const trace=new WeakMap(), proto=CanvasRenderingContext2D.prototype;
 const fill=proto.fillText,clear=proto.clearRect,paint=proto.fillRect;
 function sheet(ctx){return ctx.canvas.classList.contains('sheet-table-canvas')}
 function reset(ctx,x,y,w,h){
   if(!sheet(ctx))return;
   const seen=trace.get(ctx.canvas); if(!seen)return;
   const m=ctx.getTransform(),l=m.a*x+m.e,t=m.d*y+m.f;
   for(const [k,v] of seen)if(v.x>=l&&v.y>=t&&v.x<l+m.a*w&&v.y<t+m.d*h)seen.delete(k);
 }
 proto.clearRect=function(...a){const r=clear.apply(this,a);reset(this,...a);return r};
 proto.fillRect=function(...a){const r=paint.apply(this,a);reset(this,...a);return r};
 proto.fillText=function(v,x,y,...args){
   const r=fill.call(this,v,x,y,...args);
   if(sheet(this)&&this.globalAlpha>0){
     const m=this.getTransform(),xx=m.a*x+m.c*y+m.e,yy=m.b*x+m.d*y+m.f;
     let seen=trace.get(this.canvas);if(!seen){seen=new Map();trace.set(this.canvas,seen)}
     if(xx>=0&&yy>=0&&xx<this.canvas.width&&yy<this.canvas.height&&seen.size<4096)
     {
       const metrics=this.measureText(v),f=Number((this.font.match(/([0-9.]+)px/)||[])[1]||0)*Math.abs(m.d);
       const l=xx-metrics.actualBoundingBoxLeft*m.a,t=yy-metrics.actualBoundingBoxAscent*m.d;
       const w=(metrics.actualBoundingBoxRight+metrics.actualBoundingBoxLeft)*Math.abs(m.a);
       const h=(metrics.actualBoundingBoxAscent+metrics.actualBoundingBoxDescent)*Math.abs(m.d);
       seen.set(Math.round(xx)+':'+Math.round(yy),{v:String(v).trim().slice(0,512),x:xx,y:yy,l,t,w,h,f,c:this.fillStyle});
     }
   }
   return r;
 };
 Object.defineProperty(window,'__frPaintedRows',{value:e=>Array.from((trace.get(e)||new Map()).values())});
})()"""

_STATE = r"""() => {
 const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);
   return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'&&+s.opacity>0&&
   r.right>0&&r.left<innerWidth&&r.bottom>0&&r.top<innerHeight};
 const out={};
 for(const w of document.querySelectorAll('.duchamp-preview-widget[data-id]')){
   if(!visible(w))continue;
   const id=w.dataset.id;
   const kpi=w.querySelector('.kpi-widget-container svg');
   const marks=kpi?[...kpi.querySelectorAll('text')].filter(e=>e.textContent.trim()):[];
   const ink=e=>{
     if(!visible(e))return false;
     for(let n=e;n&&n!==document.body;n=n.parentElement){
       const s=getComputedStyle(n);
       if(+s.opacity<0.98||s.visibility!=='visible'||s.display==='none'||+s.fillOpacity===0)return false;
     }
     return getComputedStyle(e).fill!=='none';
   };
   const pending=marks.some(e=>!ink(e));
   const texts=(w.innerText||'').trim().split(/\n/).map(s=>s.trim()).filter(Boolean);
   const canvases=[...w.querySelectorAll('canvas.sheet-table-canvas')].filter(visible);
   const rows=[];
   for(const c of canvases){
     let cy=-1;
     for(const p of window.__frPaintedRows(c).sort((a,b)=>Math.round(a.y)-Math.round(b.y)||a.x-b.x)){
       if(cy<0||Math.abs(p.y-cy)>2){rows.push([]);cy=p.y}
       if(p.v)rows[rows.length-1].push(p.v);
     }
   }
   const pager=w.querySelector('.page-button');
   const cur=pager?.querySelector('input')?.value, count=pager?.querySelector('.total-page:last-of-type')?.textContent;
   const svg=w.querySelector('svg:not(.icon)');
   out[id]={texts,rows,current:Number(cur)||null,total:Number(count)||null,
    kpi:!!kpi&&marks.length>0&&!pending,pending,
    positions:marks.map(e=>{const r=e.getBoundingClientRect();return [Math.round(r.x),Math.round(r.y)]}),
    graph:!!(svg&&svg.querySelector('path,rect,circle,polyline')),
    loading:[...w.querySelectorAll('.duchamp-loading-alert')].some(visible),
    noData:/图表无有效数据|暂无数据|无可用数据|没有数据/.test(w.innerText)};
 }
 return out
}"""

# Use actual SVG axis labels and hit testing. Never fall back to a guessed pixel.
_HIT = r"""([id,key,kind])=>{
 const w=[...document.querySelectorAll('.duchamp-preview-widget')].find(n=>n.dataset.id===id);
 if(!w)return null;
 const mid=e=>{let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2,r.width,r.height]};
 if(kind==='next'){
   const controls=w.querySelectorAll('.page-button .fvs-icon');
   if(controls.length!==4||!controls[2].classList.contains('clickable'))return null;
   const [x,y]=mid(controls[2]);
   return controls[2].contains(document.elementFromPoint(x,y))?[x,y]:null;
 }
 const labels=[...w.querySelectorAll('svg text')].filter(e=>e.textContent.trim()===key);
 if(labels.length!==1)return null;
 const [u,v]=mid(labels[0]),horizontal=kind==='d-chart-BAR';
 const hits=[];
 for(const e of w.querySelectorAll('svg rect,svg circle')){
   const [x,y,a,b]=mid(e),s=getComputedStyle(e);
   if(a<1||b<1||s.fill==='none'||+s.fillOpacity===0||s.visibility==='hidden')continue;
   if(horizontal?(Math.abs(y-v)>Math.max(4,b*.46)||x<=u):(Math.abs(x-u)>Math.max(4,a*.46)||y>=v))continue;
   if(e.tagName==='rect'&&(!['d-chart-BAR','d-chart-COLUMN'].includes(kind)||!e.style.pointerEvents))continue;
   if(document.elementFromPoint(x,y)===e)hits.push([x,y]);
 }
 return hits.length===1?hits[0]:null
}"""


def _equal(actual,expected):
    if actual==expected:
        return True
    if not isinstance(expected,str) or re.match(r'^[+-]?0[0-9]',expected) or re.match(r'^[+-]?0[0-9]',actual):
        return False
    a=actual.replace(',','') if re.fullmatch(r'[+-]?\d{1,3}(,\d{3})+(\.\d+)?',actual) else actual
    return numeric(a) is not None and numeric(a)==numeric(expected)


def rows_match(actual,expected):
    # Blanks do not generate fillText calls. Do not accept a wholly invisible row.
    visible=[[v for v in row if v!=''] for row in expected]
    return (len(actual)==len(visible) and all(b and len(a)==len(b) and
            all(_equal(x,y) for x,y in zip(a,b)) for a,b in zip(actual,visible)))


def _kpi(item,state):
    numbers=[s for s in state.get('texts',[]) if numeric(s.replace(',','')) is not None]
    if not state.get('kpi') or not numbers or state.get('noData'):
        return 'empty'
    values=item['values']
    if not values or any(numeric(v) is None for v in values):
        return 'unknown'
    value=numeric(values[0])
    if len(values)>1:
        numbers_in=[numeric(v) for v in values]
        fn=item.get('aggregation')
        if fn not in ('SumFunction','MinFunction','MaxFunction','AverageFunction'):
            return 'unknown'
        value={'SumFunction':sum,'MinFunction':min,'MaxFunction':max,
               'AverageFunction':lambda seq:sum(seq)/len(seq)}[fn](numbers_in)
    fmt=item['pattern']
    if fmt not in ('#,##0.########','#,##0.00','#,##0'):
        return 'unknown'
    places={'#,##0.########':8,'#,##0.00':2,'#,##0':0}[fmt]
    try:
        wanted=value.quantize(Decimal(1).scaleb(-places),rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return 'unknown'
    return 'matched' if numeric(numbers[-1].replace(',',''))==wanted else 'mismatch'


def _safe(model):
    # Reading native chart/table clicks is deliberately narrower than previewing HTML.
    if model.triggers or len(model.board.pages)!=1:
        return False
    for event in model.events:
        if not event['enabled']:
            continue
        if event['trigger']!='CLICK' or any(a.get('read_only') or a['type']!='widgetLink'
                                          for a in event['actions'] if a['enabled']):
            return False
    return True


class Playback:
    def __init__(self,model,click,limit,timeout):
        self.model=model
        self.click=click
        self.limit=limit
        self.timeout=timeout
        self.steps=[]
        self.errors=[]
        self.unknown=[]
        self.shots=[]
        self.deadline=0
        self.params={}
        self.quality={}

    def setup(self,page):
        page.add_init_script(_PAINT)

    def ready(self,page):
        self.deadline=monotonic()+self.timeout
        required={w['id'] for w in self.model.board.pages[0]['widgets']
                  if not w.get('hide') and not w.get('parent') and w['type'].startswith(('d-chart-','d-workbook'))}
        expected_kpis={i['widget']['id'] for i in self.model.kpis if not i['widget'].get('hide')
                       and i['values'] and all(numeric(v) is not None for v in i['values'])}
        stop=min(self.deadline,monotonic()+24)
        previous=None
        while True:
            state=page.evaluate(_STATE)
            ready=all(k in state and not state[k]['loading'] and not state[k]['pending'] and
                      (k not in expected_kpis or state[k]['kpi']) and
                      (state[k]['texts'] or state[k]['rows'] or state[k]['graph'] or state[k]['noData'])
                      for k in required)
            if ready and state==previous:
                break
            if monotonic()>=stop:
                self.unknown.append('render_timeout')
                break
            previous=state
            page.wait_for_timeout(380)
        self.first=state
        from .fvs_quality import RUNS
        self.runs=page.evaluate(RUNS)
        ids={r[0] for r in self.runs['runs']}
        for wid in required:
            if wid in self.model.tables and state.get(wid,{}).get('rows') and wid not in ids:
                self.unknown.append('table_text_unobserved')
        for w in self.model.board.pages[0]['widgets']:
            if w['type']=='d-text-title' and not w.get('hide') and not w.get('parent') and w['id'] not in ids:
                self.unknown.append('title_not_observed')

    def _check(self,page,link,key,index,action,save):
        w=link['dst']
        wid=w['id']
        size=link['step']
        rows=link['groups'][key]
        pages=max(1,(len(rows)+size-1)//size)
        wanted=rows[(index-1)*size:index*size]
        if not wanted:
            self.errors.append('no_expected_detail')
        if action!='initial':
            point=page.evaluate(_HIT,[wid,'','next'] if action=='next' else
                                [link['src']['id'],key,link['src']['type']])
            if not point:
                self.unknown.append('target_not_located')
                self.steps.append(dict(action=action,target=w['name'],source=link['src']['name'],page=index,
                                       category_index=link['keys'].index(key)+1,passed=False,rows_match=False,
                                       reason='点击目标被遮挡或无法唯一定位',**save(page.screenshot(type='png'))))
                return False
            page.mouse.click(*point)
            page.mouse.move(1,1)
            page.wait_for_timeout(420)
        stop=min(self.deadline,monotonic()+5)
        prev=None
        while True:
            state=page.evaluate(_STATE)
            target=state.get(wid,{})
            actual=target.get('rows',[])[1:]
            paging=target.get('current')==index and target.get('total')==pages
            match=bool(wanted) and rows_match(actual,wanted)
            stable=not target.get('loading',True) and target==prev
            if (stable and (match and paging or not wanted and not actual)) or monotonic()>=stop:
                break
            prev=target
            page.wait_for_timeout(210)
        unaffected=all(state.get(k)==v for k,v in self.first.items() if k!=wid and
                       (k in self.model.charts or k in self.model.tables) and k!=link['src']['id'])
        ok=stable and match and paging and unaffected
        if not stable:
            self.unknown.append('unstable_render')
        elif not ok:
            self.errors.append('page_mismatch')
        step=dict(action=action,source=link['src']['name'],target=w['name'],
                  category_index=link['keys'].index(key)+1,page=index,expected_pages=pages,
                  actual_page=target.get('current'),actual_pages=target.get('total'),expected_rows=len(wanted),
                  actual_rows=len(actual),rows_match=match,paging_match=paging,other_charts_stable=unaffected,
                  passed=ok)
        if action!='initial':
            from io import BytesIO
            from PIL import Image
            from .fvs_quality import RUNS, pixels
            runs=page.evaluate(RUNS)
            payload=page.screenshot(type='png')
            step.update(save(payload))
            # Recheck the changed table after each click, including short final pages.
            runs['runs']=[r for r in runs['runs'] if r[0]==wid and r[1]=='canvas']
            runs['overflow']=[i for i in runs['overflow'] if i==wid]
            quality=pixels(Image.open(BytesIO(payload)),runs,self.model)
            step['quality']=quality
            for issue in ('obscured_text','low_contrast','tiny_text','table_overflow'):
                if quality[issue]:
                    self.errors.append(issue)
                    step['passed']=False
            if quality['truncated'] or quality['unmeasured'] or (actual and not quality['samples']):
                self.unknown.append('page_text_coverage_incomplete')
                step['passed']=False
        self.steps.append(step)
        return stable and paging

    def play(self,page,save):
        for item in self.model.kpis:
            w=item['widget']
            if w.get('hide'):
                continue
            result=_kpi(item,self.first.get(w['id'],{}))
            self.shots.append(dict(widget=w['name'],result=result))
            if result=='unknown':
                self.unknown.append('kpi_value_unverified')
            elif result!='matched':
                self.errors.append('kpi_'+result)
        for k in self.model.charts:
            if self.model.g.widgets[k].get('hide'):
                continue
            state=self.first.get(k,{})
            if not state or state.get('noData') or not (state.get('graph') or state.get('kpi')):
                self.errors.append('chart_empty')
        destinations={link['dst']['id'] for link in self.model.links}
        for wid,table in self.model.tables.items():
            if self.model.g.widgets[wid].get('hide'):
                continue
            observed=self.first.get(wid,{}).get('rows',[])
            if not observed:
                self.errors.append('table_empty')
            if wid in destinations and self.click:
                continue
            cols=[c['field'] for c in table.get('columns',[]) if c.get('visible') and c.get('field')]
            rows=self.model.snapshots.get(table.get('dataset'))
            if wid in destinations:
                link=next(x for x in self.model.links if x['dst']['id']==wid)
                key=text(self.params.get(link['param'],link['default']))
                expected=link['groups'].get(key)
            elif rows and cols and all(c in rows[0] for c in cols):
                expected=[[row[c] for c in cols] for row in rows]
            else:
                expected=None
            if not expected:
                self.unknown.append('table_values_unverified')
            else:
                visible=expected[:table.get('page_rows')] if table.get('pagination') else expected
                if not (rows_match(observed,visible) or rows_match(observed[1:],visible)):
                    self.errors.append('table_values_mismatch')
                if wid not in destinations and len(visible)<len(expected):
                    self.unknown.append('unlinked_pages_not_tested')
        if not self.click:
            return
        if not self.model.links:
            self.unknown.append('no_supported_link')
            return
        if not _safe(self.model):
            self.unknown.append('unsupported_actions_or_pages')
            return
        for link in self.model.links:
            keys=link['keys']
            default=text(self.params.get(link['param'],link['default']))
            if not link['pagination'] or not link['step'] or not link['columns'] or not keys:
                self.unknown.append('requires_fixed_page_rows')
                continue
            if link['field'] not in link['columns']:
                seen=set()
                for rows in link['groups'].values():
                    signature=tuple(map(tuple,rows))
                    if signature in seen:
                        self.unknown.append('indistinguishable_categories')
                    seen.add(signature)
            if default not in keys:
                self.unknown.append('unknown_initial_category')
            order=[k for k in keys if k!=default]+([default] if default in keys else [])
            actions=([('initial',default)] if default in keys else [])+[('click',k) for k in order]
            for action,key in actions:
                count=max(1,(len(link['groups'][key])+link['step']-1)//link['step'])
                for index in range(1,count+1):
                    if len(self.steps)>=self.limit or monotonic()>=self.deadline:
                        self.unknown.append('budget_exhausted')
                        return
                    if not self._check(page,link,key,index,action if index==1 else 'next',save):
                        if index<count:
                            self.unknown.append('pages_not_reached')
                        break


def run(viewlet,model,digest,*,click,params=None,visible=None,width=1920,height=1080,limit=60,timeout=65):
    from .transfer_review import _visual
    gate=fvs_io.audit(model.board)
    if not gate['passed'] or gate['js_review'] or not _safe(model):
        return dict(verified=False,preview='not_verified',reason='仅允许通过安全与结构检查的单页原生联动，无脚本、外跳或混合动作')
    actor=Playback(model,click,limit,timeout)
    actor.params=params or {}
    screen=_visual(viewlet,params,width,height,visible or [],digest,actor=actor)
    captured=screen.get('preview')=='captured'
    business=model.report()
    if captured and actor.steps and actor.steps[0]['action']=='initial':
        actor.steps[0].update(screenshot_path=screen['screenshot_path'],screenshot_sha256=screen['screenshot_sha256'])
    if not actor.steps and click and not actor.unknown:
        actor.unknown.append('no_click_evidence')
    if any(model.origins.get(b.get('dataset'))=='reviewer' and b.get('kind')!='kpi'
           for b in model.charts.values()):
        actor.unknown.append('external_chart_values_not_observed')
    if captured and not model.charts and not model.tables:
        actor.unknown.append('no_supported_data_widget')
    complete=captured and not actor.unknown and business['complete']
    verified=complete and screen['verified'] and not actor.errors and not business['blocked']
    return dict(**{k:v for k,v in screen.items() if k!='verified'},verified=verified,
                complete=complete,visual_passed=captured and screen['verified'] and not actor.errors,
                quality=actor.quality,kpis=actor.shots,steps=actor.steps,failures=sorted(set(actor.errors)),
                unverified=sorted(set(actor.unknown)),business=business,
                interaction='not_tested' if not click else 'passed' if verified else 'failed' if
                captured and (actor.errors or business['blocked']) else 'not_verified')


def fr_test_fvs_interactions(viewlet:str,run_browser:bool=False,params:dict | None=None,
                             max_steps:int=60,timeout_seconds:int=65,datasets:dict | None=None) -> dict:
    """先静态检查。run_browser=true 在本机预览中点击单页分类图、遍历固定行分页、回切并检查其余图表。
    每页核对可见行顺序和值，保留当前模板摘要和截图。仅支持原生无脚本联动。外部数据可传 datasets 独立预期。
    max_steps 限 1–100，timeout_seconds 限 5–75。超限、离线或无法定位均不签发通过。"""
    if not 1<=max_steps<=100 or not 5<=timeout_seconds<=75:
        raise InputIssue('max_steps 限 1–100，timeout_seconds 限 5–75')
    _,path,board,meta=fvs_io.read(viewlet)
    if datasets is not None:
        try:
            validate_expected(datasets)
        except ValueError as exc:
            raise InputIssue(str(exc)) from None
    model=Analysis(board,datasets)
    result=dict(preview='not_verified',verified=False,interaction='not_tested',business=model.report())
    if run_browser:
        result=run(meta['source_viewlet'],model,meta['source_sha256'],click=True,params=params,
                   limit=max_steps,timeout=timeout_seconds)
    if sha256(path.read_bytes()).hexdigest()!=meta['source_sha256']:
        raise InputIssue('P002 测试期间源文件已改变')
    from .fvs_evidence import attach
    out=dict(**meta,**result,passed=result['verified'])
    return attach(out) if run_browser else out
