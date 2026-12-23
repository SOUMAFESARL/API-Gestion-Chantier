"""Vues API pour le calendrier d'entreprise (SFD F3 §6 & Erratum E-4).

Routes :
- GET /api/v1/calendrier/ : consultation de la semaine type, jours fériés nationaux et exceptions
- PATCH /api/v1/calendrier/semaine-type/ : modification de la semaine type
- POST /api/v1/calendrier/exceptions/ : création d'une exception
- DELETE /api/v1/calendrier/exceptions/{id}/ : suppression logique d'une exception
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.services import journaliser
from apps.core.droits import APermission
from apps.core.enums import ActionAudit
from apps.core.exceptions import ErreurConflit
from apps.core.ip_restriction import extraire_ip_client
from apps.projets.models.calendrier import (
    CalendrierProjet,
    CycleRotationEquipe,
    ExceptionCalendrier,
    SemaineType,
)
from apps.projets.serializers.calendrier import (
    CalendrierProjetSerializer,
    CalendrierProjetUpdateSerializer,
    CalendrierQuerySerializer,
    CalendrierResponseSerializer,
    CycleRotationEquipeSerializer,
    CycleRotationEquipeUpdateSerializer,
    ExceptionCalendrierCreateSerializer,
    ExceptionCalendrierResponseSerializer,
    SemaineTypeSerializer,
    SemaineTypeUpdateSerializer,
)
from apps.referentiels.models import JourFerie

__all__ = [
    "CalendrierEntrepriseView",
    "EquipeRotationView",
    "ExceptionCalendrierDetailView",
    "ExceptionCalendrierListCreateView",
    "ProjetCalendrierView",
    "SemaineTypeView",
]


class CalendrierEntrepriseView(APIView):
    """`GET /api/v1/calendrier/` — Consultation du calendrier de l'entreprise."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Consulter le calendrier d'entreprise",
        description=(
            "Renvoie la semaine type, les jours fériés nationaux et les exceptions "
            "d'entreprise sur la période demandée (par défaut, l'année civile en cours). "
            "La période ne peut pas dépasser 366 jours."
        ),
        parameters=[
            OpenApiParameter(
                name="debut",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Date de début au format AAAA-MM-JJ "
                    "(par défaut, 1er janvier de l'année en cours)."
                ),
            ),
            OpenApiParameter(
                name="fin",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Date de fin au format AAAA-MM-JJ "
                    "(par défaut, 31 décembre de l'année en cours)."
                ),
            ),
        ],
        responses={
            200: CalendrierResponseSerializer,
            400: OpenApiResponse(description="Période invalide ou supérieure à 366 jours."),
        },
        tags=["calendrier"],
    )
    def get(self, request):
        query_serializer = CalendrierQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        debut = query_serializer.validated_data["debut"]
        fin = query_serializer.validated_data["fin"]

        from apps.entreprises.selectors import entreprise_courante
        from apps.projets.services.calendrier_ouvre import calendrier_entreprise

        entreprise = entreprise_courante()
        pays = (getattr(entreprise, "pays", None) or "CI").strip().upper() or "CI"

        semaine = SemaineType.courante()
        semaine_data = SemaineTypeSerializer(semaine).data

        feries_qs = JourFerie.objects.filter(
            pays=pays,
            date_ferie__gte=debut,
            date_ferie__lte=fin,
        ).order_by("date_ferie")
        feries_nationaux = [
            {"date": jf.date_ferie.isoformat(), "libelle": jf.libelle}
            for jf in feries_qs
        ]
        if not feries_nationaux:
            cal = calendrier_entreprise(debut, fin)
            from apps.referentiels.services.jours_feries_pays import calculer_jours_feries_pays

            if cal.feries:
                libelles = {
                    d: lib
                    for an in range(debut.year, fin.year + 1)
                    for d, lib in calculer_jours_feries_pays(pays, an)
                }
                feries_nationaux = [
                    {"date": d.isoformat(), "libelle": libelles.get(d, "Jour férié")}
                    for d in sorted(cal.feries)
                    if debut <= d <= fin
                ]

        exceptions_qs = ExceptionCalendrier.objects.filter(
            supprime_le__isnull=True,
            date__gte=debut,
            date__lte=fin,
        ).order_by("date")
        exceptions_data = ExceptionCalendrierResponseSerializer(exceptions_qs, many=True).data

        return Response(
            {
                "pays": pays,
                "semaine_type": semaine_data,
                "feries_nationaux": feries_nationaux,
                "exceptions": exceptions_data,
            },
            status=status.HTTP_200_OK,
        )


