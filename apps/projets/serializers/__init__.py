"""Serializers pour l'application projets."""

import re

from django.db import transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers

from apps.entreprises.selectors import entreprise_courante, url_logo
from apps.accounts.models import Utilisateur
from apps.accounts.serializers.profil import ProfilEntrepriseSerializer
from apps.accounts.services.invitations import creer_invitation
from apps.core.enums import (
    NatureProjet,
    RoleGlobal,
    RoleProjet,
    StatutProjet,
    StatutUtilisateur,
    TypeProjet,
)
from apps.projets.models import AffectationProjet, Projet
from apps.projets.serializers.arret_chantier import (
    ArretChantierCreateSerializer,
    ArretChantierSerializer,
    ArretChantierUpdateSerializer,
)
from apps.projets.serializers.calendrier import (
    CalendrierQuerySerializer,
    CalendrierResponseSerializer,
    ExceptionCalendrierCreateSerializer,
    ExceptionCalendrierResponseSerializer,
    JourFerieResponseSerializer,
    SemaineTypeSerializer,
    SemaineTypeUpdateSerializer,
)
from apps.projets.serializers.dashboard import TableauDeBordResponseSerializer
from apps.projets.serializers.meteo import (
    MeteoResponseSerializer,
    ReferentielVillesResponseSerializer,
)
from apps.projets.serializers.reprogrammation import (
    HistoriqueDateSerializer,
    MotifReportCreationSerializer,
    MotifReportSerializer,
    ReprogrammationRequestSerializer,
    ReprogrammationResponseSerializer,
)
from apps.projets.serializers.sante import (
    SanteApercuSerializer,
    SanteDetailResponseSerializer,
    SanteHistoriqueItemSerializer,
)
from apps.projets.services.affectations import affecter_collaborateur_projet, verifier_affectable
from apps.projets.services.informations_complementaires import (
    valider_informations_complementaires,
)
from apps.projets.services.references import generer_reference_projet
from apps.tiers.models import Tiers
from apps.tiers.serializers import TiersSerializer

__all__ = [
    "ArretChantierCreateSerializer",
    "ArretChantierSerializer",
    "ArretChantierUpdateSerializer",
    "CalendrierQuerySerializer",
    "CalendrierResponseSerializer",
    "ChefProjetEnrichiSerializer",
    "ChefProjetInviteSerializer",
    "DureeProjetSerializer",
    "EquipeCreationSerializer",
    "ExceptionCalendrierCreateSerializer",
    "ExceptionCalendrierResponseSerializer",
    "HistoriqueDateSerializer",
    "JourFerieResponseSerializer",
    "MeteoResponseSerializer",
    "MotifReportCreationSerializer",
    "MotifReportSerializer",
    "NiveauProjetSimpleSerializer",
    "ProjetCreationSerializer",
    "ProjetSerializer",
    "ReferentielVillesResponseSerializer",
    "ReprogrammationRequestSerializer",
    "ReprogrammationResponseSerializer",
    "SanteApercuSerializer",
    "SanteDetailResponseSerializer",
    "SanteHistoriqueItemSerializer",
    "SemaineTypeSerializer",
    "SemaineTypeUpdateSerializer",
    "TableauDeBordResponseSerializer",
]


class ChefProjetEnrichiSerializer(serializers.ModelSerializer):
    nom_complet = serializers.SerializerMethodField()
    lien_whatsapp = serializers.SerializerMethodField()
    role_code = serializers.SerializerMethodField()
    role_libelle = serializers.SerializerMethodField()
    fonction_entreprise = serializers.SerializerMethodField()

    class Meta:
        model = Utilisateur
        fields = [
            "id",
            "nom",
            "prenom",
            "nom_complet",
            "email",
            "telephone",
            "statut",
            "lien_whatsapp",
            "role_code",
            "role_libelle",
            "fonction_entreprise",
        ]

    def _role_entreprise(self, obj: Utilisateur) -> tuple[str, str]:
        from apps.projets.selectors.encadrement import role_entreprise_utilisateur

        libelles = self.context.get("libelles_roles") if getattr(self, "context", None) else None
        return role_entreprise_utilisateur(obj, libelles)

    def get_nom_complet(self, obj: Utilisateur) -> str:
        return f"{obj.prenom} {obj.nom}".strip() or obj.email

    def get_lien_whatsapp(self, obj: Utilisateur) -> str | None:
        if not obj.telephone:
            return None
        chiffres = re.sub(r"[^\d]", "", str(obj.telephone))
        return f"https://wa.me/{chiffres}" if chiffres else None

    def get_role_code(self, obj: Utilisateur) -> str:
        return self._role_entreprise(obj)[0]

    def get_role_libelle(self, obj: Utilisateur) -> str:
        return self._role_entreprise(obj)[1]

    def get_fonction_entreprise(self, obj: Utilisateur) -> str:
        return self._role_entreprise(obj)[1]


