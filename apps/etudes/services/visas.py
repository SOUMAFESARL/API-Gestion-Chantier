"""Gestion des visas d'études (Normalisation → MOE), levée VAO, épinglage BPE et tâches."""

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
    NatureElement,
    NatureProjet,
    StatutActivite,
    StatutDossierEtude,
    TypeSourceLiaison,
)
from apps.core.exceptions import ErreurMetier
from apps.etudes.models import DossierEtude, PieceEtude, VisaEtude
from apps.etudes.services.notifications import (
    notifier_etape_moe,
    notifier_refus_etude,
    notifier_reserves_vao,
    notifier_validation_bpe,
)
from apps.ged.models import Document, LiaisonDocument
from apps.ged.services.documents import ajouter_version, deposer_document
from apps.projets.models import Element, ModeMesure
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture

__all__ = [
    "MAX_FICHIERS_DEPOT_ETUDE",
    "cloturer_elements_etude",
    "deposer_justificatif_ged",
    "enregistrer_visa_etude",
    "epingler_plan_bpe_ged",
    "fusionner_fichiers_etude",
    "lever_reserves_etude",
    "nom_piece_etude_ged",
    "rouvrir_elements_etude",
]

MAX_FICHIERS_DEPOT_ETUDE = 20


def fusionner_fichiers_etude(
    *,
    fichier=None,
    fichiers=None,
    champ: str = "fichiers",
) -> list:
    """Fusionne un éventuel champ fichier unique et une liste de fichiers (plafond 20)."""
    liste = [f for f in (fichiers or []) if f is not None]
    if fichier is not None and fichier not in liste:
        liste.insert(0, fichier)
    if len(liste) > MAX_FICHIERS_DEPOT_ETUDE:
        raise ValidationError(
            {
                champ: _(
                    "Vous pouvez joindre au maximum "
                    f"{MAX_FICHIERS_DEPOT_ETUDE} fichiers à la fois."
                )
            }
        )
    return liste


def nom_piece_etude_ged(prefixe: str, fichier, *, multiple: bool) -> str:
    """Construit un titre lisible en GED pour une pièce (suffixe du nom de fichier si multiple)."""
    base = prefixe.strip()
    if not multiple:
        return base[:255]
    nom_brut = getattr(fichier, "name", "") or ""
    stem = Path(nom_brut).stem.strip() or nom_brut.strip()
    if not stem:
        return base[:255]
    return f"{base} — {stem}"[:255]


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
    """Archive une pièce justificative (PV de visa, levée de réserves, accord MOA) en GED."""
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


def _resoudre_documents_justificatifs(
    *,
    dossier: DossierEtude,
    fichier=None,
    fichiers=None,
    document_id=None,
    nom: str,
    description: str,
    auteur,
    request=None,
    champ: str = "justificatifs_fichiers",
) -> list[Document]:
    liste_fichiers = fusionner_fichiers_etude(
        fichier=fichier,
        fichiers=fichiers,
        champ=champ,
    )
    if liste_fichiers:
        multiple = len(liste_fichiers) > 1
        return [
            deposer_justificatif_ged(
                projet=dossier.projet,
                fichier=f,
                nom=nom_piece_etude_ged(nom, f, multiple=multiple),
                description=description,
                auteur=auteur,
                request=request,
            )
            for f in liste_fichiers
        ]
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
        return [doc]
    return []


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


