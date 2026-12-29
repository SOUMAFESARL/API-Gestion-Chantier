"""Vues du planning (Gantt), de la courbe en S et de l'import MS Project (.xml).

- `GET /api/v1/projets/{id}/planning/` : arbre actif du projet, dates contractuelles,
  prévues et baseline, indicateurs physiques/temporels, dépendances et état d'éligibilité
  à l'import MS Project.
- `POST /api/v1/projets/{id}/planning/ms-project/analyser/` : analyse sans écriture d'un
  fichier Microsoft Project `.xml`.
- `POST /api/v1/projets/{id}/planning/ms-project/importer/` : import atomique d'un fichier
  Microsoft Project `.xml` dans le découpage et les dépendances du projet.
"""

from decimal import Decimal, InvalidOperation

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.droits import peut_voir_montants
from apps.core.permissions import GardePermissionProjet
from apps.projets.models import Dependance, Projet
from apps.projets.selectors.arbre import charger_arbre
from apps.projets.selectors.arbre_api import COMPLET, visibilite
from apps.projets.services.dependances import respectee
from apps.projets.services.indicateurs_temporels import calendrier_pour_elements
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture
from apps.projets.services.ms_project import (
    analyser_ms_project,
    etat_import_ms_project,
    importer_ms_project,
)
from apps.projets.services.ms_project_export import exporter_ms_project_xml
from apps.projets.services.perimetres import perimetre_de
from apps.projets.services.planning_pdf import (
    ECHELLES_PLANNING_PDF,
    FORMATS_PLANNING_PDF,
    generer_pdf_planning,
)
from apps.projets.services.sante_calculs import calculer_arbre, calculer_temporels_arbre

__all__ = [
    "ProjetCourbeView",
    "ProjetPlanningMsProjectAnalyserView",
    "ProjetPlanningMsProjectExporterView",
    "ProjetPlanningMsProjectImporterView",
    "ProjetPlanningPdfA3View",
    "ProjetPlanningView",
]


# --------------------------------------------------------------------------
# Serializers OpenAPI & réponse
# --------------------------------------------------------------------------
class EtatImportMsProjectSerializer(serializers.Serializer):
    autorise = serializers.BooleanField()
    decoupage_existant = serializers.BooleanField()
    remplacement_requis = serializers.BooleanField()
    motif_blocage = serializers.CharField(allow_null=True)
    peut_voir_montants = serializers.BooleanField(required=False)
    peut_chiffrer = serializers.BooleanField(required=False)


class PlanningCaseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    libelle = serializers.CharField()
    code = serializers.CharField(allow_blank=True)
    numero = serializers.CharField(allow_null=True)
    niveau = serializers.CharField(allow_null=True)
    debut = serializers.DateField(allow_null=True)
    fin = serializers.DateField(allow_null=True)
    debut_prevu = serializers.DateField(allow_null=True)
    fin_prevue = serializers.DateField(allow_null=True)
    debut_baseline = serializers.DateField(allow_null=True)
    fin_baseline = serializers.DateField(allow_null=True)
    avancement = serializers.FloatField(allow_null=True)
    avancement_temporel = serializers.FloatField(allow_null=True)
    delta_retard = serializers.FloatField(allow_null=True)
    statut = serializers.CharField()
    acces = serializers.CharField()
    est_feuille = serializers.BooleanField()
    mode_mesure = serializers.CharField(allow_null=True)
    montant = serializers.IntegerField(allow_null=True)
    enfants = serializers.ListField(child=serializers.DictField())


class PlanningDependanceSerializer(serializers.Serializer):
    """Une flèche du Gantt (`FS`, `SS`, `FF`, `SF`) avec décalage signé en jours ouvrés."""

    id = serializers.UUIDField()
    predecesseur_id = serializers.UUIDField()
    successeur_id = serializers.UUIDField()
    type_lien = serializers.CharField(default="FS")
    decalage_jours = serializers.IntegerField(default=0)
    respectee = serializers.BooleanField(
        allow_null=True,
        help_text="Faux : lien non respecté ; nul : une des dates requises manque.",
    )


