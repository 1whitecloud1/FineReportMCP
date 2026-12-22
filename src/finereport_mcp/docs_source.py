"""Public FineReport 11 help pages. Never follow arbitrary links or send FR credentials."""
from __future__ import annotations

import re
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from lxml import html

SITE = "https://help.fanruan.com/finereport/"
MAX_BYTES = 6 * 1024 * 1024
# Public articles covering the project guides and key learning paths.
SEEDS = (1285, 1232, 4593, 235, 1244, 175, 176, 1672, 4734, 4214, 4344,
         162, 260, 4103, 3577, 551, 132, 337, 1142, 4775, 2510, 1388, 665,
         663, 5276, 256, 205, 5296, 615, 4327, 4904, 4219, 4578, 1336,
         3930, 802, 810, 813, 816, 817, 819, 824, 827, 846, 850, 876, 4582)


def article_url(doc_id: int) -> str:
    if type(doc_id) is not int or not 1 <= doc_id <= 9999999:
        raise ValueError("invalid_doc_id")
    return f"{SITE}doc-view-{doc_id}.html"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Source:
    def __init__(self):
        self.http = build_opener(_NoRedirect)
        self.next_request = 0.0

    def fetch(self, doc_id=None):
        url = SITE if doc_id is None else article_url(doc_id)
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 0.35
        req = Request(url, headers={"User-Agent": "FineReport-MCP/1.0 (local help index)"})
        with self.http.open(req, timeout=12) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise ValueError("not_html")
            data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("too_large")
        return data


def parse_page(data, doc_id=None):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("invalid_size")
    tree = html.fromstring(data, parser=html.HTMLParser(encoding="utf-8", no_network=True))
    if doc_id is not None:
        ids = tree.xpath('//*[@id="doc_favorite"]/@did')
        if (ids and ids != [str(doc_id)]) or not tree.xpath('//*[@id="content-body"]'):
            if "暂不支持查看" in tree.text_content():
                raise ValueError("article_unavailable")
            if "文档不存在" in tree.text_content():
                raise ValueError("article_missing")
            raise ValueError("not_article")
    return tree


def article_id(url):
    """Recognize older wiki links and common extension typos. Only return an ID."""
    if url.hostname != "help.fanruan.com" or url.scheme not in ("http", "https"):
        return None
    path = url.path
    if path == "/finereport/index.php":
        path = "/finereport/" + url.query.split("&")[0]
    match = re.fullmatch(r"/finereport/doc-view-([1-9][0-9]{0,6})(?:\.html{0,2}){0,2}/?",
                         path.rstrip("+\u200b "))
    return int(match[1]) if match else None


def linked_ids(tree):
    result = {}
    for href in tree.xpath('//a[contains(@href, "doc-view-")]/@href'):
        try:
            doc_id = article_id(urlsplit(urljoin(SITE, href.strip())))
        except ValueError:
            continue
        if doc_id:
            result[doc_id] = None
    return list(result)
