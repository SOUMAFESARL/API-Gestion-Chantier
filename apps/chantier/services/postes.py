"""Résolution unifiée des postes de travail du chantier (journal, équipes et relances).

Règles de cohérence (arbitrages rotation & multi-postes) :
- Chaque poste configuré sur le `CalendrierProjet` conserve son propre code exact
  (ex. `MATIN`, `APRES_MIDI`, `NUIT`, `CONTINU_JOUR`, `CONTINU_NUIT`, `POSTE_3`), sans
  limite de tranche horaire et sans fusion silencieuse de deux postes personnalisés.
- Le poste de jour standard (`JOUR`) est normalisé en `JOURNEE` pour rester 100 %
  compatible avec les rapports historiques et le fonctionnement par défaut sans surcharge.
- Les anciens codes canoniques (`JOURNEE`, `MATIN`, `SOIR`, `NUIT`) restent reconnus et
  reliés automatiquement au poste du chantier lorsqu'il existe une correspondance unique
  (ex. `SOIR` <-> `APRES_MIDI`, `NUIT` <-> `CONTINU_NUIT`).
"""

from __future__ import annotations

import re
from datetime import date

from apps.projets.models.calendrier import (
    HEURE_DEBUT_DEFAUT,
    HEURE_FIN_DEFAUT,
    CalendrierProjet,
    SemaineType,
    poste_journal_pour_poste,
)

__all__ = [
    "CODE_POSTE_RE",
    "FAMILLES_POSTES",
    "LIBELLES_POSTES_DEFAUT",
    "equipe_correspond_au_poste",
    "famille_poste_depuis_code",
    "infos_poste",
    "memes_postes",
    "normaliser_code_poste",
    "ordre_poste",
    "poste_est_matin_ou_journee",
    "poste_est_nuit",
    "postes_attendus_pour_perimetre",
    "postes_du_projet",
    "tache_correspond_au_poste",
]

CODE_POSTE_RE = re.compile(r"^[A-Z0-9_-]{1,30}$")
FAMILLES_POSTES: tuple[str, ...] = ("JOURNEE", "MATIN", "SOIR", "NUIT")

LIBELLES_POSTES_DEFAUT: dict[str, str] = {
    "JOURNEE": "Journée standard",
    "MATIN": "Poste du matin",
    "SOIR": "Poste du soir",
    "NUIT": "Poste de nuit",
}

HORAIRES_FAMILLE_DEFAUT: dict[str, tuple[str, str, bool]] = {
    "JOURNEE": (HEURE_DEBUT_DEFAUT, HEURE_FIN_DEFAUT, False),
    "MATIN": ("06:00", "14:00", False),
    "SOIR": ("14:00", "22:00", False),
    "NUIT": ("20:00", "05:00", True),
}

_RANG_FAMILLE: dict[str, int] = {
    "MATIN": 0,
    "JOURNEE": 1,
    "SOIR": 2,
    "NUIT": 3,
}


def normaliser_code_poste(code: str | None) -> str:
    """Normalise un code de poste (`JOUR` ou vide -> `JOURNEE`)."""
    brut = str(code or "").strip().upper()
    if not brut or brut == "JOUR":
        return "JOURNEE"
    return brut


def famille_poste_depuis_code(code: str | None) -> str:
    """Déduit la famille (`JOURNEE`, `MATIN`, `SOIR`, `NUIT`) à partir du seul code."""
    norm = normaliser_code_poste(code)
    if norm in ("JOURNEE", "CONTINU_JOUR"):
        return "JOURNEE"
    if norm == "MATIN" or norm.startswith("MATIN"):
        return "MATIN"
    if norm in ("SOIR", "APRES_MIDI") or norm.startswith(("SOIR", "APRES_MIDI")):
        return "SOIR"
    if norm in ("NUIT", "CONTINU_NUIT") or "NUIT" in norm:
        return "NUIT"
    return "JOURNEE"


