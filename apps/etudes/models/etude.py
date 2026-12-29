"""Modèles du circuit d'études techniques et de visas (A2).

Tables d'entreprise (`ModeleEntreprise` — isolation D9).
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.enums import (
    AvisVisaEtude,
    EtapeEtude,
    PorteeVerrouEtude,
    StatutDossierEtude,
)
from apps.core.fields import MontantField
from apps.core.models import ModeleEntreprise

__all__ = ["DerogationEtude", "DossierEtude", "PieceEtude", "VisaEtude"]


class DossierEtude(ModeleEntreprise):
    """Dossier d'étude technique rattaché à un chantier et au circuit de validation à 3 étapes."""

    projet = models.ForeignKey(
        "projets.Projet",
        on_delete=models.CASCADE,
        related_name="dossiers_etudes",
        verbose_name=_("projet"),
    )
    reference = models.CharField(_("référence"), max_length=40)
    titre = models.CharField(_("titre"), max_length=200)
    elements = models.ManyToManyField(
        "projets.Element",
        blank=True,
        related_name="dossiers_etudes",
        verbose_name=_("tâches d'étude associées"),
    )
    elements_travaux_verrouilles = models.ManyToManyField(
        "projets.Element",
        blank=True,
        related_name="dossiers_etudes_verrouillants",
        verbose_name=_("éléments travaux verrouillés explicitement"),
    )
    portee_verrou = models.CharField(
        _("portée du verrou travaux"),
        max_length=15,
        choices=PorteeVerrouEtude.choices,
        default=PorteeVerrouEtude.CIBLEE,
    )
    fournie_par_moa = models.BooleanField(
        _("fournie et validée par le MOA"),
        default=False,
    )
    justificatif_moa_document = models.ForeignKey(
        "ged.Document",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dossiers_etudes_moa",
        verbose_name=_("justificatif MOA en GED"),
    )
    tiers_bet = models.ForeignKey(
        "tiers.Tiers",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="dossiers_etudes_bet",
        verbose_name=_("bureau d'études (tiers)"),
    )
    cout_prestataire_centimes = MontantField(
        _("honoraires prestataire (centimes)"),
        null=True,
        blank=True,
    )
    document_courant = models.ForeignKey(
        "ged.Document",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dossiers_etudes_livrable",
        verbose_name=_("document livrable courant"),
    )
    numero_version_courante = models.PositiveIntegerField(
        _("numéro de version courante"),
        default=1,
    )
    depose_le = models.DateTimeField(_("déposé le"), null=True, blank=True)
    delai_instruction_jours = models.PositiveSmallIntegerField(
        _("délai cible d'instruction (jours ouvrés)"),
        default=10,
    )
    etape_entree_le = models.DateTimeField(
        _("entrée dans l'étape courante le"),
        null=True,
        blank=True,
    )
    alerte_delai_envoyee_le = models.DateTimeField(
        _("dernière alerte de dépassement envoyée le"),
        null=True,
        blank=True,
    )
    etape_courante = models.CharField(
        _("étape courante"),
        max_length=20,
        choices=EtapeEtude.choices,
        default=EtapeEtude.DEPOT_BET,
        db_index=True,
    )
    statut = models.CharField(
        _("statut"),
        max_length=20,
        choices=StatutDossierEtude.choices,
        default=StatutDossierEtude.BROUILLON,
        db_index=True,
    )
    date_validation_finale = models.DateField(
        _("date de validation finale (BPE)"),
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "etude_dossier"
        verbose_name = _("dossier d'étude")
        verbose_name_plural = _("dossiers d'études")
        ordering = ["projet", "reference", "-cree_le"]
        indexes = [
            models.Index(fields=["projet", "statut"], name="idx_etude_proj_statut"),
            models.Index(fields=["projet", "etape_courante"], name="idx_etude_proj_etape"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "projet", "reference"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_etude_dossier_reference",
            )
        ]

    def __str__(self) -> str:
        return f"{self.reference} — {self.titre}"


class VisaEtude(ModeleEntreprise):
    """Avis émis sur une version donnée d'un dossier d'étude (Normalisation ou MOE)."""

    class EtapeVisa(models.TextChoices):
        NORMALISATION = EtapeEtude.NORMALISATION, _("Bureau de normalisation des risques")
        MOE = EtapeEtude.MOE, _("Maîtrise d'œuvre")

    dossier = models.ForeignKey(
        DossierEtude,
        on_delete=models.CASCADE,
        related_name="visas",
        verbose_name=_("dossier d'étude"),
    )
    numero_version = models.PositiveIntegerField(_("numéro de version visée"), default=1)
    etape = models.CharField(
        _("étape de visa"),
        max_length=20,
        choices=EtapeVisa.choices,
        db_index=True,
    )
    avis = models.CharField(
        _("avis"),
        max_length=15,
        choices=AvisVisaEtude.choices,
    )
    date_decision = models.DateField(_("date officielle de décision"))
    enregistre_le = models.DateTimeField(_("enregistré le"), auto_now_add=True)
    commentaire = models.TextField(_("commentaire / réserves"), blank=True, default="")
    justificatif_document = models.ForeignKey(
        "ged.Document",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="visas_etudes_justificatifs",
        verbose_name=_("pièce justificative en GED"),
    )
    auteur_utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="visas_etudes_emis",
        verbose_name=_("auteur connecté"),
    )
    auteur_nom = models.CharField(_("nom du signataire"), max_length=200, blank=True, default="")
    enregistre_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="visas_etudes_enregistres",
        verbose_name=_("enregistré par"),
    )

    class Meta:
        db_table = "etude_visa"
        verbose_name = _("visa d'étude")
        verbose_name_plural = _("visas d'études")
        ordering = ["-enregistre_le", "-cree_le"]
        indexes = [
            models.Index(
                fields=["dossier", "numero_version", "etape"],
                name="idx_visa_dossier_ver",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.dossier.reference} v{self.numero_version} — {self.etape} : {self.avis}"


class DerogationEtude(ModeleEntreprise):
    """Dérogation exceptionnelle au verrou de démarrage travaux sur marché public."""

    dossier = models.ForeignKey(
        DossierEtude,
        on_delete=models.CASCADE,
        related_name="derogations",
        verbose_name=_("dossier d'étude"),
    )
    motif = models.TextField(_("motif de dérogation"))
    accord_moa_document = models.ForeignKey(
        "ged.Document",
        on_delete=models.RESTRICT,
        related_name="derogations_etudes_accord_moa",
        verbose_name=_("accord écrit du MOA en GED"),
    )
    accorde_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="derogations_etudes_accordees",
        verbose_name=_("accordée par"),
    )
    accorde_le = models.DateTimeField(_("accordée le"), auto_now_add=True)
    est_active = models.BooleanField(_("est active"), default=True)
    est_revoquee = models.BooleanField(_("révoquée par la Direction"), default=False)
    cloturee_le = models.DateTimeField(_("clôturée ou révoquée le"), null=True, blank=True)
    cloturee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="derogations_etudes_cloturees",
        verbose_name=_("clôturée ou révoquée par"),
    )
    motif_cloture = models.TextField(_("motif de clôture ou révocation"), blank=True, default="")

    class Meta:
        db_table = "etude_derogation"
        verbose_name = _("dérogation d'étude")
        verbose_name_plural = _("dérogations d'études")
        ordering = ["-accorde_le"]

    def __str__(self) -> str:
        return f"Dérogation {self.dossier.reference}"


