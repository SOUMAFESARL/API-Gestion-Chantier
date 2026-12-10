"""Selectors du module « tiers ».

Référentiel unique des acteurs externes (décision H3 du MCD).
"""

from __future__ import annotations

from collections import defaultdict

from django.db.models import Q

from apps.tiers.models import Tiers

__all__ = [
    "historique_achats_du_tiers",
    "lister_articles_fournisseur",
    "lister_tiers",
    "nombre_projets_par_tiers",
    "projets_lies_du_tiers",
    "references_du_tiers",
]


def _normaliser_filtre_actif(est_actif: str | None) -> bool | None:
    """Interprète le paramètre de requête `est_actif`.

    - omis / vide / `"true"` / `"1"` : actifs uniquement (comportement historique des listes) ;
    - `"false"` / `"0"` : inactifs uniquement ;
    - `"all"` / `"tous"` : tous les tiers (actifs et inactifs).
    """
    if est_actif is None:
        return True
    valeur = str(est_actif).strip().lower()
    if valeur in ("", "true", "1", "oui"):
        return True
    if valeur in ("false", "0", "non"):
        return False
    if valeur in ("all", "tous", "toutes", "*"):
        return None
    return True


def lister_tiers(
    *,
    role: str | None = None,
    type_tiers: str | None = None,
    est_actif: str | None = "true",
    recherche: str = "",
):
    """Liste filtrée des tiers de l'entreprise courante, avec leurs rôles préchargés."""
    qs = Tiers.objects.all().prefetch_related("roles")

    filtre_actif = _normaliser_filtre_actif(est_actif)
    if filtre_actif is not None:
        qs = qs.filter(est_actif=filtre_actif)

    if role:
        codes = [c.strip().upper() for c in str(role).split(",") if c.strip()]
        if codes:
            qs = qs.filter(roles__role__in=codes, roles__supprime_le__isnull=True).distinct()

    if type_tiers:
        type_code = str(type_tiers).strip().upper()
        if type_code:
            qs = qs.filter(type_tiers=type_code)

    terme = (recherche or "").strip()
    if terme:
        qs = qs.filter(
            Q(raison_sociale__icontains=terme)
            | Q(telephone__icontains=terme)
            | Q(email__icontains=terme)
            | Q(ville__icontains=terme)
            | Q(rccm__icontains=terme)
            | Q(nif__icontains=terme)
        )

    return qs.order_by("raison_sociale", "id")


def nombre_projets_par_tiers(tiers_ids) -> dict:
    """Nombre de projets distincts liés à chaque tiers, calculé en lot (4 requêtes max)."""
    ids = list(tiers_ids)
    if not ids:
        return {}

    from apps.projets.models import Element, EquipeChantier, Projet
    from apps.stock.models import BonCommande

    projets_par_tiers: dict = defaultdict(set)

    for tiers_id, projet_id in Projet.objects.filter(client_id__in=ids).values_list(
        "client_id", "id"
    ):
        projets_par_tiers[tiers_id].add(projet_id)

    for tiers_id, projet_id in Element.objects.filter(
        titulaire_id__in=ids, projet__supprime_le__isnull=True
    ).values_list("titulaire_id", "projet_id"):
        projets_par_tiers[tiers_id].add(projet_id)

    for tiers_id, projet_id in EquipeChantier.objects.filter(
        entreprise_partenaire_id__in=ids, projet__supprime_le__isnull=True
    ).values_list("entreprise_partenaire_id", "projet_id"):
        projets_par_tiers[tiers_id].add(projet_id)

    for tiers_id, projet_id in BonCommande.objects.filter(
        fournisseur_id__in=ids, projet__supprime_le__isnull=True
    ).values_list("fournisseur_id", "projet_id"):
        projets_par_tiers[tiers_id].add(projet_id)

    return {tid: len(projets_par_tiers.get(tid, set())) for tid in ids}


