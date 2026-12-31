"""Modèles du calendrier d'entreprise — SFD F3 §6 & Erratum v1.0.1 (E-4).

Tables d'entreprise (`ModeleEntreprise`), application « projets ».

Règle des trois couches (de la plus faible à la plus forte) :
1. Semaine type (`SemaineType`) : jours de la semaine travaillés par défaut
   (lundi à vendredi par défaut).
2. Jours fériés nationaux : table partagée `referentiels.JourFerie`
   (plateforme, partagé entre toutes les entreprises).
3. Exceptions d'entreprise (`ExceptionCalendrier`) : date précise, sens ouvré
   ou non ouvré, et motif. Une exception l'emporte sur un jour férié national,
   qui l'emporte sur la semaine type.

Pourquoi ces modèles sont des tables d'entreprise de l'application « projets » :
Un calendrier unique s'applique à toute l'entreprise (partout où l'on compte des
jours ouvrés : avancement temporel, durée de projet, rapports journaliers attendus).
Chaque entreprise disposant de sa propre semaine type et de ses propres exceptions
(ex. fêtes musulmanes saisies par chaque entreprise comme exceptions non ouvrées),
ces données appartiennent strictement à l'entreprise (`ModeleEntreprise`)
et ne peuvent pas résider dans `referentiels` (partagé par toute la plateforme).
Il n'y a pas de calendrier propre à un projet.
"""

from __future__ import annotations

from datetime import date

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import ModeleEntreprise

__all__ = [
    "HEURE_DEBUT_DEFAUT",
    "HEURE_FIN_DEFAUT",
    "JOURS_SEMAINE",
    "POSTES_DEFAUT_PROJET",
    "POSTES_MODELES_PAR_REGIME",
    "CalendrierProjet",
    "CycleRotationEquipe",
    "ExceptionCalendrier",
    "RegimeRotation",
    "SemaineType",
    "horaires_travail_par_defaut",
    "normaliser_postes_travail",
    "poste_journal_pour_poste",
]

POSTES_DEFAUT_PROJET: tuple[dict, ...] = (
    {
        "code": "JOUR",
        "libelle": "Poste de jour",
        "debut": "07:30",
        "fin": "17:00",
        "chevauche_minuit": False,
    },
)

POSTES_MODELES_PAR_REGIME: dict[str, tuple[dict, ...]] = {
    "STANDARD": POSTES_DEFAUT_PROJET,
    "2X8": (
        {
            "code": "MATIN",
            "libelle": "Poste du matin",
            "debut": "06:00",
            "fin": "14:00",
            "chevauche_minuit": False,
        },
        {
            "code": "APRES_MIDI",
            "libelle": "Poste d'après-midi",
            "debut": "14:00",
            "fin": "22:00",
            "chevauche_minuit": False,
        },
    ),
    "3X8": (
        {
            "code": "MATIN",
            "libelle": "Poste du matin",
            "debut": "06:00",
            "fin": "14:00",
            "chevauche_minuit": False,
        },
        {
            "code": "APRES_MIDI",
            "libelle": "Poste d'après-midi",
            "debut": "14:00",
            "fin": "22:00",
            "chevauche_minuit": False,
        },
        {
            "code": "NUIT",
            "libelle": "Poste de nuit",
            "debut": "22:00",
            "fin": "06:00",
            "chevauche_minuit": True,
        },
    ),
    "CONTINU": (
        {
            "code": "CONTINU_JOUR",
            "libelle": "Poste continu (jour)",
            "debut": "06:00",
            "fin": "18:00",
            "chevauche_minuit": False,
        },
        {
            "code": "CONTINU_NUIT",
            "libelle": "Poste continu (nuit)",
            "debut": "18:00",
            "fin": "06:00",
            "chevauche_minuit": True,
        },
    ),
}


