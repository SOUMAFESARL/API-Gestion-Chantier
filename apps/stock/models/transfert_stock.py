"""Modèle TransfertStock — Transfert inter-chantiers en 2 temps (B1-D5)."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.enums import StatutTransfertStock
from apps.core.fields import QuantiteField
from apps.core.models import ModeleEntreprise

__all__ = ["TransfertStock"]


class TransfertStock(ModeleEntreprise):
    """Transfert de matériaux entre chantiers : débit au départ, crédit confirmé à l'arrivée."""

    reference = models.CharField(_("référence"), max_length=50, db_index=True)
    projet_source = models.ForeignKey(
        "projets.Projet",
        on_delete=models.RESTRICT,
        related_name="transferts_stock_expedies",
        verbose_name=_("chantier expéditeur"),
    )
    projet_destination = models.ForeignKey(
        "projets.Projet",
        on_delete=models.RESTRICT,
        related_name="transferts_stock_recus",
        verbose_name=_("chantier destinataire"),
    )
    article = models.ForeignKey(
        "stock.ArticleCatalogue",
        on_delete=models.PROTECT,
        related_name="transferts_stock",
        verbose_name=_("article"),
    )
    quantite_expediee = QuantiteField(_("quantité expédiée"))
    quantite_recue = QuantiteField(_("quantité reçue"), null=True, blank=True)
    statut = models.CharField(
        _("statut"),
        max_length=20,
        choices=StatutTransfertStock.choices,
        default=StatutTransfertStock.EN_TRANSIT,
        db_index=True,
    )
    expedie_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="transferts_stock_expedies",
        verbose_name=_("expédié par"),
    )
    date_expedition = models.DateTimeField(_("date d'expédition"), default=timezone.now)
    motif = models.TextField(_("motif du transfert"))
    fichier_bon_expedition = models.FileField(
        _("bon d'expédition signé"),
        upload_to="stock/transferts/%Y/%m/",
        null=True,
        blank=True,
    )
    hash_expedition = models.CharField(
        _("empreinte bon départ"), max_length=64, blank=True, default=""
    )
    recu_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transferts_stock_confirmes",
        verbose_name=_("confirmé à l'arrivée par"),
    )
    date_reception = models.DateTimeField(_("date de réception"), null=True, blank=True)
    motif_ecart = models.TextField(_("motif d'écart à l'arrivée"), blank=True, default="")
    fichier_bon_reception = models.FileField(
        _("bon de réception signé"),
        upload_to="stock/transferts/%Y/%m/",
        null=True,
        blank=True,
    )
    hash_reception = models.CharField(
        _("empreinte bon arrivée"), max_length=64, blank=True, default=""
    )
    mouvement_sortie = models.OneToOneField(
        "stock.MouvementStock",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="transfert_sortie_source",
        verbose_name=_("mouvement de sortie"),
    )
    mouvement_entree = models.OneToOneField(
        "stock.MouvementStock",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="transfert_entree_cible",
        verbose_name=_("mouvement d'entrée"),
    )

    class Meta:
        db_table = "stock_transfert"
        verbose_name = _("transfert de stock inter-chantiers")
        verbose_name_plural = _("transferts de stock inter-chantiers")
        ordering = ["-date_expedition", "-cree_le"]
        indexes = [
            models.Index(fields=["entreprise", "statut"]),
            models.Index(fields=["projet_source", "statut"]),
            models.Index(fields=["projet_destination", "statut"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "reference"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_stock_transfert_ref",
            )
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.article.code} ({self.get_statut_display()})"
