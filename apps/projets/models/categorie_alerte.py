"""Modèles de configuration dynamique des catégories et seuils d'alertes (3 niveaux).

- `ModeleCategorieAlerte` (table de plateforme `ModeleBase`) : valeurs par défaut
  gérées par le Super Admin pour les nouvelles entreprises.
- `CategorieAlerte` (table d'entreprise `ModeleEntreprise`) : personnalisation par
  entreprise (`projet=None`) ou surcharge par projet (`projet=<id>`).
"""

from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import ModeleBase, ModeleEntreprise

__all__ = ["CategorieAlerte", "ModeleCategorieAlerte", "TypeAlerteConfig"]


class TypeAlerteConfig(models.TextChoices):
    RETARD = "RETARD", _("Retard d'avancement (points)")
    JALON = "JALON", _("Jalon manqué")
    SANTE = "SANTE", _("Indice de santé critique")


class _ChampsCategorieAlerte(models.Model):
    type_alerte = models.CharField(
        _("type d'alerte"),
        max_length=12,
        choices=TypeAlerteConfig.choices,
        default=TypeAlerteConfig.RETARD,
    )
    code = models.CharField(_("code"), max_length=40)
    libelle = models.CharField(_("libellé"), max_length=100)
    couleur = models.CharField(_("couleur"), max_length=20, default="avertissement")
    seuil_min = models.DecimalField(
        _("seuil minimum"),
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    seuil_max = models.DecimalField(
        _("seuil maximum"),
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Laissez vide pour un intervalle ouvert vers l'infini."),
    )
    ordre = models.PositiveSmallIntegerField(_("ordre"), default=0)
    est_actif = models.BooleanField(_("est actif"), default=True)
    roles_destinataires = models.JSONField(
        _("codes de rôles destinataires"),
        default=list,
        blank=True,
    )

    class Meta:
        abstract = True


class ModeleCategorieAlerte(ModeleBase, _ChampsCategorieAlerte):
    """Catégorie d'alerte par défaut gérée par le Super Admin (plateforme)."""

    class Meta:
        db_table = "modele_categorie_alerte"
        verbose_name = _("catégorie d'alerte par défaut")
        verbose_name_plural = _("catégories d'alertes par défaut")
        ordering = ["type_alerte", "ordre", "seuil_min"]

    def __str__(self) -> str:
        return f"[Défaut] {self.libelle} ({self.type_alerte})"


class CategorieAlerte(ModeleEntreprise, _ChampsCategorieAlerte):
    """Catégorie et seuil d'alerte configurés par entreprise ou par projet."""

    projet = models.ForeignKey(
        "projets.Projet",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="categories_alertes",
        verbose_name=_("projet"),
        help_text=_("Nul pour une règle d'entreprise ; renseigné pour une surcharge projet."),
    )

    class Meta:
        db_table = "categorie_alerte"
        verbose_name = _("catégorie d'alerte")
        verbose_name_plural = _("catégories d'alertes")
        ordering = ["type_alerte", "ordre", "seuil_min"]

    def __str__(self) -> str:
        portee = f"projet {self.projet_id}" if self.projet_id else "entreprise"
        return f"{self.libelle} ({self.type_alerte} — {portee})"
