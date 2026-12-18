"""Serializers d'entrée du module Stock et Parc d'engins."""

from __future__ import annotations

import json
from decimal import Decimal

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from apps.core.enums import (
    CategorieArticle,
    StatutEquipementParc,
    TypeDetentionEquipement,
    TypeEquipementParc,
    TypeInterventionEquipement,
    UniteMesure,
)
from apps.projets.models import Element, Projet
from apps.stock.models import ArticleCatalogue, BonCommande, DemandeApprovisionnement
from apps.tiers.models import Tiers

__all__ = [
    "AchatDirectControleSerializer",
    "AchatDirectCreationSerializer",
    "ArticleEcritureSerializer",
    "ClotureMobilisationSerializer",
    "CommandeCreationSerializer",
    "DemandeEcritureSerializer",
    "EquipementEcritureSerializer",
    "InterventionCreationSerializer",
    "InventaireComptageSerializer",
    "InventaireOuvertureSerializer",
    "MobilisationCreationSerializer",
    "MotifStockSerializer",
    "MouvementManuelSerializer",
    "ReceptionCreationSerializer",
    "ReceptionValidationSerializer",
    "SeuilChantierSerializer",
    "StockInitialSerializer",
    "TransfertConfirmationSerializer",
    "TransfertExpeditionSerializer",
]


def _charger_json_si_texte(valeur):
    if isinstance(valeur, str):
        try:
            return json.loads(valeur)
        except (json.JSONDecodeError, ValueError):
            return valeur
    return valeur


class ArticleEcritureSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=50, required=False)
    designation = serializers.CharField(max_length=200, required=False)
    categorie = serializers.ChoiceField(choices=CategorieArticle.choices, required=False)
    famille = serializers.CharField(max_length=100, required=False, allow_blank=True)
    unite_mesure = serializers.ChoiceField(choices=UniteMesure.choices, required=False)
    seuil_alerte_defaut = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=0, required=False
    )
    prix_unitaire_indicatif_centimes = serializers.IntegerField(
        min_value=0, required=False, allow_null=True
    )
    description = serializers.CharField(required=False, allow_blank=True)
    est_actif = serializers.BooleanField(required=False)


class SeuilChantierSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    article_id = serializers.UUIDField()
    seuil_minimum = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=0)
    seuil_critique = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=0, required=False, allow_null=True
    )
    commentaire = serializers.CharField(max_length=255, required=False, allow_blank=True)

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["projet"] = projet
        attrs["article"] = article
        return attrs


class LigneDemandeInputSerializer(serializers.Serializer):
    article_id = serializers.UUIDField()
    quantite = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    observation = serializers.CharField(max_length=255, required=False, allow_blank=True)

    def validate(self, attrs):
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["article"] = article
        return attrs


class DemandeEcritureSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField(required=False)
    date_souhaitee = serializers.DateField(required=False, allow_null=True)
    observation = serializers.CharField(required=False, allow_blank=True)
    lignes = LigneDemandeInputSerializer(many=True, required=False)

    def validate(self, attrs):
        if "projet_id" in attrs:
            projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
            if projet is None:
                raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
            attrs["projet"] = projet
        elif self.instance is None:
            raise serializers.ValidationError({"projet_id": _("Le chantier est obligatoire.")})
        return attrs


class LigneCommandeInputSerializer(serializers.Serializer):
    article_id = serializers.UUIDField()
    quantite = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    prix_unitaire_centimes = serializers.IntegerField(
        min_value=0, required=False, allow_null=True
    )

    def validate(self, attrs):
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["article"] = article
        return attrs


class CommandeCreationSerializer(serializers.Serializer):
    demande_id = serializers.UUIDField(required=False, allow_null=True)
    projet_id = serializers.UUIDField(required=False, allow_null=True)
    fournisseur_id = serializers.UUIDField()
    date_livraison_prevue = serializers.DateField(required=False, allow_null=True)
    observation = serializers.CharField(required=False, allow_blank=True)
    transmettre = serializers.BooleanField(required=False, default=True)
    lignes = LigneCommandeInputSerializer(many=True)

    def validate(self, attrs):
        demande_id = attrs.pop("demande_id", None)
        if demande_id:
            demande = DemandeApprovisionnement.objects.filter(pk=demande_id).first()
            if demande is None:
                raise serializers.ValidationError({"demande_id": _("Demande introuvable.")})
            attrs["demande"] = demande
        projet_id = attrs.pop("projet_id", None)
        if projet_id:
            projet = Projet.objects.filter(pk=projet_id).first()
            if projet is None:
                raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
            attrs["projet"] = projet
        fournisseur = Tiers.objects.filter(pk=attrs.pop("fournisseur_id")).first()
        if fournisseur is None:
            raise serializers.ValidationError({"fournisseur_id": _("Fournisseur introuvable.")})
        attrs["fournisseur"] = fournisseur
        return attrs


