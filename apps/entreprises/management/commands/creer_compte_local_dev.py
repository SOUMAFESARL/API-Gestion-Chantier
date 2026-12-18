"""Crée ou réinitialise un vrai compte entreprise local (hors démo) avec abonnement Promoteur 1 an.

    python manage.py creer_compte_local_dev

**Développement uniquement** (`DEBUG=True` requis). À la différence de `demo` / `beta`,
cet espace représente une vraie entreprise cliente (« SOUMAFE BTP ») dotée du plan
maximal (`PROMOTEUR`) actif pour 365 jours, utilisable dans toutes les sessions locales
pour tester la plateforme avec l'ensemble des droits et quotas.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.contexte import contexte_entreprise
from apps.core.enums import RoleGlobal, StatutEntreprise, StatutUtilisateur
from apps.entreprises.models import Entreprise
from apps.entreprises.services.nettoyage import activer_ou_renouveler_abonnement

SLUG_LOCAL = "soumafe-btp"
EMAIL_DG_LOCAL = "dg@soumafe-btp.local"
MOT_DE_PASSE_LOCAL = "SoumafeLocal2026!"


class Command(BaseCommand):
    help = "Crée ou met à jour le compte entreprise local réel (plan PROMOTEUR actif 365 jours)."

    def add_arguments(self, parser):
        parser.add_argument("--email", default=EMAIL_DG_LOCAL)
        parser.add_argument("--motdepasse", default=MOT_DE_PASSE_LOCAL)
        parser.add_argument("--slug", default=SLUG_LOCAL)

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "Commande réservée au développement local (refusée quand DEBUG=False)."
            )

        from apps.billing.models import Plan

        if not Plan.objects.filter(code=Plan.Code.PROMOTEUR).exists():
            raise CommandError(
                "Le plan PROMOTEUR est absent. Lancez d'abord `python manage.py ensemencer_plateforme`."
            )

        slug = options["slug"].strip().lower()
        email = options["email"].strip().lower()
        mot_de_passe = options["motdepasse"]

        entreprise = Entreprise.objects.filter(slug=slug).first()
        if entreprise is None:
            entreprise = Entreprise.objects.create(
                slug=slug,
                raison_sociale="SOUMAFE BTP",
                nom_commercial="SOUMAFE BTP",
                pays="CI",
                ville="Abidjan",
                email_contact=email,
                statut=StatutEntreprise.ACTIF,
            )
            action_ent = "créée"
        else:
            entreprise.statut = StatutEntreprise.ACTIF
            entreprise.email_contact = email
            entreprise.save(update_fields=["statut", "email_contact"])
            action_ent = "existante (mise à jour)"

        with contexte_entreprise(entreprise):
            from apps.accounts.models import Utilisateur
            from apps.accounts.services.roles import initialiser_roles_par_defaut
            from apps.projets.services.reprogrammation import (
                initialiser_motifs_report_par_defaut,
            )

            initialiser_roles_par_defaut()
            initialiser_motifs_report_par_defaut()

            utilisateur = Utilisateur.objects.filter(email=email).first()
            if utilisateur is None:
                utilisateur = Utilisateur.objects.create_user(
                    email=email,
                    password=mot_de_passe,
                    nom="Zanfack",
                    prenom="Durel",
                    role_global=RoleGlobal.DIRECTEUR_GENERAL,
                    statut=StatutUtilisateur.ACTIF,
                )
                utilisateur.is_owner = True
                utilisateur.is_superuser = False
                utilisateur.save(update_fields=["is_owner", "is_superuser", "modifie_le"])
                action_user = "créé"
            else:
                utilisateur.set_password(mot_de_passe)
                utilisateur.role_global = RoleGlobal.DIRECTEUR_GENERAL
                utilisateur.statut = StatutUtilisateur.ACTIF
                utilisateur.is_owner = True
                utilisateur.is_superuser = False
                utilisateur.save(
                    update_fields=[
                        "password",
                        "role_global",
                        "statut",
                        "is_owner",
                        "is_superuser",
                        "modifie_le",
                    ]
                )
                action_user = "mis à jour"

        resultat = activer_ou_renouveler_abonnement(
            entreprise.slug,
            plan_code=Plan.Code.PROMOTEUR,
            duree_jours=365,
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Entreprise réelle locale {action_ent} : {entreprise.raison_sociale} ({entreprise.slug})\n"
                f"Compte DG propriétaire {action_user} : {email} / {mot_de_passe}\n"
                f"Abonnement : {resultat['plan_libelle']} ({resultat['plan_code']}) — "
                f"statut {resultat['statut_abonnement']} jusqu'au {resultat['date_fin']} (365 jours)"
            )
        )
