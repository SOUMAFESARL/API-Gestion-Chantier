"""Notifications in-app et e-mail du circuit d'études techniques et de visas."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Utilisateur
from apps.core.enums import EtapeEtude, TypeEvenementNotification
from apps.etudes.models import DossierEtude
from apps.notifications.models import Notification
from apps.notifications.selectors.notifications import (
    obtenir_destinataires_projet_par_permission,
    peut_recevoir_email,
    peut_recevoir_in_app,
)
from apps.notifications.tasks import envoyer_email_notification_async

logger = logging.getLogger(__name__)

__all__ = [
    "notifier_delai_instruction_depasse",
    "notifier_derogation_etude",
    "notifier_etape_moe",
    "notifier_nouveau_depot_etude",
    "notifier_refus_etude",
    "notifier_reserves_vao",
    "notifier_validation_bpe",
]


def _lien_dossier(dossier: DossierEtude) -> str:
    return f"/projets/{dossier.projet_id}/etudes-dqe?vue=etudes&dossier={dossier.pk}"


def _diffuser(
    dossier: DossierEtude,
    *,
    evenement: TypeEvenementNotification,
    permissions: Iterable[str],
    titre: str,
    message: str,
    auteur=None,
    suffixe_groupe: str = "",
) -> int:
    """Envoie une notification dédupliquée (par destinataire) aux collaborateurs habilités.

    Contrairement à plusieurs appels successifs à `notifier_projet_par_permission`, l'union
    des destinataires est calculée d'abord : un collaborateur détenant plusieurs permissions
    (ex. `etudes.viser_normalisation` + `etudes.gerer`) ne reçoit qu'une seule notification
    (`compteur=1`) et un seul e-mail, même si ses préférences désactivent le canal in-app.
    """
    projet = dossier.projet
    lien = _lien_dossier(dossier)
    titre_court = titre[:200]
    evenement_code = evenement.value
    regroupement = (
        f"etude:{dossier.pk}:{evenement_code}:v{dossier.numero_version_courante}"
        f"{f':{suffixe_groupe}' if suffixe_groupe else ''}"
    )[:100]

    destinataires_uniques: dict = {}
    for perm in dict.fromkeys(permissions):
        try:
            for user in obtenir_destinataires_projet_par_permission(
                projet=projet,
                permission_requise=perm,
                auteur=auteur,
            ):
                destinataires_uniques.setdefault(user.pk, user)
        except Exception:
            logger.warning(
                "Échec de résolution des destinataires étude (%s / %s) pour %s.",
                evenement_code,
                perm,
                dossier.reference,
                exc_info=True,
            )

    if not destinataires_uniques:
        return 0

    cree_par_user = auteur if isinstance(auteur, Utilisateur) else None
    total = 0

    for destinataire in destinataires_uniques.values():
        try:
            autorise_in_app = peut_recevoir_in_app(destinataire, evenement_code)
            autorise_email = peut_recevoir_email(destinataire, evenement_code)
            if not autorise_in_app and not autorise_email:
                continue

            doit_envoyer_email = autorise_email
            traitee = False

            if autorise_in_app:
                existante = Notification.objects.filter(
                    destinataire=destinataire,
                    projet=projet,
                    cle_groupe=regroupement,
                    est_lue=False,
                    supprime_le__isnull=True,
                ).first()
                if existante is not None:
                    if hasattr(existante, "incrementer_regroupement"):
                        existante.incrementer_regroupement(delta=1)
                    else:
                        existante.compteur = (existante.compteur or 1) + 1
                        existante.titre = titre_court
                        existante.corps = message
                        existante.url_action = lien
                        existante.save(
                            update_fields=[
                                "compteur",
                                "titre",
                                "corps",
                                "url_action",
                                "modifie_le",
                            ]
                        )
                    doit_envoyer_email = False
                    traitee = True
                else:
                    Notification.objects.create(
                        entreprise=projet.entreprise,
                        destinataire=destinataire,
                        projet=projet,
                        type_evenement=evenement_code,
                        titre=titre_court,
                        corps=message,
                        type_objet="DOSSIERETUDE",
                        objet_id=dossier.pk,
                        url_action=lien,
                        canal="IN_APP",
                        canaux_envoyes={"in_app": True, "email": autorise_email},
                        cle_groupe=regroupement,
                        compteur=1,
                        cree_par=cree_par_user,
                    )
                    traitee = True

            if doit_envoyer_email and getattr(destinataire, "email", None):
                email_dest = destinataire.email
                prenom_dest = getattr(destinataire, "prenom", "")
                entreprise_id_str = str(projet.entreprise_id) if projet.entreprise_id else None
                nom_projet = projet.nom

                def _envoyer_mail(
                    _email=email_dest,
                    _prenom=prenom_dest,
                    _ent_id=entreprise_id_str,
                    _nom_projet=nom_projet,
                ):
                    try:
                        envoyer_email_notification_async.delay(
                            email=_email,
                            sujet=titre_court,
                            message=message,
                            lien_action=lien,
                            libelle_action="Accéder au projet",
                            prenom=_prenom,
                            details={"Chantier": _nom_projet},
                            entreprise_id=_ent_id,
                        )
                    except Exception:
                        logger.warning(
                            "Échec d'envoi asynchrone Celery pour %s, bascule synchrone",
                            _email,
                            exc_info=True,
                        )
                        from apps.core.emails import envoyer_email_notification

                        envoyer_email_notification(
                            destinataire=_email,
                            sujet=titre_court,
                            message=message,
                            lien_action=lien,
                            libelle_action="Accéder au projet",
                            prenom=_prenom,
                            details={"Chantier": _nom_projet},
                        )

                transaction.on_commit(_envoyer_mail)
                traitee = True

            if traitee:
                total += 1
        except Exception:
            logger.warning(
                "Échec de diffusion de notification étude (%s) pour %s / %s.",
                evenement_code,
                dossier.reference,
                getattr(destinataire, "pk", None),
                exc_info=True,
            )

    return total


def notifier_nouveau_depot_etude(
    dossier: DossierEtude,
    *,
    auteur=None,
    est_revision: bool = False,
) -> int:
    ver = f"v{dossier.numero_version_courante}"
    if est_revision:
        titre = f"Nouvelle version {ver} — {dossier.reference} ({dossier.titre})"
        message = (
            f"La version {ver} du dossier d'étude {dossier.reference} (« {dossier.titre} ») "
            "a été déposée et attend le visa du Bureau de normalisation des risques."
        )
    else:
        titre = f"Dossier d'étude déposé — {dossier.reference} ({dossier.titre})"
        message = (
            f"Le dossier d'étude {dossier.reference} (« {dossier.titre} », {ver}) "
            "a été soumis et attend le visa du Bureau de normalisation des risques."
        )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_DEPOSEE,
        permissions=("etudes.viser_normalisation", "etudes.gerer"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe="depot",
    )


def notifier_etape_moe(dossier: DossierEtude, *, auteur=None) -> int:
    titre = f"Visa Maîtrise d'œuvre attendu — {dossier.reference}"
    message = (
        f"Le dossier d'étude {dossier.reference} (« {dossier.titre} », "
        f"v{dossier.numero_version_courante}) a franchi la normalisation des risques "
        "et attend désormais le visa de la Maîtrise d'œuvre."
    )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_ETAPE_MOE,
        permissions=("etudes.viser_moe", "etudes.gerer"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe="moe",
    )


def notifier_reserves_vao(
    dossier: DossierEtude,
    *,
    etape: str,
    commentaire: str = "",
    auteur=None,
) -> int:
    etape_label = (
        "Normalisation" if etape == EtapeEtude.NORMALISATION else "Maîtrise d'œuvre"
    )
    titre = f"Réserves VAO à lever — {dossier.reference} ({etape_label})"
    detail = f" Observations : {commentaire.strip()}" if commentaire.strip() else ""
    message = (
        f"Un avis VAO a été émis par {etape_label} sur {dossier.reference} "
        f"(« {dossier.titre} », v{dossier.numero_version_courante}). "
        "Le Bon pour exécution reste bloqué jusqu'au dépôt d'une version corrigée "
        f"ou à la confirmation explicite de levée des réserves.{detail}"
    )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_RESERVES_VAO,
        permissions=("etudes.deposer", "etudes.gerer"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe=etape.lower(),
    )


def notifier_refus_etude(
    dossier: DossierEtude,
    *,
    etape: str,
    commentaire: str = "",
    auteur=None,
) -> int:
    etape_label = (
        "Normalisation" if etape == EtapeEtude.NORMALISATION else "Maîtrise d'œuvre"
    )
    titre = f"Étude refusée (à reprendre) — {dossier.reference}"
    detail = f" Motif : {commentaire.strip()}" if commentaire.strip() else ""
    message = (
        f"Le dossier d'étude {dossier.reference} (« {dossier.titre} », "
        f"v{dossier.numero_version_courante}) a été refusé à l'étape {etape_label} "
        f"et doit faire l'objet d'une nouvelle révision.{detail}"
    )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_REFUSEE,
        permissions=("etudes.deposer", "etudes.gerer"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe=etape.lower(),
    )


def notifier_validation_bpe(dossier: DossierEtude, *, auteur=None) -> int:
    titre = f"Bon pour exécution validé — {dossier.reference}"
    message = (
        f"Le dossier d'étude {dossier.reference} (« {dossier.titre} ») est validé "
        "Bon pour exécution (BPE). Le plan de référence a été épinglé dans Documents "
        "et le verrou associé sur les travaux est levé."
    )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_VALIDEE_BPE,
        permissions=("etudes.gerer", "chantier.rediger"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe="bpe",
    )


def notifier_derogation_etude(
    dossier: DossierEtude,
    *,
    revoquee: bool = False,
    motif: str = "",
    auteur=None,
) -> int:
    if revoquee:
        titre = f"Dérogation travaux révoquée — {dossier.reference}"
        message = (
            f"La Direction a révoqué la dérogation travaux sur le dossier {dossier.reference} "
            f"(« {dossier.titre} »). Le verrou travaux marché public est rétabli. "
            f"Motif : {motif.strip()}"
        )
        suffixe = "derogation_revoquee"
    else:
        titre = f"Dérogation travaux accordée — {dossier.reference}"
        message = (
            f"La Direction a accordé une dérogation tracée sur {dossier.reference} "
            f"(« {dossier.titre} ») avec accord écrit du MOA. Motif : {motif.strip()}"
        )
        suffixe = "derogation_accordee"
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_DEROGATION,
        permissions=("etudes.gerer", "chantier.rediger"),
        titre=titre,
        message=message,
        auteur=auteur,
        suffixe_groupe=suffixe,
    )


def notifier_delai_instruction_depasse(
    dossier: DossierEtude,
    *,
    jours_ecoules: int,
    jours_retard: int,
    jour_ref: date | None = None,
) -> int:
    if dossier.etape_courante == EtapeEtude.NORMALISATION:
        perms = ("etudes.viser_normalisation", "etudes.gerer")
        etape_label = "Bureau de normalisation des risques"
    elif dossier.etape_courante == EtapeEtude.MOE:
        perms = ("etudes.viser_moe", "etudes.gerer")
        etape_label = "Maîtrise d'œuvre"
    else:
        perms = ("etudes.deposer", "etudes.gerer")
        etape_label = dossier.get_etape_courante_display()

    jour_cle = (jour_ref or timezone.localdate()).isoformat()
    titre = f"Délai d'instruction dépassé (+{jours_retard} j) — {dossier.reference}"
    message = (
        f"Le dossier d'étude {dossier.reference} (« {dossier.titre} ») est bloqué "
        f"à l'étape {etape_label} depuis {jours_ecoules} jours ouvrés "
        f"(délai cible : {dossier.delai_instruction_jours} jours ouvrés)."
    )
    return _diffuser(
        dossier,
        evenement=TypeEvenementNotification.ETUDE_DELAI_DEPASSE,
        permissions=perms,
        titre=titre,
        message=message,
        auteur=None,
        suffixe_groupe=f"retard_{dossier.etape_courante.lower()}_{jour_cle}",
    )
