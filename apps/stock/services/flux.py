"""Services métier des achats directs, stock initial, sorties, transferts et inventaires."""

from __future__ import annotations

import hashlib
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.droits import peut_voir_montants
from apps.core.enums import (
    SourceMouvementStock,
    StatutControleAchatDirect,
    StatutSessionInventaire,
    StatutTransfertStock,
    TypeMouvementStock,
)
from apps.core.exceptions import ErreurMetier, RequeteRefusee
from apps.entreprises.selectors import entreprise_courante
from apps.stock.models import (
    AchatDirectTerrain,
    ArticleCatalogue,
    LigneInventaire,
    MouvementStock,
    SessionInventaire,
    TransfertStock,
)
from apps.stock.permissions import exiger_acces_projet_stock
from apps.stock.selectors.etat import calculer_cout_sortie_fifo, solde_article_chantier
from apps.stock.services.approvisionnements import generer_reference_stock

__all__ = [
    "confirmer_reception_transfert",
    "controler_achat_direct",
    "creer_achat_direct",
    "creer_mouvement_manuel",
    "enregistrer_comptage",
    "enregistrer_stock_initial",
    "expedier_transfert",
    "ouvrir_inventaire",
    "valider_inventaire",
]


def _sha256(fichier) -> str:
    hasher = hashlib.sha256()
    for chunk in fichier.chunks():
        hasher.update(chunk)
    fichier.seek(0)
    return hasher.hexdigest()


@transaction.atomic
def creer_achat_direct(donnees: dict, *, auteur, request=None) -> AchatDirectTerrain:
    """Enregistre un achat comptant terrain avec entrée en stock immédiate et ticket obligatoire."""
    projet = donnees["projet"]
    article: ArticleCatalogue = donnees["article"]
    exiger_acces_projet_stock(auteur, projet, request)

    fichier = donnees.get("fichier_justificatif")
    if fichier is None:
        raise ErreurMetier(_("Le justificatif (photo du ticket ou facture) est obligatoire."))

    quantite = donnees["quantite"]
    if quantite <= Decimal("0"):
        raise ErreurMetier(_("La quantité doit être strictement positive."))

    prix_unitaire = donnees.get("prix_unitaire_centimes")
    montant_total = donnees.get("montant_total_centimes")
    if (prix_unitaire is not None or montant_total is not None) and not peut_voir_montants(
        auteur, request
    ):
        raise RequeteRefusee("Saisie des montants interdite sans permission dédiée.")

    if montant_total is None and prix_unitaire is not None:
        montant_total = round(float(quantite) * prix_unitaire)
    if prix_unitaire is None and montant_total is not None and quantite > 0:
        prix_unitaire = round(montant_total / float(quantite))

    entreprise = entreprise_courante()
    seuil = int(getattr(entreprise, "seuil_achat_direct_centimes", 25_000_000) or 0)
    if montant_total is not None and (seuil == 0 or montant_total > seuil):
        statut_ctrl = StatutControleAchatDirect.A_CONTROLER
    else:
        statut_ctrl = StatutControleAchatDirect.NON_REQUIS

    ref = generer_reference_stock(AchatDirectTerrain, "ACH")
    empreinte = _sha256(fichier)
    now = timezone.now()

    mouvement = MouvementStock.objects.create(
        projet=projet,
        lot=None,
        article=article,
        type_mouvement=TypeMouvementStock.ENTREE,
        quantite=quantite,
        cout_unitaire_centimes=prix_unitaire,
        source=SourceMouvementStock.ACHAT_DIRECT,
        reference_piece=ref,
        auteur=auteur,
        date_mouvement=now,
        motif=(donnees.get("observation") or f"Achat direct terrain {ref}").strip(),
        fichier_justificatif=fichier,
        hash_sha256=empreinte,
        cree_par=auteur,
    )

    return AchatDirectTerrain.objects.create(
        reference=ref,
        projet=projet,
        article=article,
        fournisseur=donnees.get("fournisseur"),
        fournisseur_nom_libre=(donnees.get("fournisseur_nom_libre") or "").strip(),
        quantite=quantite,
        prix_unitaire_centimes=prix_unitaire,
        montant_total_centimes=montant_total,
        date_achat=donnees.get("date_achat") or timezone.localdate(),
        acheteur=auteur,
        observation=(donnees.get("observation") or "").strip(),
        fichier_justificatif=fichier,
        hash_sha256=empreinte,
        statut_controle=statut_ctrl,
        mouvement=mouvement,
        cree_par=auteur,
    )


