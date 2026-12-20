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
from core.excel_sync import save_progress_to_excel
from core.recovery import (
    acquire_worker_lock,
    get_active_worker_info,
    load_recovery_state,
    mark_recovery_inactive,
    record_completed_key,
    release_worker_lock,
    save_recovery_state,
)
from core.scraper import (
    CATEGORIES_CONFIG,
    ScraperConfig,
    deduplicate_and_select,
    filter_by_neighborhood,
    haversine_km,
    normalize_place_name,
    parse_coords_from_url,
    parse_pin_coords_from_url,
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

    def test_pin_coords_haversine_and_strict_neighborhood_filter(self) -> None:
        # Bastos, Yaoundé center
        bastos_lat, bastos_lon = 3.8924, 11.5142
        url_near = "https://www.google.com/maps/place/Clinique+Bastos/data=!4m7!3m6!1s0x0:0x0!8m2!3d3.8950!4d11.5160!16s"
        url_far = "https://www.google.com/maps/place/TotalEnergies+Biyem+Assi/data=!4m7!3m6!1s0x0:0x0!8m2!3d3.8350!4d11.4880!16s"

        p_lat, p_lon = parse_pin_coords_from_url(url_near)
        self.assertAlmostEqual(p_lat or 0.0, 3.895, places=3)
        self.assertAlmostEqual(p_lon or 0.0, 11.516, places=3)
        self.assertLess(haversine_km(bastos_lat, bastos_lon, p_lat or 0.0, p_lon or 0.0), 1.0)

        candidates = [
            {"nom": "Clinique Bastos", "adresse_ou_repere": "Bastos", "href": url_near},
            {"nom": "TotalEnergies Biyem Assi", "adresse_ou_repere": "Biyem-Assi", "href": url_far},
            {"nom": "Pressing Douala", "adresse_ou_repere": "Akwa, Douala", "href": url_near},
        ]
        kept, rejected = filter_by_neighborhood(
            candidates,
            ville="Yaoundé",
            quartier="Bastos",
            center_lat=bastos_lat,
            center_lon=bastos_lon,
            max_radius_km=2.5,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["nom"], "Clinique Bastos")
        self.assertIn("distance_km", kept[0])
        self.assertEqual(rejected, 2)

        # Cas sans GPS : rejette les lieux Yaoundé qui polluent Bafia
        kept_no_gps, rej_no_gps = filter_by_neighborhood(
            [
                {"nom": "Restaurant à Yaoundé", "adresse_ou_repere": "Mvog Ada"},
                {"nom": "Sous-préfecture de Bafia", "adresse_ou_repere": "Centre Bafia"},
            ],
            ville="Bafia",
            quartier="Bafia",
            center_lat=None,
            center_lon=None,
            max_radius_km=2.5,
        )
        self.assertEqual(len(kept_no_gps), 1)
        self.assertEqual(kept_no_gps[0]["nom"], "Sous-préfecture de Bafia")
        self.assertEqual(rej_no_gps, 1)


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
                "region": "Centre",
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
        self.assertIn("Région", df.columns)
        self.assertIn("Ville / Commune", df.columns)
        self.assertIn("Quartier / Village", df.columns)
        self.assertIn("Commodites_JSON", df.columns)
        self.assertIn("Commodite_1", df.columns)
        self.assertIn("Commodite_10", df.columns)
        self.assertIn("Description_Quartier_FR", df.columns)
        self.assertIn("Description_Quartier_EN", df.columns)

        xlsx_bytes = export_to_excel_bytes(df)
        self.assertGreater(len(xlsx_bytes), 1000)
        df_reloaded = pd.read_excel(pd.io.common.BytesIO(xlsx_bytes), engine="openpyxl")
        self.assertEqual(df_reloaded.loc[0, "Région"], "Centre")
        self.assertEqual(df_reloaded.loc[0, "Quartier / Village"], "Bastos")

        csv_bytes = export_to_csv_bytes(df)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM
        self.assertIn("Yaoundé".encode("utf-8"), csv_bytes)


class TestExcelSyncAndRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db = AmenitiesDatabase(self.tmp_path / "sync_test.db")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_save_progress_to_original_excel_preserves_columns(self) -> None:
        excel_path = self.tmp_path / "quartiers_origine.xlsx"
        df_orig = pd.DataFrame(
            [
                {
                    "Région": "Centre",
                    "Ville / Commune": "Yaoundé",
                    "Quartier / Village": "Bastos",
                },
                {
                    "Région": "Centre",
                    "Ville / Commune": "Yaoundé",
                    "Quartier / Village": "Odza",
                },
            ]
        )
        df_orig.to_excel(excel_path, index=False, engine="openpyxl")

        # Enregistrer seulement Bastos dans SQLite
        self.db.save_quartier(
            ville="Yaoundé",
            quartier="Bastos",
            latitude=3.87346,
            longitude=11.50912,
            commodites=[
                {
                    "nom": "Pharmacie Du Soleil",
                    "categorie": "Pharmacie",
                    "categorie_groupe": "Hôpitaux, cliniques et pharmacies",
                    "note": "4.0",
                    "avis": "85",
                    "adresse_ou_repere": "Ave Ahidjo",
                }
            ],
            statut="SUCCESS",
            region="Centre",
        )

        ok, msg = save_progress_to_excel(excel_path, self.db, max_commodites=5)
        self.assertTrue(ok, msg)

        reloaded = pd.read_excel(excel_path, engine="openpyxl")
        # Les 3 colonnes d'origine sont préservées
        self.assertIn("Région", reloaded.columns)
        self.assertIn("Ville / Commune", reloaded.columns)
        self.assertIn("Quartier / Village", reloaded.columns)
        self.assertEqual(reloaded.loc[0, "Région"], "Centre")
        self.assertEqual(reloaded.loc[1, "Quartier / Village"], "Odza")
        # Bastos enrichi, Odza laissé vide, et descriptions FR/EN placées avant Commodite_1
        self.assertEqual(reloaded.loc[0, "Statut"], "SUCCESS")
        self.assertEqual(int(reloaded.loc[0, "Nb_Commodites"]), 1)
        self.assertIn("Pharmacie Du Soleil", str(reloaded.loc[0, "Commodite_1"]))
        self.assertIn("Bastos", str(reloaded.loc[0, "Description_Quartier_FR"]))
        self.assertIn("Bastos", str(reloaded.loc[0, "Description_Quartier_EN"]))
        cols = list(reloaded.columns)
        self.assertLess(cols.index("Description_Quartier_FR"), cols.index("Commodite_1"))
        self.assertLess(cols.index("Description_Quartier_EN"), cols.index("Commodite_1"))
        self.assertTrue(pd.isna(reloaded.loc[1, "Statut"]) or reloaded.loc[1, "Statut"] == "")

    def test_recovery_state_lifecycle(self) -> None:
        state_file = self.tmp_path / "session_state.json"
        cfg = ScraperConfig(min_commodites=8, max_commodites=20, delay_min=2.0, delay_max=4.0)
        save_recovery_state(
            active=True,
            source_excel_path=str(self.tmp_path / "test.xlsx"),
            pairs=[("Yaoundé", "Bastos"), ("Douala", "Akwa")],
            config=cfg,
            save_to_excel=True,
            state_path=state_file,
        )
        loaded = load_recovery_state(state_file)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertTrue(loaded["active"])
        self.assertEqual(len(loaded["pairs"]), 2)
        self.assertEqual(loaded["config"]["max_commodites"], 20)

        record_completed_key("yaounde||bastos", state_path=state_file)
        loaded_mid = load_recovery_state(state_file)
        assert loaded_mid is not None
        self.assertIn("yaounde||bastos", loaded_mid["completed_keys"])

        mark_recovery_inactive(state_file)
        loaded_after = load_recovery_state(state_file)
        assert loaded_after is not None
        self.assertFalse(loaded_after["active"])

    def test_defaults_and_worker_lock_lifecycle(self) -> None:
        default_cfg = ScraperConfig()
        self.assertEqual(default_cfg.min_commodites, 5)
        self.assertEqual(default_cfg.max_commodites, 100)

        lock_file = self.tmp_path / "worker.lock"
        self.assertIsNone(get_active_worker_info(lock_file))
        self.assertTrue(acquire_worker_lock("unit_test", lock_path=lock_file))
        info = get_active_worker_info(lock_file)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info["source"], "unit_test")
        release_worker_lock(lock_path=lock_file)
        self.assertIsNone(get_active_worker_info(lock_file))


if __name__ == "__main__":
    unittest.main()