def projets_lies_du_tiers(tiers: Tiers) -> list[dict]:
    """Projets non supprimés dans lesquels ce tiers intervient, avec ses types de relation."""
    from apps.projets.models import Element, EquipeChantier, Projet
    from apps.stock.models import BonCommande

    relations_par_projet: dict = defaultdict(list)

    def _enregistrer(projet_id, relation: str) -> None:
        if relation not in relations_par_projet[projet_id]:
            relations_par_projet[projet_id].append(relation)

    for pid in Projet.objects.filter(client=tiers).values_list("id", flat=True):
        _enregistrer(pid, "CLIENT_MOA")

    for pid in (
        Element.objects.filter(titulaire=tiers, projet__supprime_le__isnull=True)
        .values_list("projet_id", flat=True)
        .distinct()
    ):
        _enregistrer(pid, "TITULAIRE")

    for pid in (
        EquipeChantier.objects.filter(
            entreprise_partenaire=tiers, projet__supprime_le__isnull=True
        )
        .values_list("projet_id", flat=True)
        .distinct()
    ):
        _enregistrer(pid, "EQUIPE")

    for pid in (
        BonCommande.objects.filter(fournisseur=tiers, projet__supprime_le__isnull=True)
        .values_list("projet_id", flat=True)
        .distinct()
    ):
        _enregistrer(pid, "FOURNISSEUR")

    if not relations_par_projet:
        return []

    projets = Projet.objects.filter(pk__in=relations_par_projet.keys()).order_by(
        "reference", "nom"
    )
    return [
        {
            "id": str(p.pk),
            "reference": p.reference,
            "nom": p.nom,
            "statut": p.statut,
            "ville": p.ville or "",
            "relations": relations_par_projet[p.pk],
        }
        for p in projets
    ]


def references_du_tiers(tiers: Tiers) -> list[str]:
    """Domaines actifs référençant encore ce tiers (bloquant la suppression)."""
    from apps.etudes.models import DossierEtude
    from apps.projets.models import Element, EquipeChantier, PersonneMainOeuvre, Projet
    from apps.stock.models import AchatDirectTerrain, BonCommande, EquipementParc

    references: list[str] = []
    if Projet.objects.filter(client=tiers).exists():
        references.append("projets")
    if Element.objects.filter(titulaire=tiers).exists():
        references.append("elements")
    if EquipeChantier.objects.filter(entreprise_partenaire=tiers).exists():
        references.append("equipes")
    if PersonneMainOeuvre.objects.filter(entreprise_partenaire=tiers).exists():
        references.append("main_oeuvre")
    if BonCommande.objects.filter(fournisseur=tiers).exists():
        references.append("bons_commande")
    if AchatDirectTerrain.objects.filter(fournisseur=tiers).exists():
        references.append("achats_directs")
    if EquipementParc.objects.filter(loueur=tiers).exists():
        references.append("equipements")
    if DossierEtude.objects.filter(tiers_bet=tiers).exists():
        references.append("dossiers_etudes")
    return references


def lister_articles_fournisseur(tiers: Tiers):
    """Articles fournis par ce tiers, avec leur fiche catalogue préchargée."""
    from apps.tiers.models import ArticleFournisseur

    return (
        ArticleFournisseur.objects.filter(tiers=tiers)
        .select_related("article", "tiers")
        .order_by("-est_prefere", "article__code")
    )


def historique_achats_du_tiers(tiers: Tiers, user, request=None) -> list[dict]:
    """Historique des bons de commande et BRV du fournisseur sur les chantiers visibles."""
    from apps.core.droits import peut_voir_montants
    from apps.core.permissions import filtrer_queryset_par_affectations
    from apps.stock.models import BonCommande

    voir_montants = peut_voir_montants(user, request)
    qs = BonCommande.objects.filter(fournisseur=tiers).select_related("projet").prefetch_related(
        "lignes", "receptions"
    )
    qs = filtrer_queryset_par_affectations(qs, user, champ_projet="projet_id", request=request)

    resultat: list[dict] = []
    for bc in qs.order_by("-date_emission", "-cree_le"):
        entree: dict = {
            "projet_id": str(bc.projet_id),
            "projet_nom": bc.projet.nom,
            "bc_id": str(bc.pk),
            "bc_numero": bc.reference,
            "date_bc": bc.date_emission.isoformat() if bc.date_emission else None,
            "statut_bc": bc.statut,
            "receptions": [
                {
                    "id": str(rec.pk),
                    "brv_numero": rec.numero_brv or "",
                    "date_reception": (
                        rec.date_reception.isoformat() if rec.date_reception else None
                    ),
                    "statut": rec.statut,
                }
                for rec in bc.receptions.all()
                if rec.supprime_le is None
            ],
        }
        if voir_montants:
            total = 0
            a_un_prix = False
            for ligne in bc.lignes.all():
                if ligne.supprime_le is None and ligne.prix_unitaire_centimes is not None:
                    a_un_prix = True
                    total += round(float(ligne.quantite_commandee) * ligne.prix_unitaire_centimes)
            entree["montant_total_centimes"] = total if a_un_prix else None
        resultat.append(entree)
    return resultat
