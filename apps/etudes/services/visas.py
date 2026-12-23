"""Gestion des visas d'études (Normalisation → MOE), épinglage BPE en GED et clôture des tâches."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from django.core.files.base import File
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from apps.core.enums import (
    ActionAudit,
    AvisVisaEtude,
    CategorieDocument,
    EtapeEtude,
    NatureProjet,
    StatutDossierEtude,
    TypeSourceLiaison,
)
from apps.core.exceptions import ErreurMetier
from apps.etudes.models import DossierEtude, VisaEtude
from apps.ged.models import Document, LiaisonDocument
from apps.ged.services.documents import ajouter_version, deposer_document
from apps.projets.models import Element, ModeMesure
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture
from apps.projets.services.sante_declencheur import declencher_recalcul_sante

__all__ = [
    "cloturer_elements_etude",
    "deposer_justificatif_ged",
    "enregistrer_visa_etude",
    "epingler_plan_bpe_ged",
]


def _tracer(action: str, dossier: DossierEtude, utilisateur, details: dict) -> None:
    from apps.audit.services import journaliser

    journaliser(
        action=action,
        type_entite="DossierEtude",
        entite_id=dossier.pk,
        utilisateur_id=getattr(utilisateur, "pk", None),
        valeur_apres={
            "projet_id": str(dossier.projet_id),
            "reference": dossier.reference,
            **details,
        },
    )


def deposer_justificatif_ged(
    *,
    projet,
    fichier,
    nom: str,
    description: str,
    auteur,
    request=None,
) -> Document:
    """Archive une pièce justificative (PV de visa, accord MOA) en GED `ETUDES_VISAS`."""
    document, _version = deposer_document(
        projet=projet,
        categorie=CategorieDocument.ETUDES_VISAS,
        nom=nom[:255],
        fichier=fichier,
        createur=auteur,
        description=description[:1000],
        request=request,
    )
    document.est_automatique = True
    document.save(update_fields=["est_automatique", "modifie_le"])
    return document


def _resoudre_document_justificatif(
    *,
    dossier: DossierEtude,
    fichier=None,
    document_id=None,
    nom: str,
    description: str,
    auteur,
    request=None,
) -> Document | None:
    if fichier is not None:
        return deposer_justificatif_ged(
            projet=dossier.projet,
            fichier=fichier,
            nom=nom,
            description=description,
            auteur=auteur,
            request=request,
        )
    if document_id:
        doc = Document.objects.filter(pk=document_id, projet=dossier.projet).first()
        if doc is None:
            raise ValidationError(
                {
                    "justificatif_document_id": _(
                        "Le document justificatif est introuvable sur ce projet."
                    )
                }
            )
        return doc
    return None


def _desepingler_bpe_existant(dossier: DossierEtude) -> None:
    """Retire `est_reference` des anciens plans BPE lorsqu'une nouvelle révision arrive."""
    liaisons = LiaisonDocument.objects.filter(
        type_source=TypeSourceLiaison.ETUDE_BPE,
        objet_id=dossier.pk,
    ).select_related("document")
    for liaison in liaisons:
        doc = liaison.document
        if doc.est_reference:
            doc.est_reference = False
            doc.save(update_fields=["est_reference", "modifie_le"])


