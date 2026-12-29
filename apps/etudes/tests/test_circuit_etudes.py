"""Tests Point 23 : circuit d'études, VAO bloquant, levée réserves, verrou découpage,
cascade nature, dérogation, fichiers & délais."""

from __future__ import annotations

import io
from datetime import date, timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.accounts.models import Role, Utilisateur
from apps.accounts.services.authentification import emettre_jetons
from apps.chantier.models import JournalChantier, RapportJournalier
from apps.core.contexte import contexte_entreprise
from apps.core.enums import (
    AvisVisaEtude,
    CategorieDocument,
    EtapeEtude,
    NatureElement,
    NatureProjet,
    PorteeVerrouEtude,
    RoleGlobal,
    RoleTiersChoix,
    StatutDossierEtude,
    StatutProjet,
    StatutRapport,
    StatutUtilisateur,
    TypeSourceLiaison,
)
from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.etudes.models import DossierEtude
from apps.etudes.services import (
    VerrouEtudesMarchePublic,
    accorder_derogation_etude,
    calculer_suivi_delai_dossier,
    creer_dossier_etude,
    deposer_version_etude,
    detecter_et_notifier_retards_instruction,
    enregistrer_visa_etude,
    evaluer_verrou_etudes_projet,
    lever_reserves_etude,
    revoquer_derogation_etude,
    verifier_verrou_travaux_pour_journal,
)
from apps.ged.models import Document, LiaisonDocument
from apps.notifications.models import Notification
from apps.projets.models import (
    Dependance,
    Element,
    EquipeChantier,
    ModeMesure,
    NiveauProjet,
    Projet,
)
from apps.projets.models.dependance import TypeDependance
from apps.projets.services.arbre import (
    ajouter_element,
    cloturer_feuille,
    deplacer_element,
    mesurer_feuille,
    modifier_element,
)
from apps.projets.services.equipes import affecter_equipe
from apps.tiers.models import RoleTiers, Tiers


def _pdf(nom: str = "plan.pdf") -> SimpleUploadedFile:
    from pypdf import PdfWriter

    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(buf)
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="application/pdf")


def _creer_niveaux_base(projet: Projet):
    n1 = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot")
    n2 = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Sous-lot")
    n3 = NiveauProjet.objects.create(projet=projet, ordre=3, libelle="Tâche")
    return n1, n2, n3


