"""Référentiel des jours fériés légaux des 9 pays autorisés (zone UEMOA / CEMAC).

Pays couverts : CI, SN, CM, BF, ML, TG, BJ, GN, GA.
Table cible : `referentiels.JourFerie` (plateforme).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from apps.referentiels.models import JourFerie

__all__ = [
    "PAYS_AUTORISES",
    "calculer_date_paques",
    "calculer_jours_feries_pays",
    "obtenir_jours_feries_pays",
]

PAYS_AUTORISES: frozenset[str] = frozenset(
    {"CI", "SN", "CM", "BF", "ML", "TG", "BJ", "GN", "GA"}
)

_FIXES_PAR_PAYS: dict[str, tuple[tuple[int, int, str], ...]] = {
    "CI": (
        (1, 1, "Jour de l'An"),
        (5, 1, "Fête du Travail"),
        (8, 7, "Fête Nationale"),
        (8, 15, "Assomption"),
        (11, 1, "Toussaint"),
        (11, 15, "Journée Nationale de la Paix"),
        (12, 25, "Noël"),
    ),
    "SN": (
        (1, 1, "Jour de l'An"),
        (4, 4, "Fête de l'Indépendance"),
        (5, 1, "Fête du Travail"),
        (8, 15, "Assomption"),
        (11, 1, "Toussaint"),
        (12, 25, "Noël"),
    ),
    "CM": (
        (1, 1, "Jour de l'An"),
        (2, 11, "Fête de la Jeunesse"),
        (5, 1, "Fête du Travail"),
        (5, 20, "Fête Nationale"),
        (8, 15, "Assomption"),
        (12, 25, "Noël"),
    ),
    "BF": (
        (1, 1, "Jour de l'An"),
        (1, 3, "Soulèvement populaire"),
        (3, 8, "Journée internationale des droits des femmes"),
        (5, 1, "Fête du Travail"),
        (8, 5, "Fête de l'Indépendance"),
        (8, 15, "Assomption"),
        (10, 31, "Journée des Martyrs"),
        (11, 1, "Toussaint"),
        (12, 11, "Proclamation de la République"),
        (12, 25, "Noël"),
    ),
    "ML": (
        (1, 1, "Jour de l'An"),
        (1, 20, "Fête de l'Armée"),
        (3, 26, "Journée des Martyrs"),
        (5, 1, "Fête du Travail"),
        (5, 25, "Journée de l'Afrique"),
        (9, 22, "Fête de l'Indépendance"),
        (12, 25, "Noël"),
    ),
    "TG": (
        (1, 1, "Jour de l'An"),
        (1, 13, "Journée de la Libération"),
        (4, 27, "Fête de l'Indépendance"),
        (5, 1, "Fête du Travail"),
        (6, 21, "Journée des Martyrs"),
        (8, 15, "Assomption"),
        (11, 1, "Toussaint"),
        (12, 25, "Noël"),
    ),
    "BJ": (
        (1, 1, "Jour de l'An"),
        (1, 10, "Fête du Vodoun"),
        (5, 1, "Fête du Travail"),
        (8, 1, "Fête Nationale"),
        (8, 15, "Assomption"),
        (11, 1, "Toussaint"),
        (12, 25, "Noël"),
    ),
    "GN": (
        (1, 1, "Jour de l'An"),
        (5, 1, "Fête du Travail"),
        (5, 25, "Journée de l'Afrique"),
        (8, 15, "Assomption"),
        (10, 2, "Fête de l'Indépendance"),
        (12, 25, "Noël"),
    ),
    "GA": (
        (1, 1, "Jour de l'An"),
        (4, 17, "Journée nationale de la femme"),
        (5, 1, "Fête du Travail"),
        (8, 15, "Assomption"),
        (8, 16, "Fête Nationale (jour 1)"),
        (8, 17, "Fête de l'Indépendance"),
        (8, 30, "Journée de la Libération"),
        (11, 1, "Toussaint"),
        (12, 25, "Noël"),
    ),
}

_VENDREDI_SAINT_PAYS: frozenset[str] = frozenset({"CM"})
_PAQUES_PAYS: frozenset[str] = frozenset({"CI", "SN", "CM", "BF", "ML", "TG", "BJ", "GN", "GA"})
_ASCENSION_PAYS: frozenset[str] = frozenset({"CI", "SN", "CM", "BF", "TG", "BJ", "GA"})
_PENTECOTE_PAYS: frozenset[str] = frozenset({"CI", "SN", "TG", "BJ", "GA"})


def calculer_date_paques(annee: int) -> date:
    """Calcule la date du dimanche de Pâques grégorien (algorithme de Meeus/Jones/Butcher)."""
    a = annee % 19
    b = annee // 100
    c = annee % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    decalage = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * decalage) // 451
    mois = (h + decalage - 7 * m + 114) // 31
    jour = ((h + decalage - 7 * m + 114) % 31) + 1
    return date(annee, mois, jour)


def _charger_mobiles_json(pays: str) -> list[dict]:
    dossier = Path(__file__).resolve().parent.parent / "data"
    candidats = [
        dossier / f"jours_feries_mobiles_{pays.lower()}.json",
        dossier / "jours_feries_mobiles_ci.json",
    ]
    for fichier in candidats:
        if not fichier.exists():
            continue
        try:
            with open(fichier, encoding="utf-8") as f:
                donnees = json.load(f)
                if isinstance(donnees, list):
                    return [e for e in donnees if isinstance(e, dict)]
        except Exception:
            continue
    return []


def calculer_jours_feries_pays(pays: str, annee: int) -> list[tuple[date, str]]:
    """Retourne les jours fériés légaux connus d'un pays pour une année donnée."""
    code = (pays or "CI").strip().upper()
    if code not in _FIXES_PAR_PAYS:
        code = "CI"

    jours: dict[date, str] = {}
    for mois, jour, libelle in _FIXES_PAR_PAYS[code]:
        jours[date(annee, mois, jour)] = libelle

    if code in _PAQUES_PAYS:
        paques = calculer_date_paques(annee)
        if code in _VENDREDI_SAINT_PAYS:
            jours[paques - timedelta(days=2)] = "Vendredi saint"
        if code != "ML":
            jours[paques + timedelta(days=1)] = "Lundi de Pâques"
        if code in _ASCENSION_PAYS:
            jours[paques + timedelta(days=39)] = "Ascension"
        if code in _PENTECOTE_PAYS:
            jours[paques + timedelta(days=50)] = "Lundi de Pentecôte"

    for entree in _charger_mobiles_json(code):
        if (entree.get("pays") or "").upper() != code:
            continue
        date_str = entree.get("date")
        if not date_str:
            continue
        try:
            d = date.fromisoformat(str(date_str))
        except ValueError:
            continue
        if d.year == annee:
            jours[d] = str(entree.get("libelle") or "Fête mobile")

    return sorted(jours.items(), key=lambda x: x[0])


def obtenir_jours_feries_pays(pays: str, annee_min: int, annee_max: int) -> tuple[set[date], bool]:
    """Récupère les jours fériés du pays depuis la plateforme, avec repli légal si manquant."""
    code = (pays or "CI").strip().upper()
    if code not in PAYS_AUTORISES:
        code = "CI"
    if annee_max < annee_min:
        annee_min, annee_max = annee_max, annee_min

    annees_demandees = set(range(annee_min, annee_max + 1))
    qs = JourFerie.objects.filter(
        pays=code,
        date_ferie__year__gte=annee_min,
        date_ferie__year__lte=annee_max,
    )
    annees_presentes = set(qs.values_list("date_ferie__year", flat=True).distinct())
    feries = set(qs.values_list("date_ferie", flat=True))

    annees_manquantes = annees_demandees - annees_presentes
    for annee in annees_manquantes:
        for d_ferie, _libelle in calculer_jours_feries_pays(code, annee):
            feries.add(d_ferie)

    est_incomplet = bool(annees_manquantes)
    return feries, est_incomplet