def postes_du_projet(
    projet,
    jour: date | None = None,
    *,
    cal_proj: CalendrierProjet | None = None,
) -> list[dict]:
    """Rend les postes de travail ordonnés chronologiquement pour `projet`."""
    if cal_proj is None and projet is not None:
        cal_proj = CalendrierProjet.objects.filter(
            projet=projet, supprime_le__isnull=True
        ).first()

    if cal_proj is not None:
        bruts = cal_proj.postes_normalises()
        entrees: list[dict] = []
        for idx, p in enumerate(bruts):
            code_brut = str(p.get("code") or "JOUR").strip().upper()
            code = normaliser_code_poste(code_brut)
            debut = str(p.get("debut") or HEURE_DEBUT_DEFAUT).strip() or HEURE_DEBUT_DEFAUT
            fin = str(p.get("fin") or HEURE_FIN_DEFAUT).strip() or HEURE_FIN_DEFAUT
            chevauche = bool(p.get("chevauche_minuit")) or (fin < debut)
            famille = p.get("poste_journal") or poste_journal_pour_poste(p)
            entrees.append(
                {
                    "code": code,
                    "code_brut": code_brut,
                    "poste_journal": famille,
                    "libelle": str(
                        p.get("libelle") or LIBELLES_POSTES_DEFAUT.get(famille, code)
                    ).strip(),
                    "debut": debut,
                    "fin": fin,
                    "chevauche_minuit": chevauche,
                    "_idx": idx,
                }
            )
        entrees.sort(key=lambda item: (item["debut"], item["_idx"]))
        resultat: list[dict] = []
        for ordre, item in enumerate(entrees):
            item.pop("_idx", None)
            item["ordre"] = ordre
            resultat.append(item)
        return resultat

    from apps.chantier.services.journal import aujourdhui

    horaires = SemaineType.courante().horaires_du_jour(jour or aujourdhui())
    debut = str(horaires.get("heure_debut") or HEURE_DEBUT_DEFAUT)
    fin = str(horaires.get("heure_fin") or HEURE_FIN_DEFAUT)
    chevauche = bool(horaires.get("chevauche_minuit")) or (fin < debut)
    return [
        {
            "code": "JOURNEE",
            "code_brut": "JOUR",
            "poste_journal": "NUIT" if chevauche else "JOURNEE",
            "libelle": "Poste de jour",
            "debut": debut,
            "fin": fin,
            "chevauche_minuit": chevauche,
            "ordre": 0,
        }
    ]


