"""Filtres et représentation des consultations de stock."""

from functools import cached_property

from rest_framework import serializers

from apps.core.droits import peut_voir_montants
from apps.stock.selectors.etat import representer_mouvement


class FiltresStockSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField(required=False)
    article_id = serializers.UUIDField(required=False)


class TrancheValorisationSerializer(serializers.Serializer):
    quantite = serializers.FloatField()
    cout_unitaire_centimes = serializers.IntegerField(allow_null=True)
    valorisation_centimes = serializers.IntegerField()


class SoldeStockSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    projet_nom = serializers.CharField()
    article_id = serializers.UUIDField()
    quantite = serializers.FloatField()
    seuil_minimum = serializers.FloatField()
    seuil_critique = serializers.FloatField(allow_null=True)
    seuil_personnalise = serializers.BooleanField()
    en_alerte = serializers.BooleanField()
    en_rupture = serializers.BooleanField()
    cout_unitaire_centimes = serializers.IntegerField(required=False, allow_null=True)
    valorisation_centimes = serializers.IntegerField(required=False)
    tranches_valorisation = TrancheValorisationSerializer(many=True, required=False)


class RuptureStockSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    projet_id = serializers.UUIDField()
    projet_nom = serializers.CharField()
    element_id = serializers.UUIDField()
    element_libelle = serializers.CharField()
    date_debut_tache = serializers.CharField(allow_null=True)
    article_id = serializers.UUIDField()
    article_code = serializers.CharField()
    article_libelle = serializers.CharField()
    unite = serializers.CharField()
    quantite_prevue = serializers.FloatField()
    quantite_disponible = serializers.FloatField()
    quantite_manquante = serializers.FloatField()
    delai_livraison_jours = serializers.IntegerField()
    critique = serializers.BooleanField()
    fournisseur_suggere_id = serializers.UUIDField(allow_null=True)
    fournisseur_suggere_nom = serializers.CharField(allow_null=True)
    prix_indicatif_centimes = serializers.IntegerField(required=False)


class JournalStockSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    horodatage = serializers.CharField()
    projet_id = serializers.UUIDField()
    projet_nom = serializers.CharField()
    article_id = serializers.UUIDField()
    type = serializers.CharField()
    source = serializers.CharField()
    quantite = serializers.FloatField()
    reference = serializers.CharField()
    auteur = serializers.DictField(allow_null=True)
    motif = serializers.CharField()
    projet_destination_id = serializers.UUIDField(allow_null=True)
    parent_id = serializers.UUIDField(allow_null=True)
    cout_unitaire_centimes = serializers.IntegerField(required=False)

    @cached_property
    def voir_montants(self):
        request = self.context["request"]
        return peut_voir_montants(request.user, request)

    def to_representation(self, instance):
        return representer_mouvement(instance, voir_montants=self.voir_montants)
