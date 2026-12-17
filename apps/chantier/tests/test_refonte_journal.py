"""Tests de la refonte du journal de chantier et de sa synthèse périodique."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.models import Role, RoleModulePermission, Utilisateur
from apps.accounts.services.roles import initialiser_roles_par_defaut
from apps.catalogue.models import CataloguePermission
from apps.chantier.models import AlerteJournal, Blocage, JournalChantier, RapportJournalier
from apps.chantier.selectors.journal import document, journal_periode, preparation
from apps.chantier.selectors.synthese import calculer as calculer_synthese
from apps.chantier.selectors.synthese import projection as projection_synthese
from apps.chantier.serializers.synthese import DemandeSyntheseSerializer
from apps.chantier.services.equipes_journal import detecter_conflits_equipes
from apps.chantier.services.hors_ligne import synchroniser
from apps.chantier.services.journal import (
    RapportIncomplet,
    creer_journal,
    jours_saisissables_ouvres,
    jours_saisissables_projet,
    modifier_journal,
    rejeter_journal,
    signer_journal,
    soumettre_journal,
    statut_journal,
)
from apps.chantier.services.synthese import approuver_synthese, soumettre_synthese
from apps.core.enums import (
    ModeExecution,
    RoleGlobal,
    RoleProjet,
    SeveriteBlocage,
    StatutProjet,
    StatutRapport,
    StatutUtilisateur,
)
from apps.core.exceptions import ErreurMetier
from apps.projets.models import (
    AffectationEquipeElement,
    AffectationProjet,
    Element,
    EquipeChantier,
    MembreEquipeChantier,
    ModeMesure,
    NiveauProjet,
    PersonneMainOeuvre,
    Projet,
)
from apps.projets.services.arbre import modifier_element
from apps.projets.services.avancement import synchroniser_rapport_approuve
from apps.projets.services.meteo import meteo_suggeree_journal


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


@pytest.fixture
def contexte_chantier(db, entreprise_demo):
    """Chantier complet avec arbre à 2 niveaux, 3 feuilles (3 modes de mesure) et 2 équipes."""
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
        nom="Résidence Cocody",
        ville="Abidjan",
        quartier="Riviera",
        statut=StatutProjet.EN_COURS,
        budget_initial_montant=10_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=cp,
        conducteur_travaux=ct,
    )
    # Reculer cree_le pour autoriser les tests sur octobre 2026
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
        libelle="Gros œuvre",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
    )
    f_qte = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle="Fouilles en rigoles",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m3",
        quantite_prevue=Decimal("100.000"),
        montant=5_000_000_00,
        date_debut_prevue=date(2026, 10, 5),
        date_fin_prevue=date(2026, 11, 30),
    )
    f_pct = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle="Ferraillage semelles",
        mode_mesure=ModeMesure.POURCENTAGE,
        montant=3_000_000_00,
        date_debut_prevue=date(2026, 10, 5),
        date_fin_prevue=date(2026, 11, 30),
    )
    f_jalon = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=niv_tache,
        libelle="Validation implantation géomètre",
        mode_mesure=ModeMesure.JALON,
        montant=2_000_000_00,
        date_debut_prevue=date(2026, 11, 15),  # Future -> non attendue le 26/10
        date_fin_prevue=date(2026, 11, 20),
    )

    p1 = PersonneMainOeuvre.objects.create(prenom="Bakary", nom="Coulibaly", metier="Maçon")
    p2 = PersonneMainOeuvre.objects.create(prenom="Seydou", nom="Bamba", metier="Ferrailleur")

    eq_macons = EquipeChantier.objects.create(projet=projet, nom="Équipe Maçonnerie")
    MembreEquipeChantier.objects.create(
        equipe=eq_macons, personne=p1, fonction="MACON", est_chef=True, date_arrivee=debut_aff
    )
    AffectationEquipeElement.objects.create(equipe=eq_macons, element=lot)

    eq_inutilisee = EquipeChantier.objects.create(projet=projet, nom="Équipe Finitions")
    MembreEquipeChantier.objects.create(
        equipe=eq_inutilisee, personne=p2, fonction="OUVRIER", est_chef=True, date_arrivee=debut_aff
    )

    return {
        "projet": projet,
        "cp": cp,
        "ct": ct,
        "cc": cc,
        "niv_tache": niv_tache,
        "lot": lot,
        "f_qte": f_qte,
        "f_pct": f_pct,
        "f_jalon": f_jalon,
        "eq_macons": eq_macons,
        "eq_inutilisee": eq_inutilisee,
        "p1": p1,
        "p2": p2,
    }


@pytest.mark.entreprise
def test_calendrier_ouvre_et_fenetre_lundi_accepte_vendredi(contexte_chantier):
    """Un lundi ouvré, la fenêtre de 3 jours ouvrés inclut jeudi et vendredi et refuse dimanche."""
    projet = contexte_chantier["projet"]
    cc = contexte_chantier["cc"]
    lundi = date(2026, 10, 26)
    dimanche = date(2026, 10, 25)
    vendredi = date(2026, 10, 23)

    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        fenetre = jours_saisissables_ouvres(lundi)
        assert fenetre == [date(2026, 10, 22), vendredi, lundi]

        with pytest.raises(ErreurMetier) as exc_dim:
            creer_journal(projet=projet, utilisateur=cc, jour=dimanche, data={})
        assert exc_dim.value.details == {"date": "jour_non_ouvre"}

        # Vendredi (J-3 calendaire mais J-1 ouvré) passe sans erreur !
        journal_ven = creer_journal(projet=projet, utilisateur=cc, jour=vendredi, data={})
        assert journal_ven.rapport.date_rapport == vendredi


@pytest.mark.entreprise
def test_preparation_exclut_suspendues_et_marque_attendues_ce_jour(contexte_chantier):
    projet = contexte_chantier["projet"]
    cc = contexte_chantier["cc"]
    lundi = date(2026, 10, 26)
    f_suspendue = Element.objects.create(
        projet=projet,
        parent=contexte_chantier["lot"],
        niveau=contexte_chantier["niv_tache"],
        libelle="Voile suspendu",
        mode_mesure=ModeMesure.QUANTITE,
        unite="m2",
        quantite_prevue=Decimal("50.000"),
        suspendu=True,
    )

    with (
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        prep = preparation(projet, lundi, utilisateur=cc)
        ids = {a["activite_id"]: a for a in prep["activites"]}
        assert str(f_suspendue.id) not in ids
        assert ids[str(contexte_chantier["f_qte"].id)]["attendue_ce_jour"] is True
        assert ids[str(contexte_chantier["f_pct"].id)]["attendue_ce_jour"] is True
        # Prévue en novembre -> non proposée ce jour car hors plage de dates (filtrage strict)
        assert str(contexte_chantier["f_jalon"].id) not in ids


@pytest.mark.entreprise
def test_garde_fou_equipe_a3_et_trois_modes_mesure_f3(contexte_chantier):
    """Vérifie le garde-fou A3, le circuit sans _CT/_CP et la synchronisation F3 des 3 modes."""
    c = contexte_chantier
    lundi = date(2026, 10, 26)
    Element.objects.filter(pk=c["f_jalon"].pk).update(
        date_debut_prevue=date(2026, 10, 20), date_fin_prevue=date(2026, 10, 30)
    )

    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})

        # 1) Avancement sans équipe rattachée -> refusé à la soumission
        saisie_sans_eq = {
            "heure_debut": "07:30",
            "heure_fin": "17:00",
            "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
            "activites": [
                {
                    "activite_id": str(c["f_qte"].id),
                    "equipe_ids": [],
                    "quantite_jour": 25,
                }
            ],
            "note_redacteur": "Avancement normal sur les fouilles en rigoles.",
        }
        with pytest.raises(RapportIncomplet) as exc_eq:
            soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie_sans_eq)
        assert "activites" in exc_eq.value.details

        # 2) Avec équipe rattachée et présente (> 0 h), l'autre équipe inutilisée ne bloque pas !
        saisie_valide = {
            **saisie_sans_eq,
            "equipes": [
                {
                    "equipe_id": str(c["eq_macons"].id),
                    "presents": [str(c["p1"].id)],
                    "retards": [],
                    "heures": 8,
                }
            ],
            "activites": [
                {
                    "activite_id": str(c["f_qte"].id),
                    "equipe_ids": [str(c["eq_macons"].id)],
                    "quantite_jour": 40,
                },
                {
                    "activite_id": str(c["f_pct"].id),
                    "equipe_ids": [str(c["eq_macons"].id)],
                    "pourcentage_jour": 50,
                },
                {
                    "activite_id": str(c["f_jalon"].id),
                    "equipe_ids": [str(c["eq_macons"].id)],
                    "jalon_atteint": True,
                },
            ],
        }
        journal = soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie_valide)
        assert statut_journal(journal) == "SOUMIS"

        journal = signer_journal(
            journal=journal, utilisateur=c["ct"], etape="VALIDATION", commentaire="Vérifié terrain"
        )
        assert statut_journal(journal) == "VALIDE"

        journal = signer_journal(
            journal=journal, utilisateur=c["cp"], etape="APPROBATION", commentaire="Approuvé"
        )
        assert statut_journal(journal) == "APPROUVE"

        # Synchronisation F3 (normalement déclenchée sur transaction.on_commit)
        assert synchroniser_rapport_approuve(journal.rapport_id) is True

        c["f_qte"].refresh_from_db()
        c["f_pct"].refresh_from_db()
        c["f_jalon"].refresh_from_db()
        c["lot"].refresh_from_db()
        c["projet"].refresh_from_db()

        assert c["f_qte"].quantite_realisee == Decimal("40.000")
        assert c["f_qte"].date_debut_reelle == lundi
        assert c["f_pct"].pourcentage_declare == Decimal("50.00")
        assert c["f_jalon"].cloture is True
        assert c["f_jalon"].date_fin_reelle == lundi

        # Pondération par montant : (40% * 5M + 50% * 3M + 100% * 2M) / 10M = 55.00 %
        assert c["lot"].avancement == Decimal("55.00")
        assert c["projet"].avancement_reel == Decimal("55.00")


@pytest.mark.entreprise
def test_piege_rejet_hors_fenetre_et_deduplication_blocage(contexte_chantier):
    """Un rapport rejeté reste modifiable après J-2 et ne duplique pas ses lignes Blocage."""
    c = contexte_chantier
    jour_initial = date(2026, 10, 15)
    dix_jours_apres = date(2026, 10, 27)

    with patch("apps.chantier.services.journal.aujourdhui", return_value=jour_initial):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=jour_initial, data={})
        saisie_arret_avec_blocage = {
            "arret": {"motif": "RUPTURE_APPROVISIONNEMENT", "precision": ""},
            "meteo": {"matin": "PLUVIEUX", "apres_midi": "PLUVIEUX", "conditions": "ARRET"},
            "blocages": [
                {
                    "cle": "blc-1",
                    "element_id": str(c["f_qte"].id),
                    "titre": "Rupture ciment CPJ 42.5",
                    "niveau": "BLOQUANT",
                    "nature": "APPROVISIONNEMENT",
                    "description": (
                        "Aucun sac de ciment disponible sur le chantier depuis ce matin."
                    ),
                    "impact": "Arrêt complet du bétonnage des semelles.",
                }
            ],
            "note_redacteur": "Journée d'arrêt mais preuves et blocage transmis.",
        }
        journal = soumettre_journal(
            journal=journal, utilisateur=c["cc"], data=saisie_arret_avec_blocage
        )

    assert Blocage.objects.filter(projet=c["projet"]).count() == 1
    premier_blocage = Blocage.objects.get(projet=c["projet"])
    assert premier_blocage.severite == SeveriteBlocage.CRITIQUE
    assert journal.saisie["blocages"][0]["blocage_id"] == str(premier_blocage.id)

    # Le CT rejette 12 jours plus tard ; le CC corrige et re-soumet hors fenêtre J-2 !
    with patch("apps.chantier.services.journal.aujourdhui", return_value=dix_jours_apres):
        journal = rejeter_journal(
            journal=journal,
            utilisateur=c["ct"],
            motif="Merci de préciser le numéro de commande fournisseur dans la description.",
        )
        assert statut_journal(journal) == "REJETE"

        saisie_corrigee = dict(journal.saisie)
        saisie_corrigee["blocages"][0]["titre"] = "Rupture ciment (BC-2026-88)"
        journal = modifier_journal(journal=journal, utilisateur=c["cc"], data=saisie_corrigee)
        journal = soumettre_journal(journal=journal, utilisateur=c["cc"], data={})

    assert statut_journal(journal) == "SOUMIS"
    assert Blocage.objects.filter(projet=c["projet"]).count() == 1
    premier_blocage.refresh_from_db()
    assert premier_blocage.titre == "Rupture ciment (BC-2026-88)"


@pytest.mark.entreprise
def test_compatibilite_rapport_historique_et_synthese_consolidee(contexte_chantier):
    """Vérifie la lecture d'un rapport ancien et l'exclusion des SOUMIS des chiffres consolidés."""
    c = contexte_chantier
    j1 = date(2026, 10, 19)  # Lundi
    j2 = date(2026, 10, 20)  # Mardi

    # J1 : rapport historique (ancien format JSON) VALIDÉ
    rap1 = RapportJournalier.objects.create(
        projet=c["projet"],
        date_rapport=j1,
        auteur=c["cc"],
        cree_par=c["cc"],
        statut=StatutRapport.SOUMIS,
        soumis_le=timezone.now(),
    )
    jour1 = JournalChantier.objects.create(
        rapport=rap1,
        valide_ct_par=c["ct"],
        valide_ct_le=timezone.now(),
        saisie={
            "projet_id": str(c["projet"].id),
            "date": j1.isoformat(),
            "heure_debut": "08:00",
            "heure_fin": "17:00",
            "arret": None,
            "meteo": {
                "matin": "ENSOLEILLE",
                "apres_midi": "ENSOLEILLE",
                "conditions": "FAVORABLES",
                "temperature_min": 25,
            },
            "equipes": [
                {
                    "equipe_id": str(c["eq_macons"].id),
                    "presents": [str(c["p1"].id)],
                    "retards": [],
                    "heures": 8,
                    "qualite": "",
                    "observation": "",
                }
            ],
            "lots_travailles": [{"lot_id": str(c["lot"].id), "observation": ""}],
            "activites": [
                {"activite_id": str(c["f_qte"].id), "quantite_jour": 20, "observation": ""}
            ],
            "materiaux": [{"designation": "Ciment", "quantite_consommee": 10, "unite": "sacs"}],
            "livraisons": [
                {
                    "fournisseur": "SOCIMAT",
                    "designation": "Ciment",
                    "quantite": "50 sacs",
                    "bon_livraison": "BL-01",
                    "heure": "09:00",
                    "conformite": "CONFORME",
                    "observation": "",
                }
            ],
            "equipements": [
                {
                    "designation": "Bétonnière",
                    "reference": "BET-1",
                    "propriete": "ENTREPRISE",
                    "utilisation": "6 h gâchage",
                    "operateur": "Koffi",
                    "etat": "BON",
                    "duree_arret": None,
                    "observation": "",
                }
            ],
            "blocage": {
                "niveau": "SIGNIFICATIF",
                "nature": "METEO",
                "description": "Forte averse en fin d'après-midi ralentissant le coulage.",
                "impact": "2h perdues",
            },
            "note_cc": "Ancienne note du chef de chantier conservée intacte.",
        },
    )

    doc1 = document(jour1)
    assert doc1["statut"] == "VALIDE"
    assert doc1["note_redacteur"] == "Ancienne note du chef de chantier conservée intacte."
    assert [et["role"] for et in doc1["circuit"]] == ["REDACTION", "VALIDATION", "APPROBATION"]
    assert doc1["materiaux"][0]["livre"] == 50.0
    assert doc1["materiaux"][0]["utilise"] == 10.0
    assert len(doc1["blocages"]) == 1

    # J2 : rapport SOUMIS mais NON validé -> compte dans reçus, PAS dans les consolidés !
    rap2 = RapportJournalier.objects.create(
        projet=c["projet"],
        date_rapport=j2,
        auteur=c["cc"],
        cree_par=c["cc"],
        statut=StatutRapport.SOUMIS,
        soumis_le=timezone.now(),
    )
    JournalChantier.objects.create(
        rapport=rap2,
        saisie={
            "projet_id": str(c["projet"].id),
            "date": j2.isoformat(),
            "heure_debut": "08:00",
            "heure_fin": "17:00",
            "meteo": {"matin": "NUAGEUX", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
            "equipes": [
                {
                    "equipe_id": str(c["eq_macons"].id),
                    "presents": [str(c["p1"].id)],
                    "retards": [],
                    "heures": 9,
                }
            ],
            "activites": [{"activite_id": str(c["f_qte"].id), "quantite_jour": 60}],
            "livraisons": [
                {
                    "fournisseur": "SOCIMAT",
                    "designation": "Ciment",
                    "quantite": 100,
                    "unite": "sacs",
                    "conformite": "CONFORME",
                }
            ],
            "note_redacteur": "Rapport soumis non encore validé.",
        },
    )

    rf = RequestFactory()
    req = rf.get("/api/v1/chantier/syntheses/")
    req.user = c["ct"]

    lundi_suivant = date(2026, 10, 26)
    with (
        patch("apps.chantier.selectors.synthese.aujourdhui", return_value=lundi_suivant),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi_suivant),
        patch("apps.chantier.services.synthese.aujourdhui", return_value=lundi_suivant),
    ):
        calc = calculer_synthese(
            req, c["projet"], "HEBDOMADAIRE", date(2026, 10, 19), date(2026, 10, 25)
        )
        assert calc["chiffres"]["jours_ouvres"] == 5
        assert calc["chiffres"]["rapports_recus"] == 2
        assert calc["chiffres"]["rapports_valides"] == 1
        # Seul J1 (VALIDE) compte dans les heures, livraisons et matériaux !
        assert calc["chiffres"]["heures"] == 8
        assert calc["chiffres"]["livraisons"] == 1
        assert calc["materiaux"][0]["livre"] == 50.0

        # Test interdiction d'auto-approbation de la synthèse si le signataire a les 2 permissions
        AffectationProjet.objects.filter(projet=c["projet"], utilisateur=c["cp"]).delete()
        AffectationProjet.objects.create(
            projet=c["projet"],
            utilisateur=c["cp"],
            role_projet=RoleProjet.CHEF_PROJET,
            date_debut=date(2026, 10, 1),
        )
        # Donnons temporairement synthese_rediger aussi au rôle CP pour vérifier le garde-fou
        role_cp = Role.objects.get(code=RoleGlobal.CHEF_PROJET, supprime_le__isnull=True)
        perm_red = CataloguePermission.objects.get(code="chantier.synthese_rediger")
        rmp_cp = RoleModulePermission.objects.filter(
            role=role_cp, module_code="chantier", supprime_le__isnull=True
        ).first()
        assert rmp_cp is not None
        rmp_cp.permissions_catalogue.add(perm_red)

        req_cp = rf.post("/api/v1/chantier/syntheses/soumettre/")
        req_cp.user = c["cp"]
        synthese = soumettre_synthese(
            request=req_cp,
            projet=c["projet"],
            type_="HEBDOMADAIRE",
            debut=date(2026, 10, 19),
            fin=date(2026, 10, 25),
            utilisateur=c["cp"],
            appreciation=(
                "Semaine conforme sur les fouilles validées, en attente du rapport de mardi."
            ),
            objectifs=[],
        )
        proj = projection_synthese(
            req_cp, c["projet"], "HEBDOMADAIRE", date(2026, 10, 19), date(2026, 10, 25)
        )
        assert proj["etape_a_signer"] is None

        with pytest.raises(ErreurMetier):
            approuver_synthese(
                synthese=synthese, utilisateur=c["cp"], commentaire="Auto-approbation"
            )


def test_meteo_suggeree_open_meteo(cache_propre):
    """Vérifie la traduction Open-Meteo vers les choix du journal."""
    faux_json = json.dumps(
        {
            "current": {"temperature_2m": 25.0, "weather_code": 65},
        }
    ).encode()

    class FausseReponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return faux_json

    with patch("apps.projets.services.meteo.urllib.request.urlopen", return_value=FausseReponse()):
        suggestion = meteo_suggeree_journal("Abidjan")
        assert suggestion is not None
        assert suggestion["source_auto"] is True
        assert suggestion["matin"] == "PLUVIEUX"
        assert suggestion["apres_midi"] == "PLUVIEUX"
        assert suggestion["conditions"] == "DIFFICILES"


@pytest.mark.entreprise
def test_jours_proposes_sont_ceux_que_l_enregistrement_accepte(contexte_chantier):
    """La fenêtre d'un chantier ne propose jamais un jour que `creer_journal` refuserait.

    Le chantier n'attend de rapport qu'à partir de son premier jour (début prévu ou
    enregistrement, le plus tardif) : avant, la préparation offrait un formulaire que
    l'enregistrement rejetait en `avant_enregistrement_projet`.
    """
    projet = contexte_chantier["projet"]
    cc = contexte_chantier["cc"]
    lundi = date(2026, 10, 26)
    vendredi, jeudi = date(2026, 10, 23), date(2026, 10, 22)
    Projet.objects.filter(pk=projet.pk).update(date_debut_prevue=vendredi)
    projet.refresh_from_db()

    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        assert jours_saisissables_ouvres(lundi) == [jeudi, vendredi, lundi]
        assert jours_saisissables_projet(projet, lundi) == [vendredi, lundi]
        # Un rapport déjà posé sur un jour plus ancien reste rouvrable.
        rouvrable = jours_saisissables_projet(projet, lundi, conserver=[jeudi])
        assert rouvrable == [jeudi, vendredi, lundi]

        # La préparation dit pourquoi : son premier jour, et la fenêtre qui en découle.
        prep = preparation(projet, jeudi, utilisateur=cc)
        assert prep["premier_jour"] == vendredi.isoformat()
        assert prep["jours_saisissables"] == [vendredi.isoformat(), lundi.isoformat()]

        with pytest.raises(ErreurMetier) as refus:
            creer_journal(projet=projet, utilisateur=cc, jour=jeudi, data={})
        assert refus.value.details == {"date": "avant_enregistrement_projet"}
        for jour in jours_saisissables_projet(projet, lundi):
            journal = creer_journal(projet=projet, utilisateur=cc, jour=jour, data={})
            assert journal.rapport.date_rapport == jour


def test_synthese_hebdomadaire_va_du_lundi_au_dimanche():
    """La semaine est calendaire (lundi→dimanche) ; les jours ouvrés du calendrier font le reste."""

    def demande(debut, fin):
        return DemandeSyntheseSerializer(
            data={
                "projet": str(uuid.uuid4()),
                "type": "HEBDOMADAIRE",
                "date_debut": debut,
                "date_fin": fin,
            }
        )

    with patch("apps.chantier.services.journal.aujourdhui", return_value=date(2026, 11, 8)):
        assert demande("2026-10-26", "2026-11-01").is_valid()
        # Ni une semaine tronquée au vendredi, ni une semaine qui ne commence pas un lundi.
        assert not demande("2026-10-26", "2026-10-30").is_valid()
        assert not demande("2026-10-27", "2026-11-02").is_valid()


@pytest.mark.entreprise
def test_mode_execution_se_fige_avec_la_premiere_tache_commencee(contexte_chantier):
    """RG-03 : le mode effectif d'une tâche commencée ne change plus (direct ou hérité)."""
    c = contexte_chantier
    lot, f_qte, f_pct, cp = c["lot"], c["f_qte"], c["f_pct"], c["cp"]

    # Rien n'est commencé : le mode se définit sur le parent et se change librement.
    modifier_element(lot, donnees={"mode_execution": "SOUS_TRAITANCE_STRUCTUREE"}, auteur=cp)
    modifier_element(lot, donnees={"mode_execution": "SOUS_TRAITANCE_INFORMELLE"}, auteur=cp)

    # Une tâche du lot est commencée : son mode hérité est figé.
    Element.objects.filter(pk=f_qte.pk).update(quantite_realisee=Decimal("5"))
    with pytest.raises(ErreurMetier) as refus:
        modifier_element(lot, donnees={"mode_execution": "REGIE"}, auteur=cp)
    assert "Fouilles en rigoles" in str(refus.value)
    with pytest.raises(ErreurMetier):
        modifier_element(f_qte, donnees={"mode_execution": "REGIE"}, auteur=cp)
    with pytest.raises(ErreurMetier):
        modifier_element(lot, donnees={"mode_execution": ""}, auteur=cp)
    lot.refresh_from_db()
    assert lot.mode_execution == "SOUS_TRAITANCE_INFORMELLE"

    # Redire le même mode ne change rien : permis. Une tâche non commencée garde sa liberté.
    modifier_element(lot, donnees={"mode_execution": "SOUS_TRAITANCE_INFORMELLE"}, auteur=cp)
    modifier_element(f_pct, donnees={"mode_execution": "REGIE"}, auteur=cp)
    f_pct.refresh_from_db()
    assert f_pct.mode_execution == "REGIE"


