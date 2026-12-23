"""Vues REST du circuit d'études techniques en 3 étapes (A2)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.droits import a_permission, est_dg, peut_voir_montants
from apps.core.enums import EtapeEtude
from apps.core.permissions import obtenir_portee_role, obtenir_projets_ids_actifs_utilisateur
from apps.etudes.selectors import (
    documents_bpe_par_dossier,
    lister_dossiers_etudes,
    obtenir_dossier_etude,
)
from apps.etudes.serializers import (
    DepotVersionEtudeSerializer,
    DerogationEtudeCreationSerializer,
    DerogationEtudeSerializer,
    DossierEtudeCreationSerializer,
    DossierEtudeModificationSerializer,
    DossierEtudeSerializer,
    VisaEtudeCreationSerializer,
    VisaEtudeSerializer,
)
from apps.etudes.services import (
    accorder_derogation_etude,
    creer_dossier_etude,
    deposer_version_etude,
    evaluer_verrou_etudes_projet,
    modifier_dossier_etude,
    supprimer_dossier_etude,
)
from apps.etudes.services.visas import enregistrer_visa_etude
from apps.projets.models import Projet

__all__ = [
    "DossierEtudeDerogationView",
    "DossierEtudeDetailView",
    "DossierEtudeVersionView",
    "DossierEtudeVisaView",
    "ProjetDossiersEtudesView",
    "ProjetVerrouEtudesView",
]

TAGS = ["etudes"]


def verifier_acces_projet(user, projet: Projet, request=None) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or est_dg(user):
        return True
    if obtenir_portee_role(user) == "ENTREPRISE":
        return True
    ids = obtenir_projets_ids_actifs_utilisateur(user, request=request)
    cible = str(projet.pk)
    return any(str(pid) == cible for pid in ids)


def _verifier_permission_projet(request, projet: Projet, codes_perm: tuple[str, ...]) -> None:
    user = request.user
    if not verifier_acces_projet(user, projet, request=request):
        raise PermissionDenied(_("Vous n'êtes pas affecté à ce projet."))
    if getattr(user, "is_superuser", False) or est_dg(user):
        return
    if not any(a_permission(user, code, request=request) for code in codes_perm):
        raise PermissionDenied(
            _("Vos habilitations ne permettent pas cette action sur les études.")
        )


def _extraire_donnees_multipart(request) -> dict:
    donnees = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
    if hasattr(request.data, "getlist") and "elements_ids" in request.data:
        valeurs = [v for v in request.data.getlist("elements_ids") if str(v).strip()]
        if len(valeurs) == 1 and "," in str(valeurs[0]):
            valeurs = [x.strip() for x in str(valeurs[0]).split(",") if x.strip()]
        donnees.setlist("elements_ids", valeurs)
    return donnees


def _serialiser_dossier(dossier, request) -> dict:
    bpe_map = documents_bpe_par_dossier([dossier.pk])
    return DossierEtudeSerializer(
        dossier, context={"request": request, "bpe_map": bpe_map}
    ).data


class ProjetDossiersEtudesView(APIView):
    """`GET`/`POST /api/v1/projets/{projet_id}/etudes/` — liste et création de dossiers d'études."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Lister les dossiers d'études techniques d'un projet",
        parameters=[
            OpenApiParameter("statut", OpenApiTypes.STR),
            OpenApiParameter("etape", OpenApiTypes.STR),
        ],
        responses={200: DossierEtudeSerializer(many=True)},
    )
    def get(self, request, projet_id):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, ("etudes.lire", "projets.lire"))
        dossiers = lister_dossiers_etudes(
            projet,
            statut=request.query_params.get("statut"),
            etape=request.query_params.get("etape"),
        )
        bpe_map = documents_bpe_par_dossier([d.pk for d in dossiers])
        return Response(
            DossierEtudeSerializer(
                dossiers,
                many=True,
                context={"request": request, "bpe_map": bpe_map},
            ).data
        )

    @extend_schema(
        tags=TAGS,
        summary="Créer un dossier d'étude technique",
        request={"multipart/form-data": DossierEtudeCreationSerializer},
        responses={201: DossierEtudeSerializer},
    )
    def post(self, request, projet_id):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, ("etudes.gerer", "etudes.deposer"))
        entree = DossierEtudeCreationSerializer(
            data=_extraire_donnees_multipart(request),
            context={"request": request},
        )
        entree.is_valid(raise_exception=True)
        dossier = creer_dossier_etude(
            projet,
            **entree.validated_data,
            auteur=request.user,
            request=request,
        )
        dossier = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(_serialiser_dossier(dossier, request), status=status.HTTP_201_CREATED)