@transaction.atomic
def epingler_plan_bpe_ged(dossier: DossierEtude, *, auteur, request=None) -> Document | None:
    """Épingle automatiquement la version validée « Bon pour exécution » dans GED `PLANS`."""
    source_doc = dossier.document_courant or dossier.justificatif_moa_document
    if source_doc is None:
        return None
    version_source = source_doc.derniere_version
    if version_source is None or not version_source.fichier:
        return None

    nom_bpe = f"{dossier.reference} — {dossier.titre} (BPE)"[:255]
    commentaire = (
        f"Plan validé Bon pour exécution (version v{dossier.numero_version_courante}, "
        f"dossier {dossier.reference})."
    )
    description = (
        f"Document de référence épinglé automatiquement depuis le dossier d'étude "
        f"{dossier.reference} (source GED : {source_doc.pk})."
    )
    premier_element = dossier.elements.filter(est_actif=True).first()
    nom_fichier = (
        version_source.nom_fichier_affiche
        or Path(version_source.fichier.name).name
        or f"{dossier.reference}.pdf"
    )

    liaison_existante = (
        LiaisonDocument.objects.filter(
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id=dossier.pk,
        )
        .select_related("document")
        .first()
    )

    with version_source.fichier.open("rb") as flux:
        fichier_copie = File(flux, name=nom_fichier)
        if liaison_existante is not None and liaison_existante.document.supprime_le is None:
            doc_bpe = liaison_existante.document
            ajouter_version(
                document=doc_bpe,
                fichier=fichier_copie,
                auteur=auteur,
                commentaire=commentaire,
                est_reference=True,
                est_appel_systeme=True,
                exiger_commentaire=False,
                request=request,
            )
            doc_bpe.nom = nom_bpe
            doc_bpe.description = description
            doc_bpe.est_reference = True
            doc_bpe.save(update_fields=["nom", "description", "est_reference", "modifie_le"])
            return doc_bpe

        doc_bpe, _version_bpe = deposer_document(
            projet=dossier.projet,
            categorie=CategorieDocument.PLANS,
            nom=nom_bpe,
            fichier=fichier_copie,
            createur=auteur,
            description=description,
            commentaire=commentaire,
            element_id=premier_element.pk if premier_element else None,
            est_reference=True,
            request=request,
        )
        doc_bpe.est_automatique = True
        doc_bpe.save(update_fields=["est_automatique", "modifie_le"])
        LiaisonDocument.objects.create(
            document=doc_bpe,
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id=dossier.pk,
        )
        return doc_bpe


@transaction.atomic
def cloturer_elements_etude(dossier: DossierEtude, *, date_cloture: date) -> None:
    """Clôture à 100 % les tâches d'étude liées à la `date_decision` de validation BPE."""
    elements = list(
        dossier.elements.filter(est_actif=True, nature="ETUDE")
    )
    if not elements:
        return
    date_debut_defaut = dossier.depose_le.date() if dossier.depose_le else date_cloture
    for el in elements:
        champs = ["cloture", "date_fin_reelle", "date_debut_reelle", "modifie_le"]
        el.cloture = True
        el.date_fin_reelle = date_cloture
        if el.date_debut_reelle is None:
            el.date_debut_reelle = min(date_debut_defaut, date_cloture)
        if el.mode_mesure == ModeMesure.POURCENTAGE:
            el.pourcentage_declare = Decimal("100.00")
            champs.append("pourcentage_declare")
        elif el.mode_mesure == ModeMesure.QUANTITE and el.quantite_prevue is not None:
            el.quantite_realisee = el.quantite_prevue
            champs.append("quantite_realisee")
        elif el.mode_mesure == ModeMesure.JALON:
            el.jalon_atteint = True
            champs.append("jalon_atteint")
        Element.objects.filter(pk=el.pk).update(
            **{c: getattr(el, c) for c in champs if c != "modifie_le"}
        )
    declencher_recalcul_sante(
        projet_id=dossier.projet_id,
        declencheur_type="VALIDATION_ETUDE_BPE",
        declencheur_id=dossier.pk,
    )