@pytest.mark.entreprise
def test_un_rapport_qui_atteint_le_prevu_cloture_la_feuille_au_jour_du_rapport(contexte_chantier):
    """À 100 %, la feuille se clôt d'elle-même ; sa fin réelle est la date du rapport."""
    c = contexte_chantier
    lundi = date(2026, 10, 26)
    saisie = {
        "heure_debut": "07:30",
        "heure_fin": "17:00",
        "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
        "equipes": [
            {
                "equipe_id": str(c["eq_macons"].id),
                "presents": [str(c["p1"].id)],
                "retards": [],
                "heures": 8,
            }
        ],
        "activites": [
            {
                "activite_id": str(c["f_qte"].id),
                "equipe_ids": [str(c["eq_macons"].id)],
                "quantite_jour": 100,  # le prévu : 100 m3
            },
            {
                "activite_id": str(c["f_pct"].id),
                "equipe_ids": [str(c["eq_macons"].id)],
                "pourcentage_jour": 60,
            },
        ],
        "note_redacteur": "Les fouilles sont terminées.",
    }

    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})
        journal = soumettre_journal(journal=journal, utilisateur=c["cc"], data=saisie)
        journal = signer_journal(
            journal=journal, utilisateur=c["ct"], etape="VALIDATION", commentaire="Vérifié"
        )
        journal = signer_journal(
            journal=journal, utilisateur=c["cp"], etape="APPROBATION", commentaire="Approuvé"
        )
        assert synchroniser_rapport_approuve(journal.rapport_id) is True

    c["f_qte"].refresh_from_db()
    c["f_pct"].refresh_from_db()
    assert c["f_qte"].cloture is True
    assert c["f_qte"].date_fin_reelle == lundi
    # 60 % déclarés : la feuille reste ouverte, personne n'a rien à décider.
    assert c["f_pct"].cloture is False
    assert c["f_pct"].date_fin_reelle is None