def poste_journal_pour_poste(poste: dict) -> str:
    """Projette un poste du calendrier de chantier vers le code canonique du journal
    (`JOURNEE`, `MATIN`, `SOIR` ou `NUIT`)."""
    code = str(poste.get("code") or "").strip().upper()
    if code in ("JOUR", "JOURNEE", "CONTINU_JOUR"):
        return "JOURNEE"
    if code == "MATIN":
        return "MATIN"
    if code in ("SOIR", "APRES_MIDI"):
        return "SOIR"
    if code in ("NUIT", "CONTINU_NUIT"):
        return "NUIT"
    debut = str(poste.get("debut") or HEURE_DEBUT_DEFAUT).strip()
    fin = str(poste.get("fin") or HEURE_FIN_DEFAUT).strip()
    chevauche = bool(poste.get("chevauche_minuit")) or (fin < debut)
    if chevauche or debut >= "20:00" or debut < "04:00":
        return "NUIT"
    if debut >= "13:00":
        return "SOIR"
    if fin <= "15:00":
        return "MATIN"
    return "JOURNEE"


def normaliser_postes_travail(
    postes_bruts: list | None,
    regime_rotation: str = "",
    *,
    repli_defaut: bool = True,
) -> list[dict]:
    """Normalise une liste de postes de travail (projet ou tâche), avec repli sur le régime."""
    postes = postes_bruts if isinstance(postes_bruts, list) else []
    resultat: list[dict] = []
    for p in postes:
        if not isinstance(p, dict):
            continue
        debut = str(p.get("debut") or HEURE_DEBUT_DEFAUT).strip() or HEURE_DEBUT_DEFAUT
        fin = str(p.get("fin") or HEURE_FIN_DEFAUT).strip() or HEURE_FIN_DEFAUT
        chevauche = bool(p.get("chevauche_minuit")) or (fin < debut)
        entree = {
            "code": str(p.get("code") or "JOUR").strip().upper(),
            "libelle": str(p.get("libelle") or "Poste de travail").strip(),
            "debut": debut,
            "fin": fin,
            "chevauche_minuit": chevauche,
        }
        entree["poste_journal"] = poste_journal_pour_poste(entree)
        resultat.append(entree)
    if resultat:
        return resultat
    regime = str(regime_rotation or "").strip().upper()
    if regime and regime in POSTES_MODELES_PAR_REGIME:
        return [
            {**dict(p), "poste_journal": poste_journal_pour_poste(p)}
            for p in POSTES_MODELES_PAR_REGIME[regime]
        ]
    if repli_defaut:
        defaut = dict(POSTES_DEFAUT_PROJET[0])
        defaut["poste_journal"] = poste_journal_pour_poste(defaut)
        return [defaut]
    return []


class RegimeRotation(models.TextChoices):
    STANDARD = "STANDARD", _("Horaire standard")
    DEUX_HUIT = "2X8", _("Postes 2x8")
    TROIS_HUIT = "3X8", _("Postes 3x8")
    CONTINU = "CONTINU", _("Travail continu")
    PERSONNALISE = "PERSONNALISE", _("Personnalisé")

JOURS_SEMAINE: tuple[str, ...] = (
    "lundi",
    "mardi",
    "mercredi",
    "jeudi",
    "vendredi",
    "samedi",
    "dimanche",
)
HEURE_DEBUT_DEFAUT = "07:30"
HEURE_FIN_DEFAUT = "17:00"


def horaires_travail_par_defaut() -> dict[str, dict[str, str]]:
    """Horaires par défaut de chaque jour de la semaine."""
    return {
        jour: {"debut": HEURE_DEBUT_DEFAUT, "fin": HEURE_FIN_DEFAUT}
        for jour in JOURS_SEMAINE
    }


