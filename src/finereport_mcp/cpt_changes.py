"""Private CPT change plans: detached patches, one immutable input, one checked save-as."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from lxml import etree as XML

from .cell_io import boolean, named
from .chart_model import resource_conflicts
from .column_edits import OutsideRequest
from .column_tools import _validate_candidate
from .config import Settings, resolve_viewlet_path, to_viewlet_relpath
from .data_columns import canonical_xml
from .storage import parse_xml, publish
from .xml_engine import next_version_viewlet


class Conflict(ValueError):
    def __init__(self, code, reason, **details):
        super().__init__(reason)
        self.code, self.details = code, details


@dataclass(frozen=True)
class Replacement:
    parent: XML._Element
    old: XML._Element | None
    new: XML._Element
    description: dict


@dataclass(frozen=True)
class WorkbookEdit:
    """For structural operations that cannot be expressed as disjoint subtree replacements."""
    candidate: XML._Element
    allowed: frozenset[str]
    changes: list[dict]
    dependencies: tuple = ()

    def protected(self, root):
        return (root.tag, dict(root.attrib), root.text,
                [(XML.tostring(n, with_tail=True)) for n in root if n.tag not in self.allowed])


def _apply_patches(root, patches, changed):
    if not patches:
        raise ValueError('缺少待处理的配置')
    for p in patches:
        if p.new.getparent() is not None or p.parent.getroottree().getroot() is not root:
            raise OutsideRequest('补丁不属于当前工作簿')
        if p.old is not None:
            if p.old.getparent() is not p.parent or p.old.tag != p.new.tag:
                raise OutsideRequest('目标节点不唯一或已变更')
            p.new.tail = p.old.tail
            if canonical_xml(p.old) == canonical_xml(p.new):
                continue
            p.parent.replace(p.old, p.new)
        else:
            p.parent.append(p.new)
        changed.append(p.description)


def source(viewlet):
    cfg = Settings.load()
    src = resolve_viewlet_path(named(viewlet, '模板'), cfg, must_exist=True)
    if src.suffix.lower() != '.cpt':
        raise ValueError('仅支持 .cpt 模板')
    raw = src.read_bytes()
    root = parse_xml(raw)
    if root.tag != 'WorkBook':
        raise ValueError('缺少 WorkBook 根节点')
    meta = dict(source_viewlet=to_viewlet_relpath(src, cfg), source_sha256=sha256(raw).hexdigest())
    return cfg, src, raw, root, meta


def save(viewlet, output_viewlet, dry_run, expected_source_sha256, domain_code, prepare):
    """prepare may only return detached replacements. Never trust reserialized input as a baseline."""
    meta = dict(source_viewlet=viewlet, warnings=[], changed=[])

    def blocked(code, reason, **details):
        return dict(ok=False, status='blocked', code=code, error=str(reason), **meta, **details,
                    next_action='本次未输出模板。请核对源版本、请求范围和静态检查结果。')

    try:
        cfg, src, raw, root, identity = source(viewlet)
        meta.update(identity)
        if expected_source_sha256 is not None and identity['source_sha256'] != expected_source_sha256:
            return blocked('P002', '源版本与预检不一致')
        output = (next_version_viewlet(identity['source_viewlet'], cfg.reportlets_dir)
                  if output_viewlet is None else named(output_viewlet))
        dst = resolve_viewlet_path(output, cfg)
        if dst.suffix.lower() != '.cpt' or dst.exists():
            return blocked('P001', '输出必须是尚不存在的 CPT 文件，拒绝覆盖')
    except (ValueError, OSError, XML.XMLSyntaxError) as exc:
        return blocked('P001', exc)
    try:
        boolean(dry_run)
        before = canonical_xml(root)
        patches, checks = prepare(root, cfg, src, dst, meta['warnings'])
        if before != canonical_xml(root):
            raise OutsideRequest('构造变更时修改了原始节点')
        if isinstance(patches, WorkbookEdit):
            if patches.protected(root) != patches.protected(patches.candidate):
                raise OutsideRequest('请求以外的工作簿区域发生改变')
            root = patches.candidate
            meta['changed'].extend(patches.changes)
        else:
            _apply_patches(root, patches, meta['changed'])
        unresolved = resource_conflicts(root, cfg, src, dst)
        if unresolved:
            raise Conflict('C002', '图表依赖资源缺失、位置已变或无法证明可用', resources=unresolved)
        sealed = canonical_xml(root)
        data, validation = _validate_candidate(root, dst, cfg)
        if canonical_xml(parse_xml(data)) != sealed:
            raise OutsideRequest('候选模板回读超出请求范围')
        validation.update(checks)
        meta['validation'] = validation
        if not validation['passed']:
            return blocked('V001', '静态门禁未通过')
        if src.read_bytes() != raw or resolve_viewlet_path(viewlet, cfg, must_exist=True) != src:
            return blocked('P002', '操作期间源文件已变更')
        if isinstance(patches, WorkbookEdit):
            for rel, path, digest in patches.dependencies:
                if resolve_viewlet_path(rel, cfg, must_exist=True) != path or sha256(path.read_bytes()).hexdigest() != digest:
                    return blocked('P002', '关联模板在操作期间发生变化')
        result = dict(ok=True, status='passed', dry_run=dry_run, **meta,
                      next_action='核对变更后带源哈希另存' if dry_run else '已另存。真实预览须单独授权。')
        if not dry_run:
            if resolve_viewlet_path(output, cfg) != dst:
                return blocked('P001', '输出位置已变更')
            publish(dst, data)
            result.update(output_viewlet=to_viewlet_relpath(dst, cfg), bytes_written=len(data))
        return result
    except Conflict as exc:
        return blocked(exc.code, exc, **exc.details)
    except OutsideRequest as exc:
        return blocked('V001', exc, changed_outside_request=[{'field': str(exc)}])
    except (ValueError, TypeError, IndexError, OverflowError, XML.XMLSyntaxError) as exc:
        return blocked(domain_code, exc)
    except OSError as exc:
        return blocked('P001', exc)
