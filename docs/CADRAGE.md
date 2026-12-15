# Cadrage — résumé

Document complet (recherche, comparatif d'outils, risques, roadmap) : https://claude.ai/artifact/6GHG5vyrRuYeSCQ7tezqTT

## Décisions proposées (à valider)

- **Pas de logiciel de montage maison** : le goulot est le dérush. On construit un pipeline d'ingest / indexation / pré-montage, et Premiere Pro reste l'outil de finition.
- **IA vidéo dans le cloud sur proxys** (Gemini API, ≈ 0,02–0,09 $ par heure de rush) plutôt qu'en local : le Mac actuel est un Intel.
- **Matériel** : Premiere v27 et DaVinci Resolve 21 exigent Apple Silicon. Rester en Premiere v26 ; prévoir un Mac Apple Silicon 32 Go.
- **Benchmark** : tester Selects (offre gratuite) sur un event avant de coder les phases 2–3.

## Stack technique prévue

Python 3.11+, ffmpeg/ffprobe, PySceneDetect, librosa, faster-whisper (optionnel), OpenTimelineIO, SQLite, google-genai, petite interface web locale.

## Roadmap

| Phase | Contenu | Critère de passage |
| --- | --- | --- |
| 0 | Cadrage, event test, test Selects | Codecs et volumes connus |
| 1 | Arborescence, ingest, appariement proxy ↔ HQ | Un event inventorié sans intervention |
| 2 | Analyse + base + recherche | 10 bons moments trouvés en < 10 min |
| 3 | Pré-montage BPM + export XML Premiere | Un Reel publiable en < 30 min |
| 4 | Templates, LUT, presets d'export | Un aftermovie en < 3 h |
| 5 | Banque best of, migration Apple Silicon | — |

## Questions ouvertes

- Modèle du Mac (année, RAM) et budget Apple Silicon.
- Caméras, codecs HQ, format des proxys, heures et Go par event.
- Qui monte, et combien de contenus par semaine.
- Stockage actuel des rushs et sauvegarde.
- Event test pour la phase 1.
