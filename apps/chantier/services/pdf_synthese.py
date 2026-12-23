"""Génération PDF A4 marque blanche de la synthèse périodique (ReportLab)."""

from __future__ import annotations

from io import BytesIO
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from apps.core.pdf_marque_blanche import (
    C_N50,
    C_N100,
    C_N200,
    C_N500,
    C_N700,
    C_N900,
    TINT_TONS,
    assainir_texte_pdf,
    charger_logo_entreprise_rl,
    palette_primaire_entreprise,
)

__all__ = ["generer_pdf_synthese"]

_STATUTS_LIBELLES = {
    "EN_COURS": "Période en cours",
    "A_REDIGER": "À rédiger",
    "BROUILLON": "Brouillon",
    "SOUMISE": "En attente d'approbation",
    "APPROUVEE": "Approuvée",
    "REJETEE": "Rejetée",
}


def _txt(valeur: Any, repli: str = "—") -> str:
    if valeur is None or valeur == "":
        return repli
    return assainir_texte_pdf(str(valeur))


def _nombre(valeur: Any, suffixe: str = "") -> str:
    if valeur is None:
        return "—"
    try:
        v = float(valeur)
        if v.is_integer():
            return f"{int(v)}{suffixe}"
        return f"{v:.1f}{suffixe}"
    except (TypeError, ValueError):
        return f"{valeur}{suffixe}"


def _en_tete_pied(canvas, doc, *, nom_entreprise: str, reference: str, c_primaire: colors.Color):
    canvas.saveState()
    largeur, hauteur = A4
    canvas.setStrokeColor(c_primaire)
    canvas.setLineWidth(1.5)
    canvas.line(15 * mm, hauteur - 10 * mm, largeur - 15 * mm, hauteur - 10 * mm)

    canvas.setStrokeColor(C_N200)
    canvas.setLineWidth(0.5)
    canvas.line(15 * mm, 13 * mm, largeur - 15 * mm, 13 * mm)

    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(C_N500)
    canvas.drawString(15 * mm, 8.5 * mm, _txt(f"{nom_entreprise} — {reference}", "Synthèse"))
    canvas.drawRightString(largeur - 15 * mm, 8.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _styles(c_primaire: colors.Color, c_primaire_fonce: colors.Color) -> dict[str, ParagraphStyle]:
    return {
        "titre": ParagraphStyle(
            "synt_titre",
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=18,
            textColor=C_N900,
        ),
        "sous_titre": ParagraphStyle(
            "synt_sous_titre",
            fontName="Helvetica",
            fontSize=9,
            leading=12,
            textColor=C_N500,
        ),
        "section": ParagraphStyle(
            "synt_section",
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=13,
            textColor=c_primaire_fonce,
            spaceBefore=10,
            spaceAfter=4,
        ),
        "corps": ParagraphStyle(
            "synt_corps",
            fontName="Helvetica",
            fontSize=8.5,
            leading=11.5,
            textColor=C_N700,
        ),
        "corps_gras": ParagraphStyle(
            "synt_corps_gras",
            fontName="Helvetica-Bold",
            fontSize=8.5,
            leading=11.5,
            textColor=C_N900,
        ),
        "kpi_val": ParagraphStyle(
            "synt_kpi_val",
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=16,
            textColor=c_primaire_fonce,
            alignment=1,
        ),
        "kpi_lbl": ParagraphStyle(
            "synt_kpi_lbl",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.5,
            textColor=C_N500,
            alignment=1,
        ),
        "entete_tbl": ParagraphStyle(
            "synt_entete_tbl",
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=10,
            textColor=colors.white,
        ),
        "cell": ParagraphStyle(
            "synt_cell",
            fontName="Helvetica",
            fontSize=8,
            leading=10,
            textColor=C_N700,
        ),
        "cell_droite": ParagraphStyle(
            "synt_cell_droite",
            fontName="Helvetica",
            fontSize=8,
            leading=10,
            textColor=C_N700,
            alignment=2,
        ),
    }


def _tableau_standard(
    entetes: list[str], lignes: list[list[Any]], largeurs: list[float], c_primaire, s
):
    data = [[Paragraph(_txt(h), s["entete_tbl"]) for h in entetes]]
    for row in lignes:
        data.append(
            [
                Paragraph(
                    _txt(val),
                    s["cell_droite"]
                    if idx == len(row) - 1 and isinstance(val, (int, float))
                    else s["cell"],
                )
                for idx, val in enumerate(row)
            ]
        )
    tbl = Table(data, colWidths=largeurs, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), c_primaire),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, C_N50]),
                ("GRID", (0, 0), (-1, -1), 0.35, C_N200),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return tbl