@transaction.atomic
def controler_achat_direct(
    achat: AchatDirectTerrain,
    *,
    conforme: bool,
    commentaire: str = "",
    auteur,
    request=None,
) -> AchatDirectTerrain:
    """Valide ou signale a posteriori un achat direct ayant dépassé le seuil."""
    achat = AchatDirectTerrain.objects.select_for_update().select_related("projet").get(pk=achat.pk)
    exiger_acces_projet_stock(auteur, achat.projet, request)
    entreprise = entreprise_courante()
    if (
        not getattr(entreprise, "mode_equipe_reduite", False)
        and achat.acheteur_id
        and str(achat.acheteur_id) == str(auteur.pk)
    ):
        raise RequeteRefusee(
            "Impossible de contrôler votre propre achat direct (sauf en mode équipe réduite)."
        )
    if not conforme and len((commentaire or "").strip()) < 10:
        raise ErreurMetier(
            _("Un commentaire d'au moins 10 caractères est requis pour signaler une anomalie.")
        )
    achat.statut_controle = (
        StatutControleAchatDirect.CONTROLE_OK if conforme else StatutControleAchatDirect.REJETE
    )
    achat.controle_par = auteur
    achat.date_controle = timezone.now()
    achat.commentaire_controle = (commentaire or "").strip()
    achat.save(
        update_fields=[
            "statut_controle",
            "controle_par",
            "date_controle",
            "commentaire_controle",
            "modifie_le",
        ]
    )
    return achat


@transaction.atomic
def enregistrer_stock_initial(donnees: dict, *, auteur, request=None) -> MouvementStock:
    """Enregistre une reprise de stock initial à l'ouverture d'un chantier."""
    projet = donnees["projet"]
    article = donnees["article"]
    exiger_acces_projet_stock(auteur, projet, request)
    motif = (donnees.get("motif") or "").strip()
    if len(motif) < 10:
        raise ErreurMetier(_("Motif d'au moins 10 caractères requis pour la reprise de stock."))
    cu = donnees.get("cout_unitaire_centimes")
    if cu is not None and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Saisie des coûts interdite sans droit sur les montants.")
    if cu is None and article.prix_unitaire_indicatif_centimes is not None:
        cu = int(article.prix_unitaire_indicatif_centimes)

    ref = f"INI-{timezone.localdate().strftime('%Y%m%d')}-{str(article.pk)[:4].upper()}"
    return MouvementStock.objects.create(
        projet=projet,
        lot=None,
        article=article,
        type_mouvement=TypeMouvementStock.ENTREE,
        quantite=donnees["quantite"],
        cout_unitaire_centimes=cu,
        source=SourceMouvementStock.STOCK_INITIAL,
        reference_piece=ref,
        auteur=auteur,
        date_mouvement=timezone.now(),
        motif=motif,
        cree_par=auteur,
    )


@transaction.atomic
def creer_mouvement_manuel(donnees: dict, *, auteur, request=None) -> MouvementStock:
    """Enregistre une sortie manuelle motivée après vérification du solde chantier."""
    projet = donnees["projet"]
    article = donnees["article"]
    exiger_acces_projet_stock(auteur, projet, request)
    motif = (donnees.get("motif") or "").strip()
    if len(motif) < 10:
        raise ErreurMetier(_("Motif d'au moins 10 caractères requis pour une sortie manuelle."))

    quantite = donnees["quantite"]
    if quantite <= Decimal("0"):
        raise ErreurMetier(_("La quantité doit être strictement positive."))

    solde = solde_article_chantier(projet.pk, article.pk)
    if quantite > solde:
        unite = article.get_unite_mesure_display()
        raise ErreurMetier(
            f"Stock insuffisant sur ce chantier ({solde} {unite} disponibles)."
        )

    ref = f"MAN-{timezone.localdate().strftime('%Y%m%d')}-{str(article.pk)[:4].upper()}"
    cu_sortie = calculer_cout_sortie_fifo(projet.pk, article.pk, quantite)
    return MouvementStock.objects.create(
        projet=projet,
        lot=None,
        article=article,
        type_mouvement=TypeMouvementStock.SORTIE,
        quantite=quantite,
        cout_unitaire_centimes=cu_sortie,
        source=SourceMouvementStock.MANUEL,
        reference_piece=ref,
        auteur=auteur,
        date_mouvement=timezone.now(),
        motif=motif,
        cree_par=auteur,
    )


