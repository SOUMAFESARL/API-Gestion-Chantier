"""Générateur PDF grand format A3 paysage du planning par trimestres (US-S6-012).

Produit un document multi-pages 100 % marque blanche aux couleurs de
l'entreprise cliente :
- format A3 paysage (420 x 297 mm), découpé exactement 1 trimestre par page ;
- plafond explicite de 3 ans (12 trimestres max) avec erreur métier claire ;
- respect strict du périmètre utilisateur, de `voir_montants` et des filtres actifs ;
- en-tête et pied de page issus de `ParametresDocuments`, zéro mention « CCD Digital ».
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
from reportlab.lib.pagesizes import A3, landscape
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
    TINT_TONS,
    assainir_texte_pdf,
    charger_logo_entreprise_rl,
    palette_primaire_entreprise,
)
from apps.entreprises.selectors import entreprise_courante
from apps.projets.models import ModeMesure, ParametresDocuments, Projet
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.selectors.arbre_api import COMPLET, visibilite
from apps.projets.services import parametres_documents as svc_docs
from apps.projets.services.indicateurs_temporels import calendrier_pour_elements
from apps.projets.services.sante_calculs import calculer_arbre, calculer_temporels_arbre

__all__ = [
    "MAX_TRIMESTRES_PLANNING_PDF",
    "PlanningPdfFenetreDepassee",
    "PlanningPdfSansDates",
    "generer_pdf_planning_a3",
]

MAX_TRIMESTRES_PLANNING_PDF = 12  # Plafond strict : 3 ans (12 trimestres)

_PAGE_W, _PAGE_H = landscape(A3)  # 420 mm x 297 mm
_MARGE_X = 12 * mm
_MARGE_TOP = 10 * mm
_MARGE_BOT = 10 * mm
_L_UTILE = _PAGE_W - 2 * _MARGE_X

_L_NUM = 15 * mm
_L_TACHE = 88 * mm
_L_DATES = 34 * mm
_L_AVANC = 21 * mm
_L_GAUCHE = _L_NUM + _L_TACHE + _L_DATES + _L_AVANC
_L_FRISE = _L_UTILE - _L_GAUCHE

_H_ENTETE_BLOC = 30 * mm
_H_ENTETE_FRISE = 12 * mm
_H_LEGENDE = 8 * mm
_H_PIED = 10 * mm
_H_LIGNE = 8.2 * mm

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


class PlanningPdfFenetreDepassee(ErreurMetier):
    code_metier = "fenetre_planning_trop_large"
    default_detail = _(
        "La période du planning dépasse le plafond de 3 ans (12 trimestres) "
        "pour l'impression grand format."
    )


class PlanningPdfSansDates(ErreurMetier):
    code_metier = "planning_sans_dates"
    default_detail = _(
        "Aucune tâche planifiée avec des dates valides n'est disponible pour l'impression."
    )


@dataclass(frozen=True)
class _Trimestre:
    annee: int
    numero: int  # 1..4
    debut: date
    fin: date

    @property
    def libelle(self) -> str:
        m_deb = (self.numero - 1) * 3 + 1
        m_fin = m_deb + 2
        return f"T{self.numero} {self.annee} ({_MOIS_FR[m_deb]} - {_MOIS_FR[m_fin]})"

    @property
    def nb_jours(self) -> int:
        return (self.fin - self.debut).days + 1


@dataclass(frozen=True)
class _LignePlanningPdf:
    numero: str
    libelle: str
    profondeur: int
    est_feuille: bool
    est_jalon: bool
    complet: bool
    debut: date | None
    fin: date | None
    debut_baseline: date | None
    fin_baseline: date | None
    avancement: float | None
    est_en_retard: bool
    statut: str
    est_cible_filtre: bool = True


def _trimestres_entre(debut: date, fin: date) -> list[_Trimestre]:
    d_min, d_max = (debut, fin) if debut <= fin else (fin, debut)
    annee = d_min.year
    trim = (d_min.month - 1) // 3 + 1
    fin_annee = d_max.year
    fin_trim = (d_max.month - 1) // 3 + 1

    resultat: list[_Trimestre] = []
    while (annee, trim) <= (fin_annee, fin_trim):
        m_deb = (trim - 1) * 3 + 1
        m_fin = m_deb + 2
        dernier_jour = calendar.monthrange(annee, m_fin)[1]
        resultat.append(
            _Trimestre(
                annee=annee,
                numero=trim,
                debut=date(annee, m_deb, 1),
                fin=date(annee, m_fin, dernier_jour),
            )
        )
        trim += 1
        if trim > 4:
            trim = 1
            annee += 1
    return resultat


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


def _collecter_lignes(
    arbre,
    acces: dict,
    resultats: dict,
    temporels: dict,
    numeros: dict,
    *,
    filtre_ids: set[UUID] | None,
) -> list[_LignePlanningPdf]:
    # Si un filtre d'éléments est actif, conserver les cibles, leurs descendants et leurs
    # ancêtres (pour garder l'arborescence WBS), tout en distinguant les cibles directes.
    conserves: set[UUID] | None = None
    cibles_directes: set[UUID] | None = None
    if filtre_ids is not None:
        conserves = set(filtre_ids)
        cibles_directes = set(filtre_ids)
        for uid in list(filtre_ids):
            el = arbre.par_id.get(uid)
            if el is not None:
                for anc_str in el.ancetres_ids:
                    try:
                        conserves.add(UUID(anc_str))
                    except ValueError:
                        continue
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
        resultat = resultats.get(noeud.pk)
        physique = float(resultat.physique) if resultat and resultat.physique is not None else None
        temporel = temporels.get(noeud.pk)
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
                    and temporel is not None
                    and (physique - float(temporel)) < -5.0
                )
            )
        )

        lignes.append(
            _LignePlanningPdf(
                numero=str(numeros.get(noeud.pk) or ""),
                libelle=noeud.libelle,
                profondeur=profondeur,
                est_feuille=feuille,
                est_jalon=est_jalon,
                complet=complet,
                debut=debut,
                fin=fin,
                debut_baseline=b_deb,
                fin_baseline=b_fin,
                avancement=physique,
                est_en_retard=est_retard,
                statut=noeud.statut,
                est_cible_filtre=(cibles_directes is None or noeud.pk in cibles_directes),
            )
        )
        for enfant in arbre.enfants_actifs(noeud):
            parcourir(enfant, profondeur + 1)

    for racine in arbre.racines():
        parcourir(racine, 0)

    return lignes


def _x_dans_trimestre(jour: date, trim: _Trimestre) -> float:
    delta = (jour - trim.debut).days
    ratio = delta / trim.nb_jours
    return _MARGE_X + _L_GAUCHE + max(0.0, min(1.0, ratio)) * _L_FRISE


def _dessiner_entete_page(
    c: canvas.Canvas,
    *,
    projet: Projet,
    entreprise,
    resolu: dict[str, Any],
    parametres: ParametresDocuments,
    palette: dict[str, Any],
    trimestre: _Trimestre,
    index_trim: int,
    total_trim: int,
    page_locale: int,
    total_locales: int,
    avancement_global: float | None,
    nb_taches: int,
    nb_retards: int,
    filtre_actif: bool,
    aujourdhui: date,
    voir_montants: bool,
) -> float:
    """Dessine le cartouche marque blanche et retourne le Y du début du tableau."""
    y_haut = _PAGE_H - _MARGE_TOP
    y_cartouche_bas = y_haut - _H_ENTETE_BLOC

    # Cadre extérieur du cartouche
    c.saveState()
    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.75)
    c.setFillColor(colors.white)
    c.roundRect(_MARGE_X, y_haut - 14 * mm, _L_UTILE, 14 * mm, 3, stroke=0, fill=1)

    # Bandeau supérieur : Logo / Nom client + Mentions + Badge Trimestre
    logo = (
        charger_logo_entreprise_rl(entreprise, max_w_mm=40, max_h_mm=11)
        if parametres.entete_afficher_logo
        else None
    )
    nom_client = ""
    if entreprise is not None:
        nom_client = (
            getattr(entreprise, "nom_commercial", "")
            or getattr(entreprise, "raison_sociale", "")
            or ""
        ).strip()

    x_texte_entete = _MARGE_X + 3 * mm
    if logo is not None:
        ratio = logo.drawHeight / 11 * mm if logo.drawHeight else 1.0
        _ = ratio
        logo_y = y_haut - 2 * mm - logo.drawHeight
        logo.drawOn(c, _MARGE_X + 3 * mm, logo_y)
        x_texte_entete += logo.drawWidth + 5 * mm
    elif nom_client:
        c.setFont("Helvetica-Bold", 11)
        c.setFillColor(C_N900)
        c.drawString(x_texte_entete, y_haut - 6.5 * mm, assainir_texte_pdf(nom_client))
        x_texte_entete += pdfmetrics.stringWidth(
            assainir_texte_pdf(nom_client), "Helvetica-Bold", 11
        ) + 6 * mm

    nom_client_propre = assainir_texte_pdf(nom_client).casefold()
    mentions_entete = [
        assainir_texte_pdf(m)
        for m in (resolu.get("entete", {}).get("lignes") or [])
        if str(m).strip()
        and (logo is not None or assainir_texte_pdf(m).casefold() != nom_client_propre)
    ]
    if mentions_entete:
        ligne_m = " · ".join(mentions_entete[:4])
        c.setFont("Helvetica", 7.5)
        c.setFillColor(C_N600)
        max_w_m = max(60 * mm, (_MARGE_X + _L_UTILE - 92 * mm) - x_texte_entete)
        c.drawString(
            x_texte_entete,
            y_haut - 6.3 * mm,
            _tronquer_largeur(ligne_m, "Helvetica", 7.5, max_w_m),
        )
    if nom_client and logo is not None:
        c.setFont("Helvetica-Bold", 8.5)
        c.setFillColor(C_N800)
        c.drawString(x_texte_entete, y_haut - 10.6 * mm, assainir_texte_pdf(nom_client))

    # Pilule Trimestre à droite de la bande haute
    trim_label = assainir_texte_pdf(trimestre.libelle)
    if total_locales > 1:
        trim_label = f"{trim_label} ({page_locale}/{total_locales})"
    w_pill = max(68 * mm, pdfmetrics.stringWidth(trim_label, "Helvetica-Bold", 9) + 10 * mm)
    x_pill = _MARGE_X + _L_UTILE - w_pill - 3 * mm
    c.setFillColor(palette["500"])
    c.roundRect(x_pill, y_haut - 10.2 * mm, w_pill, 7.2 * mm, 3, stroke=0, fill=1)
    c.setFont("Helvetica-Bold", 9)
    c.setFillColor(colors.white)
    c.drawCentredString(x_pill + w_pill / 2.0, y_haut - 7.8 * mm, trim_label)

    # Bande basse du cartouche (teintée couleur entreprise 50) : Projet + KPIs planning
    h_bas = _H_ENTETE_BLOC - 14 * mm
    c.setFillColor(palette["50"])
    c.rect(_MARGE_X, y_cartouche_bas, _L_UTILE, h_bas, stroke=0, fill=1)
    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.75)
    c.roundRect(_MARGE_X, y_cartouche_bas, _L_UTILE, _H_ENTETE_BLOC, 3, stroke=1, fill=0)
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.5)
    c.line(_MARGE_X, y_haut - 14 * mm, _MARGE_X + _L_UTILE, y_haut - 14 * mm)

    titre_projet = f"Planning d'exécution - {projet.reference} · {projet.nom}"
    c.setFont("Helvetica-Bold", 11.5)
    c.setFillColor(C_N900)
    c.drawString(
        _MARGE_X + 3.5 * mm,
        y_cartouche_bas + h_bas - 6 * mm,
        _tronquer_largeur(titre_projet, "Helvetica-Bold", 11.5, _L_UTILE - 110 * mm),
    )

    sous_infos = [
        f"Édité le {aujourdhui.strftime('%d/%m/%Y')}",
        f"Trimestre {index_trim}/{total_trim}",
        f"{nb_taches} ligne(s)",
    ]
    if projet.ville:
        lieu = f"{projet.ville}, {projet.quartier}" if projet.quartier else projet.ville
        sous_infos.insert(0, lieu)
    if filtre_actif:
        sous_infos.append("Vue filtrée")
    budget_val = getattr(projet, "budget_contractuel_initial", None)
    if voir_montants and budget_val:
        montant_fmt = f"{int(budget_val // 100):,}".replace(",", " ")
        sous_infos.append(f"Budget : {montant_fmt} FCFA")

    c.setFont("Helvetica", 8)
    c.setFillColor(C_N600)
    c.drawString(
        _MARGE_X + 3.5 * mm,
        y_cartouche_bas + 3.2 * mm,
        _tronquer_largeur(" · ".join(sous_infos), "Helvetica", 8, _L_UTILE - 120 * mm),
    )

    # Compteurs synthétiques à droite du bandeau projet
    x_kpis = _MARGE_X + _L_UTILE - 3.5 * mm
    avanc_txt = f"Avancement global : {_fmt_pct(avancement_global)}"
    c.setFont("Helvetica-Bold", 9)
    c.setFillColor(palette["700"])
    c.drawRightString(x_kpis, y_cartouche_bas + h_bas - 6 * mm, assainir_texte_pdf(avanc_txt))

    retard_txt = (
        f"{nb_retards} tâche(s) en retard" if nb_retards > 0 else "Aucun retard détecté"
    )
    c.setFont("Helvetica-Bold", 8)
    c.setFillColor(TINT_TONS["danger"][0] if nb_retards > 0 else TINT_TONS["positif"][0])
    c.drawRightString(x_kpis, y_cartouche_bas + 3.2 * mm, assainir_texte_pdf(retard_txt))

    c.restoreState()
    return y_cartouche_bas - 3 * mm


def _dessiner_entete_gantt(
    c: canvas.Canvas,
    *,
    y_top: float,
    hauteur_corps_grille: float,
    trimestre: _Trimestre,
    palette: dict[str, Any],
) -> float:
    """Dessine l'en-tête gauche + mois/semaines du trimestre et retourne Y des lignes."""
    y_bas_hdr = y_top - _H_ENTETE_FRISE
    y_bas_grille = y_bas_hdr - hauteur_corps_grille

    c.saveState()
    # Fond d'en-tête
    c.setFillColor(C_N100)
    c.rect(_MARGE_X, y_bas_hdr, _L_UTILE, _H_ENTETE_FRISE, stroke=0, fill=1)

    # Bandeau supérieur gauche + colonnes
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.6)
    c.rect(
        _MARGE_X,
        y_bas_grille,
        _L_UTILE,
        _H_ENTETE_FRISE + hauteur_corps_grille,
        stroke=1,
        fill=0,
    )

    # Colonnes verticales gauche
    x_num = _MARGE_X
    x_tache = x_num + _L_NUM
    x_dates = x_tache + _L_TACHE
    x_avanc = x_dates + _L_DATES
    x_frise = x_avanc + _L_AVANC

    for x_sep in (x_tache, x_dates, x_avanc):
        c.line(x_sep, y_bas_grille, x_sep, y_top)
    c.setStrokeColor(palette["200"])
    c.setLineWidth(0.9)
    c.line(x_frise, y_bas_grille, x_frise, y_top)

    # Libellés d'en-tête colonnes gauche
    c.setFont("Helvetica-Bold", 7.5)
    c.setFillColor(C_N700)
    y_txt = y_bas_hdr + (_H_ENTETE_FRISE / 2.0) - 2.5
    c.drawString(x_num + 2 * mm, y_txt, "N°")
    c.drawString(x_tache + 2 * mm, y_txt, assainir_texte_pdf("Tâche / Lot"))
    c.drawString(x_dates + 2 * mm, y_txt, assainir_texte_pdf("Période"))
    c.drawRightString(x_avanc + _L_AVANC - 2 * mm, y_txt, "Avanc.")

    # Frise droite — niveau 1 : 3 Mois ; niveau 2 : Semaines ISO
    y_milieu = y_top - 6 * mm
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.5)
    c.line(x_frise, y_milieu, _MARGE_X + _L_UTILE, y_milieu)
    c.line(_MARGE_X, y_bas_hdr, _MARGE_X + _L_UTILE, y_bas_hdr)

    # Mois du trimestre
    m_debut = (trimestre.numero - 1) * 3 + 1
    for m_idx in range(3):
        mois = m_debut + m_idx
        nb_j = calendar.monthrange(trimestre.annee, mois)[1]
        d_deb_m = date(trimestre.annee, mois, 1)
        d_fin_m = date(trimestre.annee, mois, nb_j)
        xm0 = _x_dans_trimestre(d_deb_m, trimestre)
        xm1 = x_frise + ((d_fin_m - trimestre.debut).days + 1) / trimestre.nb_jours * _L_FRISE
        c.setFillColor(palette["100"] if m_idx % 2 == 0 else C_N50)
        c.rect(xm0, y_milieu, xm1 - xm0, 6 * mm, stroke=0, fill=1)
        c.setStrokeColor(palette["200"])
        c.line(xm1, y_bas_grille, xm1, y_top)
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(palette["900"])
        c.drawCentredString(
            (xm0 + xm1) / 2.0,
            y_milieu + 1.8 * mm,
            assainir_texte_pdf(f"{_MOIS_FR[mois]} {trimestre.annee}"),
        )

    # Semaines du trimestre (lundi-dimanche)
    cur = trimestre.debut
    # Aligner sur le lundi courant ou antérieur
    cur_lundi = cur - timedelta(days=cur.weekday())
    while cur_lundi <= trimestre.fin:
        fin_sem = cur_lundi + timedelta(days=6)
        b_deb = max(cur_lundi, trimestre.debut)
        b_fin = min(fin_sem, trimestre.fin)
        xs0 = x_frise + (b_deb - trimestre.debut).days / trimestre.nb_jours * _L_FRISE
        xs1 = x_frise + ((b_fin - trimestre.debut).days + 1) / trimestre.nb_jours * _L_FRISE
        c.setStrokeColor(C_N100)
        c.setLineWidth(0.4)
        c.line(xs1, y_bas_grille, xs1, y_milieu)
        if xs1 - xs0 >= 6 * mm:
            sem_iso = b_deb.isocalendar()[1]
            c.setFont("Helvetica", 6.5)
            c.setFillColor(C_N600)
            c.drawCentredString((xs0 + xs1) / 2.0, y_bas_hdr + 1.9 * mm, f"S{sem_iso}")
        cur_lundi += timedelta(days=7)

    c.restoreState()
    return y_bas_hdr


