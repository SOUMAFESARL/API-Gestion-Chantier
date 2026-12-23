"""Moteur de calcul pur pour les avancements et le calendrier d'entreprise.

Fonctions pures, déterministes et testables unitairement :
- Formule 1 : physique d'une feuille (quantité, pourcentage déclaré ou jalon).
- Formules 2 et 3 : physique d'un parent et du projet, moyenne des enfants pondérée par le
  montant (décisions v1.2 du découpage, §8 et §9).
- Formule 4 : temporel d'une case et du projet (jours ouvrés écoulés sur la baseline).
- Formule 5 : écart (temporel - physique), pour chaque case et pour le projet.
- Calendrier d'entreprise et comptage des jours ouvrés.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings

from apps.core.enums import BadgeSante, StatutActivite
from apps.projets.services.calendrier_ouvre import (
    CALENDRIER_PAR_DEFAUT_SEMAINE,
    Calendrier,
    calendrier_entreprise,
)
from apps.referentiels.models import JourFerie

logger = logging.getLogger(__name__)

__all__ = [
    "CALENDRIER_PAR_DEFAUT_SEMAINE",
    "Calendrier",
    "ResultatCase",
    "calculer_arbre",
    "calculer_avancement_physique_activite",
    "calculer_avancement_physique_feuille",
    "calculer_avancement_physique_projet",
    "calculer_avancement_temporel_element",
    "calculer_avancement_temporel_projet",
    "calculer_delta_element",
    "calculer_delta_projet",
    "calculer_temporels_arbre",
    "calendrier_entreprise",
    "compter_jours_ouvres",
    "couverture_budget_projet",
    "determiner_badge",
    "determiner_badge_brut",
    "est_jour_ouvre",
    "obtenir_jours_feries_ci",
    "obtenir_jours_feries_pays",
    "resultat_projet",
]


# --------------------------------------------------------------------------
# Calendrier & Jours Ouvrés
# --------------------------------------------------------------------------

def obtenir_jours_feries_pays(pays: str, annee_min: int, annee_max: int) -> tuple[set[date], bool]:
    """Récupère les jours fériés pour le pays donné (table plateforme + repli légal)."""
    from apps.referentiels.services.jours_feries_pays import (
        obtenir_jours_feries_pays as _obtenir_pays,
    )

    return _obtenir_pays(pays, annee_min, annee_max)


def obtenir_jours_feries_ci(annee_min: int, annee_max: int) -> tuple[set[date], bool]:
    """Alias historique pour la Côte d'Ivoire (CI)."""
    return obtenir_jours_feries_pays("CI", annee_min, annee_max)


def est_jour_ouvre(d: date, jours_feries: Calendrier | set[date] | frozenset[date]) -> bool:
    """Vérifie si un jour donné est ouvré.

    Accepte soit une instance de Calendrier d'entreprise (règle des 3 couches :
    exceptions, puis fériés nationaux, puis semaine type), soit un ensemble de dates
    (comportement historique : lundi à vendredi hors dates de l'ensemble).
    """
    if isinstance(jours_feries, Calendrier):
        return jours_feries.est_ouvre(d)
    return d.weekday() < 5 and d not in jours_feries


def compter_jours_ouvres(
    debut: date,
    fin: date,
    jours_feries: Calendrier | set[date] | frozenset[date],
) -> int:
    """Compte le nombre de jours ouvrés inclus entre debut et fin (bornes incluses).

    Accepte soit un Calendrier d'entreprise, soit un ensemble de dates de jours fériés.
    """
    if fin < debut:
        return 0
    total = 0
    courant = debut
    un_jour = timedelta(days=1)
    while courant <= fin:
        if est_jour_ouvre(courant, jours_feries):
            total += 1
        courant += un_jour
    return total


