"""Relancer une ligne du journal : réclamer un rapport, ou une signature.

Une ligne, c'est un chantier, un rédacteur, un jour : chacun écrit son propre rapport, sur sa
partie du projet (30/10/2026). Selon où elle en est, la relance va :

- au **rédacteur** si son rapport manque, reste en brouillon ou a été rejeté — à lui seul ;
- aux **validateurs encore attendus** si le rapport est soumis ;
- aux **approbateurs encore attendus** s'il est validé.

Rédacteurs, validateurs et approbateurs sont ceux qui en ont la permission sur le projet
(`fonctions`), jamais un nom de rôle.

Un rapport approuvé n'attend plus personne : il ne se relance pas.

**Une relance par ligne et par jour** (décision du 14/10/2026). La seconde
demande du même jour rend la première sans renvoyer d'e-mail : un bouton
pressé deux fois, ou la tâche de 17 h 30 passant après une relance manuelle,
ne harcèle personne.
"""

import logging
import re
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from apps.audit.services import journaliser
from apps.chantier.models import JournalChantier, RelanceJournal
from apps.chantier.services import signatures
from apps.chantier.services.fonctions import REDIGER, titulaires
from apps.chantier.services.journal import (
    aujourdhui,
    premier_jour_rapport,
    statut_journal,
)
from apps.chantier.services.postes import (
    infos_poste,
    memes_postes,
    normaliser_code_poste,
    postes_attendus_pour_perimetre,
    postes_du_projet,
    tous_postes_du_projet,
)
from apps.core.emails import adresse_frontend, envoyer
from apps.core.enums import ActionAudit
from apps.core.exceptions import ErreurMetier
from apps.projets.models.calendrier import SemaineType
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.services.calendrier_ouvre import (
    Calendrier,
    calendrier_projet,
)

logger = logging.getLogger(__name__)

#: Les chantiers dont le journal attend un rapport chaque jour ouvré.
STATUTS_SUIVIS = ("EN_COURS", "EN_RETARD", "CRITIQUE")
HEURE_RELANCE_DEFAUT = "17:30"
DELAI_ESCALADE_MINUTES = 30
_FORMAT_HEURE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _ajouter_minutes(heure_str: str, minutes: int) -> str:
    """Ajoute `minutes` à une heure HH:MM, bornée à 23:59."""
    propre = heure_str.strip() if _FORMAT_HEURE.match(heure_str.strip()) else HEURE_RELANCE_DEFAUT
    heures, mins = (int(part) for part in propre.split(":"))
    total = min(23 * 60 + 59, max(0, heures * 60 + mins + minutes))
    return f"{total // 60:02d}:{total % 60:02d}"


def horaires_relance_jour(
    jour: date | None = None, projet=None, poste: str | None = None
) -> tuple[str, str]:
    """Rend `(heure_relance, heure_escalade)` pour `jour` (poste du chantier ou entreprise)."""
    cible_jour = jour or aujourdhui()
    brut = ""
    if projet is not None:
        try:
            if poste:
                brut = str(infos_poste(projet, poste, cible_jour).get("fin") or "")
            else:
                postes = postes_du_projet(projet, cible_jour)
                if postes:
                    brut = str(postes[0].get("fin") or "")
        except Exception:
            brut = ""
    if not brut:
        try:
            brut = str(SemaineType.courante().horaires_du_jour(cible_jour).get("heure_fin") or "")
        except Exception:
            brut = ""
    heure_relance = brut.strip() if _FORMAT_HEURE.match(brut.strip()) else HEURE_RELANCE_DEFAUT
    return heure_relance, _ajouter_minutes(heure_relance, DELAI_ESCALADE_MINUTES)

ETAPE_EXTERNE = {
    "CC": "REDACTION",
    "CT": "VALIDATION",
    "CP": "APPROBATION",
}


class RelanceSansDestinataire(ErreurMetier):
    code_metier = "regle_metier"
    default_detail = (
        "Personne n'occupe cette fonction sur le chantier : il n'y a personne à relancer."
    )


class RelanceNonEnvoyee(ErreurMetier):
    status_code = 503
    code_metier = "service_indisponible"
    default_detail = "La relance n'a pas pu partir par e-mail. Réessayez dans un instant."


def journal_de_la_ligne(
    projet, date_rapport: date, redacteur=None, poste: str | None = None
) -> JournalChantier | None:
    qs = JournalChantier.objects.select_related("rapport", "rapport__auteur").filter(
        rapport__projet=projet,
        rapport__date_rapport=date_rapport,
        rapport__supprime_le__isnull=True,
    )
    if redacteur is not None:
        qs = qs.filter(rapport__auteur=redacteur)
    if poste is None:
        return qs.first()
    poste_norm = normaliser_code_poste(poste)
    postes_proj = tous_postes_du_projet(projet, date_rapport)
    candidats = list(qs)
    for j in candidats:
        if normaliser_code_poste(j.rapport.poste) == poste_norm:
            return j
    for j in candidats:
        if memes_postes(projet, j.rapport.poste, poste_norm, date_rapport, postes=postes_proj):
            return j
    return None


