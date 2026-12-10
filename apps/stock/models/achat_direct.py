"""Modèle AchatDirectTerrain — Voie 2 B1 : achat comptant / dépannage sur le terrain."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import StatutControleAchatDirect
from apps.core.fields import MontantField, QuantiteField
from apps.core.models import ModeleEntreprise

__all__ = ["AchatDirectTerrain"]


class AchatDirectTerrain(ModeleEntreprise):
    """Achat direct sur le terrain avec ticket obligatoire et contrôle a posteriori."""

    reference = models.CharField(_("référence"), max_length=50, db_index=True)
    projet = models.ForeignKey(
        "projets.Projet",
        on_delete=models.RESTRICT,
        related_name="achats_directs_stock",
        verbose_name=_("projet / chantier"),
    )
    article = models.ForeignKey(
        "stock.ArticleCatalogue",
        on_delete=models.PROTECT,
        related_name="achats_directs",
        verbose_name=_("article"),
    )
    fournisseur = models.ForeignKey(
        "tiers.Tiers",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="achats_directs_stock",
        verbose_name=_("fournisseur (tiers)"),
    )
    fournisseur_nom_libre = models.CharField(
        _("fournisseur (saisie libre)"),
        max_length=200,
        blank=True,
        default="",
    )
    quantite = QuantiteField(_("quantité achetée"))
    prix_unitaire_centimes = MontantField(
        _("prix unitaire (centimes)"),
        null=True,
        blank=True,
    )
    montant_total_centimes = MontantField(
        _("montant total (centimes)"),
        null=True,
        blank=True,
    )
    date_achat = models.DateField(_("date d'achat"), default=timezone.now)
    acheteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="achats_directs_effectues",
        verbose_name=_("acheteur"),
    )
    observation = models.TextField(_("observation / justification"), blank=True, default="")
    fichier_justificatif = models.FileField(
        _("ticket / facture scannée"),
        upload_to="stock/achats_directs/%Y/%m/",
    )
    hash_sha256 = models.CharField(_("empreinte SHA-256"), max_length=64, blank=True, default="")
    statut_controle = models.CharField(
        _("statut de contrôle a posteriori"),
        max_length=20,
        choices=StatutControleAchatDirect.choices,
        default=StatutControleAchatDirect.NON_REQUIS,
        db_index=True,
    )
    controle_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("contrôlé par"),
    )
    date_controle = models.DateTimeField(_("date de contrôle"), null=True, blank=True)
    commentaire_controle = models.TextField(_("commentaire de contrôle"), blank=True, default="")
    mouvement = models.OneToOneField(
        "stock.MouvementStock",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="achat_direct_source",
        verbose_name=_("mouvement d'entrée généré"),
    )

    class Meta:
        db_table = "stock_achat_direct"
        verbose_name = _("achat direct terrain")
        verbose_name_plural = _("achats directs terrain")
        ordering = ["-date_achat", "-cree_le"]
        indexes = [
            models.Index(fields=["entreprise", "projet", "statut_controle"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "reference"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_stock_achat_direct_ref",
            )
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.article.designation} ({self.quantite})"
