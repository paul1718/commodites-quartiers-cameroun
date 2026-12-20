"""Script appelé automatiquement au démarrage de Windows pour reprendre après une coupure de courant."""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
RESUME_LOG_PATH = PROJECT_ROOT / "data" / "resume.log"
BOOT_LOCK_PATH = PROJECT_ROOT / "data" / "resume_boot.lock"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.database import AmenitiesDatabase, normalize_key
from core.excel_sync import save_progress_to_excel
from core.recovery import (
    acquire_worker_lock,
    get_active_worker_info,
    load_recovery_state,
    mark_recovery_inactive,
    record_completed_key,
    release_worker_lock,
    wait_for_internet,
)
from core.scraper import CATEGORIES_CONFIG, GoogleMapsScraper, ScraperConfig


def _log(msg: str) -> None:
    try:
        RESUME_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with RESUME_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _run_headless_fallback(state: dict) -> None:
    """Reprend directement l'extraction en mode autonome si aucun navigateur ne s'est connecté."""
    if not acquire_worker_lock("headless_resume"):
        _log("Un autre worker d'extraction est déjà actif — pas de doublon.")
        return

    db = AmenitiesDatabase()
    scraper = None
    try:
        raw_entries = state.get("pairs", [])
        entries = []
        for p in raw_entries:
            if isinstance(p, (list, tuple)):
                if len(p) >= 3:
                    entries.append((str(p[0]), str(p[1]), str(p[2])))
                elif len(p) == 2:
                    entries.append(("", str(p[0]), str(p[1])))
        completed_keys = set(state.get("completed_keys") or [])
        cfg_dict = state.get("config", {})
        config = ScraperConfig(
            min_commodites=int(cfg_dict.get("min_commodites", 5)),
            max_commodites=int(cfg_dict.get("max_commodites", 100)),
            max_radius_km=float(cfg_dict.get("max_radius_km", 2.5)),
            categories=list(cfg_dict.get("categories") or CATEGORIES_CONFIG.keys()),
            delay_min=float(cfg_dict.get("delay_min", 2.0)),
            delay_max=float(cfg_dict.get("delay_max", 5.0)),
            headless=True,
        )
        source_excel_path = str(state.get("source_excel_path") or "")
        save_to_excel = bool(state.get("save_to_excel", True))

        _log(
            f"Reprise autonome (sans navigateur) démarrée pour {len(entries)} quartier(s) "
            f"(déjà traités : {len(completed_keys)})."
        )

        for idx, (region, ville, quartier) in enumerate(entries, start=1):
            pair_key = f"{normalize_key(ville)}||{normalize_key(quartier)}"
            if pair_key in completed_keys or db.is_valid_cache(
                ville, quartier, config.min_commodites
            ):
                record_completed_key(pair_key)
                continue

            if scraper is None:
                scraper = GoogleMapsScraper(config=config, log_callback=_log)
                scraper.start()

            try:
                res = scraper.extract_quartier(ville, quartier, region=region)
                db.save_quartier(
                    ville=ville,
                    quartier=quartier,
                    latitude=res["latitude"],
                    longitude=res["longitude"],
                    commodites=res["commodites"],
                    statut=res["statut"],
                    message_erreur=res.get("message_erreur", ""),
                    region=region,
                )
                record_completed_key(pair_key)
                if save_to_excel and source_excel_path:
                    ok, msg = save_progress_to_excel(
                        source_excel_path, db, max_commodites=config.max_commodites
                    )
                    _log(f"[EXCEL] {msg}" if ok else f"[WARN] {msg}")
                _log(
                    f"[OK {idx}/{len(entries)}] {quartier}, {ville} : "
                    f"{len(res['commodites'])} commodités ({res['statut']})."
                )
            except Exception as exc:
                db.save_quartier(
                    ville=ville,
                    quartier=quartier,
                    latitude=None,
                    longitude=None,
                    commodites=[],
                    statut="ERROR",
                    message_erreur=str(exc),
                    region=region,
                )
                record_completed_key(pair_key)
                _log(f"[ERR {idx}/{len(entries)}] {quartier}, {ville} : {exc}")

        if save_to_excel and source_excel_path:
            save_progress_to_excel(source_excel_path, db, max_commodites=config.max_commodites)
        mark_recovery_inactive()
        _log("Reprise autonome terminée avec succès (active=False).")
    finally:
        if scraper is not None:
            scraper.close()
        release_worker_lock()


def main() -> int:
    # Verrou anti-double lancement (Startup VBS + Tâche planifiée)
    if not acquire_worker_lock("boot_launcher", lock_path=BOOT_LOCK_PATH):
        return 0

    try:
        state = load_recovery_state()
        if not state or not state.get("active"):
            _log("Boot check : aucune extraction interrompue (active=False) — arrêt immédiat.")
            return 0

        if get_active_worker_info() is not None:
            _log("Boot check : un worker d'extraction est déjà actif — rien à relancer.")
            return 0

        _log("Boot check : extraction interrompue détectée (active=True) — attente du retour Internet...")
        online = wait_for_internet(timeout_seconds=300, poll_interval=5.0)
        _log(f"Connexion Internet {'rétablie' if online else 'délai dépassé (lancement malgré tout)'}.")

        python_exe = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
        if not python_exe.exists():
            python_exe = Path(sys.executable)

        _log("Lancement automatique de l'interface Streamlit (launch.py)...")
        subprocess.Popen(
            [str(python_exe), str(PROJECT_ROOT / "launch.py")],
            cwd=str(PROJECT_ROOT),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )

        # Attendre 20s que le navigateur se connecte à Streamlit et démarre la reprise via l'UI
        for _ in range(20):
            time.sleep(1.0)
            if get_active_worker_info() is not None:
                _log("Reprise prise en charge automatiquement par l'interface Streamlit.")
                return 0
            latest = load_recovery_state()
            if not latest or not latest.get("active"):
                return 0

        # Si aucun navigateur ne s'est ouvert (ex: écran verrouillé Windows), reprendre directement en arrière-plan !
        latest_state = load_recovery_state()
        if latest_state and latest_state.get("active") and get_active_worker_info() is None:
            _log("Aucun navigateur détecté après 20s — bascule en reprise autonome en arrière-plan.")
            _run_headless_fallback(latest_state)
        return 0
    finally:
        release_worker_lock(lock_path=BOOT_LOCK_PATH)


if __name__ == "__main__":
    raise SystemExit(main())
