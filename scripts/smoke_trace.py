"""Count actual structured stdio replies without storing any tool arguments or values."""
import json
from pathlib import Path
import re
import runpy
import sys

from mcp import ClientSession

original = ClientSession.call_tool
seen = {}


async def record(self, name, *args, **kwargs):
    reply = await original(self, name, *args, **kwargs)
    if not reply.isError:
        assert reply.structuredContent["schema_version"] == "1.0.0", name
        fields = seen.setdefault(name, set())
        fields.update(key for key in reply.structuredContent if re.fullmatch(r"[a-z][a-zA-Z0-9_]{0,63}", key))
    return reply


if __name__ == "__main__":
    path = Path(sys.argv[1])
    sys.argv = sys.argv[2:]
    ClientSession.call_tool = record
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    finally:
        ClientSession.call_tool = original
        with path.open("x", encoding="utf8") as f:
            json.dump({name: sorted(fields) for name, fields in seen.items()}, f, sort_keys=True)
