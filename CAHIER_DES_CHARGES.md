# Cahier des Charges & Spécifications Techniques : CamerounMaison Amenities Extractor

> **DIRECTIVE SYSTÈME POUR ANTIGRAVITY (MAINTENANCE DOCUMENTAIRE) :**
> Ce document constitue la référence officielle (Source de Vérité) du projet. À **chaque nouvelle mise à jour, ajout de fonctionnalité, correction de bug ou modification d'architecture** effectuée sur le code, **tu dois obligatoirement mettre à jour ce fichier Markdown (`CAHIER_DES_CHARGES.md`)** à la racine du projet et incrémenter le journal des versions (Section 6) afin qu'il reste toujours 100 % synchronisé avec l'état réel de l'application.

---

## 1. Contexte et Objectif du Projet
Créer une application locale légère fonctionnant sur **Windows (8 Go RAM)** avec une **interface web locale simple** (Streamlit). 
L'application doit prendre en entrée un fichier Excel contenant une liste de quartiers des villes du Cameroun (ex. Yaoundé, Douala, Kribi, Bafoussam, etc.), extraire gratuitement les commodités environnantes depuis **Google Maps** (sans API payante, via Playwright), respecter des seuils **Minimum** et **Maximum** configurables, et exporter un fichier Excel/CSV enrichi prêt pour le référencement SEO/GEO du site **camerounmaison.com**.

---

## 2. Contraintes Techniques & Environnement
* **Système d'exploitation :** Windows 10/11 (optimisé pour machine avec 8 Go de RAM).
* **Stack Technique imposée :**
  * **Langage :** Python 3.10+ (testé sur Python 3.12).
  * **Interface Web Locale :** `Streamlit` (port automatique libre à partir de `8502` via `run.bat`, pour éviter tout conflit avec `8501`).
  * **Moteur de Scraping :** `Playwright` (Chromium en mode headless pour limiter la consommation RAM, blocage des images/médias/polices).
  * **Traitement de données :** `pandas` et `openpyxl` (lecture/écriture Excel `.xlsx` et `.csv` UTF-8 BOM).
  * **Base de reprise / Cache local :** `SQLite3` (intégré à Python, mode WAL) pour sauvegarder l'avancement en temps réel (`data/cache_commodites.db`).
* **Coût :** 0 \$ (aucune clé API Google Cloud payante).
* **Sécurité :** Aucune modification des fichiers système Windows, fonctionnement strictement confiné dans le dossier du projet.

---

## 3. Spécifications Fonctionnelles

### 3.1. Interface Utilisateur (Streamlit)
L'interface est intégralement en français (`app.py`) et contient :
1. **Zone d'importation :** Sélecteur Windows natif / upload d'un fichier `.xlsx` ou `.csv` contenant **3 colonnes obligatoires** : `Région`, `Ville / Commune` et `Quartier / Village` (insensible à la casse et aux accents), plus un bouton de chargement rapide du fichier d'exemple (`data/exemple_quartiers.xlsx`).
2. **Paramètres de configuration :**
   * **Minimum de commodités par quartier** (`number_input`, défaut : `5`, max : `100`).
   * **Maximum de commodités par quartier** (`number_input`, défaut : `100`, max : `100`).
   * **Catégories ciblées** (cases à cocher pré-cochées par défaut) :
     * Écoles, lycées et universités
     * Hôpitaux, cliniques et pharmacies
     * Supermarchés et marchés
     * Banques et distributeurs (GAB)
     * Stations-service
     * Restaurants et boulangeries
     * Lieux de culte et repères majeurs (carrefours)
     * Sécurité : Commissariats de sécurité publique, brigades de gendarmerie
     * Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.
     * Agences de voyages interurbains
     * Quincailleries et dépôts de matériaux
     * Pressings et blanchisseries
     * Marchés et espaces commerciaux
   * **Délai anti-blocage** (curseur min/max en secondes entre deux requêtes, défaut : `2s` à `5s`).
