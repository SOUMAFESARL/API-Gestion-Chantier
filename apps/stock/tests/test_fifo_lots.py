"""Tests de valorisation chronologique (ancien stock puis nouveau stock) des lots de stock."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.accounts.models import Role, Utilisateur
from apps.accounts.services.roles import initialiser_roles_par_defaut
from apps.core.contexte import contexte_entreprise
from apps.core.enums import (
    CategorieArticle,
    RoleGlobal,
    StatutEntreprise,
    StatutProjet,
    StatutUtilisateur,
    TypeMouvementStock,
    UniteMesure,
)
from apps.core.purger_montants import purger_montants_stock
from apps.entreprises.models import Entreprise
from apps.projets.models import Projet
from apps.stock.models import ArticleCatalogue, MouvementStock
from apps.stock.selectors.etat import calculer_soldes_chantier
from apps.stock.services.flux import (
    confirmer_reception_transfert,
    creer_mouvement_manuel,
    enregistrer_stock_initial,
    expedier_transfert,
)


def _creer_dg(email: str) -> Utilisateur:
    role = Role.objects.filter(
        code__iexact=RoleGlobal.DIRECTEUR_GENERAL, supprime_le__isnull=True
    ).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom="Ali",
        nom="Diallo",
        role_global=RoleGlobal.DIRECTEUR_GENERAL,
        role=role,
        statut=StatutUtilisateur.ACTIF,
    )


@pytest.fixture(scope="module")
def _catalogue_permissions_pret(django_db_setup, django_db_blocker):
    from django.core.management import call_command

    with django_db_blocker.unblock():
        call_command("synchroniser_catalogue_permissions")


@pytest.fixture
def contexte_fifo(db, _catalogue_permissions_pret):
    from django.core.management import call_command

    entreprise, _ = Entreprise.objects.get_or_create(
        slug=f"fifo-{uuid.uuid4().hex[:6]}",
        defaults={
            "raison_sociale": "Entreprise FIFO",
            "email_contact": "fifo@demo.ci",
            "statut": StatutEntreprise.ACTIF,
        },
    )
    with contexte_entreprise(entreprise):
        initialiser_roles_par_defaut()
        call_command("propager_roles_systeme")
        dg = _creer_dg(f"dg-{uuid.uuid4().hex[:6]}@demo.ci")
        projet_a = Projet.objects.create(
            reference=f"PRJ-A-{uuid.uuid4().hex[:4].upper()}",
            nom="Chantier A",
            ville="Abidjan",
            statut=StatutProjet.EN_COURS,
            budget_initial_montant=50_000_000_00,
            date_debut_prevue=date(2026, 10, 1),
            date_fin_prevue=date(2026, 12, 31),
            chef_projet=dg,
            conducteur_travaux=dg,
        )
        projet_b = Projet.objects.create(
            reference=f"PRJ-B-{uuid.uuid4().hex[:4].upper()}",
            nom="Chantier B",
            ville="Bouaké",
            statut=StatutProjet.EN_COURS,
            budget_initial_montant=30_000_000_00,
            date_debut_prevue=date(2026, 10, 1),
            date_fin_prevue=date(2026, 12, 31),
            chef_projet=dg,
            conducteur_travaux=dg,
        )
        ciment = ArticleCatalogue.objects.create(
            code=f"CIM-{uuid.uuid4().hex[:4].upper()}",
            designation="Ciment CPJ 45",
            categorie=CategorieArticle.MATERIAU,
            unite_mesure=UniteMesure.SAC,
            seuil_alerte_defaut=Decimal("5.000"),
            prix_unitaire_indicatif_centimes=500_000,  # 5 000 FCFA
        )
        yield {"dg": dg, "projet_a": projet_a, "projet_b": projet_b, "ciment": ciment}


def _entree_datee(projet, article, auteur, qte, cu, dt: datetime, ref: str):
    return MouvementStock.objects.create(
        projet=projet,
        article=article,
        type_mouvement=TypeMouvementStock.ENTREE,
        quantite=Decimal(str(qte)),
        cout_unitaire_centimes=cu,
        source="BRV",
        reference_piece=ref,
        auteur=auteur,
        date_mouvement=dt,
        motif=f"Réception {ref}",
        cree_par=auteur,
    )


def test_separation_ancien_nouveau_stock_et_consommation_chronologique(contexte_fifo):
    dg = contexte_fifo["dg"]
    projet_a = contexte_fifo["projet_a"]
    ciment = contexte_fifo["ciment"]

    # 1. Reprise de stock initial sans coût saisi : fige 5 000 FCFA
    with patch("apps.stock.permissions.a_permission", return_value=True):
        m_init = enregistrer_stock_initial(
            {
                "projet": projet_a,
                "article": ciment,
                "quantite": Decimal("10.000"),
                "cout_unitaire_centimes": None,
                "motif": "Reprise stock initial ciment ancien tarif",
            },
            auteur=dg,
        )
    assert m_init.cout_unitaire_centimes == 500_000

    # 2. Hausse du prix catalogue à 6 000 FCFA : les anciens sacs gardent 5 000 FCFA
    ciment.prix_unitaire_indicatif_centimes = 600_000
    ciment.save(update_fields=["prix_unitaire_indicatif_centimes"])

    soldes_avant = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert len(soldes_avant) == 1
    assert soldes_avant[0]["cout_unitaire_centimes"] == 500_000
    assert soldes_avant[0]["valorisation_centimes"] == 5_000_000
    assert soldes_avant[0]["tranches_valorisation"] == [
        {
            "quantite": 10.0,
            "cout_unitaire_centimes": 500_000,
            "valorisation_centimes": 5_000_000,
        }
    ]

    # 3. Nouvelle entrée ultérieure à 6 000 FCFA : 10 anciens à 5 000 + 10 nouveaux à 6 000
    _entree_datee(
        projet_a,
        ciment,
        dg,
        10,
        600_000,
        timezone.now() + timedelta(minutes=1),
        "BRV-NEW-01",
    )
    soldes_mixtes = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert soldes_mixtes[0]["quantite"] == 20.0
    assert soldes_mixtes[0]["cout_unitaire_centimes"] == 550_000
    assert soldes_mixtes[0]["valorisation_centimes"] == 11_000_000
    assert soldes_mixtes[0]["tranches_valorisation"] == [
        {
            "quantite": 10.0,
            "cout_unitaire_centimes": 500_000,
            "valorisation_centimes": 5_000_000,
        },
        {
            "quantite": 10.0,
            "cout_unitaire_centimes": 600_000,
            "valorisation_centimes": 6_000_000,
        },
    ]

    # 4. Sortie de 6 sacs : consomme d'abord les anciens sacs à 5 000 FCFA
    with patch("apps.stock.permissions.a_permission", return_value=True):
        m_sortie1 = creer_mouvement_manuel(
            {
                "projet": projet_a,
                "article": ciment,
                "quantite": Decimal("6.000"),
                "motif": "Consommation fondations bâtiment A phase 1",
            },
            auteur=dg,
        )
    assert m_sortie1.cout_unitaire_centimes == 500_000

    soldes_apres1 = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert soldes_apres1[0]["quantite"] == 14.0
    assert soldes_apres1[0]["valorisation_centimes"] == 8_000_000
    assert soldes_apres1[0]["cout_unitaire_centimes"] == 571_429
    assert soldes_apres1[0]["tranches_valorisation"] == [
        {
            "quantite": 4.0,
            "cout_unitaire_centimes": 500_000,
            "valorisation_centimes": 2_000_000,
        },
        {
            "quantite": 10.0,
            "cout_unitaire_centimes": 600_000,
            "valorisation_centimes": 6_000_000,
        },
    ]

    # 5. Deuxième sortie de 6 sacs : 4 anciens à 5 000 + 2 nouveaux à 6 000 = 32 000 / 6
    with patch("apps.stock.permissions.a_permission", return_value=True):
        m_sortie2 = creer_mouvement_manuel(
            {
                "projet": projet_a,
                "article": ciment,
                "quantite": Decimal("6.000"),
                "motif": "Consommation poteaux rez-de-chaussée lot 1",
            },
            auteur=dg,
        )
    assert m_sortie2.cout_unitaire_centimes == 533_333

    soldes_apres2 = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert soldes_apres2[0]["quantite"] == 8.0
    assert soldes_apres2[0]["cout_unitaire_centimes"] == 600_000
    assert soldes_apres2[0]["valorisation_centimes"] == 4_800_000
    assert soldes_apres2[0]["tranches_valorisation"] == [
        {
            "quantite": 8.0,
            "cout_unitaire_centimes": 600_000,
            "valorisation_centimes": 4_800_000,
        }
    ]


def test_transfert_inter_chantiers_propage_cout_chronologique(contexte_fifo):
    dg = contexte_fifo["dg"]
    projet_a = contexte_fifo["projet_a"]
    projet_b = contexte_fifo["projet_b"]
    ciment = contexte_fifo["ciment"]

    _entree_datee(
        projet_a,
        ciment,
        dg,
        10,
        500_000,
        datetime(2026, 10, 1, 8, 0, tzinfo=UTC),
        "BRV-01",
    )
    _entree_datee(
        projet_a,
        ciment,
        dg,
        10,
        600_000,
        datetime(2026, 10, 2, 8, 0, tzinfo=UTC),
        "BRV-02",
    )

    with patch("apps.stock.permissions.a_permission", return_value=True):
        transfert = expedier_transfert(
            {
                "projet_source": projet_a,
                "projet_destination": projet_b,
                "article": ciment,
                "quantite_expediee": Decimal("14.000"),
                "motif": "Renfort approvisionnement chantier B",
            },
            auteur=dg,
        )
        assert transfert.mouvement_sortie.cout_unitaire_centimes == 528_571
        transfert = confirmer_reception_transfert(
            transfert,
            {"quantite_recue": Decimal("14.000")},
            auteur=dg,
        )
    assert transfert.mouvement_entree.cout_unitaire_centimes == 528_571

    soldes_a = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert soldes_a[0]["quantite"] == 6.0
    assert soldes_a[0]["cout_unitaire_centimes"] == 600_000
    assert soldes_a[0]["valorisation_centimes"] == 3_600_000

    soldes_b = calculer_soldes_chantier(
        [projet_b.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    assert soldes_b[0]["quantite"] == 14.0
    assert soldes_b[0]["cout_unitaire_centimes"] == 528_571


def test_masquage_montants_cache_tranches_valorisation(contexte_fifo):
    dg = contexte_fifo["dg"]
    projet_a = contexte_fifo["projet_a"]
    ciment = contexte_fifo["ciment"]

    _entree_datee(
        projet_a,
        ciment,
        dg,
        10,
        500_000,
        datetime(2026, 10, 1, 8, 0, tzinfo=UTC),
        "BRV-SEC",
    )

    soldes_caches = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=False
    )
    assert "cout_unitaire_centimes" not in soldes_caches[0]
    assert "valorisation_centimes" not in soldes_caches[0]
    assert "tranches_valorisation" not in soldes_caches[0]

    soldes_visibles = calculer_soldes_chantier(
        [projet_a.pk], {str(ciment.pk): ciment}, voir_montants=True
    )
    purges = purger_montants_stock(soldes_visibles[0])
    assert "tranches_valorisation" not in purges
    assert "cout_unitaire_centimes" not in purges
    assert "valorisation_centimes" not in purges
