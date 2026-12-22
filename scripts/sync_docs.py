"""Run from a source checkout without installing the package."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finereport_mcp.docs_sync import main

if __name__ == "__main__":
    main()
