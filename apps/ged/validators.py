"""Validateurs de fichiers pour le module GED — CCD Digital (F6).

Spécifications validées F6 :
- Formats autorisés : PDF, JPG, PNG, DOC, DOCX, XLS, XLSX (+ DWG pour la catégorie Plans)
- Contrôle strict du type MIME réel (magic bytes / inspection structurelle)
- Taille maximale autorisée : 200 Mo par fichier
- Empreinte cryptographique : SHA-256
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path
from typing import Any

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.core.enums import CategorieDocument

__all__ = [
    "EXTENSIONS_AUTORISEES",
    "EXTENSIONS_COMMUNES",
    "EXTENSIONS_PLANS_UNIQUEMENT",
    "EXTENSION_MIME_MAPPING",
    "MIME_DWG",
    "MIME_TYPES_AUTORISES",
    "TAILLE_MAX_FICHIER_OCTETS",
    "calculer_sha256",
    "detecter_type_mime",
    "obtenir_taille_fichier",
    "valider_extension_fichier",
    "valider_fichier_ged",
    "valider_taille_fichier",
]

# Taille maximale autorisée : 200 Mo (200 * 1024 * 1024 octets)
TAILLE_MAX_FICHIER_OCTETS: int = 200 * 1024 * 1024

# Extensions autorisées (minuscules, avec point)
EXTENSIONS_COMMUNES: frozenset[str] = frozenset({
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
})
EXTENSIONS_PLANS_UNIQUEMENT: frozenset[str] = frozenset({".dwg"})
EXTENSIONS_AUTORISEES: frozenset[str] = EXTENSIONS_COMMUNES | EXTENSIONS_PLANS_UNIQUEMENT

# Types MIME autorisés
MIME_PDF = "application/pdf"
MIME_JPEG = "image/jpeg"
MIME_PNG = "image/png"
MIME_WEBP = "image/webp"
MIME_DOC = "application/msword"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLS = "application/vnd.ms-excel"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_DWG = "image/vnd.dwg"

# Signature binaire AutoCAD DWG (AC10xx R11..2018+, AC1.xx, AC2.xx, MC0.0)
_REGEX_SIGNATURE_DWG = re.compile(rb"^(?:AC10\d{2}|AC[12]\.\d{1,2}|MC0\.0)")

# Signature binaire des conteneurs Microsoft OLE2 (Word .doc / Excel .xls 97-2003)
_SIGNATURE_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_MARQUEUR_OLE2_WORD = "WordDocument".encode("utf-16le")
_MARQUEURS_OLE2_EXCEL = (
    "Workbook".encode("utf-16le"),
    "Book\x00".encode("utf-16le"),
)

MIME_TYPES_AUTORISES: frozenset[str] = frozenset({
    MIME_PDF,
    MIME_JPEG,
    MIME_PNG,
    MIME_WEBP,
    MIME_DOC,
    MIME_DOCX,
    MIME_XLS,
    MIME_XLSX,
    MIME_DWG,
})

# Correspondance extension -> types MIME acceptables
EXTENSION_MIME_MAPPING: dict[str, set[str]] = {
    ".pdf": {MIME_PDF},
    ".jpg": {MIME_JPEG},
    ".jpeg": {MIME_JPEG},
    ".png": {MIME_PNG},
    ".webp": {MIME_WEBP},
    ".doc": {MIME_DOC},
    ".docx": {MIME_DOCX},
    ".xls": {MIME_XLS},
    ".xlsx": {MIME_XLSX},
    ".dwg": {MIME_DWG},
}


def obtenir_taille_fichier(fichier: Any) -> int:
    """Retourne la taille en octets d'un fichier en préservant le curseur."""
    taille = getattr(fichier, "size", None)
    if taille is not None:
        return int(taille)

    if hasattr(fichier, "seek") and hasattr(fichier, "tell"):
        position_actuelle = fichier.tell()
        fichier.seek(0, 2)  # Fin du fichier
        taille = fichier.tell()
        fichier.seek(position_actuelle)
        return int(taille)

    raise ValidationError(
        _("Impossible de déterminer la taille du fichier."),
        code="taille_indeterminee",
    )


