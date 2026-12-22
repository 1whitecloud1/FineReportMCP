"""Read-only integrity and parity checks on the local release bundle. Emits no user settings."""
from __future__ import annotations

import argparse
from email.parser import BytesParser
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile

from build_candidate import ROOT, files, __version__


def verify(folder, check_sums=False):
    if folder.resolve() != folder.absolute() or not folder.is_dir():
        raise ValueError("expected a single local release directory")
    source = folder / f"finereport-mcp-{__version__}-source.zip"
    wheel = folder / f"finereport_mcp-{__version__}-py3-none-any.whl"
    exe = folder / "FineReport-MCP.exe"
    expected = {p.relative_to(ROOT).as_posix(): p for p in files()}
    with ZipFile(source) as z:
        assert not z.testzip() and sorted(expected) == sorted(z.namelist())
        for name, path in expected.items():
            assert path.resolve() == path and z.read(name) == path.read_bytes(), name
            assert not name.lower().endswith((".db", ".sqlite", ".fvs", ".cpt", ".frm", ".env", ".log"))
        sample = z.read(".env.example").decode("utf-8-sig")
        assert not re.search(r"(?im)^\s*#?\s*FR_\w*(?:PASSWORD|COOKIE|TOKEN|DSN)[ \t]*=[ \t]*[^\s#]", sample)
        info = json.loads(z.read("src/finereport_mcp/api_contract.json"))
        assert info["version"] == __version__ and info["schema_version"] == "1.0.0"
        assert not info["platform_write"] and len(info["tools"]) == 179 and len(info["resources"]) == 5
        assert [n for n in z.namelist() if n.lower().endswith(".md")] == ["README.md"]
        assert not any(n.startswith("tests/") for n in z.namelist())
        readme = z.read("README.md").decode("utf8")
        assert "](src/finereport_mcp/api_contract.json)" in readme
        assert all(re.fullmatch(r"fr_\w+", name) for name in info["tools"])
        assert len(set(info["resources"])) == 5
        assert all(uri.startswith("finereport://") for uri in info["resources"])
        assert all("schema_version" in row["output_fields"] for row in info["tools"].values())
        assert sum(row["legacy"] for row in info["tools"].values()) == 49
        print("PASS source", len(expected), "allowlisted inputs; catalog contains 179 tools, 5 resources")

    runtime = {name[4:]: p for name, p in expected.items() if name.startswith("src/")}
    native = {name.split("/")[-1]: p for name, p in expected.items() if name.endswith(".java")}
    with ZipFile(wheel) as z:
        assert not z.testzip() and len(set(z.namelist())) == len(z.namelist())
        assert sorted(runtime) == sorted(k for k in z.namelist() if k.startswith("finereport_mcp/"))
        for name, path in runtime.items():
            assert z.read(name) == path.read_bytes(), name
        for name, path in native.items():
            match, = [k for k in z.namelist() if k.endswith("/native/" + name)]
            assert z.read(match) == path.read_bytes(), name
        meta, = [k for k in z.namelist() if k.endswith(".dist-info/METADATA")]
        assert BytesParser().parsebytes(z.read(meta))["Version"] == __version__
        print("PASS wheel", len(runtime), "runtime files and", len(native), "native readers")
    with exe.open("rb") as stream:
        assert stream.read(2) == b"MZ"
        stream.seek(60)
        header = int.from_bytes(stream.read(4), "little")
        stream.seek(header)
        assert stream.read(4) == b"PE\0\0"
    digests = {}
    for path in (source, wheel, exe):
        assert path.resolve() == path.absolute()
        digest = sha256(path.read_bytes()).hexdigest()
        digests[path.name] = digest
        print(path.name, path.stat().st_size, digest)
    if check_sums:
        data = (folder / "SHA256SUMS").read_text("utf8").splitlines()
        assert sorted(data) == sorted(f"{h}  {k}" for k, h in digests.items())
        print("PASS SHA256SUMS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check-sums", action="store_true")
    args = parser.parse_args()
    verify(args.folder, args.check_sums)
