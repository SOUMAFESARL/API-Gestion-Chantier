"""Entrées des routes du découpage : listes, modèles, tableau de démarrage, arbre et gestes.

Les réponses sont construites par les services (`listes_modeles`, `tableau_demarrage`,
`selectors.arbre_api`) ; ces sérialiseurs valident ce qui entre et documentent le contrat.
"""

import re

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.core.enums import NatureElement, TypeBordereau, UniteMesure
from apps.core.exceptions import ErreurMetier
from apps.projets.models import ModeMesure, TypeDependance
from apps.projets.models.calendrier import POSTES_MODELES_PAR_REGIME, RegimeRotation
from apps.projets.serializers.calendrier import PosteTravailSerializer
from apps.projets.serializers.execution import ModeExecutionField

__all__ = [
    "AjoutValeursSerializer",
    "CreationListeSerializer",
    "DependanceCreationSerializer",
    "DeplacementSerializer",
    "DetailSerializer",
    "DqeApplicationSerializer",
    "DqeBilanSerializer",
    "DuplicationSerializer",
    "ElementCreationSerializer",
    "ElementModificationSerializer",
    "InsertionNiveauSerializer",
    "MesureSerializer",
    "ModeleEnregistrementSerializer",
    "ModeleModificationPartielleSerializer",
    "ModificationListeSerializer",
    "MotifSerializer",
    "NiveauCreationSerializer",
    "NiveauModificationSerializer",
    "PlanificationSerializer",
    "ReactivationSerializer",
    "ReferenceSerializer",
    "SuspensionSerializer",
    "TableauSerializer",
]

ORIGINES = [("PLATEFORME", "Plateforme"), ("ENTREPRISE", "Entreprise")]
_CODE_POSTE_RE = re.compile(r"^[A-Z0-9_-]{1,30}$")


def _normaliser_postes_autorises(valeur):
    if valeur is None:
        return []
    resultat = []
    vus = set()
    for brut in valeur:
        code = str(brut or "").strip().upper()
        if not code:
            continue
        if code == "JOUR":
            code = "JOURNEE"
        if not _CODE_POSTE_RE.match(code):
            raise serializers.ValidationError(
                "Code de poste invalide (lettres majuscules, chiffres, « _ » ou « - »)."
            )
        if code not in vus:
            vus.add(code)
            resultat.append(code)
    return resultat


CHOIX_REGIME_ELEMENT = [("", _("Hériter du parent ou du chantier")), *RegimeRotation.choices]


def _valider_rotation_element(attrs: dict) -> dict:
    """Valide et complète le couple `(regime_rotation, postes_travail)` d'un élément."""
    a_regime = "regime_rotation" in attrs
    a_postes = "postes_travail" in attrs
    if not a_regime and not a_postes:
        return attrs

    regime = str(attrs.get("regime_rotation") or "").strip().upper() if a_regime else None
    postes = attrs.get("postes_travail") if a_postes else None

    if postes is not None:
        codes_vus: set[str] = set()
        for p in postes:
            code = str(p.get("code") or "").strip().upper()
            if code in codes_vus:
                raise ErreurMetier(
                    _("Deux postes de travail ne peuvent pas porter le même code.")
                )
            codes_vus.add(code)

    if a_regime:
        attrs["regime_rotation"] = regime or ""
        if not regime:
            if postes:
                raise serializers.ValidationError(
                    {
                        "regime_rotation": _(
                            "Choisissez un régime de rotation pour définir des postes propres."
                        )
                    }
                )
            attrs["postes_travail"] = []
            return attrs
        if postes:
            return attrs
        if regime in POSTES_MODELES_PAR_REGIME:
            attrs["postes_travail"] = [dict(p) for p in POSTES_MODELES_PAR_REGIME[regime]]
            return attrs
        raise serializers.ValidationError(
            {
                "postes_travail": _(
                    "Définissez au moins un poste de travail pour un régime personnalisé."
                )
            }
        )

    if postes:
        attrs["regime_rotation"] = RegimeRotation.PERSONNALISE
    return attrs


class ReferenceSerializer(serializers.Serializer):
    """Une liste ou un modèle se désigne par son origine et son identifiant, jamais son nom."""

    origine = serializers.ChoiceField(choices=ORIGINES)
    id = serializers.UUIDField()


class NiveauGabaritSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=60, allow_blank=True)
    liste = ReferenceSerializer(required=False, allow_null=True, default=None)
    alerter = serializers.BooleanField(required=False, default=False)


class LigneObjetSerializer(serializers.Serializer):
    cellules = serializers.ListField(child=serializers.CharField(allow_blank=True, max_length=200))
    unite = serializers.ChoiceField(choices=UniteMesure.choices, required=False, allow_null=True)
    quantite = serializers.DecimalField(
        max_digits=14, decimal_places=3, required=False, allow_null=True, min_value=0
    )
    montant = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, help_text="En centimes de FCFA."
    )
    date_debut = serializers.DateField(required=False, allow_null=True)
    date_fin = serializers.DateField(required=False, allow_null=True)


