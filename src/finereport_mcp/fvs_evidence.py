"""Small local evidence index. Only trusted capture paths, never template-supplied links."""
from html import escape
from hashlib import sha256
from pathlib import Path
import tempfile


def attach(result):
    parts = ['<!doctype html><html lang="zh"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             '<title>大屏验收记录</title><style>body{font:16px/1.65 "Microsoft YaHei",sans-serif;color:#153341;max-width:1050px;margin:3rem auto;padding:0 1rem}h1{font-size:28px}h2{border-top:1px solid #abc;padding-top:1rem}small{overflow-wrap:anywhere}img{width:100%}a{color:#09695d}li{margin:.35em}</style>',
             '<h1>大屏验收记录</h1>']
    def p(msg):
        parts.append('<p>'+escape(str(msg))+'</p>')
    def state(row):
        return '通过' if row.get('passed',row.get('verified')) else '未通过' if row.get('failures') or row.get('findings') or row.get('complete') or row.get('business',{}).get('blocked') else '证据不足'
    def shot(row, label, show=False):
        path=row.get('screenshot_path')
        if not path:
            return
        file=Path(path)
        digest=row.get('screenshot_sha256')
        if file.suffix.lower()!='.png' or not file.is_file() or sha256(file.read_bytes()).hexdigest()!=digest:
            p('截图缺失或已变化')
            return
        url=escape(file.resolve().as_uri(),quote=True)
        parts.append(f'<p><a href="{url}">{escape(label)}</a> <small>{escape(digest)}</small></p>')
        if show:
            parts.append(f'<img alt="实际首屏" src="{url}">')
    p(state(result)+'　'+('独立方案' if result.get('independent') else '本次预览诊断'))
    for k,label in [('source_sha256','模板'),('profile_sha256','独立方案')]:
        if result.get(k):
            p(label+'　'+result[k])
    if result.get('findings'):
        p('未通过项目　'+'、'.join(result['findings']))
    for i,a in enumerate(result.get('assessments',[result.get('business',{})]),1):
        parts.append(f'<h2>用例 {i}</h2>')
        for issue in a.get('findings',[]):
            p('　'.join(str(issue.get(k,'')) for k in ('level','code','widget','message')))
        for rule in a.get('checks',[]):
            p(f"规则 {rule['index']+1}　{rule['kind']}　{rule['status']}")
        if a.get('missing_columns'):
            p('独立数据缺少绑定列，不能核发总分。')
        if 'cases' in result and len(result['cases'])<i:
            p('未运行预览，不能核发总分。')
            continue
        row=result.get('cases',[result])[i-1]
        p('预览　'+state(row))
        if row.get('reason'):
            p(row['reason'])
        for name in ['failures','unverified','risks']:
            if row.get(name):
                p('、'.join(row[name]))
        quality=row.get('quality',{})
        for key,label in [('obscured_text','固定浮层遮挡文字，请留出显示空间'),('low_contrast','对比度不足'),('tiny_text','字号过小'),('table_overflow','明细越界'),('clipped_titles','标题裁切')]:
            if quality.get(key):
                p(label+'　'+'、'.join(quality[key]))
        shot(row,'首屏',True)
        for n,step in enumerate(row.get('steps',[]),1):
            shot(step,f"{n}　{step['action']}　分类 {step['category_index']}　第 {step['page']} 页　"+('通过' if step['passed'] else '未通过'))
    p('本记录索引本机截图。模板、方案或截图改变后须重新验收。')
    try:
        path=Path(tempfile.mkdtemp(prefix='fr-evidence-'))/'index.html'
        path.write_text(''.join(parts)+'</html>',encoding='utf8')
        result['evidence_report']=str(path)
    except OSError:
        result['evidence_report']=None
    return result
