"""Service métier de reprogrammation des dates prévisionnelles (US-033, RG-11).

Tables d'entreprise (`ModeleEntreprise`).
Module CDC : 1 (Gestion des Projets).
"""

from datetime import date

from django.core.exceptions import ValidationError as ValidationErrorDjango
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.core.contexte import exiger_entreprise
from apps.core.exceptions import ErreurMetier
from apps.projets.models import (
    Element,
    HistoriqueDate,
    MotifReport,
    Projet,
    TypeObjetHistorique,
)
from apps.projets.services.dates_derivees import recalculer_dates_derivees
from apps.projets.tasks import notifier_dg_derive_delai

__all__ = [
    "MOTIFS_REPORT_DEFAUT",
    "ProlongationRequise",
    "apercu_reprogrammation",
    "initialiser_motifs_report_par_defaut",
    "planifier_element",
    "reprogrammer_date_instance",
]

MOTIFS_REPORT_DEFAUT = (
    ("INTEMPERIES", "Intempéries", 1, "Fortes pluies, inondations ou intempéries bloquantes."),
    ("CLIENT", "Client", 2, "Retard de validation, modification des plans ou demande client."),
    ("TECHNIQUE", "Technique", 3, "Aléa géotechnique, panne matérielle ou contrainte structurelle."),
    ("ADMINISTRATIF", "Administratif", 4, "Attente d'autorisation administrative ou permis."),
    ("AUTRE", "Autre", 5, "Autre motif exceptionnel tracé et justifié."),
)


def initialiser_motifs_report_par_defaut() -> None:
    """Sème les 5 motifs de report par défaut si l'entreprise active n'en possède aucun."""
    if MotifReport.tous_objets.filter(supprime_le__isnull=True).exists():
        return
    for code, libelle, ordre, description in MOTIFS_REPORT_DEFAUT:
        MotifReport.objects.get_or_create(
            code=code,
            supprime_le__isnull=True,
            defaults={
                "libelle": libelle,
                "ordre": ordre,
                "description": description,
                "est_actif": True,
            },
        )


class ProlongationRequise(ErreurMetier):
    """Les nouvelles dates débordent du parent : l'écran montre qui prolonger, puis confirme."""

    code_metier = "prolongation_requise"
    default_detail = (
        "Ces dates dépassent celles d'une case parente. Confirmez la prolongation des cases "
        "listées, ou choisissez d'autres dates."
    )


def _motif_valide(motif_id, justification: str = "") -> tuple[MotifReport | None, str]:
    justif_propre = (justification or "").strip()
    if not motif_id:
        return None, justif_propre
    try:
        motif = MotifReport.objects.get(id=motif_id, supprime_le__isnull=True)
    except (MotifReport.DoesNotExist, ValueError, ValidationErrorDjango):
        raise serializers.ValidationError(
            {"motif_id": "Le motif de report spécifié est introuvable."}
        ) from None
    if not motif.est_actif:
        raise serializers.ValidationError(
            {"motif_id": f"Le motif '{motif.libelle}' est inactif et ne peut plus être utilisé."}
        )
    return motif, justif_propre


def _est_demarre(instance: Projet | Element) -> bool:
    """Vrai si le projet ou la tâche a réellement commencé (baseline v0 figée dès lors)."""
    if isinstance(instance, Projet):
        if instance.date_debut_reelle is not None:
            return True
        from apps.core.enums import StatutProjet

        if instance.statut in (
            StatutProjet.EN_COURS,
            StatutProjet.EN_RETARD,
            StatutProjet.SUSPENDU,
            StatutProjet.TERMINE,
            StatutProjet.RECEPTIONNE,
        ):
            return True
        from apps.projets.selectors.arbre import charger_arbre

        arbre = charger_arbre(instance)
        return any(arbre.commence(e) for e in arbre.feuilles())
    from apps.projets.selectors.arbre import charger_arbre

    arbre = charger_arbre(instance.projet)
    noeud = arbre.par_id.get(instance.pk)
    return bool(noeud and arbre.commence(noeud))


