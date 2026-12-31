"""Les gestes de modification de l'arbre d'un projet (décisions v1.2, §2, §10 et §12).

Le tableau sert à créer ; **la modification passe par des gestes explicites**, parce que changer
une cellule serait ambigu (renommer ou déplacer ?) : ajouter, renommer, déplacer, détailler,
insérer un niveau, désactiver, suspendre, clôturer.

**Règles de l'arbre**, vérifiées à chaque geste :

| #   | Règle                                                                            |
| A-1 | Un enfant est au niveau de son parent (récursion) ou au niveau suivant           |
| A-2 | Les enfants d'une case sont tous du même niveau                                  |
| A-5 | Une feuille commencée ne se découpe pas directement : on la « détaille »        |
| A-6 | Deux frères ne portent pas le même intitulé (sans accents, casse ni espaces)     |

**Modification tracée** (§12.2) : toute modification qui touche une case **commencée** (ajout
sous elle, déplacement, changement de montant ou de quantité prévue, désactivation, détail)
exige un motif et entre au journal d'audit.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from apps.catalogue.models.referentiel import cle_comparaison
from apps.core.enums import ActionAudit, ModeExecution, NatureElement
from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.projets.models import Element, MiseAJourInline, ModeMesure, NiveauProjet
from apps.projets.selectors.arbre import charger_arbre, objectif_atteint

__all__ = [
    "LIBELLE_GENERAL",
    "LIBELLE_REALISE_AVANT_DETAIL",
    "SuppressionElementBloquee",
    "ajouter_element",
    "ajouter_niveau",
    "apercu_deplacement",
    "cloturer_feuille",
    "cloturer_si_objectif_atteint",
    "deplacer_element",
    "desactiver_element",
    "detailler_feuille",
    "dupliquer_branche",
    "inserer_niveau",
    "mesurer_feuille",
    "modifier_element",
    "modifier_niveau",
    "reactiver_element",
    "rouvrir_feuille",
    "supprimer_element",
    "suspendre_element",
]


class SuppressionElementBloquee(ErreurConflit):
    """Refus de suppression d'un élément ou d'un de ses descendants déjà utilisé."""

    code_metier = "suppression_element_bloquee"
    default_detail = (
        "Impossible de supprimer cet élément : il ou l'un de ses descendants est déjà utilisé."
    )

LIBELLE_REALISE_AVANT_DETAIL = "Réalisé avant détail"
LIBELLE_GENERAL = "Général"


# --------------------------------------------------------------------------
# Outils
# --------------------------------------------------------------------------
def _tracer(element_ou_projet, auteur, evenement: str, avant=None, apres=None, motif: str = ""):
    from apps.audit.services import journaliser

    journaliser(
        action=ActionAudit.MODIFICATION,
        type_entite="Element" if isinstance(element_ou_projet, Element) else "DecoupageProjet",
        entite_id=element_ou_projet.pk,
        utilisateur_id=getattr(auteur, "pk", None),
        valeur_avant=avant,
        valeur_apres={"evenement": evenement, "motif": motif, **(apres or {})},
    )


def _exiger_motif(motif: str, raison: str) -> str:
    propre = (motif or "").strip()
    if len(propre) < 10:
        raise ValidationError(
            {"motif": f"{raison} : un motif d'au moins 10 caractères est obligatoire."}
        )
    return propre


def _niveaux(projet) -> list[NiveauProjet]:
    return list(NiveauProjet.objects.filter(projet=projet).order_by("ordre"))


def _niveau_suivant(niveaux, niveau):
    rang = next(i for i, n in enumerate(niveaux) if n.pk == niveau.pk)
    return niveaux[rang + 1] if rang + 1 < len(niveaux) else None


def _verifier_nom_libre(projet, parent, libelle, exclure=None) -> None:
    """A-6, avec un message qui nomme le frère déjà présent."""
    cle = cle_comparaison(libelle)
    freres = Element.objects.filter(projet=projet, parent=parent, cle_comparaison=cle)
    if exclure is not None:
        freres = freres.exclude(pk=exclure.pk)
    frere = freres.first()
    if frere is not None:
        raise ErreurConflit(
            f"« {libelle} » existe déjà à cet endroit (sous le nom « {frere.libelle} »). "
            "Deux cases sœurs ne portent pas le même intitulé.",
            details={"libelle": libelle, "existant": str(frere.pk)},
        )


def _niveau_pour_enfant(arbre, niveaux, parent, niveau_demande=None) -> NiveauProjet:
    """Le niveau d'un nouvel enfant, selon A-1 et A-2."""
    if parent is None:
        racines = arbre.enfants_actifs(None)
        attendu = racines[0].niveau if racines else niveaux[0]
        if niveau_demande and niveau_demande.pk != attendu.pk:
            raise ErreurMetier(
                "Les cases du plus haut niveau sont toutes du premier niveau du gabarit (A-1)."
            )
        return attendu
    freres = arbre.enfants_actifs(parent)
    if freres:
        attendu = freres[0].niveau
        if niveau_demande and niveau_demande.pk != attendu.pk:
            raise ErreurMetier(
                f"Les enfants de « {parent.libelle} » sont tous du niveau « {attendu.libelle} » "
                "(A-2)."
            )
        return attendu
    possibles = [parent.niveau]
    suivant = _niveau_suivant(niveaux, parent.niveau)
    if suivant is not None:
        possibles.insert(0, suivant)
    if niveau_demande is None:
        return possibles[0]
    if niveau_demande.pk not in {n.pk for n in possibles}:
        raise ErreurMetier(
            "Un enfant est au niveau de son parent ou au niveau suivant : on ne saute pas de "
            "niveau (A-1)."
        )
    return niveau_demande


def _devenir_parent(parent) -> None:
    """Une feuille qui reçoit des enfants : son montant devient son enveloppe (§8, §12.3)."""
    if parent is not None and parent.montant and not parent.enveloppe:
        parent.enveloppe, parent.montant = parent.montant, None
        parent.save(update_fields=["enveloppe", "montant", "modifie_le"])


def _redevenir_feuille_si_besoin(parent) -> None:
    """Un parent qui perd son dernier enfant redevient une feuille :
    son enveloppe devient son montant, et ses dates calculées (issues des enfants supprimés)
    sont réinitialisées."""
    if parent is None:
        return
    if parent.enfants.filter(est_actif=True).exists():
        return
    champs_maj = []
    if parent.enveloppe and not parent.montant:
        parent.montant, parent.enveloppe = parent.enveloppe, None
        champs_maj.extend(["montant", "enveloppe"])
    if parent.dates_calculees:
        parent.dates_calculees = False
        parent.date_debut_prevue = None
        parent.date_fin_prevue = None
        parent.date_debut_baseline = None
        parent.date_fin_baseline = None
        champs_maj.extend(
            [
                "dates_calculees",
                "date_debut_prevue",
                "date_fin_prevue",
                "date_debut_baseline",
                "date_fin_baseline",
            ]
        )
    if champs_maj:
        champs_maj.append("modifie_le")
        parent.save(update_fields=champs_maj)


def _recalculer(projet) -> None:
    from apps.projets.services.avancement import recalculer_avancements_projet
    from apps.projets.services.dates_derivees import recalculer_dates_derivees
    from apps.projets.services.machine_etats import evaluer_statut_projet, evaluer_statuts_arbre

    # Les dates d'abord : le temporel d'un parent se lit sur elles.
    recalculer_dates_derivees(projet)
    recalculer_avancements_projet(projet)
    # Puis les statuts : un parent est clôturé *parce que* ses enfants le sont, et le projet est
    # terminé de même. Ajouter, déplacer ou désactiver une tâche les rouvre aussitôt, sans attendre
    # la nuit.
    evaluer_statuts_arbre(projet)
    evaluer_statut_projet(projet)


def _transferer_liens(ancienne_feuille, auteur) -> None:
    """Une feuille liée devient parent : ses nouvelles feuilles reprennent liens et équipes."""
    from apps.projets.services.dependances import transferer_liens_aux_feuilles
    from apps.projets.services.equipes import transferer_affectations_equipes_aux_feuilles

    transferer_liens_aux_feuilles(ancienne_feuille, auteur=auteur)
    transferer_affectations_equipes_aux_feuilles(ancienne_feuille, auteur=auteur)