class ChefProjetInviteSerializer(serializers.Serializer):
    nom = serializers.CharField(max_length=100)
    prenom = serializers.CharField(max_length=100)
    email = serializers.EmailField()
    telephone = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")


class DureeProjetSerializer(serializers.Serializer):
    """Durée calendaire et ouvrée d'un projet."""

    annees = serializers.IntegerField(read_only=True)
    mois = serializers.IntegerField(read_only=True)
    jours = serializers.IntegerField(read_only=True)
    jours_ouvres = serializers.IntegerField(read_only=True)


@extend_schema_serializer(component_name="NiveauProjetSimple")
class NiveauProjetSimpleSerializer(serializers.Serializer):
    """Un niveau du gabarit du projet (Phase, Ouvrage, Lot, Activité… ou tout autre)."""

    id = serializers.UUIDField(read_only=True)
    ordre = serializers.IntegerField(read_only=True)
    libelle = serializers.CharField(read_only=True)
    alerter = serializers.BooleanField(read_only=True)


class ProjetSerializer(serializers.ModelSerializer):
    maitre_ouvrage = serializers.SerializerMethodField()
    cree_par = ChefProjetEnrichiSerializer(read_only=True)
    entreprise = serializers.SerializerMethodField()
    client = TiersSerializer(read_only=True)
    chef_projet = ChefProjetEnrichiSerializer(read_only=True, allow_null=True)
    conducteur_travaux = ChefProjetEnrichiSerializer(read_only=True, allow_null=True)
    niveaux = serializers.SerializerMethodField()
    decoupage_cree = serializers.SerializerMethodField()
    duree_jours_ouvres = serializers.IntegerField(read_only=True)
    duree = DureeProjetSerializer(source="duree_calendaire", read_only=True, allow_null=True)
    peut_renommer = serializers.SerializerMethodField()
    avancement_theorique = serializers.SerializerMethodField()
    delta_retard = serializers.SerializerMethodField()

    class Meta:
        model = Projet
        fields = [
            "id",
            "cree_par",
            "entreprise",
            "reference",
            "nom",
            "peut_renommer",
            "nature_projet",
            "type_projet",
            "description",
            "informations_complementaires",
            "client",
            "maitre_ouvrage",
            "maitre_oeuvre",
            "ville",
            "quartier",
            "budget_initial_montant",
            "budget_contractuel_initial",
            "budget_contractuel",
            "montant_avenants",
            "duree_contractuelle_annees",
            "duree_contractuelle_mois",
            "duree_contractuelle_jours",
            "date_debut_contractuelle",
            "date_fin_contractuelle",
            "prolongation_annees",
            "prolongation_mois",
            "prolongation_jours",
            "date_debut_prevue",
            "date_fin_prevue",
            "date_debut_baseline",
            "date_fin_baseline",
            "duree_jours_ouvres",
            "duree",
            "date_debut_reelle",
            "date_fin_reelle",
            "chef_projet",
            "conducteur_travaux",
            "sans_chef_projet",
            "statut",
            "avancement_reel",
            "avancement_theorique",
            "delta_retard",
            "indice_sante",
            "niveaux",
            "decoupage_cree",
        ]

    @extend_schema_field(NiveauProjetSimpleSerializer(many=True))
    def get_niveaux(self, obj):
        niveaux = [n for n in obj.niveaux.all() if n.supprime_le is None]
        return NiveauProjetSimpleSerializer(sorted(niveaux, key=lambda n: n.ordre), many=True).data

    @extend_schema_field(serializers.BooleanField())
    def get_decoupage_cree(self, obj) -> bool:
        """Vrai dès que le tableau de démarrage a été appliqué : l'arbre existe."""
        annote = getattr(obj, "a_un_decoupage", None)
        return bool(annote) if annote is not None else obj.elements.exists()

    @extend_schema_field(serializers.BooleanField())
    def get_peut_renommer(self, obj) -> bool:
        request = self.context.get("request") if getattr(self, "context", None) else None
        user = getattr(request, "user", None) if request else None
        if not user or not getattr(user, "is_authenticated", False):
            return False
        from apps.core.droits import est_administrateur, est_dg

        return bool(est_dg(user) or est_administrateur(user))

    def get_maitre_ouvrage(self, obj) -> str:
        return obj.maitre_ouvrage or (obj.client.raison_sociale if obj.client_id else "")

    @extend_schema_field(ProfilEntrepriseSerializer(allow_null=True))
    def get_entreprise(self, obj):
        request = self.context.get("request")
        entreprise = entreprise_courante()
        if entreprise is None:
            return None
        return {
            "id": str(entreprise.pk),
            "raison_sociale": entreprise.raison_sociale,
            "slug": entreprise.slug,
            "logo_url": url_logo(entreprise, request),
        }

    def _get_indicateurs(self, obj) -> dict:
        cache_attr = "_indicateurs_temporels_cache"
        if not hasattr(obj, cache_attr):
            from apps.projets.services.indicateurs_temporels import indicateurs_temporels_projet

            ctx = getattr(self, "context", None)
            cal = ctx.get("calendrier") if ctx else None
            setattr(obj, cache_attr, indicateurs_temporels_projet(obj, calendrier=cal))
        return getattr(obj, cache_attr)

    @extend_schema_field(serializers.FloatField())
    def get_avancement_theorique(self, obj) -> float:
        return self._get_indicateurs(obj)["avancement_temporel"]

    @extend_schema_field(serializers.FloatField())
    def get_delta_retard(self, obj) -> float:
        return self._get_indicateurs(obj)["delta_retard"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request") if getattr(self, "context", None) else None
        user = getattr(request, "user", None) if request else None
        from apps.core.droits import peut_voir_montants

        if not peut_voir_montants(user, request):
            from apps.core.purger_montants import purger_montants_recursif

            data = purger_montants_recursif(data)
        return data


class EquipeCreationSerializer(serializers.Serializer):
    chef_projet_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    chef_projet_invite = ChefProjetInviteSerializer(required=False, allow_null=True, default=None)
    conducteur_travaux_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    conducteur_travaux_invite = ChefProjetInviteSerializer(
        required=False, allow_null=True, default=None
    )
    # Un seul chef de chantier par projet (règle du 29/10/2026) : la liste en garde au plus un.
    chefs_chantier_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list, max_length=1
    )
    visiteurs_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list
    )


class ProjetCreationSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    reference = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    nom = serializers.CharField(max_length=200)
    nature_projet = serializers.ChoiceField(
        choices=NatureProjet.choices, required=True, allow_blank=False
    )
    # Un code des référentiels (plateforme + entreprise) — voir `validate_type_projet`.
    type_projet = serializers.CharField(
        max_length=60, required=False, default=TypeProjet.BATIMENT_RESIDENTIEL
    )
    statut = serializers.ChoiceField(
        choices=StatutProjet.choices, required=False, default=StatutProjet.EN_ATTENTE
    )
    client = serializers.PrimaryKeyRelatedField(queryset=Tiers.objects.all(), required=False)
    client_id = serializers.UUIDField(required=False, allow_null=True)
    maitre_ouvrage = serializers.CharField(max_length=200, required=False)
    maitre_oeuvre = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )
    ville = serializers.CharField(max_length=100)
    quartier = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    date_debut_prevue = serializers.DateField(required=False, allow_null=True)
    date_fin_prevue = serializers.DateField(required=False, allow_null=True)
    budget_initial_montant = serializers.IntegerField(
        min_value=0, required=False, allow_null=True, default=None
    )
    budget_contractuel_initial = serializers.IntegerField(
        min_value=0, required=False, allow_null=True, default=None
    )
    duree_contractuelle_annees = serializers.IntegerField(
        min_value=0, max_value=100, required=False, allow_null=True, default=None
    )
    duree_contractuelle_mois = serializers.IntegerField(
        min_value=0, max_value=1200, required=False, allow_null=True, default=None
    )
    duree_contractuelle_jours = serializers.IntegerField(
        min_value=0, max_value=36500, required=False, allow_null=True, default=None
    )
    date_debut_contractuelle = serializers.DateField(required=False, allow_null=True, default=None)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    informations_complementaires = serializers.JSONField(required=False)

    # Le découpage ne se saisit plus ici : une fois le projet créé, le tableau de démarrage le
    # propose, pré-rempli par le modèle du type de projet (`POST /projets/{id}/decoupage/`).

    # Équipe (Étape 3) — groupée ou à plat
    equipe = EquipeCreationSerializer(required=False, allow_null=True, default=None)

    # Champs à plat pour rétrocompatibilité
    chef_projet_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    chef_projet_invite = ChefProjetInviteSerializer(required=False, allow_null=True, default=None)
    conducteur_travaux_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    conducteur_travaux_invite = ChefProjetInviteSerializer(
        required=False, allow_null=True, default=None
    )
    chefs_chantier_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list, max_length=1
    )
    visiteurs_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list
    )

    def validate_budget_initial_montant(self, value):
        request = self.context.get("request") if getattr(self, "context", None) else None
        from apps.core.purger_montants import valider_ecriture_montant

        return valider_ecriture_montant(value, request=request, champ="budget_initial_montant")

    def validate_budget_contractuel_initial(self, value):
        request = self.context.get("request") if getattr(self, "context", None) else None
        from apps.core.purger_montants import valider_ecriture_montant

        return valider_ecriture_montant(value, request=request, champ="budget_contractuel_initial")

    def _responsable_coherent(self, value, role_projet):
        """Règle du 16/10/2026 : le CP (ou CT) désigné a ce rôle sur la plateforme."""
        if value:
            from apps.projets.serializers.affectation import verifier_role_coherent

            user = Utilisateur.objects.filter(pk=value).select_related("role").first()
            # Le DG garde son refus dédié (422, DgNonAssignableCommeCp), posé plus loin.
            if user is not None and not (user.is_dg or user.is_owner):
                try:
                    verifier_role_coherent(user, role_projet)
                except serializers.ValidationError as exc:
                    raise serializers.ValidationError(exc.detail["role_projet"]) from exc
        return value

    def validate_chef_projet_id(self, value):
        return self._responsable_coherent(value, RoleProjet.CHEF_PROJET)

    def validate_conducteur_travaux_id(self, value):
        return self._responsable_coherent(value, RoleProjet.CONDUCTEUR_TRAVAUX)

    def validate_type_projet(self, value: str) -> str:
        from apps.projets.services.referentiels import code_type_projet_valide

        if not code_type_projet_valide(value):
            raise serializers.ValidationError(
                _("Choisissez une catégorie d'ouvrage dans la liste, ou ajoutez-la.")
            )
        return value

    def validate_informations_complementaires(self, value):
        return valider_informations_complementaires(value)

    def validate(self, attrs):
        request = self.context.get("request") if getattr(self, "context", None) else None
        from apps.core.droits import peut_voir_montants

        if not peut_voir_montants(getattr(request, "user", None) if request else None, request):
            if "budget_initial_montant" in attrs and attrs["budget_initial_montant"] is None:
                attrs.pop("budget_initial_montant")
            if (
                "budget_contractuel_initial" in attrs
                and attrs["budget_contractuel_initial"] is None
            ):
                attrs.pop("budget_contractuel_initial")

        client_id = attrs.pop("client_id", serializers.empty)
        if client_id is not serializers.empty:
            if client_id is None:
                attrs["client"] = None
            else:
                tiers_client = Tiers.objects.filter(pk=client_id).first()
                if tiers_client is None:
                    raise serializers.ValidationError(
                        {"client_id": _("Le maître d'ouvrage sélectionné est introuvable.")}
                    )
                attrs["client"] = tiers_client
                attrs["maitre_ouvrage"] = tiers_client.raison_sociale
        elif "client" in attrs and "maitre_ouvrage" in attrs:
            raise serializers.ValidationError(
                {
                    "maitre_ouvrage": _(
                        "Envoyez le nom du maître d'ouvrage ou un client, pas les deux."
                    )
                }
            )
        elif "maitre_ouvrage" in attrs and "client" not in attrs:
            nom_moa = (attrs.get("maitre_ouvrage") or "").strip()
            if nom_moa:
                from apps.core.enums import RoleTiersChoix

                candidats = list(
                    Tiers.objects.filter(raison_sociale__iexact=nom_moa).prefetch_related("roles")
                )
                tiers_trouve = next(
                    (
                        t
                        for t in candidats
                        if any(r.role == RoleTiersChoix.CLIENT_MOA for r in t.roles.all())
                    ),
                    candidats[0] if candidats else None,
                )
                if tiers_trouve is not None:
                    attrs["client"] = tiers_trouve
        if self.instance is None and not attrs.get("maitre_ouvrage") and not attrs.get("client"):
            raise serializers.ValidationError({"maitre_ouvrage": _("Ce champ est obligatoire.")})
        if self.instance is not None:
            if "date_debut_baseline" in self.initial_data or "date_fin_baseline" in self.initial_data:
                raise serializers.ValidationError(
                    {"date_debut_baseline": _("La Baseline v0 est immuable et ne peut être modifiée.")}
                )
            if (
                (
                    "date_debut_prevue" in self.initial_data
                    and self.instance.date_debut_prevue is not None
                    and attrs.get("date_debut_prevue") != self.instance.date_debut_prevue
                )
                or (
                    "date_fin_prevue" in self.initial_data
                    and self.instance.date_fin_prevue is not None
                    and attrs.get("date_fin_prevue") != self.instance.date_fin_prevue
                )
            ):
                raise serializers.ValidationError(
                    {
                        "date_fin_prevue": _(
                            "La modification des dates prévisionnelles requiert un motif et une justification (RG-11). "
                            "Veuillez utiliser la route dédiée : POST /api/v1/projets/{id}/reprogrammer/."
                        )
                    }
                )
            if "nom" in attrs and attrs["nom"] != self.instance.nom:
                from rest_framework.exceptions import PermissionDenied

                from apps.core.droits import est_administrateur, est_dg

                request = self.context.get("request") if getattr(self, "context", None) else None
                user = getattr(request, "user", None) if request else None
                if not (est_dg(user) or est_administrateur(user)):
                    msg = (
                        "Seuls le Directeur Général et l'administrateur de "
                        "l'entreprise peuvent renommer un projet."
                    )
                    raise PermissionDenied(msg)
            non_modifiables = {
                "equipe",
                "chefs_chantier_ids",
                "visiteurs_ids",
                "chef_projet_invite",
                "conducteur_travaux_invite",
            }
            erreurs = {
                champ: _(
                    "Champ réservé à la création. "
                    "Pour l'équipe, utilisez les routes d'affectations."
                )
                for champ in non_modifiables
                if champ in self.initial_data
            }
            if erreurs:
                raise serializers.ValidationError(erreurs)
            if "reference" in attrs and not attrs["reference"].strip():
                raise serializers.ValidationError(
                    {"reference": _("La référence ne peut être vide.")}
                )
            responsables = {
                "chef_projet_id": attrs.get("chef_projet_id", self.instance.chef_projet_id),
                "conducteur_travaux_id": attrs.get(
                    "conducteur_travaux_id", self.instance.conducteur_travaux_id
                ),
            }
            if (
                responsables["chef_projet_id"]
                and responsables["conducteur_travaux_id"]
                and responsables["chef_projet_id"] == responsables["conducteur_travaux_id"]
            ):
                raise serializers.ValidationError(
                    {"conducteur_travaux_id": _("Les responsables doivent être distincts.")}
                )
            for champ, pk in responsables.items():
                if champ not in attrs or pk is None:
                    continue
                if not Utilisateur.objects.filter(
                    pk=pk,
                    is_active=True,
                    statut__in=[StatutUtilisateur.ACTIF, StatutUtilisateur.INVITE],
                ).exists():
                    raise serializers.ValidationError(
                        {champ: _("Utilisateur introuvable ou inactif.")}
                    )
                role = (
                    RoleProjet.CHEF_PROJET
                    if champ == "chef_projet_id"
                    else RoleProjet.CONDUCTEUR_TRAVAUX
                )
                if (
                    AffectationProjet.objects.filter(
                        projet=self.instance,
                        utilisateur_id=pk,
                        est_actif=True,
                    )
                    .exclude(role_projet=role)
                    .exists()
                ):
                    raise serializers.ValidationError(
                        {champ: _("Ce membre occupe déjà un autre rôle sur le projet.")}
                    )
        debut = attrs.get(
            "date_debut_prevue", self.instance.date_debut_prevue if self.instance else None
        )
        fin = attrs.get("date_fin_prevue", self.instance.date_fin_prevue if self.instance else None)
        if debut and fin and fin <= debut:
            raise serializers.ValidationError(
                {"date_fin_prevue": _("La date de fin doit être postérieure à la date de début.")}
            )

        # Contrôle d'unicité de la référence si fournie
        ref = attrs.get("reference")
        if ref and str(ref).strip():
            ref_clean = str(ref).strip()
            qs_ref = Projet.objects.filter(reference=ref_clean)
            if self.instance:
                qs_ref = qs_ref.exclude(pk=self.instance.pk)
            if qs_ref.exists():
                raise serializers.ValidationError(
                    {"reference": _("Cette référence de projet est déjà utilisée.")}
                )

        # Fusion de l'objet equipe s'il est spécifié
        equipe = attrs.get("equipe")
        if equipe:
            for cle in [
                "chef_projet_id",
                "chef_projet_invite",
                "conducteur_travaux_id",
                "conducteur_travaux_invite",
                "chefs_chantier_ids",
                "visiteurs_ids",
            ]:
                if equipe.get(cle) is not None and not attrs.get(cle):
                    attrs[cle] = equipe[cle]

        if (
            self.instance is None
            and attrs.get("chef_projet_id")
            and attrs.get("chef_projet_invite")
        ):
            raise serializers.ValidationError(
                {
                    "chef_projet": _(
                        "Veuillez spécifier soit chef_projet_id, "
                        "soit chef_projet_invite, pas les deux."
                    )
                }
            )

        # Le DG ne tient aucune fonction sur un chantier (décision du 14/10/2026) :
        # ni chef de projet, ni conducteur de travaux, ni chef de chantier.
        introuvables = {
            "chef_projet_id": _("Utilisateur introuvable."),
            "conducteur_travaux_id": _("Conducteur de travaux introuvable."),
        }
        for champ, message in introuvables.items():
            pk = attrs.get(champ)
            if not pk:
                continue
            cible = Utilisateur.objects.filter(id=pk, supprime_le__isnull=True).first()
            if cible is None:
                raise serializers.ValidationError({champ: message})
            verifier_affectable(cible)
        if self.instance is None:
            for invite in (attrs.get("chef_projet_invite"), attrs.get("conducteur_travaux_invite")):
                if invite:
                    email = invite.get("email", "").strip().lower()
                    verifier_affectable(
                        Utilisateur.objects.filter(
                            email__iexact=email, supprime_le__isnull=True
                        ).first()
                    )
            for pk in [*attrs.get("chefs_chantier_ids", []), *attrs.get("visiteurs_ids", [])]:
                verifier_affectable(
                    Utilisateur.objects.filter(pk=pk, supprime_le__isnull=True).first()
                )

        if self.instance is None:
            # Tous les UUID sont résolus dans l'entreprise courante.
            membres = {
                "chef_projet_id": [attrs["chef_projet_id"]] if attrs.get("chef_projet_id") else [],
                "conducteur_travaux_id": (
                    [attrs["conducteur_travaux_id"]] if attrs.get("conducteur_travaux_id") else []
                ),
                "chefs_chantier_ids": attrs.get("chefs_chantier_ids", []),
                "visiteurs_ids": attrs.get("visiteurs_ids", []),
            }
            ids = {pk for valeurs in membres.values() for pk in valeurs}
            disponibles = set(
                Utilisateur.objects.filter(
                    pk__in=ids,
                    is_active=True,
                    statut__in=[StatutUtilisateur.ACTIF, StatutUtilisateur.INVITE],
                ).values_list("pk", flat=True)
            )
            erreurs = {
                champ: _("Un membre est introuvable ou inactif dans cette entreprise.")
                for champ, valeurs in membres.items()
                if set(valeurs) - disponibles
            }
            if erreurs:
                raise serializers.ValidationError(erreurs)
            vus = set()
            for champ, valeurs in membres.items():
                if vus.intersection(valeurs):
                    raise serializers.ValidationError(
                        {champ: _("Un utilisateur ne peut occuper qu'un rôle par projet.")}
                    )
                vus.update(valeurs)

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get("request")
        user_connecte = getattr(request, "user", None)

        validated_data.pop("equipe", None)
        chefs_chantier_ids = validated_data.pop("chefs_chantier_ids", [])
        visiteurs_ids = validated_data.pop("visiteurs_ids", [])

        conducteur_travaux_id = validated_data.pop("conducteur_travaux_id", None)
        conducteur_travaux_invite = validated_data.pop("conducteur_travaux_invite", None)
        chef_projet_id = validated_data.pop("chef_projet_id", None)
        chef_projet_invite = validated_data.pop("chef_projet_invite", None)

        # Référence automatique si non renseignée
        reference = validated_data.pop("reference", None)
        if not reference or not str(reference).strip():
            reference = generer_reference_projet()
        else:
            reference = str(reference).strip()

        # 1. Résolution Chef de Projet (optionnel)
        chef_projet = None
        if chef_projet_id:
            chef_projet = Utilisateur.objects.get(id=chef_projet_id)
        elif chef_projet_invite:
            email_invite = chef_projet_invite["email"].strip().lower()
            chef_projet = Utilisateur.objects.filter(email__iexact=email_invite).first()
            if not chef_projet:
                chef_projet = Utilisateur.objects.create(
                    email=email_invite,
                    nom=chef_projet_invite["nom"].strip(),
                    prenom=chef_projet_invite["prenom"].strip(),
                    telephone=chef_projet_invite.get("telephone", "").strip(),
                    role_global=RoleGlobal.CHEF_PROJET,
                    statut=StatutUtilisateur.INVITE,
                )

        # 2. Résolution Conducteur de Travaux (optionnel, distinct du CP)
        conducteur_travaux = None
        if conducteur_travaux_id:
            conducteur_travaux = Utilisateur.objects.get(id=conducteur_travaux_id)
        elif conducteur_travaux_invite:
            email_invite_ct = conducteur_travaux_invite["email"].strip().lower()
            conducteur_travaux = Utilisateur.objects.filter(email__iexact=email_invite_ct).first()
            if not conducteur_travaux:
                conducteur_travaux = Utilisateur.objects.create(
                    email=email_invite_ct,
                    nom=conducteur_travaux_invite["nom"].strip(),
                    prenom=conducteur_travaux_invite["prenom"].strip(),
                    telephone=conducteur_travaux_invite.get("telephone", "").strip(),
                    role_global=RoleGlobal.CONDUCTEUR_TRAVAUX,
                    statut=StatutUtilisateur.INVITE,
                )

        hote = request.get_host() if request else None

        with transaction.atomic():
            projet = Projet.objects.create(
                reference=reference,
                cree_par=user_connecte,
                chef_projet=chef_projet,
                conducteur_travaux=conducteur_travaux,
                **validated_data,
            )

            # Invitation du Chef de Projet si invité à la volée
            if chef_projet and chef_projet_invite:
                creer_invitation(
                    email=chef_projet.email,
                    role_propose=RoleGlobal.CHEF_PROJET,
                    nom=f"{chef_projet.prenom} {chef_projet.nom}".strip(),
                    emetteur=(
                        user_connecte if user_connecte and user_connecte.is_authenticated else None
                    ),
                    hote=hote,
                    nom_projet=projet.nom,
                    projet_id=projet.id,
                )

            # Affectation du Chef de Projet (rôle CHEF_PROJET) si spécifié
            if chef_projet:
                AffectationProjet.objects.get_or_create(
                    utilisateur=chef_projet,
                    projet=projet,
                    defaults={
                        "role_projet": RoleProjet.CHEF_PROJET,
                        "est_actif": True,
                        "cree_par": user_connecte,
                    },
                )

            # Affectation et invitation éventuelle du Conducteur de Travaux
            if conducteur_travaux:
                if conducteur_travaux_invite:
                    creer_invitation(
                        email=conducteur_travaux.email,
                        role_propose=RoleGlobal.CONDUCTEUR_TRAVAUX,
                        nom=f"{conducteur_travaux.prenom} {conducteur_travaux.nom}".strip(),
                        emetteur=(
                            user_connecte
                            if user_connecte and user_connecte.is_authenticated
                            else None
                        ),
                        hote=hote,
                        nom_projet=projet.nom,
                        projet_id=projet.id,
                    )

                AffectationProjet.objects.get_or_create(
                    utilisateur=conducteur_travaux,
                    projet=projet,
                    defaults={
                        "role_projet": RoleProjet.CONDUCTEUR_TRAVAUX,
                        "est_actif": True,
                        "cree_par": user_connecte,
                    },
                )

            # Affectation des Chefs de Chantier
            for cc_id in chefs_chantier_ids:
                try:
                    cc_user = Utilisateur.objects.get(id=cc_id)
                    AffectationProjet.objects.get_or_create(
                        utilisateur=cc_user,
                        projet=projet,
                        defaults={
                            "role_projet": RoleProjet.CHEF_CHANTIER,
                            "est_actif": True,
                            "cree_par": user_connecte,
                        },
                    )
                except Utilisateur.DoesNotExist:
                    pass

            # Affectation des Visiteurs
            for vis_id in visiteurs_ids:
                try:
                    vis_user = Utilisateur.objects.get(id=vis_id)
                    AffectationProjet.objects.get_or_create(
                        utilisateur=vis_user,
                        projet=projet,
                        defaults={
                            "role_projet": RoleProjet.VISITEUR,
                            "est_actif": True,
                            "cree_par": user_connecte,
                        },
                    )
                except Utilisateur.DoesNotExist:
                    pass

        return projet

    @transaction.atomic
    def update(self, instance, validated_data):
        # Sérialise les changements de responsables concurrents sur ce projet.
        instance = Projet.objects.select_for_update().get(pk=instance.pk)
        if "client" in validated_data and validated_data["client"] is not None:
            if not validated_data.get("maitre_ouvrage"):
                validated_data["maitre_ouvrage"] = validated_data["client"].raison_sociale
        elif "maitre_ouvrage" in validated_data and "client" not in validated_data:
            instance.client = None
        user = getattr(self.context.get("request"), "user", None)
        for champ, role in (
            ("chef_projet_id", RoleProjet.CHEF_PROJET),
            ("conducteur_travaux_id", RoleProjet.CONDUCTEUR_TRAVAUX),
        ):
            if champ not in validated_data:
                continue
            nouveau_id = validated_data.pop(champ)
            ancien_id = getattr(instance, champ)
            if ancien_id != nouveau_id and ancien_id:
                AffectationProjet.objects.filter(
                    projet=instance,
                    utilisateur_id=ancien_id,
                    role_projet=role,
                ).update(est_actif=False)
            setattr(instance, champ, nouveau_id)
            if nouveau_id:
                affecter_collaborateur_projet(
                    projet=instance,
                    utilisateur=Utilisateur.objects.get(pk=nouveau_id),
                    role_projet=role,
                    modifie_par=user,
                )
        ancien_nom = instance.nom
        ancien_budget = instance.budget_initial_montant
        ancien_cadre = {
            "budget_contractuel_initial": instance.budget_contractuel_initial,
            "duree_contractuelle_annees": instance.duree_contractuelle_annees,
            "duree_contractuelle_mois": instance.duree_contractuelle_mois,
            "duree_contractuelle_jours": instance.duree_contractuelle_jours,
            "date_debut_contractuelle": (
                instance.date_debut_contractuelle.isoformat()
                if instance.date_debut_contractuelle
                else None
            ),
        }
        if "informations_complementaires" in validated_data:
            from apps.core.droits import peut_voir_montants
            from apps.projets.services.informations_complementaires import (
                fusionner_informations_protegeant_montants,
            )

            request = self.context.get("request") if getattr(self, "context", None) else None
            existant = (
                instance.informations_complementaires
                if isinstance(instance.informations_complementaires, dict)
                else {}
            )
            validated_data["informations_complementaires"] = (
                fusionner_informations_protegeant_montants(
                    existant,
                    validated_data["informations_complementaires"],
                    montants_visibles=peut_voir_montants(
                        getattr(request, "user", None) if request else None,
                        request,
                    ),
                )
            )
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        if "nom" in validated_data and ancien_nom != instance.nom:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            request = self.context.get("request") if getattr(self, "context", None) else None
            user = getattr(request, "user", None) if request else None
            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="projet",
                entite_id=instance.pk,
                utilisateur_id=user.pk if user and user.is_authenticated else None,
                valeur_avant={"nom": ancien_nom},
                valeur_apres={"nom": instance.nom},
                adresse_ip=getattr(request, "META", {}).get("REMOTE_ADDR") if request else None,
                appareil=getattr(request, "META", {}).get("HTTP_USER_AGENT", "") if request else "",
            )
        if (
            "budget_initial_montant" in validated_data
            and ancien_budget != instance.budget_initial_montant
        ):
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            request = self.context.get("request") if getattr(self, "context", None) else None
            user = getattr(request, "user", None) if request else None
            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="projet",
                entite_id=instance.pk,
                utilisateur_id=user.pk if user and user.is_authenticated else None,
                valeur_avant={"budget_initial_montant": ancien_budget},
                valeur_apres={"budget_initial_montant": instance.budget_initial_montant},
                adresse_ip=getattr(request, "META", {}).get("REMOTE_ADDR") if request else None,
                appareil=getattr(request, "META", {}).get("HTTP_USER_AGENT", "") if request else "",
            )
        nouveau_cadre = {
            "budget_contractuel_initial": instance.budget_contractuel_initial,
            "duree_contractuelle_annees": instance.duree_contractuelle_annees,
            "duree_contractuelle_mois": instance.duree_contractuelle_mois,
            "duree_contractuelle_jours": instance.duree_contractuelle_jours,
            "date_debut_contractuelle": (
                instance.date_debut_contractuelle.isoformat()
                if instance.date_debut_contractuelle
                else None
            ),
        }
        if nouveau_cadre != ancien_cadre:
            from apps.audit.services import journaliser
            from apps.core.enums import ActionAudit

            request = self.context.get("request") if getattr(self, "context", None) else None
            user = getattr(request, "user", None) if request else None
            journaliser(
                action=ActionAudit.MODIFICATION,
                type_entite="projet",
                entite_id=instance.pk,
                utilisateur_id=user.pk if user and user.is_authenticated else None,
                valeur_avant=ancien_cadre,
                valeur_apres=nouveau_cadre,
                adresse_ip=getattr(request, "META", {}).get("REMOTE_ADDR") if request else None,
                appareil=getattr(request, "META", {}).get("HTTP_USER_AGENT", "") if request else "",
            )
        return instance
