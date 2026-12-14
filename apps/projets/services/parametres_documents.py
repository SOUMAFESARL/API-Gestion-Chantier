"""Résolution de l'en-tête et du pied des documents en lignes prêtes à imprimer.

Le navigateur dessine le PDF ; il ne connaît ni les libellés (« RCCM : … ») ni
l'endroit où l'entreprise range ses téléphones. Le serveur lui rend donc le
réglage ET ce que le réglage donne aujourd'hui, avec les valeurs de l'entreprise.
"""

from __future__ import annotations

from django.core.files.storage import default_storage

from apps.entreprises.services.telephones import formater_telephone_affichage
from apps.projets.models.parametres_documents import ParametresDocuments

__all__ = ["resoudre_documents", "valeurs_mentions"]


def _telephone_principal(entreprise) -> str:
    """Numéro principal de l'entreprise, à défaut le numéro de contact recopié."""
    principal = (
        entreprise.telephones.filter(est_principal=True, supprime_le__isnull=True)
        .order_by("ordre")
        .first()
    )
    if principal is not None:
        return principal.numero
    return (entreprise.telephone_contact or "").strip()


def valeurs_mentions(entreprise) -> dict[str, str]:
    """Ligne imprimable de chaque code de mention (chaîne vide = rien à imprimer)."""

    def propre(valeur) -> str:
        return " ".join(str(valeur or "").split())

    def avec_libelle(libelle: str, valeur) -> str:
        valeur = propre(valeur)
        return f"{libelle} : {valeur}" if valeur else ""

    telephone = formater_telephone_affichage(_telephone_principal(entreprise))

    return {
        "raison_sociale": propre(entreprise.raison_sociale),
        "nom_commercial": propre(entreprise.nom_commercial),
        "rccm": avec_libelle("RCCM", entreprise.rccm),
        "nif": avec_libelle("NIF", entreprise.nif),
        "adresse": propre(entreprise.adresse),
        "ville": propre(entreprise.ville),
        "telephone": avec_libelle("Tél", telephone),
        "email": avec_libelle("Email", entreprise.email_contact),
        "site_web": avec_libelle("Site web", getattr(entreprise, "site_web", "")),
    }


def _lignes(codes: list[str], valeurs: dict[str, str], texte_libre: str) -> list[str]:
    lignes = [valeurs.get(code, "") for code in codes]
    lignes.append(" ".join((texte_libre or "").split()))
    return [ligne for ligne in lignes if ligne]


def _url_logo(entreprise, request) -> str | None:
    # L'original recadré sert aux documents (voir `EntrepriseSerializer`).
    cle = entreprise.logo_original or entreprise.logo
    if not cle:
        return None
    url = default_storage.url(cle)
    return request.build_absolute_uri(url) if request is not None else url


def _placement_de(
    placements: dict | None,
    cle: str,
    defaut_h: str,
    defaut_v: str,
) -> dict[str, str]:
    brut = (placements or {}).get(cle) if isinstance(placements, dict) else None
    if isinstance(brut, dict):
        return {
            "h": brut.get("h") or defaut_h,
            "v": brut.get("v") or defaut_v,
        }
    return {"h": defaut_h, "v": defaut_v}


def _elements(
    codes: list[str],
    valeurs: dict[str, str],
    texte_libre: str,
    placements: dict | None,
    defaut_h: str,
    defaut_v: str,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for code in codes:
        texte = valeurs.get(code, "")
        if texte:
            pos = _placement_de(placements, code, defaut_h, defaut_v)
            items.append({"code": code, "texte": texte, "h": pos["h"], "v": pos["v"]})
    libre = " ".join((texte_libre or "").split())
    if libre:
        pos = _placement_de(placements, "texte_libre", defaut_h, defaut_v)
        items.append({"code": "texte_libre", "texte": libre, "h": pos["h"], "v": pos["v"]})
    return items


def resoudre_documents(
    parametres: ParametresDocuments, entreprise, request=None
) -> dict:
    """`{entete: {logo_url, logo_placement, lignes, elements}, pied: {lignes, elements}}`."""
    valeurs = valeurs_mentions(entreprise)
    entete_h = getattr(parametres, "entete_alignement", "GAUCHE") or "GAUCHE"
    entete_v = getattr(parametres, "entete_position_logo", "HAUT") or "HAUT"
    pied_h = getattr(parametres, "pied_alignement", "GAUCHE") or "GAUCHE"
    pied_v = getattr(parametres, "pied_position", "BAS") or "BAS"
    entete_placements = getattr(parametres, "entete_placements", None)
    pied_placements = getattr(parametres, "pied_placements", None)

    return {
        "entete": {
            "logo_url": _url_logo(entreprise, request) if parametres.entete_afficher_logo else None,
            "logo_placement": _placement_de(entete_placements, "logo", entete_h, entete_v),
            "lignes": _lignes(parametres.entete_mentions, valeurs, parametres.entete_texte_libre),
            "elements": _elements(
                parametres.entete_mentions,
                valeurs,
                parametres.entete_texte_libre,
                entete_placements,
                entete_h,
                "HAUT",
            ),
        },
        "pied": {
            "lignes": _lignes(parametres.pied_mentions, valeurs, parametres.pied_texte_libre),
            "elements": _elements(
                parametres.pied_mentions,
                valeurs,
                parametres.pied_texte_libre,
                pied_placements,
                pied_h,
                pied_v,
            ),
        },
    }
