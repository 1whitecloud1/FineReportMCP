"""Read-only FRM inspection and a conservative inventory comparison with an already converted FVS."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from zipfile import BadZipFile

from lxml import etree as XML

from .config import Settings, resolve_viewlet_path
from .fvs import Board
from .fvs_graph import Index
from .gates import run_js_gate, run_sql_gate
from .storage import parse_xml
from .xml_engine import check_hygiene

_ERRORS = (ValueError, OSError, XML.XMLSyntaxError, BadZipFile, IndexError, TypeError, KeyError,
           OverflowError, RecursionError, RuntimeError, AttributeError)


def _load(viewlet, kind):
    cfg = Settings.load()
    file = resolve_viewlet_path(viewlet, cfg, must_exist=True)
    if file.suffix.lower() != kind or file.stat().st_size > 64 * 1024**2:
        raise ValueError("unsupported")
    return file, file.read_bytes()


def _name(node):
    name = node.find("WidgetName")
    return (name.get("name") if name is not None else node.get("name")) or ""


def _summary(reports):
    return dict(checked=len(reports), passed=all(r["passed"] for r in reports),
                issues=[dict(index=i, codes=[c["code"] for c in r["checks"] if c["level"] == "FAIL"])
                        for i, r in enumerate(reports) if not r["passed"]])


def _frm(raw):
    root = parse_xml(raw)
    if root.tag != "Form":
        raise ValueError("expected Form")
    problems = []
    if not check_hygiene(raw)["healthy"]:
        problems.append("file_hygiene")
    if len(root.findall("Layout")) != 1:
        problems.append("layout_missing_or_ambiguous")
    pages = [_name(n) or "Form" for n in root.findall("Layout")]
    widgets, events, sql, js = [], [], [], []
    for element in root.iter():
        if element.tag in ("Card", "Tab", "Page") and _name(element):
            pages.append(_name(element))
        if element.tag == "InnerWidget" or (element.tag == "Widget" and element.find("WidgetName") is not None):
            if not _name(element):
                problems.append("unnamed_widget")
            else:
                widgets.append(_name(element))
        if element.tag in ("Query", "PageQuery") and (element.text or "").strip():
            names = [x.get("name") for x in element.getparent().findall("Parameters/Parameter/Attributes") if x.get("name")]
            sql.append(run_sql_gate(element.text, params=names or None))
        if element.tag == "Listener":
            owner = next((_name(x) for x in element.iterancestors() if _name(x)), "Form")
            events.append(owner + ":" + element.get("event", "unknown"))
        if (element.tag == "Content" and element.getparent().tag in ("JavaScript", "Listener")
                and (element.text or "").strip()):
            js.append(run_js_gate("// 事件类型：FRM | 位置：历史页面\n" + element.text.replace("]A", "]")))
    for label, entries in (("widget", widgets), ("page", pages)):
        if len(set(entries)) != len(entries):
            problems.append("duplicate_" + label)
    parameters = sorted({n.get("name") for n in root.findall(".//Parameter/Attributes") if n.get("name")})
    if sum(map(len, (pages, widgets, parameters, events))) > 10000:
        raise ValueError("too many FRM nodes")
    return dict(pages=pages, widgets=widgets, parameters=parameters, events=events,
                structure=dict(passed=not problems, issues=sorted(set(problems))),
                sql=_summary(sql), js=_summary(js), source_sha256=sha256(raw).hexdigest())


def fr_audit_frm(viewlet: str) -> dict:
    """只读列出历史 FRM 的页面、控件、参数及事件名，分别审计结构、SQL 与 JS，不执行模板代码。"""
    try:
        path, raw = _load(viewlet, ".frm")
        result = _frm(raw)
        if path.read_bytes() != raw:
            return dict(ok=False, status="blocked", code="P002")
        ok = all(result[name]["passed"] for name in ("structure", "sql", "js"))
        return dict(ok=ok, status="passed" if ok else "blocked", preview="not_verified", **result)
    except _ERRORS:
        return dict(ok=False, status="blocked", code="invalid_frm")


def _board(raw):
    b = Board(raw)
    graph = Index(b, diagnose_events=True)
    parameters = {n.get("name") for n in b.root.findall(".//Parameter/Attributes") if n.get("name")}
    for group in b.store.get("parameterConfigs", []):
        for param in group if isinstance(group, list) else [group]:
            if isinstance(param, dict) and isinstance(param.get("name"), str):
                parameters.add(param["name"])
    events, widgets = [], []
    for w in graph.widgets.values():
        name = w.get("name") or w["id"]
        widgets.append(name)
        lists = [w.get("events", [])] + [g.get("events", []) for g in w.get("widgetEvents", [])]
        for group in lists:
            for event in group:
                events.append(name + ":" + str(event.get("trigger", "unknown")))
                for action in event.get("actions", []):
                    for param in (action.get("body") or {}).get("parameters", []):
                        if isinstance(param, dict) and param.get("name"):
                            parameters.add(param["name"])
        if w.get("actions"):
            events.append(name + ":actions")
        for event in w.get("triggers", []):
            events.append(name + ":" + str(event.get("value", "unknown")))
    return dict(pages=[p.get("name") or p["id"] for p in b.pages], widgets=widgets,
                parameters=sorted(parameters), events=events, broken_references=len(graph.broken_events))


def fr_diff_frm_to_fvs(frm_viewlet: str, fvs_viewlet: str) -> dict:
    """对比已有 FRM 与转换后 FVS：页面、组件、参数、事件按名称和出现次数比较，不执行转换或预览。"""
    try:
        source, a = _load(frm_viewlet, ".frm")
        target, b = _load(fvs_viewlet, ".fvs")
        before, after = _frm(a), _board(b)
        changes = {}
        for name in ("pages", "widgets", "parameters", "events"):
            old, new = Counter(before[name]), Counter(after[name])
            changes[name] = dict(before=len(before[name]), after=len(after[name]),
                                 added=sorted((new-old).elements()), removed=sorted((old-new).elements()),
                                 matched=sum((old & new).values()))
        if a != source.read_bytes() or b != target.read_bytes():
            return dict(ok=False, status="blocked", code="P002")
        return dict(ok=True, status="partial", comparison="name_and_count", differences=changes,
                    source_sha256=sha256(a).hexdigest(), candidate_sha256=sha256(b).hexdigest(),
                    frm_static={name: before[name]["passed"] for name in ("structure", "sql", "js")},
                    broken_references=after["broken_references"], preview="not_verified",
                    next_action="同名不代表布局和事件语义相同。请在授权副本中逐页复核联动与显示。")
    except _ERRORS:
        return dict(ok=False, status="blocked", code="invalid_migration_pair")


TOOLS = (fr_audit_frm, fr_diff_frm_to_fvs)
