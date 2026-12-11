"""Vues de l'inscription — contrat T-021.

**Les cinq endpoints vivent sur le domaine de la plateforme**,
et jamais sur un sous-domaine client : au moment de l'inscription, le client n'a
pas encore de sous-domaine.

Les vues ne décident de rien : elles valident la forme, appellent le service, et
répondent. Les issues d'échec remontent en exceptions, mises en forme par le
gestionnaire d'erreurs commun.
"""

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as ValidationDjango
from django.db import transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.exceptions import RequeteRefusee
from apps.core.ip_restriction import extraire_ip_client
from apps.entreprises.models import DUREE_LIEN_ACTIVATION, DemandeInscription
from apps.entreprises.selectors import entreprise_courante
from apps.entreprises.serializers import (
    AccuseActivationSerializer,
    AccuseInscriptionSerializer,
    ActivationSerializer,
    ContenuJetonInscriptionSerializer,
    DepotInscriptionSerializer,
    EntrepriseSerializer,
    EtatProvisionnementResponseSerializer,
    RenvoiActivationResponseSerializer,
    RenvoiSerializer,
    VerificationJetonInscriptionSerializer,
)
from apps.entreprises.services.inscription import activer, deposer, renvoyer, verifier
from apps.entreprises.services.telephones import (
    definir_telephone_principal,
    remplacer_telephones,
)

__all__ = [
    "ActivationView",
    "ConfigurationEntrepriseView",
    "DepotInscriptionView",
    "EntrepriseView",
    "EtatProvisionnementView",
    "RenvoiActivationView",
    "VerificationJetonInscriptionView",
]



def _reste(demande: DemandeInscription) -> int:
    return max(0, int((demande.expire_le - timezone.now()).total_seconds()))


class DepotInscriptionView(APIView):
    """`POST /api/v1/inscription/` — déposer une demande.

    **`202`, toujours.** `201 Created` signifierait « la ressource existe, la
    voici » ; or rien n'a été créé du point de vue du client — ni entreprise,
    ni schéma, ni compte, seulement une demande qui expirera en 48 h si
    personne ne lit l'email. C'est aussi la seule réponse qui reste vraie dans
    les cinq branches du §2.4, et donc la seule qui n'énumère pas.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "inscription"
    serializer_class = DepotInscriptionSerializer

    @extend_schema(
        summary="Déposer une demande d'inscription",
        description="Enregistre la demande d'inscription d'une nouvelle entreprise et déclenche l'envoi d'un email contenant le lien d'activation.",
        request=DepotInscriptionSerializer,
        responses={202: AccuseInscriptionSerializer, 400: dict},
    )
    def post(self, request):
        serializer = DepotInscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        donnees = serializer.validated_data

        demande = deposer(
            identifiant=donnees.get("id"),
            raison_sociale=donnees["raison_sociale"],
            pays=donnees["pays"],
            email=donnees["email"],
            ip=request.META.get("REMOTE_ADDR"),
        )

        return Response(
            {
                "id": str(demande.pk),
                "statut": DemandeInscription.Statut.EN_ATTENTE,
                "email": demande.email,
                "expire_dans": int(DUREE_LIEN_ACTIVATION.total_seconds()),
            },
            status=status.HTTP_202_ACCEPTED,
        )


class RenvoiActivationView(APIView):
    """`POST /api/v1/inscription/renvoyer/` — nouveau jeton, ancien invalidé.

    Un identifiant inconnu reçoit **le même `202`**, sans email.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "inscription_renvoi"
    serializer_class = RenvoiSerializer

    @extend_schema(
        summary="Renvoyer l'email d'activation",
        description="Génère un nouveau jeton d'activation et réexpédie l'email tout en invalidant le précédent.",
        request=RenvoiSerializer,
        responses={202: RenvoiActivationResponseSerializer, 400: dict},
    )
    def post(self, request):
        serializer = RenvoiSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        renvoyer(serializer.validated_data["id"])
        return Response({"statut": "EN_ATTENTE"}, status=status.HTTP_202_ACCEPTED)


