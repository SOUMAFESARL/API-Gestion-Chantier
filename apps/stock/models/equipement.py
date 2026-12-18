"""Modèles du Parc d'engins et matériel (B1-D3, E6-D3)."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import (
    StatutEquipementParc,
    TypeDetentionEquipement,
    TypeEquipementParc,
    TypeInterventionEquipement,
)
from apps.core.fields import MontantField
from apps.core.models import ModeleEntreprise

__all__ = [
    "EquipementParc",
    "InterventionEquipement",
    "MobilisationEquipement",
]


class EquipementParc(ModeleEntreprise):
    """Engin ou gros outillage du parc (propriété entreprise ou location fournisseur)."""

    code = models.CharField(_("code parc"), max_length=50, db_index=True)
    designation = models.CharField(_("désignation"), max_length=200)
    type_equipement = models.CharField(
        _("nature"),
        max_length=15,
        choices=TypeEquipementParc.choices,
        default=TypeEquipementParc.ENGIN,
        db_index=True,
    )
    categorie = models.CharField(_("catégorie d'engin"), max_length=100, blank=True, default="")
    immatriculation_serie = models.CharField(
        _("immatriculation / n° de série"), max_length=100, blank=True, default=""
    )
    type_detention = models.CharField(
        _("mode de détention"),
        max_length=15,
        choices=TypeDetentionEquipement.choices,
        default=TypeDetentionEquipement.PROPRE,
        db_index=True,
    )
    loueur = models.ForeignKey(
        "tiers.Tiers",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="equipements_loues",
        verbose_name=_("loueur / fournisseur"),
    )
    tarif_journalier_centimes = MontantField(
        _("tarif journalier (centimes)"),
        null=True,
        blank=True,
    )
    statut = models.CharField(
        _("statut opérationnel"),
        max_length=20,
        choices=StatutEquipementParc.choices,
        default=StatutEquipementParc.DISPONIBLE,
        db_index=True,
    )
    projet_actuel = models.ForeignKey(
        "projets.Projet",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="equipements_affectes",
        verbose_name=_("chantier actuel"),
    )
    date_prochaine_revision = models.DateField(
        _("date de prochaine révision"), null=True, blank=True
    )
    observation = models.TextField(_("observations"), blank=True, default="")
    est_actif = models.BooleanField(_("est actif"), default=True)

    class Meta:
        db_table = "parc_equipement"
        verbose_name = _("engin / équipement du parc")
        verbose_name_plural = _("engins / équipements du parc")
        ordering = ["code", "designation"]
        indexes = [
            models.Index(fields=["entreprise", "statut"]),
            models.Index(fields=["entreprise", "type_detention"]),
            models.Index(fields=["entreprise", "type_equipement"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "code"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_parc_equipement_code_actif",
            )
        ]

    def __str__(self) -> str:
        return f"{self.code} — {self.designation}"


class MobilisationEquipement(ModeleEntreprise):
    """Affectation d'un engin du parc à un chantier sur une période donnée."""

    equipement = models.ForeignKey(
        EquipementParc,
        on_delete=models.CASCADE,
        related_name="mobilisations",
        verbose_name=_("équipement"),
    )
    projet = models.ForeignKey(
        "projets.Projet",
        on_delete=models.RESTRICT,
        related_name="mobilisations_equipements",
        verbose_name=_("projet / chantier"),
    )
    element = models.ForeignKey(
        "projets.Element",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mobilisations_equipements",
        verbose_name=_("tâche du découpage"),
    )
    date_debut = models.DateField(_("date de début"), default=timezone.now)
    date_fin_prevue = models.DateField(_("date de fin prévue"), null=True, blank=True)
    date_fin_reelle = models.DateField(_("date de fin réelle"), null=True, blank=True)
    tarif_journalier_centimes = MontantField(
        _("tarif journalier retenu (centimes)"),
        null=True,
        blank=True,
    )
    heures_cumulees = models.DecimalField(
        _("heures d'utilisation cumulées"),
        max_digits=10,
        decimal_places=2,
        default=0,
    )
    responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mobilisations_equipements_suivies",
        verbose_name=_("responsable"),
    )
    observation = models.TextField(_("observation"), blank=True, default="")
    est_active = models.BooleanField(_("mobilisation active"), default=True, db_index=True)

    class Meta:
        db_table = "parc_mobilisation_equipement"
        verbose_name = _("mobilisation d'équipement")
        verbose_name_plural = _("mobilisations d'équipements")
        ordering = ["-date_debut", "-cree_le"]
        indexes = [
            models.Index(fields=["equipement", "est_active"]),
            models.Index(fields=["projet", "est_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.equipement.code} → {self.projet.nom}"


class InterventionEquipement(ModeleEntreprise):
    """Journal simple d'entretien ou de panne sur un engin du parc."""

    equipement = models.ForeignKey(
        EquipementParc,
        on_delete=models.CASCADE,
        related_name="interventions",
        verbose_name=_("équipement"),
    )
    type_intervention = models.CharField(
        _("type d'intervention"),
        max_length=20,
        choices=TypeInterventionEquipement.choices,
        default=TypeInterventionEquipement.ENTRETIEN,
    )
    date_intervention = models.DateField(_("date d'intervention"), default=timezone.now)
    description = models.TextField(_("description"))
    cout_centimes = MontantField(_("coût (centimes)"), null=True, blank=True)
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interventions_equipements_saisies",
        verbose_name=_("enregistré par"),
    )

    class Meta:
        db_table = "parc_intervention_equipement"
        verbose_name = _("intervention sur équipement")
        verbose_name_plural = _("interventions sur équipements")
        ordering = ["-date_intervention", "-cree_le"]

    def __str__(self) -> str:
        return f"{self.equipement.code} — {self.get_type_intervention_display()}"
