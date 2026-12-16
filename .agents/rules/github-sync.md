---
trigger: always_on
description: Synchronisation GitHub obligatoire après chaque modification locale du projet CamerounMaison Amenities Extractor.
---

# Règle Locale Permanente : Mise à jour GitHub obligatoire à chaque modification

À **chaque création, modification ou suppression** de fichier ou dossier dans ce projet :

1. Mettre à jour `CAHIER_DES_CHARGES.md` (et incrémenter la Section 6 — Journal des versions) si le code, les scripts ou l'architecture ont évolué.
2. Synchroniser **immédiatement** avec le dépôt GitHub privé distant :
   ```powershell
   git add .
   git commit -m "Description claire des changements"
   git push origin main
   ```
3. Ne jamais commiter de mot de passe, clé API, secret (`.env`, `.env.local`), ni la base de cache locale (`data/cache_commodites.db`) ou l'environnement virtuel (`.venv/`).
