"""Donnees figees et rendu PDF des factures d'abonnement."""

from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

_LARGEUR_PAGE, _HAUTEUR_PAGE = A4
_MARGE_H = 18 * mm
_MARGE_HAUT = 16 * mm
_MARGE_BAS = 18 * mm
_LARGEUR_UTILE = _LARGEUR_PAGE - 2 * _MARGE_H

_C_PRIMAIRE = colors.HexColor("#D96828")
_C_PRIMAIRE_FOND = colors.HexColor("#FFF7ED")
_C_PRIMAIRE_BORD = colors.HexColor("#FED7AA")
_C_TEXTE = colors.HexColor("#0F172A")
_C_ATTENUE = colors.HexColor("#475569")
_C_DISCRET = colors.HexColor("#64748B")
_C_FILET = colors.HexColor("#E2E8F0")
_C_FOND_TABLE = colors.HexColor("#F8FAFC")


def _propre(val: Any) -> str:
    texte = str(val or "").strip()
    remplacements = (
        ("\u202f", " "),
        ("\u2009", " "),
        ("\xa0", " "),
        ("\u2014", "-"),
        ("\u2013", "-"),
        ("\u2192", "->"),
        ("'", "'"),
        ("'", "'"),
        (""", '"'),
        (""", '"'),
        ("…", "..."),
    )
    for src, dst in remplacements:
        texte = texte.replace(src, dst)
    return texte.encode("cp1252", errors="replace").decode("cp1252")


def _preparer_lignes_pied_facture(emetteur: dict[str, Any]) -> list[str]:
    parties = [
        emetteur.get("raison_sociale"),
        emetteur.get("forme_juridique"),
        f"Capital {emetteur['capital']}" if emetteur.get("capital") else "",
        emetteur.get("adresse"),
        emetteur.get("ville"),
        f"RCCM : {emetteur['rccm']}" if emetteur.get("rccm") else "",
        f"NIF : {emetteur['nif']}" if emetteur.get("nif") else "",
        f"Tél : {emetteur['telephone']}" if emetteur.get("telephone") else "",
        f"Email : {emetteur['email']}" if emetteur.get("email") else "",
    ]
    texte = " · ".join(_propre(p) for p in parties if str(p or "").strip())
    if not texte:
        texte = _propre(emetteur.get("raison_sociale") or "Document officiel de facturation")
    largeur_droite = pdfmetrics.stringWidth(_propre("Page 999/999"), "Helvetica", 7.5)
    largeur_gauche = max(_LARGEUR_UTILE - largeur_droite - 12, 60 * mm)
    lignes = simpleSplit(texte, "Helvetica", 7.5, largeur_gauche)
    return lignes[:2]


def _fabrique_canvas_facture(lignes_pied: list[str], marge_bas: float):
    class _CanvasFacture(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._etats_pages: list[dict[str, Any]] = []

        def showPage(self):  # noqa: N802
            self._etats_pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._etats_pages)
            for idx, etat in enumerate(self._etats_pages, start=1):
                self.__dict__.update(etat)
                self._dessiner_pied(idx, total)
                super().showPage()
            super().save()

        def _dessiner_pied(self, page: int, total: int):
            self.saveState()
            y_filet = marge_bas - 2 * mm
            self.setStrokeColor(_C_FILET)
            self.setLineWidth(0.5)
            self.line(_MARGE_H, y_filet, _LARGEUR_PAGE - _MARGE_H, y_filet)

            self.setFont("Helvetica", 7.5)
            self.setFillColor(_C_DISCRET)
            y_depart = y_filet - 4 * mm
            for rang, ligne in enumerate(lignes_pied):
                self.drawString(_MARGE_H, y_depart - rang * 9.5, ligne)

            self.drawRightString(
                _LARGEUR_PAGE - _MARGE_H,
                y_depart,
                _propre(f"Page {page}/{total}"),
            )
            self.restoreState()

    return _CanvasFacture


def contexte_facturation(entreprise, plan, cycle):
    return {
        "client": {
            champ: getattr(entreprise, champ)
            for champ in (
                "raison_sociale",
                "nom_commercial",
                "adresse",
                "ville",
                "pays",
                "rccm",
                "nif",
                "email_contact",
                "telephone_contact",
            )
        },
        "emetteur": dict(settings.FACTURATION_EMETTEUR),
        "prestation": {
            "reference": plan.code,
            "designation": f"Abonnement {plan.libelle}",
            "cycle": cycle,
            "quantite": 1,
        },
    }


