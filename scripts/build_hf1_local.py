"""Produce the verified local-source delivery without rebuilding or replacing the existing service."""
from hashlib import sha256
from zipfile import ZipFile, ZIP_DEFLATED

from build_candidate import ROOT, __version__, export, files


def main():
    dist=ROOT/'dist'
    prior=dist/'v1-0-0-hf1'
    target=dist/'v1-0-0-hf1-local'
    wheel=prior/f'finereport_mcp-{__version__}-py3-none-any.whl'
    if wheel.resolve()!=wheel or target.resolve()!=target or target.exists():
        raise ValueError('no linked input or existing output')
    sources={p.relative_to(ROOT).as_posix():p for p in files()}
    for name in ('run_local_hf1.cmd','scripts/smoke_param_compat.py','scripts/verify_param_returns.py',
                 'scripts/verify_native_structure.py','scripts/CheckNativeParamReturns.java',
                 'tests/test_param_paper_compat.py','tests/test_structure_tools.py'):
        sources[name]=ROOT/name
    assert all(f.resolve()==f and f.is_file() for f in sources.values())
    assert all(not name.lower().endswith(('.cpt','.frm','.fvs','.env','.sqlite','.log')) for name in sources)
    # Only deliver the tested wheel if every runtime byte still agrees with the edited source.
    with ZipFile(wheel) as package:
        assert not package.testzip()
        included={n[4:]:p for n,p in sources.items() if n.startswith('src/')}
        assert set(included)=={n for n in package.namelist() if n.startswith('finereport_mcp/')}
        for name,src in included.items():
            assert src.read_bytes()==package.read(name),name
    target.mkdir(exist_ok=False)
    export(wheel,target/wheel.name)
    src=target/'FineReport-MCP-hf1-source.zip'
    with ZipFile(src,'x',ZIP_DEFLATED) as out:
        for name,path in sorted(sources.items()):
            out.write(path,name)
    with ZipFile(src) as check:
        assert not check.testzip() and set(check.namelist())==set(sources)
        for name,file in sources.items():
            assert check.read(name)==file.read_bytes(),name
    hashes=target/'SHA256SUMS'
    with hashes.open('x',encoding='ascii',newline='\n') as f:
        for path in (src,target/wheel.name):
            print(sha256(path.read_bytes()).hexdigest()+'  '+path.name,file=f)
    for line in hashes.read_text('ascii').splitlines():
        h,name=line.split('  ')
        assert h==sha256((target/name).read_bytes()).hexdigest()
        print('PASS',name,h)
    print('Verified',len(sources),'inputs and',len(included),'runtime files')


if __name__=='__main__':
    main()