def _retirer_liens(element, auteur, evenement: str) -> None:
    from apps.projets.services.dependances import retirer_liens_branche

    retirer_liens_branche(element, auteur=auteur, evenement=evenement)


def _reecrire_chemins(element) -> None:
    """Après un déplacement, chaque descendant reprend le chemin de son nouveau parent."""
    element.save()
    for enfant in element.enfants.all():
        _reecrire_chemins(enfant)


# --------------------------------------------------------------------------
# Ajouter, modifier
# --------------------------------------------------------------------------
CHAMPS_MESURE = {"mode_mesure", "unite", "quantite_prevue"}
CHAMPS_MONTANTS = {"montant", "enveloppe"}
CHAMPS_EXECUTION = {"mode_execution", "type_bordereau", "titulaire_id"}
CHAMPS_IDENTITE = {"libelle", "code", "ordre"}


@transaction.atomic
def ajouter_element(
    projet,
    *,
    parent=None,
    libelle: str,
    niveau=None,
    auteur=None,
    motif: str = "",
    **champs,
) -> Element:
    """Ajoute une case sous `parent` (ou à la racine), dans le respect de A-1, A-2, A-5, A-6."""
    libelle = " ".join((libelle or "").split())
    if not libelle:
        raise ValidationError({"libelle": "L'intitulé est obligatoire."})
    niveaux = _niveaux(projet)
    if not niveaux:
        raise ErreurMetier(
            "Ce projet n'a pas encore de découpage : commencez par le tableau de démarrage."
        )
    arbre = charger_arbre(projet)
    if parent is not None:
        parent = arbre.par_id[parent.pk]
        if arbre.est_feuille(parent) and arbre.commence(parent):
            raise ErreurMetier(
                f"« {parent.libelle} » est une tâche déjà commencée : pour la découper, utilisez "
                "« Détailler » (A-5).",
                details={"geste": "DETAILLER"},
            )
        if arbre.commence(parent):
            motif = _exiger_motif(motif, "Ajouter sous une case commencée")
    niveau = _niveau_pour_enfant(arbre, niveaux, parent, niveau)
    _verifier_nom_libre(projet, parent, libelle)
    ordre = champs.pop("ordre", None) or (len(arbre.enfants(parent)) + 1)
    for champ_texte in ("code", "unite", "mode_execution", "type_bordereau", "regime_rotation"):
        if champ_texte in champs and champs[champ_texte] is None:
            champs[champ_texte] = ""
    if "postes_travail" in champs:
        champs["postes_travail"] = list(champs["postes_travail"] or [])
    if "postes_autorises" in champs:
        champs["postes_autorises"] = list(champs["postes_autorises"] or [])
    nature_demandee = champs.pop("nature", None)
    if parent is not None and parent.nature == NatureElement.ETUDE:
        if nature_demandee is not None and nature_demandee != NatureElement.ETUDE:
            raise ErreurMetier(
                f"Impossible de créer une tâche « Travaux » sous le parent « {parent.libelle} » "
                "classé en Étude : tout sous-élément hérite de la nature Étude."
            )
        nature_finale = NatureElement.ETUDE
    elif nature_demandee is not None:
        nature_finale = nature_demandee
    else:
        nature_finale = parent.nature if parent is not None else NatureElement.TRAVAUX
    champs["nature"] = nature_finale

    suivre_demande = champs.pop("suivre_au_journal", None)
    if nature_finale == NatureElement.ETUDE:
        champs["suivre_au_journal"] = False
        champs["regime_rotation"] = ""
        champs["postes_travail"] = []
        champs["postes_autorises"] = []
    elif suivre_demande is not None:
        champs["suivre_au_journal"] = bool(suivre_demande)
    else:
        champs["suivre_au_journal"] = (
            bool(parent.suivre_au_journal) if parent is not None else True
        )
    parent_etait_feuille = parent is not None and arbre.est_feuille(parent)
    _devenir_parent(parent)
    try:
        element = Element.objects.create(
            projet=projet,
            parent=parent,
            niveau=niveau,
            libelle=libelle,
            ordre=ordre,
            cree_par=auteur,
            **champs,
        )
    except IntegrityError:
        raise ErreurConflit("Deux cases sœurs ne portent pas le même intitulé (A-6).") from None
    if parent_etait_feuille:
        _transferer_liens(parent, auteur)
    if motif:
        _tracer(element, auteur, "AJOUT_SOUS_CASE_COMMENCEE", motif=motif)
    _recalculer(projet)
    return element


