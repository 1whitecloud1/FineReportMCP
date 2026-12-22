"""Per-user Windows releases. Never distribute config, reportlets or tutorial data."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from . import __version__

EXE = "FineReport-MCP.exe"
HOST = "ServiceHost.exe"
PACKAGE = Path(__file__).resolve().parent
ID = re.compile(r"\d+\.\d+\.\d+-[a-f0-9]{16}")


def home():
    return Path(os.getenv("FR_MCP_HOME") or Path.home()/".finereport-mcp").expanduser().resolve()


def digest(path):
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=1)
def build_info():
    manifest = PACKAGE/"api_contract.json"
    spec = json.loads(manifest.read_bytes())
    stamp = PACKAGE/"build.txt"
    if stamp.is_file():
        build = stamp.read_text(encoding="ascii")
    else:
        h = sha256()
        for p in sorted([manifest, *PACKAGE.rglob("*.py")]):
            h.update(p.relative_to(PACKAGE).as_posix().encode())
            h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        build = h.hexdigest()[:16]
    return dict(version=__version__, build=build, tools=len(spec["tools"]),
                resources=len(spec["resources"]), schema_version=spec["schema_version"])


def atomic(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path):
    return path.read_bytes() if path.exists() else b""


def inventory(folder):
    files = {}
    for p in sorted(folder.rglob("*")):
        if p.resolve() != p:
            raise ValueError("迁移目录含链接，请核对数据源")
        if p.is_file():
            files[p.relative_to(folder).as_posix()] = digest(p)
    return files


def index_status(folder):
    db = folder/"index.sqlite3"
    if not db.is_file():
        return {"indexed": 0, "available": False}
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)) as con:
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("索引完整性检查失败")
        n = con.execute("SELECT count(*) FROM articles").fetchone()[0]
        count = con.execute("SELECT count(*) FROM articles_fts").fetchone()[0]
        if n != count:
            raise ValueError("全文索引与文章数不一致")
        return dict(indexed=n, available=True, sha256=digest(db))


def initialize(root, source=None):
    root = root.resolve()
    for sub in ("bin", "versions", "config", "backups", "logs", "cache"):
        (root/sub).mkdir(exist_ok=True, parents=True)
    report = {}
    for name in ("knowledge", "imports"):
        dest = root/name
        origin = source/name if source else None
        if origin and origin.is_dir() and origin.resolve() != dest and not dest.exists():
            if origin.resolve() in dest.parents or origin.resolve() != origin:
                raise ValueError("迁移源和目标不能嵌套或使用链接")
            before = inventory(origin)
            with TemporaryDirectory(dir=root) as td:
                stage = Path(td)/name
                shutil.copytree(origin, stage)
                if before != inventory(stage) or before != inventory(origin):
                    raise ValueError("迁移文件校验失败")
                if name == "knowledge":
                    index_status(stage)
                stage.rename(dest)
            report[name] = len(before)
        dest.mkdir(exist_ok=True)
    env = root/"config/.env"
    if not env.exists():
        if source and not (source/".env").is_file():
            raise ValueError("找不到迁移源配置")
        data = (source/".env").read_bytes() if source else b"# FR_HOME=D:/FineReport_11.0\n"
        with env.open("xb") as out:
            out.write(data)
        if env.read_bytes() != data:
            raise ValueError("配置迁移校验失败")
    return dict(home=str(root), copied=report, index=index_status(root/"knowledge"))


def active(root):
    name = read(root/"active").decode("ascii").strip()
    if name and not ID.fullmatch(name):
        raise ValueError("无效的版本指针")
    return name


def launcher(root):
    return root/"bin/finereport-mcp.exe"


@contextmanager
def transaction(root):
    root.mkdir(parents=True, exist_ok=True)
    lock = root/"install.lock"
    with lock.open("xb"):
        pass
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def apply(changes):
    done = []
    try:
        for file, before, after in changes:
            if file.is_symlink() or read(file) != before:
                raise ValueError("配置在操作期间发生变化，已中止")
            if before == after:
                continue
            existed = file.exists()
            atomic(file, after)
            done.append((file,before,after,existed))
            if read(file) != after:
                raise ValueError("配置落盘校验失败")
    except BaseException:
        for file,before,after,existed in reversed(done):
            if read(file) == after:
                if existed:
                    atomic(file,before)
                else:
                    file.unlink()
        raise


def state(root):
    return json.loads(read(root/"deployment.json") or b'{"clients":{},"history":[]}')


def save(root, record, changes, action):
    meta = root/"deployment.json"
    changes.append((meta, read(meta), json.dumps(record, indent=2).encode()))
    apply(changes)
    entry = dict(time=datetime.now().isoformat(timespec="seconds"), action=action,
                 active=active(root), clients=sorted(record["clients"]))
    with (root/"logs/deploy.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry)+"\n")
    return entry


def prepare_host(directory):
    """Copy the standalone program's own unpacked dependencies into a fresh staging area."""
    payload = Path(sys._MEIPASS)
    if not getattr(sys, "frozen", False) or not (payload/HOST).is_file():
        raise ValueError("此命令仅限单文件发行包")
    if directory.resolve().parent.parent != home()/"versions" or directory.name != "release":
        raise ValueError("只能初始化安装暂存目录")
    if (directory/HOST).exists() or (directory/"_internal").exists():
        raise ValueError("运行目录已存在")
    shutil.copyfile(payload/HOST, directory/HOST)
    shutil.copytree(payload, directory/"_internal", ignore=shutil.ignore_patterns(HOST))
    files = inventory(directory/"_internal")
    files[HOST] = digest(directory/HOST)
    (directory/"runtime.json").write_text(json.dumps(files,sort_keys=True), encoding="utf8")