class PieceEtude(ModeleEntreprise):
    """Pièce GED rattachée à un dossier d'étude (livrable, MOA, visa ou dérogation)."""

    class RolePiece(models.TextChoices):
        LIVRABLE = "LIVRABLE", _("Livrable technique (plan / note de calcul)")
        JUSTIFICATIF_MOA = "JUSTIFICATIF_MOA", _("Justificatif MOA")
        JUSTIFICATIF_VISA = "JUSTIFICATIF_VISA", _("Justificatif de visa / levée de réserves")
        ACCORD_DEROGATION = "ACCORD_DEROGATION", _("Accord écrit MOA (dérogation)")

    dossier = models.ForeignKey(
        DossierEtude,
        on_delete=models.CASCADE,
        related_name="pieces",
        verbose_name=_("dossier d'étude"),
    )
    role = models.CharField(
        _("rôle de la pièce"),
        max_length=25,
        choices=RolePiece.choices,
        db_index=True,
    )
    numero_version = models.PositiveIntegerField(
        _("numéro de version du dossier"),
        default=1,
        db_index=True,
    )
    ordre = models.PositiveSmallIntegerField(_("ordre d'affichage"), default=0)
    document = models.ForeignKey(
        "ged.Document",
        on_delete=models.CASCADE,
        related_name="pieces_etudes",
        verbose_name=_("document GED"),
    )
    version_document = models.ForeignKey(
        "ged.VersionDocument",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pieces_etudes",
        verbose_name=_("version GED spécifique"),
    )
    visa = models.ForeignKey(
        VisaEtude,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pieces",
        verbose_name=_("visa associé"),
    )
    derogation = models.ForeignKey(
        DerogationEtude,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pieces",
        verbose_name=_("dérogation associée"),
    )
    commentaire = models.CharField(_("commentaire"), max_length=500, blank=True, default="")
    depose_le = models.DateTimeField(_("déposé le"), auto_now_add=True)

    class Meta:
        db_table = "etude_piece"
        verbose_name = _("pièce d'étude")
        verbose_name_plural = _("pièces d'études")
        ordering = ["-numero_version", "ordre", "cree_le"]
        indexes = [
            models.Index(
                fields=["dossier", "role", "numero_version"],
                name="idx_piece_dos_role_ver",
            ),
            models.Index(fields=["visa"], name="idx_piece_visa"),
            models.Index(fields=["derogation"], name="idx_piece_derogation"),
        ]

    def __str__(self) -> str:
        return f"{self.dossier.reference} [{self.role} v{self.numero_version}]"
