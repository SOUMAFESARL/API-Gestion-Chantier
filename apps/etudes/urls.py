"""Routage REST du module Études techniques et Visas (A2)."""

from django.urls import path

from apps.etudes.views import (
    DossierEtudeDerogationRevoquerView,
    DossierEtudeDerogationView,
    DossierEtudeDetailView,
    DossierEtudeFichierView,
    DossierEtudeLeverReservesView,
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
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/lever-reserves/",
        DossierEtudeLeverReservesView.as_view(),
        name="projet-etude-lever-reserves",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/deroger/",
        DossierEtudeDerogationView.as_view(),
        name="projet-etude-deroger",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/derogations/<uuid:derogation_id>/revoquer/",
        DossierEtudeDerogationRevoquerView.as_view(),
        name="projet-etude-derogation-revoquer",
    ),
    path(
        "projets/<uuid:projet_id>/etudes/<uuid:pk>/fichiers/<uuid:document_id>/",
        DossierEtudeFichierView.as_view(),
        name="projet-etude-fichier",
    ),
]
