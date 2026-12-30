"""Équipes de chantier : composition datée, chef unique, affectation aux cases de l'arbre.

Décisions validées le 29/10/2026 :

- **Rattachée à une entreprise** — la nôtre ou un partenaire (sous-traitant, tâcheron). La
  « nature » d'avant (interne / sous-traitante, sans effet) n'est plus saisie : elle se déduit.
- **Un seul chef d'équipe**, membre de l'équipe, avec ou sans compte, **de la même entreprise
  que son équipe**. Le chef de chantier du projet peut lui-même diriger une équipe.
- **Membres choisis dans le registre de main-d'œuvre**, avec une date d'arrivée et une date de
  départ : l'historique de l'équipe se garde.
- **Une personne dans deux équipes le même jour** : permis, avec un avertissement.
- **Affectation à n'importe quelle case**, valable pour tout le sous-arbre ; une case peut
  recevoir plusieurs équipes ; la plus précise l'emporte.
- **Exécutant, mode d'exécution, équipe** : trois questions (qui répond du travail, comment on
  le suit, quelles personnes sont sur place). S'ils se contredisent — une équipe d'un partenaire
  sur une case que nous exécutons nous-mêmes —, le logiciel avertit sans bloquer.

Les fonctions d'écriture rendent `(objet, avertissements)` : la liste dit ce qui mérite
l'attention sans rien refuser.
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from apps.catalogue.models.referentiel import cle_comparaison
from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.projets.models import (
    AffectationEquipeElement,
    Element,
    EquipeChantier,
    MembreEquipeChantier,
    PersonneMainOeuvre,
)
from apps.projets.models.equipe import FONCTION_DEFAUT
from apps.projets.services.main_oeuvre import verifier_partenaire
from apps.projets.services.referentiels import (
    code_fonction_equipe_valide,
    table_fonctions_equipe,
)

__all__ = [
    "affecter_equipe",
    "ajouter_membre",
    "copier_equipe",
    "creer_equipe",
    "modifier_equipe",
    "modifier_membre",
    "retirer_affectation_equipe",
    "retirer_membre",
    "transferer_affectations_equipes_aux_feuilles",
]


def _deduire_fonction_depuis_metier(personne: PersonneMainOeuvre) -> str:
    """Déduit le code fonction depuis `personne.metier` sur le référentiel FONCTION_EQUIPE."""
    metier = (personne.metier or "").strip()
    if not metier:
        return FONCTION_DEFAUT
    cle = cle_comparaison(metier)
    table = table_fonctions_equipe()
    for code, (_groupe, libelle, actif) in table.items():
        if not actif or code == "CHEF_EQUIPE":
            continue
        if cle_comparaison(libelle) == cle or cle_comparaison(code) == cle:
            return code
    return FONCTION_DEFAUT


def _valider_fonction(fonction: str) -> str:
    code = (fonction or "").strip()
    if code == "CHEF_EQUIPE":
        raise ValidationError(
            {"fonction": "Le statut de chef d'équipe se gère indépendamment via « est_chef »."}
        )
    if not code_fonction_equipe_valide(code):
        raise ValidationError({"fonction": "Fonction d'équipe invalide."})
    return code


def _nom_entreprise(tiers) -> str:
    return tiers.raison_sociale if tiers is not None else "notre entreprise"


def _avertissement(code: str, message: str, **details) -> dict:
    return {"code": code, "message": message, **details}


def chevauchements(personne, debut: date, fin: date | None, exclure_membre=None) -> list[dict]:
    """Les autres équipes où la personne est présente sur la même période (tous projets)."""
    qs = MembreEquipeChantier.objects.filter(personne=personne, equipe__est_actif=True).filter(
        Q(date_depart__isnull=True) | Q(date_depart__gte=debut)
    )
    if fin is not None:
        qs = qs.filter(date_arrivee__lte=fin)
    if exclure_membre is not None:
        qs = qs.exclude(pk=exclure_membre.pk)
    return [
        {"equipe_id": str(m.equipe_id), "equipe": m.equipe.nom, "projet": m.equipe.projet.nom}
        for m in qs.select_related("equipe", "equipe__projet")
    ]


def _verifier_chef(equipe, personne) -> None:
    if personne.entreprise_partenaire_id != equipe.entreprise_partenaire_id:
        raise ErreurMetier(
            f"Le chef d'équipe appartient à l'entreprise de son équipe : "
            f"{personne.nom_complet} est de {_nom_entreprise(personne.entreprise_partenaire)}, "
            f"l'équipe de {_nom_entreprise(equipe.entreprise_partenaire)}."
        )


def _ceder_la_place_de_chef(equipe, sauf=None) -> None:
    anciens = equipe.membres.filter(est_chef=True, date_depart__isnull=True)
    if sauf is not None:
        anciens = anciens.exclude(pk=sauf.pk)
    for ancien in anciens:
        ancien.est_chef = False
        ancien.save(update_fields=["est_chef", "modifie_le"])


def _avertir_membre(equipe, personne, debut, fin, exclure=None) -> list[dict]:
    avertissements = []
    if personne.entreprise_partenaire_id != equipe.entreprise_partenaire_id:
        avertissements.append(
            _avertissement(
                "MEMBRE_AUTRE_ENTREPRISE",
                f"{personne.nom_complet} est de {_nom_entreprise(personne.entreprise_partenaire)}, "
                f"l'équipe de {_nom_entreprise(equipe.entreprise_partenaire)}.",
            )
        )
    autres = [
        c for c in chevauchements(personne, debut, fin, exclure) if c["equipe_id"] != str(equipe.pk)
    ]
    if autres:
        avertissements.append(
            _avertissement(
                "DEUX_EQUIPES_MEME_JOUR",
                f"{personne.nom_complet} est aussi dans "
                + ", ".join(f"« {c['equipe']} » ({c['projet']})" for c in autres)
                + " sur la même période.",
                equipes=autres,
            )
        )
    return avertissements


def _appliquer_poste_equipe(equipe: EquipeChantier, poste_travail: str | None) -> None:
    """Règle le poste de travail d'une équipe (vide = transversale / tous postes)."""
    from apps.chantier.services.postes import infos_poste, normaliser_code_poste
    from apps.projets.models import CycleRotationEquipe

    brut = str(poste_travail or "").strip().upper()
    rot = CycleRotationEquipe.objects.filter(equipe=equipe, supprime_le__isnull=True).first()
    if not brut:
        if rot is not None:
            rot.poste_travail = ""
            if (rot.jours_off or 0) <= 0:
                rot.actif = False
            rot.save(update_fields=["poste_travail", "actif", "modifie_le"])
        return

    code = normaliser_code_poste(brut)
    info = infos_poste(equipe.projet, code)
    code_stocke = info.get("code_brut") or info["code"]
    if rot is None:
        CycleRotationEquipe.objects.create(
            equipe=equipe,
            actif=True,
            poste_travail=code_stocke,
            heure_debut=info["debut"],
            heure_fin=info["fin"],
            chevauche_minuit=bool(info.get("chevauche_minuit")),
            jours_on=5,
            jours_off=0,
            date_reference=None,
        )
    else:
        rot.actif = True
        rot.poste_travail = code_stocke
        rot.heure_debut = info["debut"]
        rot.heure_fin = info["fin"]
        rot.chevauche_minuit = bool(info.get("chevauche_minuit"))
        rot.save(
            update_fields=[
                "actif",
                "poste_travail",
                "heure_debut",
                "heure_fin",
                "chevauche_minuit",
                "modifie_le",
            ]
        )


