"""Selectors de calcul d'usage et de quota de stockage GED par entreprise."""

from __future__ import annotations

from typing import Any

from django.db.models import Sum

from apps.ged.models import VersionDocument
from apps.ged.models.exceptions import QuotaStockageDepasse

__all__ = [
    "calculer_usage_stockage_entreprise",
    "verifier_quota_stockage_avant_depot",
]

OCTETS_PAR_MO: int = 1024 * 1024


def _formater_taille_mo(octets: int) -> str:
    mo = octets / OCTETS_PAR_MO
    if mo >= 100:
        return f"{mo:.0f} Mo"
    return f"{mo:.1f} Mo"


def calculer_usage_stockage_entreprise(entreprise_ou_id: Any) -> dict[str, Any]:
    """Calcule l'espace total occupé par les versions actives de documents non supprimés."""
    from apps.billing.models import Abonnement

    entreprise_id = getattr(entreprise_ou_id, "pk", entreprise_ou_id)
    if not entreprise_id:
        return {
            "stockage_utilise_octets": 0,
            "stockage_utilise_mo": 0.0,
            "limite_stockage_mo": None,
            "limite_stockage_octets": None,
            "pourcentage_stockage": None,
            "est_illimite": True,
            "niveau_alerte_stockage": "OK",
        }

    utilise_octets = int(
        VersionDocument.tous_objets.filter(
            entreprise_id=entreprise_id,
            supprime_le__isnull=True,
            document__supprime_le__isnull=True,
        ).aggregate(total=Sum("taille"))["total"]
        or 0
    )

    abonnement = (
        Abonnement.objects.select_related("plan")
        .filter(entreprise_id=entreprise_id)
        .first()
    )
    limite_mo: int | None = None
    if abonnement is not None and abonnement.plan is not None:
        limite_mo = abonnement.plan.limite_stockage_mo

    limite_octets: int | None = (
        int(limite_mo) * OCTETS_PAR_MO if limite_mo is not None else None
    )
    est_illimite = limite_octets is None

    if limite_octets is None or limite_octets <= 0:
        pourcentage: float | None = None if est_illimite else 100.0
        niveau = "OK" if est_illimite else "CRITIQUE"
    else:
        pourcentage = round((utilise_octets / limite_octets) * 100, 2)
        if pourcentage >= 100:
            niveau = "CRITIQUE"
        elif pourcentage >= 95:
            niveau = "DANGER"
        elif pourcentage >= 80:
            niveau = "AVERTISSEMENT"
        else:
            niveau = "OK"

    return {
        "stockage_utilise_octets": utilise_octets,
        "stockage_utilise_mo": round(utilise_octets / OCTETS_PAR_MO, 2),
        "limite_stockage_mo": limite_mo,
        "limite_stockage_octets": limite_octets,
        "pourcentage_stockage": pourcentage,
        "est_illimite": est_illimite,
        "niveau_alerte_stockage": niveau,
    }


def verifier_quota_stockage_avant_depot(
    entreprise_ou_id: Any, taille_ajout_octets: int
) -> dict[str, Any]:
    """Refuse tout nouveau dépôt ou révision dès que le quota est atteint ou dépassé."""
    etat = calculer_usage_stockage_entreprise(entreprise_ou_id)
    limite_octets = etat["limite_stockage_octets"]
    if limite_octets is None:
        return etat

    utilise = etat["stockage_utilise_octets"]
    if utilise >= limite_octets or (utilise + max(0, int(taille_ajout_octets))) > limite_octets:
        restant = max(0, limite_octets - utilise)
        raise QuotaStockageDepasse(
            detail=(
                f"Espace de stockage saturé ({_formater_taille_mo(utilise)} utilisés sur "
                f"{_formater_taille_mo(limite_octets)}, restant : {_formater_taille_mo(restant)}). "
                "Passez à une offre supérieure pour ajouter de nouveaux documents."
            ),
            details={
                "stockage_utilise_octets": utilise,
                "limite_stockage_octets": limite_octets,
                "limite_stockage_mo": etat["limite_stockage_mo"],
                "espace_restant_octets": restant,
                "taille_fichier_octets": int(taille_ajout_octets),
            },
        )
    return etat
