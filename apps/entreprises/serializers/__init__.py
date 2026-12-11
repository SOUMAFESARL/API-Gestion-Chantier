import json
import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.storage import default_storage
from django.core.validators import URLValidator
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from apps.entreprises.models import TelephoneEntreprise
from apps.entreprises.selectors import entreprise_courante
from apps.entreprises.serializers.responses import (
    EtatProvisionnementResponseSerializer,
    RenvoiActivationResponseSerializer,
)
from apps.entreprises.services.telephones import est_e164, normaliser_telephone

__all__ = [
    "AccuseActivationSerializer",
    "AccuseInscriptionSerializer",
    "ActivationSerializer",
    "ChampListeTelephones",
    "ContenuJetonInscriptionSerializer",
    "DepotInscriptionSerializer",
    "EntrepriseSerializer",
    "EtatProvisionnementResponseSerializer",
    "RenvoiActivationResponseSerializer",
    "RenvoiSerializer",
    "TelephoneEntrepriseEcritureSerializer",
    "VerificationJetonInscriptionSerializer",
]

# Les neuf pays que M8 propose. **Validé contre une liste, jamais libre** — un
# code pays libre finit en `CHAR(2)` incohérent, et c'est lui qui détermine le
# calendrier des jours fériés d'un chantier.
PAYS_AUTORISES = frozenset({"CI", "SN", "CM", "BF", "ML", "TG", "BJ", "GN", "GA"})


class DepotInscriptionSerializer(serializers.Serializer):
    """`POST /inscription/` — **quatre champs, pas plus**.

    L'adresse, le RCCM, le NIF, le téléphone et le logo sont demandés **au
    wizard**, une fois la personne engagée. Les réclamer avant la première
    valeur perçue est le moyen le plus sûr de perdre le prospect.

    **Aucun `slug` dans le payload** : il est dérivé côté serveur — R-60.
    """

    # Fourni par le client — conventions A7. Absent, le serveur le génère : un
    # client qui ne le pose pas perd l'idempotence, pas l'inscription.
    id = serializers.UUIDField(required=False)
    raison_sociale = serializers.CharField(
        min_length=2,
        max_length=200,
        error_messages={
            "blank": _("Le nom de l'entreprise est requis."),
            "min_length": _("Le nom de l'entreprise est requis."),
            "required": _("Le nom de l'entreprise est requis."),
        },
    )
    pays = serializers.CharField(max_length=2)
    email = serializers.EmailField(max_length=254)
    cgu_acceptees = serializers.BooleanField()

    def validate_pays(self, valeur: str) -> str:
        code = (valeur or "").upper()
        if code not in PAYS_AUTORISES:
            raise serializers.ValidationError(_("Veuillez sélectionner un pays."))
        return code

    def validate_email(self, valeur: str) -> str:
        adresse = valeur.strip().lower()
        from django.utils import timezone
        from apps.entreprises.models import DemandeInscription, Entreprise

        # Si c'est un rejeu exact du même identifiant client (idempotence double-clic), autoriser
        identifiant = self.initial_data.get("id") if hasattr(self, "initial_data") else None
        if identifiant and DemandeInscription.objects.filter(pk=identifiant).exists():
            return adresse

        # 1. Vérifier si une entreprise existe déjà avec cette adresse email
        if Entreprise.objects.filter(email_contact__iexact=adresse).exists():
            raise serializers.ValidationError(
                _("Cette adresse email est déjà associée à un compte. Veuillez vous connecter.")
            )

        # 2. Vérifier si une demande d'inscription est déjà en attente d'activation, de validation ou de provisionnement
        demande_en_cours = DemandeInscription.objects.filter(
            email__iexact=adresse,
            statut__in=[
                DemandeInscription.Statut.EN_ATTENTE,
                DemandeInscription.Statut.A_VALIDER,
                DemandeInscription.Statut.PROVISIONNEMENT,
            ],
        ).first()
        if demande_en_cours is not None:
            if (
                demande_en_cours.statut == DemandeInscription.Statut.EN_ATTENTE
                and demande_en_cours.expire_le <= timezone.now()
            ):
                # Expirée : autoriser (le service la marquera ABANDONNEE)
                pass
            elif demande_en_cours.statut == DemandeInscription.Statut.A_VALIDER:
                raise serializers.ValidationError(
                    _(
                        "Une inscription est déjà en cours avec cette adresse email. "
                        "Votre demande est en cours de validation par un administrateur."
                    )
                )
            elif demande_en_cours.statut == DemandeInscription.Statut.PROVISIONNEMENT:
                raise serializers.ValidationError(
                    _(
                        "Cet espace est en cours de création. Veuillez patienter un instant."
                    )
                )
            else:
                raise serializers.ValidationError(
                    _(
                        "Une inscription est déjà en cours avec cette adresse email. "
                        "Veuillez consulter votre boîte de réception pour l'activer."
                    )
                )

        return adresse

    def validate_cgu_acceptees(self, valeur: bool) -> bool:
        # Le refus est explicite : l'acceptation est un engagement, et une case
        # non cochée n'est pas un oubli qu'on corrige à la place de quelqu'un.
        if not valeur:
            raise serializers.ValidationError(_("Vous devez accepter les conditions."))
        return valeur


