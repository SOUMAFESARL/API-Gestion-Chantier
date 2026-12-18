"""Services métier du Parc d'engins et matériel (B1-D3, E6-D3)."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.droits import peut_voir_montants
from apps.core.enums import StatutEquipementParc, TypeDetentionEquipement, TypeEquipementParc
from apps.core.exceptions import ErreurConflit, ErreurMetier, RequeteRefusee
from apps.stock.models import (
    EquipementParc,
    InterventionEquipement,
    MobilisationEquipement,
)
from apps.stock.permissions import exiger_acces_projet_stock

__all__ = [
    "cloturer_mobilisation",
    "creer_equipement",
    "enregistrer_intervention",
    "mobiliser_equipement",
    "modifier_equipement",
    "supprimer_equipement",
]


@transaction.atomic
def creer_equipement(donnees: dict, *, auteur, request=None) -> EquipementParc:
    """Ajoute un engin ou matériel au parc (propre ou loué)."""
    code = (donnees.get("code") or "").strip().upper()
    if not code:
        raise ErreurMetier(_("Le code de l'équipement est obligatoire."))
    if EquipementParc.objects.filter(code=code).exists():
        raise ErreurConflit(f"Un engin avec le code « {code} » existe déjà.")

    tarif = donnees.get("tarif_journalier_centimes")
    if tarif is not None and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Saisie de tarif interdite sans permission sur les montants.")

    type_det = donnees.get("type_detention", TypeDetentionEquipement.PROPRE)
    loueur = donnees.get("loueur")
    if type_det == TypeDetentionEquipement.LOCATION and loueur is None:
        raise ErreurMetier(_("Sélectionnez le fournisseur loueur pour un engin en location."))

    return EquipementParc.objects.create(
        code=code,
        type_equipement=donnees.get("type_equipement", TypeEquipementParc.ENGIN),
        designation=donnees["designation"].strip(),
        categorie=(donnees.get("categorie") or "").strip(),
        immatriculation_serie=(donnees.get("immatriculation_serie") or "").strip(),
        type_detention=type_det,
        loueur=loueur,
        tarif_journalier_centimes=tarif,
        statut=donnees.get("statut", StatutEquipementParc.DISPONIBLE),
        date_prochaine_revision=donnees.get("date_prochaine_revision"),
        observation=(donnees.get("observation") or "").strip(),
        est_actif=donnees.get("est_actif", True),
        cree_par=auteur,
    )


@transaction.atomic
def modifier_equipement(
    equipement: EquipementParc, donnees: dict, *, auteur, request=None
) -> EquipementParc:
    """Met à jour la fiche d'un équipement du parc."""
    if "tarif_journalier_centimes" in donnees and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Modification du tarif interdite sans droit sur les montants.")

    if "code" in donnees:
        code = (donnees["code"] or "").strip().upper()
        if EquipementParc.objects.filter(code=code).exclude(pk=equipement.pk).exists():
            raise ErreurConflit(f"Un engin avec le code « {code} » existe déjà.")
        equipement.code = code

    for champ in (
        "type_equipement",
        "designation",
        "categorie",
        "immatriculation_serie",
        "type_detention",
        "loueur",
        "tarif_journalier_centimes",
        "statut",
        "date_prochaine_revision",
        "observation",
        "est_actif",
    ):
        if champ in donnees:
            val = donnees[champ]
            if (
                champ in {"designation", "categorie", "immatriculation_serie", "observation"}
                and val is not None
            ):
                val = str(val).strip()
            setattr(equipement, champ, val)

    if equipement.type_detention == TypeDetentionEquipement.LOCATION and equipement.loueur is None:
        raise ErreurMetier(_("Un engin en location doit être rattaché à un fournisseur loueur."))
    equipement.save()
    return equipement


@transaction.atomic
def supprimer_equipement(equipement: EquipementParc, *, auteur) -> None:
    """Supprime logiquement un équipement s'il n'a aucune mobilisation ni intervention."""
    if equipement.mobilisations.exists() or equipement.interventions.exists():
        raise ErreurConflit(
            "Cet engin possède un historique de chantiers ou d'entretien. Désactivez-le plutôt."
        )
    equipement.delete(utilisateur=auteur)


