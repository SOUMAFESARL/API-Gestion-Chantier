"""Selectors du stock unifié par chantier, ruptures et flux d'approvisionnement."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from apps.core.droits import peut_voir_montants
from apps.core.enums import (
    StatutBonCommande,
    StatutDemandeAppro,
    StatutTransfertStock,
)
from apps.core.purger_montants import purger_montants_stock
from apps.entreprises.selectors import entreprise_courante
from apps.stock.models import (
    AchatDirectTerrain,
    ArticleCatalogue,
    BesoinMateriauElement,
    BonCommande,
    DemandeApprovisionnement,
    MouvementStock,
    ReceptionChantier,
    SessionInventaire,
    SeuilStockLot,
    TransfertStock,
)
from apps.stock.permissions import projets_autorises_stock
from apps.tiers.models import ArticleFournisseur

__all__ = [
    "calculer_alertes_ruptures",
    "calculer_soldes_chantier",
    "lister_etat_stock",
    "solde_article_chantier",
    "soldes_articles_projet_et_catalogue",
]


def _personne(user) -> dict | None:
    if user is None:
        return None
    nom = f"{getattr(user, 'prenom', '')} {getattr(user, 'nom', '')}".strip() or user.email
    return {"id": str(user.pk), "nom": nom}


def _url_fichier(fichier, request=None) -> str:
    if not fichier or not getattr(fichier, "name", ""):
        return ""
    try:
        url = fichier.url
    except Exception:
        return ""
    return request.build_absolute_uri(url) if request is not None else url


def solde_article_chantier(projet_id, article_id) -> Decimal:
    """Calcule le solde physique actuel d'un article sur un chantier."""
    total = Decimal("0.000")
    mouvements = MouvementStock.objects.filter(
        projet_id=projet_id, article_id=article_id
    ).only("type_mouvement", "quantite")
    for m in mouvements:
        total += m.quantite_signee
    return total


def calculer_soldes_chantier(
    projets_ids: list,
    articles_par_id: dict,
    *,
    voir_montants: bool,
) -> list[dict]:
    """Calcule le solde physique, le seuil et la valorisation par `(projet, article)`."""
    if not projets_ids:
        return []

    mouvements = (
        MouvementStock.objects.filter(projet_id__in=projets_ids)
        .select_related("projet", "article")
        .order_by("date_mouvement", "cree_le")
    )
    quantites: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0.000"))
    couts_unitaires: dict[tuple[str, str], int] = {}
    projets_noms: dict[str, str] = {}

    for m in mouvements:
        cle = (str(m.projet_id), str(m.article_id))
        projets_noms[str(m.projet_id)] = m.projet.nom
        quantites[cle] += m.quantite_signee
        if voir_montants and m.cout_unitaire_centimes is not None:
            couts_unitaires[cle] = int(m.cout_unitaire_centimes)

    # Derniers prix sur BC validés pour valorisation de secours
    if voir_montants:
        receptions = (
            ReceptionChantier.objects.filter(
                bon_commande__projet_id__in=projets_ids,
                flag_workflow_valide=True,
                flag_justificatif_present=True,
            )
            .select_related("bon_commande")
            .prefetch_related("lignes__ligne_bon_commande")
        )
        for rec in receptions:
            for lig in rec.lignes.all():
                if (
                    lig.supprime_le is None
                    and lig.ligne_bon_commande_id
                    and lig.ligne_bon_commande.prix_unitaire_centimes is not None
                ):
                    cle = (str(rec.bon_commande.projet_id), str(lig.article_id))
                    couts_unitaires.setdefault(
                        cle, int(lig.ligne_bon_commande.prix_unitaire_centimes)
                    )

    seuils_map: dict[tuple[str, str], dict] = {}
    for seuil in SeuilStockLot.objects.filter(
        projet_id__in=projets_ids, lot__isnull=True
    ).select_related("projet"):
        cle = (str(seuil.projet_id), str(seuil.article_id))
        projets_noms.setdefault(str(seuil.projet_id), seuil.projet.nom)
        seuils_map[cle] = {
            "seuil_minimum": float(seuil.seuil_minimum),
            "seuil_critique": (
                float(seuil.seuil_critique) if seuil.seuil_critique is not None else None
            ),
            "est_personnalise": seuil.est_personnalise,
        }
        quantites.setdefault(cle, Decimal("0.000"))

    resultat = []
    for cle, qte in sorted(quantites.items()):
        projet_id_str, article_id_str = cle
        article = articles_par_id.get(article_id_str)
        if article is None:
            continue
        seuil_info = seuils_map.get(cle)
        seuil_min = (
            seuil_info["seuil_minimum"]
            if seuil_info is not None
            else float(article.seuil_alerte_defaut)
        )
        en_alerte = float(qte) < seuil_min
        en_rupture = (
            seuil_info is not None
            and seuil_info["seuil_critique"] is not None
            and float(qte) <= seuil_info["seuil_critique"]
        )
        ligne = {
            "projet_id": projet_id_str,
            "projet_nom": projets_noms.get(projet_id_str, ""),
            "article_id": article_id_str,
            "quantite": float(qte),
            "seuil_minimum": seuil_min,
            "seuil_critique": seuil_info["seuil_critique"] if seuil_info else None,
            "seuil_personnalise": bool(seuil_info and seuil_info["est_personnalise"]),
            "en_alerte": en_alerte,
            "en_rupture": en_rupture,
        }
        if voir_montants:
            cu = couts_unitaires.get(cle)
            if cu is None and article.prix_unitaire_indicatif_centimes is not None:
                cu = int(article.prix_unitaire_indicatif_centimes)
            ligne["cout_unitaire_centimes"] = cu
            ligne["valorisation_centimes"] = (
                round(float(qte) * cu) if cu is not None and qte > 0 else 0
            )
        resultat.append(ligne)
    return resultat


