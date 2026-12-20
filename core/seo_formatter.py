"""Formatage SEO/GEO anti-duplication (JSON, colonnes Excel et paragraphes FR/EN variés)."""

from __future__ import annotations

import hashlib
import io
import json
from collections import defaultdict
from typing import Any, Dict, List, Sequence

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


# Correspondance entre groupes de catégories et libellés éditoriaux FR / EN
CATEGORY_THEMES_FR: Dict[str, str] = {
    "Écoles, lycées et universités": "éducation et établissements scolaires",
    "Hôpitaux, cliniques et pharmacies": "santé et soins médicaux",
    "Supermarchés et marchés": "commerces et approvisionnement quotidien",
    "Banques et distributeurs (GAB)": "services bancaires et financiers",
    "Stations-service": "mobilité et stations-service",
    "Restaurants et boulangeries": "restauration et vie conviviale",
    "Lieux de culte et repères majeurs (carrefours)": "repères locaux et lieux de culte",
    "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie": "sécurité publique et forces de l'ordre",
    "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.": "services administratifs et démarches publiques",
    "Agences de voyages interurbains": "agences de voyages interurbains et transport",
    "Quincailleries et dépôts de matériaux": "quincailleries et matériaux de construction",
    "Pressings et blanchisseries": "pressings et services de blanchisserie",
    "Marchés et espaces commerciaux": "marchés et espaces commerciaux",
    "Autres commodités": "services de proximité",
}

CATEGORY_THEMES_EN: Dict[str, str] = {
    "Écoles, lycées et universités": "education and schools",
    "Hôpitaux, cliniques et pharmacies": "healthcare and pharmacies",
    "Supermarchés et marchés": "shopping and daily markets",
    "Banques et distributeurs (GAB)": "banking and financial services",
    "Stations-service": "fuel stations and urban mobility",
    "Restaurants et boulangeries": "dining and local bakeries",
    "Lieux de culte et repères majeurs (carrefours)": "local landmarks and places of worship",
    "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie": "public safety and law enforcement",
    "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.": "administrative services and public offices",
    "Agences de voyages interurbains": "intercity travel agencies and bus terminals",
    "Quincailleries et dépôts de matériaux": "hardware stores and building materials",
    "Pressings et blanchisseries": "dry cleaners and laundry services",
    "Marchés et espaces commerciaux": "markets and commercial hubs",
    "Autres commodités": "nearby essential services",
}


def _stable_index(seed_text: str, modulo: int) -> int:
    """Retourne un index déterministe basé sur le hachage SHA-256 du couple Ville/Quartier."""
    digest = hashlib.sha256(seed_text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, modulo)


def format_commodite_label(item: Dict[str, Any]) -> str:
    """Formate une commodité selon le modèle : Nom (Catégorie) - Note/5."""
    nom = str(item.get("nom") or "Établissement").strip()
    categorie = str(item.get("categorie") or item.get("categorie_groupe") or "Service").strip()
    note = str(item.get("note") or "N/A").strip()
    if note and note.upper() != "N/A":
        return f"{nom} ({categorie}) - {note}/5"
    return f"{nom} ({categorie}) - N/A"


def build_commodites_json(commodites: Sequence[Dict[str, Any]]) -> str:
    """Sérialise proprement les commodités structurées en JSON UTF-8."""
    cleaned: List[Dict[str, Any]] = []
    for item in commodites:
        entry: Dict[str, Any] = {
            "nom": str(item.get("nom") or "").strip(),
            "categorie": str(item.get("categorie") or "").strip(),
            "categorie_groupe": str(item.get("categorie_groupe") or "Autres commodités").strip(),
            "note": str(item.get("note") or "N/A").strip(),
            "avis": str(item.get("avis") or "0").strip(),
            "adresse_ou_repere": str(item.get("adresse_ou_repere") or "").strip(),
        }
        if isinstance(item.get("distance_km"), (int, float)):
            entry["distance_km"] = round(float(item["distance_km"]), 2)
        cleaned.append(entry)
    return json.dumps(cleaned, ensure_ascii=False)