class PlanningSerializer(serializers.Serializer):
    aujourdhui = serializers.DateField()
    projet_debut = serializers.DateField(allow_null=True)
    projet_fin = serializers.DateField(allow_null=True)
    unite_avancement = serializers.CharField(default="%")
    import_ms_project = EtatImportMsProjectSerializer()
    cases = PlanningCaseSerializer(many=True)
    dependances = PlanningDependanceSerializer(many=True)


class MsProjectProjetXmlSerializer(serializers.Serializer):
    titre = serializers.CharField(allow_null=True)
    date_debut = serializers.DateField(allow_null=True)
    date_fin = serializers.DateField(allow_null=True)
    date_debut_baseline = serializers.DateField(allow_null=True)
    date_fin_baseline = serializers.DateField(allow_null=True)
    devise_code = serializers.CharField()
    devise_symbole = serializers.CharField()
    taux_conversion_suggere = serializers.FloatField(allow_null=True)
    cout_total_brut = serializers.FloatField(allow_null=True)
    cout_total_fcfa = serializers.IntegerField(allow_null=True)


class MsProjectNiveauSerializer(serializers.Serializer):
    ordre = serializers.IntegerField()
    libelle = serializers.CharField()


class MsProjectTacheSerializer(serializers.Serializer):
    uid = serializers.CharField()
    numero = serializers.CharField()
    libelle = serializers.CharField()
    niveau_ordre = serializers.IntegerField()
    niveau = serializers.CharField()
    debut = serializers.DateField(allow_null=True)
    fin = serializers.DateField(allow_null=True)
    debut_baseline = serializers.DateField(allow_null=True)
    fin_baseline = serializers.DateField(allow_null=True)
    duree_heures = serializers.FloatField(allow_null=True)
    est_jalon = serializers.BooleanField()
    est_feuille = serializers.BooleanField()
    est_actif = serializers.BooleanField()
    pourcentage_xml = serializers.FloatField(allow_null=True)
    cout_brut = serializers.FloatField(allow_null=True)
    cout_fcfa = serializers.IntegerField(allow_null=True)
    enfants = serializers.ListField(child=serializers.DictField())


class MsProjectDependanceSerializer(serializers.Serializer):
    predecesseur_uid = serializers.CharField()
    predecesseur_libelle = serializers.CharField()
    successeur_uid = serializers.CharField()
    successeur_libelle = serializers.CharField()
    type = serializers.CharField()
    decalage_jours = serializers.IntegerField()
    respectee = serializers.BooleanField(allow_null=True)


class MsProjectStatistiquesSerializer(serializers.Serializer):
    total_taches = serializers.IntegerField()
    feuilles = serializers.IntegerField()
    jalons = serializers.IntegerField()
    inactives = serializers.IntegerField()
    taches_chiffrees = serializers.IntegerField()
    dependances_retenues = serializers.IntegerField()
    dependances_ignorees = serializers.IntegerField()


class MsProjectAvertissementSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()


class MsProjectAnalyseResponseSerializer(serializers.Serializer):
    etat_import = EtatImportMsProjectSerializer()
    projet_xml = MsProjectProjetXmlSerializer()
    niveaux = MsProjectNiveauSerializer(many=True)
    taches = MsProjectTacheSerializer(many=True)
    dependances = MsProjectDependanceSerializer(many=True)
    statistiques = MsProjectStatistiquesSerializer()
    avertissements = MsProjectAvertissementSerializer(many=True)


class MsProjectImportResponseSerializer(serializers.Serializer):
    elements_crees = serializers.IntegerField()
    niveaux_crees = serializers.IntegerField()
    dependances_creees = serializers.IntegerField()
    remplacement_effectue = serializers.BooleanField()
    avertissements = MsProjectAvertissementSerializer(many=True)
    planning = PlanningSerializer()