@pytest.mark.django_db
def test_circuit_complet_vao_bloquant_levee_reserves_et_reouverture_post_bpe(
    entreprise_demo, utilisateur_dg
):
    projet = Projet.objects.create(
        nom="Chantier Études Public",
        reference="PRJ-ETU-01",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    niveau_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot")
    niveau_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche")
    lot = Element.objects.create(
        projet=projet,
        niveau=niveau_lot,
        libelle="Lot Structures",
        nature=NatureElement.TRAVAUX,
    )
    tache_etude_pct = Element.objects.create(
        projet=projet,
        niveau=niveau_tache,
        parent=lot,
        libelle="Plans béton armé",
        nature=NatureElement.ETUDE,
        mode_mesure=ModeMesure.POURCENTAGE,
    )
    tache_etude_jalon = Element.objects.create(
        projet=projet,
        niveau=niveau_tache,
        parent=lot,
        libelle="Note de calcul fondations",
        nature=NatureElement.ETUDE,
        mode_mesure=ModeMesure.JALON,
    )
    tache_travaux = Element.objects.create(
        projet=projet,
        niveau=niveau_tache,
        parent=lot,
        libelle="Coulage semelles",
        nature=NatureElement.TRAVAUX,
        mode_mesure=ModeMesure.POURCENTAGE,
    )
    Dependance.objects.create(
        projet=projet,
        predecesseur=tache_etude_pct,
        successeur=tache_travaux,
        type_lien=TypeDependance.FS,
    )

    # Équipe ouvrière refusée sur une tâche d'étude.
    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Maçons")
    with pytest.raises(ErreurMetier):
        affecter_equipe(equipe, tache_etude_pct, createur=utilisateur_dg)

    dossier = creer_dossier_etude(
        projet,
        titre="Dossier ferraillage fondations",
        elements_ids=[tache_etude_pct.pk, tache_etude_jalon.pk],
        portee_verrou=PorteeVerrouEtude.CIBLEE,
        fichier=_pdf("ferraillage_v1.pdf"),
        auteur=utilisateur_dg,
    )
    assert dossier.statut == StatutDossierEtude.EN_COURS_VISAS
    assert dossier.etape_courante == EtapeEtude.NORMALISATION
    assert dossier.etape_entree_le is not None

    # Verrou ciblé actif au journal ET sur la mesure directe / clôture du découpage.
    with pytest.raises(VerrouEtudesMarchePublic):
        verifier_verrou_travaux_pour_journal(projet, [str(tache_travaux.pk)])
    with pytest.raises(VerrouEtudesMarchePublic):
        mesurer_feuille(
            tache_travaux,
            auteur=utilisateur_dg,
            pourcentage_declare=20,
            commentaire="Tentative contournement découpage",
        )
    with pytest.raises(VerrouEtudesMarchePublic):
        cloturer_feuille(tache_travaux, auteur=utilisateur_dg)

    # Une tâche d'étude reste mesurable directement depuis le découpage ; un parent est refusé.
    mesurer_feuille(
        tache_etude_pct,
        auteur=utilisateur_dg,
        pourcentage_declare=30,
        commentaire="Avancement production BET",
    )
    with pytest.raises(ErreurMetier):
        mesurer_feuille(
            lot,
            auteur=utilisateur_dg,
            pourcentage_declare=50,
            commentaire="Interdit sur un parent",
        )

    # Justificatif obligatoire sur marché public.
    with pytest.raises(ValidationError):
        enregistrer_visa_etude(
            dossier,
            etape=EtapeEtude.NORMALISATION,
            avis=AvisVisaEtude.VAO,
            date_decision=date.today(),
            commentaire="Préciser l'enrobage",
            enregistre_par=utilisateur_dg,
        )

    # Avis VAO Normalisation : passe en RESERVES_A_LEVER (ne passe pas encore à MOE).
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.NORMALISATION,
        avis=AvisVisaEtude.VAO,
        date_decision=date.today(),
        commentaire="Préciser l'enrobage",
        justificatif_fichier=_pdf("pv_norm_vao.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.RESERVES_A_LEVER
    assert dossier.etape_courante == EtapeEtude.NORMALISATION

    # Impossible de viser MOE tant que les réserves Normalisation ne sont pas levées.
    with pytest.raises(ErreurMetier):
        enregistrer_visa_etude(
            dossier,
            etape=EtapeEtude.MOE,
            avis=AvisVisaEtude.VSO,
            date_decision=date.today(),
            justificatif_fichier=_pdf("pv_moe.pdf"),
            enregistre_par=utilisateur_dg,
        )

    # Levée des réserves Normalisation : justificatif obligatoire en marché public.
    with pytest.raises(ValidationError):
        lever_reserves_etude(
            dossier,
            date_decision=date.today(),
            commentaire="Enrobage 4 cm confirmé par note complémentaire",
            enregistre_par=utilisateur_dg,
        )

    lever_reserves_etude(
        dossier,
        date_decision=date.today(),
        commentaire="Enrobage 4 cm confirmé par note complémentaire",
        justificatif_fichier=_pdf("pv_levee_norm.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.EN_COURS_VISAS
    assert dossier.etape_courante == EtapeEtude.MOE

    # Avis VAO MOE : bloque le BPE en RESERVES_A_LEVER (tâches ouvertes, verrou actif, pas de BPE).
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.MOE,
        avis=AvisVisaEtude.VAO,
        date_decision=date.today(),
        commentaire="Préciser reprise de bétonnage",
        justificatif_fichier=_pdf("pv_moe_vao.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.RESERVES_A_LEVER
    assert dossier.etape_courante == EtapeEtude.MOE
    assert dossier.date_validation_finale is None
    assert not LiaisonDocument.objects.filter(
        type_source=TypeSourceLiaison.ETUDE_BPE, objet_id=dossier.pk
    ).exists()
    with pytest.raises(VerrouEtudesMarchePublic):
        verifier_verrou_travaux_pour_journal(projet, [str(tache_travaux.pk)])

    # Confirmation levée réserves MOE → VALIDEE_BPE, épinglage PLANS + clôture tâches (pct + jalon).
    lever_reserves_etude(
        dossier,
        date_decision=date.today(),
        commentaire="Détail reprise bétonnage validé par le MOE",
        justificatif_fichier=_pdf("pv_levee_moe.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.VALIDEE_BPE
    assert dossier.etape_courante == EtapeEtude.VALIDEE
    assert dossier.date_validation_finale == date.today()

    liaison_bpe = LiaisonDocument.objects.filter(
        type_source=TypeSourceLiaison.ETUDE_BPE, objet_id=dossier.pk
    ).first()
    assert liaison_bpe is not None
    assert liaison_bpe.document.categorie == CategorieDocument.PLANS
    assert liaison_bpe.document.est_reference is True

    tache_etude_pct.refresh_from_db()
    tache_etude_jalon.refresh_from_db()
    assert tache_etude_pct.cloture is True
    assert float(tache_etude_pct.pourcentage_declare) == 100.0
    assert tache_etude_jalon.cloture is True

    # Verrou levé après BPE (journal + découpage).
    verifier_verrou_travaux_pour_journal(projet, [str(tache_travaux.pk)])

    # Révision v2 post-BPE → désépingle le BPE, remet les visas à zéro ET rouvre les tâches d'étude.
    deposer_version_etude(
        dossier,
        fichier=_pdf("ferraillage_v2.pdf"),
        commentaire="Adaptation suite sondage géotechnique",
        auteur=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.numero_version_courante == 2
    assert dossier.statut == StatutDossierEtude.EN_COURS_VISAS
    assert dossier.etape_courante == EtapeEtude.NORMALISATION
    assert dossier.visas.filter(numero_version=1).count() == 4
    assert dossier.visas.filter(numero_version=2).count() == 0

    liaison_bpe.document.refresh_from_db()
    assert liaison_bpe.document.est_reference is False

    tache_etude_pct.refresh_from_db()
    tache_etude_jalon.refresh_from_db()
    assert tache_etude_pct.cloture is False
    assert float(tache_etude_pct.pourcentage_declare) == 0.0
    assert tache_etude_pct.date_fin_reelle is None
    assert tache_etude_jalon.cloture is False

    # Le verrou travaux se réactive aussitôt sur v2.
    with pytest.raises(VerrouEtudesMarchePublic):
        mesurer_feuille(
            tache_travaux,
            auteur=utilisateur_dg,
            pourcentage_declare=10,
            commentaire="Doit être bloqué sur v2",
        )


@pytest.mark.django_db
def test_derogation_revocation_et_cloture_auto_bpe(entreprise_demo, utilisateur_dg):
    projet = Projet.objects.create(
        nom="Chantier Dérogation",
        reference="PRJ-ETU-DER",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    dossier = creer_dossier_etude(
        projet,
        titre="Plan d'implantation général",
        portee_verrou=PorteeVerrouEtude.GLOBALE,
        fichier=_pdf("implantation.pdf"),
        auteur=utilisateur_dg,
    )
    with pytest.raises(VerrouEtudesMarchePublic):
        verifier_verrou_travaux_pour_journal(projet, [])

    with pytest.raises(ValidationError):
        accorder_derogation_etude(
            dossier,
            motif="Trop court",
            accord_moa_fichier=_pdf("accord.pdf"),
            accorde_par=utilisateur_dg,
        )

    derog = accorder_derogation_etude(
        dossier,
        motif="Autorisation exceptionnelle du maître d'ouvrage pour lancer les terrassements.",
        accord_moa_fichier=_pdf("accord_moa.pdf"),
        accorde_par=utilisateur_dg,
    )
    eval_verrou = evaluer_verrou_etudes_projet(projet)
    assert eval_verrou["bloque_global"] is False
    assert eval_verrou["demarre_sous_derogation"] is True
    verifier_verrou_travaux_pour_journal(projet, [])

    # Révocation par la Direction : motif obligatoire >= 10 car., rétablit le verrou.
    with pytest.raises(ValidationError):
        revoquer_derogation_etude(derog, motif="Court", revoquee_par=utilisateur_dg)

    revoquer_derogation_etude(
        derog,
        motif="Suspension demandée par le maître d'ouvrage suite anomalie topo.",
        revoquee_par=utilisateur_dg,
    )
    derog.refresh_from_db()
    assert derog.est_active is False
    assert derog.est_revoquee is True
    assert derog.cloturee_le is not None
    with pytest.raises(VerrouEtudesMarchePublic):
        verifier_verrou_travaux_pour_journal(projet, [])

    # Nouvelle dérogation puis validation BPE → clôture automatique (sans suppression historique).
    derog2 = accorder_derogation_etude(
        dossier,
        motif="Reprise autorisée par le maître d'ouvrage en attente du visa final MOE.",
        accord_moa_fichier=_pdf("accord_moa_2.pdf"),
        accorde_par=utilisateur_dg,
    )
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.NORMALISATION,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("pv_norm.pdf"),
        enregistre_par=utilisateur_dg,
    )
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.MOE,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("pv_moe.pdf"),
        enregistre_par=utilisateur_dg,
    )
    derog2.refresh_from_db()
    assert derog2.est_active is False
    assert derog2.est_revoquee is False
    assert derog2.cloturee_le is not None
    assert dossier.derogations.count() == 2
    eval_final = evaluer_verrou_etudes_projet(projet)
    assert eval_final["demarre_sous_derogation"] is False


@pytest.mark.django_db
def test_cascade_nature_etude_heritage_et_garde_fous(entreprise_demo, utilisateur_dg):
    projet = Projet.objects.create(
        nom="Chantier Cascade Nature",
        reference="PRJ-ETU-CAS",
        nature_projet=NatureProjet.PRIVE,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    n1, n2, n3 = _creer_niveaux_base(projet)

    lot = ajouter_element(projet, libelle="Phase Conception", niveau=n1, auteur=utilisateur_dg)
    sous_lot = ajouter_element(
        projet, parent=lot, libelle="Génie Civil", niveau=n2, auteur=utilisateur_dg
    )
    tache = ajouter_element(
        projet, parent=sous_lot, libelle="Plans coffrage", niveau=n3, auteur=utilisateur_dg
    )

    # Bascule du parent Lot vers ETUDE → cascade sur fils et petits-fils + exclusion journal.
    modifier_element(lot, donnees={"nature": NatureElement.ETUDE}, auteur=utilisateur_dg)
    lot.refresh_from_db()
    sous_lot.refresh_from_db()
    tache.refresh_from_db()
    assert lot.nature == NatureElement.ETUDE
    assert sous_lot.nature == NatureElement.ETUDE
    assert tache.nature == NatureElement.ETUDE
    assert lot.suivre_au_journal is False
    assert sous_lot.suivre_au_journal is False
    assert tache.suivre_au_journal is False

    # Tout enfant créé sous un parent ETUDE hérite automatiquement de ETUDE et hors journal.
    nouvelle_tache = ajouter_element(
        projet, parent=sous_lot, libelle="Note de calcul vent", auteur=utilisateur_dg
    )
    assert nouvelle_tache.nature == NatureElement.ETUDE
    assert nouvelle_tache.suivre_au_journal is False

    # Impossible de forcer TRAVAUX sous un parent ETUDE.
    with pytest.raises(ErreurMetier):
        ajouter_element(
            projet,
            parent=sous_lot,
            libelle="Tâche travaux interdite",
            nature=NatureElement.TRAVAUX,
            auteur=utilisateur_dg,
        )

    # Impossible de repasser un enfant seul en TRAVAUX tant que son parent est ETUDE.
    with pytest.raises(ErreurMetier):
        modifier_element(
            tache, donnees={"nature": NatureElement.TRAVAUX}, auteur=utilisateur_dg
        )

    # Garde-fou retour TRAVAUX : bloqué si un dossier d'étude actif est lié à la branche.
    dossier = creer_dossier_etude(
        projet,
        titre="Dossier coffrage",
        elements_ids=[tache.pk],
        auteur=utilisateur_dg,
    )
    with pytest.raises(ErreurConflit):
        modifier_element(lot, donnees={"nature": NatureElement.TRAVAUX}, auteur=utilisateur_dg)

    # Une fois le dossier détaché, la bascule retour TRAVAUX cascade bien sur toute la branche.
    dossier.elements.clear()
    modifier_element(lot, donnees={"nature": NatureElement.TRAVAUX}, auteur=utilisateur_dg)
    for item in (lot, sous_lot, tache, nouvelle_tache):
        item.refresh_from_db()
        assert item.nature == NatureElement.TRAVAUX
        assert item.suivre_au_journal is True

    # Garde-fou bascule TRAVAUX -> ETUDE : bloqué si saisies terrain dans le journal de chantier.
    rapport = RapportJournalier.objects.create(
        projet=projet,
        date_rapport=date.today(),
        auteur=utilisateur_dg,
        statut=StatutRapport.BROUILLON,
    )
    JournalChantier.objects.create(
        rapport=rapport,
        saisie={"activites": [{"activite_id": str(tache.pk), "pourcentage_jour": 15}]},
    )
    with pytest.raises(ErreurConflit):
        modifier_element(lot, donnees={"nature": NatureElement.ETUDE}, auteur=utilisateur_dg)


@pytest.mark.django_db
def test_api_etudes_ciblage_explicite_edition_fichiers_tiers_et_delais(
    entreprise_demo, utilisateur_dg
):
    projet = Projet.objects.create(
        nom="Chantier API Études",
        reference="PRJ-ETU-API",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    n1, _n2, _n3 = _creer_niveaux_base(projet)
    lot_etudes = ajouter_element(
        projet,
        libelle="Études d'exécution",
        niveau=n1,
        nature=NatureElement.ETUDE,
        auteur=utilisateur_dg,
    )
    tache_etude_1 = ajouter_element(
        projet, parent=lot_etudes, libelle="Plan électrique", auteur=utilisateur_dg
    )
    tache_etude_2 = ajouter_element(
        projet, parent=lot_etudes, libelle="Plan plomberie", auteur=utilisateur_dg
    )

    lot_travaux = ajouter_element(
        projet,
        libelle="Lot Second Œuvre",
        niveau=n1,
        nature=NatureElement.TRAVAUX,
        auteur=utilisateur_dg,
    )
    tache_travaux = ajouter_element(
        projet,
        parent=lot_travaux,
        libelle="Incorporation gaines",
        nature=NatureElement.TRAVAUX,
        mode_mesure=ModeMesure.POURCENTAGE,
        auteur=utilisateur_dg,
    )

    bet = Tiers.objects.create(raison_sociale="BET Ingénierie Ivoire", telephone="+2250700000001")
    RoleTiers.objects.create(tiers=bet, role=RoleTiersChoix.BUREAU_ETUDE)

    # Deuxième collaborateur sur le projet pour recevoir les notifications (auteur exclu).
    role_cp = Role.objects.filter(code="CP").first()
    utilisateur_cp = Utilisateur.objects.create_user(
        email="cp-etudes@demo.ci",
        password="TestPassword123!",
        prenom="Chef",
        nom="Projet",
        role=role_cp,
        role_global=RoleGlobal.CHEF_PROJET,
        statut=StatutUtilisateur.ACTIF,
    )
    projet.chef_projet = utilisateur_cp
    projet.save(update_fields=["chef_projet"])

    jeton = emettre_jetons(utilisateur_dg)["access"]
    client = APIClient(HTTP_HOST="localhost")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")

    # 1. Création sans ciblage travaux explicite → avertissement_verrou_sans_cible == True
    resp_create = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/",
        data={
            "titre": "Dossier Fluides RDC",
            "portee_verrou": PorteeVerrouEtude.CIBLEE,
            "elements_ids": [str(tache_etude_1.pk), str(tache_etude_2.pk)],
            "tiers_bet_id": str(bet.pk),
            "delai_instruction_jours": 5,
            "fichier": _pdf("fluides_v1.pdf"),
        },
        format="multipart",
    )
    assert resp_create.status_code == 201, resp_create.data
    corps = resp_create.data
    dossier_id = corps["id"]
    assert len(corps["elements_ids"]) == 2
    assert corps["tiers_bet_id"] == str(bet.pk)
    assert corps["tiers_bet_nom"] == "BET Ingénierie Ivoire"
    assert corps["delai_instruction_jours"] == 5
    assert corps["avertissement_verrou_sans_cible"] is True
    assert corps["elements_travaux_bloques"] == []

    # 2. Modification PATCH avec ciblage explicite sur le lot travaux parent.
    resp_patch = client.patch(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/",
        data={
            "titre": "Dossier Fluides RDC & R+1",
            "elements_travaux_verrouilles_ids": [str(lot_travaux.pk)],
            "delai_instruction_jours": 3,
        },
        format="json",
    )
    assert resp_patch.status_code == 200, resp_patch.data
    assert resp_patch.data["titre"] == "Dossier Fluides RDC & R+1"
    assert resp_patch.data["avertissement_verrou_sans_cible"] is False
    assert [e["id"] for e in resp_patch.data["elements_travaux_bloques"]] == [str(tache_travaux.pk)]

    # Vérifie via REST API que mesure directe et clôture du découpage sont bloquées (409).
    resp_mesure_bloquee = client.post(
        f"/api/v1/elements/{tache_travaux.pk}/mesure/",
        data={"pourcentage_declare": 25, "commentaire": "Bloqué par verrou ciblé explicite"},
        format="json",
    )
    assert resp_mesure_bloquee.status_code == 409
    assert resp_mesure_bloquee.data["erreur"]["code"] == "verrou_etudes_marche_public"

    resp_cloture_bloquee = client.post(f"/api/v1/elements/{tache_travaux.pk}/cloturer/")
    assert resp_cloture_bloquee.status_code == 409
    assert resp_cloture_bloquee.data["erreur"]["code"] == "verrou_etudes_marche_public"

    # 3. Téléchargement / aperçu inline PDF de la pièce courante via la route dédiée.
    doc_courant_id = resp_patch.data["version_courante"]["document_id"]
    resp_pdf = client.get(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/fichiers/{doc_courant_id}/?inline=1"
    )
    assert resp_pdf.status_code == 200
    assert resp_pdf["Content-Type"] == "application/pdf"
    assert "inline" in resp_pdf["Content-Disposition"]

    # Document non rattaché au dossier -> 404.
    with contexte_entreprise(entreprise_demo):
        autre_doc = Document.objects.create(
            projet=projet,
            categorie=CategorieDocument.DIVERS,
            nom="Autre document sans lien",
            createur=utilisateur_dg,
        )
    resp_404 = client.get(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/fichiers/{autre_doc.pk}/"
    )
    assert resp_404.status_code == 404

    # 4. Enregistrement d'un visa externe (tiers hors plateforme) : nom signataire requis.
    resp_tiers_err = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/visas/",
        data={
            "etape": EtapeEtude.NORMALISATION,
            "avis": AvisVisaEtude.VAO,
            "date_decision": date.today().isoformat(),
            "commentaire": "Compléter le schéma unifilaire",
            "est_visa_tiers": "true",
            "justificatif_fichier": _pdf("pv_veritas.pdf"),
        },
        format="multipart",
    )
    assert resp_tiers_err.status_code == 400

    resp_tiers_ok = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/visas/",
        data={
            "etape": EtapeEtude.NORMALISATION,
            "avis": AvisVisaEtude.VAO,
            "date_decision": date.today().isoformat(),
            "commentaire": "Compléter le schéma unifilaire",
            "est_visa_tiers": "true",
            "auteur_nom": "Bureau Veritas — Ing. Konan",
            "justificatif_fichier": _pdf("pv_veritas.pdf"),
        },
        format="multipart",
    )
    assert resp_tiers_ok.status_code == 201, resp_tiers_ok.data
    assert resp_tiers_ok.data["visa"]["est_visa_tiers"] is True
    assert resp_tiers_ok.data["visa"]["auteur_nom"] == "Bureau Veritas — Ing. Konan"
    assert resp_tiers_ok.data["dossier"]["statut"] == StatutDossierEtude.RESERVES_A_LEVER

    # 5. Suivi de délai d'instruction & détection de dépassement.
    with contexte_entreprise(entreprise_demo):
        dossier_obj = DossierEtude.objects.get(pk=dossier_id)
        dossier_obj.etape_entree_le = timezone.now() - timedelta(days=20)
        dossier_obj.save(update_fields=["etape_entree_le"])
        suivi = calculer_suivi_delai_dossier(dossier_obj)
        assert suivi["est_en_retard_instruction"] is True
        assert suivi["jours_retard_instruction"] > 0

        nb_alertes = detecter_et_notifier_retards_instruction(projet=projet)
        assert nb_alertes == 1
        assert Notification.objects.filter(
            projet=projet,
            destinataire=utilisateur_cp,
            type_evenement="ETUDE_DELAI_DEPASSE",
        ).exists()

    # 6. Levée des réserves via endpoint dédié.
    resp_levee = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/lever-reserves/",
        data={
            "date_decision": date.today().isoformat(),
            "commentaire": "Schéma unifilaire reçu et vérifié conforme",
            "est_visa_tiers": "true",
            "auteur_nom": "Bureau Veritas — Ing. Konan",
            "justificatif_fichier": _pdf("pv_levee_veritas.pdf"),
        },
        format="multipart",
    )
    assert resp_levee.status_code == 201, resp_levee.data
    assert resp_levee.data["visa"]["avis"] == AvisVisaEtude.LEVEE_RESERVES
    assert resp_levee.data["dossier"]["statut"] == StatutDossierEtude.EN_COURS_VISAS
    assert resp_levee.data["dossier"]["etape_courante"] == EtapeEtude.MOE

    # 7. Dérogation + révocation via REST API.
    resp_derog = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/deroger/",
        data={
            "motif": "Autorisation écrite exceptionnelle du maître d'ouvrage pour les gaines.",
            "accord_moa_fichier": _pdf("accord_moa_gaines.pdf"),
        },
        format="multipart",
    )
    assert resp_derog.status_code == 201, resp_derog.data
    derog_id = resp_derog.data["derogation"]["id"]
    assert resp_derog.data["dossier"]["demarre_sous_derogation"] is True

    resp_revoq = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/derogations/{derog_id}/revoquer/",
        data={"motif": "Décision de la Direction de suspendre la dérogation suite audit."},
        format="json",
    )
    assert resp_revoq.status_code == 200, resp_revoq.data
    assert resp_revoq.data["derogation"]["est_active"] is False
    assert resp_revoq.data["derogation"]["est_revoquee"] is True
    assert resp_revoq.data["dossier"]["demarre_sous_derogation"] is False


@pytest.mark.django_db
def test_garde_fous_avances_parent_etude_bpe_derogation_double_notifs_et_version_id(
    entreprise_demo, utilisateur_dg
):
    """Couvre les cas limites critiques :
    1. Dossier lié à un parent `ETUDE` → BPE clôture ses feuilles (pas `cloture=True` sur le parent)
       et une révision post-BPE rouvre bien les feuilles.
    2. Dérogation concurrente refusée (ErreurConflit).
    3. Déduplication des notifications (un destinataire multi-permissions reçoit `compteur == 1`)
       + relance SLA à J+3 qui émet bien une nouvelle notification + reset alerte sur modif délai.
    4. `?version_id=invalide` sur `/fichiers/<doc>/` renvoie 404 (jamais 500).
    5. Déplacement d'une branche `TRAVAUX` sous un parent `ETUDE` refusé (`ErreurMetier`),
       bascule vers `ETUDE` d'une tâche ciblée en verrou refusée (`ErreurConflit`),
       et `suivre_au_journal=True` sur une tâche `ETUDE` refusé (`ErreurMetier`).
    """
    projet = Projet.objects.create(
        nom="Chantier Cas Limites Point 23",
        reference="PRJ-ETU-EDGE",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    n1, n2, _n3 = _creer_niveaux_base(projet)

    lot_etudes = ajouter_element(
        projet,
        libelle="Lot Études Structure",
        niveau=n1,
        nature=NatureElement.ETUDE,
        auteur=utilisateur_dg,
    )
    feuille_etude_1 = ajouter_element(
        projet,
        parent=lot_etudes,
        libelle="Note de calcul",
        mode_mesure=ModeMesure.POURCENTAGE,
        montant=100_000,
        auteur=utilisateur_dg,
    )
    feuille_etude_2 = ajouter_element(
        projet,
        parent=lot_etudes,
        libelle="Plans coffrage",
        mode_mesure=ModeMesure.JALON,
        montant=100_000,
        auteur=utilisateur_dg,
    )
    lot_travaux = ajouter_element(
        projet,
        libelle="Lot Gros Œuvre",
        niveau=n1,
        nature=NatureElement.TRAVAUX,
        auteur=utilisateur_dg,
    )
    tache_travaux = ajouter_element(
        projet,
        parent=lot_travaux,
        libelle="Voiles béton",
        niveau=n2,
        nature=NatureElement.TRAVAUX,
        auteur=utilisateur_dg,
    )

    # 1. Dossier lié au PARENT `ETUDE` + ciblage explicite sur `tache_travaux`.
    dossier = creer_dossier_etude(
        projet,
        titre="Dossier global structure",
        elements_ids=[lot_etudes.pk],
        elements_travaux_verrouilles_ids=[tache_travaux.pk],
        portee_verrou=PorteeVerrouEtude.CIBLEE,
        fichier=_pdf("struct_v1.pdf"),
        delai_instruction_jours=2,
        auteur=utilisateur_dg,
    )

    # 2. Deuxième dérogation concurrente refusée (ErreurConflit).
    accorder_derogation_etude(
        dossier,
        motif="Première dérogation écrite du maître d'ouvrage pour démarrer les fouilles.",
        accord_moa_fichier=_pdf("moa1.pdf"),
        accorde_par=utilisateur_dg,
    )
    with pytest.raises(ErreurConflit):
        accorder_derogation_etude(
            dossier,
            motif="Deuxième dérogation concurrente qui doit être refusée immédiatement.",
            accord_moa_fichier=_pdf("moa2.pdf"),
            accorde_par=utilisateur_dg,
        )

    # 3. Garde-fous arbre : déplacement TRAVAUX sous ETUDE, verrouillé → ETUDE, journal=True.
    with pytest.raises(ErreurMetier):
        deplacer_element(tache_travaux, lot_etudes, auteur=utilisateur_dg)
    with pytest.raises(ErreurConflit):
        modifier_element(
            tache_travaux, donnees={"nature": NatureElement.ETUDE}, auteur=utilisateur_dg
        )
    with pytest.raises(ErreurMetier):
        modifier_element(
            feuille_etude_1, donnees={"suivre_au_journal": True}, auteur=utilisateur_dg
        )

    # 4. Déduplication des notifications + relance J+3 + reset alerte sur modification délai.
    role_cp = Role.objects.filter(code="CP").first()
    utilisateur_cp = Utilisateur.objects.create_user(
        email="cp-dedup@demo.ci",
        password="TestPassword123!",
        prenom="Chef",
        nom="Dedup",
        role=role_cp,
        role_global=RoleGlobal.CHEF_PROJET,
        statut=StatutUtilisateur.ACTIF,
    )
    projet.chef_projet = utilisateur_cp
    projet.save(update_fields=["chef_projet"])

    dossier.etape_entree_le = timezone.now() - timedelta(days=20)
    dossier.save(update_fields=["etape_entree_le"])
    jour_0 = timezone.localdate()
    assert detecter_et_notifier_retards_instruction(projet=projet, aujourd_hui=jour_0) == 1
    notifs_j0 = list(
        Notification.objects.filter(
            projet=projet,
            destinataire=utilisateur_cp,
            type_evenement="ETUDE_DELAI_DEPASSE",
        )
    )
    assert len(notifs_j0) == 1
    assert notifs_j0[0].compteur == 1

    # À J+1, l'intervalle de 3 jours bloque la relance.
    assert (
        detecter_et_notifier_retards_instruction(
            projet=projet, aujourd_hui=jour_0 + timedelta(days=1)
        )
        == 0
    )
    # À J+3, une nouvelle relance distincte est créée même si la première n'a pas été lue.
    assert (
        detecter_et_notifier_retards_instruction(
            projet=projet, aujourd_hui=jour_0 + timedelta(days=3)
        )
        == 1
    )
    assert (
        Notification.objects.filter(
            projet=projet,
            destinataire=utilisateur_cp,
            type_evenement="ETUDE_DELAI_DEPASSE",
        ).count()
        == 2
    )

    # Modifier le délai d'instruction réinitialise `alerte_delai_envoyee_le`.
    from apps.etudes.services import modifier_dossier_etude

    dossier = modifier_dossier_etude(
        dossier, donnees={"delai_instruction_jours": 5}, auteur=utilisateur_dg
    )
    dossier.refresh_from_db()
    assert dossier.alerte_delai_envoyee_le is None

    # 5. Validation BPE d'un dossier lié au PARENT `ETUDE` : ferme ses 2 feuilles, PAS le parent.
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.NORMALISATION,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("norm.pdf"),
        enregistre_par=utilisateur_dg,
    )
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.MOE,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("moe.pdf"),
        enregistre_par=utilisateur_dg,
    )
    lot_etudes.refresh_from_db()
    feuille_etude_1.refresh_from_db()
    feuille_etude_2.refresh_from_db()
    assert lot_etudes.cloture is False
    assert float(lot_etudes.avancement) == 100.0
    assert feuille_etude_1.cloture is True
    assert float(feuille_etude_1.pourcentage_declare) == 100.0
    assert feuille_etude_2.cloture is True

    # Révision post-BPE rouvre les 2 feuilles descendantes et remet l'avancement parent à 0 %.
    deposer_version_etude(
        dossier,
        fichier=_pdf("struct_v2.pdf"),
        commentaire="Reprise après sondage",
        auteur=utilisateur_dg,
    )
    lot_etudes.refresh_from_db()
    feuille_etude_1.refresh_from_db()
    feuille_etude_2.refresh_from_db()
    assert feuille_etude_1.cloture is False
    assert feuille_etude_2.cloture is False
    assert float(lot_etudes.avancement) == 0.0

    # 6. `?version_id=invalide` sur `/fichiers/<doc_id>/` retourne 404 proprement (pas 500).
    jeton = emettre_jetons(utilisateur_dg)["access"]
    client = APIClient(HTTP_HOST="localhost")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")
    resp_bad_ver = client.get(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier.pk}/fichiers/{dossier.document_courant_id}/?version_id=pas-un-uuid"
    )
    assert resp_bad_ver.status_code == 404


@pytest.mark.django_db
def test_multi_fichiers_sur_les_6_zones_etudes(entreprise_demo, utilisateur_dg):
    """Couvre l'importation multi-fichiers sur les 6 zones Études via l'API multipart."""
    projet = Projet.objects.create(
        nom="Pont Multi-Fichiers",
        reference="PRJ-MULTI-01",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
    )
    n1, _n2, _n3 = _creer_niveaux_base(projet)
    tache_etude = Element.objects.create(
        projet=projet,
        niveau=n1,
        libelle="Études d'exécution structure",
        nature=NatureElement.ETUDE,
        mode_mesure=ModeMesure.POURCENTAGE,
    )
    tache_travaux = Element.objects.create(
        projet=projet,
        niveau=n1,
        libelle="Gros œuvre tablier",
        nature=NatureElement.TRAVAUX,
        mode_mesure=ModeMesure.POURCENTAGE,
    )

    jeton = emettre_jetons(utilisateur_dg)["access"]
    client = APIClient(HTTP_HOST="localhost")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jeton}")

    # 1. Création dossier standard avec 2 livrables.
    resp_create = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/",
        data={
            "titre": "Plans coffrage et note de calcul",
            "portee_verrou": PorteeVerrouEtude.CIBLEE,
            "elements_ids": [str(tache_etude.pk)],
            "elements_travaux_verrouilles_ids": [str(tache_travaux.pk)],
            "fichiers": [_pdf("coffrage_v1.pdf"), _pdf("note_calcul_v1.pdf")],
            "commentaire_depot": "Lot complet v1",
        },
        format="multipart",
    )
    assert resp_create.status_code == 201, resp_create.data
    dossier_id = resp_create.data["id"]
    fichiers_v1 = resp_create.data["version_courante"]["fichiers"]
    assert len(fichiers_v1) == 2
    assert {f["nom_fichier"] for f in fichiers_v1} == {"coffrage_v1.pdf", "note_calcul_v1.pdf"}

    # Téléchargement de chacune des 2 pièces.
    for piece in fichiers_v1:
        r_dl = client.get(
            f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/fichiers/{piece['document_id']}/"
        )
        assert r_dl.status_code == 200

    # 2. Création dossier Fournie MOA avec 2 plans + 2 justificatifs MOA.
    resp_moa = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/",
        data={
            "titre": "Étude géotechnique MOA",
            "portee_verrou": PorteeVerrouEtude.CIBLEE,
            "elements_ids": [str(tache_etude.pk)],
            "fournie_par_moa": "true",
            "fichiers": [_pdf("geotech_rapport.pdf"), _pdf("geotech_annexes.pdf")],
            "justificatifs_moa_fichiers": [_pdf("courrier_moa_1.pdf"), _pdf("visa_moa_2.pdf")],
        },
        format="multipart",
    )
    assert resp_moa.status_code == 201, resp_moa.data
    assert len(resp_moa.data["justificatifs_moa"]) == 2
    assert len(resp_moa.data["documents_bpe"]) == 2

    # 3. Visa Normalisation VAO avec 2 justificatifs.
    resp_vao = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/visas/",
        data={
            "etape": EtapeEtude.NORMALISATION,
            "avis": AvisVisaEtude.VAO,
            "date_decision": date.today().isoformat(),
            "commentaire": "Préciser enrobage sur appuis",
            "justificatifs_fichiers": [_pdf("fiche_vao.pdf"), _pdf("annexe_vao.pdf")],
        },
        format="multipart",
    )
    assert resp_vao.status_code == 201, resp_vao.data
    assert len(resp_vao.data["visa"]["justificatifs"]) == 2

    # 4. Dérogation Direction avec 2 accords écrits MOA.
    resp_derog = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/deroger/",
        data={
            "motif": "Autorisation exceptionnelle de démarrage avant levée des réserves mineures.",
            "accords_moa_fichiers": [_pdf("accord_moa_p1.pdf"), _pdf("accord_moa_p2.pdf")],
        },
        format="multipart",
    )
    assert resp_derog.status_code == 201, resp_derog.data
    assert len(resp_derog.data["derogation"]["accords_moa"]) == 2
    for acc in resp_derog.data["derogation"]["accords_moa"]:
        r_acc = client.get(
            f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/fichiers/{acc['document_id']}/"
        )
        assert r_acc.status_code == 200

    # 5. Levée des réserves Normalisation avec 2 justificatifs.
    resp_levee = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/lever-reserves/",
        data={
            "date_decision": date.today().isoformat(),
            "commentaire": "Réserves d'enrobage levées sur les 2 plans",
            "justificatifs_fichiers": [_pdf("levee_1.pdf"), _pdf("levee_2.pdf")],
        },
        format="multipart",
    )
    assert resp_levee.status_code == 201, resp_levee.data
    assert len(resp_levee.data["visa"]["justificatifs"]) == 2

    # Validation MOE VSO → les 2 livrables v1 passent en BPE dans GED PLANS.
    resp_moe = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/visas/",
        data={
            "etape": EtapeEtude.MOE,
            "avis": AvisVisaEtude.VSO,
            "date_decision": date.today().isoformat(),
            "justificatifs_fichiers": [_pdf("visa_moe_bpe.pdf")],
        },
        format="multipart",
    )
    assert resp_moe.status_code == 201, resp_moe.data
    assert len(resp_moe.data["dossier"]["documents_bpe"]) == 2

    # 6. Nouvelle révision v2 avec 3 fichiers : v1 reste conservée et consultable.
    resp_v2 = client.post(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/versions/",
        data={
            "fichiers": [
                _pdf("coffrage_v2.pdf"),
                _pdf("ferraillage_v2.pdf"),
                _pdf("note_calcul_v2.pdf"),
            ],
            "commentaire": "Mise à jour complète v2",
        },
        format="multipart",
    )
    assert resp_v2.status_code == 200, resp_v2.data
    assert resp_v2.data["version_courante"]["numero"] == 2
    assert len(resp_v2.data["version_courante"]["fichiers"]) == 3
    assert len(resp_v2.data["versions"]) == 5
    assert resp_v2.data["documents_bpe"] == []

    # Vérifie que la 2e pièce de v1 reste téléchargeable.
    doc_v1_second = fichiers_v1[1]["document_id"]
    r_v1 = client.get(
        f"/api/v1/projets/{projet.pk}/etudes/{dossier_id}/fichiers/{doc_v1_second}/"
    )
    assert r_v1.status_code == 200
