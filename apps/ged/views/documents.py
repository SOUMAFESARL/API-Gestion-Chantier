"""Vues REST des documents, versions et téléchargements GED (tâches 3.3, 3.6, 3.8, 3.11)."""

from __future__ import annotations

from datetime import timedelta

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import JournalAudit
from apps.core.contexte import exiger_entreprise
from apps.core.droits import a_permission, est_dg
from apps.core.enums import ActionAudit
from apps.ged.filters import DocumentFilter
from apps.ged.models import Document, VersionDocument
from apps.ged.permissions import (
    PermissionDocumentParCategorie,
    PeutConsulterGED,
    PeutTelechargerDocument,
    obtenir_code_permission_categorie,
    verifier_acces_projet_ged,
)
from apps.ged.selectors.documents import (
    calculer_statistiques_ged,
    extraire_version_active,
    queryset_documents_base,
    queryset_documents_visibles,
    trier_documents_queryset,
)
from apps.ged.serializers.documents import (
    DocumentDepotSerializer,
    DocumentGedDetailSerializer,
    DocumentGedSerializer,
    DocumentModificationSerializer,
    DocumentSuppressionSerializer,
    NouvelleVersionSerializer,
    VersionDocumentSerializer,
)
from apps.ged.services.audit import TYPE_ENTITE_DOCUMENT_GED, journaliser_evenement_ged
from apps.ged.services.documents import (
    ajouter_version,
    deposer_document,
    modifier_document,
    supprimer_document,
)
from apps.projets.models import Projet

__all__ = [
    "DocumentDetailView",
    "DocumentListCreateView",
    "DocumentTelechargerView",
    "DocumentVersionTelechargerView",
    "DocumentVersionsView",
    "PaginationGed",
    "StatistiquesGedView",
]

TAGS = ["ged"]


class PaginationGed(PageNumberPagination):
    """Pagination conforme au contrat frontend GED (`count`, `next`, `previous`, `results`)."""

    page_size = 25
    page_size_query_param = "taille_page"
    max_page_size = 500


