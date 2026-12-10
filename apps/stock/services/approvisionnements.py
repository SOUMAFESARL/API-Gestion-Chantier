"""Services métier du catalogue d'articles, seuils, demandes (DA) et bons de commande (BC)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.droits import peut_voir_montants
from apps.core.enums import (
    CategorieArticle,
    StatutBonCommande,
    StatutDemandeAppro,
    TypeCommande,
)
from apps.core.exceptions import ErreurConflit, ErreurMetier, RequeteRefusee
from apps.stock.models import (
    AchatDirectTerrain,
    ArticleCatalogue,
    BesoinMateriauElement,
    BonCommande,
    DemandeApprovisionnement,
    LigneBonCommande,
    LigneDemandeApprovisionnement,
    LigneInventaire,
    MouvementStock,
    SeuilStockLot,
    TransfertStock,
)
from apps.stock.permissions import exiger_acces_projet_stock
from apps.tiers.models import ArticleFournisseur, Tiers

__all__ = [
    "annuler_commande",
    "annuler_demande",
    "cloturer_commande",
    "creer_article",
    "creer_commande",
    "creer_demande",
    "generer_reference_stock",
    "modifier_article",
    "modifier_demande",
    "regler_seuil_chantier",
    "supprimer_article",
    "transmettre_commande",
]


def generer_reference_stock(modele, prefixe: str) -> str:
    """Génère une référence séquentielle annuelle (ex. DA-2026-001) sous verrou."""
    annee = timezone.localdate().year
    motif = f"{prefixe}-{annee}-"
    existants = (
        modele.tous_objets.select_for_update()
        .filter(reference__startswith=motif)
        .values_list("reference", flat=True)
    )
    max_num = 0
    for ref in existants:
        suffixe = ref[len(motif) :]
        if suffixe.isdigit():
            max_num = max(max_num, int(suffixe))
    return f"{motif}{max_num + 1:03d}"


def _exiger_motif_long(motif: str, libelle: str = "Cette action") -> str:
    propre = (motif or "").strip()
    if len(propre) < 10:
        raise ErreurMetier(
            f"{libelle} exige un motif d'au moins 10 caractères."
        )
    return propre


@transaction.atomic
def creer_article(donnees: dict, *, auteur=None, request=None) -> ArticleCatalogue:
    """Crée un article dans le catalogue de l'entreprise."""
    code = (donnees.get("code") or "").strip().upper()
    if not code:
        raise ErreurMetier(_("Le code article est obligatoire."))
    if ArticleCatalogue.objects.filter(code=code).exists():
        raise ErreurConflit(f"Un article avec le code « {code} » existe déjà.")
    prix = donnees.get("prix_unitaire_indicatif_centimes")
    if prix is not None and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Modification du prix interdite sans droit sur les montants.")
    return ArticleCatalogue.objects.create(
        code=code,
        designation=donnees["designation"].strip(),
        categorie=donnees.get("categorie", CategorieArticle.MATERIAU),
        famille=(donnees.get("famille") or "").strip(),
        unite_mesure=donnees.get("unite_mesure", "U"),
        seuil_alerte_defaut=donnees.get("seuil_alerte_defaut", Decimal("0")),
        prix_unitaire_indicatif_centimes=prix,
        description=(donnees.get("description") or "").strip(),
        est_actif=donnees.get("est_actif", True),
        cree_par=auteur if auteur and getattr(auteur, "is_authenticated", False) else None,
    )


@transaction.atomic
def modifier_article(
    article: ArticleCatalogue, donnees: dict, *, auteur=None, request=None
) -> ArticleCatalogue:
    """Met à jour un article du catalogue."""
    if "prix_unitaire_indicatif_centimes" in donnees and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Modification du prix interdite sans droit sur les montants.")
    if "code" in donnees:
        code = (donnees["code"] or "").strip().upper()
        if ArticleCatalogue.objects.filter(code=code).exclude(pk=article.pk).exists():
            raise ErreurConflit(f"Un article avec le code « {code} » existe déjà.")
        article.code = code
    for champ in (
        "designation",
        "categorie",
        "famille",
        "unite_mesure",
        "seuil_alerte_defaut",
        "prix_unitaire_indicatif_centimes",
        "description",
        "est_actif",
    ):
        if champ in donnees:
            val = donnees[champ]
            if champ in {"designation", "famille", "description"} and val is not None:
                val = str(val).strip()
            setattr(article, champ, val)
    article.save()
    return article


