"""Serializers pour le calendrier d'entreprise — SFD F3 §6 & Erratum E-4."""

from __future__ import annotations

import re
from datetime import date

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.projets.models.calendrier import (
    JOURS_SEMAINE,
    POSTES_MODELES_PAR_REGIME,
    CalendrierProjet,
    CycleRotationEquipe,
    ExceptionCalendrier,
    RegimeRotation,
    SemaineType,
)

FORMAT_HEURE_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

__all__ = [
    "CalendrierProjetSerializer",
    "CalendrierProjetUpdateSerializer",
    "CalendrierQuerySerializer",
    "CalendrierResponseSerializer",
    "CycleRotationEquipeSerializer",
    "CycleRotationEquipeUpdateSerializer",
    "ExceptionCalendrierCreateSerializer",
    "ExceptionCalendrierResponseSerializer",
    "JourFerieResponseSerializer",
    "SemaineTypeSerializer",
    "SemaineTypeUpdateSerializer",
]


class SemaineTypeSerializer(serializers.ModelSerializer):
    """Sérialiseur de la semaine type (7 booléens + horaires par jour)."""

    horaires_travail = serializers.SerializerMethodField()

    class Meta:
        model = SemaineType
        fields = [
            "lundi",
            "mardi",
            "mercredi",
            "jeudi",
            "vendredi",
            "samedi",
            "dimanche",
            "horaires_travail",
        ]

    def get_horaires_travail(self, obj: SemaineType) -> dict[str, dict[str, str]]:
        return obj.horaires_normalises()


class SemaineTypeUpdateSerializer(serializers.Serializer):
    """Sérialiseur de modification partielle de la semaine type et des horaires.

    Refuse une configuration sans aucun jour travaillé (ErreurMetier, 422)
    ou des horaires incohérents (fin <= début).
    """

    lundi = serializers.BooleanField(required=False)
    mardi = serializers.BooleanField(required=False)
    mercredi = serializers.BooleanField(required=False)
    jeudi = serializers.BooleanField(required=False)
    vendredi = serializers.BooleanField(required=False)
    samedi = serializers.BooleanField(required=False)
    dimanche = serializers.BooleanField(required=False)
    horaires_travail = serializers.DictField(required=False)

    def validate(self, attrs: dict) -> dict:
        instance = getattr(self, "instance", None)
        jours = list(JOURS_SEMAINE)
        valeurs = {}
        for j in jours:
            if j in attrs:
                valeurs[j] = attrs[j]
            elif instance is not None:
                valeurs[j] = getattr(instance, j)
            else:
                valeurs[j] = False
        if not any(valeurs.values()):
            raise ErreurMetier("La semaine type doit comporter au moins un jour travaillé.")

        horaires_actuels = (
            instance.horaires_normalises()
            if instance is not None
            else {j: {"debut": "07:30", "fin": "17:00"} for j in jours}
        )
        if "horaires_travail" in attrs:
            brut = attrs["horaires_travail"]
            if not isinstance(brut, dict):
                raise serializers.ValidationError(
                    {"horaires_travail": _("Format des horaires invalide.")}
                )
            fusion = dict(horaires_actuels)
            for jour_cle, plage in brut.items():
                if jour_cle not in JOURS_SEMAINE:
                    raise serializers.ValidationError(
                        {"horaires_travail": _(f"Jour inconnu : {jour_cle}.")}
                    )
                if not isinstance(plage, dict):
                    raise serializers.ValidationError(
                        {"horaires_travail": _(f"Plage horaire invalide pour {jour_cle}.")}
                    )
                debut = str(plage.get("debut") or "").strip()
                fin = str(plage.get("fin") or "").strip()
                if not FORMAT_HEURE_RE.match(debut) or not FORMAT_HEURE_RE.match(fin):
                    raise serializers.ValidationError(
                        {
                            "horaires_travail": _(
                                f"Les horaires de {jour_cle} doivent être au format HH:MM."
                            )
                        }
                    )
                if fin == debut:
                    raise ErreurMetier(
                        f"L'heure de fin ne peut pas être identique à l'heure de début ({jour_cle})."
                    )
                chevauche = bool(plage.get("chevauche_minuit")) or (fin < debut)
                fusion[jour_cle] = {
                    "debut": debut,
                    "fin": fin,
                    "chevauche_minuit": chevauche,
                }
            attrs["horaires_travail"] = fusion

        return attrs


class JourFerieResponseSerializer(serializers.Serializer):
    """Jour férié national pour la consultation du calendrier."""

    date = serializers.DateField()
    libelle = serializers.CharField(max_length=100)


class ExceptionCalendrierResponseSerializer(serializers.ModelSerializer):
    """Exception de calendrier d'entreprise (lecture)."""

    id = serializers.UUIDField()
    date = serializers.DateField()
    ouvre = serializers.BooleanField()
    motif = serializers.CharField(max_length=150)

    class Meta:
        model = ExceptionCalendrier
        fields = ["id", "date", "ouvre", "motif"]


