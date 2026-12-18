"""Tests de liaison entre le Journal de chantier (F2), les Stocks et le Parc Engins/Matériel."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from apps.accounts.models import Role, Utilisateur
from apps.accounts.services.roles import initialiser_roles_par_defaut
from apps.chantier.selectors.journal import preparation, reference
from apps.chantier.services.journal import (
    RapportIncomplet,
    _synchroniser_demande_appro_du_journal,
    _synchroniser_stocks_et_parc_sur_approbation,
    creer_journal,
    signer_journal,
    soumettre_journal,
    statut_journal,
)
from apps.core.enums import (
    CategorieArticle,
    ModeExecution,
    RoleGlobal,
    RoleProjet,
    SourceMouvementStock,
    StatutDemandeAppro,
    StatutEquipementParc,
    StatutProjet,
    StatutUtilisateur,
    TypeDetentionEquipement,
    TypeEquipementParc,
    TypeInterventionEquipement,
    TypeMouvementStock,
    UniteMesure,
)
from apps.projets.models import (
    AffectationEquipeElement,
    AffectationProjet,
    Element,
    EquipeChantier,
    MembreEquipeChantier,
    ModeMesure,
    NiveauProjet,
    PersonneMainOeuvre,
    Projet,
)
from apps.stock.models import (
    ArticleCatalogue,
    DemandeApprovisionnement,
    EquipementParc,
    InterventionEquipement,
    MobilisationEquipement,
    MouvementStock,
)
from apps.stock.selectors.equipements import lister_equipements
from apps.stock.selectors.etat import solde_article_chantier
from apps.stock.services.equipements import creer_equipement, modifier_equipement


def _utilisateur(email: str, prenom: str, nom: str, role_code: str) -> Utilisateur:
    role = Role.objects.filter(code__iexact=role_code, supprime_le__isnull=True).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom=prenom,
        nom=nom,
        role_global=role_code,
        role=role,
        statut=StatutUtilisateur.ACTIF,
    )


@pytest.fixture
def contexte_liaison(db, entreprise_demo):
    initialiser_roles_par_defaut()
    dg = _utilisateur(
        f"dg-{uuid.uuid4().hex[:6]}@demo.ci", "Ali", "Diallo", RoleGlobal.DIRECTEUR_GENERAL
    )
    cp = _utilisateur(f"cp-{uuid.uuid4().hex[:6]}@demo.ci", "Awa", "Koné", RoleGlobal.CHEF_PROJET)
    ct = _utilisateur(
        f"ct-{uuid.uuid4().hex[:6]}@demo.ci", "Moussa", "Traoré", RoleGlobal.CONDUCTEUR_TRAVAUX
    )
    cc = _utilisateur(
        f"cc-{uuid.uuid4().hex[:6]}@demo.ci", "Kouadio", "Yao", RoleGlobal.CHEF_CHANTIER
    )

    projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:4].upper()}",
        nom="Résidence Plateau",
        ville="Abidjan",
        statut=StatutProjet.EN_COURS,
        budget_initial_montant=10_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=cp,
        conducteur_travaux=ct,
    )
    Projet.objects.filter(pk=projet.pk).update(
        cree_le=datetime(2026, 10, 1, 8, 0, tzinfo=ZoneInfo("Africa/Abidjan"))
    )
    projet.refresh_from_db()

    debut = date(2026, 10, 1)
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cp, role_projet=RoleProjet.CHEF_PROJET, date_debut=debut
    )
    AffectationProjet.objects.create(
        projet=projet, utilisateur=ct, role_projet=RoleProjet.CONDUCTEUR_TRAVAUX, date_debut=debut
    )
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cc, role_projet=RoleProjet.CHEF_CHANTIER, date_debut=debut
    )

    niv_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot", alerter=True)
    niv_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche", alerter=False)
    lot = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Gros œuvre",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    tache = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle="Élévation murs",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m2",
        quantite_prevue=Decimal("100.000"),
        montant=5_000_000_00,
        date_debut_prevue=date(2026, 10, 5),
        date_fin_prevue=date(2026, 11, 30),
    )
    ouvrier = PersonneMainOeuvre.objects.create(prenom="Bakary", nom="Coulibaly", metier="Maçon")
    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Maçonnerie")
    MembreEquipeChantier.objects.create(
        equipe=equipe, personne=ouvrier, fonction="MACON", est_chef=True, date_arrivee=debut
    )
    AffectationEquipeElement.objects.create(equipe=equipe, element=lot)

    ciment = ArticleCatalogue.objects.create(
        code=f"CIM-{uuid.uuid4().hex[:4].upper()}",
        designation="Ciment CPJ 42.5",
        categorie=CategorieArticle.MATERIAU,
        unite_mesure=UniteMesure.SAC,
        seuil_alerte_defaut=Decimal("10.000"),
        cree_par=dg,
    )
    acier = ArticleCatalogue.objects.create(
        code=f"ACI-{uuid.uuid4().hex[:4].upper()}",
        designation="Acier HA 12",
        categorie=CategorieArticle.MATERIAU,
        unite_mesure=UniteMesure.TONNE,
        seuil_alerte_defaut=Decimal("1.000"),
        cree_par=dg,
    )
    MouvementStock.objects.create(
        projet=projet,
        article=ciment,
        type_mouvement=TypeMouvementStock.ENTREE,
        quantite=Decimal("50.000"),
        source=SourceMouvementStock.BRV,
        reference_piece="BRV-INIT-01",
        auteur=dg,
        date_mouvement=timezone.now(),
        motif="Entrée initiale de test pour consommation.",
    )

    pelle = EquipementParc.objects.create(
        code=f"ENG-{uuid.uuid4().hex[:4].upper()}",
        type_equipement=TypeEquipementParc.ENGIN,
        designation="Pelle hydraulique CAT",
        categorie="Terrassement",
        type_detention=TypeDetentionEquipement.PROPRE,
        statut=StatutEquipementParc.AFFECTE,
        projet_actuel=projet,
        cree_par=dg,
    )
    mob_pelle = MobilisationEquipement.objects.create(
        equipement=pelle,
        projet=projet,
        date_debut=date(2026, 10, 1),
        est_active=True,
    )
    compresseur = EquipementParc.objects.create(
        code=f"MAT-{uuid.uuid4().hex[:4].upper()}",
        type_equipement=TypeEquipementParc.MATERIEL,
        designation="Compresseur mobile Atlas",
        categorie="Outillage",
        type_detention=TypeDetentionEquipement.PROPRE,
        statut=StatutEquipementParc.DISPONIBLE,
        projet_actuel=None,
        cree_par=dg,
    )

    return {
        "dg": dg,
        "cp": cp,
        "ct": ct,
        "cc": cc,
        "projet": projet,
        "lot": lot,
        "tache": tache,
        "equipe": equipe,
        "ouvrier": ouvrier,
        "ciment": ciment,
        "acier": acier,
        "pelle": pelle,
        "mob_pelle": mob_pelle,
        "compresseur": compresseur,
    }


def _saisie_base(c: dict, jour: date) -> dict:
    return {
        "projet_id": str(c["projet"].id),
        "date": jour.isoformat(),
        "heure_debut": "08:00",
        "heure_fin": "17:00",
        "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
        "equipes": [
            {
                "equipe_id": str(c["equipe"].id),
                "presents": [str(c["ouvrier"].id)],
                "retards": [],
                "heures": 8,
            }
        ],
        "activites": [
            {
                "activite_id": str(c["tache"].id),
                "equipe_ids": [str(c["equipe"].id)],
                "quantite_jour": 10,
            }
        ],
        "note_redacteur": "Avancement conforme sur le chantier ce jour.",
    }


@pytest.mark.entreprise
def test_preparation_expose_stock_vivant_catalogue_et_parc_trie(contexte_liaison):
    c = contexte_liaison
    lundi = date(2026, 10, 26)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        prep = preparation(c["projet"], lundi, utilisateur=c["cc"])

    stock_ids = {m["materiau_id"]: m for m in prep["materiaux"]}
    assert str(c["ciment"].id) in stock_ids
    assert stock_ids[str(c["ciment"].id)]["stock_debut"] == 50.0
    assert str(c["acier"].id) not in stock_ids

    cat_ids = {m["materiau_id"] for m in prep["catalogue_articles"]}
    assert str(c["ciment"].id) in cat_ids
    assert str(c["acier"].id) in cat_ids

    eq_parc = prep["equipements_parc"]
    assert eq_parc[0]["equipement_id"] == str(c["pelle"].id)
    assert eq_parc[0]["est_affecte_ici"] is True
    assert eq_parc[0]["type_equipement"] == TypeEquipementParc.ENGIN
    ids_parc = {e["equipement_id"]: e for e in eq_parc}
    assert ids_parc[str(c["compresseur"].id)]["type_equipement"] == TypeEquipementParc.MATERIEL
    assert ids_parc[str(c["compresseur"].id)]["est_affecte_ici"] is False


@pytest.mark.entreprise
def test_soumission_bloque_materiaux_absents_ou_depassant_stock_et_besoins_hors_catalogue(
    contexte_liaison,
):
    c = contexte_liaison
    lundi = date(2026, 10, 26)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})

        # 1) Matériau sans article_id + besoin sans article_id + engin non rattaché
        saisie_invalide = {
            **_saisie_base(c, lundi),
            "materiaux": [{"designation": "Sable libre", "quantite_consommee": 5, "unite": "m3"}],
            "besoins": [
                {
                    "nature": "URGENT",
                    "designation": "Nouveau produit inventé",
                    "quantite": 3,
                    "unite": "U",
                }
            ],
            "equipements": [
                {
                    "cle": "eq-1",
                    "designation": "Bétonnière libre",
                    "propriete": "ENTREPRISE",
                    "heures_utilisation": 4,
                    "etat": "BON",
                }
            ],
        }
        with pytest.raises(RapportIncomplet) as exc1:
            soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie_invalide)
        assert "materiaux" in exc1.value.details
        assert "besoins" in exc1.value.details
        assert "equipements" in exc1.value.details

        # 2) Matériau à stock 0 (acier) ou cumul supérieur au stock disponible (30 + 25 > 50)
        saisie_depasse = {
            **_saisie_base(c, lundi),
            "materiaux": [
                {
                    "article_id": str(c["ciment"].id),
                    "designation": "x",
                    "quantite_consommee": 30,
                    "unite": "x",
                },
                {
                    "article_id": str(c["ciment"].id),
                    "designation": "x",
                    "quantite_consommee": 25,
                    "unite": "x",
                },
                {
                    "article_id": str(c["acier"].id),
                    "designation": "x",
                    "quantite_consommee": 1,
                    "unite": "x",
                },
            ],
        }
        with pytest.raises(RapportIncomplet) as exc2:
            soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie_depasse)
        assert "materiaux" in exc2.value.details
        assert len(exc2.value.details["materiaux"]) == 2


@pytest.mark.entreprise
def test_validation_cree_da_et_approbation_cree_sortie_et_sync_parc_idempotente_sans_entree(
    contexte_liaison,
):
    c = contexte_liaison
    lundi = date(2026, 10, 26)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})
        saisie = {
            **_saisie_base(c, lundi),
            "materiaux": [
                {
                    "article_id": str(c["ciment"].id),
                    "designation": "Saisie modifiée",
                    "quantite_consommee": 20,
                    "unite": "bidon",
                }
            ],
            "livraisons": [
                {
                    "fournisseur": "SOCIMAT",
                    "designation": c["ciment"].designation,
                    "quantite": 100,
                    "unite": "SAC",
                    "bon_livraison": "BL-777",
                    "heure": "10:30",
                    "conformite": "CONFORME",
                    "observation": "",
                }
            ],
            "besoins": [
                {
                    "nature": "RUPTURE",
                    "article_id": str(c["acier"].id),
                    "designation": "x",
                    "quantite": 5,
                    "unite": "x",
                    "observation": "Pour semelles zone A",
                },
                {
                    "nature": "URGENT",
                    "article_id": str(c["acier"].id),
                    "designation": "x",
                    "quantite": 3,
                    "unite": "x",
                    "observation": "Complément zone B",
                },
            ],
            "equipements": [
                {
                    "cle": "eq-pelle",
                    "equipement_id": str(c["pelle"].id),
                    "hors_parc": False,
                    "designation": "x",
                    "reference": "x",
                    "propriete": "LOCATION",
                    "heures_utilisation": 6,
                    "usage": "Fouilles",
                    "operateur": "Koffi",
                    "etat": "BON",
                    "duree_arret": None,
                    "observation": "",
                },
                {
                    "cle": "eq-comp",
                    "equipement_id": str(c["compresseur"].id),
                    "hors_parc": False,
                    "designation": "x",
                    "reference": "x",
                    "propriete": "LOCATION",
                    "heures_utilisation": None,
                    "usage": "Démolition",
                    "operateur": "Saliou",
                    "etat": "PANNE",
                    "duree_arret": 2.5,
                    "observation": "Courroie cassée sur compresseur",
                },
                {
                    "cle": "eq-hors",
                    "equipement_id": None,
                    "hors_parc": True,
                    "designation": "Niveau laser chantier",
                    "reference": "OUT-9",
                    "propriete": "ENTREPRISE",
                    "heures_utilisation": 4,
                    "usage": "Implantation",
                    "operateur": "Bakary",
                    "etat": "BON",
                    "duree_arret": None,
                    "observation": "",
                },
            ],
        }
        journal = soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie)
        assert statut_journal(journal) == "SOUMIS"

        # Vérifier verrouillage canonique des libellés et unités
        assert journal.saisie["materiaux"][0]["designation"] == "Ciment CPJ 42.5"
        assert journal.saisie["materiaux"][0]["unite"] == UniteMesure.SAC
        assert journal.saisie["equipements"][0]["reference"] == c["pelle"].code
        assert journal.saisie["equipements"][0]["propriete"] == "ENTREPRISE"

        # Aucune entrée stock ni DA créée avant validation
        assert (
            MouvementStock.objects.filter(
                projet=c["projet"], type_mouvement=TypeMouvementStock.ENTREE
            ).count()
            == 1
        )
        assert DemandeApprovisionnement.objects.filter(projet=c["projet"]).count() == 0

        nb_articles_avant = ArticleCatalogue.objects.count()
        journal = signer_journal(
            journal=journal, utilisateur=c["ct"], etape="VALIDATION", commentaire="OK"
        )
        assert statut_journal(journal) == "VALIDE"

        # Validation -> 1 DA EN_ATTENTE créée et 0 nouvel article au catalogue
        assert ArticleCatalogue.objects.count() == nb_articles_avant
        das = DemandeApprovisionnement.objects.filter(projet=c["projet"])
        assert das.count() == 1
        da = das.first()
        assert da.statut == StatutDemandeAppro.EN_ATTENTE
        assert da.lignes.count() == 1
        ligne_da = da.lignes.first()
        assert ligne_da.article_id == c["acier"].id
        assert ligne_da.quantite_demandee == Decimal("8.000")

        # Approbation -> SORTIE F2 + heures parc + intervention panne (zéro ENTREE)
        journal = signer_journal(
            journal=journal, utilisateur=c["cp"], etape="APPROBATION", commentaire="Approuvé"
        )
        assert statut_journal(journal) == "APPROUVE"
        assert (
            MouvementStock.objects.filter(
                projet=c["projet"], type_mouvement=TypeMouvementStock.ENTREE
            ).count()
            == 1
        )

        ref = reference(journal)
        sorties = MouvementStock.objects.filter(
            projet=c["projet"],
            type_mouvement=TypeMouvementStock.SORTIE,
            source=SourceMouvementStock.F2,
            reference_piece=ref,
        )
        assert sorties.count() == 1
        assert sorties.first().quantite == Decimal("20.000")
        assert solde_article_chantier(c["projet"].id, c["ciment"].id) == Decimal("30.000")

        c["mob_pelle"].refresh_from_db()
        assert c["mob_pelle"].heures_cumulees == Decimal("6.00")

        c["compresseur"].refresh_from_db()
        assert c["compresseur"].statut == StatutEquipementParc.EN_PANNE
        assert (
            InterventionEquipement.objects.filter(
                equipement=c["compresseur"], type_intervention=TypeInterventionEquipement.PANNE
            ).count()
            == 1
        )

        # Idempotence stricte si rappelé
        _synchroniser_demande_appro_du_journal(journal)
        _synchroniser_stocks_et_parc_sur_approbation(journal, c["cp"])
        assert DemandeApprovisionnement.objects.filter(projet=c["projet"]).count() == 1
        assert sorties.count() == 1
        c["mob_pelle"].refresh_from_db()
        assert c["mob_pelle"].heures_cumulees == Decimal("6.00")
        assert (
            InterventionEquipement.objects.filter(equipement=c["compresseur"]).count() == 1
        )


@pytest.mark.entreprise
def test_type_equipement_engin_et_materiel_service(contexte_liaison):
    c = contexte_liaison
    engin = creer_equipement(
        {
            "code": f"NIV-{uuid.uuid4().hex[:4].upper()}",
            "type_equipement": TypeEquipementParc.MATERIEL,
            "designation": "Bétonnière 350L",
            "categorie": "Petit matériel",
            "type_detention": TypeDetentionEquipement.PROPRE,
        },
        auteur=c["dg"],
    )
    assert engin.type_equipement == TypeEquipementParc.MATERIEL

    modifier_equipement(engin, {"type_equipement": TypeEquipementParc.ENGIN}, auteur=c["dg"])
    engin.refresh_from_db()
    assert engin.type_equipement == TypeEquipementParc.ENGIN

    liste = lister_equipements(c["dg"])
    par_id = {e["id"]: e for e in liste["results"]}
    assert par_id[str(engin.id)]["type_equipement"] == TypeEquipementParc.ENGIN
