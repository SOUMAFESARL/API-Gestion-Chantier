"""Modèle BesoinMateriauElement — Besoins prévus par tâche du découpage (B1-D2, B5-D4)."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.fields import MontantField, QuantiteField
from apps.core.models import ModeleEntreprise

__all__ = ["BesoinMateriauElement"]


class BesoinMateriauElement(ModeleEntreprise):
    """Quantité prévue d'un matériau pour réaliser une tâche feuille du découpage."""

    projet = models.ForeignKey(
        "projets.Projet",
        on_delete=models.CASCADE,
        related_name="besoins_materiaux",
        verbose_name=_("projet"),
    )
    element = models.ForeignKey(
        "projets.Element",
        on_delete=models.CASCADE,
        related_name="besoins_materiaux",
        verbose_name=_("tâche / case du découpage"),
    )
    article = models.ForeignKey(
        "stock.ArticleCatalogue",
        on_delete=models.PROTECT,
        related_name="besoins_elements",
        verbose_name=_("article"),
    )
    quantite_prevue = QuantiteField(_("quantité prévue"))
    cout_unitaire_prevu_centimes = MontantField(
        _("coût unitaire prévu (centimes)"),
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "stock_besoin_materiau_element"
        verbose_name = _("besoin matériau par tâche")
        verbose_name_plural = _("besoins matériaux par tâche")
        ordering = ["projet", "element", "article"]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "element", "article"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_stock_besoin_element_article",
            )
        ]

    def __str__(self) -> str:
        return f"{self.element.libelle} · {self.article.code} ({self.quantite_prevue})"
