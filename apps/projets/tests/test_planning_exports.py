"""Tests d'intégration des exports planning A3 par trimestres et Microsoft Project (.xml)."""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from pypdf import PdfReader
from rest_framework.test import APIClient

from apps.accounts.models import Role, Utilisateur
from apps.accounts.services.authentification import emettre_jetons
from apps.audit.models import JournalAudit
from apps.core.contexte import contexte_entreprise, reinitialiser_contexte
from apps.core.enums import (
    ActionAudit,
    RoleGlobal,
    RoleProjet,
    StatutProjet,
    StatutUtilisateur,
)
from apps.projets.models import (
    AffectationEquipeElement,
    AffectationProjet,
    Dependance,
    Element,
    EquipeChantier,
    ExceptionCalendrier,
    ModeMesure,
    NiveauProjet,
    ParametresDocuments,
    Projet,
    SemaineType,
    TypeDependance,
)
from apps.projets.services.ms_project import analyser_ms_project
from apps.referentiels.models import JourFerie
from apps.stock.models import (
    ArticleCatalogue,
    BesoinMateriauElement,
    EquipementParc,
    MobilisationEquipement,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _contexte_propre():
    reinitialiser_contexte()
    yield
    reinitialiser_contexte()


def _client_pour(utilisateur: Utilisateur) -> APIClient:
    jeton = emettre_jetons(utilisateur)["access"]
    client = APIClient(HTTP_HOST="localhost")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")
    return client


def _creer_dg(entreprise) -> Utilisateur:
    u = Utilisateur.objects.create_user(
        email=f"dg-{uuid.uuid4().hex[:6]}@ivoirebtp.local",
        password="TestPassword123!",
        prenom="Konan",
        nom="Kouassi",
        role_global=RoleGlobal.DIRECTEUR_GENERAL,
        statut=StatutUtilisateur.ACTIF,
    )
    u.is_owner = True
    u.save(update_fields=["is_owner", "modifie_le"])
    return u


def _creer_lecteur_sans_montants(entreprise, projet: Projet) -> Utilisateur:
    role_ct = Role.objects.filter(code=RoleGlobal.CONDUCTEUR_TRAVAUX).first()
    u = Utilisateur.objects.create_user(
        email=f"tech-{uuid.uuid4().hex[:6]}@ivoirebtp.local",
        password="TestPassword123!",
        prenom="Fatou",
        nom="Bamba",
        role_global=RoleGlobal.CONDUCTEUR_TRAVAUX,
        role=role_ct,
        statut=StatutUtilisateur.ACTIF,
    )
    AffectationProjet.objects.create(
        utilisateur=u,
        projet=projet,
        role_projet=RoleProjet.CONDUCTEUR_TRAVAUX,
    )
    return u


def _configurer_entreprise_marque_blanche(entreprise_demo) -> None:
    entreprise_demo.nom_commercial = "Ivoire Construction Group"
    entreprise_demo.raison_sociale = "Ivoire Construction SA"
    entreprise_demo.couleur_primaire = "#0F766E"
    entreprise_demo.pays = "CI"
    entreprise_demo.save()
    params = ParametresDocuments.courant(entreprise_demo)
    params.pied_afficher_texte_libre = True
    params.pied_texte_libre = "Document contractuel Ivoire Construction"
    params.save()


def _construire_projet_riche(entreprise_demo) -> dict:
    SemaineType.objects.create(
        entreprise=entreprise_demo,
        lundi=True,
        mardi=True,
        mercredi=True,
        jeudi=True,
        vendredi=True,
        samedi=False,
        dimanche=False,
        horaires_travail={
            "lundi": {"debut": "07:30", "fin": "17:00"},
            "mardi": {"debut": "07:30", "fin": "17:00"},
            "mercredi": {"debut": "07:30", "fin": "17:00"},
            "jeudi": {"debut": "07:30", "fin": "17:00"},
            "vendredi": {"debut": "07:30", "fin": "17:00"},
        },
    )
    JourFerie.objects.get_or_create(
        pays="CI",
        date_ferie=date(2026, 8, 7),
        defaults={"libelle": "Fête Nationale"},
    )
    ExceptionCalendrier.objects.create(
        entreprise=entreprise_demo,
        date=date(2026, 6, 12),
        ouvre=False,
        motif="Pont technique chantier",
    )

    projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:6].upper()}",
        nom="Centre Hospitalier Bouaké",
        ville="Bouaké",
        quartier="Commerce",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date(2026, 5, 4),
        date_fin_prevue=date(2026, 11, 20),
        date_debut_baseline=date(2026, 5, 1),
        date_fin_baseline=date(2026, 11, 10),
        budget_contractuel_initial=15_000_000,
    )
    niv1 = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Phase", alerter=True)
    niv2 = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche", alerter=False)

    phase = Element.objects.create(
        projet=projet,
        niveau=niv1,
        code="PH-1",
        libelle="Gros oeuvre",
        date_debut_prevue=date(2026, 5, 4),
        date_fin_prevue=date(2026, 11, 20),
        dates_calculees=True,
        ordre=1,
    )
    t1 = Element.objects.create(
        projet=projet,
        parent=phase,
        niveau=niv2,
        code="GO-01",
        libelle="Terrassement général",
        date_debut_prevue=date(2026, 5, 4),
        date_fin_prevue=date(2026, 6, 25),
        date_debut_baseline=date(2026, 5, 1),
        date_fin_baseline=date(2026, 6, 20),
        mode_mesure=ModeMesure.POURCENTAGE,
        pourcentage_declare=Decimal("45.00"),
        avancement=Decimal("45.00"),
        montant=6_000_000,
        ordre=1,
    )
    t2 = Element.objects.create(
        projet=projet,
        parent=phase,
        niveau=niv2,
        code="GO-02",
        libelle="Élévation structure béton",
        date_debut_prevue=date(2026, 7, 1),
        date_fin_prevue=date(2026, 11, 20),
        mode_mesure=ModeMesure.POURCENTAGE,
        pourcentage_declare=Decimal("10.00"),
        avancement=Decimal("10.00"),
        montant=9_000_000,
        ordre=2,
    )
    jalon = Element.objects.create(
        projet=projet,
        parent=phase,
        niveau=niv2,
        code="JAL-1",
        libelle="Réception gros oeuvre",
        date_debut_prevue=date(2026, 11, 20),
        date_fin_prevue=date(2026, 11, 20),
        mode_mesure=ModeMesure.JALON,
        ordre=3,
    )
    Dependance.objects.create(
        projet=projet,
        predecesseur=t1,
        successeur=t2,
        type_lien=TypeDependance.FS,
        decalage_jours=2,
    )
    Dependance.objects.create(
        projet=projet,
        predecesseur=t2,
        successeur=jalon,
        type_lien=TypeDependance.FF,
        decalage_jours=0,
    )

    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Maçonnerie A")
    AffectationEquipeElement.objects.create(equipe=equipe, element=t1)

    article = ArticleCatalogue.objects.create(
        entreprise=entreprise_demo,
        code="CIM-425",
        designation="Ciment CPJ 42.5",
        categorie="MATERIAU",
        unite_mesure="KG",
        prix_unitaire_indicatif_centimes=500_000,
    )
    BesoinMateriauElement.objects.create(
        projet=projet,
        element=t1,
        article=article,
        quantite_prevue=Decimal("120.00"),
        cout_unitaire_prevu_centimes=500_000,
    )

    equipement = EquipementParc.objects.create(
        entreprise=entreprise_demo,
        code="ENG-01",
        designation="Pelle hydraulique 20T",
        tarif_journalier_centimes=15_000_000,
    )
    MobilisationEquipement.objects.create(
        equipement=equipement,
        projet=projet,
        element=t1,
        date_debut=date(2026, 5, 4),
        date_fin_prevue=date(2026, 5, 29),
        tarif_journalier_centimes=15_000_000,
    )

    return {
        "projet": projet,
        "phase": phase,
        "t1": t1,
        "t2": t2,
        "jalon": jalon,
    }