@transaction.atomic
def modifier_element(
    element: Element,
    *,
    donnees: dict,
    auteur=None,
    motif: str = "",
    evenement: str = "MODIFICATION",
    tracer_toujours: bool = False,
    recalculer: bool = True,
) -> Element:
    """Renommer, recoder, chiffrer, métrer, régler l'exécution d'une case.

    - Une **feuille** porte mode de mesure, unité, quantité prévue et montant ; un **parent**,
      une enveloppe.
    - Sur une feuille commencée : la quantité prévue ne descend pas sous le réalisé, l'unité ne
      change plus, et changer la quantité ou le montant est une modification tracée (§11bis).
    - Les dates se planifient par `planifier_element` et se reprogramment par
      `reprogrammer_date_instance` : elles ne passent pas ici.

    Un geste en masse (l'import du DQE) nomme son `evenement`, trace chaque case touchée
    (`tracer_toujours`) et ne recalcule l'avancement qu'une fois, à la fin (`recalculer`).
    """
    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    feuille = arbre.est_feuille(element)
    commence = arbre.commence(element)
    avant = {}
    champs = ["modifie_le"]

    if "libelle" in donnees:
        libelle = " ".join((donnees["libelle"] or "").split())
        if not libelle:
            raise ValidationError({"libelle": "L'intitulé est obligatoire."})
        if libelle != element.libelle:
            _verifier_nom_libre(element.projet, element.parent, libelle, exclure=element)
            avant["libelle"] = element.libelle
            element.libelle = libelle
            champs += ["libelle", "cle_comparaison"]
    for nom in ("code", "ordre"):
        if nom in donnees and donnees[nom] != getattr(element, nom):
            avant[nom] = getattr(element, nom)
            setattr(element, nom, donnees[nom] if donnees[nom] is not None else "")
            champs.append(nom)

    mesure_ou_montant = {k for k in donnees if k in CHAMPS_MESURE | {"montant"}}
    if mesure_ou_montant and not feuille:
        raise ErreurMetier(
            "La mesure et le montant se saisissent sur les tâches du bas (les feuilles) ; un "
            "parent porte une enveloppe."
        )
    if "enveloppe" in donnees and feuille and donnees["enveloppe"] is not None:
        raise ErreurMetier("Une feuille porte un montant ; l'enveloppe est celle d'un parent.")
    if commence and feuille:
        if "unite" in donnees and donnees["unite"] != element.unite:
            raise ErreurMetier(
                "L'unité d'une tâche commencée ne change plus : "
                "détaillez-la, ou créez-en une autre."
            )
        if "mode_mesure" in donnees and donnees["mode_mesure"] != element.mode_mesure:
            raise ErreurMetier("Le mode de mesure d'une tâche commencée ne change plus.")
        quantite = donnees.get("quantite_prevue", element.quantite_prevue)
        if (
            "quantite_prevue" in donnees
            and quantite is not None
            and quantite < (element.quantite_realisee or 0)
        ):
            raise ErreurMetier(
                "La quantité prévue ne descend pas sous le réalisé : corrigez le réalisé, ou "
                "clôturez la tâche si elle est terminée."
            )
        if {"quantite_prevue", "montant"} & set(donnees):
            motif = _exiger_motif(motif, "Modifier une tâche commencée")

    if "mode_execution" in donnees:
        _verifier_mode_modifiable(arbre, element, donnees["mode_execution"] or "")

    changement_nature = False
    nouvelle_nature = None
    ids_descendants_nature: list = []
    if "nature" in donnees and donnees["nature"] and donnees["nature"] != element.nature:
        nouvelle_nature = donnees["nature"]
        _verifier_changement_nature(arbre, element, nouvelle_nature)
        changement_nature = True
        ids_descendants_nature = [d.pk for d in arbre.descendants(element)]

    nature_effective = nouvelle_nature or element.nature
    if (
        nature_effective == NatureElement.ETUDE
        and donnees.get("suivre_au_journal") is True
    ):
        raise ErreurMetier(
            "Une tâche classée en Étude ne peut pas être suivie dans le journal de chantier."
        )
    if nature_effective == NatureElement.ETUDE and (
        donnees.get("regime_rotation")
        or donnees.get("postes_travail")
        or donnees.get("postes_autorises")
    ):
        raise ErreurMetier(
            "Une tâche classée en Étude ne peut pas définir de régime de rotation."
        )

    donnees_normalisees = dict(donnees)
    if "regime_rotation" in donnees_normalisees:
        nouveau_regime = str(donnees_normalisees["regime_rotation"] or "").strip().upper()
        donnees_normalisees["regime_rotation"] = nouveau_regime
        if not nouveau_regime:
            donnees_normalisees.setdefault("postes_travail", [])
        else:
            from apps.projets.models.calendrier import POSTES_MODELES_PAR_REGIME

            if (
                not donnees_normalisees.get("postes_travail")
                and nouveau_regime in POSTES_MODELES_PAR_REGIME
            ):
                donnees_normalisees["postes_travail"] = [
                    dict(p) for p in POSTES_MODELES_PAR_REGIME[nouveau_regime]
                ]
            if "postes_autorises" not in donnees_normalisees and element.postes_autorises:
                donnees_normalisees["postes_autorises"] = []

    for nom in (
        *CHAMPS_MESURE,
        *CHAMPS_MONTANTS,
        "mode_execution",
        "type_bordereau",
        "nature",
        "poids_nul",
        "suivre_au_journal",
        "regime_rotation",
        "postes_travail",
        "postes_autorises",
    ):
        if nom not in donnees_normalisees:
            continue
        valeur = donnees_normalisees[nom]
        if valeur is None and nom in {
            "mode_execution",
            "type_bordereau",
            "unite",
            "regime_rotation",
        }:
            valeur = ""
        elif nom in {"postes_autorises", "postes_travail"}:
            valeur = list(valeur or [])
        if valeur != getattr(element, nom):
            avant[nom] = _serialisable(getattr(element, nom))
            setattr(element, nom, valeur)
            champs.append(nom)
    if changement_nature:
        suivre_cible = nouvelle_nature != NatureElement.ETUDE
        if (
            nouvelle_nature == NatureElement.ETUDE or "suivre_au_journal" not in donnees
        ) and element.suivre_au_journal != suivre_cible:
            avant.setdefault("suivre_au_journal", bool(element.suivre_au_journal))
            element.suivre_au_journal = suivre_cible
            champs.append("suivre_au_journal")
        if nouvelle_nature == NatureElement.ETUDE:
            for champ_rot, val_vide in (
                ("regime_rotation", ""),
                ("postes_travail", []),
                ("postes_autorises", []),
            ):
                if getattr(element, champ_rot) != val_vide:
                    avant.setdefault(champ_rot, _serialisable(getattr(element, champ_rot)))
                    setattr(element, champ_rot, val_vide)
                    champs.append(champ_rot)
    if "titulaire_id" in donnees and donnees["titulaire_id"] != element.titulaire_id:
        avant["titulaire_id"] = _serialisable(element.titulaire_id)
        element.titulaire_id = donnees["titulaire_id"]
        champs.append("titulaire")

    if len(champs) == 1:
        return element
    element.save(update_fields=list(dict.fromkeys(champs)))
    if changement_nature and ids_descendants_nature:
        maj_desc = {
            "nature": nouvelle_nature,
            "suivre_au_journal": (nouvelle_nature != NatureElement.ETUDE),
            "modifie_le": timezone.now(),
        }
        if nouvelle_nature == NatureElement.ETUDE:
            maj_desc["regime_rotation"] = ""
            maj_desc["postes_travail"] = []
            maj_desc["postes_autorises"] = []
        Element.objects.filter(pk__in=ids_descendants_nature).update(**maj_desc)
    if motif or commence or tracer_toujours or changement_nature:
        apres_trace = {k: _serialisable(getattr(element, k)) for k in avant}
        if changement_nature:
            apres_trace["descendants_nature_propagues"] = len(ids_descendants_nature)
        _tracer(
            element,
            auteur,
            "CHANGEMENT_NATURE" if changement_nature and evenement == "MODIFICATION" else evenement,
            avant=avant,
            apres=apres_trace,
            motif=motif,
        )
    if recalculer:
        _recalculer(element.projet)
    return element


def _journal_a_saisies_elements(journal, ids_str: set[str]) -> bool:
    """Vrai si la saisie terrain du journal porte effectivement sur un des éléments donnés."""
    saisie = journal.saisie if isinstance(journal.saisie, dict) else {}
    for section in ("activites", "production"):
        lignes = saisie.get(section) or []
        if not isinstance(lignes, list):
            continue
        for ligne in lignes:
            if not isinstance(ligne, dict):
                continue
            cible = ligne.get("activite_id") or ligne.get("element_id")
            if cible and str(cible) in ids_str:
                return True
    return False


def _verifier_changement_nature(arbre, element: Element, nouvelle_nature: str) -> None:
    """Garde-fous métier avant bascule Travaux ↔ Étude (en cascade sur toute la branche)."""
    branche = [element, *arbre.descendants(element)]
    ids = [c.pk for c in branche]
    ids_str = {str(pk) for pk in ids}

    if nouvelle_nature == NatureElement.ETUDE:
        from apps.projets.models import AffectationEquipeElement

        # La bascule d'un élément Travaux déjà avancé (y compris avec saisies journal)
        # vers Étude est autorisée : son pourcentage actuel est conservé jusqu'à la
        # clôture automatique à 100 % par son dossier de visa (avertissement côté UI).
        if AffectationEquipeElement.objects.filter(element_id__in=ids).exists():
            raise ErreurConflit(
                f"Impossible de basculer « {element.libelle} » en Étude : une équipe ouvrière "
                "est affectée à cet élément ou à l'un de ses sous-éléments. Retirez d'abord "
                "l'affectation d'équipe."
            )
        from apps.etudes.models import DossierEtude

        dossiers_verrouillants = list(
            DossierEtude.objects.filter(
                projet=element.projet,
                elements_travaux_verrouilles__id__in=ids,
                supprime_le__isnull=True,
            )
            .distinct()
            .values_list("reference", flat=True)
        )
        if dossiers_verrouillants:
            refs = ", ".join(sorted(dossiers_verrouillants))
            raise ErreurConflit(
                f"Impossible de basculer « {element.libelle} » en Étude : cette branche est "
                f"ciblée dans le verrou travaux des dossiers d'études ({refs}). Modifiez d'abord "
                "le ciblage de ces dossiers."
            )
        return

    if nouvelle_nature == NatureElement.TRAVAUX:
        parent = arbre.par_id.get(element.parent_id)
        if parent is not None and parent.nature == NatureElement.ETUDE:
            raise ErreurMetier(
                f"Impossible de repasser « {element.libelle} » en Travaux tant que son parent "
                f"« {parent.libelle} » est classé en Étude : basculez d'abord le parent."
            )
        from apps.etudes.models import DossierEtude

        dossiers_lies = list(
            DossierEtude.objects.filter(
                projet=element.projet,
                elements__id__in=ids,
                supprime_le__isnull=True,
            )
            .distinct()
            .values_list("reference", flat=True)
        )
        if dossiers_lies:
            refs = ", ".join(sorted(dossiers_lies))
            raise ErreurConflit(
                f"Impossible de repasser « {element.libelle} » en Travaux : cette branche est "
                f"reliée aux dossiers d'études actifs suivants ({refs}). Détachez d'abord ces "
                "dossiers."
            )


def _verifier_mode_modifiable(arbre, element: Element, nouveau: str) -> None:
    """RG-03 (F1 §13quater) : le mode **effectif** d'une tâche commencée ne change plus, ni
    directement ni par héritage.

    Changer le mode d'un parent est donc refusé si une tâche commencée en dessous en hérite ; une
    tâche qui porte son propre mode n'est pas touchée par celui du parent. Un mode jamais défini
    se lit « régie » : le poser explicitement sur la régie ne change rien et reste permis.
    """
    if nouveau == element.mode_execution:
        return

    def apres(feuille: Element) -> str:
        for case in [feuille, *reversed(arbre.ancetres(feuille))]:
            valeur = nouveau if case.pk == element.pk else case.mode_execution
            if valeur:
                return valeur
        return ""

    figees = []
    for feuille in (element, *arbre.descendants(element)):
        if not (arbre.est_feuille(feuille) and arbre.commence(feuille)):
            continue
        avant, futur = arbre.mode_execution(feuille), apres(feuille)
        if futur != avant and not (avant == "" and futur == ModeExecution.REGIE.value):
            figees.append(feuille.libelle)
    if figees:
        liste = ", ".join(f"« {libelle} »" for libelle in figees[:3])
        suite = f" et {len(figees) - 3} autre(s)" if len(figees) > 3 else ""
        raise ErreurMetier(
            "Le mode d'exécution d'une tâche commencée ne change plus (il fixe la façon dont "
            f"elle est rapportée et rémunérée) : {liste}{suite}. "
            "Créez un nouveau mode, ou une autre tâche."
        )


