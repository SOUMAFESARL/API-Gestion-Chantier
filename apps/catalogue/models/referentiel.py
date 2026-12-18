"""Référentiels de la plateforme — types de projet et modes d'exécution (table de plateforme).

Posés par le super admin, ils sont proposés à toutes les entreprises, qui y
ajoutent les leurs (`projets.ReferentielEntreprise`) sans pouvoir retirer
ceux-ci. Arbitrage du 16/10/2026.

La catégorie `LOT` n'est plus exposée par aucune route : elle est devenue la liste de valeurs
« Lots » du découpage (décisions v1.2, §4.2 ; `catalogue/migrations/0014_peupler_decoupage.py`).
Elle reste dans les choix pour que les lignes déjà en base restent valides.
"""

import re
import unicodedata

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import ModeleBase

__all__ = [
    "CATEGORIES_ENGINS_INITIALES",
    "CATEGORIES_PHOTOS_INITIALES",
    "CORPS_ETAT_INITIALES",
    "FAMILLES_ARTICLES_INITIALES",
    "FONCTIONS_EQUIPE_INITIALES",
    "CategorieReferentiel",
    "ReferentielPlateforme",
    "cle_comparaison",
    "code_depuis_libelle",
    "ensemencer_categories_engins",
    "ensemencer_categories_photos",
    "ensemencer_corps_etat",
    "ensemencer_familles_articles",
    "ensemencer_fonctions_equipe",
]


class CategorieReferentiel(models.TextChoices):
    TYPE_PROJET = "TYPE_PROJET", _("Catégorie d'ouvrage")
    LOT = "LOT", _("Nom de lot")  # plus exposée : voir la liste « Lots » du découpage
    MODE_EXECUTION = "MODE_EXECUTION", _("Mode d'exécution")
    FONCTION_EQUIPE = "FONCTION_EQUIPE", _("Fonction / métier de chantier")
    CATEGORIE_PHOTO = "CATEGORIE_PHOTO", _("Catégorie de photo de chantier")
    CATEGORIE_ENGIN = "CATEGORIE_ENGIN", _("Catégorie d'engin / matériel")
    FAMILLE_ARTICLE = "FAMILLE_ARTICLE", _("Famille d'article")
    CORPS_ETAT = "CORPS_ETAT", _("Corps d'état")


CATEGORIES_PHOTOS_INITIALES: tuple[tuple[str, str, str], ...] = (
    ("Suivi chantier", "AVANCEMENT_TRAVAUX", "Avancement travaux"),
    ("Suivi chantier", "ETAT_DES_LIEUX", "État des lieux / Avant-Après"),
    ("Qualité & Sécurité", "SECURITE_HSE", "Sécurité / HSE"),
    ("Qualité & Sécurité", "NON_CONFORMITE", "Non-conformité / Défaut"),
    ("Logistique", "LIVRAISON_MATERIAUX", "Livraison / Matériaux"),
    ("Clôture", "RECEPTION_FINITIONS", "Réception / Finitions"),
    ("Incidents", "SINISTRE_INCIDENT", "Sinistre / Incident"),
    ("Général", "AUTRE", "Autre"),
)


