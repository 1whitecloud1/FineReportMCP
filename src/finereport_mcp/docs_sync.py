"""Batch import, refresh or rebuild the local FineReport documentation catalog."""
from __future__ import annotations

import argparse
from collections import deque
from http.client import HTTPException
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError

from lxml.etree import ParserError

from . import docs_index as index
from .docs_markdown import convert
from .docs_source import SEEDS, Source, article_url, linked_ids, parse_page
from .publication import checkpoint


def _known(folder):
    found, links, failures = [], [], []
    if (folder / index.INDEX).exists():
        with index.connect(folder) as db:
            for row in db.execute("SELECT doc_id,links FROM articles ORDER BY checked,doc_id"):
                found.append(row["doc_id"])
                links.extend(json.loads(row["links"]))
            failures = [r[0] for r in db.execute("SELECT doc_id FROM failures ORDER BY checked,doc_id")]
    return found, links, failures


def _error(exc):
    if isinstance(exc, HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, ValueError) and re.fullmatch("[a-z_]{1,40}", str(exc)):
        return str(exc)
    return type(exc).__name__


_FETCH_ERRORS = (HTTPException, OSError, ValueError, ParserError, RecursionError)


def sync(folder, limit, doc_ids=None, refresh=False, *, source=None, seconds=None,
         html_dir=None, progress=None):
    """Explore only article IDs, with bounded requests and durable batch checkpoints."""
    source = source or Source()
    deadline = time.monotonic() + seconds if seconds else None
    known, links, failures = _known(folder)
    existing = set(known)
    explore = doc_ids is None and html_dir is None
    if html_dir is not None:
        candidates = sorted(int(m[1]) for path in html_dir.glob("doc-view-*.html")
                            if (m := re.fullmatch(r"doc-view-([1-9][0-9]{0,6})\.html", path.name)))
        if not candidates:
            raise ValueError("未找到 doc-view-数字.html")
    elif explore:
        try:
            home = linked_ids(parse_page(source.fetch()))
            if not home:
                raise ValueError("no_home_links")
        except _FETCH_ERRORS as exc:
            return dict(ok=False, error=_error(exc), indexed=len(existing), attempted=0)
        seen = existing.union(failures)
        candidates = [i for i in (*SEEDS, *home, *links) if i not in seen]
        if refresh:
            candidates.extend(known)
        candidates.extend(failures)
    else:
        candidates = doc_ids
    for i in candidates:
        article_url(i)
    queue = deque(dict.fromkeys(candidates))
    queued = set(queue) | existing
    errors, batch_errors, batch = {}, {}, []
    changed = attempted = skipped = 0
    total = len(existing)
    stopped = None

    def flush():
        nonlocal changed, total
        if batch or batch_errors:
            delta, total = index.save(folder, batch, batch_errors)
            changed += delta
            batch.clear()
            batch_errors.clear()
            if progress:
                progress(dict(attempted=attempted, indexed=total, changed=changed,
                              failed=len(errors), remaining=len(queue)))

    while queue and attempted < limit:
        checkpoint()
        if deadline and time.monotonic() >= deadline:
            stopped = "time_budget"
            break
        doc_id = queue.popleft()
        if not refresh and doc_id in existing and doc_id not in failures:
            skipped += 1
            continue
        attempted += 1
        try:
            if html_dir is not None:
                path = html_dir / f"doc-view-{doc_id}.html"
                data = path.read_bytes()
            else:
                data = source.fetch(doc_id)
            article = convert(data, doc_id)
        except _FETCH_ERRORS as exc:
            reason = _error(exc)
            errors[doc_id] = batch_errors[doc_id] = reason
            if reason in ("http_403", "http_429", "http_503"):
                stopped = reason
                break
        else:
            batch.append(article)
            if explore:
                for related in article.links:
                    if related not in queued:
                        queued.add(related)
                        queue.append(related)
        if len(batch) + len(batch_errors) >= 150:
            flush()
    flush()
    return dict(ok=not errors and not stopped, indexed=total, attempted=attempted,
                changed=changed, skipped=skipped, unchanged=attempted-changed-len(errors),
                remaining=len(queue), stopped=stopped,
                errors=[dict(doc_id=i, reason=reason) for i, reason in errors.items()])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ids", type=int, nargs="+", help="仅处理指定文章 ID")
    mode.add_argument("--import-html", type=Path, help="离线导入 doc-view-数字.html")
    mode.add_argument("--rebuild", action="store_true", help="从本地 Markdown 和清单重建索引")
    parser.add_argument("--limit", type=int, default=5000, help="最多处理的页数")
    parser.add_argument("--refresh", action="store_true", help="重新检查已有页面")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit 应为正整数")
    folder = index.root()
    if args.rebuild:
        print(json.dumps(dict(indexed=index.rebuild(folder))))
        return
    result = sync(folder, args.limit, args.ids, args.refresh, html_dir=args.import_html,
                  progress=lambda stats: print(json.dumps(stats), flush=True))
    print(json.dumps(result, ensure_ascii=False))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
