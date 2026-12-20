"""Synchronisation incrémentale et atomique des résultats dans le fichier Excel d'origine."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.database import AmenitiesDatabase, normalize_key
from core.seo_formatter import (
    build_commodites_json,
    format_commodite_label,
    generate_description_en,
    generate_description_fr,
)


def find_location_columns(columns: List[str]) -> Tuple[str | None, str | None, str | None]:
    """
    Détecte les 3 colonnes attendues (insensible à la casse et aux accents) :
    - Région
    - Ville / Commune (ou Ville / Commune)
    - Quartier / Village (ou Quartier / Village)
    """
    region_col = None
    ville_col = None
    quartier_col = None
    for col in columns:
        norm = normalize_key(str(col))
        compact = norm.replace("/", " ").replace("-", " ")
        compact = " ".join(compact.split())
        if region_col is None and compact in ("region", "regions"):
            region_col = str(col)
        elif ville_col is None and (
            compact in ("ville commune", "ville", "commune", "ville / commune")
            or ("ville" in compact and "commune" in compact)
        ):
            ville_col = str(col)
        elif quartier_col is None and (
            compact in ("quartier village", "quartier", "village", "quartier / village")
            or ("quartier" in compact and "village" in compact)
        ):
            quartier_col = str(col)
    return region_col, ville_col, quartier_col


def save_progress_to_excel(
    excel_path: str | os.PathLike[str],
    db: AmenitiesDatabase,
    max_commodites: int = 100,
) -> Tuple[bool, str]:
    """
    Met à jour le fichier Excel d'origine (.xlsx) au fur et à mesure de l'extraction,
    en conservant toutes les colonnes existantes et en utilisant une écriture atomique
    (fichier temporaire + os.replace) pour éviter toute corruption en cas de coupure de courant.
    """
    target_path = Path(excel_path)
    if not target_path.exists():
        return False, f"Fichier Excel introuvable : {target_path}"
    if target_path.suffix.lower() not in (".xlsx", ".xls"):
        return False, "Seuls les fichiers .xlsx sont pris en charge pour la mise à jour directe."

    try:
        df_orig = pd.read_excel(target_path, engine="openpyxl")
    except Exception as exc:
        return False, f"Impossible de relire {target_path.name} ({exc})."

    region_col, ville_col, quartier_col = find_location_columns(list(df_orig.columns))
    if not ville_col or not quartier_col:
        return (
            False,
            f"Colonnes obligatoires introuvables dans {target_path.name} "
            "(attendues : Région, Ville / Commune, Quartier / Village).",
        )

    # Construire l'index des résultats déjà extraits dans SQLite
    all_records = db.get_all_results()
    lookup: Dict[Tuple[str, str], Dict[str, object]] = {
        (normalize_key(r["ville"]), normalize_key(r["quartier"])): r
        for r in all_records
    }

    max_cols = max(1, int(max_commodites))
    enriched_columns = (
        [
            "Latitude",
            "Longitude",
            "Statut",
            "Nb_Commodites",
            "Description_Quartier_FR",
            "Description_Quartier_EN",
            "Commodites_JSON",
        ]
        + [f"Commodite_{i + 1}" for i in range(max_cols)]
    )

    # Ajouter en une seule fois les colonnes enrichies manquantes (évite la fragmentation pandas)
    missing_cols = [col for col in enriched_columns if col not in df_orig.columns]
    if missing_cols:
        empty_df = pd.DataFrame(
            {col: [""] * len(df_orig) for col in missing_cols},
            index=df_orig.index,
            dtype=object,
        )
        df_orig = pd.concat([df_orig, empty_df], axis=1)

    for col in enriched_columns:
        df_orig[col] = df_orig[col].astype(object)

    updated_count = 0
    for idx, row in df_orig.iterrows():
        v_raw = str(row[ville_col]).strip()
        q_raw = str(row[quartier_col]).strip()
        key = (normalize_key(v_raw), normalize_key(q_raw))
        rec = lookup.get(key)
        if not rec:
            continue

        commodites = rec.get("commodites") or []
        df_orig.at[idx, "Latitude"] = rec.get("latitude")
        df_orig.at[idx, "Longitude"] = rec.get("longitude")
        df_orig.at[idx, "Statut"] = rec.get("statut", "")
        df_orig.at[idx, "Nb_Commodites"] = len(commodites)
        df_orig.at[idx, "Commodites_JSON"] = build_commodites_json(commodites)

        for c_idx in range(max_cols):
            col_name = f"Commodite_{c_idx + 1}"
            if c_idx < len(commodites):
                df_orig.at[idx, col_name] = format_commodite_label(commodites[c_idx])
            else:
                df_orig.at[idx, col_name] = ""

        df_orig.at[idx, "Description_Quartier_FR"] = generate_description_fr(
            v_raw, q_raw, commodites
        )
        df_orig.at[idx, "Description_Quartier_EN"] = generate_description_en(
            v_raw, q_raw, commodites
        )
        updated_count += 1

    # Écriture atomique via fichier temporaire dans le même dossier
    tmp_path = target_path.with_name(f".{target_path.stem}_saving_{os.getpid()}.xlsx")
    try:
        with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
            df_orig.to_excel(writer, index=False, sheet_name="Commodites_Quartiers")
            ws = writer.sheets["Commodites_Quartiers"]

            header_fill = PatternFill(
                start_color="1B4332", end_color="1B4332", fill_type="solid"
            )
            header_font = Font(color="FFFFFF", bold=True, size=11)
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions

            for col_idx, col_name in enumerate(df_orig.columns, start=1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(
                    horizontal="center", vertical="center", wrap_text=True
                )

                col_letter = get_column_letter(col_idx)
                if col_name in ("Description_Quartier_FR", "Description_Quartier_EN"):
                    ws.column_dimensions[col_letter].width = 55
                elif col_name == "Commodites_JSON":
                    ws.column_dimensions[col_letter].width = 40
                elif str(col_name).startswith("Commodite_"):
                    ws.column_dimensions[col_letter].width = 32
                elif normalize_key(str(col_name)) in (
                    "region",
                    "ville",
                    "ville / commune",
                    "quartier",
                    "quartier / village",
                ):
                    ws.column_dimensions[col_letter].width = 22
                else:
                    ws.column_dimensions[col_letter].width = 16

            for row_idx in range(2, len(df_orig) + 2):
                for col_idx, col_name in enumerate(df_orig.columns, start=1):
                    cell = ws.cell(row=row_idx, column=col_idx)
                    wrap = col_name in ("Description_Quartier_FR", "Description_Quartier_EN")
                    cell.alignment = Alignment(vertical="top", wrap_text=wrap)

        os.replace(tmp_path, target_path)
        return True, f"{target_path.name} mis à jour ({updated_count} quartier(s) enregistrés)."
    except PermissionError:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return (
            False,
            f"Impossible d'écrire dans {target_path.name} (fichier ouvert dans Excel). "
            "Fermez-le pour la prochaine sauvegarde automatique.",
        )
    except Exception as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return False, f"Erreur sauvegarde Excel ({exc})."
