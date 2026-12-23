from django.urls import path, re_path

from apps.projets.views.categories_alertes import (
    ModeleCategorieAlerteDetailView,
    ModeleCategorieAlerteListCreateView,
)
from apps.platform_admin.views import (
    ActionsJournalPlateformeView,
    ActiverAbonnementClientPlateformeView,
    ActiverModuleClientPlateformeView,
    AdminChangerMotDePasseMoiView,
    AdminIdentiteView,
    AdminModuleAffecterPermissionsView,
    AdminModuleDesactiverView,
    AdminModuleDetailUpdateDeleteView,
    AdminModuleListCreateView,
    AdminModuleReactiverView,
    AdminPermissionAffecterModulesView,
    AdminPermissionDetailUpdateDeleteView,
    AdminPermissionListCreateView,
    AdminPhotoMoiView,
    AdminProfilMoiView,
    AdminTarifsView,
    ChangerPlanClientPlateformeView,
    ClientsPlateformeListView,
    ComptesAdministrateursListCreateView,
    ConnexionAdminView,
    DeconnexionAdminView,
    DeconnexionAssistanceView,
    DemandeReinitialisationAdminView,
    DemarrerAssistanceView,
    DesactiverModuleClientPlateformeView,
    EvolutionAbonnementsView,
    FicheClientPlateformeView,
    IdentitePublicView,
    IndicateursPlateformeView,
    JournalPlateformeListView,
    ListerUtilisateursEntrepriseView,
    ReactiverClientPlateformeView,
    ReactiverCompteAdministrateurView,
    ReinitialisationAdminView,
    RenouvellementAdminView,
    SuspendreClientPlateformeView,
    SuspendreCompteAdministrateurView,
    TarifsPublicsView,
    TendancesIndicateursView,
    VerificationJetonAdminView,
)
from apps.platform_admin.views.decoupage import (
    DecoupageListeActiverView,
    DecoupageListeDesactiverView,
    DecoupageListeDetailView,
    DecoupageListeModeleExcelView,
    DecoupageListesView,
    DecoupageListeValeursImporterView,
    DecoupageListeValeursView,
    DecoupageModeleActiverView,
    DecoupageModeleDesactiverView,
    DecoupageModeleDetailView,
    DecoupageModeleDupliquerView,
    DecoupageModeleExcelView,
    DecoupageModeleImporterFichierView,
    DecoupageModelesView,
    DecoupageValeurDetailView,
)
from apps.platform_admin.views.inscriptions import (
    ApprouverInscriptionView,
    DemandeInscriptionDetailView,
    DemandesInscriptionView,
    RefuserInscriptionView,
)
from apps.platform_admin.views.messagerie import AdminMessagerieTestView, AdminMessagerieView
from apps.platform_admin.views.referentiels import (
    ReferentielPlateformeDetailView,
    ReferentielPlateformeListeView,
)
from apps.platform_admin.views.roles_systeme import RolesSystemeListeView, RoleSystemeDetailView
from apps.platform_admin.views.suppression import (
    ApercuSuppressionClientView,
    SupprimerClientDefinitivementView,
)

app_name = "platform_admin"

