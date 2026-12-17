"""Offline export endpoint, batch rollback, and native-format print editing."""
from io import BytesIO
from zipfile import ZipFile
from pathlib import Path
import pytest
from openpyxl import Workbook
from PIL import Image
from finereport_mcp import exports as api, print_tools as settings
from finereport_mcp import preview_client
from finereport_mcp.storage import parse_xml


@pytest.fixture
def env(tmp_path,monkeypatch):
    root=tmp_path/"templates"
    root.mkdir()
    target=tmp_path/"out"
    target.mkdir()
    for k,v in {"FR_REPORTLETS_DIR":root,"FR_MCP_ENV_FILE":tmp_path/"none","FR_EXPORT_DIR":target,
                "FR_BASE_URL":"http://127.0.0.1:8075/webroot/decision","FR_EXPORT_PARAMETERS":"area"}.items():
        monkeypatch.setenv(k,str(v))
    (root/"input.cpt").write_bytes(b'<WorkBook><Report name="One"><CellElementList/><ReportAttrSet><ReportSettings>'
          b'<PaperSetting><Other keep="yes"/></PaperSetting></ReportSettings></ReportAttrSet></Report>'
          b'<Report name="Two"><CellElementList/></Report><Keep/></WorkBook>')
    from finereport_mcp.fvs_io import blank
    (root/"board.fvs").write_bytes(blank("demo",1024,780,"test").raw)
    return root,target


def respond(monkeypatch,typ,payload,status=200):
    def fake(cfg,query,timeout):
        return status,typ,payload
    monkeypatch.setattr(preview_client,"fetch_delivery",fake)


def excel(empty=False):
    out=BytesIO()
    book=Workbook()
    book.active.append(["Region","Sales"])
    if not empty:
        book.active.append(["A",15])
    book.save(out)
    return out.getvalue()


def image(fmt):
    out=BytesIO()
    Image.new("RGB",(80,32),"blue").save(out,fmt)
    return out.getvalue()


