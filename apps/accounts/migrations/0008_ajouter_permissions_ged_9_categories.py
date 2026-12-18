"""Ajoute les permissions GED des catégories Études & Visas et Qualité & HSE aux rôles système."""

from django.db import migrations

CODES_NOUVELLES_CATEGORIES = (
    "ged.voir_etudes_visas",
    "ged.deposer_etudes_visas",
    "ged.supprimer_etudes_visas",
    "ged.voir_qualite_hse",
    "ged.deposer_qualite_hse",
    "ged.supprimer_qualite_hse",
)


def ajouter_permissions_ged_etudes_hse(apps, schema_editor):
    from apps.accounts.services.roles import PERMISSIONS_DEFAUT_ROLES
    from apps.core.contexte import contexte_entreprise
    from apps.core.enums import MODULES_DETAILS, ModuleChoix
    from apps.core.registre_permissions import REGISTRE

    CatalogueModule = apps.get_model("catalogue", "CatalogueModule")
    CataloguePermission = apps.get_model("catalogue", "CataloguePermission")
    Entreprise = apps.get_model("entreprises", "Entreprise")
    Role = apps.get_model("accounts", "Role")
    RoleModulePermission = apps.get_model("accounts", "RoleModulePermission")

    details_ged = MODULES_DETAILS.get(ModuleChoix.GED, {})
    mod_ged, _ = CatalogueModule.objects.get_or_create(
        code=ModuleChoix.GED,
        defaults={
            "libelle": dict(ModuleChoix.choices).get(ModuleChoix.GED, "Gestion documentaire"),
            "description": details_ged.get("description", ""),
            "ordre": details_ged.get("ordre", 6),
            "icone": details_ged.get("icone", "folder"),
            "est_actif": True,
        },
    )

    perms_map = {}
    for code, def_perm in REGISTRE.items():
        if def_perm.module != ModuleChoix.GED:
            continue
        perm = CataloguePermission.objects.filter(code=code, supprime_le__isnull=True).first()
        if perm is None:
            perm = CataloguePermission.objects.create(
                code=code,
                libelle=def_perm.libelle,
                description=def_perm.libelle,
                ordre=def_perm.rang,
                est_actif=True,
                reservee_administration=def_perm.reservee_administration,
            )
            perm.modules.set([mod_ged])
        else:
            champs = []
            if perm.libelle != def_perm.libelle:
                perm.libelle = def_perm.libelle
                champs.append("libelle")
            if perm.ordre != def_perm.rang:
                perm.ordre = def_perm.rang
                champs.append("ordre")
            if not perm.est_actif:
                perm.est_actif = True
                champs.append("est_actif")
            if champs:
                perm.save(update_fields=champs)
            if not perm.modules.filter(id=mod_ged.id).exists():
                perm.modules.add(mod_ged)
        perms_map[code] = perm

    for entreprise in Entreprise.objects.all():
        with contexte_entreprise(entreprise):
            roles_systeme = Role.objects.filter(
                entreprise=entreprise,
                est_systeme=True,
                supprime_le__isnull=True,
            )
            for role in roles_systeme:
                r_code = (role.code or "").strip().upper()
                if r_code == "DG":
                    codes_role = CODES_NOUVELLES_CATEGORIES
                else:
                    codes_ged = PERMISSIONS_DEFAUT_ROLES.get(r_code, {}).get("ged", ())
                    codes_role = tuple(c for c in CODES_NOUVELLES_CATEGORIES if c in codes_ged)

                if not codes_role:
                    continue

                rmp, _ = RoleModulePermission.objects.get_or_create(
                    entreprise=entreprise,
                    role=role,
                    module_catalogue=mod_ged,
                    supprime_le__isnull=True,
                )
                perms_a_ajouter = [perms_map[c] for c in codes_role if c in perms_map]
                if perms_a_ajouter:
                    rmp.permissions_catalogue.add(*perms_a_ajouter)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0007_renommer_role_moa"),
        ("catalogue", "0001_initial"),
        ("entreprises", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(ajouter_permissions_ged_etudes_hse, migrations.RunPython.noop),
    ]
