"""Services métier des réceptions terrain et Bons de Réception et Validation (BRV)."""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.droits import a_permission
from apps.core.enums import (
    CategorieArticle,
    CategorieDocument,
    SourceMouvementStock,
    StatutBonCommande,
    StatutDemandeAppro,
    StatutReceptionChantier,
    TypeMouvementStock,
    TypeSourceLiaison,
)
from apps.core.exceptions import ErreurMetier, RequeteRefusee
from apps.entreprises.selectors import entreprise_courante
from apps.stock.models import (
    BonCommande,
    LigneBonCommande,
    LigneReceptionChantier,
    MouvementStock,
    ReceptionChantier,
)
from apps.stock.permissions import exiger_acces_projet_stock

logger = logging.getLogger(__name__)

__all__ = [
    "creer_reception",
    "deposer_justificatif",
    "rejeter_reception",
    "valider_reception",
]


def _sha256_fichier(fichier) -> str:
    hasher = hashlib.sha256()
    for chunk in fichier.chunks():
        hasher.update(chunk)
    fichier.seek(0)
    return hasher.hexdigest()


def _prochain_numero_brv() -> str:
    annee = timezone.localdate().year
    motif = f"BRV-{annee}-"
    existants = (
        ReceptionChantier.tous_objets.select_for_update()
        .filter(numero_brv__startswith=motif)
        .values_list("numero_brv", flat=True)
    )
    max_num = 0
    for ref in existants:
        suffixe = ref[len(motif) :]
        if suffixe.isdigit():
            max_num = max(max_num, int(suffixe))
    return f"{motif}{max_num + 1:03d}"


def _archiver_brv_en_ged(reception: ReceptionChantier, auteur) -> None:
    """Archive le BL signé en GED F6 dans un savepoint isolé."""
    if not reception.fichier_justificatif:
        return
    try:
        from apps.ged.services.documents import creer_document_automatique

        with transaction.atomic():
            doc, _, _ = creer_document_automatique(
                projet=reception.bon_commande.projet,
                categorie=CategorieDocument.ADMINISTRATIF,
                fichier=reception.fichier_justificatif,
                source_type=TypeSourceLiaison.F9_BRV,
                source_id=reception.pk,
                nom=f"{reception.numero_brv} — {reception.bon_commande.reference}",
                createur=auteur,
                description=f"Bon de livraison signé pour {reception.bon_commande.reference}",
            )
            reception.document_ged = doc
            reception.save(update_fields=["document_ged", "modifie_le"])
    except Exception:
        logger.exception("Archivage GED F6 impossible pour BRV %s", reception.pk)


def _synchroniser_statuts_bc_et_da(bc: BonCommande) -> None:
    """Met à jour le statut du BC (RECU_PARTIELLEMENT ou LIVRE) et de la DA d'origine."""
    livrees: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
    for rec in bc.receptions.filter(
        supprime_le__isnull=True, flag_workflow_valide=True, flag_justificatif_present=True
    ):
        for lr in rec.lignes.filter(supprime_le__isnull=True):
            livrees[str(lr.article_id)] += lr.quantite_validee

    lignes_bc = list(bc.lignes.filter(supprime_le__isnull=True))
    if not lignes_bc:
        return

    tout_livre = all(
        livrees.get(str(lb.article_id), Decimal("0")) >= lb.quantite_commandee
        for lb in lignes_bc
    )
    if tout_livre:
        bc.statut = StatutBonCommande.LIVRE
    elif any(livrees.get(str(lb.article_id), Decimal("0")) > 0 for lb in lignes_bc):
        bc.statut = StatutBonCommande.RECU_PARTIELLEMENT

    bc.save(update_fields=["statut", "modifie_le"])

    if bc.demande_appro_id and bc.statut == StatutBonCommande.LIVRE:
        da = bc.demande_appro
        tous_bcs_livres = not da.bons_commande.exclude(
            statut__in=[StatutBonCommande.LIVRE, StatutBonCommande.ANNULE]
        ).exists()
        if da.statut == StatutDemandeAppro.COMMANDEE and tous_bcs_livres:
            da.statut = StatutDemandeAppro.SOLDEE
            da.save(update_fields=["statut", "modifie_le"])


