"""Read all baseline filtered columns via v0.9.0 on disposable template copies.

No formula is executed. This reports AST round trips separately from native
engine evaluation and real authenticated HTML/CSV preview.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_data_columns import sample_index, sha256, verify
from finereport_mcp import __version__
from finereport_mcp.column_conditions import read_condition, write_condition
from finereport_mcp.column_tools import fr_inspect_data_column
from finereport_mcp.config import Settings
from finereport_mcp.datasets import fr_check_dataset_dependencies
from finereport_mcp.storage import parse_xml


def copied_audit(source, *, regression=False):
    """Do not even parse a template from the installed tree. Only copy and hash."""
    settings = Settings.load()
    hashes = {}
    with TemporaryDirectory(prefix="fr-v09-library-") as tmp:
        library = Path(tmp)
        inputs = sorted(source.rglob("*.cpt"))
        for i, path in enumerate(inputs):
            if path.is_symlink() or not path.resolve().is_relative_to(source):
                raise ValueError("refusing a link outside the sample tree")
            data = path.read_bytes()
            hashes[path] = sha256(data)
            with (library/f"{i:05}.cpt").open("xb") as out:
                out.write(data)
        report = run(library)
        report["native_sort_xml"] = inspect_sort_structures(library)
        if regression:
            legacy = verify(library, replace(settings, reportlets_dir=library), 0, all_bindings=True)
            report["legacy"] = {k:legacy[k] for k in ("tested","stats","non_sum_functions",
                                                       "failure_count","all_bindings","verified_source_hashes")}
            report["failures"] += legacy["failure_count"]
        report["source_hash_changes"] += sum(
            sha256(p.read_bytes()) != digest for p,digest in hashes.items())
        report["verified_original_hashes"] = len(hashes)
        return report


def inspect_sort_structures(library):
    counts = Counter()
    for source in library.glob("*.cpt"):
        root = parse_xml(source.read_bytes())
        for o in root.findall(".//CellElementList/C/O[@t='DSColumn']"):
            items = o.findall("cellSortAttr/sortExpressions/cellSortExpression")
            if items:
                counts["advanced_columns"] += 1
                counts["advanced_rules"] += len(items)
                counts["multi"] += int(len(items) > 1)
                if o.find("SortFormula") is not None:
                    counts["with_sort_formula"] += 1
            cfg = o.find("Complex")
            if cfg is not None and cfg.get("order") in ("1","2"):
                counts["order_" + cfg.get("order")] += 1
                if items:
                    counts["with_order"] += 1
    return dict(counts)


def run(library):
    groups, checksums, failures = sample_index(library)
    sample = groups["filter"]
    checked, node_types, structures = Counter(), Counter(), Counter()
    for index, item in enumerate(sample):
        source = library / item["viewlet"]
        try:
            data = source.read_bytes()
            if sha256(data) != item["sha256"]:
                raise ValueError("source_changed")
            with TemporaryDirectory(prefix="fr-advanced-") as tmp:
                os.environ["FR_REPORTLETS_DIR"] = tmp
                copy = Path(tmp) / "input.cpt"
                with copy.open("xb") as stream:
                    stream.write(data)
                col = fr_inspect_data_column(copy.name, item["coord"], item["sheet"], item["block"])
                model = col["data_column"]
                if (not col["ok"] or col["source_sha256"] != item["sha256"]
                        or (model["dataset"], model["column"]) != (item["dataset"], item["column"])):
                    raise ValueError("mismatched_binding")
                checked["inspect"] += 1
                if model["filter"].get("type") == "opaque":
                    checked["opaque_selected"] += 1
                else:
                    checked["ast_selected"] += 1
                deps = fr_check_dataset_dependencies(copy.name, item["dataset"])["datasets"][0]
                if not any(r["role"] == "binding" and r["coord"] == item["coord"]
                           and r["sheet"] == item["sheet"] and r["column"] == item["column"]
                           for r in deps["column_dependencies"]):
                    raise ValueError("missing_dependency")
                checked["dependencies"] += 1
                root = parse_xml(copy.read_bytes())
                for o in root.findall(".//CellElementList/C/O[@t='DSColumn']"):
                    for tag in ("cellSortAttr","SelectCount","SortFormula"):
                        structures[tag] += len(o.findall(tag))
                    if o.find("RG/ConditionListGroup") is not None:
                        structures["custom_group"] += 1
                    if o.find("RG/FC") is not None:
                        structures["formula_group"] += 1
                    for node in o.findall("Condition") + o.findall("RG/ConditionListGroup/Condition"):
                        if not len(node):
                            continue
                        checked["non_empty_predicates"] += 1
                        for c in node.iter("Condition"):
                            node_types[c.get("class","").rsplit(".",1)[-1]] += 1
                        node_types["JoinCondition"] += len(node.findall(".//JoinCondition"))
                        try:
                            original = read_condition(node)
                        except ValueError:
                            checked["opaque_predicates"] += 1
                            continue
                        rebuilt = write_condition(original)
                        if read_condition(rebuilt) != original:
                            raise ValueError("ast_drift")
                        checked["ast_roundtrips"] += 1
                if (copy.read_bytes() != data or source.read_bytes() != data
                        or sorted(Path(tmp).iterdir()) != [copy]):
                    raise ValueError("unexpected_write")
                checked["untouched"] += 1
        except (ValueError, TypeError, OSError, KeyError) as exc:
            failures.append({"index":index, "hash":item["sha256"][:12], "error":type(exc).__name__,
                             "detail":"sample verification failed"})
    changed = sum(sha256((library/p).read_bytes()) != digest for p,digest in checksums.items())
    report = {"version":__version__, "library":len(checksums), "selected":len(sample),
              "checks":dict(checked), "nodes":dict(node_types), "structures":dict(structures),
              "failures":len(failures), "examples":failures[:5], "source_hash_changes":changed,
              "preview":"not_verified", "sql_or_writeback_executed":False}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--all-bindings", action="store_true", help="also run the existing grid regression on copies")
    args = parser.parse_args()
    path = args.library or Settings.load().reportlets_dir
    if path is None or not path.is_dir():
        parser.error("Provide a source directory with --library")
    result = copied_audit(path.resolve(), regression=args.all_bindings)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(int(bool(result["failures"] or result["source_hash_changes"] or not result["selected"])))