@transaction.atomic
def supprimer_article(article: ArticleCatalogue, *, auteur=None) -> None:
    """Supprime logiquement un article uniquement s'il n'est cité dans aucune pièce."""
    utilise = (
        LigneDemandeApprovisionnement.objects.filter(article=article).exists()
        or LigneBonCommande.objects.filter(article=article).exists()
        or MouvementStock.objects.filter(article=article).exists()
        or LigneInventaire.objects.filter(article=article).exists()
        or SeuilStockLot.objects.filter(article=article).exists()
        or AchatDirectTerrain.objects.filter(article=article).exists()
        or TransfertStock.objects.filter(article=article).exists()
        or BesoinMateriauElement.objects.filter(article=article).exists()
        or ArticleFournisseur.objects.filter(article=article).exists()
    )
    if utilise:
        raise ErreurConflit(
            "Cet article est déjà utilisé dans le stock ou les commandes. "
            "Désactivez-le plutôt pour conserver l'historique.",
            code="materiau_utilise",
        )
    utilisateur = auteur if auteur and getattr(auteur, "is_authenticated", False) else None
    article.delete(utilisateur=utilisateur)


@transaction.atomic
def regler_seuil_chantier(donnees: dict, *, auteur=None, request=None) -> SeuilStockLot:
    """Crée ou met à jour le seuil minimum/critique d'un article au niveau du chantier."""
    projet = donnees["projet"]
    article = donnees["article"]
    exiger_acces_projet_stock(auteur, projet, request)
    seuil, _ = SeuilStockLot.objects.update_or_create(
        projet=projet,
        lot=None,
        article=article,
        defaults={
            "seuil_minimum": donnees["seuil_minimum"],
            "seuil_critique": donnees.get("seuil_critique"),
            "est_personnalise": True,
            "commentaire": (donnees.get("commentaire") or "").strip(),
            "cree_par": auteur if auteur and getattr(auteur, "is_authenticated", False) else None,
        },
    )
    return seuil


@transaction.atomic
def creer_demande(donnees: dict, *, auteur, request=None) -> DemandeApprovisionnement:
    """Émet une demande d'approvisionnement (DA) sur un chantier."""
    projet = donnees["projet"]
    exiger_acces_projet_stock(auteur, projet, request)
    lignes = donnees.get("lignes") or []
    if not lignes:
        raise ErreurMetier(_("Ajoutez au moins un article à la demande."))

    ref = generer_reference_stock(DemandeApprovisionnement, "DA")
    da = DemandeApprovisionnement.objects.create(
        reference=ref,
        projet=projet,
        lot=None,
        emetteur=auteur,
        date_souhaitee=donnees.get("date_souhaitee"),
        observation=(donnees.get("observation") or "").strip(),
        statut=StatutDemandeAppro.EN_ATTENTE,
        cree_par=auteur,
    )
    for lig in lignes:
        LigneDemandeApprovisionnement.objects.create(
            demande=da,
            article=lig["article"],
            quantite_demandee=lig["quantite"],
            observation=(lig.get("observation") or "").strip(),
            cree_par=auteur,
        )
    return da


@transaction.atomic
def modifier_demande(
    da: DemandeApprovisionnement, donnees: dict, *, auteur, request=None
) -> DemandeApprovisionnement:
    """Modifie une DA tant qu'elle reste au statut EN_ATTENTE."""
    da = DemandeApprovisionnement.objects.select_for_update().get(pk=da.pk)
    exiger_acces_projet_stock(auteur, da.projet, request)
    if da.statut != StatutDemandeAppro.EN_ATTENTE:
        raise ErreurMetier(
            "Seule une demande en attente peut être modifiée."
        )
    if "date_souhaitee" in donnees:
        da.date_souhaitee = donnees["date_souhaitee"]
    if "observation" in donnees:
        da.observation = (donnees["observation"] or "").strip()
    da.save()

    if "lignes" in donnees:
        lignes = donnees["lignes"] or []
        if not lignes:
            raise ErreurMetier(_("La demande doit contenir au moins un article."))
        da.lignes.all().supprimer_logiquement(utilisateur=auteur)
        for lig in lignes:
            LigneDemandeApprovisionnement.objects.create(
                demande=da,
                article=lig["article"],
                quantite_demandee=lig["quantite"],
                observation=(lig.get("observation") or "").strip(),
                cree_par=auteur,
            )
    return da


