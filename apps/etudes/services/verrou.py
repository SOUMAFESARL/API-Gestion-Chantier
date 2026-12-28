"""Services d'évaluation et d'application du verrou d'études sur marché public (A2)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from apps.core.enums import (
    NatureElement,
    NatureProjet,
    PorteeVerrouEtude,
    StatutDossierEtude,
)
from apps.core.exceptions import ErreurMetier
from apps.etudes.models import DossierEtude
from apps.projets.models import Dependance
from apps.projets.selectors.arbre import charger_arbre

__all__ = [
    "STATUTS_ETUDE_VALIDES",
    "VerrouEtudesMarchePublic",
    "elements_travaux_bloques_par_dossier",
    "elements_travaux_couverts_par_dossier",
    "est_dossier_bloquant",
    "evaluer_verrou_etudes_projet",
    "verifier_verrou_travaux_pour_element",
    "verifier_verrou_travaux_pour_journal",
]

STATUTS_ETUDE_VALIDES: frozenset[str] = frozenset(
    {StatutDossierEtude.VALIDEE_BPE, StatutDossierEtude.FOURNIE_MOA}
)


class VerrouEtudesMarchePublic(ErreurMetier):
    """Démarrage ou saisie travaux refusée sur marché public faute de visa BPE ou dérogation."""

    status_code = 409
    code_metier = "verrou_etudes_marche_public"
    default_code = "verrou_etudes_marche_public"
    default_detail = (
        "Ce chantier est un marché public : des dossiers d'études techniques doivent "
        "être validés « Bon pour exécution » ou couverts par une dérogation Direction "
        "avant de saisir ces travaux."
    )


def _derogations_actives_du_dossier(dossier: DossierEtude) -> list:
    pref = getattr(dossier, "_derogations_actives_cache", None)
    if pref is not None:
        return pref
    return list(
        dossier.derogations.filter(est_active=True).select_related(
            "accorde_par", "accord_moa_document"
        )
    )


def est_dossier_bloquant(dossier: DossierEtude) -> bool:
    """True ssi marché public, statut non BPE/MOA et aucune dérogation active."""
    if getattr(dossier.projet, "nature_projet", None) != NatureProjet.PUBLIC:
        return False
    if dossier.statut in STATUTS_ETUDE_VALIDES:
        return False
    return len(_derogations_actives_du_dossier(dossier)) == 0


def _feuilles_travaux_sous(element, arbre) -> set[UUID]:
    if not element.est_actif:
        return set()
    if arbre.est_feuille(element):
        return {element.pk} if element.nature == NatureElement.TRAVAUX else set()
    resultat: set[UUID] = set()
    for desc in arbre.descendants(element):
        if desc.est_actif and arbre.est_feuille(desc) and desc.nature == NatureElement.TRAVAUX:
            resultat.add(desc.pk)
    return resultat


def elements_travaux_couverts_par_dossier(
    dossier: DossierEtude,
    arbre=None,
    *,
    dependances_par_pred: dict[UUID, list[UUID]] | None = None,
) -> set[UUID]:
    """Identifie les feuilles `TRAVAUX` ciblées par un dossier d'étude (indépendamment du statut).

    - Portée `GLOBALE` : toutes les feuilles actives de nature `TRAVAUX`.
    - Portée `CIBLEE` :
      1. les éléments/lots travaux ciblés explicitement (`elements_travaux_verrouilles`) ;
      2. les tâches `TRAVAUX` successeuses des tâches `ETUDE` liées via `Dependance` ;
      3. à défaut (aucun ciblage explicite ni dépendance travaux), les tâches `TRAVAUX`
         du même lot parent que les tâches `ETUDE` liées.
    """
    if arbre is None:
        arbre = charger_arbre(dossier.projet, actifs_seulement=True)

    if dossier.portee_verrou == PorteeVerrouEtude.GLOBALE:
        return {
            e.pk for e in arbre.feuilles() if e.est_actif and e.nature == NatureElement.TRAVAUX
        }

    bloques_explicites: set[UUID] = set()
    for cible in dossier.elements_travaux_verrouilles.all():
        if cible.supprime_le is not None or not cible.est_actif:
            continue
        noeud = arbre.par_id.get(cible.pk)
        if noeud is not None:
            bloques_explicites |= _feuilles_travaux_sous(noeud, arbre)

    etudes_liees = [e for e in dossier.elements.all() if e.supprime_le is None and e.est_actif]
    bloques_dependances: set[UUID] = set()
    if etudes_liees:
        # Propagation parent -> descendants : un dossier lié à un parent Étude couvre aussi
        # les dépendances posées sur ses sous-études.
        etude_ids: set[UUID] = set()
        for el in etudes_liees:
            etude_ids.add(el.pk)
            noeud = arbre.par_id.get(el.pk)
            if noeud is not None and not arbre.est_feuille(noeud):
                for desc in arbre.descendants(noeud):
                    if desc.est_actif and desc.nature == NatureElement.ETUDE:
                        etude_ids.add(desc.pk)
        if dependances_par_pred is None:
            deps = Dependance.objects.filter(
                projet=dossier.projet,
                predecesseur_id__in=etude_ids,
            ).values_list("predecesseur_id", "successeur_id")
            dependances_par_pred = {}
            for pred_id, succ_id in deps:
                dependances_par_pred.setdefault(pred_id, []).append(succ_id)

        for etude_id in etude_ids:
            for succ_id in dependances_par_pred.get(etude_id, ()):
                succ = arbre.par_id.get(succ_id)
                if succ is not None:
                    bloques_dependances |= _feuilles_travaux_sous(succ, arbre)

    cibles_directes = bloques_explicites | bloques_dependances
    if cibles_directes:
        return cibles_directes

    bloques_parent: set[UUID] = set()
    for el in etudes_liees:
        noeud = arbre.par_id.get(el.pk)
        if noeud is not None and noeud.parent_id is not None:
            parent = arbre.par_id.get(noeud.parent_id)
            if parent is not None:
                bloques_parent |= _feuilles_travaux_sous(parent, arbre)
    return bloques_parent


def elements_travaux_bloques_par_dossier(
    dossier: DossierEtude,
    arbre=None,
    *,
    dependances_par_pred: dict[UUID, list[UUID]] | None = None,
) -> set[UUID]:
    """Identifie les feuilles `TRAVAUX` effectivement bloquées par un dossier d'étude."""
    if not est_dossier_bloquant(dossier):
        return set()
    return elements_travaux_couverts_par_dossier(
        dossier,
        arbre=arbre,
        dependances_par_pred=dependances_par_pred,
    )


