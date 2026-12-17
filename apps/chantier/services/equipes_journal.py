"""Pointage nominatif par équipe, journaliers (Manawas), détection de conflits et règle A3.

- **Les équipes du journal** sont toutes celles affectées aux feuilles du périmètre du rédacteur,
  quel que soit le mode d'exécution, y compris sans membres nominatifs enregistrés (A4).
- **Pointage nominatif unifié** : les présents et retards se cochent équipe par équipe avec les
  heures travaillées ; une même personne ne peut être pointée que dans une équipe par rapport.
- **Journaliers / Manawas** : chaque équipe accepte un renfort de journaliers, et le rapport offre
  un bloc dédié « Journaliers » (hors équipes nominatives), tous deux rattachables aux travaux.
- **Garde-fou travaux ↔ équipes (A3)** : toute feuille ayant progressé ce jour doit désigner au
  moins une équipe active (membre présent ou renfort journaliers, > 0 h) ou les journaliers (> 0 h).
"""

from __future__ import annotations

from datetime import date

from django.db.models import Q
from rest_framework.exceptions import ValidationError

from apps.chantier.models import JournalChantier
from apps.core.droits import est_dg
from apps.core.enums import ModeExecution
from apps.core.permissions import filtrer_queryset_par_affectations
from apps.projets.models import EquipeChantier, MembreEquipeChantier, PersonneMainOeuvre, Projet
from apps.projets.selectors.arbre_api import equipes_par_case
from apps.projets.services.referentiels import (
    libelle_fonction_equipe,
    mode_base,
    table_fonctions_equipe,
    table_modes_execution,
)

__all__ = [
    "controler_equipes",
    "detecter_conflits_equipes",
    "effectif_present",
    "equipes_du_journal",
    "equipes_par_feuille",
    "exiger_equipes",
]


def _commencee(feuille, jour: date) -> bool:
    return feuille.date_debut_prevue is None or feuille.date_debut_prevue <= jour


def equipes_par_feuille(cases) -> dict[str, list[str]]:
    """Pour chaque feuille du journal (`str(pk)`), la liste des `equipe_id` affectées."""
    _directes, effectives = equipes_par_case(cases.arbre)
    resultat: dict[str, list[str]] = {}
    for identifiant, feuille in cases.feuilles.items():
        _porteur, liste = effectives.get(feuille.pk, (None, []))
        resultat[identifiant] = [str(equipe["equipe_id"]) for equipe in liste]
    return resultat


def equipes_du_journal(cases, jour: date) -> list[dict]:
    """Les équipes affectées aux feuilles du journal, avec leurs membres à la date `jour`."""
    _directes, effectives = equipes_par_case(cases.arbre)
    table_modes = table_modes_execution()
    portees: dict[str, dict] = {}
    for identifiant, feuille in cases.feuilles.items():
        _porteur, liste = effectives.get(feuille.pk, (None, []))
        base = mode_base(cases.mode(feuille), table_modes)
        for equipe in liste:
            eid = str(equipe["equipe_id"])
            portee = portees.setdefault(
                eid, {"activites": [], "modes": set(), "modes_du_jour": set()}
            )
            portee["activites"].append(identifiant)
            portee["modes"].add(base)
            if _commencee(feuille, jour) or cases.arbre.commence(feuille):
                portee["modes_du_jour"].add(base)
    if not portees:
        return []
    table_fonctions = table_fonctions_equipe()
    membres: dict[str, list[dict]] = {}
    for membre in (
        MembreEquipeChantier.objects.filter(
            equipe_id__in=portees, date_arrivee__lte=jour, personne__est_actif=True
        )
        .filter(Q(date_depart__isnull=True) | Q(date_depart__gte=jour))
        .select_related("personne")
    ):
        membres.setdefault(str(membre.equipe_id), []).append(
            {
                "personne_id": str(membre.personne_id),
                "nom": membre.personne.nom_complet,
                "fonction": membre.fonction,
                "fonction_libelle": libelle_fonction_equipe(membre.fonction, table_fonctions),
                "est_chef": membre.est_chef,
            }
        )
    equipes = []
    for equipe in EquipeChantier.objects.filter(pk__in=portees).select_related(
        "entreprise_partenaire"
    ):
        identifiant = str(equipe.pk)
        portee, liste = portees[identifiant], membres.get(identifiant, [])
        equipes.append(
            {
                "equipe_id": identifiant,
                "nom": equipe.nom,
                "nature": equipe.nature,
                "entreprise": equipe.entreprise_partenaire.raison_sociale
                if equipe.entreprise_partenaire
                else "",
                "corps_etat": equipe.corps_etat,
                "activites": portee["activites"],
                # Toute équipe affectée (même sans membre nominatif) reste pointable (Manawas A4).
                "presence": True,
                "attendue": bool(portee["modes_du_jour"]),
                "qualite": (
                    bool(liste) and ModeExecution.SOUS_TRAITANCE_STRUCTUREE in portee["modes"]
                ),
                "membres": liste,
            }
        )
    return equipes


