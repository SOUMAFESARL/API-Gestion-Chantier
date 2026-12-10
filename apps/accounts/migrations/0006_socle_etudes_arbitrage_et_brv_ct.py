"""Propage le module Études, l'arbitrage de conflits d'équipes et retire brv_valider_cp au CT."""

from django.db import migrations


def appliquer_droits_socle(apps, schema_editor):
    from apps.accounts.services.roles import PERMISSIONS_DEFAUT_ROLES
    from apps.core.contexte import contexte_entreprise
    from apps.core.enums import ModuleChoix

    CatalogueModule = apps.get_model("catalogue", "CatalogueModule")
    CataloguePermission = apps.get_model("catalogue", "CataloguePermission")
    Entreprise = apps.get_model("entreprises", "Entreprise")
    Role = apps.get_model("accounts", "Role")
    RoleModulePermission = apps.get_model("accounts", "RoleModulePermission")

    mod_etudes = CatalogueModule.objects.filter(
        code=ModuleChoix.ETUDES, supprime_le__isnull=True
    ).first()
    mod_chantier = CatalogueModule.objects.filter(
        code=ModuleChoix.CHANTIER, supprime_le__isnull=True
    ).first()
    mod_stock = CatalogueModule.objects.filter(
        code=ModuleChoix.STOCK, supprime_le__isnull=True
    ).first()

    perms_map = {
        p.code: p
        for p in CataloguePermission.objects.filter(
            est_actif=True, supprime_le__isnull=True
        )
    }
    perm_arbitrage = perms_map.get("chantier.arbitrer_conflits_equipes")
    perm_brv_cp = perms_map.get("stock.brv_valider_cp")

    for entreprise in Entreprise.objects.all():
        with contexte_entreprise(entreprise):
            roles_systeme = Role._base_manager.filter(
                entreprise=entreprise,
                est_systeme=True,
                supprime_le__isnull=True,
            )
            for role in roles_systeme:
                r_code = (role.code or "").strip().upper()

                if mod_etudes is not None:
                    codes_etudes = PERMISSIONS_DEFAUT_ROLES.get(r_code, {}).get("etudes", ())
                    if r_code == "DG":
                        codes_etudes = tuple(
                            c for c in perms_map if c.startswith("etudes.")
                        )
                    rmp_etudes, cree = RoleModulePermission._base_manager.get_or_create(
                        entreprise=entreprise,
                        role=role,
                        module_catalogue=mod_etudes,
                        supprime_le__isnull=True,
                    )
                    if cree and codes_etudes:
                        rmp_etudes.permissions_catalogue.set(
                            [perms_map[c] for c in codes_etudes if c in perms_map]
                        )

                if (
                    mod_chantier is not None
                    and perm_arbitrage is not None
                    and r_code in {"DG", "CP"}
                ):
                    rmp_chantier, _ = RoleModulePermission._base_manager.get_or_create(
                        entreprise=entreprise,
                        role=role,
                        module_catalogue=mod_chantier,
                        supprime_le__isnull=True,
                    )
                    rmp_chantier.permissions_catalogue.add(perm_arbitrage)

                if mod_stock is not None and perm_brv_cp is not None and r_code == "CT":
                    rmp_stock = RoleModulePermission._base_manager.filter(
                        entreprise=entreprise,
                        role=role,
                        module_catalogue=mod_stock,
                        supprime_le__isnull=True,
                    ).first()
                    if rmp_stock is not None:
                        rmp_stock.permissions_catalogue.remove(perm_brv_cp)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_ajouter_permissions_ged_pv"),
        ("catalogue", "0005_alter_referentielplateforme_categorie"),
        ("entreprises", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(appliquer_droits_socle, migrations.RunPython.noop),
    ]