def _tracer(instance, type_objet, champ, avant, apres, motif, justification, auteur):
    if avant is None or avant == apres:
        return None
    projet = instance if type_objet == TypeObjetHistorique.PROJET else instance.projet
    ecart = (apres - avant).days
    champs = {
        "type_objet": type_objet,
        "champ": champ,
        "valeur_avant": avant,
        "valeur_apres": apres,
        "ecart_jours": ecart,
        "motif": motif,
        "justification": justification or "",
        "auteur": auteur,
        "projet": projet,
        "element": instance if type_objet == TypeObjetHistorique.ELEMENT else None,
    }
    from apps.audit.services import journaliser
    from apps.core.enums import ActionAudit

    motif_libelle = motif.libelle if motif is not None else "Révision libre"
    texte_motif = f"{motif_libelle} — {justification}" if justification else motif_libelle
    journaliser(
        action=ActionAudit.MODIFICATION,
        type_entite="Element" if type_objet == TypeObjetHistorique.ELEMENT else "Projet",
        entite_id=instance.pk,
        utilisateur_id=getattr(auteur, "pk", None),
        valeur_avant={champ: str(avant)},
        valeur_apres={
            "evenement": "REPROGRAMMATION",
            "motif": texte_motif,
            champ: str(apres),
            "motif_id": str(motif.pk) if motif is not None else None,
            "motif_code": motif.code if motif is not None else None,
            "motif_libelle": motif.libelle if motif is not None else None,
            "justification": justification or "",
            "ecart_jours": ecart,
        },
    )
    return HistoriqueDate.objects.create(**champs)


def _appliquer_prolongations(
    element, debut, fin, *, prolonger, autorise_a_prolonger, motif, justification, auteur
):
    """Élargit les parents qui doivent l'être, ou refuse en les listant (§11)."""
    from apps.projets.selectors.arbre import charger_arbre
    from apps.projets.services.calendrier import prolongations_necessaires

    arbre = charger_arbre(element.projet)
    prolongations = prolongations_necessaires(element, debut, fin, arbre)
    if not prolongations:
        return []
    if not prolonger:
        raise ProlongationRequise(details={"prolongations": [p.en_dict() for p in prolongations]})
    # Prolonger le projet, ou une case déjà commencée, exige `projets.prolonger` (§11.2).
    sensibles = [
        p
        for p in prolongations
        if p.est_projet or arbre.commence(arbre.par_id.get(p.cible.pk, p.cible))
    ]
    if sensibles and not autorise_a_prolonger:
        raise PermissionDenied(
            "Prolonger le projet, ou une case déjà commencée, exige la permission "
            "« projets.prolonger »."
        )
    justif = (
        f"Prolongé par le report de « {element.libelle} » : {justification}"
        if justification
        else f"Prolongé par le report de « {element.libelle} »"
    )
    for p in prolongations:
        type_objet = TypeObjetHistorique.PROJET if p.est_projet else TypeObjetHistorique.ELEMENT
        _tracer(
            p.cible,
            type_objet,
            "date_debut_prevue",
            p.debut_avant,
            p.debut_apres,
            motif,
            justif,
            auteur,
        )
        _tracer(
            p.cible, type_objet, "date_fin_prevue", p.fin_avant, p.fin_apres, motif, justif, auteur
        )
        p.cible.date_debut_prevue = p.debut_apres
        p.cible.date_fin_prevue = p.fin_apres
        p.cible.save(update_fields=["date_debut_prevue", "date_fin_prevue", "modifie_le"])
    return [p.en_dict() for p in prolongations]


def _autorise_par_defaut(autorise_a_prolonger: bool):
    """Sans règle de périmètre fournie : on ne décale aucun successeur (la vue la fournit)."""

    def autorise(code, _case):
        return code == "projets.prolonger" and autorise_a_prolonger

    return autorise


