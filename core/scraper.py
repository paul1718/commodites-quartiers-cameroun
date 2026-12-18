"""Moteur de scraping Google Maps via Playwright (headless, optimisé Windows 8 Go RAM)."""

from __future__ import annotations

import random
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

# Configuration des 7 catégories ciblées du Cahier des Charges
CATEGORIES_CONFIG: Dict[str, List[str]] = {
    "Écoles, lycées et universités": ["école lycée", "université"],
    "Hôpitaux, cliniques et pharmacies": ["hôpital clinique", "pharmacie"],
    "Supermarchés et marchés": ["supermarché", "marché"],
    "Banques et distributeurs (GAB)": ["banque", "distributeur GAB"],
    "Stations-service": ["station service"],
    "Restaurants et boulangeries": ["restaurant", "boulangerie"],
    "Lieux de culte et repères majeurs (carrefours)": ["église mosquée", "carrefour"],
    "Sécurité : Commissariats de sécurité publique, brigades de gendarmerie": [
        "commissariat de police",
        "brigade de gendarmerie",
    ],
    "Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.": [
        "mairie sous-préfecture préfecture",
        "centre des impôts",
    ],
    "Agences de voyages interurbains": [
        "agence de voyage bus",
        "gare routière transport interurbain",
    ],
    "Quincailleries et dépôts de matériaux": [
        "quincaillerie matériaux de construction",
        "dépôt de matériaux ciment",
    ],
    "Pressings et blanchisseries": [
        "pressing blanchisserie",
        "laverie pressing",
    ],
    "Marchés et espaces commerciaux": [
        "marché centre commercial",
        "espace commercial boutique",
    ],
}

# Requêtes d'élargissement progressif si le total < Minimum
BROADENING_QUERIES: List[Tuple[str, int]] = [
    ("commodités {quartier} {ville} Cameroun", 14),
    ("commerce {quartier} {ville} Cameroun", 14),
    ("services {quartier} {ville} Cameroun", 14),
    ("points d'intérêt {quartier} {ville} Cameroun", 13),
    ("pharmacie école supermarché {quartier} {ville} Cameroun", 13),
    ("centre commercial banque restaurant {ville} Cameroun", 13),
]

USER_AGENT_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CONTEXT_ROTATION_LIMIT = 20
MAX_RETRIES = 2  # 2 tentatives automatiques supplémentaires après échec (3 essais max)

COORDS_REGEX = re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+),(\d+(?:\.\d+)?)(z|m)")


@dataclass
class ScraperConfig:
    """Paramètres d'exécution du moteur Playwright."""

    min_commodites: int = 8
    max_commodites: int = 15
    categories: List[str] = field(default_factory=lambda: list(CATEGORIES_CONFIG.keys()))
    delay_min: float = 2.0
    delay_max: float = 5.0
    navigation_timeout_ms: int = 25000
    headless: bool = True
    context_rotation_limit: int = CONTEXT_ROTATION_LIMIT


def normalize_place_name(name: str) -> str:
    """Normalise un nom d'établissement pour le dédoublonnage robuste."""
    if not name:
        return ""
    cleaned = " ".join(str(name).strip().split())
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    alnum = re.sub(r"[^a-z0-9\s]", " ", ascii_only.lower())
    return " ".join(alnum.split())


def parse_coords_from_url(url: str) -> Tuple[Optional[float], Optional[float]]:
    """Extrait (latitude, longitude) depuis une URL Google Maps (@lat,lon,zoom)."""
    if not url:
        return None, None
    match = COORDS_REGEX.search(url)
    if not match:
        return None, None
    try:
        lat = round(float(match.group(1)), 6)
        lon = round(float(match.group(2)), 6)
        return lat, lon
    except ValueError:
        return None, None


def _parse_float_note(note_str: Any) -> Tuple[int, float]:
    """Retourne (has_note, note_value) pour le tri par pertinence."""
    raw = str(note_str or "").strip().replace(",", ".")
    if not raw or raw.upper() == "N/A":
        return 0, 0.0
    match = re.search(r"(\d+(?:\.\d+)?)", raw)
    if not match:
        return 0, 0.0
    try:
        val = float(match.group(1))
        if 0.0 < val <= 5.0:
            return 1, val
    except ValueError:
        pass
    return 0, 0.0


