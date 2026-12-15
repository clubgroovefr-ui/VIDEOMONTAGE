# Groove Cut — pipeline de montage vidéo Groove Club

Outil maison pour transformer des heures de rushs d'events en Reels / TikTok et aftermovies, vite.
Principe : tout le travail lourd se fait sur les **proxys** ; la HQ n'est touchée qu'à la finition dans **Premiere Pro**.
Le repo contient le code et la configuration, **jamais les vidéos**.

## Pipeline

1. **Ranger** — arborescence fixe par event (voir `config/event-structure.md`).
2. **Inventorier** — ffprobe, appariement proxy ↔ HQ, proxys manquants générés en lot.
3. **Analyser** — coupes (PySceneDetect), audio/BPM/drops (librosa), qualité, tags IA (Gemini sur proxys basse résolution).
4. **Indexer** — base SQLite par event, score « moment fort ».
5. **Chercher / sélectionner** — interface locale avec vignettes.
6. **Pré-monter** — timeline calée sur le BPM, gabarits Reel / TikTok / aftermovie.
7. **Exporter vers Premiere** — XML (OpenTimelineIO) sur proxys, relink HQ.
8. **Finir** — LUT, templates titres/logo, Auto Reframe, presets d'export.
9. **Archiver** — banque « best of » multi-events.

## Statut

Phase 0 (cadrage). Voir `docs/CADRAGE.md`.