def _serialisable(valeur):
    if valeur is None or isinstance(valeur, (str, int, bool)):
        return valeur
    return str(valeur)


# --------------------------------------------------------------------------
# Déplacer (§12.4)
# --------------------------------------------------------------------------
def _verifier_destination(arbre, element, nouveau_parent, geste: str = "déplace") -> None:
    """Où une case (et sa branche) peut se poser : déplacement (§12.4) ou copie (§13quinquies.1).

    Sous un parent du niveau juste au-dessus ou du même niveau (récursion), jamais dans sa
    propre branche, ni sous une tâche commencée (A-5), ni parmi des frères d'un autre niveau
    (A-2). L'intitulé (A-6) se vérifie à part : une copie en reçoit un nouveau.
    """
    if nouveau_parent is not None and nouveau_parent.chemin.startswith(element.chemin):
        raise ErreurMetier(f"Une case ne se {geste} pas sous elle-même ni sous ses descendants.")
    if nouveau_parent is None:
        if element.niveau.ordre != 1:
            raise ErreurMetier("Seule une case du premier niveau se place à la racine (A-1).")
    else:
        ordre_parent, ordre_case = nouveau_parent.niveau.ordre, element.niveau.ordre
        if ordre_case not in (ordre_parent, ordre_parent + 1):
            raise ErreurMetier(
                f"On {geste} une case sous un parent du niveau juste au-dessus, ou du même "
                "niveau (récursion) : on ne saute pas de niveau (A-1)."
            )
        if arbre.est_feuille(nouveau_parent) and arbre.commence(nouveau_parent):
            raise ErreurMetier(
                f"« {nouveau_parent.libelle} » est une tâche commencée : "
                "détaillez-la d'abord (A-5)."
            )
    freres = [e for e in arbre.enfants_actifs(nouveau_parent) if e.pk != element.pk]
    if freres and freres[0].niveau_id != element.niveau_id:
        raise ErreurMetier(
            f"Les enfants de la destination sont du niveau « {freres[0].niveau.libelle} » : une "
            "case d'un autre niveau ne s'y mêle pas (A-2)."
        )


def _verifier_deplacement(arbre, element, nouveau_parent) -> None:
    _verifier_destination(arbre, element, nouveau_parent)
    if nouveau_parent is not None and nouveau_parent.nature == NatureElement.ETUDE:
        branche = [element, *arbre.descendants(element)]
        if any(c.nature != NatureElement.ETUDE for c in branche):
            raise ErreurMetier(
                f"Impossible de déplacer « {element.libelle} » (Travaux) sous le parent "
                f"« {nouveau_parent.libelle} » classé en Étude : basculez d'abord cette branche "
                "en Étude."
            )
    _verifier_nom_libre(arbre.projet, nouveau_parent, element.libelle, exclure=element)


def apercu_deplacement(element: Element, nouveau_parent: Element | None) -> dict:
    """Ce que le déplacement changerait, avant de confirmer (§12.4).

    L'avancement de l'ancien et du nouveau parent, avant et après ; l'ancien parent qui redevient
    une feuille, le nouveau qui devient un parent ; les feuilles qui changent de titulaire
    hérité ; les affectations dont le périmètre ne couvrira plus la case ; les prolongations
    qu'imposent les dates de la case.
    """
    from apps.projets.services.calendrier import prolongations_necessaires
    from apps.projets.services.sante_calculs import calculer_arbre

    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    nouveau_parent = arbre.par_id[nouveau_parent.pk] if nouveau_parent is not None else None
    _verifier_deplacement(arbre, element, nouveau_parent)
    ancien_parent = arbre.par_id.get(element.parent_id)

    avant = calculer_arbre(arbre)
    feuilles = [f for f in [element, *arbre.descendants(element)] if arbre.est_feuille(f)]
    nouveau_devient_parent = nouveau_parent is not None and arbre.est_feuille(nouveau_parent)
    ancien_redevient_feuille = ancien_parent is not None and not [
        e for e in arbre.enfants_actifs(ancien_parent) if e.pk != element.pk
    ]
    titulaires_avant = {f.pk: arbre.titulaire_id(f) for f in feuilles}

    # Simulation en mémoire : rien n'est écrit.
    ancien_parent_id, ancien_chemin = element.parent_id, element.chemin
    arbre.enfants_de[ancien_parent_id] = [
        e for e in arbre.enfants_de[ancien_parent_id] if e.pk != element.pk
    ]
    element.parent_id = nouveau_parent.pk if nouveau_parent else None
    arbre.enfants_de[element.parent_id].append(element)
    prefixe = nouveau_parent.chemin if nouveau_parent else ""
    for case in [
        element,
        *[e for e in arbre.elements if e.chemin.startswith(ancien_chemin) and e.pk != element.pk],
    ]:
        case.chemin = prefixe + case.chemin[len(ancien_chemin) - len(f"{element.pk}/") :]
    apres = calculer_arbre(arbre)
    titulaires_apres = {f.pk: arbre.titulaire_id(f) for f in feuilles}
    prolongations = prolongations_necessaires(
        element, element.date_debut_prevue, element.date_fin_prevue, arbre
    )
    # On remet l'objet en état : il est partagé avec l'appelant.
    element.parent_id, element.chemin = ancien_parent_id, ancien_chemin

    def physique(resultats, case):
        r = resultats.get(case.pk) if case else None
        return r.physique if r else None

    from apps.projets.models import AffectationProjet

    perimetres_perdus = []
    for affectation in (
        AffectationProjet.objects.filter(
            projet=element.projet, est_actif=True, perimetres__isnull=False
        )
        .distinct()
        .select_related("utilisateur")
        .prefetch_related("perimetres")
    ):
        chemins = [p.chemin for p in affectation.perimetres.all()]
        couvrait = any(ancien_chemin.startswith(c) for c in chemins)
        couvrira = any((prefixe + f"{element.pk}/").startswith(c) for c in chemins) or any(
            c.startswith(ancien_chemin) for c in chemins
        )
        if couvrait and not couvrira:
            perimetres_perdus.append(
                {
                    "affectation_id": str(affectation.pk),
                    "utilisateur": affectation.utilisateur.nom_complet
                    if hasattr(affectation.utilisateur, "nom_complet")
                    else str(affectation.utilisateur),
                    "role_projet": affectation.role_projet,
                }
            )

    return {
        "element": {"id": str(element.pk), "libelle": element.libelle},
        "ancien_parent": {
            "id": str(ancien_parent.pk) if ancien_parent else None,
            "libelle": ancien_parent.libelle if ancien_parent else None,
            "avancement_avant": physique(avant, ancien_parent),
            "avancement_apres": physique(apres, ancien_parent),
            "redevient_feuille": ancien_redevient_feuille,
        },
        "nouveau_parent": {
            "id": str(nouveau_parent.pk) if nouveau_parent else None,
            "libelle": nouveau_parent.libelle if nouveau_parent else None,
            "avancement_avant": physique(avant, nouveau_parent),
            "avancement_apres": physique(apres, nouveau_parent),
            "devient_parent": nouveau_devient_parent,
        },
        "titulaires_changes": [
            {
                "id": str(f.pk),
                "libelle": f.libelle,
                "titulaire_avant": str(titulaires_avant[f.pk]) if titulaires_avant[f.pk] else None,
                "titulaire_apres": str(titulaires_apres[f.pk]) if titulaires_apres[f.pk] else None,
            }
            for f in feuilles
            if titulaires_avant[f.pk] != titulaires_apres[f.pk]
        ],
        "perimetres_perdus": perimetres_perdus,
        "prolongations": [p.en_dict() for p in prolongations],
        "modification_tracee": arbre.commence(element),
    }


