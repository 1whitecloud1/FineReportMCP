"""Native verification is explicit and limited to locally approved, hash-pinned templates."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import shutil
import sys
import subprocess
from tempfile import TemporaryDirectory

from .config import get_app_root
from .fvs import Board


def check(cfg,raw,ext):
    if sha256(raw).hexdigest() not in cfg.native_trusted_sha256:
        return "not_verified","digest_not_approved"
    if not cfg.fr_home or ext not in (".cpt",".fvs"):
        return "not_verified","reader_not_configured"
    java=cfg.fr_home/"jre/bin/java.exe"
    module=Path(__file__).resolve()
    if getattr(sys,"frozen",False):
        scripts=module.with_name("native")
    elif module.parent.parent.name=="src" and module.parent.parent.parent==get_app_root():
        scripts=get_app_root()/"scripts"
    else:
        scripts=Path(sys.prefix)/"share/finereport_mcp/native"
    javac=shutil.which("javac")
    lib=cfg.fr_home/"webapps/webroot/WEB-INF/lib"
    sources=[scripts/"CheckNativeStructure.java",scripts/"CheckNativeValidation.java"]
    if not javac or not java.is_file() or not lib.is_dir() or not all(p.is_file() for p in sources):
        return "not_verified","missing_native_components"
    try:
        with TemporaryDirectory(prefix="fr-approved-") as temp:
            folder=Path(temp)
            def stage(name,data):
                with (folder/name).open("xb") as f:
                    f.write(data)
            if ext==".cpt":
                stage("input.cpt",raw)
            else:
                board=Board(raw)
                stage("store.json",board.attr.get("store").encode())
            environment={k:v for k,v in os.environ.items() if k.upper() in
                         {"SYSTEMROOT","WINDIR","COMSPEC","PATH","PATHEXT","JAVA_HOME","LANG"}}
            environment.update(HOME=temp,TEMP=temp,TMP=temp,USERPROFILE=temp)
            opts=dict(cwd=temp,env=environment,stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=45)
            subprocess.run([javac,"--release","8","-proc:none","-encoding","UTF-8","-cp",str(lib/"*"),
                            "-d",temp,*map(str,sources)],**opts)
            cp=os.pathsep.join(map(str,[folder,lib/"*",cfg.fr_home/"lib/*",cfg.fr_home/"server/lib/servlet-api.jar"]))
            subprocess.run([str(java),"-Xmx256m","-Djava.awt.headless=true","-Dfile.encoding=UTF-8",
                            "-Duser.home="+temp,"-Djava.io.tmpdir="+temp,"-cp",cp,"CheckNativeValidation",ext],**opts)
            return "passed","workbook_read" if ext==".cpt" else "fr_json_only"
    except subprocess.TimeoutExpired:
        return "failed","reader_timeout"
    except subprocess.CalledProcessError as exc:
        if exc.returncode==73 and exc.cmd and exc.cmd[0]==str(java):
            return "not_verified","licensed_runtime_required"
        return "failed","reader_error"
    except OSError:
        return "failed","reader_error"
