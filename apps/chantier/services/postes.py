"""Résolution unifiée des postes de travail du chantier (journal, tâches, équipes et relances).

Règles de cohérence (arbitrages rotation & multi-postes) :
- Chaque poste configuré sur le `CalendrierProjet` ou sur une tâche (`Element.regime_rotation`
  + `Element.postes_travail`) conserve son propre code exact (ex. `MATIN`, `APRES_MIDI`, `NUIT`,
  `CONTINU_JOUR`, `CONTINU_NUIT`, `POSTE_3`), sans fusion silencieuse de deux postes distincts.
- Le poste de jour standard (`JOUR`) est normalisé en `JOURNEE` pour rester 100 %
  compatible avec les rapports historiques et le fonctionnement par défaut sans surcharge.
- Les anciens codes canoniques (`JOURNEE`, `MATIN`, `SOIR`, `NUIT`) restent reconnus et
  reliés automatiquement au poste du chantier lorsqu'il existe une correspondance unique
  (ex. `SOIR` <-> `APRES_MIDI`, `NUIT` <-> `CONTINU_NUIT`).
- Les postes spécifiques d'une tâche (régime ou restriction) ne sont attendus et relancés au
  journal que pendant la période d'activité réelle de cette tâche (non clôturée, démarrée ou
  dans sa fenêtre prévue).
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
    "feuille_active_au_journal_le",
    "fusionner_postes_catalogue",
    "infos_poste",
    "memes_postes",
    "normaliser_code_poste",
    "ordre_poste",
    "poste_est_matin_ou_journee",
    "poste_est_nuit",
    "postes_attendus_pour_perimetre",
    "postes_des_taches_du_projet",
    "postes_du_projet",
    "postes_effectifs_element",
    "tache_correspond_au_poste",
    "tous_postes_du_projet",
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


def _entrees_depuis_bruts(bruts: list[dict]) -> list[dict]:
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


def fusionner_postes_catalogue(*listes: list[dict] | None) -> list[dict]:
    """Fusionne plusieurs listes de postes par code normalisé dans l'ordre chronologique."""
    vus: set[str] = set()
    fusion: list[dict] = []
    for liste in listes:
        for p in liste or []:
            code = normaliser_code_poste(p.get("code"))
            if code in vus:
                continue
            vus.add(code)
            fusion.append(dict(p))
    fusion.sort(key=lambda item: (str(item.get("debut") or HEURE_DEBUT_DEFAUT), item["code"]))
    for ordre, item in enumerate(fusion):
        item["ordre"] = ordre
    return fusion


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
        return _entrees_depuis_bruts(cal_proj.postes_normalises())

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


def postes_des_taches_du_projet(projet, *, arbre=None) -> list[dict]:
    """Postes de travail déclarés sur des régimes propres aux tâches actives de `projet`."""
    if projet is None:
        return []
    if arbre is not None:
        elements = [
            e
            for e in arbre.elements
            if getattr(e, "est_actif", True)
            and getattr(e, "nature", "TRAVAUX") != "ETUDE"
            and getattr(e, "regime_rotation", "")
        ]
    else:
        from apps.projets.models import Element

        elements = list(
            Element.objects.filter(
                projet=projet,
                est_actif=True,
                supprime_le__isnull=True,
            )
            .exclude(nature="ETUDE")
            .exclude(regime_rotation="")
        )
    listes = [_entrees_depuis_bruts(e.postes_travail_normalises()) for e in elements]
    return fusionner_postes_catalogue(*listes)


def tous_postes_du_projet(
    projet,
    jour: date | None = None,
    *,
    cal_proj: CalendrierProjet | None = None,
    arbre=None,
) -> list[dict]:
    """Union des postes du calendrier du chantier et des postes définis sur ses tâches actives."""
    return fusionner_postes_catalogue(
        postes_du_projet(projet, jour, cal_proj=cal_proj),
        postes_des_taches_du_projet(projet, arbre=arbre),
    )


def _chercher_poste_dans_liste(liste: list[dict], code_norm: str) -> dict | None:
    for item in liste:
        if item["code"] == code_norm or item.get("code_brut") == code_norm:
            return item
    if code_norm in FAMILLES_POSTES:
        candidats = [item for item in liste if item.get("poste_journal") == code_norm]
        if len(candidats) == 1:
            return candidats[0]
    return None


