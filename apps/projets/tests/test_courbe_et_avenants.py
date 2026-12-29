"""Tests unitaires Lot 1 : courbe S pure, taux de délai plafonné, montants masqués et avenants."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.core.enums import NatureElement, StatutProjet
from apps.core.exceptions import ErreurMetier
from apps.core.purger_montants import purger_montants_recursif
from apps.projets.models import Avenant, Element, NiveauProjet, PointAvancement, Projet
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.services.avenants import (
    avenant_en_dict,
    enregistrer_avenant,
    prochain_numero_avenant,
)
from apps.projets.services.courbe import cases_pour_courbe, courbe, enregistrer_releve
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
def test_courbe_et_releves_excluent_les_etudes(entreprise_demo):
    utilisateur_dg = _creer_dg()
    jour = date(2026, 4, 15)
    projet = Projet.objects.create(
        nom="Chantier Travaux et Études",
        reference="PRJ-CRB-ETU-01",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date(2026, 1, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=utilisateur_dg,
    )
    niv_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot")
    niv_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche")

    # 1) Branche pure TRAVAUX : 50 % sur 10M, du 1er mars au 30 juin.
    lot_travaux = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Gros œuvre",
        nature=NatureElement.TRAVAUX,
        ordre=1,
        cree_par=utilisateur_dg,
    )
    tache_travaux = Element.objects.create(
        projet=projet,
        parent=lot_travaux,
        niveau=niv_tache,
        libelle="Fondations",
        nature=NatureElement.TRAVAUX,
        mode_mesure="POURCENTAGE",
        pourcentage_declare=Decimal("50.00"),
        montant=10_000_000,
        date_debut_prevue=date(2026, 3, 1),
        date_fin_prevue=date(2026, 6, 30),
        ordre=1,
        cree_par=utilisateur_dg,
    )

    # 2) Branche pure ETUDE : 100 % sur 10M, bornes plus larges (janvier -> août).
    lot_etudes = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Études d'exécution",
        nature=NatureElement.ETUDE,
        ordre=2,
        cree_par=utilisateur_dg,
    )
    tache_etude = Element.objects.create(
        projet=projet,
        parent=lot_etudes,
        niveau=niv_tache,
        libelle="Plans béton armé",
        nature=NatureElement.ETUDE,
        mode_mesure="POURCENTAGE",
        pourcentage_declare=Decimal("100.00"),
        montant=10_000_000,
        date_debut_prevue=date(2026, 1, 1),
        date_fin_prevue=date(2026, 8, 31),
        ordre=1,
        cree_par=utilisateur_dg,
    )

    # 3) Parent TRAVAUX mixte : tâche TRAVAUX (50 %) + tâche ETUDE (100 %, bornes plus larges).
    lot_mixte = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Charpente",
        nature=NatureElement.TRAVAUX,
        ordre=3,
        cree_par=utilisateur_dg,
    )
    tache_mixte_travaux = Element.objects.create(
        projet=projet,
        parent=lot_mixte,
        niveau=niv_tache,
        libelle="Pose charpente",
        nature=NatureElement.TRAVAUX,
        mode_mesure="POURCENTAGE",
        pourcentage_declare=Decimal("50.00"),
        montant=10_000_000,
        date_debut_prevue=date(2026, 3, 1),
        date_fin_prevue=date(2026, 6, 30),
        ordre=1,
        cree_par=utilisateur_dg,
    )
    Element.objects.create(
        projet=projet,
        parent=lot_mixte,
        niveau=niv_tache,
        libelle="Note de calcul charpente",
        nature=NatureElement.ETUDE,
        mode_mesure="POURCENTAGE",
        pourcentage_declare=Decimal("100.00"),
        montant=10_000_000,
        date_debut_prevue=date(2026, 1, 5),
        date_fin_prevue=date(2026, 9, 15),
        ordre=2,
        cree_par=utilisateur_dg,
    )

    # 4) Parent TRAVAUX ne contenant que des tâches ETUDE : ne doit pas devenir une fausse feuille.
    groupe_etudes_seules = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Phase préliminaire",
        nature=NatureElement.TRAVAUX,
        ordre=4,
        cree_par=utilisateur_dg,
    )
    Element.objects.create(
        projet=projet,
        parent=groupe_etudes_seules,
        niveau=niv_tache,
        libelle="Étude géotechnique",
        nature=NatureElement.ETUDE,
        mode_mesure="POURCENTAGE",
        pourcentage_declare=Decimal("100.00"),
        montant=5_000_000,
        date_debut_prevue=date(2026, 1, 2),
        date_fin_prevue=date(2026, 2, 28),
        ordre=1,
        cree_par=utilisateur_dg,
    )

    # Courbe projet : 100 % travaux (50 %, bornes 1er mars -> 30 juin).
    res_projet = courbe(projet, aujourdhui=jour)
    assert res_projet["avancement_physique_pct"] == 50.0
    assert res_projet["avancement_partiel"] is False
    assert res_projet["debut"] == date(2026, 3, 1)
    assert res_projet["fin_prevue"] == date(2026, 6, 30)

    # Courbe d'un lot mixte : exclut sa sous-tâche ETUDE (50 %, bornes 1er mars -> 30 juin).
    res_mixte = courbe(projet, element=lot_mixte, aujourdhui=jour)
    assert res_mixte["avancement_physique_pct"] == 50.0
    assert res_mixte["debut"] == date(2026, 3, 1)
    assert res_mixte["fin_prevue"] == date(2026, 6, 30)

    # Courbe d'une tâche feuille TRAVAUX : autorisée et exacte.
    res_feuille = courbe(projet, element=tache_travaux, aujourdhui=jour)
    assert res_feuille["element_id"] == str(tache_travaux.pk)
    assert res_feuille["avancement_physique_pct"] == 50.0
    assert res_feuille["debut"] == date(2026, 3, 1)
    assert res_feuille["fin_prevue"] == date(2026, 6, 30)

    res_feuille_mixte = courbe(projet, element=tache_mixte_travaux, aujourdhui=jour)
    assert res_feuille_mixte["avancement_physique_pct"] == 50.0

    # Refus explicite pour une branche ETUDE, une feuille ETUDE ou un parent d'études seules.
    with pytest.raises(ErreurMetier):
        courbe(projet, element=lot_etudes, aujourdhui=jour)
    with pytest.raises(ErreurMetier):
        courbe(projet, element=tache_etude, aujourdhui=jour)
    with pytest.raises(ErreurMetier):
        courbe(projet, element=groupe_etudes_seules, aujourdhui=jour)

    # Liste des cases suivies + relevés enregistrés : lots ET tâches feuilles travaux uniquement.
    cases_suivies = cases_pour_courbe(charger_arbre(projet, actifs_seulement=True))
    attendus = {lot_travaux.pk, tache_travaux.pk, lot_mixte.pk, tache_mixte_travaux.pk}
    assert {c.pk for c in cases_suivies} == attendus

    nb_points = enregistrer_releve(projet, jour=jour)
    assert nb_points == 5  # projet + 2 lots + 2 feuilles travaux
    points = {
        p.element_id: p.physique
        for p in PointAvancement.objects.filter(projet=projet, jour=jour)
    }
    assert set(points.keys()) == {None, *attendus}
    for valeur in points.values():
        assert valeur == Decimal("50.00")

    # Mise à jour idempotente en masse si une tâche feuille progresse le même jour.
    tache_travaux.pourcentage_declare = Decimal("80.00")
    tache_travaux.save(update_fields=["pourcentage_declare"])
    assert enregistrer_releve(projet, jour=jour) == 5
    points_maj = {
        p.element_id: p.physique
        for p in PointAvancement.objects.filter(projet=projet, jour=jour)
    }
    assert points_maj[tache_travaux.pk] == Decimal("80.00")
    assert points_maj[lot_travaux.pk] == Decimal("80.00")
    assert points_maj[None] == Decimal("65.00")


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
