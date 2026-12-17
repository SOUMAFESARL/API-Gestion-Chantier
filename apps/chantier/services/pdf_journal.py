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
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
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
from apps.entreprises.selectors import entreprise_courante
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

_COULEUR_PRIMAIRE_DEFAUT = "#F97316"
_CONTRASTE_MIN_WCAG_AA = 4.5
_ARDOISE_SECOURS_H = 197
_ARDOISE_SECOURS_S = 14


def _hex_vers_rgb(valeur: str | None) -> tuple[int, int, int] | None:
    if not valeur:
        return None
    propre = valeur.strip().lstrip("#")
    if len(propre) == 3:
        try:
            return (
                int(propre[0] * 2, 16),
                int(propre[1] * 2, 16),
                int(propre[2] * 2, 16),
            )
        except ValueError:
            return None
    if len(propre) == 6:
        try:
            return (
                int(propre[0:2], 16),
                int(propre[2:4], 16),
                int(propre[4:6], 16),
            )
        except ValueError:
            return None
    return None


def _rgb_vers_hex(r: float, g: float, b: float) -> str:
    def _borner(v: float) -> int:
        return max(0, min(255, round(v)))

    return f"#{_borner(r):02X}{_borner(g):02X}{_borner(b):02X}"


def _rgb_vers_hsl(r: int, g: int, b: int) -> tuple[int, int, int]:
    r_n = r / 255.0
    g_n = g / 255.0
    b_n = b / 255.0
    vmax = max(r_n, g_n, b_n)
    vmin = min(r_n, g_n, b_n)
    delta = vmax - vmin
    h = 0.0
    s = 0.0
    lum = (vmax + vmin) / 2.0

    if delta != 0:
        s = delta / (2.0 - vmax - vmin) if lum > 0.5 else delta / (vmax + vmin)
        if vmax == r_n:
            h = ((g_n - b_n) / delta + (6.0 if g_n < b_n else 0.0)) / 6.0
        elif vmax == g_n:
            h = ((b_n - r_n) / delta + 2.0) / 6.0
        else:
            h = ((r_n - g_n) / delta + 4.0) / 6.0

    return round(h * 360), round(s * 100), round(lum * 100)


def _hsl_vers_rgb(h: int, s: int, lum: int) -> tuple[int, int, int]:
    h_n = ((h % 360) + 360) % 360 / 360.0
    s_n = max(0, min(100, s)) / 100.0
    l_n = max(0, min(100, lum)) / 100.0

    if s_n == 0:
        v = round(l_n * 255)
        return v, v, v

    def _hue2rgb(p: float, q: float, t: float) -> float:
        if t < 0:
            t += 1.0
        if t > 1:
            t -= 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    q = l_n * (1.0 + s_n) if l_n < 0.5 else l_n + s_n - l_n * s_n
    p = 2.0 * l_n - q
    return (
        round(_hue2rgb(p, q, h_n + 1.0 / 3.0) * 255),
        round(_hue2rgb(p, q, h_n) * 255),
        round(_hue2rgb(p, q, h_n - 1.0 / 3.0) * 255),
    )


def _luminance_relative(r: int, g: int, b: int) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _ratio_contraste(rgb_a: tuple[int, int, int], rgb_b: tuple[int, int, int]) -> float:
    lum_a = _luminance_relative(*rgb_a)
    lum_b = _luminance_relative(*rgb_b)
    return (max(lum_a, lum_b) + 0.05) / (min(lum_a, lum_b) + 0.05)


def _ajuster_luminosite_wcag_aa(
    h: int, s: int, l_initial: int
) -> tuple[tuple[int, int, int], int]:
    teinte = h
    saturation = s
    lum = min(l_initial, 50)
    if saturation < 5 and l_initial > 85:
        teinte = _ARDOISE_SECOURS_H
        saturation = _ARDOISE_SECOURS_S
        lum = 28

    candidat = _hsl_vers_rgb(teinte, saturation, lum)
    while lum > 8 and _ratio_contraste(candidat, (255, 255, 255)) < _CONTRASTE_MIN_WCAG_AA:
        lum -= 1
        candidat = _hsl_vers_rgb(teinte, saturation, lum)
    return candidat, lum


def _palette_primaire(hex_base: str | None) -> dict[str, Any]:
    """Calcule l'échelle 50→900 WCAG AA à partir de `entreprise.couleur_primaire`."""
    rgb = _hex_vers_rgb(hex_base) or _hex_vers_rgb(_COULEUR_PRIMAIRE_DEFAUT)
    assert rgb is not None
    h, s, lum = _rgb_vers_hsl(*rgb)
    rgb_500, l500 = _ajuster_luminosite_wcag_aa(h, s, lum)
    s_eff = _ARDOISE_SECOURS_S if (s < 5 and lum > 85) else s
    h_eff = _ARDOISE_SECOURS_H if (s < 5 and lum > 85) else h

    rgb_50 = _hsl_vers_rgb(h_eff, min(s_eff, 55), 97)
    rgb_100 = _hsl_vers_rgb(h_eff, max(s_eff - 20, 18), 92)
    rgb_200 = _hsl_vers_rgb(h_eff, max(s_eff - 12, 20), 83)
    rgb_600 = _hsl_vers_rgb(h_eff, s_eff, max(l500 - 6, 14))
    rgb_700 = _hsl_vers_rgb(h_eff, s_eff, max(l500 - 11, 10))
    rgb_900 = _hsl_vers_rgb(h_eff, s_eff, max(l500 - 21, 6))

    return {
        "50": colors.HexColor(_rgb_vers_hex(*rgb_50)),
        "100": colors.HexColor(_rgb_vers_hex(*rgb_100)),
        "200": colors.HexColor(_rgb_vers_hex(*rgb_200)),
        "500": colors.HexColor(_rgb_vers_hex(*rgb_500)),
        "600": colors.HexColor(_rgb_vers_hex(*rgb_600)),
        "700": colors.HexColor(_rgb_vers_hex(*rgb_700)),
        "900": colors.HexColor(_rgb_vers_hex(*rgb_900)),
        "rgb_50": rgb_50,
    }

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
    "VALIDE": ("Validé", "primaire"),
    "APPROUVE": ("Approuvé", "positif"),
    "REJETE": ("Rejeté", "danger"),
}

_ETATS_CIRCUIT = {
    "SIGNE": ("Signé", "positif"),
    "EN_ATTENTE": ("En attente", "primaire"),
    "A_VENIR": ("À venir", "neutre"),
    "REJETE": ("Rejeté", "danger"),
}

_ROLES_CIRCUIT = {
    "REDACTION": "Rédaction",
    "VALIDATION": "Validation",
    "APPROBATION": "Approbation",
}