class LigneField(serializers.Field):
    """Une ligne du tableau : une liste de cellules, ou un objet avec ses champs de feuille."""

    def to_internal_value(self, data):
        if isinstance(data, list):
            return [str(c) if c is not None else "" for c in data]
        if isinstance(data, dict):
            ligne = LigneObjetSerializer(data=data)
            ligne.is_valid(raise_exception=True)
            return dict(ligne.validated_data)
        raise serializers.ValidationError("Une ligne est une liste de cellules ou un objet.")

    def to_representation(self, value):
        return value


class TableauSerializer(serializers.Serializer):
    niveaux = NiveauGabaritSerializer(many=True)
    lignes = serializers.ListField(child=LigneField(), allow_empty=True)
    confirmer_avertissements = serializers.BooleanField(required=False, default=False)


class CreationListeSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=100)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    valeurs = serializers.ListField(
        child=serializers.CharField(max_length=200), required=False, default=list
    )


class ModificationListeSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=100, required=False)
    description = serializers.CharField(required=False, allow_blank=True)


class AjoutValeursSerializer(serializers.Serializer):
    valeurs = serializers.ListField(child=serializers.CharField(max_length=200), min_length=1)
    groupe = serializers.CharField(required=False, allow_blank=True, default="", max_length=100)


def _valider_defauts_dans_types(attrs: dict) -> dict:
    if "types_projet" in attrs and "par_defaut_pour" in attrs:
        ensemble_types = set(attrs.get("types_projet") or [])
        hors_types = [c for c in (attrs.get("par_defaut_pour") or []) if c not in ensemble_types]
        if hors_types:
            raise serializers.ValidationError(
                {
                    "par_defaut_pour": (
                        "Un modèle ne peut être par défaut que pour des catégories d'ouvrage "
                        f"auxquelles il est associé ({', '.join(hors_types)})."
                    )
                }
            )
    return attrs


class ModeleEnregistrementSerializer(serializers.Serializer):
    nom = serializers.CharField(max_length=150)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    types_projet = serializers.ListField(
        child=serializers.CharField(max_length=60), required=False, default=list
    )
    par_defaut_pour = serializers.ListField(
        child=serializers.CharField(max_length=60), required=False, default=list
    )
    niveaux = NiveauGabaritSerializer(many=True)
    lignes = serializers.ListField(child=LigneField(), allow_empty=True)

    def validate_postes_autorises(self, value):
        return _normaliser_postes_autorises(value)

    def validate(self, attrs):
        return _valider_defauts_dans_types(attrs)