@transaction.atomic
def creer_equipe(
    projet,
    *,
    nom: str,
    corps_etat: str = "",
    entreprise_partenaire=None,
    poste_travail: str | None = None,
    membres: list[dict] | None = None,
    element_ids: list | None = None,
    createur=None,
) -> tuple[EquipeChantier, list[dict]]:
    nom = " ".join((nom or "").split())
    if not nom:
        raise ValidationError({"nom": "Le nom de l'équipe est obligatoire."})
    if EquipeChantier.objects.filter(projet=projet, nom__iexact=nom).exists():
        raise ErreurConflit(f"Une équipe « {nom} » existe déjà sur ce projet.")
    verifier_partenaire(entreprise_partenaire)
    equipe = EquipeChantier.objects.create(
        projet=projet,
        nom=nom,
        corps_etat=" ".join((corps_etat or "").split()),
        entreprise_partenaire=entreprise_partenaire,
        cree_par=createur,
    )
    if poste_travail:
        _appliquer_poste_equipe(equipe, poste_travail)
    avertissements = []
    if sum(1 for m in membres or [] if m.get("est_chef")) > 1:
        raise ErreurMetier("Une équipe n'a qu'un seul chef.")
    for donnees in membres or []:
        _membre, avert = ajouter_membre(equipe, createur=createur, **donnees)
        avertissements += avert
    ids_elements = list(dict.fromkeys(eid for eid in (element_ids or []) if eid))
    if ids_elements:
        elements_par_id = {
            e.pk: e for e in Element.objects.filter(projet=projet, pk__in=ids_elements)
        }
        for eid in ids_elements:
            element = elements_par_id.get(eid)
            if element is None:
                raise ValidationError(
                    {"element_ids": _("Une tâche sélectionnée est introuvable sur ce projet.")}
                )
            _affectation, avert = affecter_equipe(equipe, element, createur=createur)
            avertissements += avert
    return equipe, avertissements