# --------------------------------------------------------------------------
# Helpers internes
# --------------------------------------------------------------------------
def _iso(valeur) -> str | None:
    return valeur.isoformat() if valeur else None


def _dates_contractuelles(element) -> tuple[str | None, str | None]:
    """Baseline si la paire est complète, sinon dates prévues (ISO ou None)."""
    if element.date_debut_baseline and element.date_fin_baseline:
        debut, fin = element.date_debut_baseline, element.date_fin_baseline
    else:
        debut, fin = element.date_debut_prevue, element.date_fin_prevue
    return _iso(debut), _iso(fin)


def _arrondi(valeur) -> float | None:
    return None if valeur is None else round(float(valeur), 1)


def _construire_planning(projet: Projet, utilisateur, request) -> dict:
    arbre = charger_arbre(projet, actifs_seulement=True)
    acces = visibilite(arbre, utilisateur, request)
    aujourdhui = timezone.localdate()
    calendrier = calendrier_pour_elements([projet, *arbre.elements], aujourdhui)
    resultats = calculer_arbre(arbre)
    temporels = calculer_temporels_arbre(arbre, resultats, aujourdhui, calendrier)
    numeros = arbre.numerotation()
    voir_montants = peut_voir_montants(utilisateur, request)

    def case(element):
        debut, fin = _dates_contractuelles(element)
        resultat = resultats.get(element.pk)
        physique = resultat.physique if resultat else None
        temporel = temporels.get(element.pk)
        complet = acces[element.pk] == COMPLET
        niveau = arbre.niveau(element)
        feuille = arbre.est_feuille(element)
        if complet and voir_montants:
            if resultat and resultat.poids is not None:
                montant = int(resultat.poids)
            else:
                montant = element.montant if feuille else element.enveloppe
        else:
            montant = None
        return {
            "id": str(element.pk),
            "libelle": element.libelle,
            "code": element.code or "",
            "numero": numeros.get(element.pk),
            "niveau": niveau.libelle if niveau else None,
            "debut": debut if complet else None,
            "fin": fin if complet else None,
            "debut_prevu": _iso(element.date_debut_prevue) if complet else None,
            "fin_prevue": _iso(element.date_fin_prevue) if complet else None,
            "debut_baseline": _iso(element.date_debut_baseline) if complet else None,
            "fin_baseline": _iso(element.date_fin_baseline) if complet else None,
            "avancement": _arrondi(physique) if complet else None,
            "avancement_temporel": _arrondi(temporel) if complet else None,
            "delta_retard": (
                _arrondi(temporel - physique)
                if complet and temporel is not None and physique is not None
                else None
            ),
            "statut": element.statut,
            "acces": acces[element.pk],
            "est_feuille": feuille,
            "mode_mesure": element.mode_mesure if complet else None,
            "montant": montant,
            "enfants": [case(e) for e in arbre.enfants_actifs(element) if e.pk in acces],
        }

    projet_debut = (
        projet.date_debut_prevue
        or projet.date_debut_baseline
        or projet.date_debut_contractuelle
    )
    projet_fin = (
        projet.date_fin_prevue
        or projet.date_fin_baseline
        or projet.date_fin_contractuelle
    )

    droit_chiffrer = perimetre_de(utilisateur, projet, request).peut("projets.chiffrer")
    import_etat = {
        **etat_import_ms_project(projet),
        "peut_voir_montants": voir_montants,
        "peut_chiffrer": droit_chiffrer,
    }

    donnees = {
        "aujourdhui": aujourdhui.isoformat(),
        "projet_debut": _iso(projet_debut),
        "projet_fin": _iso(projet_fin),
        "unite_avancement": "%",
        "import_ms_project": import_etat,
        "cases": [case(e) for e in arbre.racines() if e.pk in acces],
        # Les flèches entre tâches que la personne voit toutes deux en entier.
        "dependances": [
            {
                "id": lien.pk,
                "predecesseur_id": lien.predecesseur_id,
                "successeur_id": lien.successeur_id,
                "type_lien": lien.type_lien,
                "decalage_jours": lien.decalage_jours,
                "respectee": respectee(
                    arbre.par_id[lien.predecesseur_id],
                    arbre.par_id[lien.successeur_id],
                    type_lien=lien.type_lien,
                    decalage_jours=lien.decalage_jours,
                    calendrier=calendrier,
                ),
            }
            for lien in Dependance.objects.filter(projet=projet)
            if lien.predecesseur_id in arbre.par_id
            and lien.successeur_id in arbre.par_id
            and acces.get(lien.predecesseur_id) == COMPLET
            and acces.get(lien.successeur_id) == COMPLET
        ],
    }
    return PlanningSerializer(donnees).data


