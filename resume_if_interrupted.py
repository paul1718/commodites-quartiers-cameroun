"""Script appelé automatiquement au démarrage de Windows pour reprendre après une coupure de courant."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
RESUME_LOG_PATH = PROJECT_ROOT / "data" / "resume.log"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.recovery import load_recovery_state, wait_for_internet


def _log(msg: str) -> None:
    try:
        RESUME_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with RESUME_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def main() -> int:
    state = load_recovery_state()
    if not state or not state.get("active"):
        _log("Boot check : aucune extraction interrompue (active=False) — arrêt immédiat.")
        return 0

    _log("Boot check : extraction interrompue détectée (active=True) — attente du retour Internet...")
    online = wait_for_internet(timeout_seconds=300, poll_interval=5.0)
    _log(f"Connexion Internet {'rétablie' if online else 'délai dépassé (lancement malgré tout)'}.")

    python_exe = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    if not python_exe.exists():
        python_exe = Path(sys.executable)

    _log("Lancement automatique de launch.py (reprise Streamlit)...")
    subprocess.Popen(
        [str(python_exe), str(PROJECT_ROOT / "launch.py")],
        cwd=str(PROJECT_ROOT),
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
