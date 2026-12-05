"""Générateur PDF haute fidélité du journal de chantier quotidien (ReportLab + Pillow).

Reproduit la charte graphique, la palette (#FFF7ED / #D96828 / #1E1D1B / #E6E3DC),
les tuiles KPI, les tableaux encadrés, les badges sémantiques, les photos géolocalisées
et les 3 cartes du circuit de signatures de l'écran `RapportJournalierDocument`.
"""

from __future__ import annotations

import base64
from datetime import date, datetime
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from django.core.files.storage import default_storage
from django.utils import timezone
from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    Image as RLImage,
)
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from apps.chantier.selectors import journal as sel_journal
from apps.projets.models import ParametresDocuments
from apps.projets.services import parametres_documents as svc_docs

__all__ = ["generer_pdf_journal_chantier"]

# ---------------------------------------------------------------------------
# Tokens chromatiques (alignés sur `styles/tokens.css` & `rapports/classes.ts`)
# ---------------------------------------------------------------------------

C_PRIMAIRE = colors.HexColor("#D96828")
C_PRIMAIRE_600 = colors.HexColor("#D96828")
C_PRIMAIRE_700 = colors.HexColor("#B44D18")
C_PRIMAIRE_900 = colors.HexColor("#7C2D12")
C_PRIMAIRE_50 = colors.HexColor("#FFF7ED")
C_PRIMAIRE_100 = colors.HexColor("#FFEDD5")
C_PRIMAIRE_200 = colors.HexColor("#FED7AA")

C_FOND_PAGE = colors.white
C_N50 = colors.HexColor("#FAF9F7")
C_N100 = colors.HexColor("#F3F1ED")
C_N200 = colors.HexColor("#E6E3DC")
C_N400 = colors.HexColor("#A19B90")
C_N500 = colors.HexColor("#787166")
C_N600 = colors.HexColor("#5C574E")
C_N700 = colors.HexColor("#45413A")
C_N800 = colors.HexColor("#302D28")
C_N900 = colors.HexColor("#1E1D1B")

TINT_TONS: dict[str, tuple[colors.Color, colors.Color, colors.Color]] = {
    # ton: (texte, fond, bordure)
    "positif": (
        colors.HexColor("#166534"),
        colors.HexColor("#DCFCE7"),
        colors.HexColor("#BBF7D0"),
    ),
    "avertissement": (
        colors.HexColor("#C2410C"),
        colors.HexColor("#FFEDD5"),
        colors.HexColor("#FED7AA"),
    ),
    "danger": (
        colors.HexColor("#991B1B"),
        colors.HexColor("#FEE2E2"),
        colors.HexColor("#FECACA"),
    ),
    "info": (
        colors.HexColor("#1E40AF"),
        colors.HexColor("#DBEAFE"),
        colors.HexColor("#BFDBFE"),
    ),
    "neutre": (C_N700, C_N100, C_N200),
}

# ---------------------------------------------------------------------------
# Libellés français (identiques à `messages/fr.json` / `journal.enumerations`)
# ---------------------------------------------------------------------------

_JOURS_FR = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS_FR = (
    "",
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)

_SITUATIONS = {
    "NON_SOUMIS": ("Non soumis", "neutre"),
    "SOUMIS": ("Soumis", "info"),
    "VALIDE": ("Validé", "avertissement"),
    "APPROUVE": ("Approuvé", "positif"),
    "REJETE": ("Rejeté", "danger"),
}

_ETATS_CIRCUIT = {
    "SIGNE": ("Signé", "positif"),
    "EN_ATTENTE": ("En attente", "avertissement"),
    "A_VENIR": ("À venir", "neutre"),
    "REJETE": ("Rejeté", "danger"),
}

_ROLES_CIRCUIT = {
    "REDACTION": "Rédaction",
    "VALIDATION": "Validation",
    "APPROBATION": "Approbation",
}

_METEOS = {
    "ENSOLEILLE": "Ensoleillé",
    "NUAGEUX": "Nuageux",
    "PLUVIEUX": "Pluvieux",
    "PLUIE": "Pluie",
    "ORAGEUX": "Orageux",
    "ORAGE": "Orage",
    "BRUMEUX": "Brumeux",
}

_CONDITIONS = {
    "FAVORABLES": ("Favorables", "positif"),
    "DIFFICILES": ("Difficiles", "avertissement"),
    "ARRET": ("Arrêt de chantier", "danger"),
}

_MOTIFS_ARRET = {
    "INTEMPERIES": "Intempéries",
    "INCIDENT_SECURITE": "Incident de sécurité",
    "RUPTURE_APPROVISIONNEMENT": "Rupture d'approvisionnement",
    "INJONCTION_ADMINISTRATIVE": "Injonction administrative",
    "GREVE_SOCIAL": "Mouvement social",
    "AUTRE": "Autre motif",
}

_QUALITES_EQUIPE = {
    "CONFORME": ("Conforme", "positif"),
    "NON_CONFORME": ("Non conforme", "danger"),
}

_MODES_MESURE = {
    "QUANTITE": "Par quantité",
    "POURCENTAGE": "En pourcentage",
    "JALON": "Jalon binaire",
}

_CONFORMITES = {
    "CONFORME": ("Conforme", "positif"),
    "PARTIELLE": ("Partielle", "avertissement"),
    "NON_CONFORME": ("Non conforme", "danger"),
}

_NATURES_BESOIN = {
    "RUPTURE": ("Rupture de stock", "danger"),
    "URGENT": ("Besoin urgent", "avertissement"),
}

_PROPRIETES = {"ENTREPRISE": "Entreprise", "LOCATION": "Location"}

_ETATS_EQUIPEMENT = {
    "BON": ("Bon", "positif"),
    "ENTRETIEN": ("Entretien", "avertissement"),
    "PANNE": ("En panne", "danger"),
}

_NATURES_INCIDENT = {
    "INCIDENT_SECURITE": "Incident sécurité (HSE)",
    "NON_CONFORMITE": "Non-conformité qualité",
    "INCIDENT_MATERIEL": "Incident matériel",
    "DIFFICULTE_TECHNIQUE": "Difficulté technique",
    "VISITE_INSTRUCTION": "Visite / instruction reçue",
    "EVENEMENT_PARTICULIER": "Événement particulier",
}

_GRAVITES = {
    "MINEUR": ("Mineur", "neutre"),
    "SIGNIFICATIF": ("Significatif", "avertissement"),
    "GRAVE": ("Grave", "danger"),
}

_DECIDEURS = {
    "REDACTION": "Rédacteur terrain",
    "VALIDATION": "Validateur travaux",
    "APPROBATION": "Approbateur projet",
    "MAITRE_OEUVRE": "Maître d'œuvre",
    "BUREAU_CONTROLE": "Bureau de contrôle",
    "CLIENT": "Client / maître d'ouvrage",
    "AUTORITE": "Autorité administrative",
}

_NATURES_BLOCAGE = {
    "APPROVISIONNEMENT": "Approvisionnement",
    "METEO": "Météo",
    "MAIN_OEUVRE": "Main-d'œuvre",
    "TECHNIQUE": "Technique",
    "ADMINISTRATIF": "Administratif",
    "SECURITE": "Sécurité",
}

_NIVEAUX_BLOCAGE = {
    "MINEUR": ("Mineur", "neutre"),
    "SIGNIFICATIF": ("Significatif", "avertissement"),
    "BLOQUANT": ("Bloquant", "danger"),
}

_FORMATS_PJ = {
    "application/pdf": "PDF",
    "application/msword": "Word",
    "application/vnd.ms-excel": "Excel",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel",
}

# Largeur utile A4 Portrait avec marges 12 mm
_MARGE_H = 12 * mm
_MARGE_HAUT = 12 * mm
_MARGE_BAS = 15 * mm
_LARGEUR_UTILE = A4[0] - 2 * _MARGE_H


# ---------------------------------------------------------------------------
# Utilitaires texte, dates, nombres & styles Paragraph
# ---------------------------------------------------------------------------


def _propre(val: Any) -> str:
    """Assainit toute chaîne pour les polices Helvetica WinAnsi (cp1252)."""
    if val is None:
        return ""
    texte = str(val)
    remplacements = (
        ("\u202f", " "),
        ("\u00a0", " "),
        ("\u2009", " "),
        ("\u200b", ""),
        ("\u2192", "->"),
        ("\u2190", "<-"),
        ("\u2212", "-"),
        ("\u2013", "-"),
        ("\u2264", "<="),
        ("\u2265", ">="),
        ("\u2713", "OK"),
        ("\u2714", "OK"),
        ("\u2717", "X"),
        ("\u2022", "*"),
    )
    for src, dst in remplacements:
        texte = texte.replace(src, dst)
    return texte.encode("cp1252", errors="replace").decode("cp1252")