_POSTES = {
    "JOURNEE": "Journée standard",
    "MATIN": "Poste Matin",
    "SOIR": "Poste Soir",
    "NUIT": "Poste Nuit",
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
    "CLIENT": "Maître d'ouvrage",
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


def _couleurs_ton(ton: str, palette: dict[str, Any] | None = None):
    if ton == "primaire" and palette is not None:
        return (palette["700"], palette["50"], palette["200"])
    if ton == "primaire":
        return (C_PRIMAIRE_700, C_PRIMAIRE_50, C_PRIMAIRE_200)
    return TINT_TONS.get(ton, TINT_TONS["neutre"])


def _styles(palette: dict[str, Any]) -> dict[str, ParagraphStyle]:
    return {
        "etp_nom": ParagraphStyle(
            "etp_nom",
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=13,
            textColor=C_N900,
        ),
        "etp_mention": ParagraphStyle(
            "etp_mention",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.5,
            textColor=C_N600,
        ),
        "doc_type": ParagraphStyle(
            "doc_type",
            fontName="Helvetica-Bold",
            fontSize=16.5,
            leading=20,
            textColor=palette["900"],
        ),
        "doc_titre": ParagraphStyle(
            "doc_titre",
            fontName="Helvetica-Bold",
            fontSize=11.5,
            leading=14.5,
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
            fontSize=7.5,
            leading=9.5,
            alignment=0,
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
            textColor=palette["700"],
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
        "td_mono": ParagraphStyle(
            "td_mono",
            fontName="Courier",
            fontSize=7.2,
            leading=9.4,
            textColor=C_N700,
        ),
        "td_err": ParagraphStyle(
            "td_err",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.8,
            textColor=TINT_TONS["danger"][0],
        ),
        "td_warn": ParagraphStyle(
            "td_warn",
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.8,
            textColor=TINT_TONS["avertissement"][0],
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
            fontName="Helvetica",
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


def _pill(
    texte: str,
    ton: str,
    st: dict[str, ParagraphStyle],
    *,
    palette: dict[str, Any] | None = None,
    align: int = 0,
    largeur: float | None = None,
) -> Paragraph:
    """Badge texte coloré sans fond ni bordure, conforme à la charte §7.7."""
    _ = largeur
    fg, _bg, _brd = _couleurs_ton(ton, palette)
    style = ParagraphStyle(
        f"pill_{ton}_{align}",
        parent=st["badge"],
        alignment=align,
        textColor=fg,
    )
    return Paragraph(_esc(texte), style)


def _section_header(
    numero: int, titre: str, st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> Table:
    badge = Table([[Paragraph(str(numero), st["sec_num"])]], colWidths=[16], rowHeights=[15])
    badge.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), palette["50"]),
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


def _charger_logo_entreprise(
    entreprise, palette: dict[str, Any] | None = None
) -> RLImage | None:
    if not entreprise:
        return None
    _ = palette
    fond_rgb = (255, 255, 255)
    candidats = (
        getattr(entreprise, "logo_original", None),
        getattr(entreprise, "logo", None),
        getattr(entreprise, "logo_1x", None),
    )
    for champ in candidats:
        cle = champ.strip() if isinstance(champ, str) else (getattr(champ, "name", "") or "")
        if not cle:
            continue
        try:
            with default_storage.open(cle, "rb") as f:
                brut = f.read()
            im = Image.open(BytesIO(brut))
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
            # Convertir RGBA sur le fond du cartouche pour compatibilité optimale ReportLab
            if im.mode == "RGBA":
                fond = Image.new("RGB", im.size, fond_rgb)
                fond.paste(im, mask=im.split()[3])
                im = fond
            buf = BytesIO()
            im.save(buf, format="PNG")
            buf.seek(0)
            w, h = im.size
            if w <= 0 or h <= 0:
                continue
            max_w, max_h = 46 * mm, 13 * mm
            ratio = min(max_w / w, max_h / h)
            return RLImage(buf, width=w * ratio, height=h * ratio)
        except Exception:
            continue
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


def _entete_document(
    doc_data: dict[str, Any], entreprise, st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> Table:
    """En-tête pure d'entreprise (fond blanc) puis bloc titre proéminent."""
    parametres = ParametresDocuments.courant(entreprise)
    resolu = svc_docs.resoudre_documents(parametres, entreprise)
    lignes_entete = list(resolu.get("entete", {}).get("lignes") or [])
    logo_img = (
        _charger_logo_entreprise(entreprise, palette) if parametres.entete_afficher_logo else None
    )

    # Bande haute pure : grille 2 rangées (HAUT/BAS) × 3 colonnes (GAUCHE/CENTRE/DROITE).
    elements_entete = list(resolu.get("entete", {}).get("elements") or [])
    logo_place = resolu.get("entete", {}).get("logo_placement") or {
        "h": getattr(parametres, "entete_alignement", "GAUCHE") or "GAUCHE",
        "v": getattr(parametres, "entete_position_logo", "HAUT") or "HAUT",
    }

    nom_etp = ""
    if logo_img is None and entreprise is not None:
        nom_etp = (
            getattr(entreprise, "nom_commercial", "")
            or getattr(entreprise, "raison_sociale", "")
            or getattr(entreprise, "nom", "")
        ).strip()

    zones: dict[tuple[str, str], list[Any]] = {
        (v, h): [] for v in ("HAUT", "BAS") for h in ("GAUCHE", "CENTRE", "DROITE")
    }
    st_noms = {
        "GAUCHE": st["etp_nom"],
        "CENTRE": ParagraphStyle("etp_nom_c", parent=st["etp_nom"], alignment=TA_CENTER),
        "DROITE": ParagraphStyle("etp_nom_d", parent=st["etp_nom"], alignment=TA_RIGHT),
    }
    st_mentions = {
        "GAUCHE": st["etp_mention"],
        "CENTRE": ParagraphStyle("etp_mention_c", parent=st["etp_mention"], alignment=TA_CENTER),
        "DROITE": ParagraphStyle("etp_mention_d", parent=st["etp_mention"], alignment=TA_RIGHT),
    }

    logo_h = logo_place.get("h") or "GAUCHE"
    logo_v = logo_place.get("v") or "HAUT"
    if logo_img is not None:
        logo_img.hAlign = {"CENTRE": "CENTER", "DROITE": "RIGHT"}.get(logo_h, "LEFT")
        zones[(logo_v, logo_h)].append(logo_img)
    elif nom_etp:
        zones[(logo_v, logo_h)].append(Paragraph(_esc(nom_etp), st_noms.get(logo_h, st["etp_nom"])))
        elements_entete = [
            el
            for el in elements_entete
            if _propre(el.get("texte", "")).casefold() != _propre(nom_etp).casefold()
        ]

    for el in elements_entete:
        texte = (el.get("texte") or "").strip()
        if not texte:
            continue
        eh = el.get("h") or "GAUCHE"
        ev = el.get("v") or "HAUT"
        cell = zones[(ev, eh)]
        if cell:
            cell.append(Spacer(1, 1.5))
        cell.append(Paragraph(_esc(texte), st_mentions.get(eh, st["etp_mention"])))

    lignes_grille: list[list[Any]] = []
    for v in ("HAUT", "BAS"):
        row_cells = [zones[(v, "GAUCHE")], zones[(v, "CENTRE")], zones[(v, "DROITE")]]
        if any(row_cells):
            lignes_grille.append([c if c else "" for c in row_cells])

    gauche_elements: list[Any] = []
    if lignes_grille:
        larg_zone = (_LARGEUR_UTILE - 16) / 3.0
        grille_entete = Table(lignes_grille, colWidths=[larg_zone, larg_zone, larg_zone])
        grille_entete.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 1),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        gauche_elements = [grille_entete]

    # Bloc titre sous l'en-tête : intitulé du document en plus gros caractère puis objet & badges.
    chantier = doc_data["chantier"]
    jour_str = _fmt_date_courte(doc_data["date"])
    titre = f"{chantier['projet_nom']} — rapport du {jour_str}"
    sous_titre = "Rapport journalier officiel — soumis au circuit de validation sous 24 h"

    statut_code = doc_data.get("statut") or "NON_SOUMIS"
    statut_libelle, statut_ton = _SITUATIONS.get(statut_code, (statut_code, "neutre"))
    badges: list[Any] = [_pill(statut_libelle, statut_ton, st, palette=palette, align=2)]
    if doc_data.get("reference"):
        badges.append(Spacer(1, 2))
        badges.append(_pill(doc_data["reference"], "neutre", st, palette=palette, align=2))

    titre_bloc = Table(
        [
            [
                [
                    Paragraph(_esc("Journal de chantier quotidien"), st["doc_type"]),
                    Spacer(1, 2),
                    Paragraph(_esc(titre), st["doc_titre"]),
                    Spacer(1, 1.5),
                    Paragraph(_esc(sous_titre), st["doc_sous_titre"]),
                ],
                badges,
            ]
        ],
        colWidths=[_LARGEUR_UTILE - 144, 128],
    )
    titre_bloc.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ]
        )
    )

    if gauche_elements:
        cartouche = Table([[gauche_elements], [titre_bloc]], colWidths=[_LARGEUR_UTILE])
        cmds: list[Any] = [
            ("BACKGROUND", (0, 0), (0, 0), colors.white),
            ("BACKGROUND", (0, 1), (0, 1), palette["50"]),
            ("BOX", (0, 0), (-1, -1), 0.7, palette["200"]),
            ("LINEABOVE", (0, 1), (-1, 1), 0.6, C_N200),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (0, 0), 7),
            ("BOTTOMPADDING", (0, 0), (0, 0), 7),
            ("TOPPADDING", (0, 1), (0, 1), 9),
            ("BOTTOMPADDING", (0, 1), (0, 1), 8),
            ("ROUNDEDCORNERS", [4, 4, 4, 4]),
        ]
    else:
        cartouche = Table([[titre_bloc]], colWidths=[_LARGEUR_UTILE])
        cmds = [
            ("BACKGROUND", (0, 0), (-1, -1), palette["50"]),
            ("BOX", (0, 0), (-1, -1), 0.7, palette["200"]),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("ROUNDEDCORNERS", [4, 4, 4, 4]),
        ]
    cartouche.setStyle(TableStyle(cmds))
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
    lignes: list[tuple[str, str | Paragraph]], largeur: float, st: dict[str, ParagraphStyle]
) -> Table:
    rows = [
        [
            Paragraph(_esc(lib), st["kv_label"]),
            val if isinstance(val, Paragraph) else Paragraph(_esc(val or "—"), st["kv_val"]),
        ]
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


def _grille_identification(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> Table:
    chantier = doc_data["chantier"]
    lots = doc_data.get("lots") or []
    lots_txt = f"{len(lots)} tâche(s) du jour travaillée(s)" if lots else "Aucune tâche du jour"

    gauche: list[tuple[str, str | Paragraph]] = [
        ("Projet", chantier.get("projet_nom") or "—"),
        ("Référence projet", chantier.get("projet_reference") or "—"),
        ("Tâches du jour", lots_txt),
        ("N° de rapport", doc_data.get("reference") or "—"),
        ("Localisation", doc_data.get("localisation") or "—"),
    ]

    h_deb = doc_data.get("heure_debut") or ""
    h_fin = doc_data.get("heure_fin") or ""
    horaires = f"{h_deb} — {h_fin}" if h_deb and h_fin else "—"
    poste_code = doc_data.get("poste") or "JOURNEE"
    if poste_code != "JOURNEE":
        horaires = f"{horaires} ({_POSTES.get(poste_code, poste_code)})"
    statut_code = doc_data.get("statut") or "NON_SOUMIS"
    statut_lib, statut_ton = _SITUATIONS.get(statut_code, ("Non soumis", "neutre"))

    droite: list[tuple[str, str | Paragraph]] = [
        ("Rédaction", chantier.get("redacteur_nom") or "—"),
        ("Validation", doc_data.get("validateurs_nom") or "—"),
        ("Approbation", doc_data.get("approbateurs_nom") or "—"),
        ("Date du rapport", _fmt_date_longue(doc_data.get("date"))),
        ("Horaires", horaires),
        ("Statut", _pill(statut_lib, statut_ton, st, palette=palette)),
    ]
    if doc_data.get("soumis_le"):
        droite.append(("Soumis le", _fmt_horodatage(doc_data.get("soumis_le"))))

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


def _grille_kpi(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> Table:
    """Cadre synthétique unique (2 rangées de 4) aligné sur `BandeauChiffresDocument`."""
    av = doc_data.get("avancement")
    av_th = doc_data.get("avancement_theorique")
    if av is not None and av_th is not None:
        retard = round(av_th - av, 1)
        if retard >= 10:
            ton_av = "danger"
        elif retard > 0:
            ton_av = "avertissement"
        else:
            ton_av = "primaire"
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
        ton_eff = "neutre" if taux >= 85 else "danger"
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
    ton_liv = "avertissement" if nb_partielles > 0 else "neutre"
    det_liv = (
        f"dont {nb_partielles} partielle(s)"
        if nb_partielles > 0
        else ("toutes conformes" if livraisons else "aucune ce jour")
    )

    incidents = doc_data.get("incidents") or []
    nb_inc_sig = sum(1 for inc in incidents if inc.get("gravite") in ("SIGNIFICATIF", "GRAVE"))
    ton_inc = (
        "danger"
        if nb_inc_sig > 0
        else ("avertissement" if incidents else "neutre")
    )
    det_inc = (
        f"dont {nb_inc_sig} significatif(s)"
        if nb_inc_sig > 0
        else ("tous mineurs" if incidents else "aucun ce jour")
    )

    blocages = doc_data.get("blocages") or []
    ton_blc = "danger" if blocages else "neutre"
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

    w_col = _LARGEUR_UTILE / 4
    w_cols = [w_col, w_col, w_col, w_col]

    styles_val: dict[str, ParagraphStyle] = {
        ton: ParagraphStyle(
            f"kpi_v_{ton}",
            parent=st["kpi_val"],
            textColor=(
                palette["700"]
                if ton == "primaire"
                else (TINT_TONS[ton][0] if ton in ("danger", "avertissement") else C_N900)
            ),
        )
        for ton in ("neutre", "primaire", "avertissement", "danger")
    }

    def _cellule(item: tuple[str, str, str, str]) -> list[Any]:
        libelle, valeur, detail, ton = item
        style_v = styles_val.get(ton, styles_val["neutre"])
        return [
            Paragraph(_esc(libelle.upper()), st["kpi_label"]),
            Spacer(1, 1),
            Paragraph(_esc(valeur), style_v),
            Spacer(1, 1),
            Paragraph(_esc(detail), st["kpi_detail"]),
        ]

    lignes = [
        [_cellule(tuiles[i]) for i in range(4)],
        [_cellule(tuiles[i + 4]) for i in range(4)],
    ]
    style_cmds: list[Any] = [
        ("BOX", (0, 0), (-1, -1), 0.7, C_N200),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, C_N200),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROUNDEDCORNERS", [4, 4, 4, 4]),
    ]
    for rang, item in enumerate(tuiles):
        row = rang // 4
        col = rang % 4
        ton = item[3]
        fond = TINT_TONS[ton][1] if ton in ("danger", "avertissement") else colors.white
        style_cmds.append(("BACKGROUND", (col, row), (col, row), fond))

    grille = Table(lignes, colWidths=w_cols)
    grille.setStyle(TableStyle(style_cmds))
    return grille


def _tableau_bordure(
    entetes: list[Paragraph],
    lignes: list[list[Any]],
    largeurs: list[float],
    *,
    repeat_rows: int = 1,
    has_footer: bool = False,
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
    dernier_corps = len(data) - 1 if has_footer else len(data)
    for r_idx in range(1, dernier_corps):
        if r_idx % 2 == 0:
            cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), C_N50))
        if r_idx < dernier_corps - 1:
            cmds.append(("LINEBELOW", (0, r_idx), (-1, r_idx), 0.35, C_N100))
    if has_footer and len(data) > 1:
        cmds.append(("BACKGROUND", (0, -1), (-1, -1), C_N50))
        cmds.append(("LINEABOVE", (0, -1), (-1, -1), 0.7, C_N200))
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


