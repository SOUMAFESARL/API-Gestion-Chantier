# Generated manually to seed default alert categories (platform + existing companies).

from decimal import Decimal

from django.db import migrations

CATEGORIES_DEFAUT = (
    {
        "type_alerte": "RETARD",
        "code": "MODERE",
        "libelle": "Modéré",
        "couleur": "avertissement",
        "seuil_min": Decimal("5.00"),
        "seuil_max": Decimal("15.00"),
        "ordre": 1,
        "roles_destinataires": ["CP", "CT"],
    },
    {
        "type_alerte": "RETARD",
        "code": "ELEVE",
        "libelle": "Élevé",
        "couleur": "avertissement",
        "seuil_min": Decimal("15.00"),
        "seuil_max": Decimal("25.00"),
        "ordre": 2,
        "roles_destinataires": ["DO", "CP", "CT"],
    },
    {
        "type_alerte": "RETARD",
        "code": "CRITIQUE",
        "libelle": "Critique",
        "couleur": "erreur",
        "seuil_min": Decimal("25.00"),
        "seuil_max": None,
        "ordre": 3,
        "roles_destinataires": ["DG", "DO", "CP", "CT"],
    },
    {
        "type_alerte": "JALON",
        "code": "ELEVE",
        "libelle": "Jalon manqué",
        "couleur": "erreur",
        "seuil_min": Decimal("0.00"),
        "seuil_max": None,
        "ordre": 1,
        "roles_destinataires": ["DO", "CP", "CT"],
    },
    {
        "type_alerte": "SANTE",
        "code": "CRITIQUE",
        "libelle": "Santé critique",
        "couleur": "erreur",
        "seuil_min": Decimal("0.00"),
        "seuil_max": Decimal("40.00"),
        "ordre": 1,
        "roles_destinataires": ["DG", "DO", "CP", "CT"],
    },
)


def ensemencer_categories_alertes(apps, schema_editor):
    ModeleCategorieAlerte = apps.get_model("projets", "ModeleCategorieAlerte")
    CategorieAlerte = apps.get_model("projets", "CategorieAlerte")
    Entreprise = apps.get_model("entreprises", "Entreprise")

    for cat in CATEGORIES_DEFAUT:
        ModeleCategorieAlerte.objects.get_or_create(
            type_alerte=cat["type_alerte"],
            code=cat["code"],
            supprime_le__isnull=True,
            defaults={
                "libelle": cat["libelle"],
                "couleur": cat["couleur"],
                "seuil_min": cat["seuil_min"],
                "seuil_max": cat["seuil_max"],
                "ordre": cat["ordre"],
                "est_actif": True,
                "roles_destinataires": list(cat["roles_destinataires"]),
            },
        )

    for entreprise_id in Entreprise.objects.values_list("id", flat=True):
        for type_alerte in ("RETARD", "JALON", "SANTE"):
            deja_present = CategorieAlerte.objects.filter(
                entreprise_id=entreprise_id,
                projet__isnull=True,
                type_alerte=type_alerte,
                supprime_le__isnull=True,
            ).exists()
            if deja_present:
                continue
            for cat in CATEGORIES_DEFAUT:
                if cat["type_alerte"] != type_alerte:
                    continue
                CategorieAlerte.objects.create(
                    entreprise_id=entreprise_id,
                    projet=None,
                    type_alerte=cat["type_alerte"],
                    code=cat["code"],
                    libelle=cat["libelle"],
                    couleur=cat["couleur"],
                    seuil_min=cat["seuil_min"],
                    seuil_max=cat["seuil_max"],
                    ordre=cat["ordre"],
                    est_actif=True,
                    roles_destinataires=list(cat["roles_destinataires"]),
                )


class Migration(migrations.Migration):

    dependencies = [
        ("entreprises", "0003_entreprise_site_web"),
        ("projets", "0018_alter_alerteretard_niveau_categoriealerte_and_more"),
    ]

    operations = [
        migrations.RunPython(ensemencer_categories_alertes, migrations.RunPython.noop),
    ]