def generer_pdf_synthese(charge: dict[str, Any], entreprise: Any | None = None) -> bytes:
    """Produit le PDF A4 marque blanche d'une synthèse périodique."""
    palette = palette_primaire_entreprise(getattr(entreprise, "couleur_primaire", None))
    c_primaire = palette["500"]
    c_primaire_fonce = palette["700"]
    s = _styles(c_primaire, c_primaire_fonce)

    nom_entreprise = getattr(entreprise, "raison_sociale", None) or "Entreprise"
    reference = str(charge.get("reference") or "SYNTHESE")
    projet = charge.get("projet") or {}
    projet_nom = projet.get("nom") or "Chantier"
    projet_ref = projet.get("reference") or ""
    date_debut = charge.get("date_debut") or ""
    date_fin = charge.get("date_fin") or ""
    statut_code = str(charge.get("statut") or "")
    statut_lbl = _STATUTS_LIBELLES.get(statut_code, statut_code or "—")

    tampon = BytesIO()
    doc = SimpleDocTemplate(
        tampon,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=f"Synthèse périodique — {reference}",
        author=nom_entreprise,
    )
    largeur_utile = A4[0] - 30 * mm
    elements: list[Any] = []

    # 1. En-tête marque blanche
    logo = charger_logo_entreprise_rl(entreprise, max_w_mm=36, max_h_mm=16)
    bloc_titre = [
        Paragraph(_txt(nom_entreprise), s["corps_gras"]),
        Paragraph("Synthèse périodique de chantier", s["titre"]),
        Paragraph(
            _txt(f"{projet_nom} ({projet_ref}) — Du {date_debut} au {date_fin}"),
            s["sous_titre"],
        ),
    ]
    _badge_txt, badge_bg, badge_bord = TINT_TONS[
        "positif" if statut_code == "APPROUVEE" else "info"
    ]
    bloc_meta = [
        Paragraph(f"<b>Référence :</b> {_txt(reference)}", s["cell"]),
        Paragraph(f"<b>Période :</b> {_txt(charge.get('type'))}", s["cell"]),
        Paragraph(f"<b>Statut :</b> {_txt(statut_lbl)}", s["cell"]),
    ]
    if logo:
        entete_data = [[logo, bloc_titre, bloc_meta]]
        entete_col_widths = [40 * mm, largeur_utile - 95 * mm, 55 * mm]
    else:
        entete_data = [[bloc_titre, bloc_meta]]
        entete_col_widths = [largeur_utile - 55 * mm, 55 * mm]

    entete_tbl = Table(entete_data, colWidths=entete_col_widths)
    entete_tbl.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BACKGROUND", (-1, 0), (-1, 0), badge_bg),
                ("BOX", (-1, 0), (-1, 0), 0.6, badge_bord),
                ("LEFTPADDING", (-1, 0), (-1, 0), 6),
                ("RIGHTPADDING", (-1, 0), (-1, 0), 6),
                ("TOPPADDING", (-1, 0), (-1, 0), 5),
                ("BOTTOMPADDING", (-1, 0), (-1, 0), 5),
            ]
        )
    )
    elements.append(entete_tbl)
    elements.append(Spacer(1, 4 * mm))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=C_N200))
    elements.append(Spacer(1, 4 * mm))

    # 2. Indicateurs clés (KPIs)
    avancement = charge.get("avancement") or {}
    recap = charge.get("recapitulatif") or {}
    lignes_recap = recap.get("jours") or charge.get("lignes_recap") or []
    nb_attendus = recap.get("attendus") or charge.get("rapports_attendus") or len(lignes_recap)
    nb_recus = recap.get("recus") or charge.get("rapports_recus") or 0
    nb_manquants = recap.get("manquants") or charge.get("rapports_manquants") or 0
    physique = (
        avancement.get("fin")
        if isinstance(avancement, dict)
        else charge.get("avancement_physique")
    )
    theorique = (
        avancement.get("theorique")
        if isinstance(avancement, dict)
        else charge.get("avancement_theorique")
    )

    kpis = [
        ("Avancement physique", _nombre(physique, " %")),
        ("Avancement prévu", _nombre(theorique, " %")),
        ("Rapports reçus", f"{nb_recus} / {nb_attendus}"),
        ("Rapports manquants", str(nb_manquants)),
    ]
    kpi_tbl = Table(
        [
            [Paragraph(val, s["kpi_val"]) for _lbl, val in kpis],
            [Paragraph(_txt(lbl), s["kpi_lbl"]) for lbl, _val in kpis],
        ],
        colWidths=[largeur_utile / 4] * 4,
    )
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), C_N100),
                ("BOX", (0, 0), (-1, -1), 0.5, C_N200),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, C_N200),
                ("TOPPADDING", (0, 0), (-1, 0), 7),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
            ]
        )
    )
    elements.append(kpi_tbl)

    # 3. Avancement par lot
    blocs_lots = charge.get("avancement_par_lot") or []
    if blocs_lots:
        elements.append(Paragraph("Avancement par lot", s["section"]))
        lignes_lots: list[list[Any]] = []
        for bloc in blocs_lots:
            lot_nom = (bloc.get("lot") or {}).get("libelle") or "Lot"
            for act in bloc.get("activites") or []:
                lignes_lots.append(
                    [
                        lot_nom,
                        act.get("libelle") or "—",
                        _nombre(act.get("avancement_debut"), " %"),
                        _nombre(act.get("avancement_fin"), " %"),
                    ]
                )
        if lignes_lots:
            elements.append(
                _tableau_standard(
                    ["Lot", "Activité", "Début période", "Fin période"],
                    lignes_lots,
                    [42 * mm, largeur_utile - 92 * mm, 25 * mm, 25 * mm],
                    c_primaire,
                    s,
                )
            )

    # 4. Effectifs et équipes
    effectifs = charge.get("effectifs") or {}
    lignes_eq = []
    if isinstance(effectifs, dict):
        for eq in effectifs.get("equipes") or effectifs.get("categories") or []:
            lignes_eq.append(
                [
                    eq.get("libelle") or eq.get("nom") or "Équipe",
                    _nombre(
                        eq.get("jours_homme")
                        or eq.get("total_presents")
                        or eq.get("effectif")
                    ),
                ]
            )
    elif isinstance(effectifs, list):
        for eq in effectifs:
            lignes_eq.append(
                [
                    eq.get("libelle") or eq.get("nom") or "Équipe",
                    _nombre(
                        eq.get("jours_homme")
                        or eq.get("total_presents")
                        or eq.get("effectif")
                    ),
                ]
            )
    if lignes_eq:
        elements.append(Paragraph("Effectifs mobilisés", s["section"]))
        elements.append(
            _tableau_standard(
                ["Équipe / Catégorie", "Jours-homme / Effectif"],
                lignes_eq,
                [largeur_utile - 45 * mm, 45 * mm],
                c_primaire,
                s,
            )
        )

    # 5. Matériaux
    materiaux = charge.get("materiaux") or []
    if isinstance(materiaux, dict):
        materiaux = materiaux.get("lignes") or []
    if materiaux:
        elements.append(Paragraph("Matériaux consommés et livrés", s["section"]))
        lignes_mat = [
            [
                m.get("designation") or m.get("libelle") or "—",
                _nombre(m.get("livree") or m.get("quantite_livree") or 0),
                _nombre(m.get("consommee") or m.get("quantite_consommee") or 0),
                m.get("unite") or "",
            ]
            for m in materiaux
        ]
        elements.append(
            _tableau_standard(
                ["Désignation", "Livré", "Consommé", "Unité"],
                lignes_mat,
                [largeur_utile - 75 * mm, 25 * mm, 25 * mm, 25 * mm],
                c_primaire,
                s,
            )
        )

    # 6. Incidents et blocages
    incidents = charge.get("incidents") or []
    blocages = charge.get("blocages") or []
    if incidents or blocages:
        elements.append(Paragraph("Incidents et blocages", s["section"]))
        lignes_ib = []
        for inc in incidents:
            lignes_ib.append(
                [
                    "Incident",
                    inc.get("date") or "—",
                    inc.get("description") or inc.get("titre") or "—",
                ]
            )
        for blo in blocages:
            lignes_ib.append(
                [
                    "Blocage",
                    blo.get("date") or blo.get("date_reelle") or "—",
                    blo.get("description") or blo.get("motif") or "—",
                ]
            )
        elements.append(
            _tableau_standard(
                ["Type", "Date réelle", "Description"],
                lignes_ib,
                [26 * mm, 28 * mm, largeur_utile - 54 * mm],
                c_primaire,
                s,
            )
        )

    # 7. Appréciation et objectifs
    appreciation = charge.get("appreciation")
    if appreciation and appreciation.get("texte"):
        elements.append(Paragraph("Appréciation de la période", s["section"]))
        elements.append(Paragraph(_txt(appreciation["texte"]), s["corps"]))

    objectifs = charge.get("objectifs") or []
    if objectifs:
        elements.append(Paragraph("Objectifs pour la période suivante", s["section"]))
        lignes_obj = [
            [
                o.get("libelle") or o.get("titre") or str(o) if isinstance(o, dict) else str(o),
                o.get("echeance") or "—" if isinstance(o, dict) else "—",
            ]
            for o in objectifs
        ]
        elements.append(
            _tableau_standard(
                ["Objectif", "Échéance"],
                lignes_obj,
                [largeur_utile - 35 * mm, 35 * mm],
                c_primaire,
                s,
            )
        )

    # 8. Circuit de validation
    circuit = charge.get("circuit") or []
    if circuit:
        elements.append(Paragraph("Circuit de validation", s["section"]))
        lignes_circ = [
            [
                et.get("role") or "—",
                et.get("signataire_nom") or "—",
                et.get("etat") or "—",
                str(et.get("signe_le") or "—")[:10],
            ]
            for et in circuit
        ]
        elements.append(
            _tableau_standard(
                ["Étape", "Signataire", "État", "Date réelle"],
                lignes_circ,
                [35 * mm, largeur_utile - 95 * mm, 30 * mm, 30 * mm],
                c_primaire,
                s,
            )
        )

    doc.build(
        elements,
        onFirstPage=lambda c, d: _en_tete_pied(
            c, d, nom_entreprise=nom_entreprise, reference=reference, c_primaire=c_primaire
        ),
        onLaterPages=lambda c, d: _en_tete_pied(
            c, d, nom_entreprise=nom_entreprise, reference=reference, c_primaire=c_primaire
        ),
    )
    return tampon.getvalue()
