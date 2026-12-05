"""Permissions DRF propres au module « chantier » — rapports journaliers.

Contrôle d'accès à deux niveaux gouverné par le rôle de l'affectation sur le projet :
- Lorsqu'un projet est identifié (paramètres URL, query `?projet=`, corps `projet_id`, ou objet),
  la permission requise est vérifiée sur `affectation.role_projet` de CE projet.
- Lorsqu'aucun projet n'est ciblé dans la requête (liste globale, détail résolu ensuite par
  `has_object_permission`), l'utilisateur passe s'il détient la permission sur au moins un
  projet actif (ou sur son rôle plateforme, le contrôle par objet prenant le relais ensuite).
"""

from collections.abc import Mapping
from uuid import UUID

from rest_framework import permissions

from apps.chantier.services.fonctions import (
    permissions_chantier_sur_projet,
    permissions_par_projet_utilisateur,
    projets_ids_avec_permission_chantier,
)
from apps.core.droits import a_permission, est_dg

__all__ = [
    "PeutApprouverRapports",
    "PeutApprouverSynthese",
    "PeutConsulterRapports",
    "PeutRedigerRapports",
    "PeutRedigerSynthese",
    "PeutValiderRapports",
]


def _est_uuid_valide(valeur) -> str | None:
    if not valeur:
        return None
    try:
        return str(UUID(str(valeur)))
    except (ValueError, TypeError, AttributeError):
        return None


class _GardePermissionChantier(permissions.BasePermission):
    """Garde DRF vérifiant la permission du rôle d'affectation sur le projet."""

    code_permission: str = ""
    message = "Vous n'avez pas les droits nécessaires pour cette action."

    @staticmethod
    def _resoudre_projet_id(request, view) -> str | None:
        brut = view.kwargs.get("projet_id") or view.kwargs.get("projet_pk")
        if not brut:
            brut = request.query_params.get("projet") or request.query_params.get("projet_id")
        if not brut and request.method not in permissions.SAFE_METHODS:
            data = getattr(request, "data", None)
            if isinstance(data, Mapping):
                brut = data.get("projet_id") or data.get("projet")
        return _est_uuid_valide(brut)

    @staticmethod
    def _extraire_projet_id(obj):
        if hasattr(obj, "projet_id") and obj.projet_id:
            return obj.projet_id
        if obj.__class__.__name__ == "Projet":
            return obj.pk
        if hasattr(obj, "projet") and obj.projet:
            return obj.projet.pk
        if getattr(obj, "rapport", None) is not None and getattr(obj.rapport, "projet_id", None):
            return obj.rapport.projet_id
        if getattr(obj, "element", None) is not None:
            return obj.element.projet_id
        return None

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser or est_dg(user):
            return True

        projet_id = self._resoudre_projet_id(request, view)
        if projet_id:
            perms_par_projet = permissions_par_projet_utilisateur(user, request=request)
            if projet_id not in perms_par_projet:
                self.message = "Vous n'êtes pas affecté à ce projet."
                return False
            if self.code_permission not in perms_par_projet[projet_id]:
                self.message = "Votre rôle sur ce projet n'a pas cette permission."
                return False
            return True

        return bool(
            projets_ids_avec_permission_chantier(user, self.code_permission, request=request)
        ) or a_permission(user, self.code_permission, request=request)

    def has_object_permission(self, request, view, obj) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser or est_dg(user):
            return True

        projet_id = self._extraire_projet_id(obj)
        if projet_id is None:
            return False

        perms = permissions_chantier_sur_projet(user, projet_id, request=request)
        if not perms:
            self.message = "Vous n'êtes pas affecté à ce projet."
            return False
        if self.code_permission not in perms:
            self.message = "Votre rôle sur ce projet n'a pas cette permission."
            return False
        return True


class PeutConsulterRapports(_GardePermissionChantier):
    """Vérifie que l'utilisateur peut consulter les rapports de chantier (Règle D-08)."""

    code_permission = "chantier.lire"


class PeutRedigerRapports(_GardePermissionChantier):
    """Vérifie que l'utilisateur peut créer ou modifier un rapport journalier (Règle D-08)."""

    code_permission = "chantier.rediger"


class PeutValiderRapports(_GardePermissionChantier):
    """Vérifie que l'utilisateur a autorité pour valider ou rejeter un rapport (Règle D-08)."""

    code_permission = "chantier.valider"


class PeutApprouverRapports(_GardePermissionChantier):
    """Approuver un rapport : l'étape après la validation (30/10/2026)."""

    code_permission = "chantier.approuver"


class PeutRedigerSynthese(_GardePermissionChantier):
    """Rédiger et signer la synthèse de la semaine (30/10/2026)."""

    code_permission = "chantier.synthese_rediger"


class PeutApprouverSynthese(_GardePermissionChantier):
    """Approuver ou rejeter la synthèse de la semaine (30/10/2026)."""

    code_permission = "chantier.synthese_approuver"
