"""Interface web locale Streamlit — CamerounMaison Amenities Extractor."""

from __future__ import annotations

import io
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

from core.database import AmenitiesDatabase, normalize_key
from core.scraper import CATEGORIES_CONFIG, GoogleMapsScraper, ScraperConfig
from core.seo_formatter import (
    build_export_dataframe,
    export_to_csv_bytes,
    export_to_excel_bytes,
)

PROJECT_ROOT = Path(__file__).resolve().parent
SAMPLE_EXCEL_PATH = PROJECT_ROOT / "data" / "exemple_quartiers.xlsx"


class ExtractionRunner:
    """Orchestrateur thread-safe pour l'extraction en arrière-plan avec arrêt propre."""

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
            self.append_log(
                "[STOP] Arrêt propre demandé — finalisation et sauvegarde en cours..."
            )

    def start(
        self,
        pairs: List[Tuple[str, str]],
        config: ScraperConfig,
    ) -> None:
        with self.lock:
            if self.is_running:
                return
            self.stop_event.clear()
            self.is_running = True
            self.just_finished = False
            self.processed = 0
            self.total = len(pairs)
            self.current_label = "Initialisation de Playwright (Chromium headless)..."

        self.append_log(
            f"[START] Lancement de l'extraction pour {len(pairs)} quartier(s) "
            f"(Min={config.min_commodites}, Max={config.max_commodites}, "
            f"Délai={config.delay_min:.1f}s-{config.delay_max:.1f}s)."
        )

        self.thread = threading.Thread(
            target=self._run_worker,
            args=(pairs, config),
            daemon=True,
            name="camerounmaison-scraper-worker",
        )
        self.thread.start()

    def _run_worker(
        self,
        pairs: List[Tuple[str, str]],
        config: ScraperConfig,
    ) -> None:
        scraper: Optional[GoogleMapsScraper] = None
        try:
            for idx, (ville, quartier) in enumerate(pairs, start=1):
                if self.stop_event.is_set():
                    self.append_log(
                        "[STOP] Extraction interrompue proprement. État sauvegardé dans SQLite."
                    )
                    break

                with self.lock:
                    self.current_label = f"{quartier}, {ville} ({idx}/{len(pairs)})"

                # 1. Vérification du cache SQLite
                if self.db.is_valid_cache(ville, quartier, config.min_commodites):
                    cached = self.db.get_cached_quartier(ville, quartier)
                    nb = cached["nb_commodites"] if cached else 0
                    self.append_log(
                        f"[CACHE] {quartier}, {ville} : déjà en cache ({nb} commodités) — ignoré."
                    )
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
                    result = scraper.extract_quartier(ville, quartier)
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
                        )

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
                    )
                    self.append_log(f"[ERR] {quartier}, {ville} : {exc}")

                with self.lock:
                    self.processed = idx

            if not self.stop_event.is_set():
                self.append_log("[DONE] Extraction terminée avec succès.")
        except Exception as fatal_exc:
            self.append_log(f"[FATAL] Erreur critique du moteur : {fatal_exc}")
        finally:
            if scraper is not None:
                scraper.close()
                self.append_log("[INFO] Navigateur Chromium fermé proprement.")
            with self.lock:
                self.is_running = False
                self.just_finished = True
                self.current_label = "En veille"


def load_input_dataframe(
    file_bytes: bytes, filename: str
) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
    """Charge un fichier .xlsx ou .csv et valide la présence des colonnes Ville et Quartier."""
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

    # Détection insensible à la casse des colonnes Ville et Quartier
    col_map: Dict[str, str] = {}
    for col in df.columns:
        norm = normalize_key(str(col))
        if norm == "ville" and "ville" not in col_map:
            col_map["ville"] = str(col)
        elif norm == "quartier" and "quartier" not in col_map:
            col_map["quartier"] = str(col)

    missing = [req for req in ("ville", "quartier") if req not in col_map]
    if missing:
        return (
            None,
            "Colonnes obligatoires manquantes : Ville et Quartier (insensible à la casse). "
            f"Colonnes détectées : {', '.join(map(str, df.columns))}",
        )

    cleaned = pd.DataFrame(
        {
            "Ville": df[col_map["ville"]].astype(str).str.strip(),
            "Quartier": df[col_map["quartier"]].astype(str).str.strip(),
        }
    )
    cleaned = cleaned[
        (cleaned["Ville"] != "")
        & (cleaned["Quartier"] != "")
        & (cleaned["Ville"].str.lower() != "nan")
        & (cleaned["Quartier"].str.lower() != "nan")
    ].reset_index(drop=True)

    # Dédoublonnage des couples identiques dans le fichier d'entrée
    seen = set()
    unique_rows = []
    for _, row in cleaned.iterrows():
        key = (normalize_key(row["Ville"]), normalize_key(row["Quartier"]))
        if key not in seen:
            seen.add(key)
            unique_rows.append({"Ville": row["Ville"], "Quartier": row["Quartier"]})

    if not unique_rows:
        return None, "Le fichier ne contient aucune ligne valide (Ville / Quartier)."

    return pd.DataFrame(unique_rows), None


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

