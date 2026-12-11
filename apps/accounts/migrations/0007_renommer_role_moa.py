"""Harmonise le libellé système du rôle MOA en « Maître d'ouvrage »."""

from django.db import migrations


def renommer_role_moa(apps, schema_editor):
    from apps.core.contexte import contexte_entreprise

    Entreprise = apps.get_model("entreprises", "Entreprise")
    Role = apps.get_model("accounts", "Role")

    for entreprise in Entreprise.objects.all():
        with contexte_entreprise(entreprise):
            Role._base_manager.filter(
                entreprise=entreprise,
                code="MOA",
                libelle="Maître d'Ouvrage (Client)",
                supprime_le__isnull=True,
            ).update(libelle="Maître d'ouvrage")


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0006_socle_etudes_arbitrage_et_brv_ct"),
    ]

    operations = [
        migrations.RunPython(renommer_role_moa, migrations.RunPython.noop),
    ]
