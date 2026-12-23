"""Gestion des appareils et sessions connectés d'un utilisateur."""

from __future__ import annotations

from django.utils import timezone

from apps.accounts.models import Appareil
from apps.accounts.services.liste_noire import revoquer_session
from apps.audit.services import journaliser
from apps.core.enums import ActionAudit
from apps.core.ip_restriction import extraire_ip_client

__all__ = [
    "analyser_user_agent",
    "enregistrer_appareil_connexion",
    "lister_appareils_utilisateur",
    "revoquer_appareil",
    "revoquer_autres_appareils",
]


def analyser_user_agent(ua: str) -> dict[str, str]:
    """Déduit le type d'appareil, navigateur et OS depuis l'en-tête User-Agent."""
    texte = (ua or "").strip()
    bas = texte.lower()

    if "ipad" in bas or "iphone" in bas or "ios" in bas:
        os_nom = "iOS"
        type_app = Appareil.Type.IOS
    elif "android" in bas:
        os_nom = "Android"
        type_app = Appareil.Type.ANDROID
    elif "windows" in bas:
        os_nom = "Windows"
        type_app = Appareil.Type.WEB
    elif "mac os" in bas or "macintosh" in bas:
        os_nom = "macOS"
        type_app = Appareil.Type.WEB
    elif "linux" in bas:
        os_nom = "Linux"
        type_app = Appareil.Type.WEB
    else:
        os_nom = "Inconnu"
        type_app = Appareil.Type.WEB

    if "edg/" in bas:
        nav = "Edge"
    elif "opr/" in bas or "opera" in bas:
        nav = "Opera"
    elif "chrome/" in bas and "edg/" not in bas:
        nav = "Chrome"
    elif "firefox/" in bas:
        nav = "Firefox"
    elif "safari/" in bas and "chrome/" not in bas:
        nav = "Safari"
    else:
        nav = "Navigateur" if type_app == Appareil.Type.WEB else "Application mobile"

    nom = f"{nav} sur {os_nom}" if os_nom != "Inconnu" else nav
    return {
        "type_appareil": type_app,
        "navigateur": nav[:80],
        "systeme_exploitation": os_nom[:80],
        "nom_appareil": nom[:150],
    }


def enregistrer_appareil_connexion(
    utilisateur,
    *,
    session_id: str,
    user_agent: str = "",
    adresse_ip: str | None = None,
    origine: str = "WEB",
) -> Appareil | None:
    """Enregistre ou rafraîchit la session appareil à la connexion."""
    if not session_id or getattr(utilisateur, "entreprise_id", None) is None:
        return None
    meta = analyser_user_agent(user_agent)
    if origine == "MOBILE" and meta["type_appareil"] == Appareil.Type.WEB:
        meta["type_appareil"] = Appareil.Type.ANDROID
    maintenant = timezone.now()
    appareil, _ = Appareil.objects.update_or_create(
        utilisateur=utilisateur,
        session_id=session_id,
        defaults={
            "type_appareil": meta["type_appareil"],
            "nom_appareil": meta["nom_appareil"],
            "navigateur": meta["navigateur"],
            "systeme_exploitation": meta["systeme_exploitation"],
            "adresse_ip": adresse_ip or None,
            "derniere_activite": maintenant,
            "revoque_le": None,
        },
    )
    return appareil


def lister_appareils_utilisateur(utilisateur, *, session_courante_id: str = "") -> list[Appareil]:
    """Retourne les appareils actifs (non révoqués) de l'utilisateur."""
    qs = Appareil.objects.filter(
        utilisateur=utilisateur,
        revoque_le__isnull=True,
    ).order_by("-derniere_activite", "-cree_le")
    appareils = list(qs)
    for app in appareils:
        app.est_appareil_courant = bool(
            session_courante_id and app.session_id == session_courante_id
        )
    return appareils


def revoquer_appareil(
    utilisateur,
    appareil_id,
    *,
    session_courante_id: str = "",
    request=None,
) -> Appareil | None:
    """Révoque un appareil et invalide immédiatement sa session."""
    appareil = Appareil.objects.filter(
        pk=appareil_id,
        utilisateur=utilisateur,
        revoque_le__isnull=True,
    ).first()
    if appareil is None:
        return None
    if appareil.session_id:
        revoquer_session(appareil.session_id, ttl=86400, motif="revocation_appareil")
    appareil.revoque_le = timezone.now()
    appareil.save(update_fields=["revoque_le", "modifie_le"])
    journaliser(
        action=ActionAudit.DECONNEXION,
        type_entite="Appareil",
        entite_id=appareil.pk,
        utilisateur_id=utilisateur.pk,
        valeur_apres={
            "evenement": "REVOCATION_APPAREIL",
            "nom_appareil": appareil.nom_appareil,
            "session_courante": bool(
                session_courante_id and appareil.session_id == session_courante_id
            ),
        },
        adresse_ip=extraire_ip_client(request) if request else None,
        appareil=(request.headers.get("User-Agent") or "")[:255] if request else "",
    )
    return appareil


def revoquer_autres_appareils(
    utilisateur,
    *,
    session_courante_id: str = "",
    request=None,
) -> int:
    """Révoque toutes les autres sessions actives de l'utilisateur."""
    qs = Appareil.objects.filter(
        utilisateur=utilisateur,
        revoque_le__isnull=True,
    )
    if session_courante_id:
        qs = qs.exclude(session_id=session_courante_id)
    appareils = list(qs)
    maintenant = timezone.now()
    for app in appareils:
        if app.session_id:
            revoquer_session(app.session_id, ttl=86400, motif="revocation_autres_appareils")
        app.revoque_le = maintenant
        app.save(update_fields=["revoque_le", "modifie_le"])
    if appareils:
        journaliser(
            action=ActionAudit.DECONNEXION,
            type_entite="Appareil",
            entite_id=None,
            utilisateur_id=utilisateur.pk,
            valeur_apres={
                "evenement": "REVOCATION_AUTRES_APPAREILS",
                "nombre_revoques": len(appareils),
            },
            adresse_ip=extraire_ip_client(request) if request else None,
            appareil=(request.headers.get("User-Agent") or "")[:255] if request else "",
        )
    return len(appareils)
