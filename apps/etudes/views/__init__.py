"""Views du module « etudes »."""

from apps.etudes.views.dossiers import (
    DossierEtudeDerogationView,
    DossierEtudeDetailView,
    DossierEtudeVersionView,
    DossierEtudeVisaView,
    ProjetDossiersEtudesView,
    ProjetVerrouEtudesView,
)

__all__ = [
    "DossierEtudeDerogationView",
    "DossierEtudeDetailView",
    "DossierEtudeVersionView",
    "DossierEtudeVisaView",
    "ProjetDossiersEtudesView",
    "ProjetVerrouEtudesView",
]
