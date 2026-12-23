"""Générateur PDF marque blanche A3 et A4 paysage du planning d'exécution.

Produit un document fidèle au diagramme de Gantt à l'écran, 100 % marque blanche
aux couleurs de l'entreprise cliente (zéro mention « CCD Digital ») :
- deux formats paysage stricts : A3 (420 × 297 mm, avec colonne Période) et A4
  (297 × 210 mm, sans colonne Période pour préserver la largeur de frise) ;
- quatre échelles temporelles (JOUR, SEMAINE, MOIS, TRIMESTRE) bornées à une
  seule page horizontale selon des plafonds équilibrés ;
- pagination verticale automatique affichant toutes les tâches du périmètre choisi
  (« Vue actuelle » ou « Planning complet »), en-tête complet sur page 1 puis
  bandeau compact sur les pages suivantes, pied de page et légende sur chaque page ;
- barres fidèles à l'écran : enveloppes parentes, avancement physique + %, repère
  d'avancement théorique, baseline d'origine, jalons, ligne Aujourd'hui et liens
  de dépendance orthogonaux optionnels (respectés en vert, conflits en rouge).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO
from typing import Any
from uuid import UUID

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from apps.audit.services import journaliser
from apps.core.droits import peut_voir_montants
from apps.core.enums import ActionAudit, StatutActivite
from apps.core.exceptions import ErreurMetier
from apps.core.pdf_marque_blanche import (
    C_FOND_PAGE,
    C_N50,
    C_N100,
    C_N200,
    C_N400,
    C_N500,
    C_N600,
    C_N700,
    C_N800,
    C_N900,
    assainir_texte_pdf,
    charger_logo_entreprise_rl,
    palette_primaire_entreprise,
)
from apps.entreprises.selectors import entreprise_courante
from apps.projets.models import Dependance, ModeMesure, ParametresDocuments, Projet
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.selectors.arbre_api import COMPLET, visibilite
from apps.projets.services import parametres_documents as svc_docs
from apps.projets.services.dependances import respectee
from apps.projets.services.indicateurs_temporels import calendrier_pour_elements
from apps.projets.services.sante_calculs import (
    calculer_arbre,
    calculer_temporels_arbre,
    resultat_projet,
)

__all__ = [
    "ECHELLES_PLANNING_PDF",
    "FORMATS_PLANNING_PDF",
    "MAX_TRIMESTRES_PLANNING_PDF",
    "PLAFONDS_PLANNING_PDF",
    "PlanningPdfFenetreDepassee",
    "PlanningPdfSansDates",
    "borner_fin_periode",
    "compter_unites_periode",
    "generer_pdf_planning",
    "generer_pdf_planning_a3",
]

FORMATS_PLANNING_PDF: tuple[str, ...] = ("A3", "A4")
ECHELLES_PLANNING_PDF: tuple[str, ...] = ("JOUR", "SEMAINE", "MOIS", "TRIMESTRE")

PLAFONDS_PLANNING_PDF: dict[str, dict[str, int]] = {
    "A3": {"JOUR": 31, "SEMAINE": 16, "MOIS": 12, "TRIMESTRE": 8},
    "A4": {"JOUR": 14, "SEMAINE": 8, "MOIS": 6, "TRIMESTRE": 4},
}

# Conservé pour compatibilité descendante des imports existants.
MAX_TRIMESTRES_PLANNING_PDF = PLAFONDS_PLANNING_PDF["A3"]["TRIMESTRE"]

_MOIS_FR = (
    "",
    "Janvier",
    "Février",
    "Mars",
    "Avril",
    "Mai",
    "Juin",
    "Juillet",
    "Août",
    "Septembre",
    "Octobre",
    "Novembre",
    "Décembre",
)

_MOIS_COURTS_FR = (
    "",
    "Janv.",
    "Févr.",
    "Mars",
    "Avr.",
    "Mai",
    "Juin",
    "Juil.",
    "Août",
    "Sept.",
    "Oct.",
    "Nov.",
    "Déc.",
)

_JOURS_SEMAINE_COURTS = ("L", "M", "M", "J", "V", "S", "D")

_LIBELLES_ECHELLE = {
    "JOUR": "Jour",
    "SEMAINE": "Semaine",
    "MOIS": "Mois",
    "TRIMESTRE": "Trimestre",
}

_UNITES_PLURIEL = {
    "JOUR": "jours",
    "SEMAINE": "semaines",
    "MOIS": "mois",
    "TRIMESTRE": "trimestres",
}

# Palette fidèle au diagramme de Gantt à l'écran.
_C_PARENT = colors.HexColor("#334155")
_C_BASELINE = colors.HexColor("#94A3B8")
_C_RETARD_FILL = colors.HexColor("#DC2626")
_C_RETARD_BG = colors.HexColor("#FEE2E2")
_C_RETARD_BRD = colors.HexColor("#F87171")
_C_SUCCES_FILL = colors.HexColor("#15803D")
_C_SUCCES_BG = colors.HexColor("#DCFCE7")
_C_SUCCES_BRD = colors.HexColor("#4ADE80")
_C_JALON = colors.HexColor("#C2410C")
_C_LIEN_OK = colors.HexColor("#15803D")
_C_LIEN_KO = colors.HexColor("#B91C1C")
_C_LIEN_NEUTRE = colors.HexColor("#94A3B8")
_C_PARENT_LIGNE_BG = colors.HexColor("#F8FAFC")
_C_WEEKEND_BG = colors.HexColor("#F3F1ED")


class PlanningPdfFenetreDepassee(ErreurMetier):
    code_metier = "fenetre_planning_trop_large"
    default_detail = _(
        "La période choisie dépasse le maximum affichable sur une page horizontale "
        "pour ce format et cette échelle."
    )


class PlanningPdfSansDates(ErreurMetier):
    code_metier = "planning_sans_dates"
    default_detail = _(
        "Aucune tâche planifiée avec des dates valides n'est disponible pour l'impression."
    )


@dataclass(frozen=True)
class _GeometriePage:
    format_papier: str
    page_w: float
    page_h: float
    marge_x: float
    marge_top: float
    marge_bot: float
    l_num: float
    l_tache: float
    l_dates: float
    l_avanc: float
    afficher_colonne_dates: bool
    h_entete_p1: float
    h_entete_p1_haut: float
    h_entete_suiv: float
    h_entete_frise: float
    h_entete_frise_niv1: float
    h_ligne: float
    h_legende: float
    h_pied: float
    taille_police_lib: float
    taille_police_meta: float
    taille_police_num: float
    taille_police_hdr: float
    taille_police_pct: float
    h_barre_feuille: float
    rayon_jalon: float
    retrait_niveau: float

    @property
    def l_utile(self) -> float:
        return self.page_w - 2.0 * self.marge_x

    @property
    def l_gauche(self) -> float:
        return self.l_num + self.l_tache + self.l_dates + self.l_avanc

    @property
    def l_frise(self) -> float:
        return self.l_utile - self.l_gauche

    @property
    def x_frise_deb(self) -> float:
        return self.marge_x + self.l_gauche

    @property
    def x_frise_fin(self) -> float:
        return self.marge_x + self.l_utile

    def max_lignes(self, est_premiere_page: bool) -> int:
        h_entete = self.h_entete_p1 if est_premiere_page else self.h_entete_suiv
        h_dispo = (
            self.page_h
            - self.marge_top
            - self.marge_bot
            - h_entete
            - 2.2 * mm
            - self.h_entete_frise
            - self.h_legende
            - self.h_pied
            - 2.2 * mm
        )
        return max(8, int(h_dispo // self.h_ligne))


def _geometrie_pour(format_papier: str) -> _GeometriePage:
    if format_papier == "A4":
        pw, ph = landscape(A4)  # 297 × 210 mm
        return _GeometriePage(
            format_papier="A4",
            page_w=pw,
            page_h=ph,
            marge_x=8.0 * mm,
            marge_top=7.5 * mm,
            marge_bot=7.5 * mm,
            l_num=11.0 * mm,
            l_tache=66.0 * mm,
            l_dates=0.0,
            l_avanc=15.0 * mm,
            afficher_colonne_dates=False,
            h_entete_p1=25.5 * mm,
            h_entete_p1_haut=12.5 * mm,
            h_entete_suiv=9.5 * mm,
            h_entete_frise=11.0 * mm,
            h_entete_frise_niv1=5.0 * mm,
            h_ligne=6.8 * mm,
            h_legende=6.5 * mm,
            h_pied=8.0 * mm,
            taille_police_lib=6.8,
            taille_police_meta=6.2,
            taille_police_num=6.1,
            taille_police_hdr=6.8,
            taille_police_pct=5.9,
            h_barre_feuille=3.0 * mm,
            rayon_jalon=1.6 * mm,
            retrait_niveau=2.5 * mm,
        )

    pw, ph = landscape(A3)  # 420 × 297 mm
    return _GeometriePage(
        format_papier="A3",
        page_w=pw,
        page_h=ph,
        marge_x=10.0 * mm,
        marge_top=9.0 * mm,
        marge_bot=9.0 * mm,
        l_num=13.0 * mm,
        l_tache=82.0 * mm,
        l_dates=32.0 * mm,
        l_avanc=17.0 * mm,
        afficher_colonne_dates=True,
        h_entete_p1=30.0 * mm,
        h_entete_p1_haut=15.0 * mm,
        h_entete_suiv=11.0 * mm,
        h_entete_frise=12.0 * mm,
        h_entete_frise_niv1=5.5 * mm,
        h_ligne=7.8 * mm,
        h_legende=7.5 * mm,
        h_pied=9.0 * mm,
        taille_police_lib=7.5,
        taille_police_meta=6.8,
        taille_police_num=6.7,
        taille_police_hdr=7.4,
        taille_police_pct=6.4,
        h_barre_feuille=3.5 * mm,
        rayon_jalon=1.9 * mm,
        retrait_niveau=3.0 * mm,
    )


@dataclass(frozen=True)
class _SlotFrise:
    debut: date
    fin: date
    libelle: str
    sous_libelle: str = ""
    est_weekend: bool = False


@dataclass(frozen=True)
class _FenetreFrise:
    echelle: str
    debut_demande: date
    fin_demandee: date
    debut: date
    fin: date
    nb_unites: int
    groupes: tuple[_SlotFrise, ...]
    cellules: tuple[_SlotFrise, ...]

    @property
    def nb_jours(self) -> int:
        return max(1, (self.fin - self.debut).days + 1)

    @property
    def libelle_periode(self) -> str:
        return f"{self.debut_demande.strftime('%d/%m/%Y')} - {self.fin_demandee.strftime('%d/%m/%Y')}"


@dataclass(frozen=True)
class _LignePlanningPdf:
    element_id: UUID
    numero: str
    libelle: str
    profondeur: int
    est_feuille: bool
    a_enfants_caches: bool
    est_jalon: bool
    complet: bool
    debut: date | None
    fin: date | None
    debut_baseline: date | None
    fin_baseline: date | None
    avancement: float | None
    avancement_temporel: float | None
    est_en_retard: bool
    statut: str
    est_cible_filtre: bool = True


@dataclass(frozen=True)
class _DependancePdf:
    predecesseur_id: UUID
    successeur_id: UUID
    type_lien: str
    decalage_jours: int
    respectee: bool | None


@dataclass(frozen=True)
class _GeometrieBarrePdf:
    x_gauche: float
    x_droite: float
    y_centre: float
    est_jalon: bool


def _ajouter_mois_debut(d: date, delta_mois: int) -> date:
    idx = d.year * 12 + (d.month - 1) + delta_mois
    annee = idx // 12
    mois = (idx % 12) + 1
    return date(annee, mois, 1)


def _fin_mois(annee: int, mois: int) -> date:
    return date(annee, mois, calendar.monthrange(annee, mois)[1])


def compter_unites_periode(debut: date, fin: date, echelle: str) -> int:
    """Compte exactement le nombre d'unités affichées pour `[debut, fin]` selon `echelle`."""
    if fin < debut:
        return 0
    echelle_norm = (echelle or "SEMAINE").strip().upper()
    if echelle_norm == "JOUR":
        return (fin - debut).days + 1
    if echelle_norm == "SEMAINE":
        lundi_deb = debut - timedelta(days=debut.weekday())
        lundi_fin = fin - timedelta(days=fin.weekday())
        return ((lundi_fin - lundi_deb).days // 7) + 1
    if echelle_norm == "MOIS":
        return (fin.year - debut.year) * 12 + (fin.month - debut.month) + 1
    if echelle_norm == "TRIMESTRE":
        q_deb = debut.year * 4 + (debut.month - 1) // 3
        q_fin = fin.year * 4 + (fin.month - 1) // 3
        return q_fin - q_deb + 1
    raise ValueError(f"Échelle inconnue : {echelle}")


def borner_fin_periode(debut: date, format_papier: str, echelle: str) -> date:
    """Calcule la date de fin maximale incluse qui tient sur 1 page horizontale."""
    fmt = (format_papier or "A3").strip().upper()
    ech = (echelle or "SEMAINE").strip().upper()
    plafond = PLAFONDS_PLANNING_PDF[fmt][ech]
    if ech == "JOUR":
        return debut + timedelta(days=plafond - 1)
    if ech == "SEMAINE":
        lundi_deb = debut - timedelta(days=debut.weekday())
        return lundi_deb + timedelta(days=plafond * 7 - 1)
    if ech == "MOIS":
        dernier_mois_deb = _ajouter_mois_debut(debut, plafond - 1)
        return _fin_mois(dernier_mois_deb.year, dernier_mois_deb.month)
    # TRIMESTRE
    q_deb = debut.year * 4 + (debut.month - 1) // 3
    q_fin = q_deb + plafond - 1
    annee_fin = q_fin // 4
    mois_fin = (q_fin % 4) * 3 + 3
    return _fin_mois(annee_fin, mois_fin)


def _construire_fenetre_frise(
    debut_demande: date,
    fin_demandee: date,
    echelle: str,
) -> _FenetreFrise:
    nb_unites = compter_unites_periode(debut_demande, fin_demandee, echelle)
    groupes: list[_SlotFrise] = []
    cellules: list[_SlotFrise] = []

    if echelle == "JOUR":
        fen_deb, fen_fin = debut_demande, fin_demandee
        cur_mois = date(fen_deb.year, fen_deb.month, 1)
        while cur_mois <= fen_fin:
            fin_m = _fin_mois(cur_mois.year, cur_mois.month)
            b_deb = max(cur_mois, fen_deb)
            b_fin = min(fin_m, fen_fin)
            groupes.append(
                _SlotFrise(
                    debut=b_deb,
                    fin=b_fin,
                    libelle=f"{_MOIS_FR[cur_mois.month]} {cur_mois.year}",
                )
            )
            cur_mois = _ajouter_mois_debut(cur_mois, 1)

        cur = fen_deb
        while cur <= fen_fin:
            wd = cur.weekday()
            cellules.append(
                _SlotFrise(
                    debut=cur,
                    fin=cur,
                    libelle=f"{cur.day:02d}",
                    sous_libelle=_JOURS_SEMAINE_COURTS[wd],
                    est_weekend=wd >= 5,
                )
            )
            cur += timedelta(days=1)

    elif echelle == "SEMAINE":
        fen_deb = debut_demande - timedelta(days=debut_demande.weekday())
        lundi_fin = fin_demandee - timedelta(days=fin_demandee.weekday())
        fen_fin = lundi_fin + timedelta(days=6)

        cur_mois = date(fen_deb.year, fen_deb.month, 1)
        while cur_mois <= fen_fin:
            fin_m = _fin_mois(cur_mois.year, cur_mois.month)
            b_deb = max(cur_mois, fen_deb)
            b_fin = min(fin_m, fen_fin)
            groupes.append(
                _SlotFrise(
                    debut=b_deb,
                    fin=b_fin,
                    libelle=f"{_MOIS_FR[cur_mois.month]} {cur_mois.year}",
                )
            )
            cur_mois = _ajouter_mois_debut(cur_mois, 1)

        cur = fen_deb
        while cur <= fen_fin:
            sem_fin = cur + timedelta(days=6)
            sem_iso = cur.isocalendar()[1]
            cellules.append(
                _SlotFrise(
                    debut=cur,
                    fin=sem_fin,
                    libelle=f"S{sem_iso}",
                    sous_libelle=cur.strftime("%d/%m"),
                )
            )
            cur += timedelta(days=7)

    elif echelle == "MOIS":
        fen_deb = date(debut_demande.year, debut_demande.month, 1)
        fen_fin = _fin_mois(fin_demandee.year, fin_demandee.month)

        for annee in range(fen_deb.year, fen_fin.year + 1):
            b_deb = max(date(annee, 1, 1), fen_deb)
            b_fin = min(date(annee, 12, 31), fen_fin)
            groupes.append(_SlotFrise(debut=b_deb, fin=b_fin, libelle=str(annee)))

        cur_mois = fen_deb
        while cur_mois <= fen_fin:
            fin_m = _fin_mois(cur_mois.year, cur_mois.month)
            cellules.append(
                _SlotFrise(
                    debut=cur_mois,
                    fin=fin_m,
                    libelle=_MOIS_COURTS_FR[cur_mois.month],
                    sous_libelle=_MOIS_FR[cur_mois.month],
                )
            )
            cur_mois = _ajouter_mois_debut(cur_mois, 1)

    else:  # TRIMESTRE
        q_deb = debut_demande.year * 4 + (debut_demande.month - 1) // 3
        q_fin = fin_demandee.year * 4 + (fin_demandee.month - 1) // 3
        fen_deb = date(q_deb // 4, (q_deb % 4) * 3 + 1, 1)
        fen_fin = _fin_mois(q_fin // 4, (q_fin % 4) * 3 + 3)

        for annee in range(fen_deb.year, fen_fin.year + 1):
            b_deb = max(date(annee, 1, 1), fen_deb)
            b_fin = min(date(annee, 12, 31), fen_fin)
            groupes.append(_SlotFrise(debut=b_deb, fin=b_fin, libelle=str(annee)))

        for q in range(q_deb, q_fin + 1):
            annee = q // 4
            trim_num = (q % 4) + 1
            m_deb = (trim_num - 1) * 3 + 1
            m_fin = m_deb + 2
            cellules.append(
                _SlotFrise(
                    debut=date(annee, m_deb, 1),
                    fin=_fin_mois(annee, m_fin),
                    libelle=f"T{trim_num}",
                    sous_libelle=f"{_MOIS_COURTS_FR[m_deb]}-{_MOIS_COURTS_FR[m_fin]}",
                )
            )

    return _FenetreFrise(
        echelle=echelle,
        debut_demande=debut_demande,
        fin_demandee=fin_demandee,
        debut=fen_deb,
        fin=fen_fin,
        nb_unites=nb_unites,
        groupes=tuple(groupes),
        cellules=tuple(cellules),
    )


def _dates_effectives(element) -> tuple[date | None, date | None]:
    debut = element.date_debut_prevue or element.date_debut_baseline
    fin = element.date_fin_prevue or element.date_fin_baseline
    if debut and not fin:
        fin = debut
    if fin and not debut:
        debut = fin
    if debut and fin and fin < debut:
        fin = debut
    return debut, fin


def _tronquer_largeur(texte: str, font_name: str, font_size: float, max_width: float) -> str:
    propre = assainir_texte_pdf(texte)
    if max_width <= 0:
        return ""
    if pdfmetrics.stringWidth(propre, font_name, font_size) <= max_width:
        return propre
    ellipsis = "..."
    w_ell = pdfmetrics.stringWidth(ellipsis, font_name, font_size)
    if max_width <= w_ell:
        return ""
    lo, hi = 0, len(propre)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if pdfmetrics.stringWidth(propre[:mid], font_name, font_size) + w_ell <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return propre[:lo].rstrip() + ellipsis


def _fmt_date(d: date | None) -> str:
    return d.strftime("%d/%m/%y") if d else "-"


def _fmt_periode(d1: date | None, d2: date | None) -> str:
    if not d1 and not d2:
        return "-"
    if d1 and d2:
        if d1 == d2:
            return d1.strftime("%d/%m/%Y")
        return f"{_fmt_date(d1)} - {_fmt_date(d2)}"
    return _fmt_date(d1 or d2)


def _fmt_pct(valeur: float | None) -> str:
    if valeur is None:
        return "-"
    return f"{round(float(valeur)):d} %"


def _fmt_montant_fcfa(centimes: int | None) -> str | None:
    if not centimes:
        return None
    entier = int(centimes // 100)
    return f"{entier:,}".replace(",", " ") + " FCFA"


def _est_terminee(ligne: _LignePlanningPdf) -> bool:
    return (
        ligne.statut == StatutActivite.CLOTURE
        or (ligne.avancement is not None and ligne.avancement >= 100.0)
    )


def _collecter_lignes(
    arbre,
    acces: dict,
    resultats: dict,
    temporels: dict,
    numeros: dict,
    *,
    filtre_ids: set[UUID] | None,
    vue_exacte: bool = False,
) -> list[_LignePlanningPdf]:
    """Collecte les lignes dans l'ordre WBS.

    - `filtre_ids is None` : planning complet accessible.
    - `vue_exacte=True` : conserve exactement les nœuds demandés (+ ancêtres requis),
      en respectant les branches repliées à l'écran.
    - `vue_exacte=False` : conserve les cibles, leurs ancêtres et leurs descendants.
    """
    conserves: set[UUID] | None = None
    cibles_directes: set[UUID] | None = None
    if filtre_ids is not None:
        conserves = set(filtre_ids)
        cibles_directes = set(filtre_ids)
        for uid in list(filtre_ids):
            el = arbre.par_id.get(uid)
            if el is None:
                continue
            for anc_str in el.ancetres_ids:
                try:
                    conserves.add(UUID(anc_str))
                except ValueError:
                    continue
            if not vue_exacte:
                for desc in arbre.descendants(el):
                    conserves.add(desc.pk)
                    cibles_directes.add(desc.pk)

    lignes: list[_LignePlanningPdf] = []

    def parcourir(noeud, profondeur: int) -> None:
        if noeud.pk not in acces:
            return
        if conserves is not None and noeud.pk not in conserves:
            return
        complet = acces[noeud.pk] == COMPLET
        feuille = arbre.est_feuille(noeud)
        enfants_actifs = [e for e in arbre.enfants_actifs(noeud) if e.pk in acces]
        enfants_visibles = [
            e for e in enfants_actifs if conserves is None or e.pk in conserves
        ]
        a_enfants_caches = bool(not feuille and enfants_actifs and not enfants_visibles)

        resultat = resultats.get(noeud.pk)
        physique = (
            float(resultat.physique)
            if resultat and resultat.physique is not None
            else None
        )
        temporel = temporels.get(noeud.pk)
        temporel_f = float(temporel) if temporel is not None else None
        debut, fin = _dates_effectives(noeud) if complet else (None, None)
        b_deb = noeud.date_debut_baseline if complet else None
        b_fin = noeud.date_fin_baseline if complet else None
        est_jalon = feuille and noeud.mode_mesure == ModeMesure.JALON
        est_retard = bool(
            complet
            and (
                noeud.statut == StatutActivite.EN_RETARD
                or (
                    physique is not None
                    and temporel_f is not None
                    and (temporel_f - physique) > 5.0
                )
            )
        )

        lignes.append(
            _LignePlanningPdf(
                element_id=noeud.pk,
                numero=str(numeros.get(noeud.pk) or ""),
                libelle=noeud.libelle,
                profondeur=profondeur,
                est_feuille=feuille,
                a_enfants_caches=a_enfants_caches,
                est_jalon=est_jalon,
                complet=complet,
                debut=debut,
                fin=fin,
                debut_baseline=b_deb,
                fin_baseline=b_fin,
                avancement=physique if complet else None,
                avancement_temporel=temporel_f if complet else None,
                est_en_retard=est_retard,
                statut=noeud.statut,
                est_cible_filtre=(cibles_directes is None or noeud.pk in cibles_directes),
            )
        )
        for enfant in enfants_visibles:
            parcourir(enfant, profondeur + 1)

    for racine in arbre.racines():
        parcourir(racine, 0)

    return lignes


def _x_pour_jour(jour: date, fenetre: _FenetreFrise, geo: _GeometriePage, fin_jour: bool = False) -> float:
    """Convertit une date en abscisse X sur la frise (sans bornage)."""
    offset = (jour - fenetre.debut).days + (1 if fin_jour else 0)
    return geo.x_frise_deb + (offset / fenetre.nb_jours) * geo.l_frise


def _grouper_elements_zones(
    elements: list[dict[str, Any]],
    lignes_repli: list[str],
    defaut_v: str,
) -> dict[tuple[str, str], str]:
    """Regroupe les éléments configurés par `(v, h)` et les joint horizontalement par ` · `."""
    groupes: dict[tuple[str, str], list[str]] = {}
    for item in elements:
        texte = assainir_texte_pdf(item.get("texte") or "").strip()
        if not texte:
            continue
        h = str(item.get("h") or "GAUCHE").upper()
        v = str(item.get("v") or defaut_v).upper()
        if h not in ("GAUCHE", "CENTRE", "DROITE"):
            h = "GAUCHE"
        if v not in ("HAUT", "BAS"):
            v = defaut_v
        groupes.setdefault((v, h), []).append(texte)

    if not groupes and lignes_repli:
        propres = [assainir_texte_pdf(t).strip() for t in lignes_repli if str(t).strip()]
        if propres:
            groupes[(defaut_v, "GAUCHE")] = propres

    return {cle: " · ".join(valeurs) for cle, valeurs in groupes.items()}


def _dessiner_entete_page_1(
    c: canvas.Canvas,
    *,
    geo: _GeometriePage,
    projet: Projet,
    entreprise,
    resolu: dict[str, Any],
    parametres: ParametresDocuments,
    palette: dict[str, Any],
    fenetre: _FenetreFrise,
    avancement_global: float | None,
    nb_taches: int,
    nb_retards: int,
    filtre_actif: bool,
    aujourdhui: date,
    voir_montants: bool,
) -> float:
    """Dessine l'en-tête complet marque blanche + cartouche projet (page 1)."""
    y_haut = geo.page_h - geo.marge_top
    y_sep = y_haut - geo.h_entete_p1_haut
    y_bas = y_haut - geo.h_entete_p1
    h_bas = geo.h_entete_p1 - geo.h_entete_p1_haut

    c.saveState()

    # Fond blanc partie entreprise + fond teinté partie projet
    c.setFillColor(colors.white)
    c.rect(geo.marge_x, y_sep, geo.l_utile, geo.h_entete_p1_haut, stroke=0, fill=1)
    c.setFillColor(palette["50"])
    c.rect(geo.marge_x, y_bas, geo.l_utile, h_bas, stroke=0, fill=1)

    # --- Bande haute : En-tête entreprise configuré (GAUCHE / CENTRE / DROITE × HAUT / BAS) ---
    logo_max_h = 10.5 if geo.format_papier == "A3" else 8.8
    logo_max_w = 38.0 if geo.format_papier == "A3" else 30.0
    logo = (
        charger_logo_entreprise_rl(entreprise, max_w_mm=logo_max_w, max_h_mm=logo_max_h)
        if parametres.entete_afficher_logo
        else None
    )
    nom_client = (
        getattr(entreprise, "nom_commercial", "")
        or getattr(entreprise, "raison_sociale", "")
        or ""
    ).strip()

    entete_cfg = resolu.get("entete") or {}
    logo_place = entete_cfg.get("logo_placement") or {}
    logo_h = str(logo_place.get("h") or "GAUCHE").upper()
    if logo_h not in ("GAUCHE", "CENTRE", "DROITE"):
        logo_h = "GAUCHE"

    zones = _grouper_elements_zones(
        entete_cfg.get("elements") or [],
        entete_cfg.get("lignes") or [],
        "HAUT",
    )
    if not zones and nom_client:
        zones[("HAUT", "GAUCHE")] = assainir_texte_pdf(nom_client)

    pad_x = 3.0 * mm
    x_gauche_deb = geo.marge_x + pad_x
    x_droite_fin = geo.marge_x + geo.l_utile - pad_x
    x_centre = geo.marge_x + geo.l_utile / 2.0

    # Placement du logo dans sa zone configurée
    if logo is not None:
        logo_y = y_sep + (geo.h_entete_p1_haut - logo.drawHeight) / 2.0
        if logo_h == "GAUCHE":
            logo.drawOn(c, x_gauche_deb, logo_y)
            x_gauche_deb += logo.drawWidth + 4.0 * mm
        elif logo_h == "DROITE":
            logo.drawOn(c, x_droite_fin - logo.drawWidth, logo_y)
            x_droite_fin -= logo.drawWidth + 4.0 * mm
        else:  # CENTRE
            logo_top_y = y_haut - 1.5 * mm - logo.drawHeight
            logo.drawOn(c, x_centre - logo.drawWidth / 2.0, max(y_sep + 1.0 * mm, logo_top_y))

    # Rendu des deux lignes (HAUT et BAS) pour chaque colonne GAUCHE / CENTRE / DROITE
    has_bas = any(v == "BAS" for (v, _h) in zones)
    y_row_haut = y_haut - (5.2 * mm if has_bas else geo.h_entete_p1_haut * 0.56)
    y_row_bas = y_sep + 2.8 * mm
    f_entete = 8.2 if geo.format_papier == "A3" else 7.3
    f_entete_sub = 7.4 if geo.format_papier == "A3" else 6.6

    for v_pos, y_ligne_txt, est_primaire in (
        ("HAUT", y_row_haut, True),
        ("BAS", y_row_bas, False),
    ):
        txt_g = zones.get((v_pos, "GAUCHE"), "")
        txt_c = zones.get((v_pos, "CENTRE"), "")
        txt_d = zones.get((v_pos, "DROITE"), "")

        largeur_dispo_tot = max(40.0 * mm, x_droite_fin - x_gauche_deb)
        nb_actifs = sum(1 for t in (txt_g, txt_c, txt_d) if t)
        if nb_actifs == 0:
            continue

        # Largeur dédiée par zone selon le nombre de zones remplies sur cette ligne
        if txt_c and (txt_g or txt_d):
            w_g = largeur_dispo_tot * 0.34
            w_c = largeur_dispo_tot * 0.32
            w_d = largeur_dispo_tot * 0.34
        elif txt_g and txt_d:
            w_g = largeur_dispo_tot * 0.52
            w_c = 0.0
            w_d = largeur_dispo_tot * 0.44
        else:
            w_g = largeur_dispo_tot
            w_c = largeur_dispo_tot
            w_d = largeur_dispo_tot

        font_nom = "Helvetica-Bold" if est_primaire else "Helvetica"
        taille = f_entete if est_primaire else f_entete_sub
        c.setFont(font_nom, taille)
        c.setFillColor(C_N900 if est_primaire else C_N600)

        if txt_g:
            c.drawString(x_gauche_deb, y_ligne_txt, _tronquer_largeur(txt_g, font_nom, taille, w_g))
        if txt_c:
            y_c = y_sep + 1.8 * mm if (logo is not None and logo_h == "CENTRE" and v_pos == "HAUT") else y_ligne_txt
            c.drawCentredString(x_centre, y_c, _tronquer_largeur(txt_c, font_nom, taille, w_c))
        if txt_d:
            c.drawRightString(x_droite_fin, y_ligne_txt, _tronquer_largeur(txt_d, font_nom, taille, w_d))

    # --- Bande basse : Cartouche projet + Pilule période/format + KPIs ---
    titre_projet = f"Planning d'exécution - {projet.reference} · {projet.nom}"
    f_titre = 10.5 if geo.format_papier == "A3" else 9.2
    f_sous = 7.6 if geo.format_papier == "A3" else 6.8
    w_zone_droite = 118.0 * mm if geo.format_papier == "A3" else 98.0 * mm

    c.setFont("Helvetica-Bold", f_titre)
    c.setFillColor(C_N900)
    c.drawString(
        geo.marge_x + pad_x,
        y_bas + h_bas - (5.6 * mm if geo.format_papier == "A3" else 4.9 * mm),
        _tronquer_largeur(titre_projet, "Helvetica-Bold", f_titre, geo.l_utile - w_zone_droite - 8 * mm),
    )

    sous_infos = [
        f"Édité le {aujourdhui.strftime('%d/%m/%Y')}",
        "Vue actuelle" if filtre_actif else "Planning complet",
        f"{nb_taches} tâche(s)",
    ]
    if projet.ville:
        lieu = f"{projet.ville}, {projet.quartier}" if projet.quartier else projet.ville
        sous_infos.insert(0, lieu)
    budget_ref = getattr(projet, "budget_reference", None)
    if voir_montants and budget_ref:
        budget_fmt = _fmt_montant_fcfa(int(budget_ref))
        if budget_fmt:
            sous_infos.append(f"Budget : {budget_fmt}")

    c.setFont("Helvetica", f_sous)
    c.setFillColor(C_N600)
    c.drawString(
        geo.marge_x + pad_x,
        y_bas + (2.7 * mm if geo.format_papier == "A3" else 2.2 * mm),
        _tronquer_largeur(" · ".join(sous_infos), "Helvetica", f_sous, geo.l_utile - w_zone_droite - 8 * mm),
    )

    # Pilule Format · Échelle · Période en haut à droite de la bande projet
    pill_txt = assainir_texte_pdf(
        f"{geo.format_papier} · {_LIBELLES_ECHELLE[fenetre.echelle]} · {fenetre.libelle_periode}"
    )
    f_pill = 7.8 if geo.format_papier == "A3" else 6.9
    w_pill = min(
        w_zone_droite,
        pdfmetrics.stringWidth(pill_txt, "Helvetica-Bold", f_pill) + 7.0 * mm,
    )
    h_pill = 5.6 * mm if geo.format_papier == "A3" else 4.8 * mm
    x_pill = geo.marge_x + geo.l_utile - pad_x - w_pill
    y_pill = y_bas + h_bas - h_pill - 1.6 * mm
    c.setFillColor(palette["500"])
    c.roundRect(x_pill, y_pill, w_pill, h_pill, 2.5, stroke=0, fill=1)
    c.setFont("Helvetica-Bold", f_pill)
    c.setFillColor(colors.white)
    c.drawCentredString(
        x_pill + w_pill / 2.0,
        y_pill + (h_pill - f_pill * 0.3527 * mm) / 2.0 + 0.3 * mm,
        _tronquer_largeur(pill_txt, "Helvetica-Bold", f_pill, w_pill - 4 * mm),
    )

    # Avancement global + Retards en bas à droite de la bande projet
    x_kpis = geo.marge_x + geo.l_utile - pad_x
    retard_txt = f"{nb_retards} retard(s)" if nb_retards > 0 else "Aucun retard"
    avanc_txt = f"Avancement global : {_fmt_pct(avancement_global)}"
    y_kpi = y_bas + (2.7 * mm if geo.format_papier == "A3" else 2.2 * mm)

    c.setFont("Helvetica-Bold", f_sous)
    c.setFillColor(_C_RETARD_FILL if nb_retards > 0 else _C_SUCCES_FILL)
    w_retard = pdfmetrics.stringWidth(assainir_texte_pdf(retard_txt), "Helvetica-Bold", f_sous)
    c.drawRightString(x_kpis, y_kpi, assainir_texte_pdf(retard_txt))

    c.setFillColor(palette["700"])
    c.drawRightString(
        x_kpis - w_retard - 5.0 * mm,
        y_kpi,
        assainir_texte_pdf(avanc_txt),
    )

    # Bordures du cartouche
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.5)
    c.line(geo.marge_x, y_sep, geo.marge_x + geo.l_utile, y_sep)
    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.75)
    c.roundRect(geo.marge_x, y_bas, geo.l_utile, geo.h_entete_p1, 3, stroke=1, fill=0)

    c.restoreState()
    return y_bas - 2.2 * mm


def _dessiner_entete_page_suivante(
    c: canvas.Canvas,
    *,
    geo: _GeometriePage,
    projet: Projet,
    entreprise,
    parametres: ParametresDocuments,
    palette: dict[str, Any],
    fenetre: _FenetreFrise,
    page_num: int,
    total_pages: int,
) -> float:
    """Dessine le bandeau compact sur les pages 2..N."""
    y_haut = geo.page_h - geo.marge_top
    y_bas = y_haut - geo.h_entete_suiv
    y_centre = y_bas + geo.h_entete_suiv / 2.0

    c.saveState()
    c.setFillColor(palette["50"])
    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.65)
    c.roundRect(geo.marge_x, y_bas, geo.l_utile, geo.h_entete_suiv, 2.5, stroke=1, fill=1)

    x_cur = geo.marge_x + 3.0 * mm
    logo = (
        charger_logo_entreprise_rl(
            entreprise,
            max_w_mm=20.0,
            max_h_mm=6.5 if geo.format_papier == "A3" else 5.5,
        )
        if parametres.entete_afficher_logo
        else None
    )
    if logo is not None:
        logo.drawOn(c, x_cur, y_centre - logo.drawHeight / 2.0)
        x_cur += logo.drawWidth + 3.5 * mm

    nom_client = (
        getattr(entreprise, "nom_commercial", "")
        or getattr(entreprise, "raison_sociale", "")
        or ""
    ).strip()

    f_gauche = 8.4 if geo.format_papier == "A3" else 7.4
    f_droite = 7.6 if geo.format_papier == "A3" else 6.8

    droite_txt = assainir_texte_pdf(
        f"{geo.format_papier} · {_LIBELLES_ECHELLE[fenetre.echelle]} · "
        f"{fenetre.libelle_periode} · Page {page_num} / {total_pages}"
    )
    w_droite = pdfmetrics.stringWidth(droite_txt, "Helvetica-Bold", f_droite)
    c.setFont("Helvetica-Bold", f_droite)
    c.setFillColor(palette["700"])
    c.drawRightString(
        geo.marge_x + geo.l_utile - 3.0 * mm,
        y_centre - f_droite * 0.32,
        droite_txt,
    )

    parties_gauche = [p for p in (nom_client, f"{projet.reference} · {projet.nom}") if p]
    gauche_txt = " — ".join(parties_gauche)
    w_dispo = max(40.0 * mm, (geo.marge_x + geo.l_utile - 6.0 * mm - w_droite) - x_cur)
    c.setFont("Helvetica-Bold", f_gauche)
    c.setFillColor(C_N900)
    c.drawString(
        x_cur,
        y_centre - f_gauche * 0.32,
        _tronquer_largeur(gauche_txt, "Helvetica-Bold", f_gauche, w_dispo),
    )

    c.restoreState()
    return y_bas - 2.2 * mm


def _dessiner_entete_gantt(
    c: canvas.Canvas,
    *,
    geo: _GeometriePage,
    y_top: float,
    hauteur_corps_grille: float,
    fenetre: _FenetreFrise,
    palette: dict[str, Any],
) -> float:
    """Dessine l'en-tête colonnes gauches + frise double niveau + fond week-ends."""
    y_bas_hdr = y_top - geo.h_entete_frise
    y_milieu = y_top - geo.h_entete_frise_niv1
    y_bas_grille = y_bas_hdr - hauteur_corps_grille

    c.saveState()

    # Fond d'en-tête
    c.setFillColor(C_N100)
    c.rect(geo.marge_x, y_bas_hdr, geo.l_utile, geo.h_entete_frise, stroke=0, fill=1)

    # Colonnes verticales gauche
    x_num = geo.marge_x
    x_tache = x_num + geo.l_num
    x_dates = x_tache + geo.l_tache
    x_avanc = x_dates + geo.l_dates
    x_frise = geo.x_frise_deb

    # Frise niveau 1 (groupes supérieurs : Mois/Année ou Année)
    for idx_g, groupe in enumerate(fenetre.groupes):
        xg0 = _x_pour_jour(groupe.debut, fenetre, geo, fin_jour=False)
        xg1 = _x_pour_jour(groupe.fin, fenetre, geo, fin_jour=True)
        w_g = xg1 - xg0
        c.setFillColor(palette["100"] if idx_g % 2 == 0 else C_N50)
        c.rect(xg0, y_milieu, w_g, geo.h_entete_frise_niv1, stroke=0, fill=1)
        c.setStrokeColor(palette["200"])
        c.setLineWidth(0.55)
        c.line(xg1, y_bas_grille, xg1, y_top)
        if w_g >= 8.0 * mm:
            c.setFont("Helvetica-Bold", geo.taille_police_hdr)
            c.setFillColor(palette["900"])
            c.drawCentredString(
                (xg0 + xg1) / 2.0,
                y_milieu + (geo.h_entete_frise_niv1 - geo.taille_police_hdr * 0.3527 * mm) / 2.0 + 0.3 * mm,
                _tronquer_largeur(groupe.libelle, "Helvetica-Bold", geo.taille_police_hdr, w_g - 2.0 * mm),
            )

    # Frise niveau 2 (cellules : Jours / Semaines / Mois / Trimestres) + fond week-ends
    h_niv2 = geo.h_entete_frise - geo.h_entete_frise_niv1
    for cell in fenetre.cellules:
        xc0 = _x_pour_jour(cell.debut, fenetre, geo, fin_jour=False)
        xc1 = _x_pour_jour(cell.fin, fenetre, geo, fin_jour=True)
        w_c = xc1 - xc0
        if cell.est_weekend:
            c.setFillColor(_C_WEEKEND_BG)
            c.rect(xc0, y_bas_grille, w_c, hauteur_corps_grille + h_niv2, stroke=0, fill=1)
        c.setStrokeColor(C_N200)
        c.setLineWidth(0.35)
        c.line(xc1, y_bas_grille, xc1, y_milieu)

        cx = (xc0 + xc1) / 2.0
        if fenetre.echelle == "MOIS":
            # Nom complet si assez large, sinon court
            lib_mois = (
                cell.sous_libelle
                if cell.sous_libelle
                and pdfmetrics.stringWidth(
                    assainir_texte_pdf(cell.sous_libelle), "Helvetica-Bold", geo.taille_police_meta
                )
                <= w_c - 2.0 * mm
                else cell.libelle
            )
            c.setFont("Helvetica-Bold", geo.taille_police_meta)
            c.setFillColor(C_N700)
            c.drawCentredString(
                cx,
                y_bas_hdr + h_niv2 * 0.36,
                _tronquer_largeur(lib_mois, "Helvetica-Bold", geo.taille_police_meta, w_c - 1.5 * mm),
            )
        elif cell.sous_libelle and w_c >= (6.5 * mm if fenetre.echelle == "JOUR" else 11.0 * mm):
            f_top = geo.taille_police_meta
            f_bot = max(5.2, geo.taille_police_meta - 0.9)
            c.setFont("Helvetica-Bold", f_top)
            c.setFillColor(C_N500 if cell.est_weekend else C_N800)
            c.drawCentredString(
                cx,
                y_bas_hdr + h_niv2 * 0.56,
                _tronquer_largeur(cell.libelle, "Helvetica-Bold", f_top, w_c - 1.0 * mm),
            )
            c.setFont("Helvetica", f_bot)
            c.setFillColor(C_N500)
            c.drawCentredString(
                cx,
                y_bas_hdr + h_niv2 * 0.16,
                _tronquer_largeur(cell.sous_libelle, "Helvetica", f_bot, w_c - 1.0 * mm),
            )
        else:
            c.setFont("Helvetica-Bold", geo.taille_police_meta)
            c.setFillColor(C_N500 if cell.est_weekend else C_N700)
            c.drawCentredString(
                cx,
                y_bas_hdr + h_niv2 * 0.36,
                _tronquer_largeur(cell.libelle, "Helvetica-Bold", geo.taille_police_meta, w_c - 1.0 * mm),
            )

    # Libellés d'en-tête colonnes gauches
    c.setFont("Helvetica-Bold", geo.taille_police_hdr)
    c.setFillColor(C_N700)
    y_txt = y_bas_hdr + (geo.h_entete_frise / 2.0) - geo.taille_police_hdr * 0.34
    c.drawString(x_num + 1.8 * mm, y_txt, assainir_texte_pdf("N°"))
    c.drawString(x_tache + 1.8 * mm, y_txt, assainir_texte_pdf("Tâche / Lot"))
    if geo.afficher_colonne_dates:
        c.drawString(x_dates + 1.8 * mm, y_txt, assainir_texte_pdf("Période"))
    c.drawRightString(x_avanc + geo.l_avanc - 1.8 * mm, y_txt, "Avanc.")

    # Filets structurants
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.55)
    c.line(x_frise, y_milieu, geo.x_frise_fin, y_milieu)
    c.line(geo.marge_x, y_bas_hdr, geo.x_frise_fin, y_bas_hdr)

    separateurs = [x_tache, x_avanc]
    if geo.afficher_colonne_dates:
        separateurs.insert(1, x_dates)
    for x_sep in separateurs:
        c.line(x_sep, y_bas_grille, x_sep, y_top)

    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.85)
    c.line(x_frise, y_bas_grille, x_frise, y_top)

    # Cadre extérieur de la grille
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.65)
    c.rect(
        geo.marge_x,
        y_bas_grille,
        geo.l_utile,
        geo.h_entete_frise + hauteur_corps_grille,
        stroke=1,
        fill=0,
    )

    c.restoreState()
    return y_bas_hdr