db: AmenitiesDatabase = st.session_state.db
runner: ExtractionRunner = st.session_state.runner
snap = runner.snapshot()
is_running = bool(snap["is_running"])

# En-tête principal natif
st.title(":material/location_city: CamerounMaison — Extracteur de commodités")
st.caption(
    "Extraction gratuite Google Maps (Playwright headless) · Cache SQLite · "
    "Export Excel/CSV enrichi SEO & GEO (FR/EN) pour camerounmaison.com"
)

# ── Barre latérale : Importation & Paramètres ──────────────────────────
with st.sidebar:
    st.header("1. Importation des quartiers")
    uploaded = st.file_uploader(
        "Fichier Excel (.xlsx) ou CSV (.csv)",
        type=["xlsx", "csv"],
        help="Colonnes obligatoires : Ville et Quartier (insensible à la casse).",
        disabled=is_running,
        key="file_uploader_quartiers",
    )

    if uploaded is not None:
        df_loaded, err = load_input_dataframe(uploaded.getvalue(), uploaded.name)
        if err:
            st.error(err, title="Erreur de lecture du fichier")
        else:
            st.session_state.input_df = df_loaded
            st.session_state.input_filename = uploaded.name
            st.success(f"{len(df_loaded)} quartier(s) chargé(s) depuis {uploaded.name}")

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
                st.rerun()

    st.divider()
    st.header("2. Paramètres d'extraction")

    col_min, col_max = st.columns(2)
    with col_min:
        min_commodites = st.number_input(
            "Minimum / quartier",
            min_value=1,
            max_value=100,
            value=8,
            step=1,
            disabled=is_running,
            key="input_min_commodites",
        )
    with col_max:
        max_commodites = st.number_input(
            "Maximum / quartier",
            min_value=int(min_commodites),
            max_value=100,
            value=max(15, int(min_commodites)),
            step=1,
            disabled=is_running,
            key="input_max_commodites",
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

# ── Zone principale : KPI & Contrôles ──────────────────────────────────
input_df: Optional[pd.DataFrame] = st.session_state.input_df
pairs: List[Tuple[str, str]] = (
    list(zip(input_df["Ville"].tolist(), input_df["Quartier"].tolist()))
    if input_df is not None
    else []
)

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
            categories=selected_categories,
            delay_min=float(delay_range[0]),
            delay_max=float(delay_range[1]),
            headless=True,
        )
        runner.start(pairs=pairs, config=cfg)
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
        "Importez un fichier Excel (`.xlsx`) ou CSV (`.csv`) contenant les colonnes **Ville** et **Quartier** "
        "dans la barre latérale, ou cliquez sur **Charger le fichier d'exemple**.",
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
        tab_table, tab_seo = st.tabs(
            [":material/table_view: Tableau des commodités", ":material/article: Aperçu SEO / GEO (FR & EN)"]
        )

        with tab_table:
            preview_cols = [
                "Ville",
                "Quartier",
                "Latitude",
                "Longitude",
                "Statut",
                "Nb_Commodites",
            ] + [
                f"Commodite_{i}"
                for i in range(1, min(6, int(max_commodites) + 1))
                if f"Commodite_{i}" in export_df.columns
            ]
            st.dataframe(export_df[preview_cols], width="stretch", hide_index=True)

        with tab_seo:
            for _, row in export_df.head(10).iterrows():
                with st.expander(
                    f"{row['Quartier']} ({row['Ville']}) — {row['Nb_Commodites']} commodités",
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
