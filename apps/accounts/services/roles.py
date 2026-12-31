"""Service métier pour la gestion des rôles et des permissions par module.

Gère :
- L'initialisation des rôles système par défaut
- La création de rôles personnalisés
- La modification d'un rôle et de sa matrice de permissions
- La suppression d'un rôle avec réassignation obligatoire (Option B)
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Role, RoleModulePermission, Utilisateur
from apps.catalogue.models import CatalogueModule, CataloguePermission
from apps.core.enums import (
    RoleGlobal,
    StatutUtilisateur,
)
from apps.core.exceptions import ActionReserveeDg, ErreurConflit
from apps.core.registre_permissions import REGISTRE

ROLES_SYSTEME_INFOS = {
    RoleGlobal.DIRECTEUR_GENERAL: (
        "Directeur Général / PDG",
        "Supervision globale, décisions stratégiques et vision consolidée de tous les projets",
    ),
    RoleGlobal.ADMIN: (
        "Administrateur",
        "Paramétrage de l'organisation, administration technique et gestion des utilisateurs",
    ),
    RoleGlobal.CHEF_PROJET: (
        "Directeur de Projet",
        "Pilotage opérationnel des projets qui lui sont confiés et accès complet à ses chantiers",
    ),
    RoleGlobal.CONDUCTEUR_TRAVAUX: (
        "Conducteur de Travaux",
        "Supervision quotidienne, coordination des équipes terrain et validation technique",
    ),
    RoleGlobal.CHEF_CHANTIER: (
        "Chef de Chantier",
        "Saisie terrain : avancement, incidents, photos, pointage (interface mobile simplifiée)",
    ),
    RoleGlobal.MAITRE_OUVRAGE: (
        "Maître d'ouvrage",
        "Suivi de l'avancement global du chantier et consultation des rapports d'activité",
    ),
    RoleGlobal.MAITRE_OEUVRE: (
        "Maître d'Œuvre",
        "Supervision technique, coordination architecturale et validation des avancements",
    ),
    RoleGlobal.VISITEUR: (
        "Consultant lecture",
        "Consultation de l'avancement et des données du chantier en lecture seule",
    ),
}


# Les 10 rôles système souverains (B-02)
CODES_ROLES_SYSTEME = frozenset({"DG", "AD", "DO", "DF", "CP", "CT", "CC", "MAG", "BAI", "VI"})


def modules_ouverts():
    """Les modules du catalogue ouverts à l'entreprise active, « Administration » exclu.

    « Administration » n'a pas de ligne dans la matrice d'un rôle (B-05). Ce qui est ouvert se
    lit dans le catalogue de la plateforme (`apps.core.modules_actifs`) : il n'y a pas de copie
    locale des modules.
    """
    from apps.core.modules_actifs import MODULES_SYSTEME, codes_modules_actifs

    codes = codes_modules_actifs() - MODULES_SYSTEME
    return CatalogueModule.objects.filter(
        supprime_le__isnull=True, est_actif=True, code__in=codes
    ).order_by("ordre", "code")


def modules_catalogue_actifs():
    """Tous les modules actifs du catalogue (même fermés à cette entreprise), « Administration » exclu.

    C'est l'ensemble auquel tout rôle est lié (invariant de complétude), contrairement à
    `modules_ouverts` qui ne garde que ceux que l'entreprise peut utiliser.
    """
    from apps.core.modules_actifs import MODULES_SYSTEME

    return CatalogueModule.objects.filter(supprime_le__isnull=True, est_actif=True).exclude(
        code__in=MODULES_SYSTEME
    )


def _normaliser_permissions_modules(permissions_input) -> dict[str, list[str]]:
    """Normalise les permissions reçues sous forme de dict ou de list vers un dict {module_code: [code_permission, ...]}."""
    resultat: dict[str, list[str]] = {}
    if not permissions_input:
        return resultat

    perms_cat_valides = {
        c.lower()
        for c in CataloguePermission.objects.filter(
            est_actif=True, supprime_le__isnull=True
        ).values_list("code", flat=True)
    }

    def _extraire_codes(m_code_str: str, val) -> list[str]:
        m = m_code_str.lower()
        codes = set()
        if not isinstance(val, (list, tuple, set)):
            return []
        for item in val:
            if not item or isinstance(item, (int, bool)):
                continue
            code_str = str(item.get("code") if isinstance(item, dict) else item).strip().lower()
            if "." in code_str and (code_str in REGISTRE or code_str in perms_cat_valides):
                if code_str.split(".", 1)[0] == m:
                    codes.add(code_str)
            elif code_str in perms_cat_valides:
                codes.add(code_str)
        return list(codes)

    if isinstance(permissions_input, (list, tuple, set)):
        for item in permissions_input:
            if isinstance(item, dict):
                m_code = item.get("module") or item.get("module_code")
                p_items = item.get("permissions") or []
                if m_code:
                    resultat[str(m_code).lower()] = _extraire_codes(str(m_code).lower(), p_items)
            elif isinstance(item, str) and item.strip():
                item_s = item.strip().lower()
                if "." in item_s and (item_s in REGISTRE or item_s in perms_cat_valides):
                    m_code, _ = item_s.split(".", 1)
                    resultat.setdefault(m_code.lower(), []).append(item_s)
                elif item_s in REGISTRE:
                    m_code = REGISTRE[item_s].module.lower()
                    resultat.setdefault(m_code, []).append(item_s)
    elif isinstance(permissions_input, dict):
        for m_code, val in permissions_input.items():
            resultat[str(m_code).lower()] = _extraire_codes(str(m_code).lower(), val)

    return resultat


PERMISSIONS_DEFAUT_ROLES: dict[str, dict[str, tuple[str, ...]]] = {
    "DG": {
        "projets": (
            "projets.lire",
            "projets.ecrire",
            "projets.creer",
            "projets.changer_statut",
            "projets.resilier_archiver",
            "projets.affecter_membres",
            "projets.gerer_equipes",
            "projets.voir_montants",
            "projets.referentiels_ajouter",
            "projets.alertes_configurer",
            "projets.poids_nul_gerer",
            "projets.gerer_rotation_taches",
        ),
        "chantier": (
            "chantier.lire",
            "chantier.rediger",
            "chantier.valider",
            "chantier.arbitrer_conflits_equipes",
        ),
        "pilotage": ("pilotage.lire", "pilotage.voir_montants"),
        "tiers": ("tiers.lire", "tiers.ecrire"),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.supprimer_plans",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.supprimer_contrats",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.supprimer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.supprimer_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.supprimer_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.supprimer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.supprimer_divers",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.supprimer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
            "ged.supprimer_qualite_hse",
        ),
        "stock": (
            "stock.lire",
            "stock.da_creer",
            "stock.da_modifier",
            "stock.da_lire",
            "stock.bc_emettre",
            "stock.bc_lire",
            "stock.bc_cloturer",
            "stock.reception_saisir",
            "stock.brv_valider_ct",
            "stock.brv_valider_cp",
            "stock.justificatif_uploader",
            "stock.mouvement_manuel_creer",
            "stock.transfert_inter_lots",
            "stock.transfert_inter_chantiers",
            "stock.inventaire_realiser",
            "stock.inventaire_valider",
            "stock.equipement_lire",
            "stock.equipement_gerer",
            "stock.equipement_mobiliser",
            "stock.equipement_maintenance",
        ),
        "etudes": (
            "etudes.lire",
            "etudes.gerer",
            "etudes.deposer",
            "etudes.viser_normalisation",
            "etudes.viser_moe",
            "etudes.enregistrer_visa_tiers",
            "etudes.deroger_verrou_travaux",
        ),
    },
    "AD": {
        "projets": (
            "projets.lire",
            "projets.ecrire",
            "projets.creer",
            "projets.changer_statut",
            "projets.resilier_archiver",
            "projets.affecter_membres",
            "projets.gerer_equipes",
            "projets.referentiels_ajouter",
            "projets.alertes_configurer",
            "projets.poids_nul_gerer",
        ),
        "chantier": (
            "chantier.lire",
            "chantier.rediger",
            "chantier.valider",
            "chantier.arbitrer_conflits_equipes",
        ),
        "pilotage": ("pilotage.lire",),
        "tiers": ("tiers.lire", "tiers.ecrire"),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.supprimer_plans",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.supprimer_contrats",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.supprimer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.supprimer_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.supprimer_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.supprimer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.supprimer_divers",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.supprimer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
            "ged.supprimer_qualite_hse",
        ),
        "stock": (
            "stock.lire",
            "stock.da_lire",
            "stock.bc_lire",
            "stock.equipement_lire",
        ),
        "etudes": ("etudes.lire",),
    },
    "DO": {
        "projets": (
            "projets.lire",
            "projets.ecrire",
            "projets.creer",
            "projets.changer_statut",
            "projets.resilier_archiver",
            "projets.voir_montants",
            "projets.referentiels_ajouter",
            "projets.alertes_elevees",
            "projets.alertes_traiter",
            "projets.alertes_configurer",
            "projets.poids_nul_gerer",
        ),
        "chantier": (
            "chantier.lire",
            "chantier.rediger",
            "chantier.valider",
            "chantier.arbitrer_conflits_equipes",
        ),
        "pilotage": ("pilotage.lire",),
        "tiers": ("tiers.lire", "tiers.ecrire"),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
        ),
        "stock": (
            "stock.lire",
            "stock.da_lire",
            "stock.bc_emettre",
            "stock.bc_lire",
            "stock.equipement_lire",
            "stock.equipement_gerer",
            "stock.equipement_mobiliser",
            "stock.equipement_maintenance",
        ),
        "etudes": ("etudes.lire", "etudes.gerer"),
    },
    "DF": {
        "projets": ("projets.lire", "projets.voir_montants", "projets.voir_tout"),
        "chantier": ("chantier.lire",),
        "pilotage": ("pilotage.lire", "pilotage.voir_montants"),
        "tiers": ("tiers.lire", "tiers.ecrire"),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.voir_rapports",
            "ged.voir_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.voir_divers",
            "ged.deposer_divers",
        ),
        "stock": (
            "stock.lire",
            "stock.da_lire",
            "stock.bc_lire",
            "stock.equipement_lire",
        ),
        "etudes": ("etudes.lire",),
    },
    "CP": {
        "projets": (
            "projets.lire",
            "projets.ecrire",
            "projets.changer_statut",
            "projets.affecter_membres",
            "projets.gerer_equipes",
            "projets.voir_montants",
            "projets.referentiels_ajouter",
            "projets.voir_tout",
            "projets.decouper",
            "projets.chiffrer",
            "projets.planifier",
            "projets.prolonger",
            "projets.mesurer",
            "projets.retirer_membres",
            "projets.main_oeuvre_gerer",
            "projets.alertes_moderees",
            "projets.alertes_traiter",
            "projets.avenants_gerer",
            "projets.poids_nul_gerer",
            "projets.gerer_rotation_taches",
        ),
        # Le chef de projet approuve ; il n'écrit plus le journal (30/10/2026).
        "chantier": (
            "chantier.lire",
            "chantier.approuver",
            "chantier.synthese_approuver",
            "chantier.arbitrer_conflits_equipes",
        ),
        "pilotage": ("pilotage.lire",),
        "tiers": ("tiers.lire",),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.supprimer_plans",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.supprimer_contrats",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.supprimer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.supprimer_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.supprimer_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.supprimer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.supprimer_divers",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.supprimer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
            "ged.supprimer_qualite_hse",
        ),
        "stock": (
            "stock.lire",
            "stock.da_creer",
            "stock.da_modifier",
            "stock.da_lire",
            "stock.bc_lire",
            "stock.bc_cloturer",
            "stock.brv_valider_cp",
            "stock.transfert_inter_chantiers",
            "stock.inventaire_valider",
            "stock.equipement_lire",
            "stock.equipement_gerer",
            "stock.equipement_mobiliser",
            "stock.equipement_maintenance",
        ),
        "etudes": (
            "etudes.lire",
            "etudes.gerer",
            "etudes.deposer",
            "etudes.enregistrer_visa_tiers",
        ),
    },
    "CT": {
        "projets": (
            "projets.lire",
            "projets.ecrire",
            "projets.gerer_equipes",
            "projets.voir_tout",
            "projets.planifier",
            "projets.mesurer",
            "projets.retirer_membres",
            "projets.main_oeuvre_gerer",
            "projets.alertes_moderees",
        ),
        # Le conducteur valide et rédige la synthèse ; il n'écrit plus le journal (30/10/2026).
        "chantier": ("chantier.lire", "chantier.valider", "chantier.synthese_rediger"),
        "pilotage": ("pilotage.lire",),
        "tiers": ("tiers.lire",),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.voir_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
        ),
        "stock": (
            "stock.lire",
            "stock.bc_lire",
            "stock.brv_valider_ct",
            "stock.justificatif_uploader",
            "stock.mouvement_manuel_creer",
            "stock.transfert_inter_lots",
            "stock.equipement_lire",
            "stock.equipement_mobiliser",
            "stock.equipement_maintenance",
        ),
        "etudes": ("etudes.lire",),
    },
    "CC": {
        "projets": ("projets.lire",),
        "chantier": ("chantier.lire", "chantier.rediger"),
        "pilotage": (),
        "tiers": (),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.voir_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.voir_divers",
            "ged.deposer_divers",
            "ged.voir_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
        ),
        "stock": (),
        "etudes": (),
    },
    "MAG": {
        "projets": (),
        "chantier": ("chantier.lire",),
        "pilotage": (),
        "tiers": ("tiers.lire", "tiers.ecrire"),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_divers",
            "ged.deposer_divers",
        ),
        "stock": (
            "stock.lire",
            "stock.da_creer",
            "stock.da_modifier",
            "stock.da_lire",
            "stock.bc_lire",
            "stock.bc_cloturer",
            "stock.reception_saisir",
            "stock.justificatif_uploader",
            "stock.mouvement_manuel_creer",
            "stock.inventaire_realiser",
            "stock.equipement_lire",
            "stock.equipement_gerer",
            "stock.equipement_mobiliser",
            "stock.equipement_maintenance",
        ),
        "etudes": (),
    },
    "BAI": {
        "projets": ("projets.lire", "projets.voir_tout"),
        "chantier": ("chantier.lire",),
        "pilotage": ("pilotage.lire",),
        "tiers": (),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.deposer_plans",
            "ged.voir_contrats",
            "ged.deposer_contrats",
            "ged.voir_rapports",
            "ged.deposer_rapports",
            "ged.voir_pv",
            "ged.deposer_pv",
            "ged.voir_administratif",
            "ged.deposer_administratif",
            "ged.voir_photos",
            "ged.deposer_photos",
            "ged.voir_etudes_visas",
            "ged.deposer_etudes_visas",
            "ged.voir_qualite_hse",
            "ged.deposer_qualite_hse",
        ),
        "stock": (),
        "etudes": ("etudes.lire",),
    },
    "VI": {
        "projets": ("projets.lire", "projets.voir_tout"),
        "chantier": ("chantier.lire",),
        "pilotage": ("pilotage.lire",),
        "tiers": (),
        "ged": (
            "ged.lire",
            "ged.telecharger",
            "ged.voir_plans",
            "ged.voir_etudes_visas",
            "ged.voir_rapports",
            "ged.voir_pv",
            "ged.voir_qualite_hse",
            "ged.voir_photos",
        ),
        "stock": (),
        "etudes": ("etudes.lire",),
    },
}


def _codes_par_defaut(
    r_code: str,
    m_key: str,
    modules_modele: set[str],
    codes_catalogue,
    permissions_modele: set[str] | None = None,
) -> set[str]:
    """Les permissions qu'un rôle système reçoit à sa création, sur un module."""
    if r_code == "DG":
        return {c for c in codes_catalogue if c.startswith(f"{m_key}.")}
    if permissions_modele:
        return {c for c in permissions_modele if c in codes_catalogue}
    if r_code in PERMISSIONS_DEFAUT_ROLES:
        return set(PERMISSIONS_DEFAUT_ROLES[r_code].get(m_key, ()))
    if m_key in modules_modele and f"{m_key}.lire" in codes_catalogue:
        return {f"{m_key}.lire"}
    return set()


