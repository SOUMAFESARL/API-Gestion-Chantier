"""Gestion des dérogations Direction au verrou travaux sur marché public (A2)."""

from __future__ import annotations

from django.db import transaction
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from apps.core.enums import ActionAudit, NatureProjet
from apps.core.exceptions import ErreurMetier
from apps.etudes.models import DerogationEtude, DossierEtude
from apps.etudes.services.visas import deposer_justificatif_ged
from apps.ged.models import Document
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture

__all__ = ["LONGUEUR_MIN_MOTIF_DEROGATION", "accorder_derogation_etude"]

LONGUEUR_MIN_MOTIF_DEROGATION = 30


@transaction.atomic
def accorder_derogation_etude(
    dossier: DossierEtude,
    *,
    motif: str,
    accord_moa_fichier=None,
    accord_moa_document_id=None,
    accorde_par,
    request=None,
) -> DerogationEtude:
    """Accorde une dérogation tracée par la Direction avec motif >= 30 car. et accord écrit MOA."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    if dossier.projet.nature_projet != NatureProjet.PUBLIC:
        raise ErreurMetier(
            _("La dérogation au verrou travaux s'applique uniquement aux marchés publics.")
        )

    motif_propre = (motif or "").strip()
    if len(motif_propre) < LONGUEUR_MIN_MOTIF_DEROGATION:
        raise ValidationError(
            {
                "motif": _(
                    "Le motif de dérogation doit contenir au moins "
                    f"{LONGUEUR_MIN_MOTIF_DEROGATION} caractères."
                )
            }
        )

    doc_accord = None
    if accord_moa_fichier is not None:
        doc_accord = deposer_justificatif_ged(
            projet=dossier.projet,
            fichier=accord_moa_fichier,
            nom=f"Accord écrit MOA — Dérogation {dossier.reference}",
            description=(
                "Accord écrit du maître d'ouvrage justifiant la dérogation "
                f"sur {dossier.reference}."
            ),
            auteur=accorde_par,
            request=request,
        )
    elif accord_moa_document_id:
        doc_accord = Document.objects.filter(
            pk=accord_moa_document_id, projet=dossier.projet
        ).first()
        if doc_accord is None:
            raise ValidationError(
                {
                    "accord_moa_document_id": _(
                        "L'accord écrit du MOA sélectionné est introuvable sur ce projet."
                    )
                }
            )
    else:
        raise ValidationError(
            {
                "accord_moa": _(
                    "L'accord écrit du maître d'ouvrage (déposé en GED) est obligatoire."
                )
            }
        )

    derogation = DerogationEtude.objects.create(
        dossier=dossier,
        motif=motif_propre,
        accord_moa_document=doc_accord,
        accorde_par=accorde_par,
        est_active=True,
    )

    from apps.audit.services import journaliser

    journaliser(
        action=ActionAudit.VALIDATION,
        type_entite="DerogationEtude",
        entite_id=derogation.pk,
        utilisateur_id=getattr(accorde_par, "pk", None),
        valeur_apres={
            "projet_id": str(dossier.projet_id),
            "dossier_id": str(dossier.pk),
            "reference": dossier.reference,
            "motif": motif_propre,
            "accord_moa_document_id": str(doc_accord.pk),
        },
    )
    return derogation
