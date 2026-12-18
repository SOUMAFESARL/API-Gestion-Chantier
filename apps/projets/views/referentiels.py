"""`/api/v1/referentiels/{categorie}/` — listes dynamiques.

Les noms de lot ne passent plus par ici : ce sont les valeurs de la liste « Lots » du découpage
(`/api/v1/decoupage/listes/`).
"""

from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalogue.models.referentiel import CategorieReferentiel
from apps.core.droits import a_permission, est_administrateur, est_dg
from apps.projets.services.referentiels import (
    CATEGORIES_URL,
    ajouter_entree,
    lister_referentiel,
    retirer_entree,
)

__all__ = ["ReferentielDroitsView", "ReferentielEntreeView", "ReferentielListeView"]

ENTREE = inline_serializer(
    "EntreeReferentiel",
    fields={
        "code": serializers.CharField(),
        "libelle": serializers.CharField(),
        "groupe": serializers.CharField(),
        "origine": serializers.ChoiceField(choices=["PLATEFORME", "ENTREPRISE"]),
    },
)


PERMISSIONS_LECTURE_PAR_CATEGORIE: dict[str, tuple[str, ...]] = {
    CategorieReferentiel.CATEGORIE_ENGIN: ("stock.lire", "stock.da_lire", "stock.bc_lire"),
    CategorieReferentiel.FAMILLE_ARTICLE: ("stock.lire", "stock.da_lire", "stock.bc_lire"),
    CategorieReferentiel.CATEGORIE_PHOTO: ("ged.lire", "chantier.lire"),
    CategorieReferentiel.CORPS_ETAT: ("chantier.lire", "projets.gerer_equipes"),
    CategorieReferentiel.FONCTION_EQUIPE: ("chantier.lire",),
}

PERMISSIONS_AJOUT_PAR_CATEGORIE: dict[str, tuple[str, ...]] = {
    CategorieReferentiel.CATEGORIE_ENGIN: (
        "stock.bc_emettre",
        "stock.inventaire_valider",
        "stock.reception_saisir",
    ),
    CategorieReferentiel.FAMILLE_ARTICLE: (
        "stock.bc_emettre",
        "stock.inventaire_valider",
        "stock.reception_saisir",
    ),
    CategorieReferentiel.CATEGORIE_PHOTO: ("ged.deposer_photos", "chantier.rediger"),
    CategorieReferentiel.CORPS_ETAT: ("projets.gerer_equipes", "chantier.rediger"),
    CategorieReferentiel.FONCTION_EQUIPE: ("projets.main_oeuvre_gerer",),
}


def _categorie(segment: str) -> str:
    try:
        return CATEGORIES_URL[segment]
    except KeyError:
        raise Http404 from None


def _peut_lire(request, categorie: str | None = None) -> bool:
    if est_dg(request.user) or est_administrateur(request.user):
        return True
    if a_permission(request.user, "projets.lire", request=request):
        return True
    if a_permission(request.user, "projets.modeles_gerer", request=request):
        return True
    codes = PERMISSIONS_LECTURE_PAR_CATEGORIE.get(categorie or "", ())
    return any(a_permission(request.user, code, request=request) for code in codes)


def _peut_ajouter(request, categorie: str | None = None) -> bool:
    """Ajouter : `projets.referentiels_ajouter` ou droit d'écriture du module cible."""
    if a_permission(request.user, "projets.referentiels_ajouter", request=request):
        return True
    codes = PERMISSIONS_AJOUT_PAR_CATEGORIE.get(categorie or "", ())
    return any(a_permission(request.user, code, request=request) for code in codes)


def _peut_retirer(request) -> bool:
    """Retirer : réservé au DG et à l'administrateur, aucune permission ne l'ouvre."""
    return est_dg(request.user) or est_administrateur(request.user)


def _exiger_lecture(request, categorie: str | None = None) -> None:
    if not _peut_lire(request, categorie):
        raise PermissionDenied("Vos habilitations ne vous permettent pas de consulter cette liste.")


def _exiger_ajout(request, categorie: str | None = None) -> None:
    if not _peut_ajouter(request, categorie):
        raise PermissionDenied("Vous n'avez pas le droit d'ajouter à cette liste.")


def _exiger_retrait(request) -> None:
    if not _peut_retirer(request):
        raise PermissionDenied(
            "Seuls le Directeur Général et l'administrateur peuvent retirer une entrée de la liste."
        )


class ReferentielListeView(APIView):
    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Liste d'un référentiel (plateforme + entreprise)", responses=ENTREE)
    def get(self, request, categorie):
        cat = _categorie(categorie)
        _exiger_lecture(request, cat)
        return Response(lister_referentiel(cat))

    @extend_schema(
        summary="Ajouter une entrée de l'entreprise au référentiel",
        request=inline_serializer(
            "AjoutReferentiel",
            fields={
                "libelle": serializers.CharField(),
                "groupe": serializers.CharField(required=False, max_length=100),
            },
        ),
        responses={201: ENTREE},
    )
    def post(self, request, categorie):
        cat = _categorie(categorie)
        _exiger_lecture(request, cat)
        _exiger_ajout(request, cat)
        entree = ajouter_entree(
            cat,
            request.data.get("libelle", ""),
            groupe=request.data.get("groupe") or "",
            auteur=request.user,
        )
        return Response(entree, status=status.HTTP_201_CREATED)


class ReferentielEntreeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Retirer une entrée de l'entreprise (jamais une de la plateforme)")
    def delete(self, request, categorie, code):
        cat = _categorie(categorie)
        _exiger_lecture(request, cat)
        _exiger_retrait(request)
        retirer_entree(cat, code, auteur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReferentielDroitsView(APIView):
    """Ce que l'utilisateur courant peut faire sur les listes (boutons à afficher côté client)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Droits de l'utilisateur courant sur les référentiels",
        parameters=[
            OpenApiParameter(
                name="categorie",
                required=False,
                type=str,
                description="Segment d'URL de la liste ciblée (ex. familles-articles).",
            )
        ],
        responses=inline_serializer(
            "DroitsReferentiels",
            fields={
                "peut_ajouter": serializers.BooleanField(),
                "peut_retirer": serializers.BooleanField(),
            },
        ),
    )
    def get(self, request):
        segment = (request.query_params.get("categorie") or "").strip()
        cat = _categorie(segment) if segment else None
        if not _peut_lire(request, cat) and not _peut_ajouter(request, cat):
            raise PermissionDenied(
                "Vos habilitations ne vous permettent pas de consulter ces droits."
            )
        return Response(
            {"peut_ajouter": _peut_ajouter(request, cat), "peut_retirer": _peut_retirer(request)}
        )
