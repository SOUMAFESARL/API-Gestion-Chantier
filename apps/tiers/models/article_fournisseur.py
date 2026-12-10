"""Modèle ArticleFournisseur — Liaison articles du catalogue aux fournisseurs (B2-D1)."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.fields import MontantField
from apps.core.models import ModeleEntreprise

__all__ = ["ArticleFournisseur"]


class ArticleFournisseur(ModeleEntreprise):
    """Condition d'approvisionnement d'un article auprès d'un fournisseur donné."""

    tiers = models.ForeignKey(
        "tiers.Tiers",
        on_delete=models.CASCADE,
        related_name="articles_fournis",
        verbose_name=_("fournisseur"),
    )
    article = models.ForeignKey(
        "stock.ArticleCatalogue",
        on_delete=models.CASCADE,
        related_name="fournisseurs_article",
        verbose_name=_("article"),
    )
    reference_fournisseur = models.CharField(
        _("référence fournisseur"),
        max_length=100,
        blank=True,
        default="",
    )
    delai_livraison_jours = models.PositiveIntegerField(
        _("délai moyen de livraison (jours)"),
        default=5,
    )
    prix_indicatif_centimes = MontantField(
        _("prix indicatif (centimes)"),
        null=True,
        blank=True,
    )
    est_prefere = models.BooleanField(
        _("fournisseur préféré"),
        default=False,
    )

    class Meta:
        db_table = "tiers_article_fournisseur"
        verbose_name = _("article fournisseur")
        verbose_name_plural = _("articles fournisseurs")
        ordering = ["-est_prefere", "article__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "tiers", "article"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_tiers_article_fournisseur_actif",
            )
        ]

    def __str__(self) -> str:
        return f"{self.tiers.raison_sociale} · {self.article.code}"