@pytest.mark.entreprise
def test_poste_nuit_et_multi_postes_meme_jour(contexte_chantier):
    """Poste de nuit (20:00 -> 05:00), météo nuit, multi-postes et passation de consignes."""
    c = contexte_chantier
    lundi = date(2026, 10, 26)
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        # 1) Poste JOURNEE refuse un horaire qui franchit minuit
        j_jour = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "JOURNEE"}
        )
        saisie_jour_invalide = {
            "poste": "JOURNEE",
            "heure_debut": "20:00",
            "heure_fin": "05:00",
            "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
            "note_redacteur": "Test horaire de nuit sur poste journée.",
        }
        with pytest.raises(RapportIncomplet) as exc_h:
            soumettre_journal(journal=j_jour, utilisateur=c["cc"], data=saisie_jour_invalide)
        assert "heure_fin" in exc_h.value.details

        # 2) Poste JOURNEE valide avec consignes de passation
        j_jour = soumettre_journal(
            journal=j_jour,
            utilisateur=c["cc"],
            data={
                "poste": "JOURNEE",
                "heure_debut": "07:30",
                "heure_fin": "17:00",
                "meteo": {
                    "matin": "ENSOLEILLE",
                    "apres_midi": "NUAGEUX",
                    "conditions": "FAVORABLES",
                },
                "passation_sortante": "Zone B coffrée, prête pour coulage de nuit.",
                "note_redacteur": "Journée terminée sans incident.",
            },
        )
        assert j_jour.rapport.poste == "JOURNEE"

        # 3) Poste NUIT le même jour : la préparation reçoit la passation du jour
        prep_nuit = preparation(
            c["projet"], lundi, precedent=j_jour, utilisateur=c["cc"], poste="NUIT"
        )
        assert prep_nuit["poste"] == "NUIT"
        assert prep_nuit["passation_entrante"]["texte"] == (
            "Zone B coffrée, prête pour coulage de nuit."
        )

        # 4) Poste NUIT : 20:00 -> 05:00 et météo nuit seuls acceptés
        j_nuit = creer_journal(
            projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={"poste": "NUIT"}
        )
        j_nuit = soumettre_journal(
            journal=j_nuit,
            utilisateur=c["cc"],
            data={
                "poste": "NUIT",
                "heure_debut": "20:00",
                "heure_fin": "05:00",
                "meteo": {"nuit": "NUAGEUX", "conditions": "FAVORABLES"},
                "note_redacteur": "Coulage de nuit exécuté sans incident.",
            },
        )
        assert j_nuit.rapport.poste == "NUIT"
        doc_nuit = document(j_nuit)
        assert doc_nuit["poste"] == "NUIT"

        req = RequestFactory().get("/")
        req.user = c["cc"]
        lignes = journal_periode(req, lundi, lundi, projet_id=c["projet"].id)
        postes_retournes = {ligne["poste"] for ligne in lignes if ligne["chantier"]["redacteur_id"] == str(c["cc"].id)}
        assert postes_retournes == {"JOURNEE", "NUIT"}


