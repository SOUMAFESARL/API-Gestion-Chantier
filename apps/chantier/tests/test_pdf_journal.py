"""Tests de génération PDF haute fidélité du journal de chantier et parité GED."""

from __future__ import annotations

import base64
import uuid
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader
from rest_framework.test import APIClient

from apps.accounts.models import Role, Utilisateur
from apps.accounts.services.authentification import emettre_jetons
from apps.accounts.services.roles import initialiser_roles_par_defaut
from apps.chantier.models import RapportJournalier
from apps.chantier.services.journal import creer_journal
from apps.chantier.services.pdf_journal import generer_pdf_journal_chantier
from apps.core.enums import (
    Meteo,
    ModeExecution,
    RoleGlobal,
    RoleProjet,
    StatutProjet,
    StatutRapport,
    StatutUtilisateur,
)
from apps.ged.services.archivage_auto import archiver_rapport_approuve
from apps.projets.models import AffectationProjet, Element, ModeMesure, NiveauProjet, Projet


def _client_pour(utilisateur: Utilisateur) -> APIClient:
    jetons = emettre_jetons(utilisateur)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons['access']}")
    return client


def _creer_utilisateur(email: str, prenom: str, nom: str, role_code: str) -> Utilisateur:
    role_cible = Role.objects.filter(code__iexact=role_code, supprime_le__isnull=True).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom=prenom,
        nom=nom,
        role_global=role_code,
        role=role_cible,
        statut=StatutUtilisateur.ACTIF,
    )


def _creer_photo_data_uri() -> str:
    img = Image.new("RGB", (64, 48), color=(217, 104, 40))
    buf = BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _creer_projet_et_tache(cp: Utilisateur) -> tuple[Projet, Element, Element]:
    projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:6].upper()}",
        nom="Tour Horizon Plateau",
        ville="Abidjan",
        quartier="Plateau",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=cp,
    )
    Projet.objects.filter(pk=projet.pk).update(
        cree_le=datetime(2026, 10, 1, 8, 0, tzinfo=ZoneInfo("Africa/Abidjan"))
    )
    projet.refresh_from_db()
    niv_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot", alerter=True)
    niv_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche", alerter=False)
    lot = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        libelle="Gros œuvre structure",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    tache = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle="Coulage plancher R+2",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("100.000"),
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    return projet, lot, tache


@pytest.mark.django_db
def test_endpoint_pdf_journal_genere_document_fidele_avec_photo_et_sections(entreprise_demo):
    initialiser_roles_par_defaut()
    dg = _creer_utilisateur("dg.pdf@ccd.local", "Amadou", "Kone", RoleGlobal.DIRECTEUR_GENERAL)
    cc = _creer_utilisateur("cc.pdf@ccd.local", "Binta", "Traore", RoleGlobal.CHEF_CHANTIER)
    intrus = _creer_utilisateur("intrus.pdf@ccd.local", "Paul", "Zadi", RoleGlobal.CHEF_CHANTIER)

    projet, lot, tache = _creer_projet_et_tache(dg)
    AffectationProjet.objects.create(
        projet=projet,
        utilisateur=cc,
        role_projet=RoleProjet.CHEF_CHANTIER,
        date_debut=date(2026, 10, 1),
    )

    jour = date(2026, 10, 12)
    payload = {
        "projet_id": str(projet.id),
        "date": jour.isoformat(),
        "heure_debut": "07:30",
        "heure_fin": "17:00",
        "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
        "lots_travailles": [{"lot_id": str(lot.id), "observation": "Ferraillage validé."}],
        "activites": [
            {
                "activite_id": str(tache.id),
                "quantite_jour": 25.0,
                "localisation": "Zone Nord R+2",
                "observation": "Béton prêt à l'emploi B25",
            }
        ],
        "materiaux": [{"designation": "Ciment CPJ 45", "quantite_consommee": 120, "unite": "sacs"}],
        "livraisons": [
            {
                "fournisseur": "Lafarge",
                "designation": "Ciment CPJ 45",
                "quantite": 200,
                "unite": "sacs",
                "bon_livraison": "BL-8841",
                "heure": "09:15",
                "conformite": "CONFORME",
                "observation": "Réceptionné sur palette",
            }
        ],
        "besoins": [
            {
                "nature": "URGENT",
                "designation": "Acier HA12",
                "quantite": 3,
                "unite": "tonnes",
                "observation": "Pour plancher R+3",
            }
        ],
        "equipements": [
            {
                "cle": "eq-1",
                "designation": "Grue à tour Potain",
                "reference": "GR-01",
                "propriete": "LOCATION",
                "heures_utilisation": 8,
                "usage": "Levage banches",
                "operateur": "Moussa S.",
                "etat": "BON",
                "duree_arret": 0,
                "observation": "",
            }
        ],
        "incidents": [
            {
                "cle": "inc-1",
                "nature": "NON_CONFORMITE",
                "type": "QUALITE",
                "heure_debut": "11:00",
                "heure_fin": "11:30",
                "gravite": "MINEUR",
                "decide_par": "VALIDATION",
                "description": "Reprise d'enrobage sur poteau P4",
                "action_entreprise": "Cale béton remplacée",
            }
        ],
        "blocages": [
            {
                "cle": "blc-1",
                "titre": "Accès toupie bloqué voirie",
                "niveau": "SIGNIFICATIF",
                "nature": "APPROVISIONNEMENT",
                "description": "Travaux voirie rue 4",
                "impact": "Retard 1h sur coulage",
            }
        ],
        "photos": [
            {
                "cle": "ph-1",
                "element_id": str(lot.id),
                "fichier": _creer_photo_data_uri(),
                "legende": "Vue ferraillage dalle R+2",
                "horodatage_utc": "2026-10-12T10:30:00Z",
                "latitude": 5.3261,
                "longitude": -4.0201,
            }
        ],
        "previsions": [
            {
                "activite_id": str(tache.id),
                "activite": "Décoffrage poteaux R+2",
                "equipe": "Équipe Gros Œuvre",
                "objectif": "30 m3 coulés",
                "prerequis": "Livraison béton 08h00",
            }
        ],
        "note_redacteur": "Bonne cadence générale sur la zone Nord.",
    }

    with patch("apps.chantier.services.journal.aujourdhui", return_value=jour):
        journal = creer_journal(projet=projet, jour=jour, data=payload, utilisateur=cc)
    RapportJournalier.objects.filter(pk=journal.rapport_id).update(
        statut=StatutRapport.SOUMIS,
        soumis_le=timezone.now(),
    )

    client_cc = _client_pour(cc)
    res = client_cc.get(f"/api/v1/chantier/rapports/{journal.rapport_id}/pdf/")
    assert res.status_code == 200
    assert res["Content-Type"] == "application/pdf"
    assert res.content.startswith(b"%PDF-")

    lecteur = PdfReader(BytesIO(res.content))
    texte_complet = "\n".join(page.extract_text() or "" for page in lecteur.pages)
    assert "Journal de chantier quotidien" in texte_complet
    assert texte_complet.index("Journal de chantier quotidien") < texte_complet.index(
        "Tour Horizon Plateau"
    )
    assert "Identification et chiffres du jour" in texte_complet
    assert "Coulage plancher R+2" in texte_complet
    assert "Ciment CPJ 45" in texte_complet
    assert "Stock début" in texte_complet
    assert "Stock fin" in texte_complet
    assert "Grue" in texte_complet
    assert "Rédaction" in texte_complet and "Approbation" in texte_complet
    assert "Vue ferraillage dalle R+2" in texte_complet
    assert "Signature numérique horodatée" in texte_complet
    assert "Document généré le" not in texte_complet

    # Vérifier la présence d'au moins une image XObject embarquée (photo géolocalisée)
    nb_images = sum(len(page.images) for page in lecteur.pages)
    assert nb_images >= 1

    # Vérifier l'isolation : utilisateur non affecté au projet refusé
    res_intrus = _client_pour(intrus).get(f"/api/v1/chantier/rapports/{journal.rapport_id}/pdf/")
    assert res_intrus.status_code in (403, 404)