urlpatterns = [
    # Paramètres de la plateforme : lecture publique, écriture du superviseur.
    path("plateforme/tarifs/", TarifsPublicsView.as_view(), name="plateforme-tarifs"),
    path("plateforme/identite/", IdentitePublicView.as_view(), name="plateforme-identite"),
    path("admins/parametres/tarifs/", AdminTarifsView.as_view(), name="admins-parametres-tarifs"),
    path("admins/parametres/identite/", AdminIdentiteView.as_view(), name="admins-parametres-identite"),
    path("admins/parametres/messagerie/", AdminMessagerieView.as_view(), name="admins-parametres-messagerie"),
    path("admins/parametres/messagerie/tester/", AdminMessagerieTestView.as_view(), name="admins-parametres-messagerie-tester"),
    path("admins/inscriptions/", DemandesInscriptionView.as_view(), name="inscriptions-liste"),
    path(
        "admins/inscriptions/<uuid:pk>/",
        DemandeInscriptionDetailView.as_view(),
        name="inscriptions-detail",
    ),
    path(
        "admins/inscriptions/<uuid:pk>/approuver/",
        ApprouverInscriptionView.as_view(),
        name="inscriptions-approuver",
    ),
    path(
        "admins/inscriptions/<uuid:pk>/refuser/",
        RefuserInscriptionView.as_view(),
        name="inscriptions-refuser",
    ),
    # Authentification Super Admin (Control Plane)
    path(
        "admins/connexion/",
        ConnexionAdminView.as_view(),
        name="admins-connexion",
    ),
    path(
        "admins/deconnexion/",
        DeconnexionAdminView.as_view(),
        name="admins-deconnexion",
    ),
    path(
        "admins/token/refresh/",
        RenouvellementAdminView.as_view(),
        name="admins-token-refresh",
    ),
    # Réinitialisation Mot de passe Super Admin
    path(
        "admins/mot-de-passe/demande/",
        DemandeReinitialisationAdminView.as_view(),
        name="admins-mot-de-passe-demande",
    ),
    path(
        "admins/mot-de-passe/verifier/",
        VerificationJetonAdminView.as_view(),
        name="admins-mot-de-passe-verifier",
    ),
    path(
        "admins/mot-de-passe/reinitialiser/",
        ReinitialisationAdminView.as_view(),
        name="admins-mot-de-passe-reinitialiser",
    ),
    # Assistance Super Admin & Impersonation (R-128)
    path(
        "admins/entreprises/<uuid:entreprise_id>/assistance/",
        DemarrerAssistanceView.as_view(),
        name="assistance-demarrer",
    ),
    path(
        "admins/entreprises/<uuid:entreprise_id>/utilisateurs/",
        ListerUtilisateursEntrepriseView.as_view(),
        name="assistance-utilisateurs",
    ),
    path(
        "admins/assistance/deconnexion/",
        DeconnexionAssistanceView.as_view(),
        name="assistance-deconnexion",
    ),
    # Journal de Plateforme
    path(
        "admins/journal-plateforme/actions/",
        ActionsJournalPlateformeView.as_view(),
        name="journal-plateforme-actions",
    ),
    path(
        "admins/journal-plateforme/",
        JournalPlateformeListView.as_view(),
        name="journal-plateforme-liste",
    ),
    # Tableau de bord d'administration & Indicateurs
    path(
        "admins/indicateurs/",
        IndicateursPlateformeView.as_view(),
        name="admins-indicateurs-plateforme",
    ),
    path(
        "admins/indicateurs/tendances/",
        TendancesIndicateursView.as_view(),
        name="admins-indicateurs-tendances",
    ),
    path(
        "admins/indicateurs/evolution/",
        EvolutionAbonnementsView.as_view(),
        name="admins-indicateurs-evolution",
    ),
    # Gestion Clients & Actions Super Admin
    path(
        "admins/clients/",
        ClientsPlateformeListView.as_view(),
        name="admins-clients-plateforme-liste",
    ),
    path(
        "admins/clients/<uuid:client_id>/",
        FicheClientPlateformeView.as_view(),
        name="admins-clients-plateforme-fiche",
    ),
    path(
        "admins/clients/<uuid:client_id>/suspendre/",
        SuspendreClientPlateformeView.as_view(),
        name="admins-clients-plateforme-suspendre",
    ),
    path(
        "admins/clients/<uuid:client_id>/reactiver/",
        ReactiverClientPlateformeView.as_view(),
        name="admins-clients-plateforme-reactiver",
    ),
    path(
        "admins/clients/<uuid:client_id>/abonnement/",
        ChangerPlanClientPlateformeView.as_view(),
        name="admins-clients-plateforme-abonnement",
    ),
    path(
        "admins/clients/<uuid:client_id>/abonnement/activer/",
        ActiverAbonnementClientPlateformeView.as_view(),
        name="admins-clients-plateforme-abonnement-activer",
    ),
    path(
        "admins/clients/<uuid:client_id>/modules/<uuid:module_id>/activer/",
        ActiverModuleClientPlateformeView.as_view(),
        name="admins-clients-modules-activer",
    ),
    path(
        "admins/clients/<uuid:client_id>/modules/<uuid:module_id>/desactiver/",
        DesactiverModuleClientPlateformeView.as_view(),
        name="admins-clients-modules-desactiver",
    ),
    path(
        "admins/clients/<uuid:client_id>/suppression/apercu/",
        ApercuSuppressionClientView.as_view(),
        name="admins-client-suppression-apercu",
    ),
    path(
        "admins/clients/<uuid:client_id>/supprimer-definitivement/",
        SupprimerClientDefinitivementView.as_view(),
        name="admins-client-supprimer-definitivement",
    ),
    # Gestion Dynamique des Modules (Super Admin)
    path("admin/modules/", AdminModuleListCreateView.as_view(), name="admin-modules-liste-creer"),
    path("admin/modules/<uuid:pk>/", AdminModuleDetailUpdateDeleteView.as_view(), name="admin-modules-detail-modifier-supprimer"),
    path("admin/modules/<uuid:pk>/permissions/", AdminModuleAffecterPermissionsView.as_view(), name="admin-modules-affecter-permissions"),
    path("admin/modules/<uuid:pk>/desactiver/", AdminModuleDesactiverView.as_view(), name="admin-modules-desactiver"),
    path("admin/modules/<uuid:pk>/reactiver/", AdminModuleReactiverView.as_view(), name="admin-modules-reactiver"),
    path("admins/modules/", AdminModuleListCreateView.as_view(), name="admins-modules-liste-creer"),
    path(
        "admins/alertes/categories-defaut/",
        ModeleCategorieAlerteListCreateView.as_view(),
        name="admins-alertes-categories-defaut-liste-creer",
    ),
    path(
        "admins/alertes/categories-defaut/<uuid:pk>/",
        ModeleCategorieAlerteDetailView.as_view(),
        name="admins-alertes-categories-defaut-detail",
    ),
    path("admins/modules/<uuid:pk>/", AdminModuleDetailUpdateDeleteView.as_view(), name="admins-modules-detail-modifier-supprimer"),
    path("admins/modules/<uuid:pk>/permissions/", AdminModuleAffecterPermissionsView.as_view(), name="admins-modules-affecter-permissions"),
    path("admins/modules/<uuid:pk>/desactiver/", AdminModuleDesactiverView.as_view(), name="admins-modules-desactiver"),
    path("admins/modules/<uuid:pk>/reactiver/", AdminModuleReactiverView.as_view(), name="admins-modules-reactiver"),
    # Gestion Dynamique des Permissions (Super Admin)
    path("admin/permissions/", AdminPermissionListCreateView.as_view(), name="admin-permissions-liste-creer"),
    path("admin/permissions/<uuid:pk>/", AdminPermissionDetailUpdateDeleteView.as_view(), name="admin-permissions-detail-modifier-supprimer"),
    path("admin/permissions/<uuid:pk>/modules/", AdminPermissionAffecterModulesView.as_view(), name="admin-permissions-affecter-modules"),
    path("admins/permissions/", AdminPermissionListCreateView.as_view(), name="admins-permissions-liste-creer"),
    path("admins/permissions/<uuid:pk>/", AdminPermissionDetailUpdateDeleteView.as_view(), name="admins-permissions-detail-modifier-supprimer"),
    path("admins/permissions/<uuid:pk>/modules/", AdminPermissionAffecterModulesView.as_view(), name="admins-permissions-affecter-modules"),
    # Rôles système (gabarits propagés à toutes les entreprises)
    path("admins/roles-systeme/", RolesSystemeListeView.as_view(), name="admins-roles-systeme"),
    path("admins/roles-systeme/<uuid:pk>/", RoleSystemeDetailView.as_view(), name="admins-roles-systeme-detail"),
    # Référentiels de la plateforme (types de projet, modes d'exécution, fonctions d'équipe)
    re_path(
        r"^admins/referentiels/(?P<categorie>types-projet|modes-execution|fonctions-equipe|categories-photos|categories-engins|familles-articles|corps-etat)/$",
        ReferentielPlateformeListeView.as_view(),
        name="admins-referentiels",
    ),
    re_path(
        r"^admins/referentiels/(?P<categorie>types-projet|modes-execution|fonctions-equipe|categories-photos|categories-engins|familles-articles|corps-etat)/(?P<pk>[0-9a-f-]{36})/$",
        ReferentielPlateformeDetailView.as_view(),
        name="admins-referentiels-detail",
    ),
    # Découpage : listes de valeurs et modèles de la plateforme (lus par toutes les entreprises)
    path("admins/decoupage/listes/", DecoupageListesView.as_view(), name="admins-decoupage-listes"),
    path(
        "admins/decoupage/listes/modele-excel/",
        DecoupageListeModeleExcelView.as_view(),
        name="admins-decoupage-listes-modele-excel",
    ),
    path(
        "admins/decoupage/listes/<uuid:pk>/",
        DecoupageListeDetailView.as_view(),
        name="admins-decoupage-liste-detail",
    ),
    path(
        "admins/decoupage/listes/<uuid:pk>/activer/",
        DecoupageListeActiverView.as_view(),
        name="admins-decoupage-liste-activer",
    ),
    path(
        "admins/decoupage/listes/<uuid:pk>/desactiver/",
        DecoupageListeDesactiverView.as_view(),
        name="admins-decoupage-liste-desactiver",
    ),
    path(
        "admins/decoupage/listes/<uuid:pk>/valeurs/",
        DecoupageListeValeursView.as_view(),
        name="admins-decoupage-liste-valeurs",
    ),
    path(
        "admins/decoupage/listes/<uuid:pk>/valeurs/importer/",
        DecoupageListeValeursImporterView.as_view(),
        name="admins-decoupage-liste-valeurs-importer",
    ),
    path(
        "admins/decoupage/valeurs/<uuid:pk>/",
        DecoupageValeurDetailView.as_view(),
        name="admins-decoupage-valeur-detail",
    ),
    path(
        "admins/decoupage/modeles/",
        DecoupageModelesView.as_view(),
        name="admins-decoupage-modeles",
    ),
    path(
        "admins/decoupage/modeles/modele-excel/",
        DecoupageModeleExcelView.as_view(),
        name="admins-decoupage-modeles-modele-excel",
    ),
    path(
        "admins/decoupage/modeles/importer-fichier/",
        DecoupageModeleImporterFichierView.as_view(),
        name="admins-decoupage-modeles-importer-fichier",
    ),
    path(
        "admins/decoupage/modeles/<uuid:pk>/",
        DecoupageModeleDetailView.as_view(),
        name="admins-decoupage-modele-detail",
    ),
    path(
        "admins/decoupage/modeles/<uuid:pk>/activer/",
        DecoupageModeleActiverView.as_view(),
        name="admins-decoupage-modele-activer",
    ),
    path(
        "admins/decoupage/modeles/<uuid:pk>/desactiver/",
        DecoupageModeleDesactiverView.as_view(),
        name="admins-decoupage-modele-desactiver",
    ),
    path(
        "admins/decoupage/modeles/<uuid:pk>/dupliquer/",
        DecoupageModeleDupliquerView.as_view(),
        name="admins-decoupage-modele-dupliquer",
    ),
    # Gestion des Comptes Administrateurs (Super Admin)
    path("admins/comptes/", ComptesAdministrateursListCreateView.as_view(), name="admins-comptes-liste-creer"),
    path("admins/comptes/<uuid:pk>/suspendre/", SuspendreCompteAdministrateurView.as_view(), name="admins-comptes-suspendre"),
    path("admins/comptes/<uuid:pk>/reactiver/", ReactiverCompteAdministrateurView.as_view(), name="admins-comptes-reactiver"),
    # Profil Super Admin connecté
    path("admins/moi/", AdminProfilMoiView.as_view(), name="admins-moi"),
    path("admins/moi/photo/", AdminPhotoMoiView.as_view(), name="admins-moi-photo"),
    path("admins/moi/mot-de-passe/", AdminChangerMotDePasseMoiView.as_view(), name="admins-moi-mot-de-passe"),
    # Alias compatibles Frontend Direct
    path("clients/<uuid:client_id>/suspendre/", SuspendreClientPlateformeView.as_view(), name="clients-plateforme-suspendre-alias"),
    path("clients/<uuid:client_id>/reactiver/", ReactiverClientPlateformeView.as_view(), name="clients-plateforme-reactiver-alias"),
    path("clients/<uuid:client_id>/abonnement/", ChangerPlanClientPlateformeView.as_view(), name="clients-plateforme-abonnement-alias"),
    path("indicateurs/", IndicateursPlateformeView.as_view(), name="indicateurs-plateforme-alias"),
    path("indicateurs/tendances/", TendancesIndicateursView.as_view(), name="indicateurs-tendances-alias"),
    path("indicateurs/evolution/", EvolutionAbonnementsView.as_view(), name="indicateurs-evolution-alias"),
]