def calculer_alertes_ruptures(
    projets_ids: list,
    soldes: list[dict],
    articles_fournisseurs: list[ArticleFournisseur],
    *,
    voir_montants: bool,
) -> list[dict]:
    """Croise besoins prévus des tâches non clôturées vs (solde + BC ouverts) et délai."""
    if not projets_ids:
        return []

    soldes_map = {
        (s["projet_id"], s["article_id"]): Decimal(str(s["quantite"])) for s in soldes
    }
    bc_ouverts_map: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0.000"))
    for bc in BonCommande.objects.filter(
        projet_id__in=projets_ids,
        statut__in=[
            StatutBonCommande.EMIS,
            StatutBonCommande.EN_ATTENTE_LIVRAISON,
            StatutBonCommande.RECU_PARTIELLEMENT,
        ],
    ).prefetch_related("lignes", "receptions__lignes"):
        livres_par_art: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
        for rec in bc.receptions.all():
            if (
                rec.supprime_le is None
                and rec.flag_workflow_valide
                and rec.flag_justificatif_present
            ):
                for lr in rec.lignes.all():
                    if lr.supprime_le is None:
                        livres_par_art[str(lr.article_id)] += lr.quantite_validee
        for lig in bc.lignes.all():
            if lig.supprime_le is None:
                reliquat = max(
                    Decimal("0.000"),
                    lig.quantite_commandee - livres_par_art.get(str(lig.article_id), Decimal("0")),
                )
                bc_ouverts_map[(str(bc.projet_id), str(lig.article_id))] += reliquat

    fournisseur_prefere: dict[str, ArticleFournisseur] = {}
    for af in articles_fournisseurs:
        art_id = str(af.article_id)
        if af.est_prefere or art_id not in fournisseur_prefere:
            fournisseur_prefere[art_id] = af

    aujourdhui = timezone.localdate()
    besoins = (
        BesoinMateriauElement.objects.filter(
            projet_id__in=projets_ids,
            element__cloture=False,
            element__est_actif=True,
        )
        .select_related("projet", "element", "article")
        .order_by("element__date_debut_prevue", "article__code")
    )

    alertes = []
    cumul_anterieur: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0.000"))
    for besoin in besoins:
        cle = (str(besoin.projet_id), str(besoin.article_id))
        disponible = (
            soldes_map.get(cle, Decimal("0.000"))
            + bc_ouverts_map.get(cle, Decimal("0.000"))
            - cumul_anterieur[cle]
        )
        cumul_anterieur[cle] += besoin.quantite_prevue
        manque = besoin.quantite_prevue - max(Decimal("0.000"), disponible)
        if manque <= Decimal("0.000"):
            continue

        af = fournisseur_prefere.get(str(besoin.article_id))
        delai_jours = af.delai_livraison_jours if af else 5
        date_debut = besoin.element.date_debut_prevue
        dans_fenetre = (
            date_debut is not None
            and date_debut <= (aujourdhui + timedelta(days=max(delai_jours, 5)))
        )
        entree = {
            "id": str(besoin.pk),
            "projet_id": str(besoin.projet_id),
            "projet_nom": besoin.projet.nom,
            "element_id": str(besoin.element_id),
            "element_libelle": besoin.element.libelle,
            "date_debut_tache": date_debut.isoformat() if date_debut else None,
            "article_id": str(besoin.article_id),
            "article_code": besoin.article.code,
            "article_libelle": besoin.article.designation,
            "unite": besoin.article.get_unite_mesure_display(),
            "quantite_prevue": float(besoin.quantite_prevue),
            "quantite_disponible": float(max(Decimal("0.000"), disponible)),
            "quantite_manquante": float(manque),
            "delai_livraison_jours": delai_jours,
            "critique": dans_fenetre,
            "fournisseur_suggere_id": str(af.tiers_id) if af else None,
            "fournisseur_suggere_nom": af.tiers.raison_sociale if af else None,
        }
        if voir_montants and af and af.prix_indicatif_centimes is not None:
            entree["prix_indicatif_centimes"] = af.prix_indicatif_centimes
        alertes.append(entree)
    return alertes