def _exiger_permission_ms_project(request, projet: Projet) -> None:
    """L'analyse ou l'import MS Project exige `projets.decouper` ou `projets.planifier` sur
    l'ensemble du projet."""
    perimetre = perimetre_de(request.user, projet, request)
    if perimetre.peut("projets.decouper") or perimetre.peut("projets.planifier"):
        return
    if perimetre.peut_quelque_part("projets.decouper") or perimetre.peut_quelque_part(
        "projets.planifier"
    ):
        raise PermissionDenied(
            _("Cette action porte sur tout le projet : votre périmètre ne le couvre pas.")
        )
    raise PermissionDenied(
        _(
            "Votre rôle sur ce projet n'a pas la permission « projets.decouper » ou "
            "« projets.planifier »."
        )
    )


def _lire_booleen(valeur, *, champ: str = "confirmer_remplacement") -> bool:
    if isinstance(valeur, bool):
        return valeur
    if valeur is None:
        return False
    texte = str(valeur).strip().lower()
    if texte in ("", "false", "0", "no", "non", "off"):
        return False
    if texte in ("true", "1", "yes", "oui", "on"):
        return True
    raise ValidationError({champ: _("Valeur booléenne attendue (true ou false).")})


def _lire_taux_conversion(valeur) -> Decimal:
    if valeur is None:
        return Decimal("1")
    texte = str(valeur).strip().replace(",", ".")
    if not texte:
        return Decimal("1")
    try:
        taux = Decimal(texte)
    except InvalidOperation:
        raise ValidationError(
            {"taux_conversion": _("Le taux de conversion doit être un nombre valide.")}
        ) from None
    if not taux.is_finite() or taux <= 0:
        raise ValidationError(
            {"taux_conversion": _("Le taux de conversion doit être strictement positif.")}
        )
    return taux


# --------------------------------------------------------------------------
# Vues API
# --------------------------------------------------------------------------
class ProjetPlanningView(APIView):
    """`GET /api/v1/projets/{id}/planning/` — données complètes du Gantt."""

    permission_classes = [
        IsAuthenticated,
        GardePermissionProjet.pour("projets.lire"),
    ]

    @extend_schema(
        summary="Données du planning (Gantt) d'un projet",
        tags=["projets"],
        description=(
            "Cases actives de l'arbre imbriquées avec dates contractuelles, prévues et baseline, "
            "pourcentages arrondis à 1 décimale, mode de mesure, indicateur feuille, dépendances "
            "entre tâches, bornes du projet et état d'éligibilité à l'import MS Project. "
            "Le périmètre de lecture s'applique."
        ),
        responses={
            200: PlanningSerializer,
            401: OpenApiResponse(description="Authentification requise."),
            403: OpenApiResponse(description="Accès au projet refusé."),
            404: OpenApiResponse(description="Projet absent ou supprimé."),
        },
    )
    def get(self, request, pk):
        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        return Response(
            _construire_planning(projet, request.user, request),
            status=status.HTTP_200_OK,
        )