class AccuseInscriptionSerializer(serializers.Serializer):
    """La réponse `202` — et **ce qu'elle ne contient jamais**.

    Ni le slug, ni le sous-domaine, ni le fait qu'un compte existait déjà. Le
    slug renvoyé serait commode pour l'écran de confirmation, et dirait à qui
    sonde que `sotra_btp` était libre — c'est-à-dire que SOTRA BTP n'est pas
    client.
    """

    id = serializers.UUIDField()
    statut = serializers.CharField()
    email = serializers.EmailField()
    expire_dans = serializers.IntegerField()


class RenvoiSerializer(serializers.Serializer):
    """`POST /inscription/renvoyer/` — l'**identifiant**, jamais l'adresse.

    Un endpoint public qui accepte une adresse et envoie un message est une
    machine à bombarder une boîte mail. L'`id` est un UUID v4 — 122 bits — et
    n'est connu que du navigateur qui vient de soumettre le formulaire : on ne
    peut relancer que **sa propre** inscription.
    """

    id = serializers.UUIDField()


class VerificationJetonInscriptionSerializer(serializers.Serializer):
    """Le jeton voyage dans le **corps**, jamais dans le chemin — R-41."""

    jeton = serializers.CharField(max_length=64)


class ContenuJetonInscriptionSerializer(serializers.Serializer):
    """Ce que M8 écran 3 affiche : « Bienvenue SOTRA BTP ! » et l'adresse.

    **Le slug n'y est pas.** L'écran ne l'affiche pas, et le donner ouvrirait
    une seconde voie d'énumération sur un endpoint qui accepte un jeton — or un
    jeton d'inscription atterrit dans une boîte mail d'entreprise, lue par plus
    d'une personne.
    """

    raison_sociale = serializers.CharField()
    email = serializers.EmailField()
    pays = serializers.CharField()
    expire_dans = serializers.IntegerField()


class ActivationSerializer(serializers.Serializer):
    """`POST /inscription/activer/` — le geste de M8 écran 3.

    La complexité du mot de passe est jugée par `validate_password` dans le
    service : les validateurs du Socle §2.1 y sont, et c'est le même passage
    que la réinitialisation. Un seul endroit à modifier.
    """

    jeton = serializers.CharField(max_length=64)
    nom = serializers.CharField(min_length=1, max_length=100)
    prenom = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")
    mot_de_passe = serializers.CharField(max_length=128, write_only=True)


class AccuseActivationSerializer(serializers.Serializer):
    """`202` et un identifiant de suivi — l'écran d'attente s'en sert."""

    suivi = serializers.UUIDField()
    statut = serializers.CharField()


