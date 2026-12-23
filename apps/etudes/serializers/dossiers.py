"""Serializers d'entrée et de sortie du circuit d'études techniques (A2)."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.core.droits import peut_voir_montants
from apps.core.enums import (
    AvisVisaEtude,
    PorteeVerrouEtude,
)
from apps.core.purger_montants import valider_ecriture_montant
from apps.etudes.models import DerogationEtude, DossierEtude, VisaEtude
from apps.etudes.services.verrou import est_dossier_bloquant

__all__ = [
    "DepotVersionEtudeSerializer",
    "DerogationEtudeCreationSerializer",
    "DerogationEtudeSerializer",
    "DossierEtudeCreationSerializer",
    "DossierEtudeModificationSerializer",
    "DossierEtudeSerializer",
    "VisaEtudeCreationSerializer",
    "VisaEtudeSerializer",
]


class _ElementsIdsField(serializers.ListField):
    child = serializers.UUIDField()

    def to_internal_value(self, data):
        if isinstance(data, str):
            data = [x.strip() for x in data.split(",") if x.strip()]
        return super().to_internal_value(data)


class VisaEtudeSerializer(serializers.ModelSerializer):
    justificatif_document_id = serializers.UUIDField(read_only=True, allow_null=True)
    justificatif_nom = serializers.SerializerMethodField()
    auteur_nom = serializers.SerializerMethodField()

    class Meta:
        model = VisaEtude
        fields = [
            "id",
            "numero_version",
            "etape",
            "avis",
            "date_decision",
            "enregistre_le",
            "commentaire",
            "justificatif_document_id",
            "justificatif_nom",
            "auteur_nom",
        ]
        read_only_fields = fields

    def get_justificatif_nom(self, obj: VisaEtude) -> str | None:
        return obj.justificatif_document.nom if obj.justificatif_document else None

    def get_auteur_nom(self, obj: VisaEtude) -> str:
        if obj.auteur_nom:
            return obj.auteur_nom
        u = obj.auteur_utilisateur or obj.enregistre_par
        if u is None:
            return ""
        return f"{getattr(u, 'prenom', '')} {getattr(u, 'nom', '')}".strip() or getattr(
            u, "email", ""
        )


class DerogationEtudeSerializer(serializers.ModelSerializer):
    accord_moa_document_id = serializers.UUIDField(read_only=True)
    accord_moa_nom = serializers.SerializerMethodField()
    accorde_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = DerogationEtude
        fields = [
            "id",
            "motif",
            "accord_moa_document_id",
            "accord_moa_nom",
            "accorde_par_nom",
            "accorde_le",
            "est_active",
        ]
        read_only_fields = fields

    def get_accord_moa_nom(self, obj: DerogationEtude) -> str:
        return obj.accord_moa_document.nom if obj.accord_moa_document else ""

    def get_accorde_par_nom(self, obj: DerogationEtude) -> str:
        u = obj.accorde_par
        if u is None:
            return ""
        return f"{getattr(u, 'prenom', '')} {getattr(u, 'nom', '')}".strip() or getattr(
            u, "email", ""
        )


class DossierEtudeSerializer(serializers.ModelSerializer):
    projet_id = serializers.UUIDField(read_only=True)
    elements_ids = serializers.SerializerMethodField()
    elements = serializers.SerializerMethodField()
    tiers_bet_id = serializers.UUIDField(read_only=True, allow_null=True)
    tiers_bet_nom = serializers.SerializerMethodField()
    version_courante = serializers.SerializerMethodField()
    versions = serializers.SerializerMethodField()
    est_verrouille_travaux = serializers.SerializerMethodField()
    demarre_sous_derogation = serializers.SerializerMethodField()
    document_bpe_id = serializers.SerializerMethodField()
    justificatif_moa_document_id = serializers.UUIDField(read_only=True, allow_null=True)
    visas = VisaEtudeSerializer(many=True, read_only=True)
    derogations = DerogationEtudeSerializer(many=True, read_only=True)

    class Meta:
        model = DossierEtude
        fields = [
            "id",
            "projet_id",
            "reference",
            "titre",
            "elements_ids",
            "elements",
            "portee_verrou",
            "fournie_par_moa",
            "justificatif_moa_document_id",
            "tiers_bet_id",
            "tiers_bet_nom",
            "cout_prestataire_centimes",
            "version_courante",
            "versions",
            "etape_courante",
            "statut",
            "date_validation_finale",
            "est_verrouille_travaux",
            "demarre_sous_derogation",
            "document_bpe_id",
            "visas",
            "derogations",
            "cree_le",
            "modifie_le",
        ]
        read_only_fields = fields

    def to_representation(self, instance: DossierEtude) -> dict[str, Any]:
        donnees = super().to_representation(instance)
        request = self.context.get("request") if self.context else None
        user = getattr(request, "user", None) if request else None
        if not peut_voir_montants(user, request):
            donnees.pop("cout_prestataire_centimes", None)
        return donnees

    def get_elements_ids(self, obj: DossierEtude) -> list[str]:
        return [str(e.pk) for e in obj.elements.all() if e.supprime_le is None]

    def get_elements(self, obj: DossierEtude) -> list[dict[str, str]]:
        return [
            {"id": str(e.pk), "code": e.code, "libelle": e.libelle}
            for e in obj.elements.all()
            if e.supprime_le is None
        ]

    def get_tiers_bet_nom(self, obj: DossierEtude) -> str | None:
        return obj.tiers_bet.raison_sociale if obj.tiers_bet else None

    def get_version_courante(self, obj: DossierEtude) -> dict[str, Any] | None:
        if obj.numero_version_courante <= 0 and obj.document_courant_id is None:
            return None
        nom_fichier = None
        if obj.document_courant is not None:
            versions = list(obj.document_courant.versions.all())
            active = next((v for v in versions if v.est_active), versions[0] if versions else None)
            if active is not None:
                nom_fichier = active.nom_fichier_affiche
        return {
            "numero": obj.numero_version_courante,
            "document_id": str(obj.document_courant_id) if obj.document_courant_id else None,
            "nom_fichier": nom_fichier,
            "depose_le": obj.depose_le.isoformat() if obj.depose_le else None,
        }

    def get_versions(self, obj: DossierEtude) -> list[dict[str, Any]]:
        if obj.document_courant is None:
            return []
        versions = sorted(
            obj.document_courant.versions.all(),
            key=lambda v: -v.numero_version,
        )
        return [
            {
                "id": str(v.pk),
                "numero": v.numero_version,
                "libelle": v.numero,
                "nom_fichier": v.nom_fichier_affiche,
                "taille": v.taille,
                "commentaire": v.commentaire,
                "depose_le": v.cree_le.isoformat() if v.cree_le else None,
                "est_active": v.est_active,
            }
            for v in versions
        ]

    def get_est_verrouille_travaux(self, obj: DossierEtude) -> bool:
        return est_dossier_bloquant(obj)

    def get_demarre_sous_derogation(self, obj: DossierEtude) -> bool:
        return any(d.est_active and d.supprime_le is None for d in obj.derogations.all())

    def get_document_bpe_id(self, obj: DossierEtude) -> str | None:
        bpe_map = self.context.get("bpe_map") if self.context else None
        if isinstance(bpe_map, dict):
            return bpe_map.get(str(obj.pk))
        from apps.core.enums import TypeSourceLiaison
        from apps.ged.models import LiaisonDocument

        liaison = LiaisonDocument.objects.filter(
            type_source=TypeSourceLiaison.ETUDE_BPE,
            objet_id=obj.pk,
            document__supprime_le__isnull=True,
        ).first()
        return str(liaison.document_id) if liaison else None


class DossierEtudeCreationSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    titre = serializers.CharField(max_length=200, allow_blank=False, trim_whitespace=True)
    elements_ids = _ElementsIdsField(required=False, default=list)
    portee_verrou = serializers.ChoiceField(
        choices=PorteeVerrouEtude.choices,
        required=False,
        default=PorteeVerrouEtude.CIBLEE,
    )
    fournie_par_moa = serializers.BooleanField(required=False, default=False)
    justificatif_moa_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    justificatif_moa_document_id = serializers.UUIDField(
        required=False, allow_null=True, default=None
    )
    date_validation_moa = serializers.DateField(required=False, allow_null=True, default=None)
    tiers_bet_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    cout_prestataire_centimes = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=0
    )
    fichier = serializers.FileField(required=False, allow_null=True, default=None)
    commentaire_depot = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )

    def validate_cout_prestataire_centimes(self, value):
        request = self.context.get("request") if getattr(self, "context", None) else None
        return valider_ecriture_montant(value, request=request, champ="cout_prestataire_centimes")


class DossierEtudeModificationSerializer(serializers.Serializer):
    titre = serializers.CharField(max_length=200, required=False, allow_blank=False)
    elements_ids = _ElementsIdsField(required=False)
    portee_verrou = serializers.ChoiceField(choices=PorteeVerrouEtude.choices, required=False)
    tiers_bet_id = serializers.UUIDField(required=False, allow_null=True)
    cout_prestataire_centimes = serializers.IntegerField(
        required=False, allow_null=True, min_value=0
    )

    def validate_cout_prestataire_centimes(self, value):
        request = self.context.get("request") if getattr(self, "context", None) else None
        return valider_ecriture_montant(value, request=request, champ="cout_prestataire_centimes")


class DepotVersionEtudeSerializer(serializers.Serializer):
    fichier = serializers.FileField(required=True, allow_null=False)
    commentaire = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )


class VisaEtudeCreationSerializer(serializers.Serializer):
    etape = serializers.ChoiceField(choices=VisaEtude.EtapeVisa.choices, required=True)
    avis = serializers.ChoiceField(choices=AvisVisaEtude.choices, required=True)
    date_decision = serializers.DateField(required=True)
    commentaire = serializers.CharField(required=False, allow_blank=True, default="")
    justificatif_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    justificatif_document_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    auteur_nom = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    est_visa_tiers = serializers.BooleanField(required=False, default=False)


class DerogationEtudeCreationSerializer(serializers.Serializer):
    motif = serializers.CharField(required=True, allow_blank=False)
    accord_moa_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    accord_moa_document_id = serializers.UUIDField(required=False, allow_null=True, default=None)
