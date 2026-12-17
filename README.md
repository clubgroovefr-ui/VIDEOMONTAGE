# Groove Cut — pipeline de montage vidéo Groove Club

Outil maison pour transformer des heures de rushs d'events en Reels / TikTok et aftermovies, vite.
Principe : tout le travail lourd se fait sur les **proxys** (.LRF de la Pocket 3) ; la HQ n'est touchée qu'à la finition dans **Premiere Pro**.
Le repo contient le code et la configuration, **jamais les vidéos**.

## Ce qui marche aujourd'hui : `groovecut extraits`

Tu lui donnes le dossier d'un event, il te propose les meilleurs moments.

1. Il trouve tous les rushs (sous-dossiers compris) et associe chaque proxy `.LRF` à son `.MP4` HQ (même nom).
2. Il analyse chaque proxy, une mesure toutes les 0,25 s : mouvement (foule qui saute), jeux de lumière, couleurs, volume, **drops** (saut brutal des basses), et écarte le flou, le trop sombre et les mouvements de caméra brusques.
3. Il garde les N meilleurs extraits de 5 s, espacés entre eux.
4. Il produit, dans `<event>/groovecut/` :
   - `extraits.html` : un tableau de bord avec une mini-vidéo par extrait, ses raisons (« drop », « foule / mouvement »…), une case « garder » et un bouton **Télécharger ma sélection** ;
   - `premiere_selects.xml` : une séquence Premiere avec tous les extraits, dans l'ordre chronologique, qui pointe vers la **HQ** ;
   - `extraits.json` : la liste brute.

Aucune IA ni internet à ce stade : uniquement ffmpeg + numpy, ça tourne sur le vieux Mac.

### Installation (une fois, sur Mac)

