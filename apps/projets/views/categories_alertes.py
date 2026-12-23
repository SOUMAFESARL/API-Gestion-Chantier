"""Vues API pour la configuration des catégories et seuils d'alertes (3 niveaux)."""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.contexte import exiger_entreprise
from apps.core.droits import a_permission, est_dg
from apps.core.exceptions import ErreurMetier
from apps.platform_admin.permissions import EstSuperAdminPlateforme, exiger_superviseur
from apps.projets.models.categorie_alerte import (
    CategorieAlerte,
    ModeleCategorieAlerte,
    TypeAlerteConfig,
)
from apps.projets.models.projet import Projet
from apps.projets.services.categories_alertes import valider_intervalles_sans_chevauchement

__all__ = [
    "CategorieAlerteDetailView",
    "CategorieAlerteListCreateView",
    "ModeleCategorieAlerteDetailView",
    "ModeleCategorieAlerteListCreateView",
]


class _CategorieAlerteBaseSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    type_alerte = serializers.ChoiceField(
        choices=TypeAlerteConfig.choices, default=TypeAlerteConfig.RETARD
    )
    code = serializers.CharField(max_length=40)
    libelle = serializers.CharField(max_length=100)
    couleur = serializers.CharField(max_length=20, required=False, default="avertissement")
    seuil_min = serializers.DecimalField(max_digits=8, decimal_places=2)
    seuil_max = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False, allow_null=True
    )
    ordre = serializers.IntegerField(required=False, default=0, min_value=0)
    est_actif = serializers.BooleanField(required=False, default=True)
    roles_destinataires = serializers.ListField(
        child=serializers.CharField(max_length=40),
        required=False,
        default=list,
    )


class CategorieAlerteSerializer(serializers.ModelSerializer):
    class Meta:
        model = CategorieAlerte
        fields = [
            "id",
            "projet",
            "type_alerte",
            "code",
            "libelle",
            "couleur",
            "seuil_min",
            "seuil_max",
            "ordre",
            "est_actif",
            "roles_destinataires",
        ]
        read_only_fields = ["id", "projet"]


class ModeleCategorieAlerteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModeleCategorieAlerte
        fields = [
            "id",
            "type_alerte",
            "code",
            "libelle",
            "couleur",
            "seuil_min",
            "seuil_max",
            "ordre",
            "est_actif",
            "roles_destinataires",
        ]
        read_only_fields = ["id"]


def _peut_configurer_alertes(request) -> bool:
    user = request.user
    return bool(
        est_dg(user)
        or user.is_superuser
        or a_permission(user, "projets.alertes_configurer", request=request)
    )


def _resoudre_projet_entreprise(projet_id, entreprise_id):
    if not projet_id:
        return None
    try:
        return get_object_or_404(
            Projet,
            pk=projet_id,
            entreprise_id=entreprise_id,
            supprime_le__isnull=True,
        )
    except (DjangoValidationError, ValueError) as exc:
        raise ErreurMetier("Identifiant de projet invalide.") from exc


def _verifier_non_chevauchement_entreprise(
    *, entreprise_id, projet_id, type_alerte: str, candidat, exclure_id=None
) -> None:
    qs = CategorieAlerte.objects.filter(
        entreprise_id=entreprise_id,
        projet_id=projet_id,
        type_alerte=type_alerte,
        est_actif=True,
        supprime_le__isnull=True,
    )
    if exclure_id is not None:
        qs = qs.exclude(pk=exclure_id)
    elements = [(c.seuil_min, c.seuil_max, c.libelle) for c in qs]
    if candidat[2]:  # est_actif
        elements.append((candidat[0], candidat[1], candidat[3]))
    valider_intervalles_sans_chevauchement(elements)