@transaction.atomic
def deplacer_element(
    element: Element,
    nouveau_parent: Element | None,
    *,
    auteur=None,
    motif: str = "",
    prolonger: bool = False,
    autorise_a_prolonger: bool = False,
    justification: str = "",
    motif_report_id=None,
) -> Element:
    """Déplace une case et toute sa branche. Une case commencée exige un motif (§12.2) ; des
    dates qui débordent du nouveau parent exigent la confirmation de la prolongation (§11)."""
    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    destination = arbre.par_id[nouveau_parent.pk] if nouveau_parent is not None else None
    _verifier_deplacement(arbre, element, destination)
    if arbre.commence(element):
        motif = _exiger_motif(motif, "Déplacer une case commencée")
    ancien_parent = arbre.par_id.get(element.parent_id)

    from apps.projets.services.calendrier import prolongations_necessaires

    simulation = Element(
        pk=element.pk,
        projet=element.projet,
        parent=destination,
        niveau=element.niveau,
        libelle=element.libelle,
        chemin=(destination.chemin if destination else "") + f"{element.pk}/",
    )
    if prolongations_necessaires(simulation, element.date_debut_prevue, element.date_fin_prevue):
        from apps.projets.services.reprogrammation import (
            ProlongationRequise,
            _appliquer_prolongations,
            _motif_valide,
        )

        if not prolonger:
            raise ProlongationRequise(
                details={
                    "prolongations": [
                        p.en_dict()
                        for p in prolongations_necessaires(
                            simulation, element.date_debut_prevue, element.date_fin_prevue
                        )
                    ]
                }
            )
        motif_report, justif = _motif_valide(motif_report_id, justification)
        _appliquer_prolongations(
            simulation,
            element.date_debut_prevue,
            element.date_fin_prevue,
            prolonger=True,
            autorise_a_prolonger=autorise_a_prolonger,
            motif=motif_report,
            justification=justif,
            auteur=auteur,
        )

    _devenir_parent(destination)
    element.parent = destination
    element.ordre = len(arbre.enfants_actifs(destination)) + 1
    _reecrire_chemins(element)
    _redevenir_feuille_si_besoin(ancien_parent)
    _tracer(
        element,
        auteur,
        "DEPLACEMENT",
        avant={"parent": str(ancien_parent.pk) if ancien_parent else None},
        apres={"parent": str(destination.pk) if destination else None},
        motif=motif,
    )
    _recalculer(element.projet)
    return element


# --------------------------------------------------------------------------
# Dupliquer une branche (§13quinquies.1)
# --------------------------------------------------------------------------
#: Ce que la copie reprend : la structure, les unités, les quantités, les montants, le mode et
#: le titulaire. Ni mesures, ni dates, ni baselines, ni affectations, ni équipes.
CHAMPS_COPIES = (
    "niveau_id",
    "nature",
    "poids_nul",
    "suivre_au_journal",
    "mode_mesure",
    "unite",
    "quantite_prevue",
    "montant",
    "enveloppe",
    "mode_execution",
    "type_bordereau",
    "titulaire_id",
)
SUFFIXE_COPIE = "copie"


def intitule_de_copie(projet, parent, libelle: str) -> str:
    """« Murs RDC (copie) », puis « Murs RDC (copie 2) »… : le premier intitulé libre (A-6)."""
    pris = set(
        Element.objects.filter(projet=projet, parent=parent).values_list(
            "cle_comparaison", flat=True
        )
    )
    rang = 1
    while True:
        suffixe = f" ({SUFFIXE_COPIE})" if rang == 1 else f" ({SUFFIXE_COPIE} {rang})"
        candidat = libelle[: 200 - len(suffixe)] + suffixe
        if cle_comparaison(candidat) not in pris:
            return candidat
        rang += 1


@transaction.atomic
def dupliquer_branche(
    element: Element,
    *,
    destination: Element | None,
    libelle: str = "",
    auteur=None,
    motif: str = "",
) -> tuple[Element, int]:
    """Copie une case et sa branche active sous `destination` ; rend la copie et le nombre de
    cases créées.

    La copie se pose sous un parent autorisé, comme un déplacement (§12.4), et reçoit un
    intitulé unique parmi ses frères (A-6) : celui demandé, sinon « … (copie) ». Le code libre
    n'est pas repris (il numérote une ligne du bordereau du client) ; les cases désactivées ne
    sont pas copiées. Poser la copie sous une case commencée est une modification tracée.
    """
    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    if not element.est_actif:
        raise ErreurMetier("Une case désactivée ne se duplique pas : réactivez-la d'abord.")
    destination = arbre.par_id[destination.pk] if destination is not None else None
    _verifier_destination(arbre, element, destination, geste="copie")
    if destination is not None and arbre.commence(destination):
        motif = _exiger_motif(motif, "Ajouter sous une case commencée")
    libelle = " ".join((libelle or "").split())
    if libelle:
        _verifier_nom_libre(element.projet, destination, libelle)
    else:
        libelle = intitule_de_copie(element.projet, destination, element.libelle)

    destination_etait_feuille = destination is not None and arbre.est_feuille(destination)
    _devenir_parent(destination)
    compte = 0

    def copier(source, parent, intitule, ordre):
        nonlocal compte
        valeurs = {champ: getattr(source, champ) for champ in CHAMPS_COPIES}
        if parent is not None and parent.nature == NatureElement.ETUDE:
            valeurs["nature"] = NatureElement.ETUDE
            valeurs["suivre_au_journal"] = False
        copie = Element.objects.create(
            projet=source.projet,
            parent=parent,
            libelle=intitule,
            ordre=ordre,
            cree_par=auteur,
            **valeurs,
        )
        compte += 1
        for rang, enfant in enumerate(arbre.enfants_actifs(source), start=1):
            copier(enfant, copie, enfant.libelle, rang)
        return copie

    try:
        racine = copier(element, destination, libelle, len(arbre.enfants(destination)) + 1)
    except IntegrityError:
        raise ErreurConflit("Deux cases sœurs ne portent pas le même intitulé (A-6).") from None
    if destination_etait_feuille:
        _transferer_liens(destination, auteur)
    _tracer(
        racine,
        auteur,
        "DUPLICATION",
        apres={"source": str(element.pk), "cases_copiees": compte},
        motif=motif,
    )
    _tracer(
        element,
        auteur,
        "DUPLIQUEE",
        apres={"copie": str(racine.pk), "cases_copiees": compte},
        motif=motif,
    )
    _recalculer(element.projet)
    return racine, compte