@transaction.atomic
def planifier_element(
    element: Element,
    *,
    date_debut: date | None,
    date_fin: date | None,
    prolonger: bool = False,
    autorise_a_prolonger: bool = False,
    motif_id=None,
    justification: str = "",
    auteur=None,
    decaler_successeurs=None,
    autorise=None,
) -> dict:
    """Première saisie des dates d'une case (planification) — sans motif, sauf s'il faut
    prolonger un parent déjà daté, ou décaler une tâche qui la suit : c'est alors une
    reprogrammation de cette case-là (§11.1, §13quinquies.5).

    Une tâche ne commence pas avant la fin de ses prédécesseurs (`dependance_non_respectee`).
    """
    if date_debut and date_fin and date_fin < date_debut:
        raise serializers.ValidationError(
            {"date_fin_prevue": "La date de fin ne peut pas précéder la date de début."}
        )
    from apps.projets.selectors.arbre import charger_arbre
    from apps.projets.services.calendrier import (
        prolongations_necessaires,
        verifier_enfants_contenus,
    )
    from apps.projets.services.dependances import (
        appliquer_decalages,
        decalages_necessaires,
        verifier_predecesseurs,
    )

    verifier_enfants_contenus(element, date_debut, date_fin)
    verifier_predecesseurs(element, date_debut, date_fin)
    a_prolonger = prolongations_necessaires(
        element, date_debut, date_fin, charger_arbre(element.projet)
    )
    a_decaler = decalages_necessaires(element, date_fin, nouveau_debut=date_debut)
    motif, justif = (None, "")
    if (a_prolonger and prolonger) or (a_decaler and decaler_successeurs is not None):
        motif, justif = _motif_valide(motif_id, justification)
    prolongations = []
    if a_prolonger:
        prolongations = _appliquer_prolongations(
            element,
            date_debut,
            date_fin,
            prolonger=prolonger,
            autorise_a_prolonger=autorise_a_prolonger,
            motif=motif,
            justification=justif,
            auteur=auteur,
        )
    element.date_debut_prevue = date_debut
    element.date_fin_prevue = date_fin
    # Posées à la main, ces dates sont un engagement : le parent ne se recalcule plus (§11).
    element.dates_calculees = False
    element.save()
    decalages = appliquer_decalages(
        element,
        date_fin,
        decaler_successeurs=decaler_successeurs,
        autorise=autorise or _autorise_par_defaut(autorise_a_prolonger),
        motif=motif,
        justification=justif,
        prolonger=prolonger,
        auteur=auteur,
        nouveau_debut=date_debut,
    )
    recalculer_dates_derivees(element.projet)
    return {"instance": element, "prolongations": prolongations, "decalages": decalages}


def apercu_reprogrammation(instance, date_debut: date | None, date_fin: date | None) -> dict:
    """Ce que changerait un report, sans rien écrire (§11, §13quinquies.5).

    Les cases parentes à prolonger ; les successeurs qui commenceraient trop tôt, avec leurs
    nouvelles dates et « décaler aussi » coché par défaut ; et ce qui refuserait le report
    (un prédécesseur qui finit après le nouveau début, un enfant qui sortirait du cadre).
    """
    from django.core.exceptions import ValidationError as ValidationDjango
    from rest_framework.exceptions import ValidationError

    from apps.projets.selectors.arbre import charger_arbre
    from apps.projets.services.calendrier import (
        prolongations_necessaires,
        verifier_enfants_contenus,
    )
    from apps.projets.services.dependances import (
        DependanceNonRespectee,
        decalages_necessaires,
        verifier_predecesseurs,
    )

    debut = date_debut or instance.date_debut_prevue
    fin = date_fin
    refus = []
    try:
        verifier_enfants_contenus(instance, debut, fin)
    except (ValidationError, ValidationDjango) as erreur:
        detail = getattr(erreur, "detail", {}) or {}
        message = next(iter(detail.values()), "") if isinstance(detail, dict) else detail
        refus.append({"code": "enfants_hors_cadre", "message": str(message)})
    prolongations, successeurs = [], []
    if isinstance(instance, Element):
        try:
            verifier_predecesseurs(instance, debut, fin)
        except DependanceNonRespectee as erreur:
            refus.append(
                {
                    "code": erreur.code_metier,
                    "message": str(erreur.detail),
                    "details": erreur.details,
                }
            )
        arbre = charger_arbre(instance.projet)
        prolongations = [
            p.en_dict() for p in prolongations_necessaires(instance, debut, fin, arbre)
        ]
        for decalage in decalages_necessaires(instance, fin, nouveau_debut=debut):
            successeurs.append(
                {
                    **decalage.en_dict(),
                    "prolongations": [
                        p.en_dict()
                        for p in prolongations_necessaires(
                            decalage.cible, decalage.debut_apres, decalage.fin_apres, arbre
                        )
                    ],
                }
            )
    return {
        "date_debut_prevue": debut,
        "date_fin_prevue": fin,
        "date_debut_avant": instance.date_debut_prevue,
        "date_fin_avant": instance.date_fin_prevue,
        "prolongations": prolongations,
        "successeurs_a_decaler": successeurs,
        "refus": refus,
    }