def _esc(val: Any) -> str:
    return escape(_propre(val)).replace("\n", "<br/>")


def _fmt_nombre(val: float | int | None, *, decimales: int = 2) -> str:
    if val is None:
        return "—"
    v = float(val)
    if v.is_integer():
        return f"{int(v):,}".replace(",", " ")
    s = f"{v:,.{decimales}f}".rstrip("0").rstrip(".")
    return s.replace(",", " ").replace(".", ",")


def _fmt_date_longue(iso_ou_date: date | str | None) -> str:
    if not iso_ou_date:
        return "—"
    d = date.fromisoformat(iso_ou_date) if isinstance(iso_ou_date, str) else iso_ou_date
    return f"{_JOURS_FR[d.weekday()]} {d.day} {_MOIS_FR[d.month]} {d.year}".capitalize()


def _fmt_date_courte(iso_ou_date: date | str | None) -> str:
    if not iso_ou_date:
        return "—"
    d = date.fromisoformat(iso_ou_date) if isinstance(iso_ou_date, str) else iso_ou_date
    return d.strftime("%d/%m/%Y")


def _fmt_horodatage(iso_dt: str | datetime | None) -> str:
    if not iso_dt:
        return "—"
    try:
        dt = datetime.fromisoformat(str(iso_dt).replace("Z", "+00:00"))
        if timezone.is_aware(dt):
            dt = timezone.localtime(dt)
        return dt.strftime("%d/%m/%Y à %H:%M")
    except ValueError:
        return _propre(iso_dt)


def _styles() -> dict[str, ParagraphStyle]:
    return {
        "etp_mention": ParagraphStyle(
            "etp_mention",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.5,
            textColor=C_N600,
        ),
        "etp_titre_droit": ParagraphStyle(
            "etp_titre_droit",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.5,
            alignment=2,
            textColor=C_PRIMAIRE_900,
        ),
        "doc_titre": ParagraphStyle(
            "doc_titre",
            fontName="Helvetica-Bold",
            fontSize=12.5,
            leading=15.5,
            textColor=C_N900,
        ),
        "doc_sous_titre": ParagraphStyle(
            "doc_sous_titre",
            fontName="Helvetica",
            fontSize=8,
            leading=10.5,
            textColor=C_N600,
        ),
        "badge": ParagraphStyle(
            "badge",
            fontName="Helvetica-Bold",
            fontSize=7.2,
            leading=9,
            alignment=1,
            textColor=C_N700,
        ),
        "banniere_arret": ParagraphStyle(
            "banniere_arret",
            fontName="Helvetica-Bold",
            fontSize=8.5,
            leading=11.5,
            textColor=TINT_TONS["danger"][0],
        ),
        "sec_num": ParagraphStyle(
            "sec_num",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.5,
            alignment=1,
            textColor=colors.white,
        ),
        "sec_titre": ParagraphStyle(
            "sec_titre",
            fontName="Helvetica-Bold",
            fontSize=9.5,
            leading=12,
            textColor=C_N900,
        ),
        "kv_label": ParagraphStyle(
            "kv_label",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=10,
            textColor=C_N500,
        ),
        "kv_val": ParagraphStyle(
            "kv_val",
            fontName="Helvetica",
            fontSize=8,
            leading=10.5,
            textColor=C_N900,
        ),
        "kpi_label": ParagraphStyle(
            "kpi_label",
            fontName="Helvetica-Bold",
            fontSize=6.8,
            leading=8.8,
            textColor=C_N600,
        ),
        "kpi_val": ParagraphStyle(
            "kpi_val",
            fontName="Helvetica-Bold",
            fontSize=12.5,
            leading=15,
            textColor=C_N900,
        ),
        "kpi_detail": ParagraphStyle(
            "kpi_detail",
            fontName="Helvetica",
            fontSize=6.8,
            leading=8.8,
            textColor=C_N600,
        ),
        "th": ParagraphStyle(
            "th",
            fontName="Helvetica-Bold",
            fontSize=7.2,
            leading=9.2,
            textColor=C_N600,
        ),
        "th_num": ParagraphStyle(
            "th_num",
            fontName="Helvetica-Bold",
            fontSize=7.2,
            leading=9.2,
            alignment=2,
            textColor=C_N600,
        ),
        "td": ParagraphStyle(
            "td",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.8,
            textColor=C_N900,
        ),
        "td_muted": ParagraphStyle(
            "td_muted",
            fontName="Helvetica",
            fontSize=7.2,
            leading=9.4,
            textColor=C_N600,
        ),
        "td_bold": ParagraphStyle(
            "td_bold",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.8,
            textColor=C_N900,
        ),
        "td_num": ParagraphStyle(
            "td_num",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.8,
            alignment=2,
            textColor=C_N900,
        ),
        "td_num_bold": ParagraphStyle(
            "td_num_bold",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.8,
            alignment=2,
            textColor=C_N900,
        ),
        "lot_bandeau": ParagraphStyle(
            "lot_bandeau",
            fontName="Helvetica-Bold",
            fontSize=8.2,
            leading=10.5,
            textColor=C_N900,
        ),
        "lot_detail": ParagraphStyle(
            "lot_detail",
            fontName="Helvetica",
            fontSize=7.3,
            leading=9.5,
            alignment=2,
            textColor=C_N600,
        ),
        "note_quote": ParagraphStyle(
            "note_quote",
            fontName="Helvetica-Oblique",
            fontSize=8.2,
            leading=11.5,
            textColor=C_N800,
        ),
        "note_auteur": ParagraphStyle(
            "note_auteur",
            fontName="Helvetica-Bold",
            fontSize=7.2,
            leading=9.5,
            textColor=C_N500,
        ),
        "photo_titre": ParagraphStyle(
            "photo_titre",
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.5,
            textColor=C_N900,
        ),
        "photo_legende": ParagraphStyle(
            "photo_legende",
            fontName="Helvetica",
            fontSize=7.3,
            leading=9.5,
            textColor=C_N700,
        ),
        "photo_meta": ParagraphStyle(
            "photo_meta",
            fontName="Helvetica",
            fontSize=6.8,
            leading=8.8,
            textColor=C_N500,
        ),
        "sig_role": ParagraphStyle(
            "sig_role",
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=10,
            textColor=C_N900,
        ),
        "sig_nom": ParagraphStyle(
            "sig_nom",
            fontName="Helvetica-Bold",
            fontSize=7.8,
            leading=10,
            textColor=C_N800,
        ),
        "sig_meta": ParagraphStyle(
            "sig_meta",
            fontName="Helvetica",
            fontSize=7,
            leading=9.2,
            textColor=C_N600,
        ),
    }


def _pill(texte: str, ton: str, st: dict[str, ParagraphStyle], *, largeur: float | None = None):
    fg, bg, brd = TINT_TONS.get(ton, TINT_TONS["neutre"])
    style = ParagraphStyle(
        f"pill_{ton}",
        parent=st["badge"],
        textColor=fg,
    )
    largeur_calc = largeur or max(len(texte) * 4.2 + 12, 44)
    tbl = Table([[Paragraph(_esc(texte), style)]], colWidths=[min(largeur_calc, 130)])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("BOX", (0, 0), (-1, -1), 0.5, brd),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROUNDEDCORNERS", [3, 3, 3, 3]),
            ]
        )
    )
    return tbl


def _section_header(numero: int, titre: str, st: dict[str, ParagraphStyle]) -> Table:
    badge = Table([[Paragraph(str(numero), st["sec_num"])]], colWidths=[16], rowHeights=[15])
    badge.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), C_PRIMAIRE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("ROUNDEDCORNERS", [3, 3, 3, 3]),
            ]
        )
    )
    row = Table(
        [[badge, Paragraph(_esc(titre), st["sec_titre"])]],
        colWidths=[22, _LARGEUR_UTILE - 22],
    )
    row.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, C_N200),
            ]
        )
    )
    return row


def _charger_logo_entreprise(entreprise) -> RLImage | None:
    if not entreprise:
        return None
    champ = getattr(entreprise, "logo_original", None) or getattr(entreprise, "logo", None)
    if not champ or not getattr(champ, "name", None):
        return None
    try:
        with default_storage.open(champ.name, "rb") as f:
            brut = f.read()
        im = Image.open(BytesIO(brut))
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
        # Convertir RGBA sur fond cartouche #FFF7ED pour compatibilité optimale ReportLab
        if im.mode == "RGBA":
            fond = Image.new("RGB", im.size, (255, 247, 237))
            fond.paste(im, mask=im.split()[3])
            im = fond
        buf = BytesIO()
        im.save(buf, format="PNG")
        buf.seek(0)
        w, h = im.size
        if w <= 0 or h <= 0:
            return None
        max_w, max_h = 46 * mm, 13 * mm
        ratio = min(max_w / w, max_h / h)
        return RLImage(buf, width=w * ratio, height=h * ratio)
    except Exception:
        return None