class ProjetPlanningMsProjectAnalyserView(APIView):
    """`POST /api/v1/projets/{id}/planning/ms-project/analyser/` — aperçu sans écriture."""

    parser_classes = [MultiPartParser]
    permission_classes = [
        IsAuthenticated,
        GardePermissionProjet.pour("projets.lire"),
    ]

    @extend_schema(
        summary="Analyser un fichier Microsoft Project (.xml) sans écriture",
        tags=["projets"],
        description=(
            "Valide et analyse un fichier Microsoft Project `.xml` (20 Mo max, protection "
            "anti-XXE) afin de prévisualiser les niveaux, tâches, jalons, tâches désactivées, "
            "baselines, coûts éventuels (selon `projets.voir_montants`), dépendances (FS, SS, FF, "
            "SF avec décalage), statistiques et avertissements avant import."
        ),
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "fichier": {"type": "string", "format": "binary"},
                },
                "required": ["fichier"],
            }
        },
        responses={
            200: MsProjectAnalyseResponseSerializer,
            400: OpenApiResponse(description="Fichier absent, invalide ou rejeté."),
            401: OpenApiResponse(description="Authentification requise."),
            403: OpenApiResponse(
                description="Permission projets.decouper ou projets.planifier requise."
            ),
            404: OpenApiResponse(description="Projet absent ou supprimé."),
        },
    )
    def post(self, request, pk):
        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        _exiger_permission_ms_project(request, projet)
        fichier = request.FILES.get("fichier")
        if fichier is None:
            raise ValidationError({"fichier": _("Joignez un fichier MS Project au format .xml.")})
        voir_montants = peut_voir_montants(request.user, request)
        droit_chiffrer = perimetre_de(request.user, projet, request).peut("projets.chiffrer")
        resultat = analyser_ms_project(
            projet,
            fichier,
            peut_voir_montants=voir_montants,
            peut_chiffrer=droit_chiffrer,
        )
        return Response(resultat, status=status.HTTP_200_OK)


class ProjetPlanningMsProjectImporterView(APIView):
    """`POST /api/v1/projets/{id}/planning/ms-project/importer/` — import atomique MS Project."""

    parser_classes = [MultiPartParser]
    permission_classes = [
        IsAuthenticated,
        GardePermissionProjet.pour("projets.lire"),
    ]

    @extend_schema(
        summary="Importer un planning Microsoft Project (.xml) dans le projet",
        tags=["projets"],
        description=(
            "Crée les niveaux, tâches, jalons, baselines et dépendances (FS, SS, FF, SF avec "
            "décalage en jours ouvrés) depuis un fichier Microsoft Project `.xml`. L'import "
            "optionnel des montants (`importer_montants=true`) exige `projets.chiffrer` sur tout "
            "le projet. Bloqué (`import_ms_project_bloque`) si l'exécution du projet a déjà "
            "démarré. Si un découpage non démarré existe déjà, exige `confirmer_remplacement=true` "
            "(`remplacement_decoupage_requis`) et supprime logiquement l'ancien découpage."
        ),
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "fichier": {"type": "string", "format": "binary"},
                    "confirmer_remplacement": {"type": "boolean", "default": False},
                    "importer_montants": {"type": "boolean", "default": False},
                    "taux_conversion": {"type": "number", "default": 1},
                },
                "required": ["fichier"],
            }
        },
        responses={
            201: MsProjectImportResponseSerializer,
            400: OpenApiResponse(description="Fichier absent, invalide ou rejeté."),
            401: OpenApiResponse(description="Authentification requise."),
            403: OpenApiResponse(
                description=(
                    "Permission projets.decouper/projets.planifier (ou projets.chiffrer si "
                    "importer_montants=true) requise."
                )
            ),
            404: OpenApiResponse(description="Projet absent ou supprimé."),
            409: OpenApiResponse(description="Projet clos (lecture seule)."),
            422: OpenApiResponse(
                description=(
                    "Import bloqué (projet démarré) ou confirmation de remplacement requise."
                )
            ),
        },
    )
    def post(self, request, pk):
        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        verifier_statut_projet_pour_ecriture(projet)
        _exiger_permission_ms_project(request, projet)

        fichier = request.FILES.get("fichier")
        if fichier is None:
            raise ValidationError({"fichier": _("Joignez un fichier MS Project au format .xml.")})
        confirmer = _lire_booleen(
            request.data.get("confirmer_remplacement"), champ="confirmer_remplacement"
        )
        importer_montants = _lire_booleen(
            request.data.get("importer_montants"), champ="importer_montants"
        )
        taux_conversion = _lire_taux_conversion(request.data.get("taux_conversion"))

        if importer_montants and not perimetre_de(request.user, projet, request).peut(
            "projets.chiffrer"
        ):
            raise PermissionDenied(
                _(
                    "Importer les montants depuis MS Project exige la permission "
                    "« projets.chiffrer » sur l'ensemble du projet."
                )
            )

        resultat = importer_ms_project(
            projet,
            fichier,
            auteur=request.user,
            confirmer_remplacement=confirmer,
            importer_montants=importer_montants,
            taux_conversion=taux_conversion,
        )
        projet.refresh_from_db()
        planning = _construire_planning(projet, request.user, request)
        return Response(
            {**resultat, "planning": planning},
            status=status.HTTP_201_CREATED,
        )