def valider_taille_fichier(fichier: Any, max_octets: int = TAILLE_MAX_FICHIER_OCTETS) -> int:
    """Vérifie que le fichier n'est pas vide et ne dépasse pas la limite autorisée (200 Mo)."""
    taille = obtenir_taille_fichier(fichier)
    if taille <= 0:
        raise ValidationError(
            _("Le fichier déposé est vide (0 octet)."),
            code="fichier_vide",
        )
    if taille > max_octets:
        limite_mo = max_octets // (1024 * 1024)
        taille_mo = taille / (1024 * 1024)
        msg = (
            f"La taille du fichier ({taille_mo:.1f} Mo) dépasse "
            f"la limite maximale autorisée de {limite_mo} Mo."
        )
        raise ValidationError(_(msg), code="taille_fichier_trop_grande")
    return taille


def valider_extension_fichier(nom_fichier: str, categorie: str | None = None) -> str:
    """Valide l'extension du nom de fichier et renvoie l'extension normalisée."""
    if not nom_fichier or "." not in nom_fichier:
        raise ValidationError(
            _("Le nom de fichier doit comporter une extension valide."),
            code="extension_manquante",
        )
    ext = Path(nom_fichier).suffix.lower()
    if ext not in EXTENSIONS_AUTORISEES:
        raise ValidationError(
            _(
                "Extension non autorisée. Les formats autorisés sont : "
                "PDF, JPG, PNG, DOC, DOCX, XLS, XLSX, et DWG pour la catégorie Plans."
            ),
            code="extension_non_autorisee",
        )
    if ext in EXTENSIONS_PLANS_UNIQUEMENT and categorie is not None:
        cat_norm = str(categorie).strip().upper()
        if cat_norm not in (CategorieDocument.PLANS, CategorieDocument.ETUDES_VISAS):
            raise ValidationError(
                _(
                    "Le format AutoCAD (.dwg) est uniquement autorisé dans les "
                    "catégories Plans et Études & Visas."
                ),
                code="extension_non_autorisee_categorie",
            )
    return ext


def detecter_type_mime(fichier: Any) -> str:
    """Détecte le type MIME réel à partir des magic bytes et de la structure du fichier.

    Inspecte le contenu binaire réel sans se fier uniquement à l'extension.
    """
    if hasattr(fichier, "seek"):
        fichier.seek(0)

    # Lecture des premiers 2048 octets pour identifier la signature
    header = fichier.read(2048) if hasattr(fichier, "read") else b""

    if hasattr(fichier, "seek"):
        fichier.seek(0)

    if not header:
        raise ValidationError(
            _("Impossible d'inspecter le contenu : le fichier est vide."),
            code="fichier_vide",
        )

    # 1. Signature PDF (%PDF-)
    if header.startswith(b"%PDF-"):
        return MIME_PDF

    # 2. Signature JPEG (\xff\xd8\xff)
    if header.startswith(b"\xff\xd8\xff"):
        return MIME_JPEG

    # 3. Signature PNG (\x89PNG\r\n\x1a\n)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return MIME_PNG

    # 3b. Signature WebP (RIFF....WEBP)
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return MIME_WEBP

    # 4. Formats OpenXML (DOCX, XLSX) basés sur conteneur ZIP (PK\x03\x04)
    if header.startswith(b"PK\x03\x04"):
        try:
            if hasattr(fichier, "seek"):
                fichier.seek(0)
            with zipfile.ZipFile(fichier, "r") as zf:
                fichiers_contenus = set(zf.namelist())
                # DOCX contient word/document.xml ou le sous-dossier word/
                if any(nom.startswith("word/") for nom in fichiers_contenus):
                    return MIME_DOCX
                # XLSX contient xl/workbook.xml ou le sous-dossier xl/
                if any(nom.startswith("xl/") for nom in fichiers_contenus):
                    return MIME_XLSX
        except (zipfile.BadZipFile, Exception):
            pass
        finally:
            if hasattr(fichier, "seek"):
                fichier.seek(0)

    # 5. Formats Microsoft Office 97-2003 (DOC, XLS) basés sur conteneur binaire OLE2
    if header.startswith(_SIGNATURE_OLE2):
        try:
            if hasattr(fichier, "seek"):
                fichier.seek(0)
            tampon = b""
            trouve_word = False
            trouve_excel = False
            while True:
                bloc = fichier.read(65536) if hasattr(fichier, "read") else b""
                if not bloc:
                    break
                fenetre = tampon + bloc
                if _MARQUEUR_OLE2_WORD in fenetre:
                    trouve_word = True
                    break
                if any(marqueur in fenetre for marqueur in _MARQUEURS_OLE2_EXCEL):
                    trouve_excel = True
                    break
                tampon = fenetre[-64:]
            if trouve_word:
                return MIME_DOC
            if trouve_excel:
                return MIME_XLS
        finally:
            if hasattr(fichier, "seek"):
                fichier.seek(0)

    # 6. Signature binaire AutoCAD DWG (6 premiers octets : AC10xx / AC1.xx / AC2.xx / MC0.0)
    if len(header) >= 6 and _REGEX_SIGNATURE_DWG.match(header[:6]):
        return MIME_DWG

    raise ValidationError(
        _(
            "Contenu de fichier non reconnu ou non autorisé. "
            "Formats valides acceptés : PDF, JPG, PNG, DOC, DOCX, XLS, XLSX, et DWG (Plans)."
        ),
        code="type_mime_invalide",
    )