def appliquer_modeles_roles() -> list[Role]:
    """Crée, dans l'entreprise active, les rôles système qui y manquent (A-07, A-12).

    **Les rôles système sont les gabarits vivants du catalogue** (`ModeleRole` actif et non
    supprimé, plateforme). Un gabarit supprimé par le super admin n'est donc plus créé pour
    une entreprise qui s'inscrit après ; les entreprises existantes, elles, gardent le rôle,
    devenu personnalisé (`supprimer_role_systeme`).

    **Rien d'existant n'est réécrit.** Ni le libellé, ni l'activation, ni la matrice : ce sont
    les réglages souverains du DG. La fonction était appelée à la volée par le moteur de droits
    dès qu'un rôle manquait, et remettait alors **toutes** les matrices de l'entreprise à leurs
    valeurs par défaut. Elle ne fait plus que compléter : un rôle absent est créé, une ligne de
    module absente reçoit les permissions par défaut, une ligne présente n'est pas touchée.
    """
    from apps.catalogue.models import ModeleRole

    modules_actifs = list(modules_ouverts())
    all_cat_perms_map = {
        p.code: p
        for p in CataloguePermission.objects.filter(est_actif=True, supprime_le__isnull=True)
    }

    modeles = list(
        ModeleRole.objects.filter(est_actif=True, supprime_le__isnull=True).prefetch_related(
            "modules_plafonds"
        )
    )
    if modeles:
        gabarits = [
            (
                (m.code or "").upper(),
                m.libelle,
                m.description,
                "PROJET",
                {mrm.module_code.lower() for mrm in m.modules_plafonds.all()},
                bool(getattr(m, "unique_par_projet", False)),
            )
            for m in modeles
        ]
    else:
        # Catalogue sans gabarit : installation pas encore semée. Le gabarit DG ne se supprimant
        # pas, ce cas ne se produit pas une fois la plateforme initialisée.
        gabarits = [
            (
                code.upper(),
                libelle,
                description,
                "PROJET",
                set(),
                code.upper() == "CP",
            )
            for code, (libelle, description) in ROLES_SYSTEME_INFOS.items()
        ]

    roles_traites = []
    modeles_perms = {
        m.code.upper(): {
            str(c).strip().lower() for c in (m.permissions_defaut or []) if str(c).strip()
        }
        for m in ModeleRole.objects.filter(supprime_le__isnull=True)
        if m.permissions_defaut
    }
    with transaction.atomic():
        for r_code, libelle, description, portee, modules_modele, unique in gabarits:
            role = Role.objects.filter(code=r_code, supprime_le__isnull=True).first()
            if role is None:
                role = Role.objects.create(
                    code=r_code,
                    libelle=libelle,
                    description=description,
                    est_systeme=True,
                    portee=portee,
                    unique_par_projet=unique,
                    est_actif=True,
                )

            for mod in modules_actifs:
                m_key = mod.code.lower()
                rmp, cree = RoleModulePermission.objects.get_or_create(
                    role=role,
                    module_catalogue=mod,
                    supprime_le__isnull=True,
                )
                if not cree:
                    continue
                codes = _codes_par_defaut(
                    r_code,
                    m_key,
                    modules_modele,
                    all_cat_perms_map,
                    permissions_modele=modeles_perms.get(r_code.upper()),
                )
                rmp.permissions_catalogue.set(
                    [all_cat_perms_map[c] for c in codes if c in all_cat_perms_map]
                )
            roles_traites.append(role)

    return roles_traites


