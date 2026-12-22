"""Offline fixtures for conversion, incremental sync, FTS and the registered MCP tools."""
import asyncio
from hashlib import sha256
import json
from urllib.error import HTTPError

from fastmcp import Client
import pytest

from finereport_mcp import docs_index as index, docs_tools as tools, server
from finereport_mcp.docs_markdown import convert
from finereport_mcp.docs_source import Source
from finereport_mcp.docs_sync import sync


def page(i, title="条件求和", content="参数联动", category="报表专题"):
    return f"""<html><body><h1 id="doctitle">{title}</h1>
    <li>最近更新：<span>作者 于 2026-05-01</span></li>
    <a id="doc_favorite" did="{i}"></a><p>不应收录的导航文本</p>
    <div id="content-body"><h2>使用方法</h2>{content}</div>
    <div><b>主题：</b><a href="category-view-3">{category}</a></div>
    </body></html>""".encode()


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    base = tmp_path / "测试 文档#1"
    monkeypatch.setenv("FR_DOCS_DIR", str(base))
    return base


class Fake:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def fetch(self, i=None):
        self.calls.append(i)
        result = self.pages[i]
        if isinstance(result, Exception):
            raise result
        return result


def test_markdown():
    html = page(1, content="""
        <script>evil()</script><!--unused--><style>CSS</style>
        <p>检查 <a href="doc-view-2.html?source=5">条件</a></p>
        <a href="javascript:alert(1)">文本</a>
        <p><span class="ed_lujing">=if(A1&gt;0,1,0)</span></p>
        <pre><code class="js">let a = 1;<br>  if(a &lt; 2) done();</code></pre>
        <table><tr><th>参数</th><th>说明</th></tr>
        <tr><td rowspan="2">甲</td><td>一|二</td></tr><tr><td>三</td></tr></table>
        <img src="/core/style/lod.png" data-original="/uploads/p.png">
        <img data-original="uploads/demo.jpg">
        <a href="index.php?doc-view-3.html">下一篇</a>
        <a href="doc-view-4.htmll?source=4#example"><strong>旧</strong><b>地址</b></a>
        <a href="https://other.invalid/finereport/doc-view-99.html">外站</a>
        <a href="/finereport-tw/doc-view-5.html">其他版本</a>
    """)
    article = convert(html, 1)
    assert article.category == "报表专题" and article.updated == "2026-05-01"
    assert article.links == [2, 3, 4]
    assert "[**旧地址**](https://help.fanruan.com/finereport/doc-view-4.html#example)" in article.markdown
    md = article.markdown
    assert all(s not in md for s in ["导航文本", "evil()", "javascript:", "CSS", "lod.png"])
    assert "## 使用方法" in md and "`=if(A1>0,1,0)`" in md
    assert "```js\nlet a = 1;\n  if(a < 2) done();\n```" in md
    assert r"| 甲 | 一\|二 |" in md and "| 甲 | 三 |" in md
    assert "https://help.fanruan.com/uploads/p.png" in md
    assert "https://help.fanruan.com/finereport/uploads/demo.jpg" in md
    with pytest.raises(ValueError):
        convert(html, 3)


def test_function_definition_before_example(folder):
    handbook = convert(page(8, "数学函数概述", "<h2>2. SUM</h2><p>SUM(A1)</p>"), 8)
    related = convert(page(7, "SUMIFS-条件求和", "SUM(A2)"), 7)
    index.save(folder, [related, handbook], {})
    match = tools.fr_search_functions("sum")["results"][0]
    assert match["doc_id"] == 8 and match["snippet"].startswith("## 2. SUM")
    assert "SUM(A1)" in tools.fr_read_doc(8, match["offset"])["markdown"]


@pytest.mark.parametrize("message,reason", [
    ("该文档暂不支持查看", "article_unavailable"), ("文档不存在", "article_missing")
])
def test_unavailable_doc(folder, message, reason):
    src = Fake({1: f"<html><body>{message}</body></html>".encode()})
    stats = sync(folder, 1, [1], source=src)
    assert stats["indexed"] == 0 and stats["errors"][0]["reason"] == reason
    assert not list(folder.glob("official/**/*.md"))


