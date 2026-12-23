"""Vues API pour l'import / export de modèles Excel des articles et de l'inventaire physique."""

from __future__ import annotations

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.contexte import exiger_entreprise
from apps.core.exceptions import ErreurMetier
from apps.stock.models import SessionInventaire
from apps.stock.permissions import PermissionStock
from apps.stock.services.excel import (
    generer_modele_articles_xlsx,
    generer_modele_inventaire_xlsx,
    importer_articles_xlsx,
    importer_inventaire_xlsx,
)

__all__ = [
    "ArticlesImporterExcelView",
    "ArticlesModeleExcelView",
    "InventaireImporterExcelView",
    "InventaireModeleExcelView",
]

_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ArticlesModeleExcelView(APIView):
    """`GET /api/v1/stocks/articles/modele-excel/` — Télécharge le modèle Excel d'import d'articles."""

    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.lire")]

    @extend_schema(summary="Télécharger le modèle Excel des articles", tags=["stocks"])
    def get(self, request):
        contenu = generer_modele_articles_xlsx()
        reponse = HttpResponse(contenu, content_type=_MIME_XLSX)
        reponse["Content-Disposition"] = 'attachment; filename="modele-articles.xlsx"'
        return reponse


class ArticlesImporterExcelView(APIView):
    """`POST /api/v1/stocks/articles/importer-excel/` — Importe un fichier Excel d'articles en bloc."""

    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.bc_emettre", "stock.reception_saisir", "stock.da_creer"),
    ]

    @extend_schema(summary="Importer des articles en bloc depuis Excel", tags=["stocks"])
    def post(self, request):
        fichier = request.FILES.get("fichier") or request.FILES.get("file")
        if not fichier:
            raise ErreurMetier("Veuillez fournir un fichier Excel (.xlsx) dans le champ 'fichier'.")
        entreprise_id = exiger_entreprise()
        resultat = importer_articles_xlsx(fichier, entreprise_id=entreprise_id)
        return Response(resultat, status=status.HTTP_200_OK)


class InventaireModeleExcelView(APIView):
    """`GET /api/v1/stocks/inventaires/<uuid:pk>/modele-excel/` — Modèle Excel de comptage."""

    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.inventaire_realiser", "stock.lire"),
    ]

    @extend_schema(summary="Télécharger le modèle Excel de l'inventaire physique", tags=["stocks"])
    def get(self, request, pk):
        session = get_object_or_404(SessionInventaire, pk=pk, supprime_le__isnull=True)
        contenu = generer_modele_inventaire_xlsx(session)
        reponse = HttpResponse(contenu, content_type=_MIME_XLSX)
        reponse["Content-Disposition"] = (
            f'attachment; filename="modele-inventaire-{str(session.pk)[:8]}.xlsx"'
        )
        return reponse


class InventaireImporterExcelView(APIView):
    """`POST /api/v1/stocks/inventaires/<uuid:pk>/importer-excel/` — Importe les quantités comptées."""

    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.inventaire_realiser"),
    ]

    @extend_schema(summary="Importer les quantités comptées depuis Excel", tags=["stocks"])
    def post(self, request, pk):
        session = get_object_or_404(SessionInventaire, pk=pk, supprime_le__isnull=True)
        fichier = request.FILES.get("fichier") or request.FILES.get("file")
        if not fichier:
            raise ErreurMetier("Veuillez fournir un fichier Excel (.xlsx) dans le champ 'fichier'.")
        resultat = importer_inventaire_xlsx(session, fichier)
        return Response(resultat, status=status.HTTP_200_OK)