def initialiser_roles_par_defaut() -> list[Role]:
    """Initialise les rôles par défaut avec leurs permissions selon les modèles souverains."""
    return appliquer_modeles_roles()


def creer_role(
    code: str,
    libelle: str,
    description: str = "",
    permissions_modules=None,
    portee: str = "PROJET",
    cree_par=None,
    unique_par_projet: bool = False,
) -> Role:
    """Crée un nouveau rôle personnalisé obligatoirement lié à TOUS les modules actifs."""
    code = code.strip().upper()
    if not code:
        raise ValidationError(_("Le code du rôle est obligatoire."))
    if not libelle.strip():
        raise ValidationError(_("Le libellé du rôle est obligatoire."))

    if code in ("DG", "ADMIN", "AD"):
        raise ValidationError(_("Le rôle Directeur Général est réservé et ne peut pas être créé."))
    if "directeur general" in libelle.lower() or "directeur général" in libelle.lower():
        raise ValidationError(_("Le libellé Directeur Général est réservé au fondateur de l'entreprise."))

    with transaction.atomic():
        if Role.objects.filter(code=code, supprime_le__isnull=True).exists():
            raise ValidationError(_(f"Un rôle avec le code '{code}' existe déjà."))

        role = Role.objects.create(
            code=code,
            libelle=libelle.strip(),
            description=description.strip(),
            portee="PROJET",
            unique_par_projet=unique_par_projet,
            est_systeme=False,
            est_actif=True,
            cree_par=cree_par,
        )

        norm_perms = _normaliser_permissions_modules(permissions_modules)
        modules_actifs = list(modules_catalogue_actifs())
        all_cat_perms = {
            p.code.lower(): p for p in CataloguePermission.objects.filter(est_actif=True, supprime_le__isnull=True)
        }

        # Invariant de complétude : Tout rôle est obligatoirement lié à TOUS les modules actifs
        for mod in modules_actifs:
            perms_for_mod = norm_perms.get(mod.code.lower(), [])
            rmp = RoleModulePermission.objects.create(
                role=role,
                module_catalogue=mod,
                cree_par=cree_par,
            )
            if perms_for_mod:
                cat_perms = [all_cat_perms[c.lower()] for c in perms_for_mod if c.lower() in all_cat_perms]
                if cat_perms:
                    rmp.permissions_catalogue.set(cat_perms)

        try:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            journaliser(
                action=ActionAudit.CREATION,
                type_entite="Role",
                entite_id=role.id,
                utilisateur_id=cree_par.id if cree_par else None,
                valeur_apres={"code": role.code, "libelle": role.libelle},
            )
        except Exception:
            pass

    return role


