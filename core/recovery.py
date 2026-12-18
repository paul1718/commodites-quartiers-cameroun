"""Gestion de la reprise automatique après coupure de courant (état persistant + démarrage Windows)."""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.scraper import ScraperConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SESSION_STATE_PATH = PROJECT_ROOT / "data" / "session_state.json"
STARTUP_SCRIPT_NAME = "CamerounMaison_AutoResume.vbs"


def get_windows_startup_dir() -> Path:
    """Retourne le dossier Démarrage de l'utilisateur Windows (sans droits administrateur)."""
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_startup_vbs_path() -> Path:
    return get_windows_startup_dir() / STARTUP_SCRIPT_NAME


def save_recovery_state(
    active: bool,
    source_excel_path: str,
    pairs: Sequence[Tuple[str, str]],
    config: ScraperConfig,
    save_to_excel: bool = True,
    completed_keys: Optional[Sequence[str]] = None,
    state_path: Optional[Path] = None,
) -> None:
    """Enregistre atomiquement l'état d'extraction en cours pour reprise après coupure de courant."""
    target = state_path or SESSION_STATE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    payload: Dict[str, Any] = {
        "active": bool(active),
        "source_excel_path": str(source_excel_path or ""),
        "save_to_excel": bool(save_to_excel),
        "pairs": [[str(v), str(q)] for v, q in pairs],
        "completed_keys": list(completed_keys or []),
        "config": {
            "min_commodites": int(config.min_commodites),
            "max_commodites": int(config.max_commodites),
            "max_radius_km": float(config.max_radius_km),
            "categories": list(config.categories),
            "delay_min": float(config.delay_min),
            "delay_max": float(config.delay_max),
            "headless": bool(config.headless),
        },
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    tmp = target.with_name(f".{target.stem}_tmp_{os.getpid()}.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def record_completed_key(key: str, state_path: Optional[Path] = None) -> None:
    """Ajoute atomiquement un quartier traité dans session_state.json pour reprise exacte."""
    target = state_path or SESSION_STATE_PATH
    current = load_recovery_state(target)
    if not current:
        return
    keys: List[str] = list(current.get("completed_keys") or [])
    if key not in keys:
        keys.append(key)
    current["completed_keys"] = keys
    current["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = target.with_name(f".{target.stem}_tmp_{os.getpid()}.json")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def load_recovery_state(state_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Charge le fichier d'état persistant s'il existe et est valide."""
    target = state_path or SESSION_STATE_PATH
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        return None
    return None


def mark_recovery_inactive(state_path: Optional[Path] = None) -> None:
    """Marque la session comme terminée/arrêtée proprement (ne redémarrera pas au prochain boot)."""
    target = state_path or SESSION_STATE_PATH
    current = load_recovery_state(target)
    if not current:
        return
    current["active"] = False
    current["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = target.with_name(f".{target.stem}_tmp_{os.getpid()}.json")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def is_windows_autostart_enabled() -> bool:
    """Indique si le script de reprise automatique au démarrage Windows est installé."""
    return get_startup_vbs_path().exists()


def enable_windows_autostart() -> Tuple[bool, str]:
    """Installe un lanceur silencieux dans le dossier Démarrage Windows de l'utilisateur."""
    startup_dir = get_windows_startup_dir()
    try:
        startup_dir.mkdir(parents=True, exist_ok=True)
        vbs_path = get_startup_vbs_path()
        pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
        if not pythonw.exists():
            pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
        resume_script = PROJECT_ROOT / "resume_if_interrupted.py"

        # Script VBScript en UTF-16LE (obligatoire pour les chemins Windows accentués comme "Commodités")
        vbs_content = (
            'Set WshShell = CreateObject("WScript.Shell")\n'
            f'WshShell.CurrentDirectory = "{PROJECT_ROOT}"\n'
            f'WshShell.Run """{pythonw}"" ""{resume_script}""", 0, False\n'
        )
        vbs_path.write_text(vbs_content, encoding="utf-16")
        return True, f"Reprise automatique activée au démarrage Windows ({vbs_path.name})."
    except Exception as exc:
        return False, f"Impossible d'activer la reprise automatique ({exc})."


def disable_windows_autostart() -> Tuple[bool, str]:
    """Supprime le lanceur du dossier Démarrage Windows de l'utilisateur."""
    vbs_path = get_startup_vbs_path()
    try:
        if vbs_path.exists():
            vbs_path.unlink()
        return True, "Reprise automatique au démarrage Windows désactivée."
    except Exception as exc:
        return False, f"Impossible de désactiver la reprise automatique ({exc})."


def wait_for_internet(timeout_seconds: int = 300, poll_interval: float = 5.0) -> bool:
    """Attend le retour de la connexion Internet après une coupure de courant."""
    deadline = time.time() + max(1, int(timeout_seconds))
    targets = [("www.google.com", 443), ("8.8.8.8", 53)]
    while time.time() < deadline:
        for host, port in targets:
            try:
                with socket.create_connection((host, port), timeout=3.0):
                    return True
            except OSError:
                continue
        time.sleep(poll_interval)
    return False