def _parse_int_avis(avis_str: Any) -> int:
    """Extrait le nombre d'avis en entier (ex: '(1 240)' -> 1240)."""
    raw = str(avis_str or "").strip()
    digits = re.sub(r"[^\d]", "", raw)
    if not digits:
        return 0
    try:
        return int(digits)
    except ValueError:
        return 0


def relevance_sort_key(item: Dict[str, Any]) -> Tuple[int, float, int, int]:
    """Clé de tri décroissante : présence de note, valeur de note, nb d'avis, présence d'adresse."""
    has_note, note_val = _parse_float_note(item.get("note"))
    avis_val = _parse_int_avis(item.get("avis"))
    has_addr = 1 if str(item.get("adresse_ou_repere") or "").strip() else 0
    return (has_note, note_val, avis_val, has_addr)


def deduplicate_and_select(
    raw_items: Sequence[Dict[str, Any]],
    max_commodites: int,
) -> List[Dict[str, Any]]:
    """
    Dédoublonne par nom d'établissement, trie par pertinence et tronque de manière
    équilibrée entre les catégories (round-robin) afin d'éviter la sur-représentation
    d'une seule catégorie.
    """
    best_by_name: Dict[str, Dict[str, Any]] = {}
    for item in raw_items:
        nom = str(item.get("nom") or "").strip()
        key = normalize_place_name(nom)
        if not key or len(key) < 2:
            continue

        # Standardiser les champs
        _, note_val = _parse_float_note(item.get("note"))
        note_clean = f"{note_val:.1f}" if note_val > 0 else "N/A"
        avis_clean = str(_parse_int_avis(item.get("avis")))
        candidate = {
            "nom": nom,
            "categorie": str(item.get("categorie") or item.get("categorie_groupe") or "Service").strip(),
            "categorie_groupe": str(item.get("categorie_groupe") or "Autres commodités").strip(),
            "note": note_clean,
            "avis": avis_clean,
            "adresse_ou_repere": str(item.get("adresse_ou_repere") or "").strip(),
        }

        existing = best_by_name.get(key)
        if existing is None or relevance_sort_key(candidate) > relevance_sort_key(existing):
            best_by_name[key] = candidate

    deduped = list(best_by_name.values())
    if not deduped:
        return []

    max_limit = max(1, int(max_commodites))
    if len(deduped) <= max_limit:
        deduped.sort(key=relevance_sort_key, reverse=True)
        return deduped

    # Regrouper par catégorie et trier chaque groupe par pertinence décroissante
    by_group: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in deduped:
        by_group[item["categorie_groupe"]].append(item)

    for grp_items in by_group.values():
        grp_items.sort(key=relevance_sort_key, reverse=True)

    # Ordonner les groupes par qualité de leur meilleur établissement
    ordered_groups = sorted(
        by_group.keys(),
        key=lambda g: relevance_sort_key(by_group[g][0]),
        reverse=True,
    )

    # Sélection round-robin équilibrée entre les catégories
    selected: List[Dict[str, Any]] = []
    idx_per_group: Dict[str, int] = {g: 0 for g in ordered_groups}

    while len(selected) < max_limit:
        added_this_round = False
        for grp in ordered_groups:
            if len(selected) >= max_limit:
                break
            pos = idx_per_group[grp]
            if pos < len(by_group[grp]):
                selected.append(by_group[grp][pos])
                idx_per_group[grp] = pos + 1
                added_this_round = True
        if not added_this_round:
            break

    # Tri final par pertinence pour une présentation propre
    selected.sort(key=relevance_sort_key, reverse=True)
    return selected