@pytest.mark.entreprise
def test_bloc_journaliers_et_renfort_equipe_vide_a4(contexte_chantier):
    """Équipe sans membre nominatif avec Manawas + bloc dédié Journaliers rattachable aux tâches."""
    c = contexte_chantier
    lundi = date(2026, 10, 26)
    eq_vide = EquipeChantier.objects.create(
        projet=c["projet"], nom="Équipe Manawas Coffrage", corps_etat="COFFRAGE"
    )
    AffectationEquipeElement.objects.create(
        element=c["f_qte"], equipe=eq_vide, cree_par=c["cp"]
    )
    AffectationEquipeElement.objects.create(
        element=c["f_pct"], equipe=eq_vide, cree_par=c["cp"]
    )
    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        journal = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})
        journal = soumettre_journal(
            journal=journal,
            utilisateur=c["cc"],
            data={
                "heure_debut": "07:30",
                "heure_fin": "17:00",
                "meteo": {
                    "matin": "ENSOLEILLE",
                    "apres_midi": "ENSOLEILLE",
                    "conditions": "FAVORABLES",
                },
                "equipes": [
                    {
                        "equipe_id": str(eq_vide.id),
                        "presents": [],
                        "retards": [],
                        "heures": 6,
                        "manawas_presents": True,
                        "nombre_manawas": 4,
                    }
                ],
                "journaliers": {
                    "actifs": True,
                    "nombre": None,
                    "heures": 7,
                    "corps_etat": "Manutention béton",
                    "observation": "Renfort ponctuel coulage",
                },
                "activites": [
                    {
                        "activite_id": str(c["f_qte"].id),
                        "equipe_ids": [],
                        "journaliers_affectes": True,
                        "quantite_jour": 15,
                    },
                    {
                        "activite_id": str(c["f_pct"].id),
                        "equipe_ids": [str(eq_vide.id)],
                        "pourcentage_jour": 20,
                    },
                ],
                "note_redacteur": "Travaux conduits par les journaliers et renfort manawas.",
            },
        )
    assert journal.rapport.effectif_present == 4
    doc = document(journal)
    assert doc["journaliers"]["actifs"] is True
    assert any("Journaliers" in ligne["equipes_noms"] for lot in doc["travaux"] for ligne in lot["activites"])
    from apps.chantier.services.pdf_journal import generer_pdf_journal_chantier

    pdf_octets = generer_pdf_journal_chantier(journal.rapport, journal)
    assert pdf_octets.startswith(b"%PDF-")