def _dessiner_fleche_dependance(
    c: canvas.Canvas,
    *,
    dep: _DependancePdf,
    g_pred: _GeometrieBarrePdf,
    g_succ: _GeometrieBarrePdf,
    geo: _GeometriePage,
) -> None:
    """Route et dessine une flèche orthogonale (`FS`, `SS`, `FF`, `SF`) fidèle à l'écran."""
    y1 = g_pred.y_centre
    y2 = g_succ.y_centre
    direction = -1.0 if y2 < y1 else 1.0  # En ReportLab, Y décroît en descendant
    marge_sortie = 2.4 * mm
    marge_entree = 2.4 * mm
    marge_boucle = 3.0 * mm
    demi_ligne = geo.h_ligne * 0.48

    type_lien = (dep.type_lien or "FS").upper()
    points: list[tuple[float, float]] = []
    dir_arrivee = 1  # +1 flèche vers la droite, -1 flèche vers la gauche

    if type_lien == "SS":
        x1, x2 = g_pred.x_gauche, g_succ.x_gauche
        x_boucle = max(geo.x_frise_deb + 1.0 * mm, min(x1, x2) - marge_boucle)
        points = [(x1, y1), (x_boucle, y1), (x_boucle, y2), (x2, y2)]
        dir_arrivee = 1
    elif type_lien == "FF":
        x1, x2 = g_pred.x_droite, g_succ.x_droite
        x_boucle = min(geo.x_frise_fin - 1.0 * mm, max(x1, x2) + marge_boucle)
        points = [(x1, y1), (x_boucle, y1), (x_boucle, y2), (x2, y2)]
        dir_arrivee = -1
    elif type_lien == "SF":
        x1, x2 = g_pred.x_gauche, g_succ.x_droite
        if x1 >= x2 + marge_sortie + 1.0 * mm:
            x_coude = x1 - min(marge_sortie + 1.0 * mm, (x1 - x2) / 2.0)
            points = [(x1, y1), (x_coude, y1), (x_coude, y2), (x2, y2)]
        else:
            x_sortie = max(geo.x_frise_deb + 1.0 * mm, x1 - marge_sortie)
            x_entree = min(geo.x_frise_fin - 1.0 * mm, x2 + marge_entree)
            y_couloir = y1 + direction * demi_ligne
            points = [
                (x1, y1),
                (x_sortie, y1),
                (x_sortie, y_couloir),
                (x_entree, y_couloir),
                (x_entree, y2),
                (x2, y2),
            ]
        dir_arrivee = -1
    else:  # FS (défaut)
        x1, x2 = g_pred.x_droite, g_succ.x_gauche
        if x2 >= x1 + marge_sortie + 1.0 * mm:
            x_coude = x1 + min(marge_sortie + 1.0 * mm, (x2 - x1) / 2.0)
            points = [(x1, y1), (x_coude, y1), (x_coude, y2), (x2, y2)]
        else:
            x_sortie = min(geo.x_frise_fin - 1.0 * mm, x1 + marge_sortie)
            x_entree = max(geo.x_frise_deb + 1.0 * mm, x2 - marge_entree)
            y_couloir = y1 + direction * demi_ligne
            points = [
                (x1, y1),
                (x_sortie, y1),
                (x_sortie, y_couloir),
                (x_entree, y_couloir),
                (x_entree, y2),
                (x2, y2),
            ]
        dir_arrivee = 1

    if dep.respectee is False:
        couleur = _C_LIEN_KO
        epaisseur = 0.85
    elif dep.respectee is True:
        couleur = _C_LIEN_OK
        epaisseur = 0.65
    else:
        couleur = _C_LIEN_NEUTRE
        epaisseur = 0.6

    c.saveState()
    c.setStrokeColor(couleur)
    c.setFillColor(couleur)
    c.setLineWidth(epaisseur)
    if dep.respectee is None:
        c.setDash(2, 2)

    p = c.beginPath()
    p.moveTo(points[0][0], points[0][1])
    for px, py in points[1:]:
        p.lineTo(px, py)
    c.drawPath(p, stroke=1, fill=0)

    # Pointe de flèche au point d'arrivée
    c.setDash()
    ax, ay = points[-1]
    t_len = 1.6 * mm
    t_demi = 0.85 * mm
    tri = c.beginPath()
    tri.moveTo(ax, ay)
    tri.lineTo(ax - dir_arrivee * t_len, ay + t_demi)
    tri.lineTo(ax - dir_arrivee * t_len, ay - t_demi)
    tri.close()
    c.drawPath(tri, stroke=0, fill=1)
    c.restoreState()


