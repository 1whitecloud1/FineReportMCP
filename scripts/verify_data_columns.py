"""Reproduce the old CPT writer defect and re-test only disposable copies.

The source library is never used as the output directory. Each test starts
with a fresh copy, including the bold-only control. --report creates (never
replaces) a local JSON audit file outside the library.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from lxml import etree as XML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finereport_mcp import __version__
from finereport_mcp.config import Settings
from finereport_mcp.data_columns import aggregation_from_o, canonical_xml, mode_from_o, parse_binding
from finereport_mcp.grid_engine import StyleRegistry, _build_cell_xml, edit_cpt_grid
from finereport_mcp.storage import dump_xml, parse_xml
from finereport_mcp.xml_engine import check_xml_semantics, to_a1


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def coord(cell) -> str:
    return to_a1(int(cell.get("c", "0")), int(cell.get("r", "0")))


def candidates(root):
    """One ordinary grid per group and file. Block grids are not in the baseline."""
    datasets = {x.get("name") for x in root.findall("TableDataMap/TableData") if x.get("name")}
    found = {}
    for sheet_no, report in enumerate(root.findall("Report")):
        if report.findall("Block"):
            continue
        for cell in report.findall("CellElementList/C"):
            o = cell.find("O")
            binding = parse_binding(o)
            if not binding or not all(binding) or binding[0] not in datasets:
                continue
            condition = o.find("Condition")
            entry = {"sheet": report.get("name"), "sheet_index": sheet_no, "block": 0,
                     "coord": coord(cell), "dataset": binding[0], "column": binding[1],
                     "mode": mode_from_o(o), "aggregation": aggregation_from_o(o)}
            if condition is not None and any(isinstance(n.tag, str) for n in condition):
                found.setdefault("filter", entry)
            if entry["mode"] == "summary" and entry["aggregation"] not in (None, "sum"):
                found.setdefault("non_sum", entry)
            if len(found) == 2:
                return found
    return found


def sample_index(library: Path):
    groups, hashes, errors = {"filter": [], "non_sum": []}, {}, []
    for source in sorted(library.rglob("*.cpt")):
        rel = source.relative_to(library).as_posix()
        try:
            if not source.resolve().is_relative_to(library):
                raise ValueError("outside library")
            raw = source.read_bytes()
            hashes[rel] = sha256(raw)
            for group, sample in candidates(parse_xml(raw)).items():
                groups[group].append(dict(viewlet=rel, sha256=hashes[rel], **sample))
        except (OSError, ValueError, XML.XMLSyntaxError) as exc:
            errors.append({"viewlet": rel, "error": type(exc).__name__})
    return groups, hashes, errors


def _cell(root, sample):
    report = root.findall("Report")[sample["sheet_index"]]
    return next(c for c in report.findall("CellElementList/C") if coord(c) == sample["coord"])


def _exclusive(path: Path, data: bytes):
    with path.open("xb") as handle:
        handle.write(data)


def _copy(source, sample, folder):
    before = source.read_bytes()
    if sha256(before) != sample["sha256"]:
        raise ValueError("source_changed_before_test")
    path = folder / "source.cpt"
    _exclusive(path, before)
    return path


def run_legacy_reproduction(source: Path, sample: dict, group: str) -> bool:
    """Model the v0.8.0 whole-O replacement, not a claim of running its binary."""
    with TemporaryDirectory(prefix="fr-cpt-legacy-") as tmp:
        path = _copy(source, sample, Path(tmp))
        root = parse_xml(path.read_bytes())
        cell = _cell(root, sample)
        old = cell.find("O")
        spec = {"coord": sample["coord"], "mode": sample["mode"],
                "ds_col": {"ds": sample["dataset"], "col": sample["column"]}}
        new = parse_xml(_build_cell_xml(spec, StyleRegistry())).find("O")
        cell.replace(old, new)
        target = Path(tmp) / "legacy.cpt"
        _exclusive(target, dump_xml(root))
        result = _cell(parse_xml(target.read_bytes()), sample).find("O")
        if group == "filter":
            return old.find("Condition") is not None and result.find("Condition") is None
        return aggregation_from_o(old) not in (None, "sum") and aggregation_from_o(result) == "sum"


def _failed_checks(semantics):
    return [(issue["code"], issue.get("detail")) for issue in semantics["issues"] if issue["level"] == "FAIL"]


def _blocked(result, target, before, old):
    folder = target.parent
    if target.exists():
        return {"status": "failed", "reason": "output_on_failure"}
    if result.get("blocked_by_semantics"):
        actual = _failed_checks(result["semantics"])
        expected = _failed_checks(check_xml_semantics(before.decode("utf-8-sig"), old, reportlets_dir=folder))
        if expected and expected == actual and {code for code, _ in actual} == {"C02"}:
            return {"status": "blocked_C02", "issues": actual}
    return {"status": "failed", "reason": result.get("code", "unexpected_gate"),
            "fields": [d["field"] for d in result.get("changed_outside_request", [])]}


def _isolated(settings, folder):
    return replace(settings, reportlets_dir=folder, fr_home=folder, demo_db=None,
                   readonly_dsn=None, fr_username=None, fr_password=None)


def run_case(source, sample, settings, style_only):
    with TemporaryDirectory(prefix="fr-cpt-sample-") as tmp:
        folder = Path(tmp)
        path = _copy(source, sample, folder)
        cfg = _isolated(settings, folder)
        op = {"op": "set_cell", "coord": sample["coord"]}
        if style_only:
            op["style"] = {"bold": True}
        else:
            op.update(ds_col={"dataset": sample["dataset"], "column": sample["column"]}, mode=sample["mode"])
        target = folder / "candidate.cpt"
        result = edit_cpt_grid(path, target, [op], settings=cfg, sheet=sample["sheet"])
        before = path.read_bytes()
        if sha256(before) != sample["sha256"] or sha256(source.read_bytes()) != sample["sha256"]:
            return {"status": "failed", "reason": "source_hash_changed"}
        old = parse_xml(before)
        if not result.get("ok"):
            return _blocked(result, target, before, old)
        current = parse_xml(target.read_bytes())
        left = _cell(old, sample)
        right = _cell(current, sample)
        if canonical_xml(left.find("O")) != canonical_xml(right.find("O")):
            return {"status": "failed", "reason": "data_column_changed"}
        if canonical_xml(left.find("Expand")) != canonical_xml(right.find("Expand")):
            return {"status": "failed", "reason": "expansion_changed"}
        if style_only:
            style = current.findall("StyleList/Style")[int(right.get("s"))]
            if not int(style.find("FRFont").get("style", "0")) & 1:
                return {"status": "failed", "reason": "bold_not_applied"}
        return {"status": "passed"}


def _roundtrip_bindings(source, digest, settings):
    """Rebind all named local columns at once, including in aggregate blocks."""
    with TemporaryDirectory(prefix="fr-cpt-batch-") as tmp:
        folder = Path(tmp)
        path = _copy(source, {"sha256": digest}, folder)
        before = path.read_bytes()
        old = parse_xml(before)
        local = {t.get("name") for t in old.findall("TableDataMap/TableData")}
        ops = []
        for num, report in enumerate(old.findall("Report")):
            for block, grid in enumerate(report.findall("Block") or [report]):
                for cell in grid.findall("CellElementList/C"):
                    o = cell.find("O")
                    binding = parse_binding(o)
                    if not binding or not all(binding) or binding[0] not in local:
                        continue
                    if num and not report.get("name"):
                        raise ValueError("unaddressable_sheet")
                    ops.append({"op": "set_cell", "sheet": report.get("name"), "block": block,
                                "coord": coord(cell), "mode": mode_from_o(o),
                                "ds_col": {"ds": binding[0], "col": binding[1]}})
        if not ops:
            return 0, None
        target = folder / "candidate.cpt"
        result = edit_cpt_grid(path, target, ops, settings=_isolated(settings, folder))
        if path.read_bytes() != before:
            return len(ops), {"status": "failed", "reason": "source_copy_changed"}
        if not result.get("ok"):
            return len(ops), _blocked(result, target, before, old)
        if canonical_xml(old) != canonical_xml(parse_xml(target.read_bytes())):
            return len(ops), {"status": "failed", "reason": "workbook_changed"}
        return len(ops), {"status": "passed"}


def verify(library: Path, settings: Settings, limit: int, *, all_bindings=False):
    groups, hashes, errors = sample_index(library)
    selected = {name: rows[:limit or None] for name, rows in groups.items()}
    stats, failures, legacy, manifest = Counter(), list(errors), {}, []
    for group, rows in selected.items():
        if not rows:
            legacy[group] = "not_verified"
            continue
        legacy[group] = run_legacy_reproduction(library / rows[0]["viewlet"], rows[0], group)
        if not legacy[group]:
            failures.append({"group": group, "reason": "legacy_not_reproduced"})
        for sample in rows:
            source = library / sample["viewlet"]
            tests = {}
            for variant in (("rebind", "bold") if group == "filter" else ("rebind",)):
                try:
                    detail = run_case(source, sample, settings, variant == "bold")
                except Exception as exc:
                    # Count a failed record without printing template data, then keep testing.
                    detail = {"status": "failed", "reason": type(exc).__name__}
                tests[variant] = detail
                stats[f"{group}_{variant}_{detail['status']}"] += 1
                if detail["status"] == "failed" or (group == "non_sum" and detail["status"] != "passed"):
                    failures.append({"viewlet": sample["viewlet"], "variant": variant, **detail})
            if group == "filter" and tests["rebind"]["status"] != tests["bold"]["status"]:
                failures.append({"viewlet": sample["viewlet"], "reason": "different_blocking_results"})
            manifest.append({"group": group, **sample, "checks": tests})
    batches = Counter()
    if all_bindings:
        for rel, digest in hashes.items():
            try:
                count, outcome = _roundtrip_bindings(library / rel, digest, settings)
            except Exception as exc:
                failures.append({"viewlet": rel, "variant": "batch", "reason": type(exc).__name__})
                continue
            if outcome is None:
                continue
            batches["files"] += 1
            batches["bindings"] += count
            batches[outcome["status"] + "_files"] += 1
            batches[outcome["status"] + "_bindings"] += count
            if outcome["status"] == "failed":
                failures.append({"viewlet": rel, "variant": "batch", **outcome})
    changed = []
    for rel, digest in hashes.items():
        try:
            if sha256((library / rel).read_bytes()) == digest:
                continue
        except OSError:
            pass
        changed.append(rel)
    failures.extend({"viewlet": rel, "reason": "source_hash_changed"} for rel in changed)
    baseline = {"cpt": 1553, "filter": 206, "non_sum": 11}
    current = {"cpt": len(hashes), **{k: len(v) for k, v in groups.items()}}
    return {"version": __version__, "baseline": baseline, "current": current, "limit": limit,
            "tested": {k: len(v) for k, v in selected.items()},
            "non_sum_functions": dict(Counter(s["aggregation"] for s in selected["non_sum"])),
            "unique_samples": len({s["viewlet"] for s in manifest}), "legacy_reproduction": legacy,
            "stats": dict(stats), "verified_source_hashes": len(hashes) - len(changed),
            "preview": "not_verified", "failure_count": len(failures), "failures": failures,
            "all_bindings": dict(batches) if all_bindings else "not_verified", "sample_manifest": manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, help="read-only CPT source directory")
    parser.add_argument("--limit", type=int, default=0, help="per-group sample cap, 0 means all")
    parser.add_argument("--all-bindings", action="store_true",
                        help="also compare complete local-binding batches including blocks")
    parser.add_argument("--report", type=Path, help="create a new .json manifest; refuses overwrite")
    args = parser.parse_args()
    cfg = Settings.load()
    source = args.library or cfg.reportlets_dir
    if not source or not source.is_dir() or args.limit < 0:
        parser.error("provide a readable library and a non-negative limit")
    library = source.resolve()
    if args.report and (args.report.exists() or args.report.is_symlink() or args.report.suffix.lower() != ".json"
                        or args.report.resolve().is_relative_to(library)):
        parser.error("report must be a new JSON file outside the template library")
    if args.all_bindings and args.limit:
        parser.error("--all-bindings cannot be combined with a nonzero limit")
    report = verify(library, cfg, args.limit, all_bindings=args.all_bindings)
    if args.report:
        with args.report.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    public = {k: v for k, v in report.items() if k != "sample_manifest"}
    public["failures"] = report["failures"][:10]
    print(json.dumps(public, ensure_ascii=False, indent=2))
    if report["failure_count"]:
        return 1
    return 0 if all(report["tested"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