def _bloc_coordonnees(
    titre: str,
    champs: list[tuple[str, Any]],
    style_titre: ParagraphStyle,
    style_normal: ParagraphStyle,
    style_gras: ParagraphStyle,
) -> list[Any]:
    lignes: list[Any] = [Paragraph(escape(_propre(titre)), style_titre), Spacer(1, 2)]
    premier = True
    for libelle, valeur in champs:
        if not str(valeur or "").strip():
            continue
        texte = f"{libelle} : {valeur}" if libelle else str(valeur)
        lignes.append(
            Paragraph(
                escape(_propre(texte)).replace("\n", "<br/>"),
                style_gras if premier else style_normal,
            )
        )
        premier = False
    if premier:
        lignes.append(Paragraph("—", style_normal))
    return lignes


def generer_pdf_facture(donnees):
    tampon = BytesIO()
    styles = getSampleStyleSheet()
    st_titre = ParagraphStyle(
        "fact_titre",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=18,
        textColor=_C_TEXTE,
    )
    st_sous_titre = ParagraphStyle(
        "fact_sous_titre",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=_C_ATTENUE,
    )
    st_statut = ParagraphStyle(
        "fact_statut",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9.5,
        leading=12,
        alignment=2,
        textColor=_C_PRIMAIRE,
    )
    st_bloc_titre = ParagraphStyle(
        "fact_bloc_titre",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=_C_ATTENUE,
    )
    st_normal = ParagraphStyle(
        "fact_normal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12,
        textColor=_C_TEXTE,
    )
    st_gras = ParagraphStyle(
        "fact_gras",
        parent=st_normal,
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12.5,
    )
    st_droite = ParagraphStyle("fact_droite", parent=st_normal, alignment=2)
    st_droite_gras = ParagraphStyle("fact_droite_gras", parent=st_gras, alignment=2)

    def montant(centimes):
        return f"{Decimal(centimes) / 100:,.2f} FCFA".replace(",", " ")

    contexte = donnees.get("contexte_facturation") or {}
    emetteur = contexte.get("emetteur") or dict(settings.FACTURATION_EMETTEUR)
    client = contexte.get("client") or {}
    prestation = contexte.get("prestation") or {}

    lignes_pied = _preparer_lignes_pied_facture(emetteur)
    marge_bas = _MARGE_BAS + max(0, len(lignes_pied) - 1) * 9.5

    nom_emetteur = emetteur.get("raison_sociale") or "Emetteur"
    entete = Table(
        [
            [
                [
                    Paragraph(escape(_propre(nom_emetteur)), st_gras),
                    Spacer(1, 2),
                    Paragraph(escape(_propre(f"FACTURE {donnees['numero']}")), st_titre),
                    Paragraph(
                        escape(
                            _propre(
                                f"Periode : {donnees['periode_debut']} "
                                f"au {donnees['periode_fin']}"
                            )
                        ),
                        st_sous_titre,
                    ),
                ],
                [
                    Paragraph(escape(_propre(donnees.get("statut_affichage", ""))), st_statut),
                    Spacer(1, 3),
                    Paragraph(escape(_propre(f"Emission : {donnees['date_emission']}")), st_droite),
                    Paragraph(escape(_propre(f"Echeance : {donnees['date_echeance']}")), st_droite),
                ],
            ]
        ],
        colWidths=[_LARGEUR_UTILE * 0.62, _LARGEUR_UTILE * 0.38],
    )
    entete.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _C_PRIMAIRE_FOND),
                ("BOX", (0, 0), (-1, -1), 0.7, _C_PRIMAIRE_BORD),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROUNDEDCORNERS", [4, 4, 4, 4]),
            ]
        )
    )

    bloc_emetteur = _bloc_coordonnees(
        "EMETTEUR",
        [
            ("", emetteur.get("raison_sociale")),
            ("", emetteur.get("forme_juridique")),
            (
                "Adresse",
                ", ".join(
                    p
                    for p in (
                        emetteur.get("adresse"),
                        emetteur.get("ville"),
                        emetteur.get("pays"),
                    )
                    if p
                ),
            ),
            ("RCCM", emetteur.get("rccm")),
            ("NIF", emetteur.get("nif")),
            ("Email", emetteur.get("email")),
            ("Tel", emetteur.get("telephone")),
        ],
        st_bloc_titre,
        st_normal,
        st_gras,
    )
    bloc_client = (
        _bloc_coordonnees(
            "FACTURE A",
            [
                ("", client.get("nom_commercial") or client.get("raison_sociale")),
                (
                    "Raison sociale",
                    client.get("raison_sociale") if client.get("nom_commercial") else "",
                ),
                (
                    "Adresse",
                    ", ".join(
                        p
                        for p in (
                            client.get("adresse"),
                            client.get("ville"),
                            client.get("pays"),
                        )
                        if p
                    ),
                ),
                ("RCCM", client.get("rccm")),
                ("NIF", client.get("nif")),
                ("Email", client.get("email_contact")),
                ("Tel", client.get("telephone_contact")),
            ],
            st_bloc_titre,
            st_normal,
            st_gras,
        )
        if contexte
        else [
            Paragraph("FACTURE A", st_bloc_titre),
            Spacer(1, 2),
            Paragraph("Facture historique : coordonnees non archivees.", st_normal),
        ]
    )

    parties = Table(
        [[bloc_emetteur, bloc_client]],
        colWidths=[(_LARGEUR_UTILE - 6) / 2, (_LARGEUR_UTILE - 6) / 2],
    )
    parties.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (0, 0), 0.5, _C_FILET),
                ("BOX", (1, 0), (1, 0), 0.5, _C_FILET),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )

    designation = " ".join(
        p
        for p in (
            prestation.get("designation", "Abonnement SaaS"),
            prestation.get("cycle", ""),
        )
        if p
    )
    lignes = [
        [
            Paragraph("<b>Designation</b>", st_normal),
            Paragraph("<b>Qte</b>", st_droite),
            Paragraph("<b>Total HT (XOF)</b>", st_droite),
        ],
        [
            Paragraph(escape(_propre(designation)), st_normal),
            Paragraph(escape(_propre(prestation.get("quantite", 1))), st_droite),
            Paragraph(escape(_propre(montant(donnees["montant_ht"]))), st_droite),
        ],
    ]
    tableau = Table(
        lignes,
        colWidths=[_LARGEUR_UTILE * 0.62, _LARGEUR_UTILE * 0.12, _LARGEUR_UTILE * 0.26],
    )
    tableau.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _C_FOND_TABLE),
                ("LINEABOVE", (0, 0), (-1, 0), 0.6, _C_FILET),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, _C_FILET),
                ("LINEBELOW", (0, -1), (-1, -1), 0.5, _C_FILET),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )

    totaux = Table(
        [
            [
                Paragraph("Montant HT", st_normal),
                Paragraph(escape(_propre(montant(donnees["montant_ht"]))), st_droite),
            ],
            [
                Paragraph(escape(_propre(f"TVA ({donnees['taux_tva']} %)")), st_normal),
                Paragraph(escape(_propre(montant(donnees["montant_tva"]))), st_droite),
            ],
            [
                Paragraph("TOTAL TTC", st_gras),
                Paragraph(escape(_propre(montant(donnees["montant_ttc"]))), st_droite_gras),
            ],
        ],
        colWidths=[_LARGEUR_UTILE * 0.36, _LARGEUR_UTILE * 0.26],
        hAlign="RIGHT",
    )
    totaux.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 2), (-1, 2), _C_PRIMAIRE_FOND),
                ("LINEABOVE", (0, 2), (-1, 2), 0.8, _C_PRIMAIRE),
                ("BOX", (0, 0), (-1, -1), 0.5, _C_FILET),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )

    contenu: list[Any] = [
        entete,
        Spacer(1, 5 * mm),
        parties,
        Spacer(1, 6 * mm),
        tableau,
        Spacer(1, 4 * mm),
        totaux,
    ]

    paiements_confirmes = [
        p for p in donnees.get("paiements", []) if p.get("statut") == "CONFIRME"
    ]
    if paiements_confirmes:
        contenu.append(Spacer(1, 5 * mm))
        contenu.append(Paragraph("Reglements confirmes", st_bloc_titre))
        for paiement in paiements_confirmes:
            contenu.append(
                Paragraph(
                    escape(
                        _propre(
                            f"Reglement : {paiement['mode']} / "
                            f"{paiement['reference_transaction']} / {paiement['paye_le']}"
                        )
                    ),
                    st_normal,
                )
            )

    doc = SimpleDocTemplate(
        tampon,
        pagesize=A4,
        rightMargin=_MARGE_H,
        leftMargin=_MARGE_H,
        topMargin=_MARGE_HAUT,
        bottomMargin=marge_bas,
        title=_propre(donnees["numero"]),
    )
    doc.build(contenu, canvasmaker=_fabrique_canvas_facture(lignes_pied, marge_bas))
    return tampon.getvalue()