def _dessiner_lignes_et_barres(
    c: canvas.Canvas,
    *,
    geo: _GeometriePage,
    lignes: list[_LignePlanningPdf],
    dependances: list[_DependancePdf],
    afficher_dependances: bool,
    y_depart: float,
    fenetre: _FenetreFrise,
    aujourdhui: date,
    palette: dict[str, Any],
) -> None:
    c.saveState()
    x_frise_deb = geo.x_frise_deb
    x_frise_fin = geo.x_frise_fin
    hauteur_totale = len(lignes) * geo.h_ligne
    y_bas_tout = y_depart - hauteur_totale

    # 1. Fonds de lignes et colonnes gauches (N°, Intitulé, Période A3, Avanc.)
    geometries_page: dict[UUID, _GeometrieBarrePdf] = {}

    for idx, ligne in enumerate(lignes):
        y_haut = y_depart - idx * geo.h_ligne
        y_bas = y_haut - geo.h_ligne
        y_centre = y_bas + geo.h_ligne / 2.0
        terminee = _est_terminee(ligne)

        # Fond alterné (laisse transparaître les week-ends dans la zone frise)
        if not ligne.est_feuille:
            c.setFillColor(_C_PARENT_LIGNE_BG)
            c.rect(geo.marge_x + 0.4, y_bas + 0.25, geo.l_gauche - 0.8, geo.h_ligne - 0.5, stroke=0, fill=1)
        elif idx % 2 == 1:
            c.setFillColor(C_N50)
            c.rect(geo.marge_x + 0.4, y_bas + 0.25, geo.l_gauche - 0.8, geo.h_ligne - 0.5, stroke=0, fill=1)

        # Filet horizontal de ligne
        c.setStrokeColor(C_N100)
        c.setLineWidth(0.35)
        c.line(geo.marge_x, y_bas, x_frise_fin, y_bas)

        # Colonne N°
        c.setFont("Courier", geo.taille_police_num)
        c.setFillColor(C_N500)
        c.drawString(
            geo.marge_x + 1.8 * mm,
            y_centre - geo.taille_police_num * 0.34,
            _tronquer_largeur(ligne.numero, "Courier", geo.taille_police_num, geo.l_num - 3.0 * mm),
        )

        # Colonne Intitulé (retrait hiérarchique + chevron / pastille / losange)
        retrait = min(ligne.profondeur, 5) * geo.retrait_niveau
        x_lib = geo.marge_x + geo.l_num + 1.8 * mm + retrait

        if not ligne.est_feuille:
            # Chevron parent discret (v déplié, > si enfants masqués)
            c.setStrokeColor(C_N600)
            c.setLineWidth(0.75)
            xc = x_lib + 1.0 * mm
            if ligne.a_enfants_caches:
                c.line(xc - 0.6 * mm, y_centre + 0.9 * mm, xc + 0.7 * mm, y_centre)
                c.line(xc + 0.7 * mm, y_centre, xc - 0.6 * mm, y_centre - 0.9 * mm)
            else:
                c.line(xc - 0.9 * mm, y_centre + 0.5 * mm, xc, y_centre - 0.6 * mm)
                c.line(xc, y_centre - 0.6 * mm, xc + 0.9 * mm, y_centre + 0.5 * mm)
            x_lib += 3.0 * mm
        elif ligne.est_jalon:
            c.setFillColor(
                _C_RETARD_FILL if ligne.est_en_retard else (_C_SUCCES_FILL if terminee else _C_JALON)
            )
            p_jal = c.beginPath()
            xc, r = x_lib + 1.1 * mm, 1.15 * mm
            p_jal.moveTo(xc, y_centre + r)
            p_jal.lineTo(xc + r, y_centre)
            p_jal.lineTo(xc, y_centre - r)
            p_jal.lineTo(xc - r, y_centre)
            p_jal.close()
            c.drawPath(p_jal, stroke=0, fill=1)
            x_lib += 3.0 * mm
        else:
            c.setFillColor(
                _C_RETARD_FILL
                if ligne.est_en_retard
                else (_C_SUCCES_FILL if terminee else palette["500"])
            )
            c.circle(x_lib + 1.0 * mm, y_centre, 0.85 * mm, stroke=0, fill=1)
            x_lib += 2.8 * mm

        font_lib = "Helvetica-Bold" if not ligne.est_feuille else "Helvetica"
        c.setFont(font_lib, geo.taille_police_lib)
        c.setFillColor(C_N900 if ligne.complet else C_N400)
        x_fin_tache = geo.marge_x + geo.l_num + geo.l_tache - 1.5 * mm
        max_w_lib = max(14.0 * mm, x_fin_tache - x_lib)
        c.drawString(
            x_lib,
            y_centre - geo.taille_police_lib * 0.34,
            _tronquer_largeur(ligne.libelle, font_lib, geo.taille_police_lib, max_w_lib),
        )

        # Colonne Période (A3 uniquement)
        if geo.afficher_colonne_dates and ligne.complet:
            c.setFont("Helvetica", geo.taille_police_meta)
            c.setFillColor(C_N700)
            c.drawString(
                geo.marge_x + geo.l_num + geo.l_tache + 1.6 * mm,
                y_centre - geo.taille_police_meta * 0.34,
                _tronquer_largeur(
                    _fmt_periode(ligne.debut, ligne.fin),
                    "Helvetica",
                    geo.taille_police_meta,
                    geo.l_dates - 2.8 * mm,
                ),
            )

        # Colonne Avancement % + pastille rouge de retard (fidèle à l'écran)
        if ligne.complet:
            x_avanc_droite = geo.x_frise_deb - 1.8 * mm
            av_txt = _fmt_pct(ligne.avancement)
            font_av = "Helvetica-Bold" if ligne.est_en_retard else "Helvetica"
            c.setFont(font_av, geo.taille_police_lib - 0.3)
            c.setFillColor(
                _C_RETARD_FILL
                if ligne.est_en_retard
                else (_C_SUCCES_FILL if terminee else C_N700)
            )
            c.drawRightString(
                x_avanc_droite,
                y_centre - (geo.taille_police_lib - 0.3) * 0.34,
                assainir_texte_pdf(av_txt),
            )
            if ligne.est_en_retard:
                w_av = pdfmetrics.stringWidth(
                    assainir_texte_pdf(av_txt), font_av, geo.taille_police_lib - 0.3
                )
                x_dot = x_avanc_droite - w_av - 2.0 * mm
                if x_dot > geo.x_frise_deb - geo.l_avanc + 1.2 * mm:
                    c.setFillColor(_C_RETARD_FILL)
                    c.circle(x_dot, y_centre, 0.85 * mm, stroke=0, fill=1)

        # Précalcul géométrie barre dans la frise pour les flèches + dessin
        if (
            ligne.complet
            and ligne.debut
            and ligne.fin
            and ligne.fin >= fenetre.debut
            and ligne.debut <= fenetre.fin
        ):
            x_raw0 = _x_pour_jour(ligne.debut, fenetre, geo, fin_jour=False)
            x_raw1 = _x_pour_jour(ligne.fin, fenetre, geo, fin_jour=True)
            x0 = max(x_frise_deb, x_raw0)
            x1 = min(x_frise_fin, x_raw1)
            if ligne.est_jalon:
                xc = min(x_frise_fin - geo.rayon_jalon, max(x_frise_deb + geo.rayon_jalon, x_raw0))
                geometries_page[ligne.element_id] = _GeometrieBarrePdf(
                    x_gauche=xc - geo.rayon_jalon,
                    x_droite=xc + geo.rayon_jalon,
                    y_centre=y_centre,
                    est_jalon=True,
                )
            else:
                largeur_clip = max(1.6 * mm, x1 - x0)
                geometries_page[ligne.element_id] = _GeometrieBarrePdf(
                    x_gauche=x0,
                    x_droite=min(x_frise_fin, x0 + largeur_clip),
                    y_centre=y_centre,
                    est_jalon=False,
                )

    # 2. Flèches de dépendances (clippées dans le rectangle de la frise, sous les barres)
    if afficher_dependances and dependances and geometries_page:
        c.saveState()
        clip_path = c.beginPath()
        clip_path.rect(x_frise_deb, y_bas_tout, geo.l_frise, hauteur_totale)
        c.clipPath(clip_path, stroke=0, fill=0)
        for dep in dependances:
            g_pred = geometries_page.get(dep.predecesseur_id)
            g_succ = geometries_page.get(dep.successeur_id)
            if g_pred is not None and g_succ is not None:
                _dessiner_fleche_dependance(
                    c,
                    dep=dep,
                    g_pred=g_pred,
                    g_succ=g_succ,
                    geo=geo,
                )
        c.restoreState()

    # 3. Ligne verticale « Aujourd'hui » (si comprise dans la fenêtre)
    if fenetre.debut <= aujourdhui <= fenetre.fin:
        x_auj = _x_pour_jour(aujourdhui, fenetre, geo, fin_jour=False) + (
            0.5 / fenetre.nb_jours * geo.l_frise
        )
        c.saveState()
        c.setStrokeColor(palette["600"])
        c.setLineWidth(1.0)
        c.setDash(3, 2)
        c.line(x_auj, y_bas_tout, x_auj, y_depart)
        c.setDash()
        c.setFont("Helvetica-Bold", 5.8 if geo.format_papier == "A4" else 6.3)
        c.setFillColor(palette["700"])
        c.drawCentredString(
            min(x_frise_fin - 8.5 * mm, max(x_frise_deb + 8.5 * mm, x_auj)),
            y_depart + 0.6 * mm,
            "Aujourd'hui",
        )
        c.restoreState()

    # 4. Baseline d'origine + Barres / Enveloppes / Jalons + Repère théorique + % à droite
    for idx, ligne in enumerate(lignes):
        if not ligne.complet:
            continue
        y_haut = y_depart - idx * geo.h_ligne
        y_bas = y_haut - geo.h_ligne
        y_centre = y_bas + geo.h_ligne / 2.0
        terminee = _est_terminee(ligne)

        # Baseline d'origine (fine barre grise sous la barre principale, fidèle à l'écran)
        if (
            ligne.debut_baseline
            and ligne.fin_baseline
            and ligne.fin_baseline >= fenetre.debut
            and ligne.debut_baseline <= fenetre.fin
        ):
            xb0 = max(x_frise_deb, _x_pour_jour(ligne.debut_baseline, fenetre, geo, fin_jour=False))
            xb1 = min(x_frise_fin, _x_pour_jour(ligne.fin_baseline, fenetre, geo, fin_jour=True))
            if xb1 - xb0 >= 0.8 * mm:
                c.setFillColor(_C_BASELINE)
                c.roundRect(xb0, y_bas + 0.85 * mm, xb1 - xb0, 1.05 * mm, 0.5 * mm, stroke=0, fill=1)

        if not (
            ligne.debut
            and ligne.fin
            and ligne.fin >= fenetre.debut
            and ligne.debut <= fenetre.fin
        ):
            continue

        coupe_gauche = ligne.debut < fenetre.debut
        coupe_droite = ligne.fin > fenetre.fin
        x_raw0 = _x_pour_jour(ligne.debut, fenetre, geo, fin_jour=False)
        x_raw1 = _x_pour_jour(ligne.fin, fenetre, geo, fin_jour=True)
        w_raw = max(1.6 * mm, x_raw1 - x_raw0)
        x0 = max(x_frise_deb, x_raw0)
        x1 = min(x_frise_fin, x_raw1)
        largeur = max(1.6 * mm, x1 - x0)

        pct = max(0.0, min(100.0, float(ligne.avancement or 0.0)))
        x_fin_visuel = x0 + largeur

        if ligne.est_jalon:
            xc = min(x_frise_fin - geo.rayon_jalon, max(x_frise_deb + geo.rayon_jalon, x_raw0))
            r = geo.rayon_jalon
            c.setFillColor(
                _C_RETARD_FILL if ligne.est_en_retard else (_C_SUCCES_FILL if terminee else _C_JALON)
            )
            c.setStrokeColor(C_N900)
            c.setLineWidth(0.55)
            p = c.beginPath()
            p.moveTo(xc, y_centre + r)
            p.lineTo(xc + r, y_centre)
            p.lineTo(xc, y_centre - r)
            p.lineTo(xc - r, y_centre)
            p.close()
            c.drawPath(p, stroke=1, fill=1)
            x_fin_visuel = xc + r

        elif not ligne.est_feuille:
            # Enveloppe parente ardoise sombre + pattes aux extrémités (fidèle à l'écran)
            h_corps = 1.6 * mm
            h_patte = 2.8 * mm
            l_patte = min(1.5 * mm, largeur / 3.0)
            y_top_env = y_centre + 1.5 * mm
            p_env = c.beginPath()
            p_env.moveTo(x0, y_top_env)
            p_env.lineTo(x0 + largeur, y_top_env)
            if not coupe_droite:
                p_env.lineTo(x0 + largeur, y_top_env - h_patte)
                p_env.lineTo(x0 + largeur - l_patte, y_top_env - h_corps)
            else:
                p_env.lineTo(x0 + largeur, y_top_env - h_corps)
            if not coupe_gauche:
                p_env.lineTo(x0 + l_patte, y_top_env - h_corps)
                p_env.lineTo(x0, y_top_env - h_patte)
            else:
                p_env.lineTo(x0, y_top_env - h_corps)
            p_env.close()
            c.setFillColor(_C_PARENT)
            c.drawPath(p_env, stroke=0, fill=1)

            # Trait d'avancement physique sur le sommet de l'enveloppe
            if pct > 0:
                x_av_fin = min(x1, x_raw0 + w_raw * (pct / 100.0))
                if x_av_fin > x0:
                    c.setFillColor(
                        _C_RETARD_FILL
                        if ligne.est_en_retard
                        else (_C_SUCCES_FILL if terminee else palette["500"])
                    )
                    c.rect(x0, y_top_env - 1.1 * mm, x_av_fin - x0, 1.1 * mm, stroke=0, fill=1)

            # Repère d'avancement théorique
            if ligne.avancement_temporel is not None:
                pct_t = max(0.0, min(100.0, float(ligne.avancement_temporel)))
                x_theo = x_raw0 + w_raw * (pct_t / 100.0)
                if x_frise_deb <= x_theo <= x_frise_fin:
                    c.setStrokeColor(C_N900)
                    c.setLineWidth(0.95)
                    c.line(x_theo, y_top_env + 0.5 * mm, x_theo, y_top_env - h_patte - 0.3 * mm)

        else:
            # Barre de tâche feuille (remplissage + bordure + progression + repère théorique)
            h_b = geo.h_barre_feuille
            y_b = y_centre - h_b / 2.0 + 0.45 * mm
            if ligne.est_en_retard:
                c_bg, c_fill, c_brd = _C_RETARD_BG, _C_RETARD_FILL, _C_RETARD_BRD
            elif terminee:
                c_bg, c_fill, c_brd = _C_SUCCES_BG, _C_SUCCES_FILL, _C_SUCCES_BRD
            else:
                c_bg, c_fill, c_brd = palette["100"], palette["500"], palette["200"]

            c.setFillColor(c_bg)
            c.setStrokeColor(c_brd)
            c.setLineWidth(0.55)
            c.roundRect(x0, y_b, largeur, h_b, 1.1 * mm, stroke=1, fill=1)

            if pct > 0:
                x_av_fin = min(x1, x_raw0 + w_raw * (pct / 100.0))
                if x_av_fin > x0:
                    c.setFillColor(c_fill)
                    c.roundRect(
                        x0,
                        y_b,
                        max(0.8 * mm, x_av_fin - x0),
                        h_b,
                        1.0 * mm,
                        stroke=0,
                        fill=1,
                    )

            # Repère d'avancement théorique (trait vertical noir + petit triangle supérieur)
            if ligne.avancement_temporel is not None:
                pct_t = max(0.0, min(100.0, float(ligne.avancement_temporel)))
                x_theo = x_raw0 + w_raw * (pct_t / 100.0)
                if x_frise_deb <= x_theo <= x_frise_fin:
                    c.setStrokeColor(C_N900)
                    c.setFillColor(C_N900)
                    c.setLineWidth(0.95)
                    c.line(x_theo, y_b - 0.35 * mm, x_theo, y_b + h_b + 0.45 * mm)
                    tri_t = c.beginPath()
                    tri_t.moveTo(x_theo - 0.85 * mm, y_b + h_b + 1.15 * mm)
                    tri_t.lineTo(x_theo + 0.85 * mm, y_b + h_b + 1.15 * mm)
                    tri_t.lineTo(x_theo, y_b + h_b + 0.35 * mm)
                    tri_t.close()
                    c.drawPath(tri_t, stroke=0, fill=1)

        # Indicateurs de continuité hors fenêtre (< / >)
        if coupe_gauche or coupe_droite:
            c.setFont("Helvetica-Bold", 6.2)
            c.setFillColor(C_N700)
            if coupe_gauche:
                c.drawString(x_frise_deb + 0.5 * mm, y_centre - 2.0, "<")
            if coupe_droite:
                c.drawRightString(x_frise_fin - 0.5 * mm, y_centre - 2.0, ">")

        # Étiquette % discrète à droite de la barre (si elle tient dans la frise)
        if ligne.avancement is not None and not coupe_droite:
            pct_txt = assainir_texte_pdf(_fmt_pct(ligne.avancement))
            w_pct = pdfmetrics.stringWidth(pct_txt, "Helvetica", geo.taille_police_pct)
            x_pct = x_fin_visuel + 1.5 * mm
            if x_pct + w_pct <= x_frise_fin - 1.0 * mm:
                c.setFont("Helvetica", geo.taille_police_pct)
                c.setFillColor(C_N600)
                c.drawString(x_pct, y_centre - geo.taille_police_pct * 0.34, pct_txt)

    c.restoreState()