@pytest.mark.django_db
def test_ged_archive_reutilise_generateur_fidele_et_repli_sans_journal(entreprise_demo):
    initialiser_roles_par_defaut()
    dg = _creer_utilisateur("dg.ged@ccd.local", "Koffi", "Nguessan", RoleGlobal.DIRECTEUR_GENERAL)
    projet, _, _ = _creer_projet_et_tache(dg)

    rapport = RapportJournalier.objects.create(
        projet=projet,
        date_rapport=date(2026, 10, 14),
        auteur=dg,
        meteo=Meteo.PLUIE,
        effectif_regie=12,
        effectif_tacherons=8,
        effectif_present=20,
        observations="Pluie fine en matinée, reprise normale l'après-midi.",
        statut=StatutRapport.APPROUVE,
        soumis_le=timezone.now(),
        valide_par=dg,
        valide_le=timezone.now(),
        commentaire_validation="Conforme aux objectifs.",
    )

    # Repli sans JournalChantier
    pdf_repli = generer_pdf_journal_chantier(rapport, None)
    assert pdf_repli.startswith(b"%PDF-")
    lecteur_repli = PdfReader(BytesIO(pdf_repli))
    texte_repli = "\n".join(page.extract_text() or "" for page in lecteur_repli.pages)
    assert "Tour Horizon Plateau" in texte_repli
    assert "Pluie fine" in texte_repli
    assert "Absents" in texte_repli
    assert "Document généré le" not in texte_repli

    # Archivage GED automatique v1 puis régénération forcée v2
    bilan_v1 = archiver_rapport_approuve(rapport, notifier=False)
    doc_r, ver_1, _ = bilan_v1["rapport"]
    assert ver_1.numero_version == 1

    bilan_v2 = archiver_rapport_approuve(rapport, notifier=False, forcer_regeneration=True)
    doc_r2, ver_2, _ = bilan_v2["rapport"]
    assert doc_r2.pk == doc_r.pk
    assert ver_2.numero_version == 2

    res_ged = _client_pour(dg).get(f"/api/v1/ged/documents/{doc_r2.id}/telecharger/")
    assert res_ged.status_code == 200
    assert res_ged["Content-Type"] == "application/pdf"
    pdf_ged_bytes = b"".join(res_ged.streaming_content)
    assert pdf_ged_bytes.startswith(b"%PDF-")
    lecteur_ged = PdfReader(BytesIO(pdf_ged_bytes))
    texte_ged = "\n".join(page.extract_text() or "" for page in lecteur_ged.pages)
    assert "Tour Horizon Plateau" in texte_ged