class PlanningPdfA3RequeteSerializer(serializers.Serializer):
    format_papier = serializers.ChoiceField(
        choices=FORMATS_PLANNING_PDF,
        required=False,
        default="A3",
    )
    echelle = serializers.ChoiceField(
        choices=ECHELLES_PLANNING_PDF,
        required=False,
        default="SEMAINE",
    )
    date_debut = serializers.DateField(required=False, allow_null=True)
    date_fin = serializers.DateField(required=False, allow_null=True)
    elements_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_empty=True,
    )
    vue_exacte = serializers.BooleanField(required=False, default=False)
    afficher_dependances = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        debut = attrs.get("date_debut")
        fin = attrs.get("date_fin")
        if debut and fin and fin < debut:
            raise ValidationError(
                {"date_fin": _("La date de fin doit être postérieure ou égale à la date de début.")}
            )
        return attrs


class ProjetPlanningPdfA3View(APIView):
    """`POST /api/v1/projets/{id}/planning/pdf/` (alias `pdf-a3/`) — impression planning A3 / A4."""

    permission_classes = [IsAuthenticated, GardePermissionProjet.pour("projets.lire")]

    @extend_schema(
        summary="Générer l'impression PDF du planning (A3 ou A4 paysage, marque blanche)",
        tags=["projets"],
        request=PlanningPdfA3RequeteSerializer,
        responses={
            (200, "application/pdf"): OpenApiTypes.BINARY,
            400: OpenApiResponse(description="Paramètres d'impression invalides."),
            401: OpenApiResponse(description="Authentification requise."),
            403: OpenApiResponse(description="Permission projets.lire requise."),
            404: OpenApiResponse(description="Projet absent ou supprimé."),
            422: OpenApiResponse(
                description=(
                    "Période supérieure au plafond d'une page horizontale ou aucune tâche "
                    "imprimable."
                )
            ),
        },
    )
    def post(self, request, pk):
        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        serializer = PlanningPdfA3RequeteSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        donnees = serializer.validated_data
        raw_ids = donnees.get("elements_ids")
        elements_ids = [str(uid) for uid in raw_ids] if raw_ids is not None else None
        pdf_bytes, nom_fichier = generer_pdf_planning(
            projet,
            request.user,
            request,
            format_papier=donnees.get("format_papier", "A3"),
            echelle=donnees.get("echelle", "SEMAINE"),
            date_debut=donnees.get("date_debut"),
            date_fin=donnees.get("date_fin"),
            elements_ids=elements_ids,
            vue_exacte=bool(donnees.get("vue_exacte", False)),
            afficher_dependances=bool(donnees.get("afficher_dependances", True)),
        )
        reponse = HttpResponse(pdf_bytes, content_type="application/pdf")
        reponse["Content-Disposition"] = f'inline; filename="{nom_fichier}"'
        return reponse


