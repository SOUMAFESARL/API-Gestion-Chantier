"""Selectors du module « ged »."""

from apps.ged.selectors.documents import (
    TRIS_DOCUMENTS_GED,
    calculer_statistiques_ged,
    extraire_liaison_principale,
    extraire_version_active,
    origine_document,
    queryset_documents_base,
    queryset_documents_visibles,
    sous_type_source_f1,
    trier_documents_queryset,
)
from apps.ged.selectors.historique import (
    lister_historique_document,
    lister_historique_global_ged,
)
from apps.ged.selectors.stockage import (
    calculer_usage_stockage_entreprise,
    verifier_quota_stockage_avant_depot,
)

__all__ = [
    "TRIS_DOCUMENTS_GED",
    "calculer_statistiques_ged",
    "calculer_usage_stockage_entreprise",
    "extraire_liaison_principale",
    "extraire_version_active",
    "lister_historique_document",
    "lister_historique_global_ged",
    "origine_document",
    "queryset_documents_base",
    "queryset_documents_visibles",
    "sous_type_source_f1",
    "trier_documents_queryset",
    "verifier_quota_stockage_avant_depot",
]