FONCTIONS_EQUIPE_INITIALES: tuple[tuple[str, str, str], ...] = (
    # 1. Qualification générale
    ("Qualification générale", "OUVRIER_QUALIFIE", "Ouvrier qualifié"),
    ("Qualification générale", "OUVRIER", "Ouvrier"),
    ("Qualification générale", "MANOEUVRE", "Manœuvre"),
    ("Qualification générale", "APPRENTI", "Apprenti"),
    ("Qualification générale", "CHEF_EQUIPE_CHANTIER", "Chef d'équipe"),
    ("Qualification générale", "AIDE_CHANTIER", "Aide de chantier"),
    # 2. Gros œuvre & Structure
    ("Gros œuvre & Structure", "MACON", "Maçon"),
    ("Gros œuvre & Structure", "FERRAILLEUR", "Ferrailleur"),
    ("Gros œuvre & Structure", "COFFREUR", "Coffreur"),
    ("Gros œuvre & Structure", "BETONNEUR", "Bétonneur"),
    ("Gros œuvre & Structure", "BANCHEUR", "Bancheur"),
    ("Gros œuvre & Structure", "MACON_FINISSEUR", "Maçon finisseur"),
    ("Gros œuvre & Structure", "MONTEUR_ECHAFAUDAGE", "Monteur d'échafaudage"),
    ("Gros œuvre & Structure", "POSEUR_PREFABRIQUE", "Poseur d'éléments préfabriqués"),
    # 3. Charpente / Couverture / Étanchéité
    ("Charpente / Couverture / Étanchéité", "CHARPENTIER_BOIS", "Charpentier bois"),
    ("Charpente / Couverture / Étanchéité", "CHARPENTIER_METALLIQUE", "Charpentier métallique"),
    ("Charpente / Couverture / Étanchéité", "COUVREUR", "Couvreur"),
    ("Charpente / Couverture / Étanchéité", "ETANCHEUR", "Étancheur"),
    ("Charpente / Couverture / Étanchéité", "BARDAGE_POSEUR", "Poseur de bardage"),
    # 4. Second œuvre & Finitions
    ("Second œuvre & Finitions", "CARRELEUR", "Carreleur"),
    ("Second œuvre & Finitions", "PEINTRE", "Peintre"),
    ("Second œuvre & Finitions", "MENUISIER", "Menuisier"),
    ("Second œuvre & Finitions", "MENUISIER_ALUMINIUM", "Menuisier aluminium / vitrier"),
    ("Second œuvre & Finitions", "PLAQUISTE", "Plaquiste / staffeur"),
    ("Second œuvre & Finitions", "FACADIER", "Façadier / ravaleur"),
    ("Second œuvre & Finitions", "SOLIER_MOQUETTISTE", "Solier / poseur de revêtements"),
    ("Second œuvre & Finitions", "SERRURIER_METALLIER", "Serrurier / métallier"),
    ("Second œuvre & Finitions", "FERRONNIER", "Ferronnier"),
    # 5. Fluides / Électricité / CVC
    ("Fluides / Électricité / CVC", "ELECTRICIEN", "Électricien"),
    ("Fluides / Électricité / CVC", "ELECTRICIEN_INDUSTRIEL", "Électricien haute tension / industriel"),
    ("Fluides / Électricité / CVC", "PLOMBIER", "Plombier"),
    ("Fluides / Électricité / CVC", "FRIGORISTE_CVC", "Frigoriste / technicien CVC"),
    ("Fluides / Électricité / CVC", "SOUDEUR", "Soudeur"),
    ("Fluides / Électricité / CVC", "TUYAUTEUR", "Tuyauteur"),
    ("Fluides / Électricité / CVC", "TECHNICIEN_SSI", "Technicien sécurité incendie (SSI)"),
    # 6. TP / VRD / Topographie
    ("TP / VRD / Topographie", "TERRASSIER", "Terrassier"),
    ("TP / VRD / Topographie", "CANALISATEUR", "Canalisateur"),
    ("TP / VRD / Topographie", "PAVEUR_BORDURES", "Paveur / poseur de bordures"),
    ("TP / VRD / Topographie", "ENROBEUR_BITUME", "Application d'enrobés / bitumeur"),
    ("TP / VRD / Topographie", "AIDE_TOPOGRAPHE", "Aide-topographe"),
    ("TP / VRD / Topographie", "FOREUR_SONDEUR", "Foreur / sondeur"),
    # 7. Engins / Logistique / Maintenance
    ("Engins / Logistique / Maintenance", "CONDUCTEUR_ENGIN", "Conducteur d'engin"),
    ("Engins / Logistique / Maintenance", "GRUTIER", "Grutier"),
    ("Engins / Logistique / Maintenance", "CHAUFFEUR", "Chauffeur"),
    ("Engins / Logistique / Maintenance", "MAGASINIER", "Magasinier"),
    ("Engins / Logistique / Maintenance", "MECANICIEN_ENGINS", "Mécanicien d'engins"),
    ("Engins / Logistique / Maintenance", "GRUE_ELINGUEUR", "Élingueur / chef de manœuvre"),
    # 8. Sécurité & Support chantier
    ("Sécurité & Support chantier", "AGENT_HSE", "Animateur / agent HSE"),
    ("Sécurité & Support chantier", "SECOURISTE_SST", "Sauveteur secouriste du travail"),
    ("Sécurité & Support chantier", "GARDIEN_CHANTIER", "Gardien / agent d'accès chantier"),
)


