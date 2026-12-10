"""Vues API pour le module Stock unifié par chantier (F9 / B1)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.exceptions import ErreurMetier
from apps.stock.models import (
    AchatDirectTerrain,
    ArticleCatalogue,
    BonCommande,
    DemandeApprovisionnement,
    ReceptionChantier,
    SessionInventaire,
    TransfertStock,
)
from apps.stock.permissions import PermissionStock
from apps.stock.selectors.etat import lister_etat_stock
from apps.stock.serializers import (
    AchatDirectControleSerializer,
    AchatDirectCreationSerializer,
    ArticleEcritureSerializer,
    CommandeCreationSerializer,
    DemandeEcritureSerializer,
    InventaireComptageSerializer,
    InventaireOuvertureSerializer,
    MotifStockSerializer,
    MouvementManuelSerializer,
    ReceptionCreationSerializer,
    ReceptionValidationSerializer,
    SeuilChantierSerializer,
    StockInitialSerializer,
    TransfertConfirmationSerializer,
    TransfertExpeditionSerializer,
)
from apps.stock.services import (
    annuler_commande,
    annuler_demande,
    cloturer_commande,
    confirmer_reception_transfert,
    controler_achat_direct,
    creer_achat_direct,
    creer_article,
    creer_commande,
    creer_demande,
    creer_mouvement_manuel,
    creer_reception,
    deposer_justificatif,
    enregistrer_comptage,
    enregistrer_stock_initial,
    expedier_transfert,
    modifier_article,
    modifier_demande,
    ouvrir_inventaire,
    regler_seuil_chantier,
    rejeter_reception,
    supprimer_article,
    transmettre_commande,
    valider_inventaire,
    valider_reception,
)


class StockEtatView(APIView):
    """`GET /api/v1/stocks/etat/` — État complet du stock de chantier."""

    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.lire", "stock.da_lire", "stock.bc_lire"),
    ]

    @extend_schema(summary="Lire l'état unifié du stock des chantiers", tags=["stock"])
    def get(self, request):
        return Response(lister_etat_stock(request.user, request=request), status=status.HTTP_200_OK)


class ArticleCreateView(APIView):
    """`POST /api/v1/stocks/articles/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.bc_emettre", "stock.inventaire_valider", "stock.reception_saisir"
        ),
    ]

    @extend_schema(
        summary="Créer un article du catalogue",
        tags=["stock"],
        request=ArticleEcritureSerializer,
    )
    def post(self, request):
        ser = ArticleEcritureSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        article = creer_article(ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(article.pk)}, status=status.HTTP_201_CREATED)


class ArticleDetailView(APIView):
    """`PATCH`, `DELETE /api/v1/stocks/articles/<uuid:pk>/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.bc_emettre", "stock.inventaire_valider", "stock.reception_saisir"
        ),
    ]

    @extend_schema(
        summary="Modifier un article du catalogue",
        tags=["stock"],
        request=ArticleEcritureSerializer,
    )
    def patch(self, request, pk):
        article = get_object_or_404(ArticleCatalogue, pk=pk)
        ser = ArticleEcritureSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        modifier_article(article, ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(article.pk)}, status=status.HTTP_200_OK)

    @extend_schema(summary="Supprimer un article non utilisé", tags=["stock"])
    def delete(self, request, pk):
        article = get_object_or_404(ArticleCatalogue, pk=pk)
        supprimer_article(article, auteur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SeuilChantierView(APIView):
    """`PUT /api/v1/stocks/seuils/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi(
            "stock.reception_saisir", "stock.inventaire_valider", "stock.bc_emettre"
        ),
    ]

    @extend_schema(
        summary="Régler le seuil d'alerte chantier d'un article",
        tags=["stock"],
        request=SeuilChantierSerializer,
    )
    def put(self, request):
        ser = SeuilChantierSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        seuil = regler_seuil_chantier(ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(seuil.pk)}, status=status.HTTP_200_OK)


class DemandeCreateView(APIView):
    """`POST /api/v1/stocks/demandes/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.da_creer")]

    @extend_schema(
        summary="Émettre une demande d'approvisionnement",
        tags=["stock"],
        request=DemandeEcritureSerializer,
    )
    def post(self, request):
        ser = DemandeEcritureSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        da = creer_demande(ser.validated_data, auteur=request.user, request=request)
        return Response(
            {"id": str(da.pk), "reference": da.reference}, status=status.HTTP_201_CREATED
        )


class DemandeUpdateView(APIView):
    """`PATCH /api/v1/stocks/demandes/<uuid:pk>/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.da_modifier")]

    @extend_schema(
        summary="Modifier une demande d'approvisionnement en attente",
        tags=["stock"],
        request=DemandeEcritureSerializer,
    )
    def patch(self, request, pk):
        da = get_object_or_404(DemandeApprovisionnement, pk=pk)
        ser = DemandeEcritureSerializer(instance=da, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        da = modifier_demande(da, ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(da.pk)}, status=status.HTTP_200_OK)


class DemandeAnnulerView(APIView):
    """`POST /api/v1/stocks/demandes/<uuid:pk>/annuler/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.bc_emettre", "stock.da_modifier"),
    ]

    @extend_schema(
        summary="Annuler une demande d'approvisionnement",
        tags=["stock"],
        request=MotifStockSerializer,
    )
    def post(self, request, pk):
        da = get_object_or_404(DemandeApprovisionnement, pk=pk)
        ser = MotifStockSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        da = annuler_demande(da, ser.validated_data["motif"], auteur=request.user, request=request)
        return Response({"id": str(da.pk), "statut": da.statut}, status=status.HTTP_200_OK)


class CommandeCreateView(APIView):
    """`POST /api/v1/stocks/commandes/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.bc_emettre")]

    @extend_schema(
        summary="Émettre un bon de commande",
        tags=["stock"],
        request=CommandeCreationSerializer,
    )
    def post(self, request):
        ser = CommandeCreationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        bc = creer_commande(ser.validated_data, auteur=request.user, request=request)
        return Response(
            {"id": str(bc.pk), "reference": bc.reference}, status=status.HTTP_201_CREATED
        )


class CommandeTransmettreView(APIView):
    """`POST /api/v1/stocks/commandes/<uuid:pk>/transmettre/`."""

    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.bc_emettre")]

    @extend_schema(summary="Transmettre un bon de commande", tags=["stock"])
    def post(self, request, pk):
        bc = get_object_or_404(BonCommande, pk=pk)
        bc = transmettre_commande(bc, auteur=request.user, request=request)
        return Response({"id": str(bc.pk), "statut": bc.statut}, status=status.HTTP_200_OK)


class CommandeCloturerView(APIView):
    """`POST /api/v1/stocks/commandes/<uuid:pk>/cloturer/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.bc_cloturer")]

    @extend_schema(
        summary="Clôturer un bon de commande partiel",
        tags=["stock"],
        request=MotifStockSerializer,
    )
    def post(self, request, pk):
        bc = get_object_or_404(BonCommande, pk=pk)
        ser = MotifStockSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        bc = cloturer_commande(
            bc, ser.validated_data["motif"], auteur=request.user, request=request
        )
        return Response({"id": str(bc.pk), "statut": bc.statut}, status=status.HTTP_200_OK)


class CommandeAnnulerView(APIView):
    """`POST /api/v1/stocks/commandes/<uuid:pk>/annuler/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.bc_emettre")]

    @extend_schema(
        summary="Annuler un bon de commande",
        tags=["stock"],
        request=MotifStockSerializer,
    )
    def post(self, request, pk):
        bc = get_object_or_404(BonCommande, pk=pk)
        ser = MotifStockSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        bc = annuler_commande(bc, ser.validated_data["motif"], auteur=request.user, request=request)
        return Response({"id": str(bc.pk), "statut": bc.statut}, status=status.HTTP_200_OK)


class ReceptionCreateView(APIView):
    """`POST /api/v1/stocks/receptions/`."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.reception_saisir")]

    @extend_schema(
        summary="Saisir une réception de livraison terrain",
        tags=["stock"],
        request=ReceptionCreationSerializer,
    )
    def post(self, request):
        ser = ReceptionCreationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rec = creer_reception(ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(rec.pk), "statut": rec.statut}, status=status.HTTP_201_CREATED)