# --------------------------------------------------------------------------
# Détailler une feuille (§12.5)
# --------------------------------------------------------------------------
@transaction.atomic
def detailler_feuille(
    feuille: Element,
    *,
    enfants: list[dict],
    niveau=None,
    auteur=None,
    motif: str = "",
) -> list[Element]:
    """La feuille devient un parent ; ses nouveaux enfants la détaillent.

    **Feuille commencée** : un premier enfant, « Réalisé avant détail », reçoit ses mesures, est
    clôturé à 100 % et reçoit un montant égal à ce qui a été réalisé (montant x avancement). Le
    montant d'origine devient l'**enveloppe** du parent, à répartir sur les nouveaux enfants :
    l'avancement du parent est **identique avant et après** (4 M acquis sur 10 M = 40 %).
    """
    from apps.projets.services.sante_calculs import calculer_avancement_physique_feuille

    arbre = charger_arbre(feuille.projet)
    feuille = arbre.par_id[feuille.pk]
    if not arbre.est_feuille(feuille):
        raise ErreurMetier("Seule une tâche du bas (une feuille) se détaille.")
    if not enfants:
        raise ValidationError({"enfants": "Indiquez au moins une nouvelle tâche."})
    niveaux = _niveaux(feuille.projet)
    niveau = _niveau_pour_enfant(arbre, niveaux, feuille, niveau)
    commencee = arbre.commence(feuille)
    if commencee:
        motif = _exiger_motif(motif, "Détailler une tâche commencée")

    noms = [" ".join((e.get("libelle") or "").split()) for e in enfants]
    if commencee:
        noms_cles = [cle_comparaison(n) for n in noms]
        if cle_comparaison(LIBELLE_REALISE_AVANT_DETAIL) in noms_cles:
            raise ValidationError(
                {"enfants": f"« {LIBELLE_REALISE_AVANT_DETAIL} » est créé automatiquement."}
            )
    if any(not n for n in noms):
        raise ValidationError({"enfants": "Chaque nouvelle tâche a un intitulé."})
    if len({cle_comparaison(n) for n in noms}) != len(noms):
        raise ConflitIntitule()

    crees = []
    avant = {
        "montant": feuille.montant,
        "quantite_prevue": _serialisable(feuille.quantite_prevue),
        "quantite_realisee": _serialisable(feuille.quantite_realisee),
    }
    if commencee:
        physique = Decimal(str(calculer_avancement_physique_feuille(feuille)))
        montant_realise = (
            int((Decimal(feuille.montant) * physique / 100).quantize(Decimal("1"), ROUND_HALF_UP))
            if feuille.montant
            else None
        )
        realise = Element.objects.create(
            projet=feuille.projet,
            parent=feuille,
            niveau=niveau,
            libelle=LIBELLE_REALISE_AVANT_DETAIL,
            ordre=1,
            nature=feuille.nature,
            suivre_au_journal=feuille.suivre_au_journal,
            mode_mesure=feuille.mode_mesure,
            unite=feuille.unite,
            quantite_prevue=feuille.quantite_realisee
            if feuille.mode_mesure == ModeMesure.QUANTITE
            else None,
            quantite_realisee=feuille.quantite_realisee or 0,
            pourcentage_declare=Decimal("100")
            if feuille.mode_mesure == ModeMesure.POURCENTAGE
            else None,
            montant=montant_realise,
            date_debut_prevue=feuille.date_debut_prevue,
            date_fin_prevue=feuille.date_fin_prevue,
            cloture=True,
            cloture_le=timezone.now(),
            cree_par=auteur,
        )
        crees.append(realise)
    # Le montant d'origine devient l'enveloppe du nouveau parent.
    feuille.enveloppe = feuille.montant if feuille.montant else feuille.enveloppe
    feuille.montant = None
    feuille.quantite_prevue = None
    feuille.quantite_realisee = 0
    feuille.pourcentage_declare = None
    feuille.cloture = False
    feuille.save()
    for rang, (donnees, nom) in enumerate(zip(enfants, noms, strict=True), start=len(crees) + 1):
        champs = {k: v for k, v in donnees.items() if k in CHAMPS_MESURE | {"montant", "code"}}
        nature_enfant = (
            NatureElement.ETUDE
            if feuille.nature == NatureElement.ETUDE
            else donnees.get("nature") or feuille.nature
        )
        suivre_enfant = (
            False
            if nature_enfant == NatureElement.ETUDE
            else donnees.get("suivre_au_journal", feuille.suivre_au_journal)
        )
        crees.append(
            Element.objects.create(
                projet=feuille.projet,
                parent=feuille,
                niveau=niveau,
                libelle=nom,
                ordre=rang,
                nature=nature_enfant,
                suivre_au_journal=suivre_enfant,
                date_debut_prevue=donnees.get("date_debut_prevue") or feuille.date_debut_prevue,
                date_fin_prevue=donnees.get("date_fin_prevue") or feuille.date_fin_prevue,
                cree_par=auteur,
                **champs,
            )
        )
    # Les sous-tâches héritent des prédécesseurs de la feuille ; ses successeurs les attendent
    # toutes (§13quinquies.5).
    _transferer_liens(feuille, auteur)
    _tracer(
        feuille,
        auteur,
        "DETAIL",
        avant=avant,
        apres={"enfants": [str(e.pk) for e in crees], "enveloppe": feuille.enveloppe},
        motif=motif,
    )
    _recalculer(feuille.projet)
    return crees


class ConflitIntitule(ErreurConflit):
    default_detail = "Deux nouvelles tâches sœurs ne portent pas le même intitulé (A-6)."


# --------------------------------------------------------------------------
# Niveaux du gabarit (§2, A-3, §12.6)
# --------------------------------------------------------------------------
def _verifier_libelle_niveau(projet, libelle, exclure=None) -> str:
    libelle = " ".join((libelle or "").split())
    if not libelle:
        raise ValidationError({"libelle": "Le libellé du niveau est obligatoire (C-3)."})
    for n in _niveaux(projet):
        if (exclure is None or n.pk != exclure.pk) and cle_comparaison(
            n.libelle
        ) == cle_comparaison(libelle):
            raise ErreurConflit(
                f"Le niveau « {n.libelle} » existe déjà : deux niveaux ne portent pas le même "
                "libellé (C-4)."
            )
    return libelle


@transaction.atomic
def modifier_niveau(niveau: NiveauProjet, *, donnees: dict) -> NiveauProjet:
    """Renommer un niveau est toujours permis (A-3) ; changer sa liste ne modifie aucune case
    déjà saisie (§4.8) ; « alerter à ce niveau » se coche ou se décoche."""
    from apps.catalogue.models import ListeValeursPlateforme
    from apps.projets.services.listes_modeles import resoudre_liste

    champs = ["modifie_le"]
    if "libelle" in donnees:
        niveau.libelle = _verifier_libelle_niveau(niveau.projet, donnees["libelle"], exclure=niveau)
        champs.append("libelle")
    if "liste" in donnees:
        liste = resoudre_liste(donnees["liste"])
        niveau.liste_plateforme = liste if isinstance(liste, ListeValeursPlateforme) else None
        niveau.liste_entreprise = (
            None if liste is None or isinstance(liste, ListeValeursPlateforme) else liste
        )
        champs += ["liste_plateforme", "liste_entreprise"]
    if "alerter" in donnees:
        niveau.alerter = bool(donnees["alerter"])
        champs.append("alerter")
    niveau.save(update_fields=champs)
    return niveau


@transaction.atomic
def ajouter_niveau(projet, *, libelle: str, liste=None, alerter: bool = False) -> NiveauProjet:
    """Ajouter un niveau à la fin est toujours permis (A-3)."""
    from apps.catalogue.models import ListeValeursPlateforme
    from apps.projets.services.listes_modeles import resoudre_liste

    libelle = _verifier_libelle_niveau(projet, libelle)
    liste = resoudre_liste(liste)
    ordre = len(_niveaux(projet)) + 1
    return NiveauProjet.objects.create(
        projet=projet,
        ordre=ordre,
        libelle=libelle,
        liste_plateforme=liste if isinstance(liste, ListeValeursPlateforme) else None,
        liste_entreprise=None
        if liste is None or isinstance(liste, ListeValeursPlateforme)
        else liste,
        alerter=alerter,
    )


@transaction.atomic
def inserer_niveau(
    projet,
    *,
    position: int,
    libelle: str,
    liste=None,
    libelle_intermediaire: str = LIBELLE_GENERAL,
    auteur=None,
) -> dict:
    """Insère un niveau au milieu d'un projet rempli (§12.6).

    Sous chaque case du niveau au-dessus qui a des enfants, une case intermédiaire (« Général »
    par défaut) est créée au nouveau niveau, et les anciens enfants passent dessous. L'arbre
    reste valide à chaque instant ; on renomme ou on scinde ensuite.
    """
    from apps.catalogue.models import ListeValeursPlateforme
    from apps.projets.services.listes_modeles import resoudre_liste

    niveaux = _niveaux(projet)
    if not 1 <= position <= len(niveaux) + 1:
        raise ValidationError({"position": f"La position va de 1 à {len(niveaux) + 1}."})
    libelle = _verifier_libelle_niveau(projet, libelle)
    liste = resoudre_liste(liste)
    intermediaire = " ".join((libelle_intermediaire or LIBELLE_GENERAL).split())

    # Décaler les niveaux suivants (en deux temps : la contrainte d'unicité porte sur l'ordre).
    suivants = [n for n in niveaux if n.ordre >= position]
    for n in suivants:
        n.ordre += 1000
        n.save(update_fields=["ordre"])
    for n in suivants:
        n.ordre -= 999
        n.save(update_fields=["ordre"])
    nouveau = NiveauProjet.objects.create(
        projet=projet,
        ordre=position,
        libelle=libelle,
        liste_plateforme=liste if isinstance(liste, ListeValeursPlateforme) else None,
        liste_entreprise=None
        if liste is None or isinstance(liste, ListeValeursPlateforme)
        else liste,
    )

    arbre = charger_arbre(projet)
    crees = 0
    if position == 1:
        parents = [None]
    else:
        au_dessus = niveaux[position - 2]
        parents = [e for e in arbre.elements if e.niveau_id == au_dessus.pk]
    for parent in parents:
        enfants = [
            e for e in arbre.enfants(parent) if e.niveau.ordre >= position + 1 or parent is None
        ]
        # A-2 : un parent au-dessus n'a que des enfants d'un même niveau ; la récursion sur son
        # propre niveau reste en place.
        enfants = [e for e in enfants if parent is None or e.niveau_id != parent.niveau_id]
        if not enfants:
            continue
        case = Element.objects.create(
            projet=projet,
            parent=parent,
            niveau=nouveau,
            libelle=intermediaire,
            ordre=1,
            cree_par=auteur,
        )
        crees += 1
        for enfant in enfants:
            enfant.parent = case
            _reecrire_chemins(enfant)
    _tracer(
        projet,
        auteur,
        "INSERTION_NIVEAU",
        apres={"niveau": libelle, "position": position, "cases_intermediaires": crees},
    )
    _recalculer(projet)
    return {"niveau": nouveau, "cases_intermediaires": crees}


