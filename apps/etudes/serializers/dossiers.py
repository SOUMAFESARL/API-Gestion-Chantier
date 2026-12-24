"""Serializers d'entrée et de sortie du circuit d'études techniques (A2)."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from apps.core.droits import peut_voir_montants
from apps.core.enums import (
    AvisVisaEtude,
    NatureProjet,
    PorteeVerrouEtude,
)
from apps.core.purger_montants import valider_ecriture_montant
from apps.etudes.models import DerogationEtude, DossierEtude, VisaEtude
from apps.etudes.services.delais import (
    DELAI_INSTRUCTION_DEFAUT_JOURS,
    calculer_suivi_delai_dossier,
)
from apps.etudes.services.verrou import (
    elements_travaux_couverts_par_dossier,
    est_dossier_bloquant,
)

__all__ = [
    "DepotVersionEtudeSerializer",
    "DerogationEtudeCreationSerializer",
    "DerogationEtudeSerializer",
    "DossierEtudeCreationSerializer",
    "DossierEtudeModificationSerializer",
    "DossierEtudeSerializer",
    "LeveeReservesEtudeSerializer",
    "RevocationDerogationEtudeSerializer",
    "VisaEtudeCreationSerializer",
    "VisaEtudeSerializer",
]

AVIS_VISA_DECISION = [
    (AvisVisaEtude.VSO, AvisVisaEtude.VSO.label),
    (AvisVisaEtude.VAO, AvisVisaEtude.VAO.label),
    (AvisVisaEtude.REFUSE, AvisVisaEtude.REFUSE.label),
]


def _version_active_document(doc):
    if doc is None:
        return None
    versions = list(doc.versions.all())
    return next((v for v in versions if v.est_active), versions[0] if versions else None)


def _nom_utilisateur(u) -> str:
    if u is None:
        return ""
    return f"{getattr(u, 'prenom', '')} {getattr(u, 'nom', '')}".strip() or getattr(
        u, "email", ""
    )


class _ElementsIdsField(serializers.ListField):
    child = serializers.UUIDField()

    def to_internal_value(self, data):
        if isinstance(data, str):
            data = [x.strip() for x in data.split(",") if x.strip()]
        return super().to_internal_value(data)


class VisaEtudeSerializer(serializers.ModelSerializer):
    justificatif_document_id = serializers.UUIDField(read_only=True, allow_null=True)
    justificatif_nom = serializers.SerializerMethodField()
    justificatif_mime_type = serializers.SerializerMethodField()
    auteur_nom = serializers.SerializerMethodField()
    est_visa_tiers = serializers.SerializerMethodField()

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
            "justificatif_mime_type",
            "auteur_nom",
            "est_visa_tiers",
        ]
        read_only_fields = fields

    def get_justificatif_nom(self, obj: VisaEtude) -> str | None:
        doc = obj.justificatif_document
        if doc is None:
            return None
        active = _version_active_document(doc)
        return (active.nom_fichier_affiche if active else None) or doc.nom

    def get_justificatif_mime_type(self, obj: VisaEtude) -> str | None:
        active = _version_active_document(obj.justificatif_document)
        return active.mime_type if active else None

    def get_auteur_nom(self, obj: VisaEtude) -> str:
        if obj.auteur_nom:
            return obj.auteur_nom
        return _nom_utilisateur(obj.auteur_utilisateur or obj.enregistre_par)

    def get_est_visa_tiers(self, obj: VisaEtude) -> bool:
        return obj.auteur_utilisateur_id is None


class DerogationEtudeSerializer(serializers.ModelSerializer):
    accord_moa_document_id = serializers.UUIDField(read_only=True)
    accord_moa_nom = serializers.SerializerMethodField()
    accord_moa_mime_type = serializers.SerializerMethodField()
    accorde_par_nom = serializers.SerializerMethodField()
    cloturee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = DerogationEtude
        fields = [
            "id",
            "motif",
            "accord_moa_document_id",
            "accord_moa_nom",
            "accord_moa_mime_type",
            "accorde_par_nom",
            "accorde_le",
            "est_active",
            "est_revoquee",
            "cloturee_le",
            "cloturee_par_nom",
            "motif_cloture",
        ]
        read_only_fields = fields

    def get_accord_moa_nom(self, obj: DerogationEtude) -> str:
        doc = obj.accord_moa_document
        if doc is None:
            return ""
        active = _version_active_document(doc)
        return (active.nom_fichier_affiche if active else None) or doc.nom

    def get_accord_moa_mime_type(self, obj: DerogationEtude) -> str | None:
        active = _version_active_document(obj.accord_moa_document)
        return active.mime_type if active else None

    def get_accorde_par_nom(self, obj: DerogationEtude) -> str:
        return _nom_utilisateur(obj.accorde_par)

    def get_cloturee_par_nom(self, obj: DerogationEtude) -> str:
        return _nom_utilisateur(obj.cloturee_par)


class DossierEtudeSerializer(serializers.ModelSerializer):
    projet_id = serializers.UUIDField(read_only=True)
    elements_ids = serializers.SerializerMethodField()
    elements = serializers.SerializerMethodField()
    elements_travaux_verrouilles_ids = serializers.SerializerMethodField()
    elements_travaux_verrouilles = serializers.SerializerMethodField()
    elements_travaux_bloques = serializers.SerializerMethodField()
    avertissement_verrou_sans_cible = serializers.SerializerMethodField()
    tiers_bet_id = serializers.UUIDField(read_only=True, allow_null=True)
    tiers_bet_nom = serializers.SerializerMethodField()
    version_courante = serializers.SerializerMethodField()
    versions = serializers.SerializerMethodField()
    est_verrouille_travaux = serializers.SerializerMethodField()
    demarre_sous_derogation = serializers.SerializerMethodField()
    document_bpe_id = serializers.SerializerMethodField()
    document_bpe_nom = serializers.SerializerMethodField()
    document_bpe_mime_type = serializers.SerializerMethodField()
    justificatif_moa_document_id = serializers.UUIDField(read_only=True, allow_null=True)
    justificatif_moa_nom = serializers.SerializerMethodField()
    justificatif_moa_mime_type = serializers.SerializerMethodField()
    suivi_delai = serializers.SerializerMethodField()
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
            "elements_travaux_verrouilles_ids",
            "elements_travaux_verrouilles",
            "elements_travaux_bloques",
            "avertissement_verrou_sans_cible",
            "portee_verrou",
            "fournie_par_moa",
            "justificatif_moa_document_id",
            "justificatif_moa_nom",
            "justificatif_moa_mime_type",
            "tiers_bet_id",
            "tiers_bet_nom",
            "cout_prestataire_centimes",
            "delai_instruction_jours",
            "suivi_delai",
            "version_courante",
            "versions",
            "etape_courante",
            "statut",
            "date_validation_finale",
            "est_verrouille_travaux",
            "demarre_sous_derogation",
            "document_bpe_id",
            "document_bpe_nom",
            "document_bpe_mime_type",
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

    def _couverts_ids(self, obj: DossierEtude):
        cache = getattr(obj, "_couverts_travaux_cache", None)
        if cache is not None:
            return cache
        arbre = self.context.get("arbre") if self.context else None
        deps = self.context.get("dependances_par_pred") if self.context else None
        ids = elements_travaux_couverts_par_dossier(
            obj, arbre=arbre, dependances_par_pred=deps
        )
        obj._couverts_travaux_cache = ids
        return ids

    def get_elements_ids(self, obj: DossierEtude) -> list[str]:
        return [str(e.pk) for e in obj.elements.all() if e.supprime_le is None]

    def get_elements(self, obj: DossierEtude) -> list[dict[str, str]]:
        return [
            {"id": str(e.pk), "code": e.code, "libelle": e.libelle}
            for e in obj.elements.all()
            if e.supprime_le is None
        ]

    def get_elements_travaux_verrouilles_ids(self, obj: DossierEtude) -> list[str]:
        return [
            str(e.pk)
            for e in obj.elements_travaux_verrouilles.all()
            if e.supprime_le is None
        ]

    def get_elements_travaux_verrouilles(self, obj: DossierEtude) -> list[dict[str, str]]:
        return [
            {"id": str(e.pk), "code": e.code, "libelle": e.libelle}
            for e in obj.elements_travaux_verrouilles.all()
            if e.supprime_le is None
        ]

    def get_elements_travaux_bloques(self, obj: DossierEtude) -> list[dict[str, str]]:
        couverts = self._couverts_ids(obj)
        if not couverts:
            return []
        arbre = self.context.get("arbre") if self.context else None
        if arbre is not None:
            items = [
                {
                    "id": str(e.pk),
                    "code": e.code,
                    "libelle": e.libelle,
                }
                for e in arbre.elements
                if e.pk in couverts
            ]
            return items
        from apps.projets.models import Element

        return [
            {"id": str(e.pk), "code": e.code, "libelle": e.libelle}
            for e in Element.objects.filter(pk__in=couverts).only("id", "code", "libelle")
        ]

    def get_avertissement_verrou_sans_cible(self, obj: DossierEtude) -> bool:
        if getattr(obj.projet, "nature_projet", None) != NatureProjet.PUBLIC:
            return False
        if obj.portee_verrou != PorteeVerrouEtude.CIBLEE:
            return False
        return len(self._couverts_ids(obj)) == 0

    def get_tiers_bet_nom(self, obj: DossierEtude) -> str | None:
        return obj.tiers_bet.raison_sociale if obj.tiers_bet else None

    def get_justificatif_moa_nom(self, obj: DossierEtude) -> str | None:
        doc = obj.justificatif_moa_document
        if doc is None:
            return None
        active = _version_active_document(doc)
        return (active.nom_fichier_affiche if active else None) or doc.nom

    def get_justificatif_moa_mime_type(self, obj: DossierEtude) -> str | None:
        active = _version_active_document(obj.justificatif_moa_document)
        return active.mime_type if active else None

    def get_suivi_delai(self, obj: DossierEtude) -> dict[str, Any]:
        cal = self.context.get("calendrier") if self.context else None
        return calculer_suivi_delai_dossier(obj, calendrier=cal)

    def get_version_courante(self, obj: DossierEtude) -> dict[str, Any] | None:
        if obj.numero_version_courante <= 0 and obj.document_courant_id is None:
            return None
        active = _version_active_document(obj.document_courant)
        return {
            "numero": obj.numero_version_courante,
            "document_id": str(obj.document_courant_id) if obj.document_courant_id else None,
            "version_id": str(active.pk) if active else None,
            "nom_fichier": active.nom_fichier_affiche if active else None,
            "mime_type": active.mime_type if active else None,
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
                "document_id": str(obj.document_courant_id),
                "numero": v.numero_version,
                "libelle": v.numero,
                "nom_fichier": v.nom_fichier_affiche,
                "mime_type": v.mime_type,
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

    def _info_bpe(self, obj: DossierEtude) -> dict[str, Any] | None:
        bpe_map = self.context.get("bpe_map") if self.context else None
        if isinstance(bpe_map, dict):
            entree = bpe_map.get(str(obj.pk))
            if isinstance(entree, str):
                return {"id": entree, "nom": None, "nom_fichier": None, "mime_type": None}
            return entree
        from apps.core.enums import TypeSourceLiaison
        from apps.ged.models import LiaisonDocument

        liaison = (
            LiaisonDocument.objects.filter(
                type_source=TypeSourceLiaison.ETUDE_BPE,
                objet_id=obj.pk,
                document__supprime_le__isnull=True,
            )
            .select_related("document")
            .prefetch_related("document__versions")
            .first()
        )
        if not liaison:
            return None
        active = _version_active_document(liaison.document)
        return {
            "id": str(liaison.document_id),
            "nom": liaison.document.nom,
            "nom_fichier": active.nom_fichier_affiche if active else liaison.document.nom,
            "mime_type": active.mime_type if active else None,
        }

    def get_document_bpe_id(self, obj: DossierEtude) -> str | None:
        info = self._info_bpe(obj)
        return info["id"] if info else None

    def get_document_bpe_nom(self, obj: DossierEtude) -> str | None:
        info = self._info_bpe(obj)
        return (info.get("nom_fichier") or info.get("nom")) if info else None

    def get_document_bpe_mime_type(self, obj: DossierEtude) -> str | None:
        info = self._info_bpe(obj)
        return info.get("mime_type") if info else None


class DossierEtudeCreationSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    titre = serializers.CharField(max_length=200, allow_blank=False, trim_whitespace=True)
    elements_ids = _ElementsIdsField(required=False, default=list)
    elements_travaux_verrouilles_ids = _ElementsIdsField(required=False, default=list)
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
    delai_instruction_jours = serializers.IntegerField(
        required=False,
        default=DELAI_INSTRUCTION_DEFAUT_JOURS,
        min_value=1,
        max_value=365,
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
    elements_travaux_verrouilles_ids = _ElementsIdsField(required=False)
    portee_verrou = serializers.ChoiceField(choices=PorteeVerrouEtude.choices, required=False)
    tiers_bet_id = serializers.UUIDField(required=False, allow_null=True)
    cout_prestataire_centimes = serializers.IntegerField(
        required=False, allow_null=True, min_value=0
    )
    delai_instruction_jours = serializers.IntegerField(
        required=False, min_value=1, max_value=365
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
    avis = serializers.ChoiceField(choices=AVIS_VISA_DECISION, required=True)
    date_decision = serializers.DateField(required=True)
    commentaire = serializers.CharField(required=False, allow_blank=True, default="")
    justificatif_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    justificatif_document_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    auteur_nom = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    est_visa_tiers = serializers.BooleanField(required=False, default=False)


class LeveeReservesEtudeSerializer(serializers.Serializer):
    date_decision = serializers.DateField(required=True)
    commentaire = serializers.CharField(required=True, allow_blank=False)
    justificatif_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    justificatif_document_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    auteur_nom = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    est_visa_tiers = serializers.BooleanField(required=False, default=False)


class DerogationEtudeCreationSerializer(serializers.Serializer):
    motif = serializers.CharField(required=True, allow_blank=False)
    accord_moa_fichier = serializers.FileField(required=False, allow_null=True, default=None)
    accord_moa_document_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class RevocationDerogationEtudeSerializer(serializers.Serializer):
    motif = serializers.CharField(required=True, allow_blank=False)