@transaction.atomic
def expedier_transfert(donnees: dict, *, auteur, request=None) -> TransfertStock:
    """Étape 1 du transfert inter-chantiers : débite le chantier source et passe EN_TRANSIT."""
    source = donnees["projet_source"]
    destination = donnees["projet_destination"]
    article = donnees["article"]
    exiger_acces_projet_stock(auteur, source, request)
    exiger_acces_projet_stock(auteur, destination, request)

    if str(source.pk) == str(destination.pk):
        raise ErreurMetier(_("Les chantiers source et destination doivent être distincts."))

    motif = (donnees.get("motif") or "").strip()
    if len(motif) < 10:
        raise ErreurMetier(_("Un motif d'au moins 10 caractères est obligatoire."))

    quantite = donnees["quantite_expediee"]
    if quantite <= Decimal("0"):
        raise ErreurMetier(_("La quantité expédiée doit être strictement positive."))

    solde = solde_article_chantier(source.pk, article.pk)
    if quantite > solde:
        raise ErreurMetier(
            f"Stock insuffisant sur le chantier source ({solde} disponibles)."
        )

    ref = generer_reference_stock(TransfertStock, "TRF")
    fichier = donnees.get("fichier_bon_expedition")
    empreinte = _sha256(fichier) if fichier is not None else ""
    cu_transfert = calculer_cout_sortie_fifo(source.pk, article.pk, quantite)

    mvt_sortie = MouvementStock.objects.create(
        projet=source,
        lot=None,
        article=article,
        type_mouvement=TypeMouvementStock.SORTIE,
        quantite=quantite,
        cout_unitaire_centimes=cu_transfert,
        source=SourceMouvementStock.TRANSFERT,
        reference_piece=ref,
        auteur=auteur,
        date_mouvement=timezone.now(),
        motif=f"Expédition vers {destination.nom} : {motif}",
        projet_destination=destination,
        fichier_justificatif=fichier,
        hash_sha256=empreinte,
        cree_par=auteur,
    )

    return TransfertStock.objects.create(
        reference=ref,
        projet_source=source,
        projet_destination=destination,
        article=article,
        quantite_expediee=quantite,
        statut=StatutTransfertStock.EN_TRANSIT,
        expedie_par=auteur,
        date_expedition=timezone.now(),
        motif=motif,
        fichier_bon_expedition=fichier,
        hash_expedition=empreinte,
        mouvement_sortie=mvt_sortie,
        cree_par=auteur,
    )


@transaction.atomic
def confirmer_reception_transfert(
    transfert: TransfertStock, donnees: dict, *, auteur, request=None
) -> TransfertStock:
    """Étape 2 du transfert inter-chantiers : crédite le chantier destinataire à l'arrivée."""
    transfert = (
        TransfertStock.objects.select_for_update(of=("self",))
        .select_related(
            "projet_source", "projet_destination", "article", "mouvement_sortie"
        )
        .get(pk=transfert.pk)
    )
    exiger_acces_projet_stock(auteur, transfert.projet_destination, request)

    if transfert.statut != StatutTransfertStock.EN_TRANSIT:
        raise ErreurMetier(_("Ce transfert n'est plus en transit."))

    qte_recue = donnees.get("quantite_recue")
    if qte_recue is None:
        qte_recue = transfert.quantite_expediee
    if qte_recue <= Decimal("0"):
        raise ErreurMetier(_("La quantité reçue doit être strictement positive."))

    motif_ecart = (donnees.get("motif_ecart") or "").strip()
    if qte_recue != transfert.quantite_expediee and len(motif_ecart) < 10:
        raise ErreurMetier(
            _("Un motif d'au moins 10 caractères est obligatoire en cas d'écart de transport.")
        )

    fichier = donnees.get("fichier_bon_reception")
    empreinte = _sha256(fichier) if fichier is not None else ""
    now = timezone.now()
    cu_entree = (
        transfert.mouvement_sortie.cout_unitaire_centimes
        if transfert.mouvement_sortie_id
        and transfert.mouvement_sortie.cout_unitaire_centimes is not None
        else (
            int(transfert.article.prix_unitaire_indicatif_centimes)
            if transfert.article.prix_unitaire_indicatif_centimes is not None
            else None
        )
    )

    mvt_entree = MouvementStock.objects.create(
        projet=transfert.projet_destination,
        lot=None,
        article=transfert.article,
        type_mouvement=TypeMouvementStock.ENTREE,
        quantite=qte_recue,
        cout_unitaire_centimes=cu_entree,
        source=SourceMouvementStock.TRANSFERT,
        reference_piece=transfert.reference,
        auteur=auteur,
        date_mouvement=now,
        motif=motif_ecart or f"Réception transfert depuis {transfert.projet_source.nom}",
        fichier_justificatif=fichier,
        hash_sha256=empreinte,
        cree_par=auteur,
    )

    transfert.quantite_recue = qte_recue
    transfert.statut = StatutTransfertStock.RECU
    transfert.recu_par = auteur
    transfert.date_reception = now
    transfert.motif_ecart = motif_ecart
    transfert.fichier_bon_reception = fichier
    transfert.hash_reception = empreinte
    transfert.mouvement_entree = mvt_entree
    transfert.save()
    return transfert


