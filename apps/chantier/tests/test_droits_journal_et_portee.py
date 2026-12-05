"""Tests des corrections RBAC journal de chantier et unification de la portée PROJET."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.accounts.models import Role, RoleModulePermission, Utilisateur
from apps.accounts.services.authentification import emettre_jetons
from apps.accounts.services.profil import obtenir_donnees_profil
from apps.accounts.services.roles import creer_role, initialiser_roles_par_defaut
from apps.catalogue.models import CatalogueModule
from apps.chantier.selectors.journal import preparation
from apps.chantier.services.journal import creer_journal, modifier_journal
from apps.core.enums import ModeExecution, RoleGlobal, RoleProjet, StatutProjet, StatutUtilisateur
from apps.core.permissions import obtenir_portee_role
from apps.projets.models import AffectationProjet, Element, ModeMesure, NiveauProjet, Projet
from apps.projets.selectors.encadrement import autres_membres_affectations
from apps.projets.services.affectations import affecter_collaborateur_projet, peut_gerer_chef_projet


def _client_pour(utilisateur: Utilisateur) -> APIClient:
    jetons = emettre_jetons(utilisateur)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {jetons['access']}")
    return client


def _creer_utilisateur(email: str, prenom: str, nom: str, role_code: str, *, role=None) -> Utilisateur:
    role_cible = role or Role.objects.filter(code__iexact=role_code, supprime_le__isnull=True).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom=prenom,
        nom=nom,
        role_global=role_code,
        role=role_cible,
        statut=StatutUtilisateur.ACTIF,
    )


def _creer_projet(nom: str, *, cp=None) -> Projet:
    projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:6].upper()}",
        nom=nom,
        ville="Abidjan",
        statut=StatutProjet.EN_COURS,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=cp,
    )
    Projet.objects.filter(pk=projet.pk).update(
        cree_le=datetime(2026, 10, 1, 8, 0, tzinfo=ZoneInfo("Africa/Abidjan"))
    )
    projet.refresh_from_db()
    return projet


def _ajouter_tache(projet: Projet, libelle: str, *, debut=None, fin=None, cloture=False) -> Element:
    niv_lot, _ = NiveauProjet.objects.get_or_create(
        projet=projet, ordre=1, defaults={"libelle": "Lot", "alerter": True}
    )
    niv_tache, _ = NiveauProjet.objects.get_or_create(
        projet=projet, ordre=2, defaults={"libelle": "Tâche", "alerter": False}
    )
    lot = Element.objects.filter(projet=projet, niveau=niv_lot).first()
    if lot is None:
        lot = Element.objects.create(
            projet=projet,
            niveau=niv_lot,
            libelle="Gros œuvre",
            mode_execution=ModeExecution.REGIE,
            date_debut_prevue=date(2026, 10, 1),
            date_fin_prevue=date(2026, 12, 31),
        )
    return Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle=libelle,
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("50.000"),
        date_debut_prevue=debut,
        date_fin_prevue=fin,
        cloture=cloture,
    )


@pytest.mark.entreprise
def test_ad_et_do_ont_portee_projet_et_sont_affectables(db, entreprise_demo):
    initialiser_roles_par_defaut()
    dg = _creer_utilisateur(f"dg-{uuid.uuid4().hex[:6]}@demo.ci", "Ali", "Touré", RoleGlobal.DIRECTEUR_GENERAL)
    dg.is_owner = True
    dg.save(update_fields=["is_owner"])

    ad = _creer_utilisateur(f"ad-{uuid.uuid4().hex[:6]}@demo.ci", "Binta", "Koné", RoleGlobal.ADMIN)
    do = _creer_utilisateur(f"do-{uuid.uuid4().hex[:6]}@demo.ci", "Paul", "Yao", "DO")

    assert obtenir_portee_role(dg) == "ENTREPRISE"
    assert obtenir_portee_role(ad) == "PROJET"
    assert obtenir_portee_role(do) == "PROJET"
    assert peut_gerer_chef_projet(ad) is True

    projet_affecte = _creer_projet("Chantier Affecté")
    projet_autre = _creer_projet("Chantier Autre")
    affecter_collaborateur_projet(
        projet=projet_affecte, utilisateur=ad, role_projet="AD", date_debut=date(2026, 10, 1)
    )

    client_dg = _client_pour(dg)
    resp_collabs = client_dg.get(f"/api/v1/projets/{projet_affecte.id}/collaborateurs-affectables/")
    assert resp_collabs.status_code == 200
    ids_affectables = {str(item["id"]) for item in resp_collabs.json()}
    assert str(ad.id) in ids_affectables
    assert str(do.id) in ids_affectables
    assert str(dg.id) not in ids_affectables

    # L'AD affecté peut préparer et créer un journal sur son projet, et reçoit 403 sur l'autre.
    lundi = date(2026, 10, 26)
    client_ad = _client_pour(ad)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        assert (
            client_ad.get(
                f"/api/v1/chantier/rapports/preparation/?projet={projet_affecte.id}&date={lundi.isoformat()}"
            ).status_code
            == 200
        )
        assert (
            client_ad.post(
                "/api/v1/chantier/rapports/",
                {"projet_id": str(projet_affecte.id), "date": lundi.isoformat()},
                format="json",
            ).status_code
            == 201
        )
        assert (
            client_ad.get(
                f"/api/v1/chantier/rapports/preparation/?projet={projet_autre.id}&date={lundi.isoformat()}"
            ).status_code
            == 403
        )


@pytest.mark.entreprise
def test_permissions_chantier_gouvernees_par_role_affectation(db, entreprise_demo):
    initialiser_roles_par_defaut()
    ct_utilisateur = _creer_utilisateur(
        f"ct-{uuid.uuid4().hex[:6]}@demo.ci", "Moussa", "Diallo", RoleGlobal.CONDUCTEUR_TRAVAUX
    )
    cc_utilisateur = _creer_utilisateur(
        f"cc-{uuid.uuid4().hex[:6]}@demo.ci", "Kofi", "Mensah", RoleGlobal.CHEF_CHANTIER
    )

    # Retirer explicitement chantier.rediger au rôle plateforme CT pour prouver que CC sur le projet prime.
    role_ct = Role.objects.get(code=RoleGlobal.CONDUCTEUR_TRAVAUX, supprime_le__isnull=True)
    mod_chantier = CatalogueModule.objects.get(code="chantier")
    rmp_ct = RoleModulePermission.objects.get(role=role_ct, module_catalogue=mod_chantier, supprime_le__isnull=True)
    rmp_ct.permissions_catalogue.remove(
        *rmp_ct.permissions_catalogue.filter(code="chantier.rediger")
    )

    projet_a = _creer_projet("Chantier A")
    projet_b = _creer_projet("Chantier B")
    AffectationProjet.objects.create(
        projet=projet_a, utilisateur=ct_utilisateur, role_projet=RoleProjet.CHEF_CHANTIER, date_debut=date(2026, 10, 1)
    )
    AffectationProjet.objects.create(
        projet=projet_b, utilisateur=cc_utilisateur, role_projet=RoleProjet.VISITEUR, date_debut=date(2026, 10, 1)
    )

    lundi = date(2026, 10, 26)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        profil_ct = obtenir_donnees_profil(ct_utilisateur)
        assert "chantier.rediger" in profil_ct["permissions_projets"][str(projet_a.id)]
        assert "chantier.rediger" not in profil_ct["permissions"]

        client_ct = _client_pour(ct_utilisateur)
        assert (
            client_ct.get(
                f"/api/v1/chantier/rapports/preparation/?projet={projet_a.id}&date={lundi.isoformat()}"
            ).status_code
            == 200
        )
        assert (
            client_ct.post(
                "/api/v1/chantier/rapports/",
                {"projet_id": str(projet_a.id), "date": lundi.isoformat()},
                format="json",
            ).status_code
            == 201
        )

        # Un CC plateforme affecté en VI sur projet B ne peut pas y rédiger.
        client_cc = _client_pour(cc_utilisateur)
        assert (
            client_cc.post(
                "/api/v1/chantier/rapports/",
                {"projet_id": str(projet_b.id), "date": lundi.isoformat()},
                format="json",
            ).status_code
            == 403
        )


@pytest.mark.entreprise
def test_chantier_rediger_sans_chantier_lire_ni_projets_lire(db, entreprise_demo):
    initialiser_roles_par_defaut()
    role_redacteur = creer_role(
        code=f"RED_{uuid.uuid4().hex[:4].upper()}",
        libelle="Rédacteur Terrain Pur",
        permissions_modules={"chantier": ["chantier.rediger"]},
    )
    redacteur = _creer_utilisateur(
        f"red-{uuid.uuid4().hex[:6]}@demo.ci",
        "Issa",
        "Bakayoko",
        role_redacteur.code,
        role=role_redacteur,
    )
    autre_cc = _creer_utilisateur(
        f"cc2-{uuid.uuid4().hex[:6]}@demo.ci", "Jean", "Kouassi", RoleGlobal.CHEF_CHANTIER
    )
    projet = _creer_projet("Chantier Isolé")
    AffectationProjet.objects.create(
        projet=projet, utilisateur=redacteur, role_projet=role_redacteur.code, date_debut=date(2026, 10, 1)
    )
    AffectationProjet.objects.create(
        projet=projet, utilisateur=autre_cc, role_projet=RoleProjet.CHEF_CHANTIER, date_debut=date(2026, 10, 1)
    )

    lundi = date(2026, 10, 26)
    vendredi = date(2026, 10, 23)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        rapport_autre = creer_journal(projet=projet, utilisateur=autre_cc, jour=vendredi, data={})

        client = _client_pour(redacteur)
        assert client.get("/api/v1/projets/").status_code == 200
        assert client.get(f"/api/v1/projets/{projet.id}/").status_code == 200
        assert (
            client.get(
                f"/api/v1/chantier/rapports/preparation/?projet={projet.id}&date={lundi.isoformat()}"
            ).status_code
            == 200
        )
        creation = client.post(
            "/api/v1/chantier/rapports/",
            {"projet_id": str(projet.id), "date": lundi.isoformat()},
            format="json",
        )
        assert creation.status_code == 201
        rapport_id = creation.json()["id"]

        assert client.get("/api/v1/chantier/rapports/?auteur=moi").status_code == 200
        assert client.get(f"/api/v1/chantier/rapports/{rapport_id}/").status_code == 200
        assert client.get("/api/v1/chantier/journal/").status_code == 200
        # Sans chantier.lire, le rapport soumis/créé par un autre auteur reste inaccessible.
        assert client.get(f"/api/v1/chantier/rapports/{rapport_autre.rapport_id}/").status_code == 404


@pytest.mark.entreprise
def test_taches_en_retard_non_datees_enregistrer_et_deuxieme_cp(db, entreprise_demo):
    initialiser_roles_par_defaut()
    cp1 = _creer_utilisateur(f"cp1-{uuid.uuid4().hex[:6]}@demo.ci", "Awa", "Koné", RoleGlobal.CHEF_PROJET)
    cp2 = _creer_utilisateur(f"cp2-{uuid.uuid4().hex[:6]}@demo.ci", "Sali", "Bamba", RoleGlobal.CHEF_PROJET)
    cc = _creer_utilisateur(f"cc-{uuid.uuid4().hex[:6]}@demo.ci", "Luc", "Koffi", RoleGlobal.CHEF_CHANTIER)

    projet = _creer_projet("Chantier Retard", cp=cp1)
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cp1, role_projet=RoleProjet.CHEF_PROJET, date_debut=date(2026, 10, 1)
    )
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cp2, role_projet=RoleProjet.CHEF_PROJET, date_debut=date(2026, 10, 1)
    )
    aff_cc = AffectationProjet.objects.create(
        projet=projet, utilisateur=cc, role_projet=RoleProjet.CHEF_CHANTIER, date_debut=date(2026, 10, 1)
    )

    tache_retard = _ajouter_tache(
        projet, "Tâche en retard", debut=date(2026, 10, 2), fin=date(2026, 10, 15)
    )
    tache_non_datee = _ajouter_tache(projet, "Tâche sans dates", debut=None, fin=None)
    tache_future = _ajouter_tache(
        projet, "Tâche future", debut=date(2026, 11, 15), fin=date(2026, 11, 25)
    )

    lundi = date(2026, 10, 26)
    with (
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
        patch("apps.projets.selectors.encadrement.aujourdhui", return_value=lundi),
    ):
        prep = preparation(projet, lundi, utilisateur=cc)
        ids = {a["activite_id"] for a in prep["activites"]}
        assert str(tache_retard.id) in ids
        assert str(tache_non_datee.id) in ids
        assert str(tache_future.id) not in ids

        # Le 2e CP est visible dans autres_membres_affectations
        autres_ids = {a.utilisateur_id for a in autres_membres_affectations(projet)}
        assert cp2.id in autres_ids
        assert cp1.id not in autres_ids

        # Si l'affectation CC est révoquée, modifier_journal (enregistrer) refuse.
        journal = creer_journal(projet=projet, utilisateur=cc, jour=lundi, data={})
        aff_cc.role_projet = RoleProjet.VISITEUR
        aff_cc.save(update_fields=["role_projet"])
        with pytest.raises(PermissionDenied):
            modifier_journal(journal=journal, utilisateur=cc, data={"note_redacteur": "Test"})
