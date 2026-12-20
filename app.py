"""Interface web locale Streamlit — CamerounMaison Amenities Extractor."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import pandas as pd
import streamlit as st

from core.database import AmenitiesDatabase, normalize_key
from core.excel_sync import find_location_columns, save_progress_to_excel
from core.recovery import (
    acquire_worker_lock,
    disable_windows_autostart,
    enable_windows_autostart,
    get_active_worker_info,
    is_windows_autostart_enabled,
    load_recovery_state,
    mark_recovery_inactive,
    record_completed_key,
    release_worker_lock,
    save_recovery_state,
)
from core.scraper import CATEGORIES_CONFIG, GoogleMapsScraper, ScraperConfig
from core.seo_formatter import (
    build_export_dataframe,
    export_to_csv_bytes,
    export_to_excel_bytes,
)

PROJECT_ROOT = Path(__file__).resolve().parent
SAMPLE_EXCEL_PATH = PROJECT_ROOT / "data" / "exemple_quartiers.xlsx"
EXPORTS_DIR = PROJECT_ROOT / "data" / "exports"


class ExtractionRunner:
    """Orchestrateur thread-safe pour l'extraction en arrière-plan avec arrêt propre et reprise."""

    def __init__(self, db: AmenitiesDatabase) -> None:
        self.db = db
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.is_running: bool = False
        self.just_finished: bool = False
        self.processed: int = 0
        self.total: int = 0
        self.current_label: str = ""
        self.logs: List[str] = []

    def append_log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{timestamp}] {message}")
            if len(self.logs) > 500:
                self.logs = self.logs[-500:]

    def snapshot(self) -> Dict[str, object]:
        with self.lock:
            return {
                "is_running": self.is_running,
                "just_finished": self.just_finished,
                "processed": self.processed,
                "total": self.total,
                "current_label": self.current_label,
                "logs": list(self.logs),
                "stop_requested": self.stop_event.is_set(),
            }

    def acknowledge_finish(self) -> None:
        with self.lock:
            self.just_finished = False

    def request_stop(self) -> None:
        if self.is_running and not self.stop_event.is_set():
            self.stop_event.set()
            mark_recovery_inactive()
            self.append_log(
                "[STOP] Arrêt propre demandé — finalisation et sauvegarde en cours..."
            )

    def start(
        self,
        entries: List[Tuple[str, str, str]],
        config: ScraperConfig,
        source_excel_path: str = "",
        save_to_excel: bool = True,
        resumed_after_outage: bool = False,
        completed_keys: Optional[Sequence[str]] = None,
    ) -> None:
        with self.lock:
            if self.is_running:
                return
            self.stop_event.clear()
            self.is_running = True
            self.just_finished = False
            self.processed = 0
            self.total = len(entries)
            self.current_label = "Initialisation de Playwright (Chromium headless)..."

        initial_completed = set(completed_keys or [])

        # Acquérir le verrou exclusif avant de démarrer le thread
        if not acquire_worker_lock("streamlit_ui"):
            with self.lock:
                self.is_running = False
            self.append_log(
                "[INFO] Une reprise automatique tourne déjà en arrière-plan (verrou actif)."
            )
            return

        # Enregistrer l'état actif sur disque pour reprise automatique en cas de coupure de courant
        save_recovery_state(
            active=True,
            source_excel_path=source_excel_path,
            pairs=entries,
            config=config,
            save_to_excel=save_to_excel,
            completed_keys=sorted(initial_completed),
        )

        prefix = "[REPRISE]" if resumed_after_outage else "[START]"
        self.append_log(
            f"{prefix} Lancement de l'extraction pour {len(entries)} quartier(s) "
            f"(Min={config.min_commodites}, Max={config.max_commodites}, "
            f"Délai={config.delay_min:.1f}s-{config.delay_max:.1f}s)."
        )
        if save_to_excel and source_excel_path:
            self.append_log(
                f"[EXCEL] Sauvegarde incrémentale activée vers : {source_excel_path}"
            )

        self.thread = threading.Thread(
            target=self._run_worker,
            args=(entries, config, source_excel_path, save_to_excel, initial_completed),
            daemon=True,
            name="camerounmaison-scraper-worker",
        )
        self.thread.start()

    def _sync_excel_file(self, source_excel_path: str, max_commodites: int) -> None:
        if not source_excel_path:
            return
        ok, msg = save_progress_to_excel(
            excel_path=source_excel_path,
            db=self.db,
            max_commodites=max_commodites,
        )
        tag = "[EXCEL]" if ok else "[WARN]"
        self.append_log(f"{tag} {msg}")

    def _run_worker(
        self,
        entries: List[Tuple[str, str, str]],
        config: ScraperConfig,
        source_excel_path: str,
        save_to_excel: bool,
        initial_completed: Set[str],
    ) -> None:
        scraper: Optional[GoogleMapsScraper] = None
        completed_cleanly = False
        had_cache_hits = False

        try:
            for idx, (region, ville, quartier) in enumerate(entries, start=1):
                if self.stop_event.is_set():
                    self.append_log(
                        "[STOP] Extraction interrompue proprement. État sauvegardé dans SQLite."
                    )
                    break

                with self.lock:
                    self.current_label = f"{quartier}, {ville} ({idx}/{len(entries)})"

                pair_key = f"{normalize_key(ville)}||{normalize_key(quartier)}"

                # 1. Reprise exacte après coupure ou cache SQLite valide
                if pair_key in initial_completed or self.db.is_valid_cache(
                    ville, quartier, config.min_commodites
                ):
                    cached = self.db.get_cached_quartier(ville, quartier)
                    nb = cached["nb_commodites"] if cached else 0
                    had_cache_hits = True
                    self.append_log(
                        f"[CACHE] {quartier}, {ville} : déjà traité ({nb} commodités) — ignoré."
                    )
                    record_completed_key(pair_key)
                    with self.lock:
                        self.processed = idx
                    continue

                # 2. Démarrage différé du navigateur (uniquement si un quartier doit être extrait)
                if scraper is None:
                    self.append_log("[INFO] Démarrage de Chromium headless (mode basse mémoire)...")
                    scraper = GoogleMapsScraper(
                        config=config,
                        log_callback=self.append_log,
                        stop_check=self.stop_event.is_set,
                    )
                    scraper.start()

                # 3. Extraction Google Maps
                try:
                    result = scraper.extract_quartier(ville, quartier, region=region)
                    statut = result["statut"]
                    commodites = result["commodites"]

                    # Sauvegarde systématique dans SQLite (sauf arrêt avant tout résultat)
                    if statut != "STOPPED" or commodites:
                        self.db.save_quartier(
                            ville=ville,
                            quartier=quartier,
                            latitude=result["latitude"],
                            longitude=result["longitude"],
                            commodites=commodites,
                            statut=statut,
                            message_erreur=result.get("message_erreur", ""),
                            region=region,
                        )
                        # Sauvegarde immédiate et atomique dans le fichier Excel d'origine
                        if save_to_excel and source_excel_path:
                            self._sync_excel_file(source_excel_path, config.max_commodites)
                        if statut != "STOPPED":
                            record_completed_key(pair_key)

                    if statut == "SUCCESS":
                        self.append_log(
                            f"[OK] {quartier}, {ville} : {len(commodites)} commodités extraites."
                        )
                    elif statut == "PARTIAL":
                        self.append_log(
                            f"[PARTIAL] {quartier}, {ville} : {len(commodites)} commodités sauvegardées "
                            f"({result.get('message_erreur', '')})."
                        )
                    elif statut == "STOPPED":
                        self.append_log(
                            f"[STOP] Arrêt propre pendant {quartier}, {ville}."
                        )
                        break
                    else:
                        self.append_log(
                            f"[WARN] {quartier}, {ville} : {result.get('message_erreur', 'Aucun résultat')}."
                        )
                except Exception as exc:
                    self.db.save_quartier(
                        ville=ville,
                        quartier=quartier,
                        latitude=None,
                        longitude=None,
                        commodites=[],
                        statut="ERROR",
                        message_erreur=str(exc),
                        region=region,
                    )
                    self.append_log(f"[ERR] {quartier}, {ville} : {exc}")

                with self.lock:
                    self.processed = idx

            if not self.stop_event.is_set():
                # Garantir que le fichier Excel reflète aussi les quartiers issus du cache SQLite
                if save_to_excel and source_excel_path and had_cache_hits:
                    self._sync_excel_file(source_excel_path, config.max_commodites)
                completed_cleanly = True
                self.append_log("[DONE] Extraction terminée avec succès.")
        except Exception as fatal_exc:
            self.append_log(f"[FATAL] Erreur critique du moteur : {fatal_exc}")
        finally:
            if scraper is not None:
                scraper.close()
                self.append_log("[INFO] Navigateur Chromium fermé proprement.")
            # Désactiver la reprise automatique uniquement si fin normale ou arrêt demandé par l'utilisateur
            if completed_cleanly or self.stop_event.is_set():
                mark_recovery_inactive()
            release_worker_lock()
            with self.lock:
                self.is_running = False
                self.just_finished = True
                self.current_label = "En veille"


