"""Serializers des liens de partage externe temporaire 72 h (tâche 3.9)."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.ged.models import PartageDocument
from apps.ged.serializers.documents import AuteurGedSerializer, _serialiser_auteur

__all__ = [
    "DocumentPartagePublicSerializer",
    "PartageCreationSerializer",
    "PartageDocumentSerializer",
    "PartageGlobalSerializer",
]


class PartageCreationSerializer(serializers.Serializer):
    """Entrée JSON facultative pour `POST /api/v1/ged/documents/{id}/partages/`."""

    destinataire = serializers.CharField(
        max_length=150, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    note = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    duree_heures = serializers.ChoiceField(
        choices=[(24, "24 heures"), (72, "72 heures"), (168, "7 jours")],
        required=False,
        default=72,
    )


class PartageDocumentSerializer(serializers.ModelSerializer):
    """Représentation interne d'un lien de partage externe temporaire."""

    url_publique = serializers.CharField(read_only=True)
    est_actif = serializers.BooleanField(read_only=True)
    cree_par = serializers.SerializerMethodField()

    class Meta:
        model = PartageDocument
        fields = [
            "id",
            "jeton",
            "url_publique",
            "destinataire",
            "note",
            "cree_par",
            "cree_le",
            "expire_le",
            "revoque",
            "est_actif",
            "consultations",
        ]
        read_only_fields = fields

    @extend_schema_field(AuteurGedSerializer(allow_null=True))
    def get_cree_par(self, obj: PartageDocument) -> dict[str, str] | None:
        return _serialiser_auteur(obj.cree_par)


class PartageGlobalSerializer(PartageDocumentSerializer):
    """Représentation consolidée pour la vue transversale `GET /api/v1/ged/partages/`."""

    document_id = serializers.UUIDField(read_only=True)
    document_nom = serializers.CharField(source="document.nom", read_only=True)
    document_categorie = serializers.CharField(source="document.categorie", read_only=True)
    projet_id = serializers.UUIDField(source="document.projet_id", read_only=True)
    projet_nom = serializers.CharField(source="document.projet.nom", read_only=True)
    projet_reference = serializers.CharField(source="document.projet.reference", read_only=True)

    class Meta(PartageDocumentSerializer.Meta):
        fields = [
            *PartageDocumentSerializer.Meta.fields,
            "document_id",
            "document_nom",
            "document_categorie",
            "projet_id",
            "projet_nom",
            "projet_reference",
        ]
        read_only_fields = fields


class _DocumentResumePublicSerializer(serializers.Serializer):
    nom = serializers.CharField(read_only=True)
    categorie = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True)
    version = serializers.CharField(read_only=True)
    nom_fichier = serializers.CharField(read_only=True)
    taille = serializers.IntegerField(read_only=True)
    mime_type = serializers.CharField(read_only=True)
    hash_sha256 = serializers.CharField(read_only=True)
    depose_le = serializers.DateTimeField(read_only=True)


class DocumentPartagePublicSerializer(serializers.Serializer):
    """Représentation publique anonyme (`GET /api/v1/public/partages/{jeton}/`)."""

    jeton = serializers.CharField(read_only=True)
    expire_le = serializers.DateTimeField(read_only=True)
    destinataire = serializers.CharField(read_only=True)
    note = serializers.CharField(read_only=True)
    entreprise_nom = serializers.CharField(read_only=True)
    entreprise_nom_commercial = serializers.CharField(
        read_only=True, required=False, allow_blank=True, default=""
    )
    entreprise_logo = serializers.CharField(
        read_only=True, required=False, allow_blank=True, default=""
    )
    entreprise_logo_1x = serializers.CharField(
        read_only=True, required=False, allow_blank=True, default=""
    )
    couleur_primaire = serializers.CharField(
        read_only=True, required=False, allow_blank=True, default=""
    )
    projet_nom = serializers.CharField(read_only=True)
    projet_reference = serializers.CharField(read_only=True)
    document = _DocumentResumePublicSerializer(read_only=True)
