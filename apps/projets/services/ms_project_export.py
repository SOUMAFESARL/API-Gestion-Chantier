"""Export Microsoft Project (.xml MSPDI) neutre et 100 % marque blanche (B5-D1).

Produit un fichier XML conforme au schéma MSPDI (`http://schemas.microsoft.com/project`)
exploitable directement dans Microsoft Project, LibreOffice / ProjectLibre ou lors d'un
réimport comparatif dans l'application :
- aucune mention « CCD » ou « CCD Digital » n'apparaît dans le document ;
- respect strict du périmètre de visibilité (`visibilite`) et du droit `peut_voir_montants` ;
- calendrier hebdomadaire (`SemaineType`), jours fériés nationaux (`JourFerie`) et
  exceptions entreprise (`ExceptionCalendrier`) ;
- hiérarchie complète des tâches (`WBS`, `OutlineNumber`, `OutlineLevel`, `Summary`,
  `Milestone`, `Start`, `Finish`, `Duration`, `Baseline`), dépendances `FS/SS/FF/SF`
  avec décalage (`LinkLag`), ressources (équipes, engins, matériaux) et affectations.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.utils import timezone

from apps.audit.services import journaliser
from apps.core.droits import peut_voir_montants
from apps.core.enums import ActionAudit
from apps.entreprises.selectors import entreprise_courante
from apps.projets.models import (
    AffectationEquipeElement,
    Dependance,
    ExceptionCalendrier,
    ModeMesure,
    Projet,
    SemaineType,
    TypeDependance,
)
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.selectors.arbre_api import COMPLET, visibilite
from apps.projets.services.calendrier_ouvre import (
    CALENDRIER_PAR_DEFAUT_SEMAINE,
    Calendrier,
)
from apps.projets.services.indicateurs_temporels import calendrier_pour_elements
from apps.projets.services.sante_calculs import calculer_arbre, compter_jours_ouvres
from apps.referentiels.models import JourFerie
from apps.stock.models import BesoinMateriauElement, MobilisationEquipement

__all__ = ["exporter_ms_project_xml"]

_NS_MSPDI = "http://schemas.microsoft.com/project"

# Inverse exact de `TYPES_LIENS_MS_PROJECT` dans `ms_project.py`.
_TYPE_LIEN_VERS_MSPDI = {
    TypeDependance.FF: "0",
    TypeDependance.FS: "1",
    TypeDependance.SF: "2",
    TypeDependance.SS: "3",
}

# weekday (0=Lundi .. 6=Dimanche) -> MSPDI DayType (1=Dimanche .. 7=Samedi).
_WEEKDAY_VERS_DAY_TYPE = {
    6: ("1", "dimanche"),
    0: ("2", "lundi"),
    1: ("3", "mardi"),
    2: ("4", "mercredi"),
    3: ("5", "jeudi"),
    4: ("6", "vendredi"),
    5: ("7", "samedi"),
}

_FIELD_SOURCE_ID = "188743731"  # Task Text1 (identifiant technique neutre)
_FIELD_NATURE_TACHE = "188743732"  # Task Text2 (nature / niveau)
_FIELD_TYPE_RESSOURCE = "205520904"  # Resource Text1 (EQUIPE / EQUIPEMENT / MATERIAU)


def _el(parent: ET.Element, tag: str, text: Any = None) -> ET.Element:
    noeud = ET.SubElement(parent, f"{{{_NS_MSPDI}}}{tag}")
    if text is not None:
        noeud.text = str(text)
    return noeud


def _slug_fichier(valeur: str, secours: str = "projet") -> str:
    nettoye = re.sub(r"[^A-Za-z0-9._-]+", "-", (valeur or "").strip()).strip("-._")
    return (nettoye or secours)[:80]


def _minutes_entre(heure_deb: str, heure_fin: str) -> int:
    try:
        hd, md = (int(p) for p in heure_deb.split(":")[:2])
        hf, mf = (int(p) for p in heure_fin.split(":")[:2])
        diff = (hf * 60 + mf) - (hd * 60 + md)
        return diff if diff > 0 else 480
    except (ValueError, AttributeError):
        return 480


def _heure_mspdi(hhmm: str, defaut: str = "08:00") -> str:
    propre = (hhmm or defaut).strip()
    if len(propre) == 5 and propre[2] == ":":
        return f"{propre}:00"
    if len(propre) == 8 and propre[2] == ":" and propre[5] == ":":
        return propre
    return f"{defaut}:00"


def _duree_iso(minutes_totales: int) -> str:
    if minutes_totales <= 0:
        return "PT0H0M0S"
    heures, minutes = divmod(int(minutes_totales), 60)
    return f"PT{heures}H{minutes}M0S"


def _duree_tache_minutes(
    debut: date | None,
    fin: date | None,
    *,
    est_jalon: bool,
    calendrier: Calendrier,
    minutes_par_jour: int,
) -> int:
    if est_jalon:
        return 0
    if debut is None or fin is None:
        return minutes_par_jour
    if fin < debut:
        return minutes_par_jour
    nb_jours = compter_jours_ouvres(debut, fin, calendrier)
    if nb_jours <= 0:
        nb_jours = max(1, (fin - debut).days + 1)
    return nb_jours * minutes_par_jour


def _dt_debut(d: date | None, heure: str) -> str | None:
    if d is None:
        return None
    return f"{d.isoformat()}T{heure}"


def _dt_fin(d: date | None, heure: str) -> str | None:
    if d is None:
        return None
    return f"{d.isoformat()}T{heure}"


def _cout_entier_centimes(val: Any) -> int | None:
    if val is None:
        return None
    try:
        entier = int(val)
    except (TypeError, ValueError):
        return None
    return entier if entier > 0 else None


def _ajouter_bloc_calendrier(
    racine: ET.Element,
    *,
    nom_calendrier: str,
    jours_semaine: frozenset[int],
    horaires: dict[str, dict[str, str]],
    exceptions_triees: list[tuple[date, bool, str]],
) -> None:
    cals = _el(racine, "Calendars")
    cal = _el(cals, "Calendar")
    _el(cal, "UID", "1")
    _el(cal, "Name", nom_calendrier)
    _el(cal, "IsBaseCalendar", "1")
    _el(cal, "IsBaselineCalendar", "0")
    _el(cal, "BaseCalendarUID", "-1")

    wds = _el(cal, "WeekDays")
    for wd_idx in (6, 0, 1, 2, 3, 4, 5):  # Dimanche (1) -> Samedi (7)
        day_type, cle_jour = _WEEKDAY_VERS_DAY_TYPE[wd_idx]
        ouvre = wd_idx in jours_semaine
        wd = _el(wds, "WeekDay")
        _el(wd, "DayType", day_type)
        _el(wd, "DayWorking", "1" if ouvre else "0")
        if ouvre:
            plage = horaires.get(cle_jour) or {"debut": "08:00", "fin": "17:00"}
            wts = _el(wd, "WorkingTimes")
            wt = _el(wts, "WorkingTime")
            _el(wt, "FromTime", _heure_mspdi(plage.get("debut", "08:00"), "08:00"))
            _el(wt, "ToTime", _heure_mspdi(plage.get("fin", "17:00"), "17:00"))

    if exceptions_triees:
        excs = _el(cal, "Exceptions")
        for d_exc, est_ouvre, motif in exceptions_triees:
            exc = _el(excs, "Exception")
            _el(exc, "EnteredByOccurrences", "0")
            tp = _el(exc, "TimePeriod")
            _el(tp, "FromDate", f"{d_exc.isoformat()}T00:00:00")
            _el(tp, "ToDate", f"{d_exc.isoformat()}T23:59:00")
            _el(exc, "Occurrences", "1")
            _el(exc, "Name", motif or ("Jour travaillé" if est_ouvre else "Jour chômé"))
            _el(exc, "Type", "1")
            _el(exc, "Period", "1")
            _el(exc, "DayWorking", "1" if est_ouvre else "0")
            if est_ouvre:
                cle = _WEEKDAY_VERS_DAY_TYPE[d_exc.weekday()][1]
                plage = horaires.get(cle) or {"debut": "08:00", "fin": "17:00"}
                wts = _el(exc, "WorkingTimes")
                wt = _el(wts, "WorkingTime")
                _el(wt, "FromTime", _heure_mspdi(plage.get("debut", "08:00"), "08:00"))
                _el(wt, "ToTime", _heure_mspdi(plage.get("fin", "17:00"), "17:00"))


def exporter_ms_project_xml(
    projet: Projet,
    utilisateur,
    request=None,
    *,
    inclure_avancement: bool = False,
    inclure_couts: bool = False,
) -> tuple[bytes, str]:
    """Génère l'export XML Microsoft Project (.xml MSPDI) neutre pour un projet."""
    voir_montants = peut_voir_montants(utilisateur, request)
    autoriser_couts = bool(inclure_couts and voir_montants)

    entreprise = getattr(projet, "entreprise", None) or entreprise_courante()
    nom_client = (
        getattr(entreprise, "nom_commercial", "")
        or getattr(entreprise, "raison_sociale", "")
        or ""
    ).strip()

    nom_utilisateur = ""
    if utilisateur is not None and getattr(utilisateur, "is_authenticated", False):
        nom_utilisateur = (
            getattr(utilisateur, "nom_complet", "")
            or f"{getattr(utilisateur, 'prenom', '')} {getattr(utilisateur, 'nom', '')}".strip()
            or getattr(utilisateur, "email", "")
            or ""
        ).strip()
    auteur_xml = nom_utilisateur or nom_client

    arbre = charger_arbre(projet, actifs_seulement=True)
    acces = visibilite(arbre, utilisateur, request)
    aujourdhui = timezone.localdate()
    calendrier = calendrier_pour_elements([projet, *arbre.elements], aujourdhui)
    resultats = calculer_arbre(arbre)
    numeros = arbre.numerotation()

    # Semaine type & horaires de l'entreprise
    semaine = None
    if entreprise is not None:
        semaine = (
            SemaineType.objects.filter(entreprise=entreprise, supprime_le__isnull=True)
            .order_by("cree_le")
            .first()
        )
    if semaine is None:
        semaine = SemaineType.courante()

    if semaine is not None:
        jours_semaine = semaine.jours_travailles() or CALENDRIER_PAR_DEFAUT_SEMAINE
        horaires = semaine.horaires_normalises()
    else:
        jours_semaine = CALENDRIER_PAR_DEFAUT_SEMAINE
        horaires = SemaineType().horaires_normalises()

    minutes_jours = []
    debuts_h = []
    fins_h = []
    for wd_idx in sorted(jours_semaine):
        cle = _WEEKDAY_VERS_DAY_TYPE[wd_idx][1]
        plage = horaires.get(cle) or {"debut": "08:00", "fin": "17:00"}
        d_h = plage.get("debut", "08:00")
        f_h = plage.get("fin", "17:00")
        debuts_h.append(_heure_mspdi(d_h, "08:00"))
        fins_h.append(_heure_mspdi(f_h, "17:00"))
        minutes_jours.append(_minutes_entre(d_h, f_h))

    minutes_par_jour = round(sum(minutes_jours) / len(minutes_jours)) if minutes_jours else 480
    minutes_par_semaine = sum(minutes_jours) if minutes_jours else minutes_par_jour * 5
    heure_debut_def = min(debuts_h) if debuts_h else "08:00:00"
    heure_fin_def = max(fins_h) if fins_h else "17:00:00"

    # Collecte DFS ordonnée des tâches visibles
    noeuds_ordonnes: list[tuple[Any, int, bool, bool]] = []

    def parcourir(noeud, niveau: int) -> None:
        if noeud.pk not in acces:
            return
        est_complet = acces[noeud.pk] == COMPLET
        est_feuille = arbre.est_feuille(noeud)
        noeuds_ordonnes.append((noeud, niveau, est_complet, est_feuille))
        for enf in arbre.enfants(noeud):
            parcourir(enf, niveau + 1)

    for racine_elem in arbre.racines():
        parcourir(racine_elem, 1)

    uid_par_pk: dict[Any, int] = {}
    for uid, (noeud, _niv, _comp, _feuil) in enumerate(noeuds_ordonnes, start=1):
        uid_par_pk[noeud.pk] = uid

    # Bornes projet
    toutes_dates: list[date] = []
    for d in (
        projet.date_debut_prevue,
        projet.date_fin_prevue,
        projet.date_debut_baseline,
        projet.date_fin_baseline,
    ):
        if d is not None:
            toutes_dates.append(d)
    for noeud, _niv, est_complet, _feuil in noeuds_ordonnes:
        if not est_complet:
            continue
        for d in (
            noeud.date_debut_prevue,
            noeud.date_fin_prevue,
            noeud.date_debut_baseline,
            noeud.date_fin_baseline,
        ):
            if d is not None:
                toutes_dates.append(d)

    min_date = min(toutes_dates) if toutes_dates else aujourdhui
    max_date = max(toutes_dates) if toutes_dates else aujourdhui

    # Jours fériés & exceptions sur la fenêtre utile
    exceptions_map: dict[date, tuple[bool, str]] = {}
    pays_code = (getattr(entreprise, "pays", "") or "CI").strip().upper() or "CI"
    fenetre_deb = min_date - timedelta(days=30)
    fenetre_fin = max_date + timedelta(days=365)

    for jf in JourFerie.objects.filter(
        pays=pays_code,
        date_ferie__gte=fenetre_deb,
        date_ferie__lte=fenetre_fin,
    ):
        exceptions_map[jf.date_ferie] = (False, jf.libelle or "Jour férié")

    if entreprise is not None:
        for exc in ExceptionCalendrier.objects.filter(
            entreprise=entreprise,
            supprime_le__isnull=True,
            date__gte=fenetre_deb,
            date__lte=fenetre_fin,
        ):
            exceptions_map[exc.date] = (bool(exc.ouvre), exc.motif or "")

    exceptions_triees = [
        (d_exc, est_ouvre, motif) for d_exc, (est_ouvre, motif) in sorted(exceptions_map.items())
    ]

    # Dépendances entre tâches visibles en entier
    liens_par_successeur: dict[Any, list[Dependance]] = {}
    dependances = Dependance.objects.filter(projet=projet, supprime_le__isnull=True).order_by(
        "cree_le"
    )
    for lien in dependances:
        if (
            lien.predecesseur_id in uid_par_pk
            and lien.successeur_id in uid_par_pk
            and acces.get(lien.predecesseur_id) == COMPLET
            and acces.get(lien.successeur_id) == COMPLET
        ):
            liens_par_successeur.setdefault(lien.successeur_id, []).append(lien)

    # Construction XML MSPDI
    ET.register_namespace("", _NS_MSPDI)
    racine = ET.Element(f"{{{_NS_MSPDI}}}Project")
    ref_saine = _slug_fichier(projet.reference or projet.nom, "planning")
    nom_fichier = f"planning-{ref_saine}.xml"
    maintenant_iso = timezone.localtime().replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")

    proj_deb = projet.date_debut_prevue or min_date
    proj_fin = projet.date_fin_prevue or max_date
    if proj_fin < proj_deb:
        proj_fin = proj_deb

    _el(racine, "SaveVersion", "14")
    _el(racine, "Name", nom_fichier)
    _el(racine, "Title", f"{projet.reference} - {projet.nom}" if projet.reference else projet.nom)
    _el(racine, "Company", nom_client)
    _el(racine, "Author", auteur_xml)
    _el(racine, "CreationDate", maintenant_iso)
    _el(racine, "LastSaved", maintenant_iso)
    _el(racine, "ScheduleFromStart", "1")
    _el(racine, "StartDate", _dt_debut(proj_deb, heure_debut_def))
    _el(racine, "FinishDate", _dt_fin(proj_fin, heure_fin_def))
    _el(racine, "CalendarUID", "1")
    _el(racine, "DefaultStartTime", heure_debut_def)
    _el(racine, "DefaultFinishTime", heure_fin_def)
    _el(racine, "MinutesPerDay", minutes_par_jour)
    _el(racine, "MinutesPerWeek", minutes_par_semaine)
    _el(racine, "DaysPerMonth", "20")
    _el(racine, "CurrencySymbol", "FCFA")
    _el(racine, "CurrencyCode", "XOF")
    _el(racine, "CurrencyDigits", "0")

    # Attributs personnalisés 100 % neutres
    ext_defs = _el(racine, "ExtendedAttributes")
    for field_id, field_name, alias in (
        (_FIELD_SOURCE_ID, "Text1", "REF_SOURCE_ID"),
        (_FIELD_NATURE_TACHE, "Text2", "NATURE_TACHE"),
        (_FIELD_TYPE_RESSOURCE, "Text1", "TYPE_RESSOURCE"),
    ):
        ext = _el(ext_defs, "ExtendedAttribute")
        _el(ext, "FieldID", field_id)
        _el(ext, "FieldName", field_name)
        _el(ext, "Alias", alias)

    nom_cal = f"Calendrier {nom_client}" if nom_client else "Calendrier chantier"
    _ajouter_bloc_calendrier(
        racine,
        nom_calendrier=nom_cal,
        jours_semaine=jours_semaine,
        horaires=horaires,
        exceptions_triees=exceptions_triees,
    )

    # Tâches
    taches_xml = _el(racine, "Tasks")

    # Tâche racine récapitulative UID=0
    tache_racine = _el(taches_xml, "Task")
    _el(tache_racine, "UID", "0")
    _el(tache_racine, "ID", "0")
    _el(tache_racine, "Name", projet.nom)
    _el(tache_racine, "Active", "1")
    _el(tache_racine, "IsNull", "0")
    _el(tache_racine, "OutlineLevel", "0")
    _el(tache_racine, "OutlineNumber", "0")
    _el(tache_racine, "WBS", "0")
    _el(tache_racine, "Summary", "1")
    _el(tache_racine, "Milestone", "0")
    _el(tache_racine, "Start", _dt_debut(proj_deb, heure_debut_def))
    _el(tache_racine, "Finish", _dt_fin(proj_fin, heure_fin_def))
    _el(
        tache_racine,
        "Duration",
        _duree_iso(
            _duree_tache_minutes(
                proj_deb,
                proj_fin,
                est_jalon=False,
                calendrier=calendrier,
                minutes_par_jour=minutes_par_jour,
            )
        ),
    )

    avanc_racine = 0
    if inclure_avancement:
        av_proj = getattr(projet, "avancement_physique", None)
        if av_proj is not None:
            avanc_racine = round(max(0.0, min(100.0, float(av_proj))))
        else:
            feuilles_vals = [
                float(resultats[n.pk].physique)
                for n, _niv, comp, feuil in noeuds_ordonnes
                if comp
                and feuil
                and resultats.get(n.pk) is not None
                and resultats[n.pk].physique is not None
            ]
            if feuilles_vals:
                avanc_racine = round(
                    max(0.0, min(100.0, sum(feuilles_vals) / len(feuilles_vals)))
                )
    _el(tache_racine, "PercentComplete", avanc_racine)

    if autoriser_couts:
        total_cout_racine = sum(
            (
                _cout_entier_centimes(n.montant) or 0
                for n, _niv, comp, feuil in noeuds_ordonnes
                if comp and feuil
            ),
            0,
        )
        if total_cout_racine <= 0:
            total_cout_racine = _cout_entier_centimes(
                getattr(projet, "budget_contractuel_initial", None)
            ) or 0
        if total_cout_racine > 0:
            _el(tache_racine, "Cost", total_cout_racine)
            _el(tache_racine, "FixedCost", "0")

    if projet.date_debut_baseline or projet.date_fin_baseline:
        b_deb = projet.date_debut_baseline or projet.date_fin_baseline
        b_fin = projet.date_fin_baseline or projet.date_debut_baseline
        if b_deb and b_fin and b_fin < b_deb:
            b_fin = b_deb
        bl = _el(tache_racine, "Baseline")
        _el(bl, "Number", "0")
        _el(bl, "Start", _dt_debut(b_deb, heure_debut_def))
        _el(bl, "Finish", _dt_fin(b_fin, heure_fin_def))
        _el(
            bl,
            "Duration",
            _duree_iso(
                _duree_tache_minutes(
                    b_deb,
                    b_fin,
                    est_jalon=False,
                    calendrier=calendrier,
                    minutes_par_jour=minutes_par_jour,
                )
            ),
        )

    for noeud, niveau_prof, est_complet, est_feuille in noeuds_ordonnes:
        uid = uid_par_pk[noeud.pk]
        num = str(numeros.get(noeud.pk) or str(uid))
        wbs = (getattr(noeud, "code", "") or "").strip() or num
        est_jalon = bool(est_complet and est_feuille and noeud.mode_mesure == ModeMesure.JALON)

        t_el = _el(taches_xml, "Task")
        _el(t_el, "UID", uid)
        _el(t_el, "ID", uid)
        _el(t_el, "Name", noeud.libelle if est_complet else f"Lot {num}")
        _el(t_el, "Active", "1")
        _el(t_el, "IsNull", "0")
        _el(t_el, "OutlineLevel", niveau_prof)
        _el(t_el, "OutlineNumber", num)
        _el(t_el, "WBS", wbs)
        _el(t_el, "Summary", "0" if est_feuille else "1")
        _el(t_el, "Milestone", "1" if est_jalon else "0")

        deb_t = noeud.date_debut_prevue or noeud.date_debut_baseline if est_complet else None
        fin_t = noeud.date_fin_prevue or noeud.date_fin_baseline if est_complet else None
        if deb_t and not fin_t:
            fin_t = deb_t
        elif fin_t and not deb_t:
            deb_t = fin_t
        if deb_t and fin_t and fin_t < deb_t:
            fin_t = deb_t
        if est_jalon and deb_t is not None:
            fin_t = deb_t

        if deb_t is not None and fin_t is not None:
            _el(t_el, "Start", _dt_debut(deb_t, heure_debut_def))
            _el(t_el, "Finish", _dt_fin(fin_t, heure_debut_def if est_jalon else heure_fin_def))
        _el(
            t_el,
            "Duration",
            _duree_iso(
                _duree_tache_minutes(
                    deb_t,
                    fin_t,
                    est_jalon=est_jalon,
                    calendrier=calendrier,
                    minutes_par_jour=minutes_par_jour,
                )
            ),
        )

        resultat_t = resultats.get(noeud.pk)
        av_val = 0
        if (
            inclure_avancement
            and est_complet
            and resultat_t is not None
            and resultat_t.physique is not None
        ):
            av_val = round(max(0.0, min(100.0, float(resultat_t.physique))))
        _el(t_el, "PercentComplete", av_val)

        if autoriser_couts and est_complet:
            if est_feuille:
                cout_t = _cout_entier_centimes(noeud.montant)
            else:
                res_montant = resultat_t.poids if resultat_t is not None else None
                cout_t = _cout_entier_centimes(res_montant) or _cout_entier_centimes(
                    noeud.enveloppe
                )
            if cout_t is not None:
                _el(t_el, "Cost", cout_t)
                _el(t_el, "FixedCost", "0")

        if est_complet and (noeud.date_debut_baseline or noeud.date_fin_baseline):
            tb_deb = noeud.date_debut_baseline or noeud.date_fin_baseline
            tb_fin = noeud.date_fin_baseline or noeud.date_debut_baseline
            if tb_deb and tb_fin and tb_fin < tb_deb:
                tb_fin = tb_deb
            bl = _el(t_el, "Baseline")
            _el(bl, "Number", "0")
            _el(bl, "Start", _dt_debut(tb_deb, heure_debut_def))
            _el(bl, "Finish", _dt_fin(tb_fin, heure_debut_def if est_jalon else heure_fin_def))
            _el(
                bl,
                "Duration",
                _duree_iso(
                    _duree_tache_minutes(
                        tb_deb,
                        tb_fin,
                        est_jalon=est_jalon,
                        calendrier=calendrier,
                        minutes_par_jour=minutes_par_jour,
                    )
                ),
            )

        if est_complet:
            nature_t = (
                "JALON"
                if est_jalon
                else (getattr(getattr(noeud, "niveau", None), "libelle", "") or "TACHE")
            )
            ext_id = _el(t_el, "ExtendedAttribute")
            _el(ext_id, "FieldID", _FIELD_SOURCE_ID)
            _el(ext_id, "Value", str(noeud.pk))

            ext_nat = _el(t_el, "ExtendedAttribute")
            _el(ext_nat, "FieldID", _FIELD_NATURE_TACHE)
            _el(ext_nat, "Value", nature_t)

        for lien in liens_par_successeur.get(noeud.pk, ()):
            pred_uid = uid_par_pk.get(lien.predecesseur_id)
            if pred_uid is None:
                continue
            pl = _el(t_el, "PredecessorLink")
            _el(pl, "PredecessorUID", pred_uid)
            _el(pl, "Type", _TYPE_LIEN_VERS_MSPDI.get(lien.type_lien, "1"))
            _el(pl, "CrossProject", "0")
            _el(pl, "LinkLag", int(lien.decalage_jours or 0) * minutes_par_jour * 10)
            _el(pl, "LagFormat", "7")

    # Ressources & Affectations sur tâches visibles en entier
    complet_pks = [
        noeud.pk for noeud, _niv, est_complet, _feuil in noeuds_ordonnes if est_complet
    ]
    ressources_xml = _el(racine, "Resources")
    affectations_xml = _el(racine, "Assignments")

    uid_res_par_cle: dict[tuple[str, Any], int] = {}
    uid_res_courant = 0
    uid_ass_courant = 0

    def _enregistrer_ressource(
        cle: tuple[str, Any],
        *,
        nom: str,
        type_mspdi: str,
        groupe: str,
        type_metier: str,
        unite_materiau: str = "",
    ) -> int:
        nonlocal uid_res_courant
        existant = uid_res_par_cle.get(cle)
        if existant is not None:
            return existant
        uid_res_courant += 1
        uid_res_par_cle[cle] = uid_res_courant
        res = _el(ressources_xml, "Resource")
        _el(res, "UID", uid_res_courant)
        _el(res, "ID", uid_res_courant)
        _el(res, "Name", nom)
        _el(res, "Type", type_mspdi)  # 0=Matériau, 1=Travail
        _el(res, "IsGeneric", "0")
        _el(res, "Group", groupe)
        if unite_materiau:
            _el(res, "MaterialLabel", unite_materiau)
        ext_r = _el(res, "ExtendedAttribute")
        _el(ext_r, "FieldID", _FIELD_TYPE_RESSOURCE)
        _el(ext_r, "Value", type_metier)
        return uid_res_courant

    def _enregistrer_affectation(
        *,
        task_uid: int,
        resource_uid: int,
        units: float | None = None,
        cout_centimes: int | None = None,
    ) -> None:
        nonlocal uid_ass_courant
        uid_ass_courant += 1
        ass = _el(affectations_xml, "Assignment")
        _el(ass, "UID", uid_ass_courant)
        _el(ass, "TaskUID", task_uid)
        _el(ass, "ResourceUID", resource_uid)
        if units is not None:
            _el(ass, "Units", f"{units:g}")
        if autoriser_couts and cout_centimes is not None and cout_centimes > 0:
            _el(ass, "Cost", cout_centimes)

    if complet_pks:
        # 1) Équipes chantier
        aff_equipes = (
            AffectationEquipeElement.objects.filter(
                element_id__in=complet_pks,
                supprime_le__isnull=True,
                equipe__supprime_le__isnull=True,
            )
            .select_related("equipe")
            .order_by("equipe__nom", "cree_le")
        )
        for aff in aff_equipes:
            task_uid = uid_par_pk.get(aff.element_id)
            if task_uid is None:
                continue
            eq = aff.equipe
            groupe_eq = "Sous-traitant" if eq.entreprise_partenaire_id else "Équipe interne"
            res_uid = _enregistrer_ressource(
                ("EQUIPE", eq.pk),
                nom=eq.nom,
                type_mspdi="1",
                groupe=groupe_eq,
                type_metier="EQUIPE",
            )
            _enregistrer_affectation(task_uid=task_uid, resource_uid=res_uid, units=1.0)

        # 2) Engins & équipements mobilisés
        mobilisations = (
            MobilisationEquipement.objects.filter(
                projet=projet,
                element_id__in=complet_pks,
                supprime_le__isnull=True,
                equipement__supprime_le__isnull=True,
            )
            .select_related("equipement")
            .order_by("equipement__designation", "date_debut")
        )
        for mob in mobilisations:
            if mob.element_id is None:
                continue
            task_uid = uid_par_pk.get(mob.element_id)
            if task_uid is None:
                continue
            equip = mob.equipement
            nom_eq = equip.designation
            if equip.code:
                nom_eq = f"{equip.code} - {equip.designation}"
            res_uid = _enregistrer_ressource(
                ("EQUIPEMENT", equip.pk),
                nom=nom_eq,
                type_mspdi="1",
                groupe="Engins et matériel",
                type_metier="EQUIPEMENT",
            )
            cout_mob = None
            if autoriser_couts:
                tarif = mob.tarif_journalier_centimes or equip.tarif_journalier_centimes
                if tarif and mob.date_debut and (mob.date_fin_reelle or mob.date_fin_prevue):
                    fin_m = mob.date_fin_reelle or mob.date_fin_prevue
                    if fin_m and fin_m >= mob.date_debut:
                        nb_j = max(1, compter_jours_ouvres(mob.date_debut, fin_m, calendrier))
                        cout_mob = nb_j * int(tarif)
            _enregistrer_affectation(
                task_uid=task_uid,
                resource_uid=res_uid,
                units=1.0,
                cout_centimes=cout_mob,
            )

        # 3) Besoins matériaux prévus
        besoins = (
            BesoinMateriauElement.objects.filter(
                projet=projet,
                element_id__in=complet_pks,
                supprime_le__isnull=True,
                article__supprime_le__isnull=True,
            )
            .select_related("article")
            .order_by("article__designation", "cree_le")
        )
        for besoin in besoins:
            task_uid = uid_par_pk.get(besoin.element_id)
            if task_uid is None:
                continue
            art = besoin.article
            unite_lbl = ""
            if getattr(art, "unite_mesure", None):
                unite_lbl = str(art.get_unite_mesure_display() or art.unite_mesure)
            nom_art = f"{art.code} - {art.designation}" if art.code else art.designation
            res_uid = _enregistrer_ressource(
                ("MATERIAU", art.pk),
                nom=nom_art,
                type_mspdi="0",
                groupe="Matériaux",
                type_metier="MATERIAU",
                unite_materiau=unite_lbl,
            )
            qte = float(besoin.quantite_prevue)
            cout_mat = None
            if autoriser_couts:
                pu = besoin.cout_unitaire_prevu_centimes or art.prix_unitaire_indicatif_centimes
                if pu and pu > 0:
                    cout_mat = int(
                        (
                            Decimal(str(besoin.quantite_prevue)) * Decimal(int(pu))
                        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    )
            _enregistrer_affectation(
                task_uid=task_uid,
                resource_uid=res_uid,
                units=qte,
                cout_centimes=cout_mat,
            )

    ET.indent(racine, space="  ")
    corps = ET.tostring(racine, encoding="utf-8", xml_declaration=False)
    xml_bytes = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + corps + b"\n"

    journaliser(
        action=ActionAudit.EXPORT,
        type_entite="PlanningProjet",
        entite_id=projet.pk,
        utilisateur_id=getattr(utilisateur, "pk", None),
        valeur_apres={
            "evenement": "EXPORT_MS_PROJECT_XML",
            "taches_exportees": len(noeuds_ordonnes),
            "ressources_exportees": uid_res_courant,
            "affectations_exportees": uid_ass_courant,
            "inclure_avancement": bool(inclure_avancement),
            "inclure_couts": autoriser_couts,
        },
    )

    return xml_bytes, nom_fichier