class TelephoneEntrepriseEcritureSerializer(serializers.Serializer):
    """Validation d'un numéro de contact à l'écriture."""

    id = serializers.UUIDField(required=False, allow_null=True)
    libelle = serializers.ChoiceField(
        choices=TelephoneEntreprise.Libelle.choices,
        error_messages={"invalid_choice": _("Choisissez à quoi sert ce numéro.")},
    )
    nom = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    numero = serializers.CharField(max_length=30)
    principal = serializers.BooleanField()

    def validate_numero(self, valeur: str) -> str:
        norm = normaliser_telephone(valeur)
        if not est_e164(norm):
            raise serializers.ValidationError(
                _(
                    "Saisissez le numéro au format international : + suivi de l'indicatif "
                    "du pays et du numéro, par exemple +225 07 00 00 00 00."
                )
            )
        return norm


class ChampListeTelephones(serializers.Field):
    """Champ gérant la liste des numéros en JSON ou sous forme de chaîne JSON (multipart)."""

    def to_internal_value(self, data):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (json.JSONDecodeError, ValueError):
                raise serializers.ValidationError(_("Liste de numéros illisible.")) from None

        if not isinstance(data, list):
            raise serializers.ValidationError(_("Liste de numéros illisible."))

        serializer = TelephoneEntrepriseEcritureSerializer(data=data, many=True)
        if not serializer.is_valid():
            raise serializers.ValidationError(serializer.errors)
        return serializer.validated_data

    def to_representation(self, value):
        if hasattr(value, "all"):
            items = value.all()
        elif isinstance(value, list):
            items = value
        else:
            items = []
        return [
            {
                "id": str(t.id) if hasattr(t, "id") else t.get("id"),
                "libelle": t.libelle if hasattr(t, "libelle") else t.get("libelle"),
                "libelle_affiche": (
                    t.get_libelle_display()
                    if hasattr(t, "get_libelle_display")
                    else t.get("libelle_affiche", t.get("libelle"))
                ),
                "nom": t.nom if hasattr(t, "nom") else t.get("nom", ""),
                "numero": t.numero if hasattr(t, "numero") else t.get("numero"),
                "principal": (
                    t.est_principal
                    if hasattr(t, "est_principal")
                    else t.get("principal", False)
                ),
            }
            for t in items
        ]


