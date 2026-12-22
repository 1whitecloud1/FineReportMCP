"""Local, Unicode-aware FTS5 catalog and reproducible Markdown snapshot."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
import unicodedata

from .config import Settings, get_app_root
from .docs_markdown import Article
from .docs_source import SITE, article_url
from .publication import checkpoint

INDEX = "index.sqlite3"
MANIFEST = "manifest.json"
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles(
    doc_id INTEGER PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL,
    updated TEXT, checked TEXT, digest TEXT, links TEXT, markdown TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    title, body, tokenize='unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS failures(doc_id INTEGER PRIMARY KEY, checked TEXT, reason TEXT);
"""
# One token per Han character makes even one- and two-character phrases searchable.
_TOKEN = re.compile(r"[a-z0-9]+|[^\W_]", re.UNICODE)
_LINK = re.compile(r"!?\[([^\]\n]*)\]\(https?://[^)\n]*\)")


def root() -> Path:
    path = Settings.load().docs_dir or get_app_root() / "knowledge"
    return path.expanduser().resolve()


def tokens(s):
    return " ".join(_TOKEN.findall(unicodedata.normalize("NFKC", s).casefold()))


def _path(doc_id, category):
    article_url(doc_id)
    folder = re.sub(r'[^\w一-鿿-]', "_", category)[:64] or "其他"
    return f"official/{folder}/{doc_id}.md"


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
        except BaseException:
            tmp.close()
            name.unlink(missing_ok=True)
            raise
    try:
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def _file(folder, relative):
    path = folder / relative
    if path.resolve() != path:
        raise ValueError("linked_knowledge_file")
    return path


@contextmanager
def connect(folder, write=False):
    if write:
        folder.mkdir(parents=True, exist_ok=True)
    file = _file(folder, INDEX)
    with closing(sqlite3.connect(file.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                                 timeout=8, uri=True)) as db:
        db.row_factory = sqlite3.Row
        if write:
            db.executescript(SCHEMA)
        yield db


def _insert(db, article, digest, checked):
    a = article
    db.execute("INSERT OR REPLACE INTO articles VALUES (?,?,?,?,?,?,?,?)",
               (a.doc_id, a.title, a.category, a.updated, checked, digest,
                json.dumps(a.links), a.markdown))
    db.execute("DELETE FROM articles_fts WHERE rowid=?", (a.doc_id,))
    body = _LINK.sub(r"\1", a.markdown.partition("\n\n")[2].partition("\n\n")[2])
    db.execute("INSERT INTO articles_fts(rowid,title,body) VALUES(?,?,?)",
               (a.doc_id, tokens(a.title), tokens(body)))


def _info(row):
    return dict(doc_id=row["doc_id"], title=row["title"], category=row["category"],
                updated=row["updated"], url=article_url(row["doc_id"]),
                path=_path(row["doc_id"], row["category"]))


