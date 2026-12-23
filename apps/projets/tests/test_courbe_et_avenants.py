"""Tests unitaires Lot 1 : courbe S pure, taux de délai plafonné, montants masqués et avenants."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.core.enums import StatutProjet
from apps.core.purger_montants import purger_montants_recursif
from apps.projets.models import Avenant, PointAvancement, Projet
from apps.projets.services.avenants import (
    avenant_en_dict,
    enregistrer_avenant,
    prochain_numero_avenant,
)
from apps.projets.services.courbe import courbe
from apps.projets.services.informations_complementaires import (
    fusionner_informations_protegeant_montants,
)


def _fichier_pdf(nom: str = "piece.pdf") -> SimpleUploadedFile:
    import io
    from pypdf import PdfWriter

    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(buf)
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="application/pdf")


def _creer_dg():
    from apps.accounts.models import Role, Utilisateur
    from apps.core.enums import RoleGlobal, StatutUtilisateur

    role = Role.objects.filter(code="DG").first()
    return Utilisateur.objects.create_user(
        email="dg-courbe@demo.ci",
        password="TestPassword123!",
        prenom="Directeur",
        nom="Courbe",
        role=role,
        role_global=RoleGlobal.DIRECTEUR_GENERAL,
        statut=StatutUtilisateur.ACTIF,
    )


@pytest.mark.django_db
def test_courbe_est_pure_et_taux_delai_plafonne(entreprise_demo):
    utilisateur_dg = _creer_dg()
    aujourdhui = date.today()
    projet = Projet.objects.create(
        nom="Chantier Courbe Pure",
        reference="PRJ-CRB-01",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=aujourdhui - timedelta(days=60),
        date_fin_prevue=aujourdhui - timedelta(days=10),
        chef_projet=utilisateur_dg,
    )
    resultat = courbe(projet, aujourdhui=aujourdhui)

    # Zéro écriture en base sur lecture de la courbe.
    assert PointAvancement.objects.filter(projet=projet).count() == 0
    assert resultat["taux_delai_previsionnel_pct"] == 100.0
    assert resultat["jours_depassement"] >= 10
    assert resultat["jours_restants"] <= -10


@pytest.mark.django_db
def test_courbe_avant_debut_taux_zero(entreprise_demo):
    utilisateur_dg = _creer_dg()
    aujourdhui = date.today()
    projet = Projet.objects.create(
        nom="Chantier Futur",
        reference="PRJ-CRB-02",
        statut=StatutProjet.EN_ATTENTE,
        date_debut_prevue=aujourdhui + timedelta(days=15),
        date_fin_prevue=aujourdhui + timedelta(days=75),
        chef_projet=utilisateur_dg,
    )
    resultat = courbe(projet, aujourdhui=aujourdhui)
    assert resultat["taux_delai_previsionnel_pct"] == 0.0
    assert resultat["jours_depassement"] == 0
    assert resultat["jours_restants"] == 75


@pytest.mark.django_db
def test_numerotation_auto_avenants_et_masquage_montant(entreprise_demo):
    from apps.projets.models.contrat import ProjetContrat

    utilisateur_dg = _creer_dg()

    projet = Projet.objects.create(
        nom="Chantier Avenants",
        reference="PRJ-AV-01",
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    ProjetContrat.objects.create(
        projet=projet,
        version=1,
        est_actif=True,
        fichier=_fichier_pdf("contrat.pdf"),
        nom="contrat.pdf",
        taille=22,
        type_contenu="application/pdf",
        cree_par=utilisateur_dg,
    )
    assert prochain_numero_avenant(projet) == "AV-01"

    av1 = enregistrer_avenant(
        projet,
        numero="",
        date_signature=date.today(),
        objet="Premier avenant auto",
        montant=5000000,
        document=_fichier_pdf("av1.pdf"),
        ordre_service=_fichier_pdf("os1.pdf"),
        auteur=utilisateur_dg,
    )
    assert av1.numero == "AV-01"
    assert prochain_numero_avenant(projet) == "AV-02"

    # Un numéro personnalisé AV-05 fait avancer le suivant à AV-06.
    Avenant.objects.create(
        projet=projet,
        numero="AV-05",
        date_signature=date.today(),
        objet="Avenant personnalisé",
        montant=1000000,
        cree_par=utilisateur_dg,
    )
    assert prochain_numero_avenant(projet) == "AV-06"

    # Masquage strict : la clé "montant" doit être totalement absente.
    vue_masquee = avenant_en_dict(av1, montants_visibles=False)
    assert "montant" not in vue_masquee
    vue_visible = avenant_en_dict(av1, montants_visibles=True)
    assert vue_visible["montant"] == 5000000


def test_purge_montants_preserve_score_sante_budget():
    charge = {
        "peut_voir_montants": False,
        "montant_total": 1200000,
        "cout_prestataire_centimes": 500000,
        "honoraires": 300000,
        "enveloppe": 400000,
        "poids": 1200000,
        "sante_details": {"budget": 82, "delais": 74},
    }
    purgee = purger_montants_recursif(charge)
    assert purgee["peut_voir_montants"] is False
    assert "montant_total" not in purgee
    assert "cout_prestataire_centimes" not in purgee
    assert "honoraires" not in purgee
    assert "enveloppe" not in purgee
    assert "poids" not in purgee
    assert purgee["sante_details"]["budget"] == 82


def test_fusion_informations_complementaires_protege_montants():
    existant = {"budget_contractuel": "15000000", "note_cp": "Ancienne note"}
    nouveau = {"budget_contractuel": "", "note_cp": "Nouvelle note"}
    fusion = fusionner_informations_protegeant_montants(
        existant, nouveau, montants_visibles=False
    )
    assert fusion["budget_contractuel"] == "15000000"
    assert fusion["note_cp"] == "Nouvelle note"