def _decoder_photo(data_uri: str, max_w: float, max_h: float) -> RLImage | None:
    if not data_uri:
        return None
    try:
        b64 = data_uri.split(",", 1)[1] if "," in data_uri else data_uri
        brut = base64.b64decode(b64)
        im = Image.open(BytesIO(brut))
        im = ImageOps.exif_transpose(im)
        if im.mode != "RGB":
            im = im.convert("RGB")
        # Réduction haute qualité pour limiter le poids du PDF généré
        im.thumbnail((1100, 800), Image.Resampling.LANCZOS)
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=82, optimize=True)
        buf.seek(0)
        w, h = im.size
        if w <= 0 or h <= 0:
            return None
        ratio = min(max_w / w, max_h / h)
        return RLImage(buf, width=w * ratio, height=h * ratio)
    except Exception:
        return None


def _entete_document(doc_data: dict[str, Any], entreprise, st: dict[str, ParagraphStyle]) -> Table:
    """Construit le cartouche supérieur identique à `EnTeteDocument` (#FFF7ED + logo + statut)."""
    parametres = ParametresDocuments.courant()
    resolu = svc_docs.resoudre_documents(parametres, entreprise)
    lignes_entete = resolu.get("entete", {}).get("lignes") or []
    logo_img = _charger_logo_entreprise(entreprise)

    # Rangée 1 : Identité entreprise + mention officielle
    gauche_elements: list[Any] = []
    if logo_img is not None:
        gauche_elements.append(logo_img)
        if lignes_entete:
            gauche_elements.append(Spacer(1, 2))
    if lignes_entete:
        mentions = "<br/>".join(_esc(ligne) for ligne in lignes_entete[:3])
        gauche_elements.append(Paragraph(mentions, st["etp_mention"]))
    elif logo_img is None and entreprise is not None:
        nom_etp = getattr(entreprise, "raison_sociale", "") or getattr(entreprise, "nom", "")
        if nom_etp:
            gauche_elements.append(Paragraph(_esc(nom_etp), st["sig_nom"]))

    gauche_cell = gauche_elements if gauche_elements else Paragraph("", st["etp_mention"])
    droite_cell = Paragraph(_esc("Journal de chantier quotidien"), st["etp_titre_droit"])

    ligne_etp = Table(
        [[gauche_cell, droite_cell]],
        colWidths=[_LARGEUR_UTILE * 0.62, _LARGEUR_UTILE * 0.38 - 16],
    )
    ligne_etp.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )

    # Rangée 2 : Titre rapport + badges Statut & Référence
    chantier = doc_data["chantier"]
    jour_str = _fmt_date_courte(doc_data["date"])
    titre = f"{chantier['projet_nom']} — rapport du {jour_str}"
    sous_titre = "Rapport journalier officiel — soumis au circuit de validation sous 24 h"

    statut_code = doc_data.get("statut") or "NON_SOUMIS"
    statut_libelle, statut_ton = _SITUATIONS.get(statut_code, (statut_code, "neutre"))
    pil_statut = _pill(statut_libelle, statut_ton, st, largeur=58)

    badges: list[Any] = [pil_statut]
    if doc_data.get("reference"):
        badges.append(Spacer(1, 3))
        badges.append(_pill(doc_data["reference"], "neutre", st, largeur=78))

    titre_bloc = Table(
        [
            [
                [
                    Paragraph(_esc(titre), st["doc_titre"]),
                    Spacer(1, 2),
                    Paragraph(_esc(sous_titre), st["doc_sous_titre"]),
                ],
                badges,
            ]
        ],
        colWidths=[_LARGEUR_UTILE - 104, 88],
    )
    titre_bloc.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ]
        )
    )

    cartouche = Table([[ligne_etp], [titre_bloc]], colWidths=[_LARGEUR_UTILE])
    cartouche.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), C_PRIMAIRE_50),
                ("BOX", (0, 0), (-1, -1), 0.7, C_N200),
                ("LINEABOVE", (0, 1), (-1, 1), 0.6, C_N200),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("ROUNDEDCORNERS", [4, 4, 4, 4]),
            ]
        )
    )
    return cartouche


def _banniere_arret(arret: dict[str, Any], st: dict[str, ParagraphStyle]) -> Table:
    motif = _MOTIFS_ARRET.get(arret.get("motif", ""), arret.get("motif") or "Arrêt")
    precision = (arret.get("precision") or "").strip()
    texte = (
        f"Journée d'arrêt déclarée — motif : {motif} ({precision})"
        if precision
        else f"Journée d'arrêt déclarée — motif : {motif}"
    )
    _fg, bg, brd = TINT_TONS["danger"]
    tbl = Table([[Paragraph(_esc(texte), st["banniere_arret"])]], colWidths=[_LARGEUR_UTILE])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("BOX", (0, 0), (-1, -1), 0.7, brd),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("ROUNDEDCORNERS", [4, 4, 4, 4]),
            ]
        )
    )
    return tbl


def _carte_infos(
    lignes: list[tuple[str, str]], largeur: float, st: dict[str, ParagraphStyle]
) -> Table:
    rows = [
        [Paragraph(_esc(lib), st["kv_label"]), Paragraph(_esc(val or "—"), st["kv_val"])]
        for lib, val in lignes
    ]
    tbl = Table(rows, colWidths=[largeur * 0.38, largeur * 0.62])
    cmds: list[Any] = [
        ("BOX", (0, 0), (-1, -1), 0.6, C_N200),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ROUNDEDCORNERS", [4, 4, 4, 4]),
    ]
    for i in range(len(rows) - 1):
        cmds.append(("LINEBELOW", (0, i), (-1, i), 0.4, C_N100))
    tbl.setStyle(TableStyle(cmds))
    return tbl


def _grille_identification(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> Table:
    chantier = doc_data["chantier"]
    lots = doc_data.get("lots") or []
    lots_txt = f"{len(lots)} tâche(s) du jour travaillée(s)" if lots else "Aucune tâche du jour"

    intervenants_parts = [f"Réd. : {chantier['redacteur_nom']}"]
    if doc_data.get("validateurs_nom"):
        intervenants_parts.append(f"Val. : {doc_data['validateurs_nom']}")
    if doc_data.get("approbateurs_nom"):
        intervenants_parts.append(f"Appr. : {doc_data['approbateurs_nom']}")

    gauche = [
        ("Projet", chantier.get("projet_nom") or "—"),
        ("Référence projet", chantier.get("projet_reference") or "—"),
        ("Tâches du jour", lots_txt),
        ("Localisation", doc_data.get("localisation") or "—"),
        ("Intervenants", " · ".join(intervenants_parts)),
    ]

    h_deb = doc_data.get("heure_debut") or ""
    h_fin = doc_data.get("heure_fin") or ""
    horaires = f"{h_deb} — {h_fin}" if h_deb and h_fin else "—"
    statut_lib = _SITUATIONS.get(doc_data.get("statut") or "NON_SOUMIS", ("Non soumis", "neutre"))[
        0
    ]

    droite = [
        ("N° de rapport", doc_data.get("reference") or "—"),
        ("Date du rapport", _fmt_date_longue(doc_data.get("date"))),
        ("Horaires", horaires),
        ("Statut", statut_lib),
        ("Soumis le", _fmt_horodatage(doc_data.get("soumis_le"))),
    ]

    gap = 6
    col_w = (_LARGEUR_UTILE - gap) / 2
    tbl = Table(
        [[_carte_infos(gauche, col_w, st), "", _carte_infos(droite, col_w, st)]],
        colWidths=[col_w, gap, col_w],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return tbl


def _tuile_kpi(
    libelle: str,
    valeur: str,
    detail: str,
    ton: str,
    largeur: float,
    st: dict[str, ParagraphStyle],
) -> Table:
    fg, bg, brd = TINT_TONS.get(ton, TINT_TONS["neutre"])
    val_style = ParagraphStyle(
        f"kpi_v_{ton}", parent=st["kpi_val"], textColor=fg if ton != "neutre" else C_N900
    )
    barre_couleur = fg if ton != "neutre" else C_PRIMAIRE
    fond = colors.white if ton == "neutre" else bg
    bordure = C_N200 if ton == "neutre" else brd

    tbl = Table(
        [
            [Paragraph(_esc(libelle.upper()), st["kpi_label"])],
            [Paragraph(_esc(valeur), val_style)],
            [Paragraph(_esc(detail), st["kpi_detail"])],
        ],
        colWidths=[largeur],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), fond),
                ("BOX", (0, 0), (-1, -1), 0.6, bordure),
                ("LINEABOVE", (0, 0), (-1, 0), 2.2, barre_couleur),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, 0), 5),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
                ("TOPPADDING", (0, 1), (-1, 1), 1),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 1),
                ("TOPPADDING", (0, 2), (-1, 2), 0),
                ("BOTTOMPADDING", (0, 2), (-1, 2), 5),
                ("ROUNDEDCORNERS", [4, 4, 4, 4]),
            ]
        )
    )
    return tbl


