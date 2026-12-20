"""Gestion de la base de données SQLite locale (cache, reprise après arrêt, export)."""

from __future__ import annotations

import json
import os
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple


DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cache_commodites.db"


def normalize_key(text: str) -> str:
    """Normalise un nom de ville ou quartier pour les comparaisons sans doublons."""
    if not text:
        return ""
    cleaned = " ".join(str(text).strip().split())
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return ascii_only.lower().strip()


class AmenitiesDatabase:
    """Interface SQLite thread-safe pour le cache et la reprise d'extraction."""

    def __init__(self, db_path: Optional[str | os.PathLike[str]] = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Initialise le schéma SQLite s'il n'existe pas."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quartiers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    region TEXT DEFAULT '',
                    ville TEXT NOT NULL,
                    quartier TEXT NOT NULL,
                    ville_norm TEXT NOT NULL,
                    quartier_norm TEXT NOT NULL,
                    latitude REAL,
                    longitude REAL,
                    statut TEXT NOT NULL,
                    nb_commodites INTEGER DEFAULT 0,
                    commodites_json TEXT DEFAULT '[]',
                    message_erreur TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(ville_norm, quartier_norm)
                );
                """
            )
            # Migration douce si une base existante n'a pas encore la colonne region
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(quartiers);").fetchall()
            }
            if "region" not in cols:
                conn.execute("ALTER TABLE quartiers ADD COLUMN region TEXT DEFAULT '';")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_quartiers_lookup
                ON quartiers (ville_norm, quartier_norm);
                """
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        commodites: List[Dict[str, Any]] = []
        raw_json = row["commodites_json"] or "[]"
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                commodites = parsed
        except json.JSONDecodeError:
            commodites = []

        return {
            "id": row["id"],
            "region": row["region"] if "region" in row.keys() and row["region"] else "",
            "ville": row["ville"],
            "quartier": row["quartier"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "statut": row["statut"],
            "nb_commodites": row["nb_commodites"],
            "commodites": commodites,
            "commodites_json": raw_json,
            "message_erreur": row["message_erreur"] or "",
            "updated_at": row["updated_at"],
        }

    def get_cached_quartier(self, ville: str, quartier: str) -> Optional[Dict[str, Any]]:
        """Récupère l'enregistrement en cache pour un couple (Ville, Quartier)."""
        v_norm = normalize_key(ville)
        q_norm = normalize_key(quartier)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM quartiers
                WHERE ville_norm = ? AND quartier_norm = ?
                """,
                (v_norm, q_norm),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def is_valid_cache(self, ville: str, quartier: str, min_commodites: int) -> bool:
        """Vérifie si un quartier est déjà en cache avec statut SUCCESS et >= Minimum."""
        cached = self.get_cached_quartier(ville, quartier)
        if not cached:
            return False
        return (
            cached["statut"] == "SUCCESS"
            and int(cached["nb_commodites"]) >= int(min_commodites)
        )

    def save_quartier(
        self,
        ville: str,
        quartier: str,
        latitude: Optional[float],
        longitude: Optional[float],
        commodites: List[Dict[str, Any]],
        statut: str,
        message_erreur: str = "",
        region: str = "",
    ) -> None:
        """Insère ou met à jour un quartier dans SQLite immédiatement."""
        r_clean = " ".join(str(region or "").strip().split())
        v_clean = " ".join(str(ville).strip().split())
        q_clean = " ".join(str(quartier).strip().split())
        v_norm = normalize_key(v_clean)
        q_norm = normalize_key(q_clean)
        commodites_json = json.dumps(commodites, ensure_ascii=False)
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO quartiers (
                    region, ville, quartier, ville_norm, quartier_norm,
                    latitude, longitude, statut, nb_commodites,
                    commodites_json, message_erreur, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ville_norm, quartier_norm) DO UPDATE SET
                    region = CASE WHEN excluded.region != '' THEN excluded.region ELSE quartiers.region END,
                    ville = excluded.ville,
                    quartier = excluded.quartier,
                    latitude = excluded.latitude,
                    longitude = excluded.longitude,
                    statut = excluded.statut,
                    nb_commodites = excluded.nb_commodites,
                    commodites_json = excluded.commodites_json,
                    message_erreur = excluded.message_erreur,
                    updated_at = excluded.updated_at;
                """,
                (
                    r_clean,
                    v_clean,
                    q_clean,
                    v_norm,
                    q_norm,
                    latitude,
                    longitude,
                    statut,
                    len(commodites),
                    commodites_json,
                    message_erreur,
                    now_iso,
                ),
            )

    def get_all_results(self) -> List[Dict[str, Any]]:
        """Retourne tous les quartiers enregistrés dans la base locale."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM quartiers ORDER BY id ASC;"
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_results_for_pairs(
        self, pairs: Sequence[Tuple[str, str]]
    ) -> List[Dict[str, Any]]:
        """Retourne les résultats en cache correspondant aux couples (Ville, Quartier) fournis."""
        if not pairs:
            return []
        all_rows = self.get_all_results()
        lookup: Dict[Tuple[str, str], Dict[str, Any]] = {
            (normalize_key(r["ville"]), normalize_key(r["quartier"])): r
            for r in all_rows
        }
        ordered: List[Dict[str, Any]] = []
        seen = set()
        for ville, quartier in pairs:
            key = (normalize_key(ville), normalize_key(quartier))
            if key in lookup and key not in seen:
                ordered.append(lookup[key])
                seen.add(key)
        return ordered

    def get_stats(self) -> Dict[str, int]:
        """Retourne les statistiques globales du cache SQLite."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN statut = 'SUCCESS' THEN 1 ELSE 0 END) AS success,
                    SUM(CASE WHEN statut = 'PARTIAL' THEN 1 ELSE 0 END) AS partial,
                    SUM(CASE WHEN statut = 'ERROR' THEN 1 ELSE 0 END) AS error,
                    COALESCE(SUM(nb_commodites), 0) AS total_commodites
                FROM quartiers;
                """
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "success": int(row["success"] or 0),
            "partial": int(row["partial"] or 0),
            "error": int(row["error"] or 0),
            "total_commodites": int(row["total_commodites"] or 0),
        }

    def clear_cache(self) -> int:
        """Vide intégralement la table des quartiers et retourne le nombre supprimé."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM quartiers;")
            deleted = cur.rowcount if cur.rowcount is not None else 0
        return deleted
