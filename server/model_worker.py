"""CLI entrypoint for isolated resident model workers."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.workers.base import run_worker_main

if __name__ == '__main__':
    run_worker_main()