class SemaineType(ModeleEntreprise):
    """Semaine type de travail d'une entreprise (ligne unique par entreprise).

    Première couche du calendrier d'entreprise : définit quels jours de la semaine
    sont réputés travaillés par défaut (du lundi au vendredi par défaut) ainsi que
    les horaires de travail (début et fin) de chaque jour ouvré.
    """

    cle = models.CharField(
        _("clé"),
        max_length=10,
        default="unique",
        editable=False,
    )
    lundi = models.BooleanField(_("lundi"), default=True)
    mardi = models.BooleanField(_("mardi"), default=True)
    mercredi = models.BooleanField(_("mercredi"), default=True)
    jeudi = models.BooleanField(_("jeudi"), default=True)
    vendredi = models.BooleanField(_("vendredi"), default=True)
    samedi = models.BooleanField(_("samedi"), default=False)
    dimanche = models.BooleanField(_("dimanche"), default=False)
    horaires_travail = models.JSONField(
        _("horaires de travail"),
        default=horaires_travail_par_defaut,
        blank=True,
    )

    class Meta:
        db_table = "semaine_type"
        verbose_name = _("semaine type")
        verbose_name_plural = _("semaines types")
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "cle"],
                name="uq_semaine_type_unique",
            )
        ]

    def __str__(self) -> str:
        return "Semaine type de l'entreprise"

    def jours_travailles(self) -> frozenset[int]:
        """Numéros date.weekday() (0 = lundi, ..., 6 = dimanche) des jours travaillés."""
        jours = set()
        if self.lundi:
            jours.add(0)
        if self.mardi:
            jours.add(1)
        if self.mercredi:
            jours.add(2)
        if self.jeudi:
            jours.add(3)
        if self.vendredi:
            jours.add(4)
        if self.samedi:
            jours.add(5)
        if self.dimanche:
            jours.add(6)
        return frozenset(jours)

    def horaires_normalises(self) -> dict[str, dict[str, object]]:
        """Rend les horaires de travail complets pour les 7 jours (supporte le travail de nuit)."""
        brut = self.horaires_travail if isinstance(self.horaires_travail, dict) else {}
        resultat: dict[str, dict[str, object]] = {}
        for jour in JOURS_SEMAINE:
            entree = brut.get(jour) if isinstance(brut.get(jour), dict) else {}
            debut = str(entree.get("debut") or HEURE_DEBUT_DEFAUT).strip() or HEURE_DEBUT_DEFAUT
            fin = str(entree.get("fin") or HEURE_FIN_DEFAUT).strip() or HEURE_FIN_DEFAUT
            chevauche = bool(entree.get("chevauche_minuit")) or (fin < debut)
            resultat[jour] = {
                "debut": debut,
                "fin": fin,
                "chevauche_minuit": chevauche,
            }
        return resultat

    def horaires_du_jour(self, jour: date) -> dict[str, object]:
        """Rend les horaires (`heure_debut`, `heure_fin`, `chevauche_minuit`) du jour."""
        nom_jour = JOURS_SEMAINE[jour.weekday()]
        plage = self.horaires_normalises()[nom_jour]
        return {
            "heure_debut": str(plage["debut"]),
            "heure_fin": str(plage["fin"]),
            "chevauche_minuit": bool(plage["chevauche_minuit"]),
        }

    @classmethod
    def courante(cls) -> SemaineType:
        """Rend l'unique ligne de l'entreprise.

        La crée avec les valeurs par défaut si elle n'existe pas.
        """
        instance, _ = cls.objects.get_or_create(cle="unique")
        return instance