class GoogleMapsScraper:
    """Moteur d'extraction Google Maps basé sur Playwright avec gestion mémoire stricte."""

    def __init__(
        self,
        config: ScraperConfig,
        log_callback: Optional[Callable[[str], None]] = None,
        stop_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.config = config
        self.log = log_callback or (lambda msg: None)
        self.stop_check = stop_check or (lambda: False)

        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._quartiers_in_context: int = 0
        self._consent_handled: bool = False

    def __enter__(self) -> "GoogleMapsScraper":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def start(self) -> None:
        """Démarre Chromium headless avec options basse consommation RAM."""
        if self._browser is not None:
            return
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=self.config.headless,
            args=[
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-default-apps",
                "--disable-sync",
                "--metrics-recording-only",
                "--mute-audio",
                "--no-first-run",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        self._create_context()

    def _create_context(self) -> None:
        """Crée un contexte navigateur léger (blocage images/polices/médias)."""
        self._close_context()
        if self._browser is None:
            raise RuntimeError("Le navigateur Playwright n'est pas démarré.")

        self._context = self._browser.new_context(
            user_agent=USER_AGENT_WINDOWS,
            locale="fr-FR",
            timezone_id="Africa/Douala",
            viewport={"width": 1280, "height": 800},
            java_script_enabled=True,
        )

        # Réduire drastiquement l'empreinte RAM et la bande passante
        def _block_heavy_assets(route: Any) -> None:
            if route.request.resource_type in ("image", "media", "font"):
                route.abort()
            else:
                route.continue_()

        self._context.route("**/*", _block_heavy_assets)
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.config.navigation_timeout_ms)
        self._quartiers_in_context = 0
        self._consent_handled = False

    def _close_context(self) -> None:
        if self._page is not None:
            try:
                self._page.close()
            except Exception:
                pass
            self._page = None
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None

    def close(self) -> None:
        """Ferme proprement le contexte, le navigateur et Playwright."""
        self._close_context()
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _rotate_context_if_needed(self) -> None:
        """Recrée le contexte Chromium tous les 20 quartiers (prévention fuites RAM)."""
        if self._quartiers_in_context >= self.config.context_rotation_limit:
            self.log(
                f"[MEM] Rotation préventive du contexte Chromium après "
                f"{self._quartiers_in_context} quartiers (optimisation 8 Go RAM)."
            )
            self._create_context()

    def _sleep_random(self) -> None:
        """Pause aléatoire anti-blocage, interruptible si l'utilisateur demande l'arrêt."""
        low = max(0.2, float(self.config.delay_min))
        high = max(low, float(self.config.delay_max))
        duration = random.uniform(low, high)
        elapsed = 0.0
        step = 0.25
        while elapsed < duration:
            if self.stop_check():
                return
            chunk = min(step, duration - elapsed)
            time.sleep(chunk)
            elapsed += chunk

    def _handle_google_consent(self) -> None:
        """Accepte automatiquement la bannière cookies Google si elle s'affiche."""
        if self._page is None:
            return
        try:
            url = self._page.url or ""
            is_consent_page = "consent.google" in url
            selectors = [
                'button:has-text("Tout accepter")',
                'button:has-text("Accepter tout")',
                'button:has-text("Accept all")',
                'button[aria-label*="Tout accepter"]',
                'button[aria-label*="Accept all"]',
                'form[action*="consent"] button[type="submit"]',
            ]
            for sel in selectors:
                loc = self._page.locator(sel).first
                if loc.is_visible(timeout=1200 if is_consent_page else 400):
                    loc.click(timeout=3000)
                    self._page.wait_for_load_state("domcontentloaded", timeout=8000)
                    time.sleep(1.0)
                    self._consent_handled = True
                    self.log("[INFO] Bannière cookies Google acceptée automatiquement.")
                    return
        except Exception:
            pass

    def _goto_with_retry(self, url: str) -> bool:
        """Navigue vers une URL avec 2 tentatives automatiques en cas de TimeoutError."""
        if self._page is None:
            self._create_context()
        assert self._page is not None

        for attempt in range(MAX_RETRIES + 1):
            if self.stop_check():
                return False
            try:
                self._page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.config.navigation_timeout_ms,
                )
                if not self._consent_handled or "consent.google" in (self._page.url or ""):
                    self._handle_google_consent()
                return True
            except PlaywrightTimeoutError:
                if attempt < MAX_RETRIES:
                    self.log(
                        f"[RETRY] Timeout réseau ({attempt + 1}/{MAX_RETRIES}) — nouvelle tentative..."
                    )
                    time.sleep(1.5)
                else:
                    self.log("[WARN] Timeout persistant après 2 tentatives automatiques.")
                    return False
            except Exception as exc:
                if attempt < MAX_RETRIES:
                    time.sleep(1.0)
                else:
                    self.log(f"[WARN] Erreur navigation Playwright : {exc}")
                    return False
        return False

    def geolocate_quartier(
        self, ville: str, quartier: str
    ) -> Tuple[Optional[float], Optional[float]]:
        """Recherche '{Quartier}, {Ville}, Cameroun' sur Google Maps et extrait @lat,lon."""
        query = f"{quartier}, {ville}, Cameroun"
        url = f"https://www.google.com/maps/search/{quote(query)}?hl=fr"
        if not self._goto_with_retry(url):
            return None, None
        assert self._page is not None

        # Attendre la stabilisation de l'URL avec @lat,lon,zoom
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if self.stop_check():
                return None, None
            lat, lon = parse_coords_from_url(self._page.url)
            if lat is not None and lon is not None:
                return lat, lon
            time.sleep(0.4)

        return parse_coords_from_url(self._page.url)

    def _extract_cards_from_current_page(
        self, categorie_groupe: str, max_scrolls: int = 2
    ) -> List[Dict[str, Any]]:
        """Extrait les établissements visibles dans le panneau de résultats Google Maps."""
        assert self._page is not None
        page = self._page

        # Attendre soit la liste de résultats (feed), soit une fiche unique (h1)
        try:
            page.wait_for_selector(
                'div[role="feed"], h1.DUwDvf, div.Nv2PK',
                timeout=9000,
            )
        except PlaywrightTimeoutError:
            return []

        # Défilement léger du panneau de résultats pour charger davantage de lieux
        feed = page.locator('div[role="feed"]').first
        has_feed = False
        try:
            has_feed = feed.is_visible(timeout=1000)
        except Exception:
            has_feed = False

        if has_feed:
            for _ in range(max_scrolls):
                if self.stop_check():
                    break
                try:
                    feed.evaluate("el => el.scrollBy(0, 900)")
                    time.sleep(0.7)
                except Exception:
                    break

        # Extraction DOM rapide via JavaScript (évite de multiples aller-retours Python/DOM)
        js_extract = r"""
        (defaultGroup) => {
            const results = [];
            const cards = document.querySelectorAll('div.Nv2PK');
            if (cards.length > 0) {
                for (const card of cards) {
                    const nameEl = card.querySelector('div.qBF1Pd') || card.querySelector('a.hfpxzc');
                    let nom = '';
                    if (nameEl) {
                        nom = (nameEl.textContent || nameEl.getAttribute('aria-label') || '').trim();
                    }
                    if (!nom) continue;

                    let note = 'N/A';
                    let avis = '0';
                    const ratingEl = card.querySelector('span.MW4etd');
                    if (ratingEl && ratingEl.textContent) {
                        note = ratingEl.textContent.trim().replace(',', '.');
                    }
                    const reviewEl = card.querySelector('span.UY7F9');
                    if (reviewEl && reviewEl.textContent) {
                        avis = reviewEl.textContent.trim();
                    }
                    if (note === 'N/A') {
                        const ariaRating = card.querySelector('span[role="img"][aria-label]');
                        if (ariaRating) {
                            const lbl = ariaRating.getAttribute('aria-label') || '';
                            const m = lbl.match(/(\d+[.,]\d+)/);
                            if (m) note = m[1].replace(',', '.');
                        }
                    }

                    // Extraire catégorie et adresse depuis les lignes secondaires W4Efsd
                    let categorie = '';
                    let adresse = '';
                    const infoRows = card.querySelectorAll('div.W4Efsd');
                    const textParts = [];
                    for (const row of infoRows) {
                        const txt = (row.innerText || '').trim();
                        if (!txt) continue;
                        if (txt.includes('·')) {
                            for (const seg of txt.split('·')) {
                                const cleanSeg = seg.trim();
                                if (cleanSeg) textParts.push(cleanSeg);
                            }
                        } else {
                            textParts.push(txt);
                        }
                    }

                    // Filtrer les fragments pertinents (exclure horaires, notes, avis, prix, téléphones)
                    const ignorePattern = /^(Ouvert|Fermé|Open|Closed|24h|·|\d+[.,]\d+\s*(\([\d\s\u00a0\u202f.,]+\))?|\([\d\s\u00a0\u202f.,]+\)|Aucun avis|No reviews|€+|\$+|[0-9\s+()-]{7,})$/i;
                    const useful = [];
                    for (const part of textParts) {
                        const line = part.split('\n')[0].trim();
                        if (!line || line.length < 2) continue;
                        if (ignorePattern.test(line)) continue;
                        if (/^\d+[.,]\d+\s*\(/.test(line)) continue;
                        const lower = line.toLowerCase();
                        if (
                            lower.includes('ouvert') ||
                            lower.includes('fermé') ||
                            lower.includes('ferme à') ||
                            lower.includes('ouvre à') ||
                            lower.includes('aucun avis') ||
                            lower.includes('sur place') ||
                            lower.includes('à emporter') ||
                            lower.includes('livraison')
                        ) continue;
                        if (!useful.includes(line)) useful.push(line);
                    }
                    if (useful.length >= 1) categorie = useful[0];
                    if (useful.length >= 2) adresse = useful[1];

                    results.push({
                        nom,
                        categorie: categorie || defaultGroup,
                        categorie_groupe: defaultGroup,
                        note,
                        avis,
                        adresse_ou_repere: adresse
                    });
                }
            } else {
                // Cas d'une redirection Google Maps vers une fiche unique
                const h1 = document.querySelector('h1.DUwDvf');
                if (h1 && h1.textContent && h1.textContent.trim()) {
                    const nom = h1.textContent.trim();
                    const noteEl = document.querySelector('div.F7nice span[aria-hidden="true"]');
                    const avisEl = document.querySelector('div.F7nice span[aria-label*="avis"], div.F7nice span[aria-label*="review"]');
                    const catEl = document.querySelector('button.DkEaL');
                    const addrEl = document.querySelector('button[data-item-id="address"]');
                    results.push({
                        nom,
                        categorie: (catEl && catEl.textContent) ? catEl.textContent.trim() : defaultGroup,
                        categorie_groupe: defaultGroup,
                        note: (noteEl && noteEl.textContent) ? noteEl.textContent.trim().replace(',', '.') : 'N/A',
                        avis: (avisEl && avisEl.textContent) ? avisEl.textContent.trim() : '0',
                        adresse_ou_repere: (addrEl && addrEl.textContent) ? addrEl.textContent.trim() : ''
                    });
                }
            }
            return results;
        }
        """
        try:
            items = page.evaluate(js_extract, categorie_groupe)
            return items if isinstance(items, list) else []
        except Exception as exc:
            self.log(f"[WARN] Erreur extraction DOM : {exc}")
            return []

    def _search_query(
        self,
        query: str,
        categorie_groupe: str,
        lat: Optional[float],
        lon: Optional[float],
        zoom: int = 15,
        max_scrolls: int = 1,
    ) -> List[Dict[str, Any]]:
        """Exécute une recherche Google Maps ciblée (centrée sur lat/lon si disponible)."""
        encoded = quote(query)
        if lat is not None and lon is not None:
            url = f"https://www.google.com/maps/search/{encoded}/@{lat},{lon},{zoom}z?hl=fr"
        else:
            url = f"https://www.google.com/maps/search/{encoded}?hl=fr"

        if not self._goto_with_retry(url):
            return []
        return self._extract_cards_from_current_page(
            categorie_groupe=categorie_groupe, max_scrolls=max_scrolls
        )

    def extract_quartier(self, ville: str, quartier: str) -> Dict[str, Any]:
        """
        Extrait les commodités d'un quartier en respectant les seuils Min/Max,
        l'élargissement progressif et le plafonnement équilibré par catégorie.
        """
        if self._browser is None:
            self.start()
        self._rotate_context_if_needed()

        self.log(f"[INFO] Géolocalisation de {quartier}, {ville}...")
        lat, lon = self.geolocate_quartier(ville, quartier)
        if self.stop_check():
            return {
                "ville": ville,
                "quartier": quartier,
                "latitude": lat,
                "longitude": lon,
                "commodites": [],
                "statut": "STOPPED",
                "message_erreur": "Arrêt demandé par l'utilisateur",
            }

        if lat is not None and lon is not None:
            self.log(f"[GPS] {quartier}, {ville} → {lat}, {lon}")
        else:
            self.log(f"[WARN] Coordonnées GPS non détectées pour {quartier}, {ville} (recherche textuelle).")

        all_candidates: List[Dict[str, Any]] = []
        selected_categories = [
            c for c in self.config.categories if c in CATEGORIES_CONFIG
        ] or list(CATEGORIES_CONFIG.keys())

        # Étape 1 : Recherche ciblée par catégorie sélectionnée
        for cat_label in selected_categories:
            if self.stop_check():
                break
            terms = CATEGORIES_CONFIG[cat_label]
            # Utiliser le terme principal en premier ; le 2e seulement si peu de résultats
            for term_idx, term in enumerate(terms):
                if self.stop_check():
                    break
                self._sleep_random()
                if self.stop_check():
                    break
                query = f"{term} près de {quartier}, {ville}, Cameroun"
                scroll_depth = 3 if self.config.max_commodites >= 50 else (2 if self.config.max_commodites > 20 else 1)
                found = self._search_query(
                    query=query,
                    categorie_groupe=cat_label,
                    lat=lat,
                    lon=lon,
                    zoom=15,
                    max_scrolls=scroll_depth,
                )
                # Filtrer le nom du quartier lui-même s'il ressort en fiche unique
                q_norm = normalize_place_name(quartier)
                filtered = [
                    it for it in found if normalize_place_name(it.get("nom", "")) != q_norm
                ]
                all_candidates.extend(filtered)
                # Si le 1er terme a déjà rapporté suffisamment de lieux pour cette catégorie, passer à la suivante
                per_cat_target = max(3, (self.config.max_commodites // max(1, len(selected_categories))) + 1)
                if term_idx == 0 and len(filtered) >= per_cat_target:
                    break

        # Dédoublonnage intermédiaire pour vérifier le seuil Minimum
        deduped_now = deduplicate_and_select(all_candidates, max_commodites=max(self.config.max_commodites, 50))

        # Étape 2 : Élargissement progressif si total < Minimum
        if len(deduped_now) < self.config.min_commodites and not self.stop_check():
            self.log(
                f"[INFO] {quartier}, {ville} : {len(deduped_now)}/{self.config.min_commodites} "
                f"commodités — élargissement progressif de la recherche..."
            )
            for template, zoom in BROADENING_QUERIES:
                if self.stop_check():
                    break
                self._sleep_random()
                if self.stop_check():
                    break
                broad_query = template.format(quartier=quartier, ville=ville)
                extra = self._search_query(
                    query=broad_query,
                    categorie_groupe="Autres commodités",
                    lat=lat,
                    lon=lon,
                    zoom=zoom,
                    max_scrolls=2,
                )
                q_norm = normalize_place_name(quartier)
                extra_filtered = [
                    it for it in extra if normalize_place_name(it.get("nom", "")) != q_norm
                ]
                all_candidates.extend(extra_filtered)
                deduped_now = deduplicate_and_select(
                    all_candidates, max_commodites=max(self.config.max_commodites, 50)
                )
                if len(deduped_now) >= self.config.min_commodites:
                    break

        # Étape 3 : Sélection finale équilibrée et plafonnée au Maximum
        final_commodites = deduplicate_and_select(
            all_candidates, max_commodites=self.config.max_commodites
        )
        self._quartiers_in_context += 1

        if self.stop_check():
            statut = "PARTIAL" if final_commodites else "STOPPED"
            msg = "Arrêt demandé par l'utilisateur"
        elif len(final_commodites) >= self.config.min_commodites:
            statut = "SUCCESS"
            msg = ""
        elif len(final_commodites) > 0:
            statut = "PARTIAL"
            msg = f"Seuil minimum ({self.config.min_commodites}) non atteint : {len(final_commodites)} trouvées."
        else:
            statut = "ERROR"
            msg = "Aucune commodité trouvée sur Google Maps."

        return {
            "ville": ville,
            "quartier": quartier,
            "latitude": lat,
            "longitude": lon,
            "commodites": final_commodites,
            "statut": statut,
            "message_erreur": msg,
        }