def _dessiner_legende_et_pied(
    c: canvas.Canvas,
    *,
    geo: _GeometriePage,
    palette: dict[str, Any],
    resolu: dict[str, Any],
    afficher_dependances: bool,
    page_num: int,
    total_pages: int,
) -> None:
    """Dessine la légende fidèle à l'écran et le pied de page configuré par zones."""
    c.saveState()
    y_legende = geo.marge_bot + geo.h_pied + 0.8 * mm
    y_mid_leg = y_legende + geo.h_legende * 0.42
    f_leg = 6.9 if geo.format_papier == "A3" else 6.0
    gap = 4.5 * mm if geo.format_papier == "A3" else 3.0 * mm
    x = geo.marge_x

    def _texte_legende(libelle: str) -> None:
        nonlocal x
        txt = assainir_texte_pdf(libelle)
        c.setFont("Helvetica", f_leg)
        c.setFillColor(C_N700)
        c.drawString(x, y_mid_leg - f_leg * 0.34, txt)
        x += pdfmetrics.stringWidth(txt, "Helvetica", f_leg) + gap

    # 1. Enveloppe parente
    c.setFillColor(_C_PARENT)
    c.rect(x, y_mid_leg - 0.8 * mm, 3.6 * mm, 1.6 * mm, stroke=0, fill=1)
    x += 4.6 * mm
    _texte_legende("Enveloppe parente")

    # 2. Avancement physique
    c.setFillColor(palette["500"])
    c.roundRect(x, y_mid_leg - 1.1 * mm, 3.6 * mm, 2.2 * mm, 0.7 * mm, stroke=0, fill=1)
    x += 4.6 * mm
    _texte_legende("Avancement physique")

    # 3. En retard
    c.setFillColor(_C_RETARD_FILL)
    c.roundRect(x, y_mid_leg - 1.1 * mm, 3.6 * mm, 2.2 * mm, 0.7 * mm, stroke=0, fill=1)
    x += 4.6 * mm
    _texte_legende("En retard")

    # 4. Avancement théorique
    c.setStrokeColor(C_N900)
    c.setLineWidth(1.0)
    c.line(x + 0.9 * mm, y_mid_leg - 1.4 * mm, x + 0.9 * mm, y_mid_leg + 1.4 * mm)
    x += 2.6 * mm
    _texte_legende("Avancement théorique")

    # 5. Baseline d'origine
    c.setFillColor(_C_BASELINE)
    c.roundRect(x, y_mid_leg - 0.55 * mm, 3.8 * mm, 1.1 * mm, 0.5 * mm, stroke=0, fill=1)
    x += 4.8 * mm
    _texte_legende("Baseline d'origine")

    # 6. Jalon
    c.setFillColor(_C_JALON)
    p_j = c.beginPath()
    xj, rj = x + 1.3 * mm, 1.2 * mm
    p_j.moveTo(xj, y_mid_leg + rj)
    p_j.lineTo(xj + rj, y_mid_leg)
    p_j.lineTo(xj, y_mid_leg - rj)
    p_j.lineTo(xj - rj, y_mid_leg)
    p_j.close()
    c.drawPath(p_j, stroke=0, fill=1)
    x += 3.5 * mm
    _texte_legende("Jalon")

    # 7. Liens de dépendance (si affichés)
    if afficher_dependances:
        c.setStrokeColor(_C_LIEN_OK)
        c.setLineWidth(0.9)
        c.line(x, y_mid_leg, x + 3.6 * mm, y_mid_leg)
        x += 4.5 * mm
        _texte_legende("Lien respecté")

        c.setStrokeColor(_C_LIEN_KO)
        c.setLineWidth(0.9)
        c.line(x, y_mid_leg, x + 3.6 * mm, y_mid_leg)
        x += 4.5 * mm
        _texte_legende("Lien en conflit")

    # 8. Aujourd'hui
    c.setStrokeColor(palette["600"])
    c.setLineWidth(1.0)
    c.setDash(2, 1.5)
    c.line(x + 0.8 * mm, y_mid_leg - 1.5 * mm, x + 0.8 * mm, y_mid_leg + 1.5 * mm)
    c.setDash()
    x += 2.6 * mm
    _texte_legende("Aujourd'hui")

    # --- Pied de page marque blanche (GAUCHE / CENTRE / DROITE) + Page X / Y ---
    y_filet = geo.marge_bot + geo.h_pied - 1.4 * mm
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.55)
    c.line(geo.marge_x, y_filet, geo.x_frise_fin, y_filet)

    pied_cfg = resolu.get("pied") or {}
    zones_pied = _grouper_elements_zones(
        pied_cfg.get("elements") or [],
        pied_cfg.get("lignes") or [],
        "BAS",
    )

    f_pied = 7.0 if geo.format_papier == "A3" else 6.2
    page_txt = f"Page {page_num} / {total_pages}"
    w_page_num = pdfmetrics.stringWidth(page_txt, "Helvetica-Bold", f_pied) + 4.0 * mm

    c.setFont("Helvetica-Bold", f_pied)
    c.setFillColor(C_N600)
    y_pied_bas = geo.marge_bot + 1.4 * mm
    y_pied_haut = geo.marge_bot + 4.4 * mm
    c.drawRightString(geo.x_frise_fin, y_pied_bas, page_txt)

    has_pied_haut = any(v == "HAUT" for (v, _h) in zones_pied)
    c.setFont("Helvetica", f_pied)
    c.setFillColor(C_N500)
    x_centre = geo.marge_x + geo.l_utile / 2.0

    for v_pos, y_txt in (("HAUT", y_pied_haut), ("BAS", y_pied_bas)):
        if v_pos == "HAUT" and not has_pied_haut:
            continue
        txt_g = zones_pied.get((v_pos, "GAUCHE"), "")
        txt_c = zones_pied.get((v_pos, "CENTRE"), "")
        txt_d = zones_pied.get((v_pos, "DROITE"), "")
        reserve_droite = w_page_num if v_pos == "BAS" else 0.0
        l_dispo = geo.l_utile - reserve_droite

        if txt_c and (txt_g or txt_d):
            w_g = l_dispo * 0.34
            w_c = l_dispo * 0.32
            w_d = l_dispo * 0.32
        elif txt_g and txt_d:
            w_g = l_dispo * 0.52
            w_c = 0.0
            w_d = l_dispo * 0.44
        else:
            w_g = l_dispo
            w_c = l_dispo
            w_d = l_dispo

        if txt_g:
            c.drawString(geo.marge_x, y_txt, _tronquer_largeur(txt_g, "Helvetica", f_pied, w_g))
        if txt_c:
            c.drawCentredString(x_centre, y_txt, _tronquer_largeur(txt_c, "Helvetica", f_pied, w_c))
        if txt_d:
            c.drawRightString(
                geo.x_frise_fin - reserve_droite,
                y_txt,
                _tronquer_largeur(txt_d, "Helvetica", f_pied, w_d),
            )

    c.restoreState()