class ProjetPlanningMsProjectExporterView(APIView):
    """`GET /api/v1/projets/{id}/planning/ms-project/exporter/` — export XML MSPDI neutre."""

    permission_classes = [IsAuthenticated, GardePermissionProjet.pour("projets.lire")]

    @extend_schema(
        summary="Exporter le planning au format Microsoft Project (.xml)",
        tags=["projets"],
        parameters=[
            OpenApiParameter(
                "inclure_avancement",
                bool,
                required=False,
                description="Inclure le pourcentage d'avancement réel des tâches (défaut: false).",
            ),
            OpenApiParameter(
                "inclure_couts",
                bool,
                required=False,
                description=(
                    "Inclure les coûts prévisionnels (ignoré si l'utilisateur n'a pas accès "
                    "aux montants)."
                ),
            ),
        ],
        responses={
            (200, "application/xml"): OpenApiTypes.BINARY,
            401: OpenApiResponse(description="Authentification requise."),
            403: OpenApiResponse(description="Permission projets.lire requise."),
            404: OpenApiResponse(description="Projet absent ou supprimé."),
        },
    )
    def get(self, request, pk):
        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        inclure_avancement = _lire_booleen(
            request.query_params.get("inclure_avancement"),
            champ="inclure_avancement",
        )
        inclure_couts = _lire_booleen(
            request.query_params.get("inclure_couts"),
            champ="inclure_couts",
        )
        xml_bytes, nom_fichier = exporter_ms_project_xml(
            projet,
            request.user,
            request,
            inclure_avancement=inclure_avancement,
            inclure_couts=inclure_couts,
        )
        reponse = HttpResponse(xml_bytes, content_type="application/xml; charset=utf-8")
        reponse["Content-Disposition"] = f'attachment; filename="{nom_fichier}"'
        return reponse


class ProjetCourbeView(APIView):
    """`GET /api/v1/projets/{id}/courbe/?element=<id>` — la courbe en S des travaux (30/10/2026).

    Le prévu (dates et montants des travaux), le réel (relevés de nuit et valeur du jour) et la fin
    estimée au rythme des 4 dernières semaines, affichée seulement. Sans `element` : l'ensemble des
    travaux du projet. Les éléments d'études (`ETUDE`) sont exclus.
    """

    permission_classes = [IsAuthenticated, GardePermissionProjet.pour("projets.lire")]

    @extend_schema(
        summary="Courbe en S travaux d'un projet ou d'une case travaux",
        tags=["projets"],
        parameters=[
            OpenApiParameter(
                "element",
                str,
                description="Une case travaux ; vide : tous les travaux du projet.",
            )
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request, pk):
        from apps.projets.models import Element
        from apps.projets.services.courbe import courbe

        projet = get_object_or_404(Projet, pk=pk)
        self.check_object_permissions(request, projet)
        element = None
        element_param = request.query_params.get("element") or request.query_params.get(
            "element_id"
        )
        if element_param:
            element = get_object_or_404(
                Element,
                pk=element_param,
                projet=projet,
                est_actif=True,
            )
            arbre = charger_arbre(projet, actifs_seulement=True)
            acces = visibilite(arbre, request.user, request)
            if acces.get(element.pk) != COMPLET:
                raise PermissionDenied("Cette case est en dehors de votre périmètre.")
        return Response(courbe(projet, element))
