"""Unifie la portée de tous les rôles et gabarits à PROJET (décision du 05/12/2026)."""

from django.db import migrations


def unifier_portee_roles_projet(apps, schema_editor):
    from apps.core.contexte import contexte_entreprise

    ModeleRole = apps.get_model("catalogue", "ModeleRole")
    Entreprise = apps.get_model("entreprises", "Entreprise")
    Role = apps.get_model("accounts", "Role")

    ModeleRole.objects.exclude(portee="PROJET").update(portee="PROJET")

    for entreprise in Entreprise.objects.all():
        with contexte_entreprise(entreprise):
            Role.objects.filter(entreprise=entreprise).exclude(portee="PROJET").update(
                portee="PROJET"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_synchroniser_droits_ged"),
        ("catalogue", "0004_alter_referentielplateforme_categorie"),
        ("entreprises", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(unifier_portee_roles_projet, migrations.RunPython.noop),
    ]