def _periode_par_defaut(
    *,
    projet: Projet,
    lignes: list[_LignePlanningPdf],
    filtre_actif: bool,
    aujourdhui: date,
    format_papier: str,
    echelle: str,
) -> tuple[date, date]:
    """Calcule la période par défaut : aujourd'hui (ou début du projet s'il n'a pas démarré
    ou s'est déjà achevé), bornée au plafond d'une page horizontale."""
    lignes_datees = [
        lp for lp in lignes if lp.complet and lp.debut is not None and lp.fin is not None
    ]
    lignes_bornes = (
        [lp for lp in lignes_datees if lp.est_cible_filtre] if filtre_actif else lignes_datees
    ) or lignes_datees

    projet_debut = (
        projet.date_debut_prevue
        or projet.date_debut_baseline
        or projet.date_debut_contractuelle
        or (min(lp.debut for lp in lignes_bornes if lp.debut) if lignes_bornes else None)
    )
    projet_fin = (
        projet.date_fin_prevue
        or projet.date_fin_baseline
        or projet.date_fin_contractuelle
        or (max(lp.fin for lp in lignes_bornes if lp.fin) if lignes_bornes else None)
    )

    if projet_debut is None and projet_fin is None:
        raise PlanningPdfSansDates()

    if projet_debut and projet_debut > aujourdhui:
        debut = projet_debut
    elif projet_fin and projet_fin < aujourdhui and projet_debut:
        debut = projet_debut
    else:
        debut = aujourdhui

    fin_plafond = borner_fin_periode(debut, format_papier, echelle)
    if projet_fin and projet_fin >= debut:
        fin = min(projet_fin, fin_plafond)
    else:
        fin = fin_plafond
    return debut, fin


