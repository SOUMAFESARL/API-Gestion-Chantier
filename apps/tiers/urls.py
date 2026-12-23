"""Routes pour l'application tiers."""

from django.urls import path

from apps.tiers.views import (
    TiersArticleDetailView,
    TiersArticlesListCreateView,
    TiersContratView,
    TiersDetailView,
    TiersHistoriqueAchatsView,
    TiersListCreateView,
)

app_name = "tiers"

urlpatterns = [
    path("tiers/", TiersListCreateView.as_view(), name="tiers-liste-creer"),
    path("tiers/<uuid:pk>/", TiersDetailView.as_view(), name="tiers-detail"),
    path("tiers/<uuid:pk>/contrat/", TiersContratView.as_view(), name="tiers-contrat"),
    path(
        "tiers/<uuid:tiers_id>/articles/",
        TiersArticlesListCreateView.as_view(),
        name="tiers-articles",
    ),
    path(
        "tiers/<uuid:tiers_id>/articles/<uuid:pk>/",
        TiersArticleDetailView.as_view(),
        name="tiers-article-detail",
    ),
    path(
        "tiers/<uuid:tiers_id>/historique-achats/",
        TiersHistoriqueAchatsView.as_view(),
        name="tiers-historique-achats",
    ),
]