def _lire_texte_pdf(pdf_bytes: bytes) -> str:
    lecteur = PdfReader(BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in lecteur.pages)


class TestPlanningPdfA3:
    def test_genere_pdf_a3_paysage_decoupe_par_trimestres_marque_blanche(self, entreprise_demo):
        _configurer_entreprise_marque_blanche(entreprise_demo)
        donnees = _construire_projet_riche(entreprise_demo)
        projet = donnees["projet"]
        dg = _creer_dg(entreprise_demo)
        client = _client_pour(dg)

        reponse = client.post(
            f"/api/v1/projets/{projet.pk}/planning/pdf-a3/",
            {},
            format="json",
        )
        assert reponse.status_code == 200
        assert reponse["Content-Type"] == "application/pdf"

        pdf_bytes = reponse.content
        assert pdf_bytes.startswith(b"%PDF")
        lecteur = PdfReader(BytesIO(pdf_bytes))
        # Q2, Q3, Q4 2026 -> 3 pages A3 paysage
        assert len(lecteur.pages) == 3
        for page in lecteur.pages:
            largeur = float(page.mediabox.width)
            hauteur = float(page.mediabox.height)
            assert largeur > hauteur
            assert abs(largeur - 1190.55) < 5
            assert abs(hauteur - 841.89) < 5

        texte = _lire_texte_pdf(pdf_bytes)
        assert "T2 2026" in texte
        assert "T3 2026" in texte
        assert "T4 2026" in texte
        assert "Ivoire Construction Group" in texte
        assert "Document contractuel Ivoire Construction" in texte
        assert "Terrassement" in texte
        assert "Page 1 / 3" in texte
        assert "Page 3 / 3" in texte
        assert "ccd" not in texte.lower()
        assert "ccd digital" not in (lecteur.metadata.get("/Author", "") or "").lower()

        assert JournalAudit.objects.filter(
            action=ActionAudit.EXPORT,
            type_entite="PlanningProjet",
            entite_id=projet.pk,
        ).exists()

    def test_filtre_elements_ids_reduit_trimestres_et_lignes(self, entreprise_demo):
        _configurer_entreprise_marque_blanche(entreprise_demo)
        donnees = _construire_projet_riche(entreprise_demo)
        projet = donnees["projet"]
        dg = _creer_dg(entreprise_demo)
        client = _client_pour(dg)

        reponse = client.post(
            f"/api/v1/projets/{projet.pk}/planning/pdf-a3/",
            {"elements_ids": [str(donnees["t1"].pk)]},
            format="json",
        )
        assert reponse.status_code == 200
        lecteur = PdfReader(BytesIO(reponse.content))
        # t1 est strictement dans T2 2026 (04/05 -> 25/06/2026) -> 1 seule page
        assert len(lecteur.pages) == 1
        texte = _lire_texte_pdf(reponse.content)
        assert "T2 2026" in texte
        assert "Terrassement" in texte
        assert "Vue filtrée" in texte or "Vue filt" in texte
        assert "Élévation" not in texte and "Elevation" not in texte

    def test_refuse_plus_de_12_trimestres(self, entreprise_demo):
        _configurer_entreprise_marque_blanche(entreprise_demo)
        projet = Projet.objects.create(
            reference=f"PRJ-{uuid.uuid4().hex[:6].upper()}",
            nom="Méga Barrage",
            statut=StatutProjet.EN_COURS,
            date_debut_prevue=date(2026, 1, 5),
            date_fin_prevue=date(2029, 8, 30),
        )
        niv = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Phase", alerter=True)
        Element.objects.create(
            projet=projet,
            niveau=niv,
            libelle="Ouvrage pluriannuel",
            date_debut_prevue=date(2026, 1, 5),
            date_fin_prevue=date(2029, 8, 30),
            ordre=1,
        )
        dg = _creer_dg(entreprise_demo)
        client = _client_pour(dg)

        reponse = client.post(
            f"/api/v1/projets/{projet.pk}/planning/pdf-a3/",
            {},
            format="json",
        )
        assert reponse.status_code == 422
        assert reponse.json()["erreur"]["code"] == "fenetre_planning_trop_large"


