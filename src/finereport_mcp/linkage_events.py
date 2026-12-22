"""Recognize common FineReport cascade handlers without executing template JavaScript."""
from __future__ import annotations

import re
from collections import Counter

# Keep strings as individual tokens. A commented or quoted example must not suppress a reset.
_TOKENS = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60|[\w$]+|[^\s]""")
EDIT_EVENTS = {'afteredit', 'stopedit', 'change'}


def actions(js, late=None):
    tokens = [t for t in _TOKENS.findall(js) if not t.startswith(('//', '/*'))]
    aliases, calls = {}, {}
    clears, submits = Counter(), 0
    start = 0
    for i, token in enumerate(tokens):
        if token in (';', '{', '}'):
            start = i + 1
        if token == 'parameterCommit' and tokens[i+1:i+3] == ['(', ')']:
            submits += 1
        if token == '=' and i:
            aliases.pop(tokens[i-1], None)
        if token == 'getWidgetByName' and tokens[i+1:i+4:2] == ['(', ')']:
            name = tokens[i+2]
            if len(name) < 3 or name[0] not in "'\"" or name[-1] != name[0]:
                continue
            calls[i+3] = name[1:-1]
            if i - start <= 40 and '=' in tokens[start:i] and tokens[i+4:i+5] != ['.']:
                pos = start + tokens[start:i].index('=')
                if pos > start:
                    aliases[tokens[pos-1]] = name[1:-1]
        if token != 'setValue' or i < 2 or tokens[i-1] != '.' or tokens[i+1:i+2] != ['(']:
            continue
        target = calls.get(i-2) or aliases.get(tokens[i-2])
        args = tokens[i+2:i+7]
        if target and args and args[0] in ('""', "''", 'null') and (
                args[1:2] == [')'] or args[1:4] in ([',', 'false', ')'], [',', 'true', ')'])):
            clears[target] += 1
            if submits and late is not None:
                late.add(target)
    return clears, submits


def edit_actions(widget, late=None):
    clears, commits = Counter(), []
    for listener in widget.findall('Listener'):
        event = listener.get('event')
        if event not in EDIT_EVENTS:
            continue
        js = listener.findtext('JavaScript/Content') or listener.findtext('Content') or ''
        targets, count = actions(js, late)
        clears.update(targets)
        commits.extend([event] * count)
    return clears, commits