def _sources_bpe_du_dossier(dossier: DossierEtude) -> list[tuple[Document, object]]:
    """Retourne les couples `(document, version)` de la version courante à épingler en BPE."""
    pieces_livrables = list(
        PieceEtude.objects.filter(
            dossier=dossier,
            role=PieceEtude.RolePiece.LIVRABLE,
            numero_version=dossier.numero_version_courante,
        )
        .select_related("document", "version_document")
        .order_by("ordre", "cree_le")
    )
    if not pieces_livrables:
        pieces_livrables = list(
            PieceEtude.objects.filter(
                dossier=dossier,
                role=PieceEtude.RolePiece.JUSTIFICATIF_MOA,
            )
            .select_related("document", "version_document")
            .order_by("ordre", "cree_le")
        )

    sources: list[tuple[Document, object]] = []
    vus: set = set()
    for piece in pieces_livrables:
        doc = piece.document
        if doc is None or doc.supprime_le is not None or doc.pk in vus:
            continue
        ver = piece.version_document or doc.derniere_version
        if ver is not None and ver.fichier:
            sources.append((doc, ver))
            vus.add(doc.pk)

    if sources:
        return sources

    source_doc = dossier.document_courant or dossier.justificatif_moa_document
    if source_doc is not None and source_doc.supprime_le is None:
        ver = source_doc.derniere_version
        if ver is not None and ver.fichier:
            return [(source_doc, ver)]
    return []


@transaction.atomic
def epingler_plan_bpe_ged(dossier: DossierEtude, *, auteur, request=None) -> list[Document]:
    """Épingle automatiquement toutes les pièces de la version validée BPE dans GED `PLANS`."""
    sources = _sources_bpe_du_dossier(dossier)
    if not sources:
        return []

    _desepingler_bpe_existant(dossier)

    liaisons_existantes = list(
        LiaisonDocument.objects.filter(
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id=dossier.pk,
            document__supprime_le__isnull=True,
        ).select_related("document")
    )
    premier_element = dossier.elements.filter(est_actif=True).first()
    commentaire = (
        f"Plan validé Bon pour exécution (version v{dossier.numero_version_courante}, "
        f"dossier {dossier.reference})."
    )
    multiple = len(sources) > 1
    epingles: list[Document] = []

    for source_doc, version_source in sources:
        nom_fichier = (
            version_source.nom_fichier_affiche
            or Path(version_source.fichier.name).name
            or f"{dossier.reference}.pdf"
        )
        if multiple:
            stem = Path(nom_fichier).stem.strip() or source_doc.nom
            nom_bpe = f"{dossier.reference} — {stem} (BPE)"[:255]
        else:
            nom_bpe = f"{dossier.reference} — {dossier.titre} (BPE)"[:255]
        description = (
            f"Document de référence épinglé automatiquement depuis le dossier d'étude "
            f"{dossier.reference} (source GED : {source_doc.pk})."
        )

        with version_source.fichier.open("rb") as flux:
            fichier_copie = File(flux, name=nom_fichier)
            if not multiple and len(liaisons_existantes) == 1:
                doc_bpe = liaisons_existantes[0].document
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
                epingles.append(doc_bpe)
                continue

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
            LiaisonDocument.objects.get_or_create(
                document=doc_bpe,
                type_source=TypeSourceLiaison.ETUDE_BPE,
                objet_id=dossier.pk,
            )
            epingles.append(doc_bpe)

    return epingles


def _feuilles_etudes_du_dossier(dossier: DossierEtude) -> list[Element]:
    """Résout les tâches d'étude liées en feuilles `ETUDE` actives uniquement.

    Lorsqu'un dossier référence un parent classé en Étude (cascade parent → descendants),
    les effets de clôture/réouverture s'appliquent aux feuilles `ETUDE` descendantes afin
    de ne jamais corrompre `cloture=True` directement sur un nœud parent.
    """
    from apps.projets.selectors.arbre import charger_arbre

    lies = list(dossier.elements.filter(est_actif=True, nature=NatureElement.ETUDE))
    if not lies:
        return []
    arbre = charger_arbre(dossier.projet, actifs_seulement=True)
    feuilles_par_id: dict = {}
    for el in lies:
        noeud = arbre.par_id.get(el.pk)
        if noeud is None or not noeud.est_actif:
            continue
        if arbre.est_feuille(noeud):
            if noeud.nature == NatureElement.ETUDE:
                feuilles_par_id[noeud.pk] = noeud
        else:
            for desc in arbre.descendants(noeud):
                if (
                    desc.est_actif
                    and arbre.est_feuille(desc)
                    and desc.nature == NatureElement.ETUDE
                ):
                    feuilles_par_id[desc.pk] = desc
    return list(feuilles_par_id.values())