def _verifier_non_chevauchement_plateforme(
    *, type_alerte: str, candidat, exclure_id=None
) -> None:
    qs = ModeleCategorieAlerte.objects.filter(
        type_alerte=type_alerte,
        est_actif=True,
        supprime_le__isnull=True,
    )
    if exclure_id is not None:
        qs = qs.exclude(pk=exclure_id)
    elements = [(c.seuil_min, c.seuil_max, c.libelle) for c in qs]
    if candidat[2]:
        elements.append((candidat[0], candidat[1], candidat[3]))
    valider_intervalles_sans_chevauchement(elements)


class CategorieAlerteListCreateView(APIView):
    """`GET/POST /api/v1/alertes-retard/categories/` (entreprise ou projet)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Lister les catégories d'alertes configurées", tags=["alertes-retard"])
    def get(self, request):
        entreprise_id = exiger_entreprise()
        projet = _resoudre_projet_entreprise(request.query_params.get("projet") or None, entreprise_id)
        qs = CategorieAlerte.objects.filter(
            entreprise_id=entreprise_id,
            projet_id=projet.pk if projet else None,
            supprime_le__isnull=True,
        ).order_by("type_alerte", "seuil_min", "ordre")
        return Response(CategorieAlerteSerializer(qs, many=True).data)

    @extend_schema(
        summary="Créer une catégorie d'alerte (sans chevauchement)",
        tags=["alertes-retard"],
        request=_CategorieAlerteBaseSerializer,
    )
    def post(self, request):
        if not _peut_configurer_alertes(request):
            return Response(
                {"detail": "Vous n'avez pas la permission de configurer les catégories d'alertes."},
                status=status.HTTP_403_FORBIDDEN,
            )
        entreprise_id = exiger_entreprise()
        ser = _CategorieAlerteBaseSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        projet = _resoudre_projet_entreprise(request.data.get("projet") or None, entreprise_id)
        projet_id = projet.pk if projet else None
        _verifier_non_chevauchement_entreprise(
            entreprise_id=entreprise_id,
            projet_id=projet_id,
            type_alerte=d["type_alerte"],
            candidat=(d["seuil_min"], d.get("seuil_max"), d.get("est_actif", True), d["libelle"]),
        )
        cat = CategorieAlerte.objects.create(
            entreprise_id=entreprise_id,
            projet_id=projet_id,
            type_alerte=d["type_alerte"],
            code=d["code"].strip().upper(),
            libelle=d["libelle"].strip(),
            couleur=d.get("couleur", "avertissement"),
            seuil_min=d["seuil_min"],
            seuil_max=d.get("seuil_max"),
            ordre=d.get("ordre", 0),
            est_actif=d.get("est_actif", True),
            roles_destinataires=d.get("roles_destinataires", []),
            cree_par=request.user,
        )
        return Response(CategorieAlerteSerializer(cat).data, status=status.HTTP_201_CREATED)


class CategorieAlerteDetailView(APIView):
    """`PATCH/DELETE /api/v1/alertes-retard/categories/<uuid:pk>/`."""

    permission_classes = [IsAuthenticated]

    @extend_schema(summary="Modifier une catégorie d'alerte", tags=["alertes-retard"])
    def patch(self, request, pk):
        if not _peut_configurer_alertes(request):
            return Response(status=status.HTTP_403_FORBIDDEN)
        entreprise_id = exiger_entreprise()
        cat = get_object_or_404(
            CategorieAlerte, pk=pk, entreprise_id=entreprise_id, supprime_le__isnull=True
        )
        ser = CategorieAlerteSerializer(cat, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        _verifier_non_chevauchement_entreprise(
            entreprise_id=entreprise_id,
            projet_id=cat.projet_id,
            type_alerte=d.get("type_alerte", cat.type_alerte),
            candidat=(
                d.get("seuil_min", cat.seuil_min),
                d.get("seuil_max", cat.seuil_max),
                d.get("est_actif", cat.est_actif),
                d.get("libelle", cat.libelle),
            ),
            exclure_id=cat.pk,
        )
        ser.save(
            **(
                {
                    "code": d["code"].strip().upper() if "code" in d else cat.code,
                    "libelle": d["libelle"].strip() if "libelle" in d else cat.libelle,
                }
            )
        )
        return Response(CategorieAlerteSerializer(cat).data)

    @extend_schema(summary="Supprimer une catégorie d'alerte", tags=["alertes-retard"])
    def delete(self, request, pk):
        if not _peut_configurer_alertes(request):
            return Response(status=status.HTTP_403_FORBIDDEN)
        entreprise_id = exiger_entreprise()
        cat = get_object_or_404(
            CategorieAlerte, pk=pk, entreprise_id=entreprise_id, supprime_le__isnull=True
        )
        cat.delete(utilisateur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ModeleCategorieAlerteListCreateView(APIView):
    """`GET/POST /api/v1/admins/alertes/categories-defaut/` (Super Admin)."""

    permission_classes = [IsAuthenticated, EstSuperAdminPlateforme]

    @extend_schema(summary="Lister les catégories d'alertes par défaut (plateforme)", tags=["admins"])
    def get(self, request):
        qs = ModeleCategorieAlerte.objects.filter(supprime_le__isnull=True).order_by(
            "type_alerte", "seuil_min", "ordre"
        )
        return Response(ModeleCategorieAlerteSerializer(qs, many=True).data)

    @extend_schema(
        summary="Créer une catégorie d'alerte par défaut (plateforme)",
        tags=["admins"],
        request=_CategorieAlerteBaseSerializer,
    )
    def post(self, request):
        exiger_superviseur(request)
        ser = _CategorieAlerteBaseSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        _verifier_non_chevauchement_plateforme(
            type_alerte=d["type_alerte"],
            candidat=(d["seuil_min"], d.get("seuil_max"), d.get("est_actif", True), d["libelle"]),
        )
        cat = ModeleCategorieAlerte.objects.create(
            type_alerte=d["type_alerte"],
            code=d["code"].strip().upper(),
            libelle=d["libelle"].strip(),
            couleur=d.get("couleur", "avertissement"),
            seuil_min=d["seuil_min"],
            seuil_max=d.get("seuil_max"),
            ordre=d.get("ordre", 0),
            est_actif=d.get("est_actif", True),
            roles_destinataires=d.get("roles_destinataires", []),
            cree_par=request.user,
        )
        return Response(ModeleCategorieAlerteSerializer(cat).data, status=status.HTTP_201_CREATED)


class ModeleCategorieAlerteDetailView(APIView):
    """`PATCH/DELETE /api/v1/admins/alertes/categories-defaut/<uuid:pk>/` (Super Admin)."""

    permission_classes = [IsAuthenticated, EstSuperAdminPlateforme]

    @extend_schema(summary="Modifier une catégorie d'alerte par défaut", tags=["admins"])
    def patch(self, request, pk):
        exiger_superviseur(request)
        cat = get_object_or_404(ModeleCategorieAlerte, pk=pk, supprime_le__isnull=True)
        ser = ModeleCategorieAlerteSerializer(cat, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        _verifier_non_chevauchement_plateforme(
            type_alerte=d.get("type_alerte", cat.type_alerte),
            candidat=(
                d.get("seuil_min", cat.seuil_min),
                d.get("seuil_max", cat.seuil_max),
                d.get("est_actif", cat.est_actif),
                d.get("libelle", cat.libelle),
            ),
            exclure_id=cat.pk,
        )
        ser.save(
            code=d["code"].strip().upper() if "code" in d else cat.code,
            libelle=d["libelle"].strip() if "libelle" in d else cat.libelle,
        )
        return Response(ModeleCategorieAlerteSerializer(cat).data)

    @extend_schema(summary="Supprimer une catégorie d'alerte par défaut", tags=["admins"])
    def delete(self, request, pk):
        exiger_superviseur(request)
        cat = get_object_or_404(ModeleCategorieAlerte, pk=pk, supprime_le__isnull=True)
        cat.delete(utilisateur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
