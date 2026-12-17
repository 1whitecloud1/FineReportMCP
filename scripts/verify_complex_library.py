"""Copy first, then inspect the actual library with no preview, platform call, business query or overwrite."""
from collections import Counter
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/".venv/Lib/site-packages")]

from finereport_mcp import __version__, layouts, history_tools, sheet_model
from finereport_mcp.config import Settings
from finereport_mcp.storage import parse_xml
from finereport_mcp.data_columns import canonical_xml


from finereport_mcp.preview_client import validation_for_delivery


def run(all_orders=False):
    cfg = Settings.load()
    base = cfg.reportlets_dir
    if not base or not base.is_dir():
        raise SystemExit("samples=not_verified")
    base = base.resolve()
    counts, failures = Counter(), Counter()
    inputs = {}
    with TemporaryDirectory(prefix="fr-layout-") as folder:
        tmp = Path(folder)
        assert not tmp.resolve().is_relative_to(base)
        os.environ.update(FR_HOME=folder, FR_REPORTLETS_DIR=folder, FR_BASE_URL="offline://not-authorized",
                          FR_MCP_ENV_FILE=str(tmp / "missing.env"))
        for source in sorted(base.rglob("*")):
            if source.suffix.lower() not in (".cpt", ".frm") or not source.is_file():
                continue
            assert source.resolve().is_relative_to(base)
            raw = source.read_bytes()
            inputs[source] = sha256(raw).hexdigest()
            dest = tmp / source.relative_to(base)
            dest.parent.mkdir(exist_ok=True, parents=True)
            with dest.open("xb") as file:
                file.write(raw)
        for index, source in enumerate(inputs):
            name = source.relative_to(base).as_posix()
            path = tmp / name
            if source.suffix.lower() == ".frm":
                counts["frm"] += 1
                result = history_tools.fr_audit_frm(name)
                counts["frm_passed" if result["ok"] else "frm_needs_review"] += 1
                continue
            counts["cpt"] += 1
            root = parse_xml(path.read_bytes())
            if root.get("releaseVersion") == "11.0.0":
                counts["11.0.0_cpt"] += 1
            if root.get("releaseVersion", "").startswith("11.5."):
                counts["11.5_cpt"] += 1
            if len(root.findall("Report")) > 1:
                counts["multi_sheet"] += 1
            if any(sheet_model.is_poly(s) for s in root.findall("Report")):
                counts["aggregate"] += 1
            try:
                report = layouts.fr_manage_mobile_layout(name)
                counts["mobile_read"] += 1
                if report["settings"]:
                    counts["explicit_mobile"] += 1
                if len(report["widget_order"]) >= 2 and (all_orders or counts["reorder_saved"] < 12):
                    counts["reorder_tested"] += 1
                    output = "isolate/order_" + str(index) + ".cpt"
                    result = layouts.fr_manage_mobile_layout(name, widget_order=report["widget_order"][::-1],
                                                             output_viewlet=output)
                    if result["ok"]:
                        before = parse_xml(path.read_bytes())
                        after = parse_xml((tmp/output).read_bytes())
                        for doc in (before, after):
                            node = doc.find("ReportParameterAttr/ParameterUI/Layout/MobileWidgetList")
                            node.getparent().remove(node)
                        assert canonical_xml(before) == canonical_xml(after)
                        assert layouts.fr_manage_mobile_layout(output)["widget_order"] == report["widget_order"][::-1]
                        counts["reorder_saved"] += 1
                    else:
                        assert not (tmp/output).exists()
                        counts["reorder_blocked_"+result["code"]] += 1
                        if result.get("validation",{}).get("passed") is False:
                            static = validation_for_delivery(Settings.load(), path, path.read_bytes())
                            counts["reorder_old_static_failed" if not static["passed"] else "reorder_new_static_failed"] += 1
                            if static["passed"]:
                                failures["new_static_gate_failure"] += 1
                        elif result["code"] == "C002" and result.get("resources"):
                            for state in {r["status"] for r in result["resources"]}:
                                counts["reorder_asset_" + state] += 1
                        elif "重排" in result.get("error", ""):
                            counts["reorder_unproved_widget_name_or_order"] += 1
                        else:
                            counts["reorder_other_review"] += 1
            except (TypeError, ValueError, KeyError):
                failures["mobile_parse"] += 1
            if root.find("Report") is not None:
                for tool, label in ((layouts.fr_set_page_numbers, "page_number"),
                                    (layouts.fr_manage_pagination, "pagination")):
                    try:
                        assert tool(name)["ok"]
                        counts[label+"_read"] += 1
                    except (ValueError, TypeError, KeyError):
                        failures[label+"_parse"] += 1
            if root.find(".//O[@t='SubReport']") is not None:
                links = layouts.fr_inspect_subreports(name)
                counts["linked_templates"] += 1
                if links["ok"]:
                    counts["verified_links"] += len(links["edges"])
                else:
                    counts["diagnosed_"+links["diagnostic"]["reason"]] += 1
            assert sha256(path.read_bytes()).hexdigest() == inputs[source]
            if not (index+1) % 250:
                print("copies", index+1, dict(failures), flush=True)
        assert not list(tmp.rglob(".fr-*"))
    counts["originals_changed"] = sum(sha256(f.read_bytes()).hexdigest() != d for f,d in inputs.items())
    print(json.dumps(dict(version=__version__, counts=counts, exceptions=failures,
                          preview="not_verified", migration="not_verified", business_sql=False,
                          corpus_sha256=sha256("".join(sorted(inputs.values())).encode()).hexdigest()),
                     sort_keys=True))
    assert counts["cpt"] and not counts["originals_changed"] and not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-orders", action="store_true")
    run(parser.parse_args().all_orders)
