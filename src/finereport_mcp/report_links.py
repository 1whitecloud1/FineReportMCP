"""Bounded, read-only resolution of existing external CPT subreports and their bindings."""
from __future__ import annotations

from hashlib import sha256
import re

from .cell_io import coord_of, text
from .config import resolve_viewlet_path, to_viewlet_relpath
from .storage import parse_xml


class LinkError(ValueError):
    def __init__(self, code, origin, target=None, field=None):
        super().__init__(code)
        self.details = dict(reason=code, origin=origin, target=target, parameter=field)


def parameters(root):
    result = {}
    for attr in root.findall("ReportParameterAttr/Parameter/Attributes"):
        key = attr.get("name")
        if not key or key in result:
            raise ValueError("参数声明缺失或重复")
        result[key] = (attr.get("required") == "true" or attr.get("allowBlank") == "false")
    return result


def _verify(obj, source, target, origin, dest):
    expected, bound = parameters(target), set()
    if len(obj.findall("KVS")) > 1:
        raise LinkError("ambiguous_bindings", origin, dest)
    for pair in obj.findall("KVS/KV"):
        key = pair.get("key")
        if key not in expected or key in bound:
            raise LinkError("unknown_or_duplicate_parameter", origin, dest, key)
        bound.add(key)
        if len(pair) != 1 or pair[0].tag != "O":
            raise LinkError("unknown_binding", origin, dest, key)
        if pair[0].get("t") == "Formula":
            value = text(pair[0], "Attributes")
            if re.fullmatch(r"=\$[\w.]+", value):
                if value[2:] not in parameters(source):
                    raise LinkError("missing_parent_parameter", origin, dest, key)
            elif re.fullmatch(r"=[A-Z]+[1-9]\d*", value):
                cell = obj.getparent()
                if (cell.tag != "C" or coord_of(cell) == value[1:] or not any(
                        coord_of(c) == value[1:] for c in cell.getparent().findall("C"))):
                    raise LinkError("invalid_cell_reference", origin, dest, key)
            else:
                raise LinkError("unverified_binding_formula", origin, dest, key)
    for key, required in expected.items():
        if required and key not in bound:
            raise LinkError("missing_required_parameter", origin, dest, key)
    return sorted(bound)


def resolve_graph(cfg, src, root, dst=None):
    """Return edges and exact bytes of each dependency; callers recheck digests before publication."""
    edges = []
    visited, active = {src: root}, set()
    files = {}
    total = 0

    def visit(path):
        nonlocal total
        origin = to_viewlet_relpath(path, cfg)
        active.add(path)
        parent = visited[path]
        for obj in parent.iterfind(".//O[@t='SubReport']"):
            if len(edges) >= 1024 or len(active) > 16:
                raise LinkError("reference_limit", origin)
            packs = obj.findall("packee")
            if (len(packs) != 1 or packs[0].get("class") != "com.fr.main.impl.LinkWorkBookTemplate"
                    or len(packs[0].findall("Path")) != 1):
                raise LinkError("unknown_subreport", origin)
            try:
                child = resolve_viewlet_path(text(packs[0], "Path"), cfg)
            except (ValueError, OSError, TypeError):
                raise LinkError("invalid_target", origin) from None
            name = to_viewlet_relpath(child, cfg)
            if child in active or child == dst:
                raise LinkError("recursive_reference", origin, name)
            if child.suffix.lower() != ".cpt" or not child.is_file():
                raise LinkError("missing_subreport", origin, name)
            if child not in visited:
                if len(visited) >= 64 or total + child.stat().st_size > 64 * 1024**2:
                    raise LinkError("reference_limit", origin, name)
                raw = child.read_bytes()
                total += len(raw)
                doc = parse_xml(raw)
                if doc.tag != "WorkBook":
                    raise LinkError("invalid_subreport", origin, name)
                visited[child] = doc
                files[child] = (raw, doc)
                visit(child)
            bound = _verify(obj, parent, visited[child], origin, name)
            edges.append(dict(source=origin, target=name, parameters=bound,
                              sha256=sha256(files[child][0]).hexdigest()))
        active.remove(path)

    visit(src)
    return edges, files
