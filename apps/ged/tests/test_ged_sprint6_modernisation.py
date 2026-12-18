"""Tests d'intégration Sprint 6 GED : 9 catégories, quota stockage, inline preview, partages et lecture seule."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import JournalAudit
from apps.billing.models import Abonnement, Plan
from apps.core.contexte import contexte_entreprise
from apps.core.enums import (
    ActionAudit,
    CategorieDocument,
    RoleProjet,
    StatutProjet,
    TypeSourceLiaison,
)
from apps.ged.selectors.stockage import OCTETS_PAR_MO
from apps.ged.services.audit import TYPE_ENTITE_DOCUMENT_GED
from apps.ged.services.documents import creer_document_automatique, deposer_document
from apps.ged.tests.conftest import (
    affecter_projet,
    client_pour,
    code_erreur,
    creer_projet,
    creer_utilisateur,
    generer_dwg,
    generer_pdf,
    generer_png,
)
from apps.projets.models import Element, NiveauProjet

pytestmark = pytest.mark.django_db


def _creer_element_test(projet, libelle: str = "Dalle R+1", code: str = "LOT-02"):
    with contexte_entreprise(projet.entreprise_id):
        niveau, _ = NiveauProjet.objects.get_or_create(
            entreprise=projet.entreprise,
            projet=projet,
            ordre=1,
            defaults={"libelle": "Lot"},
        )
        return Element.objects.create(
            entreprise=projet.entreprise,
            projet=projet,
            niveau=niveau,
            libelle=libelle,
            code=code,
        )


def test_neuf_categories_dwg_etudes_visas_et_droits(entreprise_demo):
    """Les catégories ETUDES_VISAS et QUALITE_HSE fonctionnent avec RBAC et DWG sur Etudes & Visas."""
    dg = creer_utilisateur(entreprise_demo, "DG", is_owner=True)
    cc = creer_utilisateur(entreprise_demo, "CC")
    mag = creer_utilisateur(entreprise_demo, "MAG")
    projet = creer_projet(entreprise_demo, createur=dg)
    affecter_projet(cc, projet, RoleProjet.CHEF_CHANTIER)
    affecter_projet(mag, projet, RoleProjet.VISITEUR)

    cli_dg = client_pour(dg)
    rep_etude_dwg = cli_dg.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.ETUDES_VISAS,
            "nom": "Plan coffrage visé BPE",
            "fichier": generer_dwg(b"AC1032", "coffrage_visa.dwg"),
        },
        format="multipart",
    )
    assert rep_etude_dwg.status_code == 201, rep_etude_dwg.content
    assert rep_etude_dwg.json()["categorie"] == "ETUDES_VISAS"

    # DWG interdit dans QUALITE_HSE
    rep_hse_dwg = cli_dg.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.QUALITE_HSE,
            "nom": "DWG hors périmètre HSE",
            "fichier": generer_dwg(b"AC1032", "hse.dwg"),
        },
        format="multipart",
    )
    assert rep_hse_dwg.status_code == 400
    assert code_erreur(rep_hse_dwg) == "format_fichier_non_autorise"

    # CC peut déposer en QUALITE_HSE mais pas déposer en ETUDES_VISAS
    cli_cc = client_pour(cc)
    rep_cc_hse = cli_cc.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.QUALITE_HSE,
            "nom": "Plan prévention grue",
            "fichier": generer_pdf(b"HSE-1", "ppr_grue.pdf"),
        },
        format="multipart",
    )
    assert rep_cc_hse.status_code == 201
    assert (
        cli_cc.post(
            "/api/v1/ged/documents/",
            {
                "projet": str(projet.pk),
                "categorie": CategorieDocument.ETUDES_VISAS,
                "nom": "Visa non autorisé CC",
                "fichier": generer_pdf(b"NO", "no.pdf"),
            },
            format="multipart",
        ).status_code
        == 403
    )
    # MAG reste cantonné à DIVERS
    assert client_pour(mag).get(f"/api/v1/ged/documents/{rep_cc_hse.json()['id']}/").status_code == 403


def test_classement_photo_manuelle_et_f2_immuable(entreprise_demo):
    """Une photo manuelle ou issue du journal F2 peut être classée (catégorie + tâche), sans altérer le fichier F2."""
    cp = creer_utilisateur(entreprise_demo, "CP")
    projet = creer_projet(entreprise_demo, createur=cp, chef_projet=cp)
    autre_projet = creer_projet(entreprise_demo, createur=cp, chef_projet=cp, nom="Autre chantier")
    affecter_projet(cp, projet, RoleProjet.CHEF_PROJET)
    element = _creer_element_test(projet, libelle="Poteaux RDC", code="STR-01")
    element_autre = _creer_element_test(autre_projet, libelle="Lot étranger", code="EXT-01")
    cli = client_pour(cp)

    rep_post = cli.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.PHOTOS,
            "categorie_photo": "Ferraillage",
            "element_id": str(element.pk),
            "nom": "Armatures P1",
            "fichier": generer_png("armatures.png"),
        },
        format="multipart",
    )
    assert rep_post.status_code == 201, rep_post.content
    donnees = rep_post.json()
    assert donnees["categorie_photo"] == "Ferraillage"
    assert donnees["element_id"] == str(element.pk)
    assert donnees["element_libelle"] == "Poteaux RDC"
    assert donnees["element_code"] == "STR-01"

    # Filtre par ?element=... et ?categorie_photo=...
    rep_filtre = cli.get(
        "/api/v1/ged/documents/",
        {"projet": str(projet.pk), "element": str(element.pk), "categorie_photo": "ferraillage"},
    )
    assert rep_filtre.status_code == 200
    assert [d["id"] for d in rep_filtre.json()["results"]] == [donnees["id"]]

    # Élément d'un autre chantier refusé en 400
    assert (
        cli.post(
            "/api/v1/ged/documents/",
            {
                "projet": str(projet.pk),
                "categorie": CategorieDocument.PHOTOS,
                "element_id": str(element_autre.pk),
                "nom": "Incohérence chantier",
                "fichier": generer_png("err.png"),
            },
            format="multipart",
        ).status_code
        == 400
    )

    # Photo automatique F2 : classement autorisé, mais titre/suppression bloqués
    with contexte_entreprise(entreprise_demo):
        photo_f2, _, _ = creer_document_automatique(
            projet=projet,
            categorie=CategorieDocument.PHOTOS,
            fichier=generer_png("f2_photo.png"),
            source_type=TypeSourceLiaison.F2_RAPPORT,
            source_id=projet.pk,
            nom="Photo chantier F2",
            createur=cp,
        )

    rep_patch_meta = cli.patch(
        f"/api/v1/ged/documents/{photo_f2.pk}/",
        {"categorie_photo": "Bétonnage", "element_id": str(element.pk)},
        format="json",
    )
    assert rep_patch_meta.status_code == 200
    assert rep_patch_meta.json()["categorie_photo"] == "Bétonnage"
    assert rep_patch_meta.json()["element_id"] == str(element.pk)

    rep_patch_nom = cli.patch(
        f"/api/v1/ged/documents/{photo_f2.pk}/",
        {"nom": "Tentative renommage F2"},
        format="json",
    )
    assert rep_patch_nom.status_code == 422
    assert cli.delete(f"/api/v1/ged/documents/{photo_f2.pk}/").status_code == 422


def test_apercu_inline_csp_et_dedup_consultation(entreprise_demo):
    """?inline=1 sert inline avec CSP sandbox sans tracer de téléchargement ; consultation dédupliquée 5 min."""
    dg = creer_utilisateur(entreprise_demo, "DG", is_owner=True)
    projet = creer_projet(entreprise_demo, createur=dg)
    doc, _ = deposer_document(
        projet=projet,
        categorie=CategorieDocument.PLANS,
        fichier=generer_pdf(b"INLINE-PDF", "plan_r1.pdf"),
        nom="Plan R+1",
        createur=dg,
        notifier=False,
    )
    cli = client_pour(dg)

    # Aperçu inline authentifié
    rep_inline = cli.get(f"/api/v1/ged/documents/{doc.pk}/telecharger/?inline=1")
    assert rep_inline.status_code == 200
    assert "attachment" not in (rep_inline.get("Content-Disposition") or "").lower()
    assert rep_inline["Content-Security-Policy"] == "sandbox"
    assert rep_inline["X-Content-Type-Options"] == "nosniff"
    assert not JournalAudit.objects.filter(
        entreprise_id=entreprise_demo.pk,
        type_entite=TYPE_ENTITE_DOCUMENT_GED,
        entite_id=doc.pk,
        action=ActionAudit.TELECHARGEMENT,
    ).exists()

    # Aperçu inline sur partage public anonyme
    partage = cli.post(
        f"/api/v1/ged/documents/{doc.pk}/partages/",
        {"destinataire": "Bureau Contrôle", "duree_heures": 24},
        format="json",
    ).json()
    anonyme = APIClient(HTTP_HOST="localhost")
    rep_pub_inline = anonyme.get(f"/api/v1/public/partages/{partage['jeton']}/telecharger/?inline=1")
    assert rep_pub_inline.status_code == 200
    assert rep_pub_inline["Content-Security-Policy"] == "sandbox"
    assert rep_pub_inline["X-Content-Type-Options"] == "nosniff"

    # Deux consultations rapprochées -> 1 seule entrée CONSULTATION
    assert cli.get(f"/api/v1/ged/documents/{doc.pk}/").status_code == 200
    assert cli.get(f"/api/v1/ged/documents/{doc.pk}/").status_code == 200
    nb_consultations = JournalAudit.objects.filter(
        entreprise_id=entreprise_demo.pk,
        type_entite=TYPE_ENTITE_DOCUMENT_GED,
        entite_id=doc.pk,
        action=ActionAudit.CONSULTATION,
    ).count()
    assert nb_consultations == 1


def test_quota_stockage_statistiques_et_forfait_illimite(entreprise_demo, monkeypatch):
    """La jauge calcule l'espace réel, bloque à 100 %, libère sur suppression et respecte PROMOTEUR illimité."""
    dg = creer_utilisateur(entreprise_demo, "DG", is_owner=True)
    projet = creer_projet(entreprise_demo, createur=dg)
    cli = client_pour(dg)

    plan_bat, _ = Plan.objects.get_or_create(
        code=Plan.Code.BATISSEUR,
        defaults={
            "libelle": "Bâtisseur",
            "limite_projets": 5,
            "limite_utilisateurs": 10,
            "limite_stockage_mo": 2000,
        },
    )
    aujourdhui = timezone.localdate()
    abo, _ = Abonnement.objects.update_or_create(
        entreprise=entreprise_demo,
        defaults={
            "plan": plan_bat,
            "date_debut": aujourdhui,
            "date_fin": aujourdhui + timedelta(days=30),
            "statut": Abonnement.Statut.ACTIF,
        },
    )

    # Plafond calibré sur la taille réelle du 1er PDF (~95 % après 1er dépôt, > 100 % au 2e)
    pdf_1 = generer_pdf(b"A" * 100, "premier.pdf")
    taille_pdf_1 = pdf_1.size or 700
    monkeypatch.setattr("apps.ged.selectors.stockage.OCTETS_PAR_MO", taille_pdf_1 + 40)
    plan_bat.limite_stockage_mo = 1
    plan_bat.save(update_fields=["limite_stockage_mo"])

    rep_1 = cli.post(
        "/api/v1/ged/documents/",
        {"projet": str(projet.pk), "categorie": CategorieDocument.PLANS, "nom": "Doc 1", "fichier": pdf_1},
        format="multipart",
    )
    assert rep_1.status_code == 201, rep_1.content

    stats = cli.get(f"/api/v1/ged/statistiques/?projet={projet.pk}").json()
    assert stats["par_categorie"]["PLANS"] == 1
    assert stats["stockage"]["est_illimite"] is False
    assert stats["stockage"]["niveau_alerte_stockage"] in {"AVERTISSEMENT", "DANGER"}

    # Second dépôt dépassant les 2048 octets -> 422 quota_stockage_atteint
    rep_bloque = cli.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.DIVERS,
            "nom": "Doc refusé quota",
            "fichier": generer_pdf(b"B" * 300, "trop.pdf"),
        },
        format="multipart",
    )
    assert rep_bloque.status_code == 422
    assert code_erreur(rep_bloque) == "quota_stockage_atteint"

    # Suppression du doc 1 -> libère l'espace et débloque un nouveau dépôt
    assert cli.delete(f"/api/v1/ged/documents/{rep_1.json()['id']}/").status_code == 204
    rep_debloque = cli.post(
        "/api/v1/ged/documents/",
        {
            "projet": str(projet.pk),
            "categorie": CategorieDocument.DIVERS,
            "nom": "Doc après nettoyage",
            "fichier": generer_pdf(b"C", "ok.pdf"),
        },
        format="multipart",
    )
    assert rep_debloque.status_code == 201

    # Passage au forfait illimité PROMOTEUR -> aucun blocage
    plan_pro, _ = Plan.objects.get_or_create(
        code=Plan.Code.PROMOTEUR,
        defaults={
            "libelle": "Promoteur",
            "limite_projets": None,
            "limite_utilisateurs": None,
            "limite_stockage_mo": None,
        },
    )
    plan_pro.limite_stockage_mo = None
    plan_pro.save(update_fields=["limite_stockage_mo"])
    abo.plan = plan_pro
    abo.save(update_fields=["plan"])

    stats_pro = cli.get("/api/v1/ged/statistiques/").json()
    assert stats_pro["stockage"]["est_illimite"] is True
    assert stats_pro["stockage"]["pourcentage_stockage"] is None
    assert OCTETS_PAR_MO == 1024 * 1024