CATEGORIES_ENGINS_INITIALES: tuple[tuple[str, str, str], ...] = (
    # 1. Terrassement & Voirie
    ("Terrassement & VRD", "PELLE_HYDRAULIQUE", "Pelle hydraulique"),
    ("Terrassement & VRD", "CHARGEUSE", "Chargeuse"),
    ("Terrassement & VRD", "TRACTOPELLE", "Tractopelle"),
    ("Terrassement & VRD", "COMPACTEUR", "Compacteur"),
    ("Terrassement & VRD", "NIVELEUSE", "Niveleuse"),
    ("Terrassement & VRD", "BULLDOZER", "Bulldozer"),
    # 2. Transport & Levage
    ("Transport & Levage", "CAMION_BENNE", "Camion-benne"),
    ("Transport & Levage", "CAMION_TOUPIE", "Camion-toupie"),
    ("Transport & Levage", "GRUE_A_TOUR", "Grue à tour"),
    ("Transport & Levage", "GRUE_MOBILE", "Grue mobile"),
    ("Transport & Levage", "CHARIOT_ELEVATEUR", "Chariot élévateur"),
    ("Transport & Levage", "NACELLE_ELEVATRICE", "Nacelle élévatrice"),
    # 3. Béton, Énergie & Air comprimé
    ("Béton & Énergie", "BETONNIERE", "Bétonnière"),
    ("Béton & Énergie", "CENTRALE_BETON", "Centrale à béton"),
    ("Béton & Énergie", "GROUPE_ELECTROGENE", "Groupe électrogène"),
    ("Béton & Énergie", "COMPRESSEUR", "Compresseur"),
    # 4. Outillage lourd & Support chantier
    ("Outillage & Support", "VIBREUR_BETON", "Vibreur à béton"),
    ("Outillage & Support", "ECHAFAUDAGE", "Échafaudage"),
    ("Outillage & Support", "POMPE_EAU", "Pompe à eau"),
)

FAMILLES_ARTICLES_INITIALES: tuple[tuple[str, str, str], ...] = (
    # 1. Structure & Liants
    ("Gros œuvre & Structure", "CIMENTS_LIANTS", "Ciments & Liants"),
    ("Gros œuvre & Structure", "GRANULATS_SABLES", "Granulats & Sables"),
    ("Gros œuvre & Structure", "ACIERS_ARMATURES", "Aciers & Armatures"),
    ("Gros œuvre & Structure", "BETON_PRET_EMPLOI", "Béton prêt à l'emploi"),
    ("Gros œuvre & Structure", "BOIS_COFFRAGE", "Bois & Coffrage"),
    ("Gros œuvre & Structure", "AGGLOS_MACONNERIE", "Agglos & Maçonnerie"),
    # 2. Réseaux & Second œuvre
    ("Réseaux & Second œuvre", "PLOMBERIE_ASSAINISSEMENT", "Plomberie & Assainissement"),
    ("Réseaux & Second œuvre", "ELECTRICITE_CABLAGE", "Électricité & Câblage"),
    ("Réseaux & Second œuvre", "CARRELAGE_REVETEMENTS", "Carrelage & Revêtements"),
    ("Réseaux & Second œuvre", "PEINTURE_ETANCHEITE", "Peinture & Étanchéité"),
    ("Réseaux & Second œuvre", "MENUISERIE_QUINCAILLERIE", "Menuiserie & Quincaillerie"),
    # 3. Exploitation & Sécurité
    ("Exploitation & Sécurité", "CARBURANT_LUBRIFIANTS", "Carburant & Lubrifiants"),
    ("Exploitation & Sécurité", "EPI_SECURITE", "Équipements de protection (EPI)"),
    ("Exploitation & Sécurité", "PETIT_OUTILLAGE", "Petit outillage & Consommables"),
)

CORPS_ETAT_INITIALES: tuple[tuple[str, str, str], ...] = (
    # 1. Gros œuvre
    ("Gros œuvre", "TERRASSEMENT_VRD", "Terrassement & VRD"),
    ("Gros œuvre", "GROS_OEUVRE_MACONNERIE", "Gros œuvre & Maçonnerie"),
    ("Gros œuvre", "FERRAILLAGE_BETON_ARME", "Ferraillage & Béton armé"),
    ("Gros œuvre", "CHARPENTE_COUVERTURE", "Charpente & Couverture"),
    ("Gros œuvre", "ETANCHEITE", "Étanchéité"),
    # 2. Second œuvre & Lots techniques
    ("Second œuvre & Lots techniques", "PLOMBERIE_SANITAIRE", "Plomberie & Sanitaire"),
    ("Second œuvre & Lots techniques", "ELECTRICITE_COURANTS", "Électricité"),
    ("Second œuvre & Lots techniques", "MENUISERIE", "Menuiserie"),
    ("Second œuvre & Lots techniques", "CARRELAGE_REVETEMENTS", "Carrelage & Revêtements"),
    ("Second œuvre & Lots techniques", "PEINTURE_FINITIONS", "Peinture & Finitions"),
    ("Second œuvre & Lots techniques", "CLIMATISATION_CVC", "Climatisation & Ventilation (CVC)"),
)