def _section_meteo(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> list[Any]:
    meteo = doc_data.get("meteo") or {}
    poste = doc_data.get("poste") or "JOURNEE"
    matin = _METEOS.get(meteo.get("matin", ""), meteo.get("matin") or "—")
    aprem = _METEOS.get(meteo.get("apres_midi", ""), meteo.get("apres_midi") or "—")
    nuit = _METEOS.get(meteo.get("nuit", ""), meteo.get("nuit") or "—")
    cond_code = meteo.get("conditions") or ""
    cond_lib, cond_ton = _CONDITIONS.get(cond_code, (cond_code or "—", "neutre"))

    gap = 6
    cartes_specs = (
        [("Nuit", Paragraph(_esc(nuit), st["td_bold"]))]
        if poste == "NUIT" or meteo.get("nuit")
        else [
            ("Matin", Paragraph(_esc(matin), st["td_bold"])),
            ("Après-midi", Paragraph(_esc(aprem), st["td_bold"])),
        ]
    )
    cond_val = (
        _pill(cond_lib, cond_ton, st, palette=palette)
        if cond_code
        else Paragraph("—", st["td_bold"])
    )
    cartes_specs.append(("Conditions de travail", cond_val))
    nb = len(cartes_specs)
    largeur = (_LARGEUR_UTILE - (nb - 1) * gap) / nb

    def _carte_meteo(libelle: str, valeur: Paragraph, ton: str = "neutre") -> Table:
        teinter = ton in ("avertissement", "danger")
        _fg, bg, brd = _couleurs_ton(ton, palette) if teinter else (C_N900, C_N50, C_N200)
        carte = Table(
            [[Paragraph(_esc(libelle), st["kv_label"])], [valeur]],
            colWidths=[largeur],
        )
        carte.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, brd),
                    ("BACKGROUND", (0, 0), (-1, -1), bg),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (0, 0), 5),
                    ("BOTTOMPADDING", (0, 0), (0, 0), 1),
                    ("TOPPADDING", (0, 1), (0, 1), 1),
                    ("BOTTOMPADDING", (0, 1), (0, 1), 5),
                    ("ROUNDEDCORNERS", [4, 4, 4, 4]),
                ]
            )
        )
        return carte

    ligne_tbl: list[Any] = []
    widths: list[float] = []
    for idx, (lib, val_p) in enumerate(cartes_specs):
        if idx > 0:
            ligne_tbl.append("")
            widths.append(gap)
        ton_c = cond_ton if lib == "Conditions de travail" else "neutre"
        ligne_tbl.append(_carte_meteo(lib, val_p, ton=ton_c))
        widths.append(largeur)

    tbl = Table([ligne_tbl], colWidths=widths)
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
    return [tbl]