def evaluer_verrou_etudes_projet(projet, arbre=None) -> dict[str, Any]:
    """Synthétise l'état du verrou d'études et des dérogations actives pour un projet."""
    est_public = getattr(projet, "nature_projet", None) == NatureProjet.PUBLIC
    dossiers = list(
        DossierEtude.objects.filter(projet=projet)
        .select_related("projet")
        .prefetch_related(
            "elements",
            "elements_travaux_verrouilles",
            "derogations__accorde_par",
            "derogations__accord_moa_document",
        )
    )
    if arbre is None:
        arbre = charger_arbre(projet, actifs_seulement=True)

    # Précharger les dépendances une seule fois (zéro N+1).
    dependances_par_pred: dict[UUID, list[UUID]] = {}
    if est_public and dossiers:
        tous_etudes_ids = {
            e.pk
            for d in dossiers
            for e in d.elements.all()
            if e.supprime_le is None and e.est_actif
        }
        if tous_etudes_ids:
            deps = Dependance.objects.filter(
                projet=projet,
                predecesseur_id__in=tous_etudes_ids,
            ).values_list("predecesseur_id", "successeur_id")
            for pred_id, succ_id in deps:
                dependances_par_pred.setdefault(pred_id, []).append(succ_id)

    bloque_global = False
    elements_bloques_ids: set[UUID] = set()
    dossiers_bloquants: list[dict[str, Any]] = []
    derogations_actives: list[dict[str, Any]] = []

    for dossier in dossiers:
        actives = [
            der for der in dossier.derogations.all() if der.est_active and der.supprime_le is None
        ]
        dossier._derogations_actives_cache = actives
        for der in actives:
            auteur = der.accorde_par
            auteur_nom = f"{auteur.prenom} {auteur.nom}".strip() or auteur.email if auteur else ""
            derogations_actives.append(
                {
                    "id": str(der.pk),
                    "dossier_id": str(dossier.pk),
                    "dossier_reference": dossier.reference,
                    "dossier_titre": dossier.titre,
                    "motif": der.motif,
                    "accord_moa_document_id": str(der.accord_moa_document_id),
                    "accorde_par_nom": auteur_nom,
                    "accorde_le": der.accorde_le.isoformat() if der.accorde_le else None,
                }
            )
        if not est_public or not est_dossier_bloquant(dossier):
            continue
        bloques_dossier = elements_travaux_bloques_par_dossier(
            dossier, arbre=arbre, dependances_par_pred=dependances_par_pred
        )
        if dossier.portee_verrou == PorteeVerrouEtude.GLOBALE:
            bloque_global = True
        elements_bloques_ids |= bloques_dossier
        dossiers_bloquants.append(
            {
                "id": str(dossier.pk),
                "reference": dossier.reference,
                "titre": dossier.titre,
                "statut": dossier.statut,
                "etape_courante": dossier.etape_courante,
                "portee_verrou": dossier.portee_verrou,
                "elements_bloques_ids": sorted(str(eid) for eid in bloques_dossier),
            }
        )

    return {
        "est_marche_public": est_public,
        "bloque_global": bloque_global,
        "elements_bloques_ids": sorted(str(eid) for eid in elements_bloques_ids),
        "dossiers_bloquants": dossiers_bloquants,
        "demarre_sous_derogation": len(derogations_actives) > 0,
        "derogations_actives": derogations_actives,
    }


