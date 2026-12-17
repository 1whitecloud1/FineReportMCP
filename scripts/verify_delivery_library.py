"""Offline regression on disposable copies. Emit aggregate evidence, never raw report contents."""
from collections import Counter
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/".venv/Lib/site-packages")]
from finereport_mcp import __version__
from finereport_mcp.config import Settings
from finereport_mcp.fvs import Board
from finereport_mcp.interactions import fr_inspect_fvs_events,fr_set_fvs_refresh
from finereport_mcp.storage import parse_xml
from finereport_mcp.template_diff import diff
from finereport_mcp.acceptance import fr_validate_formula


def inspect_fvs(path,counts):
    doc=Board(path)
    result=fr_inspect_fvs_events(path.name)
    widgets=[w for p in doc.pages for w in p["widgets"]]
    counts["fvs"]+=1
    counts["11.5_fvs"]+=int(doc.root.get("releaseVersion", "").startswith("11.5."))
    counts["multi_page_fvs"]+=int(len(doc.pages)>1)
    counts["widgets"]+=len(widgets)
    for key in ("events","triggers","actions","widgetEvents"):
        counts["with_"+key]+=int(any(w.get(key) for w in widgets))
    counts["with_any_event_field"]+=int(any(w.get(k) for w in widgets for k in ("events","triggers","actions","widgetEvents")))
    counts["with_executable_actions"]+=int(bool(result["counts"]))
    counts["actions_total"]+=sum(result["counts"].values())
    counts["events_total"]+=len(result["events"])
    counts["ec_files"]+=sum(n.endswith(".ec") for n in doc.names)
    counts["tables"]+=len(result["tables"])
    counts["ec_read_only"]+=sum(r.get("read_only",False) and str(r["entry"]).endswith(".ec")
                                 for r in result["tables"] if "entry" in r)
    counts["unparsed_tables"]+=sum("entry" not in r for r in result["tables"])
    counts["event_edges"]+=len(result["references"])
    if any(w.get("actions") or w.get("widgetEvents") for w in widgets):
        target=path.with_name("refresh-"+path.name)
        updated=fr_set_fvs_refresh(path.name,True,16,output_viewlet=target.name)
        if not result["references_valid"]:
            assert updated["code"]=="F002" and not target.exists()
            counts["preexisting_F002"]+=1
        elif updated["ok"]:
            out=Board(target)
            assert out.store["refreshConfig"]["interval"]["value"]==16
            assert out.store["stories"]==doc.store["stories"]
            assert out.store.get("previewConfig")==doc.store.get("previewConfig")
            assert all(out.read(n)==doc.read(n) for n in doc.names if n not in ("editor.tpl","store.json"))
            counts["refresh_saved"]+=1
        else:
            assert not target.exists()
            review=updated.get("validation",{})
            assert review.get("structure_passed") and not (review["sql_passed"] and review["js_passed"])
            counts["refresh_preexisting_gate_blocked"]+=1


def inspect_cpt(path,counts):
    from finereport_mcp import print_tools as p
    tree=parse_xml(path.read_bytes())
    counts["cpt"]+=1
    counts["paper_nodes"]+=len(tree.findall("Report/ReportAttrSet/ReportSettings/PaperSetting"))
    counts["header_nodes"]+=len(tree.findall("Report/ReportAttrSet/Header"))
    counts["footer_nodes"]+=len(tree.findall("Report/ReportAttrSet/Footer"))
    if tree.find("WatermarkAttr") is not None:
        counts["watermark_nodes"]+=1
    if tree.find("Report") is None:
        counts["no_report"]+=1
        return
    for fn,key in ((p.fr_set_print_settings,"settings"),(p.fr_set_header_footer,"header"),
                   (p.fr_set_watermark,"watermark")):
        result=fn(path.name)
        assert result["ok"] and key in result and "output_viewlet" not in result
    counts["print_inspected"]+=1


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--only",choices=["cpt","fvs","all"],default="all")
    cli.add_argument("--semantic",action="store_true",help="also check normalized self-diff and scan formula locations")
    args=cli.parse_args()
    selection=args.only
    base=Settings.load().reportlets_dir
    if not base or not base.is_dir():
        raise SystemExit("real_samples=not_verified")
    base=base.resolve()
    counts,errors=Counter(),Counter()
    inputs={}
    with tempfile.TemporaryDirectory(prefix="fr-delivery-") as tmp:
        dst=Path(tmp)
        assert not dst.resolve().is_relative_to(base)
        os.environ.update(FR_HOME=tmp,FR_REPORTLETS_DIR=tmp,FR_BASE_URL="offline://not-authorized",
                          FR_MCP_ENV_FILE=str(dst/"no.env"))
        assert Settings.load().reportlets_dir.resolve()==dst.resolve()
        for src in sorted(base.rglob("*")):
            ext=src.suffix.lower()
            if ext not in (".cpt",".fvs") or selection not in ("all",ext[1:]) or not src.is_file():
                continue
            if not src.resolve().is_relative_to(base):
                errors["outside_root"]+=1
                continue
            raw=src.read_bytes()
            inputs[src]=sha256(raw).digest()
            path=dst/(str(len(inputs))+ext)
            with path.open("xb") as f:
                f.write(raw)
            try:
                (inspect_fvs if ext==".fvs" else inspect_cpt)(path,counts)
                if args.semantic:
                    report=diff(path.read_bytes(),path.read_bytes(),ext)
                    assert report["ok"] and not report["changes"] and not report["total"]
                    counts["unchanged_"+ext[1:]]+=1
                    formulas=fr_validate_formula(path.name)
                    assert formulas["status"] in ("formula_error","passed")
                    counts["formula_objects"]+=formulas["count"]
                    counts["formula_flags"]+=formulas["error_count"]
                    counts["templates_flagged"]+=int(not formulas["ok"])
                    for issue in formulas["issues"]:
                        counts["formula_"+issue["reason"]]+=1
                    if formulas["issues"]:
                        print("review",ext,inputs[src].hex()[:16],
                              [(i["coord"],i["reason"]) for i in formulas["issues"]],flush=True)
            except Exception as exc:
                frame=traceback.extract_tb(exc.__traceback__)[-1]
                errors[type(exc).__name__+"@"+Path(frame.filename).name+":"+str(frame.lineno)]+=1
            assert sha256(path.read_bytes()).digest()==inputs[src]
            if not len(inputs)%100:
                print("copies",len(inputs),"errors",sum(errors.values()),flush=True)
        assert not list(dst.glob(".fr-*"))
    counts["changed_originals"]=sum(sha256(p.read_bytes()).digest()!=v for p,v in inputs.items())
    print(json.dumps(dict(version=__version__,counts=counts,errors=errors,
          corpus_hash=sha256(b"".join(sorted(inputs.values()))).hexdigest(),samples=len(inputs),
          preview="not_verified",business_sql=False,writeback=False),sort_keys=True))
    assert inputs and not errors and not counts["changed_originals"] and not counts["unparsed_tables"]


if __name__=="__main__":
    main()