class ReceptionJustificatifView(APIView):
    """`POST /api/v1/stocks/receptions/<uuid:pk>/justificatif/`."""

    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.justificatif_uploader")]

    @extend_schema(summary="Déposer le bon de livraison signé", tags=["stock"])
    def post(self, request, pk):
        rec = get_object_or_404(ReceptionChantier, pk=pk)
        fichier = request.FILES.get("justificatif") or request.FILES.get("fichier")
        if fichier is None:
            raise ErreurMetier("Sélectionnez le fichier du bon de livraison signé.")
        rec = deposer_justificatif(rec, fichier, auteur=request.user, request=request)
        return Response(
            {"id": str(rec.pk), "statut": rec.statut, "numero_brv": rec.numero_brv},
            status=status.HTTP_200_OK,
        )


class ReceptionValiderView(APIView):
    """`POST /api/v1/stocks/receptions/<uuid:pk>/valider/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.brv_valider_ct", "stock.brv_valider_cp"),
    ]

    @extend_schema(
        summary="Valider techniquement une réception",
        tags=["stock"],
        request=ReceptionValidationSerializer,
    )
    def post(self, request, pk):
        rec = get_object_or_404(ReceptionChantier, pk=pk)
        ser = ReceptionValidationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rec = valider_reception(rec, ser.validated_data, auteur=request.user, request=request)
        return Response(
            {"id": str(rec.pk), "statut": rec.statut, "numero_brv": rec.numero_brv},
            status=status.HTTP_200_OK,
        )


class ReceptionRejeterView(APIView):
    """`POST /api/v1/stocks/receptions/<uuid:pk>/rejeter/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.brv_valider_ct", "stock.brv_valider_cp"),
    ]

    @extend_schema(
        summary="Rejeter une réception",
        tags=["stock"],
        request=MotifStockSerializer,
    )
    def post(self, request, pk):
        rec = get_object_or_404(ReceptionChantier, pk=pk)
        ser = MotifStockSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rec = rejeter_reception(
            rec, ser.validated_data["motif"], auteur=request.user, request=request
        )
        return Response({"id": str(rec.pk), "statut": rec.statut}, status=status.HTTP_200_OK)


class AchatDirectCreateView(APIView):
    """`POST /api/v1/stocks/achats-directs/`."""

    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.reception_saisir", "stock.mouvement_manuel_creer"),
    ]

    @extend_schema(
        summary="Enregistrer un achat direct terrain avec ticket",
        tags=["stock"],
        request=AchatDirectCreationSerializer,
    )
    def post(self, request):
        ser = AchatDirectCreationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ad = creer_achat_direct(ser.validated_data, auteur=request.user, request=request)
        return Response(
            {
                "id": str(ad.pk),
                "reference": ad.reference,
                "statut_controle": ad.statut_controle,
            },
            status=status.HTTP_201_CREATED,
        )


class AchatDirectControlerView(APIView):
    """`POST /api/v1/stocks/achats-directs/<uuid:pk>/controler/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.brv_valider_cp", "stock.bc_emettre"),
    ]

    @extend_schema(
        summary="Contrôler a posteriori un achat direct terrain",
        tags=["stock"],
        request=AchatDirectControleSerializer,
    )
    def post(self, request, pk):
        achat = get_object_or_404(AchatDirectTerrain, pk=pk)
        ser = AchatDirectControleSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        achat = controler_achat_direct(
            achat,
            conforme=ser.validated_data["conforme"],
            commentaire=ser.validated_data.get("commentaire", ""),
            auteur=request.user,
            request=request,
        )
        return Response(
            {"id": str(achat.pk), "statut_controle": achat.statut_controle},
            status=status.HTTP_200_OK,
        )