def _dessiner_lignes_et_barres(
    c: canvas.Canvas,
    *,
    lignes: list[_LignePlanningPdf],
    y_depart: float,
    trimestre: _Trimestre,
    aujourdhui: date,
    palette: dict[str, Any],
) -> None:
    c.saveState()
    x_frise_deb = _MARGE_X + _L_GAUCHE
    x_frise_fin = _MARGE_X + _L_UTILE
    danger_fg, _danger_bg, _ = TINT_TONS["danger"]
    pos_fg, _pos_bg, _ = TINT_TONS["positif"]
    warn_fg, _warn_bg, _ = TINT_TONS["avertissement"]

    for idx, ligne in enumerate(lignes):
        y_haut = y_depart - idx * _H_LIGNE
        y_bas = y_haut - _H_LIGNE
        y_centre = y_bas + _H_LIGNE / 2.0

        # Fond alterné & bordure horizontale fine
        if not ligne.est_feuille:
            c.setFillColor(palette["50"])
            c.rect(_MARGE_X + 0.5, y_bas + 0.3, _L_UTILE - 1, _H_LIGNE - 0.6, stroke=0, fill=1)
        elif idx % 2 == 1:
            c.setFillColor(C_N50)
            c.rect(_MARGE_X + 0.5, y_bas + 0.3, _L_UTILE - 1, _H_LIGNE - 0.6, stroke=0, fill=1)

        c.setStrokeColor(C_N100)
        c.setLineWidth(0.4)
        c.line(_MARGE_X, y_bas, _MARGE_X + _L_UTILE, y_bas)

        # N°
        c.setFont("Courier", 6.8)
        c.setFillColor(C_N500)
        c.drawString(
            _MARGE_X + 2 * mm,
            y_centre - 2.2,
            _tronquer_largeur(ligne.numero, "Courier", 6.8, _L_NUM - 4 * mm),
        )

        # Intitulé indenté
        retrait = min(ligne.profondeur, 5) * 3.5 * mm
        x_lib = _MARGE_X + _L_NUM + 2 * mm + retrait
        if ligne.est_jalon:
            c.setFillColor(warn_fg)
            p = c.beginPath()
            xc, yc, r = x_lib + 1.2 * mm, y_centre, 1.3 * mm
            p.moveTo(xc, yc + r)
            p.lineTo(xc + r, yc)
            p.lineTo(xc, yc - r)
            p.lineTo(xc - r, yc)
            p.close()
            c.drawPath(p, stroke=0, fill=1)
            x_lib += 3.5 * mm

        font_lib = "Helvetica-Bold" if not ligne.est_feuille else "Helvetica"
        c.setFont(font_lib, 7.5)
        c.setFillColor(C_N900 if ligne.complet else C_N400)
        max_w_lib = max(20 * mm, (_MARGE_X + _L_NUM + _L_TACHE - 2 * mm) - x_lib)
        lib_tronque = _tronquer_largeur(ligne.libelle, font_lib, 7.5, max_w_lib)
        c.drawString(x_lib, y_centre - 2.4, lib_tronque)

        # Dates & Avancement
        if ligne.complet:
            c.setFont("Helvetica", 6.8)
            c.setFillColor(C_N700)
            periode_tronq = _tronquer_largeur(
                _fmt_periode(ligne.debut, ligne.fin), "Helvetica", 6.8, _L_DATES - 3 * mm
            )
            c.drawString(_MARGE_X + _L_NUM + _L_TACHE + 1.8 * mm, y_centre - 2.2, periode_tronq)
            av_txt = _fmt_pct(ligne.avancement)
            c.setFont("Helvetica-Bold" if ligne.est_en_retard else "Helvetica", 7.2)
            av_couleur = (
                danger_fg
                if ligne.est_en_retard
                else (pos_fg if (ligne.avancement or 0) >= 100 else C_N700)
            )
            c.setFillColor(av_couleur)
            c.drawRightString(
                _MARGE_X + _L_GAUCHE - 2 * mm,
                y_centre - 2.2,
                assainir_texte_pdf(av_txt),
            )

        # Frise : repère baseline discret en dessous si présent et différent
        if (
            ligne.complet
            and ligne.debut_baseline
            and ligne.fin_baseline
            and (ligne.debut_baseline != ligne.debut or ligne.fin_baseline != ligne.fin)
            and ligne.fin_baseline >= trimestre.debut
            and ligne.debut_baseline <= trimestre.fin
        ):
            deb_b_off = max(0, (ligne.debut_baseline - trimestre.debut).days)
            fin_b_off = min(
                trimestre.nb_jours, (ligne.fin_baseline - trimestre.debut).days + 1
            )
            xb0 = x_frise_deb + deb_b_off / trimestre.nb_jours * _L_FRISE
            xb1 = x_frise_deb + fin_b_off / trimestre.nb_jours * _L_FRISE
            if xb1 > xb0:
                c.setStrokeColor(C_N400)
                c.setLineWidth(1.0)
                c.setDash(2, 2)
                c.line(xb0, y_bas + 1.3 * mm, xb1, y_bas + 1.3 * mm)
                c.setDash()

        # Frise : barre ou jalon dans le trimestre
        if (
            ligne.complet
            and ligne.debut
            and ligne.fin
            and ligne.fin >= trimestre.debut
            and ligne.debut <= trimestre.fin
        ):
            coupe_gauche = ligne.debut < trimestre.debut
            coupe_droite = ligne.fin > trimestre.fin
            deb_clip = max(ligne.debut, trimestre.debut)
            fin_clip = min(ligne.fin, trimestre.fin)
            off0 = (deb_clip - trimestre.debut).days
            off1 = (fin_clip - trimestre.debut).days + 1
            x0 = x_frise_deb + off0 / trimestre.nb_jours * _L_FRISE
            x1 = x_frise_deb + off1 / trimestre.nb_jours * _L_FRISE
            largeur = max(1.8 * mm, x1 - x0)

            if ligne.est_jalon:
                xc = min(x_frise_fin - 2 * mm, max(x_frise_deb + 2 * mm, x0))
                r = 2.0 * mm
                c.setFillColor(
                    pos_fg
                    if (ligne.avancement or 0) >= 100
                    else (danger_fg if ligne.est_en_retard else palette["500"])
                )
                p = c.beginPath()
                p.moveTo(xc, y_centre + r)
                p.lineTo(xc + r, y_centre)
                p.lineTo(xc, y_centre - r)
                p.lineTo(xc - r, y_centre)
                p.close()
                c.drawPath(p, stroke=0, fill=1)
            else:
                h_barre = 3.2 * mm if not ligne.est_feuille else 4.0 * mm
                y_barre = y_centre - h_barre / 2.0
                termine = (ligne.avancement or 0) >= 100
                c_fond = (
                    colors.HexColor("#FECACA")
                    if ligne.est_en_retard
                    else (colors.HexColor("#DCFCE7") if termine else palette["200"])
                )
                c_fill = (
                    danger_fg
                    if ligne.est_en_retard
                    else (pos_fg if termine else palette["500"])
                )
                c.setFillColor(c_fond if ligne.est_feuille else palette["100"])
                c.setStrokeColor(palette["600"] if not ligne.est_feuille else c_fill)
                c.setLineWidth(0.6)
                c.roundRect(x0, y_barre, largeur, h_barre, 1.5, stroke=1, fill=1)

                pct = max(0.0, min(100.0, float(ligne.avancement or 0.0)))
                if pct > 0:
                    w_pct = max(1.0 * mm, largeur * (pct / 100.0))
                    c.setFillColor(c_fill)
                    c.roundRect(x0, y_barre, w_pct, h_barre, 1.5, stroke=0, fill=1)

                # Flèches de continuité si la barre déborde du trimestre
                c.setFont("Helvetica-Bold", 6.5)
                c.setFillColor(C_N600)
                if coupe_gauche and x0 - 2.8 * mm >= x_frise_deb:
                    c.drawString(x_frise_deb + 0.6 * mm, y_centre - 2.1, "<")
                if coupe_droite and x0 + largeur + 2.5 * mm <= x_frise_fin:
                    c.drawRightString(x_frise_fin - 0.6 * mm, y_centre - 2.1, ">")

    # Ligne verticale "Aujourd'hui" si comprise dans ce trimestre
    if trimestre.debut <= aujourdhui <= trimestre.fin:
        x_auj = x_frise_deb + (aujourdhui - trimestre.debut).days / trimestre.nb_jours * _L_FRISE
        y_bas_tout = y_depart - len(lignes) * _H_LIGNE
        c.setStrokeColor(palette["600"])
        c.setLineWidth(1.1)
        c.setDash(3, 2)
        c.line(x_auj, y_bas_tout, x_auj, y_depart)
        c.setDash()
        c.setFont("Helvetica-Bold", 6.5)
        c.setFillColor(palette["700"])
        c.drawCentredString(
            min(x_frise_fin - 9 * mm, max(x_frise_deb + 9 * mm, x_auj)),
            y_depart + 0.8 * mm,
            "Aujourd'hui",
        )

    c.restoreState()