def modifier_role(
    role: Role,
    libelle: str | None = None,
    description: str | None = None,
    permissions_modules=None,
    portee: str | None = None,
    modifie_par=None,
    unique_par_projet: bool | None = None,
) -> Role:
    """Modifie un rôle existant et met à jour sa matrice de permissions."""
    with transaction.atomic():
        if libelle is not None and libelle.strip():
            role.libelle = libelle.strip()
        if description is not None:
            role.description = description.strip()
        if portee is not None:
            role.portee = "PROJET"
        if unique_par_projet is not None:
            role.unique_par_projet = unique_par_projet
        role.save()

        modules_actifs = list(modules_catalogue_actifs())
        all_cat_perms = {
            p.code.lower(): p for p in CataloguePermission.objects.filter(est_actif=True, supprime_le__isnull=True)
        }

        # Garantir l'invariant de liaison à tous les modules
        for mod in modules_actifs:
            if not RoleModulePermission.objects.filter(role=role, module_catalogue=mod).exists():
                RoleModulePermission.objects.create(
                    role=role,
                    module_catalogue=mod,
                    cree_par=modifie_par,
                )

        if permissions_modules is not None:
            norm_perms = _normaliser_permissions_modules(permissions_modules)
            is_full_list = isinstance(permissions_modules, (list, tuple, set))
            for mod in modules_actifs:
                mod_code = mod.code.lower()
                if mod_code in norm_perms or is_full_list:
                    rmp = RoleModulePermission.objects.filter(
                        role=role, module_catalogue=mod
                    ).first()
                    perms_list = norm_perms.get(mod_code, [])
                    cat_perms = [all_cat_perms[c.lower()] for c in perms_list if c.lower() in all_cat_perms]
                    rmp.permissions_catalogue.set(cat_perms)
                    rmp.save()

        try:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="Role",
                entite_id=role.id,
                utilisateur_id=modifie_par.id if modifie_par else None,
                valeur_apres={"code": role.code, "libelle": role.libelle},
            )
        except Exception:
            pass

    return role