class StockInitialView(APIView):
    """`POST /api/v1/stocks/stock-initial/`."""

    parser_classes = [JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.inventaire_valider", "stock.mouvement_manuel_creer"),
    ]

    @extend_schema(
        summary="Enregistrer une reprise de stock initial",
        tags=["stock"],
        request=StockInitialSerializer,
    )
    def post(self, request):
        ser = StockInitialSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        mvt = enregistrer_stock_initial(ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(mvt.pk)}, status=status.HTTP_201_CREATED)


class MouvementManuelView(APIView):
    """`POST /api/v1/stocks/mouvements/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.mouvement_manuel_creer")]

    @extend_schema(
        summary="Enregistrer une sortie manuelle de stock",
        tags=["stock"],
        request=MouvementManuelSerializer,
    )
    def post(self, request):
        ser = MouvementManuelSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        mvt = creer_mouvement_manuel(ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(mvt.pk)}, status=status.HTTP_201_CREATED)


class TransfertExpedierView(APIView):
    """`POST /api/v1/stocks/transferts/`."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.transfert_inter_chantiers"),
    ]

    @extend_schema(
        summary="Expédier un transfert inter-chantiers",
        tags=["stock"],
        request=TransfertExpeditionSerializer,
    )
    def post(self, request):
        ser = TransfertExpeditionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tr = expedier_transfert(ser.validated_data, auteur=request.user, request=request)
        return Response(
            {"id": str(tr.pk), "reference": tr.reference, "statut": tr.statut},
            status=status.HTTP_201_CREATED,
        )


