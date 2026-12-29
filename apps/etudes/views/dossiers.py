"""Vues REST du circuit d'études techniques en 3 étapes (A2)."""

from __future__ import annotations

from uuid import UUID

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
from apps.core.enums import EtapeEtude, TypeSourceLiaison
from apps.core.permissions import obtenir_portee_role, obtenir_projets_ids_actifs_utilisateur
from apps.etudes.models import DerogationEtude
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
    LeveeReservesEtudeSerializer,
    RevocationDerogationEtudeSerializer,
    VisaEtudeCreationSerializer,
    VisaEtudeSerializer,
)
from apps.etudes.services import (
    accorder_derogation_etude,
    creer_dossier_etude,
    deposer_version_etude,
    evaluer_verrou_etudes_projet,
    lever_reserves_etude,
    modifier_dossier_etude,
    revoquer_derogation_etude,
    supprimer_dossier_etude,
)
from apps.etudes.services.delais import calendrier_instruction_entreprise
from apps.etudes.services.visas import enregistrer_visa_etude
from apps.ged.models import Document, LiaisonDocument, VersionDocument
from apps.ged.selectors.documents import extraire_version_active
from apps.ged.views.documents import _servir_fichier_version
from apps.projets.models import Dependance, Projet
from apps.projets.selectors.arbre import charger_arbre

__all__ = [
    "DossierEtudeDerogationRevoquerView",
    "DossierEtudeDerogationView",
    "DossierEtudeDetailView",
    "DossierEtudeFichierView",
    "DossierEtudeLeverReservesView",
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
    if hasattr(request.data, "getlist"):
        for cle in ("elements_ids", "elements_travaux_verrouilles_ids"):
            if cle in request.data:
                valeurs = [v for v in request.data.getlist(cle) if str(v).strip()]
                if len(valeurs) == 1 and "," in str(valeurs[0]):
                    valeurs = [x.strip() for x in str(valeurs[0]).split(",") if x.strip()]
                donnees.setlist(cle, valeurs)
    if (
        hasattr(request, "FILES")
        and hasattr(request.FILES, "getlist")
        and hasattr(donnees, "setlist")
    ):
        for cle_fichiers in (
            "fichiers",
            "justificatifs_moa_fichiers",
            "justificatifs_fichiers",
            "accords_moa_fichiers",
        ):
            if cle_fichiers in request.FILES:
                donnees.setlist(cle_fichiers, request.FILES.getlist(cle_fichiers))
    return donnees


def _contexte_serialisation(projet: Projet, dossiers: list, request) -> dict:
    arbre = charger_arbre(projet, actifs_seulement=True)
    tous_etudes_ids = {
        e.pk
        for d in dossiers
        for e in d.elements.all()
        if e.supprime_le is None and e.est_actif
    }
    dependances_par_pred: dict[UUID, list[UUID]] = {}
    if tous_etudes_ids:
        deps = Dependance.objects.filter(
            projet=projet,
            predecesseur_id__in=tous_etudes_ids,
        ).values_list("predecesseur_id", "successeur_id")
        for pred_id, succ_id in deps:
            dependances_par_pred.setdefault(pred_id, []).append(succ_id)

    bpe_map = documents_bpe_par_dossier([d.pk for d in dossiers])
    return {
        "request": request,
        "bpe_map": bpe_map,
        "arbre": arbre,
        "dependances_par_pred": dependances_par_pred,
        "calendrier": calendrier_instruction_entreprise(),
    }


def _serialiser_dossier(dossier, request) -> dict:
    ctx = _contexte_serialisation(dossier.projet, [dossier], request)
    return DossierEtudeSerializer(dossier, context=ctx).data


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
        ctx = _contexte_serialisation(projet, dossiers, request)
        return Response(DossierEtudeSerializer(dossiers, many=True, context=ctx).data)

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

    parser_classes = [JSONParser, MultiPartParser, FormParser]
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
            data=_extraire_donnees_multipart(request), context={"request": request}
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
        entree = DepotVersionEtudeSerializer(data=_extraire_donnees_multipart(request))
        entree.is_valid(raise_exception=True)
        deposer_version_etude(
            dossier,
            fichier=entree.validated_data.get("fichier"),
            fichiers=entree.validated_data.get("fichiers"),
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

        entree = VisaEtudeCreationSerializer(data=_extraire_donnees_multipart(request))
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data
        etape = donnees["etape"]
        if donnees["est_visa_tiers"]:
            _verifier_permission_projet(request, projet, ("etudes.enregistrer_visa_tiers",))
        else:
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
            justificatifs_fichiers=donnees["justificatifs_fichiers"],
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


class DossierEtudeLeverReservesView(APIView):
    """`POST /api/v1/projets/{projet_id}/etudes/{pk}/lever-reserves/` — confirmation levée VAO."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Confirmer la levée des réserves VAO et débloquer l'étape suivante ou le BPE",
        request={"multipart/form-data": LeveeReservesEtudeSerializer},
        responses={201: VisaEtudeSerializer},
    )
    def post(self, request, projet_id, pk):
        projet = get_object_or_404(Projet, pk=projet_id)
        if not verifier_acces_projet(request.user, projet, request=request):
            raise PermissionDenied(_("Vous n'êtes pas affecté à ce projet."))
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))

        entree = LeveeReservesEtudeSerializer(data=_extraire_donnees_multipart(request))
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        if donnees["est_visa_tiers"]:
            _verifier_permission_projet(request, projet, ("etudes.enregistrer_visa_tiers",))
        else:
            if dossier.etape_courante == EtapeEtude.NORMALISATION:
                perms_requises = ("etudes.viser_normalisation", "etudes.enregistrer_visa_tiers")
            else:
                perms_requises = ("etudes.viser_moe", "etudes.enregistrer_visa_tiers")
            _verifier_permission_projet(request, projet, perms_requises)

        visa_levee = lever_reserves_etude(
            dossier,
            date_decision=donnees["date_decision"],
            commentaire=donnees["commentaire"],
            justificatif_fichier=donnees["justificatif_fichier"],
            justificatifs_fichiers=donnees["justificatifs_fichiers"],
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
                "visa": VisaEtudeSerializer(visa_levee).data,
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
        entree = DerogationEtudeCreationSerializer(data=_extraire_donnees_multipart(request))
        entree.is_valid(raise_exception=True)
        derogation = accorder_derogation_etude(
            dossier,
            motif=entree.validated_data["motif"],
            accord_moa_fichier=entree.validated_data["accord_moa_fichier"],
            accords_moa_fichiers=entree.validated_data["accords_moa_fichiers"],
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


class DossierEtudeDerogationRevoquerView(APIView):
    """`POST /api/v1/projets/{projet_id}/etudes/{pk}/derogations/{derogation_id}/revoquer/`."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Révoquer une dérogation Direction active (rétablit le verrou travaux)",
        request=RevocationDerogationEtudeSerializer,
        responses={200: DerogationEtudeSerializer},
    )
    def post(self, request, projet_id, pk, derogation_id):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(request, projet, ("etudes.deroger_verrou_travaux",))
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))
        derogation = get_object_or_404(DerogationEtude, pk=derogation_id, dossier=dossier)
        entree = RevocationDerogationEtudeSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        derogation = revoquer_derogation_etude(
            derogation,
            motif=entree.validated_data["motif"],
            revoquee_par=request.user,
        )
        dossier_maj = obtenir_dossier_etude(projet, dossier.pk) or dossier
        return Response(
            {
                "derogation": DerogationEtudeSerializer(derogation).data,
                "dossier": _serialiser_dossier(dossier_maj, request),
            },
            status=status.HTTP_200_OK,
        )


