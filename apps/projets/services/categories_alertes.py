"""Service de résolution et validation mathématique des catégories d'alertes."""

from __future__ import annotations

from decimal import Decimal
from typing import Iterable

from django.conf import settings

from apps.core.exceptions import ErreurMetier
from apps.projets.models.categorie_alerte import (
    CategorieAlerte,
    ModeleCategorieAlerte,
    TypeAlerteConfig,
)

__all__ = [
    "categories_effectives",
    "evaluer_categorie_retard",
    "seuil_sante_effectif",
    "valider_intervalles_sans_chevauchement",
]


def valider_intervalles_sans_chevauchement(
    elements: Iterable[tuple[Decimal, Decimal | None, str]],
) -> None:
    """Vérifie qu'aucun intervalle [seuil_min, seuil_max) ne se chevauche.

    Les trous (écarts sans alerte entre deux intervalles) sont explicitement autorisés.
    """
    tries = sorted(elements, key=lambda t: (t[0], Decimal("Infinity") if t[1] is None else t[1]))
    precedent_max: Decimal | None = None
    precedent_libelle = ""
    a_precedent = False

    for min_val, max_val, libelle in tries:
        if max_val is not None and max_val <= min_val:
            raise ErreurMetier(
                f"L'intervalle de « {libelle} » est invalide : le maximum doit être supérieur au minimum."
            )
        if a_precedent:
            if precedent_max is None or min_val < precedent_max:
                raise ErreurMetier(
                    f"Chevauchement d'intervalles détecté entre « {precedent_libelle} » et « {libelle} »."
                )
        precedent_max = max_val
        precedent_libelle = libelle
        a_precedent = True


def categories_effectives(projet, type_alerte: str = TypeAlerteConfig.RETARD) -> list[dict]:
    """Résout les catégories actives : Projet → Entreprise → Défaut Plateforme → Réglages."""
    # 1. Surcharge projet
    qs_proj = list(
        CategorieAlerte.objects.filter(
            projet=projet,
            type_alerte=type_alerte,
            est_actif=True,
            supprime_le__isnull=True,
        ).order_by("seuil_min", "ordre")
    )
    if qs_proj:
        return [
            {
                "code": c.code,
                "libelle": c.libelle,
                "seuil_min": float(c.seuil_min),
                "seuil_max": float(c.seuil_max) if c.seuil_max is not None else None,
                "roles_destinataires": list(c.roles_destinataires or []),
            }
            for c in qs_proj
        ]

    # 2. Personnalisation entreprise
    qs_ent = list(
        CategorieAlerte.objects.filter(
            entreprise_id=projet.entreprise_id,
            projet__isnull=True,
            type_alerte=type_alerte,
            est_actif=True,
            supprime_le__isnull=True,
        ).order_by("seuil_min", "ordre")
    )
    if qs_ent:
        return [
            {
                "code": c.code,
                "libelle": c.libelle,
                "seuil_min": float(c.seuil_min),
                "seuil_max": float(c.seuil_max) if c.seuil_max is not None else None,
                "roles_destinataires": list(c.roles_destinataires or []),
            }
            for c in qs_ent
        ]

    # 3. Défauts plateforme (Super Admin)
    qs_plat = list(
        ModeleCategorieAlerte.objects.filter(
            type_alerte=type_alerte,
            est_actif=True,
            supprime_le__isnull=True,
        ).order_by("seuil_min", "ordre")
    )
    if qs_plat:
        return [
            {
                "code": c.code,
                "libelle": c.libelle,
                "seuil_min": float(c.seuil_min),
                "seuil_max": float(c.seuil_max) if c.seuil_max is not None else None,
                "roles_destinataires": list(c.roles_destinataires or []),
            }
            for c in qs_plat
        ]

    # 4. Valeurs historiques par défaut
    if type_alerte == TypeAlerteConfig.RETARD:
        s_mod = float(settings.F3_SEUILS_RETARD_PTS["MODERE"])
        s_ele = float(settings.F3_SEUILS_RETARD_PTS["ELEVE"])
        s_cri = float(settings.F3_SEUILS_RETARD_PTS["CRITIQUE"])
        return [
            {"code": "MODERE", "libelle": "Modéré", "seuil_min": s_mod, "seuil_max": s_ele, "roles_destinataires": []},
            {"code": "ELEVE", "libelle": "Élevé", "seuil_min": s_ele, "seuil_max": s_cri, "roles_destinataires": []},
            {"code": "CRITIQUE", "libelle": "Critique", "seuil_min": s_cri, "seuil_max": None, "roles_destinataires": []},
        ]
    if type_alerte == TypeAlerteConfig.SANTE:
        return [
            {
                "code": "CRITIQUE",
                "libelle": "Santé critique",
                "seuil_min": 0.0,
                "seuil_max": float(settings.F3_SEUIL_INDICE_SANTE_CRITIQUE),
                "roles_destinataires": [],
            }
        ]
    return [
        {"code": "ELEVE", "libelle": "Jalon manqué", "seuil_min": 0.0, "seuil_max": None, "roles_destinataires": []}
    ]


def evaluer_categorie_retard(delta: float, categories: list[dict]) -> dict | None:
    """Retourne la catégorie correspondant strictement à un écart de retard donné."""
    for cat in categories:
        s_min = cat["seuil_min"]
        s_max = cat["seuil_max"]
        if delta > s_min and (s_max is None or delta <= s_max):
            return cat
    return None


def seuil_sante_effectif(projet) -> float:
    cats = categories_effectives(projet, TypeAlerteConfig.SANTE)
    if cats and cats[0]["seuil_max"] is not None:
        return float(cats[0]["seuil_max"])
    return float(settings.F3_SEUIL_INDICE_SANTE_CRITIQUE)