def _manifest(db, folder):
    docs = [dict(_info(r), checked=r["checked"], sha256=r["digest"], links=json.loads(r["links"]))
            for r in db.execute("SELECT doc_id,title,category,updated,checked,digest,links FROM articles ORDER BY doc_id")]
    failed = [dict(r) for r in db.execute("SELECT * FROM failures ORDER BY doc_id")]
    data = dict(source=SITE, version="11.x", count=len(docs), documents=docs, failures=failed)
    _atomic(_file(folder, MANIFEST), (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    lines = ["# FineReport 11 教程目录", "",
             f"已收录 {len(docs)} 篇。[帆软帮助中心]({SITE}) · [同步清单](manifest.json)"]
    topic = None
    for item in sorted(docs, key=lambda d: (d["category"], d["doc_id"])):
        if item["category"] != topic:
            topic = item["category"]
            lines.extend(["", f"## {topic}", ""])
        title = re.sub(r"([\\\[\]<>])", r"\\\1", item["title"])
        lines.append(f'- [{title}]({item["path"]}) · {item["doc_id"]} · {item["updated"]}'.rstrip(" ·"))
    _atomic(_file(folder, "目录.md"), ("\n".join(lines) + "\n").encode())


def save(folder, articles, errors):
    """Publish batches, serializing writers. Readers see only committed articles."""
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")
    changed = 0
    with connect(folder, True) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for a in articles:
            checkpoint()
            data = a.markdown.encode()
            digest = sha256(data).hexdigest()
            old = db.execute("SELECT digest,links FROM articles WHERE doc_id=?", (a.doc_id,)).fetchone()
            if not old or old["digest"] != digest or json.loads(old["links"]) != a.links:
                _insert(db, a, digest, checked)
                changed += 1
            else:
                db.execute("UPDATE articles SET checked=? WHERE doc_id=?", (checked, a.doc_id))
            db.execute("DELETE FROM failures WHERE doc_id=?", (a.doc_id,))
            path = _file(folder, _path(a.doc_id, a.category))
            if not path.is_file() or path.read_bytes() != data:
                _atomic(path, data)
        db.executemany("INSERT OR REPLACE INTO failures VALUES(?,?,?)",
                       [(key, checked, reason) for key, reason in errors.items()])
        checkpoint()
        _manifest(db, folder)
        total = db.execute("SELECT count(*) FROM articles").fetchone()[0]
    return changed, total


def rebuild(folder):
    """Reindex offline from verified Markdown, retaining the old index on bad input."""
    manifest = json.loads(_file(folder, MANIFEST).read_text(encoding="utf-8"))
    with connect(folder, True) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM articles")
        db.execute("DELETE FROM articles_fts")
        db.execute("DELETE FROM failures")
        for r in manifest["documents"]:
            path = _file(folder, _path(r["doc_id"], r["category"]))
            data = path.read_bytes()
            if sha256(data).hexdigest() != r["sha256"]:
                raise ValueError(f"Markdown 校验失败 {path}")
            article = Article(r["doc_id"], r["title"], r["category"], r["updated"],
                              data.decode(), r["links"])
            _insert(db, article, r["sha256"], r["checked"])
        db.executemany("INSERT INTO failures VALUES(:doc_id,:checked,:reason)", manifest["failures"])
        total = db.execute("SELECT count(*) FROM articles").fetchone()[0]
        if not total or total != manifest["count"]:
            raise ValueError("invalid_manifest")
        db.execute("INSERT INTO articles_fts(articles_fts) VALUES('integrity-check')")
    return total


def categories(db):
    rows = db.execute("SELECT category, count(*) AS count FROM articles GROUP BY category ORDER BY count DESC,category")
    items = [dict(row) for row in rows]
    stats = db.execute("SELECT count(*) AS indexed, max(checked) AS last_checked FROM articles").fetchone()
    failed = db.execute("SELECT count(*) FROM failures").fetchone()[0]
    return dict(ok=True, **stats, categories=items, failed=failed, source=SITE)


def read(db, doc_id, offset, length):
    article_url(doc_id)
    if offset < 0 or not 1 <= length <= 30000:
        raise ValueError("invalid_page")
    row = db.execute("SELECT * FROM articles WHERE doc_id=?", (doc_id,)).fetchone()
    if not row:
        return dict(ok=False, error="doc_not_found", doc_id=doc_id)
    md = row["markdown"]
    end = min(offset + length, len(md))
    return dict(ok=True, **_info(row), length=len(md), markdown=md[offset:end],
                offset=offset, next_offset=end if end < len(md) else None, sha256=row["digest"])


def _definition(query):
    # A handbook page can define dozens of functions. Prefer the definition of SUM
    # over a page about SUMIFS that only mentions SUM in the introduction.
    name = query.strip().removesuffix("()")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*", name):
        return None
    return re.compile(r"^(?:#{2,5}\s+(?:[\d.]+\s*)?|\|\s*\**语法\**\s*\|\s*[\x60*]*)"
                      r"(?:tablename\.)?" + re.escape(name) + r"(?![A-Za-z0-9_])", re.I | re.M)


def _excerpt(md, terms, functions, definition):
    start = md.find("\n\n", md.find("\n\n") + 2) + 2
    # Blank URLs without shifting character offsets in the original Markdown.
    def pad(m):
        return m[1].ljust(len(m[0]))

    body = _LINK.sub(pad, md[start:])
    patterns = [re.escape(term) for term in sorted(terms, key=lambda s: len(s.encode()), reverse=True)]
    if functions:
        patterns.insert(0, patterns[0] + r"\s*[(（]")
    hit = definition.search(body) if definition else None
    if not hit:
        for pattern in patterns:
            hit = re.search(pattern, body, re.I)
            if hit:
                break
    pos = hit.start() if hit else 0
    left = max(body.rfind("\n", 0, pos) + 1, pos - 65)
    snippet = re.sub(r"\s+", " ", body[left:]).strip()[:260]
    return {"offset": start + left, "snippet": snippet}


def search(db, query, category, limit, offset, functions=False):
    if len(query) > 160 or len(category) > 80 or not 1 <= limit <= 30 or offset < 0:
        raise ValueError("invalid_search")
    terms = list(filter(None, map(tokens, query.split())))
    if not terms or len(terms) > 12:
        raise ValueError("invalid_query")
    parts = ["articles_fts MATCH ?"]
    args = [' AND '.join(f'"{term}"' for term in terms)]
    if category:
        parts.append("a.category=?")
        args.append(category)
    if functions:
        parts.append("(a.title LIKE '%函数%' OR a.title LIKE '%公式%' OR "
                     "(a.category='报表专题' AND a.title GLOB '[A-Z][A-Z]*-*'))")
    source = (" FROM articles_fts JOIN articles AS a ON a.doc_id=articles_fts.rowid WHERE "
              + " AND ".join(parts))
    total = db.execute("SELECT count(*)" + source, args).fetchone()[0]
    definition = _definition(query) if functions else None
    order = ""
    if definition:
        db.create_function("has_definition", 1, lambda s: bool(definition.search(s)))
        order = "has_definition(a.markdown) DESC,"
    rows = db.execute("SELECT a.*" + source + " ORDER BY " + order +
                      " a.title=? COLLATE NOCASE DESC, instr(lower(a.title),lower(?))>0 DESC,"
                      " bm25(articles_fts,12,1), a.doc_id LIMIT ? OFFSET ?",
                      (*args, query.strip(), query.strip(), limit, offset))
    hits = [dict(_info(r), **_excerpt(r["markdown"], query.split(), functions, definition)) for r in rows]
    return dict(ok=True, total=total, results=hits,
                next_offset=offset+limit if total > offset+limit else None)