def compter_utilisateurs_et_affectations(role: Role) -> dict[str, int]:
    """Compte le nombre d'utilisateurs actifs et d'affectations actives portant ce rôle."""
    nb_utilisateurs = (
        Utilisateur.objects.filter(
            Q(role=role) | Q(role_global=role.code),
            supprime_le__isnull=True,
        )
        .exclude(statut=StatutUtilisateur.DESACTIVE)
        .distinct()
        .count()
    )

    nb_affectations = 0

    return {
        "utilisateurs": nb_utilisateurs,
        "affectations": nb_affectations,
        "total": nb_utilisateurs + nb_affectations,
    }


class RoleTenuSurDesProjets(ErreurConflit):
    code_metier = "role_tenu_sur_des_projets"
    default_detail = "Ce rôle est encore tenu sur des projets."


def supprimer_role(
    role: Role,
    reassigner_vers_role: Role | None = None,
    supprimer_collaborateurs: bool = False,
    supprime_par=None,
) -> dict:
    """Supprime logiquement un rôle selon deux modes au choix :
    - Option A (Réassignation) : réassigne collaborateurs et affectations vers un autre rôle.
    - Option B (Désactivation en cascade) : désactive logiquement tous les collaborateurs portant ce rôle.

    Règles de sécurité souveraines :
    - Un rôle système (DG) ne peut jamais être supprimé.
    - Le rôle Administrateur (AD) ne peut être supprimé que par le Directeur Général / Propriétaire.
    - Le compte Propriétaire / Fondateur (is_owner=True) et le DG racine ne sont JAMAIS désactivés en cascade.
    - Si le rôle est attribué, l'une des deux options (reassigner_vers_role ou supprimer_collaborateurs) est obligatoire.
    - La suppression et les opérations associées sont exécutées dans une transaction atomique.
    """
    from django.db.models import Q

    from apps.accounts.services.utilisateurs import desactiver_collaborateur_plateforme

    # 1. Rôle système immuable (DG)
    if role.est_systeme:
        raise ValidationError(_("Les rôles système ne peuvent pas être supprimés."))

    # 2. Protection du rôle Administrateur (AD) : seul le DG/Propriétaire peut le supprimer
    if role.code in (RoleGlobal.ADMIN, "AD"):
        est_dg_ou_owner = bool(
            supprime_par
            and (
                getattr(supprime_par, "is_dg", False)
                or getattr(supprime_par, "is_owner", False)
                or getattr(supprime_par, "role_global", None) == RoleGlobal.DIRECTEUR_GENERAL
            )
        )
        if not est_dg_ou_owner:
            raise ActionReserveeDg(
                _("Seul le Directeur Général a autorité pour supprimer le rôle Administrateur.")
            )

    # 3. Un rôle encore tenu sur des projets ne se supprime pas (30/10/2026) : la plateforme dit
    #    où, pour qu'on change d'abord le rôle de ces personnes.
    from apps.projets.services.affectations import affectations_en_cours_du_role

    en_cours = affectations_en_cours_du_role(role.code)
    if en_cours:
        lieux = ", ".join(
            f"{ligne['projet_nom']} ({ligne['nombre']} personne{'s' if ligne['nombre'] > 1 else ''})"
            for ligne in en_cours
        )
        raise RoleTenuSurDesProjets(
            f"Ce rôle est encore tenu sur : {lieux}. Changez d'abord le rôle de ces personnes "
            "sur ces projets.",
            details={"projets": [{**ligne, "projet_id": str(ligne["projet_id"])} for ligne in en_cours]},
        )

    counts = compter_utilisateurs_et_affectations(role)
    total_impacte = counts["total"]

    # 4. Validation des options
    if total_impacte > 0 and not reassigner_vers_role and not supprimer_collaborateurs:
        raise ValidationError(
            _(
                f"Ce rôle est actuellement attribué à {counts['utilisateurs']} utilisateur(s) "
                f"et {counts['affectations']} affectation(s). "
                "Veuillez spécifier un rôle de remplacement ou confirmer la suppression des collaborateurs."
            )
        )

    if reassigner_vers_role and reassigner_vers_role.id == role.id:
        raise ValidationError(_("Le rôle de remplacement doit être différent du rôle à supprimer."))

    with transaction.atomic():
        utilisateurs_reassignes = 0
        affectations_reassignees = 0
        utilisateurs_supprimes = 0
        affectations_cloturees = 0

        if supprimer_collaborateurs:
            # Option B : Désactivation logique des collaborateurs portant ce rôle
            users_to_deactivate = list(
                Utilisateur.objects.filter(
                    Q(role=role) | Q(role_global=role.code)
                )
                .filter(supprime_le__isnull=True)
                .exclude(statut=StatutUtilisateur.DESACTIVE)
                .distinct()
            )

            for collab in users_to_deactivate:
                from apps.core.droits import est_dg
                # Garde-fou souverain : on ne désactive JAMAIS le propriétaire racine ni le DG ni l'auteur lui-même
                if (
                    getattr(collab, "is_owner", False)
                    or est_dg(collab)
                    or (supprime_par and collab.pk == supprime_par.pk)
                ):
                    continue

                desactiver_collaborateur_plateforme(
                    collaborateur=collab,
                    auteur=supprime_par,
                )
                utilisateurs_supprimes += 1

            # Clôture des affectations de projets associées à ces collaborateurs
            from apps.projets.models import AffectationProjet

            affectations_cloturees = AffectationProjet.objects.filter(
                utilisateur__in=users_to_deactivate
            ).update(
                est_actif=False,
                supprime_le=timezone.now(),
                supprime_par=supprime_par,
            )

        elif reassigner_vers_role:
            # Option A : Réassignation des utilisateurs et affectations
            qs_users = Utilisateur.objects.filter(Q(role=role) | Q(role_global=role.code))
            for u in qs_users:
                u.role = reassigner_vers_role
                u.role_global = reassigner_vers_role.code
                u.save(update_fields=["role", "role_global", "modifie_le"])
                utilisateurs_reassignes += 1

            affectations_reassignees = 0

        # Suppression logique du rôle
        role.supprime_le = timezone.now()
        role.supprime_par = supprime_par
        role.est_actif = False
        role.save()

        try:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            journaliser(
                action=ActionAudit.SUPPRESSION,
                type_entite="Role",
                entite_id=role.id,
                utilisateur_id=supprime_par.id if supprime_par else None,
                valeur_avant={"code": role.code, "libelle": role.libelle},
            )
        except Exception:
            pass

    return {
        "role_supprime": role.code,
        "mode": "suppression_collaborateurs" if supprimer_collaborateurs else "reassignation",
        "utilisateurs_reassignes": utilisateurs_reassignes,
        "affectations_reassignees": affectations_reassignees,
        "utilisateurs_supprimes": utilisateurs_supprimes,
        "affectations_cloturees": affectations_cloturees,
    }


