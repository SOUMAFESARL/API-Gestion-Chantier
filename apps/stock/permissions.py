"""Permissions granulaires RBAC et contrôle de périmètre pour le module Stock (F9 / B1)."""

from __future__ import annotations

from rest_framework import permissions

from apps.core.droits import a_permission, est_dg
from apps.core.exceptions import RequeteRefusee
from apps.core.permissions import obtenir_projets_ids_actifs_utilisateur

__all__ = [
    "PermissionStock",
    "exiger_acces_projet_stock",
    "projets_autorises_stock",
]


class PermissionStock(permissions.BasePermission):
    """Vérifie qu'un utilisateur possède au moins une des permissions `stock.*` requises."""

    codes: tuple[str, ...] = ()
    message = "Vous n'avez pas les droits nécessaires sur le stock pour cette action."

    @classmethod
    def parmi(cls, *codes: str):
        nom = "PermissionStock_" + "_".join(c.replace(".", "_") for c in codes)
        return type(nom, (cls,), {"codes": codes})

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        codes = getattr(self, "codes", ()) or ()
        if not codes:
            return True
        return any(a_permission(user, code, request=request) for code in codes)


def projets_autorises_stock(user, request=None):
    """QuerySet des projets visibles par l'utilisateur pour le module stock."""
    from apps.core.permissions import filtrer_queryset_par_affectations
    from apps.projets.models import Projet

    return filtrer_queryset_par_affectations(
        Projet.objects.all(), user, champ_projet="id", request=request
    )


def exiger_acces_projet_stock(user, projet, request=None) -> None:
    """Vérifie que l'utilisateur a accès au chantier cible (ou est DG/superuser)."""
    if not user or not getattr(user, "is_authenticated", False):
        raise RequeteRefusee("Authentification requise.")
    if user.is_superuser or est_dg(user):
        return
    ids_autorises = {
        str(pid) for pid in obtenir_projets_ids_actifs_utilisateur(user, request=request)
    }
    if str(projet.pk) not in ids_autorises:
        raise RequeteRefusee("Vous n'êtes pas affecté à ce chantier.")
