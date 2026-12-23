"""Vues API pour le Parc d'engins et matériel (`/api/v1/equipements/`)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.droits import peut_voir_montants
from apps.stock.models import EquipementParc, MobilisationEquipement
from apps.stock.permissions import PermissionStock
from apps.stock.selectors.equipements import lister_equipements, representer_equipement
from apps.stock.serializers import (
    ClotureMobilisationSerializer,
    EquipementEcritureSerializer,
    InterventionCreationSerializer,
    MobilisationCreationSerializer,
)
from apps.stock.services import (
    cloturer_mobilisation,
    creer_equipement,
    enregistrer_intervention,
    mobiliser_equipement,
    modifier_equipement,
    supprimer_equipement,
)


def _detail_equipement(pk, request):
    eq = get_object_or_404(
        EquipementParc.objects.select_related("loueur", "projet_actuel").prefetch_related(
            "mobilisations__projet", "mobilisations__element", "interventions"
        ),
        pk=pk,
    )
    return representer_equipement(eq, voir_montants=peut_voir_montants(request.user, request))


class EquipementListCreateView(APIView):
    """`GET` et `POST /api/v1/equipements/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method == "POST":
            return [
                IsAuthenticated(),
                PermissionStock.parmi(
                    "stock.equipement_gerer", "stock.bc_emettre", "stock.reception_saisir"
                )(),
            ]
        return [
            IsAuthenticated(),
            PermissionStock.parmi("stock.equipement_lire", "stock.lire")(),
        ]

    @extend_schema(summary="Lister les engins et matériels du parc", tags=["equipements"])
    def get(self, request):
        return Response(
            lister_equipements(request.user, request=request), status=status.HTTP_200_OK
        )

    @extend_schema(
        summary="Créer un engin ou matériel dans le parc",
        tags=["equipements"],
        request=EquipementEcritureSerializer,
    )
    def post(self, request):
        ser = EquipementEcritureSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        eq = creer_equipement(ser.validated_data, auteur=request.user, request=request)
        return Response(_detail_equipement(eq.pk, request), status=status.HTTP_201_CREATED)


class EquipementDetailView(APIView):
    """`GET`, `PATCH`, `DELETE /api/v1/equipements/<uuid:pk>/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method in ("PATCH", "DELETE"):
            return [
                IsAuthenticated(),
                PermissionStock.parmi(
                    "stock.equipement_gerer", "stock.bc_emettre", "stock.reception_saisir"
                )(),
            ]
        return [
            IsAuthenticated(),
            PermissionStock.parmi("stock.equipement_lire", "stock.lire")(),
        ]

    @extend_schema(summary="Détail d'un engin du parc", tags=["equipements"])
    def get(self, request, pk):
        return Response(_detail_equipement(pk, request), status=status.HTTP_200_OK)

    @extend_schema(
        summary="Modifier un engin du parc",
        tags=["equipements"],
        request=EquipementEcritureSerializer,
    )
    def patch(self, request, pk):
        eq = get_object_or_404(EquipementParc, pk=pk)
        ser = EquipementEcritureSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        modifier_equipement(eq, ser.validated_data, auteur=request.user, request=request)
        return Response(_detail_equipement(eq.pk, request), status=status.HTTP_200_OK)

    @extend_schema(summary="Supprimer un engin sans historique", tags=["equipements"])
    def delete(self, request, pk):
        eq = get_object_or_404(EquipementParc, pk=pk)
        supprimer_equipement(eq, auteur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class EquipementMobiliserView(APIView):
    """`POST /api/v1/equipements/<uuid:pk>/mobilisations/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.equipement_mobiliser", "stock.reception_saisir", "stock.bc_emettre"
        ),
    ]

    @extend_schema(
        summary="Affecter un engin sur un chantier",
        tags=["equipements"],
        request=MobilisationCreationSerializer,
    )
    def post(self, request, pk):
        eq = get_object_or_404(EquipementParc, pk=pk)
        ser = MobilisationCreationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        mobiliser_equipement(eq, ser.validated_data, auteur=request.user, request=request)
        return Response(_detail_equipement(eq.pk, request), status=status.HTTP_201_CREATED)


class EquipementCloturerMobilisationView(APIView):
    """`POST /api/v1/equipements/<uuid:pk>/mobilisations/<uuid:mob_id>/cloturer/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.equipement_mobiliser", "stock.reception_saisir", "stock.bc_emettre"
        ),
    ]

    @extend_schema(
        summary="Clôturer l'affectation d'un engin",
        tags=["equipements"],
        request=ClotureMobilisationSerializer,
    )
    def post(self, request, pk, mob_id):
        mob = get_object_or_404(MobilisationEquipement, pk=mob_id, equipement_id=pk)
        ser = ClotureMobilisationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        cloturer_mobilisation(mob, ser.validated_data, auteur=request.user, request=request)
        return Response(_detail_equipement(pk, request), status=status.HTTP_200_OK)


class EquipementInterventionView(APIView):
    """`POST /api/v1/equipements/<uuid:pk>/interventions/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.equipement_maintenance", "stock.reception_saisir", "stock.bc_emettre"
        ),
    ]

    @extend_schema(
        summary="Enregistrer un entretien ou une panne sur un engin",
        tags=["equipements"],
        request=InterventionCreationSerializer,
    )
    def post(self, request, pk):
        eq = get_object_or_404(EquipementParc, pk=pk)
        ser = InterventionCreationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        enregistrer_intervention(eq, ser.validated_data, auteur=request.user, request=request)
        return Response(_detail_equipement(eq.pk, request), status=status.HTTP_201_CREATED)