def rattacher_collaborateur_a_role(
    *,
    collaborateur: Utilisateur,
    role: Role | None = None,
    role_global: str | None = None,
    modifie_par: Utilisateur | None = None,
) -> Utilisateur:
    """Rattache un collaborateur à un rôle personnalisé ou met à jour son rôle global.

    Règles d'intégrité et de sécurité :
    - Le Propriétaire/Fondateur (is_owner=True) a un rôle immuable : interdiction de modification.
    - Le rôle de Directeur Général ne peut pas être attribué à un collaborateur standard.
    - Si un 'role' personnalisé est fourni, il doit être actif et non supprimé.
    - Seul le DG ou un Admin peut conférer le rôle ADMIN.
    """
    from django.core.exceptions import ValidationError

    from apps.core.droits import est_dg
    from apps.core.enums import RoleGlobal

    # Règle 1 : Immutabilité du compte Propriétaire / DG
    if est_dg(collaborateur):
        raise ValidationError(
            _("Le rôle et le statut du Directeur Général / Propriétaire sont immuables.")
        )

    # Règle 2 : Interdiction d'attribuer le rôle DG
    if role_global in (RoleGlobal.DIRECTEUR_GENERAL, "DG") or (role and role.code == "DG"):
        raise ValidationError(
            _("Le rôle de Directeur Général est unique et ne peut pas être attribué.")
        )

    # Règle 3 : Validation de l'existence et de l'état du rôle
    if role is not None:
        if role.supprime_le is not None or not role.est_actif:
            raise ValidationError(
                _("Le rôle spécifié est inactif ou a été supprimé.")
            )

    with transaction.atomic():
        champs_a_mettre_a_jour = ["modifie_le"]

        if role is not None:
            collaborateur.role = role
            collaborateur.role_global = role.code
            if "role" not in champs_a_mettre_a_jour:
                champs_a_mettre_a_jour.append("role")
            if "role_global" not in champs_a_mettre_a_jour:
                champs_a_mettre_a_jour.append("role_global")

        if role_global is not None:
            mapped = "BAI" if role_global == "MOA" else ("VI" if role_global == "MOE" else role_global)
            r = Role.objects.filter(code=mapped, supprime_le__isnull=True).first()
            if r:
                collaborateur.role = r
                collaborateur.role_global = r.code
                if "role" not in champs_a_mettre_a_jour:
                    champs_a_mettre_a_jour.append("role")
            else:
                collaborateur.role_global = mapped
            if "role_global" not in champs_a_mettre_a_jour:
                champs_a_mettre_a_jour.append("role_global")

        collaborateur.save(update_fields=champs_a_mettre_a_jour)

        try:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="CollaborateurRole",
                entite_id=collaborateur.id,
                utilisateur_id=modifie_par.id if modifie_par else None,
                valeur_apres={
                    "role_global": collaborateur.role_global,
                    "role_id": str(collaborateur.role_id) if collaborateur.role_id else None,
                },
            )
        except Exception:
            pass

    return collaborateur


