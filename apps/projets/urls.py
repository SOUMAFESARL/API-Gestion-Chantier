"""Routes pour l'application projets."""

from django.urls import path, re_path

from apps.projets.views.categories_alertes import (
    CategorieAlerteDetailView,
    CategorieAlerteListCreateView,
)
from apps.projets.views import (
    AlerteRetardIgnorerView,
    AlerteRetardListView,
    AlerteRetardPrendreEnChargeView,
    AlerteRetardResoudreView,
    ArretChantierDetailView,
    MeteoProjetView,
    ProjetArretChantierListCreateView,
    ProjetConfigurationView,
    ProjetContratsView,
    ProjetCourbeView,
    ProjetDetailView,
    ProjetListCreateView,
    ProjetOrdreServiceView,
    ProjetPlanningMsProjectAnalyserView,
    ProjetPlanningMsProjectExporterView,
    ProjetPlanningMsProjectImporterView,
    ProjetPlanningPdfA3View,
    ProjetPlanningView,
    ProjetSanteApercuView,
    ProjetSanteDetailView,
    ProjetSanteHistoriqueView,
    ReferentielVillesView,
    TableauDeBordView,
)
from apps.projets.views.affectation import (
    CollaborateursAffectablesView,
    ProjetAffectationDetailView,
    ProjetAffectationListCreateView,
    ProjetChefChantierView,
    ProjetRemplacerView,
)
from apps.projets.views.avenants import (
    AvenantDetailView,
    AvenantDocumentView,
    AvenantOrdreServiceView,
    ProjetAvenantProchainNumeroView,
    ProjetAvenantsView,
)
from apps.projets.views.calendrier import (
    CalendrierEntrepriseView,
    EquipeRotationView,
    ExceptionCalendrierDetailView,
    ExceptionCalendrierListCreateView,
    ProjetCalendrierView,
    SemaineTypeView,
)
from apps.projets.views.decoupage import (
    ElementCloturerView,
    ElementDeplacerView,
    ElementDesactiverView,
    ElementDetaillerView,
    ElementDetailView,
    ElementDupliquerView,
    ElementHistoriqueView,
    ElementMesureView,
    ElementPlanifierView,
    ElementReactiverView,
    ElementRouvrirView,
    ElementSuspendreView,
    ListeDetailView,
    ListeModeleExcelView,
    ListesView,
    ListeValeursImporterView,
    ListeValeursView,
    ModeleDetailView,
    ModeleExcelDecoupageView,
    ModeleImporterFichierView,
    ModelePersonnaliserView,
    ModelesView,
    ProjetArbreView,
    ProjetDecoupageExporterView,
    ProjetDecoupageImporterView,
    ProjetDecoupageModeleExcelView,
    ProjetDecoupageView,
    ProjetDqeAppliquerView,
    ProjetDqeView,
    ProjetElementsView,
    ProjetNiveauDetailView,
    ProjetNiveauxInsererView,
    ProjetNiveauxView,
    ProjetTableauVerifierView,
    ValeurListeDetailView,
)
from apps.projets.views.dependances import DependanceDetailView, ElementDependancesView
from apps.projets.views.equipe import (
    MainOeuvreDetailView,
    MainOeuvreImportAppliquerView,
    MainOeuvreImportModeleView,
    MainOeuvreImportVerifierView,
    MainOeuvreListCreateView,
    MainOeuvreUtilisateursView,
    ProjetEquipeAffectationDetailView,
    ProjetEquipeAffectationView,
    ProjetEquipeCopierView,
    ProjetEquipeDetailView,
    ProjetEquipeListCreateView,
    ProjetEquipeMembreDetailView,
    ProjetEquipeMembreListCreateView,
    ProjetEquipeStatistiquesView,
)
from apps.projets.views.referentiels import (
    ReferentielDroitsView,
    ReferentielEntreeView,
    ReferentielListeView,
)
from apps.projets.views.reprogrammation import (
    ElementHistoriqueDatesView,
    ElementReprogrammerView,
    GlobalJournalReportsView,
    MotifReportListCreateView,
    ProjetHistoriqueDatesView,
    ProjetJournalReportsConsolideView,
    ProjetReprogrammerView,
)
from apps.projets.views.statistiques import ProjetStatistiquesView

app_name = "projets"