def journal_stock(projets_ids, article_id=None):
    mouvements = MouvementStock.objects.filter(projet_id__in=projets_ids)
    if article_id:
        mouvements = mouvements.filter(article_id=article_id)
    return mouvements.select_related("projet", "auteur").order_by(
        "-date_mouvement", "-cree_le", "-pk"
    )


def representer_mouvement(m, *, voir_montants):
    item_m = {
        "id": str(m.pk),
        "horodatage": m.date_mouvement.isoformat(),
        "projet_id": str(m.projet_id),
        "projet_nom": m.projet.nom,
        "article_id": str(m.article_id),
        "type": m.type_mouvement,
        "source": m.source,
        "quantite": float(m.quantite_signee),
        "reference": m.reference_piece,
        "auteur": _personne(m.auteur),
        "motif": m.motif,
        "projet_destination_id": (
            str(m.projet_destination_id) if m.projet_destination_id else None
        ),
        "parent_id": str(m.mouvement_parent_id) if m.mouvement_parent_id else None,
    }
    if voir_montants and m.cout_unitaire_centimes is not None:
        item_m["cout_unitaire_centimes"] = m.cout_unitaire_centimes
    return item_m


def consulter_stock(user, request, rubrique, *, projet_id=None, article_id=None):
    projets = projets_autorises_stock(user, request)
    if projet_id:
        projets = projets.filter(pk=projet_id)
    ids = projets.values_list("pk", flat=True)
    if rubrique == "journal":
        return journal_stock(ids, article_id)

    ids = list(ids)
    if not ids:
        return []
    voir = peut_voir_montants(user, request)
    articles = ArticleCatalogue.objects.all()
    if article_id:
        articles = articles.filter(pk=article_id)
    soldes = calculer_soldes_chantier(
        ids, {str(a.pk): a for a in articles}, voir_montants=voir
    )
    if rubrique == "soldes":
        return soldes
    fournisseurs = ArticleFournisseur.objects.select_related("tiers").order_by(
        "-est_prefere", "tiers__raison_sociale"
    )
    if article_id:
        fournisseurs = fournisseurs.filter(article_id=article_id)
    alertes = calculer_alertes_ruptures(ids, soldes, fournisseurs, voir_montants=voir)
    if article_id:
        return [a for a in alertes if a["article_id"] == str(article_id)]
    return alertes