@transaction.atomic
def modifier_equipe(equipe: EquipeChantier, *, donnees: dict) -> tuple[EquipeChantier, list[dict]]:
    champs = ["modifie_le"]
    avertissements = []
    if "nom" in donnees:
        nom = " ".join((donnees["nom"] or "").split())
        if not nom:
            raise ValidationError({"nom": "Le nom de l'équipe est obligatoire."})
        if (
            EquipeChantier.objects.filter(projet=equipe.projet, nom__iexact=nom)
            .exclude(pk=equipe.pk)
            .exists()
        ):
            raise ErreurConflit(f"Une équipe « {nom} » existe déjà sur ce projet.")
        equipe.nom = nom
        champs.append("nom")
    if "corps_etat" in donnees:
        equipe.corps_etat = " ".join((donnees["corps_etat"] or "").split())
        champs.append("corps_etat")
    if "entreprise_partenaire" in donnees:
        partenaire = donnees["entreprise_partenaire"]
        verifier_partenaire(partenaire)
        chef = (
            equipe.membres.filter(est_chef=True, date_depart__isnull=True)
            .select_related("personne")
            .first()
        )
        if chef is not None and chef.personne.entreprise_partenaire_id != getattr(
            partenaire, "pk", None
        ):
            raise ErreurMetier(
                "Le chef d'équipe appartient à l'entreprise de son équipe : "
                "changez d'abord de chef."
            )
        equipe.entreprise_partenaire = partenaire
        champs.append("entreprise_partenaire")
        etrangers = equipe.membres.filter(date_depart__isnull=True).exclude(
            personne__entreprise_partenaire=partenaire
        )
        if etrangers.exists():
            avertissements.append(
                _avertissement(
                    "MEMBRE_AUTRE_ENTREPRISE",
                    f"{etrangers.count()} membre(s) n'appartiennent pas à "
                    f"{_nom_entreprise(partenaire)}.",
                )
            )
    if "est_actif" in donnees:
        equipe.est_actif = bool(donnees["est_actif"])
        champs.append("est_actif")
    equipe.save(update_fields=champs)
    if "poste_travail" in donnees:
        _appliquer_poste_equipe(equipe, donnees["poste_travail"])
    return equipe, avertissements


