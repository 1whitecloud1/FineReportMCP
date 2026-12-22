"""Convert the article only, retaining public links, code, table cells and image sources."""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urljoin, urlsplit

from .docs_source import SITE, article_id, article_url, linked_ids, parse_page


@dataclass(frozen=True)
class Article:
    doc_id: int
    title: str
    category: str
    updated: str
    markdown: str
    links: list[int]


def _link(href):
    if not href:
        return ""
    try:
        url = urljoin(SITE, href.strip())
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
            return ""
        doc_id = article_id(parts)
        if doc_id:
            url = article_url(doc_id) + ("#" + parts.fragment if parts.fragment else "")
    except ValueError:
        return ""
    return re.sub(r'[\s()<>\\|"]', lambda m: f"%{ord(m[0]):02X}", url)


def _text(s):
    s = re.sub(r"\s+", " ", s or "")
    return s.replace("<", "&lt;").replace(">", "&gt;")


def _literal(node):
    return (node.text or "") + "".join(
        ("\n" if child.tag == "br" else _literal(child)) + (child.tail or "")
        for child in node
    )


def _table(node):
    rows, spans = [], {}
    for tr in node.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
        row = []
        def carry():
            while len(row) in spans:
                column = len(row)
                value, remaining = spans.pop(column)
                row.append(value)
                if remaining > 1:
                    spans[column] = value, remaining - 1

        for cell in tr.xpath("./th|./td"):
            carry()
            value = re.sub(r"\s*\n+\s*", "<br>", _children(cell).strip()).replace("|", r"\|")
            for attr in ("rowspan", "colspan"):
                if not re.fullmatch(r"[0-9]{1,4}", cell.get(attr, "")):
                    cell.set(attr, "1")
            height = min(1024, int(cell.get("rowspan")))
            width = min(100, max(1, int(cell.get("colspan"))))
            if height > 1:
                spans[len(row)] = value, height - 1
            row.extend([value] + [""] * (width - 1))
        carry()
        if row:
            rows.append(row)
    if not rows:
        return ""
    columns = max(map(len, rows))
    if columns * len(rows) > 200000:
        raise ValueError("oversized_table")
    rows.insert(1, ["---"] * columns)
    return "\n\n" + "\n".join("| " + " | ".join(r + [""] * (columns-len(r))) + " |"
                                for r in rows) + "\n\n"


def _children(node):
    chunks = [_text(node.text)]
    for child in node:
        part = _render(child)
        if part.startswith("**") and chunks[-1].endswith("**") and child.tag in ("b", "strong"):
            chunks[-1] = chunks[-1][:-2] + part[2:]
        else:
            chunks.append(part)
        if child.tail:
            chunks.append(_text(child.tail))
    return "".join(chunks)


def _render(node):
    tag = node.tag
    if tag == "br":
        return "  \n"
    if tag == "table":
        return _table(node)
    if tag == "img":
        src = _link(node.get("data-original") or node.get("src"))
        alt = _text(node.get("alt") or node.get("title") or "示意图").replace("]", r"\]")
        return f"![{alt}]({src})" if src and not src.endswith("/lod.png") else ""
    if tag == "iframe":
        src = _link(node.get("src"))
        return f"[视频]({src})" if src else ""
    if tag == "pre":
        value = _literal(node).replace("\xa0", " ").strip("\n")
        language = node.xpath("./code/@class")
        lang = language[0] if language and re.fullmatch(r"[\w+-]+", language[0]) else ""
        fence = "`" * max(3, 1 + max(map(len, re.findall("`+", value)), default=0))
        return f"\n\n{fence}{lang}\n{value}\n{fence}\n\n"
    if tag in ("ol", "ul"):
        lines = []
        for i, li in enumerate(node.xpath("./li"), 1):
            mark = "- " if tag == "ul" else f"{i}. "
            value = _children(li).strip().replace("\n", "\n" + " " * len(mark))
            lines.append(mark + value)
        return "\n\n" + "\n".join(lines) + "\n\n"
    value = _children(node)
    s = value.strip()
    if not s:
        return " " if value else ""
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return "\n\n" + "#" * max(2, int(tag[1])) + " " + s + "\n\n"
    if tag in ("p", "div", "section", "blockquote"):
        return "\n\n" + s + "\n\n"
    if tag == "a":
        href = _link(node.get("href"))
        return f"[{s}]({href})" if href else value
    if tag == "code" or (tag == "span" and node.get("class") in ("ed_lujing", "ed_sql", "doc_formula")):
        if "\n" not in s and "](" not in s:
            code = _literal(node).replace("\xa0", " ").strip()
            sep = "`" * (1 + max(map(len, re.findall("`+", code)), default=0))
            return sep + (" " + code + " " if "`" in code else code) + sep
    if tag in ("b", "strong") and "\n" not in s:
        if s.startswith("**") and s.endswith("**"):
            return s
        if s == "*":
            return r"\*"
        return f"**{s}**"
    return value


def convert(data: bytes, doc_id: int) -> Article:
    tree = parse_page(data, doc_id)
    title = " ".join(tree.xpath('string(//*[@id="doctitle"])').split())
    topics = tree.xpath('//a[starts-with(@href,"category-view-") and ../b[contains(.,"主题")]]')
    category = " ".join(topics[0].text_content().split()) if topics else "其他"
    dates = tree.xpath('//li[contains(text(),"最近更新")]')
    date = re.search(r"\d{4}-\d\d-\d\d", dates[0].text_content()) if dates else None
    updated = date[0] if date else ""
    body = tree.get_element_by_id("content-body")
    for node in body.xpath(".//script|.//style|.//noscript|.//form|.//object|.//comment()"):
        node.drop_tree()
    if not title or len(title) > 400 or len(category) > 80 or not body.text_content().strip():
        raise ValueError("invalid_article")
    content = re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", _children(body).strip())
    if not content or len(content) > 2_000_000:
        raise ValueError("invalid_content")
    header = (f"# {_text(title)}\n\n[帆软 FineReport 11 帮助文档]({article_url(doc_id)})"
              f" · {_text(category)}" + (f" · {updated}" if updated else ""))
    return Article(doc_id, title, category, updated, header + "\n\n" + content + "\n", linked_ids(tree))