class DossierEtudeFichierView(APIView):
    """`GET /api/v1/projets/{projet_id}/etudes/{pk}/fichiers/{document_id}/` — aperçu / téléch."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Consulter en ligne (`?inline=1`) ou télécharger une pièce liée au dossier d'étude",
        parameters=[
            OpenApiParameter("version_id", OpenApiTypes.UUID),
            OpenApiParameter("inline", OpenApiTypes.STR),
        ],
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
    )
    def get(self, request, projet_id, pk, document_id):
        projet = get_object_or_404(Projet, pk=projet_id)
        _verifier_permission_projet(
            request,
            projet,
            (
                "etudes.lire",
                "projets.lire",
                "etudes.viser_normalisation",
                "etudes.viser_moe",
                "etudes.enregistrer_visa_tiers",
                "etudes.deposer",
                "etudes.gerer",
                "etudes.deroger_verrou_travaux",
            ),
        )
        dossier = obtenir_dossier_etude(projet, pk)
        if dossier is None:
            raise NotFound(_("Dossier d'étude introuvable."))

        # Vérifie que le document demandé appartient bien à ce dossier d'étude.
        documents_autorises: set[str] = set()
        if dossier.document_courant_id:
            documents_autorises.add(str(dossier.document_courant_id))
        if dossier.justificatif_moa_document_id:
            documents_autorises.add(str(dossier.justificatif_moa_document_id))
        for piece in dossier.pieces.all():
            if piece.supprime_le is None and piece.document_id:
                documents_autorises.add(str(piece.document_id))
        for visa in dossier.visas.all():
            if visa.justificatif_document_id:
                documents_autorises.add(str(visa.justificatif_document_id))
        for der in dossier.derogations.all():
            if der.accord_moa_document_id:
                documents_autorises.add(str(der.accord_moa_document_id))
        for bpe_doc_id in LiaisonDocument.objects.filter(
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id=dossier.pk,
            document__supprime_le__isnull=True,
        ).values_list("document_id", flat=True):
            documents_autorises.add(str(bpe_doc_id))

        if str(document_id) not in documents_autorises:
            raise NotFound(_("Pièce introuvable sur ce dossier d'étude."))

        document = get_object_or_404(Document, pk=document_id, projet=projet)
        version_id = (request.query_params.get("version_id") or "").strip() or None
        if version_id:
            try:
                version_uuid = UUID(version_id)
            except ValueError:
                raise NotFound(_("Version de document introuvable.")) from None
            version = get_object_or_404(VersionDocument, pk=version_uuid, document=document)
        else:
            version = extraire_version_active(document)
        if version is None:
            raise NotFound(_("Aucune version disponible pour ce document."))
        return _servir_fichier_version(request=request, document=document, version=version)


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
