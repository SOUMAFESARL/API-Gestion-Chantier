"""Commande de chargement des jours fériés légaux des 9 pays autorisés.

Usage :
    python manage.py charger_jours_feries --annee 2026 --annee 2027 --pays ALL
    python manage.py charger_jours_feries --annee 2026 --pays SN --pays CI

Alimente la table `jour_ferie` au niveau de la plateforme (SHARED_APPS).
Idempotente via `update_or_create(pays=..., date_ferie=...)`.
"""

from django.core.management.base import BaseCommand

from apps.referentiels.models import JourFerie
from apps.referentiels.services.jours_feries_pays import (
    PAYS_AUTORISES,
    calculer_date_paques,
    calculer_jours_feries_pays,
)

__all__ = ["Command", "calculer_date_paques"]


class Command(BaseCommand):
    help = "Charge les jours fériés légaux (table de plateforme) pour les pays et années spécifiés."

    def add_arguments(self, parser):
        parser.add_argument(
            "--annee",
            action="append",
            type=int,
            dest="annees",
            help="Année à charger (répétable). Défaut : 2026 et 2027.",
        )
        parser.add_argument(
            "--pays",
            action="append",
            type=str,
            dest="pays",
            help="Code pays ISO2 (CI, SN, CM, BF, ML, TG, BJ, GN, GA) ou ALL. Défaut : ALL.",
        )

    def handle(self, *args, **options):
        annees = sorted(set(options.get("annees") or [2026, 2027]))
        pays_bruts = [p.strip().upper() for p in (options.get("pays") or ["ALL"]) if p.strip()]
        if "ALL" in pays_bruts:
            pays_liste = sorted(PAYS_AUTORISES)
        else:
            invalides = [p for p in pays_bruts if p not in PAYS_AUTORISES]
            if invalides:
                self.stderr.write(
                    f"Pays non pris en charge ignorés : {', '.join(invalides)}. "
                    f"Autorisés : {', '.join(sorted(PAYS_AUTORISES))}."
                )
            pays_liste = sorted({p for p in pays_bruts if p in PAYS_AUTORISES})

        total_charges = 0
        for pays in pays_liste:
            for annee in annees:
                jours = calculer_jours_feries_pays(pays, annee)
                for d_ferie, libelle in jours:
                    JourFerie.objects.update_or_create(
                        pays=pays,
                        date_ferie=d_ferie,
                        defaults={"libelle": libelle},
                    )
                total_charges += len(jours)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Pays {pays} — Année {annee} : {len(jours)} jours fériés enregistrés."
                    )
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"Chargement terminé : {total_charges} enregistrements "
                "(table de plateforme)."
            )
        )