@transaction.atomic
def ajouter_membre(
    equipe: EquipeChantier,
    *,
    personne_id=None,
    personne: PersonneMainOeuvre | None = None,
    utilisateur_id=None,
    utilisateur=None,
    fonction: str | None = None,
    est_chef: bool = False,
    date_arrivee: date | None = None,
    date_depart: date | None = None,
    createur=None,
) -> tuple[MembreEquipeChantier, list[dict]]:
    if personne is None:
        if personne_id:
            personne = PersonneMainOeuvre.objects.filter(pk=personne_id).first()
        elif utilisateur or utilisateur_id:
            if utilisateur is None:
                from apps.accounts.models import Utilisateur

                utilisateur = Utilisateur.objects.filter(
                    pk=utilisateur_id,
                    supprime_le__isnull=True,
                    is_active=True,
                ).first()
            if utilisateur is None:
                raise ValidationError(
                    {"utilisateur_id": "Ce collaborateur est introuvable ou inactif."}
                )
            from apps.projets.services.main_oeuvre import fiche_du_collaborateur

            personne = fiche_du_collaborateur(utilisateur, createur=createur)
    if personne is None or not personne.est_actif:
        raise ValidationError({"personne_id": "Cette personne est introuvable dans le registre."})
    debut = date_arrivee or timezone.localdate()
    if date_depart and date_depart < debut:
        raise ValidationError({"date_depart": "Le départ ne précède pas l'arrivée."})
    if equipe.membres.filter(personne=personne, date_depart__isnull=True).exists():
        raise ErreurConflit(f"{personne.nom_complet} fait déjà partie de cette équipe.")
    fonction_brute = (fonction or "").strip() if fonction is not None else ""
    if not fonction_brute:
        fonction_finale = _deduire_fonction_depuis_metier(personne)
    else:
        fonction_finale = _valider_fonction(fonction_brute)
    if est_chef:
        _verifier_chef(equipe, personne)
        if date_depart is None:
            _ceder_la_place_de_chef(equipe)
    avertissements = _avertir_membre(equipe, personne, debut, date_depart)
    membre = MembreEquipeChantier.objects.create(
        equipe=equipe,
        personne=personne,
        fonction=fonction_finale,
        est_chef=est_chef,
        date_arrivee=debut,
        date_depart=date_depart,
        cree_par=createur,
    )
    return membre, avertissements


@transaction.atomic
def modifier_membre(
    membre: MembreEquipeChantier, *, donnees: dict
) -> tuple[MembreEquipeChantier, list[dict]]:
    """Fonction, chef d'équipe, dates d'arrivée et de départ (découplés)."""
    equipe = membre.equipe
    champs = ["modifie_le"]
    depart_cible = donnees.get("date_depart", membre.date_depart)
    if "est_chef" in donnees and bool(donnees["est_chef"]) != membre.est_chef:
        if donnees["est_chef"]:
            if depart_cible is not None:
                raise ErreurMetier("Un membre parti ne devient pas chef de l'équipe.")
            _verifier_chef(equipe, membre.personne)
            _ceder_la_place_de_chef(equipe, sauf=membre)
            membre.est_chef = True
            champs.append("est_chef")
        else:
            membre.est_chef = False
            champs.append("est_chef")
    elif (
        "date_depart" in donnees
        and donnees["date_depart"] is None
        and membre.date_depart is not None
        and membre.est_chef
    ):
        _verifier_chef(equipe, membre.personne)
        _ceder_la_place_de_chef(equipe, sauf=membre)
    if "fonction" in donnees:
        nouvelle_fonction = (donnees["fonction"] or "").strip()
        if nouvelle_fonction:
            membre.fonction = _valider_fonction(nouvelle_fonction)
            champs.append("fonction")
    for nom in ("date_arrivee", "date_depart"):
        if nom in donnees:
            setattr(membre, nom, donnees[nom])
            champs.append(nom)
    if membre.date_depart and membre.date_depart < membre.date_arrivee:
        raise ValidationError({"date_depart": "Le départ ne précède pas l'arrivée."})
    membre.save(update_fields=list(dict.fromkeys(champs)))
    avertissements = []
    if {"date_arrivee", "date_depart"} & set(donnees):
        avertissements = [
            a
            for a in _avertir_membre(
                equipe, membre.personne, membre.date_arrivee, membre.date_depart, membre
            )
            if a["code"] == "DEUX_EQUIPES_MEME_JOUR"
        ]
    return membre, avertissements


