"""Calcul et suivi des délais cibles d'instruction des dossiers d'études (jours ouvrés)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from apps.core.enums import StatutDossierEtude
from apps.etudes.models import DossierEtude
from apps.etudes.services.notifications import notifier_delai_instruction_depasse
from apps.projets.services.sante_calculs import calendrier_entreprise, est_jour_ouvre

__all__ = [
    "DELAI_INSTRUCTION_DEFAUT_JOURS",
    "STATUTS_EN_INSTRUCTION",
    "ajouter_jours_ouvres",
    "calculer_suivi_delai_dossier",
    "calendrier_instruction_entreprise",
    "compter_jours_ouvres_ecoules",
    "detecter_et_notifier_retards_instruction",
]

DELAI_INSTRUCTION_DEFAUT_JOURS = 10
INTERVALLE_RELANCE_ALERTE_JOURS = 3

STATUTS_EN_INSTRUCTION: frozenset[str] = frozenset(
    {
        StatutDossierEtude.EN_COURS_VISAS,
        StatutDossierEtude.RESERVES_A_LEVER,
    }
)


def calendrier_instruction_entreprise(aujourd_hui: date | None = None):
    """Construit le calendrier ouvré d'entreprise couvrant la fenêtre d'instruction (±1 an)."""
    ref = aujourd_hui or timezone.localdate()
    return calendrier_entreprise(ref - timedelta(days=365), ref + timedelta(days=365))


def ajouter_jours_ouvres(debut: date, nb_jours: int, calendrier=None) -> date:
    """Ajoute `nb_jours` jours ouvrés à partir de `debut`."""
    cible = max(0, int(nb_jours or 0))
    if cible == 0:
        return debut
    cal = calendrier if calendrier is not None else calendrier_instruction_entreprise(debut)
    courant = debut
    restant = cible
    garde = 0
    while restant > 0 and garde < 3650:
        courant += timedelta(days=1)
        garde += 1
        if est_jour_ouvre(courant, cal):
            restant -= 1
    return courant


def compter_jours_ouvres_ecoules(debut: date, fin: date, calendrier=None) -> int:
    """Compte les jours ouvrés écoulés strictement après `debut` jusqu'à `fin` inclus."""
    if fin <= debut:
        return 0
    cal = calendrier if calendrier is not None else calendrier_entreprise(debut, fin)
    courant = debut + timedelta(days=1)
    total = 0
    while courant <= fin:
        if est_jour_ouvre(courant, cal):
            total += 1
        courant += timedelta(days=1)
    return total


def calculer_suivi_delai_dossier(
    dossier: DossierEtude,
    *,
    calendrier=None,
    aujourd_hui: date | None = None,
) -> dict[str, Any]:
    """Calcule les indicateurs de délai d'instruction en jours ouvrés pour un dossier."""
    delai_cible = max(1, int(dossier.delai_instruction_jours or DELAI_INSTRUCTION_DEFAUT_JOURS))
    if dossier.statut not in STATUTS_EN_INSTRUCTION:
        return {
            "delai_instruction_jours": delai_cible,
            "etape_entree_le": (
                dossier.etape_entree_le.isoformat() if dossier.etape_entree_le else None
            ),
            "date_echeance_instruction": None,
            "jours_ecoules_instruction": None,
            "jours_retard_instruction": 0,
            "est_en_retard_instruction": False,
        }

    ref_dt = dossier.etape_entree_le or dossier.depose_le or dossier.cree_le
    if ref_dt is None:
        return {
            "delai_instruction_jours": delai_cible,
            "etape_entree_le": None,
            "date_echeance_instruction": None,
            "jours_ecoules_instruction": 0,
            "jours_retard_instruction": 0,
            "est_en_retard_instruction": False,
        }

    jour_debut = timezone.localdate(ref_dt)
    jour_ref = aujourd_hui or timezone.localdate()
    cal = calendrier if calendrier is not None else calendrier_instruction_entreprise(jour_ref)
    jours_ecoules = compter_jours_ouvres_ecoules(jour_debut, jour_ref, cal)
    date_echeance = ajouter_jours_ouvres(jour_debut, delai_cible, cal)
    jours_retard = max(0, jours_ecoules - delai_cible)

    return {
        "delai_instruction_jours": delai_cible,
        "etape_entree_le": ref_dt.isoformat(),
        "date_echeance_instruction": date_echeance.isoformat(),
        "jours_ecoules_instruction": jours_ecoules,
        "jours_retard_instruction": jours_retard,
        "est_en_retard_instruction": jours_retard > 0,
    }


def detecter_et_notifier_retards_instruction(
    projet=None,
    *,
    aujourd_hui: date | None = None,
) -> int:
    """Détecte les dossiers d'étude dépassant leur délai cible d'instruction et notifie."""
    qs = DossierEtude.objects.filter(
        statut__in=STATUTS_EN_INSTRUCTION,
        supprime_le__isnull=True,
    ).select_related("projet", "projet__entreprise")
    if projet is not None:
        qs = qs.filter(projet=projet)

    maintenant = timezone.now()
    jour_ref = aujourd_hui or timezone.localdate()
    cal = calendrier_instruction_entreprise(jour_ref)
    notifies = 0

    for dossier in qs:
        suivi = calculer_suivi_delai_dossier(dossier, calendrier=cal, aujourd_hui=jour_ref)
        if not suivi["est_en_retard_instruction"]:
            continue
        if (
            dossier.alerte_delai_envoyee_le is not None
            and (jour_ref - timezone.localdate(dossier.alerte_delai_envoyee_le)).days
            < INTERVALLE_RELANCE_ALERTE_JOURS
        ):
            continue
        envoyees = notifier_delai_instruction_depasse(
            dossier,
            jours_ecoules=suivi["jours_ecoules_instruction"],
            jours_retard=suivi["jours_retard_instruction"],
            jour_ref=jour_ref,
        )
        if envoyees > 0:
            DossierEtude.objects.filter(pk=dossier.pk).update(alerte_delai_envoyee_le=maintenant)
            notifies += 1

    return notifies