def _dessiner_legende_et_pied(
    c: canvas.Canvas,
    *,
    y_legende: float,
    palette: dict[str, Any],
    resolu: dict[str, Any],
    page_num: int,
    total_pages: int,
) -> None:
    c.saveState()
    danger_fg, _d_bg, _ = TINT_TONS["danger"]
    pos_fg, _p_bg, _ = TINT_TONS["positif"]

    # Légende compacte sous la grille
    items = [
        ("Lot / regroupement", palette["100"], palette["600"]),
        ("Tache en cours (couleur entreprise)", palette["500"], palette["600"]),
        ("Tache terminee", pos_fg, pos_fg),
        ("Tache en retard", danger_fg, danger_fg),
    ]
    x = _MARGE_X
    c.setFont("Helvetica", 7.2)
    for lib, fill_c, brd_c in items:
        c.setFillColor(fill_c)
        c.setStrokeColor(brd_c)
        c.setLineWidth(0.5)
        c.roundRect(x, y_legende + 1.2 * mm, 4.5 * mm, 2.8 * mm, 1, stroke=1, fill=1)
        x += 6 * mm
        c.setFillColor(C_N700)
        c.drawString(x, y_legende + 1.5 * mm, assainir_texte_pdf(lib))
        x += pdfmetrics.stringWidth(assainir_texte_pdf(lib), "Helvetica", 7.2) + 7 * mm

    # Repère Baseline + Aujourd'hui
    c.setStrokeColor(C_N400)
    c.setLineWidth(1.0)
    c.setDash(2, 2)
    c.line(x, y_legende + 2.5 * mm, x + 6 * mm, y_legende + 2.5 * mm)
    c.setDash()
    c.setFillColor(C_N700)
    c.drawString(x + 7.5 * mm, y_legende + 1.5 * mm, "Reference initiale")
    x += 34 * mm

    c.setStrokeColor(palette["600"])
    c.setLineWidth(1.0)
    c.setDash(3, 2)
    c.line(x, y_legende + 2.5 * mm, x + 5 * mm, y_legende + 2.5 * mm)
    c.setDash()
    c.drawString(x + 6.5 * mm, y_legende + 1.5 * mm, "Aujourd'hui")

    # Pied de page marque blanche + Page X / N
    y_filet = _MARGE_BOT + 5.5 * mm
    c.setStrokeColor(C_N200)
    c.setLineWidth(0.6)
    c.line(_MARGE_X, y_filet, _MARGE_X + _L_UTILE, y_filet)

    pied_lignes = [
        assainir_texte_pdf(ligne_txt)
        for ligne_txt in (resolu.get("pied", {}).get("lignes") or [])
        if str(ligne_txt).strip()
    ]
    pied_txt = " · ".join(pied_lignes)
    c.setFont("Helvetica", 7.2)
    c.setFillColor(C_N500)
    if pied_txt:
        c.drawString(
            _MARGE_X,
            _MARGE_BOT + 1.5 * mm,
            _tronquer_largeur(pied_txt, "Helvetica", 7.2, _L_UTILE - 35 * mm),
        )
    c.drawRightString(
        _MARGE_X + _L_UTILE,
        _MARGE_BOT + 1.5 * mm,
        f"Page {page_num} / {total_pages}",
    )
    c.restoreState()