def check_host(folder):
    if not (folder/"runtime.json").is_file():
        return not (folder/HOST).exists()
    if not (folder/HOST).is_file():
        return False
    files = inventory(folder/"_internal")
    files[HOST] = digest(folder/HOST)
    return files == json.loads((folder/"runtime.json").read_bytes())


def probe(exe, root, stage=None):
    # Do not let a nested PyInstaller child reuse its parent's extraction directory.
    env = dict(os.environ, FR_MCP_HOME=str(root), PYINSTALLER_RESET_ENVIRONMENT="1")
    command = [str(exe), "probe"]
    if stage:
        command.extend(["--stage-runtime",str(stage)])
    result = subprocess.run(command, env=env, capture_output=True, timeout=180)
    if result.returncode:
        raise ValueError("候选程序启动自检未通过，请单独运行 probe")
    info = json.loads(result.stdout)
    if not ID.fullmatch(info["version"]+"-"+info["build"]):
        raise ValueError("无法识别程序版本")
    if info["tools"] < build_info()["tools"] or info["resources"] < build_info()["resources"]:
        raise ValueError("候选版本缺少既有工具或资源")
    return info


def install(root, candidate, clients, expected=None):
    from .client_config import paths, bind
    with transaction(root):
        initialize(root)
        full = digest(candidate)
        if expected and full != expected.lower():
            raise ValueError("安装包 SHA-256 不匹配")
        if getattr(sys,"frozen",False) and candidate.name == HOST:
            raise ValueError("升级需要完整的独立程序")
        info = probe(candidate, root)
        name = info["version"]+"-"+full[:16]
        directory = root/"versions"/name
        exe = directory/EXE
        if not directory.exists():
            with TemporaryDirectory(dir=root/"versions") as td:
                temp = Path(td)/"release"
                temp.mkdir()
                shutil.copyfile(candidate, temp/EXE)
                if digest(temp/EXE) != full:
                    raise ValueError("复制后发布包校验失败")
                if getattr(sys, "frozen", False):
                    if candidate == Path(sys.executable) and (Path(sys._MEIPASS)/HOST).is_file():
                        prepare_host(temp)
                    else:
                        probe(temp/EXE, root, temp)
                    if not check_host(temp) or probe(temp/HOST, root) != info:
                        raise ValueError("独立运行环境验证未通过")
                (temp/"sha256").write_text(full, encoding="ascii")
                temp.rename(directory)
        if digest(exe) != full or (directory/"sha256").read_text() != full or not check_host(directory):
            raise ValueError("已安装版本被更改")
        shim = launcher(root)
        if not shim.exists():
            source = PACKAGE/"launcher.exe"
            if not source.is_file():
                raise ValueError("请使用 Windows 发行版 EXE 执行首次安装")
            atomic(shim, source.read_bytes())
        elif (PACKAGE/"launcher.exe").is_file() and digest(shim) != digest(PACKAGE/"launcher.exe"):
            # A new compiler can change the PE timestamp. Keep the registered shim.
            if not (root/"deployment.json").is_file():
                raise ValueError("检测到未知启动器，已保留原文件")
        record = state(root)
        if record.get("shim", digest(shim)) != digest(shim):
            raise ValueError("启动器校验失败")
        record["shim"] = digest(shim)
        current = active(root)
        changes = [(root/"active", read(root/"active"), name.encode("ascii"))]
        if current and current != name:
            record["history"].append(current)
        registered = paths()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for client in clients:
            path = registered[client]
            if client == "dsh" and not path.parent.is_dir():
                raise ValueError("未发现 DSH desktop 配置目录")
            before = read(path)
            after = bind(client, before, shim)
            if before == after:
                continue
            if client in record["clients"]:
                raise ValueError("已有注册被修改，拒绝覆盖")
            backup = root/"backups"/stamp
            backup.mkdir(exist_ok=True)
            (backup/(client+".before")).write_bytes(before)
            (backup/(client+".after")).write_bytes(after)
            record["clients"][client] = stamp
            changes.append((path,before,after))
        return save(root, record, changes, "activate")