def _finaliser_si_pret(reception: ReceptionChantier, auteur) -> None:
    """Si double condition RG-STK-01 remplie et pas encore de BRV, génère BRV + mouvements."""
    reception.recalculer_etats()
    reception.save()
    if not reception.peut_entrer_en_stock or reception.numero_brv:
        return

    reception.numero_brv = _prochain_numero_brv()
    reception.save(update_fields=["numero_brv", "modifie_le"])

    now = timezone.now()
    for ligne in reception.lignes.filter(supprime_le__isnull=True).select_related(
        "article", "ligne_bon_commande"
    ):
        if ligne.quantite_validee <= Decimal("0"):
            continue
        cu = (
            ligne.ligne_bon_commande.prix_unitaire_centimes
            if ligne.ligne_bon_commande_id
            else None
        )
        if cu is None and ligne.article.prix_unitaire_indicatif_centimes is not None:
            cu = int(ligne.article.prix_unitaire_indicatif_centimes)
        MouvementStock.objects.create(
            projet=reception.bon_commande.projet,
            lot=None,
            article=ligne.article,
            type_mouvement=TypeMouvementStock.ENTREE,
            quantite=ligne.quantite_validee,
            cout_unitaire_centimes=cu,
            source=SourceMouvementStock.BRV,
            reference_piece=reception.numero_brv,
            auteur=auteur,
            date_mouvement=now,
            motif=f"Réception {reception.numero_brv} ({reception.bon_commande.reference})",
            cree_par=auteur,
        )

    _synchroniser_statuts_bc_et_da(reception.bon_commande)
    _archiver_brv_en_ged(reception, auteur)


def _reste_a_livrer_bc(bc: BonCommande) -> dict[str, tuple[LigneBonCommande, Decimal]]:
    deja_valide: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
    for rec in bc.receptions.filter(
        supprime_le__isnull=True, flag_workflow_valide=True, flag_justificatif_present=True
    ):
        for lr in rec.lignes.filter(supprime_le__isnull=True):
            deja_valide[str(lr.article_id)] += lr.quantite_validee
    resultat = {}
    for lb in bc.lignes.filter(supprime_le__isnull=True).select_related("article"):
        deja = deja_valide.get(str(lb.article_id), Decimal("0"))
        reste = max(Decimal("0.000"), lb.quantite_commandee - deja)
        resultat[str(lb.article_id)] = (lb, reste)
    return resultat


@transaction.atomic
def creer_reception(donnees: dict, *, auteur, request=None) -> ReceptionChantier:
    """Enregistre une réception terrain (tout conforme ou détail avec surplus motivé)."""
    bc: BonCommande = BonCommande.objects.select_for_update().get(pk=donnees["bon_commande"].pk)
    exiger_acces_projet_stock(auteur, bc.projet, request)
    if bc.statut not in {
        StatutBonCommande.EN_ATTENTE_LIVRAISON,
        StatutBonCommande.RECU_PARTIELLEMENT,
    }:
        raise ErreurMetier(_("Ce bon de commande n'est pas en attente de livraison."))

    reliquats = _reste_a_livrer_bc(bc)
    tout_conforme = bool(donnees.get("tout_conforme", False))
    lignes_input = donnees.get("lignes") or []

    if tout_conforme and not lignes_input:
        lignes_a_creer = [
            {
                "article": lb.article,
                "ligne_bc": lb,
                "quantite_attendue": reste,
                "quantite_recue": reste,
                "conforme": True,
                "motif": "",
            }
            for lb, reste in reliquats.values()
            if reste > 0
        ]
    else:
        lignes_a_creer = []
        for item in lignes_input:
            aid = str(item["article"].pk)
            if aid not in reliquats:
                raise ErreurMetier(
                    f"L'article « {item['article'].designation} » ne figure pas sur ce BC."
                )
            lb, reste = reliquats[aid]
            qte_recue = item["quantite_recue"]
            conforme = bool(item.get("conforme", True))
            motif = (item.get("motif") or "").strip()
            est_surplus = qte_recue > reste
            if (not conforme or est_surplus) and len(motif) < 10:
                raise ErreurMetier(
                    "Un motif d'au moins 10 caractères est obligatoire "
                    "en cas de surplus ou de non-conformité."
                )
            lignes_a_creer.append(
                {
                    "article": lb.article,
                    "ligne_bc": lb,
                    "quantite_attendue": reste,
                    "quantite_recue": qte_recue,
                    "conforme": conforme,
                    "motif": motif,
                }
            )

    if not any(item["quantite_recue"] > 0 for item in lignes_a_creer):
        raise ErreurMetier(_("Saisissez au moins une quantité reçue supérieure à zéro."))

    est_equipement = any(
        item["article"].categorie == CategorieArticle.EQUIPEMENT for item in lignes_a_creer
    )
    justificatif = donnees.get("justificatif")
    empreinte = _sha256_fichier(justificatif) if justificatif is not None else ""

    reception = ReceptionChantier(
        bon_commande=bc,
        magasinier=auteur,
        observation=(donnees.get("observation") or "").strip(),
        photos=donnees.get("photos") or [],
        est_equipement=est_equipement,
        fichier_justificatif=justificatif,
        hash_sha256=empreinte,
        cree_par=auteur,
    )
    reception.recalculer_etats()
    reception.save()

    for lig in lignes_a_creer:
        LigneReceptionChantier.objects.create(
            reception=reception,
            ligne_bon_commande=lig["ligne_bc"],
            article=lig["article"],
            quantite_recue=lig["quantite_recue"],
            quantite_validee=Decimal("0.000"),
            conforme=lig["conforme"],
            motif_non_conformite=lig["motif"],
            cree_par=auteur,
        )
    return reception