def _paginer_lignes(
    lignes: list[_LignePlanningPdf],
    geo: _GeometriePage,
) -> list[list[_LignePlanningPdf]]:
    """Découpe les lignes verticalement : page 1 (en-tête complet) puis pages 2..N (compact)."""
    if not lignes:
        return [[]]
    pages: list[list[_LignePlanningPdf]] = []
    cap_p1 = geo.max_lignes(est_premiere_page=True)
    cap_suiv = geo.max_lignes(est_premiere_page=False)
    pages.append(lignes[:cap_p1])
    cur = cap_p1
    while cur < len(lignes):
        pages.append(lignes[cur : cur + cap_suiv])
        cur += cap_suiv
    return pages


def _avancement_global_projet(projet: Projet, arbre, resultats: dict) -> float | None:
    if not arbre.elements:
        return None
    res_proj = resultat_projet(projet, arbre=arbre, resultats=resultats)
    if res_proj.physique is not None:
        return float(res_proj.physique)
    reel = getattr(projet, "avancement_reel", None)
    if reel is not None:
        return float(reel)
    return None


def generer_pdf_planning(
    projet: Projet,
    utilisateur,
    request=None,
    *,
    format_papier: str = "A3",
    echelle: str = "SEMAINE",
    date_debut: date | None = None,
    date_fin: date | None = None,
    elements_ids: list[str] | None = None,
    vue_exacte: bool = False,
    afficher_dependances: bool = True,
) -> tuple[bytes, str]:
    """Génère le PDF paysage A3 ou A4 du planning sur 1 page horizontale (pagination verticale)."""
    fmt = (format_papier or "A3").strip().upper()
    if fmt not in FORMATS_PLANNING_PDF:
        fmt = "A3"
    ech = (echelle or "SEMAINE").strip().upper()
    if ech not in ECHELLES_PLANNING_PDF:
        ech = "SEMAINE"

    arbre = charger_arbre(projet, actifs_seulement=True)
    acces = visibilite(arbre, utilisateur, request)
    aujourdhui = timezone.localdate()
    calendrier = calendrier_pour_elements([projet, *arbre.elements], aujourdhui)
    resultats = calculer_arbre(arbre)
    temporels = calculer_temporels_arbre(arbre, resultats, aujourdhui, calendrier)
    numeros = arbre.numerotation()
    voir_montants = peut_voir_montants(utilisateur, request)

    filtre_uuids: set[UUID] | None = None
    if elements_ids is not None:
        filtre_uuids = set()
        for raw in elements_ids:
            try:
                filtre_uuids.add(UUID(str(raw)))
            except ValueError:
                continue

    lignes = _collecter_lignes(
        arbre,
        acces,
        resultats,
        temporels,
        numeros,
        filtre_ids=filtre_uuids,
        vue_exacte=vue_exacte,
    )
    if not lignes:
        raise PlanningPdfSansDates()

    # Résolution de la période [date_debut, date_fin] et contrôle strict du plafond 1 page horizontale
    if date_debut is None and date_fin is None:
        debut_eff, fin_eff = _periode_par_defaut(
            projet=projet,
            lignes=lignes,
            filtre_actif=filtre_uuids is not None,
            aujourdhui=aujourdhui,
            format_papier=fmt,
            echelle=ech,
        )
    elif date_debut is not None and date_fin is None:
        debut_eff = date_debut
        fin_eff = borner_fin_periode(date_debut, fmt, ech)
    elif date_debut is None and date_fin is not None:
        debut_eff = date_fin
        fin_eff = date_fin
    else:
        assert date_debut is not None and date_fin is not None
        debut_eff, fin_eff = (date_debut, date_fin) if date_debut <= date_fin else (date_fin, date_debut)

    plafond = PLAFONDS_PLANNING_PDF[fmt][ech]
    nb_unites = compter_unites_periode(debut_eff, fin_eff, ech)
    if nb_unites > plafond:
        raise PlanningPdfFenetreDepassee(
            _(
                "La période sélectionnée couvre %(nb)d %(unite)s, ce qui dépasse le maximum "
                "de %(max)d %(unite)s sur une page %(fmt)s paysage. Réduisez la période ou "
                "passez à une échelle plus large."
            )
            % {
                "nb": nb_unites,
                "max": plafond,
                "unite": _UNITES_PLURIEL[ech],
                "fmt": fmt,
            }
        )

    fenetre = _construire_fenetre_frise(debut_eff, fin_eff, ech)

    dependances: list[_DependancePdf] = []
    if afficher_dependances:
        for lien in Dependance.objects.filter(projet=projet):
            if (
                lien.predecesseur_id in arbre.par_id
                and lien.successeur_id in arbre.par_id
                and acces.get(lien.predecesseur_id) == COMPLET
                and acces.get(lien.successeur_id) == COMPLET
            ):
                dependances.append(
                    _DependancePdf(
                        predecesseur_id=lien.predecesseur_id,
                        successeur_id=lien.successeur_id,
                        type_lien=lien.type_lien,
                        decalage_jours=lien.decalage_jours,
                        respectee=respectee(
                            arbre.par_id[lien.predecesseur_id],
                            arbre.par_id[lien.successeur_id],
                            type_lien=lien.type_lien,
                            decalage_jours=lien.decalage_jours,
                            calendrier=calendrier,
                        ),
                    )
                )

    entreprise = getattr(projet, "entreprise", None) or entreprise_courante()
    palette = palette_primaire_entreprise(getattr(entreprise, "couleur_primaire", None))
    parametres = ParametresDocuments.courant(entreprise)
    resolu = svc_docs.resoudre_documents(parametres, entreprise)
    geo = _geometrie_pour(fmt)

    pages = _paginer_lignes(lignes, geo)
    total_pages = len(pages)

    nb_taches_feuilles = sum(1 for lp in lignes if lp.est_feuille and lp.complet)
    nb_retards = sum(1 for lp in lignes if lp.est_feuille and lp.complet and lp.est_en_retard)
    avancement_global = _avancement_global_projet(projet, arbre, resultats)

    nom_client = (
        getattr(entreprise, "nom_commercial", "")
        or getattr(entreprise, "raison_sociale", "")
        or ""
    ).strip()

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(geo.page_w, geo.page_h))
    c.setTitle(assainir_texte_pdf(f"Planning {fmt} - {projet.nom}"))
    c.setSubject(assainir_texte_pdf(f"Planning d'exécution {fmt} ({fenetre.libelle_periode})"))
    if nom_client:
        c.setAuthor(assainir_texte_pdf(nom_client))
        c.setCreator(assainir_texte_pdf(nom_client))
    else:
        c.setCreator("")

    for page_num, chunk in enumerate(pages, start=1):
        c.setFillColor(C_FOND_PAGE)
        c.rect(0, 0, geo.page_w, geo.page_h, stroke=0, fill=1)

        if page_num == 1:
            y_gantt_top = _dessiner_entete_page_1(
                c,
                geo=geo,
                projet=projet,
                entreprise=entreprise,
                resolu=resolu,
                parametres=parametres,
                palette=palette,
                fenetre=fenetre,
                avancement_global=avancement_global,
                nb_taches=nb_taches_feuilles,
                nb_retards=nb_retards,
                filtre_actif=filtre_uuids is not None,
                aujourdhui=aujourdhui,
                voir_montants=voir_montants,
            )
        else:
            y_gantt_top = _dessiner_entete_page_suivante(
                c,
                geo=geo,
                projet=projet,
                entreprise=entreprise,
                parametres=parametres,
                palette=palette,
                fenetre=fenetre,
                page_num=page_num,
                total_pages=total_pages,
            )

        h_grille = len(chunk) * geo.h_ligne
        y_lignes_debut = _dessiner_entete_gantt(
            c,
            geo=geo,
            y_top=y_gantt_top,
            hauteur_corps_grille=h_grille,
            fenetre=fenetre,
            palette=palette,
        )
        _dessiner_lignes_et_barres(
            c,
            geo=geo,
            lignes=chunk,
            dependances=dependances,
            afficher_dependances=afficher_dependances,
            y_depart=y_lignes_debut,
            fenetre=fenetre,
            aujourdhui=aujourdhui,
            palette=palette,
        )
        _dessiner_legende_et_pied(
            c,
            geo=geo,
            palette=palette,
            resolu=resolu,
            afficher_dependances=afficher_dependances,
            page_num=page_num,
            total_pages=total_pages,
        )
        c.showPage()

    c.save()

    journaliser(
        action=ActionAudit.EXPORT,
        type_entite="PlanningProjet",
        entite_id=projet.pk,
        utilisateur_id=getattr(utilisateur, "pk", None),
        valeur_apres={
            "format": f"PDF_{fmt}_{ech}",
            "format_papier": fmt,
            "echelle": ech,
            "date_debut": debut_eff.isoformat(),
            "date_fin": fin_eff.isoformat(),
            "unites": nb_unites,
            "pages": total_pages,
            "lignes": len(lignes),
            "afficher_dependances": afficher_dependances,
        },
    )

    ref_propre = (projet.reference or "planning").strip().lower().replace(" ", "-")
    nom_fichier = f"planning-{fmt.lower()}-{ref_propre}-{aujourdhui.isoformat()}.pdf"
    return buf.getvalue(), nom_fichier


def generer_pdf_planning_a3(
    projet: Projet,
    utilisateur,
    request=None,
    *,
    elements_ids: list[str] | None = None,
) -> tuple[bytes, str]:
    """Alias de compatibilité vers le générateur unifié A3 / A4."""
    return generer_pdf_planning(
        projet,
        utilisateur,
        request,
        format_papier="A3",
        echelle="TRIMESTRE",
        elements_ids=elements_ids,
    )
