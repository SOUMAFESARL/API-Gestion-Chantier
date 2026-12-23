"""Data migration : transfère les affectations d'équipes posées sur des cases parentes
vers leurs feuilles actives de type TRAVAUX, puis supprime logiquement l'affectation parente.
"""

from django.db import migrations
from django.utils import timezone


def migrer_affectations_parents(apps, schema_editor):
    Element = apps.get_model("projets", "Element")
    Affectation = apps.get_model("projets", "AffectationEquipeElement")

    affectations = list(
        Affectation._base_manager.filter(supprime_le__isnull=True).select_related("element", "equipe")
    )
    if not affectations:
        return

    maintenant = timezone.now()
    # Regroupe les éléments actifs par projet pour identifier parents/feuilles en mémoire.
    par_projet: dict = {}
    for aff in affectations:
        pid = aff.element.projet_id
        if pid not in par_projet:
            elements = list(
                Element._base_manager.filter(
                    projet_id=pid, supprime_le__isnull=True, est_actif=True
                ).only("id", "parent_id", "chemin", "nature", "cloture")
            )
            parents_ids = {e.parent_id for e in elements if e.parent_id is not None}
            par_projet[pid] = (elements, parents_ids)

    for aff in affectations:
        elements, parents_ids = par_projet[aff.element.projet_id]
        el = aff.element
        if el.id not in parents_ids:
            continue
        # Descendants feuilles actifs TRAVAUX
        feuilles_travaux = [
            cand
            for cand in elements
            if cand.id != el.id
            and cand.chemin.startswith(el.chemin)
            and cand.id not in parents_ids
            and getattr(cand, "nature", "TRAVAUX") != "ETUDE"
        ]
        cibles = [c for c in feuilles_travaux if not c.cloture] or feuilles_travaux
        for cible in cibles:
            existe = Affectation._base_manager.filter(
                equipe_id=aff.equipe_id,
                element_id=cible.id,
                supprime_le__isnull=True,
            ).exists()
            if not existe:
                Affectation._base_manager.create(
                    entreprise_id=aff.entreprise_id,
                    equipe_id=aff.equipe_id,
                    element_id=cible.id,
                    cree_par_id=aff.cree_par_id,
                )
        aff.supprime_le = maintenant
        aff.save(update_fields=["supprime_le", "modifie_le"])


class Migration(migrations.Migration):
    dependencies = [
        ("projets", "0021_wave2_equipes_calendrier_dates"),
    ]

    operations = [
        migrations.RunPython(migrer_affectations_parents, migrations.RunPython.noop),
    ]