# --------------------------------------------------------------------------
# Avancements physiques et temporels sur l'arbre (F3 généralisée, décisions v1.2 §8 et §9)
# --------------------------------------------------------------------------
#
# **Le principe ne change pas** : on mesure sur les cases du bas (les feuilles) et une moyenne
# pondérée remonte jusqu'au projet. Deux différences : le poids est partout le **montant**
# (les quantités ne s'additionnent pas entre unités), et le nombre d'étages est libre.
#
# | Situation                                  | Poids         | Physique du parent              |
# | Feuille avec un montant                    | son montant   | —                               |
# | Tous les enfants ont un poids              | leur somme    | moyenne pondérée des enfants    |
# | Enfants partiellement chiffrés + enveloppe | l'enveloppe   | Σ(physique x poids) / enveloppe |
# | Partiellement chiffrés, sans enveloppe     | aucun         | sur les chiffrés, « partiel »   |
# | Aucun montant connu                        | aucun         | « indisponible » (None)         |


class ResultatCase:
    """Le calcul d'une case : son poids, son physique, et ce qui le rend partiel."""

    __slots__ = ("exclus", "partiel", "physique", "poids", "poids_nul")

    def __init__(self, poids, physique, partiel=False, exclus=0, poids_nul=False):
        self.poids = poids
        self.physique = physique
        self.partiel = partiel
        self.exclus = exclus
        self.poids_nul = poids_nul


def calculer_avancement_physique_feuille(feuille) -> float:
    """F3 formule 1 : quantité réalisée / quantité prévue, ou pourcentage déclaré, ou jalon.

    100 % si la feuille est clôturée. Plafonné à 100 % (un dépassement s'affiche ailleurs), 0 %
    tant qu'une feuille en quantité n'a pas de quantité prévue.
    """
    if getattr(feuille, "cloture", False) or getattr(feuille, "statut", None) == StatutActivite.CLOTURE:
        return 100.0
    mode = getattr(feuille, "mode_mesure", "QUANTITE")
    if mode == "POURCENTAGE":
        return float(round(max(0.0, min(100.0, float(feuille.pourcentage_declare or 0))), 2))
    if mode == "JALON":
        return 0.0
    q_prevue = getattr(feuille, "quantite_prevue", None) or 0
    if q_prevue <= 0:
        return 0.0
    q_realisee = getattr(feuille, "quantite_realisee", None) or 0
    pourcentage = (float(q_realisee) / float(q_prevue)) * 100.0
    return float(round(max(0.0, min(100.0, pourcentage)), 2))


# Rétrocompatibilité des appels : une activité d'hier est une feuille d'aujourd'hui.
calculer_avancement_physique_activite = calculer_avancement_physique_feuille


def _poids_feuille(feuille):
    montant = getattr(feuille, "montant", None)
    return Decimal(montant) if montant and montant > 0 else None


def _combiner(enfants: list[ResultatCase], enveloppe) -> ResultatCase:
    """Le poids et le physique d'un parent à partir de ses enfants (§8)."""
    enveloppe = Decimal(enveloppe) if enveloppe and enveloppe > 0 else None
    contributifs = [r for r in enfants if not r.poids_nul]
    if not contributifs:
        return ResultatCase(enveloppe, None, False, 0)
    chiffres = [r for r in contributifs if r.poids is not None and r.physique is not None]
    exclus = len(contributifs) - len(chiffres) + sum(r.exclus for r in contributifs)
    partiel_enfant = any(r.partiel for r in chiffres)
    somme_poids = sum((r.poids for r in chiffres), Decimal(0))
    somme_ponderee = sum((Decimal(str(r.physique)) * r.poids for r in chiffres), Decimal(0))

    if chiffres and len(chiffres) == len(contributifs):
        physique = float(round(somme_ponderee / somme_poids, 2)) if somme_poids else 0.0
        return ResultatCase(somme_poids, physique, partiel_enfant, exclus)
    if chiffres and enveloppe is not None:
        physique = float(round(min(Decimal(100), somme_ponderee / enveloppe), 2))
        return ResultatCase(enveloppe, physique, partiel_enfant, exclus)
    if chiffres:
        physique = float(round(somme_ponderee / somme_poids, 2)) if somme_poids else 0.0
        return ResultatCase(somme_poids, physique, True, exclus)
    mesures = [r for r in contributifs if r.physique is not None]
    if mesures:
        exclus_mesures = len(contributifs) - len(mesures) + sum(r.exclus for r in contributifs)
        partiel_mesures = len(mesures) < len(contributifs) or any(r.partiel for r in mesures)
        somme_physique = sum((Decimal(str(r.physique)) for r in mesures), Decimal(0))
        physique = float(round(somme_physique / Decimal(len(mesures)), 2))
        return ResultatCase(enveloppe, physique, partiel_mesures, exclus_mesures)
    return ResultatCase(enveloppe, None, False, exclus)