class VerificationJetonInscriptionView(APIView):
    """`POST /api/v1/inscription/verifier/` — **sans consommer** le jeton (R-83)."""

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "inscription_verifier"
    serializer_class = VerificationJetonInscriptionSerializer

    @extend_schema(
        summary="Lire le contenu d'un jeton d'activation",
        description="Vérifie la validité d'un jeton reçu par email et renvoie les informations pré-remplies sans le consommer.",
        request=VerificationJetonInscriptionSerializer,
        responses={200: ContenuJetonInscriptionSerializer, 400: dict, 410: dict},
    )
    def post(self, request):
        serializer = VerificationJetonInscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        demande = verifier(serializer.validated_data["jeton"])
        return Response(
            {
                "raison_sociale": demande.raison_sociale,
                "email": demande.email,
                "pays": demande.pays,
                "expire_dans": _reste(demande),
            }
        )


class ActivationView(APIView):
    """Verifie l'email avant la decision du super admin."""

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "inscription_activer"
    serializer_class = ActivationSerializer

    @extend_schema(
        summary="Activer un espace et lancer le provisionnement",
        description=(
            "Consomme le jeton et crée l'espace dans la même transaction : entreprise, "
            "compte du dirigeant, rôles, abonnement d'essai. `statut` vaut `PRET` ; la sonde "
            "`etat/{suivi}/` le confirme dès son premier appel."
        ),
        request=ActivationSerializer,
        responses={202: AccuseActivationSerializer, 400: dict},
    )
    def post(self, request):
        serializer = ActivationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        donnees = serializer.validated_data

        # La complexité est jugée **avant** de consommer le jeton : un mot de
        # passe refusé ne doit pas coûter le lien à celui qui le corrige.
        try:
            validate_password(donnees["mot_de_passe"])
        except ValidationDjango as erreur:
            raise erreur

        demande = activer(
            donnees["jeton"],
            nom=donnees["nom"],
            prenom=donnees.get("prenom", ""),
            mot_de_passe=donnees["mot_de_passe"],
        )

        payload = {"suivi": str(demande.pk), "statut": "PRET"}

        if demande.entreprise_id:
            from apps.accounts.models import Utilisateur
            from apps.accounts.services.authentification import (
                duree_acces_en_secondes,
                emettre_jetons,
                profil_de_connexion,
            )
            from apps.core.contexte import contexte_entreprise

            with contexte_entreprise(demande.entreprise):
                dirigeant = Utilisateur.objects.filter(
                    entreprise_id=demande.entreprise_id,
                    email__iexact=demande.email,
                ).first()
                if dirigeant is not None:
                    jetons = emettre_jetons(dirigeant, origine="WEB")
                    payload.update(
                        {
                            "access": jetons["access"],
                            "refresh": jetons["refresh"],
                            "expire_dans": duree_acces_en_secondes(),
                            "utilisateur": profil_de_connexion(dirigeant),
                        }
                    )

        reponse = Response(payload, status=status.HTTP_202_ACCEPTED)
        reponse["Cache-Control"] = "no-store"
        return reponse


