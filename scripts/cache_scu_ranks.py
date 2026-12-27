"""Rebuild the local journal cache using PaperNexus's shared data service."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from utils.journal_data import cache_cli


if __name__ == "__main__":
    cache_cli("scu")