@transaction.atomic
def enregistrer_visa_etude(
    dossier: DossierEtude,
    *,
    etape: str,
    avis: str,
    date_decision: date,
    commentaire: str = "",
    justificatif_fichier=None,
    justificatif_document_id=None,
    auteur_nom: str = "",
    est_visa_tiers: bool = False,
    auteur_utilisateur=None,
    enregistre_par=None,
    request=None,
) -> VisaEtude:
    """Enregistre un visa `VSO`, `VAO` ou `REFUSE` et fait avancer le circuit séquentiel."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)

    if dossier.statut != StatutDossierEtude.EN_COURS_VISAS or dossier.document_courant_id is None:
        raise ErreurMetier(
            _(
                "Un visa ne peut être enregistré que sur un dossier déposé "
                "et en cours d'examen."
            )
        )

    if etape != dossier.etape_courante:
        raise ErreurMetier(
            _(
                "L'étape demandée ne correspond pas à l'étape active du circuit "
                f"(étape attendue : {dossier.get_etape_courante_display()})."
            )
        )

    aujourd_hui = timezone.localdate()
    if date_decision > aujourd_hui:
        raise ValidationError(
            {"date_decision": _("La date officielle de décision ne peut pas être dans le futur.")}
        )
    if dossier.depose_le is not None:
        date_depot = timezone.localdate(dossier.depose_le)
        if date_decision < date_depot:
            raise ValidationError(
                {
                    "date_decision": _(
                        "La date officielle de décision ne peut pas précéder la date de dépôt "
                        f"de la version courante ({date_depot.isoformat()})."
                    )
                }
            )

    est_public = dossier.projet.nature_projet == NatureProjet.PUBLIC
    justificatif_doc = _resoudre_document_justificatif(
        dossier=dossier,
        fichier=justificatif_fichier,
        document_id=justificatif_document_id,
        nom=f"Justificatif visa {etape} — {dossier.reference} v{dossier.numero_version_courante}",
        description=(
            f"Pièce justificative d'approbation ({etape} / {avis}) pour {dossier.reference}."
        ),
        auteur=enregistre_par,
        request=request,
    )
    if est_public and justificatif_doc is None:
        raise ValidationError(
            {
                "justificatif": _(
                    "Sur un marché public, une pièce justificative d'approbation "
                    "est obligatoire pour enregistrer un visa."
                )
            }
        )

    nom_signataire = (auteur_nom or "").strip()
    if not nom_signataire and enregistre_par is not None and not est_visa_tiers:
        nom_signataire = (
            f"{getattr(enregistre_par, 'prenom', '')} {getattr(enregistre_par, 'nom', '')}".strip()
            or getattr(enregistre_par, "email", "")
        )

    visa = VisaEtude.objects.create(
        dossier=dossier,
        numero_version=dossier.numero_version_courante,
        etape=etape,
        avis=avis,
        date_decision=date_decision,
        commentaire=(commentaire or "").strip(),
        justificatif_document=justificatif_doc,
        auteur_utilisateur=None if est_visa_tiers else (auteur_utilisateur or enregistre_par),
        auteur_nom=nom_signataire[:200],
        enregistre_par=enregistre_par,
    )

    # Machine à états selon arbitrage A2 : VSO et VAO font avancer ; seul REFUSE renvoie en reprise.
    if avis == AvisVisaEtude.REFUSE:
        dossier.statut = StatutDossierEtude.A_REPRENDRE
        dossier.etape_courante = EtapeEtude.DEPOT_BET
        dossier.date_validation_finale = None
        dossier.save(
            update_fields=["statut", "etape_courante", "date_validation_finale", "modifie_le"]
        )
    elif etape == EtapeEtude.NORMALISATION:
        dossier.etape_courante = EtapeEtude.MOE
        dossier.statut = StatutDossierEtude.EN_COURS_VISAS
        dossier.save(update_fields=["statut", "etape_courante", "modifie_le"])
    elif etape == EtapeEtude.MOE:
        dossier.etape_courante = EtapeEtude.VALIDEE
        dossier.statut = StatutDossierEtude.VALIDEE_BPE
        dossier.date_validation_finale = date_decision
        dossier.save(
            update_fields=["statut", "etape_courante", "date_validation_finale", "modifie_le"]
        )
        epingler_plan_bpe_ged(dossier, auteur=enregistre_par, request=request)
        cloturer_elements_etude(dossier, date_cloture=date_decision)

    _tracer(
        ActionAudit.VALIDATION if avis != AvisVisaEtude.REFUSE else ActionAudit.MODIFICATION,
        dossier,
        enregistre_par,
        {
            "visa_id": str(visa.pk),
            "etape": etape,
            "avis": avis,
            "numero_version": dossier.numero_version_courante,
            "date_decision": date_decision.isoformat(),
            "statut_apres": dossier.statut,
        },
    )
    return visa
