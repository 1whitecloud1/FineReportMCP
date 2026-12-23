"""Opt-in local CPT replacement. Normal publish() remains create-only."""
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .column_tools import _validate_candidate
from .config import resolve_viewlet_path
from .cpt_changes import source
from .deployment import home, transaction
from .publication import checkpoint
from .storage import parse_xml
from .writeback_audit import risks


def _digest(raw):
    return sha256(raw).hexdigest()


def _atomic(path,raw,before=None):
    with NamedTemporaryFile(dir=path.parent,delete=False,prefix=".fr-") as handle:
        tmp=Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        checkpoint()
        if before:
            before()
            os.replace(tmp,path)
        else:
            os.link(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def fr_version_cpt(viewlet: str, action: str, candidate: str | None=None,
                   backup_id: str | None=None, dry_run: bool=True,
                   expected_target_sha256: str | None=None, expected_candidate_sha256: str | None=None,
                   confirm: bool=False) -> dict:
    """仅经用户明确授权才能替换已有本地 CPT。action=list 列备份，replace 传另存的 candidate，rollback 传该目标的 backup_id。默认只预检。执行时传 dry_run=false、confirm=true、预检的两项 expected_* 哈希。先备份旧版，恢复也会备份当前版。绝不发布平台。"""
    def block(code,reason):
        return dict(ok=False,status="blocked",code=code,error=reason)
    try:
        cfg,target,old,_,meta=source(viewlet)
        base=cfg.reportlets_dir.resolve()
        def direct(name,path):
            return (not Path(name).is_absolute() and '..' not in Path(name).parts
                    and base/name==path and not path.is_symlink() and path.stat().st_nlink==1)
        if not direct(viewlet,target):
            return block('P001','只能操作模板根目录下的普通文件，禁止链接或路径别名')
        versions=home()/"template-backups"/_digest(os.path.normcase(str(target)).encode())
        if versions.resolve()!=versions or versions.is_relative_to(base):
            return block('P001','备份目录不能与模板目录重叠或指向链接')
        if action=='list':
            return dict(ok=True,**meta,backups=sorted(p.stem for p in versions.glob("*.bak")
                        if re.fullmatch('[0-9a-f]{64}',p.stem) and p.is_file() and not p.is_symlink()))
        if action=='replace' and candidate and backup_id is None:
            _,src,new,root,_=source(candidate)
            if target==src or not direct(candidate,src):
                return block('P001','请使用独立的 CPT 候选稿')
            from .chart_model import resource_conflicts
            if resource_conflicts(root,cfg,src,target):
                return block('C002','目标位置缺少关联资源')
            if any(f['level']=='FAIL' for f in risks(root)) or not _validate_candidate(root,target,cfg)[1]['passed']:
                return block('W001','候选稿检查未通过，请先运行 fr_validate_template 和 fr_audit_writeback')
        elif action=='rollback' and not candidate and re.fullmatch('[0-9a-f]{64}',backup_id or ''):
            src=versions/(backup_id+'.bak')
            if src.is_symlink() or not src.is_file():
                return block('P001','仅可回滚到此目标的已有备份')
            new=src.read_bytes()
            if _digest(new)!=backup_id or parse_xml(new).tag!='WorkBook':
                return block('P002','备份损坏')
        else:
            return block('P001','replace 传 candidate，rollback 传 backup_id，list 查询历史')
        left,right=_digest(old),_digest(new)
        if left==right:
            return block('P004','文件内容相同，无需替换')
        receipt=dict(action=action,expected_target_sha256=left,expected_candidate_sha256=right,
                     target_viewlet=meta["source_viewlet"],dry_run=dry_run)
        if dry_run is True:
            return dict(ok=True,status='preview',**receipt)
        if dry_run is not False or confirm is not True or (expected_target_sha256,expected_candidate_sha256)!=(left,right):
            return block('P002','需要明确授权 confirm=true，并回传预检的目标与候选两项哈希')
        def unchanged():
            if (not direct(viewlet,target) or resolve_viewlet_path(viewlet,cfg,must_exist=True)!=target
                    or target.read_bytes()!=old or src.is_symlink() or src.read_bytes()!=new):
                raise ValueError('版本已改变')
        with transaction(home()):
            unchanged()
            versions.mkdir(parents=True,exist_ok=True)
            backup=versions/(left+'.bak')
            if not backup.exists():
                _atomic(backup,old)
            if backup.is_symlink() or backup.read_bytes()!=old:
                return block('P002','原版备份校验失败')
            _atomic(target,new,unchanged)
        return dict(ok=True,status="replaced",backup_id=left,**receipt)
    except (OSError,ValueError,TypeError):
        return block('P002','请核对文件、版本、备份及占用状态，重新预检')