class ExceptionCalendrier(ModeleEntreprise):
    """Exception de calendrier d'entreprise (troisième couche du calendrier).

    Prédomine sur les jours fériés nationaux et sur la semaine type.
    Permet de déclarer un jour ouvré malgré un jour férié ou un week-end,
    ou un jour non travaillé (ex. pont, fermeture exceptionnelle, fête religieuse musulmane).
    """

    date = models.DateField(_("date"))
    ouvre = models.BooleanField(
        _("jour ouvré"),
        help_text=_(
            "Vrai : jour travaillé malgré la semaine type ou un jour férié. "
            "Faux : jour non travaillé."
        ),
    )
    motif = models.CharField(_("motif"), max_length=150)

    class Meta:
        db_table = "exception_calendrier"
        verbose_name = _("exception de calendrier")
        verbose_name_plural = _("exceptions de calendrier")
        ordering = ["date"]
        constraints = [
            models.UniqueConstraint(
                fields=["entreprise", "date"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_exception_calendrier_date",
            )
        ]

    def __str__(self) -> str:
        statut = "ouvré" if self.ouvre else "non ouvré"
        return f"{self.date} ({statut}) : {self.motif}"


def _postes_travail_defaut() -> list[dict]:
    return [dict(p) for p in POSTES_DEFAUT_PROJET]


class CalendrierProjet(ModeleEntreprise):
    """Surcharge de calendrier propre à un projet (postes, horaires de nuit, rotations)."""

    projet = models.OneToOneField(
        "projets.Projet",
        on_delete=models.CASCADE,
        related_name="calendrier_projet",
        verbose_name=_("projet"),
    )
    herite_entreprise = models.BooleanField(_("hérite de l'entreprise"), default=True)
    lundi = models.BooleanField(_("lundi"), default=True)
    mardi = models.BooleanField(_("mardi"), default=True)
    mercredi = models.BooleanField(_("mercredi"), default=True)
    jeudi = models.BooleanField(_("jeudi"), default=True)
    vendredi = models.BooleanField(_("vendredi"), default=True)
    samedi = models.BooleanField(_("samedi"), default=False)
    dimanche = models.BooleanField(_("dimanche"), default=False)
    regime_rotation = models.CharField(
        _("régime de rotation"),
        max_length=20,
        choices=RegimeRotation.choices,
        default=RegimeRotation.STANDARD,
    )
    postes_travail = models.JSONField(
        _("postes de travail"),
        default=_postes_travail_defaut,
        blank=True,
    )
    exceptions_locales = models.JSONField(
        _("exceptions locales"),
        default=list,
        blank=True,
    )

    class Meta:
        db_table = "calendrier_projet"
        verbose_name = _("calendrier de projet")
        verbose_name_plural = _("calendriers de projet")

    def __str__(self) -> str:
        return f"Calendrier — {self.projet}"

    def jours_travailles(self) -> frozenset[int]:
        jours = set()
        for idx, nom in enumerate(JOURS_SEMAINE):
            if getattr(self, nom):
                jours.add(idx)
        return frozenset(jours)

    def exceptions_dict(self) -> dict[date, bool]:
        resultat: dict[date, bool] = {}
        for entree in self.exceptions_locales or []:
            if not isinstance(entree, dict):
                continue
            raw = entree.get("date")
            if not raw:
                continue
            try:
                d = date.fromisoformat(str(raw))
            except ValueError:
                continue
            resultat[d] = bool(entree.get("ouvre", False))
        return resultat

    def postes_normalises(self) -> list[dict]:
        return normaliser_postes_travail(
            self.postes_travail, self.regime_rotation, repli_defaut=True
        )

    def horaires_du_jour(self, jour: date, poste_journal: str | None = None) -> dict[str, object]:
        postes = self.postes_normalises()
        cible = None
        if poste_journal:
            code_cible = str(poste_journal).strip().upper()
            cible = next(
                (
                    p
                    for p in postes
                    if p.get("poste_journal") == code_cible or p.get("code") == code_cible
                ),
                None,
            )
        poste = cible or postes[0]
        return {
            "heure_debut": poste["debut"],
            "heure_fin": poste["fin"],
            "chevauche_minuit": bool(poste["chevauche_minuit"]),
        }


class CycleRotationEquipe(ModeleEntreprise):
    """Horaires, poste (jour/nuit) et cycle de rotation ON/OFF d'une équipe de chantier."""

    equipe = models.OneToOneField(
        "projets.EquipeChantier",
        on_delete=models.CASCADE,
        related_name="cycle_rotation",
        verbose_name=_("équipe"),
    )
    actif = models.BooleanField(_("rotation active"), default=False)
    poste_travail = models.CharField(_("poste de travail"), max_length=30, default="JOUR")
    heure_debut = models.CharField(_("heure de début"), max_length=5, default=HEURE_DEBUT_DEFAUT)
    heure_fin = models.CharField(_("heure de fin"), max_length=5, default=HEURE_FIN_DEFAUT)
    chevauche_minuit = models.BooleanField(_("chevauche minuit"), default=False)
    jours_on = models.PositiveSmallIntegerField(_("jours travaillés (ON)"), default=5)
    jours_off = models.PositiveSmallIntegerField(_("jours de repos (OFF)"), default=2)
    date_reference = models.DateField(
        _("date de début de cycle"),
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "cycle_rotation_equipe"
        verbose_name = _("cycle de rotation d'équipe")
        verbose_name_plural = _("cycles de rotation d'équipe")

    def __str__(self) -> str:
        return f"Rotation — {self.equipe} ({self.jours_on}ON/{self.jours_off}OFF)"

    def est_en_poste(self, jour: date) -> bool:
        """Indique si l'équipe est en période ON à la date donnée."""
        if not self.actif or self.date_reference is None:
            return True
        if self.jours_on <= 0:
            return False
        if self.jours_off <= 0:
            return True
        cycle = self.jours_on + self.jours_off
        position = (jour - self.date_reference).days % cycle
        return position < self.jours_on
