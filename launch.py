"""Lanceur Python fiable pour CamerounMaison Amenities Extractor (évite tout conflit de port)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from core import find_free_port

PROJECT_ROOT = Path(__file__).resolve().parent


def main() -> int:
    port = find_free_port(8502, 8550)
    print("====================================================================")
    print("  Lancement de CamerounMaison Amenities Extractor")
    print(f"  Interface web locale : http://localhost:{port}")
    print("  (Port 8501 laissé libre pour votre autre application)")
    print("====================================================================")
    print()

    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(PROJECT_ROOT / "app.py"),
        "--server.port",
        str(port),
        "--server.address",
        "localhost",
    ]
    completed = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