ORIGINE = r"(?P<origine>PLATEFORME|ENTREPRISE|plateforme|entreprise)"
UUID = r"[0-9a-fA-F-]{36}"

urlpatterns = [
    # Référentiel des motifs de report
    path(
        "referentiels/motifs-report/",
        MotifReportListCreateView.as_view(),
        name="motifs-report-liste-creer",
    ),
    path(
        "projets/motifs-report/",
        MotifReportListCreateView.as_view(),
        name="projets-motifs-report-alias",
    ),
    # Référentiels dynamiques : types de projet et modes d'exécution (plateforme + entreprise).
    # Les noms de lot sont la liste « Lots » du découpage (`decoupage/listes/`).
    path("referentiels/droits/", ReferentielDroitsView.as_view(), name="referentiel-droits"),
    re_path(
        r"^referentiels/(?P<categorie>types-projet|modes-execution|fonctions-equipe|categories-photos|categories-engins|familles-articles|corps-etat)/$",
        ReferentielListeView.as_view(),
        name="referentiel-liste",
    ),
    re_path(
        r"^referentiels/(?P<categorie>types-projet|modes-execution|fonctions-equipe|categories-photos|categories-engins|familles-articles|corps-etat)/(?P<code>[A-Za-z0-9_]+)/$",
        ReferentielEntreeView.as_view(),
        name="referentiel-entree",
    ),
    # Découpage : listes de valeurs et modèles (plateforme + entreprise)
    path("decoupage/listes/", ListesView.as_view(), name="decoupage-listes"),
    path(
        "decoupage/listes/modele-excel/",
        ListeModeleExcelView.as_view(),
        name="decoupage-listes-modele-excel",
    ),
    re_path(
        rf"^decoupage/listes/{ORIGINE}/(?P<pk>{UUID})/$",
        ListeDetailView.as_view(),
        name="decoupage-liste-detail",
    ),
    re_path(
        rf"^decoupage/listes/{ORIGINE}/(?P<pk>{UUID})/valeurs/$",
        ListeValeursView.as_view(),
        name="decoupage-liste-valeurs",
    ),
    re_path(
        rf"^decoupage/listes/{ORIGINE}/(?P<pk>{UUID})/valeurs/importer/$",
        ListeValeursImporterView.as_view(),
        name="decoupage-liste-valeurs-importer",
    ),
    path(
        "decoupage/valeurs/<uuid:pk>/",
        ValeurListeDetailView.as_view(),
        name="decoupage-valeur-detail",
    ),
    path("decoupage/modeles/", ModelesView.as_view(), name="decoupage-modeles"),
    path(
        "decoupage/modeles/modele-excel/",
        ModeleExcelDecoupageView.as_view(),
        name="decoupage-modeles-modele-excel",
    ),
    path(
        "decoupage/modeles/importer-fichier/",
        ModeleImporterFichierView.as_view(),
        name="decoupage-modeles-importer-fichier",
    ),
    re_path(
        rf"^decoupage/modeles/(?P<origine>(?i:plateforme))/(?P<pk>{UUID})/personnaliser/$",
        ModelePersonnaliserView.as_view(),
        name="decoupage-modele-personnaliser",
    ),
    re_path(
        rf"^decoupage/modeles/{ORIGINE}/(?P<pk>{UUID})/$",
        ModeleDetailView.as_view(),
        name="decoupage-modele-detail",
    ),
    # Registre de main-d'œuvre de l'entreprise
    path("main-oeuvre/", MainOeuvreListCreateView.as_view(), name="main-oeuvre-liste"),
    path(
        "main-oeuvre/utilisateurs/",
        MainOeuvreUtilisateursView.as_view(),
        name="main-oeuvre-utilisateurs",
    ),
    path(
        "main-oeuvre/import/",
        MainOeuvreImportVerifierView.as_view(),
        name="main-oeuvre-import-verifier",
    ),
    path(
        "main-oeuvre/import/appliquer/",
        MainOeuvreImportAppliquerView.as_view(),
        name="main-oeuvre-import-appliquer",
    ),
    path(
        "main-oeuvre/import/modele/",
        MainOeuvreImportModeleView.as_view(),
        name="main-oeuvre-import-modele",
    ),
    path("main-oeuvre/<uuid:pk>/", MainOeuvreDetailView.as_view(), name="main-oeuvre-detail"),
    # Projets
    path("projets/", ProjetListCreateView.as_view(), name="projet-liste-creer"),
    path(
        "projets/journal-reports/",
        GlobalJournalReportsView.as_view(),
        name="projets-journal-reports-global",
    ),
    path("projets/meteo/", MeteoProjetView.as_view(), name="projet-meteo"),
    path("projets/referentiels/villes/", ReferentielVillesView.as_view(), name="projet-villes-ci"),
    path("projets/<uuid:pk>/", ProjetDetailView.as_view(), name="projet-detail"),
    path(
        "projets/<uuid:pk>/contrats/",
        ProjetContratsView.as_view(),
        name="projet-contrats",
    ),
    path(
        "projets/<uuid:pk>/configuration/",
        ProjetConfigurationView.as_view(),
        name="projet-configuration",
    ),
    path(
        "projets/<uuid:pk>/ordre-service/",
        ProjetOrdreServiceView.as_view(),
        name="projet-ordre-service",
    ),
    # Découpage d'un projet : tableau de démarrage, arbre, niveaux, cases
    path("projets/<uuid:pk>/decoupage/", ProjetDecoupageView.as_view(), name="projet-decoupage"),
    path("projets/<uuid:pk>/avenants/", ProjetAvenantsView.as_view(), name="projet-avenants"),
    path(
        "projets/<uuid:pk>/avenants/prochain-numero/",
        ProjetAvenantProchainNumeroView.as_view(),
        name="projet-avenants-prochain-numero",
    ),
    path("avenants/<uuid:pk>/", AvenantDetailView.as_view(), name="avenant-detail"),
    path("avenants/<uuid:pk>/document/", AvenantDocumentView.as_view(), name="avenant-document"),
    path(
        "avenants/<uuid:pk>/ordre-service/",
        AvenantOrdreServiceView.as_view(),
        name="avenant-ordre-service",
    ),
    path(
        "projets/<uuid:pk>/decoupage/importer/",
        ProjetDecoupageImporterView.as_view(),
        name="projet-decoupage-importer",
    ),
    path(
        "projets/<uuid:pk>/decoupage/exporter/",
        ProjetDecoupageExporterView.as_view(),
        name="projet-decoupage-exporter",
    ),
    path(
        "projets/<uuid:pk>/decoupage/modele-excel/",
        ProjetDecoupageModeleExcelView.as_view(),
        name="projet-decoupage-modele-excel",
    ),
    path("projets/<uuid:pk>/decoupage/dqe/", ProjetDqeView.as_view(), name="projet-decoupage-dqe"),
    path(
        "projets/<uuid:pk>/decoupage/dqe/appliquer/",
        ProjetDqeAppliquerView.as_view(),
        name="projet-decoupage-dqe-appliquer",
    ),
    path(
        "projets/<uuid:pk>/decoupage/verifier/",
        ProjetTableauVerifierView.as_view(),
        name="projet-decoupage-verifier",
    ),
    path("projets/<uuid:pk>/arbre/", ProjetArbreView.as_view(), name="projet-arbre"),
    path("projets/<uuid:pk>/niveaux/", ProjetNiveauxView.as_view(), name="projet-niveaux"),
    path(
        "projets/<uuid:pk>/niveaux/inserer/",
        ProjetNiveauxInsererView.as_view(),
        name="projet-niveaux-inserer",
    ),
    path(
        "projets/<uuid:pk>/niveaux/<uuid:niveau_id>/",
        ProjetNiveauDetailView.as_view(),
        name="projet-niveau-detail",
    ),
    path("projets/<uuid:pk>/elements/", ProjetElementsView.as_view(), name="projet-elements"),
    path("elements/<uuid:pk>/", ElementDetailView.as_view(), name="element-detail"),
    path("elements/<uuid:pk>/planifier/", ElementPlanifierView.as_view(), name="element-planifier"),
    path(
        "elements/<uuid:pk>/reprogrammer/",
        ElementReprogrammerView.as_view(),
        name="element-reprogrammer",
    ),
    path(
        "elements/<uuid:pk>/historique-dates/",
        ElementHistoriqueDatesView.as_view(),
        name="element-historique-dates",
    ),
    path("elements/<uuid:pk>/deplacer/", ElementDeplacerView.as_view(), name="element-deplacer"),
    path("elements/<uuid:pk>/detailler/", ElementDetaillerView.as_view(), name="element-detailler"),
    path("elements/<uuid:pk>/dupliquer/", ElementDupliquerView.as_view(), name="element-dupliquer"),
    # Dépendances entre tâches : B commence après la fin de A
    path(
        "elements/<uuid:pk>/dependances/",
        ElementDependancesView.as_view(),
        name="element-dependances",
    ),
    path("dependances/<uuid:pk>/", DependanceDetailView.as_view(), name="dependance-detail"),
    path(
        "elements/<uuid:pk>/historique/", ElementHistoriqueView.as_view(), name="element-historique"
    ),
    path(
        "elements/<uuid:pk>/suspension/", ElementSuspendreView.as_view(), name="element-suspension"
    ),
    path(
        "elements/<uuid:pk>/desactiver/",
        ElementDesactiverView.as_view(),
        name="element-desactiver",
    ),
    path(
        "elements/<uuid:pk>/reactiver/",
        ElementReactiverView.as_view(),
        name="element-reactiver",
    ),
    path("elements/<uuid:pk>/mesure/", ElementMesureView.as_view(), name="element-mesure"),
    path("elements/<uuid:pk>/cloturer/", ElementCloturerView.as_view(), name="element-cloturer"),
    path("elements/<uuid:pk>/rouvrir/", ElementRouvrirView.as_view(), name="element-rouvrir"),
    # Équipes
    path("projets/<uuid:pk>/equipes/", ProjetEquipeListCreateView.as_view(), name="projet-equipes"),
    path(
        "projets/<uuid:pk>/equipes/copier/",
        ProjetEquipeCopierView.as_view(),
        name="projet-equipes-copier",
    ),
    path(
        "projets/<uuid:pk>/equipes/statistiques/",
        ProjetEquipeStatistiquesView.as_view(),
        name="projet-equipes-statistiques",
    ),
    path(
        "projets/<uuid:pk>/equipes/affectations/",
        ProjetEquipeAffectationView.as_view(),
        name="projet-equipes-affectations",
    ),
    path(
        "projets/<uuid:pk>/equipes/affectations/<uuid:affectation_id>/",
        ProjetEquipeAffectationDetailView.as_view(),
        name="projet-equipe-affectation-detail",
    ),
    path(
        "projets/<uuid:pk>/equipes/<uuid:equipe_id>/",
        ProjetEquipeDetailView.as_view(),
        name="projet-equipe-detail",
    ),
    path(
        "projets/<uuid:pk>/equipes/<uuid:equipe_id>/membres/",
        ProjetEquipeMembreListCreateView.as_view(),
        name="projet-equipe-membres",
    ),
    path(
        "projets/<uuid:pk>/equipes/<uuid:equipe_id>/membres/<uuid:membre_id>/",
        ProjetEquipeMembreDetailView.as_view(),
        name="projet-equipe-membre-detail",
    ),
    path(
        "projets/<uuid:pk>/equipes/<uuid:equipe_id>/rotation/",
        EquipeRotationView.as_view(),
        name="projet-equipe-rotation",
    ),
    path(
        "projets/<uuid:pk>/calendrier/",
        ProjetCalendrierView.as_view(),
        name="projet-calendrier",
    ),
    path(
        "projets/<uuid:pk>/statistiques/",
        ProjetStatistiquesView.as_view(),
        name="projet-statistiques",
    ),
    path(
        "projets/<uuid:pk>/reprogrammer/",
        ProjetReprogrammerView.as_view(),
        name="projet-reprogrammer",
    ),
    path(
        "projets/<uuid:pk>/historique-dates/",
        ProjetHistoriqueDatesView.as_view(),
        name="projet-historique-dates",
    ),
    path(
        "projets/<uuid:pk>/journal-reports/",
        ProjetJournalReportsConsolideView.as_view(),
        name="projet-journal-reports-consolide",
    ),
    path("projets/<uuid:pk>/courbe/", ProjetCourbeView.as_view(), name="projet-courbe"),
    path(
        "projets/<uuid:pk>/planning/",
        ProjetPlanningView.as_view(),
        name="projet-planning",
    ),
    path(
        "projets/<uuid:pk>/planning/ms-project/analyser/",
        ProjetPlanningMsProjectAnalyserView.as_view(),
        name="projet-planning-ms-project-analyser",
    ),
    path(
        "projets/<uuid:pk>/planning/ms-project/exporter/",
        ProjetPlanningMsProjectExporterView.as_view(),
        name="projet-planning-ms-project-exporter",
    ),
    path(
        "projets/<uuid:pk>/planning/ms-project/importer/",
        ProjetPlanningMsProjectImporterView.as_view(),
        name="projet-planning-ms-project-importer",
    ),
    path(
        "projets/<uuid:pk>/planning/pdf/",
        ProjetPlanningPdfA3View.as_view(),
        name="projet-planning-pdf",
    ),
    path(
        "projets/<uuid:pk>/planning/pdf-a3/",
        ProjetPlanningPdfA3View.as_view(),
        name="projet-planning-pdf-a3",
    ),
    # Santé du projet
    path(
        "projets/<uuid:pk>/sante/",
        ProjetSanteApercuView.as_view(),
        name="projet-sante-apercu",
    ),
    path(
        "projets/<uuid:pk>/sante/historique/",
        ProjetSanteHistoriqueView.as_view(),
        name="projet-sante-historique",
    ),
    path(
        "projets/<uuid:pk>/sante/detail/",
        ProjetSanteDetailView.as_view(),
        name="projet-sante-detail",
    ),
    # Arrêts de chantier
    path(
        "projets/<uuid:projet_id>/arrets-chantier/",
        ProjetArretChantierListCreateView.as_view(),
        name="projet-arrets-chantier-liste-creer",
    ),
    path(
        "arrets-chantier/<uuid:pk>/",
        ArretChantierDetailView.as_view(),
        name="arret-chantier-detail",
    ),
    # Affectations des collaborateurs (rôle par projet, périmètre)
    path(
        "projets/<uuid:projet_id>/affectations/",
        ProjetAffectationListCreateView.as_view(),
        name="projet-affectations-liste",
    ),
    path(
        "projets/<uuid:projet_id>/affectations/<uuid:pk>/",
        ProjetAffectationDetailView.as_view(),
        name="projet-affectation-detail",
    ),
    path(
        "projets/<uuid:projet_id>/affectations/remplacer/",
        ProjetRemplacerView.as_view(),
        name="projet-affectations-remplacer",
    ),
    path(
        "projets/<uuid:projet_id>/chef-chantier/",
        ProjetChefChantierView.as_view(),
        name="projet-chef-chantier",
    ),
    path(
        "projets/<uuid:projet_id>/collaborateurs-affectables/",
        CollaborateursAffectablesView.as_view(),
        name="projet-collaborateurs-affectables",
    ),
    # Tableau de bord
    path("tableau-de-bord/", TableauDeBordView.as_view(), name="tableau-de-bord"),
    # Alertes de retard (SFD F3 §5.4 & Erratum E-3)
    path(
        "alertes-retard/",
        AlerteRetardListView.as_view(),
        name="alerte-retard-liste",
    ),
    path(
        "alertes-retard/categories/",
        CategorieAlerteListCreateView.as_view(),
        name="alerte-retard-categories-liste-creer",
    ),
    path(
        "alertes-retard/categories/<uuid:pk>/",
        CategorieAlerteDetailView.as_view(),
        name="alerte-retard-categories-detail",
    ),
    path(
        "alertes-retard/<uuid:pk>/resoudre/",
        AlerteRetardResoudreView.as_view(),
        name="alerte-retard-resoudre",
    ),
    path(
        "alertes-retard/<uuid:pk>/prendre-en-charge/",
        AlerteRetardPrendreEnChargeView.as_view(),
        name="alerte-retard-prendre-en-charge",
    ),
    path(
        "alertes-retard/<uuid:pk>/ignorer/",
        AlerteRetardIgnorerView.as_view(),
        name="alerte-retard-ignorer",
    ),
    # Calendrier d'entreprise (SFD F3 §6 & Erratum E-4)
    path("calendrier/", CalendrierEntrepriseView.as_view(), name="calendrier-entreprise"),
    path(
        "calendrier/semaine-type/",
        SemaineTypeView.as_view(),
        name="calendrier-semaine-type",
    ),
    path(
        "calendrier/exceptions/",
        ExceptionCalendrierListCreateView.as_view(),
        name="calendrier-exceptions",
    ),
    path(
        "calendrier/exceptions/<uuid:pk>/",
        ExceptionCalendrierDetailView.as_view(),
        name="calendrier-exception-detail",
    ),
]