# --------------------------------------------------------------------------
# Supprimer en cascade, suspendre (§10)
# --------------------------------------------------------------------------
def _journal_reference_elements(journal, ids_str: set[str]) -> bool:
    """Vrai si ce journal de chantier référence l'un des éléments de `ids_str`."""
    from apps.core.enums import StatutRapport

    for pid in journal.perimetre_ids or []:
        if str(pid) in ids_str:
            return True
    saisie = journal.saisie if isinstance(journal.saisie, dict) else {}
    for section in ("activites", "production"):
        lignes = saisie.get(section) or []
        if not isinstance(lignes, list):
            continue
        for ligne in lignes:
            if not isinstance(ligne, dict):
                continue
            cible = ligne.get("activite_id") or ligne.get("element_id")
            if cible and str(cible) in ids_str:
                return True
    if journal.rapport.statut != StatutRapport.BROUILLON:
        photo = journal.photographie if isinstance(journal.photographie, dict) else {}
        for section, cles in (("activites", ("activite_id", "id")), ("lots", ("id",))):
            items = photo.get(section) or []
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                for cle in cles:
                    val = item.get(cle)
                    if val and str(val) in ids_str:
                        return True
    return False


def _verifier_suppression_element(element: Element, branche: list[Element]) -> None:
    """Bloque impérativement la suppression si l'élément ou un descendant est déjà engagé :
    mesures, rapports journaliers, affectations d'équipes ou opérations de stock."""
    from apps.chantier.models import JournalChantier
    from apps.projets.models import AffectationEquipeElement
    from apps.stock.models import (
        BonCommande,
        DemandeApprovisionnement,
        MouvementStock,
        SessionInventaire,
        SeuilStockLot,
    )

    ids = [c.pk for c in branche]
    ids_str = {str(pk) for pk in ids}
    raisons: list[str] = []
    messages: list[str] = []

    # 1. Mesures ou clôtures enregistrées
    a_mesures = any(
        c.cloture
        or (c.quantite_realisee or 0) > 0
        or c.pourcentage_declare is not None
        for c in branche
    ) or MiseAJourInline.objects.filter(element_id__in=ids).exists()
    if a_mesures:
        raisons.append("mesures")
        messages.append("des mesures ou avancements enregistrés")

    # 2. Rapports journaliers liés (apps/chantier)
    journaux = (
        JournalChantier.objects.filter(
            rapport__projet=element.projet,
            rapport__supprime_le__isnull=True,
        )
        .select_related("rapport")
        .only("perimetre_ids", "saisie", "photographie", "rapport__statut")
    )
    if any(_journal_reference_elements(j, ids_str) for j in journaux):
        raisons.append("rapports_journaliers")
        messages.append("des rapports journaliers de chantier")

    # 3. Affectations d'équipes
    if AffectationEquipeElement.objects.filter(element_id__in=ids).exists():
        raisons.append("affectations_equipes")
        messages.append("des affectations d'équipes")

    # 4. Opérations ou seuils de stock (apps/stock)
    stock_types: list[str] = []
    if DemandeApprovisionnement.objects.filter(lot_id__in=ids).exists():
        stock_types.append("demandes d'approvisionnement")
    if BonCommande.objects.filter(lot_id__in=ids).exists():
        stock_types.append("bons de commande")
    if MouvementStock.objects.filter(Q(lot_id__in=ids) | Q(lot_destination_id__in=ids)).exists():
        stock_types.append("mouvements de stock")
    if SeuilStockLot.objects.filter(lot_id__in=ids).exists():
        stock_types.append("seuils de stock")
    if SessionInventaire.objects.filter(lot_id__in=ids).exists():
        stock_types.append("sessions d'inventaire")
    if stock_types:
        raisons.append("stock")
        messages.append(f"des éléments de stock ({', '.join(stock_types)})")

    if raisons:
        detail = (
            f"Impossible de supprimer « {element.libelle} » : cet élément ou l'un de ses "
            f"descendants est déjà lié à {', '.join(messages)}."
        )
        raise SuppressionElementBloquee(
            detail,
            details={
                "raisons": raisons,
                "messages": messages,
                "nb_descendants": len(branche) - 1,
            },
        )


@transaction.atomic
def supprimer_element(element: Element, *, auteur=None) -> None:
    """Supprime l'élément et tous ses descendants en cascade, puis recalcule le parent et le
    projet. Refusé (409) si l'élément ou un descendant porte déjà des mesures, rapports
    journaliers, affectations d'équipes ou données de stock."""
    from apps.projets.models import AffectationProjet, AlerteRetard, Avenant, PointAvancement

    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    branche = [element, *arbre.descendants(element)]
    _verifier_suppression_element(element, branche)

    ids = [c.pk for c in branche]
    parent = arbre.par_id.get(element.parent_id)
    _retirer_liens(element, auteur, "LIENS_RETIRES_SUPPRESSION")

    # Nettoyage des liens non bloquants (périmètres d'affectations, avenants, alertes, relevés).
    AffectationProjet.perimetres.through.objects.filter(element_id__in=ids).delete()
    avenants_touches = Avenant.elements.through.objects.filter(element_id__in=ids).exists()
    if avenants_touches:
        Avenant.elements.through.objects.filter(element_id__in=ids).delete()
    PointAvancement.objects.filter(element_id__in=ids).supprimer_logiquement(utilisateur=auteur)
    AlerteRetard.objects.filter(element_id__in=ids).supprimer_logiquement(utilisateur=auteur)

    for case in sorted(branche, key=lambda c: c.profondeur, reverse=True):
        case.delete(utilisateur=auteur)

    _redevenir_feuille_si_besoin(parent)
    if avenants_touches:
        from apps.projets.services.avenants import recalculer_avenants

        recalculer_avenants(element.projet)
    _tracer(
        element,
        auteur,
        "SUPPRESSION",
        avant={"libelle": element.libelle, "descendants_supprimes": len(branche) - 1},
    )
    _recalculer(element.projet)
    from apps.projets.services.sante_declencheur import declencher_recalcul_sante

    declencher_recalcul_sante(
        projet_id=element.projet_id,
        declencheur_type="SUPPRESSION_ELEMENT",
        declencheur_id=element.pk,
    )


@transaction.atomic
def desactiver_element(element: Element, *, auteur=None, motif: str = "") -> Element:
    """Désactive une case et ses descendants actifs, retire leurs dépendances et recalcule."""
    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    if not element.est_actif:
        raise ErreurMetier(_("Cette case est déjà désactivée."))
    motif = _exiger_motif(motif, str(_("Désactiver une case")))

    a_desactiver = [c for c in (element, *arbre.descendants(element)) if c.est_actif]
    _retirer_liens(element, auteur, "LIENS_RETIRES_DESACTIVATION")

    maintenant = timezone.now()
    ids_descendants = [c.pk for c in a_desactiver if c.pk != element.pk]
    if ids_descendants:
        Element.objects.filter(pk__in=ids_descendants).update(
            est_actif=False, modifie_le=maintenant
        )
    element.est_actif = False
    element.motif = motif
    element.save(update_fields=["est_actif", "motif", "modifie_le"])

    _tracer(
        element,
        auteur,
        "DESACTIVATION",
        avant={"est_actif": True},
        apres={
            "est_actif": False,
            "descendants_desactives": len(ids_descendants),
        },
        motif=motif,
    )
    _recalculer(element.projet)
    from apps.projets.services.sante_declencheur import declencher_recalcul_sante

    declencher_recalcul_sante(
        projet_id=element.projet_id,
        declencheur_type="DESACTIVATION_ELEMENT",
        declencheur_id=element.pk,
    )
    return element


