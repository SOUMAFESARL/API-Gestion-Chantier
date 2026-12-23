"""Selectors du module « etudes » (zéro N+1)."""

from __future__ import annotations

from uuid import UUID

from apps.core.enums import TypeSourceLiaison
from apps.etudes.models import DossierEtude
from apps.ged.models import LiaisonDocument

__all__ = [
    "documents_bpe_par_dossier",
    "lister_dossiers_etudes",
    "obtenir_dossier_etude",
]


def _queryset_dossiers_base():
    return DossierEtude.objects.select_related(
        "projet",
        "tiers_bet",
        "document_courant",
        "justificatif_moa_document",
    ).prefetch_related(
        "elements",
        "document_courant__versions",
        "visas__justificatif_document",
        "visas__auteur_utilisateur",
        "visas__enregistre_par",
        "derogations__accorde_par",
        "derogations__accord_moa_document",
    )


def lister_dossiers_etudes(projet, *, statut: str | None = None, etape: str | None = None):
    """Retourne les dossiers d'étude d'un projet avec toutes leurs relations préchargées."""
    qs = _queryset_dossiers_base().filter(projet=projet)
    if statut:
        qs = qs.filter(statut=statut.strip().upper())
    if etape:
        qs = qs.filter(etape_courante=etape.strip().upper())
    return list(qs)


def obtenir_dossier_etude(projet, dossier_id) -> DossierEtude | None:
    return _queryset_dossiers_base().filter(projet=projet, pk=dossier_id).first()


def documents_bpe_par_dossier(dossiers_ids: list[UUID]) -> dict[str, str]:
    """Charge en une requête la map `{dossier_etude_id: document_bpe_ged_id}`."""
    if not dossiers_ids:
        return {}
    liaisons = LiaisonDocument.objects.filter(
        type_source=TypeSourceLiaison.ETUDE_BPE,
        objet_id__in=dossiers_ids,
        document__supprime_le__isnull=True,
    ).values_list("objet_id", "document_id")
    return {str(objet_id): str(doc_id) for objet_id, doc_id in liaisons}
