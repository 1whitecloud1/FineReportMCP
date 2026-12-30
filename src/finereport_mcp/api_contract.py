"""Frozen MCP boundary. Keep the public Python helpers independently usable."""
from __future__ import annotations

from contextlib import nullcontext
from functools import wraps
from hashlib import sha256
import sqlite3
import inspect
import json
from pathlib import Path
import re

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from fastmcp.tools import Tool

from . import tool_guide
from .input_checks import InputIssue

from . import __version__
from .config import Settings
from .publication import Blocked, ChangeSet, request_budget

CONTRACT = json.loads(Path(__file__).with_name("api_contract.json").read_text(encoding="utf8"))
SCHEMA = CONTRACT["schema_version"]
_SECRETS = {"authorization", "cookie", "set-cookie", "token", "access_token", "accesstoken", "refresh_token", "refreshtoken", "password",
            "fr_password", "fine_auth_token", "readonly_dsn", "export_token", "online_token"}
_DIAGNOSTIC = re.compile(r"(?i)error|warning|reason|detail|message|issue|trace|exception|diagnos|failed_request|body_preview|url")
_LABEL = re.compile(r"(?i)\b(?:authorization|(?:set-)?cookie|(?:access_?|refresh_?|fine_auth_)?token|password|pwd|dsn)[\"\']?\s*[:=]")
_URI = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^/\s@]+@")


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def capabilities():
    from .deployment import build_info
    return dict(server=CONTRACT["name"], schema_version=SCHEMA, platform_write=False,
                build=build_info()["build"], version=__version__,
                tools=len(CONTRACT["tools"]), resources=len(CONTRACT["resources"]),
                stable=sum(x["stability"] == "stable" for x in CONTRACT["tools"].values()),
                experimental=sum(x["stability"] == "experimental" for x in CONTRACT["tools"].values()),
                preview_by_default="not_verified", transport="stdio")


