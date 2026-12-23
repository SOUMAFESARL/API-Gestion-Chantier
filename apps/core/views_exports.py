"""Vue centralisée d'export CSV/XLSX côté serveur des grandes listes, avec audit."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.db.models import Q
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.droits import est_dg, peut_voir_montants
from apps.core.exceptions import ErreurMetier
from apps.core.permissions import (
    obtenir_portee_role,
    obtenir_projets_ids_actifs_utilisateur,
)
from apps.core.services.export_listes import (
    PLAFOND_EXPORT_LIGNES,
    generer_csv,
    generer_xlsx,
    journaliser_export,
)

__all__ = ["ExportListeServeurView"]

RESSOURCES_EXPORTABLES = (
    "projets",
    "documents",
    "rapports",
    "tiers",
    "articles",
    "mouvements",
    "equipes",
    "main-oeuvre",
    "etudes",
    "alertes",
)


def _date_txt(valeur: Any) -> str:
    if not valeur:
        return ""
    if hasattr(valeur, "isoformat"):
        return valeur.isoformat()[:10]
    return str(valeur)


def _montant_txt(centimes: Any) -> str:
    if centimes is None:
        return ""
    return f"{round(centimes / 100):,}".replace(",", " ")


def _projets_autorises_ids(user, request) -> set | None:
    """Retourne `None` si accès entreprise complet, sinon l'ensemble des UUID accessibles."""
    if (
        getattr(user, "is_superuser", False)
        or est_dg(user)
        or obtenir_portee_role(user) == "ENTREPRISE"
    ):
        return None
    return set(obtenir_projets_ids_actifs_utilisateur(user, request=request))


def _verifier_permission(user, code_module: str, request) -> None:
    from apps.core.droits import a_permission

    if getattr(user, "is_superuser", False) or est_dg(user):
        return
    if not a_permission(user, code_module, request=request):
        from rest_framework.exceptions import PermissionDenied

        raise PermissionDenied("Vous n'avez pas la permission d'exporter ces données.")


def _exporter_projets(request, voir_montants: bool, projets_ids: set | None):
    from apps.projets.models import Projet

    _verifier_permission(request.user, "projets.lire", request)
    qs = Projet.objects.all().order_by("-cree_le")
    if projets_ids is not None:
        qs = qs.filter(pk__in=projets_ids)
    statut = (request.query_params.get("statut") or "").strip().upper()
    if statut:
        qs = qs.filter(statut=statut)
    recherche = (
        request.query_params.get("q") or request.query_params.get("recherche") or ""
    ).strip()
    if recherche:
        qs = qs.filter(Q(nom__icontains=recherche) | Q(reference__icontains=recherche))

    entetes = [
        "Référence",
        "Nom",
        "Nature",
        "Ville",
        "Statut",
        "Date début prévue",
        "Date fin prévue",
        "Date réelle début",
        "Date réelle fin",
        "Avancement (%)",
    ]
    if voir_montants:
        entetes.extend(["Budget initial (FCFA)", "Avenants (FCFA)"])

    lignes = []
    for p in qs[:PLAFOND_EXPORT_LIGNES]:
        row = [
            p.reference,
            p.nom,
            p.nature_projet,
            p.ville,
            p.statut,
            _date_txt(p.date_debut_prevue),
            _date_txt(p.date_fin_prevue),
            _date_txt(p.date_debut_reelle),
            _date_txt(p.date_fin_reelle),
            float(p.avancement_reel or 0),
        ]
        if voir_montants:
            row.extend(
                [
                    _montant_txt(p.budget_initial_montant),
                    _montant_txt(p.montant_avenants),
                ]
            )
        lignes.append(row)
    return "Projets", entetes, lignes


