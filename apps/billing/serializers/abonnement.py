"""Sérialiseurs pour l'abonnement et le plan — MLD §4.3 et §4.4."""

from rest_framework import serializers

from apps.billing.models import Abonnement, Plan

__all__ = ["AbonnementSerializer", "PlanResumeSerializer"]


class PlanResumeSerializer(serializers.ModelSerializer):
    """Résumé du plan souscrit."""

    class Meta:
        model = Plan
        fields = [
            "code",
            "libelle",
            "limite_projets",
            "limite_utilisateurs",
            "limite_stockage_mo",
            "acces_ia",
        ]


class AbonnementSerializer(serializers.ModelSerializer):
    """Sérialiseur pour la lecture de l'abonnement de l'entreprise — T-025 §8."""

    plan = PlanResumeSerializer(read_only=True)
    jours_essai_restants = serializers.IntegerField(read_only=True)
    est_expire = serializers.SerializerMethodField()
    lecture_seule = serializers.SerializerMethodField()
    paiement_en_cours = serializers.SerializerMethodField()
    stockage_utilise_octets = serializers.SerializerMethodField()
    stockage_utilise_mo = serializers.SerializerMethodField()

    class Meta:
        model = Abonnement
        fields = [
            "id",
            "statut",
            "plan",
            "date_debut",
            "date_fin",
            "fin_essai",
            "jours_essai_restants",
            "est_expire",
            "lecture_seule",
            "renouvellement_auto",
            "paiement_en_cours",
            "stockage_utilise_octets",
            "stockage_utilise_mo",
        ]

    def get_est_expire(self, obj: Abonnement) -> bool:
        """Indique si l'abonnement est expiré ou suspendu."""
        if obj.statut in (
            Abonnement.Statut.SUSPENDU,
            Abonnement.Statut.RESILIE,
            Abonnement.Statut.IMPAYE,
        ):
            return True
        if obj.lecture_seule_depuis is not None:
            return True
        if obj.statut == Abonnement.Statut.ESSAI:
            restants = obj.jours_essai_restants
            return restants is not None and restants <= 0
        return False

    def get_lecture_seule(self, obj: Abonnement) -> bool:
        """Indique si l'espace est restreint en lecture seule."""
        return obj.lecture_seule_depuis is not None or self.get_est_expire(obj)

    def get_paiement_en_cours(self, obj: Abonnement) -> dict | None:
        """Retourne les détails d'un paiement en cours de confirmation Mobile Money."""
        from apps.billing.services.paiement import PaiementAbonnementService

        return PaiementAbonnementService.recuperer_paiement_en_cours(obj.entreprise)

    def _usage_stockage(self, obj: Abonnement) -> dict:
        cache = getattr(self, "_cache_stockage", None)
        if cache is None:
            from apps.ged.selectors.stockage import calculer_usage_stockage_entreprise

            cache = {}
            self._cache_stockage = cache
        cle = str(obj.entreprise_id)
        if cle not in cache:
            cache[cle] = calculer_usage_stockage_entreprise(obj.entreprise_id)
        return cache[cle]

    def get_stockage_utilise_octets(self, obj: Abonnement) -> int:
        return int(self._usage_stockage(obj)["stockage_utilise_octets"])

    def get_stockage_utilise_mo(self, obj: Abonnement) -> float:
        return float(self._usage_stockage(obj)["stockage_utilise_mo"])
