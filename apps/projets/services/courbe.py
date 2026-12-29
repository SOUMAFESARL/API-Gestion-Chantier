"""La courbe en S : le prévu, le réel, et la fin estimée (décision du 30/10/2026).

La courbe en S et ses relevés portent **exclusivement sur les travaux** (`NatureElement.TRAVAUX`) :
les branches et tâches d'études (`NatureElement.ETUDE`) disposent de leur propre suivi dans
l'espace Études & Visas et sont exclues des calculs d'avancement, de délais et de relevés.

- **Le prévu** se calcule à partir des dates et des montants des travaux : à chaque date,
  l'avancement temporel du projet (ou de la case), pesé par la valeur comme le physique (ou en
  moyenne simple si le découpage travaux n'est pas chiffré), avec repli sur le projet si le
  découpage n'a aucune date ou des dates partielles.
- **Le réel** se lit dans les relevés (`PointAvancement`), plus la valeur du jour.
- **La fin estimée** prolonge le rythme des 4 dernières semaines. Elle est seulement affichée,
  jamais appliquée aux dates. Sans progression sur la période, il n'y a pas d'estimation.

Couverture des relevés (travaux uniquement) :
- le projet entier (`element=None`) ;
- TOUS les éléments actifs de travaux (racines, regroupements intermédiaires et tâches feuilles).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import NatureElement
from apps.core.exceptions import ErreurMetier
from apps.projets.models import Element, PointAvancement
from apps.projets.selectors.arbre import Arbre, charger_arbre
from apps.projets.services.calendrier_ouvre import calendrier_projet
from apps.projets.services.indicateurs_temporels import calendrier_pour_elements
from apps.projets.services.sante_calculs import (
    calculer_arbre,
    calculer_avancement_temporel_element,
    calculer_temporels_arbre,
    compter_jours_ouvres,
    resultat_projet,
)

__all__ = ["arbre_travaux", "cases_pour_courbe", "courbe", "enregistrer_releve"]

FENETRE_RYTHME = 28
PAS_PREVU = 7
PLAFOND_JOURS_PROJECTION = 36500


def _arrondi_fini(valeur: float | None, decimales: int = 1) -> float | None:
    if valeur is None:
        return None
    f = float(valeur)
    if not math.isfinite(f):
        return None
    return round(f, decimales)


def _dates_objet(objet) -> tuple[date | None, date | None]:
    """Dates prévisionnelles courantes d'un projet ou d'un élément (repli sur la baseline)."""
    debut = objet.date_debut_prevue or objet.date_debut_baseline
    fin = objet.date_fin_prevue or objet.date_fin_baseline
    if debut and fin and fin < debut:
        # Si les dates prévisionnelles sont inversées par une saisie ancienne, vérifier la baseline.
        d_base = objet.date_debut_baseline
        f_base = objet.date_fin_baseline
        if d_base and f_base and f_base >= d_base:
            return d_base, f_base
        return debut, debut
    return debut, fin


def _calculer_jours_ouvres_paire(
    debut: date | None, fin: date | None, jour: date, calendrier
) -> tuple[int | None, int | None, float | None]:
    """Retourne `(ecoules, totaux, taux_pct)` bornés à [0, 100], bornes incluses."""
    if not debut or not fin or fin < debut:
        return None, None, None
    total = compter_jours_ouvres(debut, fin, calendrier)
    if total <= 0:
        taux = 100.0 if jour >= debut else 0.0
        return 0, 0, taux
    if jour < debut:
        return 0, total, 0.0
    if jour >= fin:
        return total, total, 100.0
    ecoules = compter_jours_ouvres(debut, jour, calendrier)
    ecoules = max(0, min(total, ecoules))
    taux = max(0.0, min(100.0, (ecoules / total) * 100.0))
    return ecoules, total, round(taux, 1)


def _temporel_projet(
    projet,
    arbre,
    resultats,
    temporels,
    jour,
    calendrier,
    *,
    preferer_prevues: bool = False,
) -> float | None:
    """Temporel du projet issu du découpage, adapté aux trois cas :
    - toutes les racines actives datées : moyenne pondérée (ou simple si non chiffrées) ;
    - dates partielles : combine les racines datées et le repli projet (s'il existe) pour les
      racines non datées, sinon moyenne sur les racines datées ;
    - aucune date dans le découpage : repli sur les dates du projet.
    """
    racines = [r for r in arbre.racines() if r.est_actif]
    propre_projet = calculer_avancement_temporel_element(
        projet, jour, calendrier, preferer_prevues=preferer_prevues
    )
    if not racines:
        return propre_projet

    avec_temporel = [(r, temporels.get(r.pk), resultats.get(r.pk)) for r in racines]
    datees = [(r, t, res) for r, t, res in avec_temporel if t is not None]
    if not datees:
        return propre_projet

    if len(datees) < len(avec_temporel) and propre_projet is not None:
        effectives = [
            (r, t if t is not None else propre_projet, res) for r, t, res in avec_temporel
        ]
    else:
        effectives = datees

    ponderees = [(t, res.poids) for _, t, res in effectives if res and res.poids]
    if ponderees:
        total = sum(p for _, p in ponderees)
        return float(round(sum(Decimal(str(t)) * p for t, p in ponderees) / total, 2))

    moyenne = sum(Decimal(str(t)) for _, t, _ in effectives) / Decimal(len(effectives))
    return float(round(moyenne, 2))


def arbre_travaux(arbre: Arbre) -> Arbre:
    """Filtre l'arbre pour ne conserver que les éléments de travaux (hors études).

    Une feuille active n'est retenue que si sa nature est `TRAVAUX`. Un parent actif n'est retenu
    que si sa nature n'est pas `ETUDE` et qu'il conserve au moins un descendant actif de travaux,
    afin qu'un regroupement ne contenant que des études ne devienne pas une fausse feuille.
    """
    gardes: list[Element] = []

    def visiter(element: Element) -> bool:
        if not element.est_actif or element.nature == NatureElement.ETUDE:
            return False
        enfants = arbre.enfants_actifs(element)
        if not enfants:
            gardes.append(element)
            return True
        enfants_gardes = False
        for enfant in enfants:
            if visiter(enfant):
                enfants_gardes = True
        if enfants_gardes:
            gardes.append(element)
            return True
        return False

    for racine in arbre.racines():
        visiter(racine)

    gardes.sort(key=lambda e: (e.profondeur, e.ordre, e.cree_le))
    return Arbre(
        projet=arbre.projet,
        elements=gardes,
        niveaux=arbre.niveaux,
        actifs_seulement=arbre.actifs_seulement,
    )


def cases_pour_courbe(arbre: Arbre) -> list[Element]:
    """Tous les éléments actifs de travaux suivis par la courbe en S :
    racines, regroupements intermédiaires et tâches feuilles de travaux.
    """
    arbre_filtre = arbre_travaux(arbre)
    return [
        e
        for e in arbre_filtre.elements
        if e.est_actif and e.nature != NatureElement.ETUDE
    ]


def enregistrer_releve(projet, jour: date | None = None) -> int:
    """Enregistre le relevé d'avancement travaux du projet et de tous ses éléments actifs travaux
    (racines, regroupements intermédiaires et tâches feuilles) en requêtes groupées."""
    jour = jour or timezone.localdate()
    arbre = arbre_travaux(charger_arbre(projet, actifs_seulement=True))
    if not arbre.elements:
        return 0
    resultats = calculer_arbre(arbre)
    calendrier = calendrier_pour_elements([projet, *arbre.elements], jour)
    temporels = calculer_temporels_arbre(arbre, resultats, jour, calendrier)
    points = [
        (
            None,
            resultat_projet(projet, arbre, resultats).physique,
            _temporel_projet(projet, arbre, resultats, temporels, jour, calendrier),
        )
    ]
    for case in cases_pour_courbe(arbre):
        resultat = resultats.get(case.pk)
        points.append((case, resultat.physique if resultat else None, temporels.get(case.pk)))

    existants = {
        p.element_id: p
        for p in PointAvancement.objects.filter(projet=projet, jour=jour)
    }
    maintenant = timezone.now()
    a_creer: list[PointAvancement] = []
    a_mettre_a_jour: list[PointAvancement] = []
    for element, physique, temporel in points:
        val_phys = None if physique is None else Decimal(str(round(physique, 2)))
        val_temp = None if temporel is None else Decimal(str(round(temporel, 2)))
        cle = element.pk if element is not None else None
        existant = existants.get(cle)
        if existant is None:
            a_creer.append(
                PointAvancement(
                    projet=projet,
                    element=element,
                    jour=jour,
                    physique=val_phys,
                    temporel=val_temp,
                )
            )
        elif existant.physique != val_phys or existant.temporel != val_temp:
            existant.physique = val_phys
            existant.temporel = val_temp
            existant.modifie_le = maintenant
            a_mettre_a_jour.append(existant)

    if a_creer:
        PointAvancement.objects.bulk_create(a_creer, ignore_conflicts=True)
    if a_mettre_a_jour:
        PointAvancement.objects.bulk_update(
            a_mettre_a_jour, ["physique", "temporel", "modifie_le"]
        )
    return len(points)


def _bornes_element(element: Element, arbre=None) -> tuple[date | None, date | None]:
    """Bornes prévues d'une case : ses dates propres et/ou l'enveloppe de ses descendants actifs."""
    d_propre, f_propre = _dates_objet(element)
    if arbre is None:
        return d_propre, f_propre
    dessous = [e for e in arbre.descendants(element) if e.est_actif]
    if not dessous:
        return d_propre, f_propre
    debuts = [d for d, _ in (_dates_objet(e) for e in dessous) if d]
    fins = [f for _, f in (_dates_objet(e) for e in dessous) if f]
    d_sub = min(debuts) if debuts else None
    f_sub = max(fins) if fins else None
    if element.dates_calculees or not (d_propre and f_propre):
        debut = d_sub or d_propre
        fin = f_sub or f_propre
    else:
        debut = min([d for d in (d_propre, d_sub) if d], default=None)
        fin = max([f for f in (f_propre, f_sub) if f], default=None)
    return debut, fin


def _bornes(objet, arbre=None) -> tuple[date | None, date | None]:
    """Les bornes prévues pour la courbe en S.

    - Pour une case (`Element`) : ses dates ou l'enveloppe de ses descendants actifs.
    - Pour le projet : proviennent du découpage :
      * si toutes les racines actives du découpage ont des dates -> enveloppe du découpage ;
      * si aucune case active du découpage n'a de dates -> repli sur les dates du projet ;
      * si dates partielles -> union avec le projet s'il est daté, sinon enveloppe des cases datées.
    """
    if isinstance(objet, Element):
        return _bornes_element(objet, arbre)

    d_proj, f_proj = _dates_objet(objet)
    if arbre is None:
        return d_proj, f_proj

    actifs = [e for e in arbre.elements if e.est_actif]
    racines = [r for r in arbre.racines() if r.est_actif]
    if not actifs or not racines:
        return d_proj, f_proj

    debuts_dec = [d for d, _ in (_dates_objet(e) for e in actifs) if d]
    fins_dec = [f for _, f in (_dates_objet(e) for e in actifs) if f]
    if not debuts_dec or not fins_dec:
        return d_proj, f_proj

    racines_bornes = [_bornes_element(r, arbre) for r in racines]
    toutes_racines_datees = all(d is not None and f is not None for d, f in racines_bornes)
    if toutes_racines_datees:
        return min(debuts_dec), max(fins_dec)

    # Dates partielles : si le projet porte ses propres dates, couvrir les deux pour ne pas
    # tronquer la courbe avant la fin prévue des branches non datées.
    if d_proj and f_proj:
        return min([*debuts_dec, d_proj]), max([*fins_dec, f_proj])
    return min(debuts_dec), max(fins_dec)


def _fin_prevue_courbe(
    projet, element: Element | None, arbre, fin_borne: date | None
) -> date | None:
    """Date de fin prévue cohérente avec la source retenue (découpage prioritaire, repli projet)."""
    if element is not None:
        return element.date_fin_prevue or fin_borne
    actifs = [e for e in arbre.elements if e.est_actif]
    racines = [r for r in arbre.racines() if r.est_actif]
    fins_dec = [e.date_fin_prevue for e in actifs if e.date_fin_prevue]
    if not fins_dec:
        return projet.date_fin_prevue
    racines_bornes = [_bornes_element(r, arbre) for r in racines]
    if racines and all(d is not None and f is not None for d, f in racines_bornes):
        return max(fins_dec)
    if projet.date_fin_prevue:
        return max(*fins_dec, projet.date_fin_prevue)
    return max(fins_dec)


def courbe(projet, element: Element | None = None, aujourdhui: date | None = None) -> dict:
    """Le prévu, le réel, le taux de délai et la fin estimée des travaux (100 % lecture pure)."""
    aujourdhui = aujourdhui or timezone.localdate()
    arbre = arbre_travaux(charger_arbre(projet, actifs_seulement=True))
    if element is not None:
        if element.pk not in arbre.par_id:
            raise ErreurMetier(
                _("La courbe en S porte uniquement sur les travaux et exclut les études.")
            )
        element = arbre.par_id[element.pk]
    resultats = calculer_arbre(arbre)
    cible = element or projet
    debut, fin = _bornes(cible, arbre)
    fin_prevue = _fin_prevue_courbe(projet, element, arbre, fin)

    res_cible = (
        resultat_projet(projet, arbre, resultats)
        if element is None
        else resultats.get(element.pk)
    )
    avancement_partiel = bool(res_cible.partiel) if res_cible else False

    def physique_actuel():
        return res_cible.physique if res_cible else None

    # Calendrier couvrant toutes les bornes utiles (prévisionnelles, contractuelles et jour J).
    debut_cont = getattr(cible, "date_debut_contractuelle", None) or getattr(
        cible, "date_debut_baseline", None
    )
    fin_cont = getattr(cible, "date_fin_contractuelle", None) or getattr(
        cible, "date_fin_baseline", None
    )
    dates_cal = [
        d for d in (debut, fin, fin_prevue, debut_cont, fin_cont, aujourdhui) if d is not None
    ]
    calendrier = calendrier_projet(projet, min(dates_cal), max(dates_cal))

    # Le prévu, une valeur par semaine du début à la fin, plus la fin elle-même.
    prevu = []
    if debut and fin and fin >= debut:
        jours = [debut + timedelta(days=n) for n in range(0, (fin - debut).days + 1, PAS_PREVU)]
        if jours[-1] != fin:
            jours.append(fin)
        for jour in jours:
            temporels = calculer_temporels_arbre(
                arbre, resultats, jour, calendrier, preferer_prevues=True
            )
            valeur = (
                _temporel_projet(
                    projet,
                    arbre,
                    resultats,
                    temporels,
                    jour,
                    calendrier,
                    preferer_prevues=True,
                )
                if element is None
                else temporels.get(element.pk)
            )
            val_finie = _arrondi_fini(valeur, 1)
            prevu.append(
                {
                    "date": jour,
                    "valeur": max(0.0, min(100.0, val_finie)) if val_finie is not None else None,
                }
            )

    # Le réel : uniquement en lecture depuis `PointAvancement` existants (< aujourdhui).
    releves = PointAvancement.objects.filter(
        projet=projet, element=element, jour__lt=aujourdhui
    ).order_by("jour")
    reel = [
        {"date": p.jour, "valeur": max(0.0, min(100.0, _arrondi_fini(float(p.physique), 1) or 0.0))}
        for p in releves
        if p.physique is not None and math.isfinite(float(p.physique))
    ]
    actuel = physique_actuel()
    actuel_fini = _arrondi_fini(actuel, 1)
    if actuel_fini is not None:
        actuel_fini = max(0.0, min(100.0, actuel_fini))
        # Point d'ancrage à 0 % au début du projet/case pour tracer la droite dès le 1er relevé.
        if debut and debut < aujourdhui and (not reel or reel[0]["date"] > debut):
            reel.insert(0, {"date": debut, "valeur": 0.0})
        reel.append({"date": aujourdhui, "valeur": actuel_fini})

    # Taux d'écoulement des délais (prévisionnel plafonné à 100 % et contractuel).
    jours_ouvres_ecoules, jours_ouvres_totaux, taux_ratio_prevu = _calculer_jours_ouvres_paire(
        debut, fin_prevue, aujourdhui, calendrier
    )
    temporels_jour = calculer_temporels_arbre(
        arbre, resultats, aujourdhui, calendrier, preferer_prevues=True
    )
    taux_temporel_jour = (
        _temporel_projet(
            projet,
            arbre,
            resultats,
            temporels_jour,
            aujourdhui,
            calendrier,
            preferer_prevues=True,
        )
        if element is None
        else temporels_jour.get(element.pk)
    )
    taux_delai_prev = _arrondi_fini(taux_temporel_jour, 1)
    if taux_delai_prev is None:
        taux_delai_prev = taux_ratio_prevu
    if taux_delai_prev is not None:
        taux_delai_prev = max(0.0, min(100.0, taux_delai_prev))

    taux_delai_contractuel = _calculer_jours_ouvres_paire(
        debut_cont, fin_cont, aujourdhui, calendrier
    )[2]

    ecart_physique_delai = (
        _arrondi_fini(actuel_fini - taux_delai_prev, 1)
        if actuel_fini is not None and taux_delai_prev is not None
        else None
    )
    jours_restants = (fin_prevue - aujourdhui).days if fin_prevue else None
    jours_depassement = max(0, (aujourdhui - fin_prevue).days) if fin_prevue else 0

    # La fin estimée : rythme des 4 dernières semaines (ou depuis le dernier point), jusqu'à 100 %.
    fin_estimee, rythme = None, None
    depart = aujourdhui - timedelta(days=FENETRE_RYTHME)
    anciens = [p for p in reel if p["date"] >= depart]
    if len(anciens) < 2 and len(reel) >= 2:
        anciens = [reel[-2], reel[-1]]
    if actuel_fini is not None and len(anciens) >= 2:
        premier = anciens[0]
        ecart_jours = (aujourdhui - premier["date"]).days
        if ecart_jours >= 7:
            par_jour = (actuel_fini - premier["valeur"]) / ecart_jours
            rythme = _arrondi_fini(par_jour * 7, 2)
            if par_jour > 1e-6 and actuel_fini < 100:
                try:
                    jours_projection = math.ceil((100.0 - actuel_fini) / par_jour)
                    if 0 < jours_projection <= PLAFOND_JOURS_PROJECTION:
                        fin_estimee = aujourdhui + timedelta(days=jours_projection)
                except (OverflowError, ValueError):
                    fin_estimee = None

    return {
        "element_id": str(element.pk) if element else None,
        "debut": debut,
        "fin_prevue": fin_prevue,
        "fin_contractuelle": cible.date_fin_contractuelle,
        "prevu": prevu,
        "reel": reel,
        # Points par semaine sur les 4 dernières semaines ; None : pas assez de relevés.
        "rythme_par_semaine": rythme,
        # Affichée seulement, jamais appliquée aux dates.
        "fin_estimee": fin_estimee,
        # Indicateurs serveur de taux d'écoulement des délais (plafonnés à 100 %).
        "avancement_physique_pct": actuel_fini,
        "avancement_partiel": avancement_partiel,
        "taux_delai_previsionnel_pct": taux_delai_prev,
        "taux_delai_contractuel_pct": taux_delai_contractuel,
        "ecart_physique_delai_pts": ecart_physique_delai,
        "jours_ouvres_ecoules": jours_ouvres_ecoules,
        "jours_ouvres_totaux": jours_ouvres_totaux,
        "jours_restants": jours_restants,
        "jours_depassement": jours_depassement,
    }