@transaction.atomic
def retirer_membre(
    membre: MembreEquipeChantier,
    *,
    date_depart: date | None = None,
    supprimer: bool = False,
    utilisateur=None,
) -> None:
    """Un départ se date (l'historique conserve le chef) ; une erreur de saisie se supprime."""
    if supprimer:
        membre.delete(utilisateur=utilisateur)
        return
    membre.date_depart = date_depart or timezone.localdate()
    if membre.date_depart < membre.date_arrivee:
        raise ValidationError({"date_depart": "Le départ ne précède pas l'arrivée."})
    membre.save(update_fields=["date_depart", "modifie_le"])


@transaction.atomic
def copier_equipe(
    projet_cible,
    equipe_source: EquipeChantier,
    *,
    nouveau_nom: str = "",
    copier_membres: bool = True,
    createur=None,
) -> tuple[EquipeChantier, list[dict]]:
    """Copie une équipe d'un chantier vers un autre (sans ses affectations de tâches)."""
    from apps.audit.services import journaliser
    from apps.core.enums import ActionAudit

    if not equipe_source.est_actif:
        raise ErreurMetier("Une équipe désactivée ne peut pas être copiée.")

    nom_demande = " ".join((nouveau_nom or "").split())
    if nom_demande:
        if EquipeChantier.objects.filter(projet=projet_cible, nom__iexact=nom_demande).exists():
            raise ErreurConflit(f"Une équipe « {nom_demande} » existe déjà sur ce projet.")
        nom_final = nom_demande
    else:
        noms_pris = {
            n.lower()
            for n in EquipeChantier.objects.filter(projet=projet_cible).values_list(
                "nom", flat=True
            )
        }
        base = equipe_source.nom[:200]
        if base.lower() not in noms_pris:
            nom_final = base
        else:
            rang = 1
            while True:
                suffixe = " (copie)" if rang == 1 else f" (copie {rang})"
                candidat = base[: 200 - len(suffixe)] + suffixe
                if candidat.lower() not in noms_pris:
                    nom_final = candidat
                    break
                rang += 1

    equipe = EquipeChantier.objects.create(
        projet=projet_cible,
        nom=nom_final,
        corps_etat=equipe_source.corps_etat,
        entreprise_partenaire=equipe_source.entreprise_partenaire,
        cree_par=createur,
    )
    avertissements: list[dict] = []
    membres_copies = 0
    if copier_membres:
        aujourd_hui = timezone.localdate()
        membres_actifs = (
            equipe_source.membres.filter(date_depart__isnull=True, personne__est_actif=True)
            .select_related("personne")
            .order_by("-est_chef", "date_arrivee", "cree_le")
        )
        chef_deja_pose = False
        for m in membres_actifs:
            est_chef = bool(m.est_chef) and not chef_deja_pose
            if (
                est_chef
                and m.personne.entreprise_partenaire_id != equipe.entreprise_partenaire_id
            ):
                est_chef = False
            if est_chef:
                chef_deja_pose = True
            _, avert = ajouter_membre(
                equipe,
                personne=m.personne,
                fonction=m.fonction,
                est_chef=est_chef,
                date_arrivee=aujourd_hui,
                createur=createur,
            )
            avertissements.extend(avert)
            membres_copies += 1

    journaliser(
        action=ActionAudit.CREATION,
        type_entite="EquipeChantier",
        entite_id=equipe.pk,
        utilisateur_id=getattr(createur, "pk", None),
        valeur_apres={
            "evenement": "COPIE_EQUIPE",
            "source_equipe_id": str(equipe_source.pk),
            "source_projet_id": str(equipe_source.projet_id),
            "projet_cible_id": str(projet_cible.pk),
            "nom": equipe.nom,
            "copier_membres": bool(copier_membres),
            "membres_copies": membres_copies,
        },
    )
    return equipe, avertissements