def calculer_arbre(arbre) -> dict:
    """Le résultat de chaque case active de l'arbre, des feuilles vers les racines.

    Rend `{element_id: ResultatCase}`. Une case désactivée sort des calculs (§10).
    """
    resultats: dict = {}

    def visiter(element) -> ResultatCase:
        enfants = arbre.enfants_actifs(element)
        est_poids_nul = bool(getattr(element, "poids_nul", False))
        if not enfants:
            poids = None if est_poids_nul else _poids_feuille(element)
            physique = calculer_avancement_physique_feuille(element)
            # Sans montant ou à poids nul, la feuille a un physique mais ne pèse rien au-dessus d'elle.
            resultat = ResultatCase(poids, physique, poids_nul=est_poids_nul)
        else:
            res = _combiner([visiter(e) for e in enfants], element.enveloppe)
            resultat = (
                ResultatCase(None, res.physique, res.partiel, res.exclus, poids_nul=True)
                if est_poids_nul
                else res
            )
        resultats[element.pk] = resultat
        return resultat

    for racine in arbre.racines():
        if racine.est_actif:
            visiter(racine)
    return resultats


def _budget_reference_projet(projet):
    """Budget de référence du projet (contractuel + avenants s'il existe, sinon prévisionnel)."""
    budget = getattr(projet, "budget_reference", None)
    if budget is not None:
        return budget
    return getattr(projet, "budget_initial_montant", None)


def resultat_projet(projet, arbre=None, resultats=None) -> ResultatCase:
    """Règle de tout parent appliquée au projet ; son budget de référence sert d'enveloppe."""
    from apps.projets.selectors.arbre import charger_arbre

    arbre = arbre or charger_arbre(projet)
    resultats = resultats if resultats is not None else calculer_arbre(arbre)
    racines = [r for r in arbre.racines() if r.est_actif]
    if not racines:
        return ResultatCase(None, None)
    return _combiner([resultats[r.pk] for r in racines], _budget_reference_projet(projet))


def calculer_avancement_physique_projet(projet) -> tuple[float, str]:
    """F3 formule 3 : la règle de tout parent. Rend 0.0 quand l'avancement est indisponible —
    le stockage du projet reste un nombre ; l'arbre, lui, dit « indisponible »."""
    resultat = resultat_projet(projet)
    return (resultat.physique if resultat.physique is not None else 0.0), "MONTANT"


def couverture_budget_projet(projet) -> dict[str, Any]:
    """Combien de feuilles n'ont pas de montant, et quelle part du budget les montants couvrent."""
    from apps.projets.selectors.arbre import charger_arbre

    arbre = charger_arbre(projet)
    feuilles = arbre.feuilles()
    sans_montant = sum(1 for f in feuilles if not f.montant)
    resultats = calculer_arbre(arbre)
    somme = sum(
        (
            resultats[r.pk].poids
            for r in arbre.racines()
            if r.est_actif and resultats.get(r.pk) and resultats[r.pk].poids
        ),
        Decimal(0),
    )
    b_projet = _budget_reference_projet(projet)
    part = (
        float(round(float(somme) / float(b_projet) * 100.0, 2))
        if b_projet and Decimal(str(b_projet)) > 0
        else None
    )
    return {"feuilles_sans_montant": sans_montant, "part_budget_couverte": part}