class SemaineTypeView(APIView):
    """`PATCH /api/v1/calendrier/semaine-type/` — Modification de la semaine type."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        APermission.pour("administration.calendrier_gerer"),
    ]

    @extend_schema(
        summary="Modifier la semaine type de travail",
        description=(
            "Modifie un ou plusieurs des sept jours de la semaine travaillés. "
            "Une semaine sans aucun jour travaillé est refusée (ErreurMetier, 422). "
            "Exige la permission administration.calendrier_gerer (DG, AD)."
        ),
        request=SemaineTypeUpdateSerializer,
        responses={
            200: SemaineTypeSerializer,
            400: OpenApiResponse(description="Données invalides."),
            403: OpenApiResponse(description="Permission non accordée."),
            422: OpenApiResponse(description="Semaine sans aucun jour travaillé."),
        },
        tags=["calendrier"],
    )
    def patch(self, request):
        semaine = SemaineType.courante()
        jours = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
        valeur_avant = {
            **{j: getattr(semaine, j) for j in jours},
            "horaires_travail": semaine.horaires_normalises(),
        }

        serializer = SemaineTypeUpdateSerializer(
            instance=semaine,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)

        for j, v in serializer.validated_data.items():
            setattr(semaine, j, v)
        semaine.save(update_fields=[*serializer.validated_data, "modifie_le"])

        valeurs_apres = {
            **{j: getattr(semaine, j) for j in jours},
            "horaires_travail": semaine.horaires_normalises(),
        }

        appareil = (
            request.headers.get("User-Agent")
            or request.META.get("HTTP_USER_AGENT", "")
            or ""
        )[:255]
        journaliser(
            action=ActionAudit.MODIFICATION,
            type_entite="semaine_type",
            entite_id=semaine.pk,
            utilisateur_id=request.user.pk,
            valeur_avant=valeur_avant,
            valeur_apres=valeurs_apres,
            adresse_ip=extraire_ip_client(request) or None,
            appareil=appareil,
        )

        return Response(SemaineTypeSerializer(semaine).data, status=status.HTTP_200_OK)


class ExceptionCalendrierListCreateView(APIView):
    """`POST /api/v1/calendrier/exceptions/` — Création d'une exception."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        APermission.pour("administration.calendrier_gerer"),
    ]

    @extend_schema(
        summary="Créer une exception de calendrier",
        description=(
            "Crée une exception de calendrier (date précise, jour ouvré ou non, motif). "
            "Une date ayant déjà une exception active est refusée en 409 (ErreurConflit). "
            "Exige la permission administration.calendrier_gerer (DG, AD)."
        ),
        request=ExceptionCalendrierCreateSerializer,
        responses={
            201: ExceptionCalendrierResponseSerializer,
            400: OpenApiResponse(description="Champs manquants ou invalides."),
            403: OpenApiResponse(description="Permission non accordée."),
            409: OpenApiResponse(
                description="Une exception active existe déjà pour cette date."
            ),
        },
        tags=["calendrier"],
    )
    def post(self, request):
        serializer = ExceptionCalendrierCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            with transaction.atomic():
                exception = serializer.save(cree_par=request.user)
        except IntegrityError as exc:
            raise ErreurConflit("Une exception active existe déjà pour cette date.") from exc

        appareil = (
            request.headers.get("User-Agent")
            or request.META.get("HTTP_USER_AGENT", "")
            or ""
        )[:255]
        journaliser(
            action=ActionAudit.CREATION,
            type_entite="exception_calendrier",
            entite_id=exception.pk,
            utilisateur_id=request.user.pk,
            valeur_avant=None,
            valeur_apres={
                "id": str(exception.pk),
                "date": exception.date.isoformat(),
                "ouvre": exception.ouvre,
                "motif": exception.motif,
            },
            adresse_ip=extraire_ip_client(request) or None,
            appareil=appareil,
        )

        return Response(
            ExceptionCalendrierResponseSerializer(exception).data,
            status=status.HTTP_201_CREATED,
        )