3. **Contrôles d'exécution :**
   * Bouton **Démarrer / Reprendre l'extraction** (exécuté en thread dédié pour garder l'UI fluide).
   * Bouton **Arrêter proprement** (signal d'arrêt thread-safe avec sauvegarde SQLite avant fermeture de Chromium).
   * Bouton **Vider le cache SQLite** (pour forcer une nouvelle extraction complète).
4. **Suivi en temps réel :**
   * Barre de progression globale (`Quartiers traités / Total`) via fragment auto-rafraîchi.
   * Journal des logs en direct (ex. : `[OK] Bastos, Yaoundé : 15 commodités extraites`).
   * Aperçu du tableau des résultats en cours et onglet d'aperçu des textes SEO FR/EN.
5. **Zone d'exportation :**
   * Bouton de téléchargement direct au format **Excel (`.xlsx`)** mis en forme (`openpyxl`) et **CSV (`.csv`)** UTF-8 avec BOM.

---

### 3.2. Logique d'Extraction Google Maps (Moteur Playwright)
Pour chaque ligne `(Ville, Quartier)` dans `core/scraper.py` :
1. **Vérification du Cache SQLite :** Si le couple `(Ville, Quartier)` est déjà enregistré avec un statut `SUCCESS` et un nombre de commodités `>= Minimum`, passer directement au suivant.
2. **Géolocalisation du centre du quartier :**
   * Rechercher `"{Quartier}, {Ville}, Cameroun"` sur Google Maps.
   * Extraire les coordonnées GPS (`Latitude`, `Longitude`) depuis l'URL stabilisée de Google Maps (`@lat,lon,zoom`).
3. **Recherche des commodités par catégorie (Stratégie d'élargissement progressif) :**
   * Effectuer des recherches ciblées centrées sur les coordonnées du quartier (ex. : `école lycée près de {Quartier}, {Ville}, Cameroun`, `pharmacie près de {Quartier}, {Ville}, Cameroun`, etc.).
   * **Gestion des seuils Min / Max :**
     * Trier les résultats extraits par pertinence (présence d'une note Google, valeur de note et nombre d'avis décroissant) et dédoublonner par nom d'établissement normalisé.
     * **Si le total trouvé < Minimum :** Élargir automatiquement la recherche avec des termes plus larges autour de la zone (`"commodités {Quartier} {Ville} Cameroun"`, `"commerce {Quartier} {Ville} Cameroun"`, `"services {Quartier} {Ville} Cameroun"`, etc.) en dézoomant la carte (`14z` puis `13z`) jusqu'à atteindre le `Minimum` fixé (ou épuisement des requêtes).
     * **Si le total trouvé > Maximum :** Tronquer proprement la liste au `Maximum` fixé par sélection équilibrée *round-robin* sur les différentes catégories afin de conserver les lieux les mieux notés tout en garantissant la diversité thématique.
4. **Données extraites par commodité :**
   * `nom` (ex. "Pharmacie du Soleil")
   * `categorie` (ex. "Pharmacie")
   * `categorie_groupe` (catégorie thématique parente)
   * `note` (ex. "4.3" ou "N/A")
   * `avis` (ex. "45" ou "0")
   * `adresse_ou_repere` (texte court affiché sous le nom sur Maps)

---

### 3.3. Prévention du Duplicate Content (SEO & GEO)
Dans `core/seo_formatter.py`, le module d'export génère deux types de sorties distinctes :
1. **Données structurées pour les annonces individuelles (Anti-duplication) :**
   * Une colonne `Commodites_JSON` contenant le tableau structuré complet des 8 à 15 commodités.
   * Des colonnes individuelles `Commodite_1` à `Commodite_Max` (format : `Nom (Catégorie) - Note/5`).
2. **Textes uniques pour les pages mères Quartiers :**
   * `Description_Quartier_FR` : Paragraphe fluide et naturel généré par assemblage varié (templates multiples rotatifs déterministes par quartier) listant les infrastructures clés du quartier.
   * `Description_Quartier_EN` : L'équivalent naturel en anglais pour la version anglophone du site (`https://camerounmaison.com`).

---

## 4. Structure de l'Architecture du Projet

```text
camerounmaison-amenities/
├── CAHIER_DES_CHARGES.md       # Ce document (Source de Vérité maintenue à jour)
├── app.py                      # Interface principale Streamlit
├── launch.py                   # Lanceur Python (sélection auto du port libre >= 8502)
├── resume_if_interrupted.py    # Reprise silencieuse au démarrage Windows après coupure de courant
├── requirements.txt            # Dépendances Python exactes
├── install.bat                 # Script Windows d'installation (venv + playwright install chromium)
├── run.bat                     # Script Windows de lancement en un clic
├── .agents/
│   └── rules/
│       └── github-sync.md      # Règle locale permanente de synchronisation GitHub
├── GEMINI.md                   # Instructions locales du dépôt (sync GitHub obligatoire)
├── .streamlit/
│   └── config.toml             # Thème visuel CamerounMaison (Streamlit 1.68)
├── .gitignore                  # Exclusions Git (.venv, cache SQLite, __pycache__)
├── core/
│   ├── __init__.py
│   ├── database.py             # Gestion SQLite (cache, reprise après arrêt, export)
│   ├── excel_sync.py           # Écriture incrémentale et atomique dans le fichier Excel d'origine
│   ├── recovery.py             # Persistance d'état et reprise automatique après coupure de courant
│   ├── scraper.py              # Logique Playwright Google Maps + gestion Min/Max + anti-ban
│   └── seo_formatter.py        # Génération JSON, colonnes Excel et paragraphes FR/EN variés
├── data/
│   └── exemple_quartiers.xlsx  # Fichier Excel d'exemple (Yaoundé, Douala, Kribi, Bafoussam)
├── tests/
│   └── test_core.py            # Suite de tests unitaires et d'intégration
└── README.md                   # Guide d'utilisation rapide
```

---

## 5. Exigences de Qualité du Code & Gestion des Erreurs
* **Gestion mémoire (8 Go RAM) :** Fermeture et recréation automatique du contexte Chromium tous les 20 quartiers + blocage des requêtes `image`, `media` et `font`.
* **Résilience réseau :** Gestion des `TimeoutError` avec 2 tentatives automatiques par requête et sauvegarde systématique dans SQLite après chaque quartier terminé.
* **User-Agent & Stealth :** User-Agent Windows Chrome récent, locale `fr-FR`, fuseau `Africa/Douala`, acceptation automatique de la bannière cookies Google ("Tout accepter" / "Accept all"), délais aléatoires (`random.uniform`).

---

## 6. Journal des Versions & Mises à Jour (Maintenu par Antigravity)
* **v1.0.0 (2026-12-16) :** Création complète et validation de l'application (`app.py`, `core/database.py`, `core/scraper.py`, `core/seo_formatter.py`, `install.bat`, `run.bat`, `requirements.txt`, `data/exemple_quartiers.xlsx`, `README.md`, `tests/test_core.py`). Extraction Playwright Google Maps vérifiée en conditions réelles, cache SQLite WAL, équilibrage multi-catégories Min/Max, et formatage SEO/GEO FR/EN anti-duplication.
* **v1.0.1 (2026-12-16) :** Modernisation Streamlit 1.68 (`width="stretch"`, icônes Material Symbols, thème `.streamlit/config.toml`), fermeture explicite des connexions SQLite sur Windows (`@contextmanager`), et affinage du parseur DOM Google Maps (filtrage des notes avec espaces insécables fines `\u202f` pour séparer proprement `categorie` et `adresse_ou_repere`).
* **v1.0.2 (2026-12-16) :** Détection automatique d'un port libre à partir de `8502` dans `run.bat` afin d'éviter tout conflit avec une autre application Streamlit active sur `http://localhost:8501/`.
* **v1.0.3 (2026-12-16) :** Initialisation du dépôt Git et ajout des règles locales permanentes de synchronisation GitHub obligatoire (`.agents/rules/github-sync.md` et `GEMINI.md`).
* **v1.0.4 (2026-12-16) :** Correction du bug de guillemets `cmd.exe` dans `run.bat` via l'introduction du lanceur Python dédié `launch.py` (détection fiable du port libre à partir de `8502` et maintien de la fenêtre en cas d'erreur).
* **v1.0.5 (2026-12-18) :** Ajout de la 8e catégorie de commodités : **Sécurité : Commissariats de sécurité publique, brigades de gendarmerie** (`core/scraper.py`, `core/seo_formatter.py`, interface Streamlit et tests unitaires).
* **v1.0.6 (2026-12-18) :** Ajout de la 9e catégorie de commodités : **Services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, etc.** (`core/scraper.py`, `core/seo_formatter.py`, interface Streamlit et tests unitaires).
* **v1.0.7 (2026-12-18) :** Ajout de la 10e catégorie de commodités : **Agences de voyages interurbains** (`core/scraper.py`, `core/seo_formatter.py`, interface Streamlit et tests unitaires).
* **v1.0.8 (2026-12-18) :** Ajout des 11e et 12e catégories de commodités : **Quincailleries et dépôts de matériaux** et **Pressings et blanchisseries** (`core/scraper.py`, `core/seo_formatter.py`, interface Streamlit et tests unitaires).
* **v1.0.9 (2026-12-18) :** Ajout de la 13e catégorie de commodités : **Marchés et espaces commerciaux** (`core/scraper.py`, `core/seo_formatter.py`, interface Streamlit et tests unitaires).
* **v1.0.10 (2026-12-18) :** Augmentation de la limite du paramètre **Maximum / quartier** (et Minimum / quartier) à **100** dans `app.py`, avec adaptation automatique du défilement Google Maps dans `core/scraper.py` pour les extractions volumineuses.
* **v1.1.0 (2026-12-18) :**
  * **Sauvegarde incrémentale dans le fichier Excel d'origine (`core/excel_sync.py`) :** écriture atomique sécurisée (fichier temporaire + `os.replace`) après chaque quartier extrait, en préservant les colonnes existantes du fichier source.
  * **Reprise automatique après coupure de courant (`core/recovery.py`, `resume_if_interrupted.py`) :** persistance de l'état actif dans `data/session_state.json`, lanceur léger dans le dossier Démarrage Windows (`CamerounMaison_AutoResume.vbs`), attente automatique du retour de la connexion Internet, puis redémarrage de l'application et reprise exacte là où l'extraction s'était arrêtée.
* **v1.2.0 (2026-12-18) :**
  * **Filtrage géographique strict anti-erreur de quartier (`core/scraper.py`) :** extraction des coordonnées GPS exactes (`!3d<lat>!4d<lon>`) de chaque marqueur Google Maps + secours OpenStreetMap Nominatim + calcul de distance Haversine avec rayon maximal configurable (`2,5 km` par défaut) et rejet automatique des établissements hors quartier ou d'une autre ville.
  * **Extraction au-delà du minimum :** scan complet de toutes les catégories sélectionnées jusqu'au `Maximum / quartier` configuré (jamais tronqué au minimum).
  * **Correction de l'affichage Streamlit (`app.py`) :** suppression de la limite d'aperçu à 5 colonnes (`Commodite_1..5`) — toutes les colonnes réellement extraites s'affichent désormais dans le tableau, avec un nouvel onglet **Détail complet par quartier** incluant la distance exacte en km.
* **v1.2.1 (2026-12-18) :**
  * **Sélecteur de fichier Excel Windows natif (`app.py`) :** bouton **« Parcourir le fichier Excel d'origine (.xlsx)… »** (via boîte de dialogue Windows native) permettant d'écrire directement dans le fichier `.xlsx` source sur disque après chaque quartier + bouton **« Ouvrir le dossier »**.
  * **Descriptions FR/EN visibles immédiatement dans Excel (`core/excel_sync.py`, `core/seo_formatter.py`) :** placement des colonnes `Description_Quartier_FR` et `Description_Quartier_EN` juste après `Nb_Commodites` (avant `Commodite_1..Max`).
  * **Fiabilisation de la reprise après coupure de courant (`core/recovery.py`, `resume_if_interrupted.py`) :** encodage **UTF-16LE** du script `CamerounMaison_AutoResume.vbs` (correction du chemin Windows accentué `Commodités`), suivi exact des quartiers traités (`completed_keys`) pour ne jamais re-scraper les villages `PARTIAL`/`ERROR`, et journalisation dans `data/resume.log`.
* **v1.3.0 (2026-12-19) :**
  * **Valeurs par défaut mises à jour :** `Minimum / quartier = 5` et `Maximum / quartier = 100` (`app.py`, `core/scraper.py`, `core/excel_sync.py`, `core/seo_formatter.py`).
  * **Reprise après coupure 100 % autonome (même sans navigateur ouvert) :** ajout d'un verrou PID Windows (`data/worker.lock`), double enregistrement au démarrage Windows (`Startup\CamerounMaison_AutoResume.vbs` UTF-16LE + Tâche planifiée `CamerounMaison_AutoResume` `ONLOGON`), et bascule automatique en mode autonome en arrière-plan dans `resume_if_interrupted.py` si aucun navigateur ne se connecte dans les 20s après redémarrage.
* **v1.4.0 (2026-12-20) :** Passage du format d'entrée/sortie Excel à **3 colonnes obligatoires** : `Région`, `Ville / Commune`, `Quartier / Village` (détection insensible à la casse/accents, migration automatique de `cache_commodites.db` avec colonne `region`, contexte `Région` transmis à la géolocalisation Google Maps/Nominatim, et mise à jour de `data/exemple_quartiers.xlsx`).
