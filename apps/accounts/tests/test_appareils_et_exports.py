"""Tests Lot 2.3 : gestion des appareils connectés et exports serveur CSV/XLSX audités."""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Appareil, Role, Utilisateur
from apps.accounts.services.appareils import enregistrer_appareil_connexion
from apps.accounts.services.liste_noire import session_revoquee
from apps.audit.models import JournalAudit
from apps.core.enums import ActionAudit, RoleGlobal, StatutProjet, StatutUtilisateur
from apps.core.services.export_listes import neutraliser_cellule
from apps.projets.models import Projet


def _creer_utilisateur(email: str, role_code: str = "DG", role_global: str = RoleGlobal.DIRECTEUR_GENERAL):
    role = Role.objects.filter(code=role_code).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom="Test",
        nom=role_code,
        role=role,
        role_global=role_global,
        statut=StatutUtilisateur.ACTIF,
    )


@pytest.mark.django_db
def test_appareils_connectes_liste_et_revocation(entreprise_demo):
    user = _creer_utilisateur("dg-app@demo.ci")
    app1 = enregistrer_appareil_connexion(
        user,
        session_id="sid-courant-1",
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0",
        adresse_ip="127.0.0.1",
        origine="WEB",
    )
    app2 = enregistrer_appareil_connexion(
        user,
        session_id="sid-autre-2",
        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1",
        adresse_ip="192.168.1.5",
        origine="MOBILE",
    )
    assert app1.navigateur == "Chrome"
    assert app1.systeme_exploitation == "Windows"
    assert app2.type_appareil == Appareil.Type.IOS

    from apps.accounts.services.authentification import emettre_jetons

    jetons = emettre_jetons(user, sid="sid-courant-1")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons['access']}")
    liste = client.get("/api/v1/auth/profil/appareils/")
    assert liste.status_code == 200
    assert len(liste.data) == 2
    courants = [a for a in liste.data if a["est_appareil_courant"]]
    assert len(courants) == 1
    assert courants[0]["id"] == str(app1.pk)

    # Révocation d'un appareil tiers
    from apps.core.contexte import contexte_entreprise

    rev = client.delete(f"/api/v1/auth/profil/appareils/{app2.pk}/")
    assert rev.status_code == 204
    with contexte_entreprise(entreprise_demo):
        app2.refresh_from_db()
        assert app2.revoque_le is not None
        assert session_revoquee("sid-autre-2") is True

    # Vérifie que le jeton d'accès lié à la session révoquée est bien refusé (401).
    jetons_app2 = emettre_jetons(user, sid="sid-autre-2")
    client_revoque = APIClient()
    client_revoque.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons_app2['access']}")
    assert client_revoque.get("/api/v1/auth/profil/appareils/").status_code == 401

    # Révocation en masse des autres appareils
    with contexte_entreprise(entreprise_demo):
        app3 = enregistrer_appareil_connexion(
            user,
            session_id="sid-autre-3",
            user_agent="Mozilla/5.0 (Linux; Android 14) Chrome/120.0.0.0",
            origine="MOBILE",
        )
    rev_autres = client.post("/api/v1/auth/profil/appareils/revoquer-autres/")
    assert rev_autres.status_code == 200
    assert rev_autres.data["revoques"] == 1
    with contexte_entreprise(entreprise_demo):
        app3.refresh_from_db()
        app1.refresh_from_db()
        assert app3.revoque_le is not None
        assert app1.revoque_le is None


@pytest.mark.django_db
def test_export_serveur_csv_xlsx_audite_et_neutralise(entreprise_demo):
    assert neutraliser_cellule("=SUM(A1:A2)") == "'=SUM(A1:A2)"

    dg = _creer_utilisateur("dg-exp@demo.ci")
    Projet.objects.create(
        nom="=FormuleMalveillante",
        reference="PRJ-EXP-01",
        statut=StatutProjet.EN_COURS,
        budget_initial_montant=50_000_000,
        chef_projet=dg,
    )

    from apps.accounts.services.authentification import emettre_jetons

    jetons = emettre_jetons(dg)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons['access']}")

    res_csv = client.get("/api/v1/exports/projets/", {"format": "csv"})
    assert res_csv.status_code == 200
    texte_csv = res_csv.content.decode("utf-8-sig")
    assert "'=FormuleMalveillante" in texte_csv
    assert "Budget initial (FCFA)" in texte_csv

    res_xlsx = client.get("/api/v1/exports/projets/", {"format": "xlsx"})
    assert res_xlsx.status_code == 200
    assert res_xlsx.content.startswith(b"PK")

    assert (
        JournalAudit.objects.filter(action=ActionAudit.EXPORT, type_entite="projets").count() >= 2
    )