@transaction.atomic
def transferer_affectations_equipes_aux_feuilles(ancienne_feuille, *, auteur=None) -> int:
    """Quand une feuille reçoit des enfants, transfère ses équipes aux feuilles de travaux."""
    from apps.projets.selectors.arbre import charger_arbre

    affectations = list(
        AffectationEquipeElement.objects.filter(element=ancienne_feuille).select_related("equipe")
    )
    if not affectations:
        return 0
    arbre = charger_arbre(ancienne_feuille.projet)
    noeud = arbre.par_id.get(ancienne_feuille.pk)
    if noeud is None or arbre.est_feuille(noeud):
        return 0
    feuilles_travaux = [
        e
        for e in arbre.descendants(noeud)
        if e.est_actif
        and arbre.est_feuille(e)
        and getattr(e, "nature", "TRAVAUX") != "ETUDE"
    ]
    cibles = [e for e in feuilles_travaux if not e.cloture] or feuilles_travaux
    if not cibles:
        return 0
    transferees = 0
    for aff in affectations:
        for cible in cibles:
            if not AffectationEquipeElement.objects.filter(
                equipe=aff.equipe, element=cible
            ).exists():
                AffectationEquipeElement.objects.create(
                    equipe=aff.equipe, element=cible, cree_par=auteur
                )
                transferees += 1
        aff.delete(utilisateur=auteur)
    return transferees


@transaction.atomic
def affecter_equipe(
    equipe: EquipeChantier, element, *, createur=None
) -> tuple[AffectationEquipeElement, list[dict]]:
    """Pose l'équipe uniquement sur une tâche finale active (feuille de travaux)."""
    if element.projet_id != equipe.projet_id:
        raise ValidationError({"element_id": "Cette case n'appartient pas au projet de l'équipe."})
    if not element.est_actif:
        raise ErreurMetier("Cette tâche est désactivée.")
    if getattr(element, "nature", "TRAVAUX") == "ETUDE":
        raise ErreurMetier(
            "Une équipe ouvrière ne peut pas être affectée à une tâche d'étude technique."
        )
    if not equipe.est_actif:
        raise ErreurMetier("Cette équipe est désactivée.")
    from apps.projets.selectors.arbre import charger_arbre

    arbre = charger_arbre(element.projet, actifs_seulement=True)
    noeud = arbre.par_id.get(element.pk)
    if noeud is None or not arbre.est_feuille(noeud):
        raise ErreurMetier(
            "Une équipe ne peut être affectée qu'à une tâche finale active (sans sous-tâches)."
        )
    if AffectationEquipeElement.objects.filter(equipe=equipe, element=element).exists():
        raise ErreurConflit("Cette équipe est déjà affectée à cette case.")
    affectation = AffectationEquipeElement.objects.create(
        equipe=equipe, element=element, cree_par=createur
    )
    titulaire = arbre.titulaire_id(noeud)
    avertissements = []
    if titulaire != equipe.entreprise_partenaire_id:
        avertissements.append(
            _avertissement(
                "EXECUTANT_DIFFERENT",
                f"L'équipe est de {_nom_entreprise(equipe.entreprise_partenaire)}, alors que "
                + (
                    "cette case est exécutée par notre entreprise."
                    if titulaire is None
                    else "cette case est exécutée par un autre titulaire."
                ),
            )
        )
    return affectation, avertissements


def retirer_affectation_equipe(affectation: AffectationEquipeElement, utilisateur=None) -> None:
    affectation.delete(utilisateur=utilisateur)
