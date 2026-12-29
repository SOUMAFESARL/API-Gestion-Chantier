"""API du journal complet, sous /api/v1/chantier/."""

from copy import deepcopy
from datetime import timedelta

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.chantier.models import AlerteJournal
from apps.chantier.permissions import (
    PeutApprouverRapports,
    PeutConsulterRapports,
    PeutRedigerRapports,
    PeutValiderRapports,
)
from apps.chantier.selectors.journal import (
    document,
    existant,
    filtre_journaux,
    journal_periode,
    journaux_visibles,
    pour_auteur,
    preparation,
    projets_visibles,
    reference,
)
from apps.chantier.serializers.journal import (
    AlerteJournalSerializer,
    FiltresJournalSerializer,
    RejetJournalSerializer,
    SaisieJournalSerializer,
    SignatureJournalSerializer,
    SynchronisationJournalSerializer,
    VerificationConflitsSerializer,
)
from apps.chantier.services.equipes_journal import detecter_conflits_equipes
from apps.chantier.services.fonctions import projets_ids_avec_permission_chantier
from apps.chantier.services.hors_ligne import paquet_hors_ligne, synchroniser
from apps.chantier.services.journal import (
    alerter_journal,
    aujourdhui,
    creer_journal,
    est_jour_ouvre_entreprise,
    jours_saisissables_ouvres,
    jours_saisissables_projet,
    modifier_journal,
    rejeter_journal,
    signer_journal,
    soumettre_journal,
    statut_journal,
    supprimer_brouillon,
)
from apps.chantier.services.pdf_journal import generer_pdf_journal_chantier
from apps.chantier.services.relance import ETAPE_EXTERNE, horaires_relance_jour
from apps.core.droits import est_dg


def filtres(request):
    serializer = FiltresJournalSerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _filtrer_selon_lecture(request, qs):
    user = request.user
    if getattr(user, "is_superuser", False) or est_dg(user):
        return qs
    projets_lecture = projets_ids_avec_permission_chantier(
        user, "chantier.lire", request=request
    )
    return qs.filter(Q(rapport__projet_id__in=projets_lecture) | Q(rapport__auteur=user))


def charger_journal(request, pk):
    qs = _filtrer_selon_lecture(request, pour_auteur(journaux_visibles(request), request.user))
    return get_object_or_404(qs, rapport_id=pk)


def charge_autorisee(request, charge):
    """Masque tout tarif résiduel dans les rapports historiques (E-11)."""
    from apps.core.droits import peut_voir_montants

    if peut_voir_montants(request.user, request):
        return charge
    charge = deepcopy(charge)

    def masquer(valeur):
        if isinstance(valeur, dict):
            for cle, contenu in valeur.items():
                if cle == "prix_unitaire":
                    valeur[cle] = None
                else:
                    masquer(contenu)
        elif isinstance(valeur, list):
            for contenu in valeur:
                masquer(contenu)

    masquer(charge)
    return charge