def _grille_kpi(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> Table:
    """8 tuiles KPI (2 rangées de 4) reproduisant `teintesChiffresRapport`."""
    av = doc_data.get("avancement")
    av_th = doc_data.get("avancement_theorique")
    if av is not None and av_th is not None:
        retard = round(av_th - av, 1)
        if retard >= 10:
            ton_av = "danger"
        elif retard > 0:
            ton_av = "avertissement"
        else:
            ton_av = "positif"
        det_av = (
            f"Retard {_fmt_nombre(retard)} % · prévu {_fmt_nombre(av_th)} %"
            if retard > 0
            else f"Dans le planning · prévu {_fmt_nombre(av_th)} %"
        )
        val_av = f"{_fmt_nombre(av)} %"
    else:
        ton_av = "neutre"
        val_av = "—"
        det_av = "Non mesuré"

    eff_p = doc_data.get("effectif_present")
    eff_pr = doc_data.get("effectif_prevu")
    if eff_p is not None and eff_pr:
        taux = round((eff_p / eff_pr) * 100)
        ton_eff = "positif" if taux >= 85 else ("avertissement" if taux >= 65 else "danger")
        val_eff = f"{eff_p}/{eff_pr}"
        det_eff = f"{taux} % de présence"
    elif eff_p is not None:
        ton_eff = "neutre"
        val_eff = str(eff_p)
        det_eff = "présents sur site"
    else:
        ton_eff = "neutre"
        val_eff = "—"
        det_eff = "Aucun pointage"

    equipes = doc_data.get("equipes") or []
    heures_tot = 0.0
    for eq in equipes:
        h = eq.get("heures")
        if h:
            heures_tot += float(h) * max(len(eq.get("presents") or []), 1)
    if not equipes and doc_data.get("effectifs"):
        for eff in doc_data["effectifs"]:
            heures_tot += float(eff.get("heures") or 0) * int(eff.get("presents") or 0)
    val_h = f"{_fmt_nombre(heures_tot, decimales=1)} h" if heures_tot > 0 else "0 h"
    det_h = "cumulées par les équipes" if heures_tot > 0 else "aucune heure pointée"

    nb_act = sum(len(lot.get("activites") or []) for lot in (doc_data.get("travaux") or []))
    livraisons = doc_data.get("livraisons") or []
    nb_partielles = sum(
        1 for liv in livraisons if liv.get("conformite") in ("PARTIELLE", "NON_CONFORME")
    )
    ton_liv = "avertissement" if nb_partielles > 0 else ("positif" if livraisons else "neutre")
    det_liv = (
        f"dont {nb_partielles} partielle(s)"
        if nb_partielles > 0
        else ("toutes conformes" if livraisons else "aucune ce jour")
    )

    incidents = doc_data.get("incidents") or []
    nb_inc_sig = sum(1 for inc in incidents if inc.get("gravite") in ("SIGNIFICATIF", "GRAVE"))
    ton_inc = (
        "danger"
        if any(inc.get("gravite") == "GRAVE" for inc in incidents)
        else ("avertissement" if incidents else "neutre")
    )
    det_inc = (
        f"dont {nb_inc_sig} significatif(s)"
        if nb_inc_sig > 0
        else ("tous mineurs" if incidents else "aucun ce jour")
    )

    blocages = doc_data.get("blocages") or []
    ton_blc = (
        "danger"
        if any(b.get("niveau") == "BLOQUANT" for b in blocages)
        else ("avertissement" if blocages else "neutre")
    )
    det_blc = "signalés ce jour" if blocages else "aucun ce jour"

    nb_photos = len(doc_data.get("photos") or [])

    tuiles = [
        ("Avancement", val_av, det_av, ton_av),
        ("Effectifs", val_eff, det_eff, ton_eff),
        ("Heures travaillées", val_h, det_h, "neutre"),
        ("Activités actives", str(nb_act), "ayant avancé ce jour", "neutre"),
        ("Livraisons", str(len(livraisons)), det_liv, ton_liv),
        ("Événements", str(len(incidents)), det_inc, ton_inc),
        ("Blocages", str(len(blocages)), det_blc, ton_blc),
        ("Photos", str(nb_photos), "géolocalisées", "neutre"),
    ]

    gap = 5
    w_tuile = (_LARGEUR_UTILE - 3 * gap) / 4
    w_cols = [w_tuile, gap, w_tuile, gap, w_tuile, gap, w_tuile]

    r1 = []
    r2 = []
    for i in range(4):
        if i > 0:
            r1.append("")
            r2.append("")
        r1.append(_tuile_kpi(*tuiles[i], w_tuile, st))
        r2.append(_tuile_kpi(*tuiles[i + 4], w_tuile, st))

    grille = Table(
        [r1, ["", "", "", "", "", "", ""], r2], colWidths=w_cols, rowHeights=[None, 5, None]
    )
    grille.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return grille


def _tableau_bordure(
    entetes: list[Paragraph],
    lignes: list[list[Any]],
    largeurs: list[float],
    *,
    repeat_rows: int = 1,
) -> Table:
    """Tableau structuré fidèle à `TableauDocument` (en-tête #FAF9F7, bordures #E6E3DC)."""
    data = [entetes, *lignes]
    tbl = Table(data, colWidths=largeurs, repeatRows=repeat_rows)
    cmds: list[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), C_N50),
        ("LINEBELOW", (0, 0), (-1, 0), 0.7, C_N200),
        ("BOX", (0, 0), (-1, -1), 0.6, C_N200),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, 0), 4),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
        ("TOPPADDING", (0, 1), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
    ]
    for r_idx in range(1, len(data)):
        if r_idx % 2 == 0:
            cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), C_N50))
        if r_idx < len(data) - 1:
            cmds.append(("LINEBELOW", (0, r_idx), (-1, r_idx), 0.35, C_N100))
    tbl.setStyle(TableStyle(cmds))
    return tbl


def _bandeau_vide(texte: str, st: dict[str, ParagraphStyle]) -> Table:
    tbl = Table([[Paragraph(_esc(texte), st["td_muted"])]], colWidths=[_LARGEUR_UTILE])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), C_N50),
                ("BOX", (0, 0), (-1, -1), 0.5, C_N200),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("ROUNDEDCORNERS", [3, 3, 3, 3]),
            ]
        )
    )
    return tbl


def _section_meteo(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    meteo = doc_data.get("meteo") or {}
    matin = _METEOS.get(meteo.get("matin", ""), meteo.get("matin") or "—")
    aprem = _METEOS.get(meteo.get("apres_midi", ""), meteo.get("apres_midi") or "—")
    cond_code = meteo.get("conditions") or ""
    cond_lib, cond_ton = _CONDITIONS.get(cond_code, (cond_code or "—", "neutre"))

    largeur = _LARGEUR_UTILE / 3
    tbl = Table(
        [
            [
                Paragraph(_esc("Matin"), st["kv_label"]),
                Paragraph(_esc("Après-midi"), st["kv_label"]),
                Paragraph(_esc("Conditions de travail"), st["kv_label"]),
            ],
            [
                Paragraph(_esc(matin), st["kv_val"]),
                Paragraph(_esc(aprem), st["kv_val"]),
                _pill(cond_lib, cond_ton, st, largeur=78),
            ],
        ],
        colWidths=[largeur, largeur, largeur],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.6, C_N200),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, C_N100),
                ("BACKGROUND", (0, 0), (-1, 0), C_N50),
                ("BACKGROUND", (0, 1), (-1, 1), colors.white),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROUNDEDCORNERS", [4, 4, 4, 4]),
            ]
        )
    )
    return [tbl]


