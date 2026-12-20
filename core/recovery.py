"""Gestion de la reprise automatique après coupure de courant (état persistant, verrou PID et démarrage Windows)."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.scraper import ScraperConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SESSION_STATE_PATH = PROJECT_ROOT / "data" / "session_state.json"
WORKER_LOCK_PATH = PROJECT_ROOT / "data" / "worker.lock"
STARTUP_SCRIPT_NAME = "CamerounMaison_AutoResume.vbs"
TASK_SCHEDULER_NAME = "CamerounMaison_AutoResume"


def get_windows_startup_dir() -> Path:
    """Retourne le dossier Démarrage de l'utilisateur Windows (sans droits administrateur)."""
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_startup_vbs_path() -> Path:
    return get_windows_startup_dir() / STARTUP_SCRIPT_NAME


def is_pid_running(pid: int) -> bool:
    """Vérifie de façon fiable sur Windows si un processus PID est toujours actif."""
    if pid <= 0:
        return False
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_active_worker_info(lock_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Retourne les infos du worker d'extraction actif (PID vivant), sinon None."""
    target = lock_path or WORKER_LOCK_PATH
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        pid = int(data.get("pid", 0))
        if is_pid_running(pid):
            return data
        # Nettoyer un verrou orphelin laissé par une coupure de courant
        try:
            target.unlink()
        except OSError:
            pass
    except Exception:
        pass
    return None


def acquire_worker_lock(source: str, lock_path: Optional[Path] = None) -> bool:
    """Acquiert le verrou exclusif d'extraction pour éviter deux scrapers simultanés."""
    target = lock_path or WORKER_LOCK_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = get_active_worker_info(target)
    if existing and int(existing.get("pid", 0)) != os.getpid():
        return False
    payload = {
        "pid": os.getpid(),
        "source": source,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    tmp = target.with_name(f".{target.stem}_tmp_{os.getpid()}.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    return True


def release_worker_lock(lock_path: Optional[Path] = None) -> None:
    """Libère le verrou d'extraction s'il appartient au processus courant."""
    target = lock_path or WORKER_LOCK_PATH
    if not target.exists():
        return
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if int(data.get("pid", 0)) == os.getpid():
            target.unlink()
    except Exception:
        try:
            target.unlink()
        except OSError:
            pass


def save_recovery_state(
    active: bool,
    source_excel_path: str,
    pairs: Sequence[Sequence[str]],
    config: ScraperConfig,
    save_to_excel: bool = True,
    completed_keys: Optional[Sequence[str]] = None,
    state_path: Optional[Path] = None,
) -> None:
    """Enregistre atomiquement l'état d'extraction en cours pour reprise après coupure de courant."""
    target = state_path or SESSION_STATE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    normalized_rows: List[List[str]] = []
    for item in pairs:
        if len(item) >= 3:
            normalized_rows.append([str(item[0]), str(item[1]), str(item[2])])
        elif len(item) == 2:
            normalized_rows.append(["", str(item[0]), str(item[1])])

    payload: Dict[str, Any] = {
        "active": bool(active),
        "source_excel_path": str(source_excel_path or ""),
        "save_to_excel": bool(save_to_excel),
        "pairs": normalized_rows,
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
    """Indique si la reprise automatique au démarrage Windows est installée."""
    return get_startup_vbs_path().exists()


def enable_windows_autostart() -> Tuple[bool, str]:
    """
    Installe la reprise automatique au démarrage Windows :
    1. Lanceur silencieux UTF-16LE dans le dossier Démarrage Windows de l'utilisateur.
    2. Tâche planifiée utilisateur (ONLOGON) en double sécurité si disponible.
    """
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

        # Double sécurité : Tâche planifiée utilisateur au démarrage de session (silencieuse)
        task_note = ""
        try:
            res = subprocess.run(
                [
                    "schtasks",
                    "/Create",
                    "/TN",
                    TASK_SCHEDULER_NAME,
                    "/TR",
                    f'wscript.exe //B "{vbs_path}"',
                    "/SC",
                    "ONLOGON",
                    "/F",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                task_note = " + Tâche planifiée Windows activée"
        except Exception:
            pass

        return True, f"Reprise automatique activée au démarrage Windows ({vbs_path.name}{task_note})."
    except Exception as exc:
        return False, f"Impossible d'activer la reprise automatique ({exc})."


def disable_windows_autostart() -> Tuple[bool, str]:
    """Supprime le lanceur du dossier Démarrage et la tâche planifiée utilisateur."""
    vbs_path = get_startup_vbs_path()
    try:
        if vbs_path.exists():
            vbs_path.unlink()
        try:
            subprocess.run(
                ["schtasks", "/Delete", "/TN", TASK_SCHEDULER_NAME, "/F"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            pass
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