def controler_equipes(saisie: dict, equipes: list[dict], refuser=None) -> None:
    """Valide le pointage des équipes, l'unicité intra-journal et le rattachement aux travaux."""

    def ecarter(section: str, ligne: dict, motif: str) -> None:
        if refuser is None:
            raise ValidationError({section: motif})
        refuser(section, ligne, motif)

    par_id = {e["equipe_id"]: e for e in equipes}
    gardees, presents_par_equipe = [], {}
    personnes_pointees: dict[str, str] = {}

    for ligne in saisie.get("equipes", []):
        eid = str(ligne["equipe_id"])
        ligne["equipe_id"] = eid
        equipe = par_id.get(eid)
        if equipe is None or eid in presents_par_equipe:
            ecarter(
                "equipes",
                ligne,
                "Équipe extérieure au journal ou dupliquée.",
            )
            continue
        membres = {m["personne_id"] for m in equipe["membres"]}
        presents_str = [str(p) for p in ligne.get("presents", [])]
        retards_str = [str(p) for p in ligne.get("retards", [])]
        partis = [p for p in presents_str if p not in membres]
        if partis and refuser is None:
            raise ValidationError(
                {"equipes": f"{equipe['nom']} : un présent n'est pas membre de l'équipe ce jour."}
            )
        for personne in partis:
            refuser(
                "equipes",
                {"equipe_id": eid, "personne_id": personne},
                f"{equipe['nom']} : cette personne n'est plus membre de l'équipe ce jour.",
            )

        presents_valides: list[str] = []
        for personne in presents_str:
            if personne not in membres:
                continue
            if personne in personnes_pointees:
                motif = (
                    f"{equipe['nom']} : une même personne ne peut être pointée que dans une "
                    f"seule équipe par rapport (déjà pointée dans {personnes_pointees[personne]})."
                )
                if refuser is None:
                    raise ValidationError({"equipes": motif})
                refuser("equipes", {"equipe_id": eid, "personne_id": personne}, motif)
                continue
            personnes_pointees[personne] = equipe["nom"]
            presents_valides.append(personne)

        ligne["presents"] = presents_valides
        presents_set = set(presents_valides)
        ligne["retards"] = [p for p in retards_str if p in membres and p in presents_set]
        if ligne.get("nombre_manawas") is not None:
            ligne["manawas_presents"] = True
        else:
            ligne["manawas_presents"] = bool(ligne.get("manawas_presents"))
        gardees.append(ligne)
        presents_par_equipe[eid] = presents_set
    saisie["equipes"] = gardees

    for ligne in saisie.get("activites", []):
        act_id = str(ligne["activite_id"])
        equipes_valides = []
        for eid_brut in ligne.get("equipe_ids", []):
            eid = str(eid_brut)
            equipe = par_id.get(eid)
            if equipe is None or act_id not in equipe["activites"]:
                ecarter(
                    "activites",
                    {"activite_id": act_id, "equipe_id": eid},
                    "Cette équipe n'est pas affectée à cette tâche.",
                )
                continue
            if eid not in equipes_valides:
                equipes_valides.append(eid)
        ligne["equipe_ids"] = equipes_valides
        ligne["journaliers_affectes"] = bool(ligne.get("journaliers_affectes"))


