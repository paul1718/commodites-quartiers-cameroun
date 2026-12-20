# CamerounMaison Amenities Extractor

Application locale légère pour Windows (optimisée 8 Go RAM) permettant d'extraire gratuitement les commodités environnantes des quartiers du Cameroun depuis **Google Maps** (via Playwright headless, sans API payante), avec reprise automatique sur **SQLite** et export **Excel / CSV** enrichi pour le SEO & GEO de **camerounmaison.com**.

## Fonctionnalités principales

- **Import Excel (`.xlsx`) ou CSV (`.csv`)** avec détection insensible à la casse et aux accents des **3 colonnes obligatoires** : `Région`, `Ville / Commune` et `Quartier / Village` + fichier d'exemple prêt à l'emploi (`data/exemple_quartiers.xlsx`).
- **Seuils Minimum / Maximum configurables** (défaut : `5` à `100` commodités par quartier) avec élargissement progressif automatique si `< Minimum` et sélection équilibrée multi-catégories si `> Maximum`.
- **13 catégories de commodités** pré-configurées (écoles/universités, hôpitaux/pharmacies, supermarchés/marchés, banques/GAB, stations-service, restaurants/boulangeries, lieux de culte/carrefours, sécurité : commissariats et brigades de gendarmerie, services administratifs : mairies, sous-préfectures, préfectures, centres des impôts, agences de voyages interurbains, quincailleries et dépôts de matériaux, pressings et blanchisseries, marchés et espaces commerciaux).
- **Anti-blocage & optimisation 8 Go RAM** : délais aléatoires configurables, User-Agent Windows moderne, acceptation automatique des cookies Google, blocage des ressources lourdes (images/médias/polices), rotation du contexte Chromium tous les 20 quartiers et 2 tentatives automatiques en cas de timeout réseau.
- **Cache SQLite temps réel & sauvegarde incrémentale Excel** (`data/cache_commodites.db` + écriture atomique dans le fichier `.xlsx` d'origine après chaque quartier extrait).
- **Reprise automatique après coupure de courant** : si le PC s'éteint pendant une extraction, l'application redémarre automatiquement dès le retour du courant et de la connexion Internet, puis reprend exactement au quartier suivant (`resume_if_interrupted.py` + Démarrage Windows).
- **Formatage SEO/GEO anti-duplication** :
  - `Commodites_JSON` (tableau JSON structuré pour les annonces individuelles)
  - Colonnes `Commodite_1` à `Commodite_Max` (`Nom (Catégorie) - Note/5`)
  - `Description_Quartier_FR` et `Description_Quartier_EN` (paragraphes uniques générés par templates rotatifs).

## Installation rapide (Windows)

1. Vérifiez que **Python 3.10+** est installé.
2. Double-cliquez sur **`install.bat`** :
   - Crée l'environnement virtuel local `.venv`
   - Installe les dépendances (`requirements.txt`)
   - Télécharge Chromium pour Playwright.

## Lancement en un clic

Double-cliquez sur **`run.bat`** :
- Détecte automatiquement un port local libre à partir de **`8502`** (afin d'éviter tout conflit avec une autre application sur `8501`) et ouvre l'interface web sur `http://localhost:8502` (ou le port libre suivant).

## Arborescence du projet

```text
camerounmaison-amenities/
├── CAHIER_DES_CHARGES.md        # Source de vérité technique & journal des versions
├── app.py                       # Interface principale Streamlit
├── requirements.txt             # Dépendances Python
├── install.bat                  # Script Windows d'installation
├── run.bat                      # Script Windows de lancement
├── core/
│   ├── __init__.py
│   ├── database.py              # Cache SQLite & reprise après arrêt
│   ├── scraper.py               # Moteur Playwright Google Maps + Min/Max + anti-ban
│   └── seo_formatter.py         # Export Excel/CSV, JSON et paragraphes SEO FR/EN
├── data/
│   └── exemple_quartiers.xlsx   # Liste d'exemple (Yaoundé, Douala, Kribi, Bafoussam)
└── README.md                    # Ce guide
```