class DocumentListCreateView(APIView):
    """`GET` et `POST /api/v1/ged/documents/` — liste/recherche rapide & dépôt initial (v1)."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated, PermissionDocumentParCategorie]

    @extend_schema(
        tags=TAGS,
        summary="Lister et rechercher les documents GED accessibles",
        parameters=[
            OpenApiParameter("projet", OpenApiTypes.UUID, description="UUID du projet"),
            OpenApiParameter(
                "categorie",
                OpenApiTypes.STR,
                description="Catégorie BTP (9 valeurs)",
            ),
            OpenApiParameter(
                "origine",
                OpenApiTypes.STR,
                description="MANUEL | F1_CONTRAT | F2_RAPPORT | F9_BRV | ETUDE_BPE",
            ),
            OpenApiParameter(
                "est_reference", OpenApiTypes.BOOL, description="Documents épinglés uniquement"
            ),
            OpenApiParameter(
                "q",
                OpenApiTypes.STR,
                description="Recherche plein texte (nom, description, fichier)",
            ),
            OpenApiParameter(
                "date_debut", OpenApiTypes.DATE, description="Date début ISO YYYY-MM-DD"
            ),
            OpenApiParameter("date_fin", OpenApiTypes.DATE, description="Date fin ISO YYYY-MM-DD"),
            OpenApiParameter(
                "tri",
                OpenApiTypes.STR,
                description="recent | ancien | nom_asc | nom_desc | versions_desc | categorie",
            ),
        ],
        responses={200: DocumentGedSerializer(many=True)},
    )
    def get(self, request):
        qs = queryset_documents_visibles(request.user, request=request)
        filtre = DocumentFilter(request.query_params, queryset=qs, request=request)
        qs_filtre = trier_documents_queryset(filtre.qs, request.query_params.get("tri"))

        paginator = PaginationGed()
        page = paginator.paginate_queryset(qs_filtre, request, view=self)
        serializer = DocumentGedSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(
        tags=TAGS,
        summary="Déposer un nouveau document dans le classeur GED (version initiale v1)",
        request={"multipart/form-data": DocumentDepotSerializer},
        responses={
            201: DocumentGedSerializer,
            400: OpenApiResponse(description="Champs invalides ou format de fichier non autorisé."),
            403: OpenApiResponse(description="Droit de dépôt ou affectation projet refusé."),
            413: OpenApiResponse(description="Taille du fichier supérieure à 200 Mo."),
        },
    )
    def post(self, request):
        entree = DocumentDepotSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        projet = get_object_or_404(
            Projet.objects.select_related("entreprise"), pk=donnees["projet"]
        )

        # Défense en profondeur : contrôle cumulatif projet + catégorie sur les données validées
        if not verifier_acces_projet_ged(request.user, projet, request=request):
            raise PermissionDenied(_("Vous n'êtes pas affecté à ce projet."))

        if not (request.user.is_superuser or est_dg(request.user)):
            code_perm = obtenir_code_permission_categorie("deposer", donnees["categorie"])
            if not a_permission(request.user, code_perm, request=request):
                raise PermissionDenied(
                    _(
                        f"Vous n'avez pas la permission de déposer des documents "
                        f"dans la catégorie '{donnees['categorie']}'."
                    )
                )

        document, _version = deposer_document(
            projet=projet,
            categorie=donnees["categorie"],
            fichier=donnees["fichier"],
            nom=donnees["nom"],
            createur=request.user,
            est_reference=donnees["est_reference"],
            description=donnees["description"],
            commentaire=donnees["commentaire"],
            categorie_photo=donnees.get("categorie_photo", ""),
            element_id=donnees.get("element"),
            request=request,
        )

        document_charge = queryset_documents_base().get(pk=document.pk)
        return Response(
            DocumentGedSerializer(document_charge, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class DocumentDetailView(APIView):
    """`GET`, `PATCH`, `DELETE /api/v1/ged/documents/{id}/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionDocumentParCategorie]

    def _charger_document(self, request, pk, *, avec_versions: bool = False) -> Document:
        document = get_object_or_404(
            queryset_documents_base(avec_toutes_versions=avec_versions),
            pk=pk,
        )
        self.check_object_permissions(request, document)
        return document

    @extend_schema(
        tags=TAGS,
        summary="Consulter le détail d'un document GED et ses versions",
        responses={200: DocumentGedDetailSerializer},
    )
    def get(self, request, pk):
        document = self._charger_document(request, pk, avec_versions=True)
        version_active = extraire_version_active(document)
        details = (
            f"Consultation de la fiche ({version_active.numero})"
            if version_active
            else "Consultation de la fiche document"
        )
        deja_consultee = JournalAudit.objects.filter(
            entreprise_id=document.entreprise_id,
            type_entite=TYPE_ENTITE_DOCUMENT_GED,
            entite_id=document.pk,
            action=ActionAudit.CONSULTATION,
            utilisateur_id=request.user.pk,
            horodatage__gte=timezone.now() - timedelta(minutes=5),
        ).exists()
        if not deja_consultee:
            journaliser_evenement_ged(
                action=ActionAudit.CONSULTATION,
                document=document,
                utilisateur=request.user,
                details=details,
                request=request,
                extra={"version": version_active.numero} if version_active else None,
            )
        return Response(
            DocumentGedDetailSerializer(document, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=TAGS,
        summary="Épingler en document de référence ou modifier les métadonnées (document manuel)",
        request=DocumentModificationSerializer,
        responses={200: DocumentGedSerializer},
    )
    def patch(self, request, pk):
        document = self._charger_document(request, pk)
        entree = DocumentModificationSerializer(data=request.data, partial=True)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        kwargs_modif = {
            "document": document,
            "utilisateur": request.user,
            "est_reference": donnees.get("est_reference"),
            "nom": donnees.get("nom"),
            "description": donnees.get("description"),
            "categorie_photo": donnees.get("categorie_photo"),
            "request": request,
        }
        if "element" in donnees:
            kwargs_modif["element_id"] = donnees["element"]

        modifier_document(**kwargs_modif)

        document_maj = queryset_documents_base().get(pk=document.pk)
        return Response(
            DocumentGedSerializer(document_maj, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=TAGS,
        summary="Supprimer logiquement un document manuel (AD ou CP uniquement)",
        request=DocumentSuppressionSerializer,
        responses={
            204: None,
            403: OpenApiResponse(
                description="Suppression réservée à AD / CP avec droit catégorie."
            ),
            422: OpenApiResponse(description="Document automatique non supprimable."),
        },
    )
    def delete(self, request, pk):
        document = self._charger_document(request, pk)
        motif = ""
        if request.data:
            entree = DocumentSuppressionSerializer(data=request.data)
            entree.is_valid(raise_exception=True)
            motif = entree.validated_data.get("motif", "")

        supprimer_document(
            document=document,
            utilisateur=request.user,
            motif=motif,
            request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class DocumentVersionsView(APIView):
    """`GET` et `POST /api/v1/ged/documents/{id}/versions/` — historique et révisions (3.6)."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated, PermissionDocumentParCategorie]

    def _charger_document(self, request, pk) -> Document:
        document = get_object_or_404(queryset_documents_base(), pk=pk)
        self.check_object_permissions(request, document)
        return document

    @extend_schema(
        tags=TAGS,
        summary="Lister toutes les versions d'un document (de la plus récente à v1)",
        responses={200: VersionDocumentSerializer(many=True)},
    )
    def get(self, request, pk):
        document = self._charger_document(request, pk)
        versions = (
            VersionDocument.objects.select_related("auteur")
            .filter(document=document)
            .order_by("-numero_version")
        )
        return Response(
            VersionDocumentSerializer(versions, many=True, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=TAGS,
        summary="Déposer une nouvelle version v(N+1) avec note de révision obligatoire",
        request={"multipart/form-data": NouvelleVersionSerializer},
        responses={
            201: VersionDocumentSerializer,
            400: OpenApiResponse(description="Note de révision manquante ou fichier invalide."),
            413: OpenApiResponse(description="Taille du fichier supérieure à 200 Mo."),
            422: OpenApiResponse(description="Document automatique non modifiable manuellement."),
        },
    )
    def post(self, request, pk):
        document = self._charger_document(request, pk)
        entree = NouvelleVersionSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        version = ajouter_version(
            document=document,
            fichier=donnees["fichier"],
            auteur=request.user,
            commentaire=donnees["commentaire"],
            est_reference=donnees.get("est_reference"),
            est_appel_systeme=False,
            exiger_commentaire=True,
            request=request,
        )
        version = VersionDocument.objects.select_related("auteur").get(pk=version.pk)
        return Response(
            VersionDocumentSerializer(version, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


def _servir_fichier_version(
    *,
    request,
    document: Document,
    version: VersionDocument,
) -> FileResponse:
    from apps.ged.services.miniatures import est_apercu_inline_autorise

    if not version.fichier:
        raise NotFound(_("Le fichier de cette version est indisponible."))
    try:
        flux = version.fichier.open("rb")
    except FileNotFoundError as exc:
        raise NotFound(_("Le fichier demandé est introuvable sur le stockage.")) from exc

    inline_demande = request.query_params.get("inline") in {"1", "true", "oui"}
    inline = inline_demande and est_apercu_inline_autorise(version)
    nom_fichier = version.nom_fichier_affiche or f"{document.nom}_{version.numero}"
    if not inline:
        journaliser_evenement_ged(
            action=ActionAudit.TELECHARGEMENT,
            document=document,
            utilisateur=request.user,
            details=f"Téléchargement {version.numero} ({nom_fichier})",
            request=request,
            extra={"version": version.numero, "nom_fichier": nom_fichier},
        )
    reponse = FileResponse(
        flux,
        as_attachment=not inline,
        filename=nom_fichier,
        content_type=version.mime_type or "application/octet-stream",
    )
    reponse["Cache-Control"] = "private, no-store"
    if inline:
        reponse["Content-Security-Policy"] = "sandbox"
        reponse["X-Content-Type-Options"] = "nosniff"
    return reponse


class DocumentMiniatureView(APIView):
    """`GET /api/v1/ged/documents/{id}/miniature/` — vignette JPEG dérivée pour les images."""

    permission_classes = [IsAuthenticated, PeutTelechargerDocument]

    @extend_schema(
        tags=TAGS,
        summary="Récupérer la miniature JPEG d'une image/photo GED",
        responses={(200, "image/jpeg"): OpenApiTypes.BINARY},
    )
    def get(self, request, pk):
        from django.http import HttpResponse

        from apps.ged.services.miniatures import obtenir_ou_generer_miniature

        document = get_object_or_404(queryset_documents_base(), pk=pk)
        self.check_object_permissions(request, document)
        version = extraire_version_active(document)
        if version is None:
            raise NotFound(_("Aucune version disponible pour ce document."))
        resultat = obtenir_ou_generer_miniature(version)
        if resultat is None:
            raise NotFound(_("Aucune miniature disponible pour ce type de fichier."))
        octets, content_type = resultat
        reponse = HttpResponse(octets, content_type=content_type)
        reponse["Cache-Control"] = "private, max-age=3600"
        reponse["X-Content-Type-Options"] = "nosniff"
        return reponse


class DocumentClassementView(APIView):
    """`PATCH /api/v1/ged/documents/{id}/classement/` — reclassement photo sans altération."""

    permission_classes = [IsAuthenticated, PermissionDocumentParCategorie]

    @extend_schema(
        tags=TAGS,
        summary="Reclasser une photo GED (sans modifier le fichier binaire ni son empreinte)",
        responses={200: DocumentGedSerializer},
    )
    def patch(self, request, pk, projet_id=None):
        from apps.ged.serializers.documents import DocumentClassementSerializer

        qs = queryset_documents_base()
        if projet_id is not None:
            qs = qs.filter(projet_id=projet_id)
        document = get_object_or_404(qs, pk=pk)
        self.check_object_permissions(request, document)

        entree = DocumentClassementSerializer(data=request.data)
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        document = modifier_document(
            document=document,
            utilisateur=request.user,
            description=None if document.est_automatique else donnees.get("description"),
            categorie_photo=donnees.get("categorie_photo"),
            element_id=donnees.get("element") if "element" in donnees else ...,
            request=request,
        )
        document = queryset_documents_base().get(pk=document.pk)
        return Response(
            DocumentGedSerializer(document, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


class StatistiquesGedView(APIView):
    """`GET /api/v1/ged/statistiques/` — compteurs par catégorie, partages et jauge stockage."""

    permission_classes = [IsAuthenticated, PeutConsulterGED]

    @extend_schema(
        tags=TAGS,
        summary="Consulter les statistiques GED et l'occupation du stockage de l'entreprise",
        parameters=[
            OpenApiParameter("projet", OpenApiTypes.UUID, description="UUID du projet"),
            OpenApiParameter("origine", OpenApiTypes.STR, description="Origine document"),
            OpenApiParameter("q", OpenApiTypes.STR, description="Terme de recherche"),
        ],
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        projet_id = (request.query_params.get("projet") or "").strip() or None
        if projet_id:
            projet = get_object_or_404(Projet, pk=projet_id)
            if not verifier_acces_projet_ged(request.user, projet, request=request):
                raise PermissionDenied(_("Vous n'êtes pas affecté à ce projet."))

        params = request.query_params.copy()
        params.pop("categorie", None)
        qs_visibles = queryset_documents_visibles(request.user, request=request)
        qs_filtre = DocumentFilter(params, queryset=qs_visibles, request=request).qs

        stats = calculer_statistiques_ged(
            request.user,
            entreprise=exiger_entreprise(),
            qs_filtre=qs_filtre,
        )
        return Response(stats, status=status.HTTP_200_OK)


class DocumentTelechargerView(APIView):
    """`GET /api/v1/ged/documents/{id}/telecharger/` — téléchargement de la version active."""

    permission_classes = [IsAuthenticated, PeutTelechargerDocument]

    @extend_schema(
        tags=TAGS,
        summary="Télécharger la version active d'un document GED",
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
    )
    def get(self, request, pk):
        document = get_object_or_404(queryset_documents_base(), pk=pk)
        self.check_object_permissions(request, document)
        version = extraire_version_active(document)
        if version is None:
            raise NotFound(_("Aucune version disponible pour ce document."))
        return _servir_fichier_version(request=request, document=document, version=version)


class DocumentVersionTelechargerView(APIView):
    """`GET /api/v1/ged/documents/{id}/versions/{version_id}/telecharger/`."""

    permission_classes = [IsAuthenticated, PeutTelechargerDocument]

    @extend_schema(
        tags=TAGS,
        summary="Télécharger une version spécifique d'un document GED",
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
    )
    def get(self, request, pk, version_id):
        document = get_object_or_404(queryset_documents_base(), pk=pk)
        self.check_object_permissions(request, document)
        version = get_object_or_404(VersionDocument, pk=version_id, document=document)
        return _servir_fichier_version(request=request, document=document, version=version)