class MotifStockSerializer(serializers.Serializer):
    motif = serializers.CharField(min_length=10)


class LigneReceptionInputSerializer(serializers.Serializer):
    article_id = serializers.UUIDField()
    quantite_recue = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=0)
    conforme = serializers.BooleanField(default=True)
    motif = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["article"] = article
        return attrs


class ReceptionCreationSerializer(serializers.Serializer):
    bon_commande_id = serializers.UUIDField()
    tout_conforme = serializers.BooleanField(required=False, default=False)
    observation = serializers.CharField(required=False, allow_blank=True, default="")
    photos = serializers.JSONField(required=False, default=list)
    justificatif = serializers.FileField(required=False, allow_null=True)
    lignes = serializers.JSONField(required=False, default=list)

    def validate(self, attrs):
        bc = BonCommande.objects.filter(pk=attrs.pop("bon_commande_id")).first()
        if bc is None:
            raise serializers.ValidationError(
                {"bon_commande_id": _("Bon de commande introuvable.")}
            )
        attrs["bon_commande"] = bc
        lignes_raw = _charger_json_si_texte(attrs.get("lignes") or [])
        if lignes_raw:
            ser = LigneReceptionInputSerializer(data=lignes_raw, many=True)
            ser.is_valid(raise_exception=True)
            attrs["lignes"] = ser.validated_data
        else:
            attrs["lignes"] = []
        photos_raw = _charger_json_si_texte(attrs.get("photos") or [])
        attrs["photos"] = photos_raw if isinstance(photos_raw, list) else []
        return attrs


class ReceptionValidationSerializer(serializers.Serializer):
    commentaire = serializers.CharField(required=False, allow_blank=True, default="")
    lignes = serializers.DictField(
        child=serializers.DecimalField(max_digits=14, decimal_places=3, min_value=0),
        required=False,
        default=dict,
    )


class AchatDirectCreationSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    article_id = serializers.UUIDField()
    fournisseur_id = serializers.UUIDField(required=False, allow_null=True)
    fournisseur_nom_libre = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )
    quantite = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    prix_unitaire_centimes = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    montant_total_centimes = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    date_achat = serializers.DateField(required=False, allow_null=True)
    observation = serializers.CharField(required=False, allow_blank=True, default="")
    fichier_justificatif = serializers.FileField()

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["projet"] = projet
        attrs["article"] = article
        fid = attrs.pop("fournisseur_id", None)
        if fid:
            tiers = Tiers.objects.filter(pk=fid).first()
            if tiers is None:
                raise serializers.ValidationError({"fournisseur_id": _("Fournisseur introuvable.")})
            attrs["fournisseur"] = tiers
        return attrs


class AchatDirectControleSerializer(serializers.Serializer):
    conforme = serializers.BooleanField()
    commentaire = serializers.CharField(required=False, allow_blank=True, default="")


class StockInitialSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    article_id = serializers.UUIDField()
    quantite = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    cout_unitaire_centimes = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    motif = serializers.CharField(min_length=10)

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["projet"] = projet
        attrs["article"] = article
        return attrs


class MouvementManuelSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    article_id = serializers.UUIDField()
    quantite = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    motif = serializers.CharField(min_length=10)

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["projet"] = projet
        attrs["article"] = article
        return attrs