def _clean(payload, args, cfg):
    values = tuple(v for v in (cfg.fr_password, cfg.readonly_dsn, cfg.export_token, cfg.online_token,
                                args.get("cookie")) if isinstance(v, str) and v)

    def safe(item, diagnostic=False):
        if isinstance(item, dict):
            return {k: ("[redacted]" if str(k).lower() in _SECRETS and isinstance(v, str)
                        else safe(v, diagnostic or _DIAGNOSTIC.search(str(k)) is not None))
                    for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [safe(v, diagnostic) for v in item]
        if isinstance(item, str):
            if diagnostic and (_URI.search(item) or _LABEL.search(item)):
                return "[redacted]"
            for value in values:
                # A short password must not corrupt an unrelated digest or schema number.
                if value == item or (diagnostic and value in item):
                    return "[redacted]"
                if len(value) >= 8 and value in item:
                    item = item.replace(value, "[redacted]")
        return item

    return safe(payload)


from collections import OrderedDict
from threading import Lock
from time import monotonic

_recent = OrderedDict()
_recent_lock = Lock()


def _repeat(name, data):
    # Only short-lived digests. Changing the destination alone isn't a new edit.
    trimmed = {k:v for k,v in data.items() if k not in ('output_viewlet','target_viewlet')}
    key = _hash([name,trimmed])
    now = monotonic()
    with _recent_lock:
        last,count = _recent.pop(key,(0,0))
        count = count+1 if now-last<300 else 1
        _recent[key]=(now,count)
        if len(_recent)>256:
            _recent.popitem(last=False)
        return count


class RequestBoundary(Middleware):
    """Per-session discovery and recovery. All calls reach one original validation path."""
    async def _state(self, ctx):
        from . import routing
        if ctx is not None:
            try:
                state=await ctx.get_state('fr_route')
                if state is not None:
                    return state
            except (RuntimeError,AttributeError):
                pass
        return dict(profile=routing.DEFAULT,extra=[],sequence=[],position=0)

    async def on_list_tools(self, context, call_next):
        from . import routing
        state=await self._state(context.fastmcp_context)
        allowed=routing.visible(state['profile'],state.get('extra',[]))
        tools={t.name:t for t in await call_next(context)}
        result=[]
        for name in allowed:
            if name not in tools:
                continue
            t=tools[name]
            doc=(t.description or '').split('\n\n'+tool_guide.SQL_GUIDANCE)[0].strip()
            if state['profile']!='full' and len(doc)>145:
                doc=doc[:135]+'… 详见 fr_tool_help。'
            result.append(t.model_copy(update={'description':doc}))
        return result

    async def on_call_tool(self, context, call_next):
        from . import routing
        ctx=context.fastmcp_context
        state=await self._state(ctx)
        before=(state['profile'],state.get('extra',[]))
        token=routing.SESSION.set(state)
        try:
            return await self._handle(context,call_next,state)
        finally:
            routing.SESSION.reset(token)
            if ctx is not None:
                try:
                    await ctx.set_state('fr_route',state)
                    if before!=(state['profile'],state.get('extra',[])):
                        await ctx.session.send_tool_list_changed()
                except Exception:
                    # A disconnected client cannot undo an already completed edit.
                    # Discovery state is advisory and does not grant permissions.
                    pass

    async def _handle(self,context,call_next,state):
        from . import routing
        request=context.message
        name=request.name
        data=request.arguments if request.arguments is not None else {}
        if name=='fr_run_tool':
            if not isinstance(data,dict) or set(data)!={'tool','arguments'} or not isinstance(data['tool'],str) or not isinstance(data['arguments'],dict):
                raise ToolError('V001 fr_run_tool 仅接受 tool 字符串和 arguments 对象')
            name=data['tool'].strip().removeprefix('mcp__finereport__')
            data=data['arguments']
            if name=='fr_run_tool':
                raise ToolError('V001 不允许嵌套 fr_run_tool')
            context=context.copy(message=request.model_copy(update={'name':name,'arguments':data}))
        if name not in tool_guide.CATALOG:
            matches=routing.search(name[:150])[1] or tool_guide._suggest(name)
            raise ToolError('V001 未注册工具。用 fr_tool_help 确认名称。相近工具 '+'、'.join(matches))
        try:
            reason=tool_guide.diagnose(name,data)
        except (KeyError,TypeError,ValueError,RecursionError):
            reason='参数结构无效或嵌套过深'
        key=_hash([name,{k:v for k,v in data.items() if k not in ('output_viewlet','target_viewlet')}])
        last=state.get('failed') or {}
        if reason:
            extra=routing.fail(state,name,key,reason.split(' ')[0] if reason.startswith(('D002 ','P001 ')) else 'V001')
            if last.get('key')==key:
                reason+='。相同参数重复失败，'+extra+'，勿只更换输出文件名'
            raise ToolError(tool_guide.error_message(name,reason)+'。未执行')
        if (last.get('key')==key and last['count']>=2 and last['code'] in ('V001','W001','D002')
                and monotonic()-last.get('time',0)<300):
            raise ToolError(last['code']+' 重复失败，已停止重试。'+last['advice']+'。先核对 '+name+' 的参数或重新读取源模板')
        try:
            with request_budget():
                out=await call_next(context)
        except ToolError as exc:
            code=str(exc).split(' ',1)[0]
            tip=routing.fail(state,name,key,code if re.fullmatch(r'[A-Z][0-9]{3}',code) else 'V001')
            if last.get('key')==key:
                raise ToolError(str(exc)+'。重复失败，'+tip) from None
            raise
        result=getattr(out,'structured_content',None) or {}
        if name=='fr_tool_help' and result.get('valid') and data.get('tool')==last.get('tool'):
            state['failed']=None
        elif name!='fr_tool_help' and (result.get('ok') is False or result.get('status') in ('blocked','runtime_failed')):
            routing.fail(state,name,key,result.get('code') or 'blocked')
        else:
            routing.record(state,name,result)
        return out


def output_for(name):
    """Freeze common types and observed result fields without forbidding optional plugin output.

    Different payloads are valid for inspect/preview/apply and blocked calls. A
    content field present on success must not be required on a blocked result.
    """
    fields = {field: {} for field in CONTRACT["tools"][name]["output_fields"]}
    fields.update(schema_version={"type": "string", "const": SCHEMA})
    if "change_set" in fields:
        digest = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
        receipt = {
            "tool": {"const": name}, "source_sha256": {"anyOf": [digest, {"type": "null"}]},
            "baseline_sha256": digest, "request_sha256": digest, "output_sha256": digest,
            "dependencies_sha256": {"type": "array", "items": digest},
            "changes": {"type": "integer", "minimum": 0},
            "categories": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "published": {"const": True},
        }
        fields["change_set"] = {"type": "object", "properties": receipt, "required": list(receipt)}
    return {"title": name + "_result", "type": "object", "additionalProperties": True,
            "properties": fields, "required": ["schema_version"]}


def register(mcp, fn):
    name = fn.__name__
    spec = CONTRACT["tools"][name]
    sig = inspect.signature(fn, eval_str=True)
    writer = "output_viewlet" in sig.parameters or name == "fr_clone_template"

    @wraps(fn)
    def boundary(*args, **kwargs):
        try:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            params = bound.arguments
            cfg = Settings.load()
            with (ChangeSet(name, params) if writer else nullcontext()) as change:
                repeat = _repeat(name, params) if writer and not params.get("dry_run") else 0
                try:
                    result = fn(*args, **kwargs)
                except InputIssue as exc:
                    if repeat>1:
                        raise InputIssue(str(exc)+"。重复请求，请按上方原因修改参数，勿只换文件名") from None
                    raise
                if change and change.published:
                    result["change_set"] = change.receipt()
                if change and not change.published and any(
                        isinstance(d, dict) and d.get("field") == "source_modified"
                        for d in result.get("changed_outside_request", [])):
                    result["code"] = "P002"
            if change and (repeat>1 or (change.published and change.source_hash==change.output_hash)):
                result["edit_advice"]="重复请求或内容无变化。先检查上次输出和差异，勿仅更换目标名，主从表多项修改可用 fr_build_writeback"
            return dict(_clean(result, params, cfg), schema_version=SCHEMA)
        except Blocked as exc:
            return dict(ok=False, code=exc.code, status="blocked", error=str(exc), schema_version=SCHEMA)
        except InputIssue as exc:
            raise ToolError(tool_guide.error_message(name, str(exc))) from None
        except sqlite3.Error as exc:
            from .validators.query_review import database_error
            raise ToolError(tool_guide.error_message(name, database_error(exc))) from None
        except FileNotFoundError:
            tip = ("请检查 FR_DEMO_DB 或 FR_HOME 的本地库配置" if name in
                   ("fr_db_probe", "fr_db_dry_run", "fr_schema_columns", "fr_db_distinct")
                   else "请用 fr_search_templates 核对 reportlets 相对路径及扩展名")
            raise ToolError(f"P001 {name} 文件不存在，{tip}") from None
        except FileExistsError:
            raise ToolError("P001 目标已存在，拒绝覆盖") from None
        except OSError:
            raise ToolError("P001 文件不可用，检查相对路径、目录与权限") from None
        except (ValueError, TypeError, KeyError, IndexError, OverflowError, SyntaxError, AttributeError):
            raise ToolError(tool_guide.error_message(name, tool_guide._hint(name, kwargs))) from None
        except Exception:
            # Do not pass traceback, credentials, SQL values or plugin messages to FastMCP.
            raise ToolError(f"E001 {name} 执行异常，未能确认结果。请检查服务日志及依赖状态") from None

    boundary.__signature__ = sig
    boundary.__annotations__ = {k: v.annotation for k, v in sig.parameters.items()}
    boundary.__annotations__["return"] = sig.return_annotation
    if name in tool_guide.SQL_WRITERS:
        boundary.__doc__ = f"{inspect.getdoc(fn)}\n\n{tool_guide.SQL_GUIDANCE}"
    tool = Tool.from_function(boundary, tags={spec["stability"]}, meta={"schema_version": SCHEMA,
                    "stability": spec["stability"], "legacy": spec["legacy"]},
                    output_schema=output_for(name), timeout=420.0 if name in ("fr_score_transfer","fr_accept") else 150.0 if name=="fr_test_fvs_interactions" else 120.0)
    tool_guide.remember(tool)
    mcp.add_tool(tool)
    return fn


async def verify_catalog(mcp):
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    resources = sorted(str(r.uri) for r in await mcp.list_resources())
    if set(tools) != set(CONTRACT["tools"]) or resources != CONTRACT["resources"]:
        raise ValueError("MCP 工具名或资源目录发生变化")
    if mcp.name != CONTRACT["name"] or __version__ != CONTRACT["version"] or CONTRACT["platform_write"]:
        raise ValueError("服务身份或发布边界不一致")
    for name, tool in tools.items():
        spec = CONTRACT["tools"][name]
        if (_hash(tool.parameters) != spec["input_sha256"] or tool.output_schema != output_for(name)
                or spec["stability"] not in tool.tags or not tool.meta
                or tool.meta["stability"] != spec["stability"]):
            raise ValueError("MCP 接口漂移: " + name)
    return dict(capabilities(), legacy=sum(t["legacy"] for t in CONTRACT["tools"].values()),
                unchanged_from_018=sum(t["since_018"] for t in CONTRACT["tools"].values()))