def _appreciation_presence(taux: int) -> str:
    if taux >= 95:
        return "Bonne"
    if taux >= 85:
        return "Acceptable"
    return "Insuffisante"


def _section_equipes(doc_data: dict[str, Any], st: dict[str, ParagraphStyle]) -> list[Any]:
    equipes = doc_data.get("equipes") or []
    effectifs = doc_data.get("effectifs") or []
    journaliers = doc_data.get("journaliers") or {}
    a_journaliers = bool(journaliers.get("actifs")) or journaliers.get("nombre") is not None
    arbitrage = doc_data.get("arbitrage_conflit") or {}
    story: list[Any] = []

    if equipes:
        entetes = [
            Paragraph("Équipe", st["th"]),
            Paragraph("Entreprise", st["th"]),
            Paragraph("Présents", st["th_num"]),
            Paragraph("Absents", st["th"]),
            Paragraph("Retards", st["th"]),
            Paragraph("Heures / pers.", st["th_num"]),
            Paragraph("Qualité", st["th"]),
            Paragraph("Motif / observations", st["th"]),
        ]
        largeurs = [
            _LARGEUR_UTILE * 0.14,
            _LARGEUR_UTILE * 0.12,
            _LARGEUR_UTILE * 0.19,
            _LARGEUR_UTILE * 0.12,
            _LARGEUR_UTILE * 0.10,
            _LARGEUR_UTILE * 0.09,
            _LARGEUR_UTILE * 0.09,
            _LARGEUR_UTILE * 0.15,
        ]
        lignes: list[list[Any]] = []
        tot_prevus = 0
        tot_presents = 0
        tot_absents = 0
        tot_heures = 0.0

        for eq in equipes:
            presents = [p for p in (eq.get("presents") or []) if p]
            absents = [a for a in (eq.get("absents") or []) if a]
            retards = [r for r in (eq.get("retards") or []) if r]
            membres = (
                eq.get("membres")
                if eq.get("membres") is not None
                else len(presents) + len(absents)
            )
            nb_manawas = eq.get("nombre_manawas")
            a_manawas = bool(eq.get("manawas_presents")) or nb_manawas is not None
            tot_prevus += int(membres)
            tot_presents += len(presents) + (int(nb_manawas) if nb_manawas else 0)
            tot_absents += len(absents)
            if eq.get("heures") is not None:
                tot_heures += (len(presents) + (int(nb_manawas) if nb_manawas else 0)) * float(
                    eq["heures"]
                )

            qual = eq.get("qualite") or ""
            qual_lib, qual_ton = _QUALITES_EQUIPE.get(qual, ("—", "neutre"))
            qual_cell = _pill(qual_lib, qual_ton, st) if qual else Paragraph("—", st["td_muted"])

            suffixe_m = (
                f" (+{nb_manawas} journ.)"
                if nb_manawas
                else (" (+ journaliers)" if a_manawas else "")
            )
            pres_cell: list[Any] = [
                Paragraph(f"{len(presents)}/{membres}{_esc(suffixe_m)}", st["td_num_bold"]),
            ]
            if presents:
                pres_cell.append(
                    Paragraph(
                        _esc(", ".join(presents)),
                        ParagraphStyle("pres_det", parent=st["td_muted"], alignment=2),
                    )
                )

            lignes.append(
                [
                    Paragraph(_esc(eq.get("nom") or "—"), st["td_bold"]),
                    Paragraph(_esc(eq.get("entreprise") or "—"), st["td_muted"]),
                    pres_cell,
                    Paragraph(
                        _esc(", ".join(absents)),
                        st["td_err"],
                    )
                    if absents
                    else Paragraph("—", st["td_muted"]),
                    Paragraph(
                        _esc(", ".join(retards)),
                        st["td_warn"],
                    )
                    if retards
                    else Paragraph("—", st["td_muted"]),
                    Paragraph(
                        _esc(
                            f"{_fmt_nombre(eq.get('heures'), decimales=1)} h"
                            if eq.get("heures") is not None
                            else "—"
                        ),
                        st["td_num"],
                    ),
                    qual_cell,
                    Paragraph(_esc(eq.get("observation") or "—"), st["td_muted"]),
                ]
            )

        taux = round((tot_presents / tot_prevus) * 100) if tot_prevus > 0 else 0
        lignes.append(
            [
                Paragraph("Total", st["td_bold"]),
                Paragraph("", st["td"]),
                Paragraph(f"{tot_presents}/{tot_prevus}", st["td_num_bold"]),
                Paragraph(str(tot_absents), st["td_bold"]),
                Paragraph("", st["td"]),
                Paragraph(f"{_fmt_nombre(tot_heures, decimales=1)} h", st["td_num_bold"]),
                Paragraph(f"{taux} %", st["td_bold"]),
                Paragraph(_esc(_appreciation_presence(taux)), st["td_bold"]),
            ]
        )
        story.append(_tableau_bordure(entetes, lignes, largeurs, has_footer=True))

    if a_journaliers:
        nb_j = journaliers.get("nombre")
        eff_txt = f"{nb_j} journalier(s)" if nb_j else "Journaliers présents (effectif libre)"
        h_j = (
            f"{_fmt_nombre(journaliers.get('heures'), decimales=1)} h"
            if journaliers.get("heures") is not None
            else "—"
        )
        spec_j = (journaliers.get("corps_etat") or "").strip() or "—"
        obs_j = (journaliers.get("observation") or "").strip() or "—"
        if story:
            story.append(Spacer(1, 4))
        story.append(
            _tableau_bordure(
                [
                    Paragraph("Bloc Journaliers", st["th"]),
                    Paragraph("Spécialité", st["th"]),
                    Paragraph("Heures", st["th_num"]),
                    Paragraph("Observation", st["th"]),
                ],
                [
                    [
                        Paragraph(_esc(eff_txt), st["td_bold"]),
                        Paragraph(_esc(spec_j), st["td"]),
                        Paragraph(_esc(h_j), st["td_num"]),
                        Paragraph(_esc(obs_j), st["td_muted"]),
                    ]
                ],
                [
                    _LARGEUR_UTILE * 0.30,
                    _LARGEUR_UTILE * 0.22,
                    _LARGEUR_UTILE * 0.14,
                    _LARGEUR_UTILE * 0.34,
                ],
            )
        )

    if arbitrage.get("requis") or doc_data.get("motif_conflit_equipes"):
        motif_redac = (
            arbitrage.get("motif_redacteur") or doc_data.get("motif_conflit_equipes") or ""
        )
        texte_arb = f"Motif rédacteur : {motif_redac}"
        if arbitrage.get("acquitte"):
            texte_arb += (
                f" — Arbitrage ({arbitrage.get('par_nom') or 'Valideur'}) : "
                f"{arbitrage.get('motif') or ''}"
            )
        else:
            texte_arb += " — Arbitrage en attente"
        story.append(Spacer(1, 4))
        story.append(
            _tableau_bordure(
                [Paragraph("Conflit de pointage d'équipes & arbitrage", st["th"])],
                [[Paragraph(_esc(texte_arb), st["td"])]],
                [_LARGEUR_UTILE],
            )
        )

    if story:
        return story

    if effectifs:
        entetes = [
            Paragraph("Catégorie", st["th"]),
            Paragraph("Prévus", st["th_num"]),
            Paragraph("Présents", st["th_num"]),
            Paragraph("Absents", st["th_num"]),
            Paragraph("Présence", st["th_num"]),
            Paragraph("Heures", st["th_num"]),
            Paragraph("Motif d'absence / observations", st["th"]),
        ]
        largeurs = [
            _LARGEUR_UTILE * 0.24,
            _LARGEUR_UTILE * 0.09,
            _LARGEUR_UTILE * 0.09,
            _LARGEUR_UTILE * 0.09,
            _LARGEUR_UTILE * 0.10,
            _LARGEUR_UTILE * 0.10,
            _LARGEUR_UTILE * 0.29,
        ]
        lignes = []
        tot_prevus = 0
        tot_presents = 0
        tot_heures = 0.0
        for eff in effectifs:
            pr = int(eff.get("prevus") or 0)
            ps = int(eff.get("presents") or 0)
            ab = pr - ps
            taux_l = round((ps / pr) * 100) if pr > 0 else 0
            tot_prevus += pr
            tot_presents += ps
            if eff.get("heures") is not None:
                tot_heures += float(eff["heures"])

            st_abs = (
                ParagraphStyle(
                    "eff_abs_err",
                    parent=st["td_num_bold"],
                    textColor=TINT_TONS["danger"][0],
                )
                if ab > 0
                else st["td_num"]
            )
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
                    Paragraph(_esc(str(ab)), st_abs),
                    Paragraph(_esc(f"{taux_l} %"), st["td_num_bold"]),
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
        tot_ab = tot_prevus - tot_presents
        taux = round((tot_presents / tot_prevus) * 100) if tot_prevus > 0 else 0
        lignes.append(
            [
                Paragraph("Total", st["td_bold"]),
                Paragraph(str(tot_prevus), st["td_num_bold"]),
                Paragraph(str(tot_presents), st["td_num_bold"]),
                Paragraph(str(tot_ab), st["td_num_bold"]),
                Paragraph(f"{taux} %", st["td_num_bold"]),
                Paragraph(f"{_fmt_nombre(tot_heures, decimales=1)} h", st["td_num_bold"]),
                Paragraph(_esc(_appreciation_presence(taux)), st["td_bold"]),
            ]
        )
        story.append(_tableau_bordure(entetes, lignes, largeurs, has_footer=True))
        return story

    return [_bandeau_vide("Aucun pointage d'équipe renseigné.", st)]