def _section_equipes(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    equipes = doc_data.get("equipes") or []
    effectifs = doc_data.get("effectifs") or []
    story: list[Any] = []

    if equipes:
        entetes = [
            Paragraph("Équipe", st["th"]),
            Paragraph("Entreprise", st["th"]),
            Paragraph("Présents", st["th"]),
            Paragraph("Retards", st["th"]),
            Paragraph("Heures / pers.", st["th_num"]),
            Paragraph("Qualité", st["th"]),
            Paragraph("Observations", st["th"]),
        ]
        largeurs = [
            _LARGEUR_UTILE * 0.16,
            _LARGEUR_UTILE * 0.14,
            _LARGEUR_UTILE * 0.22,
            _LARGEUR_UTILE * 0.13,
            _LARGEUR_UTILE * 0.10,
            _LARGEUR_UTILE * 0.11,
            _LARGEUR_UTILE * 0.14,
        ]
        lignes = []
        for eq in equipes:
            presents = [p for p in (eq.get("presents") or []) if p]
            retards = [r for r in (eq.get("retards") or []) if r]
            qual = eq.get("qualite") or ""
            qual_lib, qual_ton = _QUALITES_EQUIPE.get(qual, ("—", "neutre"))
            qual_cell = (
                _pill(qual_lib, qual_ton, st, largeur=52)
                if qual
                else Paragraph("—", st["td_muted"])
            )
            lignes.append(
                [
                    Paragraph(_esc(eq.get("nom") or "—"), st["td_bold"]),
                    Paragraph(_esc(eq.get("entreprise") or "—"), st["td_muted"]),
                    Paragraph(
                        _esc(
                            f"{len(presents)}/{eq.get('membres', len(presents))}"
                            f" : {', '.join(presents)}"
                            if presents
                            else "Aucun"
                        ),
                        st["td"],
                    ),
                    Paragraph(_esc(", ".join(retards) if retards else "—"), st["td_muted"]),
                    Paragraph(
                        _esc(
                            f"{_fmt_nombre(eq.get('heures'), decimales=1)} h"
                            if eq.get("heures")
                            else "—"
                        ),
                        st["td_num"],
                    ),
                    qual_cell,
                    Paragraph(_esc(eq.get("observation") or "—"), st["td_muted"]),
                ]
            )
        story.append(_tableau_bordure(entetes, lignes, largeurs))
        return story

    if effectifs:
        entetes = [
            Paragraph("Catégorie", st["th"]),
            Paragraph("Prévus", st["th_num"]),
            Paragraph("Présents", st["th_num"]),
            Paragraph("Heures", st["th_num"]),
            Paragraph("Observations", st["th"]),
        ]
        largeurs = [
            _LARGEUR_UTILE * 0.28,
            _LARGEUR_UTILE * 0.12,
            _LARGEUR_UTILE * 0.12,
            _LARGEUR_UTILE * 0.12,
            _LARGEUR_UTILE * 0.36,
        ]
        lignes = []
        for eff in effectifs:
            lignes.append(
                [
                    Paragraph(_esc(eff.get("categorie") or "—"), st["td_bold"]),
                    Paragraph(
                        _esc(str(eff.get("prevus") if eff.get("prevus") is not None else "—")),
                        st["td_num"],
                    ),
                    Paragraph(
                        _esc(str(eff.get("presents") if eff.get("presents") is not None else "—")),
                        st["td_num"],
                    ),
                    Paragraph(
                        _esc(
                            f"{_fmt_nombre(eff.get('heures'), decimales=1)} h"
                            if eff.get("heures")
                            else "—"
                        ),
                        st["td_num"],
                    ),
                    Paragraph(_esc(eff.get("observation") or "—"), st["td_muted"]),
                ]
            )
        story.append(_tableau_bordure(entetes, lignes, largeurs))
        return story

    return [_bandeau_vide("Aucun pointage d'équipe renseigné.", st)]


def _section_travaux(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    travaux = doc_data.get("travaux") or []
    if not travaux:
        return [_bandeau_vide("Aucune tâche du jour n'a été travaillée ce jour.", st)]

    story: list[Any] = []
    for item in travaux:
        lot = item.get("lot") or {}
        code = lot.get("code") or ""
        nom_lot = lot.get("nom") or "Tâche"
        mode = _MODES_MESURE.get(lot.get("mode_mesure") or "QUANTITE", "")
        av_lot = _fmt_nombre(item.get("avancement"))
        av_th = _fmt_nombre(item.get("avancement_theorique"))

        entete_lot = Table(
            [
                [
                    Paragraph(_esc(f"{code} — {nom_lot}" if code else nom_lot), st["lot_bandeau"]),
                    Paragraph(
                        _esc(f"{mode} · avancement {av_lot} % · prévu {av_th} %"),
                        st["lot_detail"],
                    ),
                ]
            ],
            colWidths=[_LARGEUR_UTILE * 0.56, _LARGEUR_UTILE * 0.44],
        )
        entete_lot.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), C_PRIMAIRE_50),
                    ("BOX", (0, 0), (-1, -1), 0.6, C_PRIMAIRE_200),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        bloc_lot: list[Any] = [entete_lot]

        activites = item.get("activites") or []
        if activites:
            entetes = [
                Paragraph("Activité", st["th"]),
                Paragraph("Unité", st["th"]),
                Paragraph("Qté prévue", st["th_num"]),
                Paragraph("Veille", st["th_num"]),
                Paragraph("Jour", st["th_num"]),
                Paragraph("Cumul", st["th_num"]),
                Paragraph("Avancement", st["th_num"]),
                Paragraph("Observations", st["th"]),
            ]
            largeurs = [
                _LARGEUR_UTILE * 0.25,
                _LARGEUR_UTILE * 0.08,
                _LARGEUR_UTILE * 0.10,
                _LARGEUR_UTILE * 0.10,
                _LARGEUR_UTILE * 0.10,
                _LARGEUR_UTILE * 0.10,
                _LARGEUR_UTILE * 0.11,
                _LARGEUR_UTILE * 0.16,
            ]
            lignes = []
            for act in activites:
                mode_m = act.get("mode_mesure") or "QUANTITE"
                if mode_m == "JALON":
                    unite_txt = "Jalon"
                    prev_txt = "—"
                    veille_txt = "—"
                    jour_txt = "Atteint" if act.get("jalon_atteint") else "En cours"
                    cumul_txt = "100 %" if act.get("jalon_atteint") else "0 %"
                    av_act_txt = "100 %" if act.get("jalon_atteint") else "0 %"
                elif mode_m == "POURCENTAGE":
                    unite_txt = "%"
                    prev_txt = "100 %"
                    pv = act.get("pourcentage_veille") or 0
                    pj = (
                        act.get("pourcentage_jour")
                        if act.get("pourcentage_jour") is not None
                        else pv
                    )
                    veille_txt = f"{_fmt_nombre(pv)} %"
                    jour_txt = f"+{_fmt_nombre(max(float(pj) - float(pv), 0))} %"
                    cumul_txt = f"{_fmt_nombre(pj)} %"
                    av_act_txt = f"{_fmt_nombre(pj)} %"
                else:
                    unite_txt = act.get("unite") or "—"
                    qp = act.get("quantite_prevue") or 0
                    qv = act.get("cumul_veille") or 0
                    qj = act.get("quantite_jour") or 0
                    cumul = float(qv) + float(qj)
                    prev_txt = _fmt_nombre(qp)
                    veille_txt = _fmt_nombre(qv)
                    jour_txt = _fmt_nombre(qj)
                    cumul_txt = _fmt_nombre(cumul)
                    pct = round((cumul / float(qp)) * 100, 1) if float(qp) > 0 else 0
                    av_act_txt = f"{_fmt_nombre(pct)} %"

                details_act = []
                if act.get("equipes_noms"):
                    details_act.append(", ".join(act["equipes_noms"]))
                if act.get("localisation"):
                    details_act.append(act["localisation"])
                if act.get("observation"):
                    details_act.append(act["observation"])
                obs_txt = " · ".join(details_act) if details_act else "—"

                lignes.append(
                    [
                        Paragraph(_esc(act.get("libelle") or "—"), st["td_bold"]),
                        Paragraph(_esc(unite_txt), st["td_muted"]),
                        Paragraph(_esc(prev_txt), st["td_num"]),
                        Paragraph(_esc(veille_txt), st["td_num"]),
                        Paragraph(_esc(jour_txt), st["td_num_bold"]),
                        Paragraph(_esc(cumul_txt), st["td_num"]),
                        Paragraph(_esc(av_act_txt), st["td_num_bold"]),
                        Paragraph(_esc(obs_txt), st["td_muted"]),
                    ]
                )
            bloc_lot.append(_tableau_bordure(entetes, lignes, largeurs))

        if item.get("observation"):
            bloc_lot.append(Spacer(1, 2))
            bloc_lot.append(
                Paragraph(
                    _esc(f"Observations sur la tâche du jour : {item['observation']}"),
                    st["td_muted"],
                )
            )
        story.append(KeepTogether(bloc_lot))
        story.append(Spacer(1, 5))

    return story