class DossierEtudeDetailView(APIView):
    """`GET`/`PATCH`/`DELETE /api/v1/projets/{projet_id}/etudes/{pk}/`."""

    permission_classes = [IsAuthenticated]

    def _charger(self, request, projet_id, pk, perms: tuple[str, ...]):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, perms)
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))
        return projet, dossier

    @extend_schema(
        tags=TAGS,
        summary="Détail d'un dossier d'étude",
        responses={200: DossierEtudeSerializer},
    )
    def get(self, request, projet_id, pk):
        _projet, dossier = self._charger(request, projet_id, pk, ("etudes.lire", "projets.lire"))
        return Response(_serialiser_dossier(dossier, request))

    @extend_schema(
        tags=TAGS,
        summary="Modifier les métadonnées d'un dossier d'étude",
        request=DossierEtudeModificationSerializer,
        responses={200: DossierEtudeSerializer},
    )
    def patch(self, request, projet_id, pk):
        projet, dossier = self._charger(request, projet_id, pk, ("etudes.gerer",))
        entree = DossierEtudeModificationSerializer(
            data=request.data, context={"request": request}
        )
        entree.is_valid(raise_exception=True)
        modifier_dossier_etude(
            dossier,
            donnees=entree.validated_data,
            montants_visibles=peut_voir_montants(request.user, request),
            auteur=request.user,
        )
        dossier = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(_serialiser_dossier(dossier, request))

    @extend_schema(tags=TAGS, summary="Supprimer un dossier d'étude", responses={204: None})
    def delete(self, request, projet_id, pk):
        _projet, dossier = self._charger(request, projet_id, pk, ("etudes.gerer",))
        supprimer_dossier_etude(dossier, auteur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DossierEtudeVersionView(APIView):
    """`POST /api/v1/projets/{projet_id}/etudes/{pk}/versions/` — révision `.pdf`/`.dwg`."""

    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Déposer une nouvelle version d'un dossier d'étude (remet les visas à zéro)",
        request={"multipart/form-data": DepotVersionEtudeSerializer},
        responses={200: DossierEtudeSerializer},
    )
    def post(self, request, projet_id, pk):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, ("etudes.deposer", "etudes.gerer"))
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))
        entree = DepotVersionEtudeSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        deposer_version_etude(
            dossier,
            fichier=entree.validated_data["fichier"],
            commentaire=entree.validated_data["commentaire"],
            auteur=request.user,
            request=request,
        )
        dossier = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(_serialiser_dossier(dossier, request))


class DossierEtudeVisaView(APIView):
    """`POST /api/v1/projets/{projet_id}/etudes/{pk}/visas/` — visa Normalisation ou MOE."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Enregistrer un visa (VSO, VAO ou REFUSE) sur l'étape active",
        request={"multipart/form-data": VisaEtudeCreationSerializer},
        responses={201: VisaEtudeSerializer},
    )
    def post(self, request, projet_id, pk):
        projet = get_object_or_404(Projet, pk=projet_id)
        if not verifier_acces_projet(request.user, projet, request=request):
            raise PermissionDenied(_("Vous n'êtes pas affecté à ce projet."))
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))

        entree = VisaEtudeCreationSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data
        etape = donnees["etape"]
        if etape == EtapeEtude.NORMALISATION:
            perms_requises = ("etudes.viser_normalisation", "etudes.enregistrer_visa_tiers")
        else:
            perms_requises = ("etudes.viser_moe", "etudes.enregistrer_visa_tiers")
        _verifier_permission_projet(request, projet, perms_requises)

        visa = enregistrer_visa_etude(
            dossier,
            etape=etape,
            avis=donnees["avis"],
            date_decision=donnees["date_decision"],
            commentaire=donnees["commentaire"],
            justificatif_fichier=donnees["justificatif_fichier"],
            justificatif_document_id=donnees["justificatif_document_id"],
            auteur_nom=donnees["auteur_nom"],
            est_visa_tiers=donnees["est_visa_tiers"],
            auteur_utilisateur=request.user,
            enregistre_par=request.user,
            request=request,
        )
        dossier_maj = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(
            {
                "visa": VisaEtudeSerializer(visa).data,
                "dossier": _serialiser_dossier(dossier_maj, request),
            },
            status=status.HTTP_201_CREATED,
        )


class DossierEtudeDerogationView(APIView):
    """`POST /api/v1/projets/{projet_id}/etudes/{pk}/deroger/` — dérogation tracée Direction."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Accorder une dérogation Direction au verrou travaux (marché public)",
        request={"multipart/form-data": DerogationEtudeCreationSerializer},
        responses={201: DerogationEtudeSerializer},
    )
    def post(self, request, projet_id, pk):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, ("etudes.deroger_verrou_travaux",))
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))
        entree = DerogationEtudeCreationSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        derogation = accorder_derogation_etude(
            dossier,
            motif=entree.validated_data["motif"],
            accord_moa_fichier=entree.validated_data["accord_moa_fichier"],
            accord_moa_document_id=entree.validated_data["accord_moa_document_id"],
            accorde_par=request.user,
            request=request,
        )
        dossier_maj = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(
            {
                "derogation": DerogationEtudeSerializer(derogation).data,
                "dossier": _serialiser_dossier(dossier_maj, request),
            },
            status=status.HTTP_201_CREATED,
        )


class ProjetVerrouEtudesView(APIView):
    """`GET /api/v1/projets/{projet_id}/etudes/verrou/` — état du verrou travaux marché public."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="État du verrou d'études et des dérogations actives pour le projet",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, projet_id):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(
            request, projet, ("etudes.lire", "projets.lire", "chantier.lire")
        )
        return Response(evaluer_verrou_etudes_projet(projet))
