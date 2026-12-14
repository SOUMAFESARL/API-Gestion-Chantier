"""Serializers du réglage de l'en-tête et du pied des documents."""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from apps.projets.models.parametres_documents import (
    ALIGNEMENTS_DOCUMENT,
    CODES_MENTIONS,
    POSITIONS_VERTICALES_DOCUMENT,
    ParametresDocuments,
)

ALIGNEMENTS_VALIDES = {code for code, _ in ALIGNEMENTS_DOCUMENT}
POSITIONS_VALIDES = {code for code, _ in POSITIONS_VERTICALES_DOCUMENT}
CLES_PLACEMENT_ENTETE = {*CODES_MENTIONS, "logo", "texte_libre"}
CLES_PLACEMENT_PIED = {*CODES_MENTIONS, "texte_libre"}


class ChampPlacementsDocument(serializers.DictField):
    """Dictionnaire `{code: {'h': 'GAUCHE|CENTRE|DROITE', 'v': 'HAUT|BAS'}}`."""

    def __init__(self, cles_admises: set[str], **kwargs):
        self.cles_admises = cles_admises
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        brut = super().to_internal_value(data)
        propre: dict[str, dict[str, str]] = {}
        for cle, val in brut.items():
            if cle not in self.cles_admises:
                raise serializers.ValidationError(
                    _("Clé de placement inconnue : %(cle)s.") % {"cle": cle}
                )
            if not isinstance(val, dict):
                raise serializers.ValidationError(_("Placement invalide pour %(cle)s.") % {"cle": cle})
            h = val.get("h", "GAUCHE")
            v = val.get("v", "HAUT")
            if h not in ALIGNEMENTS_VALIDES or v not in POSITIONS_VALIDES:
                raise serializers.ValidationError(
                    _("Alignement ou position invalide pour %(cle)s.") % {"cle": cle}
                )
            propre[cle] = {"h": h, "v": v}
        return propre

__all__ = [
    "DocumentsEnteteSerializer",
    "DocumentsPiedSerializer",
    "DocumentsReponseSerializer",
    "ParametresDocumentsSerializer",
]


class ChampCodesMentions(serializers.ListField):
    """Liste ordonnée de codes de mentions : un code inconnu ou répété est refusé (400)."""

    child = serializers.CharField()

    def to_internal_value(self, data):
        codes = super().to_internal_value(data)
        inconnus = [code for code in codes if code not in CODES_MENTIONS]
        if inconnus:
            raise serializers.ValidationError(
                _("Code de mention inconnu : %(codes)s. Codes admis : %(admis)s.")
                % {"codes": ", ".join(inconnus), "admis": ", ".join(CODES_MENTIONS)}
            )
        if len(set(codes)) != len(codes):
            raise serializers.ValidationError(_("Une mention ne peut figurer qu'une fois."))
        return codes


class ParametresDocumentsSerializer(serializers.ModelSerializer):
    """Le réglage tel qu'il est stocké — lecture et modification partielle."""

    entete_mentions = ChampCodesMentions(required=False)
    pied_mentions = ChampCodesMentions(required=False)
    entete_texte_libre = serializers.CharField(
        max_length=200, required=False, allow_blank=True
    )
    pied_texte_libre = serializers.CharField(
        max_length=300, required=False, allow_blank=True
    )

    entete_placements = ChampPlacementsDocument(CLES_PLACEMENT_ENTETE, required=False)
    pied_placements = ChampPlacementsDocument(CLES_PLACEMENT_PIED, required=False)

    class Meta:
        model = ParametresDocuments
        fields = [
            "entete_afficher_logo",
            "entete_mentions",
            "entete_texte_libre",
            "entete_alignement",
            "entete_position_logo",
            "entete_placements",
            "pied_mentions",
            "pied_texte_libre",
            "pied_alignement",
            "pied_position",
            "pied_placements",
        ]


class PlacementElementSerializer(serializers.Serializer):
    h = serializers.CharField()
    v = serializers.CharField()


class ElementDocumentResoluSerializer(serializers.Serializer):
    code = serializers.CharField()
    texte = serializers.CharField()
    h = serializers.CharField()
    v = serializers.CharField()


class DocumentsEnteteSerializer(serializers.Serializer):
    logo_url = serializers.CharField(allow_null=True)
    logo_placement = PlacementElementSerializer(required=False)
    lignes = serializers.ListField(child=serializers.CharField())
    elements = ElementDocumentResoluSerializer(many=True, required=False)


class DocumentsPiedSerializer(serializers.Serializer):
    lignes = serializers.ListField(child=serializers.CharField())
    elements = ElementDocumentResoluSerializer(many=True, required=False)


class DocumentsReponseSerializer(serializers.Serializer):
    """Réponse de `GET` et `PATCH /api/v1/entreprise/documents/`."""

    reglage = ParametresDocumentsSerializer()
    entete = DocumentsEnteteSerializer()
    pied = DocumentsPiedSerializer()
