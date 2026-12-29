"""Génération paresseuse de miniatures légères pour les photos GED (sans toucher l'original)."""

from __future__ import annotations

import io
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from PIL import Image, ImageOps, UnidentifiedImageError

__all__ = [
    "EXTENSIONS_APERCU_INLINE",
    "EXTENSIONS_IMAGES_MINIATURE",
    "MIMES_APERCU_INLINE",
    "est_apercu_inline_autorise",
    "est_version_image",
    "obtenir_ou_generer_miniature",
]

DIMENSIONS_MINIATURE = (480, 480)
QUALITE_JPEG = 78

MIMES_APERCU_INLINE: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)
EXTENSIONS_APERCU_INLINE: frozenset[str] = frozenset(
    {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif"}
)
EXTENSIONS_IMAGES_MINIATURE: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif"}
)


def est_apercu_inline_autorise(version) -> bool:
    """Autorise `?inline=1` uniquement pour les PDF et les images."""
    mime = (getattr(version, "mime_type", "") or "").strip().lower()
    if mime in MIMES_APERCU_INLINE:
        return True
    nom = getattr(version, "nom_fichier_affiche", "") or getattr(
        getattr(version, "fichier", None), "name", ""
    )
    return Path(nom).suffix.lower() in EXTENSIONS_APERCU_INLINE


MIMES_IMAGES_MINIATURE: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)


def est_version_image(version) -> bool:
    """Vérifie si une version GED correspond à une image exploitable en miniature."""
    if version is None or not getattr(version, "fichier", None):
        return False
    mime = (getattr(version, "mime_type", "") or "").strip().lower()
    if mime in MIMES_IMAGES_MINIATURE:
        return True
    nom = getattr(version, "nom_fichier_affiche", "") or getattr(version.fichier, "name", "")
    return Path(nom).suffix.lower() in EXTENSIONS_IMAGES_MINIATURE


def _cle_miniature(version) -> str:
    """Clé dérivée de stockage : jamais de collision ni d'écrasement du fichier source."""
    empreinte = (getattr(version, "hash_sha256", "") or "sanshash")[:12]
    doc_id = str(getattr(version, "document_id", "") or "doc")
    num_v = getattr(version, "numero_version", 1)
    entreprise = getattr(getattr(version, "document", None), "entreprise", None)
    slug = getattr(entreprise, "slug", "") or "commun"
    return f"miniatures/{slug}/ged/{doc_id}/v{num_v}_{empreinte}.jpg"


def obtenir_ou_generer_miniature(version) -> tuple[bytes, str] | None:
    """Retourne `(octets_jpeg, "image/jpeg")` en créant la miniature à la première demande."""
    if not est_version_image(version):
        return None

    cle = _cle_miniature(version)
    try:
        if default_storage.exists(cle):
            with default_storage.open(cle, "rb") as existant:
                return existant.read(), "image/jpeg"
    except OSError:
        pass

    try:
        with version.fichier.open("rb") as flux_source, Image.open(flux_source) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA", "P"):
                fond = Image.new("RGB", image.size, (255, 255, 255))
                rgba = image.convert("RGBA")
                fond.paste(rgba, mask=rgba.split()[-1])
                image = fond
            elif image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail(DIMENSIONS_MINIATURE, Image.Resampling.LANCZOS)
            tampon = io.BytesIO()
            image.save(tampon, format="JPEG", quality=QUALITE_JPEG, optimize=True)
            octets = tampon.getvalue()
    except (FileNotFoundError, OSError, UnidentifiedImageError, ValueError):
        return None

    try:
        if not default_storage.exists(cle):
            default_storage.save(cle, ContentFile(octets))
    except OSError:
        # Stockage temporairement non écrivable : on renvoie quand même la miniature générée.
        pass

    return octets, "image/jpeg"