class JournalRapportsView(APIView):
    def get_permissions(self):
        return [
            IsAuthenticated(),
            PeutRedigerRapports()
            if self.request.method == "POST"
            else (PeutConsulterRapports | PeutRedigerRapports)(),
        ]

    @extend_schema(
        tags=["Journal de chantier"],
        parameters=[FiltresJournalSerializer],
        responses=OpenApiTypes.OBJECT,
        summary="Lister les rapports du journal",
        operation_id="journal_rapports_liste",
    )
    def get(self, request):
        params = filtres(request)
        qs = filtre_journaux(
            _filtrer_selon_lecture(request, pour_auteur(journaux_visibles(request), request.user)),
            params,
            request.user,
        )
        qs = qs.defer("saisie", "photographie").prefetch_related(None)
        jour_cible = params.get("date") or aujourdhui()
        regime_rotation = "STANDARD"
        postes_travail: list[dict] = []
        if params.get("projet"):
            # Pour un chantier précis, la fenêtre suit la même règle que l'enregistrement :
            # jamais avant le premier jour qui attend un rapport.
            from apps.projets.models.calendrier import CalendrierProjet, SemaineType
            from apps.projets.services.calendrier_ouvre import calendrier_projet

            projet = get_object_or_404(projets_visibles(request), pk=params["projet"])
            jours = jours_saisissables_projet(
                projet, conserver=qs.values_list("rapport__date_rapport", flat=True)
            )
            est_ouvre = calendrier_projet(projet, jour_cible, jour_cible).est_ouvre(jour_cible)
            cal_proj = CalendrierProjet.objects.filter(
                projet=projet, supprime_le__isnull=True
            ).first()
            if cal_proj is not None:
                regime_rotation = cal_proj.regime_rotation
                postes_travail = cal_proj.postes_normalises()
            else:
                horaires = SemaineType.courante().horaires_du_jour(jour_cible)
                postes_travail = [
                    {
                        "code": "JOUR",
                        "poste_journal": "JOURNEE",
                        "libelle": "Poste de jour",
                        "debut": str(horaires["heure_debut"]),
                        "fin": str(horaires["heure_fin"]),
                        "chevauche_minuit": bool(horaires["chevauche_minuit"]),
                    }
                ]
        else:
            jours = jours_saisissables_ouvres()
            est_ouvre = est_jour_ouvre_entreprise(jour_cible)
        return Response(
            {
                "aujourdhui": aujourdhui().isoformat(),
                "est_jour_ouvre": est_ouvre,
                "regime_rotation": regime_rotation,
                "postes_travail": postes_travail,
                "jours_saisissables": [d.isoformat() for d in jours],
                "resultats": [
                    {
                        "id": str(j.rapport_id),
                        "projet_id": str(j.rapport.projet_id),
                        "date": j.rapport.date_rapport.isoformat(),
                        "poste": getattr(j.rapport, "poste", "JOURNEE") or "JOURNEE",
                        "statut": statut_journal(j),
                        "enregistre_le": j.modifie_le.isoformat(),
                    }
                    for j in qs
                ],
            }
        )

    @extend_schema(
        tags=["Journal de chantier"],
        request=SaisieJournalSerializer,
        responses={201: OpenApiTypes.OBJECT},
        summary="Créer le brouillon complet d'un chantier",
    )
    def post(self, request):
        serializer = SaisieJournalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        projet = get_object_or_404(
            projets_visibles(request), pk=serializer.validated_data["projet_id"]
        )
        self.check_object_permissions(request, projet)
        journal = creer_journal(
            projet=projet,
            utilisateur=request.user,
            jour=serializer.validated_data["date"],
            data=request.data,
        )
        return Response(
            charge_autorisee(request, existant(journal)), status=status.HTTP_201_CREATED
        )


class JournalPreparationView(APIView):
    permission_classes = [IsAuthenticated, PeutRedigerRapports | PeutConsulterRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        parameters=[FiltresJournalSerializer],
        responses=OpenApiTypes.OBJECT,
        summary="Préparer la saisie : feuilles, équipes, météo, prévisions et brouillon",
    )
    def get(self, request):
        params = filtres(request)
        if "projet" not in params or "date" not in params:
            raise ValidationError("projet et date sont requis.")
        projet = get_object_or_404(projets_visibles(request), pk=params["projet"])
        self.check_object_permissions(request, projet)
        poste = params.get("poste") or "JOURNEE"
        qs = journaux_visibles(request).filter(rapport__projet=projet, rapport__auteur=request.user)
        journal = qs.filter(rapport__date_rapport=params["date"], rapport__poste=poste).first()
        precedent = (
            journaux_visibles(request)
            .filter(rapport__projet=projet)
            .filter(
                Q(rapport__date_rapport__lt=params["date"])
                | Q(rapport__date_rapport=params["date"])
            )
            .exclude(rapport__date_rapport=params["date"], rapport__poste=poste)
            .exclude(rapport__statut="BROUILLON")
            .order_by("-rapport__date_rapport", "-rapport__soumis_le")
            .first()
        )
        return Response(
            charge_autorisee(
                request,
                preparation(
                    projet,
                    params["date"],
                    journal=journal,
                    precedent=precedent,
                    utilisateur=request.user,
                    poste=poste,
                ),
            )
        )