def _exporter_documents(request, voir_montants: bool, projets_ids: set | None):
    from apps.ged.models import Document

    _verifier_permission(request.user, "ged.lire", request)
    qs = Document.objects.select_related("projet", "element", "createur").order_by("-cree_le")
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    categorie = (request.query_params.get("categorie") or "").strip().upper()
    if categorie:
        qs = qs.filter(categorie=categorie)
    recherche = (
        request.query_params.get("q") or request.query_params.get("recherche") or ""
    ).strip()
    if recherche:
        qs = qs.filter(Q(nom__icontains=recherche) | Q(description__icontains=recherche))

    entetes = [
        "Projet",
        "Nom du document",
        "Catégorie",
        "Catégorie photo",
        "Élément",
        "Référence",
        "Créateur",
        "Date réelle ajout",
    ]
    lignes = [
        [
            d.projet.nom if d.projet_id else "",
            d.nom,
            d.categorie,
            d.categorie_photo,
            d.element.libelle if d.element_id else "",
            "Oui" if d.est_reference else "Non",
            d.createur.nom_complet if d.createur_id else "",
            _date_txt(d.cree_le),
        ]
        for d in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "Documents", entetes, lignes


def _exporter_rapports(request, voir_montants: bool, projets_ids: set | None):
    from apps.chantier.models import RapportJournalier

    _verifier_permission(request.user, "rapports.lire", request)
    qs = RapportJournalier.objects.select_related("projet", "auteur").order_by("-date_rapport")
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    statut = (request.query_params.get("statut") or "").strip().upper()
    if statut:
        qs = qs.filter(statut=statut)

    entetes = [
        "Projet",
        "Date réelle",
        "Poste",
        "Statut",
        "Auteur",
        "Météo",
        "Effectif présent",
        "Observations",
    ]
    lignes = [
        [
            r.projet.nom if r.projet_id else "",
            _date_txt(r.date_rapport),
            r.poste,
            r.statut,
            r.auteur.nom_complet if r.auteur_id else "",
            r.meteo,
            r.effectif_present or 0,
            r.observations,
        ]
        for r in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "Rapports", entetes, lignes


def _exporter_tiers(request, voir_montants: bool, projets_ids: set | None):
    from apps.tiers.models import Tiers

    _verifier_permission(request.user, "tiers.lire", request)
    qs = Tiers.objects.all().order_by("raison_sociale")
    recherche = (
        request.query_params.get("q") or request.query_params.get("recherche") or ""
    ).strip()
    if recherche:
        qs = qs.filter(Q(raison_sociale__icontains=recherche) | Q(email__icontains=recherche))
    entetes = ["Raison sociale", "Type", "RCCM", "NIF", "Téléphone", "Email", "Ville", "Actif"]
    lignes = [
        [
            t.raison_sociale,
            t.type_tiers,
            t.rccm,
            t.nif,
            t.telephone,
            t.email,
            t.ville,
            "Oui" if t.est_actif else "Non",
        ]
        for t in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "Tiers", entetes, lignes


def _exporter_articles(request, voir_montants: bool, projets_ids: set | None):
    from apps.stock.models import ArticleCatalogue

    _verifier_permission(request.user, "stock.lire", request)
    qs = ArticleCatalogue.objects.all().order_by("code")
    entetes = ["Code", "Désignation", "Catégorie", "Famille", "Unité", "Seuil alerte", "Actif"]
    if voir_montants:
        entetes.append("Prix indicatif (FCFA)")
    lignes = []
    for a in qs[:PLAFOND_EXPORT_LIGNES]:
        row = [
            a.code,
            a.designation,
            a.categorie,
            a.famille,
            a.unite_mesure,
            float(a.seuil_alerte_defaut or 0),
            "Oui" if a.est_actif else "Non",
        ]
        if voir_montants:
            row.append(_montant_txt(a.prix_unitaire_indicatif_centimes))
        lignes.append(row)
    return "Articles", entetes, lignes


def _exporter_mouvements(request, voir_montants: bool, projets_ids: set | None):
    from apps.stock.models import MouvementStock

    _verifier_permission(request.user, "stock.lire", request)
    qs = MouvementStock.objects.select_related("projet", "article", "auteur").order_by(
        "-date_mouvement"
    )
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    entetes = [
        "Date réelle",
        "Projet",
        "Article",
        "Type",
        "Source",
        "Quantité",
        "Référence",
        "Auteur",
    ]
    if voir_montants:
        entetes.append("Coût unitaire (FCFA)")
    lignes = []
    for m in qs[:PLAFOND_EXPORT_LIGNES]:
        row = [
            _date_txt(m.date_mouvement),
            m.projet.nom if m.projet_id else "",
            m.article.designation if m.article_id else "",
            m.type_mouvement,
            m.source,
            float(m.quantite or 0),
            m.reference_piece,
            m.auteur.nom_complet if m.auteur_id else "",
        ]
        if voir_montants:
            row.append(_montant_txt(m.cout_unitaire_centimes))
        lignes.append(row)
    return "Mouvements", entetes, lignes


def _exporter_equipes(request, voir_montants: bool, projets_ids: set | None):
    from apps.projets.models import EquipeChantier

    _verifier_permission(request.user, "projets.lire", request)
    qs = EquipeChantier.objects.select_related("projet", "entreprise_partenaire").order_by("nom")
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    entetes = ["Projet", "Équipe", "Corps d'état", "Entreprise", "Active"]
    lignes = [
        [
            e.projet.nom if e.projet_id else "",
            e.nom,
            e.corps_etat,
            e.entreprise_partenaire.raison_sociale if e.entreprise_partenaire_id else "Interne",
            "Oui" if e.est_actif else "Non",
        ]
        for e in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "Equipes", entetes, lignes


def _exporter_main_oeuvre(request, voir_montants: bool, projets_ids: set | None):
    from apps.projets.models import PersonneMainOeuvre

    _verifier_permission(request.user, "projets.lire", request)
    qs = PersonneMainOeuvre.objects.select_related("entreprise_partenaire").order_by(
        "nom", "prenom"
    )
    entetes = ["Nom", "Prénom", "Métier", "Téléphone", "Entreprise", "Actif"]
    lignes = [
        [
            p.nom,
            p.prenom,
            p.metier,
            p.telephone,
            p.entreprise_partenaire.raison_sociale if p.entreprise_partenaire_id else "Interne",
            "Oui" if p.est_actif else "Non",
        ]
        for p in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "MainOeuvre", entetes, lignes


def _exporter_etudes(request, voir_montants: bool, projets_ids: set | None):
    from apps.etudes.models import DossierEtude

    _verifier_permission(request.user, "etudes.lire", request)
    qs = DossierEtude.objects.select_related("projet", "tiers_bet").order_by("-cree_le")
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    entetes = [
        "Projet",
        "Référence",
        "Titre",
        "Bureau d'études",
        "Version",
        "Étape courante",
        "Statut",
        "Date réelle validation BPE",
    ]
    if voir_montants:
        entetes.append("Honoraires (FCFA)")
    lignes = []
    for d in qs[:PLAFOND_EXPORT_LIGNES]:
        row = [
            d.projet.nom if d.projet_id else "",
            d.reference,
            d.titre,
            d.tiers_bet.raison_sociale if d.tiers_bet_id else "",
            d.numero_version_courante,
            d.etape_courante,
            d.statut,
            _date_txt(d.date_validation_finale),
        ]
        if voir_montants:
            row.append(_montant_txt(d.cout_prestataire_centimes))
        lignes.append(row)
    return "Etudes", entetes, lignes


def _exporter_alertes(request, voir_montants: bool, projets_ids: set | None):
    from apps.projets.models import AlerteRetard

    _verifier_permission(request.user, "projets.lire", request)
    qs = AlerteRetard.objects.select_related("projet", "element").order_by("-date_detection")
    if projets_ids is not None:
        qs = qs.filter(projet_id__in=projets_ids)
    projet_id = request.query_params.get("projet") or request.query_params.get("projet_id")
    if projet_id:
        qs = qs.filter(projet_id=projet_id)
    entetes = [
        "Projet",
        "Tâche / Lot",
        "Niveau",
        "Statut",
        "Écart (pts)",
        "Indice santé",
        "Date détection",
    ]
    lignes = [
        [
            a.projet.nom if a.projet_id else "",
            a.element.libelle if a.element_id else "",
            a.niveau,
            a.statut,
            float(a.delta_pts or 0),
            float(a.indice_sante or 0),
            _date_txt(a.date_detection),
        ]
        for a in qs[:PLAFOND_EXPORT_LIGNES]
    ]
    return "Alertes", entetes, lignes


_HANDLERS = {
    "projets": _exporter_projets,
    "documents": _exporter_documents,
    "rapports": _exporter_rapports,
    "tiers": _exporter_tiers,
    "articles": _exporter_articles,
    "mouvements": _exporter_mouvements,
    "equipes": _exporter_equipes,
    "main-oeuvre": _exporter_main_oeuvre,
    "etudes": _exporter_etudes,
    "alertes": _exporter_alertes,
}


class ExportListeServeurView(APIView):
    """`GET /api/v1/exports/{ressource}/?format=xlsx|csv` — export audité côté serveur."""

    permission_classes = [IsAuthenticated]

    def perform_content_negotiation(self, request, force=False):
        # Empêche DRF d'interpréter ?format=csv|xlsx comme un suffixe de renderer inexistant (404).
        renderers = self.get_renderers()
        return (renderers[0], renderers[0].media_type)

    @extend_schema(
        tags=["exports"],
        parameters=[
            OpenApiParameter("format", str, description="xlsx (défaut) ou csv."),
            OpenApiParameter("projet", str, description="Filtrer sur un projet (UUID)."),
            OpenApiParameter("categorie", str, description="Filtrer par catégorie (documents)."),
            OpenApiParameter("statut", str, description="Filtrer par statut."),
            OpenApiParameter("q", str, description="Recherche textuelle."),
        ],
        responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
        summary="Exporter une grande liste côté serveur (CSV/XLSX) avec trace d'audit",
    )
    def get(self, request, ressource: str):
        cle = (ressource or "").strip().lower()
        handler = _HANDLERS.get(cle)
        if handler is None:
            return Response(
                {
                    "detail": (
                        f"Ressource d'export inconnue : « {ressource} ». "
                        f"Ressources valides : {', '.join(RESSOURCES_EXPORTABLES)}."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        fmt = (request.query_params.get("format") or "xlsx").strip().lower()
        if fmt not in ("xlsx", "csv"):
            raise ErreurMetier("Le format demandé doit être « xlsx » ou « csv ».")

        voir_montants = peut_voir_montants(request.user, request)
        projets_ids = _projets_autorises_ids(request.user, request)
        titre, entetes, lignes = handler(request, voir_montants, projets_ids)

        filtres = {k: v for k, v in request.query_params.items() if k != "format"}
        journaliser_export(
            request,
            cle,
            format_export=fmt,
            nb_lignes=len(lignes),
            filtres=filtres,
        )

        horodatage = date.today().isoformat()
        nom_fichier = f"export-{cle}-{horodatage}.{fmt}"
        if fmt == "csv":
            contenu = generer_csv(entetes, lignes)
            content_type = "text/csv; charset=utf-8"
        else:
            contenu = generer_xlsx(titre, entetes, lignes)
            content_type = (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

        reponse = HttpResponse(contenu, content_type=content_type)
        reponse["Content-Disposition"] = f'attachment; filename="{nom_fichier}"'
        reponse["X-Export-Lignes"] = str(len(lignes))
        return reponse