def test_incremental_and_missing_article(folder):
    src = Fake({1: page(1), 2: b"<html>login</html>"})
    stats = sync(folder, 2, [1, 2], source=src)
    assert stats["changed"] == 1 and stats["errors"] == [{"doc_id": 2, "reason": "not_article"}]
    stats = sync(folder, 2, [1, 1], source=src)
    assert stats["skipped"] == 1 and src.calls == [1, 2]
    src.pages[2] = page(2, "报表", category="填报应用")
    stats = sync(folder, 2, [1, 2], True, source=src)
    assert stats["unchanged"] == 1 and stats["changed"] == 1
    src.pages[1] = page(1, content="报表排序")
    assert sync(folder, 1, [1], True, source=src)["changed"] == 1
    assert tools.fr_search_docs("排序")["total"] == 1
    assert tools.fr_search_docs("联动")["total"] == 1
    src.pages[1] = HTTPError("", 429, "busy", {}, None)
    stats = sync(folder, 2, [1, 2], True, source=src)
    assert stats["stopped"] == "http_429" and stats["remaining"] == 1
    assert tools.fr_search_docs("排序")["total"] == 1
    assert tools.fr_list_doc_categories()["failed"] == 1
    assert not tools.fr_read_doc(100)["ok"]


def test_discovery_and_resume(folder, monkeypatch):
    monkeypatch.setattr("finereport_mcp.docs_sync.SEEDS", (1,))
    src = Fake({None: b'<a href="doc-view-1.html">first</a>',
                1: page(1, content='<a href="doc-view-2.html">more</a>'),
                2: page(2, content='<a href="doc-view-1.html">back</a>')})
    assert sync(folder, 1, source=src)["remaining"] == 1
    assert sync(folder, 1, source=src)["indexed"] == 2
    assert sync(folder, 10, source=src)["attempted"] == 0
    assert src.calls == [None, 1, None, 2, None]


def test_search_and_rebuild(folder):
    assert tools.fr_list_doc_categories()["error"] == "docs_not_initialized"
    assert not folder.exists()
    a = convert(page(5, "SUMIFS-条件求和", "SUMIFS(A1,A1>1) 参数联动"), 5)
    b = convert(page(6, "联动", "SUMIFS 工具", "参数应用"), 6)
    index.save(folder, [a, b], {})
    index_file = folder / index.INDEX
    index_file.unlink()
    assert index.rebuild(folder) == 2
    assert tools.fr_search_docs("联")["total"] == 2
    assert tools.fr_search_docs("参数 联动")["total"] == 1
    assert tools.fr_search_docs("联动", "参数应用")["total"] == 1
    first = tools.fr_search_docs("联动", limit=1)
    assert first["results"][0]["doc_id"] == 6 and first["next_offset"] == 1
    assert tools.fr_search_docs("联动", limit=1, offset=1)["results"][0]["doc_id"] == 5
    assert tools.fr_search_docs('联动" OR "陌生')["total"] == 0
    assert tools.fr_search_docs("导航文本")["total"] == 0
    fn = tools.fr_search_functions("sumifs")
    assert fn["total"] == 1 and "SUMIFS(" in fn["results"][0]["snippet"]
    md = tools.fr_read_doc(5, length=20)
    assert md["markdown"] + tools.fr_read_doc(5, md["next_offset"])["markdown"] == a.markdown
    assert md["sha256"] == sha256(a.markdown.encode()).hexdigest()
    assert (folder / md["path"]).read_text(encoding="utf8") == a.markdown
    assert json.loads((folder / index.MANIFEST).read_text(encoding="utf8"))["count"] == 2
    (folder / md["path"]).write_text("damaged")
    with pytest.raises(ValueError, match="校验失败"):
        index.rebuild(folder)
    assert tools.fr_search_docs("联动")["total"] == 2


def test_registered_tools(folder, monkeypatch):
    src = Fake({10: page(10, "常用日期函数", "DATEDELTA(A1, 1)")})
    monkeypatch.setattr(Source, "fetch", lambda self, doc_id=None: src.fetch(doc_id))

    async def run():
        async with Client(server.mcp) as client:
            for name, args in [
                ("fr_update_docs", {"doc_ids": [10]}), ("fr_list_doc_categories", {}),
                ("fr_search_docs", {"query": "日期"}), ("fr_read_doc", {"doc_id": 10}),
                ("fr_search_functions", {"query": "datedelta"}),
            ]:
                result = await client.call_tool(name, args)
                assert result.structured_content["ok"]
                assert result.structured_content["schema_version"] == "1.0.0"
            for name, args in [
                ("fr_update_docs", {"doc_ids": [0]}), ("fr_update_docs", {"limit": 21}),
                ("fr_search_docs", {"query": '""'}), ("fr_read_doc", {"doc_id": "../.env"}),
                ("fr_read_doc", {"doc_id": 10, "length": 30001})
            ]:
                result = await client.call_tool(name, args, raise_on_error=False)
                assert result.is_error
    asyncio.run(run())
    assert src.calls == [10]
