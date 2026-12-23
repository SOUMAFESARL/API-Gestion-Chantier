"""Routes API du module Stock unifié et du Parc d'engins."""

from django.urls import path

from apps.stock.views import (
    AchatDirectControlerView,
    AchatDirectCreateView,
    ArticleCreateView,
    ArticleDetailView,
    CommandeAnnulerView,
    CommandeCloturerView,
    CommandeCreateView,
    CommandeTransmettreView,
    DemandeAnnulerView,
    DemandeCreateView,
    DemandeUpdateView,
    EquipementCloturerMobilisationView,
    EquipementDetailView,
    EquipementInterventionView,
    EquipementListCreateView,
    EquipementMobiliserView,
    InventaireComptageView,
    InventaireCreateView,
    InventaireValiderView,
    MouvementManuelView,
    ReceptionCreateView,
    ReceptionJustificatifView,
    ReceptionRejeterView,
    ReceptionValiderView,
    SeuilChantierView,
    StockEtatView,
    StockInitialView,
    TransfertConfirmerView,
    TransfertExpedierView,
)
from apps.stock.views.consultation import JournalStockView, RupturesStockView, SoldesStockView
from apps.stock.views.excel import (
    ArticlesImporterExcelView,
    ArticlesModeleExcelView,
    InventaireImporterExcelView,
    InventaireModeleExcelView,
)

app_name = "stock"

urlpatterns = [
    path("stocks/soldes/", SoldesStockView.as_view(), name="stocks-soldes"),
    path("stocks/ruptures/", RupturesStockView.as_view(), name="stocks-ruptures"),
    path("stocks/journal/", JournalStockView.as_view(), name="stocks-journal"),
    path("stocks/etat/", StockEtatView.as_view(), name="stocks-etat"),
    path("stocks/articles/", ArticleCreateView.as_view(), name="stocks-articles-creer"),
    path(
        "stocks/articles/modele-excel/",
        ArticlesModeleExcelView.as_view(),
        name="stocks-articles-modele-excel",
    ),
    path(
        "stocks/articles/importer-excel/",
        ArticlesImporterExcelView.as_view(),
        name="stocks-articles-importer-excel",
    ),
    path("stocks/articles/<uuid:pk>/", ArticleDetailView.as_view(), name="stocks-articles-detail"),
    path("stocks/seuils/", SeuilChantierView.as_view(), name="stocks-seuils"),
    path("stocks/demandes/", DemandeCreateView.as_view(), name="stocks-demandes-creer"),
    path(
        "stocks/demandes/<uuid:pk>/",
        DemandeUpdateView.as_view(),
        name="stocks-demandes-modifier",
    ),
    path(
        "stocks/demandes/<uuid:pk>/annuler/",
        DemandeAnnulerView.as_view(),
        name="stocks-demandes-annuler",
    ),
    path("stocks/commandes/", CommandeCreateView.as_view(), name="stocks-commandes-creer"),
    path(
        "stocks/commandes/<uuid:pk>/transmettre/",
        CommandeTransmettreView.as_view(),
        name="stocks-commandes-transmettre",
    ),
    path(
        "stocks/commandes/<uuid:pk>/cloturer/",
        CommandeCloturerView.as_view(),
        name="stocks-commandes-cloturer",
    ),
    path(
        "stocks/commandes/<uuid:pk>/annuler/",
        CommandeAnnulerView.as_view(),
        name="stocks-commandes-annuler",
    ),
    path("stocks/receptions/", ReceptionCreateView.as_view(), name="stocks-receptions-creer"),
    path(
        "stocks/receptions/<uuid:pk>/justificatif/",
        ReceptionJustificatifView.as_view(),
        name="stocks-receptions-justificatif",
    ),
    path(
        "stocks/receptions/<uuid:pk>/valider/",
        ReceptionValiderView.as_view(),
        name="stocks-receptions-valider",
    ),
    path(
        "stocks/receptions/<uuid:pk>/rejeter/",
        ReceptionRejeterView.as_view(),
        name="stocks-receptions-rejeter",
    ),
    path("stocks/achats-directs/", AchatDirectCreateView.as_view(), name="stocks-achats-directs"),
    path(
        "stocks/achats-directs/<uuid:pk>/controler/",
        AchatDirectControlerView.as_view(),
        name="stocks-achats-directs-controler",
    ),
    path("stocks/stock-initial/", StockInitialView.as_view(), name="stocks-initial"),
    path("stocks/mouvements/", MouvementManuelView.as_view(), name="stocks-mouvements-manuel"),
    path("stocks/transferts/", TransfertExpedierView.as_view(), name="stocks-transferts-expedier"),
    path(
        "stocks/transferts/<uuid:pk>/confirmer/",
        TransfertConfirmerView.as_view(),
        name="stocks-transferts-confirmer",
    ),
    path("stocks/inventaires/", InventaireCreateView.as_view(), name="stocks-inventaires-creer"),
    path(
        "stocks/inventaires/<uuid:pk>/",
        InventaireComptageView.as_view(),
        name="stocks-inventaires-compter",
    ),
    path(
        "stocks/inventaires/<uuid:pk>/valider/",
        InventaireValiderView.as_view(),
        name="stocks-inventaires-valider",
    ),
    path(
        "stocks/inventaires/<uuid:pk>/modele-excel/",
        InventaireModeleExcelView.as_view(),
        name="stocks-inventaires-modele-excel",
    ),
    path(
        "stocks/inventaires/<uuid:pk>/importer-excel/",
        InventaireImporterExcelView.as_view(),
        name="stocks-inventaires-importer-excel",
    ),
    # Parc d'engins & matériel
    path("equipements/", EquipementListCreateView.as_view(), name="equipements-liste-creer"),
    path("equipements/<uuid:pk>/", EquipementDetailView.as_view(), name="equipements-detail"),
    path(
        "equipements/<uuid:pk>/mobilisations/",
        EquipementMobiliserView.as_view(),
        name="equipements-mobiliser",
    ),
    path(
        "equipements/<uuid:pk>/mobilisations/<uuid:mob_id>/cloturer/",
        EquipementCloturerMobilisationView.as_view(),
        name="equipements-mobilisation-cloturer",
    ),
    path(
        "equipements/<uuid:pk>/interventions/",
        EquipementInterventionView.as_view(),
        name="equipements-interventions",
    ),
]