def lister_etat_stock(user, request=None) -> dict:
    """Assemble la vue complète du stock de chantier pour le frontend sans N+1."""
    voir_montants = peut_voir_montants(user, request)
    projets = list(projets_autorises_stock(user, request).order_by("reference", "nom"))
    projets_ids = [p.pk for p in projets]

    articles_qs = ArticleCatalogue.objects.all().order_by("code")
    articles_liste = list(articles_qs)
    articles_par_id = {str(a.pk): a for a in articles_liste}

    af_liste = list(
        ArticleFournisseur.objects.select_related("tiers", "article").order_by(
            "-est_prefere", "tiers__raison_sociale"
        )
    )

    articles_data = []
    for a in articles_liste:
        item = {
            "id": str(a.pk),
            "code": a.code,
            "designation": a.designation,
            "categorie": a.categorie,
            "famille": a.famille,
            "unite": a.get_unite_mesure_display(),
            "unite_code": a.unite_mesure,
            "seuil_defaut": float(a.seuil_alerte_defaut),
            "description": a.description,
            "actif": a.est_actif,
        }
        if voir_montants:
            item["prix_unitaire_indicatif_centimes"] = a.prix_unitaire_indicatif_centimes
        articles_data.append(item)

    af_data = []
    for af in af_liste:
        item = {
            "id": str(af.pk),
            "tiers_id": str(af.tiers_id),
            "tiers_nom": af.tiers.raison_sociale,
            "article_id": str(af.article_id),
            "reference_fournisseur": af.reference_fournisseur,
            "delai_livraison_jours": af.delai_livraison_jours,
            "est_prefere": af.est_prefere,
        }
        if voir_montants:
            item["prix_indicatif_centimes"] = af.prix_indicatif_centimes
        af_data.append(item)

    soldes = calculer_soldes_chantier(
        projets_ids, articles_par_id, voir_montants=voir_montants
    )
    ruptures = calculer_alertes_ruptures(
        projets_ids, soldes, af_liste, voir_montants=voir_montants
    )

    demandes_data = []
    for da in (
        DemandeApprovisionnement.objects.filter(projet_id__in=projets_ids)
        .select_related("projet", "emetteur", "annule_par")
        .prefetch_related("lignes", "bons_commande__lignes")
    ):
        commandees: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
        for bc in da.bons_commande.all():
            if bc.supprime_le is None and bc.statut != StatutBonCommande.ANNULE:
                for lb in bc.lignes.all():
                    if lb.supprime_le is None:
                        commandees[str(lb.article_id)] += lb.quantite_commandee
        demandes_data.append(
            {
                "id": str(da.pk),
                "reference": da.reference,
                "projet_id": str(da.projet_id),
                "projet_nom": da.projet.nom,
                "emetteur": _personne(da.emetteur),
                "emise_le": da.date_emission.isoformat() if da.date_emission else None,
                "date_souhaitee": da.date_souhaitee.isoformat() if da.date_souhaitee else None,
                "observation": da.observation,
                "statut": da.statut,
                "lignes": [
                    {
                        "article_id": str(lig.article_id),
                        "quantite_demandee": float(lig.quantite_demandee),
                        "quantite_commandee": float(commandees.get(str(lig.article_id), 0)),
                    }
                    for lig in da.lignes.all()
                    if lig.supprime_le is None
                ],
                "annulation": (
                    {
                        "motif": da.motif_annulation,
                        "par": _personne(da.annule_par),
                        "le": da.date_annulation.isoformat() if da.date_annulation else "",
                    }
                    if da.statut == StatutDemandeAppro.ANNULEE
                    else None
                ),
            }
        )

    commandes_data = []
    for bc in (
        BonCommande.objects.filter(projet_id__in=projets_ids)
        .select_related(
            "projet",
            "fournisseur",
            "emetteur",
            "demande_appro",
            "cloture_par",
            "annule_par",
            "da_residuelle",
        )
        .prefetch_related("lignes", "receptions__lignes")
    ):
        livrees: dict[str, Decimal] = defaultdict(lambda: Decimal("0.000"))
        for rec in bc.receptions.all():
            if (
                rec.supprime_le is None
                and rec.flag_workflow_valide
                and rec.flag_justificatif_present
            ):
                for lr in rec.lignes.all():
                    if lr.supprime_le is None:
                        livrees[str(lr.article_id)] += lr.quantite_validee
        lignes_bc = []
        total_bc = 0
        a_prix = False
        for lb in bc.lignes.all():
            if lb.supprime_le is not None:
                continue
            item_lb = {
                "id": str(lb.pk),
                "article_id": str(lb.article_id),
                "quantite_commandee": float(lb.quantite_commandee),
                "quantite_livree": float(livrees.get(str(lb.article_id), 0)),
            }
            if voir_montants:
                item_lb["prix_unitaire_centimes"] = lb.prix_unitaire_centimes
                if lb.prix_unitaire_centimes is not None:
                    a_prix = True
                    total_bc += round(float(lb.quantite_commandee) * lb.prix_unitaire_centimes)
            lignes_bc.append(item_lb)
        item_bc = {
            "id": str(bc.pk),
            "reference": bc.reference,
            "origine": bc.origine,
            "demande_id": str(bc.demande_appro_id) if bc.demande_appro_id else None,
            "demande_reference": bc.demande_appro.reference if bc.demande_appro_id else None,
            "projet_id": str(bc.projet_id),
            "projet_nom": bc.projet.nom,
            "fournisseur_id": str(bc.fournisseur_id) if bc.fournisseur_id else None,
            "fournisseur_nom": bc.fournisseur.raison_sociale if bc.fournisseur_id else "",
            "emetteur": _personne(bc.emetteur),
            "emis_le": bc.date_emission.isoformat() if bc.date_emission else None,
            "date_livraison_prevue": (
                bc.date_livraison_prevue.isoformat() if bc.date_livraison_prevue else None
            ),
            "statut": bc.statut,
            "observation": bc.observation,
            "lignes": lignes_bc,
            "receptions_ids": [
                str(r.pk) for r in bc.receptions.all() if r.supprime_le is None
            ],
            "cloture": (
                {
                    "motif": bc.motif_cloture,
                    "par": _personne(bc.cloture_par),
                    "le": bc.date_cloture_manuelle.isoformat() if bc.date_cloture_manuelle else "",
                    "demande_residuelle": (
                        bc.da_residuelle.reference if bc.da_residuelle_id else None
                    ),
                }
                if bc.est_cloture_manuellement
                else None
            ),
            "annulation": (
                {
                    "motif": bc.motif_annulation,
                    "par": _personne(bc.annule_par),
                    "le": bc.date_annulation.isoformat() if bc.date_annulation else "",
                }
                if bc.statut == StatutBonCommande.ANNULE
                else None
            ),
        }
        if voir_montants:
            item_bc["montant_total_centimes"] = total_bc if a_prix else None
        commandes_data.append(item_bc)

    receptions_data = []
    for rec in (
        ReceptionChantier.objects.filter(bon_commande__projet_id__in=projets_ids)
        .select_related(
            "bon_commande",
            "bon_commande__projet",
            "bon_commande__fournisseur",
            "magasinier",
            "valide_par_ct",
            "valide_par_cp",
            "rejete_par",
        )
        .prefetch_related("lignes__ligne_bon_commande")
    ):
        lignes_rec = []
        for lr in rec.lignes.all():
            if lr.supprime_le is not None:
                continue
            qte_att = (
                float(lr.ligne_bon_commande.quantite_commandee)
                if lr.ligne_bon_commande_id
                else float(lr.quantite_recue)
            )
            lignes_rec.append(
                {
                    "article_id": str(lr.article_id),
                    "quantite_attendue": qte_att,
                    "quantite_recue": float(lr.quantite_recue),
                    "quantite_validee": float(lr.quantite_validee),
                    "conforme": lr.conforme,
                    "motif": lr.motif_non_conformite,
                    "surplus": float(lr.quantite_recue) > qte_att,
                }
            )
        receptions_data.append(
            {
                "id": str(rec.pk),
                "reference": rec.numero_brv or f"REC-{str(rec.pk)[:8].upper()}",
                "numero_brv": rec.numero_brv or None,
                "bon_commande_id": str(rec.bon_commande_id),
                "bon_commande_reference": rec.bon_commande.reference,
                "projet_id": str(rec.bon_commande.projet_id),
                "projet_nom": rec.bon_commande.projet.nom,
                "fournisseur_nom": (
                    rec.bon_commande.fournisseur.raison_sociale
                    if rec.bon_commande.fournisseur_id
                    else ""
                ),
                "est_equipement": rec.est_equipement,
                "magasinier": _personne(rec.magasinier),
                "recue_le": rec.date_reception.isoformat() if rec.date_reception else None,
                "statut": rec.statut,
                "flag_workflow_valide": rec.flag_workflow_valide,
                "flag_justificatif_present": rec.flag_justificatif_present,
                "observation": rec.observation,
                "photos": rec.photos,
                "justificatif": (
                    {
                        "nom": rec.fichier_justificatif.name.split("/")[-1],
                        "url": _url_fichier(rec.fichier_justificatif, request),
                        "hash": rec.hash_sha256,
                    }
                    if rec.fichier_justificatif and rec.hash_sha256
                    else None
                ),
                "validation_ct": (
                    {
                        "par": _personne(rec.valide_par_ct),
                        "le": rec.date_validation_ct.isoformat() if rec.date_validation_ct else "",
                        "commentaire": rec.commentaire_ct,
                    }
                    if rec.valide_par_ct_id
                    else None
                ),
                "validation_cp": (
                    {
                        "par": _personne(rec.valide_par_cp),
                        "le": rec.date_validation_cp.isoformat() if rec.date_validation_cp else "",
                        "commentaire": rec.commentaire_cp,
                    }
                    if rec.valide_par_cp_id
                    else None
                ),
                "rejet": (
                    {
                        "motif": rec.motif_rejet,
                        "par": _personne(rec.rejete_par),
                        "le": rec.date_rejet.isoformat() if rec.date_rejet else "",
                    }
                    if rec.rejete_par_id
                    else None
                ),
                "lignes": lignes_rec,
            }
        )

    achats_directs_data = []
    for ad in (
        AchatDirectTerrain.objects.filter(projet_id__in=projets_ids)
        .select_related("projet", "article", "fournisseur", "acheteur", "controle_par")
    ):
        item_ad = {
            "id": str(ad.pk),
            "reference": ad.reference,
            "projet_id": str(ad.projet_id),
            "projet_nom": ad.projet.nom,
            "article_id": str(ad.article_id),
            "fournisseur_id": str(ad.fournisseur_id) if ad.fournisseur_id else None,
            "fournisseur_nom": (
                ad.fournisseur.raison_sociale if ad.fournisseur_id else ad.fournisseur_nom_libre
            ),
            "quantite": float(ad.quantite),
            "date_achat": ad.date_achat.isoformat() if ad.date_achat else None,
            "acheteur": _personne(ad.acheteur),
            "observation": ad.observation,
            "justificatif_url": _url_fichier(ad.fichier_justificatif, request),
            "hash_sha256": ad.hash_sha256,
            "statut_controle": ad.statut_controle,
            "controle_par": _personne(ad.controle_par),
            "date_controle": ad.date_controle.isoformat() if ad.date_controle else None,
            "commentaire_controle": ad.commentaire_controle,
        }
        if voir_montants:
            item_ad["prix_unitaire_centimes"] = ad.prix_unitaire_centimes
            item_ad["montant_total_centimes"] = ad.montant_total_centimes
        achats_directs_data.append(item_ad)

    transferts_data = [
        {
            "id": str(tr.pk),
            "reference": tr.reference,
            "projet_source_id": str(tr.projet_source_id),
            "projet_source_nom": tr.projet_source.nom,
            "projet_destination_id": str(tr.projet_destination_id),
            "projet_destination_nom": tr.projet_destination.nom,
            "article_id": str(tr.article_id),
            "quantite_expediee": float(tr.quantite_expediee),
            "quantite_recue": float(tr.quantite_recue) if tr.quantite_recue is not None else None,
            "statut": tr.statut,
            "expedie_par": _personne(tr.expedie_par),
            "date_expedition": tr.date_expedition.isoformat() if tr.date_expedition else None,
            "motif": tr.motif,
            "recu_par": _personne(tr.recu_par),
            "date_reception": tr.date_reception.isoformat() if tr.date_reception else None,
            "motif_ecart": tr.motif_ecart,
            "en_transit": tr.statut == StatutTransfertStock.EN_TRANSIT,
        }
        for tr in TransfertStock.objects.filter(
            projet_source_id__in=projets_ids
        ).select_related("projet_source", "projet_destination", "expedie_par", "recu_par")
        | TransfertStock.objects.filter(
            projet_destination_id__in=projets_ids
        ).select_related("projet_source", "projet_destination", "expedie_par", "recu_par")
    ]

    mouvements_data = [
        representer_mouvement(m, voir_montants=voir_montants)
        for m in journal_stock(projets_ids)[:500]
    ]

    inventaires_data = [
        {
            "id": str(inv.pk),
            "reference": inv.reference,
            "projet_id": str(inv.projet_id),
            "projet_nom": inv.projet.nom,
            "magasinier": _personne(inv.magasinier),
            "ouverte_le": inv.date_inventaire.isoformat() if inv.date_inventaire else None,
            "statut": inv.statut,
            "a_depassement_seuil": inv.a_depassement_seuil,
            "commentaire": inv.commentaire,
            "lignes": [
                {
                    "article_id": str(li.article_id),
                    "stock_theorique": float(li.stock_theorique),
                    "stock_compte": float(li.stock_compte),
                    "ecart": float(li.ecart),
                    "ecart_pct": float(li.ecart_pourcentage),
                    "statut": li.statut,
                    "commentaire": li.commentaire,
                }
                for li in inv.lignes.all()
                if li.supprime_le is None
            ],
            "validation": (
                {
                    "par": _personne(inv.valideur_cp),
                    "le": inv.date_cloture.isoformat() if inv.date_cloture else "",
                }
                if inv.valideur_cp_id
                else None
            ),
        }
        for inv in SessionInventaire.objects.filter(projet_id__in=projets_ids)
        .select_related("projet", "magasinier", "valideur_cp")
        .prefetch_related("lignes")
    ]

    entreprise = entreprise_courante()
    reglages = {
        "mode_equipe_reduite": bool(getattr(entreprise, "mode_equipe_reduite", False)),
    }
    if voir_montants:
        reglages["seuil_achat_direct_centimes"] = int(
            getattr(entreprise, "seuil_achat_direct_centimes", 25_000_000) or 0
        )

    charge = {
        "lu_le": timezone.now().isoformat(),
        "peut_voir_montants": voir_montants,
        "reglages": reglages,
        "articles": articles_data,
        "articles_fournisseurs": af_data,
        "soldes": soldes,
        "ruptures": ruptures,
        "demandes": demandes_data,
        "commandes": commandes_data,
        "receptions": receptions_data,
        "achats_directs": achats_directs_data,
        "transferts": transferts_data,
        "mouvements": mouvements_data,
        "inventaires": inventaires_data,
    }
    if not voir_montants:
        return purger_montants_stock(charge)
    return charge


