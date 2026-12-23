# Generated manually to allow multiple Chefs de chantier (CC) per project with exclusive perimeters.

from django.db import migrations


def autoriser_multi_cc(apps, schema_editor):
    ModeleRole = apps.get_model("catalogue", "ModeleRole")
    Role = apps.get_model("accounts", "Role")

    ModeleRole.objects.filter(code__iexact="CC", unique_par_projet=True).update(
        unique_par_projet=False
    )
    Role._base_manager.filter(code__iexact="CC", unique_par_projet=True).update(
        unique_par_projet=False
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_enrichir_appareil_sessions"),
        ("catalogue", "0008_modelerole_permissions_defaut"),
    ]

    operations = [
        migrations.RunPython(autoriser_multi_cc, migrations.RunPython.noop),
    ]