def _section_materiaux(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    mats = doc_data.get("materiaux") or []
    if not mats:
        return [_bandeau_vide("Aucun matériau suivi ce jour.", st)]
    entetes = [
        Paragraph("Matériau", st["th"]),
        Paragraph("Unité", st["th"]),
        Paragraph("Livré", st["th_num"]),
        Paragraph("Utilisé", st["th_num"]),
        Paragraph("Solde du jour", st["th_num"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.42,
        _LARGEUR_UTILE * 0.13,
        _LARGEUR_UTILE * 0.15,
        _LARGEUR_UTILE * 0.15,
        _LARGEUR_UTILE * 0.15,
    ]
    lignes = []
    for m in mats:
        livre = float(m.get("livre") or 0)
        utilise = float(m.get("utilise") or 0)
        solde = livre - utilise
        lignes.append(
            [
                Paragraph(_esc(m.get("designation") or "—"), st["td_bold"]),
                Paragraph(_esc(m.get("unite") or "—"), st["td_muted"]),
                Paragraph(_esc(_fmt_nombre(livre)), st["td_num"]),
                Paragraph(_esc(_fmt_nombre(utilise)), st["td_num"]),
                Paragraph(_esc(_fmt_nombre(solde)), st["td_num_bold"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_livraisons(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    livs = doc_data.get("livraisons") or []
    if not livs:
        return [_bandeau_vide("Aucune livraison reçue ce jour.", st)]
    entetes = [
        Paragraph("Fournisseur", st["th"]),
        Paragraph("Désignation", st["th"]),
        Paragraph("Quantité", st["th_num"]),
        Paragraph("N° bon", st["th"]),
        Paragraph("Heure", st["th"]),
        Paragraph("Conformité", st["th"]),
        Paragraph("Observations", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.16,
        _LARGEUR_UTILE * 0.22,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.12,
        _LARGEUR_UTILE * 0.08,
        _LARGEUR_UTILE * 0.13,
        _LARGEUR_UTILE * 0.18,
    ]
    lignes = []
    for liv in livs:
        q = liv.get("quantite")
        u = liv.get("unite") or ""
        q_txt = f"{_fmt_nombre(q)} {u}".strip() if q is not None else "—"
        conf_code = liv.get("conformite") or ""
        conf_lib, conf_ton = _CONFORMITES.get(conf_code, ("—", "neutre"))
        conf_cell = (
            _pill(conf_lib, conf_ton, st, largeur=60)
            if conf_code
            else Paragraph("—", st["td_muted"])
        )
        lignes.append(
            [
                Paragraph(_esc(liv.get("fournisseur") or "—"), st["td_bold"]),
                Paragraph(_esc(liv.get("designation") or "—"), st["td"]),
                Paragraph(_esc(q_txt), st["td_num"]),
                Paragraph(_esc(liv.get("bon_livraison") or "—"), st["td_muted"]),
                Paragraph(_esc(liv.get("heure") or "—"), st["td_muted"]),
                conf_cell,
                Paragraph(_esc(liv.get("observation") or "—"), st["td_muted"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_besoins(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    besoins = doc_data.get("besoins") or []
    entetes = [
        Paragraph("Nature", st["th"]),
        Paragraph("Matériau", st["th"]),
        Paragraph("Quantité", st["th_num"]),
        Paragraph("Observations", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.20,
        _LARGEUR_UTILE * 0.30,
        _LARGEUR_UTILE * 0.16,
        _LARGEUR_UTILE * 0.34,
    ]
    lignes = []
    for b in besoins:
        nat_code = b.get("nature") or ""
        nat_lib, nat_ton = _NATURES_BESOIN.get(nat_code, (nat_code or "—", "neutre"))
        q = b.get("quantite")
        u = b.get("unite") or ""
        q_txt = f"{_fmt_nombre(q)} {u}".strip() if q is not None else "—"
        lignes.append(
            [
                _pill(nat_lib, nat_ton, st, largeur=86),
                Paragraph(_esc(b.get("designation") or "—"), st["td_bold"]),
                Paragraph(_esc(q_txt), st["td_num"]),
                Paragraph(_esc(b.get("observation") or "—"), st["td_muted"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_equipements(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    equips = doc_data.get("equipements") or []
    if not equips:
        return [_bandeau_vide("Aucun équipement en service ce jour.", st)]
    entetes = [
        Paragraph("Équipement", st["th"]),
        Paragraph("Propriété", st["th"]),
        Paragraph("Utilisation", st["th"]),
        Paragraph("Opérateur", st["th"]),
        Paragraph("État", st["th"]),
        Paragraph("Observations", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.23,
        _LARGEUR_UTILE * 0.12,
        _LARGEUR_UTILE * 0.18,
        _LARGEUR_UTILE * 0.15,
        _LARGEUR_UTILE * 0.13,
        _LARGEUR_UTILE * 0.19,
    ]
    lignes = []
    for eq in equips:
        des = eq.get("designation") or "—"
        if eq.get("reference"):
            des = f"{des} ({eq['reference']})"
        prop = _PROPRIETES.get(eq.get("propriete") or "", "—")
        util_parts = []
        if eq.get("heures_utilisation") is not None:
            util_parts.append(f"{_fmt_nombre(eq['heures_utilisation'], decimales=1)} h")
        if eq.get("usage"):
            util_parts.append(eq["usage"])
        if eq.get("duree_arret"):
            util_parts.append(f"Arrêt {_fmt_nombre(eq['duree_arret'], decimales=1)} h")
        etat_code = eq.get("etat") or ""
        etat_lib, etat_ton = _ETATS_EQUIPEMENT.get(etat_code, ("—", "neutre"))
        etat_cell = (
            _pill(etat_lib, etat_ton, st, largeur=58)
            if etat_code
            else Paragraph("—", st["td_muted"])
        )
        lignes.append(
            [
                Paragraph(_esc(des), st["td_bold"]),
                Paragraph(_esc(prop), st["td_muted"]),
                Paragraph(_esc(" · ".join(util_parts) or "—"), st["td"]),
                Paragraph(_esc(eq.get("operateur") or "—"), st["td"]),
                etat_cell,
                Paragraph(_esc(eq.get("observation") or "—"), st["td_muted"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_incidents(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    incidents = doc_data.get("incidents") or []
    if not incidents:
        return [_bandeau_vide("Aucun événement signalé ce jour.", st)]
    entetes = [
        Paragraph("N°", st["th"]),
        Paragraph("Nature", st["th"]),
        Paragraph("Description", st["th"]),
        Paragraph("Gravité", st["th"]),
        Paragraph("Décidé par", st["th"]),
        Paragraph("Action entreprise", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.09,
        _LARGEUR_UTILE * 0.18,
        _LARGEUR_UTILE * 0.27,
        _LARGEUR_UTILE * 0.12,
        _LARGEUR_UTILE * 0.14,
        _LARGEUR_UTILE * 0.20,
    ]
    lignes = []
    for inc in incidents:
        nat = _NATURES_INCIDENT.get(inc.get("nature") or "", inc.get("nature") or "—")
        grav_code = inc.get("gravite") or ""
        grav_lib, grav_ton = _GRAVITES.get(grav_code, ("—", "neutre"))
        grav_cell = (
            _pill(grav_lib, grav_ton, st, largeur=56)
            if grav_code
            else Paragraph("—", st["td_muted"])
        )
        dec = _DECIDEURS.get(inc.get("decide_par") or "", inc.get("decide_par") or "—")
        lignes.append(
            [
                Paragraph(_esc(inc.get("numero") or "—"), st["td_bold"]),
                Paragraph(_esc(nat), st["td"]),
                Paragraph(_esc(inc.get("description") or "—"), st["td"]),
                grav_cell,
                Paragraph(_esc(dec), st["td_muted"]),
                Paragraph(
                    _esc(inc.get("action") or inc.get("action_entreprise") or "—"), st["td_muted"]
                ),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_blocages(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    blocages = doc_data.get("blocages") or []
    if not blocages:
        return [_bandeau_vide("Aucun blocage signalé ce jour — chantier opérationnel.", st)]
    entetes = [
        Paragraph("N°", st["th"]),
        Paragraph("Nature", st["th"]),
        Paragraph("Blocage et périmètre", st["th"]),
        Paragraph("Sévérité", st["th"]),
        Paragraph("Impact", st["th"]),
        Paragraph("Escalade", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.09,
        _LARGEUR_UTILE * 0.15,
        _LARGEUR_UTILE * 0.30,
        _LARGEUR_UTILE * 0.13,
        _LARGEUR_UTILE * 0.19,
        _LARGEUR_UTILE * 0.14,
    ]
    lignes = []
    for b in blocages:
        nat = _NATURES_BLOCAGE.get(b.get("nature") or "", b.get("nature") or "—")
        titre = b.get("titre") or ""
        desc = b.get("description") or ""
        perim = b.get("element_libelle")
        bloc_txt = " — ".join(p for p in (titre, desc, perim) if p) or "—"
        niv_code = b.get("niveau") or ""
        niv_lib, niv_ton = _NIVEAUX_BLOCAGE.get(niv_code, (niv_code or "—", "neutre"))
        esc_code = b.get("escalade") or ""
        esc_txt = _ROLES_CIRCUIT.get(esc_code, esc_code) if esc_code else "—"
        lignes.append(
            [
                Paragraph(_esc(b.get("numero") or "—"), st["td_bold"]),
                Paragraph(_esc(nat), st["td"]),
                Paragraph(_esc(bloc_txt), st["td"]),
                _pill(niv_lib, niv_ton, st, largeur=58),
                Paragraph(_esc(b.get("impact") or "—"), st["td_muted"]),
                Paragraph(_esc(esc_txt), st["td_muted"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_photos(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    photos = doc_data.get("photos") or []
    if not photos:
        return []
    total = len(photos)
    gap = 6
    card_w = (_LARGEUR_UTILE - gap) / 2
    img_max_w = card_w - 14
    img_max_h = 46 * mm

    cards: list[Table] = []
    for idx, ph in enumerate(photos, start=1):
        img = _decoder_photo(ph.get("url") or ph.get("fichier") or "", img_max_w, img_max_h)
        titre = f"Photo {idx}/{total}"
        if ph.get("element_libelle"):
            titre = f"{titre} · {ph['element_libelle']}"
        legende = ph.get("legende") or "Sans légende"
        heure = ph.get("heure") or "—"
        lat, lon = ph.get("latitude"), ph.get("longitude")
        if lat is not None and lon is not None:
            meta = f"{heure} · {lat:.4f}° N, {lon:.4f}° · GPS confirmé"
        else:
            meta = f"{heure} · position non relevée"

        rows: list[list[Any]] = []
        if img is not None:
            rows.append([img])
        rows.append([Paragraph(_esc(titre), st["photo_titre"])])
        rows.append([Paragraph(_esc(legende), st["photo_legende"])])
        rows.append([Paragraph(_esc(meta), st["photo_meta"])])

        card = Table(rows, colWidths=[card_w])
        card.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, C_N200),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                    ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("ROUNDEDCORNERS", [4, 4, 4, 4]),
                ]
            )
        )
        cards.append(card)

    story: list[Any] = []
    for i in range(0, len(cards), 2):
        gauche = cards[i]
        droite = cards[i + 1] if i + 1 < len(cards) else ""
        row = Table([[gauche, "", droite]], colWidths=[card_w, gap, card_w])
        row.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(KeepTogether([row, Spacer(1, 5)]))
    return story


def _section_documents(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    pieces = doc_data.get("pieces_jointes") or []
    entetes = [
        Paragraph("Document", st["th"]),
        Paragraph("Type", st["th"]),
        Paragraph("Taille", st["th_num"]),
    ]
    largeurs = [_LARGEUR_UTILE * 0.65, _LARGEUR_UTILE * 0.17, _LARGEUR_UTILE * 0.18]
    lignes = []
    for pj in pieces:
        fmt = _FORMATS_PJ.get(pj.get("type_mime") or "", "Autre")
        ko = round(float(pj.get("taille") or 0) / 1024)
        lignes.append(
            [
                Paragraph(_esc(pj.get("nom") or "Document"), st["td_bold"]),
                Paragraph(_esc(fmt), st["td_muted"]),
                Paragraph(_esc(f"{ko} Ko"), st["td_num"]),
            ]
        )
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_previsions(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    prevs = doc_data.get("previsions") or []
    if not prevs:
        return [_bandeau_vide("Aucune prévision renseignée.", st)]
    entetes = [
        Paragraph("Activité prévue", st["th"]),
        Paragraph("Équipe affectée", st["th"]),
        Paragraph("Objectif", st["th"]),
        Paragraph("Ressources / prérequis", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.25,
        _LARGEUR_UTILE * 0.20,
        _LARGEUR_UTILE * 0.30,
        _LARGEUR_UTILE * 0.25,
    ]
    lignes = [
        [
            Paragraph(_esc(p.get("activite") or "—"), st["td_bold"]),
            Paragraph(_esc(p.get("equipe") or "—"), st["td"]),
            Paragraph(_esc(p.get("objectif") or "—"), st["td"]),
            Paragraph(_esc(p.get("prerequis") or "—"), st["td_muted"]),
        ]
        for p in prevs
    ]
    return [_tableau_bordure(entetes, lignes, largeurs)]


def _section_note(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    note = (doc_data.get("note_redacteur") or "").strip()
    auteur = doc_data["chantier"].get("redacteur_nom") or "—"
    quand = _fmt_horodatage(doc_data.get("soumis_le") or doc_data.get("enregistre_le"))
    tbl = Table(
        [
            [Paragraph(_esc(note or "Aucune note."), st["note_quote"])],
            [Paragraph(_esc(f"{auteur} · {quand}"), st["note_auteur"])],
        ],
        colWidths=[_LARGEUR_UTILE],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), C_PRIMAIRE_50),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, C_PRIMAIRE),
                ("BOX", (0, 0), (-1, -1), 0.5, C_PRIMAIRE_200),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
            ]
        )
    )
    return [tbl]


def _section_circuit(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    circuit = doc_data.get("circuit") or []
    if not circuit:
        return []
    gap = 6
    card_w = (_LARGEUR_UTILE - 2 * gap) / 3
    cartes: list[Table] = []

    for etape in circuit[:3]:
        role = _ROLES_CIRCUIT.get(etape.get("role") or "", etape.get("role") or "")
        etat_code = etape.get("etat") or "A_VENIR"
        etat_lib, etat_ton = _ETATS_CIRCUIT.get(etat_code, (etat_code, "neutre"))
        signataire = etape.get("signataire_nom") or "—"
        if etape.get("signe_le"):
            date_txt = f"Signé le : {_fmt_horodatage(etape['signe_le'])}"
        elif etat_code == "EN_ATTENTE" and etape.get("echeance"):
            date_txt = f"Échéance : {_fmt_horodatage(etape['echeance'])}"
        else:
            date_txt = "Signature attendue"

        lignes: list[list[Any]] = [
            [
                Paragraph(_esc(role), st["sig_role"]),
                _pill(etat_lib, etat_ton, st, largeur=54),
            ],
            [Paragraph(_esc(signataire), st["sig_nom"]), ""],
            [Paragraph(_esc(date_txt), st["sig_meta"]), ""],
        ]
        if etape.get("commentaire"):
            lignes.append([Paragraph(_esc(f"« {etape['commentaire']} »"), st["sig_meta"]), ""])

        _, bg_ton, brd_ton = TINT_TONS.get(etat_ton, TINT_TONS["neutre"])
        fond_carte = C_N50 if etat_code == "A_VENIR" else colors.white
        bord_carte = C_N200 if etat_code == "A_VENIR" else brd_ton

        carte = Table(lignes, colWidths=[card_w - 64, 64])
        cmds: list[Any] = [
            ("SPAN", (0, 1), (1, 1)),
            ("SPAN", (0, 2), (1, 2)),
            ("BOX", (0, 0), (-1, -1), 0.7, bord_carte),
            ("BACKGROUND", (0, 0), (-1, -1), fond_carte),
            ("BACKGROUND", (0, 0), (-1, 0), bg_ton if etat_code != "A_VENIR" else C_N100),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, bord_carte),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ("ROUNDEDCORNERS", [4, 4, 4, 4]),
        ]
        if etape.get("commentaire"):
            cmds.append(("SPAN", (0, 3), (1, 3)))
        carte.setStyle(TableStyle(cmds))
        cartes.append(carte)

    while len(cartes) < 3:
        cartes.append("")  # type: ignore[arg-type]

    row = Table(
        [[cartes[0], "", cartes[1], "", cartes[2]]],
        colWidths=[card_w, gap, card_w, gap, card_w],
    )
    row.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return [row]


# ---------------------------------------------------------------------------
# Repli si le rapport n'a pas d'enregistrement `JournalChantier` complet
# ---------------------------------------------------------------------------


def _projection_repli_rapport(rapport) -> dict[str, Any]:
    statut_map = {
        "BROUILLON": "NON_SOUMIS",
        "SOUMIS": "SOUMIS",
        "VALIDE_CT": "VALIDE",
        "APPROUVE": "APPROUVE",
        "REJETE": "REJETE",
    }
    statut = statut_map.get(rapport.statut, "SOUMIS")
    auteur_nom = sel_journal.nom(rapport.auteur)
    val_nom = sel_journal.nom(rapport.valide_par) if rapport.valide_par else ""
    effectifs = []
    if rapport.effectif_regie:
        effectifs.append(
            {
                "categorie": "Régie interne",
                "prevus": rapport.effectif_regie,
                "presents": rapport.effectif_regie,
                "heures": None,
                "observation": "",
            }
        )
    if rapport.effectif_tacherons:
        effectifs.append(
            {
                "categorie": "Tâcherons / sous-traitants",
                "prevus": rapport.effectif_tacherons,
                "presents": rapport.effectif_tacherons,
                "heures": None,
                "observation": "",
            }
        )

    etat_val = (
        "SIGNE"
        if statut in ("VALIDE", "APPROUVE")
        else (
            "REJETE" if statut == "REJETE" else ("EN_ATTENTE" if statut == "SOUMIS" else "A_VENIR")
        )
    )
    etat_app = (
        "SIGNE" if statut == "APPROUVE" else ("EN_ATTENTE" if statut == "VALIDE" else "A_VENIR")
    )

    return {
        "id": str(rapport.id),
        "reference": f"RPT-{rapport.date_rapport.strftime('%Y%m%d')}",
        "date": rapport.date_rapport.isoformat(),
        "chantier": {
            "projet_id": str(rapport.projet_id),
            "projet_nom": getattr(rapport.projet, "nom", "Chantier"),
            "projet_reference": getattr(rapport.projet, "reference", ""),
            "redacteur_nom": auteur_nom,
            "redacteur_id": str(rapport.auteur_id) if rapport.auteur_id else None,
        },
        "lots": [],
        "statut": statut,
        "effectif_present": rapport.effectif_present,
        "effectif_prevu": rapport.effectif_present,
        "avancement": None,
        "avancement_theorique": None,
        "nb_incidents": 0,
        "nb_blocages": rapport.blocages_critiques or 0,
        "nb_photos": 0,
        "soumis_le": rapport.soumis_le.isoformat() if rapport.soumis_le else None,
        "note_redacteur": rapport.observations or "",
        "circuit": [
            {
                "role": "REDACTION",
                "signataire_nom": auteur_nom,
                "etat": "SIGNE" if rapport.soumis_le else "EN_ATTENTE",
                "signe_le": rapport.soumis_le.isoformat() if rapport.soumis_le else None,
                "echeance": None,
                "commentaire": None,
            },
            {
                "role": "VALIDATION",
                "signataire_nom": val_nom or "Validateur travaux",
                "etat": etat_val,
                "signe_le": rapport.valide_le.isoformat() if rapport.valide_le else None,
                "echeance": None,
                "commentaire": None,
            },
            {
                "role": "APPROBATION",
                "signataire_nom": val_nom or "Approbateur projet",
                "etat": etat_app,
                "signe_le": rapport.valide_le.isoformat()
                if statut == "APPROUVE" and rapport.valide_le
                else None,
                "echeance": None,
                "commentaire": rapport.commentaire_validation or None,
            },
        ],
        "localisation": ", ".join(
            filter(
                None,
                [
                    getattr(rapport.projet, "ville", ""),
                    getattr(rapport.projet, "quartier", ""),
                ],
            )
        ),
        "validateurs_nom": val_nom,
        "approbateurs_nom": val_nom,
        "heure_debut": "",
        "heure_fin": "",
        "arret": None,
        "meteo": {"matin": rapport.meteo, "apres_midi": rapport.meteo, "conditions": ""},
        "effectifs": effectifs,
        "equipes": [],
        "travaux": [],
        "materiaux": [],
        "livraisons": [],
        "besoins": [],
        "equipements": [],
        "incidents": [],
        "blocages": [],
        "photos": [],
        "pieces_jointes": [],
        "previsions": [],
        "enregistre_le": rapport.cree_le.isoformat() if getattr(rapport, "cree_le", None) else None,
    }


# ---------------------------------------------------------------------------
# Pied de page paginé ("Page X/Y" + mentions ParametresDocuments)
# ---------------------------------------------------------------------------


def _fabrique_canvas(pied_lignes: list[str], reference_doc: str):
    class _CanvasJournal(canvas.Canvas):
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
            y_ligne = _MARGE_BAS - 4 * mm
            self.setStrokeColor(C_N200)
            self.setLineWidth(0.5)
            self.line(_MARGE_H, y_ligne + 3 * mm, A4[0] - _MARGE_H, y_ligne + 3 * mm)

            self.setFont("Helvetica", 7)
            self.setFillColor(C_N500)
            gauche = " · ".join(_propre(ligne) for ligne in pied_lignes[:2] if ligne)
            if not gauche:
                gauche = _propre(f"Document généré le {_fmt_horodatage(timezone.now())}")
            self.drawString(_MARGE_H, y_ligne - 1 * mm, gauche[:95])

            droite = _propre(
                f"{reference_doc} · Page {page}/{total}"
                if reference_doc
                else f"Page {page}/{total}"
            )
            self.drawRightString(A4[0] - _MARGE_H, y_ligne - 1 * mm, droite)
            self.restoreState()

    return _CanvasJournal


# ---------------------------------------------------------------------------
# Point d'entrée public
# ---------------------------------------------------------------------------


def generer_pdf_journal_chantier(rapport, journal=None) -> bytes:
    """Génère le PDF haute fidélité du journal de chantier quotidien."""
    if journal is None:
        journal = getattr(rapport, "journal_chantier", None)
    doc_data = (
        sel_journal.document(journal) if journal is not None else _projection_repli_rapport(rapport)
    )
    entreprise = getattr(rapport, "entreprise", None) or getattr(
        getattr(rapport, "projet", None), "entreprise", None
    )
    resolu = svc_docs.resoudre_documents(ParametresDocuments.courant(), entreprise)
    pied_lignes = resolu.get("pied", {}).get("lignes") or []

    st = _styles()
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=_MARGE_H,
        rightMargin=_MARGE_H,
        topMargin=_MARGE_HAUT,
        bottomMargin=_MARGE_BAS,
        title=_propre(f"{doc_data['chantier']['projet_nom']} — {doc_data['date']}"),
    )

    story: list[Any] = [
        _entete_document(doc_data, entreprise, st),
        Spacer(1, 6),
    ]
    if doc_data.get("arret"):
        story.append(_banniere_arret(doc_data["arret"], st))
        story.append(Spacer(1, 6))

    numero = 1

    def ajouter_section(titre: str, contenu: list[Any]):
        nonlocal numero
        if not contenu:
            return
        story.append(KeepTogether([_section_header(numero, titre, st), Spacer(1, 4), contenu[0]]))
        story.extend(contenu[1:])
        story.append(Spacer(1, 6))
        numero += 1

    # 1. Identification et chiffres du jour
    ajouter_section(
        "Identification et chiffres du jour",
        [_grille_identification(doc_data, st), Spacer(1, 5), _grille_kpi(doc_data, st)],
    )
    # 2. Météo
    ajouter_section("Conditions météorologiques et de travail", _section_meteo(doc_data, st))
    # 3. Équipes / Effectifs
    titre_eff = (
        "Pointage nominatif des équipes" if doc_data.get("equipes") else "Effectifs présents"
    )
    ajouter_section(titre_eff, _section_equipes(doc_data, st))
    # 4. Avancement des travaux
    ajouter_section("Avancement des travaux par tâche du jour", _section_travaux(doc_data, st))
    # 5. Matériaux
    ajouter_section("Matériaux et consommables suivis", _section_materiaux(doc_data, st))
    # 6. Livraisons
    ajouter_section("Livraisons reçues ce jour", _section_livraisons(doc_data, st))
    # 7. Besoins urgents (si présents)
    if doc_data.get("besoins"):
        ajouter_section("Ruptures de stock et besoins urgents", _section_besoins(doc_data, st))
    # 8. Équipements
    ajouter_section("Équipements et engins en service", _section_equipements(doc_data, st))
    # 9. Événements / Incidents
    ajouter_section("Événements et non-conformités", _section_incidents(doc_data, st))
    # 10. Blocages
    ajouter_section("Blocages signalés", _section_blocages(doc_data, st))
    # 11. Photos géolocalisées (si présentes)
    if doc_data.get("photos"):
        ajouter_section("Photos géolocalisées", _section_photos(doc_data, st))
    # 12. Documents joints (si présents)
    if doc_data.get("pieces_jointes"):
        ajouter_section("Documents joints", _section_documents(doc_data, st))
    # 13. Prévisions
    if doc_data.get("previsions"):
        ajouter_section(
            "Actions prévues pour le prochain jour ouvré", _section_previsions(doc_data, st)
        )
    # 14. Note du rédacteur
    ajouter_section("Points d'attention du rédacteur", _section_note(doc_data, st))
    # 15. Circuit de signatures
    ajouter_section(
        "Circuit de signatures — Rédaction -> Validation -> Approbation",
        _section_circuit(doc_data, st),
    )

    doc.build(story, canvasmaker=_fabrique_canvas(pied_lignes, doc_data.get("reference") or ""))
    return buf.getvalue()