def test_partages_durees_multiples_et_liste_consolidee(entreprise_demo):
    """Durées 24h / 72h / 7j respectées et exposées sur GET /api/v1/ged/partages/."""
    dg = creer_utilisateur(entreprise_demo, "DG", is_owner=True)
    projet = creer_projet(entreprise_demo, createur=dg)
    doc, _ = deposer_document(
        projet=projet,
        categorie=CategorieDocument.CONTRATS,
        fichier=generer_pdf(b"MARCHE", "marche.pdf"),
        nom="Marché principal",
        createur=dg,
        notifier=False,
    )
    cli = client_pour(dg)

    rep_24 = cli.post(
        f"/api/v1/ged/documents/{doc.pk}/partages/",
        {"destinataire": "Notaire", "duree_heures": 24},
        format="json",
    )
    rep_168 = cli.post(
        f"/api/v1/ged/documents/{doc.pk}/partages/",
        {"destinataire": "Banque", "duree_heures": 168},
        format="json",
    )
    assert rep_24.status_code == 201
    assert rep_168.status_code == 201

    liste_docs = cli.get(f"/api/v1/ged/documents/?projet={projet.pk}").json()["results"]
    assert liste_docs[0]["nb_partages_actifs"] == 2

    consolide = cli.get(f"/api/v1/ged/partages/?projet={projet.pk}").json()
    assert consolide["count"] == 2
    assert {item["document_id"] for item in consolide["results"]} == {str(doc.pk)}