class ModeleModificationPartielleSerializer(serializers.Serializer):
    nom = serializers.CharField(max_length=150, required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    types_projet = serializers.ListField(
        child=serializers.CharField(max_length=60), required=False
    )
    par_defaut_pour = serializers.ListField(
        child=serializers.CharField(max_length=60), required=False
    )
    niveaux = NiveauGabaritSerializer(many=True, required=False)
    lignes = serializers.ListField(child=LigneField(), allow_empty=True, required=False)

    def validate_postes_autorises(self, value):
        return _normaliser_postes_autorises(value)

    def validate(self, attrs):
        return _valider_defauts_dans_types(attrs)


class MotifSerializer(serializers.Serializer):
    motif = serializers.CharField(required=False, allow_blank=True, default="")


class ReactivationSerializer(serializers.Serializer):
    """Réactivation d'une case désactivée, optionnellement avec ses descendants."""

    inclure_descendants = serializers.BooleanField(required=False, default=False)


class ElementCreationSerializer(serializers.Serializer):
    parent_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    niveau_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    libelle = serializers.CharField(max_length=200)
    code = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    nature = serializers.ChoiceField(
        choices=NatureElement.choices, required=False, allow_null=True
    )
    poids_nul = serializers.BooleanField(required=False, default=False)
    suivre_au_journal = serializers.BooleanField(required=False, allow_null=True)
    regime_rotation = serializers.ChoiceField(
        choices=CHOIX_REGIME_ELEMENT, required=False, allow_blank=True, allow_null=True
    )
    postes_travail = PosteTravailSerializer(many=True, required=False, allow_empty=True)
    postes_autorises = serializers.ListField(
        child=serializers.CharField(max_length=30),
        required=False,
        allow_empty=True,
        allow_null=True,
    )
    mode_mesure = serializers.ChoiceField(choices=ModeMesure.choices, required=False)
    unite = serializers.ChoiceField(
        choices=UniteMesure.choices, required=False, allow_blank=True, allow_null=True
    )
    quantite_prevue = serializers.DecimalField(
        max_digits=14, decimal_places=3, required=False, allow_null=True, min_value=0
    )
    montant = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    enveloppe = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    date_debut_prevue = serializers.DateField(required=False, allow_null=True)
    date_fin_prevue = serializers.DateField(required=False, allow_null=True)
    mode_execution = ModeExecutionField(required=False, allow_blank=True, allow_null=True)
    type_bordereau = serializers.ChoiceField(
        choices=TypeBordereau.choices, required=False, allow_blank=True, allow_null=True
    )
    titulaire_id = serializers.UUIDField(required=False, allow_null=True)
    motif = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_postes_autorises(self, value):
        return _normaliser_postes_autorises(value)

    def validate(self, attrs):
        debut, fin = attrs.get("date_debut_prevue"), attrs.get("date_fin_prevue")
        if debut and fin and fin < debut:
            raise serializers.ValidationError(
                {"date_fin_prevue": "La date de fin ne peut pas précéder la date de début."}
            )
        return _valider_rotation_element(attrs)


class ElementModificationSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=200, required=False)
    code = serializers.CharField(max_length=30, required=False, allow_blank=True)
    nature = serializers.ChoiceField(choices=NatureElement.choices, required=False)
    poids_nul = serializers.BooleanField(required=False)
    suivre_au_journal = serializers.BooleanField(required=False)
    regime_rotation = serializers.ChoiceField(
        choices=CHOIX_REGIME_ELEMENT, required=False, allow_blank=True, allow_null=True
    )
    postes_travail = PosteTravailSerializer(many=True, required=False, allow_empty=True)
    postes_autorises = serializers.ListField(
        child=serializers.CharField(max_length=30),
        required=False,
        allow_empty=True,
        allow_null=True,
    )
    ordre = serializers.IntegerField(required=False, min_value=0)
    mode_mesure = serializers.ChoiceField(choices=ModeMesure.choices, required=False)
    unite = serializers.ChoiceField(choices=UniteMesure.choices, required=False, allow_null=True)
    quantite_prevue = serializers.DecimalField(
        max_digits=14, decimal_places=3, required=False, allow_null=True, min_value=0
    )
    montant = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    enveloppe = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    mode_execution = ModeExecutionField(required=False, allow_blank=True, allow_null=True)
    type_bordereau = serializers.ChoiceField(
        choices=TypeBordereau.choices, required=False, allow_blank=True, allow_null=True
    )
    titulaire_id = serializers.UUIDField(required=False, allow_null=True)
    motif = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_postes_autorises(self, value):
        return _normaliser_postes_autorises(value)

    def validate(self, attrs):
        return _valider_rotation_element(attrs)


class PlanificationSerializer(serializers.Serializer):
    """La première saisie des dates d'une case — ses reports passent par « reprogrammer »."""

    date_debut_prevue = serializers.DateField(allow_null=True)
    date_fin_prevue = serializers.DateField(allow_null=True)
    prolonger = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Confirme la prolongation des cases parentes listées par l'erreur "
        "`prolongation_requise`.",
    )
    motif_id = serializers.UUIDField(required=False, allow_null=True)
    justification = serializers.CharField(required=False, allow_blank=True, default="")
    decaler_successeurs = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_null=True,
        default=None,
        help_text="Les tâches qui suivent à décaler aussi (listées par l'erreur "
        "`successeurs_a_decaler`) ; décaler est un report : motif et justification requis.",
    )


class DeplacementSerializer(serializers.Serializer):
    nouveau_parent_id = serializers.UUIDField(allow_null=True)
    apercu = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Vrai : rend l'aperçu des effets, sans rien écrire.",
    )
    motif = serializers.CharField(required=False, allow_blank=True, default="")
    prolonger = serializers.BooleanField(required=False, default=False)
    motif_id = serializers.UUIDField(required=False, allow_null=True)
    justification = serializers.CharField(required=False, allow_blank=True, default="")


class EnfantDetailSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=200)
    code = serializers.CharField(max_length=30, required=False, allow_blank=True)
    nature = serializers.ChoiceField(choices=NatureElement.choices, required=False)
    poids_nul = serializers.BooleanField(required=False)
    suivre_au_journal = serializers.BooleanField(required=False)
    mode_mesure = serializers.ChoiceField(choices=ModeMesure.choices, required=False)
    unite = serializers.ChoiceField(choices=UniteMesure.choices, required=False)
    quantite_prevue = serializers.DecimalField(
        max_digits=14, decimal_places=3, required=False, allow_null=True, min_value=0
    )
    montant = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    date_debut_prevue = serializers.DateField(required=False, allow_null=True)
    date_fin_prevue = serializers.DateField(required=False, allow_null=True)


