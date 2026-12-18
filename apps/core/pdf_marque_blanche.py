"""Utilitaires partagés pour les PDF marque blanche (ReportLab + Pillow).

Centralise la dérivation WCAG AA de la couleur primaire d'entreprise,
le chargement du logo, l'assainissement de texte WinAnsi et la résolution
des paramètres en-tête/pied configurés par chaque entreprise cliente.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any

from django.core.files.storage import default_storage
from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Image as RLImage

__all__ = [
    "COULEUR_PRIMAIRE_DEFAUT",
    "C_FOND_PAGE",
    "C_N50",
    "C_N100",
    "C_N200",
    "C_N400",
    "C_N500",
    "C_N600",
    "C_N700",
    "C_N800",
    "C_N900",
    "TINT_TONS",
    "assainir_texte_pdf",
    "charger_logo_entreprise_rl",
    "palette_primaire_entreprise",
]

COULEUR_PRIMAIRE_DEFAUT = "#F97316"
_CONTRASTE_MIN_WCAG_AA = 4.5
_ARDOISE_SECOURS_H = 197
_ARDOISE_SECOURS_S = 14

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


def palette_primaire_entreprise(hex_base: str | None) -> dict[str, Any]:
    """Calcule l'échelle 50→900 WCAG AA à partir de `entreprise.couleur_primaire`."""
    rgb = _hex_vers_rgb(hex_base) or _hex_vers_rgb(COULEUR_PRIMAIRE_DEFAUT)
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


def assainir_texte_pdf(val: Any) -> str:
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
        ("\u2014", "-"),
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


def charger_logo_entreprise_rl(
    entreprise,
    *,
    max_w_mm: float = 46,
    max_h_mm: float = 13,
) -> RLImage | None:
    """Charge et convertit le logo d'entreprise en `RLImage` ReportLab compatible fond blanc."""
    if not entreprise:
        return None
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
            ratio = min((max_w_mm * mm) / w, (max_h_mm * mm) / h)
            return RLImage(buf, width=w * ratio, height=h * ratio)
        except Exception:
            continue
    return None