def detecter_conflits_equipes(
    equipes_saisies: list[dict],
    *,
    projet,
    jour: date,
    poste: str = "JOURNEE",
    auteur=None,
    rapport_exclu_id=None,
    utilisateur_lecteur=None,
) -> list[dict]:
    """Détecte les pointages simultanés inter-journaux ou en double poste (Jour/Nuit) ce jour."""
    par_personne: dict[str, list[str]] = {}
    for ligne in equipes_saisies or []:
        eid = str(ligne.get("equipe_id") or "")
        for pid in ligne.get("presents", []):
            par_personne.setdefault(str(pid), []).append(eid)
    if not par_personne:
        return []

    qs = (
        JournalChantier.objects.filter(
            rapport__date_rapport=jour,
            rapport__supprime_le__isnull=True,
        )
        .exclude(rapport__statut="REJETE")
        .select_related("rapport", "rapport__projet", "rapport__auteur")
    )
    if rapport_exclu_id:
        qs = qs.exclude(rapport_id=rapport_exclu_id)
    elif auteur is not None:
        qs = qs.exclude(
            rapport__projet=projet, rapport__auteur=auteur, rapport__poste=poste
        )

    if auteur is not None:
        qs = qs.filter(~Q(rapport__statut="BROUILLON") | Q(rapport__auteur=auteur))
    else:
        qs = qs.exclude(rapport__statut="BROUILLON")

    personnes_ids = set(par_personne.keys())
    collisions: list[tuple[str, JournalChantier, str]] = []
    equipes_ids_autres: set[str] = set()

    for autre in qs:
        for eq in (autre.saisie or {}).get("equipes", []):
            eid_autre = str(eq.get("equipe_id") or "")
            for pid in eq.get("presents", []):
                pid_str = str(pid)
                if pid_str in personnes_ids:
                    collisions.append((pid_str, autre, eid_autre))
                    if eid_autre:
                        equipes_ids_autres.add(eid_autre)

    if not collisions:
        return []

    noms_personnes = {
        str(pk): f"{prenom} {nom}".strip()
        for pk, prenom, nom in PersonneMainOeuvre.objects.filter(
            pk__in={c[0] for c in collisions}
        ).values_list("pk", "prenom", "nom")
    }
    noms_equipes = {
        str(pk): nom
        for pk, nom in EquipeChantier.objects.filter(
            pk__in=equipes_ids_autres | {eid for eids in par_personne.values() for eid in eids}
        ).values_list("pk", "nom")
    }

    lecteur = utilisateur_lecteur or auteur
    peut_tout_lire = lecteur is not None and (
        getattr(lecteur, "is_superuser", False) or est_dg(lecteur)
    )
    if lecteur is not None and not peut_tout_lire:
        projets_visibles_ids = {
            str(pk)
            for pk in filtrer_queryset_par_affectations(
                Projet.objects.all(), lecteur
            ).values_list("pk", flat=True)
        }
    else:
        projets_visibles_ids = None

    conflits: list[dict] = []
    vus: set[tuple[str, str]] = set()
    for pid, autre_journal, eid_autre in collisions:
        autre_rapport = autre_journal.rapport
        cle = (pid, str(autre_rapport.id))
        if cle in vus:
            continue
        vus.add(cle)
        meme_projet = str(autre_rapport.projet_id) == str(projet.pk)
        poste_autre = getattr(autre_rapport, "poste", "JOURNEE") or "JOURNEE"
        type_conflit = (
            "DOUBLE_POSTE" if meme_projet and poste_autre != poste else "INTER_JOURNAUX"
        )
        autorise = (
            peut_tout_lire
            or projets_visibles_ids is None
            or str(autre_rapport.projet_id) in projets_visibles_ids
        )
        conflits.append(
            {
                "personne_id": pid,
                "personne_nom": noms_personnes.get(pid, ""),
                "type": type_conflit,
                "poste": poste_autre,
                "rapport_id": str(autre_rapport.id) if autorise else None,
                "projet_id": str(autre_rapport.projet_id) if autorise else None,
                "projet_nom": autre_rapport.projet.nom if autorise else "",
                "equipe_autre_nom": noms_equipes.get(eid_autre, "") if autorise else "",
                "confidentiel": not autorise,
            }
        )
    return conflits


