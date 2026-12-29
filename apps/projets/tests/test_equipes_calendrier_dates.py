"""Tests Lot 2.1 & 2.2 : équipes (feuilles/copie), dates révisables, fériés multi-pays, rotations."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.core.enums import RoleGlobal, StatutProjet, StatutUtilisateur
from apps.core.exceptions import ErreurMetier
from apps.projets.models import (
    AffectationEquipeElement,
    CalendrierProjet,
    CycleRotationEquipe,
    Element,
    EquipeChantier,
    HistoriqueDate,
    NiveauProjet,
    PersonneMainOeuvre,
    Projet,
)
from apps.projets.services.calendrier_ouvre import (
    calendrier_entreprise,
    calendrier_equipe,
    calendrier_projet,
)
from apps.projets.services.equipes import affecter_equipe, ajouter_membre, copier_equipe
from apps.projets.services.reprogrammation import reprogrammer_date_instance


def _creer_dg(email: str = "dg-wave2@demo.ci"):
    from apps.accounts.models import Role, Utilisateur

    role = Role.objects.filter(code="DG").first()
    return Utilisateur.objects.create_user(
        email=email,
        password="TestPassword123!",
        prenom="Directeur",
        nom="Wave2",
        role=role,
        role_global=RoleGlobal.DIRECTEUR_GENERAL,
        statut=StatutUtilisateur.ACTIF,
    )


def _creer_projet_avec_arbre(dg, ref: str, statut: str = StatutProjet.EN_ATTENTE):
    aujourdhui = date.today()
    projet = Projet.objects.create(
        nom=f"Projet {ref}",
        reference=ref,
        statut=statut,
        date_debut_prevue=aujourdhui + timedelta(days=5),
        date_fin_prevue=aujourdhui + timedelta(days=90),
        date_debut_baseline=aujourdhui + timedelta(days=5),
        date_fin_baseline=aujourdhui + timedelta(days=90),
        chef_projet=dg,
    )
    n1 = NiveauProjet.objects.create(projet=projet, ordre=1, libelle="Lot")
    n2 = NiveauProjet.objects.create(projet=projet, ordre=2, libelle="Tâche")
    lot = Element.objects.create(
        projet=projet, niveau=n1, libelle="Gros œuvre", nature="TRAVAUX", est_actif=True
    )
    tache_travaux = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=n2,
        libelle="Béton fondations",
        nature="TRAVAUX",
        est_actif=True,
    )
    tache_etude = Element.objects.create(
        projet=projet,
        parent=lot,
        niveau=n2,
        libelle="Plans coffrage",
        nature="ETUDE",
        est_actif=True,
    )
    return projet, lot, tache_travaux, tache_etude


@pytest.mark.django_db
def test_affectation_equipe_feuilles_travaux_uniquement_et_transfert(entreprise_demo):
    dg = _creer_dg("dg-eq-leaf@demo.ci")
    projet, lot, tache_travaux, tache_etude = _creer_projet_avec_arbre(dg, "PRJ-EQ-01")
    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Béton")

    # Refus sur un parent
    with pytest.raises(ErreurMetier):
        affecter_equipe(equipe, lot, createur=dg)

    # Refus sur une tâche d'étude
    with pytest.raises(ErreurMetier):
        affecter_equipe(equipe, tache_etude, createur=dg)

    # OK sur une feuille active de travaux
    aff, _ = affecter_equipe(equipe, tache_travaux, createur=dg)
    assert aff.element_id == tache_travaux.pk

    # Ajout d'un enfant sous tache_travaux -> transfert automatique
    from apps.projets.services.arbre import ajouter_element

    sous_tache = ajouter_element(
        projet, parent=tache_travaux, libelle="Coulage semelles", auteur=dg
    )
    assert not AffectationEquipeElement.objects.filter(
        equipe=equipe, element=tache_travaux
    ).exists()
    assert AffectationEquipeElement.objects.filter(equipe=equipe, element=sous_tache).exists()


@pytest.mark.django_db
def test_copier_equipe_inter_chantiers_avec_avertissement_doublon(entreprise_demo):
    dg = _creer_dg("dg-eq-copy@demo.ci")
    p1, _lot1, t1, _e1 = _creer_projet_avec_arbre(dg, "PRJ-SRC-01")
    p2, _lot2, _t2, _e2 = _creer_projet_avec_arbre(dg, "PRJ-DST-01")

    equipe_src = EquipeChantier.objects.create(
        projet=p1, nom="Maçonnerie A", corps_etat="Gros œuvre"
    )
    ouvrier = PersonneMainOeuvre.objects.create(nom="Koné", prenom="Moussa")
    ajouter_membre(equipe_src, personne=ouvrier, est_chef=True, createur=dg)
    affecter_equipe(equipe_src, t1, createur=dg)

    # Collision de nom volontaire via une équipe existante sur p2
    EquipeChantier.objects.create(projet=p2, nom="Maçonnerie A")
    copie, avertissements = copier_equipe(p2, equipe_src, copier_membres=True, createur=dg)

    assert copie.nom == "Maçonnerie A (copie)"
    assert copie.membres.count() == 1
    assert copie.affectations_elements.count() == 0
    assert any(a["code"] == "DEUX_EQUIPES_MEME_JOUR" for a in avertissements)


@pytest.mark.django_db
def test_revision_dates_avant_et_apres_demarrage(entreprise_demo):
    dg = _creer_dg("dg-dates-rev@demo.ci")
    projet, _lot, _t, _e = _creer_projet_avec_arbre(dg, "PRJ-DAT-01", StatutProjet.EN_ATTENTE)

    # Avant démarrage : motif vide + recalage baseline v0
    nouv_fin_1 = projet.date_fin_prevue + timedelta(days=10)
    res1 = reprogrammer_date_instance(
        projet,
        nouvelle_date_fin=nouv_fin_1,
        motif_id=None,
        justification="",
        auteur=dg,
    )
    assert res1["date_fin_baseline"] == nouv_fin_1
    assert res1["jours_derive_baseline"] == 0

    # Passage en EN_COURS : baseline v0 figée + justification courte (<30 car.) acceptée
    projet.statut = StatutProjet.EN_COURS
    projet.date_debut_reelle = date.today()
    projet.save(update_fields=["statut", "date_debut_reelle", "modifie_le"])
    baseline_figee = projet.date_fin_baseline

    nouv_fin_2 = projet.date_fin_prevue + timedelta(days=15)
    res2 = reprogrammer_date_instance(
        projet,
        nouvelle_date_fin=nouv_fin_2,
        motif_id=None,
        justification="Ajustement court",
        auteur=dg,
    )
    assert res2["date_fin_baseline"] == baseline_figee
    assert res2["jours_derive_baseline"] == 15
    assert HistoriqueDate.objects.filter(projet=projet, justification="Ajustement court").exists()


@pytest.mark.django_db
def test_feries_multi_pays_et_rotation_equipe_nuit(entreprise_demo):
    # Entreprise en Côte d'Ivoire (CI) -> 7 août férié, 4 avril non férié
    entreprise_demo.pays = "CI"
    entreprise_demo.save(update_fields=["pays"])
    cal_ci = calendrier_entreprise(date(2026, 4, 1), date(2026, 8, 31))
    assert date(2026, 8, 7) in cal_ci.feries
    assert date(2026, 4, 4) not in cal_ci.feries

    # Entreprise au Sénégal (SN) -> 4 avril férié, 7 août non férié
    entreprise_demo.pays = "SN"
    entreprise_demo.save(update_fields=["pays"])
    cal_sn = calendrier_entreprise(date(2026, 4, 1), date(2026, 8, 31))
    assert date(2026, 4, 4) in cal_sn.feries
    assert date(2026, 8, 7) not in cal_sn.feries

    # Calendrier projet + rotation équipe 4ON / 2OFF en poste de nuit
    dg = _creer_dg("dg-cal-rot@demo.ci")
    projet, _lot, _t, _e = _creer_projet_avec_arbre(dg, "PRJ-ROT-01")
    CalendrierProjet.objects.create(
        projet=projet,
        herite_entreprise=False,
        lundi=True,
        mardi=True,
        mercredi=True,
        jeudi=True,
        vendredi=True,
        samedi=True,
        dimanche=False,
        exceptions_locales=[{"date": "2026-06-15", "ouvre": False, "motif": "Arrêt local"}],
    )
    cal_p = calendrier_projet(projet, date(2026, 6, 1), date(2026, 6, 30))
    assert cal_p.est_ouvre(date(2026, 6, 13)) is True  # samedi travaillé
    assert cal_p.est_ouvre(date(2026, 6, 15)) is False  # exception locale

    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe Nuit")
    rot = CycleRotationEquipe.objects.create(
        equipe=equipe,
        actif=True,
        poste_travail="NUIT",
        heure_debut="22:00",
        heure_fin="06:00",
        chevauche_minuit=True,
        jours_on=4,
        jours_off=2,
        date_reference=date(2026, 6, 1),
    )
    assert rot.est_en_poste(date(2026, 6, 1)) is True
    assert rot.est_en_poste(date(2026, 6, 4)) is True
    assert rot.est_en_poste(date(2026, 6, 5)) is False
    cal_e = calendrier_equipe(equipe, date(2026, 6, 1), date(2026, 6, 10))
    assert cal_e.est_ouvre(date(2026, 6, 5)) is False


@pytest.mark.django_db
def test_validation_postes_rotations_et_courbe_calendrier_projet(entreprise_demo):
    from apps.projets.serializers.calendrier import (
        CalendrierProjetUpdateSerializer,
        CycleRotationEquipeUpdateSerializer,
    )
    from apps.projets.services.courbe import courbe

    dg = _creer_dg("dg-cal-val@demo.ci")
    projet, _lot, _t, _e = _creer_projet_avec_arbre(dg, "PRJ-CAL-VAL-01")
    equipe = EquipeChantier.objects.create(projet=projet, nom="Équipe 3x8")

    # 1) Liste vide de postes refusée (ErreurMetier)
    ser_vide = CalendrierProjetUpdateSerializer(data={"postes_travail": []})
    with pytest.raises(ErreurMetier):
        ser_vide.is_valid(raise_exception=True)

    # 2) Codes dupliqués refusés
    ser_dup = CalendrierProjetUpdateSerializer(
        data={
            "postes_travail": [
                {"code": "MATIN", "libelle": "Matin 1", "debut": "06:00", "fin": "14:00"},
                {"code": "MATIN", "libelle": "Matin 2", "debut": "14:00", "fin": "22:00"},
            ]
        }
    )
    with pytest.raises(ErreurMetier):
        ser_dup.is_valid(raise_exception=True)

    # 3) Changement de régime 3X8 sans postes => génération automatique + mapping poste_journal
    ser_3x8 = CalendrierProjetUpdateSerializer(data={"regime_rotation": "3X8"})
    assert ser_3x8.is_valid(raise_exception=True)
    assert len(ser_3x8.validated_data["postes_travail"]) == 3

    cal_proj = CalendrierProjet.objects.create(
        projet=projet,
        herite_entreprise=False,
        lundi=True,
        mardi=True,
        mercredi=True,
        jeudi=True,
        vendredi=True,
        samedi=True,
        dimanche=False,
        regime_rotation="3X8",
        postes_travail=ser_3x8.validated_data["postes_travail"],
    )
    postes = cal_proj.postes_normalises()
    assert [p["poste_journal"] for p in postes] == ["MATIN", "SOIR", "NUIT"]
    # Horaires par poste demandé (NUIT renvoie 22:00 -> 06:00, pas 06:00 -> 14:00)
    horaires_nuit = cal_proj.horaires_du_jour(date(2026, 6, 1), poste_journal="NUIT")
    assert horaires_nuit["heure_debut"] == "22:00"
    assert horaires_nuit["heure_fin"] == "06:00"
    assert horaires_nuit["chevauche_minuit"] is True

    # 4) Cycle de rotation actif avec jours OFF sans date_reference => refus explicite
    ser_rot_ko = CycleRotationEquipeUpdateSerializer(
        data={
            "actif": True,
            "poste_travail": "NUIT",
            "heure_debut": "22:00",
            "heure_fin": "06:00",
            "jours_on": 5,
            "jours_off": 2,
            "date_reference": None,
        }
    )
    with pytest.raises(ErreurMetier):
        ser_rot_ko.is_valid(raise_exception=True)

    ser_rot_ok = CycleRotationEquipeUpdateSerializer(
        data={
            "actif": True,
            "poste_travail": "NUIT",
            "heure_debut": "22:00",
            "heure_fin": "06:00",
            "jours_on": 5,
            "jours_off": 2,
            "date_reference": "2026-06-01",
        }
    )
    assert ser_rot_ok.is_valid(raise_exception=True)
    assert ser_rot_ok.validated_data["chevauche_minuit"] is True

    # 5) Courbe en S compte les samedis travaillés du CalendrierProjet (6 jours/semaine)
    projet.date_debut_prevue = date(2026, 6, 1)  # lundi
    projet.date_fin_prevue = date(2026, 6, 7)    # dimanche
    projet.save(update_fields=["date_debut_prevue", "date_fin_prevue"])
    res_courbe = courbe(projet, aujourdhui=date(2026, 6, 6))
    # Lundi 1 -> Samedi 6 inclus = 6 jours ouvrés sur le chantier (au lieu de 5 pour l'entreprise)
    assert res_courbe["jours_ouvres_totaux"] == 6
    assert res_courbe["jours_ouvres_ecoules"] == 6
    assert equipe.pk is not None