class ExceptionCalendrierCreateSerializer(serializers.ModelSerializer):
    """Création d'une exception de calendrier (écriture)."""

    date = serializers.DateField()
    ouvre = serializers.BooleanField()
    motif = serializers.CharField(max_length=150, allow_blank=False, trim_whitespace=True)

    class Meta:
        model = ExceptionCalendrier
        fields = ["date", "ouvre", "motif"]

    def validate_motif(self, value: str) -> str:
        motif = value.strip()
        if not motif:
            raise serializers.ValidationError(_("Le motif est obligatoire."))
        if len(motif) > 150:
            raise serializers.ValidationError(
                _("Le motif ne peut pas dépasser 150 caractères.")
            )
        return motif

    def validate(self, attrs: dict) -> dict:
        date_val = attrs.get("date")
        if (
            date_val
            and ExceptionCalendrier.objects.filter(
                date=date_val,
                supprime_le__isnull=True,
            ).exists()
        ):
            raise ErreurConflit("Une exception active existe déjà pour cette date.")
        return attrs


class CalendrierResponseSerializer(serializers.Serializer):
    """Réponse globale de consultation du calendrier d'entreprise sur une période."""

    pays = serializers.CharField(required=False, default="CI")
    semaine_type = SemaineTypeSerializer()
    feries_nationaux = JourFerieResponseSerializer(many=True)
    exceptions = ExceptionCalendrierResponseSerializer(many=True)


class PosteTravailSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=30)
    libelle = serializers.CharField(max_length=100)
    debut = serializers.CharField(max_length=5)
    fin = serializers.CharField(max_length=5)
    chevauche_minuit = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        code = str(attrs.get("code") or "").strip().upper()
        libelle = str(attrs.get("libelle") or "").strip()
        if not code:
            raise serializers.ValidationError(_("Le code du poste de travail est obligatoire."))
        if not libelle:
            raise serializers.ValidationError(
                _("Le libellé du poste de travail est obligatoire.")
            )
        debut = str(attrs.get("debut") or "").strip()
        fin = str(attrs.get("fin") or "").strip()
        if not FORMAT_HEURE_RE.match(debut) or not FORMAT_HEURE_RE.match(fin):
            raise serializers.ValidationError(_("Les horaires doivent être au format HH:MM."))
        if fin == debut:
            raise serializers.ValidationError(
                _("L'heure de fin ne peut pas être identique à l'heure de début.")
            )
        attrs["code"] = code
        attrs["libelle"] = libelle
        attrs["debut"] = debut
        attrs["fin"] = fin
        attrs["chevauche_minuit"] = bool(attrs.get("chevauche_minuit")) or (fin < debut)
        return attrs


class ExceptionLocaleSerializer(serializers.Serializer):
    date = serializers.DateField()
    ouvre = serializers.BooleanField()
    motif = serializers.CharField(max_length=150)


class CalendrierProjetSerializer(serializers.ModelSerializer):
    postes_travail = serializers.SerializerMethodField()
    postes_disponibles = serializers.SerializerMethodField()

    class Meta:
        model = CalendrierProjet
        fields = [
            "herite_entreprise",
            "lundi",
            "mardi",
            "mercredi",
            "jeudi",
            "vendredi",
            "samedi",
            "dimanche",
            "regime_rotation",
            "postes_travail",
            "postes_disponibles",
            "exceptions_locales",
        ]

    def get_postes_travail(self, obj: CalendrierProjet) -> list[dict]:
        return obj.postes_normalises()

    def get_postes_disponibles(self, obj: CalendrierProjet) -> list[dict]:
        """Union des postes du chantier et des postes spécifiques définis sur les tâches actives."""
        if not getattr(obj, "projet_id", None):
            return obj.postes_normalises()
        from apps.chantier.services.postes import tous_postes_du_projet

        return tous_postes_du_projet(obj.projet, cal_proj=obj)