def infos_poste(
    projet,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> dict:
    """Résout les métadonnées d'un poste (`code`, `poste_journal`, `libelle`, horaires, ordre)."""
    code_norm = normaliser_code_poste(poste)

    if postes is not None:
        trouve = _chercher_poste_dans_liste(postes, code_norm)
        if trouve is not None:
            return trouve
    else:
        liste_proj = postes_du_projet(projet, jour)
        trouve = _chercher_poste_dans_liste(liste_proj, code_norm)
        if trouve is not None:
            return trouve
        liste_taches = postes_des_taches_du_projet(projet)
        trouve = _chercher_poste_dans_liste(liste_taches, code_norm)
        if trouve is not None:
            return trouve

    # Repli autonome (ex. poste NUIT ad-hoc sur un projet standard ou ancien poste supprimé).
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
    liste = postes if postes is not None else tous_postes_du_projet(projet, jour)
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


def postes_effectifs_element(
    projet,
    element,
    arbre,
    jour: date | None = None,
    *,
    postes_projet: list[dict] | None = None,
) -> list[dict]:
    """Postes de travail effectifs d'un élément (régime propre/hérité + restriction éventuelle)."""
    postes_proj = (
        list(postes_projet) if postes_projet is not None else postes_du_projet(projet, jour)
    )
    porteur_regime = arbre.regime_rotation_porteur(element)
    base = (
        _entrees_depuis_bruts(porteur_regime.postes_travail_normalises())
        if porteur_regime is not None
        else postes_proj
    )
    if not base:
        base = postes_proj

    autorises = arbre.postes_autorises_effectifs(element)
    if not autorises:
        return base

    resultat: list[dict] = []
    vus: set[str] = set()
    for code in autorises:
        info = infos_poste(projet, code, jour, postes=base)
        if info["code"] not in vus:
            vus.add(info["code"])
            resultat.append(dict(info))
    resultat.sort(key=lambda p: (str(p.get("debut") or HEURE_DEBUT_DEFAUT), p["code"]))
    for ordre, p in enumerate(resultat):
        p["ordre"] = ordre
    return resultat or base


def tache_correspond_au_poste(
    projet,
    element,
    arbre,
    poste: str | None,
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> tuple[bool, list[str]]:
    """Indique si `element` est actif sur `poste`, et rend ses codes de postes déclarés."""
    postes_proj = list(postes) if postes is not None else postes_du_projet(projet, jour)
    postes_elem = postes_effectifs_element(
        projet, element, arbre, jour, postes_projet=postes_proj
    )
    codes_eff = [p["code"] for p in postes_elem]
    a_surcharge = (
        arbre.regime_rotation_porteur(element) is not None
        or bool(arbre.postes_autorises_effectifs(element))
    )
    codes_declares = codes_eff if a_surcharge else []
    if not poste:
        return True, codes_declares
    catalogue = fusionner_postes_catalogue(postes_proj, postes_elem)
    correspond = any(
        memes_postes(projet, code, poste, jour, postes=catalogue) for code in codes_eff
    )
    return correspond, codes_declares


def feuille_active_au_journal_le(feuille, arbre, jour: date | None) -> bool:
    """Vrai si `feuille` est active au journal à la date `jour` (période + clôture).

    - Exclut les études, tâches désactivées, hors journal et suspendues.
    - Une tâche clôturée reste active jusqu'à sa date de fin réelle / clôture incluse
      (pour préserver l'historique), puis n'active plus ses postes dès le lendemain.
    - Avant sa date de début (prévue ou réelle), la tâche n'active pas ses postes.
    - Après sa date de fin prévue, une tâche non clôturée reste active uniquement si elle
      est déjà commencée (travaux en retard encore en cours sur le terrain).
    """
    if not getattr(feuille, "est_actif", True):
        return False
    if getattr(feuille, "nature", "TRAVAUX") == "ETUDE":
        return False
    if not all(
        getattr(c, "suivre_au_journal", True) for c in (feuille, *arbre.ancetres(feuille))
    ):
        return False
    if arbre.suspendu(feuille):
        return False
    if jour is None:
        return not getattr(feuille, "cloture", False)

    if getattr(feuille, "cloture", False):
        fin_cloture = getattr(feuille, "date_fin_reelle", None)
        if fin_cloture is None:
            cloture_le = getattr(feuille, "cloture_le", None)
            if cloture_le is not None:
                fin_cloture = cloture_le.date() if hasattr(cloture_le, "date") else cloture_le
        if fin_cloture is None or jour > fin_cloture:
            return False

    debut_prev = getattr(feuille, "date_debut_prevue", None)
    fin_prev = getattr(feuille, "date_fin_prevue", None)
    debut_reel = getattr(feuille, "date_debut_reelle", None)

    if debut_reel is not None and debut_prev is not None:
        debut_effectif = min(debut_reel, debut_prev)
    else:
        debut_effectif = debut_reel or debut_prev

    if debut_effectif is not None and jour < debut_effectif:
        return False

    return not (fin_prev is not None and jour > fin_prev and not arbre.commence(feuille))


def postes_attendus_pour_perimetre(
    projet,
    arbre,
    chemins=(),
    jour: date | None = None,
    *,
    postes: list[dict] | None = None,
) -> list[dict]:
    """Postes réellement actifs pour les tâches suivies au journal sur `chemins` à la date `jour`.

    - Seules les feuilles actives au journal à la date `jour` (non clôturées et dans leur
      période d'exécution) déterminent les postes attendus et relancés.
    - Une tâche qui surcharge son régime de rotation (ex. `3X8` sur un chantier `STANDARD`)
      injecte ses postes pendant sa période active, puis laisse le périmètre revenir au
      calendrier normal dès sa clôture ou hors période.
    - Si aucune feuille n'est active ce jour-là sur le périmètre, repli sur les postes du chantier.
    """
    postes_proj = list(postes) if postes is not None else postes_du_projet(projet, jour)
    if arbre is None:
        return postes_proj

    feuilles = [
        f
        for f in arbre.feuilles(actives=True)
        if feuille_active_au_journal_le(f, arbre, jour)
        and (not chemins or any(f.chemin.startswith(c) for c in chemins))
    ]
    if not feuilles:
        return postes_proj

    listes = [
        postes_effectifs_element(projet, f, arbre, jour, postes_projet=postes_proj)
        for f in feuilles
    ]
    resultat = fusionner_postes_catalogue(*listes)
    return resultat or postes_proj