def infos_poste(
    projet,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> dict:
    """Résout les métadonnées d'un poste (`code`, `poste_journal`, `libelle`, horaires, ordre)."""
    liste = postes if postes is not None else postes_du_projet(projet, jour)
    code_norm = normaliser_code_poste(poste)

    # 1) Correspondance exacte sur le code normalisé ou brut.
    for item in liste:
        if item["code"] == code_norm or item.get("code_brut") == code_norm:
            return item

    # 2) Correspondance unique par famille pour les codes historiques (ex. SOIR <-> APRES_MIDI).
    if code_norm in FAMILLES_POSTES:
        candidats = [item for item in liste if item.get("poste_journal") == code_norm]
        if len(candidats) == 1:
            return candidats[0]

    # 3) Repli autonome (ex. poste NUIT ad-hoc sur un projet standard ou ancien poste supprimé).
    famille = famille_poste_depuis_code(code_norm)
    debut, fin, chevauche = HORAIRES_FAMILLE_DEFAUT.get(
        famille, (HEURE_DEBUT_DEFAUT, HEURE_FIN_DEFAUT, False)
    )
    return {
        "code": code_norm,
        "code_brut": code_norm,
        "poste_journal": famille,
        "libelle": LIBELLES_POSTES_DEFAUT.get(code_norm)
        or LIBELLES_POSTES_DEFAUT.get(famille, code_norm),
        "debut": debut,
        "fin": fin,
        "chevauche_minuit": chevauche,
        "ordre": 100 + _RANG_FAMILLE.get(famille, 1),
    }


def memes_postes(
    projet,
    poste_a: str | None,
    poste_b: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> bool:
    """Vrai si `poste_a` et `poste_b` désignent le même poste sur `projet` (alias inclus)."""
    norm_a = normaliser_code_poste(poste_a)
    norm_b = normaliser_code_poste(poste_b)
    if norm_a == norm_b:
        return True
    liste = postes if postes is not None else postes_du_projet(projet, jour)
    info_a = infos_poste(projet, norm_a, jour, postes=liste)
    info_b = infos_poste(projet, norm_b, jour, postes=liste)
    return info_a["code"] == info_b["code"]


def poste_est_nuit(
    projet,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> bool:
    """Vrai si le poste franchit minuit ou relève de la famille `NUIT`."""
    info = infos_poste(projet, poste, jour, postes=postes)
    return bool(info.get("chevauche_minuit")) or info.get("poste_journal") == "NUIT"


def poste_est_matin_ou_journee(
    projet,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> bool:
    """Vrai si le poste démarre le matin ou en journée (risque de fatigue après une nuit)."""
    info = infos_poste(projet, poste, jour, postes=postes)
    if bool(info.get("chevauche_minuit")) or info.get("poste_journal") == "NUIT":
        return False
    if info.get("poste_journal") in ("MATIN", "JOURNEE"):
        return True
    debut = str(info.get("debut") or HEURE_DEBUT_DEFAUT)
    return "04:00" <= debut < "13:00"


def ordre_poste(
    projet,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> tuple[int, str]:
    """Clé de tri chronologique des postes au sein d'une même journée."""
    info = infos_poste(projet, poste, jour, postes=postes)
    return (int(info.get("ordre", 100)), str(info.get("debut") or HEURE_DEBUT_DEFAUT))


def equipe_correspond_au_poste(
    rotation,
    poste: str | None,
    projet,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> bool:
    """Indique si l'équipe est affectée au poste `poste` (ou transversale / sans poste)."""
    if rotation is None or not getattr(rotation, "actif", False):
        return True
    poste_eq = str(getattr(rotation, "poste_travail", None) or "").strip()
    if not poste_eq:
        return True
    return memes_postes(
        projet,
        poste_eq,
        poste,
        jour,
        postes=postes,
    )


def tache_correspond_au_poste(
    projet,
    element,
    arbre,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> tuple[bool, list[str]]:
    """Indique si `element` est actif sur `poste`, et rend ses postes autorisés effectifs."""
    autorises = arbre.postes_autorises_effectifs(element)
    if not autorises or not poste:
        return True, autorises
    liste = postes if postes is not None else postes_du_projet(projet, jour)
    correspond = any(
        memes_postes(projet, code, poste, jour, postes=liste) for code in autorises
    )
    return correspond, autorises


def postes_attendus_pour_perimetre(
    projet,
    arbre,
    chemins=(),
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> list[dict]:
    """Postes réellement actifs pour les tâches suivies au journal sur `chemins`.

    - Si aucune feuille suivie n'existe encore (ou au moins une feuille hérite de tout le
      chantier sans restriction), tous les postes configurés du chantier sont inclus.
    - Si toutes les feuilles du périmètre portent une restriction explicite (ex. un lot
      « Second œuvre » en `["JOURNEE"]` sur un chantier `3X8`), seuls leurs postes sont
      attendus et relancés.
    - Un poste explicitement demandé par un lot hors configuration globale (ex. `JOURNEE` sur
      un chantier `3X8` ou `NUIT` sur un chantier standard) est résolu via `infos_poste`.
    """
    postes_proj = list(postes) if postes is not None else postes_du_projet(projet, jour)
    if arbre is None:
        return postes_proj

    feuilles = [
        f
        for f in arbre.feuilles(actives=True)
        if getattr(f, "nature", "TRAVAUX") != "ETUDE"
        and all(getattr(c, "suivre_au_journal", True) for c in (f, *arbre.ancetres(f)))
        and not arbre.suspendu(f)
        and (not chemins or any(f.chemin.startswith(c) for c in chemins))
    ]
    if not feuilles:
        return postes_proj

    herite_projet = False
    codes_explicites: list[str] = []
    vus_codes: set[str] = set()
    for f in feuilles:
        autorises = arbre.postes_autorises_effectifs(f)
        if not autorises:
            herite_projet = True
        else:
            for code in autorises:
                if code not in vus_codes:
                    vus_codes.add(code)
                    codes_explicites.append(code)

    resultat: list[dict] = []
    if herite_projet:
        resultat.extend(postes_proj)
    else:
        for p in postes_proj:
            if any(
                memes_postes(projet, c, p["code"], jour, postes=postes_proj)
                for c in codes_explicites
            ):
                resultat.append(p)

    for code in codes_explicites:
        if any(
            memes_postes(projet, code, existant["code"], jour, postes=postes_proj)
            for existant in resultat
        ):
            continue
        resultat.append(infos_poste(projet, code, jour, postes=postes_proj))

    if not resultat:
        return postes_proj
    resultat.sort(
        key=lambda p: (
            ordre_poste(projet, p["code"], jour, postes=postes_proj),
            p["code"],
        )
    )
    return resultat
