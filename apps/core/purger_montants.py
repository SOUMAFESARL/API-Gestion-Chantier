"""Purge récursive des clés de montants financiers (Règle E-11, filet générique P-5)."""

import re

from rest_framework import serializers

__all__ = [
    "MOTIF_MONTANT",
    "MOTIF_MONTANT_STOCK",
    "purger_montants_recursif",
    "purger_montants_stock",
    "valider_ecriture_montant",
]

MOTIF_MONTANT = re.compile(
    r"(montant|budget|cout|prix|honoraires|poids|enveloppe|somme_enfants|"
    r"taches_chiffrees|bailleurs|purge_|decaissement|imputation|etat_effectif)",
    re.IGNORECASE,
)
MOTIF_MONTANT_STOCK = re.compile(
    r"(montant|budget|cout|prix|honoraires|poids|enveloppe|somme_enfants|"
    r"taches_chiffrees|bailleurs|purge_|decaissement|imputation|etat_effectif|"
    r"tarif|valeur|valorisation)",
    re.IGNORECASE,
)


CLES_EXEMPTEES_PURGE = frozenset({"peut_voir_montants"})


def _est_cle_conservee(cle: str, cle_parent: str | None) -> bool:
    if cle in CLES_EXEMPTEES_PURGE:
        return True
    # `sante_details.budget` est un score de santé sur 100, jamais un montant FCFA.
    return cle_parent == "sante_details" and cle == "budget"


def purger_montants_recursif(obj, *, _cle_parent: str | None = None):
    """Retire récursivement toute clé évoquant une valeur financière ou budgétaire."""
    if isinstance(obj, dict):
        return {
            k: purger_montants_recursif(v, _cle_parent=k)
            for k, v in obj.items()
            if _est_cle_conservee(k, _cle_parent) or not MOTIF_MONTANT.search(k)
        }
    elif isinstance(obj, list):
        return [purger_montants_recursif(x, _cle_parent=_cle_parent) for x in obj]
    return obj


def purger_montants_stock(obj, *, _cle_parent: str | None = None):
    """Retire récursivement toute clé financière des charges stock/parc/tiers."""
    if isinstance(obj, dict):
        return {
            k: purger_montants_stock(v, _cle_parent=k)
            for k, v in obj.items()
            if _est_cle_conservee(k, _cle_parent) or not MOTIF_MONTANT_STOCK.search(k)
        }
    if isinstance(obj, list):
        return [purger_montants_stock(x, _cle_parent=_cle_parent) for x in obj]
    return obj


def valider_ecriture_montant(valeur, request=None, champ="budget_initial_montant"):
    """Règle E-11 : vérifie que l'utilisateur a le droit d'écrire un montant non-nul."""
    if valeur is not None:
        user = getattr(request, "user", None) if request else None
        from apps.core.droits import peut_voir_montants

        if not peut_voir_montants(user, request):
            raise serializers.ValidationError(
                "Champ non accepté sans la permission projets.voir_montants."
            )
    return valeur