class JournalHorsLigneView(APIView):
    """Le paquet sans réseau : la journée et le lendemain, les listes et les limites."""

    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        parameters=[FiltresJournalSerializer],
        responses=OpenApiTypes.OBJECT,
        summary="Télécharger la journée et le lendemain pour saisir sans réseau",
    )
    def get(self, request):
        params = filtres(request)
        if "projet" not in params:
            raise ValidationError("projet est requis.")
        projet = get_object_or_404(projets_visibles(request), pk=params["projet"])
        self.check_object_permissions(request, projet)
        poste = params.get("poste") or "JOURNEE"
        journaux = journaux_visibles(request).filter(
            rapport__projet=projet, rapport__auteur=request.user
        )
        paquet = paquet_hors_ligne(
            projet, params.get("date") or aujourdhui(), request.user, journaux, poste=poste
        )
        return Response(charge_autorisee(request, paquet))


class JournalVerificationConflitsView(APIView):
    """Vérifie à chaud les conflits de pointage d'équipes inter-journaux ou double poste."""

    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=VerificationConflitsSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Détecter les conflits d'équipes avant soumission",
    )
    def post(self, request):
        serializer = VerificationConflitsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        donnees = serializer.validated_data
        projet = get_object_or_404(projets_visibles(request), pk=donnees["projet_id"])
        self.check_object_permissions(request, projet)
        conflits = detecter_conflits_equipes(
            donnees.get("equipes", []),
            projet=projet,
            jour=donnees["date"],
            poste=donnees.get("poste") or "JOURNEE",
            auteur=request.user,
            rapport_exclu_id=donnees.get("rapport_id"),
            utilisateur_lecteur=request.user,
        )
        return Response({"conflits": conflits})


class JournalSynchroniserView(APIView):
    """L'envoi au retour du réseau : seules les lignes devenues invalides sont refusées."""

    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=SynchronisationJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Envoyer la saisie faite sans réseau",
    )
    def post(self, request):
        serializer = SynchronisationJournalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        saisie = serializer.data["saisie"]
        projet = get_object_or_404(projets_visibles(request), pk=saisie["projet_id"])
        self.check_object_permissions(request, projet)
        resultat = synchroniser(
            projet=projet,
            utilisateur=request.user,
            saisie=saisie,
            soumettre=serializer.validated_data["soumettre"],
        )
        journal = resultat["journal"]
        soumis = statut_journal(journal) not in ("BROUILLON", "REJETE")
        return Response(
            charge_autorisee(
                request,
                {
                    "rapport": existant(journal),
                    "soumis": soumis,
                    "reference": reference(journal) if soumis else None,
                    "lignes_refusees": resultat["lignes_refusees"],
                    "erreurs_soumission": resultat["erreurs_soumission"],
                },
            )
        )