def calculer_avancement_temporel_element(
    element,
    date_reference: date,
    jours_feries: Calendrier | set[date] | frozenset[date],
    *,
    preferer_prevues: bool = False,
) -> float | None:
    """F3 formule 4 sur les dates propres d'une case : jours ouvrés écoulés / jours ouvrés totaux.

    Par défaut : baseline complète d'abord, à défaut dates prévues.
    Avec `preferer_prevues=True` : dates prévues complètes d'abord, à défaut baseline.
    Bornes incluses ; 0 % avant le début, 100 % à partir de la fin.
    """
    debut_base = getattr(element, "date_debut_baseline", None)
    fin_base = getattr(element, "date_fin_baseline", None)
    debut_prev = getattr(element, "date_debut_prevue", None)
    fin_prev = getattr(element, "date_fin_prevue", None)

    paires = (
        ((debut_prev, fin_prev), (debut_base, fin_base))
        if preferer_prevues
        else ((debut_base, fin_base), (debut_prev, fin_prev))
    )
    debut, fin = None, None
    for d, f in paires:
        if d and f and f >= d:
            debut, fin = d, f
            break
    if not debut or not fin:
        return None

    if date_reference < debut:
        return 0.0
    if date_reference >= fin:
        return 100.0

    total_ouvres = compter_jours_ouvres(debut, fin, jours_feries)
    if total_ouvres <= 0:
        return 100.0

    ecoules_ouvres = compter_jours_ouvres(debut, date_reference, jours_feries)
    ratio = (ecoules_ouvres / total_ouvres) * 100.0
    return float(round(max(0.0, min(100.0, ratio)), 2))


def calculer_temporels_arbre(
    arbre,
    resultats,
    date_reference,
    calendrier,
    *,
    preferer_prevues: bool = False,
) -> dict:
    """Le temporel de chaque case active : sur ses dates pour une feuille ; pour un parent,
    la moyenne de ses enfants avec les mêmes poids que le physique — ou moyenne simple si non
    chiffrés, et adaptation propre si les dates des enfants sont partielles ou absentes (§9)."""
    temporels: dict = {}

    def visiter(element):
        enfants = arbre.enfants_actifs(element)
        propre = calculer_avancement_temporel_element(
            element,
            date_reference,
            calendrier,
            preferer_prevues=preferer_prevues,
        )
        if not enfants:
            temporels[element.pk] = propre
            return propre
        valeurs = [(visiter(e), resultats.get(e.pk)) for e in enfants]
        valeurs = [(t, r) for t, r in valeurs if not (r and r.poids_nul)]
        if not valeurs:
            temporels[element.pk] = propre
            return propre
        complets = all(t is not None and r and r.poids for t, r in valeurs)
        if complets:
            total = sum(r.poids for _, r in valeurs)
            moyenne = sum(Decimal(str(t)) * r.poids for t, r in valeurs) / total if total else 0
            temporels[element.pk] = float(round(moyenne, 2))
            return temporels[element.pk]

        dates_enfants = [(t, r) for t, r in valeurs if t is not None]
        if dates_enfants:
            # Dates partielles avec engagement propre du parent : repli sur `propre` pour les
            # enfants non datés.
            if propre is not None and len(dates_enfants) < len(valeurs):
                etendus_ponderes = [
                    (t if t is not None else propre, r.poids)
                    for t, r in valeurs
                    if r and r.poids
                ]
                if len(etendus_ponderes) == len(valeurs):
                    total = sum(p for _, p in etendus_ponderes)
                    moyenne = sum(Decimal(str(t)) * p for t, p in etendus_ponderes) / total
                    temporels[element.pk] = float(round(moyenne, 2))
                    return temporels[element.pk]
                temporels[element.pk] = propre
                return propre

            ponderes = [(t, r.poids) for t, r in dates_enfants if r and r.poids]
            if ponderes:
                total = sum(p for _, p in ponderes)
                moyenne = sum(Decimal(str(t)) * p for t, p in ponderes) / total if total else 0
                temporels[element.pk] = float(round(moyenne, 2))
                return temporels[element.pk]

            moyenne = sum(Decimal(str(t)) for t, _ in dates_enfants) / Decimal(len(dates_enfants))
            temporels[element.pk] = float(round(moyenne, 2))
            return temporels[element.pk]

        temporels[element.pk] = propre
        return propre

    for racine in arbre.racines():
        if racine.est_actif:
            visiter(racine)
    return temporels


