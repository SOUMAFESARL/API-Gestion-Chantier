"""Export côté serveur des grandes listes (CSV / Excel) avec neutralisation et audit."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from apps.audit.services import journaliser
from apps.core.enums import ActionAudit
from apps.core.ip_restriction import extraire_ip_client

__all__ = [
    "PLAFOND_EXPORT_LIGNES",
    "generer_csv",
    "generer_xlsx",
    "journaliser_export",
    "neutraliser_cellule",
]

PLAFOND_EXPORT_LIGNES = 10_000
_PREFIXES_FORMULE = ("=", "+", "-", "@", "\t", "\r")


def neutraliser_cellule(valeur: Any) -> Any:
    """Neutralise l'injection de formule Excel/CSV pour les chaînes."""
    if valeur is None:
        return ""
    if isinstance(valeur, (int, float, bool)):
        return valeur
    texte = str(valeur)
    if texte and texte[0] in _PREFIXES_FORMULE:
        return "'" + texte
    return texte


def generer_csv(entetes: list[str], lignes: list[list[Any]]) -> bytes:
    """Produit un CSV UTF-8 avec BOM et séparateur point-virgule (compatible Excel FR)."""
    tampon = StringIO()
    writer = csv.writer(tampon, delimiter=";", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([neutraliser_cellule(h) for h in entetes])
    for ligne in lignes:
        writer.writerow([neutraliser_cellule(v) for v in ligne])
    return ("\ufeff" + tampon.getvalue()).encode("utf-8")


def generer_xlsx(titre: str, entetes: list[str], lignes: list[list[Any]]) -> bytes:
    """Produit un classeur Excel (.xlsx) mis en forme et sécurisé contre les formules."""
    wb = Workbook()
    ws = wb.active
    ws.title = (titre or "Export")[:31]

    remplissage = PatternFill(fill_type="solid", start_color="1E293B", end_color="1E293B")
    police = Font(bold=True, color="FFFFFF")

    ws.append([neutraliser_cellule(h) for h in entetes])
    for col_idx in range(1, len(entetes) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = remplissage
        cell.font = police

    for ligne in lignes:
        ws.append([neutraliser_cellule(v) for v in ligne])

    ws.freeze_panes = "A2"

    for col_idx, h in enumerate(entetes, start=1):
        largeur = max(12, min(48, len(str(h)) + 4))
        for row_idx in range(2, min(len(lignes) + 2, 102)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                largeur = max(largeur, min(48, len(str(val)) + 2))
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = largeur

    tampon = BytesIO()
    wb.save(tampon)
    return tampon.getvalue()


def journaliser_export(
    request,
    ressource: str,
    *,
    format_export: str,
    nb_lignes: int,
    filtres: dict[str, Any] | None = None,
) -> None:
    """Trace tout export de masse dans le journal d'audit (ActionAudit.EXPORT)."""
    utilisateur = getattr(request, "user", None)
    ua = (request.headers.get("User-Agent") or request.META.get("HTTP_USER_AGENT", "") or "")[:255]
    journaliser(
        action=ActionAudit.EXPORT,
        type_entite=ressource,
        entite_id=None,
        utilisateur_id=getattr(utilisateur, "pk", None),
        valeur_apres={
            "evenement": "EXPORT_LISTE_SERVEUR",
            "ressource": ressource,
            "format": format_export,
            "nombre_lignes": nb_lignes,
            "filtres": filtres or {},
        },
        adresse_ip=extraire_ip_client(request) or None,
        appareil=ua,
    )