def revert(root, uninstall=False):
    from .client_config import paths, restore
    with transaction(root):
        record = state(root)
        current = active(root)
        if not current:
            raise ValueError("没有已激活的安装")
        changes = []
        if record["history"] and not uninstall:
            previous = record["history"].pop()
            if not ID.fullmatch(previous):
                raise ValueError("回退版本无效")
            exe = root/"versions"/previous/EXE
            if digest(exe) != (exe.parent/"sha256").read_text() or not check_host(exe.parent):
                raise ValueError("旧版本校验失败")
            probe(exe.parent/HOST if (exe.parent/HOST).is_file() else exe,root)
            changes.append((root/"active",read(root/"active"),previous.encode("ascii")))
        else:
            for client,stamp in record["clients"].items():
                if not re.fullmatch(r"\d{8}-\d{6}-\d{6}",stamp):
                    raise ValueError("备份编号无效")
                path = paths()[client]
                old = read(path)
                folder = root/"backups"/stamp
                restored = restore(client,old,(folder/(client+".before")).read_bytes(),
                                   (folder/(client+".after")).read_bytes())
                changes.append((path,old,restored))
            record["clients"] = {}
            if uninstall:
                record["history"] = []
                changes.append((root/"active",read(root/"active"),b""))
            elif not changes:
                raise ValueError("没有可回退的版本或客户端注册")
        entry = save(root, record, changes, "uninstall" if uninstall else "rollback")
        if uninstall:
            # The running launcher may be locked. Archive it without deleting user files.
            shim = launcher(root)
            if shim.exists() and digest(shim) == record.get("shim"):
                try:
                    shim.replace(root/"backups"/("launcher-"+datetime.now().strftime("%Y%m%d%H%M%S%f")+".exe"))
                except PermissionError:
                    entry["launcher_in_use"] = True
        return entry