def docx():
    out=BytesIO()
    with ZipFile(out,"w") as z:
        z.writestr("[Content_Types].xml",'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml",'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>hello</w:t></w:r></w:p></w:body></w:document>')
        z.writestr("_rels/.rels",'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    return out.getvalue()


@pytest.mark.parametrize("command,fmt,typ,data,key",[
    ("fr_export_excel","xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",excel(),"worksheets"),
    ("fr_export_pdf","pdf","application/pdf",image("PDF"),"pages"),
    ("fr_export_image","png","image/png",image("PNG"),"width"),
    ("fr_export_word","docx","application/vnd.openxmlformats-officedocument.wordprocessingml.document",docx(),"paragraphs"),
])
def test_deliver_verified_bytes(env,monkeypatch,command,fmt,typ,data,key):
    _,target=env
    respond(monkeypatch,typ,data)
    r=getattr(api,command)("input.cpt","交付."+fmt,params={"area":"East"})
    assert r["ok"] and r["status"]=="passed" and r["summary"][key]
    from hashlib import sha256
    assert r["source_sha256"] == r["baseline_sha256"] == sha256((env[0] / "input.cpt").read_bytes()).hexdigest()
    assert Path(r["path"]).is_absolute() and Path(r["path"]).read_bytes()==data and r["size"]==len(data)
    assert not getattr(api,command)("input.cpt","交付."+fmt)["ok"]
    assert (target/("交付."+fmt)).read_bytes()==data


@pytest.mark.parametrize("typ,body,status,login",[
    ("text/html",b"<html><title>Login</title><input type=password></html>",200,True),
    ("text/html",b"Forbidden",403,True),("text/plain",b"",401,True),
    ("application/json",b'{"errorCode":401,"message":"login required"}',200,True),
    ("text/csv",b"<html>login</html>",200,True),("text/csv",b"",200,False),
    ("text/csv",b"error",500,False),("text/csv",b"one,two\n",200,False),
    ("text/html",b"one,two\nx,1\n",200,False),("text/csv",b"a,b\nx,#REF!\n",200,False),
    ("text/csv",b"{}",200,False),("application/json",b'{"message":"error"}',200,False),
])
def test_refuse_wrong_or_expired_responses(env,monkeypatch,typ,body,status,login):
    _,target=env
    respond(monkeypatch,typ,body,status)
    r=api.fr_export_report("input.cpt","csv","test.csv")
    assert not r["ok"] and bool(r.get("requires_login"))==login and not list(target.iterdir()),r


@pytest.mark.parametrize("format,typ,bad",[("xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",excel(True)),
    ("pdf","application/pdf",b"%PDF-1.4\n%%EOF"),("pdf","application/pdf",image("PDF")[:-16]),
    ("docx","application/zip",b"PK"),("png","image/png",image("JPEG")),("png","image/png",image("PNG")[:34])])
def test_corrupt_artifacts_never_saved(env,monkeypatch,format,typ,bad):
    respond(monkeypatch,typ,bad)
    r=api.fr_export_report("input.cpt",format,"a."+format)
    assert not r["ok"] and not list(env[1].iterdir())


def test_params_and_batch_guards(env,monkeypatch):
    _,dst=env
    calls=[]
    def fake(cfg,query,timeout):
        calls.append(query)
        return 200,"text/csv; charset=utf-8",b"area,value\nEast,2\n"
    monkeypatch.setattr(preview_client,"fetch_delivery",fake)
    for name in ("../bad.csv","C:/bad.csv","a.cpt","CON.csv"):
        assert not api.fr_export_report("input.cpt","csv",name)["ok"]
    for key in ("op","access_token","new","format","password"):
        result=api.fr_export_report("input.cpt","csv","x.csv",params={key:"do-not-show"})
        assert not result["ok"] and "do-not-show" not in repr(result)
    assert not api.fr_export_excel("board.fvs","xx.xlsx")["ok"] and not calls
    jobs=[dict(viewlet="input.cpt",format="csv",output_file="a.csv",params={"area":"West"}),
          dict(viewlet="input.cpt",format="pdf",output_file="b.pdf")]
    assert not api.fr_batch_export(jobs)["ok"] and not list(dst.iterdir())
    assert api.fr_batch_export(jobs[:1])["ok"] and calls[-1]["area"]=="West"
    assert (dst/"a.csv").read_bytes().startswith(b"area")


def test_print_options_copies_and_unknown_nodes(env):
    root,_=env
    original=(root/"input.cpt").read_bytes()
    r=settings.fr_set_print_settings("input.cpt",orientation="landscape",paper="A4",margins_mm={"left":10})
    assert r["ok"],r
    x=r["output_viewlet"]
    s=settings.fr_set_print_settings(x)["settings"]
    assert s["orientation"]=="landscape" and s["margins_mm"]["left"]==10
    assert not settings.fr_set_print_settings(x,margins_mm={"left":400})["ok"]
    h=settings.fr_set_header_footer(x,header={"center":"标题"},footer={"left":"保密"})
    assert h["ok"],h
    y=h["output_viewlet"]
    assert settings.fr_set_header_footer(y)["header"]["center"]["text"]=="标题"
    r=settings.fr_set_watermark(y,text="测试",enabled=True,color="#223344",font_size=18)
    assert r["ok"],r
    z=r["output_viewlet"]
    assert settings.fr_set_watermark(z)["watermark"]["text"]=="测试"
    tree=parse_xml((root/z).read_bytes())
    assert tree.find("Report/ReportAttrSet/ReportSettings/PaperSetting/Other").get("keep")=="yes"
    assert tree.find("Report[@name='Two']/ReportAttrSet") is None and tree.find("Keep") is not None
    assert original==(root/"input.cpt").read_bytes()
    assert not settings.fr_set_header_footer(y,header={"left":"=A1"})["ok"]
    assert not settings.fr_set_watermark(y,text="拒绝覆盖",output_viewlet=z)["ok"]


def test_failed_final_link_rolls_back_only_owned_output(env,monkeypatch):
    """A target created during staging must survive; own prior attachment is rolled back."""
    _,dest=env
    respond(monkeypatch,"text/csv",b"x,y\nA,1\n")
    original=api.os.link
    def publish(src,dst):
        if dst.name=="b.csv":
            with dst.open("xb") as fh:
                fh.write(b"owner")
        original(src,dst)
    monkeypatch.setattr(api.os,"link",publish)
    jobs=[dict(viewlet="input.cpt",format="csv",output_file=k) for k in ("a.csv","b.csv")]
    assert not api.fr_batch_export(jobs)["ok"]
    assert [p.name for p in dest.iterdir()]==["b.csv"] and (dest/"b.csv").read_bytes()==b"owner"


def test_mismatched_word_package_and_nonfinite_values(env,monkeypatch):
    _,dest=env
    data=BytesIO()
    with ZipFile(BytesIO(docx())) as z,ZipFile(data,"w") as bad:
        for entry in z.namelist():
            part=z.read(entry)
            if entry=="[Content_Types].xml":
                part=part.replace(b"wordprocessingml.document.main",b"spreadsheetml.sheet.main")
            bad.writestr(entry,part)
    respond(monkeypatch,"application/vnd.openxmlformats-officedocument.wordprocessingml.document",data.getvalue())
    assert not api.fr_export_word("input.cpt","a.docx")["ok"]
    def unexpected(*args):
        pytest.fail("invalid parameter should not reach the network")
    monkeypatch.setattr(preview_client,"fetch_delivery",unexpected)
    assert not api.fr_export_report("input.cpt","csv","b.csv",params={"area":float("inf")})["ok"]
    assert not list(dest.iterdir())


def test_delivery_and_formula_preview_apply_existing_gate_first(env,monkeypatch):
    from finereport_mcp.acceptance import fr_validate_formula
    root,target=env
    (root/"review.cpt").write_bytes(
        b'<WorkBook><TableDataMap><TableData name="sales" class="com.fr.data.impl.DBTableData">'
        b'<Query>SELECT * FROM sales</Query></TableData></TableDataMap>'
        b'<Report name="Test"><CellElementList/></Report></WorkBook>')
    def no_service(*a,**kw):
        pytest.fail("must not call an HTTP service before static checks pass")
    monkeypatch.setattr(preview_client,"preview_check",no_service)
    monkeypatch.setattr(preview_client,"fetch_delivery",no_service)
    assert not api.fr_export_report("review.cpt","csv","bad.csv")["ok"]
    assert not fr_validate_formula("review.cpt",preview=True)["ok"]
    assert not list(target.iterdir())


def test_stale_export_refuses_entire_batch(env, monkeypatch):
    root, target = env
    def changed(*_):
        source = root / "input.cpt"
        source.write_bytes(source.read_bytes() + b"\n")
        return 200, "text/csv", b"region,amount\nA,100\n"
    monkeypatch.setattr(preview_client, "fetch_delivery", changed)
    result = api.fr_export_report("input.cpt", "csv", "changed.csv")
    assert not result["ok"] and result["code"] == "P002"
    assert not list(target.iterdir())


def test_capture_stages_checked_content_without_paths_in_filenames(env, monkeypatch):
    from hashlib import sha256
    from finereport_mcp.config import Settings
    root, dest = env
    monkeypatch.setattr(preview_client.tempfile, "tempdir", str(dest))
    png = BytesIO()
    Image.new("RGB", (4, 4), (0, 130, 80)).save(png, "PNG")
    source = root / "input.cpt"
    cfg = Settings.load()
    assert preview_client._publish_capture(png.getvalue(), cfg, source, source.name, "b"*64) is None
    assert not list(dest.iterdir())
    name = preview_client._publish_capture(png.getvalue(), cfg, source, source.name, sha256(source.read_bytes()).hexdigest())
    assert name.is_relative_to(dest) and name.read_bytes() == png.getvalue()
    assert list(name.parent.iterdir()) == [name]
    assert name.name == "preview.png"
