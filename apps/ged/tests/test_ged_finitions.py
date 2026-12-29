"""Tests unitaires Lot 2 : aperçu inline restreint, miniatures sans altérer l'original, GED."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.core.enums import CategorieDocument, StatutProjet
from apps.ged.permissions import est_projet_modifiable_ged
from apps.ged.services.documents import deposer_document, modifier_document
from apps.ged.services.miniatures import (
    est_apercu_inline_autorise,
    est_version_image,
    obtenir_ou_generer_miniature,
)
from apps.ged.validators import valider_fichier_ged
from apps.projets.models import Projet


def _image_png_bytes() -> bytes:
    img = Image.new("RGB", (1200, 900), color=(24, 92, 168))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_apercu_inline_restreint_aux_pdf_et_images():
    assert est_apercu_inline_autorise(
        SimpleNamespace(mime_type="application/pdf", nom_fichier_affiche="plan.pdf")
    )
    assert est_apercu_inline_autorise(
        SimpleNamespace(mime_type="image/jpeg", nom_fichier_affiche="photo.jpg")
    )
    assert est_apercu_inline_autorise(
        SimpleNamespace(mime_type="image/webp", nom_fichier_affiche="facade.webp")
    )
    assert est_version_image(
        SimpleNamespace(
            mime_type="image/webp",
            nom_fichier_affiche="facade.webp",
            fichier=SimpleNamespace(name="facade.webp"),
        )
    )
    assert not est_apercu_inline_autorise(
        SimpleNamespace(mime_type="application/acad", nom_fichier_affiche="plan.dwg")
    )
    # Le validateur GED enregistre les plans AutoCAD en image/vnd.dwg :
    # jamais traités comme image prévisualisable.
    assert not est_apercu_inline_autorise(
        SimpleNamespace(mime_type="image/vnd.dwg", nom_fichier_affiche="plan.dwg")
    )
    assert not est_version_image(
        SimpleNamespace(
            mime_type="image/vnd.dwg",
            nom_fichier_affiche="plan.dwg",
            fichier=SimpleNamespace(name="plan.dwg"),
        )
    )
    assert not est_apercu_inline_autorise(
        SimpleNamespace(
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            nom_fichier_affiche="note.docx",
        )
    )


def test_validation_ged_accepte_image_webp():
    img = Image.new("RGB", (64, 64), color=(24, 92, 168))
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    fichier = SimpleUploadedFile("facade.webp", buf.getvalue(), content_type="image/webp")
    meta = valider_fichier_ged(fichier, CategorieDocument.ETUDES_VISAS)
    assert meta["extension"] == ".webp"
    assert meta["type_mime"] == "image/webp"


@pytest.mark.django_db
def test_miniature_generee_sans_alterer_hash_ni_original():
    from apps.accounts.models import Role, Utilisateur
    from apps.core.contexte import contexte_entreprise
    from apps.core.enums import RoleGlobal, StatutUtilisateur
    from apps.entreprises.models import Entreprise
    from apps.ged.tests.conftest import SLUG_DEMO

    entreprise = Entreprise.objects.get(slug=SLUG_DEMO)
    with contexte_entreprise(entreprise):
        role = Role.objects.filter(code="DG").first()
        utilisateur_dg = Utilisateur.objects.create_user(
            email="dg-ged-min@demo.ci",
            password="TestPassword123!",
            prenom="Directeur",
            nom="GED",
            role=role,
            role_global=RoleGlobal.DIRECTEUR_GENERAL,
            statut=StatutUtilisateur.ACTIF,
        )
        projet = Projet.objects.create(
            nom="Chantier GED Miniatures",
            reference="PRJ-GED-MIN",
            statut=StatutProjet.EN_COURS,
            chef_projet=utilisateur_dg,
        )
        fichier = SimpleUploadedFile("chantier.png", _image_png_bytes(), content_type="image/png")
        doc, version = deposer_document(
            projet=projet,
            categorie=CategorieDocument.PHOTOS,
            nom="Photo fondations",
            fichier=fichier,
            createur=utilisateur_dg,
        )
        hash_avant = version.hash_sha256

        resultat = obtenir_ou_generer_miniature(version)
        assert resultat is not None
        octets, content_type = resultat
        assert content_type == "image/jpeg"
        assert len(octets) > 0

        version.refresh_from_db()
        assert version.hash_sha256 == hash_avant

        # Reclassement d'une photo automatique sans altérer le hash.
        doc.est_automatique = True
        doc.save(update_fields=["est_automatique"])
        doc_reclasse = modifier_document(
            document=doc,
            utilisateur=utilisateur_dg,
            categorie_photo="GROS_OEUVRE",
        )
        assert doc_reclasse.categorie_photo == "GROS_OEUVRE"
        assert doc_reclasse.derniere_version.hash_sha256 == hash_avant


def test_statuts_projet_ged_receptionne_ouvert_termine_bloque():
    assert est_projet_modifiable_ged(SimpleNamespace(statut=StatutProjet.RECEPTIONNE)) is True
    assert est_projet_modifiable_ged(SimpleNamespace(statut=StatutProjet.EN_COURS)) is True
    assert est_projet_modifiable_ged(SimpleNamespace(statut=StatutProjet.TERMINE)) is False
    assert est_projet_modifiable_ged(SimpleNamespace(statut=StatutProjet.ARCHIVE)) is False