@transaction.atomic
def cloturer_elements_etude(dossier: DossierEtude, *, date_cloture: date) -> None:
    """Clôture à 100 % les feuilles d'étude liées à la `date_decision` de validation BPE."""
    elements = _feuilles_etudes_du_dossier(dossier)
    if not elements:
        return
    maintenant = timezone.now()
    date_debut_defaut = dossier.depose_le.date() if dossier.depose_le else date_cloture
    for el in elements:
        maj = {
            "cloture": True,
            "cloture_le": maintenant,
            "date_fin_reelle": date_cloture,
            "date_debut_reelle": el.date_debut_reelle or min(date_debut_defaut, date_cloture),
            "modifie_le": maintenant,
        }
        if el.mode_mesure == ModeMesure.POURCENTAGE:
            maj["pourcentage_declare"] = Decimal("100.00")
        elif el.mode_mesure == ModeMesure.QUANTITE and el.quantite_prevue is not None:
            maj["quantite_realisee"] = el.quantite_prevue
        # ModeMesure.JALON : `cloture=True` + `cloture_le` marque le jalon comme atteint.
        Element.objects.filter(pk=el.pk).update(**maj)

    from apps.projets.services.avancement import recalculer_apres_quantites

    recalculer_apres_quantites(
        elements,
        projet=dossier.projet,
        declencheur_type="VALIDATION_ETUDE_BPE",
        declencheur_id=dossier.pk,
    )


@transaction.atomic
def rouvrir_elements_etude(dossier: DossierEtude, *, auteur=None) -> int:
    """Rouvre les feuilles d'étude clôturées lors du dépôt d'une nouvelle révision post-BPE."""
    elements = [el for el in _feuilles_etudes_du_dossier(dossier) if el.cloture]
    if not elements:
        return 0
    maintenant = timezone.now()
    for el in elements:
        maj = {
            "cloture": False,
            "cloture_le": None,
            "date_fin_reelle": None,
            "statut": StatutActivite.EN_COURS,
            "modifie_le": maintenant,
        }
        if (
            el.mode_mesure == ModeMesure.POURCENTAGE
            and (el.pourcentage_declare or Decimal("0")) >= Decimal("100")
        ):
            maj["pourcentage_declare"] = Decimal("0.00")
        elif (
            el.mode_mesure == ModeMesure.QUANTITE
            and el.quantite_prevue
            and (el.quantite_realisee or Decimal("0")) >= el.quantite_prevue
        ):
            maj["quantite_realisee"] = Decimal("0")
        Element.objects.filter(pk=el.pk).update(**maj)

    from apps.projets.services.avancement import recalculer_apres_quantites

    recalculer_apres_quantites(
        elements,
        projet=dossier.projet,
        declencheur_type="REOUVERTURE_ETUDE_REVISION",
        declencheur_id=dossier.pk,
    )
    _tracer(
        ActionAudit.MODIFICATION,
        dossier,
        auteur,
        {
            "evenement": "reouverture_elements_etude",
            "elements_rouverts": [str(el.pk) for el in elements],
        },
    )
    return len(elements)


def _finaliser_validation_bpe(
    dossier: DossierEtude,
    *,
    date_decision: date,
    auteur,
    request=None,
) -> None:
    """Applique tous les effets de la validation BPE (épinglage, clôture tâches & dérogations)."""
    dossier.etape_courante = EtapeEtude.VALIDEE
    dossier.statut = StatutDossierEtude.VALIDEE_BPE
    dossier.date_validation_finale = date_decision
    dossier.etape_entree_le = None
    dossier.alerte_delai_envoyee_le = None
    dossier.save(
        update_fields=[
            "statut",
            "etape_courante",
            "date_validation_finale",
            "etape_entree_le",
            "alerte_delai_envoyee_le",
            "modifie_le",
        ]
    )
    epingler_plan_bpe_ged(dossier, auteur=auteur, request=request)
    cloturer_elements_etude(dossier, date_cloture=date_decision)

    from apps.etudes.services.derogations import cloturer_derogations_sur_bpe

    cloturer_derogations_sur_bpe(dossier, auteur=auteur)
    notifier_validation_bpe(dossier, auteur=auteur)