class ExceptionCalendrierDetailView(APIView):
    """`DELETE /api/v1/calendrier/exceptions/{id}/` — Suppression logique d'une exception."""

    permission_classes = [
        IsAuthenticated,
        APermission.pour("administration.calendrier_gerer"),
    ]

    @extend_schema(
        summary="Supprimer logiquement une exception de calendrier",
        description=(
            "Supprime logiquement une exception de calendrier. Jamais de suppression physique. "
            "Exige la permission administration.calendrier_gerer (DG, AD)."
        ),
        responses={
            204: None,
            403: OpenApiResponse(description="Permission non accordée."),
            404: OpenApiResponse(description="Exception introuvable ou déjà supprimée."),
        },
        tags=["calendrier"],
    )
    def delete(self, request, pk):
        exception = get_object_or_404(
            ExceptionCalendrier,
            pk=pk,
            supprime_le__isnull=True,
        )

        valeur_avant = {
            "id": str(exception.pk),
            "date": exception.date.isoformat(),
            "ouvre": exception.ouvre,
            "motif": exception.motif,
        }

        exception.delete(utilisateur=request.user)

        appareil = (
            request.headers.get("User-Agent")
            or request.META.get("HTTP_USER_AGENT", "")
            or ""
        )[:255]
        journaliser(
            action=ActionAudit.SUPPRESSION,
            type_entite="exception_calendrier",
            entite_id=exception.pk,
            utilisateur_id=request.user.pk,
            valeur_avant=valeur_avant,
            valeur_apres={"supprime": True},
            adresse_ip=extraire_ip_client(request) or None,
            appareil=appareil,
        )

        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjetCalendrierView(APIView):
    """`GET`/`PUT`/`PATCH /api/v1/projets/{pk}/calendrier/` — calendrier et postes du projet."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        from apps.core.permissions import GardePermissionProjet

        if self.request.method in ("PUT", "PATCH"):
            return [IsAuthenticated(), GardePermissionProjet.pour("projets.planifier")()]
        return [IsAuthenticated(), GardePermissionProjet.pour("projets.lire")()]

    def _projet(self, request, pk):
        from apps.projets.models import Projet

        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        return projet

    @extend_schema(
        summary="Consulter le calendrier d'un projet",
        tags=["calendrier"],
        responses={200: CalendrierProjetSerializer},
    )
    def get(self, request, pk):
        projet = self._projet(request, pk)
        cal_proj = (
            CalendrierProjet.objects.filter(projet=projet, supprime_le__isnull=True).first()
            or CalendrierProjet(projet=projet)
        )
        donnees = CalendrierProjetSerializer(cal_proj).data
        if request.query_params.get("apercu") == "1":
            from apps.projets.services.calendrier_ouvre import calendrier_projet

            query_serializer = CalendrierQuerySerializer(data=request.query_params)
            query_serializer.is_valid(raise_exception=True)
            debut = query_serializer.validated_data["debut"]
            fin = query_serializer.validated_data["fin"]
            cal = calendrier_projet(projet, debut, fin)
            from datetime import timedelta

            jours_ouvres = sum(
                1
                for i in range((fin - debut).days + 1)
                if cal.est_ouvre(debut + timedelta(days=i))
            )
            donnees["apercu"] = {
                "debut": debut.isoformat(),
                "fin": fin.isoformat(),
                "jours_ouvres": jours_ouvres,
            }
        return Response(donnees, status=status.HTTP_200_OK)

    def _sauvegarder(self, request, pk, *, partial: bool):
        projet = self._projet(request, pk)
        cal_proj, _ = CalendrierProjet.objects.get_or_create(projet=projet)
        serializer = CalendrierProjetUpdateSerializer(
            instance=cal_proj, data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)
        for champ, valeur in serializer.validated_data.items():
            setattr(cal_proj, champ, valeur)
        cal_proj.save(update_fields=[*serializer.validated_data.keys(), "modifie_le"])
        return Response(CalendrierProjetSerializer(cal_proj).data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Mettre à jour le calendrier d'un projet",
        request=CalendrierProjetUpdateSerializer,
        tags=["calendrier"],
        responses={200: CalendrierProjetSerializer},
    )
    def put(self, request, pk):
        return self._sauvegarder(request, pk, partial=False)

    @extend_schema(
        summary="Modifier partiellement le calendrier d'un projet",
        request=CalendrierProjetUpdateSerializer,
        tags=["calendrier"],
        responses={200: CalendrierProjetSerializer},
    )
    def patch(self, request, pk):
        return self._sauvegarder(request, pk, partial=True)


class EquipeRotationView(APIView):
    """`GET`/`PUT`/`PATCH /api/v1/projets/{pk}/equipes/{equipe_id}/rotation/`."""

    parser_classes = [JSONParser]

    def get_permissions(self):
        from apps.core.permissions import GardePermissionProjet

        if self.request.method in ("PUT", "PATCH"):
            return [IsAuthenticated(), GardePermissionProjet.pour("projets.gerer_equipes")()]
        return [IsAuthenticated(), GardePermissionProjet.pour("projets.lire")()]

    def _equipe(self, request, pk, equipe_id):
        from apps.projets.models import EquipeChantier, Projet

        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        return get_object_or_404(EquipeChantier, pk=equipe_id, projet=projet)

    @extend_schema(
        summary="Consulter le cycle de rotation d'une équipe",
        tags=["équipes"],
        responses={200: CycleRotationEquipeSerializer},
    )
    def get(self, request, pk, equipe_id):
        equipe = self._equipe(request, pk, equipe_id)
        rotation = (
            CycleRotationEquipe.objects.filter(equipe=equipe, supprime_le__isnull=True).first()
            or CycleRotationEquipe(equipe=equipe)
        )
        return Response(CycleRotationEquipeSerializer(rotation).data, status=status.HTTP_200_OK)

    def _sauvegarder(self, request, pk, equipe_id, *, partial: bool):
        equipe = self._equipe(request, pk, equipe_id)
        rotation, _ = CycleRotationEquipe.objects.get_or_create(equipe=equipe)
        serializer = CycleRotationEquipeUpdateSerializer(
            instance=rotation, data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)
        for champ, valeur in serializer.validated_data.items():
            setattr(rotation, champ, valeur)
        rotation.save(update_fields=[*serializer.validated_data.keys(), "modifie_le"])
        return Response(CycleRotationEquipeSerializer(rotation).data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Définir le cycle de rotation d'une équipe",
        request=CycleRotationEquipeUpdateSerializer,
        tags=["équipes"],
        responses={200: CycleRotationEquipeSerializer},
    )
    def put(self, request, pk, equipe_id):
        return self._sauvegarder(request, pk, equipe_id, partial=False)

    @extend_schema(
        summary="Modifier partiellement le cycle de rotation d'une équipe",
        request=CycleRotationEquipeUpdateSerializer,
        tags=["équipes"],
        responses={200: CycleRotationEquipeSerializer},
    )
    def patch(self, request, pk, equipe_id):
        return self._sauvegarder(request, pk, equipe_id, partial=True)
