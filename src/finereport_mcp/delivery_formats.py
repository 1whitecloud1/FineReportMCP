"""Bounded structural validation of an export, independent of HTTP/status or its filename."""
from __future__ import annotations

import csv
from io import BytesIO, StringIO
import re
from zipfile import ZipFile

from openpyxl import load_workbook
from PIL import Image

from .storage import parse_xml

MAX_BYTES=32*1024*1024
MAX_PIXELS=24_000_000
MAX_CELLS=500_000
FORMULA_ERROR=re.compile(r"^#(?:REF!|DIV/0!|VALUE!|NAME\?|NUM!|NULL!|N/A|SPILL!|CALC!|ERROR!)$",re.I)
MIME={
    "xlsx":{"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet","application/vnd.ms-excel"},
    "docx":{"application/vnd.openxmlformats-officedocument.wordprocessingml.document","application/msword"},
    "pdf":{"application/pdf"},
    "csv":{"text/csv","application/csv","application/vnd.ms-excel"},
    "png":{"image/png"},"jpg":{"image/jpeg"},
}


def _require(ok):
    if not ok:
        raise ValueError("文件组成或数据不满足交付要求")


def _archive(raw,main):
    _require(raw.startswith(b"PK\x03\x04"))
    with ZipFile(BytesIO(raw)) as z:
        names=z.namelist()
        _require(len(names)<=2048 and len(names)==len(set(names)))
        _require({"[Content_Types].xml","_rels/.rels",main}<=set(names))
        _require(sum(n.file_size for n in z.infolist())<=96*1024*1024)
        _require(all(not n.startswith(("/","\\")) and ".." not in n.split("/") and
                     "\\" not in n and not n.lower().endswith(("vbaproject.bin",".exe")) for n in names))
        _require(z.testzip() is None)
        types=parse_xml(z.read("[Content_Types].xml"))
        kind={"word/document.xml":"wordprocessingml.document","xl/workbook.xml":"spreadsheetml.sheet"}[main]
        expected="application/vnd.openxmlformats-officedocument."+kind+".main+xml"
        _require([t.get("ContentType") for t in types if t.get("PartName")=="/"+main]==[expected])
        rels=parse_xml(z.read("_rels/.rels"))
        offices=[t for t in rels if t.get("Type","").endswith("/officeDocument")]
        _require(len(offices)==1 and offices[0].get("Target","").lstrip("/")==main
                 and offices[0].get("TargetMode")!="External")
        for name in names:
            if name.endswith(".rels"):
                rels=parse_xml(z.read(name))
                _require(not any(t.get("TargetMode")=="External" and not t.get("Type","").endswith("/hyperlink")
                                 for t in rels))
        return parse_xml(z.read(main))


def _table(rows):
    header=None
    count=0
    cells=0
    width=0
    for i,row in enumerate(rows):
        cells+=len(row)
        _require(i<100000 and len(row)<=4096 and cells<=MAX_CELLS)
        values=[str(v).strip() for v in row if v is not None and str(v).strip()]
        if not values:
            continue
        _require(not any(FORMULA_ERROR.fullmatch(v) for v in values))
        if header is None:
            header=values
            width=len(row)
        else:
            count+=1
    _require(header and count)
    return dict(columns=width,non_empty_headers=len(header),data_rows=count,cells_examined=cells)


def _excel(raw):
    _archive(raw,"xl/workbook.xml")
    book=load_workbook(BytesIO(raw),read_only=True,data_only=True,keep_links=False)
    try:
        _require(1<=len(book.worksheets)<=64)
        stats=[]
        budget=MAX_CELLS
        for sheet in book.worksheets:
            _require((sheet.max_row or 0)<=100000 and (sheet.max_column or 0)<=4096
                     and (sheet.max_row or 0)*(sheet.max_column or 0)<=budget)
            # Do not trust an incorrect A1:A1 dimension supplied by the exporter.
            sheet.reset_dimensions()
            summary=_table(sheet.iter_rows(values_only=True))
            budget-=summary["cells_examined"]
            _require(budget>=0)
            stats.append(summary)
        return dict(worksheets=stats,worksheet_count=len(stats))
    finally:
        book.close()


def _csv(raw):
    _require(b"\x00" not in raw)
    try:
        text=raw.decode("utf-8-sig")
        encoding="utf-8"
    except UnicodeDecodeError:
        text=raw.decode("gb18030")
        encoding="gb18030"
    _require(not text.lstrip().startswith(("<","{","[")))
    def records():
        width=None
        for row in csv.reader(StringIO(text,newline=""),strict=True):
            if not row:
                continue
            if width is None:
                width=len(row)
            _require(len(row)==width)
            yield row
    return dict(encoding=encoding,**_table(records()))


