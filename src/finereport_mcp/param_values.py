"""FineReport 11 multi-choice wire format, shared by controls and all default layers."""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ReturnFormat:
    is_array: bool = True
    delimiter: str = ','
    start: str = ''
    end: str = ''

    def __post_init__(self):
        if type(self.is_array) is not bool:
            raise ValueError('is_array 必须是布尔值')
        if not all(isinstance(s, str) for s in (self.delimiter, self.start, self.end)) or not self.delimiter:
            raise ValueError('复选返回格式需为字符串，分隔符不可为空')

    @classmethod
    def read(cls, widget):
        nodes = widget.findall('RAAttr')
        if not nodes:
            return cls()
        if len(nodes) != 1 or nodes[0].get('isArray', 'true') not in ('true', 'false'):
            raise ValueError('复选控件返回配置不明确')
        node = nodes[0]
        return cls(node.get('isArray', 'true') == 'true', node.get('delimiter', ','),
                   node.get('start', ''), node.get('end', ''))

    @classmethod
    def requested(cls, spec):
        if (not isinstance(spec, dict) or 'is_array' not in spec or
                spec.keys() - {'is_array','delimiter','start','end'}):
            raise ValueError('return_format 需要 is_array，可附 delimiter、start、end')
        fmt = cls(**spec)
        if any(len(s) > 128 or any(ord(c) < 32 for c in s) for s in (fmt.delimiter, fmt.start, fmt.end)):
            raise ValueError('复选返回格式含控制字符或过长')
        if fmt.is_array and fmt != cls():
            raise ValueError('自定义拼接只适用于字符串返回')
        return fmt

    def describe(self):
        return asdict(self)

    def attributes(self):
        attrs = {'isArray': 'true' if self.is_array else 'false'}
        if not self.is_array:
            attrs.update(delimiter=self.delimiter)
            if self.start:
                attrs['start'] = self.start
            if self.end:
                attrs['end'] = self.end
        return attrs

    def split(self, raw):
        if not raw:
            return []
        if self.is_array:
            return raw.split(',')
        if (not raw.startswith(self.start) or not raw.endswith(self.end)
                or len(raw) < len(self.start) + len(self.end)):
            raise ValueError('复选默认值与原有开始符、结束符不匹配')
        body = raw.removeprefix(self.start).removesuffix(self.end)
        return body.split(self.delimiter) if body else []

    def encode(self, value):
        if value is None or value == '':
            return ''
        if not self.is_array and isinstance(value, str):
            value = self.split(value)
        sep = ',' if self.is_array else self.delimiter
        if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip()
                                              or sep in x or x.startswith('=') for x in value):
            raise ValueError('复选默认值须为字符串数组，单项不可为空、公式或包含实际分隔符')
        if len(set(value)) != len(value):
            raise ValueError('重复的复选默认值')
        if not value:
            return ''
        raw = sep.join(value)
        if not self.is_array:
            raw = self.start + raw + self.end
        if raw.startswith('=') or self.split(raw) != value:
            raise ValueError('复选默认值无法无损回读')
        return raw