class CalendrierProjetUpdateSerializer(serializers.Serializer):
    herite_entreprise = serializers.BooleanField(required=False)
    lundi = serializers.BooleanField(required=False)
    mardi = serializers.BooleanField(required=False)
    mercredi = serializers.BooleanField(required=False)
    jeudi = serializers.BooleanField(required=False)
    vendredi = serializers.BooleanField(required=False)
    samedi = serializers.BooleanField(required=False)
    dimanche = serializers.BooleanField(required=False)
    regime_rotation = serializers.ChoiceField(
        choices=RegimeRotation.choices, required=False
    )
    postes_travail = PosteTravailSerializer(many=True, required=False)
    exceptions_locales = ExceptionLocaleSerializer(many=True, required=False)

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        herite = attrs.get(
            "herite_entreprise",
            getattr(instance, "herite_entreprise", True) if instance else True,
        )
        if not herite:
            jours = [
                attrs.get(j, getattr(instance, j, j not in ("samedi", "dimanche")))
                for j in JOURS_SEMAINE
            ]
            if not any(jours):
                raise ErreurMetier(
                    "Le calendrier du projet doit comporter au moins un jour travaillé."
                )
        if "postes_travail" in attrs:
            postes = attrs["postes_travail"]
            if not postes:
                raise ErreurMetier(
                    _("Le calendrier du projet doit comporter au moins un poste de travail.")
                )
            codes_vus: set[str] = set()
            for p in postes:
                code = p["code"].upper()
                if code in codes_vus:
                    raise ErreurMetier(
                        _("Deux postes de travail ne peuvent pas porter le même code.")
                    )
                codes_vus.add(code)
        elif (
            "regime_rotation" in attrs
            and attrs["regime_rotation"] in POSTES_MODELES_PAR_REGIME
            and (
                instance is None
                or attrs["regime_rotation"] != getattr(instance, "regime_rotation", None)
            )
        ):
            attrs["postes_travail"] = [
                dict(p) for p in POSTES_MODELES_PAR_REGIME[attrs["regime_rotation"]]
            ]
        if "exceptions_locales" in attrs:
            attrs["exceptions_locales"] = [
                {
                    "date": e["date"].isoformat(),
                    "ouvre": bool(e["ouvre"]),
                    "motif": e["motif"].strip(),
                }
                for e in attrs["exceptions_locales"]
            ]
        return attrs


class CycleRotationEquipeSerializer(serializers.ModelSerializer):
    class Meta:
        model = CycleRotationEquipe
        fields = [
            "actif",
            "poste_travail",
            "heure_debut",
            "heure_fin",
            "chevauche_minuit",
            "jours_on",
            "jours_off",
            "date_reference",
        ]


class CycleRotationEquipeUpdateSerializer(serializers.Serializer):
    actif = serializers.BooleanField(required=False)
    poste_travail = serializers.CharField(max_length=30, required=False, allow_blank=True)
    heure_debut = serializers.CharField(max_length=5, required=False)
    heure_fin = serializers.CharField(max_length=5, required=False)
    chevauche_minuit = serializers.BooleanField(required=False)
    jours_on = serializers.IntegerField(min_value=1, max_value=90, required=False)
    jours_off = serializers.IntegerField(min_value=0, max_value=90, required=False)
    date_reference = serializers.DateField(required=False, allow_null=True)

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        debut = str(
            attrs.get("heure_debut", getattr(instance, "heure_debut", "07:30"))
        ).strip()
        fin = str(attrs.get("heure_fin", getattr(instance, "heure_fin", "17:00"))).strip()
        if not FORMAT_HEURE_RE.match(debut) or not FORMAT_HEURE_RE.match(fin):
            raise serializers.ValidationError(_("Les horaires doivent être au format HH:MM."))
        if fin == debut:
            raise ErreurMetier(
                _("L'heure de fin ne peut pas être identique à l'heure de début.")
            )
        actif = attrs.get("actif", getattr(instance, "actif", False))
        jours_off = attrs.get("jours_off", getattr(instance, "jours_off", 2))
        date_ref = attrs.get("date_reference", getattr(instance, "date_reference", None))
        if actif and jours_off > 0 and date_ref is None:
            raise ErreurMetier(
                _(
                    "La date de début du cycle est obligatoire lorsque la rotation avec "
                    "jours de repos est activée."
                )
            )
        attrs["heure_debut"] = debut
        attrs["heure_fin"] = fin
        attrs["chevauche_minuit"] = bool(
            attrs.get("chevauche_minuit", getattr(instance, "chevauche_minuit", False))
        ) or (fin < debut)
        return attrs


class CalendrierQuerySerializer(serializers.Serializer):
    """Paramètres de filtrage par période pour la consultation du calendrier."""

    debut = serializers.DateField(required=False)
    fin = serializers.DateField(required=False)

    def validate(self, attrs: dict) -> dict:
        debut = attrs.get("debut")
        fin = attrs.get("fin")
        today = timezone.localdate()

        if debut is None and fin is None:
            debut = date(today.year, 1, 1)
            fin = date(today.year, 12, 31)
        elif debut is None:
            debut = date(fin.year, 1, 1)
        elif fin is None:
            fin = date(debut.year, 12, 31)

        if fin < debut:
            raise serializers.ValidationError(
                {"fin": _("La date de fin doit être postérieure ou égale à la date de début.")}
            )

        if (fin - debut).days + 1 > 366:
            raise serializers.ValidationError(
                {"periode": _("La période demandée ne peut pas dépasser 366 jours.")}
            )

        attrs["debut"] = debut
        attrs["fin"] = fin
        return attrs