def _word(raw):
    root=_archive(raw,"word/document.xml")
    ns="{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    _require(root.tag==ns+"document" and root.find(ns+"body") is not None)
    paragraphs=len(root.findall(".//"+ns+"p"))
    _require(paragraphs>0 and any((n.text or "").strip() for n in root.iter(ns+"t")))
    return dict(paragraphs=paragraphs)


def _pdf(raw):
    """Read classic xref and follow actual page-tree pointers; never count tokens in streams."""
    _require(re.match(rb"%PDF-\d\.\d",raw))
    end=re.search(rb"startxref\s+(\d+)\s+%%EOF\s*\Z",raw[-2048:])
    _require(end)
    index=int(end[1])
    _require(0<index<len(raw) and raw[index:index+4]==b"xref")
    trailer_at=raw.find(b"trailer",index)
    _require(trailer_at>index)
    lines=iter(raw[index+4:trailer_at].strip().splitlines())
    offsets={}
    for line in lines:
        start,number=map(int,line.split())
        _require(0<=start and 0<number<=100000 and len(offsets)+number<=100001)
        for i in range(start,start+number):
            entry=next(lines).split()
            _require(len(entry)==3 and entry[2] in (b"n",b"f"))
            if entry[2]==b"n":
                ref=(i,int(entry[1]))
                _require(ref not in offsets and 0<int(entry[0])<index)
                offsets[ref]=int(entry[0])
    trailer=raw[trailer_at:]
    _require(b"/Encrypt" not in trailer and b"/Prev" not in trailer)
    def field(obj,key):
        m=re.search(rb"/"+key+rb"\s+(\d+)\s+(\d+)\s+R\b",obj)
        _require(m)
        return int(m[1]),int(m[2])
    def read(ref):
        pos=offsets[ref]
        head=re.match(rb"(\d+)\s+(\d+)\s+obj\b",raw[pos:pos+100])
        _require(head and (int(head[1]),int(head[2]))==ref)
        stop=raw.find(b"endobj",pos,min(index,pos+1024*1024))
        _require(stop>pos and raw.find(b"stream",pos,stop)<0)
        return raw[pos:stop]
    catalog=read(field(trailer,b"Root"))
    _require(re.search(rb"/Type\s*/Catalog\b",catalog))
    seen=set()
    def visit(ref,depth,parent=None):
        _require(depth<48 and len(seen)<20000 and ref not in seen)
        seen.add(ref)
        obj=read(ref)
        if parent is not None:
            _require(field(obj,b"Parent")==parent)
        if re.search(rb"/Type\s*/Page\b",obj):
            _require(parent is not None)
            return 1
        kids=re.search(rb"/Kids\s*\[(.*?)\]",obj,re.S)
        count=re.search(rb"/Count\s+(\d+)\b",obj)
        _require(kids and count and re.search(rb"/Type\s*/Pages\b",obj))
        refs=re.findall(rb"(\d+)\s+(\d+)\s+R\b",kids[1])
        _require(refs and not re.sub(rb"\d+\s+\d+\s+R\b",b"",kids[1]).strip())
        total=sum(visit((int(a),int(b)),depth+1,ref) for a,b in refs)
        _require(total==int(count[1]))
        return total
    return dict(pages=visit(field(catalog,b"Pages"),0),reader="classic-xref")


def image_info(raw,fmt=None):
    with Image.open(BytesIO(raw),formats=["PNG","JPEG"]) as image:
        w,h=image.size
        kind=image.format
        _require(0<w*h<=MAX_PIXELS and getattr(image,"n_frames",1)==1)
        if fmt:
            _require(kind=={"png":"PNG","jpg":"JPEG"}[fmt])
        image.verify()
    with Image.open(BytesIO(raw),formats=["PNG","JPEG"]) as image:
        image.load()
        return dict(width=w,height=h,mode=image.mode,image_format=kind)


def validate(fmt,content_type,raw):
    _require(0<len(raw)<=MAX_BYTES and fmt in MIME)
    mime=content_type.partition(";")[0].lower().strip()
    _require(mime in MIME[fmt] or mime=="application/octet-stream" and fmt!="csv")
    if fmt in ("png","jpg"):
        return image_info(raw,fmt)
    return {"xlsx":_excel,"pdf":_pdf,"docx":_word,"csv":_csv}[fmt](raw)