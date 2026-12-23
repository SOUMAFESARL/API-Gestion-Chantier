"""Vues API pour l'application tiers."""

from __future__ import annotations

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.droits import APermission
from apps.core.ip_restriction import extraire_ip_client
from apps.tiers.models import ArticleFournisseur, Tiers
from apps.tiers.selectors import (
    historique_achats_du_tiers,
    lister_articles_fournisseur,
    lister_tiers,
    nombre_projets_par_tiers,
)
from apps.tiers.serializers import (
    ArticleFournisseurEcritureSerializer,
    ArticleFournisseurSerializer,
    TiersCreationSerializer,
    TiersDetailSerializer,
    TiersSerializer,
)
from apps.tiers.services import (
    ajouter_article_fournisseur,
    creer_tiers,
    modifier_article_fournisseur,
    modifier_tiers,
    supprimer_article_fournisseur,
    supprimer_tiers,
)

__all__ = [
    "TiersArticleDetailView",
    "TiersArticlesListCreateView",
    "TiersContratView",
    "TiersDetailView",
    "TiersHistoriqueAchatsView",
    "TiersListCreateView",
]


class TiersListCreateView(APIView):
    """`GET` et `POST /api/v1/tiers/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method in ("POST", "PUT", "PATCH", "DELETE"):
            return [
                IsAuthenticated(),
                APermission.pour("tiers.ecrire")(),
            ]
        return [
            IsAuthenticated(),
            APermission.pour("tiers.lire")(),
        ]

    @extend_schema(
        summary="Lister les tiers",
        tags=["tiers"],
        parameters=[
            OpenApiParameter(
                "role",
                str,
                description="Filtre par rôle (code unique ou liste séparée par virgules).",
            ),
            OpenApiParameter(
                "type_tiers",
                str,
                description="Filtre par type de tiers : ENTREPRISE ou PERSONNE.",
            ),
            OpenApiParameter(
                "est_actif",
                str,
                description="Filtre d'activité : true (défaut), false, ou all / tous.",
            ),
            OpenApiParameter(
                "recherche",
                str,
                description=(
                    "Recherche insensible à la casse (raison sociale, téléphone, email, "
                    "ville, RCCM, NIF). Alias : search."
                ),
            ),
        ],
        responses={200: TiersSerializer(many=True)},
    )
    def get(self, request):
        recherche = (
            request.query_params.get("recherche") or request.query_params.get("search") or ""
        )
        qs = lister_tiers(
            role=request.query_params.get("role"),
            type_tiers=request.query_params.get("type_tiers"),
            est_actif=request.query_params.get("est_actif", "true"),
            recherche=recherche,
        )
        tiers_liste = list(qs)
        nombres = nombre_projets_par_tiers([t.pk for t in tiers_liste])
        serializer = TiersSerializer(
            tiers_liste,
            many=True,
            context={"request": request, "nombres_projets": nombres},
        )
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Créer un tiers",
        tags=["tiers"],
        request=TiersCreationSerializer,
        responses={201: TiersDetailSerializer},
    )
    def post(self, request):
        serializer = TiersCreationSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        tiers = creer_tiers(
            serializer.validated_data,
            auteur=request.user,
            adresse_ip=extraire_ip_client(request),
            appareil=request.headers.get("User-Agent", ""),
        )
        retour = TiersDetailSerializer(tiers, context={"request": request})
        return Response(retour.data, status=status.HTTP_201_CREATED)


class TiersDetailView(APIView):
    """`GET`, `PATCH` et `DELETE /api/v1/tiers/<uuid:pk>/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method in ("POST", "PUT", "PATCH", "DELETE"):
            return [
                IsAuthenticated(),
                APermission.pour("tiers.ecrire")(),
            ]
        return [
            IsAuthenticated(),
            APermission.pour("tiers.lire")(),
        ]

    @extend_schema(
        summary="Détail d'un tiers",
        tags=["tiers"],
        responses={200: TiersDetailSerializer},
    )
    def get(self, request, pk):
        tiers = get_object_or_404(Tiers.objects.prefetch_related("roles"), pk=pk)
        return Response(
            TiersDetailSerializer(tiers, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        summary="Modifier un tiers",
        tags=["tiers"],
        request=TiersCreationSerializer,
        responses={200: TiersDetailSerializer},
    )
    def patch(self, request, pk):
        tiers = get_object_or_404(Tiers.objects.prefetch_related("roles"), pk=pk)
        serializer = TiersCreationSerializer(
            tiers, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        tiers = modifier_tiers(
            tiers,
            serializer.validated_data,
            auteur=request.user,
            adresse_ip=extraire_ip_client(request),
            appareil=request.headers.get("User-Agent", ""),
        )
        return Response(
            TiersDetailSerializer(tiers, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        summary="Supprimer un tiers",
        tags=["tiers"],
        description=(
            "Suppression logique du tiers s'il n'est référencé par aucun projet, élément de "
            "découpage, équipe de chantier, main-d'œuvre ou bon de commande. Sinon, renvoie 409 "
            "(code `tiers_reference`) afin de proposer sa désactivation."
        ),
        responses={
            204: OpenApiResponse(description="Tiers supprimé logiquement."),
            409: OpenApiResponse(description="Tiers référencé : suppression bloquée."),
        },
    )
    def delete(self, request, pk):
        tiers = get_object_or_404(Tiers.objects.prefetch_related("roles"), pk=pk)
        supprimer_tiers(
            tiers,
            auteur=request.user,
            adresse_ip=extraire_ip_client(request),
            appareil=request.headers.get("User-Agent", ""),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class TiersArticlesListCreateView(APIView):
    """`GET` et `POST /api/v1/tiers/<uuid:tiers_id>/articles/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), APermission.pour("tiers.ecrire")()]
        return [IsAuthenticated(), APermission.pour("tiers.lire")()]

    @extend_schema(
        summary="Lister les articles fournis par un tiers",
        tags=["tiers"],
        responses={200: ArticleFournisseurSerializer(many=True)},
    )
    def get(self, request, tiers_id):
        tiers = get_object_or_404(Tiers, pk=tiers_id)
        liens = lister_articles_fournisseur(tiers)
        return Response(
            ArticleFournisseurSerializer(liens, many=True, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        summary="Associer un article au fournisseur",
        tags=["tiers"],
        request=ArticleFournisseurEcritureSerializer,
        responses={201: ArticleFournisseurSerializer},
    )
    def post(self, request, tiers_id):
        tiers = get_object_or_404(Tiers, pk=tiers_id)
        serializer = ArticleFournisseurEcritureSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        lien = ajouter_article_fournisseur(tiers, serializer.validated_data, auteur=request.user)
        return Response(
            ArticleFournisseurSerializer(lien, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class TiersArticleDetailView(APIView):
    """`PATCH` et `DELETE /api/v1/tiers/<uuid:tiers_id>/articles/<uuid:pk>/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        return [IsAuthenticated(), APermission.pour("tiers.ecrire")()]

    @extend_schema(
        summary="Modifier les conditions d'un article fournisseur",
        tags=["tiers"],
        request=ArticleFournisseurEcritureSerializer,
        responses={200: ArticleFournisseurSerializer},
    )
    def patch(self, request, tiers_id, pk):
        tiers = get_object_or_404(Tiers, pk=tiers_id)
        lien = get_object_or_404(ArticleFournisseur, pk=pk, tiers=tiers)
        serializer = ArticleFournisseurEcritureSerializer(
            instance=lien, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        lien = modifier_article_fournisseur(lien, serializer.validated_data, auteur=request.user)
        return Response(
            ArticleFournisseurSerializer(lien, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        summary="Retirer un article de ce fournisseur",
        tags=["tiers"],
        responses={204: None},
    )
    def delete(self, request, tiers_id, pk):
        tiers = get_object_or_404(Tiers, pk=tiers_id)
        lien = get_object_or_404(ArticleFournisseur, pk=pk, tiers=tiers)
        supprimer_article_fournisseur(lien, auteur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TiersHistoriqueAchatsView(APIView):
    """`GET /api/v1/tiers/<uuid:tiers_id>/historique-achats/`."""

    def get_permissions(self):
        return [IsAuthenticated(), APermission.pour("tiers.lire")()]

    @extend_schema(
        summary="Historique des bons de commande et livraisons du fournisseur par chantier",
        tags=["tiers"],
    )
    def get(self, request, tiers_id):
        tiers = get_object_or_404(Tiers, pk=tiers_id)
        historique = historique_achats_du_tiers(tiers, request.user, request=request)
        return Response({"results": historique}, status=status.HTTP_200_OK)


class TiersContratView(APIView):
    """`GET`, `POST`, `DELETE /api/v1/tiers/<uuid:pk>/contrat/` — Pièce jointe contrat facultative."""

    parser_classes = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method in ("POST", "DELETE"):
            return [IsAuthenticated(), APermission.pour("tiers.ecrire")()]
        return [IsAuthenticated(), APermission.pour("tiers.lire")()]

    @extend_schema(summary="Télécharger le contrat associé au tiers", tags=["tiers"])
    def get(self, request, pk):
        tiers = get_object_or_404(Tiers, pk=pk)
        if not tiers.contrat_fichier:
            return Response(status=status.HTTP_404_NOT_FOUND)
        nom = tiers.contrat_nom or "contrat"
        return FileResponse(tiers.contrat_fichier.open("rb"), as_attachment=True, filename=nom)

    @extend_schema(summary="Téléverser le contrat facultatif d'un tiers", tags=["tiers"])
    def post(self, request, pk):
        tiers = get_object_or_404(Tiers, pk=pk)
        fichier = request.FILES.get("fichier") or request.FILES.get("file")
        if not fichier:
            return Response(
                {"detail": "Veuillez fournir un fichier dans le champ 'fichier'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        tiers.contrat_fichier = fichier
        tiers.contrat_nom = fichier.name[:255]
        tiers.save(update_fields=["contrat_fichier", "contrat_nom", "modifie_le"])
        return Response(TiersSerializer(tiers, context={"request": request}).data)

    @extend_schema(summary="Retirer le contrat d'un tiers", tags=["tiers"])
    def delete(self, request, pk):
        tiers = get_object_or_404(Tiers, pk=pk)
        if tiers.contrat_fichier:
            tiers.contrat_fichier.delete(save=False)
            tiers.contrat_fichier = None
            tiers.contrat_nom = ""
            tiers.save(update_fields=["contrat_fichier", "contrat_nom", "modifie_le"])
        return Response(status=status.HTTP_204_NO_CONTENT)
