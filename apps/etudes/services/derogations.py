"""Gestion des dérogations Direction au verrou travaux sur marché public (A2)."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from apps.core.enums import ActionAudit, NatureProjet
from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.etudes.models import DerogationEtude, DossierEtude, PieceEtude
from apps.etudes.services.notifications import notifier_derogation_etude
from apps.etudes.services.verrou import STATUTS_ETUDE_VALIDES
from apps.etudes.services.visas import (
    deposer_justificatif_ged,
    fusionner_fichiers_etude,
    nom_piece_etude_ged,
)
from apps.ged.models import Document
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture

__all__ = [
    "LONGUEUR_MIN_MOTIF_DEROGATION",
    "LONGUEUR_MIN_MOTIF_REVOCATION",
    "accorder_derogation_etude",
    "cloturer_derogations_sur_bpe",
    "revoquer_derogation_etude",
]

LONGUEUR_MIN_MOTIF_DEROGATION = 30
LONGUEUR_MIN_MOTIF_REVOCATION = 10


@transaction.atomic
def accorder_derogation_etude(
    dossier: DossierEtude,
    *,
    motif: str,
    accord_moa_fichier=None,
    accords_moa_fichiers=None,
    accord_moa_document_id=None,
    accorde_par,
    request=None,
) -> DerogationEtude:
    """Accorde une dérogation tracée Direction (motif >= 30 car. et accord(s) écrit(s) MOA)."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)
    if dossier.projet.nature_projet != NatureProjet.PUBLIC:
        raise ErreurMetier(
            _("La dérogation au verrou travaux s'applique uniquement aux marchés publics.")
        )
    if dossier.statut in STATUTS_ETUDE_VALIDES:
        raise ErreurMetier(
            _("Ce dossier d'étude est déjà validé : aucune dérogation n'est nécessaire.")
        )
    if dossier.derogations.filter(est_active=True).exists():
        raise ErreurConflit(
            _("Une dérogation travaux active existe déjà sur ce dossier d'étude.")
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

    liste_accords = fusionner_fichiers_etude(
        fichier=accord_moa_fichier,
        fichiers=accords_moa_fichiers,
        champ="accords_moa_fichiers",
    )
    docs_accords: list[Document] = []
    if liste_accords:
        multiple = len(liste_accords) > 1
        for f_acc in liste_accords:
            docs_accords.append(
                deposer_justificatif_ged(
                    projet=dossier.projet,
                    fichier=f_acc,
                    nom=nom_piece_etude_ged(
                        f"Accord écrit MOA — Dérogation {dossier.reference}",
                        f_acc,
                        multiple=multiple,
                    ),
                    description=(
                        "Accord écrit du maître d'ouvrage justifiant la dérogation "
                        f"sur {dossier.reference}."
                    ),
                    auteur=accorde_par,
                    request=request,
                )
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
        docs_accords.append(doc_accord)
    else:
        raise ValidationError(
            {
                "accord_moa": _(
                    "L'accord écrit du maître d'ouvrage (déposé en GED) est obligatoire."
                )
            }
        )

    doc_principal = docs_accords[0]
    derogation = DerogationEtude.objects.create(
        dossier=dossier,
        motif=motif_propre,
        accord_moa_document=doc_principal,
        accorde_par=accorde_par,
        est_active=True,
    )
    for ordre, doc in enumerate(docs_accords):
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.ACCORD_DEROGATION,
            numero_version=max(1, dossier.numero_version_courante or 1),
            ordre=ordre,
            document=doc,
            derogation=derogation,
            cree_par=accorde_par,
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
            "accord_moa_document_id": str(doc_principal.pk),
            "nb_accords_moa": len(docs_accords),
        },
    )
    notifier_derogation_etude(
        dossier, revoquee=False, motif=motif_propre, auteur=accorde_par
    )
    return derogation


@transaction.atomic
def cloturer_derogations_sur_bpe(dossier: DossierEtude, *, auteur=None) -> int:
    """Clôture automatiquement les dérogations actives lors de l'obtention du BPE définitif."""
    actives = list(dossier.derogations.select_for_update().filter(est_active=True))
    if not actives:
        return 0
    maintenant = timezone.now()
    motif_auto = (
        "Clôturée automatiquement suite à la validation finale Bon pour exécution (BPE)."
    )
    for der in actives:
        der.est_active = False
        der.est_revoquee = False
        der.cloturee_le = maintenant
        der.cloturee_par = auteur
        der.motif_cloture = motif_auto
        der.save(
            update_fields=[
                "est_active",
                "est_revoquee",
                "cloturee_le",
                "cloturee_par",
                "motif_cloture",
                "modifie_le",
            ]
        )

    from apps.audit.services import journaliser

    journaliser(
        action=ActionAudit.MODIFICATION,
        type_entite="DossierEtude",
        entite_id=dossier.pk,
        utilisateur_id=getattr(auteur, "pk", None),
        valeur_apres={
            "evenement": "cloture_auto_derogations_bpe",
            "projet_id": str(dossier.projet_id),
            "reference": dossier.reference,
            "derogations_cloturees": [str(d.pk) for d in actives],
        },
    )
    return len(actives)


@transaction.atomic
def revoquer_derogation_etude(
    derogation: DerogationEtude,
    *,
    motif: str,
    revoquee_par,
) -> DerogationEtude:
    """Révoque une dérogation travaux active par décision tracée de la Direction."""
    verifier_statut_projet_pour_ecriture(derogation.dossier.projet)
    derogation = (
        DerogationEtude.objects.select_for_update()
        .select_related("dossier", "dossier__projet")
        .get(pk=derogation.pk)
    )
    if not derogation.est_active:
        raise ErreurMetier(_("Cette dérogation est déjà clôturée ou révoquée."))

    motif_propre = (motif or "").strip()
    if len(motif_propre) < LONGUEUR_MIN_MOTIF_REVOCATION:
        raise ValidationError(
            {
                "motif": _(
                    "Le motif de révocation doit contenir au moins "
                    f"{LONGUEUR_MIN_MOTIF_REVOCATION} caractères."
                )
            }
        )

    derogation.est_active = False
    derogation.est_revoquee = True
    derogation.cloturee_le = timezone.now()
    derogation.cloturee_par = revoquee_par
    derogation.motif_cloture = motif_propre
    derogation.save(
        update_fields=[
            "est_active",
            "est_revoquee",
            "cloturee_le",
            "cloturee_par",
            "motif_cloture",
            "modifie_le",
        ]
    )

    from apps.audit.services import journaliser

    journaliser(
        action=ActionAudit.MODIFICATION,
        type_entite="DerogationEtude",
        entite_id=derogation.pk,
        utilisateur_id=getattr(revoquee_par, "pk", None),
        valeur_apres={
            "evenement": "revocation_derogation",
            "projet_id": str(derogation.dossier.projet_id),
            "dossier_id": str(derogation.dossier_id),
            "reference": derogation.dossier.reference,
            "motif_cloture": motif_propre,
        },
    )
    notifier_derogation_etude(
        derogation.dossier,
        revoquee=True,
        motif=motif_propre,
        auteur=revoquee_par,
    )
    return derogation