@transaction.atomic
def annuler_demande(
    da: DemandeApprovisionnement, motif: str, *, auteur, request=None
) -> DemandeApprovisionnement:
    """Annule une DA en attente avec motif obligatoire."""
    da = DemandeApprovisionnement.objects.select_for_update().get(pk=da.pk)
    exiger_acces_projet_stock(auteur, da.projet, request)
    if da.statut not in {
        StatutDemandeAppro.EN_ATTENTE,
        StatutDemandeAppro.COMMANDEE_PARTIELLEMENT,
    }:
        raise ErreurMetier(_("Cette demande ne peut plus être annulée."))
    propre = _exiger_motif_long(motif, "L'annulation d'une demande")
    da.annuler(auteur, propre)
    return da


def _synchroniser_statut_da(da: DemandeApprovisionnement) -> None:
    """Recalcule le statut d'une DA d'après ses BC non annulés."""
    demande_par_art = {
        str(lig.article_id): lig.quantite_demandee
        for lig in da.lignes.filter(supprime_le__isnull=True)
    }
    cmd_par_art: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
    for bc in da.bons_commande.exclude(statut=StatutBonCommande.ANNULE):
        for lb in bc.lignes.filter(supprime_le__isnull=True):
            cmd_par_art[str(lb.article_id)] += lb.quantite_commandee

    if not any(q > 0 for q in cmd_par_art.values()):
        nouveau = StatutDemandeAppro.EN_ATTENTE
    elif all(cmd_par_art.get(aid, Decimal("0")) >= qte for aid, qte in demande_par_art.items()):
        nouveau = StatutDemandeAppro.COMMANDEE
    else:
        nouveau = StatutDemandeAppro.COMMANDEE_PARTIELLEMENT

    if da.statut != nouveau and da.statut not in {
        StatutDemandeAppro.SOLDEE,
        StatutDemandeAppro.ANNULEE,
    }:
        da.statut = nouveau
        da.save(update_fields=["statut", "modifie_le"])


@transaction.atomic
def creer_commande(donnees: dict, *, auteur, request=None) -> BonCommande:
    """Émet un bon de commande (issue d'une DA ou commande directe d'urgence)."""
    demande: DemandeApprovisionnement | None = donnees.get("demande")
    projet = demande.projet if demande is not None else donnees.get("projet")
    if projet is None:
        raise ErreurMetier(_("Le chantier est obligatoire."))
    exiger_acces_projet_stock(auteur, projet, request)

    fournisseur: Tiers = donnees["fournisseur"]
    lignes = donnees.get("lignes") or []
    if not lignes:
        raise ErreurMetier(_("Ajoutez au moins une ligne à commander."))

    voir_montants = peut_voir_montants(auteur, request)
    for lig in lignes:
        if lig.get("prix_unitaire_centimes") is not None and not voir_montants:
            raise RequeteRefusee(
                "Saisie des prix interdite sans permission sur les montants."
            )

    if demande is not None:
        demande = DemandeApprovisionnement.objects.select_for_update().get(pk=demande.pk)
        if demande.statut in {StatutDemandeAppro.ANNULEE, StatutDemandeAppro.SOLDEE}:
            raise ErreurMetier(_("Impossible de commander sur une demande soldée ou annulée."))
        demande_qtes = {
            str(ligne_da.article_id): ligne_da.quantite_demandee
            for ligne_da in demande.lignes.filter(supprime_le__isnull=True)
        }
        deja_cmd: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
        for bc_ex in demande.bons_commande.exclude(statut=StatutBonCommande.ANNULE):
            for lb_ex in bc_ex.lignes.filter(supprime_le__isnull=True):
                deja_cmd[str(lb_ex.article_id)] += lb_ex.quantite_commandee
        for lig in lignes:
            aid = str(lig["article"].pk)
            if aid not in demande_qtes:
                raise ErreurMetier(
                    f"L'article « {lig['article'].designation} » ne figure pas sur la DA."
                )
            reste = demande_qtes[aid] - deja_cmd.get(aid, Decimal("0"))
            if lig["quantite"] > reste:
                code = lig["article"].code
                raise ErreurMetier(
                    f"Quantité commandée supérieure au reliquat de la DA pour {code}."
                )

    transmettre = bool(donnees.get("transmettre", True))
    statut_initial = (
        StatutBonCommande.EN_ATTENTE_LIVRAISON if transmettre else StatutBonCommande.EMIS
    )
    origine = TypeCommande.STANDARD if demande is not None else TypeCommande.COMMANDE_DIRECTE
    ref = generer_reference_stock(BonCommande, "BC")
    bc = BonCommande.objects.create(
        reference=ref,
        demande_appro=demande,
        origine=origine,
        projet=projet,
        lot=None,
        fournisseur=fournisseur,
        emetteur=auteur,
        date_livraison_prevue=donnees.get("date_livraison_prevue"),
        statut=statut_initial,
        observation=(donnees.get("observation") or "").strip(),
        cree_par=auteur,
    )
    for lig in lignes:
        LigneBonCommande.objects.create(
            bon_commande=bc,
            article=lig["article"],
            quantite_commandee=lig["quantite"],
            prix_unitaire_centimes=lig.get("prix_unitaire_centimes"),
            cree_par=auteur,
        )
    if demande is not None:
        _synchroniser_statut_da(demande)
    return bc