@transaction.atomic
def mobiliser_equipement(
    equipement: EquipementParc, donnees: dict, *, auteur, request=None
) -> MobilisationEquipement:
    """Affecte un engin à un chantier."""
    equipement = EquipementParc.objects.select_for_update().get(pk=equipement.pk)
    projet = donnees["projet"]
    exiger_acces_projet_stock(auteur, projet, request)

    if equipement.statut in {StatutEquipementParc.EN_PANNE, StatutEquipementParc.MAINTENANCE}:
        raise ErreurMetier(_("Impossible d'affecter un engin en panne ou en maintenance."))

    tarif = donnees.get("tarif_journalier_centimes")
    if tarif is not None and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Saisie de tarif interdite sans droit sur les montants.")

    # Clôture l'éventuelle mobilisation précédente encore ouverte
    for mob in equipement.mobilisations.filter(est_active=True):
        mob.est_active = False
        mob.date_fin_reelle = mob.date_fin_reelle or timezone.localdate()
        mob.save(update_fields=["est_active", "date_fin_reelle", "modifie_le"])

    mob = MobilisationEquipement.objects.create(
        equipement=equipement,
        projet=projet,
        element=donnees.get("element"),
        date_debut=donnees.get("date_debut") or timezone.localdate(),
        date_fin_prevue=donnees.get("date_fin_prevue"),
        tarif_journalier_centimes=tarif,
        responsable=auteur,
        observation=(donnees.get("observation") or "").strip(),
        est_active=True,
        cree_par=auteur,
    )
    equipement.statut = StatutEquipementParc.AFFECTE
    equipement.projet_actuel = projet
    equipement.save(update_fields=["statut", "projet_actuel", "modifie_le"])
    return mob


@transaction.atomic
def cloturer_mobilisation(
    mobilisation: MobilisationEquipement, donnees: dict, *, auteur, request=None
) -> MobilisationEquipement:
    """Libère un engin affecté et le repasse disponible."""
    mobilisation = MobilisationEquipement.objects.select_for_update().select_related(
        "equipement", "projet"
    ).get(pk=mobilisation.pk)
    exiger_acces_projet_stock(auteur, mobilisation.projet, request)
    if not mobilisation.est_active:
        raise ErreurMetier(_("Cette affectation est déjà clôturée."))

    mobilisation.est_active = False
    mobilisation.date_fin_reelle = donnees.get("date_fin_reelle") or timezone.localdate()
    if "heures_cumulees" in donnees and donnees["heures_cumulees"] is not None:
        mobilisation.heures_cumulees = donnees["heures_cumulees"]
    mobilisation.save(
        update_fields=["est_active", "date_fin_reelle", "heures_cumulees", "modifie_le"]
    )

    eq = mobilisation.equipement
    eq.projet_actuel = None
    if eq.statut == StatutEquipementParc.AFFECTE:
        eq.statut = StatutEquipementParc.DISPONIBLE
    eq.save(update_fields=["projet_actuel", "statut", "modifie_le"])
    return mobilisation


@transaction.atomic
def enregistrer_intervention(
    equipement: EquipementParc, donnees: dict, *, auteur, request=None
) -> InterventionEquipement:
    """Ajoute une intervention d'entretien ou panne et ajuste éventuellement le statut."""
    equipement = EquipementParc.objects.select_for_update().get(pk=equipement.pk)
    cout = donnees.get("cout_centimes")
    if cout is not None and not peut_voir_montants(auteur, request):
        raise RequeteRefusee("Saisie de coût interdite sans droit sur les montants.")

    inter = InterventionEquipement.objects.create(
        equipement=equipement,
        type_intervention=donnees["type_intervention"],
        date_intervention=donnees.get("date_intervention") or timezone.localdate(),
        description=donnees["description"].strip(),
        cout_centimes=cout,
        auteur=auteur,
        cree_par=auteur,
    )
    nouveau_statut = donnees.get("nouveau_statut")
    if nouveau_statut:
        equipement.statut = nouveau_statut
        if nouveau_statut in {StatutEquipementParc.EN_PANNE, StatutEquipementParc.MAINTENANCE}:
            equipement.projet_actuel = None
        equipement.save(update_fields=["statut", "projet_actuel", "modifie_le"])
    return inter
