"""Script appelé automatiquement au démarrage de Windows pour reprendre après une coupure de courant."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.recovery import load_recovery_state, wait_for_internet


def main() -> int:
    state = load_recovery_state()
    if not state or not state.get("active"):
        # Aucune extraction n'était en cours avant l'arrêt du PC : ne rien lancer
        return 0

    # Attendre que la box / connexion Internet revienne après la coupure de courant (jusqu'à 5 min)
    wait_for_internet(timeout_seconds=300, poll_interval=5.0)

    # Lancer l'application Streamlit (qui détectera active=True et reprendra automatiquement)
    python_exe = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    if not python_exe.exists():
        python_exe = Path(sys.executable)

    subprocess.Popen(
        [str(python_exe), str(PROJECT_ROOT / "launch.py")],
        cwd=str(PROJECT_ROOT),
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
