"""Selectors du Parc d'engins et matériel."""

from __future__ import annotations

from django.utils import timezone

from apps.core.droits import peut_voir_montants
from apps.core.enums import TypeDetentionEquipement
from apps.core.purger_montants import purger_montants_stock
from apps.stock.models import EquipementParc

__all__ = ["lister_equipements", "lister_equipements_pour_journal", "representer_equipement"]


def representer_equipement(equipement: EquipementParc, *, voir_montants: bool) -> dict:
    """Sérialise un engin du parc avec mobilisations, interventions et coûts cumulés."""
    aujourdhui = timezone.localdate()
    mobilisations = []
    cout_location_cumule = 0
    for mob in equipement.mobilisations.all():
        if mob.supprime_le is not None:
            continue
        fin = mob.date_fin_reelle or aujourdhui
        jours = max(1, (fin - mob.date_debut).days + 1) if mob.date_debut else 1
        tarif = (
            mob.tarif_journalier_centimes
            if mob.tarif_journalier_centimes is not None
            else equipement.tarif_journalier_centimes
        )
        cout_mob = int(jours * tarif) if tarif is not None else 0
        cout_location_cumule += cout_mob
        item_mob = {
            "id": str(mob.pk),
            "projet_id": str(mob.projet_id),
            "projet_nom": mob.projet.nom,
            "element_id": str(mob.element_id) if mob.element_id else None,
            "element_libelle": mob.element.libelle if mob.element_id else None,
            "date_debut": mob.date_debut.isoformat() if mob.date_debut else None,
            "date_fin_prevue": mob.date_fin_prevue.isoformat() if mob.date_fin_prevue else None,
            "date_fin_reelle": mob.date_fin_reelle.isoformat() if mob.date_fin_reelle else None,
            "heures_cumulees": float(mob.heures_cumulees),
            "observation": mob.observation,
            "est_active": mob.est_active,
        }
        if voir_montants:
            item_mob["tarif_journalier_centimes"] = tarif
            item_mob["cout_location_centimes"] = cout_mob
        mobilisations.append(item_mob)

    interventions = []
    cout_entretien_cumule = 0
    for inter in equipement.interventions.all():
        if inter.supprime_le is not None:
            continue
        if inter.cout_centimes:
            cout_entretien_cumule += int(inter.cout_centimes)
        item_inter = {
            "id": str(inter.pk),
            "type_intervention": inter.type_intervention,
            "date_intervention": (
                inter.date_intervention.isoformat() if inter.date_intervention else None
            ),
            "description": inter.description,
        }
        if voir_montants:
            item_inter["cout_centimes"] = inter.cout_centimes
        interventions.append(item_inter)

    data = {
        "id": str(equipement.pk),
        "code": equipement.code,
        "designation": equipement.designation,
        "type_equipement": equipement.type_equipement,
        "categorie": equipement.categorie,
        "immatriculation_serie": equipement.immatriculation_serie,
        "type_detention": equipement.type_detention,
        "loueur_id": str(equipement.loueur_id) if equipement.loueur_id else None,
        "loueur_nom": equipement.loueur.raison_sociale if equipement.loueur_id else "",
        "statut": equipement.statut,
        "projet_actuel_id": (
            str(equipement.projet_actuel_id) if equipement.projet_actuel_id else None
        ),
        "projet_actuel_nom": (
            equipement.projet_actuel.nom if equipement.projet_actuel_id else ""
        ),
        "date_prochaine_revision": (
            equipement.date_prochaine_revision.isoformat()
            if equipement.date_prochaine_revision
            else None
        ),
        "observation": equipement.observation,
        "est_actif": equipement.est_actif,
        "mobilisations": mobilisations,
        "interventions": interventions,
    }
    if voir_montants:
        data["tarif_journalier_centimes"] = equipement.tarif_journalier_centimes
        data["cout_location_cumule_centimes"] = cout_location_cumule
        data["cout_entretien_cumule_centimes"] = cout_entretien_cumule
    else:
        return purger_montants_stock(data)
    return data


def lister_equipements(user, request=None) -> dict:
    """Liste tous les équipements du parc avec filtres optionnels et cumul coûts."""
    voir_montants = peut_voir_montants(user, request)
    qs = (
        EquipementParc.objects.all()
        .select_related("loueur", "projet_actuel")
        .prefetch_related("mobilisations__projet", "mobilisations__element", "interventions")
        .order_by("code", "designation")
    )
    items = [representer_equipement(eq, voir_montants=voir_montants) for eq in qs]
    return {"peut_voir_montants": voir_montants, "results": items}


def lister_equipements_pour_journal(projet) -> list[dict]:
    """Retourne les engins et matériels actifs du parc triés pour la saisie du journal."""
    qs = (
        EquipementParc.objects.filter(est_actif=True)
        .select_related("projet_actuel")
        .order_by("designation", "code")
    )
    items = [
        {
            "equipement_id": str(eq.pk),
            "code": eq.code,
            "designation": eq.designation,
            "type_equipement": eq.type_equipement,
            "categorie": eq.categorie,
            "propriete": (
                "ENTREPRISE"
                if eq.type_detention == TypeDetentionEquipement.PROPRE
                else "LOCATION"
            ),
            "statut": eq.statut,
            "projet_actuel_id": str(eq.projet_actuel_id) if eq.projet_actuel_id else None,
            "projet_actuel_nom": eq.projet_actuel.nom if eq.projet_actuel_id else "",
            "est_affecte_ici": eq.projet_actuel_id == projet.pk,
        }
        for eq in qs
    ]
    items.sort(key=lambda x: (not x["est_affecte_ici"], x["designation"].lower(), x["code"]))
    return items