```bash
brew install ffmpeg
cd VIDEOMONTAGE
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

### Utilisation

```bash
source .venv/bin/activate
groovecut extraits "/Volumes/SSD/2026-08-20_nanna"            # 30 extraits de 5 s
groovecut extraits "/Volumes/SSD/2026-08-20_nanna" -n 50 --duree-min 3 --duree-max 8
groovecut extraits "/Volumes/SSD/2026-08-20_nanna" --poids drop=2 lumiere=0.3   # plus de drops, moins de lumières
```

Puis ouvre `groovecut/extraits.html`, décoche ce que tu ne veux pas, clique **Télécharger ma sélection**, et :

```bash
groovecut premiere ~/Downloads/selection.json "/Volumes/SSD/2026-08-20_nanna"
```

Dans Premiere : **Fichier > Importer** le `.xml` → une séquence prête à monter, sur la HQ.

### Reels automatiques (le plus rapide)

```bash
bash reels_mac.sh "/Volumes/DISQUE/MON_EVENT"                    # 3 Reels 9:16 de 20 s
bash reels_mac.sh "/Volumes/DISQUE/MON_EVENT" --duree 25         # 15 à 30 s
bash reels_mac.sh "/Volumes/DISQUE/MON_EVENT" --son ~/son.mp3 --son-debut 42
```

Chaque Reel : 1080×1920, recadré sur les visages (OpenCV) ou sur le mouvement des personnes (les LEDs et flashs sont ignorés) ; quand l'action est trop étalée, cadre carré sur fond flouté ; coupes calées sur les temps de la musique de l'event
(passage autour du meilleur drop, image synchronisée au moment du drop), fondu de fin.
3 styles : `A_best-of` (coupe tous les 4 temps), `B_energie` (tous les 2 temps), `C_ambiance` (tous les 8 temps).
Sortie : `<event>/groovecut/reels/`. CapCut ne sert plus qu'à une retouche (texte, logo) si besoin.

### Storyboard avant rendu (ce que fait l'app)

```bash
python -m groovecut plan EVENT --style A --duree 20      # storyboard : <event>/groovecut/plan/plan.json + vignettes
python -m groovecut retoucher PLAN.json 3 changer        # case 3 : changer | retirer | cadrage
python -m groovecut rendu PLAN.json --apercu             # aperçu 360x640 depuis les proxys (quelques secondes)
python -m groovecut rendu PLAN.json                      # le Reel HD 1080x1920, seulement celui-là
python -m groovecut habiller FICHE.json                  # logo, accroche, ligne de l'event, carton de fin
```

Bibliothèque des Reels validés : `~/Movies/Groove Cut Reels/<event>/` (un .mp4 + une fiche .json : statut posté, légende, hashtags, habillage).

### Monter dans CapCut

```bash
bash capcut_mac.sh "/Volumes/DISQUE/MON_EVENT"            # clips HQ, sans réencodage (instantané)
bash capcut_mac.sh "/Volumes/DISQUE/MON_EVENT" --leger    # clips 1080p, plus fluides sur un petit Mac
```

Les clips arrivent dans `<event>/groovecut/capcut/`, numérotés dans l'ordre chronologique (`01_drop_…mp4`, `02_foule-mouvement_…mp4`). Dans CapCut : Importer, tout sélectionner, glisser sur la timeline.
Pour n'exporter que ta sélection : `groovecut capcut <event> --selection selection.json`.

L'analyse est mise en cache : relancer avec d'autres réglages est instantané.

## Remplacer un plan et trier les moments (v0.15)

- `groovecut tri <event>` : les meilleurs moments de l'event (`tri.json`) à marquer ★ (favoris.json) ou ✕ (bannis.json, jamais proposés).
- `groovecut candidats <plan.json> <case>` : extraits de remplacement classés par compatibilité entre l'énergie de la musique dans la case et l'intensité de l'image.
- `groovecut bande <plan.json> <rush>` : une image par seconde d'un rush (images clés du proxy) avec l'intensité seconde par seconde.
- `groovecut remplacer <plan.json> <case> <rush> <t> [--exact]` : met ce moment dans la case ; la durée reste celle de la case (donc en rythme), la fenêtre est cherchée à ±1,5 s pour coller à l'énergie, puis le geste est calé sur les temps.

## Dossier rangé par event et récap de l'année (v0.16)

- L'app lit un dossier général (ex. `VIDEO CAM`) : chaque sous-dossier avec des vidéos est un event ; les sous-dossiers caméra (Pocket3_A, Insta360, 01_Rushes, HQ, PROXY…) sont fusionnés avec leur event ; les autres sous-dossiers (ex. `NANNA/COM`) sont des sous-events ; les dossiers de projet (exports, Premiere, audio…) sont ignorés (`groovecut/rangement.py`).
- `groovecut recap <dossier> --events E1 E2 … [--son …] [--duree 60]` : un bloc de plans par event, dans l'ordre de l'année, ★ en priorité ; sans morceau, chaque event garde son propre drop. Le plan garde `titres` (nom + mois de chaque event) pour l'habillage.

## Multicam (v0.17)

- À l'import, coche « Multicam » : la carte est rangée dans un sous-dossier de l'event (CAM A, CAM B, Insta360…). Les rushs déjà à la racine de l'event comptent comme la caméra « Principale ».
- Après l'analyse, les caméras sont synchronisées sur le son (corrélation des attaques) : `groovecut/multicam.json`, avec un indice de confiance par caméra (badge 🎥 sur la carte de l'event).
- Au drop, le vrai son de l'event est gardé et l'angle change tous les 2 temps ; ailleurs, un même instant n'est jamais pris deux fois par deux caméras.
- « 🎥 Autre angle » sur chaque plan : le même instant, vu par la caméra suivante. CLI : `groovecut multicam EVENT`.

## Photos dans le récap (v0.18)

- Mets les photos de ton tel dans un dossier `PHOTOS` à l'intérieur de l'event (AirDrop ou export depuis Photos ; les HEIC sont convertis avec `sips`). Un dossier `PHOTOS…` rangé à côté des events marche aussi : chaque photo va à l'event du même jour.
- « Trier les moments ★ / ✕ » montre aussi les photos, notées (netteté, exposition, couleur, visages), sans les doublons de rafale.
- Récap, case « Ajouter les photos » : polaroid avec le nom de l'event en ouverture de son bloc, rafale d'une photo par temps sur le passage le plus énergique, zoom lent sur le plus calme. 20 % du récap au plus.
- CLI : `groovecut photos EVENT`, `groovecut recap … --sans-photos`.

## Pipeline complet (cible)

1. **Ranger** — arborescence fixe par event (voir `config/event-structure.md`).
2. **Inventorier** — ffprobe, appariement proxy ↔ HQ. ✅ (v0.1)
3. **Analyser** — signaux image/son ✅ (v0.1) ; tags IA Gemini (« mains levées », « logo client ») à venir.
4. **Indexer** — base SQLite multi-events, banque « best of ».
5. **Chercher / sélectionner** — rapport HTML ✅ (v0.1) ; recherche texte à venir.
6. **Pré-monter** — timeline calée sur le BPM, gabarits Reel / TikTok / aftermovie.
7. **Exporter vers Premiere** — XML ✅ (v0.1).
8. **Finir** — LUT, templates titres/logo, Auto Reframe, presets d'export.

Voir `docs/CADRAGE.md`.
