"""Les anciennes URL /rapports/ restent disponibles sans changement de contrat."""

from django.urls import path

from apps.chantier.views.journal import (
    JournalAlertesView,
    JournalApprouverView,
    JournalDraftView,
    JournalHorsLigneView,
    JournalNotificationsView,
    JournalPreparationView,
    JournalRapportDetailView,
    JournalRapportPdfView,
    JournalRapportsView,
    JournalRejeterView,
    JournalRelancerView,
    JournalSoumettreView,
    JournalSynchroniserView,
    JournalValiderView,
    JournalVerificationConflitsView,
    JournalView,
)
from apps.chantier.views.synthese import (
    SyntheseApprouverView,
    SynthesePdfView,
    SyntheseRedactionView,
    SyntheseRejeterView,
    SyntheseSoumettreView,
    SyntheseSuiviView,
    SyntheseView,
)

app_name = "journal_chantier"
urlpatterns = [
    path("syntheses/", SyntheseView.as_view(), name="synthese"),
    path("syntheses/pdf/", SynthesePdfView.as_view(), name="synthese-pdf"),
    path("syntheses/suivi/", SyntheseSuiviView.as_view(), name="synthese-suivi"),
    path("syntheses/redaction/", SyntheseRedactionView.as_view(), name="synthese-redaction"),
    path("syntheses/soumettre/", SyntheseSoumettreView.as_view(), name="synthese-soumettre"),
    path(
        "syntheses/<uuid:pk>/approuver/",
        SyntheseApprouverView.as_view(),
        name="synthese-approuver",
    ),
    path("syntheses/<uuid:pk>/rejeter/", SyntheseRejeterView.as_view(), name="synthese-rejeter"),
    path("alertes/", JournalNotificationsView.as_view(), name="notifications"),
    path("journal/", JournalView.as_view(), name="journal"),
    path("journal/<str:identifiant>/relancer/", JournalRelancerView.as_view(), name="relancer"),
    path("rapports/", JournalRapportsView.as_view(), name="rapports"),
    path("rapports/preparation/", JournalPreparationView.as_view(), name="preparation"),
    path("rapports/hors-ligne/", JournalHorsLigneView.as_view(), name="hors-ligne"),
    path("rapports/synchroniser/", JournalSynchroniserView.as_view(), name="synchroniser"),
    path(
        "rapports/verifier-conflits/",
        JournalVerificationConflitsView.as_view(),
        name="verifier-conflits",
    ),
    path("rapports/<uuid:pk>/", JournalRapportDetailView.as_view(), name="detail"),
    path("rapports/<uuid:pk>/pdf/", JournalRapportPdfView.as_view(), name="pdf"),
    path("rapports/<uuid:pk>/draft/", JournalDraftView.as_view(), name="draft"),
    path("rapports/<uuid:pk>/soumettre/", JournalSoumettreView.as_view(), name="soumettre"),
    path("rapports/<uuid:pk>/valider/", JournalValiderView.as_view(), name="valider"),
    path("rapports/<uuid:pk>/approuver/", JournalApprouverView.as_view(), name="approuver"),
    path("rapports/<uuid:pk>/rejeter/", JournalRejeterView.as_view(), name="rejeter"),
    path("rapports/<uuid:pk>/alertes/", JournalAlertesView.as_view(), name="alertes"),
]