@transaction.atomic
def deposer_justificatif(
    reception: ReceptionChantier, fichier, *, auteur, request=None
) -> ReceptionChantier:
    """Téléverse le BL signé, calcule le SHA-256 et finalise le BRV si déjà validé."""
    reception = ReceptionChantier.objects.select_for_update().select_related(
        "bon_commande__projet"
    ).get(pk=reception.pk)
    exiger_acces_projet_stock(auteur, reception.bon_commande.projet, request)
    if reception.statut == StatutReceptionChantier.REJETE:
        raise ErreurMetier(_("Impossible d'ajouter un justificatif sur une réception rejetée."))
    reception.fichier_justificatif = fichier
    reception.hash_sha256 = _sha256_fichier(fichier)
    reception.save()
    _finaliser_si_pret(reception, auteur)
    return reception


def _verifier_anti_auto_validation(cree_par_id, utilisateur) -> None:
    entreprise = entreprise_courante()
    if getattr(entreprise, "mode_equipe_reduite", False):
        return
    if cree_par_id and utilisateur and str(cree_par_id) == str(utilisateur.pk):
        raise RequeteRefusee(
            "La séparation des tâches interdit de valider votre propre saisie "
            "(activez le mode équipe réduite dans les paramètres si nécessaire)."
        )


@transaction.atomic
def valider_reception(
    reception: ReceptionChantier,
    donnees: dict,
    *,
    auteur,
    request=None,
) -> ReceptionChantier:
    """Valide une réception au niveau CT puis CP (si équipement), et crée le BRV si prête."""
    reception = ReceptionChantier.objects.select_for_update().select_related(
        "bon_commande__projet"
    ).get(pk=reception.pk)
    exiger_acces_projet_stock(auteur, reception.bon_commande.projet, request)
    _verifier_anti_auto_validation(reception.magasinier_id, auteur)

    if reception.statut in {
        StatutReceptionChantier.REJETE,
        StatutReceptionChantier.VALIDE_WORKFLOW,
        StatutReceptionChantier.VALIDE_AVEC_JUSTIFICATIF,
    }:
        raise ErreurMetier(_("Cette réception a déjà été clôturée."))

    etape_cp = reception.est_equipement and reception.valide_par_ct_id is not None
    if etape_cp:
        if not a_permission(auteur, "stock.brv_valider_cp", request=request):
            raise RequeteRefusee("Validation CP requise pour cette étape.")
        reception.valide_par_cp = auteur
        reception.date_validation_cp = timezone.now()
        reception.commentaire_cp = (donnees.get("commentaire") or "").strip()
    else:
        if not a_permission(auteur, "stock.brv_valider_ct", request=request):
            raise RequeteRefusee("Validation technique requise pour cette étape.")
        lignes_validees = donnees.get("lignes") or {}
        for ligne in reception.lignes.filter(supprime_le__isnull=True):
            qte = lignes_validees.get(str(ligne.article_id), ligne.quantite_recue)
            ligne.quantite_validee = qte
            ligne.save(update_fields=["quantite_validee", "modifie_le"])
        reception.valide_par_ct = auteur
        reception.date_validation_ct = timezone.now()
        reception.commentaire_ct = (donnees.get("commentaire") or "").strip()

    reception.save()
    _finaliser_si_pret(reception, auteur)
    return reception


@transaction.atomic
def rejeter_reception(
    reception: ReceptionChantier, motif: str, *, auteur, request=None
) -> ReceptionChantier:
    """Rejette une réception avec motif obligatoire >= 10 caractères."""
    reception = ReceptionChantier.objects.select_for_update().select_related(
        "bon_commande__projet"
    ).get(pk=reception.pk)
    exiger_acces_projet_stock(auteur, reception.bon_commande.projet, request)
    _verifier_anti_auto_validation(reception.magasinier_id, auteur)
    if not a_permission(auteur, "stock.brv_valider_ct", request=request) and not a_permission(
        auteur, "stock.brv_valider_cp", request=request
    ):
        raise RequeteRefusee("Droit de validation requis pour rejeter une réception.")
    if reception.numero_brv:
        raise ErreurMetier(_("Un BRV déjà finalisé ne peut plus être rejeté."))
    if len((motif or "").strip()) < 10:
        raise ErreurMetier(_("Le motif de rejet doit contenir au moins 10 caractères."))

    reception.rejete_par = auteur
    reception.date_rejet = timezone.now()
    reception.motif_rejet = motif.strip()
    reception.recalculer_etats()
    reception.save()
    return reception