class DetailSerializer(serializers.Serializer):
    enfants = EnfantDetailSerializer(many=True, allow_empty=False)
    niveau_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    motif = serializers.CharField(required=False, allow_blank=True, default="")


class SuspensionSerializer(serializers.Serializer):
    suspendu = serializers.BooleanField()
    motif = serializers.CharField(required=False, allow_blank=True, default="")


class MesureSerializer(serializers.Serializer):
    quantite_realisee = serializers.DecimalField(
        max_digits=14, decimal_places=3, required=False, allow_null=True, min_value=0
    )
    pourcentage_declare = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, allow_null=True, min_value=0, max_value=100
    )
    atteint = serializers.BooleanField(required=False, allow_null=True)
    commentaire = serializers.CharField()


class NiveauModificationSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=60, required=False)
    liste = ReferenceSerializer(required=False, allow_null=True)
    alerter = serializers.BooleanField(required=False)


class NiveauCreationSerializer(serializers.Serializer):
    libelle = serializers.CharField(max_length=60)
    liste = ReferenceSerializer(required=False, allow_null=True, default=None)
    alerter = serializers.BooleanField(required=False, default=False)


class InsertionNiveauSerializer(serializers.Serializer):
    position = serializers.IntegerField(min_value=1)
    libelle = serializers.CharField(max_length=60)
    liste = ReferenceSerializer(required=False, allow_null=True, default=None)
    libelle_intermediaire = serializers.CharField(max_length=200, required=False, default="Général")


class DuplicationSerializer(serializers.Serializer):
    """Dupliquer une branche (§13quinquies.1). Sans `parent_id`, la copie se pose à côté de
    l'original ; `parent_id: null` la pose à la racine."""

    parent_id = serializers.UUIDField(required=False, allow_null=True)
    libelle = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    motif = serializers.CharField(required=False, allow_blank=True, default="")


@extend_schema_field(
    {
        "oneOf": [
            {"type": "array", "items": {"type": "string"}},
            {"type": "object", "properties": {"cellules": {"type": "array"}}},
        ]
    }
)
class LigneDqeField(serializers.Field):
    """Une ligne lue d'un DQE, telle que le bilan l'a rendue. Seule sa forme est vérifiée ici :
    une valeur invalide (unité inconnue, nombre illisible) ne refuse que sa ligne, avec sa raison,
    dans le bilan."""

    CHAMPS = ("unite", "quantite", "montant", "date_debut", "date_fin")

    def to_internal_value(self, data):
        if isinstance(data, list):
            return [str(c) if c is not None else "" for c in data]
        if isinstance(data, dict) and isinstance(data.get("cellules"), list):
            ligne = {"cellules": [str(c) if c is not None else "" for c in data["cellules"]]}
            ligne.update({k: data[k] for k in self.CHAMPS if data.get(k) not in (None, "")})
            return ligne
        raise serializers.ValidationError(
            "Une ligne est une liste de cellules ou un objet portant `cellules`."
        )

    def to_representation(self, value):
        return value


class DqeBilanSerializer(serializers.Serializer):
    """Le bilan d'un import DQE, recalculé sur des lignes déjà lues (sans fichier)."""

    lignes = serializers.ListField(child=LigneDqeField(), allow_empty=False, max_length=5000)


class DqeApplicationSerializer(serializers.Serializer):
    lignes = serializers.ListField(child=LigneDqeField(), allow_empty=False, max_length=5000)
    motif = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text="Obligatoire (10 caractères au moins) quand le bilan dit `motif_requis`.",
    )


class DependanceCreationSerializer(serializers.Serializer):
    """Un lien (`FS`, `SS`, `FF` ou `SF`) avec décalage signé en jours ouvrés : la case de l'URL
    est l'une des deux tâches, l'autre est donnée par `predecesseur_id` (elle précède) ou
    `successeur_id` (elle suit)."""

    predecesseur_id = serializers.UUIDField(required=False)
    successeur_id = serializers.UUIDField(required=False)
    type_lien = serializers.ChoiceField(
        choices=TypeDependance.choices,
        required=False,
        default=TypeDependance.FS,
    )
    decalage_jours = serializers.IntegerField(
        required=False,
        default=0,
        min_value=-3650,
        max_value=3650,
        help_text=_("Décalage signé en jours ouvrés (positif : attente, négatif : avance)."),
    )

    def validate_postes_autorises(self, value):
        return _normaliser_postes_autorises(value)

    def validate(self, attrs):
        if bool(attrs.get("predecesseur_id")) == bool(attrs.get("successeur_id")):
            raise serializers.ValidationError(
                _(
                    "Indiquez soit la tâche qui précède (`predecesseur_id`), soit celle qui suit "
                    "(`successeur_id`)."
                )
            )
        return attrs
