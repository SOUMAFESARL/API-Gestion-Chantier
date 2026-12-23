"""Tests Lot 3 : circuit d'études 3 étapes, versions, BPE GED, verrou public et dérogation."""

from __future__ import annotations

from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.exceptions import ValidationError

from apps.core.enums import (
    AvisVisaEtude,
    CategorieDocument,
    EtapeEtude,
    NatureElement,
    NatureProjet,
    PorteeVerrouEtude,
    StatutDossierEtude,
    StatutProjet,
    TypeSourceLiaison,
)
from apps.core.exceptions import ErreurMetier
from apps.etudes.services import (
    VerrouEtudesMarchePublic,
    accorder_derogation_etude,
    creer_dossier_etude,
    deposer_version_etude,
    enregistrer_visa_etude,
    evaluer_verrou_etudes_projet,
    verifier_verrou_travaux_pour_journal,
)
from apps.ged.models import LiaisonDocument
from apps.projets.models import Dependance, Element, EquipeChantier, ModeMesure, Projet
from apps.projets.models.dependance import TypeDependance
from apps.projets.services.equipes import affecter_equipe


def _pdf(nom: str = "plan.pdf") -> SimpleUploadedFile:
    import io
    from pypdf import PdfWriter

    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(buf)
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="application/pdf")


@pytest.mark.django_db
def test_circuit_complet_et_reset_visas_sur_v2(entreprise_demo, utilisateur_dg):
    projet = Projet.objects.create(
        nom="Chantier Études Public",
        reference="PRJ-ETU-01",
        nature_projet=NatureProjet.PUBLIC,
        statut=StatutProjet.EN_COURS,
        chef_projet=utilisateur_dg,
    )
    from apps.projets.models import NiveauProjet

    niveau_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot")
    niveau_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche")
    lot = Element.objects.create(
        projet=projet,
        niveau=niveau_lot,
        libelle="Lot Structures",
        nature=NatureElement.TRAVAUX,
    )
    tache_etude = Element.objects.create(
        projet=projet,
        niveau=niveau_tache,
        parent=lot,
        libelle="Plans béton armé",
        nature=NatureElement.ETUDE,
        mode_mesure=ModeMesure.POURCENTAGE,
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
        predecesseur=tache_etude,
        successeur=tache_travaux,
        type_lien=TypeDependance.FS,
    )

    # Équipe ouvrière refusée sur une tâche d'étude.
    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Maçons")
    with pytest.raises(ErreurMetier):
        affecter_equipe(equipe, tache_etude, createur=utilisateur_dg)

    dossier = creer_dossier_etude(
        projet,
        titre="Dossier ferraillage fondations",
        elements_ids=[tache_etude.pk],
        portee_verrou=PorteeVerrouEtude.CIBLEE,
        fichier=_pdf("ferraillage_v1.pdf"),
        auteur=utilisateur_dg,
    )
    assert dossier.statut == StatutDossierEtude.EN_COURS_VISAS
    assert dossier.etape_courante == EtapeEtude.NORMALISATION

    # Verrou ciblé actif sur la tâche travaux dépendante.
    with pytest.raises(VerrouEtudesMarchePublic):
        verifier_verrou_travaux_pour_journal(projet, [str(tache_travaux.pk)])

    # Justificatif obligatoire sur marché public.
    with pytest.raises(ValidationError):
        enregistrer_visa_etude(
            dossier,
            etape=EtapeEtude.NORMALISATION,
            avis=AvisVisaEtude.VAO,
            date_decision=date.today(),
            enregistre_par=utilisateur_dg,
        )

    # Avis VAO passe à MOE avec réserves (arbitrage A2).
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.NORMALISATION,
        avis=AvisVisaEtude.VAO,
        date_decision=date.today(),
        commentaire="Préciser l'enrobage",
        justificatif_fichier=_pdf("pv_norm.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.etape_courante == EtapeEtude.MOE

    # Refus MOE renvoie en reprise BET.
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.MOE,
        avis=AvisVisaEtude.REFUSE,
        date_decision=date.today(),
        commentaire="Revoir section poutre",
        justificatif_fichier=_pdf("pv_moe_refus.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.A_REPRENDRE
    assert dossier.etape_courante == EtapeEtude.DEPOT_BET

    # Nouvelle version v2 remet à zéro les visas et conserve l'historique v1.
    deposer_version_etude(
        dossier,
        fichier=_pdf("ferraillage_v2.pdf"),
        commentaire="Correction section poutre",
        auteur=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.numero_version_courante == 2
    assert dossier.statut == StatutDossierEtude.EN_COURS_VISAS
    assert dossier.etape_courante == EtapeEtude.NORMALISATION
    assert dossier.visas.filter(numero_version=1).count() == 2
    assert dossier.visas.filter(numero_version=2).count() == 0

    # Validation complète v2 → BPE épinglé dans PLANS + tâche étude clôturée à 100 %.
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.NORMALISATION,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("pv_norm_v2.pdf"),
        enregistre_par=utilisateur_dg,
    )
    enregistrer_visa_etude(
        dossier,
        etape=EtapeEtude.MOE,
        avis=AvisVisaEtude.VSO,
        date_decision=date.today(),
        justificatif_fichier=_pdf("pv_moe_v2.pdf"),
        enregistre_par=utilisateur_dg,
    )
    dossier.refresh_from_db()
    assert dossier.statut == StatutDossierEtude.VALIDEE_BPE

    liaison_bpe = LiaisonDocument.objects.filter(
        type_source=TypeSourceLiaison.ETUDE_BPE, objet_id=dossier.pk
    ).first()
    assert liaison_bpe is not None
    assert liaison_bpe.document.categorie == CategorieDocument.PLANS
    assert liaison_bpe.document.est_reference is True

    tache_etude.refresh_from_db()
    assert tache_etude.cloture is True
    assert float(tache_etude.pourcentage_declare) == 100.0

    # Verrou levé après BPE.
    verifier_verrou_travaux_pour_journal(projet, [str(tache_travaux.pk)])


@pytest.mark.django_db
def test_derogation_direction_leve_verrou_marche_public(entreprise_demo, utilisateur_dg):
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

    accorder_derogation_etude(
        dossier,
        motif="Autorisation exceptionnelle du maître d'ouvrage pour lancer les terrassements.",
        accord_moa_fichier=_pdf("accord_moa.pdf"),
        accorde_par=utilisateur_dg,
    )
    eval_verrou = evaluer_verrou_etudes_projet(projet)
    assert eval_verrou["bloque_global"] is False
    assert eval_verrou["demarre_sous_derogation"] is True
    verifier_verrou_travaux_pour_journal(projet, [])
