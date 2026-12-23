"""Validation et normalisation des informations complémentaires de la fiche projet."""

from __future__ import annotations

import json
from typing import Any

from rest_framework import serializers

__all__ = [
    "fusionner_informations_protegeant_montants",
    "valider_informations_complementaires",
]

CHAMPS_FINANCIERS_TEXTE: frozenset[str] = frozenset(
    {
        "cout",
        "devise",
        "taux_change",
        "regime",
        "budget_contractuel",
        "etat_imputation",
        "etat_effectif",
        "etat_decaissement",
        "purge_total",
        "purge_engage",
        "purge_paye",
    }
)

COLONNES_FINANCIERES_TABLEAUX: dict[str, frozenset[str]] = {
    "bailleurs": frozenset({"effectif", "decaisse"}),
    "etudes": frozenset({"montant"}),
    "lots": frozenset({"montant"}),
}

CHAMPS_TEXTE: frozenset[str] = frozenset(
    {
        # 1. Identification
        "delegue",
        "tutelle",
        "agence",
        "operateur",
        "numero_fiche",
        "secteur",
        "contact",
        "phase",
        "region",
        "interet",
        # 2. Programme et caractéristiques
        "capacite_projet",
        "capacite_terme",
        "unite_capacite",
        "lits",
        "superficie_ha",
        "perimetre",
        "niveaux",
        "usage",
        "terrain_m2",
        "surface_batie",
        "offre_formation",
        # 3. Calendrier et budget complémentaires
        "date_situation",
        "duree_contrat",
        "reprogrammation",
        "cout",
        "devise",
        "taux_change",
        "regime",
        "budget_contractuel",
        # 4. Financement
        "mode_fin",
        "statut_fin",
        "etat_imputation",
        "etat_effectif",
        "etat_decaissement",
        "procedure",
        "texte_applicable",
        "historique",
        "source_fin",
        "etablissement",
        "contractualisation",
        # 5. Foncier, autorisations et études
        "disponibilite",
        "delimitation",
        "purge_total",
        "purge_engage",
        "purge_paye",
        "titre_foncier",
        "permis_statut",
        "permis_num",
        # 6. Avancement
        "taux_saisi",
        "etat_narratif",
        # 7. Note du chef de projet
        "note_cp",
    }
)

LISTES_TEXTE: frozenset[str] = frozenset({"objectifs", "impacts"})

COLONNES_TABLEAUX: dict[str, tuple[str, ...]] = {
    "bailleurs": ("org", "type", "signature", "limite", "effectif", "decaisse"),
    "etudes": ("nom", "statut", "avancement", "prestataire", "montant"),
    "lots": ("code", "nom", "montant", "avancement", "statut", "prestataire"),
    "difficultes": ("desc", "gravite", "date", "statut"),
    "recos": ("texte", "dest", "echeance"),
    "intervenants": ("role", "org", "lot"),
    "etapes": ("etape", "echeance", "resp"),
}

COLONNES_OPTIONNELLES_TABLEAUX: dict[str, tuple[str, ...]] = {
    "lots": ("element_id", "titulaire_id"),
    "recos": ("responsable_id",),
    "intervenants": ("perimetre", "tiers_id", "element_id"),
}