@transaction.atomic
def reactiver_element(
    element: Element,
    *,
    auteur=None,
    inclure_descendants: bool = False,
) -> Element:
    """Réactive une case désactivée (et optionnellement ses descendants) si ses ancêtres
    sont actifs, puis recalcule l'arbre et la santé."""
    arbre = charger_arbre(element.projet)
    element = arbre.par_id[element.pk]
    if element.est_actif:
        raise ErreurMetier(_("Cette case est déjà active."))
    ancetre_inactif = next((a for a in arbre.ancetres(element) if not a.est_actif), None)
    if ancetre_inactif is not None:
        raise ErreurMetier(
            _(
                "Impossible de réactiver « %(libelle)s » tant que son parent "
                "« %(parent)s » est désactivé : réactivez-le d'abord."
            )
            % {"libelle": element.libelle, "parent": ancetre_inactif.libelle}
        )

    maintenant = timezone.now()
    ids_descendants: list = []
    if inclure_descendants:
        ids_descendants = [d.pk for d in arbre.descendants(element) if not d.est_actif]
        if ids_descendants:
            Element.objects.filter(pk__in=ids_descendants).update(
                est_actif=True, modifie_le=maintenant
            )
    element.est_actif = True
    element.save(update_fields=["est_actif", "modifie_le"])

    _tracer(
        element,
        auteur,
        "REACTIVATION",
        avant={"est_actif": False},
        apres={
            "est_actif": True,
            "descendants_reactives": len(ids_descendants),
        },
    )
    _recalculer(element.projet)
    from apps.projets.services.sante_declencheur import declencher_recalcul_sante

    declencher_recalcul_sante(
        projet_id=element.projet_id,
        declencheur_type="REACTIVATION_ELEMENT",
        declencheur_id=element.pk,
    )
    return element


@transaction.atomic
def suspendre_element(element: Element, *, suspendu: bool, auteur=None, motif: str = "") -> Element:
    """Suspendre se fait sur n'importe quelle case et descend vers tous ses descendants (§10)."""
    if suspendu:
        motif = _exiger_motif(motif, "Suspendre une case")
    element.suspendu = suspendu
    element.save(update_fields=["suspendu", "modifie_le"])
    _tracer(element, auteur, "SUSPENSION" if suspendu else "REPRISE", motif=motif)
    from apps.projets.services.machine_etats import evaluer_statuts_arbre

    evaluer_statuts_arbre(element.projet)
    return element


# --------------------------------------------------------------------------
# Mesure hors journal, clôture (§9, §10)
# --------------------------------------------------------------------------
@transaction.atomic
def mesurer_feuille(
    feuille: Element,
    *,
    auteur,
    commentaire: str,
    quantite_realisee=None,
    pourcentage_declare=None,
    atteint: bool | None = None,
) -> Element:
    """Mise à jour tracée de la mesure d'une feuille, hors du journal (`projets.mesurer`)."""
    from apps.projets.services.sante_calculs import calculer_avancement_physique_feuille

    arbre = charger_arbre(feuille.projet)
    feuille = arbre.par_id[feuille.pk]
    if not arbre.est_feuille(feuille):
        raise ErreurMetier("La mesure se saisit sur les tâches du bas (les feuilles).")
    from apps.etudes.services.verrou import verifier_verrou_travaux_pour_element

    verifier_verrou_travaux_pour_element(feuille)
    if not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Un commentaire explique la mise à jour."})
    avant_q = feuille.quantite_realisee or Decimal("0")
    avant_av = Decimal(str(calculer_avancement_physique_feuille(feuille)))
    if feuille.mode_mesure == ModeMesure.QUANTITE:
        if quantite_realisee is None:
            raise ValidationError({"quantite_realisee": "La quantité réalisée est requise."})
        if not feuille.unite or not feuille.quantite_prevue:
            raise ErreurMetier("Renseignez d'abord l'unité et la quantité prévue de cette tâche.")
        feuille.quantite_realisee = Decimal(str(quantite_realisee))
    elif feuille.mode_mesure == ModeMesure.POURCENTAGE:
        if pourcentage_declare is None:
            raise ValidationError({"pourcentage_declare": "Le pourcentage déclaré est requis."})
        feuille.pourcentage_declare = Decimal(str(pourcentage_declare))
    else:
        if atteint is None:
            raise ValidationError({"atteint": "Indiquez si le jalon est atteint."})
        feuille.cloture = bool(atteint)
        feuille.cloture_le = timezone.now() if atteint else None
    cloturee_seule = cloturer_si_objectif_atteint(feuille)
    feuille.save()
    MiseAJourInline.objects.create(
        element=feuille,
        auteur=auteur,
        quantite_avant=avant_q,
        quantite_apres=feuille.quantite_realisee or Decimal("0"),
        avancement_avant=avant_av,
        avancement_apres=Decimal(str(calculer_avancement_physique_feuille(feuille))),
        commentaire=commentaire.strip(),
    )
    if cloturee_seule:
        _tracer(feuille, auteur, "CLOTURE_AUTOMATIQUE")
    from apps.projets.services.avancement import recalculer_apres_quantites

    recalculer_apres_quantites(
        [feuille],
        projet=feuille.projet,
        declencheur_type="MESURE_HORS_JOURNAL",
        declencheur_id=feuille.pk,
    )
    return feuille


def cloturer_si_objectif_atteint(feuille: Element, *, jour=None) -> bool:
    """Une feuille dont la mesure rejoint le prévu se clôt d'elle-même (§10, 08/11/2026).

    À 100 %, il n'y a plus rien à décider : la fin réelle est le jour de la saisie qui l'a
    atteint (`jour`, la date du rapport ; à défaut aujourd'hui), pas celui où quelqu'un aurait
    cliqué. Modifie l'instance sans l'enregistrer ; rend vrai si elle vient de se clore.

    Le bouton « Clôturer » reste pour la tâche terminée **avant** son prévu ; « Rouvrir » pour
    celle qu'on s'est trompé de clore.
    """
    if feuille.cloture or not objectif_atteint(feuille):
        return False
    feuille.cloture = True
    feuille.cloture_le = timezone.now()
    feuille.date_fin_reelle = feuille.date_fin_reelle or jour or timezone.localdate()
    return True


@transaction.atomic
def cloturer_feuille(feuille: Element, *, auteur=None) -> Element:
    """Clôturer ne se fait que sur une feuille, et la met à 100 %. Pas de clôture en cascade."""
    arbre = charger_arbre(feuille.projet)
    feuille = arbre.par_id[feuille.pk]
    if not arbre.est_feuille(feuille):
        raise ErreurMetier("Seule une tâche du bas (une feuille) se clôture.")
    from apps.etudes.services.verrou import verifier_verrou_travaux_pour_element

    verifier_verrou_travaux_pour_element(feuille)
    feuille.cloture = True
    feuille.cloture_le = timezone.now()
    feuille.date_fin_reelle = feuille.date_fin_reelle or timezone.localdate()
    feuille.save(update_fields=["cloture", "cloture_le", "date_fin_reelle", "modifie_le"])
    _tracer(feuille, auteur, "CLOTURE")
    from apps.projets.services.avancement import recalculer_apres_quantites

    recalculer_apres_quantites(
        [feuille], projet=feuille.projet, declencheur_type="CLOTURE", declencheur_id=feuille.pk
    )
    return feuille


@transaction.atomic
def rouvrir_feuille(feuille: Element, *, auteur=None, motif: str = "") -> Element:
    motif = _exiger_motif(motif, "Rouvrir une tâche clôturée")
    feuille.cloture = False
    feuille.cloture_le = None
    # La fin réelle est celle de la clôture : rouverte, elle s'efface.
    feuille.date_fin_reelle = None
    feuille.save(update_fields=["cloture", "cloture_le", "date_fin_reelle", "modifie_le"])
    _tracer(feuille, auteur, "REOUVERTURE", motif=motif)
    from apps.projets.services.avancement import recalculer_apres_quantites

    recalculer_apres_quantites(
        [feuille], projet=feuille.projet, declencheur_type="REOUVERTURE", declencheur_id=feuille.pk
    )
    return feuille