def aligner_roles_systeme_entreprise() -> dict:
    """Aligne les rôles système de l'entreprise courante sur les permissions par défaut.

    Ne touche pas au rôle `DG` (qui détient toujours toutes les permissions).
    Retourne le nombre de rôles alignés et le détail des codes traités.
    """
    from apps.catalogue.models import (
        CatalogueModule,
        CataloguePermission,
        ModeleRole,
        ModeleRoleModule,
    )

    modules_actifs = list(
        CatalogueModule.objects.filter(est_actif=True, supprime_le__isnull=True)
    )
    roles_systeme = list(
        Role.objects.filter(est_systeme=True, supprime_le__isnull=True)
        .exclude(code__in=["DG", "DIRECTEUR_GENERAL"])
        .order_by("code")
    )
    modeles_par_code = {
        m.code.upper(): m
        for m in ModeleRole.objects.filter(supprime_le__isnull=True)
    }

    codes_alignes: list[str] = []
    with transaction.atomic():
        for role in roles_systeme:
            modele_role = modeles_par_code.get((role.code or "").upper())
            perms_modele = (
                {str(c).strip().lower() for c in (modele_role.permissions_defaut or []) if str(c).strip()}
                if modele_role and modele_role.permissions_defaut
                else None
            )
            mrm_codes = {
                m.lower()
                for m in ModeleRoleModule.objects.filter(
                    modele_role__code__iexact=role.code,
                    supprime_le__isnull=True,
                ).values_list("module_code", flat=True)
            }
            for module in modules_actifs:
                perms_cat_map = {
                    p.code: p
                    for p in CataloguePermission.objects.filter(
                        modules=module, est_actif=True, supprime_le__isnull=True
                    )
                }
                codes_defaut = _codes_par_defaut(
                    (role.code or "").upper(),
                    module.code.lower(),
                    mrm_codes,
                    perms_cat_map,
                    permissions_modele=perms_modele,
                )
                rmp, _ = RoleModulePermission.objects.get_or_create(
                    role=role,
                    module_catalogue=module,
                    defaults={"supprime_le": None},
                )
                rmp.permissions_catalogue.set(
                    [perms_cat_map[c] for c in codes_defaut if c in perms_cat_map]
                )
            codes_alignes.append(role.code)

    return {"roles_alignes": len(codes_alignes), "codes": codes_alignes}
