"""Whitespace-only layout for submitted dataset queries. Never execute SQL."""
from __future__ import annotations

import re


# Mask literals, identifiers, comments and whole FineReport formulas before
# looking for clauses. Unknown quoting or an incomplete query is left as-is.
_TOKEN = re.compile(
    r"""(?P<comment>--[^\r\n]*|/\*[\s\S]*?\*/)"""
    r"""|(?P<dollar>\$(?P<tag>\w*)\$[\s\S]*?\$(?P=tag)\$)"""
    r"""|(?P<formula>\$\{(?:[^{}"']|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')*\})"""
    r"""|(?P<quoted>'(?:''|[^'])*'|"(?:""|[^"])*"|\x60(?:\x60\x60|[^\x60])*\x60|\[(?:\]\]|[^\]])*\])"""
    r"""|(?P<word>[\w]+)|(?P<other>\S)"""
)
_DYNAMIC_FILTER = re.compile(r'\$\{\s*if\s*\(\s*len\s*\(', re.I)
_JOIN = {'LEFT', 'RIGHT', 'FULL', 'INNER', 'CROSS', 'NATURAL', 'OUTER'}
_CLAUSES = {'FROM', 'WHERE', 'HAVING', 'LIMIT', 'OFFSET', 'FETCH', 'QUALIFY',
            'UNION', 'INTERSECT', 'EXCEPT', 'MINUS', 'RETURNING'}
_INDENT = '    '


def _tokens(sql):
    if len(sql) > 128_000 or re.search(r"\$\w*\$|\\['\"`]|\b[nN]?[qQ]'", sql):
        return []
    tokens = []
    for m in _TOKEN.finditer(sql):
        if m.lastgroup == 'other':
            if m[0] in "'\"`[]{}#" or sql.startswith('/*', m.start()):
                return []
            if m[0] == '$' and not sql[m.end():m.end()+1].isdigit():
                return []
        tokens.append(m)
    return tokens


def format_dataset_sql(sql: str) -> str:
    """Break SQL clauses and field lists, preserving case, expressions and existing inner spacing."""
    tokens = _tokens(sql)
    words = [m[0].upper() if m.lastgroup == 'word' else m[0] for m in tokens]
    # Keep nested functions, window clauses and IN lists out of the outer
    # SELECT. A nested SELECT has its own independent clause boundaries.
    groups = []
    stack = [[]]
    for i, word in enumerate(words):
        if tokens[i].lastgroup == 'comment':
            continue
        if word == ')':
            if len(stack) == 1:
                return sql
            indexes = stack.pop()
            groups.append((len(stack), indexes, i))
            continue
        if word == ';' and i != len(words)-1:
            return sql
        stack[-1].append(i)
        if word == '(':
            if len(stack) > 64:
                return sql
            stack.append([])
    if len(stack) != 1 or not stack[0] or words[stack[0][0]] not in ('SELECT', 'WITH'):
        return sql
    groups.append((0, stack[0], len(tokens)))

    breaks = {}

    def newline(i, level):
        if not i:
            return
        gap = sql[tokens[i-1].end():tokens[i].start()]
        if gap or words[i-1] in ('(', ',', ')') or words[i] == ')':
            breaks[i] = '\n' + _INDENT*level

    for depth, indexes, close in groups:
        if not indexes or words[indexes[0]] not in ('SELECT', 'WITH'):
            continue
        if depth:
            newline(indexes[0], depth)
            newline(close, depth-1)
        clause, case, between = '', 0, False
        commas = []
        start = None

        def fields(stop):
            if start is None or start >= stop:
                return
            end = indexes[stop] if stop < len(indexes) else close
            span = tokens[end-1].end() - tokens[indexes[start]].start()
            if len(commas) >= 3 or span > 72 or any(words[indexes[j]] == 'CASE' for j in range(start, stop)):
                for pos in [start, *commas]:
                    if pos < stop:
                        newline(indexes[pos], depth+1)

        for j, i in enumerate(indexes):
            word = words[i]
            prev = words[indexes[j-1]] if j else ''
            nxt = words[indexes[j+1]] if j+1 < len(indexes) else ''
            if prev == '.' or nxt == '.':
                continue
            if word == 'CASE':
                case += 1
                continue
            if case:
                if word == 'END':
                    newline(i, depth+case)
                    case -= 1
                elif word in ('WHEN','ELSE'):
                    newline(i, depth+case+1)
                elif word == 'THEN' and tokens[i-1].lastgroup != 'comment':
                    if '\n' in sql[tokens[i-1].end():tokens[i].start()]:
                        breaks[i] = ' '
                continue
            if word == 'AS' and words[i-1] == 'END':
                breaks[i] = ' '
            if word == 'FROM' and prev == 'DISTINCT' and j >= 2 and words[indexes[j-2]] in ('IS','NOT'):
                continue
            if word == 'SELECT':
                newline(i, depth)
                clause = word
                start = j + (2 if nxt in ('DISTINCT','ALL') else 1)
                commas = []
            elif word in _CLAUSES or (word in ('GROUP','ORDER') and nxt == 'BY') or word == 'JOIN':
                fields(j)
                start = j+2 if word in ('GROUP','ORDER') else None
                commas = []
                clause, between = word, False
                pos = j
                if word == 'JOIN':
                    while pos and words[indexes[pos-1]] in _JOIN:
                        pos -= 1
                newline(indexes[pos], depth)
            elif word == ',' and start is not None:
                commas.append(j+1)
            elif word == 'ON' and clause == 'JOIN':
                newline(i, depth+1)
                clause = 'ON'
            elif clause in ('WHERE','HAVING','ON','QUALIFY'):
                if word == 'BETWEEN':
                    between = True
                elif word == 'AND' and between:
                    between = False
                elif word in ('AND','OR'):
                    newline(i, depth+1)
                elif _DYNAMIC_FILTER.match(word) and prev not in ('WHERE','AND','OR','ON','HAVING','=','<','>'):
                    newline(i, depth+1)
        fields(len(indexes))

    if not breaks:
        return sql
    out, cursor = [], 0
    for i in sorted(breaks):
        out.extend((sql[cursor:tokens[i-1].end()], breaks[i]))
        cursor = tokens[i].start()
    return ''.join(out) + sql[cursor:]