def verifier_verrou_travaux_pour_journal(projet, activites_ids) -> None:
    """Bloque la saisie/soumission de travaux sur marché public sans visa BPE ni dérogation."""
    if getattr(projet, "nature_projet", None) != NatureProjet.PUBLIC:
        return
    evaluation = evaluer_verrou_etudes_projet(projet)
    if not evaluation["dossiers_bloquants"]:
        return

    ids_saisis = {str(aid) for aid in (activites_ids or []) if aid}
    if evaluation["bloque_global"]:
        refs = ", ".join(d["reference"] for d in evaluation["dossiers_bloquants"])
        raise VerrouEtudesMarchePublic(
            "Ce marché public est verrouillé tant que les dossiers d'études suivants "
            "ne sont pas validés « Bon pour exécution » ou couverts par une dérogation "
            f"Direction : {refs}.",
            details={"dossiers_bloquants": evaluation["dossiers_bloquants"]},
        )

    bloques = set(evaluation["elements_bloques_ids"])
    en_conflit = ids_saisis & bloques
    if en_conflit:
        dossiers_concernes = [
            d
            for d in evaluation["dossiers_bloquants"]
            if set(d["elements_bloques_ids"]) & en_conflit
        ]
        refs = ", ".join(d["reference"] for d in dossiers_concernes)
        raise VerrouEtudesMarchePublic(
            f"Certaines tâches de travaux sélectionnées sont verrouillées sur ce marché public "
            f"en attente du visa « Bon pour exécution » ({refs}) ou d'une dérogation Direction.",
            details={
                "elements_bloques_ids": sorted(en_conflit),
                "dossiers_bloquants": dossiers_concernes,
            },
        )


def verifier_verrou_travaux_pour_element(element) -> None:
    """Applique le verrou marché public sur la mesure directe ou clôture manuelle d'une tâche
    de travaux depuis le découpage (les tâches d'étude restent toujours mesurables)."""
    if getattr(element, "nature", None) != NatureElement.TRAVAUX:
        return
    verifier_verrou_travaux_pour_journal(element.projet, [element.pk])