def soldes_articles_projet_et_catalogue(projet) -> dict[str, list[dict]]:
    """Retourne les articles en stock sur un projet (> 0) et le catalogue actif complet."""
    articles = list(ArticleCatalogue.objects.filter(est_actif=True).order_by("designation", "code"))
    articles_par_id = {str(a.pk): a for a in articles}
    soldes_bruts = (
        calculer_soldes_chantier([projet.pk], articles_par_id, voir_montants=False)
        if articles_par_id
        else []
    )
    soldes_map = {s["article_id"]: s for s in soldes_bruts}

    materiaux_en_stock: list[dict] = []
    catalogue_articles: list[dict] = []
    for art in articles:
        art_id = str(art.pk)
        info = soldes_map.get(art_id)
        solde = float(info["quantite"]) if info else 0.0
        seuil_info = info.get("seuil_minimum") if info else None
        seuil = float(seuil_info if seuil_info is not None else (art.seuil_alerte_defaut or 0))
        entree = {
            "materiau_id": art_id,
            "code": art.code,
            "designation": art.designation,
            "categorie": art.categorie,
            "unite": art.unite_mesure,
            "stock_debut": solde,
            "seuil_alerte": seuil,
        }
        catalogue_articles.append(entree)
        if solde > 0:
            materiaux_en_stock.append(entree)

    return {
        "materiaux": materiaux_en_stock,
        "catalogue_articles": catalogue_articles,
    }
