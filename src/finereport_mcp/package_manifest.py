"""Local package inventories. No credentials, parameter defaults, raw queries or script bodies."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import re

from lxml import etree as XML

from . import chart_model, datasets, report_links
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .fvs import Board
from .fvs_graph import PRIVATE
from .preview_client import validation_for_delivery
from .storage import parse_xml


class InvalidPackage(ValueError):
    """A local preflight failed closed. Only stable diagnostics cross the protocol boundary."""


_SAFE = re.compile(r"[^:/\\?@&=\x00-\x1f]{1,200}")


def _label(value):
    if not value:
        return ""
    return value if _SAFE.fullmatch(value) else "masked-" + sha256(value.encode()).hexdigest()[:12]


def _digest(raw):
    return sha256(raw).hexdigest()


def _inventory_xml(xml, entry, datasets_out, parameters, deps):
    for table in xml.findall("TableDataMap/TableData"):
        info = datasets.describe(table)
        name = _label(info["name"])
        kind = info["kind"]
        datasets_out.append(dict(name=name, kind=kind, entry=entry,
                                 sources=[_label(x) for x in info["sources"]],
                                 parameters=[_label(p.get("name")) for p in datasets._params(table)],
                                 sha256=_digest(XML.tostring(table))))
        connection = table.findtext("Connection/DatabaseName")
        if connection:
            deps.append(dict(kind="connection", name=_label(connection), entry=entry, status="not_verified"))
        if kind in ("excel", "other", "program", "procedure"):
            deps.append(dict(kind=kind, name=name, entry=entry, status="not_verified"))
    for path in ("ReportParameterAttr/Parameter/Attributes", "Parameters/Parameter/Attributes"):
        parameters.update(_label(n.get("name")) for n in xml.findall(path) if n.get("name"))
    for node in xml.iter():
        if node.get("pluginID"):
            deps.append(dict(kind="plugin", name=_label(node.get("pluginID")), entry=entry, status="not_verified"))
        if node.tag == "TableData" and node.findtext("Name"):
            deps.append(dict(kind="dataset", name=_label(node.findtext("Name")), entry=entry))


_ASSETS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".svg", ".woff", ".woff2",
           ".ttf", ".otf", ".ico", ".css", ".js", ".geojson"}


def _cpt_resources(root, cfg, path, checked, result, dependencies):
    base = cfg.reportlets_dir.resolve()
    for index, node in enumerate(root.iter("IM")):
        if node.text:
            result.append(dict(name=f"image:{index}", kind="embedded", sha256=_digest(node.text.encode())))
    for ref in chart_model.resources(root, root, cfg, path):
        state, name = ref["status"], ref["reference"]
        if state in ("missing", "unresolved"):
            raise InvalidPackage("unresolved_resource")
        if state == "present":
            file = ((base if name.startswith("/") else path.parent) / name.lstrip("/")).resolve()
            if file.is_relative_to(base) and file.is_file():
                # Untrusted resource metadata must not turn the package inventory
                # into a content hash oracle for arbitrary settings or other files.
                relative = file.relative_to(base)
                if file.suffix.lower() not in _ASSETS or any(p.startswith(".") for p in relative.parts):
                    raise InvalidPackage("unsupported_resource")
                if file.stat().st_size > 16 * 1024**2 or len(checked) >= 512:
                    raise InvalidPackage("resource_limit")
                with file.open("rb") as stream:
                    raw = stream.read(16 * 1024**2 + 1)
                if len(raw) > 16 * 1024**2:
                    raise InvalidPackage("resource_limit")
                digest = _digest(raw)
                checked[file] = digest
                result.append(dict(name=file.relative_to(base).as_posix(), kind="file", sha256=digest))
                continue
            state = "not_verified"
        if state != "embedded":
            dependencies.append(dict(kind=ref["kind"], name=_label(name), status=state))


def collect(viewlet):
    cfg = Settings.load()
    src = resolve_viewlet_path(viewlet, cfg, must_exist=True)
    ext = src.suffix.lower()
    if ext not in (".cpt", ".fvs") or src.stat().st_size > 64 * 1024**2:
        raise InvalidPackage("unsupported_template")
    raw = src.read_bytes()
    board = Board(raw) if ext == ".fvs" else None
    root = board.root if board else parse_xml(raw)
    links, nested = report_links.resolve_graph(cfg, src, root)
    records, resources, dependencies, checked = [], [], [], {}
    for path, (data, doc) in {src: (raw, root), **nested}.items():
        name = to_viewlet_relpath(path, cfg)
        static = validation_for_delivery(cfg, path, data, board if path == src else None)
        if not static["passed"]:
            raise InvalidPackage("static_gate_failed")
        checked[path] = _digest(data)
        tables, params, assets, deps = [], set(), [], []
        _inventory_xml(doc, name, tables, params, deps)
        if path == src and board:
            with ZipFile(BytesIO(raw)) as archive:
                for item in sorted(archive.namelist()):
                    blob = archive.read(item)
                    assets.append(dict(name=item, kind="archive", sha256=_digest(blob), size=len(blob)))
                    if item.endswith(PRIVATE):
                        _inventory_xml(parse_xml(blob), item, tables, params, deps)
            for page_params in board.store.get("parameterConfigs", []):
                if isinstance(page_params, list):
                    params.update(_label(x["name"]) for x in page_params
                                  if isinstance(x, dict) and isinstance(x.get("name"), str))
        else:
            _cpt_resources(doc, cfg, path, checked, assets, deps)
        records.append(dict(viewlet=name, release_version=_label(doc.get("releaseVersion")),
                            sha256=checked[path], size=len(data), datasets=tables, parameters=sorted(params)))
        resources.extend(dict(template=name, **asset) for asset in assets)
        dependencies.extend(dict(template=name, **dep) for dep in deps)
    if any(not p.is_file() or _digest(p.read_bytes()) != expected for p, expected in checked.items()):
        raise InvalidPackage("P002")
    if resolve_viewlet_path(viewlet, cfg, must_exist=True) != src:
        raise InvalidPackage("P002")
    return dict(templates=records, resources=resources, dependencies=dependencies,
                subreports=links, static="passed", platform="not_verified", preview="not_verified")
