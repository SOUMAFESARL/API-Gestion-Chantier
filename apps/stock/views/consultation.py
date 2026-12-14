"""Consultation paginée des stocks par chantier et article."""

from drf_spectacular.utils import extend_schema
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated

from apps.core.pagination import PaginationStandard
from apps.stock.permissions import PermissionStock
from apps.stock.selectors.etat import consulter_stock
from apps.stock.serializers.consultation import (
    FiltresStockSerializer,
    JournalStockSerializer,
    RuptureStockSerializer,
    SoldeStockSerializer,
)


@extend_schema(tags=["stock"], parameters=[FiltresStockSerializer])
class ConsultationStockView(ListAPIView):
    permission_classes = [IsAuthenticated, PermissionStock.parmi("stock.lire")]
    pagination_class = PaginationStandard
    filter_backends = []
    rubrique = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return []
        filtres = FiltresStockSerializer(data=self.request.query_params)
        filtres.is_valid(raise_exception=True)
        return consulter_stock(
            self.request.user, self.request, self.rubrique, **filtres.validated_data
        )


class SoldesStockView(ConsultationStockView):
    """Quantités, seuils et valorisation selon les droits."""

    rubrique = "soldes"
    serializer_class = SoldeStockSerializer


class RupturesStockView(ConsultationStockView):
    """Besoins prévisionnels non couverts par le stock et les commandes."""

    rubrique = "ruptures"
    serializer_class = RuptureStockSerializer


class JournalStockView(ConsultationStockView):
    """Historique complet des mouvements, du plus récent au plus ancien."""

    rubrique = "journal"
    serializer_class = JournalStockSerializer