def _ensemencer_categorie(
    categorie: str,
    entrees: tuple[tuple[str, str, str], ...],
    modele=None,
    *,
    maj_groupe_ordre: bool = True,
) -> None:
    """Ensemence de façon idempotente une liste du référentiel plateforme."""
    cible = modele or ReferentielPlateforme
    gestionnaire = getattr(cible, "_base_manager", cible.objects)
    for ordre, (groupe, code, libelle) in enumerate(entrees, start=1):
        entree, cree = gestionnaire.get_or_create(
            categorie=categorie,
            code=code,
            supprime_le__isnull=True,
            defaults={"libelle": libelle, "groupe": groupe, "ordre": ordre},
        )
        if not cree and maj_groupe_ordre and (entree.groupe != groupe or entree.ordre != ordre):
            entree.groupe = groupe
            entree.ordre = ordre
            entree.save(update_fields=["groupe", "ordre"])


def ensemencer_fonctions_equipe(modele=None) -> None:
    """Ensemence de façon idempotente les fonctions/métiers d'équipe plateforme."""
    _ensemencer_categorie(
        CategorieReferentiel.FONCTION_EQUIPE, FONCTIONS_EQUIPE_INITIALES, modele=modele
    )


def ensemencer_categories_photos(modele=None) -> None:
    """Ensemence de façon idempotente les catégories de photos de chantier."""
    _ensemencer_categorie(
        CategorieReferentiel.CATEGORIE_PHOTO,
        CATEGORIES_PHOTOS_INITIALES,
        modele=modele,
        maj_groupe_ordre=False,
    )


def ensemencer_categories_engins(modele=None) -> None:
    """Ensemence de façon idempotente les catégories d'engins et matériel."""
    _ensemencer_categorie(
        CategorieReferentiel.CATEGORIE_ENGIN, CATEGORIES_ENGINS_INITIALES, modele=modele
    )


def ensemencer_familles_articles(modele=None) -> None:
    """Ensemence de façon idempotente les familles d'articles de stock."""
    _ensemencer_categorie(
        CategorieReferentiel.FAMILLE_ARTICLE, FAMILLES_ARTICLES_INITIALES, modele=modele
    )


def ensemencer_corps_etat(modele=None) -> None:
    """Ensemence de façon idempotente les corps d'état chantier."""
    _ensemencer_categorie(
        CategorieReferentiel.CORPS_ETAT, CORPS_ETAT_INITIALES, modele=modele
    )


def cle_comparaison(libelle: str) -> str:
    """« Gros Œuvre » et « gros oeuvre » sont le même libellé : sans accents, casse ni espaces."""
    texte = unicodedata.normalize("NFKD", (libelle or "").replace("œ", "oe").replace("Œ", "OE"))
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texte).strip().lower()


def code_depuis_libelle(libelle: str) -> str:
    """`Bâtiment — Résidentiel` → `BATIMENT_RESIDENTIEL` (60 caractères au plus)."""
    code = re.sub(r"[^A-Za-z0-9]+", "_", cle_comparaison(libelle)).strip("_").upper()
    return (code or "ENTREE")[:60]


class ReferentielPlateforme(ModeleBase):
    categorie = models.CharField(
        _("catégorie"), max_length=20, choices=CategorieReferentiel.choices
    )
    code = models.CharField(_("code"), max_length=60)
    libelle = models.CharField(_("libellé"), max_length=150)
    groupe = models.CharField(
        _("groupe"),
        max_length=100,
        blank=True,
        default="",
        help_text=_(
            "Titre de groupe dans la liste — le corps d'état d'un lot ; "
            "pour un mode d'exécution, le mode de base auquel il se rattache."
        ),
    )
    ordre = models.PositiveIntegerField(_("ordre"), default=0)

    class Meta:
        db_table = "catalogue_referentiel"
        verbose_name = _("entrée de référentiel plateforme")
        verbose_name_plural = _("référentiels plateforme")
        ordering = ["categorie", "ordre", "libelle"]
        constraints = [
            models.UniqueConstraint(
                fields=["categorie", "code"],
                condition=models.Q(supprime_le__isnull=True),
                name="uq_catalogue_referentiel_code_actif",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_categorie_display()} — {self.libelle}"
