"""Ajoute la permission `projets.gerer_rotation_taches` et l'attribue par défaut à DG et CP."""

from django.db import migrations

CODE_PERMISSION = "projets.gerer_rotation_taches"
ROLES_DEFAUT = frozenset({"DG", "CP"})


def ajouter_permission_rotation_taches(apps, schema_editor):
    from apps.core.contexte import contexte_entreprise
    from apps.core.enums import MODULES_DETAILS, ModuleChoix
    from apps.core.registre_permissions import REGISTRE

    CatalogueModule = apps.get_model("catalogue", "CatalogueModule")
    CataloguePermission = apps.get_model("catalogue", "CataloguePermission")
    ModeleRole = apps.get_model("catalogue", "ModeleRole")
    Entreprise = apps.get_model("entreprises", "Entreprise")
    Role = apps.get_model("accounts", "Role")
    RoleModulePermission = apps.get_model("accounts", "RoleModulePermission")

    def_perm = REGISTRE[CODE_PERMISSION]
    details_projets = MODULES_DETAILS.get(ModuleChoix.PROJETS, {})
    mod_projets, _ = CatalogueModule.objects.get_or_create(
        code=ModuleChoix.PROJETS,
        defaults={
            "libelle": dict(ModuleChoix.choices).get(ModuleChoix.PROJETS, "Projets & Chantiers"),
            "description": details_projets.get("description", ""),
            "ordre": details_projets.get("ordre", 1),
            "icone": details_projets.get("icone", "folder"),
            "est_actif": True,
        },
    )

    perm = CataloguePermission.objects.filter(
        code=CODE_PERMISSION, supprime_le__isnull=True
    ).first()
    if perm is None:
        perm = CataloguePermission.objects.create(
            code=CODE_PERMISSION,
            libelle=def_perm.libelle,
            description=def_perm.libelle,
            ordre=def_perm.rang,
            est_actif=True,
            reservee_administration=def_perm.reservee_administration,
        )
        perm.modules.set([mod_projets])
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
        if not perm.modules.filter(id=mod_projets.id).exists():
            perm.modules.add(mod_projets)

    # Aligne aussi les gabarits souverains DG et CP si `permissions_defaut` est renseigné.
    for modele in ModeleRole.objects.filter(supprime_le__isnull=True):
        if (modele.code or "").strip().upper() not in ROLES_DEFAUT:
            continue
        actuelles = list(modele.permissions_defaut or [])
        if actuelles and CODE_PERMISSION not in actuelles:
            actuelles.append(CODE_PERMISSION)
            modele.permissions_defaut = actuelles
            modele.save(update_fields=["permissions_defaut"])

    for entreprise in Entreprise.objects.all():
        with contexte_entreprise(entreprise):
            roles_systeme = Role._base_manager.filter(
                entreprise=entreprise,
                est_systeme=True,
                supprime_le__isnull=True,
            )
            for role in roles_systeme:
                if (role.code or "").strip().upper() not in ROLES_DEFAUT:
                    continue
                rmp, _ = RoleModulePermission._base_manager.get_or_create(
                    entreprise=entreprise,
                    role=role,
                    module_catalogue=mod_projets,
                    supprime_le__isnull=True,
                )
                rmp.permissions_catalogue.add(perm)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0010_cc_multi_perimetres_exclusifs"),
        ("catalogue", "0008_modelerole_permissions_defaut"),
        ("entreprises", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(ajouter_permission_rotation_taches, migrations.RunPython.noop),
    ]
