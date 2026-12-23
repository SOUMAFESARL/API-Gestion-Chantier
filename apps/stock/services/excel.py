"""Import / Export Excel (.xlsx) en bloc pour le catalogue articles et l'inventaire physique."""

from __future__ import annotations

import io
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from apps.core.enums import CategorieArticle, UniteMesure
from apps.core.exceptions import ErreurMetier
from apps.stock.models import ArticleCatalogue, LigneInventaire, SessionInventaire

__all__ = [
    "generer_modele_articles_xlsx",
    "generer_modele_inventaire_xlsx",
    "importer_articles_xlsx",
    "importer_inventaire_xlsx",
]

COLONNES_ARTICLES = [
    "code",
    "designation",
    "categorie",
    "famille",
    "unite_mesure",
    "seuil_alerte_defaut",
    "prix_unitaire_fcfa",
    "description",
]

ENTETES_ARTICLES = [
    "Code *",
    "Désignation *",
    "Catégorie (MATERIAU/EQUIPEMENT)",
    "Famille",
    "Unité (UNITE, SAC, KG, M3, M2, ML, L, TONNE, FORFAIT)",
    "Seuil d'alerte défaut",
    "Prix unitaire indicatif (FCFA)",
    "Description",
]

ENTETES_INVENTAIRE = [
    "Code article *",
    "Désignation (lecture seule)",
    "Unité (lecture seule)",
    "Quantité théorique (lecture seule)",
    "Quantité comptée *",
]

_FILL_ENTETE = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
_FONT_ENTETE = Font(color="FFFFFF", bold=True, size=10)


def _vers_decimal(valeur: Any) -> Decimal | None:
    if valeur is None:
        return None
    if isinstance(valeur, Decimal):
        return valeur
    if isinstance(valeur, (int, float)):
        return Decimal(str(valeur))
    texte = str(valeur).strip().replace("\u00A0", "").replace(" ", "").replace(",", ".")
    if not texte:
        return None
    try:
        return Decimal(texte)
    except InvalidOperation:
        return None


def _styliser_entete(ws, entetes: list[str]) -> None:
    ws.append(entetes)
    for idx, cell in enumerate(ws[1], start=1):
        cell.fill = _FILL_ENTETE
        cell.font = _FONT_ENTETE
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[cell.column_letter].width = max(18, min(38, len(entetes[idx - 1]) + 4))
    ws.row_dimensions[1].height = 28


def _workbook_vers_bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generer_modele_articles_xlsx() -> bytes:
    """Génère un fichier modèle Excel (.xlsx) prêt à remplir pour importer les articles en bloc."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Articles"
    _styliser_entete(ws, ENTETES_ARTICLES)
    ws.append(
        [
            "CIM-425",
            "Ciment CPJ 42.5 (sac 50 kg)",
            CategorieArticle.MATERIAU,
            "Gros œuvre",
            UniteMesure.SAC,
            20,
            5500,
            "Exemple à remplacer ou supprimer avant import",
        ]
    )
    ws.freeze_panes = "A2"
    return _workbook_vers_bytes(wb)


@transaction.atomic
def importer_articles_xlsx(fichier, *, entreprise_id) -> dict[str, Any]:
    """Importe un fichier Excel (.xlsx) d'articles en bloc (création ou mise à jour par code)."""
    try:
        wb = load_workbook(fichier, data_only=True, read_only=True)
    except Exception as exc:
        raise ErreurMetier(
            "Le fichier fourni n'est pas un fichier Excel (.xlsx) valide."
        ) from exc

    ws = wb.active
    lignes = list(ws.iter_rows(values_only=True))
    if len(lignes) < 2:
        raise ErreurMetier("Le fichier Excel ne contient aucune ligne d'article à importer.")

    categories_valides = {c for c, _ in CategorieArticle.choices}
    unites_valides = {u for u, _ in UniteMesure.choices}

    crees = 0
    modifies = 0
    erreurs: list[dict[str, Any]] = []

    for num_ligne, row in enumerate(lignes[1:], start=2):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue

        code = str(row[0] or "").strip().upper()
        designation = str(row[1] or "").strip()
        if not code or not designation:
            erreurs.append(
                {
                    "ligne": num_ligne,
                    "code": code,
                    "message": "Le code et la désignation sont obligatoires.",
                }
            )
            continue

        categorie_raw = str(row[2] or "").strip().upper() or CategorieArticle.MATERIAU
        categorie = categorie_raw if categorie_raw in categories_valides else CategorieArticle.MATERIAU
        famille = str(row[3] or "").strip()[:100]
        unite_raw = str(row[4] or "").strip().upper() or UniteMesure.UNITE
        unite = unite_raw if unite_raw in unites_valides else UniteMesure.UNITE

        seuil = _vers_decimal(row[5]) if len(row) > 5 else None
        seuil_val = seuil if (seuil is not None and seuil >= 0) else Decimal("0")

        prix_fcfa = _vers_decimal(row[6]) if len(row) > 6 else None
        prix_centimes = int(round(prix_fcfa * 100)) if (prix_fcfa is not None and prix_fcfa >= 0) else None

        description = str(row[7] or "").strip() if len(row) > 7 else ""

        existant = ArticleCatalogue.objects.filter(
            entreprise_id=entreprise_id,
            code=code,
            supprime_le__isnull=True,
        ).first()

        if existant:
            existant.designation = designation[:200]
            existant.categorie = categorie
            existant.famille = famille
            existant.unite_mesure = unite
            existant.seuil_alerte_defaut = seuil_val
            if prix_centimes is not None:
                existant.prix_unitaire_indicatif_centimes = prix_centimes
            existant.description = description
            existant.est_actif = True
            existant.save()
            modifies += 1
        else:
            ArticleCatalogue.objects.create(
                entreprise_id=entreprise_id,
                code=code[:50],
                designation=designation[:200],
                categorie=categorie,
                famille=famille,
                unite_mesure=unite,
                seuil_alerte_defaut=seuil_val,
                prix_unitaire_indicatif_centimes=prix_centimes,
                description=description,
                est_actif=True,
            )
            crees += 1

    return {"crees": crees, "modifies": modifies, "erreurs": erreurs}


