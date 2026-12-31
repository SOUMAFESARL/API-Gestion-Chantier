"""Tests des arbitrages rotation, multi-postes, calendrier projet et journal de chantier."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import RequestFactory
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.accounts.models import Role, RoleModulePermission, Utilisateur
from apps.accounts.services.authentification import emettre_jetons
from apps.accounts.services.roles import initialiser_roles_par_defaut
from apps.catalogue.models import CatalogueModule, CataloguePermission
from apps.chantier.models import AlerteJournal, RelanceJournal
from apps.chantier.selectors.journal import journal_periode, preparation
from apps.chantier.selectors.synthese import calculer as calculer_synthese
from apps.chantier.services.equipes_journal import detecter_conflits_equipes
from apps.chantier.services.journal import (
    RapportIncomplet,
    creer_journal,
    jours_saisissables_projet,
    signer_journal,
    soumettre_journal,
    statut_journal,
)
from apps.chantier.services.relance import relancer_rapports_manquants
from apps.core.contexte import contexte_entreprise
from apps.core.enums import (
    ModeExecution,
    RoleGlobal,
    RoleProjet,
    StatutProjet,
    StatutUtilisateur,
)
from apps.core.exceptions import ErreurMetier
from apps.projets.models import (
    AffectationEquipeElement,
    AffectationProjet,
    CalendrierProjet,
    CycleRotationEquipe,
    Element,
    EquipeChantier,
    MembreEquipeChantier,
    ModeMesure,
    NiveauProjet,
    PersonneMainOeuvre,
    Projet,
)

POSTES_3X8 = [
    {
        "code": "MATIN",
        "libelle": "Matin (06h-14h)",
        "debut": "06:00",
        "fin": "14:00",
        "chevauche_minuit": False,
    },
    {
        "code": "APRES_MIDI",
        "libelle": "Après-midi (14h-22h)",
        "debut": "14:00",
        "fin": "22:00",
        "chevauche_minuit": False,
    },
    {
        "code": "NUIT",
        "libelle": "Nuit (22h-06h)",
        "debut": "22:00",
        "fin": "06:00",
        "chevauche_minuit": True,
    },
]


def _creer_utilisateur(email: str, prenom: str, nom: str, role_code: str) -> Utilisateur:
    role = Role.objects.filter(code__iexact=role_code, supprime_le__isnull=True).first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom=prenom,
        nom=nom,
        role_global=role_code,
        role=role,
        statut=StatutUtilisateur.ACTIF,
    )


def _patch_jour(jour: date):
    return (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=jour),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=jour),
        patch("apps.chantier.services.journal.aujourdhui", return_value=jour),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=jour),
        patch("apps.chantier.selectors.synthese.aujourdhui", return_value=jour),
        patch("apps.chantier.services.relance.aujourdhui", return_value=jour),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    )


def _monter_chantier(nom: str = "Chantier Rotation"):
    initialiser_roles_par_defaut()
    cp = _creer_utilisateur(
        f"cp-{uuid.uuid4().hex[:6]}@demo.ci", "Awa", "Koné", RoleGlobal.CHEF_PROJET
    )
    ct = _creer_utilisateur(
        f"ct-{uuid.uuid4().hex[:6]}@demo.ci", "Moussa", "Traoré", RoleGlobal.CONDUCTEUR_TRAVAUX
    )
    cc = _creer_utilisateur(
        f"cc-{uuid.uuid4().hex[:6]}@demo.ci", "Kouadio", "Yao", RoleGlobal.CHEF_CHANTIER
    )
    projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:4].upper()}",
        nom=nom,
        ville="Abidjan",
        statut=StatutProjet.EN_COURS,
        budget_initial_montant=10_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=cp,
        conducteur_travaux=ct,
    )
    Projet.objects.filter(pk=projet.pk).update(
        cree_le=datetime(2026, 10, 1, 8, 0, tzinfo=ZoneInfo("Africa/Abidjan"))
    )
    projet.refresh_from_db()

    debut_aff = date(2026, 10, 1)
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cp, role_projet=RoleProjet.CHEF_PROJET, date_debut=debut_aff
    )
    AffectationProjet.objects.create(
        projet=projet,
        utilisateur=ct,
        role_projet=RoleProjet.CONDUCTEUR_TRAVAUX,
        date_debut=debut_aff,
    )
    AffectationProjet.objects.create(
        projet=projet, utilisateur=cc, role_projet=RoleProjet.CHEF_CHANTIER, date_debut=debut_aff
    )

    niv_lot = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot", alerter=True)
    niv_tache = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche", alerter=False)
    lot = Element.objects.create(
        projet=projet,
        niveau=niv_lot,
        code="LOT-1",
        libelle="Gros œuvre",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    tache = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        code="1.1",
        libelle="Bétonnage voiles",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("100.000"),
        montant=5_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    p1 = PersonneMainOeuvre.objects.create(prenom="Bakary", nom="Coulibaly", metier="Maçon")
    p2 = PersonneMainOeuvre.objects.create(prenom="Seydou", nom="Bamba", metier="Ferrailleur")
    eq1 = EquipeChantier.objects.create(projet=projet, nom="Équipe Alpha")
    MembreEquipeChantier.objects.create(
        equipe=eq1, personne=p1, fonction="MACON", est_chef=True, date_arrivee=debut_aff
    )
    AffectationEquipeElement.objects.create(equipe=eq1, element=tache)

    eq2 = EquipeChantier.objects.create(projet=projet, nom="Équipe Beta")
    MembreEquipeChantier.objects.create(
        equipe=eq2, personne=p2, fonction="OUVRIER", est_chef=True, date_arrivee=debut_aff
    )
    AffectationEquipeElement.objects.create(equipe=eq2, element=tache)
    return {
        "projet": projet,
        "cp": cp,
        "ct": ct,
        "cc": cc,
        "lot": lot,
        "tache": tache,
        "eq1": eq1,
        "eq2": eq2,
        "p1": p1,
        "p2": p2,
    }


@pytest.mark.entreprise
def test_calendrier_projet_samedi_ouvert_et_exception_locale(db, entreprise_demo):
    """Le journal et la synthèse suivent CalendrierProjet (samedi ouvert, exception fermée)."""
    c = _monter_chantier("Chantier Samedi")
    samedi = date(2026, 10, 24)
    lundi_ferme = date(2026, 10, 26)
    mardi = date(2026, 10, 27)
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        lundi=True,
        mardi=True,
        mercredi=True,
        jeudi=True,
        vendredi=True,
        samedi=True,
        dimanche=False,
        exceptions_locales=[{"date": lundi_ferme.isoformat(), "ouvre": False, "motif": "Coupure"}],
    )

    p_ctx = _patch_jour(mardi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        fenetre = jours_saisissables_projet(c["projet"], mardi)
        assert samedi in fenetre
        assert lundi_ferme not in fenetre
        assert mardi in fenetre

        # Samedi autorisé à la création, lundi exceptionnellement fermé refusé
        j_sam = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=samedi, data={})
        assert j_sam.rapport.date_rapport == samedi

        with pytest.raises(ErreurMetier) as exc_lun:
            creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi_ferme, data={})
        assert exc_lun.value.details == {"date": "jour_non_ouvre"}

        req = RequestFactory().get("/")
        req.user = c["cp"]
        lignes = journal_periode(req, samedi, mardi, projet_id=c["projet"].id)
        dates_attendues = {ligne["date"] for ligne in lignes}
        assert samedi.isoformat() in dates_attendues
        assert mardi.isoformat() in dates_attendues
        assert lundi_ferme.isoformat() not in dates_attendues

        synt = calculer_synthese(req, c["projet"], "PERSONNALISEE", samedi, mardi)
        assert synt["chiffres"]["jours_ouvres"] == 2
        assert synt["chiffres"]["rapports_attendus"] == 2


@pytest.mark.entreprise
def test_postes_personnalises_sans_plafond_horaires_et_filtrage_equipes(db, entreprise_demo):
    """Deux postes personnalisés dans la même tranche coexistent, horaires exacts, filtrage A2."""
    c = _monter_chantier("Chantier Perso")
    lundi = date(2026, 10, 26)
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="PERSONNALISE",
        postes_travail=[
            {
                "code": "MATIN_1",
                "libelle": "Matin équipe A",
                "debut": "06:00",
                "fin": "10:00",
                "chevauche_minuit": False,
            },
            {
                "code": "MATIN_2",
                "libelle": "Matin équipe B",
                "debut": "10:00",
                "fin": "14:00",
                "chevauche_minuit": False,
            },
            {
                "code": "NUIT_SPEC",
                "libelle": "Nuit spéciale",
                "debut": "22:00",
                "fin": "06:00",
                "chevauche_minuit": True,
            },
        ],
    )
    CycleRotationEquipe.objects.create(
        equipe=c["eq1"],
        actif=True,
        poste_travail="MATIN_1",
        heure_debut="06:00",
        heure_fin="10:00",
        jours_on=5,
        jours_off=0,
    )
    CycleRotationEquipe.objects.create(
        equipe=c["eq2"],
        actif=True,
        poste_travail="NUIT_SPEC",
        heure_debut="22:00",
        heure_fin="06:00",
        chevauche_minuit=True,
        jours_on=5,
        jours_off=0,
    )

    p_ctx = _patch_jour(lundi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        prep_m1 = preparation(c["projet"], lundi, utilisateur=c["cc"], poste="MATIN_1")
        assert [p["code"] for p in prep_m1["postes_travail"]] == [
            "MATIN_1",
            "MATIN_2",
            "NUIT_SPEC",
        ]
        assert prep_m1["poste"] == "MATIN_1"
        assert prep_m1["poste_libelle"] == "Matin équipe A"
        assert prep_m1["horaires_defaut"] == {
            "heure_debut": "06:00",
            "heure_fin": "10:00",
            "chevauche_minuit": False,
        }
        eq_par_id = {eq["equipe_id"]: eq for eq in prep_m1["equipes"]}
        assert eq_par_id[str(c["eq1"].id)]["correspond_au_poste"] is True
        assert eq_par_id[str(c["eq2"].id)]["correspond_au_poste"] is False
        assert eq_par_id[str(c["eq2"].id)]["poste_travail_libelle"] == "Nuit spéciale"

        # Horaires par défaut de nuit calés sur le calendrier (22:00-06:00, pas 20:00-05:00)
        prep_nuit = preparation(c["projet"], lundi, utilisateur=c["cc"], poste="NUIT_SPEC")
        assert prep_nuit["horaires_defaut"] == {
            "heure_debut": "22:00",
            "heure_fin": "06:00",
            "chevauche_minuit": True,
        }

        # Les deux postes MATIN_1 et MATIN_2 coexistent sans collision le même jour
        j1 = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "MATIN_1"}
        )
        j2 = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "MATIN_2"}
        )
        assert j1.rapport.poste == "MATIN_1"
        assert j2.rapport.poste == "MATIN_2"


@pytest.mark.entreprise
def test_conflit_jour_off_rotation_membres_et_manawas_et_arbitrage(db, entreprise_demo):
    """A1 : pointer une équipe en jour OFF (membres ou manawas) exige motif et arbitrage."""
    c = _monter_chantier("Chantier Jour OFF")
    # 4 jours ON (19..22 oct), 2 jours OFF (23..24 oct), 4 jours ON (25..28 oct)
    jour_off = date(2026, 10, 23)
    CycleRotationEquipe.objects.create(
        equipe=c["eq1"],
        actif=True,
        poste_travail="JOUR",
        heure_debut="07:30",
        heure_fin="17:00",
        jours_on=4,
        jours_off=2,
        date_reference=date(2026, 10, 19),
    )

    p_ctx = _patch_jour(jour_off)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        # 1) Détection avec membre nominatif
        conflits_membre = detecter_conflits_equipes(
            [{"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)]}],
            projet=c["projet"],
            jour=jour_off,
            poste="JOURNEE",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert len(conflits_membre) == 1
        assert conflits_membre[0]["type"] == "JOUR_OFF_ROTATION"
        assert conflits_membre[0]["equipe_id"] == str(c["eq1"].id)

        # 2) Détection même avec uniquement des Manawas (zéro membre nominatif)
        conflits_manawas = detecter_conflits_equipes(
            [
                {
                    "equipe_id": str(c["eq1"].id),
                    "presents": [],
                    "manawas_presents": True,
                    "nombre_manawas": 3,
                }
            ],
            projet=c["projet"],
            jour=jour_off,
            poste="JOURNEE",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert len(conflits_manawas) == 1
        assert conflits_manawas[0]["type"] == "JOUR_OFF_ROTATION"

        # 3) Soumission refusée sans motif, acceptée avec motif + arbitrage requis à la signature
        j = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=jour_off, data={})
        base = {
            "heure_debut": "07:30",
            "heure_fin": "17:00",
            "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
            "equipes": [
                {"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)], "heures": 8}
            ],
            "note_redacteur": "Rappel exceptionnel de l'équipe en repos.",
        }
        with pytest.raises(RapportIncomplet) as exc_motif:
            soumettre_journal(journal=j, utilisateur=c["cc"], data=base)
        assert "equipes" in exc_motif.value.details

        j = soumettre_journal(
            journal=j,
            utilisateur=c["cc"],
            data={**base, "motif_conflit_equipes": "Rattrapage urgence bétonnage validé par CP"},
        )
        assert j.arbitrage_conflit["requis"] is True
        assert j.arbitrage_conflit["acquitte"] is False
        assert AlerteJournal.objects.filter(journal=j, type="CONFLIT_EQUIPE").exists()

        # Sans droit d'arbitrage, CT bloqué
        with pytest.raises(PermissionDenied):
            signer_journal(
                journal=j,
                utilisateur=c["ct"],
                etape="VALIDATION",
                commentaire="Ok",
                arbitrage_conflit="Accord d'arbitrage jour off",
            )

        mod_chantier = CatalogueModule.objects.get(code="chantier")
        perm_arb = CataloguePermission.objects.get(code="chantier.arbitrer_conflits_equipes")
        rmp_ct = RoleModulePermission.objects.get(
            role=c["ct"].role, module_catalogue=mod_chantier, supprime_le__isnull=True
        )
        rmp_ct.permissions_catalogue.add(perm_arb)

        j = signer_journal(
            journal=j,
            utilisateur=c["ct"],
            etape="VALIDATION",
            commentaire="Validé après arbitrage",
            arbitrage_conflit="Rappel exceptionnel validé avec repos compensateur",
        )
        assert j.arbitrage_conflit["acquitte"] is True
        assert statut_journal(j) == "VALIDE"


@pytest.mark.entreprise
def test_enchainement_nuit_matin_bidirectionnel_et_nuit_nuit_autorise(db, entreprise_demo):
    """A3 : Nuit J-1 -> Matin J détecté (2 sens + RG-01), mais Nuit J-1 -> Nuit J autorisé."""
    c = _monter_chantier("Chantier 3x8 Fatigue")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="3X8",
        postes_travail=POSTES_3X8,
    )
    lundi = date(2026, 10, 26)
    mardi = date(2026, 10, 27)

    p_ctx = _patch_jour(mardi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        # Soumettre p1 en NUIT lundi
        j_nuit_lun = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "NUIT"}
        )
        soumettre_journal(
            journal=j_nuit_lun,
            utilisateur=c["cc"],
            data={
                "poste": "NUIT",
                "heure_debut": "22:00",
                "heure_fin": "06:00",
                "meteo": {"nuit": "NUAGEUX", "conditions": "FAVORABLES"},
                "equipes": [
                    {"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)], "heures": 8}
                ],
                "note_redacteur": "Poste de nuit lundi exécuté.",
            },
        )

        # 1) Mardi MATIN avec p1 -> conflit ENCHAINEMENT_NUIT_MATIN
        conflits_matin = detecter_conflits_equipes(
            [{"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)]}],
            projet=c["projet"],
            jour=mardi,
            poste="MATIN",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert len(conflits_matin) == 1
        assert conflits_matin[0]["type"] == "ENCHAINEMENT_NUIT_MATIN"
        assert conflits_matin[0]["date_autre"] == lundi.isoformat()
        assert conflits_matin[0]["poste_libelle"] == "Nuit (22h-06h)"

        # 2) Mardi NUIT avec p1 (Nuit -> Nuit) -> AUCUN conflit
        conflits_nuit = detecter_conflits_equipes(
            [{"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)]}],
            projet=c["projet"],
            jour=mardi,
            poste="NUIT",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert conflits_nuit == []

        # 3) Sens inverse : mardi MATIN déjà soumis avec p2 -> pointer p2 lundi NUIT déclenche
        j_matin_mar = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=mardi, data={"poste": "MATIN"}
        )
        soumettre_journal(
            journal=j_matin_mar,
            utilisateur=c["cc"],
            data={
                "poste": "MATIN",
                "heure_debut": "06:00",
                "heure_fin": "14:00",
                "meteo": {
                    "matin": "ENSOLEILLE",
                    "apres_midi": "ENSOLEILLE",
                    "conditions": "FAVORABLES",
                },
                "equipes": [
                    {"equipe_id": str(c["eq2"].id), "presents": [str(c["p2"].id)], "heures": 8}
                ],
                "note_redacteur": "Poste matin mardi exécuté.",
            },
        )
        conflits_inverse = detecter_conflits_equipes(
            [{"equipe_id": str(c["eq2"].id), "presents": [str(c["p2"].id)]}],
            projet=c["projet"],
            jour=lundi,
            poste="NUIT",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert len(conflits_inverse) == 1
        assert conflits_inverse[0]["type"] == "ENCHAINEMENT_NUIT_MATIN"
        assert conflits_inverse[0]["date_autre"] == mardi.isoformat()


@pytest.mark.entreprise
def test_passation_chronologique_et_cumul_avancement_inter_postes(db, entreprise_demo):
    """Bug fix 3 + A6 : passation strictement antérieure + cumul même jour + synthèse."""
    c = _monter_chantier("Chantier 3x8 Avancement")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="3X8",
        postes_travail=POSTES_3X8,
    )
    lundi = date(2026, 10, 26)
    p_ctx = _patch_jour(lundi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        # 1) Soumettre APRES_MIDI avant MATIN -> préparation MATIN ne doit PAS voir sa passation
        j_am = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "APRES_MIDI"}
        )
        j_am = soumettre_journal(
            journal=j_am,
            utilisateur=c["cc"],
            data={
                "poste": "APRES_MIDI",
                "heure_debut": "14:00",
                "heure_fin": "22:00",
                "meteo": {
                    "matin": "ENSOLEILLE",
                    "apres_midi": "NUAGEUX",
                    "conditions": "FAVORABLES",
                },
                "equipes": [
                    {"equipe_id": str(c["eq2"].id), "presents": [str(c["p2"].id)], "heures": 8}
                ],
                "activites": [
                    {
                        "activite_id": str(c["tache"].id),
                        "equipe_ids": [str(c["eq2"].id)],
                        "quantite_jour": 30,
                    }
                ],
                "passation_sortante": "Consigne après-midi à ne pas montrer au matin.",
                "note_redacteur": "Poste après-midi réalisé 30 m3.",
            },
        )
        client_cc = APIClient()
        client_cc.credentials(HTTP_AUTHORIZATION=f"Bearer {emettre_jetons(c['cc'])['access']}")
        resp_matin = client_cc.get(
            f"/api/v1/chantier/rapports/preparation/?projet={c['projet'].id}"
            f"&date={lundi.isoformat()}&poste=MATIN"
        )
        assert resp_matin.status_code == 200
        assert resp_matin.json()["passation_entrante"] is None

        # 2) Soumettre et valider MATIN (20 m3) -> APRES_MIDI voit la passation MATIN + cumul 20 m3
        with contexte_entreprise(entreprise_demo):
            j_matin = creer_journal(
                projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "MATIN"}
            )
            j_matin = soumettre_journal(
                journal=j_matin,
                utilisateur=c["cc"],
                data={
                    "poste": "MATIN",
                    "heure_debut": "06:00",
                    "heure_fin": "14:00",
                    "meteo": {
                        "matin": "ENSOLEILLE",
                        "apres_midi": "ENSOLEILLE",
                        "conditions": "FAVORABLES",
                    },
                    "equipes": [
                        {"equipe_id": str(c["eq1"].id), "presents": [str(c["p1"].id)], "heures": 8}
                    ],
                    "activites": [
                        {
                            "activite_id": str(c["tache"].id),
                            "equipe_ids": [str(c["eq1"].id)],
                            "quantite_jour": 20,
                        }
                    ],
                    "passation_sortante": "Coffrage prêt en zone nord pour l'après-midi.",
                    "note_redacteur": "Poste matin réalisé 20 m3.",
                },
            )
            j_matin = signer_journal(
                journal=j_matin, utilisateur=c["ct"], etape="VALIDATION", commentaire="OK matin"
            )
            j_am = signer_journal(
                journal=j_am, utilisateur=c["ct"], etape="VALIDATION", commentaire="OK après-midi"
            )

        # Préparation du poste NUIT voit cumul_veille = 20 + 30 = 50 m3 et passation d'APRES_MIDI
        resp_nuit = client_cc.get(
            f"/api/v1/chantier/rapports/preparation/?projet={c['projet'].id}"
            f"&date={lundi.isoformat()}&poste=NUIT"
        )
        assert resp_nuit.status_code == 200
        data_nuit = resp_nuit.json()
        assert data_nuit["passation_entrante"]["texte"] == (
            "Consigne après-midi à ne pas montrer au matin."
        )
        act_nuit = next(a for a in data_nuit["activites"] if a["activite_id"] == str(c["tache"].id))
        assert act_nuit["cumul_veille"] == 50.0

        # 3) Synthèse périodique additionne MATIN (20) + APRES_MIDI (30) sur le même dernier jour
        with contexte_entreprise(entreprise_demo):
            req = RequestFactory().get("/")
            req.user = c["cp"]
            synt = calculer_synthese(req, c["projet"], "PERSONNALISEE", lundi, lundi)
            act_synt = synt["avancement"][0]["activites"][0]
            assert act_synt["avancement_fin"] == 50


@pytest.mark.entreprise
def test_multi_postes_attendus_et_relances_par_poste(db, entreprise_demo):
    """A4 : 1 ligne par poste attendu, relance automatique à l'heure de chaque poste et manuelle."""
    c = _monter_chantier("Chantier 3x8 Relances")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="3X8",
        postes_travail=POSTES_3X8,
    )
    lundi = date(2026, 10, 26)
    mardi = date(2026, 10, 27)

    p_ctx = _patch_jour(mardi)
    with (
        p_ctx[0],
        p_ctx[1],
        p_ctx[2],
        p_ctx[3],
        p_ctx[4],
        p_ctx[5],
        p_ctx[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True) as mock_envoyer,
    ):
        # 1) journal_periode émet 3 lignes attendues pour mardi (MATIN, APRES_MIDI, NUIT)
        req = RequestFactory().get("/")
        req.user = c["cp"]
        lignes = journal_periode(req, mardi, mardi, projet_id=c["projet"].id)
        assert {ligne["poste"] for ligne in lignes} == {"MATIN", "APRES_MIDI", "NUIT"}

        # 2) À 06:15 le mardi, seul le poste NUIT commencé lundi (fin 06:00) est relancé
        bilan_0615 = relancer_rapports_manquants(
            jour=mardi, respecter_horaire=True, heure_courante="06:15"
        )
        assert bilan_0615["relances"] == 1
        rel_nuit = RelanceJournal.objects.get(projet=c["projet"])
        assert rel_nuit.poste == "NUIT"
        assert rel_nuit.date_rapport == lundi

        # 3) À 14:15 le mardi, MATIN (fin 14:00) de mardi est relancé ; NUIT veille déjà relancé
        bilan_1415 = relancer_rapports_manquants(
            jour=mardi, respecter_horaire=True, heure_courante="14:15"
        )
        assert bilan_1415["relances"] == 1
        assert bilan_1415["deja_relances"] == 1
        assert RelanceJournal.objects.filter(
            projet=c["projet"], date_rapport=mardi, poste="MATIN"
        ).exists()
        assert not RelanceJournal.objects.filter(
            projet=c["projet"], date_rapport=mardi, poste="APRES_MIDI"
        ).exists()

        # 4) Relance manuelle via HTTP pour un identifiant contenant un underscore (`APRES_MIDI`)
        ligne_am = next(ligne for ligne in lignes if ligne["poste"] == "APRES_MIDI")
        assert ligne_am["id"].endswith("_APRES_MIDI")
        client_cp = APIClient()
        client_cp.credentials(HTTP_AUTHORIZATION=f"Bearer {emettre_jetons(c['cp'])['access']}")
        resp_rel = client_cp.post(f"/api/v1/chantier/journal/{ligne_am['id']}/relancer/")
        assert resp_rel.status_code == 200
        with contexte_entreprise(entreprise_demo):
            assert RelanceJournal.objects.filter(
                projet=c["projet"], date_rapport=mardi, poste="APRES_MIDI"
            ).exists()
        assert mock_envoyer.call_count == 3


