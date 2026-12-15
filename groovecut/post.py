"""Aide au post (Instagram / TikTok) : accroches, légendes, hashtags et conseils de reach.

Bibliothèque standard uniquement (utilisé directement par l'app). Tout est modifiable dans l'app :
ce sont des propositions, pas des formules magiques.
"""
from __future__ import annotations

import re
import unicodedata


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def suggestions(event: str, ville: str = "Lille", lieu: str = "", dj: str = "", compte: str = "",
                style: str = "") -> dict:
    ev = event.strip() or "la soirée"
    ville = ville.strip() or "Lille"
    ou = lieu.strip() or ev
    dj_txt = f" avec {dj.strip()}" if dj.strip() else ""
    accroches = [
        f"POV : t'étais au {ev}",
        "Attends le drop…",
        f"{ville}, samedi soir. Voilà ce que t'as raté.",
        f"Le moment où {ou} a basculé",
        "Ton prochain samedi soir, c'est ici",
    ]
    booking = f"\n\nBooking DJ pour ton bar, ta salle ou ton event : {compte.strip()}" if compte.strip() else \
        "\n\nBooking DJ pour ton bar, ta salle ou ton event : lien en bio"
    legendes = [
        f"{ev}{dj_txt} 🔥 Tague celui ou celle qui était là 👇{booking}",
        f"Envoie ça à ton crew pour la prochaine 👀 {ev}, {ville}.{booking}",
        f"Le son, la foule, le drop. {ev}{dj_txt}. On remet ça quand ?{booking}",
    ]
    tags = []
    for t in (_slug(ev), _slug(ville), "soiree" + _slug(ville), "dj", _slug(dj) if dj.strip() else "nightlife"):
        if t and "#" + t not in tags:
            tags.append("#" + t)
    return {"accroches": accroches, "legendes": legendes, "hashtags": tags[:5], "conseils": CONSEILS}


# Conseils : chaque ligne dit d'où vient l'info et à quel point elle est sûre.
CONSEILS = [
    {"t": "5 hashtags maximum, précis plutôt que génériques.",
     "src": "Instagram limite à 5 depuis décembre 2025 ; TikTok applique aussi un plafond de 5 (signalé par les utilisateurs).",
     "sur": "vérifié"},
    {"t": "Une accroche lisible dès la première seconde (le texte d'ouverture de l'habillage).",
     "src": "Les premières secondes décident si la vidéo est montrée plus largement : consensus des guides 2026, pas de chiffre officiel.",
     "sur": "bonne pratique"},
    {"t": "Pousse à l'envoi en message (« envoie ça à ton crew ») plus qu'au like.",
     "src": "Adam Mosseri (Instagram) cite le temps de visionnage, les likes rapportés à la portée et les envois en DM comme signaux principaux.",
     "sur": "vérifié (Instagram)"},
    {"t": "Poste le même fichier sur Insta et TikTok, sans filigrane.",
     "src": "Instagram dit favoriser le contenu original ; l'exclusion des vidéos avec filigrane TikTok est rapportée par des guides, pas confirmée ici. Les exports Groove Cut n'en ont pas.",
     "sur": "bonne pratique"},
    {"t": "Teste une variante en « Reel d'essai » sur Instagram avant de la montrer à tes abonnés.",
     "src": "Fonction officielle Instagram : le Reel est d'abord montré à des non-abonnés.",
     "sur": "vérifié"},
    {"t": "Heure de publication : pas de règle universelle. Regarde Statistiques > Audience > heures d'activité, et poste dans les 24 h après l'event tant que les gens en parlent.",
     "src": "Les « meilleures heures » publiées varient d'une étude à l'autre ; la règle des 24 h est une supposition à tester.",
     "sur": "à tester"},
    {"t": "Musique de l'event : si le DJ passe des morceaux du commerce, la plateforme peut couper le son ou bloquer la vidéo. Un son de ta bibliothèque libre de droits évite le risque.",
     "src": "Droits d'auteur : risque réel, impossible de prédire au cas par cas.",
     "sur": "risque"},
]