def calculer_sha256(fichier: Any) -> str:
    """Calcule le hash SHA-256 hexadécimal du fichier et réinitialise le pointeur à 0."""
    hasher = hashlib.sha256()

    if hasattr(fichier, "seek"):
        fichier.seek(0)

    if hasattr(fichier, "chunks") and callable(fichier.chunks):
        for chunk in fichier.chunks():
            hasher.update(chunk)
    elif hasattr(fichier, "read"):
        while True:
            chunk = fichier.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    else:
        raise ValidationError(
            _("Impossible de lire le fichier pour calculer son empreinte."),
            code="lecture_impossible",
        )

    if hasattr(fichier, "seek"):
        fichier.seek(0)

    return hasher.hexdigest()


def valider_fichier_ged(
    fichier: Any,
    nom_fichier: str | None = None,
    categorie: str | None = None,
) -> dict[str, Any]:
    """Validation complète d'un fichier GED.

    Vérifie :
    1. Taille du fichier (0 < taille <= 200 Mo)
    2. Extension du nom de fichier (.pdf, .jpg, .jpeg, .png, .doc, .docx, .xls, .xlsx, .dwg Plans)
    3. Type MIME réel via magic bytes
    4. Concordance stricte entre l'extension déclarée et le contenu MIME réel
    5. Calcul du hash SHA-256

    Retourne un dictionnaire contenant les métadonnées vérifiées :
    - taille : int
    - extension : str
    - type_mime : str
    - sha256 : str
    - nom : str
    """
    # Détermination du nom de fichier pour extraire l'extension
    nom_fichier_physique = getattr(fichier, "name", "")
    nom_a_tester = ""
    if nom_fichier_physique and "." in nom_fichier_physique:
        nom_a_tester = nom_fichier_physique
    elif nom_fichier and "." in nom_fichier:
        nom_a_tester = nom_fichier
    else:
        nom_a_tester = nom_fichier_physique or nom_fichier or ""

    if not nom_a_tester or "." not in nom_a_tester:
        raise ValidationError(
            _("Le fichier physique doit comporter un nom avec une extension valide."),
            code="nom_fichier_manquant",
        )

    # 1. Vérification de l'extension (et de la cohérence catégorie pour .dwg)
    extension = valider_extension_fichier(nom_a_tester, categorie=categorie)

    # 2. Vérification de la taille
    taille = valider_taille_fichier(fichier, TAILLE_MAX_FICHIER_OCTETS)

    # 3. Détection et validation du type MIME réel
    type_mime = detecter_type_mime(fichier)

    # 4. Cohérence extension vs MIME réel
    mimes_attendus = EXTENSION_MIME_MAPPING.get(extension, set())
    if type_mime not in mimes_attendus:
        raise ValidationError(
            _(
                f"Incohérence détectée : le contenu réel du fichier ({type_mime}) "
                f"ne correspond pas à son extension déclarée ({extension})."
            ),
            code="incoherence_extension_mime",
        )

    # 5. Calcul de l'empreinte SHA-256
    hash_sha256 = calculer_sha256(fichier)

    return {
        "taille": taille,
        "extension": extension,
        "type_mime": type_mime,
        "sha256": hash_sha256,
        "nom": nom_a_tester,
    }