@transaction.atomic
def transmettre_commande(bc: BonCommande, *, auteur, request=None) -> BonCommande:
    """Passe un BC du statut EMIS vers EN_ATTENTE_LIVRAISON."""
    bc = BonCommande.objects.select_for_update().get(pk=bc.pk)
    exiger_acces_projet_stock(auteur, bc.projet, request)
    if bc.statut != StatutBonCommande.EMIS:
        raise ErreurMetier(_("Seul un bon au statut Émis peut être transmis."))
    bc.statut = StatutBonCommande.EN_ATTENTE_LIVRAISON
    bc.save(update_fields=["statut", "modifie_le"])
    return bc


@transaction.atomic
def cloturer_commande(
    bc: BonCommande, motif: str, *, auteur, request=None
) -> BonCommande:
    """Clôture un BC partiel et crée automatiquement une DA résiduelle (RG-STK-07)."""
    bc = BonCommande.objects.select_for_update().get(pk=bc.pk)
    exiger_acces_projet_stock(auteur, bc.projet, request)
    if bc.statut != StatutBonCommande.RECU_PARTIELLEMENT:
        raise ErreurMetier(
            _("Seul un bon de commande reçu partiellement peut être clôturé.")
        )
    propre = _exiger_motif_long(motif, "La clôture manuelle d'un bon de commande")

    livrees: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
    for rec in bc.receptions.filter(flag_workflow_valide=True, flag_justificatif_present=True):
        for lr in rec.lignes.filter(supprime_le__isnull=True):
            livrees[str(lr.article_id)] += lr.quantite_validee

    reliquats = []
    for lb in bc.lignes.filter(supprime_le__isnull=True):
        reste = lb.quantite_commandee - livrees.get(str(lb.article_id), Decimal("0"))
        if reste > Decimal("0"):
            reliquats.append((lb.article, reste))

    da_res = None
    if reliquats:
        ref_da = generer_reference_stock(DemandeApprovisionnement, "DA")
        da_res = DemandeApprovisionnement.objects.create(
            reference=ref_da,
            projet=bc.projet,
            lot=None,
            emetteur=auteur,
            observation=f"Reliquat automatique suite à clôture de {bc.reference} : {propre}",
            statut=StatutDemandeAppro.EN_ATTENTE,
            cree_par=auteur,
        )
        for art, qte in reliquats:
            LigneDemandeApprovisionnement.objects.create(
                demande=da_res,
                article=art,
                quantite_demandee=qte,
                cree_par=auteur,
            )

    bc.cloturer_manuellement(auteur, propre, da_residuelle=da_res)
    bc.statut = StatutBonCommande.LIVRE
    bc.save(update_fields=["statut", "modifie_le"])
    return bc


@transaction.atomic
def annuler_commande(
    bc: BonCommande, motif: str, *, auteur, request=None
) -> BonCommande:
    """Annule un BC avant toute réception validée et libère la DA d'origine."""
    bc = BonCommande.objects.select_for_update().get(pk=bc.pk)
    exiger_acces_projet_stock(auteur, bc.projet, request)
    propre = _exiger_motif_long(motif, "L'annulation d'un bon de commande")
    if bc.receptions.filter(supprime_le__isnull=True).exclude(statut="REJETE").exists():
        raise ErreurMetier(
            _(
                "Impossible d'annuler un bon de commande ayant déjà "
                "une réception en cours ou validée."
            )
        )
    bc.annuler(auteur, propre)
    if bc.demande_appro_id:
        _synchroniser_statut_da(bc.demande_appro)
    return bc