def load_input_dataframe(
    file_bytes: bytes, filename: str
) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
    """Charge un fichier .xlsx ou .csv et valide les 3 colonnes : Région, Ville / Commune, Quartier / Village."""
    ext = Path(filename).suffix.lower()
    try:
        if ext in (".xlsx", ".xls"):
            df = pd.read_excel(io.BytesIO(file_bytes), engine="openpyxl")
        elif ext == ".csv":
            text_sample = file_bytes[:4096].decode("utf-8-sig", errors="replace")
            sep = ";" if text_sample.count(";") > text_sample.count(",") else ","
            df = pd.read_csv(io.BytesIO(file_bytes), sep=sep, encoding="utf-8-sig")
        else:
            return None, "Format non pris en charge. Veuillez importer un fichier .xlsx ou .csv."
    except Exception as exc:
        return None, f"Impossible de lire le fichier ({exc})."

    # Détection insensible à la casse et aux accents des 3 colonnes attendues
    region_col, ville_col, quartier_col = find_location_columns(list(df.columns))

    missing = []
    if not region_col:
        missing.append("Région")
    if not ville_col:
        missing.append("Ville / Commune")
    if not quartier_col:
        missing.append("Quartier / Village")

    if missing:
        return (
            None,
            f"Colonnes obligatoires manquantes : {', '.join(missing)}. "
            "Le fichier Excel initial doit contenir les 3 colonnes : "
            "Région, Ville / Commune, Quartier / Village. "
            f"Colonnes détectées : {', '.join(map(str, df.columns))}",
        )

    assert region_col and ville_col and quartier_col
    cleaned = pd.DataFrame(
        {
            "Région": df[region_col].fillna("").astype(str).str.strip(),
            "Ville / Commune": df[ville_col].fillna("").astype(str).str.strip(),
            "Quartier / Village": df[quartier_col].fillna("").astype(str).str.strip(),
        }
    )
    cleaned = cleaned[
        (cleaned["Ville / Commune"] != "")
        & (cleaned["Quartier / Village"] != "")
        & (cleaned["Ville / Commune"].str.lower() != "nan")
        & (cleaned["Quartier / Village"].str.lower() != "nan")
    ].reset_index(drop=True)

    # Dédoublonnage des couples identiques dans le fichier d'entrée
    seen = set()
    unique_rows = []
    for _, row in cleaned.iterrows():
        key = (
            normalize_key(row["Ville / Commune"]),
            normalize_key(row["Quartier / Village"]),
        )
        if key not in seen:
            seen.add(key)
            unique_rows.append(
                {
                    "Région": "" if row["Région"].lower() == "nan" else row["Région"],
                    "Ville / Commune": row["Ville / Commune"],
                    "Quartier / Village": row["Quartier / Village"],
                }
            )

    if not unique_rows:
        return None, "Le fichier ne contient aucune ligne valide (Région / Ville / Commune / Quartier / Village)."

    return pd.DataFrame(unique_rows), None


