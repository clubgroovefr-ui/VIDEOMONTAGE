# Cadrage — résumé

Document complet (recherche, comparatif d'outils, risques, roadmap) : https://claude.ai/artifact/6GHG5vyrRuYeSCQ7tezqTT

## Décisions proposées (à valider)

- **Pas de logiciel de montage maison** : le goulot est le dérush. On construit un pipeline d'ingest / indexation / pré-montage, et Premiere Pro reste l'outil de finition.
- **IA vidéo dans le cloud sur proxys** (Gemini API, ≈ 0,02–0,09 $ par heure de rush) plutôt qu'en local.
- **Matériel** : le MacBook Pro 2016 (i5 2 cœurs, 8 Go, Monterey) est bloqué en Premiere 25 (Premiere 26 exige macOS 14). Machine de montage à trouver maintenant : PC NVIDIA existant, PC cloud (Shadow) ou Mac Apple Silicon.

## Caméras

- Surtout 2× DJI Osmo Pocket 3 ; 20 à 100 Go par event.
- HQ : MP4 H.264 ou H.265 (HEVC), jusqu'à 4K.
- Proxy auto `.LRF` (vérifié) : H.264 1280×720, 29,97 i/s, ~9,75 Mb/s, AAC mono, ≈ 4,4 Go/h. Même nom de base que la HQ.
- Event test : Nanna (2 Pocket 3).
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

- « NVIDIA » = PC gamer local (quelle RTX ?) ou GeForce NOW ?
- Réglages Pocket 3 : H.264/H.265, 4K/1080p, D-Log M ?
- Qui monte, et combien de contenus par semaine.
- Stockage actuel des rushs et sauvegarde.
