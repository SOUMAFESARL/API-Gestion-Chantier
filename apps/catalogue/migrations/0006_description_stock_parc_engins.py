"""Met à jour la description du module Stock pour mentionner le parc d'engins."""

from django.db import migrations

NOUVELLE_DESCRIPTION_STOCK = (
    "Demandes d'approvisionnement, bons de commande, réceptions terrain (BRV), "
    "gestion du stock, inventaires et parc d'engins & matériel."
)


def mettre_a_jour_description_stock(apps, schema_editor):
    CatalogueModule = apps.get_model("catalogue", "CatalogueModule")
    CatalogueModule.objects.filter(code="stock", supprime_le__isnull=True).update(
        description=NOUVELLE_DESCRIPTION_STOCK
    )


class Migration(migrations.Migration):

    dependencies = [
        ("catalogue", "0005_alter_referentielplateforme_categorie"),
    ]

    operations = [
        migrations.RunPython(mettre_a_jour_description_stock, migrations.RunPython.noop),
    ]