class JournalRapportDetailView(APIView):
    def get_permissions(self):
        return [
            IsAuthenticated(),
            (PeutConsulterRapports | PeutRedigerRapports)()
            if self.request.method in ("GET", "HEAD", "OPTIONS")
            else PeutRedigerRapports(),
        ]

    @extend_schema(
        tags=["Journal de chantier"],
        responses=OpenApiTypes.OBJECT,
        summary="Lire toutes les rubriques du rapport",
        operation_id="journal_rapport_detail",
    )
    def get(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        return Response(charge_autorisee(request, document(journal)))

    @extend_schema(
        tags=["Journal de chantier"],
        request=SaisieJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Modifier partiellement un brouillon ou un rapport rejeté",
    )
    def patch(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        journal = modifier_journal(journal=journal, utilisateur=request.user, data=request.data)
        return Response(charge_autorisee(request, existant(journal)))

    @extend_schema(
        tags=["Journal de chantier"],
        responses={204: None},
        summary="Supprimer logiquement un brouillon de l'auteur",
    )
    def delete(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        supprimer_brouillon(journal=journal, utilisateur=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class JournalRapportPdfView(APIView):
    """Téléchargement du PDF officiel du journal de chantier (image fidèle de l'écran)."""

    permission_classes = [IsAuthenticated, PeutConsulterRapports | PeutRedigerRapports]

    @extend_schema(responses={(200, "application/pdf"): OpenApiTypes.BINARY})
    def get(self, request, pk):
        journal = charger_journal(request, pk)
        pdf_bytes = generer_pdf_journal_chantier(journal.rapport, journal)
        ref = reference(journal) or f"RPT-{journal.rapport.date_rapport:%Y%m%d}"
        nom_fichier = f"rapport-journalier-{ref}.pdf"
        reponse = HttpResponse(pdf_bytes, content_type="application/pdf")
        reponse["Content-Disposition"] = f'attachment; filename="{nom_fichier}"'
        reponse["Cache-Control"] = "no-store"
        return reponse


class JournalDraftView(APIView):
    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=SaisieJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Autosauvegarder le brouillon (PATCH)",
    )
    def patch(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        journal = modifier_journal(journal=journal, utilisateur=request.user, data=request.data)
        return Response(charge_autorisee(request, existant(journal)))


class JournalSoumettreView(APIView):
    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=SaisieJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Enregistrer et soumettre atomiquement le rapport",
    )
    def post(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        journal = soumettre_journal(journal=journal, utilisateur=request.user, data=request.data)
        return Response({"id": str(journal.rapport_id), "reference": reference(journal)})


class JournalValiderView(APIView):
    permission_classes = [IsAuthenticated, PeutValiderRapports]
    etape = "VALIDATION"

    @extend_schema(
        tags=["Journal de chantier"],
        request=SignatureJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Signer le rapport à l'étape de validation",
    )
    def post(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        serializer = SignatureJournalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        journal = signer_journal(
            journal=journal,
            utilisateur=request.user,
            etape=self.etape,
            commentaire=serializer.validated_data["commentaire"],
            arbitrage_conflit=serializer.validated_data.get("arbitrage_conflit", ""),
        )
        return Response(charge_autorisee(request, document(journal)))


class JournalApprouverView(JournalValiderView):
    etape = "APPROBATION"
    permission_classes = [IsAuthenticated, PeutApprouverRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=SignatureJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Approuver le rapport après validation",
    )
    def post(self, request, pk):
        return super().post(request, pk)


class JournalRejeterView(APIView):
    permission_classes = [IsAuthenticated, PeutValiderRapports | PeutApprouverRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=RejetJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Rejeter à l'étape attendue du circuit avec motif",
    )
    def post(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        serializer = RejetJournalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        journal = rejeter_journal(
            journal=journal, utilisateur=request.user, motif=serializer.validated_data["motif"]
        )
        return Response(charge_autorisee(request, document(journal)))


class JournalAlertesView(APIView):
    permission_classes = [IsAuthenticated, PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=AlerteJournalSerializer,
        responses=OpenApiTypes.OBJECT,
        summary="Enregistrer une alerte interne dédupliquée pour les signataires",
    )
    def post(self, request, pk):
        journal = charger_journal(request, pk)
        self.check_object_permissions(request, journal.rapport)
        serializer = AlerteJournalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        alerte = alerter_journal(
            journal=journal, utilisateur=request.user, data=serializer.validated_data
        )
        return Response({"envoyee_le": alerte.cree_le.isoformat(), "canal": "INTERNE"})


class JournalNotificationsView(APIView):
    permission_classes = [IsAuthenticated, PeutConsulterRapports | PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        responses=OpenApiTypes.OBJECT,
        summary="Lire les alertes internes adressées à l'utilisateur",
    )
    def get(self, request):
        from apps.core.pagination import PaginationStandard

        qs = (
            AlerteJournal.objects.filter(
                destinataires=request.user,
                journal_id__in=_filtrer_selon_lecture(request, journaux_visibles(request)).values("id"),
            )
            .select_related("journal")
            .order_by("-cree_le")
        )
        pagination = PaginationStandard()
        page = pagination.paginate_queryset(qs, request, view=self)
        return pagination.get_paginated_response(
            [
                {
                    "id": str(alerte.id),
                    "rapport_id": str(alerte.journal.rapport_id),
                    "cle": alerte.cle,
                    "type": alerte.type,
                    "description": alerte.description,
                    "envoyee_le": alerte.cree_le.isoformat(),
                }
                for alerte in page
            ]
        )


class JournalView(APIView):
    permission_classes = [IsAuthenticated, PeutConsulterRapports | PeutRedigerRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        parameters=[FiltresJournalSerializer],
        responses=OpenApiTypes.OBJECT,
        summary="Lire le journal, historique et rapports manquants sur jours ouvrés",
    )
    def get(self, request):
        params = filtres(request)
        debut = params.get("date_debut", aujourdhui() - timedelta(days=62))
        fin = params.get("date_fin", aujourdhui())
        if (fin - debut).days > 366 or fin < debut:
            raise ValidationError("La période doit durer au plus 366 jours, avec fin >= début.")
        if params.get("projet"):
            projet = get_object_or_404(projets_visibles(request), pk=params["projet"])
            self.check_object_permissions(request, projet)
        from django.utils import timezone

        jour_courant = aujourdhui()
        heure_alerte, heure_escalade = horaires_relance_jour(jour_courant)
        jours = (
            jours_saisissables_projet(projet, jour_courant)
            if params.get("projet")
            else jours_saisissables_ouvres(jour_courant)
        )
        return Response(
            {
                "aujourdhui": jour_courant.isoformat(),
                "est_jour_ouvre": est_jour_ouvre_entreprise(jour_courant),
                "heure_alerte_non_soumis": heure_alerte,
                "heure_escalade": heure_escalade,
                "jours_saisissables": [d.isoformat() for d in jours],
                "lu_le": timezone.now().isoformat(),
                "resultats": journal_periode(request, debut, fin, projet_id=params.get("projet")),
            }
        )


class JournalRelancerView(APIView):
    """`POST /chantier/journal/{id}/relancer/` — relance une ligne du journal."""

    permission_classes = [IsAuthenticated, PeutValiderRapports | PeutApprouverRapports]

    @extend_schema(
        tags=["Journal de chantier"],
        request=None,
        responses=OpenApiTypes.OBJECT,
        summary="Relancer par e-mail la personne qu'attend une ligne du journal",
        operation_id="journal_relancer",
    )
    def post(self, request, identifiant):
        from datetime import date
        from uuid import UUID

        from apps.accounts.models import Utilisateur
        from apps.chantier.services.relance import relancer

        redacteur = None
        projet_id, _, reste = identifiant.partition("_")
        if reste:
            jour, _, redacteur_id = reste.partition("_")
            try:
                projet = get_object_or_404(projets_visibles(request), pk=UUID(projet_id))
                date_rapport = date.fromisoformat(jour)
                if redacteur_id:
                    redacteur = get_object_or_404(Utilisateur, pk=UUID(redacteur_id))
            except ValueError:
                raise ValidationError({"identifiant": "Ligne de journal inconnue."}) from None
        else:
            try:
                UUID(identifiant)
            except ValueError:
                raise ValidationError({"identifiant": "Ligne de journal inconnue."}) from None
            journal = charger_journal(request, identifiant)
            projet, date_rapport = journal.rapport.projet, journal.rapport.date_rapport
            redacteur = journal.rapport.auteur
        self.check_object_permissions(request, projet)
        relance = relancer(
            projet=projet, date_rapport=date_rapport, redacteur=redacteur, utilisateur=request.user
        )
        return Response(
            {
                "relance_le": relance.cree_le.isoformat(),
                "etape": ETAPE_EXTERNE.get(relance.etape, relance.etape),
                "destinataires": [
                    f"{p.prenom} {p.nom}".strip() for p in relance.destinataires.all()
                ],
            }
        )