def valider_informations_complementaires(valeur: Any) -> dict[str, Any]:
    """Valide et nettoie la structure JSON des informations complémentaires d'un projet."""
    if valeur is None or valeur == "":
        return {}
    if isinstance(valeur, str):
        try:
            valeur = json.loads(valeur)
        except ValueError as exc:
            raise serializers.ValidationError(
                "Format JSON invalide pour les informations complémentaires."
            ) from exc
    if not isinstance(valeur, dict):
        raise serializers.ValidationError(
            "Les informations complémentaires doivent être un objet JSON."
        )

    propre: dict[str, Any] = {}

    # 1. Champs scalaires
    for cle in CHAMPS_TEXTE:
        if cle in valeur and valeur[cle] is not None:
            propre[cle] = str(valeur[cle]).strip()[:5000]

    # 2. Listes de chaînes (objectifs, impacts)
    for cle in LISTES_TEXTE:
        if cle in valeur:
            brute = valeur[cle]
            if not isinstance(brute, list):
                raise serializers.ValidationError(f"La rubrique « {cle} » doit être une liste.")
            propre[cle] = [
                str(item).strip()[:1000]
                for item in brute[:50]
                if item is not None and str(item).strip()
            ]

    # 3. Coordonnateur du projet (équipe publique)
    if "coordonnateur" in valeur and valeur["coordonnateur"] is not None:
        coord = valeur["coordonnateur"]
        if not isinstance(coord, dict):
            raise serializers.ValidationError("Le champ « coordonnateur » doit être un objet.")
        propre["coordonnateur"] = {
            "nom": str(coord.get("nom") or "").strip()[:200],
            "tel": str(coord.get("tel") or "").strip()[:60],
            "email": str(coord.get("email") or "").strip()[:200],
        }

    # 4. Tableaux éditables
    for cle_tbl, colonnes in COLONNES_TABLEAUX.items():
        if cle_tbl in valeur and valeur[cle_tbl] is not None:
            lignes = valeur[cle_tbl]
            if not isinstance(lignes, list):
                raise serializers.ValidationError(
                    f"Le tableau « {cle_tbl} » doit être une liste de lignes."
                )
            lignes_propres: list[dict[str, str]] = []
            colonnes_opt = COLONNES_OPTIONNELLES_TABLEAUX.get(cle_tbl, ())
            for ligne in lignes[:100]:
                if not isinstance(ligne, dict):
                    continue
                normalisee = {col: str(ligne.get(col) or "").strip()[:1000] for col in colonnes}
                for col in colonnes_opt:
                    if col in ligne and ligne.get(col) is not None:
                        val_opt = str(ligne.get(col) or "").strip()[:1000]
                        if val_opt:
                            normalisee[col] = val_opt
                if any(normalisee.values()):
                    lignes_propres.append(normalisee)
            propre[cle_tbl] = lignes_propres

    return propre


def fusionner_informations_protegeant_montants(
    existant: dict[str, Any],
    nouveau: dict[str, Any],
    *,
    montants_visibles: bool,
) -> dict[str, Any]:
    """Fusionne `informations_complementaires` sans écraser les montants si `!voir_montants`."""
    base = existant if isinstance(existant, dict) else {}
    if montants_visibles:
        return {**base, **nouveau}

    fusion = dict(base)
    for cle, val in nouveau.items():
        if cle in CHAMPS_FINANCIERS_TEXTE:
            # Un profil sans `voir_montants` ne peut ni créer ni écraser un champ financier.
            continue
        if cle in COLONNES_FINANCIERES_TABLEAUX and isinstance(val, list):
            cols_prot = COLONNES_FINANCIERES_TABLEAUX[cle]
            anciennes = base.get(cle) if isinstance(base.get(cle), list) else []
            par_cle = {}
            for idx, anc in enumerate(anciennes):
                if isinstance(anc, dict):
                    cle_ligne = (
                        anc.get("element_id")
                        or anc.get("code")
                        or anc.get("nom")
                        or anc.get("org")
                        or f"#{idx}"
                    )
                    par_cle[str(cle_ligne)] = anc
            lignes_fusionnees = []
            for idx, lig in enumerate(val):
                if not isinstance(lig, dict):
                    continue
                cle_ligne = (
                    lig.get("element_id")
                    or lig.get("code")
                    or lig.get("nom")
                    or lig.get("org")
                    or f"#{idx}"
                )
                anc = par_cle.get(str(cle_ligne), {})
                copie = {k: v for k, v in lig.items() if k not in cols_prot}
                for col in cols_prot:
                    if col in anc:
                        copie[col] = anc[col]
                lignes_fusionnees.append(copie)
            fusion[cle] = lignes_fusionnees
            continue
        fusion[cle] = val
    return fusion
