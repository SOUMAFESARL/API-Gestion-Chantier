"""Routage REST du module Études techniques et Visas (A2)."""

from django.urls import path

from apps.etudes.views import (
    DossierEtudeDerogationView,
    DossierEtudeDetailView,
    DossierEtudeVersionView,
    DossierEtudeVisaView,
    ProjetDossiersEtudesView,
    ProjetVerrouEtudesView,
)

app_name = "etudes"

urlpatterns = [
    path(
        "projets/<uuid:projet_id>/etudes/",
        ProjetDossiersEtudesView.as_view(),
        name="projet-etudes-liste",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/verrou/",
        ProjetVerrouEtudesView.as_view(),
        name="projet-etudes-verrou",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/",
        DossierEtudeDetailView.as_view(),
        name="projet-etude-detail",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/versions/",
        DossierEtudeVersionView.as_view(),
        name="projet-etude-versions",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/visas/",
        DossierEtudeVisaView.as_view(),
        name="projet-etude-visas",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/deroger/",
        DossierEtudeDerogationView.as_view(),
        name="projet-etude-deroger",
    ),
]