def pick_local_excel_file() -> Optional[str]:
    """Ouvre la boîte de dialogue Windows native pour sélectionner le fichier Excel d'origine."""
    script = (
        "import tkinter as tk; from tkinter import filedialog; "
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
        "path = filedialog.askopenfilename("
        "title='Sélectionner le fichier Excel des quartiers (.xlsx)', "
        "filetypes=[('Fichiers Excel', '*.xlsx *.xls'), ('Tous les fichiers', '*.*')]"
        "); root.destroy(); print(path)"
    )
    try:
        res = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        chosen = (res.stdout or "").strip()
        return chosen if chosen else None
    except Exception:
        return None


def persist_uploaded_as_excel(file_bytes: bytes, filename: str) -> Path:
    """Enregistre un fichier importé dans data/exports/ au format .xlsx pour sauvegarde incrémentale."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stem = Path(filename).stem
    ext = Path(filename).suffix.lower()
    target = EXPORTS_DIR / f"{stem}.xlsx"
    if ext in (".xlsx", ".xls"):
        target.write_bytes(file_bytes)
    else:
        text_sample = file_bytes[:4096].decode("utf-8-sig", errors="replace")
        sep = ";" if text_sample.count(";") > text_sample.count(",") else ","
        df_csv = pd.read_csv(io.BytesIO(file_bytes), sep=sep, encoding="utf-8-sig")
        df_csv.to_excel(target, index=False, engine="openpyxl")
    return target


st.set_page_config(
    page_title="CamerounMaison — Extracteur de commodités",
    page_icon=":material/location_city:",
    layout="wide",
    initial_sidebar_state="expanded",
)

if "db" not in st.session_state:
    st.session_state.db = AmenitiesDatabase()
if "runner" not in st.session_state:
    st.session_state.runner = ExtractionRunner(st.session_state.db)
if "input_df" not in st.session_state:
    st.session_state.input_df = None
if "input_filename" not in st.session_state:
    st.session_state.input_filename = ""
if "source_excel_path" not in st.session_state:
    st.session_state.source_excel_path = ""
if "last_uploaded_sig" not in st.session_state:
    st.session_state.last_uploaded_sig = ""
if "auto_resume_checked" not in st.session_state:
    st.session_state.auto_resume_checked = False
if "resumed_banner" not in st.session_state:
    st.session_state.resumed_banner = False

db: AmenitiesDatabase = st.session_state.db
runner: ExtractionRunner = st.session_state.runner

# ── Vérification automatique d'une reprise après coupure de courant ────
if not st.session_state.auto_resume_checked:
    st.session_state.auto_resume_checked = True
    pending = load_recovery_state()
    ext_worker = get_active_worker_info()
    if pending and pending.get("active") and not runner.snapshot()["is_running"] and ext_worker is None:
        saved_entries: List[Tuple[str, str, str]] = []
        for p in pending.get("pairs", []):
            if isinstance(p, (list, tuple)):
                if len(p) >= 3:
                    saved_entries.append((str(p[0]), str(p[1]), str(p[2])))
                elif len(p) == 2:
                    saved_entries.append(("", str(p[0]), str(p[1])))
        if saved_entries:
            cfg_dict = pending.get("config", {})
            recovered_cfg = ScraperConfig(
                min_commodites=int(cfg_dict.get("min_commodites", 5)),
                max_commodites=int(cfg_dict.get("max_commodites", 100)),
                max_radius_km=float(cfg_dict.get("max_radius_km", 2.5)),
                categories=list(cfg_dict.get("categories") or CATEGORIES_CONFIG.keys()),
                delay_min=float(cfg_dict.get("delay_min", 2.0)),
                delay_max=float(cfg_dict.get("delay_max", 5.0)),
                headless=bool(cfg_dict.get("headless", True)),
            )
            src_path = str(pending.get("source_excel_path", ""))
            st.session_state.input_df = pd.DataFrame(
                saved_entries,
                columns=["Région", "Ville / Commune", "Quartier / Village"],
            )
            st.session_state.source_excel_path = src_path
            st.session_state.input_filename = (
                Path(src_path).name if src_path else "Session reprise"
            )
            st.session_state.resumed_banner = True
            runner.start(
                entries=saved_entries,
                config=recovered_cfg,
                source_excel_path=src_path,
                save_to_excel=bool(pending.get("save_to_excel", True)),
                resumed_after_outage=True,
                completed_keys=pending.get("completed_keys") or [],
            )

snap = runner.snapshot()
ext_worker_info = get_active_worker_info()
external_running = (
    ext_worker_info is not None and int(ext_worker_info.get("pid", 0)) != os.getpid()
)
is_running = bool(snap["is_running"]) or external_running

# En-tête principal natif
st.title(":material/location_city: CamerounMaison — Extracteur de commodités")
st.caption(
    "Extraction gratuite Google Maps (Playwright headless) · Cache SQLite · "
    "Sauvegarde incrémentale Excel & Reprise automatique après coupure de courant"
)

if external_running and ext_worker_info:
    st.info(
        f"Reprise automatique active en arrière-plan (PID {ext_worker_info.get('pid')}) : "
        "les résultats s'enregistrent automatiquement dans SQLite et dans votre fichier Excel.",
        icon=":material/bolt:",
    )
elif st.session_state.resumed_banner:
    st.warning(
        "Reprise automatique activée après une interruption/coupure de courant : "
        "l'extraction a redémarré automatiquement là où elle s'était arrêtée.",
        icon=":material/bolt:",
    )

# ── Barre latérale : Importation & Paramètres ──────────────────────────
with st.sidebar:
    st.header("1. Fichier Excel des quartiers")

    # Option 1 (Recommandée) : Sélecteur Windows natif pour écrire directement dans le fichier Excel d'origine
    if st.button(
        "Parcourir le fichier Excel d'origine (.xlsx)…",
        icon=":material/folder_open:",
        type="primary",
        width="stretch",
        disabled=is_running,
        key="btn_browse_local_excel",
        help="Ouvre l'Explorateur Windows pour sélectionner votre fichier Excel d'origine et y écrire après chaque quartier.",
    ):
        picked = pick_local_excel_file()
        if picked:
            clean_path = Path(picked)
            if clean_path.exists():
                df_loaded, err = load_input_dataframe(clean_path.read_bytes(), clean_path.name)
                if err:
                    st.error(err, title="Erreur de lecture du fichier")
                else:
                    st.session_state.input_df = df_loaded
                    st.session_state.input_filename = clean_path.name
                    st.session_state.source_excel_path = str(clean_path.resolve())
                    st.rerun()

    # Saisie manuelle du chemin local (alternative au bouton Parcourir)
    local_path_input = st.text_input(
        "Ou coller le chemin du fichier Excel (.xlsx)",
        value=st.session_state.source_excel_path,
        placeholder=r"Ex: D:\MesFichiers\quartiers_cameroun.xlsx",
        help="Les résultats (commodités + descriptions FR/EN) sont enregistrés directement dans ce fichier après chaque quartier.",
        disabled=is_running,
        key="input_local_excel_path",
    )
    if st.button(
        "Charger ce chemin local",
        icon=":material/file_open:",
        width="stretch",
        disabled=is_running or not local_path_input.strip(),
        key="btn_load_local_path",
    ):
        clean_path = Path(local_path_input.strip().strip('"'))
        if not clean_path.exists():
            st.error(f"Fichier introuvable : {clean_path}")
        else:
            df_loaded, err = load_input_dataframe(clean_path.read_bytes(), clean_path.name)
            if err:
                st.error(err, title="Erreur de lecture du fichier")
            else:
                st.session_state.input_df = df_loaded
                st.session_state.input_filename = clean_path.name
                st.session_state.source_excel_path = str(clean_path.resolve())
                st.rerun()

    # Option 2 : Upload par glisser-déposer (crée une copie mise à jour dans data/exports/)
    uploaded = st.file_uploader(
        "Ou glisser-déposer un fichier (copie mise à jour dans data/exports/)",
        type=["xlsx", "csv"],
        help="Par sécurité navigateur, le glisser-déposer enregistre une copie mise à jour en direct dans data/exports/. Utilisez « Parcourir » ci-dessus pour modifier directement votre fichier d'origine.",
        disabled=is_running,
        key="file_uploader_quartiers",
    )

    if uploaded is not None:
        sig = f"{uploaded.name}:{uploaded.size}"
        if sig != st.session_state.last_uploaded_sig:
            file_bytes = uploaded.getvalue()
            df_loaded, err = load_input_dataframe(file_bytes, uploaded.name)
            if err:
                st.error(err, title="Erreur de lecture du fichier")
            else:
                saved_copy = persist_uploaded_as_excel(file_bytes, uploaded.name)
                st.session_state.input_df = df_loaded
                st.session_state.input_filename = uploaded.name
                st.session_state.source_excel_path = str(saved_copy.resolve())
                st.session_state.last_uploaded_sig = sig
                st.rerun()

    if SAMPLE_EXCEL_PATH.exists():
        if st.button(
            "Charger le fichier d'exemple",
            icon=":material/folder_open:",
            width="stretch",
            disabled=is_running,
            key="btn_load_sample",
        ):
            sample_bytes = SAMPLE_EXCEL_PATH.read_bytes()
            df_loaded, err = load_input_dataframe(sample_bytes, SAMPLE_EXCEL_PATH.name)
            if err:
                st.error(err)
            else:
                st.session_state.input_df = df_loaded
                st.session_state.input_filename = SAMPLE_EXCEL_PATH.name
                st.session_state.source_excel_path = str(SAMPLE_EXCEL_PATH.resolve())
                st.rerun()

    save_to_excel_live = st.checkbox(
        "Enregistrer dans le fichier Excel après chaque quartier",
        value=True,
        disabled=is_running,
        key="chk_save_excel_live",
        help="Écriture atomique sécurisée après chaque quartier extrait.",
    )

    st.divider()
    st.header("2. Paramètres d'extraction")

    col_min, col_max = st.columns(2)
    with col_min:
        min_commodites = st.number_input(
            "Minimum / quartier",
            min_value=1,
            max_value=100,
            value=5,
            step=1,
            disabled=is_running,
            key="input_min_commodites",
        )
    with col_max:
        max_commodites = st.number_input(
            "Maximum / quartier",
            min_value=int(min_commodites),
            max_value=100,
            value=100,
            step=1,
            disabled=is_running,
            key="input_max_commodites",
        )

    max_radius_km = st.slider(
        "Rayon maximal autour du quartier (km)",
        min_value=0.5,
        max_value=10.0,
        value=2.5,
        step=0.5,
        help="Filtre géographique strict : tout établissement situé au-delà de ce rayon est rejeté.",
        disabled=is_running,
        key="slider_max_radius_km",
    )

    delay_range = st.slider(
        "Délai anti-blocage (secondes)",
        min_value=1.0,
        max_value=15.0,
        value=(2.0, 5.0),
        step=0.5,
        help="Pause aléatoire entre deux requêtes Google Maps.",
        disabled=is_running,
        key="slider_delay_range",
    )

    st.subheader("Catégories ciblées")
    selected_categories: List[str] = []
    for cat_idx, cat_name in enumerate(CATEGORIES_CONFIG.keys()):
        if st.checkbox(
            cat_name,
            value=True,
            key=f"cat_{cat_idx}",
            disabled=is_running,
        ):
            selected_categories.append(cat_name)

    if not selected_categories:
        st.warning("Sélectionnez au moins une catégorie pour lancer l'extraction.")

    st.divider()
    st.header("3. Coupure de courant")
    autostart_now = is_windows_autostart_enabled()
    autostart_toggle = st.toggle(
        "Redémarrer et reprendre automatiquement au retour du courant",
        value=autostart_now,
        key="toggle_windows_autostart",
        help="Installe un lanceur léger dans le dossier Démarrage Windows de votre session.",
    )
    if autostart_toggle != autostart_now:
        if autostart_toggle:
            ok, msg = enable_windows_autostart()
        else:
            ok, msg = disable_windows_autostart()
        if ok:
            st.success(msg)
        else:
            st.error(msg)

# ── Zone principale : KPI & Contrôles ──────────────────────────────────
input_df: Optional[pd.DataFrame] = st.session_state.input_df
entries: List[Tuple[str, str, str]] = (
    list(
        zip(
            input_df["Région"].tolist(),
            input_df["Ville / Commune"].tolist(),
            input_df["Quartier / Village"].tolist(),
        )
    )
    if input_df is not None
    else []
)
pairs: List[Tuple[str, str]] = [(v, q) for _, v, q in entries]

stats = db.get_stats()
k1, k2, k3, k4 = st.columns(4)
with k1:
    with st.container(border=True):
        st.metric("Quartiers importés", len(pairs))
with k2:
    with st.container(border=True):
        st.metric("Quartiers en cache (SQLite)", stats["total"])
with k3:
    with st.container(border=True):
        st.metric("Succès complets", stats["success"])
with k4:
    with st.container(border=True):
        st.metric("Total commodités extraites", stats["total_commodites"])

if st.session_state.source_excel_path and save_to_excel_live:
    p_col1, p_col2 = st.columns([4, 1], vertical_alignment="center")
    with p_col1:
        st.caption(
            f":material/save: Sauvegarde incrémentale active (commodités + descriptions FR/EN) vers : "
            f"`{st.session_state.source_excel_path}`"
        )
    with p_col2:
        if st.button(
            "Ouvrir le dossier",
            icon=":material/folder:",
            width="stretch",
            key="btn_open_excel_folder",
        ):
            target_dir = Path(st.session_state.source_excel_path).parent
            if target_dir.exists():
                os.startfile(str(target_dir))

st.subheader("3. Contrôles d'exécution")
c_start, c_stop, c_clear = st.columns([2, 1.5, 1.5])

with c_start:
    start_disabled = is_running or len(pairs) == 0 or len(selected_categories) == 0
    if st.button(
        "Démarrer / Reprendre l'extraction",
        icon=":material/play_arrow:",
        type="primary",
        width="stretch",
        disabled=start_disabled,
        key="btn_start_extraction",
    ):
        cfg = ScraperConfig(
            min_commodites=int(min_commodites),
            max_commodites=int(max_commodites),
            max_radius_km=float(max_radius_km),
            categories=selected_categories,
            delay_min=float(delay_range[0]),
            delay_max=float(delay_range[1]),
            headless=True,
        )
        runner.start(
            entries=entries,
            config=cfg,
            source_excel_path=st.session_state.source_excel_path,
            save_to_excel=bool(save_to_excel_live),
        )
        st.rerun()

with c_stop:
    if st.button(
        "Arrêter proprement",
        icon=":material/stop:",
        width="stretch",
        disabled=not is_running,
        key="btn_stop_extraction",
    ):
        runner.request_stop()
        st.rerun()

with c_clear:
    if st.button(
        "Vider le cache SQLite",
        icon=":material/delete:",
        width="stretch",
        disabled=is_running,
        key="btn_clear_cache",
    ):
        deleted = db.clear_cache()
        runner.append_log(
            f"[CACHE] Cache SQLite vidé ({deleted} enregistrement(s) supprimé(s))."
        )
        st.toast(
            f"Cache SQLite vidé ({deleted} quartier(s) supprimé(s)).",
            icon=":material/delete:",
        )
        st.rerun()

# Aperçu du fichier importé
if input_df is not None:
    with st.expander(
        f"Fichier chargé : {st.session_state.input_filename} ({len(input_df)} quartiers)",
        expanded=False,
    ):
        st.dataframe(input_df, width="stretch", hide_index=True)
else:
    st.info(
        "Indiquez le **chemin de votre fichier Excel d'origine (.xlsx)** dans la barre latérale pour y enregistrer "
        "les résultats au fur et à mesure, importez un fichier par glisser-déposer, ou cliquez sur **Charger le fichier d'exemple**.",
        icon=":material/info:",
    )


# ── Suivi en temps réel (Fragment auto-rafraîchi pendant l'extraction) ─
@st.fragment(run_every=1.5 if is_running else None)
def live_monitor_section() -> None:
    cur = runner.snapshot()
    running_now = bool(cur["is_running"])

    if cur["just_finished"] and not running_now:
        runner.acknowledge_finish()
        st.rerun()

    st.subheader("4. Suivi en temps réel")
    total = int(cur["total"])
    processed = int(cur["processed"])
    progress_ratio = (processed / total) if total > 0 else 0.0

    if running_now:
        status_text = (
            f"En cours : {cur['current_label']} — {processed} / {total} quartiers traités"
        )
    elif total > 0:
        status_text = f"Terminé : {processed} / {total} quartiers traités"
    else:
        status_text = "En attente de lancement."

    st.progress(min(1.0, max(0.0, progress_ratio)), text=status_text)

    # Journal des logs en direct (composant natif scrollable)
    logs_list: List[str] = cur["logs"]  # type: ignore[assignment]
    log_content = (
        "\n".join(logs_list[-60:])
        if logs_list
        else "Aucun événement enregistré pour le moment."
    )
    with st.container(height=240, border=True):
        st.code(log_content, language="log")

    # Aperçu des résultats en cours depuis SQLite
    records = db.get_results_for_pairs(pairs) if pairs else db.get_all_results()
    if records:
        export_df = build_export_dataframe(records, max_commodites=int(max_commodites))

        st.subheader(f"5. Aperçu des résultats ({len(records)} quartier(s) en base)")
        tab_table, tab_detail, tab_seo = st.tabs(
            [
                ":material/table_view: Tableau des commodités",
                ":material/list: Détail complet par quartier",
                ":material/article: Aperçu SEO / GEO (FR & EN)",
            ]
        )

        with tab_table:
            max_actual = max((int(r.get("nb_commodites", 0)) for r in records), default=0)
            visible_count = max(1, min(max_actual, int(max_commodites)))
            preview_cols = [
                "Région",
                "Ville / Commune",
                "Quartier / Village",
                "Latitude",
                "Longitude",
                "Statut",
                "Nb_Commodites",
            ] + [
                f"Commodite_{i}"
                for i in range(1, visible_count + 1)
                if f"Commodite_{i}" in export_df.columns
            ]
            st.caption(
                f"Affichage de toutes les colonnes extraites (Commodite_1 à Commodite_{visible_count})."
            )
            st.dataframe(export_df[preview_cols], width="stretch", hide_index=True)

        with tab_detail:
            labels = [f"{r['quartier']} ({r['ville']}) — {r['nb_commodites']} commodités" for r in records]
            selected_idx = st.selectbox(
                "Sélectionner un quartier pour inspecter toutes ses commodités",
                options=list(range(len(records))),
                format_func=lambda i: labels[i],
                key="select_detail_quartier",
            )
            rec_sel = records[int(selected_idx)]
            items_sel = rec_sel.get("commodites") or []
            if items_sel:
                detail_df = pd.DataFrame(
                    [
                        {
                            "N°": idx,
                            "Nom": it.get("nom", ""),
                            "Catégorie": it.get("categorie", ""),
                            "Groupe": it.get("categorie_groupe", ""),
                            "Note": it.get("note", "N/A"),
                            "Avis": it.get("avis", "0"),
                            "Distance (km)": it.get("distance_km", ""),
                            "Adresse / Repère": it.get("adresse_ou_repere", ""),
                        }
                        for idx, it in enumerate(items_sel, start=1)
                    ]
                )
                st.dataframe(detail_df, width="stretch", hide_index=True)
            else:
                st.info("Aucune commodité enregistrée pour ce quartier.")

        with tab_seo:
            for _, row in export_df.head(10).iterrows():
                with st.expander(
                    f"{row['Quartier / Village']} ({row['Ville / Commune']}) — {row['Nb_Commodites']} commodités",
                    expanded=False,
                ):
                    st.markdown("**Description FR :**")
                    st.write(row["Description_Quartier_FR"])
                    st.markdown("**Description EN :**")
                    st.write(row["Description_Quartier_EN"])

        # Zone d'exportation directe Excel & CSV
        st.subheader("6. Exportation des résultats (camerounmaison.com)")
        dl_col1, dl_col2 = st.columns(2)
        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M")
        with dl_col1:
            excel_bytes = export_to_excel_bytes(export_df)
            st.download_button(
                label="Télécharger en Excel (.xlsx)",
                icon=":material/download:",
                data=excel_bytes,
                file_name=f"commodites_cameroun_{timestamp_str}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                width="stretch",
                disabled=running_now,
                key="btn_download_excel",
            )
        with dl_col2:
            csv_bytes = export_to_csv_bytes(export_df)
            st.download_button(
                label="Télécharger en CSV (.csv)",
                icon=":material/download:",
                data=csv_bytes,
                file_name=f"commodites_cameroun_{timestamp_str}.csv",
                mime="text/csv",
                width="stretch",
                disabled=running_now,
                key="btn_download_csv",
            )


live_monitor_section()