def generer_modele_inventaire_xlsx(session: SessionInventaire) -> bytes:
    """Génère un modèle Excel pré-rempli avec les lignes de la session d'inventaire physique."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Inventaire"
    _styliser_entete(ws, ENTETES_INVENTAIRE)

    lignes = (
        LigneInventaire.objects.filter(session_inventaire=session, supprime_le__isnull=True)
        .select_related("article")
        .order_by("article__code")
    )
    for ligne in lignes:
        ws.append(
            [
                ligne.article.code,
                ligne.article.designation,
                ligne.article.unite_mesure,
                float(ligne.stock_theorique or 0),
                "" if ligne.stock_compte is None else float(ligne.stock_compte),
            ]
        )

    ws.freeze_panes = "A2"
    return _workbook_vers_bytes(wb)


@transaction.atomic
def importer_inventaire_xlsx(session: SessionInventaire, fichier) -> dict[str, Any]:
    """Importe les quantités comptées depuis un fichier Excel (.xlsx) dans une session d'inventaire."""
    try:
        wb = load_workbook(fichier, data_only=True, read_only=True)
    except Exception as exc:
        raise ErreurMetier(
            "Le fichier fourni n'est pas un fichier Excel (.xlsx) valide."
        ) from exc

    ws = wb.active
    lignes_excel = list(ws.iter_rows(values_only=True))
    if len(lignes_excel) < 2:
        raise ErreurMetier("Le fichier Excel ne contient aucune ligne d'inventaire à importer.")

    par_code = {
        ligne.article.code.upper(): ligne
        for ligne in LigneInventaire.objects.filter(
            session_inventaire=session, supprime_le__isnull=True
        ).select_related("article")
    }

    mises_a_jour = 0
    erreurs: list[dict[str, Any]] = []

    for num_ligne, row in enumerate(lignes_excel[1:], start=2):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        code = str(row[0] or "").strip().upper()
        if not code:
            continue

        ligne_obj = par_code.get(code)
        if not ligne_obj:
            erreurs.append(
                {
                    "ligne": num_ligne,
                    "code": code,
                    "message": "Article absent de cette session d'inventaire.",
                }
            )
            continue

        brut_qte = row[4] if len(row) > 4 else None
        qte = _vers_decimal(brut_qte)
        if qte is None or qte < 0:
            erreurs.append(
                {
                    "ligne": num_ligne,
                    "code": code,
                    "message": "La quantité comptée est absente ou invalide.",
                }
            )
            continue

        ligne_obj.stock_compte = qte
        ligne_obj.save(update_fields=["stock_compte", "modifie_le"])
        mises_a_jour += 1

    return {"mises_a_jour": mises_a_jour, "erreurs": erreurs}
