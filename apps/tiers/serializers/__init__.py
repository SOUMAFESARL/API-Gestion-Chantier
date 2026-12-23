"""Serializers pour l'application tiers."""

from __future__ import annotations

from decimal import Decimal

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiTypes, extend_schema_field
from rest_framework import serializers

from apps.core.droits import peut_voir_montants
from apps.core.enums import RoleTiersChoix, TypeTiers
from apps.core.purger_montants import purger_montants_stock, valider_ecriture_montant
from apps.stock.models import ArticleCatalogue
from apps.tiers.models import ArticleFournisseur, RoleTiers, Tiers
from apps.tiers.selectors import (
    nombre_projets_par_tiers,
    projets_lies_du_tiers,
    references_du_tiers,
)
from apps.tiers.services import creer_tiers, modifier_tiers

__all__ = [
    "ArticleFournisseurEcritureSerializer",
    "ArticleFournisseurSerializer",
    "RoleTiersSerializer",
    "TiersCreationSerializer",
    "TiersDetailSerializer",
    "TiersSerializer",
]


class RoleTiersSerializer(serializers.ModelSerializer):
    libelle = serializers.CharField(source="get_role_display", read_only=True)

    class Meta:
        model = RoleTiers
        fields = ["id", "role", "libelle"]


class TiersSerializer(serializers.ModelSerializer):
    type_tiers_libelle = serializers.CharField(source="get_type_tiers_display", read_only=True)
    roles = RoleTiersSerializer(many=True, read_only=True)
    roles_codes = serializers.SerializerMethodField()
    nombre_projets = serializers.SerializerMethodField()
    contrat_url = serializers.SerializerMethodField()

    class Meta:
        model = Tiers
        fields = [
            "id",
            "type_tiers",
            "type_tiers_libelle",
            "raison_sociale",
            "rccm",
            "nif",
            "telephone",
            "email",
            "adresse",
            "ville",
            "note_evaluation",
            "est_actif",
            "contrat_nom",
            "contrat_url",
            "roles",
            "roles_codes",
            "nombre_projets",
            "cree_le",
            "modifie_le",
        ]

    @extend_schema_field(OpenApiTypes.STR)
    def get_contrat_url(self, obj: Tiers) -> str | None:
        if not obj.contrat_fichier:
            return None
        return f"/tiers/{obj.pk}/contrat/"

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_roles_codes(self, obj: Tiers) -> list[str]:
        return [r.role for r in obj.roles.all() if r.supprime_le is None]

    @extend_schema_field(serializers.IntegerField())
    def get_nombre_projets(self, obj: Tiers) -> int:
        nombres = (self.context or {}).get("nombres_projets")
        if nombres is not None:
            return int(nombres.get(obj.pk, 0))
        return int(nombre_projets_par_tiers([obj.pk]).get(obj.pk, 0))


class TiersDetailSerializer(TiersSerializer):
    """Forme détaillée d'un tiers avec les projets liés et l'état de référencement."""

    projets_lies = serializers.SerializerMethodField()
    est_reference = serializers.SerializerMethodField()

    class Meta(TiersSerializer.Meta):
        fields = [
            *TiersSerializer.Meta.fields,
            "projets_lies",
            "est_reference",
        ]

    def _projets_lies(self, obj: Tiers) -> list[dict]:
        if not hasattr(obj, "_projets_lies_cache"):
            obj._projets_lies_cache = projets_lies_du_tiers(obj)
        return obj._projets_lies_cache

    @extend_schema_field(serializers.IntegerField())
    def get_nombre_projets(self, obj: Tiers) -> int:
        return len(self._projets_lies(obj))

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_projets_lies(self, obj: Tiers) -> list[dict]:
        return self._projets_lies(obj)

    @extend_schema_field(serializers.BooleanField())
    def get_est_reference(self, obj: Tiers) -> bool:
        return bool(references_du_tiers(obj))


class TiersCreationSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    type_tiers = serializers.ChoiceField(choices=TypeTiers.choices, default=TypeTiers.ENTREPRISE)
    raison_sociale = serializers.CharField(max_length=200)
    telephone = serializers.CharField(max_length=30)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    adresse = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    ville = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    rccm = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    nif = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    note_evaluation = serializers.DecimalField(
        max_digits=3,
        decimal_places=2,
        min_value=Decimal("0"),
        max_value=Decimal("5"),
        required=False,
        allow_null=True,
    )
    est_actif = serializers.BooleanField(required=False, default=True)
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=RoleTiersChoix.choices),
        required=False,
        default=list,
    )

    def validate_raison_sociale(self, value: str) -> str:
        propre = (value or "").strip()
        if not propre:
            raise serializers.ValidationError(_("La raison sociale est obligatoire."))
        return propre

    def validate_telephone(self, value: str) -> str:
        propre = (value or "").strip()
        if not propre:
            raise serializers.ValidationError(_("Le numéro de téléphone est obligatoire."))
        return propre

    def create(self, validated_data):
        request = (self.context or {}).get("request")
        auteur = getattr(request, "user", None) if request else None
        return creer_tiers(validated_data, auteur=auteur)

    def update(self, instance, validated_data):
        request = (self.context or {}).get("request")
        auteur = getattr(request, "user", None) if request else None
        return modifier_tiers(instance, validated_data, auteur=auteur)


class ArticleFournisseurSerializer(serializers.ModelSerializer):
    tiers_id = serializers.UUIDField(read_only=True)
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True)
    article_id = serializers.UUIDField(read_only=True)
    article_code = serializers.CharField(source="article.code", read_only=True)
    article_libelle = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.get_unite_mesure_display", read_only=True)

    class Meta:
        model = ArticleFournisseur
        fields = [
            "id",
            "tiers_id",
            "tiers_nom",
            "article_id",
            "article_code",
            "article_libelle",
            "unite",
            "reference_fournisseur",
            "delai_livraison_jours",
            "prix_indicatif_centimes",
            "est_prefere",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = (self.context or {}).get("request")
        user = getattr(request, "user", None) if request else None
        if not peut_voir_montants(user, request):
            return purger_montants_stock(data)
        return data


class ArticleFournisseurEcritureSerializer(serializers.Serializer):
    article_id = serializers.UUIDField(required=False)
    reference_fournisseur = serializers.CharField(max_length=100, required=False, allow_blank=True)
    delai_livraison_jours = serializers.IntegerField(min_value=0, max_value=365, required=False)
    prix_indicatif_centimes = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    est_prefere = serializers.BooleanField(required=False, default=False)

    def validate_prix_indicatif_centimes(self, value):
        request = (self.context or {}).get("request")
        return valider_ecriture_montant(value, request=request, champ="prix_indicatif_centimes")

    def validate(self, attrs):
        if self.instance is None and "article_id" not in attrs:
            raise serializers.ValidationError({"article_id": _("L'article est obligatoire.")})
        if "article_id" in attrs:
            article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
            if article is None:
                raise serializers.ValidationError({"article_id": _("Article introuvable.")})
            attrs["article"] = article
        return attrs
