"""Start by absolute path from Codex, independent of its working directory."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
from finereport_mcp.server import main

if __name__ == '__main__':
    main()