@pytest.mark.entreprise
def test_conflits_equipes_intra_et_inter_arbitrage(contexte_chantier):
    """Verrou intra-journal, détection RG-01 inter-projets, motif, AlerteJournal et arbitrage."""
    from rest_framework.exceptions import PermissionDenied, ValidationError

    c = contexte_chantier
    lundi = date(2026, 10, 26)

    # Second projet confidentiel où cc n'est pas affecté, avec la même personne p1
    autre_cp = _creer_utilisateur(
        f"cp2-{uuid.uuid4().hex[:6]}@demo.ci", "Ali", "Bamba", RoleGlobal.CHEF_PROJET
    )
    autre_cc = _creer_utilisateur(
        f"cc2-{uuid.uuid4().hex[:6]}@demo.ci", "Sali", "Diallo", RoleGlobal.CHEF_CHANTIER
    )
    autre_projet = Projet.objects.create(
        reference=f"PRJ-{uuid.uuid4().hex[:4].upper()}",
        nom="Chantier Confidentiel B",
        ville="Abidjan",
        statut=StatutProjet.EN_COURS,
        budget_initial_montant=5_000_000_00,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        chef_projet=autre_cp,
    )
    Projet.objects.filter(pk=autre_projet.pk).update(
        cree_le=datetime(2026, 10, 1, 8, 0, tzinfo=ZoneInfo("Africa/Abidjan"))
    )
    autre_projet.refresh_from_db()
    AffectationProjet.objects.create(
        projet=autre_projet,
        utilisateur=autre_cc,
        role_projet=RoleProjet.CHEF_CHANTIER,
        date_debut=date(2026, 10, 1),
        cree_par=autre_cp,
    )
    AffectationProjet.objects.create(
        projet=autre_projet,
        utilisateur=autre_cp,
        role_projet=RoleProjet.CHEF_PROJET,
        date_debut=date(2026, 10, 1),
        cree_par=autre_cp,
    )
    niv_lot_b = NiveauProjet.objects.create(projet=autre_projet, ordre=1, libelle="Lot", alerter=True)
    niv_tache_b = NiveauProjet.objects.create(
        projet=autre_projet, ordre=2, libelle="Tâche", alerter=False
    )
    lot_b = Element.objects.create(
        projet=autre_projet,
        niveau=niv_lot_b,
        code="LOT-B",
        libelle="Lot B",
        mode_execution=ModeExecution.REGIE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        cree_par=autre_cp,
    )
    tache_b = Element.objects.create(
        projet=autre_projet,
        parent=lot_b,
        niveau=niv_tache_b,
        code="B.1",
        libelle="Tâche B",
        mode_mesure=ModeMesure.POURCENTAGE,
        date_debut_prevue=date(2026, 10, 1),
        date_fin_prevue=date(2026, 12, 31),
        cree_par=autre_cp,
    )
    eq_b = EquipeChantier.objects.create(projet=autre_projet, nom="Équipe Secrète")
    MembreEquipeChantier.objects.create(
        equipe=eq_b, personne=c["p1"], date_arrivee=date(2026, 10, 1), cree_par=autre_cp
    )
    AffectationEquipeElement.objects.create(element=tache_b, equipe=eq_b, cree_par=autre_cp)

    # Rendre p1 également membre de eq_inutilisee (affectée à f_qte) sur le chantier 1
    AffectationEquipeElement.objects.get_or_create(
        element=c["f_qte"], equipe=c["eq_inutilisee"], defaults={"cree_par": c["cp"]}
    )
    MembreEquipeChantier.objects.create(
        equipe=c["eq_inutilisee"], personne=c["p1"], date_arrivee=date(2026, 10, 1), cree_par=c["cp"]
    )

    with (
        patch("apps.core.permissions._aujourdhui_chantier", return_value=lundi),
        patch("apps.chantier.services.fonctions._aujourdhui", return_value=lundi),
        patch("apps.chantier.services.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.aujourdhui", return_value=lundi),
        patch("apps.chantier.selectors.journal.meteo_suggeree_journal", return_value=None),
    ):
        # 1) Intra-journal : p1 dans 2 équipes du même rapport -> rejeté en direct
        j1 = creer_journal(projet=c["projet"], utilisateur=c["cc"], jour=lundi, data={})
        with pytest.raises(ValidationError):
            modifier_journal(
                journal=j1,
                utilisateur=c["cc"],
                data={
                    "equipes": [
                        {"equipe_id": str(c["eq_macons"].id), "presents": [str(c["p1"].id)], "heures": 8},
                        {"equipe_id": str(c["eq_inutilisee"].id), "presents": [str(c["p1"].id)], "heures": 8},
                    ]
                },
            )

        # 2) En synchronisation hors ligne, le doublon intra-journal est écarté proprement
        res_sync = synchroniser(
            projet=c["projet"],
            utilisateur=c["cc"],
            saisie={
                "projet_id": str(c["projet"].id),
                "date": lundi.isoformat(),
                "poste": "JOURNEE",
                "heure_debut": "07:30",
                "heure_fin": "17:00",
                "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
                "equipes": [
                    {"equipe_id": str(c["eq_macons"].id), "presents": [str(c["p1"].id)], "heures": 8},
                    {"equipe_id": str(c["eq_inutilisee"].id), "presents": [str(c["p1"].id)], "heures": 8},
                ],
                "lots_travailles": [],
                "activites": [],
                "materiaux": [],
                "livraisons": [],
                "besoins": [],
                "equipements": [],
                "incidents": [],
                "blocages": [],
                "photos": [],
                "pieces_jointes": [],
                "previsions": [],
                "note_redacteur": "Sync hors ligne.",
            },
            soumettre=False,
        )
        assert any(r["section"] == "equipes" for r in res_sync["lignes_refusees"])

        # 3) Autre chantier soumet p1 ce même jour -> conflit inter-journaux RG-01 sur chantier 1
        j_b = creer_journal(projet=autre_projet, utilisateur=autre_cc, jour=lundi, data={})
        soumettre_journal(
            journal=j_b,
            utilisateur=autre_cc,
            data={
                "heure_debut": "07:30",
                "heure_fin": "17:00",
                "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
                "equipes": [{"equipe_id": str(eq_b.id), "presents": [str(c["p1"].id)], "heures": 8}],
                "note_redacteur": "Pointage chantier B.",
            },
        )
        conflits_cc = detecter_conflits_equipes(
            [{"equipe_id": str(c["eq_macons"].id), "presents": [str(c["p1"].id)]}],
            projet=c["projet"],
            jour=lundi,
            poste="JOURNEE",
            auteur=c["cc"],
            utilisateur_lecteur=c["cc"],
        )
        assert len(conflits_cc) == 1
        assert conflits_cc[0]["confidentiel"] is True
        assert conflits_cc[0]["projet_nom"] == ""

        # Soumission sans motif -> refusée ; avec motif >= 10 -> acceptée + AlerteJournal + arbitrage requis
        base_j1 = {
            "heure_debut": "07:30",
            "heure_fin": "17:00",
            "meteo": {"matin": "ENSOLEILLE", "apres_midi": "NUAGEUX", "conditions": "FAVORABLES"},
            "equipes": [{"equipe_id": str(c["eq_macons"].id), "presents": [str(c["p1"].id)], "heures": 8}],
            "note_redacteur": "Pointage équipe maçons sur chantier 1.",
        }
        with pytest.raises(RapportIncomplet):
            soumettre_journal(journal=j1, utilisateur=c["cc"], data=base_j1)

        j1 = soumettre_journal(
            journal=j1,
            utilisateur=c["cc"],
            data={**base_j1, "motif_conflit_equipes": "Temps partagé matin / après-midi validé"},
        )
        assert j1.arbitrage_conflit["requis"] is True
        assert j1.arbitrage_conflit["acquitte"] is False
        assert AlerteJournal.objects.filter(journal=j1, type="CONFLIT_EQUIPE").exists()

        # CT (sans droit chantier.arbitrer_conflits_equipes par défaut) ne peut pas passer outre
        with pytest.raises(PermissionDenied):
            signer_journal(
                journal=j1,
                utilisateur=c["ct"],
                etape="VALIDATION",
                commentaire="Ok",
                arbitrage_conflit="Accord d'arbitrage test",
            )

        # Donner le droit chantier.arbitrer_conflits_equipes au rôle CT puis acquitter
        from rest_framework.test import APIClient

        from apps.accounts.services.authentification import emettre_jetons
        from apps.catalogue.models import CatalogueModule

        mod_chantier = CatalogueModule.objects.get(code="chantier")
        perm_arb = CataloguePermission.objects.get(code="chantier.arbitrer_conflits_equipes")
        rmp_ct = RoleModulePermission.objects.get(
            role=c["ct"].role, module_catalogue=mod_chantier, supprime_le__isnull=True
        )
        rmp_ct.permissions_catalogue.add(perm_arb)
        with pytest.raises(ErreurMetier):
            signer_journal(
                journal=j1,
                utilisateur=c["ct"],
                etape="VALIDATION",
                commentaire="Ok",
                arbitrage_conflit="court",
            )
        j1 = signer_journal(
            journal=j1,
            utilisateur=c["ct"],
            etape="VALIDATION",
            commentaire="Validé après arbitrage",
            arbitrage_conflit="Temps partagé confirmé entre les deux chefs",
        )
        assert j1.arbitrage_conflit["acquitte"] is True
        assert statut_journal(j1) == "VALIDE"

        # Après acquittement, l'approbateur approuve normalement sans re-saisir d'arbitrage
        j1 = signer_journal(
            journal=j1, utilisateur=c["cp"], etape="APPROBATION", commentaire="Approuvé"
        )
        assert statut_journal(j1) == "APPROUVE"

        # Vérification HTTP : endpoint verifier-conflits + preparation?poste=NUIT + hors-ligne
        client_cc = APIClient()
        client_cc.credentials(HTTP_AUTHORIZATION=f"Bearer {emettre_jetons(c['cc'])['access']}")
        resp_verif = client_cc.post(
            "/api/v1/chantier/rapports/verifier-conflits/",
            {
                "projet_id": str(c["projet"].id),
                "date": lundi.isoformat(),
                "poste": "NUIT",
                "equipes": [{"equipe_id": str(c["eq_macons"].id), "presents": [str(c["p1"].id)]}],
            },
            format="json",
        )
        assert resp_verif.status_code == 200
        conflits_http = resp_verif.json()["conflits"]
        assert len(conflits_http) >= 1
        assert all(
            item["confidentiel"] is True and item["projet_nom"] == ""
            for item in conflits_http
            if item["projet_id"] == ""
        )

        resp_prep_nuit = client_cc.get(
            f"/api/v1/chantier/rapports/preparation/?projet={c['projet'].id}&date={lundi.isoformat()}&poste=NUIT"
        )
        assert resp_prep_nuit.status_code == 200
        assert resp_prep_nuit.json()["poste"] == "NUIT"

        resp_hl_nuit = client_cc.get(
            f"/api/v1/chantier/rapports/hors-ligne/?projet={c['projet'].id}&date={lundi.isoformat()}&poste=NUIT"
        )
        assert resp_hl_nuit.status_code == 200
        assert resp_hl_nuit.json()["jours"][0]["poste"] == "NUIT"