def cible(projet, journal: JournalChantier | None, redacteur=None) -> tuple[str, list]:
    """L'étape attendue sur la ligne (code interne 2 car. pour RelanceJournal), et les personnes."""
    from apps.accounts.models import Utilisateur

    statut = statut_journal(journal) if journal else None
    if statut in ("APPROUVE", "APPROUVE_CP"):
        raise ErreurMetier("Ce rapport est approuvé : il n'y a personne à relancer.")
    if statut in ("SOUMIS", "VALIDE", "VALIDE_CT"):
        restants = signatures.attendus_restants(journal)
        personnes = list(Utilisateur.objects.filter(pk__in=restants))
        return ("CT" if statut == "SOUMIS" else "CP"), _sans_doublon(personnes)
    if journal and journal.rapport.auteur_id:
        return "CC", [journal.rapport.auteur]
    if redacteur is not None:
        return "CC", _sans_doublon([redacteur])
    return "CC", _sans_doublon([t.utilisateur for t in titulaires(projet, REDIGER)])


def _sans_doublon(personnes: list) -> list:
    vus, uniques = set(), []
    for personne in personnes:
        if personne.id not in vus and personne.email:
            vus.add(personne.id)
            uniques.append(personne)
    return uniques


def relance_du_jour(
    projet, date_rapport: date, redacteur=None, poste: str = "JOURNEE"
) -> RelanceJournal | None:
    return RelanceJournal.objects.filter(
        projet=projet,
        date_rapport=date_rapport,
        redacteur=redacteur,
        poste=normaliser_code_poste(poste),
        jour=aujourdhui(),
    ).first()


def verifier_ligne(
    projet,
    date_rapport: date,
    journal: JournalChantier | None,
    calendrier: Calendrier | None = None,
) -> None:
    """Une ligne qui n'existe pas dans le journal ne se relance pas."""
    if date_rapport > aujourdhui():
        raise ErreurMetier("Un rapport futur ne se réclame pas.")
    if journal is None:
        if projet.statut not in STATUTS_SUIVIS:
            raise ErreurMetier("Ce chantier n'attend pas de rapport journalier.")
        cal = calendrier or calendrier_projet(projet, date_rapport, date_rapport)
        if not cal.est_ouvre(date_rapport):
            raise ErreurMetier(
                "Aucun rapport n'est attendu ce jour : "
                "il n'est pas ouvré dans le calendrier du chantier."
            )


@transaction.atomic
def relancer(
    *,
    projet,
    date_rapport: date,
    redacteur=None,
    poste: str = "JOURNEE",
    utilisateur=None,
    automatique: bool = False,
    calendrier: Calendrier | None = None,
):
    """Relance la ligne (par poste) ; rend la relance du jour, existante ou nouvelle."""
    poste_norm = normaliser_code_poste(poste)
    existante = relance_du_jour(projet, date_rapport, redacteur, poste_norm)
    if existante:
        return existante

    journal = journal_de_la_ligne(projet, date_rapport, redacteur, poste=poste_norm)
    verifier_ligne(projet, date_rapport, journal, calendrier=calendrier)
    etape, destinataires = cible(projet, journal, redacteur)
    if not destinataires:
        raise RelanceSansDestinataire()

    relance = RelanceJournal.objects.create(
        projet=projet,
        date_rapport=date_rapport,
        poste=poste_norm,
        redacteur=redacteur,
        jour=aujourdhui(),
        journal=journal,
        etape=etape,
        automatique=automatique,
        cree_par=utilisateur,
    )
    relance.destinataires.set(destinataires)
    if journal:
        journal.relance_le = relance.cree_le
        journal.save(update_fields=["relance_le", "modifie_le"])

    envoyes = sum(_envoyer(relance, personne) for personne in destinataires)
    if not envoyes:
        raise RelanceNonEnvoyee()

    journaliser(
        action=ActionAudit.CREATION,
        type_entite="RelanceJournal",
        entite_id=relance.id,
        utilisateur_id=getattr(utilisateur, "id", None),
        valeur_apres={
            "projet": str(projet.id),
            "date_rapport": date_rapport.isoformat(),
            "poste": poste_norm,
            "redacteur": str(redacteur.pk) if redacteur else None,
            "etape": ETAPE_EXTERNE.get(etape, etape),
            "automatique": automatique,
            "destinataires": [str(personne.id) for personne in destinataires],
        },
    )
    return relance