def generer_pdf_planning_a3(
    projet: Projet,
    utilisateur,
    request=None,
    *,
    elements_ids: list[str] | None = None,
) -> tuple[bytes, str]:
    """Génère le planning A3 paysage par trimestres aux couleurs de l'entreprise cliente."""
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
    )
    lignes_datees = [
        lp for lp in lignes if lp.complet and lp.debut is not None and lp.fin is not None
    ]
    if not lignes_datees:
        raise PlanningPdfSansDates()

    lignes_bornes = (
        [lp for lp in lignes_datees if lp.est_cible_filtre]
        if filtre_uuids is not None
        else lignes_datees
    ) or lignes_datees
    d_min = min(lp.debut for lp in lignes_bornes if lp.debut is not None)
    d_max = max(lp.fin for lp in lignes_bornes if lp.fin is not None)
    trimestres = _trimestres_entre(d_min, d_max)
    if len(trimestres) > MAX_TRIMESTRES_PLANNING_PDF:
        raise PlanningPdfFenetreDepassee(
            _(
                "Ce planning couvre %(nb)d trimestres (plus de 3 ans / %(max)d trimestres maximum "
                "pour l'impression A3 par trimestres). Filtrez un lot ou réduisez la plage."
            )
            % {"nb": len(trimestres), "max": MAX_TRIMESTRES_PLANNING_PDF}
        )

    entreprise = getattr(projet, "entreprise", None) or entreprise_courante()
    palette = palette_primaire_entreprise(getattr(entreprise, "couleur_primaire", None))
    parametres = ParametresDocuments.courant(entreprise)
    resolu = svc_docs.resoudre_documents(parametres, entreprise)

    h_zone_lignes = (
        _PAGE_H
        - _MARGE_TOP
        - _MARGE_BOT
        - _H_ENTETE_BLOC
        - 3 * mm
        - _H_ENTETE_FRISE
        - _H_LEGENDE
        - _H_PIED
        - 3 * mm
    )
    max_lignes_page = max(12, int(h_zone_lignes // _H_LIGNE))

    chunks_lignes = [
        lignes[i : i + max_lignes_page] for i in range(0, max(1, len(lignes)), max_lignes_page)
    ]
    pages: list[tuple[int, _Trimestre, int, int, list[_LignePlanningPdf]]] = []
    for idx_t, trim in enumerate(trimestres, start=1):
        for idx_c, chunk in enumerate(chunks_lignes, start=1):
            pages.append((idx_t, trim, idx_c, len(chunks_lignes), chunk))

    nb_taches_feuilles = sum(1 for lp in lignes if lp.est_feuille and lp.complet)
    nb_retards = sum(1 for lp in lignes if lp.est_feuille and lp.complet and lp.est_en_retard)
    avancement_global = None
    if arbre.elements:
        avancement_global = getattr(projet, "avancement_physique", None)
        if avancement_global is None:
            vals = [
                lp.avancement
                for lp in lignes
                if lp.est_feuille and lp.complet and lp.avancement is not None
            ]
            if vals:
                avancement_global = sum(vals) / len(vals)

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(_PAGE_W, _PAGE_H))
    c.setTitle(assainir_texte_pdf(f"Planning A3 - {projet.nom}"))
    nom_client = (
        getattr(entreprise, "nom_commercial", "")
        or getattr(entreprise, "raison_sociale", "")
        or ""
    ).strip()
    if nom_client:
        c.setAuthor(assainir_texte_pdf(nom_client))

    total_pages = len(pages)
    for page_num, (idx_t, trim, idx_c, total_c, chunk) in enumerate(pages, start=1):
        c.setFillColor(C_FOND_PAGE)
        c.rect(0, 0, _PAGE_W, _PAGE_H, stroke=0, fill=1)

        y_gantt_top = _dessiner_entete_page(
            c,
            projet=projet,
            entreprise=entreprise,
            resolu=resolu,
            parametres=parametres,
            palette=palette,
            trimestre=trim,
            index_trim=idx_t,
            total_trim=len(trimestres),
            page_locale=idx_c,
            total_locales=total_c,
            avancement_global=float(avancement_global) if avancement_global is not None else None,
            nb_taches=nb_taches_feuilles,
            nb_retards=nb_retards,
            filtre_actif=filtre_uuids is not None,
            aujourdhui=aujourdhui,
            voir_montants=voir_montants,
        )
        h_grille = len(chunk) * _H_LIGNE
        y_lignes_debut = _dessiner_entete_gantt(
            c,
            y_top=y_gantt_top,
            hauteur_corps_grille=h_grille,
            trimestre=trim,
            palette=palette,
        )
        _dessiner_lignes_et_barres(
            c,
            lignes=chunk,
            y_depart=y_lignes_debut,
            trimestre=trim,
            aujourdhui=aujourdhui,
            palette=palette,
        )
        _dessiner_legende_et_pied(
            c,
            y_legende=_MARGE_BOT + _H_PIED + 1 * mm,
            palette=palette,
            resolu=resolu,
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
            "format": "PDF_A3_TRIMESTRES",
            "trimestres": len(trimestres),
            "pages": total_pages,
            "lignes": len(lignes),
        },
    )

    ref_propre = (projet.reference or "planning").strip().lower().replace(" ", "-")
    nom_fichier = f"planning-a3-{ref_propre}-{aujourdhui.isoformat()}.pdf"
    return buf.getvalue(), nom_fichier
