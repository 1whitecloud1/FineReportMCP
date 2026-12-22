"""Small, reversible edits to the user's existing MCP registrations."""
from __future__ import annotations

import json
from pathlib import Path
import re

import yaml
try:
    import tomllib
except ImportError:
    import tomli as tomllib


def paths():
    return {"codex": Path.home()/".codex/config.toml",
            "dsh": Path.home()/".dsh/profiles/desktop/cordis.patch.yml"}


def registration(client, text):
    if client == "codex":
        return tomllib.loads(text).get("mcp_servers", {}).get("finereport")
    entries = yaml.safe_load(text) or []
    if not isinstance(entries, list):
        raise ValueError("无法识别 DSH 补丁结构")
    matches = []
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("insert"), list):
            continue
        for plugin in item["insert"]:
            if not isinstance(plugin, dict):
                continue
            cfg = plugin.get("config") or {}
            if plugin.get("id") == "mcp-finereport" or (
                    isinstance(cfg, dict) and cfg.get("serverName") == "finereport"):
                if (plugin.get("name") != "@deepseek-ai/dsh-mcp-client"
                        or cfg.get("serverName") != "finereport"
                        or cfg.get("transport") != "stdio"):
                    raise ValueError("DSH 中存在不兼容的同名注册")
                matches.append(cfg)
    if len(matches) > 1:
        raise ValueError("DSH 中存在重复的 FineReport 注册")
    return matches[0] if matches else None


def bind(client, data, exe):
    text = data.decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in text else "\n"
    old = registration(client, text)
    command = json.dumps(str(exe), ensure_ascii=False)
    target = {"command": str(exe), "args": ["serve"]}
    if old is None:
        if client == "codex":
            block = ['[mcp_servers.finereport]', 'command = '+command, 'args = ["serve"]']
            expected = target
        else:
            block = ['- insert:', '    - id: mcp-finereport',
                     "      name: '@deepseek-ai/dsh-mcp-client'", '      config:',
                     '        serverName: finereport', '        transport: stdio',
                     '        command: '+command, '        args: ["serve"]']
            expected = dict(target, serverName="finereport", transport="stdio")
        updated = text + (nl if text else "") + nl.join(block) + nl
    else:
        if not isinstance(old, dict) or "url" in old:
            raise ValueError("不覆盖同名远程服务")
        if all(old.get(k) == v for k,v in target.items()):
            return data
        expected = {**old, **target}
        if client == "codex":
            pattern = r"(?m)^\[mcp_servers\.finereport\][ \t]*(?:#.*)?\r?\n"
            end, sep = r"(?m)^\s*\[", "="
        else:
            pattern = r"(?m)^    - id: mcp-finereport[ \t]*\r?\n"
            end, sep = r"(?m)^(?:\S| {1,5}\S)", ":"
        anchors = list(re.finditer(pattern, text))
        if len(anchors) != 1:
            raise ValueError("无法唯一定位 FineReport 注册")
        pos = anchors[0].end()
        stop = re.search(end, text[pos:])
        last = pos + stop.start() if stop else len(text)
        section = text[pos:last]
        for key, val in (("command", command), ("args", '["serve"]')):
            # Keep all other entries, including client-specific environment settings.
            expr = r"(?m)^([ \t]*" + key + r"[ \t]*" + sep + r"[ \t]*)[^\r\n]*"
            section, count = re.subn(expr, lambda m: m[1]+val, section)
            if count != 1:
                raise ValueError("需单行 command 和 args，已保留原配置")
        updated = text[:pos] + section + text[last:]
    if registration(client, updated) != expected:
        raise ValueError("客户端配置回读不一致")
    return (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + updated.encode("utf-8")


def restore(client, data, before, after):
    """Undo only our change. Leave unrelated edits made since installation intact."""
    if data == after:
        return before
    prefix = 0
    while prefix < min(len(before), len(after)) and before[prefix] == after[prefix]:
        prefix += 1
    suffix = 0
    while (suffix < min(len(before), len(after))-prefix
           and before[-suffix-1] == after[-suffix-1]):
        suffix += 1
    managed = after[prefix:len(after)-suffix]
    original = before[prefix:len(before)-suffix]
    if not managed or data.count(managed) != 1:
        raise ValueError("客户端注册已改变，已保留现场和备份")
    result = data.replace(managed, original, 1)
    if registration(client, result.decode("utf-8-sig")) != registration(client, before.decode("utf-8-sig")):
        raise ValueError("客户端回退校验失败")
    return result
