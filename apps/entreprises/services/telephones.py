"""Services de gestion des numéros de contact des entreprises — MLD §4.1.1 (v1.7)."""

import re
from typing import Any

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.audit.services import journaliser
from apps.core.contexte import contexte_entreprise
from apps.core.enums import ActionAudit
from apps.entreprises.models import TelephoneEntreprise

E164 = re.compile(r"^\+[1-9][0-9]{7,14}$")
NOMBRE_MAX = 5
SEPARATEURS = re.compile(r"[\s().\-/]")

__all__ = [
    "E164",
    "NOMBRE_MAX",
    "SEPARATEURS",
    "definir_telephone_principal",
    "est_e164",
    "formater_telephone_affichage",
    "normaliser_telephone",
    "remplacer_telephones",
]

# Regroupement national pour l'affichage lisible sur documents et apercus
# (sync frontend `telephone.ts`).
_INDICATIFS_AFFICHAGE: tuple[tuple[str, tuple[int, ...]], ...] = tuple(
    sorted(
        (
            ("+225", (2, 2, 2, 2, 2)),
            ("+221", (2, 3, 2, 2)),
            ("+237", (1, 2, 2, 2, 2)),
            ("+226", (2, 2, 2, 2)),
            ("+223", (2, 2, 2, 2)),
            ("+228", (2, 2, 2, 2)),
            ("+229", (2, 2, 2, 2)),
            ("+224", (3, 2, 2, 2)),
            ("+241", (2, 2, 2, 2)),
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def _decouper_chiffres(chiffres: str, groupes: tuple[int, ...] | None = None) -> str:
    morceaux: list[str] = []
    reste = chiffres
    if groupes:
        for taille in groupes:
            if not reste:
                break
            morceaux.append(reste[:taille])
            reste = reste[taille:]
    pas = 2 if groupes else 3
    while reste:
        morceaux.append(reste[:pas])
        reste = reste[pas:]
    return " ".join(morceaux)


def formater_telephone_affichage(valeur: str | None) -> str:
    """Met un numéro E.164 en forme lisible (`+22527213344` -> `+225 27 21 33 44`)."""
    norm = normaliser_telephone(valeur)
    if not norm:
        return ""
    if not norm.startswith("+"):
        return (valeur or "").strip()
    for indicatif, groupes in _INDICATIFS_AFFICHAGE:
        if norm.startswith(indicatif):
            national = re.sub(r"\D", "", norm[len(indicatif) :])
            return f"{indicatif} {_decouper_chiffres(national, groupes)}".strip()
    chiffres = re.sub(r"\D", "", norm[1:])
    return f"+{_decouper_chiffres(chiffres)}" if chiffres else ""


def normaliser_telephone(valeur: str | None) -> str:
    """`+225 07 00-00.00 00` → `+2250700000000` ; `00225…` → `+225…`. N'invente pas d'indicatif."""
    if not valeur:
        return ""
    valeur_nettoyee = SEPARATEURS.sub("", str(valeur).strip())
    if valeur_nettoyee.startswith("00"):
        valeur_nettoyee = "+" + valeur_nettoyee[2:]
    return valeur_nettoyee


def est_e164(valeur: str | None) -> bool:
    """Vérifie si la valeur respecte le format international E.164."""
    return bool(valeur and E164.match(valeur))


def remplacer_telephones(
    entreprise,
    telephones: list[dict[str, Any]],
    *,
    auteur_id=None,
    adresse_ip: str | None = None,
    appareil: str = "",
) -> list[TelephoneEntreprise]:
    """Remplace la liste des numéros d'une entreprise et recopie le principal
    dans telephone_contact.

    Écrit les numéros et les journalise dans l'audit de l'entreprise.
    """
    if not telephones:
        raise ValidationError({"telephones": "Renseignez au moins un numéro de contact."})

    if len(telephones) > NOMBRE_MAX:
        raise ValidationError({"telephones": "Cinq numéros au plus par entreprise."})

    principaux = [
        t for t in telephones if bool(t.get("principal") or t.get("est_principal"))
    ]
    if len(principaux) != 1:
        raise ValidationError({"telephones": "Désignez un, et un seul, numéro principal."})

    numeros_vus = set()
    for t in telephones:
        num = normaliser_telephone(t.get("numero", ""))
        if num in numeros_vus:
            raise ValidationError({"telephones": f"Le numéro {num} figure deux fois."})
        numeros_vus.add(num)


    with transaction.atomic():
        # 1. Lire les lignes actives de l'entreprise avec select_for_update
        existants = list(
            TelephoneEntreprise.objects.select_for_update().filter(
                entreprise=entreprise, supprime_le__isnull=True
            )
        )
        existants_par_id = {str(item.id): item for item in existants}
        # L'état d'avant, figé **avant** toute écriture : les objets de `existants` sont
        # modifiés en place plus bas, et un « avant » relu après coup égalerait l'« après »
        # — une modification de libellé ou de numéro ne serait alors jamais journalisée.
        valeur_avant = [
            {
                "libelle": item.libelle,
                "nom": item.nom,
                "numero": item.numero,
                "principal": item.est_principal,
            }
            for item in sorted(
                existants,
                key=lambda x: (-int(x.est_principal), x.ordre, x.cree_le),
            )
        ]

        for t in telephones:
            tid = t.get("id")
            if tid and str(tid) not in existants_par_id:
                raise ValidationError(
                    {"telephones": "Numéro introuvable : rechargez la page."}
                )

        # 2. Retirer d'abord le principal actuel si le principal change
        for item in existants:
            if item.est_principal:
                item.est_principal = False
                item.save(update_fields=["est_principal", "modifie_le"])

        # 3. Mettre à jour, créer et supprimer logiquement
        # Réconciliation par ID en priorité, puis par numéro pour les entrées sans ID
        ids_conserves = set()
        resultat: list[TelephoneEntreprise] = []
        a_creer: list[tuple[int, dict]] = []

        # Première passe : réconcilier les existants
        for index, t in enumerate(telephones):
            tid = t.get("id")
            numero = normaliser_telephone(t["numero"])
            libelle = t["libelle"]
            nom = (t.get("nom") or "").strip()
            est_principal = bool(t.get("principal") or t.get("est_principal"))

            matched = None
            if tid and str(tid) in existants_par_id:
                matched = existants_par_id[str(tid)]
            elif not tid:
                for ex in existants:
                    if str(ex.id) not in ids_conserves and ex.numero == numero:
                        matched = ex
                        break

            if matched:
                matched.libelle = libelle
                matched.nom = nom
                matched.numero = numero
                matched.est_principal = est_principal
                matched.ordre = index
                matched.save(
                    update_fields=[
                        "libelle",
                        "nom",
                        "numero",
                        "est_principal",
                        "ordre",
                        "modifie_le",
                    ]
                )
                ids_conserves.add(str(matched.id))
                resultat.append(matched)
            else:
                a_creer.append((index, t))

        # Supprimer logiquement les existants non conservés avant de créer
        maintenant = timezone.now()
        for item in existants:
            if str(item.id) not in ids_conserves:
                item.supprime_le = maintenant
                item.save(update_fields=["supprime_le", "modifie_le"])

        # Deuxième passe : créer les nouveaux numéros
        for index, t in a_creer:
            libelle = t["libelle"]
            numero = normaliser_telephone(t["numero"])
            est_principal = bool(t.get("principal") or t.get("est_principal"))
            tel_obj = TelephoneEntreprise.objects.create(
                entreprise=entreprise,
                libelle=libelle,
                nom=(t.get("nom") or "").strip(),
                numero=numero,
                est_principal=est_principal,
                ordre=index,
            )
            ids_conserves.add(str(tel_obj.id))
            resultat.append(tel_obj)

        # Trier le résultat selon l'ordre d'entrée
        resultat.sort(key=lambda x: x.ordre)

        # 4. Mettre à jour entreprise.telephone_contact = <numéro principal>
        num_principal = next(
            normaliser_telephone(t["numero"])
            for t in telephones
            if bool(t.get("principal") or t.get("est_principal"))
        )
        if entreprise.telephone_contact != num_principal:
            entreprise.telephone_contact = num_principal
            entreprise.save(update_fields=["telephone_contact"])

        # 5. Journaliser dans l'entreprise si quelque chose a changé
        valeur_apres = [
            {
                "libelle": item.libelle,
                "nom": item.nom,
                "numero": item.numero,
                "principal": item.est_principal,
            }
            for item in resultat
        ]

        if valeur_avant != valeur_apres:
            with contexte_entreprise(entreprise):
                journaliser(
                    action=ActionAudit.MODIFICATION,
                    type_entite="telephone_entreprise",
                    entite_id=entreprise.pk,
                    utilisateur_id=auteur_id,
                    valeur_avant=valeur_avant,
                    valeur_apres=valeur_apres,
                    adresse_ip=adresse_ip,
                    appareil=appareil,
                )

    return resultat


def definir_telephone_principal(
    entreprise,
    numero: str,
    *,
    auteur_id=None,
    adresse_ip: str | None = None,
    appareil: str = "",
) -> None:
    """Pour un client qui n'envoie que `telephone_contact` : met à jour (ou crée, libellé
    STANDARD) le numéro principal, en gardant les autres.
    """
    numero_norm = normaliser_telephone(numero)
    if not est_e164(numero_norm):
        raise ValidationError(
            {
                "telephone_contact": (
                    "Saisissez le numéro au format international : + suivi de l'indicatif "
                    "du pays et du numéro, par exemple +225 07 00 00 00 00."
                )
            }
        )

    existants = list(
        TelephoneEntreprise.objects.filter(
            entreprise=entreprise, supprime_le__isnull=True
        ).order_by("-est_principal", "ordre", "cree_le")
    )

    principal_existant = next((t for t in existants if t.est_principal), None)

    if principal_existant:
        nouvelle_liste = []
        for t in existants:
            if t.id == principal_existant.id:
                nouvelle_liste.append(
                    {
                        "id": t.id,
                        "libelle": t.libelle,
                        "nom": t.nom,
                        "numero": numero_norm,
                        "principal": True,
                    }
                )
            else:
                nouvelle_liste.append(
                    {
                        "id": t.id,
                        "libelle": t.libelle,
                        "nom": t.nom,
                        "numero": t.numero,
                        "principal": False,
                    }
                )
    else:
        nouvelle_liste = [
            {
                "id": None,
                "libelle": TelephoneEntreprise.Libelle.STANDARD,
                "numero": numero_norm,
                "principal": True,
            }
        ]
        for t in existants:
            nouvelle_liste.append(
                {
                    "id": t.id,
                    "libelle": t.libelle,
                    "nom": t.nom,
                    "numero": t.numero,
                    "principal": False,
                }
            )

    remplacer_telephones(
        entreprise,
        nouvelle_liste,
        auteur_id=auteur_id,
        adresse_ip=adresse_ip,
        appareil=appareil,
    )