@method_decorator(never_cache, name="dispatch")
class EtatProvisionnementView(APIView):
    """`GET /api/v1/inscription/etat/{suivi}/` — la sonde de l'écran d'attente.

    **`ECHEC` répond `200`, et ce n'est pas une négligence.** La requête a
    réussi : elle demandait un état, elle l'a obtenu. Un `500` dirait que la
    *sonde* est en panne, et le client réessaierait indéfiniment un endpoint
    qu'il croit cassé. Le statut HTTP décrit le sort de la requête ; le champ
    `statut` décrit le sort du provisionnement — les confondre rend les deux
    illisibles.

    **`url_connexion` est le seul endroit où le slug apparaît**, et seulement
    après consommation du jeton : pour quelqu'un qui a prouvé qu'il lit la
    boîte mail.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "inscription_etat"
    serializer_class = EtatProvisionnementResponseSerializer

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Surrogate-Control"] = "no-store"
        return response

    @extend_schema(
        summary="Suivre le provisionnement",
        description="État de la demande d'inscription après activation.",
        responses={200: EtatProvisionnementResponseSerializer, 404: dict},
    )
    def get(self, request, suivi):
        demande = DemandeInscription.objects.filter(pk=suivi).first()
        if demande is None:
            return Response(
                {"erreur": {"code": "introuvable", "message": _("Suivi inconnu."), "details": {}}},
                status=status.HTTP_404_NOT_FOUND,
            )

        if demande.statut == DemandeInscription.Statut.ACTIVEE and demande.entreprise_id:
            from django.conf import settings

            import urllib.parse

            origine = request.headers.get("Origin") or request.headers.get("Referer") or ""
            parsed = urllib.parse.urlparse(origine) if origine else None
            if parsed and parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1"}:
                base_url = f"{parsed.scheme}://{parsed.netloc}"
            else:
                base_url = getattr(settings, "FRONTEND_URL", "http://localhost:3000").rstrip("/")

            url_connexion = f"{base_url}/connexion"

            return Response(
                {"statut": "PRET", "url_connexion": url_connexion}
            )

        if demande.statut == DemandeInscription.Statut.ECHEC:
            return Response({"statut": "ECHEC"})

        if demande.statut == DemandeInscription.Statut.REFUSEE:
            return Response({"statut": "REFUSEE", "motif_refus": demande.motif_refus})
        if demande.statut in {
            DemandeInscription.Statut.EN_ATTENTE,
            DemandeInscription.Statut.A_VALIDER,
            DemandeInscription.Statut.ABANDONNEE,
        }:
            return Response({"statut": demande.statut})

        # `PROVISIONNEMENT` ne dure plus que le temps de la transaction d'activation (D9, R-12) :
        # une demande qui y resterait viendrait d'avant la bascule, sans espace à construire.
        return Response({"statut": "PROVISIONNEMENT"})


_COULEUR_PRIMAIRE_DEFAUT = "#D4652A"
_CHAMPS_AUDITES_ENTREPRISE = (
    "raison_sociale",
    "nom_commercial",
    "ville",
    "adresse",
    "rccm",
    "nif",
    "email_contact",
    "site_web",
    "couleur_primaire",
    "logo",
    "seuil_achat_direct_centimes",
    "mode_equipe_reduite",
)


def _instantanee_entreprise(entreprise) -> dict:
    return {champ: getattr(entreprise, champ, None) for champ in _CHAMPS_AUDITES_ENTREPRISE}


def _sauvegarder_entreprise(entreprise, request) -> Response:
    if entreprise is None:
        raise RequeteRefusee(_("Aucune entreprise active."))

    serializer = EntrepriseSerializer(
        instance=entreprise,
        data=request.data,
        partial=True,
        context={"request": request},
    )
    serializer.is_valid(raise_exception=True)

    donnees = dict(serializer.validated_data)
    fichier_logo = donnees.pop("fichier_logo", None)
    retirer_logo = donnees.pop("retirer_logo", False)
    extraire_couleur_logo = donnees.pop("extraire_couleur_logo", False)
    telephones = donnees.pop("telephones", None)
    telephone_contact_envoye = donnees.pop("telephone_contact", None)
    fond_retire = None
    anciennes_cles_logo = [entreprise.logo, entreprise.logo_1x, entreprise.logo_original]
    a_supprimer_logo: list[str] = []
    valeur_avant = _instantanee_entreprise(entreprise)

    with transaction.atomic():
        if fichier_logo:
            from apps.entreprises.services.images import (
                supprimer_cles_logo,
                traiter_logo_entreprise,
            )

            resultat_logo = traiter_logo_entreprise(
                fichier_ou_flux=fichier_logo,
                slug_entreprise=entreprise.slug,
                nom_origine=fichier_logo.name,
            )
            # Les trois variantes sont conservées. Le 24 px et le 48 px sont
            # taillés pour les deux densités d'écran de la barre ; l'original
            # recadré sert aux documents.
            entreprise.logo = resultat_logo["cle_2x"]
            entreprise.logo_1x = resultat_logo["cle_1x"]
            entreprise.logo_original = resultat_logo["cle_original"]
            fond_retire = resultat_logo["fond_retire"]
            donnees["couleur_primaire"] = (
                donnees.get("couleur_primaire") or resultat_logo["dominant_color"]
            )
            a_supprimer_logo = anciennes_cles_logo

        elif retirer_logo:
            from apps.entreprises.services.images import supprimer_cles_logo

            entreprise.logo = ""
            entreprise.logo_1x = ""
            entreprise.logo_original = ""
            if not donnees.get("couleur_primaire"):
                donnees["couleur_primaire"] = _COULEUR_PRIMAIRE_DEFAUT
            a_supprimer_logo = anciennes_cles_logo

        elif extraire_couleur_logo and not donnees.get("couleur_primaire"):
            from apps.entreprises.services.images import extraire_couleur_depuis_cle

            cle_cible = entreprise.logo_original or entreprise.logo
            if cle_cible:
                couleur_extraite = extraire_couleur_depuis_cle(cle_cible)
                if couleur_extraite:
                    donnees["couleur_primaire"] = couleur_extraite

        for champ, valeur in donnees.items():
            setattr(entreprise, champ, valeur)

        entreprise.save()

        auteur_id = (
            request.user.pk
            if getattr(request, "user", None) and request.user.is_authenticated
            else None
        )
        ip_client = extraire_ip_client(request)
        appareil = request.META.get("HTTP_USER_AGENT", "")[:255]

        if telephones is not None:
            remplacer_telephones(
                entreprise,
                telephones,
                auteur_id=auteur_id,
                adresse_ip=ip_client,
                appareil=appareil,
            )
        elif telephone_contact_envoye is not None:
            definir_telephone_principal(
                entreprise,
                telephone_contact_envoye,
                auteur_id=auteur_id,
                adresse_ip=ip_client,
                appareil=appareil,
            )

        valeur_apres = _instantanee_entreprise(entreprise)
        if valeur_avant != valeur_apres:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="entreprise",
                entite_id=entreprise.pk,
                utilisateur_id=auteur_id,
                valeur_avant=valeur_avant,
                valeur_apres=valeur_apres,
                adresse_ip=ip_client or None,
                appareil=appareil,
            )

        if a_supprimer_logo:
            cles_conservees = (entreprise.logo, entreprise.logo_1x, entreprise.logo_original)
            transaction.on_commit(
                lambda: supprimer_cles_logo(a_supprimer_logo, garder=cles_conservees)
            )

    retour = EntrepriseSerializer(entreprise, context={"request": request})
    corps = dict(retour.data)
    if fond_retire is not None:
        # Transitoire, jamais stocké : l'information n'a de sens qu'au
        # retour de l'envoi. Elle permet à l'écran de dire « le fond de
        # votre logo n'a pas pu être détouré » au lieu de laisser
        # découvrir un rectangle blanc dans la barre, trois écrans plus loin.
        corps["fond_retire"] = fond_retire
    return Response(corps, status=status.HTTP_200_OK)


class EntrepriseView(APIView):
    """`GET`, `PATCH` et `POST /api/v1/entreprise/` — Étape 1 du Wizard & Paramètres."""

    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method in ("POST", "PATCH", "PUT"):
            from apps.core.droits import APermission
            return [IsAuthenticated(), APermission.pour("administration.entreprise_modifier")()]
        return [IsAuthenticated()]

    @extend_schema(
        summary="Lire les informations de l'entreprise cliente",
        responses={200: EntrepriseSerializer},
    )
    def get(self, request):
        entreprise = entreprise_courante()
        if entreprise is None:
            raise RequeteRefusee(_("Aucune entreprise active."))
        serializer = EntrepriseSerializer(entreprise, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Modifier les informations de l'entreprise cliente (PATCH)",
        request=EntrepriseSerializer,
        responses={200: EntrepriseSerializer},
    )
    def patch(self, request):
        entreprise = entreprise_courante()
        return _sauvegarder_entreprise(entreprise, request)

    @extend_schema(
        summary="Modifier les informations de l'entreprise cliente (POST)",
        request=EntrepriseSerializer,
        responses={200: EntrepriseSerializer},
    )
    def post(self, request):
        entreprise = entreprise_courante()
        return _sauvegarder_entreprise(entreprise, request)


class ConfigurationEntrepriseView(APIView):
    """`GET` et `POST /api/v1/parametres/configuration/` — Configuration d'entreprise."""

    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method in ("POST", "PATCH", "PUT"):
            from apps.core.droits import APermission
            return [IsAuthenticated(), APermission.pour("administration.entreprise_modifier")()]
        return [IsAuthenticated()]

    @extend_schema(
        summary="Lire la configuration de l'entreprise (Paramètres)",
        responses={200: EntrepriseSerializer},
    )
    def get(self, request):
        entreprise = entreprise_courante()
        if entreprise is None:
            raise RequeteRefusee(_("Aucune entreprise active."))
        serializer = EntrepriseSerializer(entreprise, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Enregistrer la configuration de l'entreprise (Paramètres)",
        request=EntrepriseSerializer,
        responses={200: EntrepriseSerializer},
    )
    def post(self, request):
        entreprise = entreprise_courante()
        return _sauvegarder_entreprise(entreprise, request)

    @extend_schema(
        summary="Modifier la configuration de l'entreprise (Paramètres - PATCH)",
        request=EntrepriseSerializer,
        responses={200: EntrepriseSerializer},
    )
    def patch(self, request):
        entreprise = entreprise_courante()
        return _sauvegarder_entreprise(entreprise, request)