def _section_travaux(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> list[Any]:
    _ = palette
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

        titre_lot = f"Tâche du jour {code} — {nom_lot}" if code else nom_lot
        if mode:
            titre_lot = f"{titre_lot} ({mode})"

        entete_lot = Table(
            [
                [
                    Paragraph(_esc(titre_lot), st["lot_bandeau"]),
                    Paragraph(
                        _esc(f"avancement {av_lot} % · prévu {av_th} %"),
                        st["lot_detail"],
                    ),
                ]
            ],
            colWidths=[_LARGEUR_UTILE * 0.62, _LARGEUR_UTILE * 0.38],
        )
        entete_lot.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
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
                Paragraph("Acquis veille", st["th_num"]),
                Paragraph("Réalisé ce jour", st["th_num"]),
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
                    jour_txt = "Atteint (100 %)" if act.get("jalon_atteint") else "En cours"
                    cumul_txt = "—"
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
                    cumul_txt = "—"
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
        Paragraph("Stock début", st["th_num"]),
        Paragraph("Livré", st["th_num"]),
        Paragraph("Utilisé", st["th_num"]),
        Paragraph("Stock fin", st["th_num"]),
        Paragraph("Seuil d'alerte", st["th_num"]),
        Paragraph("Statut", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.25,
        _LARGEUR_UTILE * 0.08,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.10,
        _LARGEUR_UTILE * 0.10,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.13,
        _LARGEUR_UTILE * 0.12,
    ]
    lignes = []
    for m in mats:
        stock_debut = m.get("stock_debut")
        livre = float(m.get("livre") or 0)
        utilise = float(m.get("utilise") or 0)
        fin = (
            round(float(stock_debut) + livre - utilise, 3) if stock_debut is not None else None
        )
        seuil = m.get("seuil_alerte")
        alerte = fin is not None and seuil is not None and fin <= float(seuil)

        style_fin = (
            ParagraphStyle("fin_err", parent=st["td_num_bold"], textColor=TINT_TONS["danger"][0])
            if alerte
            else st["td_num_bold"]
        )
        if fin is None:
            statut_cell = _pill("Hors stock", "neutre", st)
        else:
            statut_cell = _pill(
                "Alerte" if alerte else "OK",
                "danger" if alerte else "positif",
                st,
            )

        lignes.append(
            [
                Paragraph(_esc(m.get("designation") or "—"), st["td_bold"]),
                Paragraph(_esc(m.get("unite") or "—"), st["td_muted"]),
                Paragraph(
                    _esc(_fmt_nombre(stock_debut) if stock_debut is not None else "—"),
                    st["td_num"],
                ),
                Paragraph(_esc(_fmt_nombre(livre) if livre else "—"), st["td_num"]),
                Paragraph(_esc(_fmt_nombre(utilise)), st["td_num"]),
                Paragraph(_esc(_fmt_nombre(fin) if fin is not None else "—"), style_fin),
                Paragraph(
                    _esc(_fmt_nombre(seuil) if seuil is not None else "—"),
                    st["td_num"],
                ),
                statut_cell,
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
        Paragraph("N° bon de livraison", st["th"]),
        Paragraph("Heure", st["th"]),
        Paragraph("Conformité", st["th"]),
        Paragraph("Observations", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.16,
        _LARGEUR_UTILE * 0.21,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.13,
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
        conf_cell = _pill(conf_lib, conf_ton, st) if conf_code else Paragraph("—", st["td_muted"])
        lignes.append(
            [
                Paragraph(_esc(liv.get("fournisseur") or "—"), st["td_bold"]),
                Paragraph(_esc(liv.get("designation") or "—"), st["td"]),
                Paragraph(_esc(q_txt), st["td_num"]),
                Paragraph(_esc(liv.get("bon_livraison") or "—"), st["td_mono"]),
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
                _pill(nat_lib, nat_ton, st),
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
        Paragraph("Réf.", st["th"]),
        Paragraph("Propriété", st["th"]),
        Paragraph("Utilisation", st["th_num"]),
        Paragraph("Opérateur", st["th"]),
        Paragraph("État", st["th"]),
        Paragraph("Observations", st["th"]),
    ]
    largeurs = [
        _LARGEUR_UTILE * 0.22,
        _LARGEUR_UTILE * 0.10,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.12,
        _LARGEUR_UTILE * 0.14,
        _LARGEUR_UTILE * 0.11,
        _LARGEUR_UTILE * 0.20,
    ]
    lignes = []
    for eq in equips:
        des_parts: list[Any] = [Paragraph(_esc(eq.get("designation") or "—"), st["td_bold"])]
        if eq.get("usage"):
            des_parts.append(Paragraph(_esc(eq["usage"]), st["td_muted"]))
        prop = _PROPRIETES.get(eq.get("propriete") or "", "—")
        if eq.get("heures_utilisation") is not None:
            util_txt = f"{_fmt_nombre(eq['heures_utilisation'], decimales=1)} h"
        elif eq.get("duree_arret") is not None:
            util_txt = f"Arrêt {_fmt_nombre(eq['duree_arret'], decimales=1)} h"
        else:
            util_txt = "—"
        etat_code = eq.get("etat") or ""
        etat_lib, etat_ton = _ETATS_EQUIPEMENT.get(etat_code, ("—", "neutre"))
        etat_cell = _pill(etat_lib, etat_ton, st) if etat_code else Paragraph("—", st["td_muted"])
        lignes.append(
            [
                des_parts,
                Paragraph(_esc(eq.get("reference") or "—"), st["td_mono"]),
                Paragraph(_esc(prop), st["td_muted"]),
                Paragraph(_esc(util_txt), st["td_num"]),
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


def _section_note(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> list[Any]:
    note = (doc_data.get("note_redacteur") or "").strip()
    passation = (doc_data.get("passation_sortante") or "").strip()
    auteur = doc_data["chantier"].get("redacteur_nom") or "—"
    quand = _fmt_horodatage(doc_data.get("soumis_le") or doc_data.get("enregistre_le"))
    lignes_tbl: list[list[Any]] = [
        [Paragraph(_esc(f"{auteur} · {quand}"), st["note_auteur"])],
        [Paragraph(_esc(note or "Aucune note."), st["note_quote"])],
    ]
    if passation:
        lignes_tbl.append(
            [
                Paragraph(
                    _esc(f"Passation pour le poste suivant : {passation}"),
                    st["note_quote"],
                )
            ]
        )
    tbl = Table(
        lignes_tbl,
        colWidths=[_LARGEUR_UTILE],
    )
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), palette["50"]),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, palette["500"]),
                ("BOX", (0, 0), (-1, -1), 0.5, palette["200"]),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                ("TOPPADDING", (0, 1), (-1, 1), 0),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
            ]
        )
    )
    return [tbl]


def _section_circuit(
    doc_data: dict[str, Any], st: dict[str, ParagraphStyle], palette: dict[str, Any]
) -> list[Any]:
    circuit = doc_data.get("circuit") or []
    if not circuit:
        return []
    gap = 6
    card_w = (_LARGEUR_UTILE - 2 * gap) / 3
    cartes: list[Table] = []

    st_role = ParagraphStyle("sig_r_up", parent=st["kv_label"], textColor=C_N500)
    st_foot = ParagraphStyle("sig_foot", parent=st["photo_meta"], textColor=C_N400)
    st_rejet = ParagraphStyle("sig_rejet", parent=st["sig_meta"], textColor=TINT_TONS["danger"][0])
    st_retire = ParagraphStyle("sig_retire", parent=st["sig_meta"], textColor=C_N400)

    etats_sig_court = {
        "SIGNE": "Signé",
        "EN_ATTENTE": "En attente",
        "A_VENIR": "À venir",
        "REJETE": "Rejeté",
        "RETIRE": "Permission retirée",
    }

    for etape in circuit[:3]:
        role = _ROLES_CIRCUIT.get(etape.get("role") or "", etape.get("role") or "")
        etat_code = etape.get("etat") or "A_VENIR"
        etat_lib, etat_ton = _ETATS_CIRCUIT.get(etat_code, (etat_code, "neutre"))
        signataire = etape.get("signataire_nom") or "—"
        if etape.get("signe_le"):
            date_txt = f"Signé le {_fmt_horodatage(etape['signe_le'])}"
        elif etape.get("echeance"):
            date_txt = f"Délai : {_fmt_horodatage(etape['echeance'])}"
        else:
            date_txt = "En attente de l'étape précédente"

        lignes: list[list[Any]] = [
            [Paragraph(_esc(role.upper()), st_role)],
            [_pill(etat_lib, etat_ton, st, palette=palette)],
            [Paragraph(_esc(signataire), st["sig_nom"])],
            [Paragraph(_esc(date_txt), st["sig_meta"])],
        ]
        if etape.get("commentaire"):
            style_comm = st_rejet if etat_code == "REJETE" else st["sig_meta"]
            lignes.append([Paragraph(_esc(etape["commentaire"]), style_comm)])

        signataires = etape.get("signataires") or []
        if len(signataires) > 1:
            parts = []
            for s in signataires:
                etat_s = s.get("etat") or "A_VENIR"
                mention_s = (
                    f"Signé le {_fmt_horodatage(s['signe_le'])}"
                    if s.get("signe_le")
                    else etats_sig_court.get(etat_s, etat_s)
                )
                style_s = st_retire if etat_s == "RETIRE" else st["sig_meta"]
                parts.append(Paragraph(_esc(f"{s.get('nom') or '—'} — {mention_s}"), style_s))
            lignes.append([parts])

        if etape.get("sans_signataire"):
            lignes.append(
                [
                    Paragraph(
                        _esc(
                            "Étape sautée : personne ne détient cette permission "
                            "sur le périmètre couvert."
                        ),
                        st["photo_meta"],
                    )
                ]
            )

        idx_foot = len(lignes)
        pied_txt = (
            "Signature numérique horodatée" if etape.get("signe_le") else "Signature attendue"
        )
        lignes.append([Paragraph(_esc(pied_txt), st_foot)])

        carte = Table(lignes, colWidths=[card_w])
        cmds: list[Any] = [
            ("BOX", (0, 0), (-1, -1), 0.6, C_N200),
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("LINEABOVE", (0, idx_foot), (-1, idx_foot), 0.4, C_N200),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (0, 0), 6),
            ("TOPPADDING", (0, idx_foot), (0, idx_foot), 5),
            ("BOTTOMPADDING", (0, idx_foot), (0, idx_foot), 6),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROUNDEDCORNERS", [4, 4, 4, 4]),
        ]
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
                "signataires": [],
                "sans_signataire": False,
            },
            {
                "role": "VALIDATION",
                "signataire_nom": val_nom or "Validateur travaux",
                "etat": etat_val,
                "signe_le": rapport.valide_le.isoformat() if rapport.valide_le else None,
                "echeance": None,
                "commentaire": None,
                "signataires": [],
                "sans_signataire": False,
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
                "signataires": [],
                "sans_signataire": False,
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


def _preparer_lignes_pied(pied_lignes: list[str]) -> list[str]:
    """Formate exclusivement les mentions de pied configurées par l'entreprise."""
    texte = " · ".join(_propre(ligne) for ligne in pied_lignes if ligne)
    if not texte:
        return []

    droite_ref = _propre("Page 999/999")
    largeur_droite = pdfmetrics.stringWidth(droite_ref, "Helvetica", 7)
    largeur_gauche = max(_LARGEUR_UTILE - largeur_droite - 10, 60 * mm)
    lignes = simpleSplit(texte, "Helvetica", 7, largeur_gauche)
    if len(lignes) > 3:
        lignes = lignes[:3]
        if len(lignes[2]) > 3:
            lignes[2] = lignes[2][:-3].rstrip() + "..."
    return lignes


def _grouper_pied_par_zone(
    elements_pied: list[dict[str, str]],
) -> dict[tuple[str, str], list[str]]:
    zones: dict[tuple[str, str], list[str]] = {}
    for el in elements_pied:
        texte = _propre((el.get("texte") or "").strip())
        if not texte:
            continue
        cle = (el.get("v") or "BAS", el.get("h") or "GAUCHE")
        zones.setdefault(cle, []).append(texte)

    res: dict[tuple[str, str], list[str]] = {}
    largeur_max = _LARGEUR_UTILE / 2.2
    for cle, textes in zones.items():
        joint = " · ".join(textes)
        res[cle] = simpleSplit(joint, "Helvetica", 7, largeur_max)[:2]
    return res


def _fabrique_canvas(
    zones_pied: dict[tuple[str, str], list[str]],
    marge_bas: float,
):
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

        def _ecrire_zone(self, h: str, y: float, lignes: list[str]):
            for idx, ligne in enumerate(lignes):
                y_l = y - idx * 9
                if h == "CENTRE":
                    self.drawCentredString(A4[0] / 2, y_l, ligne)
                elif h == "DROITE":
                    self.drawRightString(A4[0] - _MARGE_H, y_l, ligne)
                else:
                    self.drawString(_MARGE_H, y_l, ligne)

        def _dessiner_pied(self, page: int, total: int):
            self.saveState()
            self.setFont("Helvetica", 7)
            self.setFillColor(C_N500)
            self.setStrokeColor(C_N200)
            self.setLineWidth(0.5)

            page_txt = _propre(f"Page {page}/{total}")
            a_haut = any(zones_pied.get(("HAUT", h)) for h in ("GAUCHE", "CENTRE", "DROITE"))
            nb_haut = max(
                (len(zones_pied.get(("HAUT", h), [])) for h in ("GAUCHE", "CENTRE", "DROITE")),
                default=0,
            )

            y_filet = (
                marge_bas - 1.5 * mm - (nb_haut * 9 if a_haut else 0)
            )
            if a_haut:
                y_haut_depart = marge_bas - 2.5 * mm
                for h in ("GAUCHE", "CENTRE", "DROITE"):
                    lignes = zones_pied.get(("HAUT", h))
                    if lignes:
                        self._ecrire_zone(h, y_haut_depart, lignes)

            self.line(_MARGE_H, y_filet, A4[0] - _MARGE_H, y_filet)
            y_bas_depart = y_filet - 4 * mm
            for h in ("GAUCHE", "CENTRE", "DROITE"):
                lignes = zones_pied.get(("BAS", h))
                if lignes:
                    self._ecrire_zone(h, y_bas_depart, lignes)

            if zones_pied.get(("BAS", "DROITE")):
                self.drawString(_MARGE_H, y_bas_depart, page_txt)
            else:
                self.drawRightString(A4[0] - _MARGE_H, y_bas_depart, page_txt)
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
    entreprise = (
        getattr(rapport, "entreprise", None)
        or getattr(getattr(rapport, "projet", None), "entreprise", None)
        or entreprise_courante()
    )
    palette = _palette_primaire(getattr(entreprise, "couleur_primaire", None))
    parametres_docs = ParametresDocuments.courant(entreprise)
    resolu = svc_docs.resoudre_documents(parametres_docs, entreprise)
    elements_pied = list(resolu.get("pied", {}).get("elements") or [])
    zones_pied = _grouper_pied_par_zone(elements_pied)
    nb_lignes_haut = max(
        (len(zones_pied.get(("HAUT", h), [])) for h in ("GAUCHE", "CENTRE", "DROITE")),
        default=0,
    )
    nb_lignes_bas = max(
        (len(zones_pied.get(("BAS", h), [])) for h in ("GAUCHE", "CENTRE", "DROITE")),
        default=1,
    )
    marge_bas = _MARGE_BAS + max(0, nb_lignes_haut + nb_lignes_bas - 1) * 9

    st = _styles(palette)
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=_MARGE_H,
        rightMargin=_MARGE_H,
        topMargin=_MARGE_HAUT,
        bottomMargin=marge_bas,
        title=_propre(f"{doc_data['chantier']['projet_nom']} — {doc_data['date']}"),
    )

    story: list[Any] = [
        _entete_document(doc_data, entreprise, st, palette),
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
        story.append(
            KeepTogether([_section_header(numero, titre, st, palette), Spacer(1, 4), contenu[0]])
        )
        story.extend(contenu[1:])
        story.append(Spacer(1, 6))
        numero += 1

    # 1. Identification et chiffres du jour
    ajouter_section(
        "Identification et chiffres du jour",
        [
            _grille_identification(doc_data, st, palette),
            Spacer(1, 5),
            _grille_kpi(doc_data, st, palette),
        ],
    )
    # 2. Météo
    ajouter_section(
        "Conditions météorologiques et de travail", _section_meteo(doc_data, st, palette)
    )
    # 3. Équipes / Effectifs
    titre_eff = (
        "Pointage nominatif des équipes" if doc_data.get("equipes") else "Effectifs présents"
    )
    ajouter_section(titre_eff, _section_equipes(doc_data, st))
    # 4. Avancement des travaux
    ajouter_section(
        "Avancement des travaux par tâche du jour",
        _section_travaux(doc_data, st, palette),
    )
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
    ajouter_section("Points d'attention du rédacteur", _section_note(doc_data, st, palette))
    # 15. Circuit de signatures
    ajouter_section(
        "Circuit de signatures — Rédaction -> Validation -> Approbation",
        _section_circuit(doc_data, st, palette),
    )

    doc.build(
        story,
        canvasmaker=_fabrique_canvas(zones_pied, marge_bas),
    )
    return buf.getvalue()
