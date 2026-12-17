"""Verify actual FineReport XML codecs on synthetic content. No platform login, printing or preview."""
from verify_native_structure import run_reader
from finereport_mcp import print_tools as p, fvs_tools as f, interactions as events
from finereport_mcp.datasets import fr_create_dataset
from finereport_mcp.fvs import Board
from finereport_mcp.storage import parse_xml,dump_xml


def fixture(folder):
    def emit(name,data):
        with (folder/name).open("xb") as fh:
            fh.write(data)

    def output(result):
        assert result["ok"],result
        return result["output_viewlet"]

    emit("test.cpt",b'<WorkBook><Report name="Main"><CellElementList/></Report></WorkBook>')
    x=output(p.fr_set_print_settings("test.cpt",orientation="landscape",paper="A4",
                                    margins_mm=dict(left=10,right=10,top=12,bottom=12)))
    x=output(p.fr_set_header_footer(x,header={"center":"Header sample"},footer={"left":"Footer sample"}))
    x=output(p.fr_set_watermark(x,text="Review",enabled=True,color="#345678",font_size=18))
    root=parse_xml((folder/x).read_bytes())
    emit("paper.xml",dump_xml(root.find("Report/ReportAttrSet/ReportSettings/PaperSetting")))
    emit("water.xml",dump_xml(root.find("WatermarkAttr")))
    for key in ("Header","Footer"):
        elem=root.find(".//"+key+"/*/HFElement")
        data=dump_xml(elem)
        emit(key+".xml",data)

    x=output(f.fr_create_blank_fvs("link.fvs"))
    x=output(fr_create_dataset(x,"sales","embedded",dict(columns=["area",dict(name="amount",type="int")],
                                                     rows=[["East",3],["West",8]])))
    x=output(f.fr_add_fvs_widget(x,"table","Detail",dict(rows=[["Area","Sales"],["East",3]])))
    x=output(f.fr_add_fvs_widget(x,"chart","Source",dict(data=dict(dataset="sales",category="area",values=["amount"]))))
    x=output(events.fr_edit_fvs_table(x,"Detail",dataset="sales",columns=[{"field":"area"},{"field":"amount"}],
                                      style={"font_size":12,"bold":True},pagination=True))
    x=output(events.fr_set_fvs_linkage(x,"Source","Detail",{"area":"region"},filters={"area":"region"}))
    board=Board(folder/x)
    emit("detail.xml",board.read(next(n for n in board.names if n.endswith(".ec"))))
    emit("events.json",board.read("store.json"))


def approved_reader():
    """Exercise the public Java validation path without trusting any file from reportlets."""
    import os
    from pathlib import Path
    from hashlib import sha256
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    from finereport_mcp.config import Settings
    from finereport_mcp.acceptance import fr_validate_native
    home=Settings.load().fr_home
    if not home:
        raise SystemExit("native_reader=not_verified: missing FR_HOME")
    with TemporaryDirectory(prefix="fr-only-generated-") as tmp, patch.dict(os.environ, {
            "FR_HOME":str(home),"FR_REPORTLETS_DIR":tmp,"FR_MCP_ENV_FILE":str(Path(tmp)/"empty"),
            "FR_BASE_URL":"offline://not-authorized","FR_NATIVE_TRUSTED_SHA256":""}):
        cpt=Path(tmp)/"test.cpt"
        with cpt.open("xb") as output:
            output.write(b'<WorkBook xmlVersion="20211223"><Report name="Data" class="com.fr.report.worksheet.WorkSheet">'
                         b'<CellElementList><C c="0" r="0"><O>A</O></C></CellElementList></Report></WorkBook>')
        assert f.fr_create_blank_fvs("empty.fvs")["ok"]
        for path,scope in ((cpt,"workbook_read"),(Path(tmp)/"empty.fvs","fr_json_only")):
            digest=sha256(path.read_bytes()).hexdigest()
            assert fr_validate_native(path.name,native=True)["native_scope"]=="digest_not_approved"
            os.environ["FR_NATIVE_TRUSTED_SHA256"]=digest
            result=fr_validate_native(path.name,native=True)
            assert result["native"]=="passed" and result["native_scope"]==scope,result
            assert result["preview"]=="not_verified" and sha256(path.read_bytes()).hexdigest()==digest
            print("approved synthetic input:",scope,result["native"],flush=True)


if __name__=="__main__":
    approved_reader()
    run_reader(fixture,"CheckNativeDelivery")