def calculer_avancement_temporel_projet(
    projet,
    date_reference: date,
    jours_feries: Calendrier | set[date] | frozenset[date],
) -> tuple[float, list[str]]:
    """Temporel du projet : issu du découpage (moyenne pondérée ou simple des racines actives,
    adaptation aux dates partielles) ; repli sur les dates du projet si aucune date au découpage.

    Rend aussi les avertissements `CASE_SANS_DATES:<intitulé>` des racines sans dates.
    """
    from apps.projets.selectors.arbre import charger_arbre

    arbre = charger_arbre(projet, actifs_seulement=True)
    resultats = calculer_arbre(arbre)
    temporels = calculer_temporels_arbre(arbre, resultats, date_reference, jours_feries)
    avertissements = []
    racines = [r for r in arbre.racines() if r.est_actif]
    propre = calculer_avancement_temporel_element(projet, date_reference, jours_feries)

    avec_temporel = []
    for racine in arbre.racines():
        if not racine.est_actif:
            continue
        res = resultats.get(racine.pk)
        if res and res.poids_nul:
            continue
        t = temporels.get(racine.pk)
        if t is None:
            avertissements.append(f"CASE_SANS_DATES:{racine.libelle}")
        avec_temporel.append((racine, t, res))

    datees = [(r, t, res) for r, t, res in avec_temporel if t is not None]
    if not datees:
        return (propre if propre is not None else 0.0), avertissements

    if len(datees) < len(avec_temporel) and propre is not None:
        effectives = [(r, t if t is not None else propre, res) for r, t, res in avec_temporel]
    else:
        effectives = datees

    ponderees = [(t, res.poids) for _, t, res in effectives if res and res.poids]
    if ponderees:
        total = sum(p for _, p in ponderees)
        valeur = sum(Decimal(str(t)) * p for t, p in ponderees) / total
        return float(round(valeur, 2)), avertissements

    moyenne = sum(Decimal(str(t)) for _, t, _ in effectives) / Decimal(len(effectives))
    return float(round(moyenne, 2)), avertissements


def calculer_deltas_arbre(arbre, resultats, date_reference, calendrier) -> dict:
    """F3 formule 5 pour chaque case : temporel de l'arbre - physique.

    Le temporel d'un parent vient de ses enfants (`calculer_temporels_arbre`) : le tableau de
    démarrage ne date souvent que les feuilles, et un lot sans dates propres se juge quand même.
    None pour une case sans temporel.
    """
    temporels = calculer_temporels_arbre(arbre, resultats, date_reference, calendrier)
    deltas = {}
    for pk, temporel in temporels.items():
        resultat = resultats.get(pk)
        physique = resultat.physique if resultat and resultat.physique is not None else 0.0
        deltas[pk] = None if temporel is None else float(round(temporel - physique, 2))
    return deltas


def calculer_delta_element(element, date_reference, calendrier, physique=None) -> float | None:
    """F3 formule 5 : temporel - physique, d'une case. Positif = retard ; None sans dates."""
    temp = calculer_avancement_temporel_element(element, date_reference, calendrier)
    if temp is None:
        return None
    if physique is None:
        physique = float(getattr(element, "avancement", None) or 0)
    return float(round(temp - physique, 2))


def calculer_delta_projet(
    projet,
    date_reference: date,
    calendrier: Calendrier | set[date] | frozenset[date],
) -> float:
    """F3 formule 5 du projet : temporel - physique. Positif = retard."""
    temp, _ = calculer_avancement_temporel_projet(projet, date_reference, calendrier)
    phys, _ = calculer_avancement_physique_projet(projet)
    return float(round(temp - phys, 2))


def determiner_badge_brut(score: int) -> str:
    """Détermine le badge de santé (VERT, ORANGE, ROUGE) selon les seuils existants.

    Seuils configurés :
    - score >= settings.SANTE_SEUIL_VERT (80)   -> VERT
    - score >= settings.SANTE_SEUIL_ORANGE (50) -> ORANGE
    - score < settings.SANTE_SEUIL_ORANGE (50)  -> ROUGE
    """
    seuil_vert = getattr(settings, "SANTE_SEUIL_VERT", 80)
    seuil_orange = getattr(settings, "SANTE_SEUIL_ORANGE", 50)

    if score >= seuil_vert:
        return str(BadgeSante.VERT)
    if score >= seuil_orange:
        return str(BadgeSante.ORANGE)
    return str(BadgeSante.ROUGE)


determiner_badge = determiner_badge_brut