@transaction.atomic
def reprogrammer_date_instance(
    instance: Projet | Element,
    nouvelle_date_fin: date,
    nouvelle_date_debut: date | None = None,
    motif_id: str | None = None,
    justification: str = "",
    auteur=None,
    prolonger: bool = False,
    autorise_a_prolonger: bool = False,
    decaler_successeurs=None,
    autorise=None,
) -> dict:
    """Reprogramme les dates prévisionnelles d'un projet ou d'une case de son découpage.

    Garantit :
    1. Justification obligatoire >= 30 caractères (RG-11).
    2. Motif obligatoire parmi les motifs actifs (liste dynamique).
    3. Le parent encadre : on ne resserre pas une case en deçà de ses enfants ; une case qui
       déborde de son parent le prolonge, sur confirmation (`prolonger`), jusqu'au projet (§11).
    4. Traçabilité complète dans HistoriqueDate (avant / après / auteur / justification).
    5. Préservation immuable de la Baseline v0.
    6. Alerte Celery au DG si la dérive sur la date contractuelle (origine + avenants) > 30 jours.
    7. Dépendances (§13quinquies.5) : une tâche ne commence pas avant la fin de ses
       prédécesseurs ; les successeurs qui commenceraient trop tôt ne sont décalés que s'ils
       sont confirmés (`decaler_successeurs`), sinon le report est refusé en les listant.
    """
    motif, justif_propre = _motif_valide(motif_id, justification)

    # Dates prévisionnelles cibles
    debut_cible = nouvelle_date_debut or instance.date_debut_prevue
    fin_cible = nouvelle_date_fin

    if not debut_cible or not fin_cible:
        raise serializers.ValidationError(
            {"date_fin_prevue": "Les dates de début et de fin prévisionnelles sont requises."}
        )

    if fin_cible < debut_cible:
        raise serializers.ValidationError(
            {
                "date_fin_prevue": _(
                    "La date de fin prévisionnelle ne peut pas être antérieure à la date de début."
                )
            }
        )

    from apps.projets.services.calendrier import verifier_enfants_contenus

    if isinstance(instance, Projet):
        type_objet = TypeObjetHistorique.PROJET
    elif isinstance(instance, Element):
        type_objet = TypeObjetHistorique.ELEMENT
    else:
        raise ValueError(
            f"Type d'entité non pris en charge pour la reprogrammation : {type(instance)}"
        )
    verifier_enfants_contenus(instance, debut_cible, fin_cible)

    ancien_debut = instance.date_debut_prevue
    ancienne_fin = instance.date_fin_prevue
    if ancien_debut == debut_cible and ancienne_fin == fin_cible:
        raise serializers.ValidationError(
            {"non_field_errors": ["Aucun décalage de date n'a été spécifié."]}
        )

    prolongations = []
    if type_objet == TypeObjetHistorique.ELEMENT:
        from apps.projets.services.dependances import verifier_predecesseurs

        verifier_predecesseurs(instance, debut_cible, fin_cible)
        prolongations = _appliquer_prolongations(
            instance,
            debut_cible,
            fin_cible,
            prolonger=prolonger,
            autorise_a_prolonger=autorise_a_prolonger,
            motif=motif,
            justification=justif_propre,
            auteur=auteur,
        )

    historiques_crees = [
        h
        for h in (
            _tracer(
                instance,
                type_objet,
                "date_debut_prevue",
                ancien_debut,
                debut_cible,
                motif,
                justif_propre,
                auteur,
            ),
            _tracer(
                instance,
                type_objet,
                "date_fin_prevue",
                ancienne_fin,
                fin_cible,
                motif,
                justif_propre,
                auteur,
            ),
        )
        if h is not None
    ]

    # Sauvegarde des nouvelles dates prévisionnelles.
    # Avant démarrage : révision libre qui recale la baseline v0.
    # Après démarrage : baseline v0 figée + traçabilité dans HistoriqueDate (motif optionnel).
    demarre = _est_demarre(instance)
    instance.date_debut_prevue = debut_cible
    instance.date_fin_prevue = fin_cible
    champs_maj = ["date_debut_prevue", "date_fin_prevue", "modifie_le"]
    if not demarre:
        instance.date_debut_baseline = debut_cible
        instance.date_fin_baseline = fin_cible
        champs_maj.extend(["date_debut_baseline", "date_fin_baseline"])
    if type_objet == TypeObjetHistorique.ELEMENT:
        # Reprogrammer un parent à la main, c'est s'engager sur ses dates : plus de recalcul (§11).
        instance.dates_calculees = False
        champs_maj.append("dates_calculees")

    from apps.projets.services.machine_etats import retablir_statut_apres_decalage_si_necessaire

    statut_retabli = retablir_statut_apres_decalage_si_necessaire(
        instance, nouvelle_date_fin=fin_cible
    )
    if statut_retabli:
        champs_maj.append("statut")

    instance.save(update_fields=champs_maj)

    decalages = []
    if type_objet == TypeObjetHistorique.ELEMENT:
        from apps.projets.services.dependances import appliquer_decalages

        decalages = appliquer_decalages(
            instance,
            fin_cible,
            decaler_successeurs=decaler_successeurs,
            autorise=autorise or _autorise_par_defaut(autorise_a_prolonger),
            motif=motif,
            justification=justif_propre,
            prolonger=prolonger,
            auteur=auteur,
            nouveau_debut=debut_cible,
        )
        # Les parents calculés suivent l'enfant qui vient de bouger.
        recalculer_dates_derivees(instance.projet)

    # La dérive se lit sur l'origine (baseline v0) ; l'alerte au DG, elle, se mesure sur la date
    # contractuelle : un délai accordé par avenant n'est pas un retard (30/10/2026).
    baseline_fin = instance.date_fin_baseline or ancienne_fin or fin_cible
    jours_derive = (fin_cible - baseline_fin).days
    jours_accordes = getattr(instance, "jours_accordes", 0) or 0
    jours_derive_contractuelle = jours_derive - jours_accordes
    alerte_declenchee = False

    if jours_derive_contractuelle > 30:
        entreprise_id_notif = str(exiger_entreprise())
        objet_id_notif = str(instance.id)
        motif_libelle_notif = motif.libelle if motif is not None else "Révision libre"

        def _notifier_derive():
            import threading
            from django.db import close_old_connections

            def _envoi():
                try:
                    close_old_connections()
                    notifier_dg_derive_delai(
                        entreprise_id=entreprise_id_notif,
                        type_objet=type_objet,
                        objet_id=objet_id_notif,
                        jours_derive=jours_derive_contractuelle,
                        motif_libelle=motif_libelle_notif,
                        justification=justif_propre,
                    )
                except Exception:
                    import logging

                    logging.getLogger(__name__).exception(
                        "Échec de l'envoi de la notification de dérive de délai pour %s %s.",
                        type_objet,
                        objet_id_notif,
                    )
                finally:
                    close_old_connections()

            threading.Thread(target=_envoi, daemon=True).start()

        transaction.on_commit(_notifier_derive)
        alerte_declenchee = True

    # Déclenchement réactif du recalcul de santé (C8)
    projet_cible = instance if type_objet == TypeObjetHistorique.PROJET else instance.projet
    from apps.projets.services.sante_declencheur import declencher_recalcul_sante

    dernier_h_id = historiques_crees[-1].id if historiques_crees else None
    declencher_recalcul_sante(
        projet_id=projet_cible.id,
        declencheur_type="REPROGRAMMATION_DATE",
        declencheur_id=dernier_h_id,
    )

    return {
        "instance": instance,
        "date_debut_prevue": debut_cible,
        "date_fin_prevue": fin_cible,
        "date_debut_baseline": instance.date_debut_baseline,
        "date_fin_baseline": instance.date_fin_baseline,
        "jours_derive_baseline": jours_derive,
        "jours_accordes": jours_accordes,
        "date_fin_contractuelle": getattr(instance, "date_fin_contractuelle", None),
        "jours_derive_contractuelle": jours_derive_contractuelle,
        "alerte_dg_declenchee": alerte_declenchee,
        "statut_retabli": statut_retabli,
        "statut": getattr(instance, "statut", None),
        "historiques": historiques_crees,
        "prolongations": prolongations,
        "decalages": decalages,
    }
