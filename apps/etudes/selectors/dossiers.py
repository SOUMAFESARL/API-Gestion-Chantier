"""Selectors du module « etudes » (zéro N+1)."""

from __future__ import annotations

from typing import Any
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
        "elements_travaux_verrouilles",
        "document_courant__versions",
        "justificatif_moa_document__versions",
        "visas__justificatif_document__versions",
        "visas__auteur_utilisateur",
        "visas__enregistre_par",
        "derogations__accorde_par",
        "derogations__cloturee_par",
        "derogations__accord_moa_document__versions",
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


def documents_bpe_par_dossier(dossiers_ids: list[UUID]) -> dict[str, dict[str, Any]]:
    """Charge en une requête la map `{dossier_etude_id: {id, nom, nom_fichier, mime_type}}`."""
    if not dossiers_ids:
        return {}
    liaisons = (
        LiaisonDocument.objects.filter(
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id__in=dossiers_ids,
            document__supprime_le__isnull=True,
        )
        .select_related("document")
        .prefetch_related("document__versions")
    )
    resultat: dict[str, dict[str, Any]] = {}
    for liaison in liaisons:
        doc = liaison.document
        versions = list(doc.versions.all())
        active = next((v for v in versions if v.est_active), versions[0] if versions else None)
        resultat[str(liaison.objet_id)] = {
            "id": str(doc.pk),
            "nom": doc.nom,
            "nom_fichier": active.nom_fichier_affiche if active else doc.nom,
            "mime_type": active.mime_type if active else "",
        }
    return resultat