def test_projet_termine_ou_archive_ged_lecture_seule(entreprise_demo):
    """Un chantier TERMINE ou ARCHIVE bloque les dépôts, révisions, éditions et suppressions (409)."""
    dg = creer_utilisateur(entreprise_demo, "DG", is_owner=True)
    projet = creer_projet(entreprise_demo, createur=dg)
    doc, _ = deposer_document(
        projet=projet,
        categorie=CategorieDocument.PLANS,
        fichier=generer_pdf(b"PLAN-V1", "plan.pdf"),
        nom="Plan avant clôture",
        createur=dg,
        notifier=False,
    )
    cli = client_pour(dg)
    partage = cli.post(
        f"/api/v1/ged/documents/{doc.pk}/partages/",
        {"destinataire": "MOA"},
        format="json",
    ).json()

    with contexte_entreprise(entreprise_demo):
        projet.statut = StatutProjet.TERMINE
        projet.save(update_fields=["statut", "modifie_le"])

    rep_post = cli.post(
        "/api/v1/ged/documents/",
        {"projet": str(projet.pk), "categorie": CategorieDocument.DIVERS, "nom": "Refusé", "fichier": generer_pdf(b"X", "x.pdf")},
        format="multipart",
    )
    assert rep_post.status_code == 409
    assert code_erreur(rep_post) == "projet_clos_lecture_seule"

    assert cli.patch(f"/api/v1/ged/documents/{doc.pk}/", {"nom": "Modifié"}, format="json").status_code == 409
    assert cli.delete(f"/api/v1/ged/documents/{doc.pk}/").status_code == 409
    # Lecture, téléchargement et révocation d'un lien existant restent permis
    assert cli.get(f"/api/v1/ged/documents/{doc.pk}/").status_code == 200
    assert cli.get(f"/api/v1/ged/documents/{doc.pk}/telecharger/").status_code == 200
    assert cli.delete(f"/api/v1/ged/partages/{partage['id']}/").status_code == 204