def _valider_date_decision(dossier: DossierEtude, date_decision: date) -> None:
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


def _resoudre_nom_signataire(
    *,
    auteur_nom: str,
    est_visa_tiers: bool,
    enregistre_par,
) -> str:
    nom_signataire = (auteur_nom or "").strip()
    if est_visa_tiers and not nom_signataire:
        raise ValidationError(
            {
                "auteur_nom": _(
                    "Le nom du signataire externe est obligatoire pour enregistrer un visa tiers."
                )
            }
        )
    if not nom_signataire and enregistre_par is not None and not est_visa_tiers:
        nom_signataire = (
            f"{getattr(enregistre_par, 'prenom', '')} {getattr(enregistre_par, 'nom', '')}".strip()
            or getattr(enregistre_par, "email", "")
        )
    return nom_signataire[:200]


@transaction.atomic
def enregistrer_visa_etude(
    dossier: DossierEtude,
    *,
    etape: str,
    avis: str,
    date_decision: date,
    commentaire: str = "",
    justificatif_fichier=None,
    justificatifs_fichiers=None,
    justificatif_document_id=None,
    auteur_nom: str = "",
    est_visa_tiers: bool = False,
    auteur_utilisateur=None,
    enregistre_par=None,
    request=None,
) -> VisaEtude:
    """Enregistre un visa `VSO`, `VAO` ou `REFUSE` sur l'étape active.

    Arbitrage Point 23 :
    - `VSO` : fait avancer vers MOE ou valide en BPE.
    - `VAO` : passe le dossier en statut dédié `RESERVES_A_LEVER` (bloquant jusqu'au dépôt
      d'une version corrigée ou confirmation explicite de levée des réserves).
    - `REFUSE` : renvoie en reprise BET (`A_REPRENDRE`).
    """
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)

    if avis == AvisVisaEtude.LEVEE_RESERVES:
        raise ValidationError(
            {"avis": _("Utilisez l'action dédiée pour confirmer la levée des réserves VAO.")}
        )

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

    _valider_date_decision(dossier, date_decision)

    commentaire_propre = (commentaire or "").strip()
    if avis in (AvisVisaEtude.VAO, AvisVisaEtude.REFUSE) and not commentaire_propre:
        raise ValidationError(
            {
                "commentaire": _(
                    "Précisez les observations (VAO) ou le motif de refus dans le commentaire."
                )
            }
        )

    nom_signataire = _resoudre_nom_signataire(
        auteur_nom=auteur_nom,
        est_visa_tiers=est_visa_tiers,
        enregistre_par=enregistre_par,
    )

    justificatifs_docs = _resoudre_documents_justificatifs(
        dossier=dossier,
        fichier=justificatif_fichier,
        fichiers=justificatifs_fichiers,
        document_id=justificatif_document_id,
        nom=f"Justificatif visa {etape} — {dossier.reference} v{dossier.numero_version_courante}",
        description=(
            f"Pièce justificative d'approbation ({etape} / {avis}) pour {dossier.reference}."
        ),
        auteur=enregistre_par,
        request=request,
    )

    est_public = dossier.projet.nature_projet == NatureProjet.PUBLIC
    if est_public and not justificatifs_docs:
        raise ValidationError(
            {
                "justificatif": _(
                    "Sur un marché public, une pièce justificative d'approbation "
                    "est obligatoire pour enregistrer un visa."
                )
            }
        )

    visa = VisaEtude.objects.create(
        dossier=dossier,
        numero_version=dossier.numero_version_courante,
        etape=etape,
        avis=avis,
        date_decision=date_decision,
        commentaire=commentaire_propre,
        justificatif_document=justificatifs_docs[0] if justificatifs_docs else None,
        auteur_utilisateur=None if est_visa_tiers else (auteur_utilisateur or enregistre_par),
        auteur_nom=nom_signataire,
        enregistre_par=enregistre_par,
    )
    for ordre, doc in enumerate(justificatifs_docs):
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.JUSTIFICATIF_VISA,
            numero_version=dossier.numero_version_courante,
            ordre=ordre,
            document=doc,
            visa=visa,
            cree_par=enregistre_par,
        )

    maintenant = timezone.now()
    if avis == AvisVisaEtude.REFUSE:
        dossier.statut = StatutDossierEtude.A_REPRENDRE
        dossier.etape_courante = EtapeEtude.DEPOT_BET
        dossier.date_validation_finale = None
        dossier.etape_entree_le = None
        dossier.alerte_delai_envoyee_le = None
        dossier.save(
            update_fields=[
                "statut",
                "etape_courante",
                "date_validation_finale",
                "etape_entree_le",
                "alerte_delai_envoyee_le",
                "modifie_le",
            ]
        )
        notifier_refus_etude(
            dossier, etape=etape, commentaire=commentaire_propre, auteur=enregistre_par
        )
    elif avis == AvisVisaEtude.VAO:
        # Arbitrage Point 23 : VAO bloque le BPE et passe le dossier en « Réserves à lever ».
        dossier.statut = StatutDossierEtude.RESERVES_A_LEVER
        dossier.etape_courante = etape
        dossier.date_validation_finale = None
        dossier.etape_entree_le = maintenant
        dossier.alerte_delai_envoyee_le = None
        dossier.save(
            update_fields=[
                "statut",
                "etape_courante",
                "date_validation_finale",
                "etape_entree_le",
                "alerte_delai_envoyee_le",
                "modifie_le",
            ]
        )
        notifier_reserves_vao(
            dossier, etape=etape, commentaire=commentaire_propre, auteur=enregistre_par
        )
    elif etape == EtapeEtude.NORMALISATION:
        dossier.etape_courante = EtapeEtude.MOE
        dossier.statut = StatutDossierEtude.EN_COURS_VISAS
        dossier.etape_entree_le = maintenant
        dossier.alerte_delai_envoyee_le = None
        dossier.save(
            update_fields=[
                "statut",
                "etape_courante",
                "etape_entree_le",
                "alerte_delai_envoyee_le",
                "modifie_le",
            ]
        )
        notifier_etape_moe(dossier, auteur=enregistre_par)
    elif etape == EtapeEtude.MOE:
        _finaliser_validation_bpe(
            dossier,
            date_decision=date_decision,
            auteur=enregistre_par,
            request=request,
        )

    _tracer(
        ActionAudit.VALIDATION if avis == AvisVisaEtude.VSO else ActionAudit.MODIFICATION,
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


@transaction.atomic
def lever_reserves_etude(
    dossier: DossierEtude,
    *,
    date_decision: date,
    commentaire: str,
    justificatif_fichier=None,
    justificatifs_fichiers=None,
    justificatif_document_id=None,
    auteur_nom: str = "",
    est_visa_tiers: bool = False,
    auteur_utilisateur=None,
    enregistre_par=None,
    request=None,
) -> VisaEtude:
    """Confirme explicitement la levée des réserves VAO et débloque l'étape suivante ou le BPE."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)

    if dossier.statut != StatutDossierEtude.RESERVES_A_LEVER or dossier.etape_courante not in (
        EtapeEtude.NORMALISATION,
        EtapeEtude.MOE,
    ):
        raise ErreurMetier(
            _(
                "La levée des réserves ne peut être confirmée que sur un dossier "
                "en attente de levée de réserves (statut « Réserves à lever »)."
            )
        )

    etape = dossier.etape_courante
    _valider_date_decision(dossier, date_decision)

    dernier_vao = (
        dossier.visas.filter(
            numero_version=dossier.numero_version_courante,
            etape=etape,
            avis=AvisVisaEtude.VAO,
        )
        .order_by("-enregistre_le", "-cree_le")
        .first()
    )
    if dernier_vao is not None and date_decision < dernier_vao.date_decision:
        raise ValidationError(
            {
                "date_decision": _(
                    "La date de levée des réserves ne peut pas précéder la date de l'avis VAO "
                    f"({dernier_vao.date_decision.isoformat()})."
                )
            }
        )

    commentaire_propre = (commentaire or "").strip()
    if not commentaire_propre:
        raise ValidationError(
            {
                "commentaire": _(
                    "Précisez la confirmation de levée des réserves dans le commentaire."
                )
            }
        )

    nom_signataire = _resoudre_nom_signataire(
        auteur_nom=auteur_nom,
        est_visa_tiers=est_visa_tiers,
        enregistre_par=enregistre_par,
    )

    justificatifs_docs = _resoudre_documents_justificatifs(
        dossier=dossier,
        fichier=justificatif_fichier,
        fichiers=justificatifs_fichiers,
        document_id=justificatif_document_id,
        nom=(
            f"Levée des réserves {etape} — {dossier.reference} "
            f"v{dossier.numero_version_courante}"
        ),
        description=(
            f"Justificatif de levée des réserves VAO ({etape}) pour {dossier.reference}."
        ),
        auteur=enregistre_par,
        request=request,
    )

    est_public = dossier.projet.nature_projet == NatureProjet.PUBLIC
    if est_public and not justificatifs_docs:
        raise ValidationError(
            {
                "justificatif": _(
                    "Sur un marché public, une pièce justificative est obligatoire "
                    "pour confirmer la levée des réserves."
                )
            }
        )

    visa_levee = VisaEtude.objects.create(
        dossier=dossier,
        numero_version=dossier.numero_version_courante,
        etape=etape,
        avis=AvisVisaEtude.LEVEE_RESERVES,
        date_decision=date_decision,
        commentaire=commentaire_propre,
        justificatif_document=justificatifs_docs[0] if justificatifs_docs else None,
        auteur_utilisateur=None if est_visa_tiers else (auteur_utilisateur or enregistre_par),
        auteur_nom=nom_signataire,
        enregistre_par=enregistre_par,
    )
    for ordre, doc in enumerate(justificatifs_docs):
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.JUSTIFICATIF_VISA,
            numero_version=dossier.numero_version_courante,
            ordre=ordre,
            document=doc,
            visa=visa_levee,
            cree_par=enregistre_par,
        )

    if etape == EtapeEtude.NORMALISATION:
        dossier.etape_courante = EtapeEtude.MOE
        dossier.statut = StatutDossierEtude.EN_COURS_VISAS
        dossier.etape_entree_le = timezone.now()
        dossier.alerte_delai_envoyee_le = None
        dossier.save(
            update_fields=[
                "statut",
                "etape_courante",
                "etape_entree_le",
                "alerte_delai_envoyee_le",
                "modifie_le",
            ]
        )
        notifier_etape_moe(dossier, auteur=enregistre_par)
    elif etape == EtapeEtude.MOE:
        _finaliser_validation_bpe(
            dossier,
            date_decision=date_decision,
            auteur=enregistre_par,
            request=request,
        )

    _tracer(
        ActionAudit.VALIDATION,
        dossier,
        enregistre_par,
        {
            "evenement": "levee_reserves_vao",
            "visa_id": str(visa_levee.pk),
            "etape": etape,
            "numero_version": dossier.numero_version_courante,
            "date_decision": date_decision.isoformat(),
            "statut_apres": dossier.statut,
        },
    )
    return visa_levee
