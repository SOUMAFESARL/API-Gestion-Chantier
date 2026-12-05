"""Régénère les PDF GED des rapports déjà approuvés selon le gabarit visuel du journal."""

from django.db import migrations


def regenerer_pdf_rapports_ged(apps, schema_editor):
    from apps.chantier.models import RapportJournalier
    from apps.core.contexte import contexte_entreprise, portee_plateforme
    from apps.core.enums import StatutRapport
    from apps.entreprises.models import Entreprise
    from apps.ged.services.archivage_auto import archiver_rapport_approuve

    with portee_plateforme(motif="migration_0004_regenerer_pdf_rapports_ged"):
        entreprise_ids = list(Entreprise.objects.values_list("pk", flat=True))

    for entreprise_id in entreprise_ids:
        with contexte_entreprise(entreprise_id):
            rapports = (
                RapportJournalier.objects.filter(
                    statut=StatutRapport.APPROUVE,
                    supprime_le__isnull=True,
                )
                .select_related("projet", "entreprise", "auteur", "valide_par")
                .prefetch_related("journal_chantier")
            )
            for rapport in rapports:
                archiver_rapport_approuve(
                    rapport,
                    notifier=False,
                    forcer_regeneration=True,
                )


class Migration(migrations.Migration):
    dependencies = [
        ("ged", "0003_ajouter_categorie_pv_dwg_200mo"),
        ("chantier", "0002_isolation_sql"),
        ("entreprises", "0001_initial"),
        ("projets", "0012_remove_membreequipechantier_uq_membre_equipe_chef_and_more"),
    ]

    operations = [
        migrations.RunPython(
            regenerer_pdf_rapports_ged,
            migrations.RunPython.noop,
        ),
    ]
