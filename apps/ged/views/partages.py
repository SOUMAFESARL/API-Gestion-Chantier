"""Vues REST internes des liens de partage externe temporaire 72 h (tâche 3.9)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ged.models import Document, PartageDocument
from apps.ged.permissions import (
    PeutGererPartageOuAuditGed,
    peut_partager_document,
    peut_voir_historique_document,
)
from apps.ged.serializers.partages import (
    PartageCreationSerializer,
    PartageDocumentSerializer,
    PartageGlobalSerializer,
)
from apps.ged.services.partages import (
    creer_partage_document,
    lister_partages_accessibles,
    revoquer_partage_document,
)
from apps.ged.views.documents import PaginationGed
from apps.projets.models import Projet

__all__ = [
    "DocumentPartagesView",
    "PartageDetailView",
    "PartagesActifsListView",
]

TAGS = ["ged"]


class DocumentPartagesView(APIView):
    """`GET` et `POST /api/v1/ged/documents/{id}/partages/` — réservé à AD / DG / DO / CP."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated]

    def _verifier_document(self, request, pk) -> Document:
        document = get_object_or_404(Document.objects.select_related("projet", "entreprise"), pk=pk)
        autorise, motif = peut_partager_document(request.user, document, request=request)
        if not autorise:
            raise PermissionDenied(motif)
        return document

    @extend_schema(
        tags=TAGS,
        summary="Lister les liens de partage externe 72 h d'un document",
        responses={200: PartageDocumentSerializer(many=True)},
    )
    def get(self, request, pk):
        document = self._verifier_document(request, pk)
        partages = (
            PartageDocument.objects.select_related("cree_par")
            .filter(document=document)
            .order_by("-cree_le")
        )
        return Response(
            PartageDocumentSerializer(partages, many=True).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=TAGS,
        summary="Générer un lien de partage externe temporaire valable 72 h",
        request=PartageCreationSerializer,
        responses={201: PartageDocumentSerializer},
    )
    def post(self, request, pk):
        document = self._verifier_document(request, pk)
        entree = PartageCreationSerializer(data=request.data or {})
        entree.is_valid(raise_exception=True)
        donnees = entree.validated_data

        partage = creer_partage_document(
            document=document,
            utilisateur=request.user,
            destinataire=donnees.get("destinataire", ""),
            note=donnees.get("note", ""),
            duree_heures=donnees.get("duree_heures", 72),
            request=request,
        )
        return Response(
            PartageDocumentSerializer(partage).data,
            status=status.HTTP_201_CREATED,
        )


class PartageDetailView(APIView):
    """`DELETE /api/v1/ged/partages/{partage_id}/` — révocation immédiate (AD / DG / DO / CP)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAGS,
        summary="Révoquer immédiatement un lien de partage externe",
        responses={204: None},
    )
    def delete(self, request, partage_id):
        partage = get_object_or_404(
            PartageDocument.objects.select_related("document__projet", "document__entreprise"),
            pk=partage_id,
        )
        autorise, motif = peut_partager_document(request.user, partage.document, request=request)
        if not autorise:
            raise PermissionDenied(motif)

        revoquer_partage_document(partage=partage, utilisateur=request.user, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PartagesActifsListView(APIView):
    """`GET /api/v1/ged/partages/` — suivi consolidé des liens de partage externes."""

    permission_classes = [IsAuthenticated, PeutGererPartageOuAuditGed]

    @extend_schema(
        tags=TAGS,
        summary="Lister les liens de partage externes accessibles (AD / DG / DO / CP)",
        parameters=[
            OpenApiParameter("projet", OpenApiTypes.UUID, description="Filtrer par projet"),
            OpenApiParameter(
                "statut",
                OpenApiTypes.STR,
                description="ACTIF (défaut) | REVOQUE | EXPIRE | TOUT",
            ),
        ],
        responses={200: PartageGlobalSerializer(many=True)},
    )
    def get(self, request):
        projet_id = (request.query_params.get("projet") or "").strip() or None
        if projet_id:
            projet = get_object_or_404(Projet, pk=projet_id)
            autorise, motif = peut_voir_historique_document(
                request.user, projet=projet, request=request
            )
            if not autorise:
                raise PermissionDenied(motif)

        statut_filtre = (request.query_params.get("statut") or "ACTIF").strip().upper()
        qs = lister_partages_accessibles(
            user=request.user,
            projet_id=projet_id,
            statut_filtre=statut_filtre,
            request=request,
        )
        paginator = PaginationGed()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = PartageGlobalSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)