def _group_by_category(commodites: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    grouped: Dict[str, List[str]] = defaultdict(list)
    for item in commodites:
        nom = str(item.get("nom") or "").strip()
        if not nom:
            continue
        grp = str(item.get("categorie_groupe") or "Autres commodités").strip()
        if nom not in grouped[grp]:
            grouped[grp].append(nom)
    return grouped


def _join_fr(items: Sequence[str]) -> str:
    clean = [x for x in items if x]
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f"{clean[0]} et {clean[1]}"
    return f"{', '.join(clean[:-1])} et {clean[-1]}"


def _join_en(items: Sequence[str]) -> str:
    clean = [x for x in items if x]
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f"{clean[0]} and {clean[1]}"
    return f"{', '.join(clean[:-1])}, and {clean[-1]}"


def generate_description_fr(
    ville: str, quartier: str, commodites: Sequence[Dict[str, Any]]
) -> str:
    """Génère un paragraphe SEO/GEO fluide et unique en français par templates rotatifs."""
    ville = str(ville).strip()
    quartier = str(quartier).strip()
    seed = f"FR::{ville.lower()}::{quartier.lower()}"

    if not commodites:
        fallback_templates = [
            f"Le quartier {quartier} à {ville} constitue un secteur résidentiel et urbain du Cameroun offrant un cadre de vie accessible aux habitants comme aux investisseurs immobiliers.",
            f"Situé dans la ville de {ville}, le secteur de {quartier} présente un potentiel immobilier attractif au sein du tissu urbain camerounais.",
            f"À {ville}, le quartier {quartier} s'inscrit dans la dynamique urbaine locale avec un accès progressif aux infrastructures et services de la ville.",
        ]
        return fallback_templates[_stable_index(seed, len(fallback_templates))]

    grouped = _group_by_category(commodites)
    # Construire des segments thématiques (2 noms max par thématique pour rester naturel)
    theme_clauses: List[str] = []
    ordered_groups = [
        "Écoles, lycées et universités",
        "Hôpitaux, cliniques et pharmacies",
        "Supermarchés et marchés",
        "Banques et distributeurs (GAB)",
        "Stations-service",
        "Restaurants et boulangeries",
        "Lieux de culte et repères majeurs (carrefours)",
        "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie",
        "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.",
        "Agences de voyages interurbains",
        "Quincailleries et dépôts de matériaux",
        "Pressings et blanchisseries",
        "Marchés et espaces commerciaux",
        "Autres commodités",
    ]
    for grp in ordered_groups:
        names = grouped.get(grp, [])
        if names:
            label = CATEGORY_THEMES_FR.get(grp, grp.lower())
            sample = _join_fr(names[:2])
            theme_clauses.append(f"en {label} ({sample})")

    # Compléter si d'autres groupes personnalisés existent
    for grp, names in grouped.items():
        if grp not in ordered_groups and names:
            sample = _join_fr(names[:2])
            theme_clauses.append(f"en {grp.lower()} ({sample})")

    primary_clauses = theme_clauses[:3]
    secondary_clauses = theme_clauses[3:6]
    all_names = [str(c.get("nom", "")).strip() for c in commodites if c.get("nom")]
    top_highlights = _join_fr(all_names[:4])
    count = len(commodites)

    intros = [
        f"Le quartier {quartier} à {ville} bénéficie d'un environnement complet comprenant notamment {_join_fr(primary_clauses)}.",
        f"Très apprécié à {ville}, le secteur de {quartier} regroupe des infrastructures essentielles {_join_fr(primary_clauses)}.",
        f"Situé à {ville}, {quartier} offre aux résidents un cadre de vie pratique grâce à sa proximité immédiate {_join_fr(primary_clauses)}.",
        f"Vivre ou investir à {quartier} ({ville}) permet de profiter d'un tissu urbain bien équipé, particulièrement {_join_fr(primary_clauses)}.",
        f"Au cœur de {ville}, le quartier {quartier} se distingue par la diversité de ses commodités de proximité, notamment {_join_fr(primary_clauses)}.",
        f"Recherché sur le marché immobilier de {ville}, {quartier} met à disposition des habitants de nombreux services {_join_fr(primary_clauses)}.",
    ]

    middles: List[str] = []
    if secondary_clauses:
        middles = [
            f" L'offre de quartier est complétée par des points d'intérêt {_join_fr(secondary_clauses)}.",
            f" On y retrouve également des adresses utiles {_join_fr(secondary_clauses)}.",
            f" Les déplacements et le quotidien y sont facilités par des équipements {_join_fr(secondary_clauses)}.",
            f" À cela s'ajoutent des commodités appréciées {_join_fr(secondary_clauses)}.",
        ]
    else:
        middles = [
            f" Parmi les repères locaux les plus identifiés figurent {top_highlights}.",
            f" Des adresses connues telles que {top_highlights} facilitent la vie quotidienne des riverains.",
            f" Le voisinage s'articule autour de repères accessibles comme {top_highlights}.",
        ]

    closings = [
        f" Avec {count} commodités majeures recensées à proximité immédiate, {quartier} représente une localisation stratégique pour louer ou acheter un bien immobilier à {ville}.",
        f" Cette concentration de {count} services et repères clés renforce l'attractivité résidentielle et locative de {quartier} à {ville}.",
        f" Grâce à ces {count} infrastructures de proximité, le quartier {quartier} répond efficacement aux attentes des familles, professionnels et investisseurs à {ville}.",
        f" L'accès rapide à ces {count} points de service fait de {quartier} l'un des secteurs pratiques de {ville} pour s'installer durablement.",
    ]

    intro = intros[_stable_index(seed + "::intro", len(intros))]
    middle = middles[_stable_index(seed + "::mid", len(middles))]
    closing = closings[_stable_index(seed + "::close", len(closings))]
    return f"{intro}{middle}{closing}"


def generate_description_en(
    ville: str, quartier: str, commodites: Sequence[Dict[str, Any]]
) -> str:
    """Generates a natural, unique English SEO/GEO paragraph using rotating templates."""
    ville = str(ville).strip()
    quartier = str(quartier).strip()
    seed = f"EN::{ville.lower()}::{quartier.lower()}"

    if not commodites:
        fallback_templates = [
            f"The {quartier} neighborhood in {ville} is a growing residential area in Cameroon offering convenient access to the city's urban network and real estate opportunities.",
            f"Located in {ville}, {quartier} provides an attractive residential setting for both homeowners and property investors in Cameroon.",
            f"In {ville}, the {quartier} district stands out as an accessible neighborhood integrated into the local urban landscape.",
        ]
        return fallback_templates[_stable_index(seed, len(fallback_templates))]

    grouped = _group_by_category(commodites)
    theme_clauses: List[str] = []
    ordered_groups = [
        "Écoles, lycées et universités",
        "Hôpitaux, cliniques et pharmacies",
        "Supermarchés et marchés",
        "Banques et distributeurs (GAB)",
        "Stations-service",
        "Restaurants et boulangeries",
        "Lieux de culte et repères majeurs (carrefours)",
        "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie",
        "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.",
        "Agences de voyages interurbains",
        "Quincailleries et dépôts de matériaux",
        "Pressings et blanchisseries",
        "Marchés et espaces commerciaux",
        "Autres commodités",
    ]
    for grp in ordered_groups:
        names = grouped.get(grp, [])
        if names:
            label = CATEGORY_THEMES_EN.get(grp, "local amenities")
            sample = _join_en(names[:2])
            theme_clauses.append(f"{label} ({sample})")

    for grp, names in grouped.items():
        if grp not in ordered_groups and names:
            sample = _join_en(names[:2])
            theme_clauses.append(f"local services ({sample})")

    primary_clauses = theme_clauses[:3]
    secondary_clauses = theme_clauses[3:6]
    all_names = [str(c.get("nom", "")).strip() for c in commodites if c.get("nom")]
    top_highlights = _join_en(all_names[:4])
    count = len(commodites)

    intros = [
        f"The {quartier} neighborhood in {ville} benefits from a well-rounded urban environment featuring {_join_en(primary_clauses)}.",
        f"Well-regarded in {ville}, the {quartier} district brings together essential everyday amenities including {_join_en(primary_clauses)}.",
        f"Located in {ville}, {quartier} offers residents a practical lifestyle with convenient access to {_join_en(primary_clauses)}.",
        f"Living or investing in {quartier} ({ville}) gives you immediate proximity to key neighborhood facilities such as {_join_en(primary_clauses)}.",
        f"Within {ville}, {quartier} stands out for its variety of nearby conveniences, particularly {_join_en(primary_clauses)}.",
        f"Popular on the {ville} real estate market, {quartier} provides residents with reliable access to {_join_en(primary_clauses)}.",
    ]

    if secondary_clauses:
        middles = [
            f" Daily life is further supported by nearby {_join_en(secondary_clauses)}.",
            f" Residents also enjoy easy access to {_join_en(secondary_clauses)}.",
            f" The neighborhood is additionally well served by {_join_en(secondary_clauses)}.",
            f" Everyday convenience is enhanced by {_join_en(secondary_clauses)}.",
        ]
    else:
        middles = [
            f" Notable local landmarks include {top_highlights}.",
            f" Well-known spots such as {top_highlights} make everyday errands straightforward.",
            f" The surrounding area is anchored by accessible locations like {top_highlights}.",
        ]

    closings = [
        f" With {count} key amenities mapped nearby, {quartier} is a prime location for renting or buying property in {ville}.",
        f" This concentration of {count} essential services strengthens both residential comfort and rental demand in {quartier}, {ville}.",
        f" Backed by {count} nearby facilities, {quartier} meets the everyday needs of families, professionals, and real estate investors in {ville}.",
        f" Easy access to these {count} local amenities makes {quartier} a highly practical area to settle in {ville}.",
    ]

    intro = intros[_stable_index(seed + "::intro", len(intros))]
    middle = middles[_stable_index(seed + "::mid", len(middles))]
    closing = closings[_stable_index(seed + "::close", len(closings))]
    return f"{intro}{middle}{closing}"


def build_export_dataframe(
    records: Sequence[Dict[str, Any]], max_commodites: int = 100
) -> pd.DataFrame:
    """Construit le DataFrame complet enrichi prêt pour l'export Excel / CSV."""
    max_cols = max(1, int(max_commodites))
    rows: List[Dict[str, Any]] = []

    for rec in records:
        region = str(rec.get("region") or "").strip()
        ville = str(rec.get("ville") or "").strip()
        quartier = str(rec.get("quartier") or "").strip()
        commodites = rec.get("commodites") or []
        if isinstance(commodites, str):
            try:
                commodites = json.loads(commodites)
            except json.JSONDecodeError:
                commodites = []

        row: Dict[str, Any] = {
            "Région": region,
            "Ville / Commune": ville,
            "Quartier / Village": quartier,
            "Latitude": rec.get("latitude"),
            "Longitude": rec.get("longitude"),
            "Statut": rec.get("statut", ""),
            "Nb_Commodites": len(commodites),
            "Commodites_JSON": build_commodites_json(commodites),
        }

        for idx in range(max_cols):
            col_name = f"Commodite_{idx + 1}"
            if idx < len(commodites):
                row[col_name] = format_commodite_label(commodites[idx])
            else:
                row[col_name] = ""

        row["Description_Quartier_FR"] = generate_description_fr(
            ville, quartier, commodites
        )
        row["Description_Quartier_EN"] = generate_description_en(
            ville, quartier, commodites
        )
        rows.append(row)

    columns = (
        [
            "Région",
            "Ville / Commune",
            "Quartier / Village",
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
    return pd.DataFrame(rows, columns=columns)


def export_to_excel_bytes(df: pd.DataFrame) -> bytes:
    """Exporte le DataFrame en fichier Excel (.xlsx) mis en forme en mémoire."""
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Commodites_Quartiers")
        ws = writer.sheets["Commodites_Quartiers"]

        header_fill = PatternFill(start_color="1B4332", end_color="1B4332", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True, size=11)

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

        for col_idx, col_name in enumerate(df.columns, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            # Largeur adaptée selon le type de colonne
            col_letter = get_column_letter(col_idx)
            if col_name in ("Description_Quartier_FR", "Description_Quartier_EN"):
                ws.column_dimensions[col_letter].width = 55
            elif col_name == "Commodites_JSON":
                ws.column_dimensions[col_letter].width = 40
            elif col_name.startswith("Commodite_"):
                ws.column_dimensions[col_letter].width = 32
            elif col_name in ("Région", "Ville / Commune", "Quartier / Village", "Ville", "Quartier"):
                ws.column_dimensions[col_letter].width = 22
            else:
                ws.column_dimensions[col_letter].width = 15

        # Alignement des cellules de données
        for row_idx in range(2, len(df) + 2):
            for col_idx, col_name in enumerate(df.columns, start=1):
                cell = ws.cell(row=row_idx, column=col_idx)
                wrap = col_name in ("Description_Quartier_FR", "Description_Quartier_EN")
                cell.alignment = Alignment(vertical="top", wrap_text=wrap)

    output.seek(0)
    return output.getvalue()


def export_to_csv_bytes(df: pd.DataFrame) -> bytes:
    """Exporte le DataFrame en CSV UTF-8 avec BOM pour une ouverture propre dans Excel Windows."""
    return df.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig")