def exiger_equipes(
    saisie: dict,
    equipes: list[dict],
    lignes_ayant_avance: list[tuple[dict, str]],
    exiger,
) -> None:
    """À la soumission : valide équipes + bloc Journaliers et applique le garde-fou A3."""
    par_id = {e["equipe_id"]: e for e in equipes}
    pointages = {str(ligne["equipe_id"]): ligne for ligne in saisie.get("equipes", [])}

    for eid, ligne in pointages.items():
        equipe = par_id.get(eid)
        if equipe is None:
            continue
        presents = ligne.get("presents", [])
        retards = ligne.get("retards", [])
        manawas = bool(ligne.get("manawas_presents")) or ligne.get("nombre_manawas") is not None
        active = bool(presents) or manawas

        if active:
            exiger(
                (ligne.get("heures") or 0) > 0,
                "equipes",
                f"{equipe['nom']} : les heures travaillées (> 0) de l'équipe sont requises.",
            )
            if presents:
                exiger(
                    not equipe["qualite"] or bool(ligne.get("qualite")),
                    "equipes",
                    f"{equipe['nom']} : l'appréciation de conformité est requise.",
                )
            manquants = len(equipe["membres"]) - len(presents)
            if equipe["membres"] and (manquants > 0 or retards) and bool(presents):
                exiger(
                    bool((ligne.get("observation") or "").strip()),
                    "equipes",
                    f"{equipe['nom']} : une absence ou un retard exige un motif en observation.",
                )
        elif retards:
            exiger(False, "equipes", f"{equipe['nom']} : un retard suppose un membre présent.")

    journaliers = saisie.get("journaliers") or {}
    journaliers_actifs = bool(journaliers.get("actifs")) or journaliers.get("nombre") is not None
    if journaliers_actifs:
        exiger(
            (journaliers.get("heures") or 0) > 0,
            "equipes",
            "Journaliers : les heures travaillées (> 0) sont requises.",
        )

    for ligne_act, libelle in lignes_ayant_avance:
        equipe_ids = [str(e) for e in ligne_act.get("equipe_ids", [])]
        avec_journaliers = bool(ligne_act.get("journaliers_affectes"))
        exiger(
            bool(equipe_ids) or avec_journaliers,
            "activites",
            f"{libelle} : rattacher au moins une équipe affectée ou les journaliers.",
        )
        equipe_active = any(
            (
                bool(pointages.get(eid, {}).get("presents"))
                or bool(pointages.get(eid, {}).get("manawas_presents"))
                or pointages.get(eid, {}).get("nombre_manawas") is not None
            )
            and (pointages.get(eid, {}).get("heures") or 0) > 0
            for eid in equipe_ids
        )
        journaliers_valides = (
            avec_journaliers and journaliers_actifs and (journaliers.get("heures") or 0) > 0
        )
        if equipe_ids or avec_journaliers:
            exiger(
                equipe_active or journaliers_valides,
                "activites",
                f"{libelle} : au moins un intervenant rattaché doit compter des heures (> 0 h).",
            )


def effectif_present(saisie: dict) -> int:
    """Les présents du jour : personnes uniques cochées + journaliers chiffrés (+ historique)."""
    categories = sum(ligne.get("presents") or 0 for ligne in saisie.get("effectifs", []))
    personnes = {str(p) for ligne in saisie.get("equipes", []) for p in ligne.get("presents", [])}
    manawas_equipes = sum(
        int(ligne["nombre_manawas"])
        for ligne in saisie.get("equipes", [])
        if ligne.get("nombre_manawas")
    )
    journaliers = saisie.get("journaliers") or {}
    nb_journaliers = int(journaliers["nombre"]) if journaliers.get("nombre") else 0
    return categories + len(personnes) + manawas_equipes + nb_journaliers
