"""One request, one baseline and one final no-replace publication.

Domain editors still own their stricter field-level rules. This guard additionally
verifies the exact bytes that reach storage, independently of the editor.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from .config import Settings, _scoped_settings, resolve_viewlet_path

DEADLINE_SECONDS = 115
_active = ContextVar("fr_publication", default=None)
_budget = ContextVar("fr_budget", default=None)


@contextmanager
def request_budget():
    # Scope is copied into FastMCP's worker thread. A cancelled or timed-out
    # caller closes the event even if a blocking parser has not returned yet.
    interrupted = Event()
    token = _budget.set((monotonic() + DEADLINE_SECONDS, interrupted))
    try:
        yield interrupted
    finally:
        interrupted.set()
        _budget.reset(token)


def checkpoint():
    budget = _budget.get()
    if budget is not None and (budget[1].is_set() or monotonic() >= budget[0]):
        raise Blocked("P003", "请求已取消或超时，未发布")

_EMPTY_HASH = sha256(b"").hexdigest()
_STRUCTURAL = {
    "fr_manage_sheets", "fr_manage_report_blocks", "fr_insert_rows", "fr_insert_columns",
    "fr_delete_rows", "fr_delete_columns", "fr_clear_range", "fr_move_range", "fr_copy_range",
    "fr_find_replace", "fr_rename_dataset", "fr_rename_param", "fr_apply_changeset", "fr_build_writeback", "fr_build_form", "fr_build_dashboard", "fr_configure_form_behavior",
}
_BINDING = {
    "fr_set_data_column", "fr_set_data_filter", "fr_set_data_group", "fr_set_data_sort",
    "fr_set_result_filter", "fr_manage_data_column_batch", "fr_edit_cpt_grid",
}


class Blocked(Exception):
    """Not a ValueError/OSError: editors must not recast a final-stage race as bad input."""
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def active_change(dst):
    change = _active.get()
    if change and change.tool in {"fr_apply_changeset", "fr_build_writeback", "fr_build_form", "fr_build_dashboard", "fr_configure_form_behavior"}:
        scoped = _scoped_settings.get()
        # Only private intermediate files from transactions._staging are exempt.
        if (scoped is not None and scoped is not change.scope and scoped.reportlets_dir
                and dst.resolve().is_relative_to(scoped.reportlets_dir.resolve())):
            return None
    return change


def _digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _check_domain(tool, args, key, *, requested_ec, membership):
    category, field, location = key
    where = dict(location)
    if tool in _STRUCTURAL:
        # These engines validate transformed references/origins and protected nodes.
        return
    if category == "cell" and field in {"binding", "aggregation", "filter", "formula"}:
        if where.get("entry"):
            # A page/widget copy creates fresh private entries. Existing siblings
            # are not in the membership delta and must remain protected.
            if where["entry"] in membership:
                return
            if where["entry"] == requested_ec:
                if tool == "fr_edit_fvs_table" and args.get("columns") and field in {"binding", "filter"}:
                    return
                if tool == "fr_set_fvs_linkage" and args.get("filters") and field == "filter":
                    return
        if tool not in _BINDING or (field == "formula" and tool != "fr_edit_cpt_grid"):
            raise Blocked("D002", "发现未请求的绑定、过滤、汇总或公式变化")
        if tool == "fr_set_data_filter" and field not in {"filter", "binding"}:
            raise Blocked("D002", "过滤编辑不得改变汇总")
        if tool in {"fr_set_data_sort", "fr_set_result_filter"} and field in {"filter", "aggregation"}:
            raise Blocked("D002", "排序与结果过滤不得改变数据集过滤或汇总")
        if args.get("coord") and where.get("coord") != args["coord"].strip().upper():
            raise Blocked("D002", "单元格编辑越过请求坐标")
        if args.get("sheet") and where.get("sheet") != args["sheet"]:
            raise Blocked("D002", "单元格编辑越过请求工作表")
    if category == "dataset":
        if not ("dataset" in tool or "_param" in tool or tool in (
                "fr_import_fvs_snapshots", "fr_import_excel", "fr_edit_embedded_data", "fr_edit_cpt_grid", "fr_build_fvs", "fr_edit_fvs")):
            raise Blocked("D002", "发现未请求的数据集变化")
        if tool == "fr_import_fvs_snapshots" and where.get("name") not in {v["dataset"] for v in args["files"]}:
            raise Blocked("D002", "发现非目标快照变化")
        if (tool in {"fr_patch_dataset_sql", "fr_update_dataset", "fr_edit_embedded_data", "fr_delete_dataset"}
                and args.get("dataset_name") and where.get("name") != args.get("dataset_name")):
            raise Blocked("D002", "发现非目标数据集变化")
    if category == "sheet" and field == "paper" and tool in (
            "fr_edit_cpt_grid", "fr_manage_pagination", "fr_set_page_numbers", "fr_set_header_footer"):
        from .storage import bounded_json
        from .grid_units import PAPER_KEYS
        ops = args.get("operations", [])
        if isinstance(ops, str):
            ops = bounded_json(ops)
        if tool != "fr_edit_cpt_grid" or not any(
                ((op.get("op") in {"set_page_layout", "insert_column"} and op.get("auto_fit_paper") is True)
                 or (op.get("op") == "set_page_layout" and PAPER_KEYS.intersection(op)))
                and op.get("sheet", args.get("sheet")) in (None, where.get("sheet"))
                for op in ops if isinstance(op, dict)):
            raise Blocked("D002", "检测到未请求的纸张设置变化")
    if category == "event" and tool.startswith(("fr_set_cell_style", "fr_set_data_", "fr_manage_pagination",
                                                    "fr_manage_mobile_layout", "fr_set_page_numbers")):
        raise Blocked("D002", "发现非目标事件变化")


class ChangeSet:
    def __init__(self, tool, args):
        self.tool, self.args = tool, args
        self.cfg, self.scope = Settings.load(), _scoped_settings.get()
        self.deadline = monotonic() + DEADLINE_SECONDS
        self.published = False
        self.baseline = None
        self.source_hash = None
        self.target = None
        self.inputs = []
        self.unresolved = False
        self.counts = Counter()
        self.output_hash = None
        self.request_hash = sha256(json.dumps(
            [tool, args], ensure_ascii=False, sort_keys=True, allow_nan=False,
            separators=(",", ":")).encode()).hexdigest()
        # In a dataset copy it is the *receiving template* that must survive unchanged
        # except for the new datasets. The donor must remain pinned too.
        source_keys = ("target_viewlet", "source_viewlet") if tool == "fr_copy_dataset" else (
            "viewlet", "source_viewlet")
        for key in source_keys:
            value = args.get(key)
            if value is None:
                continue
            try:
                path = resolve_viewlet_path(value, self.cfg, must_exist=True)
                if self.baseline is None:
                    self.baseline = path.read_bytes()
                    digest = self.source_hash = sha256(self.baseline).hexdigest()
                else:
                    digest = _digest(path)
                self.inputs.append((value, path, digest, False))
            except (OSError, ValueError):
                # Let the domain method keep its existing error for an invalid request.
                self.unresolved = True
        if tool == "fr_import_fvs_snapshots":
            from .file_datasets import _path, _read
            try:
                for item in args["files"][:20]:
                    p = _path(self.cfg, item["file_path"])
                    self.inputs.append((item["file_path"], p, sha256(_read(p)).hexdigest(), True))
            except (OSError, ValueError, TypeError, KeyError):
                self.unresolved = True
        if tool in ("fr_import_file_dataset", "fr_import_excel"):
            from .file_datasets import _path
            try:
                file = _path(self.cfg, args.get("file_path"))
                self.inputs.append((args["file_path"], file, _digest(file), True))
            except (OSError, TypeError, ValueError):
                self.unresolved = True
        value = args.get("target_viewlet" if tool == "fr_clone_template" else "output_viewlet")
        if value is not None:
            try:
                self.target = resolve_viewlet_path(value, self.cfg)
            except (OSError, ValueError):
                self.unresolved = True

    def __enter__(self):
        self.token = _active.set(self)
        return self

    def __exit__(self, *_):
        _active.reset(self.token)

    def _alive(self):
        checkpoint()
        if monotonic() >= self.deadline:
            raise Blocked("P003", "写入超时，未发布")
        from anyio import from_thread
        if hasattr(from_thread, "check_cancelled"):
            try:
                from_thread.check_cancelled()
            except RuntimeError:
                # FastMCP's plain executor need not be an AnyIO worker.
                pass

    def inspect(self, dst: Path, data: bytes):
        self._alive()
        if self.published or self.args.get("dry_run") is True:
            raise Blocked("P001", "禁止预检写入或重复发布")
        if self.unresolved or (self.target and self.target != dst):
            raise Blocked("P001", "无法确认输入或输出位置")
        expected = self.args.get("expected_source_sha256")
        if expected is not None and expected != self.source_hash:
            raise Blocked("P002", "源版本与请求不一致")
        ext = dst.suffix.lower()
        self.output_hash = sha256(data).hexdigest()
        if self.tool in {"fr_clone_template", "fr_restore_as_copy"}:
            exact = self.baseline
            if self.tool == "fr_clone_template" and ext != ".fvs":
                exact = exact.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").encode()
            if data != exact:
                raise Blocked("D002", "副本不等于批准的源版本")
            if ext != ".fvs":
                from .storage import parse_xml
                parse_xml(data)
            return
        if ext == ".frm":
            # Legacy FRM editors have no universal worksheet schema. They maintain
            # their own XML checks. Only a byte/parse check is possible here.
            from .storage import parse_xml
            parse_xml(data)
            if self.output_hash != self.source_hash:
                self.counts["legacy_xml"] += 1
            return
        from .template_diff import snapshot
        try:
            before = snapshot(self.baseline, ext) if self.baseline is not None else {}
            after = snapshot(data, ext)
            requested_ec, membership = None, set()
            if self.baseline and ext == ".fvs":
                from .fvs import Board
                from . import fvs_graph
                if self.tool in {"fr_edit_fvs_table", "fr_set_fvs_linkage"}:
                    board = Board(self.baseline)
                    idx = fvs_graph.Index(board)
                    page = fvs_graph.page(board, self.args.get("page"))
                    widget = fvs_graph.widget(page, self.args.get("widget") or self.args.get("target"))
                    requested_ec = idx.configs.get(widget["id"])
                if self.tool in {"fr_add_fvs_widget", "fr_delete_fvs_widget", "fr_copy_fvs_widget",
                                 "fr_manage_fvs_pages", "fr_manage_fvs_resources"}:
                    membership = Board(self.baseline).names ^ Board(data).names
            for key in before.keys() | after.keys():
                if key in before and key in after and before[key] == after[key]:
                    continue
                if self.baseline is not None:
                    _check_domain(self.tool, self.args, key, requested_ec=requested_ec, membership=membership)
                self.counts[key[0]] += 1
        except (ValueError, KeyError, IndexError, TypeError, OverflowError, RecursionError) as exc:
            raise Blocked("D002", "无法确定候选模板的完整差异") from exc

    def recheck(self, dst, staging):
        self._alive()
        if (_digest(staging) != self.output_hash or dst.resolve() != dst
                or not dst.is_relative_to(self.cfg.reportlets_dir.resolve())):
            raise Blocked("P001", "候选数据或目标目录已变化")
        for name, path, digest, auxiliary in self.inputs:
            try:
                if auxiliary:
                    from .file_datasets import _path
                    actual = _path(self.cfg, name)
                else:
                    actual = resolve_viewlet_path(name, self.cfg, must_exist=True)
                if actual != path or _digest(path) != digest:
                    raise Blocked("P002", "依赖文件或源文件在操作期间已变化")
            except (OSError, ValueError):
                raise Blocked("P002", "依赖文件或源文件已不可读") from None
        self._alive()

    def receipt(self):
        return dict(tool=self.tool, source_sha256=self.source_hash,
                    baseline_sha256=self.source_hash or _EMPTY_HASH, output_sha256=self.output_hash,
                    request_sha256=self.request_hash, dependencies_sha256=[row[2] for row in self.inputs],
                    changes=sum(self.counts.values()), categories=dict(self.counts), published=self.published)