class TestMsProjectExport:
    def test_export_xml_complet_neutre_sans_ccd_et_reimportable(self, entreprise_demo):
        _configurer_entreprise_marque_blanche(entreprise_demo)
        donnees = _construire_projet_riche(entreprise_demo)
        projet = donnees["projet"]
        dg = _creer_dg(entreprise_demo)
        client = _client_pour(dg)

        reponse = client.get(
            f"/api/v1/projets/{projet.pk}/planning/ms-project/exporter/",
            {"inclure_avancement": "true", "inclure_couts": "true"},
        )
        assert reponse.status_code == 200
        assert "xml" in reponse["Content-Type"]

        contenu = reponse.content
        texte_brut = contenu.decode("utf-8")
        # Exigence stricte : aucune mention de CCD / CCD Digital dans le XML
        texte_sans_uuids = re.sub(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            "",
            texte_brut,
            flags=re.IGNORECASE,
        )
        assert "ccd" not in texte_sans_uuids.lower()

        ns = {"ms": "http://schemas.microsoft.com/project"}
        racine = ET.fromstring(contenu)
        assert racine.findtext("ms:Company", namespaces=ns) == "Ivoire Construction Group"
        assert racine.findtext("ms:MinutesPerDay", namespaces=ns) == "570"
        assert racine.findtext("ms:CurrencyCode", namespaces=ns) == "XOF"

        # Calendrier + exceptions
        cal_name = racine.findtext(".//ms:Calendars/ms:Calendar/ms:Name", namespaces=ns)
        assert "Ivoire Construction Group" in (cal_name or "")
        exceptions = racine.findall(".//ms:Calendars/ms:Calendar/ms:Exceptions/ms:Exception", ns)
        noms_excs = {e.findtext("ms:Name", namespaces=ns) for e in exceptions}
        assert "Fête Nationale" in noms_excs
        assert "Pont technique chantier" in noms_excs

        # Tâches & coûts & avancement
        taches = racine.findall("ms:Tasks/ms:Task", ns)
        noms_taches = [t.findtext("ms:Name", namespaces=ns) for t in taches]
        assert "Centre Hospitalier Bouaké" in noms_taches
        assert "Terrassement général" in noms_taches
        tache_terr = next(
            t for t in taches if t.findtext("ms:Name", namespaces=ns) == "Terrassement général"
        )
        assert tache_terr.findtext("ms:PercentComplete", namespaces=ns) == "45"
        assert tache_terr.findtext("ms:Cost", namespaces=ns) == "6000000"
        assert tache_terr.find("ms:Baseline", ns) is not None

        # Liens
        tache_elev = next(
            t
            for t in taches
            if t.findtext("ms:Name", namespaces=ns) == "Élévation structure béton"
        )
        pred = tache_elev.find("ms:PredecessorLink", ns)
        assert pred is not None
        assert pred.findtext("ms:Type", namespaces=ns) == "1"  # FS
        assert pred.findtext("ms:LinkLag", namespaces=ns) == str(2 * 570 * 10)
        assert pred.findtext("ms:LagFormat", namespaces=ns) == "7"

        # Ressources (équipe, engin, matériau)
        ressources = racine.findall("ms:Resources/ms:Resource", ns)
        noms_res = [r.findtext("ms:Name", namespaces=ns) or "" for r in ressources]
        assert any("Équipe Maçonnerie A" in n for n in noms_res)
        assert any("Pelle hydraulique 20T" in n for n in noms_res)
        assert any("Ciment CPJ 42.5" in n for n in noms_res)
        assert len(racine.findall("ms:Assignments/ms:Assignment", ns)) >= 3

        # Réimport lisible par notre propre analyseur + message sans "CCD Digital"
        fichier = SimpleUploadedFile("export.xml", contenu, content_type="application/xml")
        with contexte_entreprise(entreprise_demo.pk):
            analyse = analyser_ms_project(
                projet, fichier, peut_voir_montants=True, peut_chiffrer=True
            )
        assert analyse["statistiques"]["feuilles"] == 3
        assert analyse["statistiques"]["dependances_retenues"] == 2
        for avert in analyse["avertissements"]:
            assert "ccd" not in avert["message"].lower()

        assert JournalAudit.objects.filter(
            action=ActionAudit.EXPORT,
            type_entite="PlanningProjet",
            entite_id=projet.pk,
        ).exists()

    def test_options_et_droit_voir_montants_masquent_couts(self, entreprise_demo):
        _configurer_entreprise_marque_blanche(entreprise_demo)
        donnees = _construire_projet_riche(entreprise_demo)
        projet = donnees["projet"]
        lecteur = _creer_lecteur_sans_montants(entreprise_demo, projet)
        client = _client_pour(lecteur)

        # Même si inclure_couts=true est demandé, !peut_voir_montants bloque tous les <Cost>
        reponse = client.get(
            f"/api/v1/projets/{projet.pk}/planning/ms-project/exporter/",
            {"inclure_avancement": "false", "inclure_couts": "true"},
        )
        assert reponse.status_code == 200
        ns = {"ms": "http://schemas.microsoft.com/project"}
        racine = ET.fromstring(reponse.content)
        assert racine.findall(".//ms:Cost", ns) == []
        for task in racine.findall("ms:Tasks/ms:Task", ns):
            assert task.findtext("ms:PercentComplete", namespaces=ns) == "0"
