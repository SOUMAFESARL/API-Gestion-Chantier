"""Tests Lot 2.2 & 2.3 : tolérance réception matériaux dans journal et PDF synthèse serveur."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.audit.models import JournalAudit
from apps.chantier.services.pdf_synthese import generer_pdf_synthese
from apps.core.enums import (
    ActionAudit,
    RoleGlobal,
    StatutBonCommande,
    StatutProjet,
    StatutReceptionChantier,
    StatutUtilisateur,
)
from apps.core.exceptions import ErreurMetier
from apps.projets.models import Projet
from apps.stock.models import (
    ArticleCatalogue,
    BonCommande,
    LigneBonCommande,
    LigneReception,
    ReceptionChantier,
)
from apps.stock.selectors.etat import (
    soldes_articles_projet_et_catalogue,
    stock_en_attente_reception_article,
)
from apps.tiers.models import Tiers


def _creer_dg(email: str = "dg-chantier-w2@demo.ci"):
    from apps.accounts.models import Role, Utilisateur

    role = Role.objects.filter(code="DG").first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom="Directeur",
        nom="Synthese",
        role=role,
        role_global=RoleGlobal.DIRECTEUR_GENERAL,
        statut=StatutUtilisateur.ACTIF,
    )


@pytest.mark.django_db
def test_materiau_en_attente_reception_expose_dans_journal(entreprise_demo):
    dg = _creer_dg("dg-stock-tol@demo.ci")
    projet = Projet.objects.create(
        nom="Chantier Stock Tolerance",
        reference="PRJ-STK-01",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date.today() - timedelta(days=5),
        date_fin_prevue=date.today() + timedelta(days=60),
        chef_projet=dg,
    )
    fournisseur = Tiers.objects.create(
        raison_sociale="Cimentier Test",
        type_tiers="FOURNISSEUR",
        email="fournisseur@demo.ci",
    )
    article = ArticleCatalogue.objects.create(
        code="CIM-TEST-50",
        designation="Ciment CPJ 45",
        categorie="MATERIAUX",
        unite_mesure="SAC",
        est_actif=True,
    )
    bc = BonCommande.objects.create(
        reference="BC-TOL-001",
        projet=projet,
        fournisseur=fournisseur,
        emetteur=dg,
        statut=StatutBonCommande.EMIS,
    )
    ligne_bc = LigneBonCommande.objects.create(
        bon_commande=bc,
        article=article,
        quantite_commandee=Decimal("50.000"),
    )
    reception = ReceptionChantier.objects.create(
        bon_commande=bc,
        magasinier=dg,
        statut=StatutReceptionChantier.EN_ATTENTE_VALIDATION_CT,
    )
    LigneReception.objects.create(
        reception=reception,
        ligne_bon_commande=ligne_bc,
        article=article,
        quantite_recue=Decimal("50.000"),
        quantite_validee=Decimal("0.000"),
    )

    attente = stock_en_attente_reception_article(projet.pk, article.pk)
    assert attente == Decimal("50.000")

    resultat = soldes_articles_projet_et_catalogue(projet)
    trouve = next(m for m in resultat["materiaux"] if m["materiau_id"] == str(article.pk))
    assert trouve["stock_debut"] == 0.0
    assert trouve["stock_en_attente_reception"] == 50.0
    assert trouve["en_attente_validation_reception"] is True


@pytest.mark.django_db
def test_approbation_journal_bloquee_si_reception_non_validee(entreprise_demo):
    from apps.chantier.services.journal import _synchroniser_stocks_et_parc_sur_approbation

    dg = _creer_dg("dg-stock-blk@demo.ci")
    projet = Projet.objects.create(
        nom="Chantier Blocage Approbation",
        reference="PRJ-STK-02",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date.today() - timedelta(days=5),
        date_fin_prevue=date.today() + timedelta(days=60),
        chef_projet=dg,
    )
    fournisseur = Tiers.objects.create(
        raison_sociale="Sable Test",
        type_tiers="FOURNISSEUR",
        email="sable@demo.ci",
    )
    article = ArticleCatalogue.objects.create(
        code="SAB-TEST-01",
        designation="Sable lagunaire",
        categorie="MATERIAUX",
        unite_mesure="M3",
        est_actif=True,
    )
    bc = BonCommande.objects.create(
        reference="BC-BLK-001",
        projet=projet,
        fournisseur=fournisseur,
        emetteur=dg,
        statut=StatutBonCommande.EMIS,
    )
    ligne_bc = LigneBonCommande.objects.create(
        bon_commande=bc, article=article, quantite_commandee=Decimal("20.000")
    )
    reception = ReceptionChantier.objects.create(
        bon_commande=bc,
        magasinier=dg,
        statut=StatutReceptionChantier.EN_ATTENTE_VALIDATION_CP,
    )
    LigneReception.objects.create(
        reception=reception,
        ligne_bon_commande=ligne_bc,
        article=article,
        quantite_recue=Decimal("20.000"),
        quantite_validee=Decimal("0.000"),
    )

    class _FakeRapport:
        def __init__(self):
            self.projet = projet
            self.projet_id = projet.pk
            self.date_rapport = date.today()
            self.auteur = dg
            self.poste = "JOURNEE"

    class _FakeJournal:
        def __init__(self):
            self.rapport = _FakeRapport()
            self.saisie = {
                "materiaux": [
                    {"article_id": str(article.pk), "quantite_consommee": 5}
                ],
                "equipements": [],
            }
            self.photographie = {}

    with pytest.raises(ErreurMetier) as exc_info:
        _synchroniser_stocks_et_parc_sur_approbation(_FakeJournal(), dg)
    assert "en attente de validation de réception" in str(exc_info.value)


@pytest.mark.django_db
def test_pdf_synthese_marque_blanche_et_route_auditee(entreprise_demo):
    entreprise_demo.raison_sociale = "SOUMAFE BTP TEST"
    entreprise_demo.couleur_primaire = "#0F766E"
    entreprise_demo.save(update_fields=["raison_sociale", "couleur_primaire"])

    charge = {
        "reference": "SYNT-2026-001-S10",
        "projet": {"nom": "Tour Horizon", "reference": "PRJ-001"},
        "type": "HEBDOMADAIRE",
        "date_debut": "2026-03-02",
        "date_fin": "2026-03-08",
        "statut": "APPROUVEE",
        "avancement": {"fin": 42, "theorique": 40},
        "recapitulatif": {"attendus": 5, "recus": 5, "manquants": 0},
        "appreciation": {"texte": "Semaine conforme au planning."},
    }
    pdf_bytes = generer_pdf_synthese(charge, entreprise=entreprise_demo)
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"CCD Digital" not in pdf_bytes

    dg = _creer_dg("dg-pdf-synt@demo.ci")
    projet = Projet.objects.create(
        nom="Tour Horizon API",
        reference="PRJ-SYNT-API",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date(2026, 3, 1),
        date_fin_prevue=date(2026, 6, 30),
        chef_projet=dg,
    )
    from apps.accounts.services.authentification import emettre_jetons

    jetons = emettre_jetons(dg)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons['access']}")
    reponse = client.get(
        "/api/v1/chantier/syntheses/pdf/",
        {
            "projet": str(projet.pk),
            "type": "HEBDOMADAIRE",
            "date_debut": "2026-03-02",
            "date_fin": "2026-03-08",
        },
    )
    assert reponse.status_code == 200
    assert reponse["Content-Type"] == "application/pdf"
    assert reponse.content.startswith(b"%PDF-")
    assert JournalAudit.objects.filter(
        action=ActionAudit.EXPORT, type_entite="SynthesePeriodique"
    ).exists()
