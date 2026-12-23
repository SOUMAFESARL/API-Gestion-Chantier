"""Service des calendriers (entreprise, projet, équipe) pour les jours ouvrés.

Hiérarchie (de la plus forte à la plus faible) :
1. Rotation ON/OFF de l'équipe (CycleRotationEquipe, si active).
2. Exceptions locales du projet (CalendrierProjet.exceptions_locales).
3. Exceptions de l'entreprise (ExceptionCalendrier).
4. Jours fériés nationaux du pays réel de l'entreprise (referentiels.JourFerie).
5. Semaine type du projet (si override) ou de l'entreprise (SemaineType).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from apps.projets.models.calendrier import (
    CalendrierProjet,
    CycleRotationEquipe,
    ExceptionCalendrier,
    SemaineType,
)

__all__ = [
    "CALENDRIER_PAR_DEFAUT_SEMAINE",
    "Calendrier",
    "calendrier_entreprise",
    "calendrier_equipe",
    "calendrier_national_est_incomplet",
    "calendrier_projet",
]

CALENDRIER_PAR_DEFAUT_SEMAINE: frozenset[int] = frozenset({0, 1, 2, 3, 4})


@dataclass(frozen=True)
class Calendrier:
    """Calendrier pur et figé pour une période donnée."""

    jours_semaine: frozenset[int]
    feries: frozenset[date]
    exceptions: dict[date, bool]
    est_incomplet: bool = False
    jours_off_rotation: frozenset[date] = frozenset()

    def est_ouvre(self, d: date) -> bool:
        """Détermine si la date d est ouvrée selon la hiérarchie complète."""
        if d in self.jours_off_rotation:
            return False
        if d in self.exceptions:
            return self.exceptions[d]
        if d in self.feries:
            return False
        return d.weekday() in self.jours_semaine


def calendrier_national_est_incomplet(calendrier: Calendrier) -> bool:
    """Indique si le calendrier national est incomplet pour la période considérée."""
    return getattr(calendrier, "est_incomplet", False)


def _pays_entreprise_courante() -> str:
    from apps.entreprises.selectors import entreprise_courante

    try:
        entreprise = entreprise_courante()
    except Exception:
        return "CI"
    pays = (getattr(entreprise, "pays", None) or "CI").strip().upper()
    return pays or "CI"


def calendrier_entreprise(debut: date, fin: date) -> Calendrier:
    """Construit le calendrier de l'entreprise courante selon son vrai pays."""
    from apps.projets.services.sante_calculs import obtenir_jours_feries_pays

    d_min, d_max = (debut, fin) if debut <= fin else (fin, debut)
    pays = _pays_entreprise_courante()
    feries_set, est_incomplet = obtenir_jours_feries_pays(pays, d_min.year, d_max.year)

    semaine = SemaineType.courante().jours_travailles()

    exceptions_qs = ExceptionCalendrier.objects.filter(
        supprime_le__isnull=True,
        date__gte=d_min,
        date__lte=d_max,
    )
    exceptions = {e.date: e.ouvre for e in exceptions_qs}

    return Calendrier(
        jours_semaine=semaine,
        feries=frozenset(feries_set),
        exceptions=exceptions,
        est_incomplet=est_incomplet,
    )


def calendrier_projet(projet, debut: date, fin: date) -> Calendrier:
    """Construit le calendrier d'un projet (hérite de l'entreprise ou surcharge locale)."""
    base = calendrier_entreprise(debut, fin)
    cal_proj = CalendrierProjet.objects.filter(projet=projet, supprime_le__isnull=True).first()
    if cal_proj is None:
        return base

    d_min, d_max = (debut, fin) if debut <= fin else (fin, debut)
    exceptions = dict(base.exceptions)
    for d, ouvre in cal_proj.exceptions_dict().items():
        if d_min <= d <= d_max:
            exceptions[d] = ouvre

    jours_semaine = (
        base.jours_semaine if cal_proj.herite_entreprise else cal_proj.jours_travailles()
    )
    return Calendrier(
        jours_semaine=jours_semaine,
        feries=base.feries,
        exceptions=exceptions,
        est_incomplet=base.est_incomplet,
    )


def calendrier_equipe(equipe, debut: date, fin: date) -> Calendrier:
    """Construit le calendrier d'une équipe en tenant compte de son cycle ON/OFF."""
    base = calendrier_projet(equipe.projet, debut, fin)
    rotation = CycleRotationEquipe.objects.filter(equipe=equipe, supprime_le__isnull=True).first()
    if rotation is None or not rotation.actif or rotation.date_reference is None:
        return base

    d_min, d_max = (debut, fin) if debut <= fin else (fin, debut)
    jours_off: set[date] = set()
    courant = d_min
    un_jour = timedelta(days=1)
    while courant <= d_max:
        if not rotation.est_en_poste(courant):
            jours_off.add(courant)
        courant += un_jour

    return Calendrier(
        jours_semaine=base.jours_semaine,
        feries=base.feries,
        exceptions=base.exceptions,
        est_incomplet=base.est_incomplet,
        jours_off_rotation=frozenset(jours_off),
    )