class TransfertExpeditionSerializer(serializers.Serializer):
    projet_source_id = serializers.UUIDField()
    projet_destination_id = serializers.UUIDField()
    article_id = serializers.UUIDField()
    quantite_expediee = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001")
    )
    motif = serializers.CharField(min_length=10)
    fichier_bon_expedition = serializers.FileField(required=False, allow_null=True)

    def validate(self, attrs):
        src = Projet.objects.filter(pk=attrs.pop("projet_source_id")).first()
        dst = Projet.objects.filter(pk=attrs.pop("projet_destination_id")).first()
        art = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if src is None:
            raise serializers.ValidationError(
                {"projet_source_id": _("Chantier source introuvable.")}
            )
        if dst is None:
            raise serializers.ValidationError(
                {"projet_destination_id": _("Chantier destinataire introuvable.")}
            )
        if art is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["projet_source"] = src
        attrs["projet_destination"] = dst
        attrs["article"] = art
        return attrs


class TransfertConfirmationSerializer(serializers.Serializer):
    quantite_recue = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001"), required=False
    )
    motif_ecart = serializers.CharField(required=False, allow_blank=True, default="")
    fichier_bon_reception = serializers.FileField(required=False, allow_null=True)


class InventaireOuvertureSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        attrs["projet"] = projet
        return attrs


class LigneInventaireInputSerializer(serializers.Serializer):
    article_id = serializers.UUIDField()
    stock_compte = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=0)
    commentaire = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        article = ArticleCatalogue.objects.filter(pk=attrs.pop("article_id")).first()
        if article is None:
            raise serializers.ValidationError({"article_id": _("Article introuvable.")})
        attrs["article"] = article
        return attrs


class InventaireComptageSerializer(serializers.Serializer):
    commentaire = serializers.CharField(required=False, allow_blank=True)
    lignes = LigneInventaireInputSerializer(many=True)


class EquipementEcritureSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=50, required=False)
    type_equipement = serializers.ChoiceField(
        choices=TypeEquipementParc.choices, required=False
    )
    designation = serializers.CharField(max_length=200, required=False)
    categorie = serializers.CharField(max_length=100, required=False, allow_blank=True)
    immatriculation_serie = serializers.CharField(max_length=100, required=False, allow_blank=True)
    type_detention = serializers.ChoiceField(
        choices=TypeDetentionEquipement.choices, required=False
    )
    loueur_id = serializers.UUIDField(required=False, allow_null=True)
    tarif_journalier_centimes = serializers.IntegerField(
        min_value=0, required=False, allow_null=True
    )
    statut = serializers.ChoiceField(choices=StatutEquipementParc.choices, required=False)
    date_prochaine_revision = serializers.DateField(required=False, allow_null=True)
    observation = serializers.CharField(required=False, allow_blank=True)
    est_actif = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if "loueur_id" in attrs:
            lid = attrs.pop("loueur_id")
            if lid is None:
                attrs["loueur"] = None
            else:
                tiers = Tiers.objects.filter(pk=lid).first()
                if tiers is None:
                    raise serializers.ValidationError({"loueur_id": _("Loueur introuvable.")})
                attrs["loueur"] = tiers
        return attrs


class MobilisationCreationSerializer(serializers.Serializer):
    projet_id = serializers.UUIDField()
    element_id = serializers.UUIDField(required=False, allow_null=True)
    date_debut = serializers.DateField(required=False, allow_null=True)
    date_fin_prevue = serializers.DateField(required=False, allow_null=True)
    tarif_journalier_centimes = serializers.IntegerField(
        min_value=0, required=False, allow_null=True
    )
    observation = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        projet = Projet.objects.filter(pk=attrs.pop("projet_id")).first()
        if projet is None:
            raise serializers.ValidationError({"projet_id": _("Chantier introuvable.")})
        attrs["projet"] = projet
        eid = attrs.pop("element_id", None)
        if eid:
            elem = Element.objects.filter(pk=eid, projet=projet).first()
            if elem is None:
                raise serializers.ValidationError({"element_id": _("Tâche introuvable.")})
            attrs["element"] = elem
        return attrs


class ClotureMobilisationSerializer(serializers.Serializer):
    date_fin_reelle = serializers.DateField(required=False, allow_null=True)
    heures_cumulees = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, required=False, allow_null=True
    )


class InterventionCreationSerializer(serializers.Serializer):
    type_intervention = serializers.ChoiceField(choices=TypeInterventionEquipement.choices)
    date_intervention = serializers.DateField(required=False, allow_null=True)
    description = serializers.CharField(min_length=5)
    cout_centimes = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    nouveau_statut = serializers.ChoiceField(
        choices=StatutEquipementParc.choices, required=False, allow_null=True
    )