class EntrepriseSerializer(serializers.Serializer):
    """Lecture et mise à jour du profil de l'entreprise cliente — Étape 1 du Wizard."""

    id = serializers.UUIDField(read_only=True)
    raison_sociale = serializers.CharField(max_length=200, required=False)
    nom_commercial = serializers.CharField(max_length=200, required=False, allow_blank=True)
    # Le pays est **en lecture seule** : choisi à l'inscription, il détermine
    # le calendrier des jours fériés et gouverne la liste des villes proposées
    # à l'étape 1. Le rendre modifiable ici, c'est permettre de changer de pays
    # après avoir saisi des chantiers — et de garder leurs villes.
    pays = serializers.CharField(max_length=2, read_only=True)
    ville = serializers.CharField(max_length=100, required=False, allow_blank=True)
    adresse = serializers.CharField(required=False, allow_blank=True)
    rccm = serializers.CharField(max_length=50, required=False, allow_blank=True)
    nif = serializers.CharField(max_length=50, required=False, allow_blank=True)
    # Le logo se lit en **trois URL** et s'écrit par le fichier seul.
    #
    # La base ne garde que des clés de stockage : en production le backend est
    # S3 avec URL signées, et une URL signée persistée est un lien qui meurt.
    # Les trois variantes existaient déjà sur le disque — le service les
    # produisait à chaque envoi — mais aucune n'était adressable : la barre
    # d'application recevait le 48 px, l'affichait dans 24 px, et laissait le
    # navigateur refaire lui-même la réduction que le serveur avait faite en
    # lumière linéaire. `srcset` a maintenant de quoi choisir.
    logo = serializers.SerializerMethodField()
    logo_1x = serializers.SerializerMethodField()
    logo_original = serializers.SerializerMethodField()
    couleur_primaire = serializers.CharField(max_length=7, required=False, allow_blank=True)
    extraire_couleur_logo = serializers.BooleanField(
        required=False, write_only=True, default=False
    )
    fichier_logo = serializers.ImageField(required=False, write_only=True)
    # `logo: ""` effaçait le logo tant que le champ était inscriptible. Il ne
    # l'est plus : l'intention se déclare, au lieu de se déduire d'une chaîne
    # vide qu'un formulaire peut envoyer sans le vouloir.
    retirer_logo = serializers.BooleanField(required=False, write_only=True, default=False)
    email_contact = serializers.EmailField(required=False, allow_blank=True)
    site_web = serializers.CharField(max_length=255, required=False, allow_blank=True)
    telephone_contact = serializers.CharField(max_length=30, required=False, allow_blank=True)
    telephones = ChampListeTelephones(required=False)
    statut = serializers.CharField(read_only=True)
    seuil_achat_direct_centimes = serializers.IntegerField(
        min_value=0, required=False
    )
    mode_equipe_reduite = serializers.BooleanField(required=False)

    def validate_telephone_contact(self, valeur: str) -> str:
        if not valeur:
            return valeur
        norm = normaliser_telephone(valeur)
        if not est_e164(norm):
            raise serializers.ValidationError(
                _(
                    "Saisissez le numéro au format international : + suivi de l'indicatif "
                    "du pays et du numéro, par exemple +225 07 00 00 00 00."
                )
            )
        return norm

    def validate_email_contact(self, valeur: str) -> str:
        if not valeur:
            return valeur
        valeur = valeur.strip().lower()
        from apps.entreprises.models import Entreprise

        entreprise = entreprise_courante()
        if not entreprise and getattr(self, "instance", None):
            entreprise = self.instance
        query = Entreprise.objects.filter(email_contact__iexact=valeur)
        if entreprise and entreprise.pk:
            query = query.exclude(pk=entreprise.pk)
        if query.exists():
            raise serializers.ValidationError(
                _("Cette adresse email est déjà associée à une autre entreprise.")
            )
        return valeur

    def validate_site_web(self, valeur: str) -> str:
        propre = (valeur or "").strip()
        if not propre:
            return ""
        if re.search(r"\s", propre):
            raise serializers.ValidationError(
                _("L'adresse du site web ne doit pas contenir d'espaces.")
            )
        cible = (
            propre if re.match(r"^https?://", propre, flags=re.IGNORECASE) else f"https://{propre}"
        )
        validateur = URLValidator(schemes=["http", "https"])
        try:
            validateur(cible)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(
                _("Saisissez une adresse de site web valide (ex. : https://monentreprise.ci).")
            ) from exc
        return cible

    def _url(self, cle: str) -> str:
        """Clé de stockage -> URL absolue.

        Absolue parce que le frontend et l'API ne partagent pas l'origine en
        développement (3000 contre 8000). Le frontend reconstruisait cette
        adresse de son côté, en relisant une variable d'environnement que
        `client.ts` documente comme épinglant le build sur un seul client :
        c'est au serveur de dire où sont ses fichiers.
        """
        if not cle:
            return ""
        requete = self.context.get("request")
        url = default_storage.url(cle)
        return requete.build_absolute_uri(url) if requete is not None else url

    def get_logo(self, obj) -> str:
        return self._url(getattr(obj, "logo", "") or "")

    def get_logo_1x(self, obj) -> str:
        return self._url(getattr(obj, "logo_1x", "") or "")

    def get_logo_original(self, obj) -> str:
        return self._url(getattr(obj, "logo_original", "") or "")