def _envoyer(relance: RelanceJournal, personne) -> bool:
    """Un e-mail par personne : les destinataires ne voient pas les adresses des autres."""
    projet = relance.projet
    poste_norm = normaliser_code_poste(getattr(relance, "poste", "JOURNEE"))
    info_poste = infos_poste(projet, poste_norm, relance.date_rapport)
    suffixe_poste = f" ({info_poste['libelle']})" if poste_norm != "JOURNEE" else ""
    if relance.etape == "CC":
        jour_iso = relance.date_rapport.isoformat()
        param_poste = f"&poste={poste_norm}" if poste_norm != "JOURNEE" else ""
        lien = f"{adresse_frontend()}/rapports/saisie/{projet.id}?date={jour_iso}{param_poste}"
    else:
        lien = f"{adresse_frontend()}/rapports/{relance.journal.rapport_id}"
    jour = relance.date_rapport.strftime("%d/%m/%Y")
    sujet = {
        "CC": f"Rapport journalier attendu — {projet.nom} — {jour}{suffixe_poste}",
        "CT": f"Rapport journalier à valider — {projet.nom} — {jour}{suffixe_poste}",
        "CP": f"Rapport journalier à approuver — {projet.nom} — {jour}{suffixe_poste}",
    }[relance.etape]
    envoye = envoyer(
        "relance_journal",
        sujet,
        personne.email,
        {
            "prenom": personne.prenom,
            "etape": relance.etape,
            "projet_nom": projet.nom,
            "projet_reference": projet.reference,
            "date_rapport": relance.date_rapport,
            "poste": poste_norm,
            "poste_libelle": info_poste["libelle"],
            "automatique": relance.automatique,
            "lien": lien,
        },
    )
    if not envoye:
        logger.warning("Relance %s non envoyée à %s", relance.id, personne.id)
    return envoye


def relancer_rapports_manquants(
    jour: date | None = None,
    *,
    respecter_horaire: bool = False,
    heure_courante: str | None = None,
) -> dict:
    """Relance automatique calée sur la fin de chaque poste configuré sur le chantier.

    - Poste diurne : vérifie `jour` dès que `heure_courante >= fin`.
    - Poste de nuit (`chevauche_minuit=True`) en mode horaire sur `aujourdhui()` :
      vérifie la veille (`jour - 1`) dès que `heure_courante >= fin` (le poste de nuit
      commencé hier vient de se terminer ce matin).
    """
    from apps.projets.models import Projet

    jour = jour or aujourdhui()
    veille = jour - timedelta(days=1)
    est_aujourdhui = jour == aujourdhui()
    maintenant_hhmm = heure_courante or timezone.localtime().strftime("%H:%M")
    bilan = {"relances": 0, "deja_relances": 0, "sans_destinataire": 0, "echecs": 0}
    for projet in Projet.objects.filter(statut__in=STATUTS_SUIVIS).select_related("chef_projet"):
        cal = calendrier_projet(projet, veille, jour)
        premier = premier_jour_rapport(projet)
        postes_proj = postes_du_projet(projet, jour)
        arbre = charger_arbre(projet)
        tous_titulaires = titulaires(projet, REDIGER)
        cibles_redacteurs = [
            (t.utilisateur, t.chemins) for t in tous_titulaires
        ] or [(None, ())]

        for redacteur, chemins in cibles_redacteurs:
            postes_jour = postes_attendus_pour_perimetre(
                projet, arbre, chemins=chemins, jour=jour, postes=postes_proj
            )
            if respecter_horaire and est_aujourdhui:
                postes_veille = postes_attendus_pour_perimetre(
                    projet, arbre, chemins=chemins, jour=veille, postes=postes_proj
                )
                cibles_postes = [
                    (p, jour) for p in postes_jour if not p.get("chevauche_minuit")
                ] + [
                    (p, veille) for p in postes_veille if p.get("chevauche_minuit")
                ]
            else:
                cibles_postes = [(p, jour) for p in postes_jour]

            for p, date_cible in cibles_postes:
                code_p = p["code"]
                heure_fin_p = str(p.get("fin") or HEURE_RELANCE_DEFAUT).strip()
                if not _FORMAT_HEURE.match(heure_fin_p):
                    heure_fin_p = HEURE_RELANCE_DEFAUT
                if respecter_horaire and est_aujourdhui and maintenant_hhmm < heure_fin_p:
                    continue

                if not cal.est_ouvre(date_cible):
                    continue
                if date_cible < premier:
                    continue

                journal = journal_de_la_ligne(projet, date_cible, redacteur, poste=code_p)
                if journal and journal.rapport.statut != "BROUILLON":
                    continue
                if relance_du_jour(projet, date_cible, redacteur, poste=code_p):
                    bilan["deja_relances"] += 1
                    continue
                try:
                    relancer(
                        projet=projet,
                        date_rapport=date_cible,
                        redacteur=redacteur,
                        poste=code_p,
                        automatique=True,
                        calendrier=cal,
                    )
                    bilan["relances"] += 1
                except RelanceSansDestinataire:
                    bilan["sans_destinataire"] += 1
                except ErreurMetier as erreur:
                    logger.warning(
                        "Relance automatique impossible pour %s (%s) : %s",
                        projet.id,
                        code_p,
                        erreur,
                    )
                    bilan["echecs"] += 1
    return bilan