@pytest.mark.entreprise
def test_postes_autorises_par_lot_et_filtrage_attentes_relances_et_taches(db, entreprise_demo):
    """Un lot restreint en journée sur un chantier 3x8 n'attend et ne relance que ce poste."""
    from apps.projets.selectors.arbre_api import representer_arbre
    from apps.projets.services.arbre import modifier_element

    c = _monter_chantier("Chantier Hybride 3x8")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="3X8",
        postes_travail=POSTES_3X8,
    )
    niv_lot = c["lot"].niveau
    niv_tache = c["tache"].niveau
    lot_so = Element.objects.create(
        projet=c["projet"],
        niveau=niv_lot,
        code="LOT-2",
        libelle="Second œuvre",
        mode_execution=ModeExecution.REGIE,
        postes_autorises=["JOURNEE"],
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    tache_so = Element.objects.create(
        projet=c["projet"],
        parent=lot_so,
        niveau=niv_tache,
        code="2.1",
        libelle="Peinture intérieure",
        mode_mesure=ModeMesure.POURCENTAGE,
        montant=2_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )

    # Restreindre cc au Lot Gros œuvre (3x8) et créer cc_so sur le Lot Second œuvre (JOURNEE)
    aff_cc = AffectationProjet.objects.get(projet=c["projet"], utilisateur=c["cc"])
    aff_cc.perimetres.set([c["lot"]])

    cc_so = _creer_utilisateur(
        f"ccso-{uuid.uuid4().hex[:6]}@demo.ci", "Jean", "Kouassi", RoleGlobal.CHEF_CHANTIER
    )
    aff_so = AffectationProjet.objects.create(
        projet=c["projet"],
        utilisateur=cc_so,
        role_projet=RoleProjet.CHEF_CHANTIER,
        date_debut=date(2026, 10, 1),
    )
    aff_so.perimetres.set([lot_so])

    mardi = date(2026, 10, 27)
    p_ctx = _patch_jour(mardi)
    with (
        p_ctx[0],
        p_ctx[1],
        p_ctx[2],
        p_ctx[3],
        p_ctx[4],
        p_ctx[5],
        p_ctx[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True),
    ):
        # 1) Héritage exposé par representer_arbre
        arbre_api = representer_arbre(c["projet"], c["cp"])
        lot_so_api = next(n for n in arbre_api["cases"] if n["id"] == str(lot_so.id))
        tache_so_api = lot_so_api["enfants"][0]
        assert lot_so_api["postes_autorises"] == ["JOURNEE"]
        assert tache_so_api["postes_autorises"] == []
        assert tache_so_api["postes_autorises_effectifs"] == ["JOURNEE"]
        assert tache_so_api["postes_autorises_herites_de"] == str(lot_so.id)

        # 2) journal_periode attend 3 postes pour cc (Gros œuvre) et 1 seul (JOURNEE) pour cc_so
        req = RequestFactory().get("/")
        req.user = c["cp"]
        lignes = journal_periode(req, mardi, mardi, projet_id=c["projet"].id)
        postes_cc = {
            ligne["poste"]
            for ligne in lignes
            if ligne["chantier"]["redacteur_id"] == str(c["cc"].id)
        }
        postes_so = {
            ligne["poste"]
            for ligne in lignes
            if ligne["chantier"]["redacteur_id"] == str(cc_so.id)
        }
        assert postes_cc == {"MATIN", "APRES_MIDI", "NUIT"}
        assert postes_so == {"JOURNEE"}

        # 3) Préparation sans paramètre poste pour cc_so tombe directement sur JOURNEE
        prep_so = preparation(c["projet"], mardi, utilisateur=cc_so)
        assert prep_so["poste"] == "JOURNEE"
        assert [p["code"] for p in prep_so["postes_travail"]] == ["JOURNEE"]

        # 4) Pour un rédacteur global en poste MATIN, la tâche Second œuvre est marquée autre poste
        prep_cp_matin = preparation(c["projet"], mardi, utilisateur=c["cp"], poste="MATIN")
        acts = {a["activite_id"]: a for a in prep_cp_matin["activites"]}
        assert acts[str(c["tache"].id)]["correspond_au_poste"] is True
        assert acts[str(tache_so.id)]["correspond_au_poste"] is False
        assert acts[str(tache_so.id)]["postes_autorises"] == ["JOURNEE"]

        # 5) Relances horaires : à 14:15 seul MATIN de cc (et NUIT veille de cc) est relancé,
        # jamais cc_so ; à 17:15 JOURNEE de cc_so est relancé.
        relancer_rapports_manquants(jour=mardi, respecter_horaire=True, heure_courante="14:15")
        assert RelanceJournal.objects.filter(
            projet=c["projet"], redacteur=c["cc"], date_rapport=mardi, poste="MATIN"
        ).exists()
        assert not RelanceJournal.objects.filter(projet=c["projet"], redacteur=cc_so).exists()

        relancer_rapports_manquants(jour=mardi, respecter_horaire=True, heure_courante="17:15")
        assert RelanceJournal.objects.filter(
            projet=c["projet"], redacteur=cc_so, date_rapport=mardi, poste="JOURNEE"
        ).exists()

        # 6) Revenir à l'héritage via modifier_element([]) rouvre les 3 postes pour cc_so
        modifier_element(lot_so, donnees={"postes_autorises": []}, auteur=c["cp"])
        lignes_apres = journal_periode(req, mardi, mardi, projet_id=c["projet"].id)
        postes_so_apres = {
            ligne["poste"]
            for ligne in lignes_apres
            if ligne["chantier"]["redacteur_id"] == str(cc_so.id)
        }
        assert postes_so_apres == {"MATIN", "APRES_MIDI", "NUIT"}


@pytest.mark.entreprise
def test_poste_equipe_direct_creation_et_option_transversale(db, entreprise_demo):
    """Une équipe choisit son poste dès la création et peut basculer en transversale."""
    from apps.projets.serializers.equipe import EquipeSerializer
    from apps.projets.services.equipes import creer_equipe, modifier_equipe

    c = _monter_chantier("Chantier Equipes Postes")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="3X8",
        postes_travail=POSTES_3X8,
    )
    lundi = date(2026, 10, 26)
    eq_matin, _ = creer_equipe(
        c["projet"],
        nom="Équipe Coffrage Matin",
        poste_travail="MATIN",
        element_ids=[c["tache"].id],
        createur=c["cp"],
    )
    donnees_ser = EquipeSerializer(eq_matin).data
    assert donnees_ser["poste_travail"] == "MATIN"
    assert donnees_ser["poste_travail_libelle"] == "Matin (06h-14h)"
    assert donnees_ser["rotation_active"] is False

    p_ctx = _patch_jour(lundi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        prep_m = preparation(c["projet"], lundi, utilisateur=c["cc"], poste="MATIN")
        prep_n = preparation(c["projet"], lundi, utilisateur=c["cc"], poste="NUIT")
        eq_m = next(e for e in prep_m["equipes"] if e["equipe_id"] == str(eq_matin.id))
        eq_n = next(e for e in prep_n["equipes"] if e["equipe_id"] == str(eq_matin.id))
        assert eq_m["correspond_au_poste"] is True
        assert eq_m["en_jour_off"] is False
        assert eq_n["correspond_au_poste"] is False

        # Passage en équipe transversale (Tous postes)
        modifier_equipe(eq_matin, donnees={"poste_travail": ""})
        eq_matin.refresh_from_db()
        assert EquipeSerializer(eq_matin).data["poste_travail"] == ""
        prep_n2 = preparation(c["projet"], lundi, utilisateur=c["cc"], poste="NUIT")
        eq_n2 = next(e for e in prep_n2["equipes"] if e["equipe_id"] == str(eq_matin.id))
        assert eq_n2["correspond_au_poste"] is True


@pytest.mark.entreprise
def test_permission_rotation_taches_defaut_cp_et_controle_api(db, entreprise_demo):
    """Seul un rôle doté de `projets.gerer_rotation_taches` (CP par défaut) change la rotation."""
    c = _monter_chantier("Chantier Droits Rotation")
    mod_projets = CatalogueModule.objects.get(code="projets")
    perm_rot = CataloguePermission.objects.get(code="projets.gerer_rotation_taches")
    perm_dec = CataloguePermission.objects.get(code="projets.decouper")

    # 1) CP dispose par défaut de `projets.gerer_rotation_taches`, pas CT ni CC
    rmp_cp = RoleModulePermission.objects.get(
        role=c["cp"].role, module_catalogue=mod_projets, supprime_le__isnull=True
    )
    rmp_ct = RoleModulePermission.objects.get(
        role=c["ct"].role, module_catalogue=mod_projets, supprime_le__isnull=True
    )
    assert rmp_cp.permissions_catalogue.filter(pk=perm_rot.pk).exists()
    assert not rmp_ct.permissions_catalogue.filter(pk=perm_rot.pk).exists()

    # Même si CT a `projets.decouper`, il reste bloqué en 403 sur la rotation d'une tâche
    rmp_ct.permissions_catalogue.add(perm_dec)

    client_ct = APIClient()
    client_ct.credentials(HTTP_AUTHORIZATION=f"Bearer {emettre_jetons(c['ct'])['access']}")
    client_cp = APIClient()
    client_cp.credentials(HTTP_AUTHORIZATION=f"Bearer {emettre_jetons(c['cp'])['access']}")

    resp_ct_patch = client_ct.patch(
        f"/api/v1/elements/{c['tache'].id}/",
        {"regime_rotation": "3X8"},
        format="json",
    )
    assert resp_ct_patch.status_code == 403

    resp_ct_post = client_ct.post(
        f"/api/v1/projets/{c['projet'].id}/elements/",
        {"parent_id": str(c["lot"].id), "libelle": "Tâche 2x8 CT", "regime_rotation": "2X8"},
        format="json",
    )
    assert resp_ct_post.status_code == 403

    # 2) CP passe la tâche en 3x8 : les 3 postes sont générés automatiquement
    resp_cp_patch = client_cp.patch(
        f"/api/v1/elements/{c['tache'].id}/",
        {"regime_rotation": "3X8"},
        format="json",
    )
    assert resp_cp_patch.status_code == 200
    body = resp_cp_patch.json()
    assert body["regime_rotation"] == "3X8"
    assert body["regime_rotation_effectif"] == "3X8"
    assert [p["code"] for p in body["postes_travail"]] == ["MATIN", "APRES_MIDI", "NUIT"]

    # 3) Une fois la permission accordée à CT, il peut aussi créer/modifier la rotation
    with contexte_entreprise(entreprise_demo):
        rmp_ct.permissions_catalogue.add(perm_rot)
    resp_ct_ok = client_ct.post(
        f"/api/v1/projets/{c['projet'].id}/elements/",
        {"parent_id": str(c["lot"].id), "libelle": "Tâche 2x8 autorisée", "regime_rotation": "2X8"},
        format="json",
    )
    assert resp_ct_ok.status_code == 201
    assert [p["code"] for p in resp_ct_ok.json()["postes_travail"]] == ["MATIN", "APRES_MIDI"]


@pytest.mark.entreprise
def test_surcharge_regime_tache_sur_chantier_standard_heritage_et_journal(db, entreprise_demo):
    """Sur un chantier standard, une tâche en 3x8 ou personnalisé active ses propres postes."""
    from apps.projets.selectors.arbre_api import representer_arbre
    from apps.projets.services.arbre import modifier_element

    c = _monter_chantier("Chantier Standard + Tâche 3x8")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="STANDARD",
    )
    niv_lot = c["lot"].niveau
    niv_tache = c["tache"].niveau

    lot_beton = Element.objects.create(
        projet=c["projet"],
        niveau=niv_lot,
        code="LOT-BETON",
        libelle="Bétonnage continu",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    tache_beton = Element.objects.create(
        projet=c["projet"],
        parent=lot_beton,
        niveau=niv_tache,
        code="B.1",
        libelle="Coulage radier",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("200.000"),
        montant=4_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )

    modifier_element(lot_beton, donnees={"regime_rotation": "3X8"}, auteur=c["cp"])

    mardi = date(2026, 10, 27)
    p_ctx = _patch_jour(mardi)
    with p_ctx[0], p_ctx[1], p_ctx[2], p_ctx[3], p_ctx[4], p_ctx[5], p_ctx[6]:
        # 1) Héritage exposé dans l'arbre API
        arbre_api = representer_arbre(c["projet"], c["cp"])
        lot_api = next(n for n in arbre_api["cases"] if n["id"] == str(lot_beton.id))
        tache_api = lot_api["enfants"][0]
        assert lot_api["regime_rotation"] == "3X8"
        assert tache_api["regime_rotation"] == ""
        assert tache_api["regime_rotation_effectif"] == "3X8"
        assert tache_api["regime_rotation_herite_de"] == str(lot_beton.id)
        assert [p["code"] for p in tache_api["postes_travail_effectifs"]] == [
            "MATIN",
            "APRES_MIDI",
            "NUIT",
        ]

        # 2) Préparation du poste MATIN : horaires exacts 06:00-14:00 et filtrage des tâches
        prep_matin = preparation(c["projet"], mardi, utilisateur=c["cc"], poste="MATIN")
        assert {p["code"] for p in prep_matin["postes_travail"]} == {
            "JOURNEE",
            "MATIN",
            "APRES_MIDI",
            "NUIT",
        }
        assert prep_matin["horaires_defaut"] == {
            "heure_debut": "06:00",
            "heure_fin": "14:00",
            "chevauche_minuit": False,
        }
        acts_m = {a["activite_id"]: a for a in prep_matin["activites"]}
        assert acts_m[str(tache_beton.id)]["correspond_au_poste"] is True
        assert acts_m[str(c["tache"].id)]["correspond_au_poste"] is False

        # 3) Préparation du poste JOURNEE : seule la tâche standard correspond
        prep_jour = preparation(c["projet"], mardi, utilisateur=c["cc"], poste="JOURNEE")
        acts_j = {a["activite_id"]: a for a in prep_jour["activites"]}
        assert acts_j[str(c["tache"].id)]["correspond_au_poste"] is True
        assert acts_j[str(tache_beton.id)]["correspond_au_poste"] is False

        # 4) Revenir à l'héritage (`regime_rotation=""`) remet tout en STANDARD
        modifier_element(lot_beton, donnees={"regime_rotation": ""}, auteur=c["cp"])
        prep_apres = preparation(c["projet"], mardi, utilisateur=c["cc"])
        assert [p["code"] for p in prep_apres["postes_travail"]] == ["JOURNEE"]


@pytest.mark.entreprise
def test_duree_activation_tache_au_journal_et_relances(db, entreprise_demo):
    """Les postes d'une tâche ne sont attendus et relancés que pendant sa période active."""
    from apps.projets.services.arbre import cloturer_feuille, modifier_element

    c = _monter_chantier("Chantier Durée Activation")
    CalendrierProjet.objects.create(
        projet=c["projet"],
        herite_entreprise=False,
        regime_rotation="STANDARD",
    )
    niv_lot = c["lot"].niveau
    niv_tache = c["tache"].niveau
    lot_nuit = Element.objects.create(
        projet=c["projet"],
        niveau=niv_lot,
        code="LOT-NUIT",
        libelle="Bétonnage urgent",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 11, 10),
        date_fin_prevue=date(2026, 11, 13),
    )
    tache_nuit = Element.objects.create(
        projet=c["projet"],
        parent=lot_nuit,
        niveau=niv_tache,
        code="N.1",
        libelle="Coulage pont",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("50.000"),
        montant=3_000_000_00,
        date_debut_prevue=date(2026, 11, 10),
        date_fin_prevue=date(2026, 11, 13),
    )
    modifier_element(tache_nuit, donnees={"regime_rotation": "3X8"}, auteur=c["cp"])

    avant = date(2026, 11, 5)  # Jeudi : avant le 10 nov
    pendant = date(2026, 11, 11)  # Mercredi : dans la fenêtre 10..13 nov
    retard = date(2026, 11, 16)  # Lundi : dépassé mais démarré et non clôturé
    lendemain_cloture = date(2026, 11, 17)  # Mardi : lendemain de clôture
    surlendemain = date(2026, 11, 18)  # Mercredi : 2 jours après clôture

    req = RequestFactory().get("/")
    req.user = c["cp"]

    # 1) Avant le début (5 nov) : seul JOURNEE est attendu, zéro relance MATIN à 14:15
    p_avant = _patch_jour(avant)
    with (
        p_avant[0],
        p_avant[1],
        p_avant[2],
        p_avant[3],
        p_avant[4],
        p_avant[5],
        p_avant[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True),
    ):
        lignes_avant = journal_periode(req, avant, avant, projet_id=c["projet"].id)
        assert {ligne["poste"] for ligne in lignes_avant} == {"JOURNEE"}
        bilan = relancer_rapports_manquants(
            jour=avant, respecter_horaire=True, heure_courante="14:15"
        )
        assert bilan["relances"] == 0

    # 2) Pendant la période (11 nov) : 3x8 + JOURNEE attendus, MATIN relancé à 14:15
    p_pend = _patch_jour(pendant)
    with (
        p_pend[0],
        p_pend[1],
        p_pend[2],
        p_pend[3],
        p_pend[4],
        p_pend[5],
        p_pend[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True),
    ):
        lignes_pend = journal_periode(req, avant, pendant, projet_id=c["projet"].id)
        postes_le_5 = {
            ligne["poste"] for ligne in lignes_pend if ligne["date"] == avant.isoformat()
        }
        postes_le_11 = {
            ligne["poste"] for ligne in lignes_pend if ligne["date"] == pendant.isoformat()
        }
        assert postes_le_5 == {"JOURNEE"}
        assert postes_le_11 == {"JOURNEE", "MATIN", "APRES_MIDI", "NUIT"}

        bilan_pend = relancer_rapports_manquants(
            jour=pendant, respecter_horaire=True, heure_courante="14:15"
        )
        assert bilan_pend["relances"] >= 1
        assert RelanceJournal.objects.filter(
            projet=c["projet"], date_rapport=pendant, poste="MATIN"
        ).exists()

    # 3) En retard mais commencée et non clôturée (16 nov) : 3x8 reste actif
    Element.objects.filter(pk=tache_nuit.pk).update(
        quantite_realisee=Decimal("30.000"),
        date_debut_reelle=date(2026, 11, 10),
    )
    p_ret = _patch_jour(retard)
    with p_ret[0], p_ret[1], p_ret[2], p_ret[3], p_ret[4], p_ret[5], p_ret[6]:
        lignes_ret = journal_periode(req, retard, retard, projet_id=c["projet"].id)
        assert {ligne["poste"] for ligne in lignes_ret} == {
            "JOURNEE",
            "MATIN",
            "APRES_MIDI",
            "NUIT",
        }

        # Clôture de la tâche le 16 nov
        tache_nuit.refresh_from_db()
        cloturer_feuille(tache_nuit, auteur=c["cp"])
        Element.objects.filter(pk=tache_nuit.pk).update(date_fin_reelle=retard)

    # 4) Lendemain de clôture (17 nov) : JOURNEE le 17, mais NUIT du 16 relancé à 06:15
    p_lend = _patch_jour(lendemain_cloture)
    with (
        p_lend[0],
        p_lend[1],
        p_lend[2],
        p_lend[3],
        p_lend[4],
        p_lend[5],
        p_lend[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True),
    ):
        lignes_lend = journal_periode(req, retard, lendemain_cloture, projet_id=c["projet"].id)
        assert {
            ligne["poste"] for ligne in lignes_lend if ligne["date"] == retard.isoformat()
        } == {
            "JOURNEE",
            "MATIN",
            "APRES_MIDI",
            "NUIT",
        }
        assert {
            ligne["poste"]
            for ligne in lignes_lend
            if ligne["date"] == lendemain_cloture.isoformat()
        } == {"JOURNEE"}
        bilan_0615 = relancer_rapports_manquants(
            jour=lendemain_cloture, respecter_horaire=True, heure_courante="06:15"
        )
        assert bilan_0615["relances"] == 1
        assert RelanceJournal.objects.filter(
            projet=c["projet"], date_rapport=retard, poste="NUIT"
        ).exists()

    # 5) Surlendemain (18 nov) à 06:15 : la veille (17 nov) n'avait plus de nuit -> 0 relance
    p_sur = _patch_jour(surlendemain)
    with (
        p_sur[0],
        p_sur[1],
        p_sur[2],
        p_sur[3],
        p_sur[4],
        p_sur[5],
        p_sur[6],
        patch("apps.chantier.services.relance.envoyer", return_value=True),
    ):
        bilan_sur = relancer_rapports_manquants(
            jour=surlendemain, respecter_horaire=True, heure_courante="06:15"
        )
        assert bilan_sur["relances"] == 0