@transaction.atomic
def ouvrir_inventaire(projet, *, auteur, request=None) -> SessionInventaire:
    """Ouvre une session d'inventaire physique au niveau du chantier."""
    exiger_acces_projet_stock(auteur, projet, request)
    if SessionInventaire.objects.filter(
        projet=projet, statut=StatutSessionInventaire.BROUILLON
    ).exists():
        raise ErreurMetier(_("Une session d'inventaire est déjà en cours sur ce chantier."))

    ref = generer_reference_stock(SessionInventaire, "INV")
    session = SessionInventaire.objects.create(
        reference=ref,
        projet=projet,
        lot=None,
        magasinier=auteur,
        cree_par=auteur,
    )
    articles = ArticleCatalogue.objects.filter(est_actif=True).order_by("code")
    for art in articles:
        theorique = solde_article_chantier(projet.pk, art.pk)
        if theorique != Decimal("0.000"):
            LigneInventaire.objects.create(
                session_inventaire=session,
                article=art,
                stock_theorique=theorique,
                stock_compte=theorique,
                cree_par=auteur,
            )
    return session


@transaction.atomic
def enregistrer_comptage(
    session: SessionInventaire, donnees: dict, *, auteur, request=None
) -> SessionInventaire:
    """Enregistre les quantités physiquement comptées lors d'un inventaire."""
    session = SessionInventaire.objects.select_for_update().get(pk=session.pk)
    exiger_acces_projet_stock(auteur, session.projet, request)
    if session.statut != StatutSessionInventaire.BROUILLON:
        raise ErreurMetier(_("Cette session d'inventaire n'est plus modifiable."))

    if "commentaire" in donnees:
        session.commentaire = (donnees["commentaire"] or "").strip()
        session.save(update_fields=["commentaire", "modifie_le"])

    for item in donnees.get("lignes") or []:
        art = item["article"]
        ligne, _cree = LigneInventaire.objects.get_or_create(
            session_inventaire=session,
            article=art,
            supprime_le__isnull=True,
            defaults={
                "stock_theorique": solde_article_chantier(session.projet_id, art.pk),
                "stock_compte": item["stock_compte"],
                "cree_par": auteur,
            },
        )
        ligne.stock_compte = item["stock_compte"]
        if "commentaire" in item:
            ligne.commentaire = (item["commentaire"] or "").strip()
        ligne.save(update_fields=["stock_compte", "commentaire", "modifie_le"])

    session.calculer_ecarts()
    return session


@transaction.atomic
def valider_inventaire(
    session: SessionInventaire, commentaire: str = "", *, auteur, request=None
) -> SessionInventaire:
    """Valide la session d'inventaire et crée les mouvements d'ajustement."""
    session = SessionInventaire.objects.select_for_update().get(pk=session.pk)
    exiger_acces_projet_stock(auteur, session.projet, request)
    entreprise = entreprise_courante()
    if (
        not getattr(entreprise, "mode_equipe_reduite", False)
        and str(session.magasinier_id) == str(auteur.pk)
    ):
        raise RequeteRefusee(
            "La séparation des tâches interdit de valider votre propre inventaire."
        )
    session.valider_et_cloturer(auteur, commentaire=commentaire)
    return session
