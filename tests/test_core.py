"""Suite de tests unitaires pour CamerounMaison Amenities Extractor."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

# Ajouter la racine du projet au PYTHONPATH
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.database import AmenitiesDatabase, normalize_key
from core.scraper import (
    CATEGORIES_CONFIG,
    deduplicate_and_select,
    normalize_place_name,
    parse_coords_from_url,
    relevance_sort_key,
)
from core.seo_formatter import (
    build_commodites_json,
    build_export_dataframe,
    export_to_csv_bytes,
    export_to_excel_bytes,
    format_commodite_label,
    generate_description_en,
    generate_description_fr,
)


class TestDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_cache.db"
        self.db = AmenitiesDatabase(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_normalize_key_accents_and_case(self) -> None:
        self.assertEqual(normalize_key("  Yaoundé  "), "yaounde")
        self.assertEqual(normalize_key("YAOUNDE"), "yaounde")
        self.assertEqual(normalize_key("Nkolbisson"), "nkolbisson")

    def test_save_retrieve_and_cache_validity(self) -> None:
        sample_items = [
            {
                "nom": f"Pharmacie {i}",
                "categorie": "Pharmacie",
                "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                "note": "4.5",
                "avis": "32",
                "adresse_ou_repere": "Carrefour Bastos",
            }
            for i in range(10)
        ]
        self.db.save_quartier(
            ville="Yaoundé",
            quartier="Bastos",
            latitude=3.8921,
            longitude=11.5142,
            commodites=sample_items,
            statut="SUCCESS",
        )

        # Recherche insensible à la casse et aux accents
        self.assertTrue(self.db.is_valid_cache("yaounde", "bastos", min_commodites=8))
        self.assertFalse(self.db.is_valid_cache("yaounde", "bastos", min_commodites=12))

        cached = self.db.get_cached_quartier("YAOUNDE", "Bastos")
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertEqual(cached["nb_commodites"], 10)
        self.assertAlmostEqual(cached["latitude"], 3.8921, places=4)

        stats = self.db.get_stats()
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["success"], 1)
        self.assertEqual(stats["total_commodites"], 10)

        deleted = self.db.clear_cache()
        self.assertEqual(deleted, 1)
        self.assertIsNone(self.db.get_cached_quartier("Yaoundé", "Bastos"))


class TestScraperHelpers(unittest.TestCase):
    def test_parse_coords_from_url(self) -> None:
        url = "https://www.google.com/maps/place/Bastos,+Yaound%C3%A9/@3.8924512,11.5138921,15z/data=!3m1"
        lat, lon = parse_coords_from_url(url)
        self.assertAlmostEqual(lat or 0.0, 3.892451, places=5)
        self.assertAlmostEqual(lon or 0.0, 11.513892, places=5)
        self.assertEqual(parse_coords_from_url("https://www.google.com/maps"), (None, None))

    def test_deduplicate_and_balanced_truncation(self) -> None:
        raw = []
        # 12 pharmacies + 5 écoles + 4 banques + 1 doublon
        for i in range(12):
            raw.append(
                {
                    "nom": f"Pharmacie N°{i}",
                    "categorie": "Pharmacie",
                    "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                    "note": str(round(4.0 + (i % 5) * 0.2, 1)),
                    "avis": str(10 + i * 5),
                    "adresse_ou_repere": "Rue Principale",
                }
            )
        # Doublon avec moins d'avis
        raw.append(
            {
                "nom": "pharmacie n 1",
                "categorie": "Pharmacie",
                "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                "note": "3.0",
                "avis": "2",
                "adresse_ou_repere": "",
            }
        )
        for i in range(5):
            raw.append(
                {
                    "nom": f"Lycée {i}",
                    "categorie": "Lycée",
                    "categorie_groupe": "Écoles, lycées et universités",
                    "note": "4.6",
                    "avis": str(50 + i),
                    "adresse_ou_repere": "Avenue Kennedy",
                }
            )
        for i in range(4):
            raw.append(
                {
                    "nom": f"Banque {i}",
                    "categorie": "Banque",
                    "categorie_groupe": "Banques et distributeurs (GAB)",
                    "note": "4.2",
                    "avis": str(25 + i),
                    "adresse_ou_repere": "Centre-ville",
                }
            )

        selected = deduplicate_and_select(raw, max_commodites=9)
        self.assertEqual(len(selected), 9)

        # Vérifier l'équilibre entre les 3 catégories (3 de chaque grâce au round-robin)
        groups = [item["categorie_groupe"] for item in selected]
        self.assertEqual(groups.count("Hôpitaux, cliniques et pharmacies"), 3)
        self.assertEqual(groups.count("Écoles, lycées et universités"), 3)
        self.assertEqual(groups.count("Banques et distributeurs (GAB)"), 3)

        # Vérifier qu'il n'y a aucun doublon normalisé
        norm_names = [normalize_place_name(item["nom"]) for item in selected]
        self.assertEqual(len(norm_names), len(set(norm_names)))

    def test_categories_config_complete(self) -> None:
        self.assertEqual(len(CATEGORIES_CONFIG), 13)
        self.assertIn(
            "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie",
            CATEGORIES_CONFIG,
        )
        self.assertIn(
            "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.",
            CATEGORIES_CONFIG,
        )
        self.assertIn(
            "Agences de voyages interurbains",
            CATEGORIES_CONFIG,
        )
        self.assertIn(
            "Quincailleries et dépôts de matériaux",
            CATEGORIES_CONFIG,
        )
        self.assertIn(
            "Pressings et blanchisseries",
            CATEGORIES_CONFIG,
        )
        self.assertIn(
            "Marchés et espaces commerciaux",
            CATEGORIES_CONFIG,
        )

    def test_relevance_sort_key(self) -> None:
        rated = {"note": "4.5", "avis": "100", "adresse_ou_repere": "A"}
        unrated = {"note": "N/A", "avis": "0", "adresse_ou_repere": "A"}
        self.assertGreater(relevance_sort_key(rated), relevance_sort_key(unrated))


class TestSeoFormatter(unittest.TestCase):
    def test_format_label_and_json(self) -> None:
        item = {
            "nom": "Pharmacie du Soleil",
            "categorie": "Pharmacie",
            "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
            "note": "4.3",
            "avis": "45",
            "adresse_ou_repere": "Bastos",
        }
        self.assertEqual(
            format_commodite_label(item),
            "Pharmacie du Soleil (Pharmacie) - 4.3/5",
        )
        parsed = json.loads(build_commodites_json([item]))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["nom"], "Pharmacie du Soleil")

    def test_descriptions_unique_and_non_empty(self) -> None:
        commodites = [
            {
                "nom": "Lycée de Bastos",
                "categorie": "Lycée",
                "categorie_groupe": "Écoles, lycées et universités",
                "note": "4.4",
                "avis": "60",
                "adresse_ou_repere": "Bastos",
            },
            {
                "nom": "Pharmacie du Soleil",
                "categorie": "Pharmacie",
                "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                "note": "4.3",
                "avis": "45",
                "adresse_ou_repere": "Bastos",
            },
            {
                "nom": "Super U Bastos",
                "categorie": "Supermarché",
                "categorie_groupe": "Supermarchés et marchés",
                "note": "4.2",
                "avis": "120",
                "adresse_ou_repere": "Bastos",
            },
        ]
        fr_1 = generate_description_fr("Yaoundé", "Bastos", commodites)
        fr_2 = generate_description_fr("Yaoundé", "Odza", commodites)
        en_1 = generate_description_en("Yaoundé", "Bastos", commodites)

        self.assertIn("Bastos", fr_1)
        self.assertIn("Yaoundé", fr_1)
        self.assertIn("Pharmacie du Soleil", fr_1)
        self.assertNotEqual(fr_1, fr_2)
        self.assertIn("Bastos", en_1)
        self.assertIn("Yaoundé", en_1)

    def test_export_dataframe_excel_and_csv(self) -> None:
        records = [
            {
                "ville": "Yaoundé",
                "quartier": "Bastos",
                "latitude": 3.892,
                "longitude": 11.514,
                "statut": "SUCCESS",
                "commodites": [
                    {
                        "nom": "Pharmacie du Soleil",
                        "categorie": "Pharmacie",
                        "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                        "note": "4.3",
                        "avis": "45",
                        "adresse_ou_repere": "Bastos",
                    }
                ],
            }
        ]
        df = build_export_dataframe(records, max_commodites=10)
        self.assertIn("Commodites_JSON", df.columns)
        self.assertIn("Commodite_1", df.columns)
        self.assertIn("Commodite_10", df.columns)
        self.assertIn("Description_Quartier_FR", df.columns)
        self.assertIn("Description_Quartier_EN", df.columns)

        xlsx_bytes = export_to_excel_bytes(df)
        self.assertGreater(len(xlsx_bytes), 1000)
        df_reloaded = pd.read_excel(pd.io.common.BytesIO(xlsx_bytes), engine="openpyxl")
        self.assertEqual(df_reloaded.loc[0, "Quartier"], "Bastos")

        csv_bytes = export_to_csv_bytes(df)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM
        self.assertIn("Yaoundé".encode("utf-8"), csv_bytes)


if __name__ == "__main__":
    unittest.main()