class TransfertConfirmerView(APIView):
    """`POST /api/v1/stocks/transferts/<uuid:pk>/confirmer/`."""

    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [
        IsAuthenticated,
        PermissionStock.parmi("stock.reception_saisir", "stock.transfert_inter_chantiers"),
    ]

    @extend_schema(
        summary="Confirmer l'arrivée d'un transfert inter-chantiers",
        tags=["stock"],
        request=TransfertConfirmationSerializer,
    )
    def post(self, request, pk):
        tr = get_object_or_404(TransfertStock, pk=pk)
        ser = TransfertConfirmationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tr = confirmer_reception_transfert(
            tr, ser.validated_data, auteur=request.user, request=request
        )
        return Response({"id": str(tr.pk), "statut": tr.statut}, status=status.HTTP_200_OK)


class InventaireCreateView(APIView):
    """`POST /api/v1/stocks/inventaires/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.inventaire_realiser")]

    @extend_schema(
        summary="Ouvrir une session d'inventaire physique",
        tags=["stock"],
        request=InventaireOuvertureSerializer,
    )
    def post(self, request):
        ser = InventaireOuvertureSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        inv = ouvrir_inventaire(
            ser.validated_data["projet"], auteur=request.user, request=request
        )
        return Response(
            {"id": str(inv.pk), "reference": inv.reference}, status=status.HTTP_201_CREATED
        )


class InventaireComptageView(APIView):
    """`PATCH /api/v1/stocks/inventaires/<uuid:pk>/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.inventaire_realiser")]

    @extend_schema(
        summary="Enregistrer les quantités comptées d'un inventaire",
        tags=["stock"],
        request=InventaireComptageSerializer,
    )
    def patch(self, request, pk):
        inv = get_object_or_404(SessionInventaire, pk=pk)
        ser = InventaireComptageSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        inv = enregistrer_comptage(inv, ser.validated_data, auteur=request.user, request=request)
        return Response({"id": str(inv.pk)}, status=status.HTTP_200_OK)


class InventaireValiderView(APIView):
    """`POST /api/v1/stocks/inventaires/<uuid:pk>/valider/`."""

    parser_classes = [JSONParser]
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.inventaire_valider")]

    @extend_schema(summary="Valider un inventaire et passer les ajustements", tags=["stock"])
    def post(self, request, pk):
        inv = get_object_or_404(SessionInventaire, pk=pk)
        commentaire = str(request.data.get("commentaire") or "")
        inv = valider_inventaire(inv, commentaire=commentaire, auteur=request.user, request=request)
        return Response({"id": str(inv.pk), "statut": inv.statut}, status=status.HTTP_200_OK)
