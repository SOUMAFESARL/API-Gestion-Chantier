"""Services CRUD et cycle de vie des dossiers d'études techniques (A2)."""

from __future__ import annotations

import re
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from apps.core.enums import (
    ActionAudit,
    CategorieDocument,
    EtapeEtude,
    NatureElement,
    NatureProjet,
    PorteeVerrouEtude,
    StatutDossierEtude,
)
from apps.core.exceptions import ErreurConflit, ErreurMetier
from apps.etudes.models import DossierEtude, PieceEtude
from apps.etudes.services.delais import DELAI_INSTRUCTION_DEFAUT_JOURS
from apps.etudes.services.derogations import cloturer_derogations_sur_bpe
from apps.etudes.services.notifications import (
    notifier_nouveau_depot_etude,
    notifier_validation_bpe,
)
from apps.etudes.services.visas import (
    _desepingler_bpe_existant,
    cloturer_elements_etude,
    deposer_justificatif_ged,
    epingler_plan_bpe_ged,
    fusionner_fichiers_etude,
    nom_piece_etude_ged,
    rouvrir_elements_etude,
)
from apps.ged.models import Document
from apps.ged.services.documents import deposer_document
from apps.projets.models import Element, Projet
from apps.projets.services.machine_etats import verifier_statut_projet_pour_ecriture
from apps.tiers.models import Tiers

__all__ = [
    "creer_dossier_etude",
    "deposer_version_etude",
    "generer_reference_etude",
    "modifier_dossier_etude",
    "supprimer_dossier_etude",
]

_MOTIF_REF_ETUDE = re.compile(r"^ETU-(\d+)$", re.IGNORECASE)


def _tracer(action: str, dossier: DossierEtude, auteur, details: dict) -> None:
    from apps.audit.services import journaliser

    journaliser(
        action=action,
        type_entite="DossierEtude",
        entite_id=dossier.pk,
        utilisateur_id=getattr(auteur, "pk", None),
        valeur_apres={
            "projet_id": str(dossier.projet_id),
            "reference": dossier.reference,
            **details,
        },
    )


def generer_reference_etude(projet: Projet) -> str:
    """Génère le prochain code incrémental `ETU-001`, `ETU-002`, … sur ce projet."""
    refs = list(DossierEtude.objects.filter(projet=projet).values_list("reference", flat=True))
    existantes = {str(r).strip().upper() for r in refs if r}
    max_num = 0
    for ref in existantes:
        match = _MOTIF_REF_ETUDE.match(ref)
        if match:
            max_num = max(max_num, int(match.group(1)))
    candidat = max(max_num, len(existantes)) + 1
    while f"ETU-{candidat:03d}".upper() in existantes:
        candidat += 1
    return f"ETU-{candidat:03d}"


def _valider_elements_etude(
    projet: Projet,
    elements_ids,
    *,
    obligatoire: bool = True,
) -> list[Element]:
    ids_uniques = [str(eid) for eid in dict.fromkeys(elements_ids or []) if eid]
    if not ids_uniques:
        if obligatoire:
            raise ValidationError(
                {
                    "elements_ids": _(
                        "Sélectionnez au moins un groupe ou une tâche d'étude du découpage."
                    )
                }
            )
        return []
    elements = list(Element.objects.filter(pk__in=ids_uniques, projet=projet, est_actif=True))
    if len(elements) != len(ids_uniques):
        raise ValidationError(
            {
                "elements_ids": _(
                    "Une ou plusieurs tâches sélectionnées n'appartiennent pas à ce projet."
                )
            }
        )
    non_etudes = [e.libelle for e in elements if e.nature != NatureElement.ETUDE]
    if non_etudes:
        raise ValidationError(
            {
                "elements_ids": _(
                    "Seules les tâches de nature « Étude » peuvent être liées à un dossier "
                    f"d'étude technique (tâches de travaux refusées : {', '.join(non_etudes)})."
                )
            }
        )
    return elements


def _valider_elements_travaux_verrouilles(projet: Projet, elements_ids) -> list[Element]:
    ids_uniques = [str(eid) for eid in dict.fromkeys(elements_ids or []) if eid]
    if not ids_uniques:
        return []
    elements = list(Element.objects.filter(pk__in=ids_uniques, projet=projet, est_actif=True))
    if len(elements) != len(ids_uniques):
        raise ValidationError(
            {
                "elements_travaux_verrouilles_ids": _(
                    "Un ou plusieurs éléments travaux ciblés n'appartiennent pas à ce projet."
                )
            }
        )
    non_travaux = [e.libelle for e in elements if e.nature != NatureElement.TRAVAUX]
    if non_travaux:
        raise ValidationError(
            {
                "elements_travaux_verrouilles_ids": _(
                    "Seuls les lots ou tâches de nature « Travaux » peuvent être verrouillés "
                    f"explicitement (éléments d'étude refusés : {', '.join(non_travaux)})."
                )
            }
        )
    return elements


def _valider_tiers_bet(tiers_bet_id) -> Tiers | None:
    if not tiers_bet_id:
        return None
    tiers = Tiers.objects.filter(pk=tiers_bet_id, est_actif=True).first()
    if tiers is None:
        raise ValidationError(
            {"tiers_bet_id": _("Le bureau d'études sélectionné est introuvable.")}
        )
    return tiers


def _assurer_pieces_historiques_livrable(dossier: DossierEtude) -> None:
    """Rétro-remplit `PieceEtude` pour les dossiers créés avant le support multi-fichiers."""
    if not dossier.document_courant_id:
        return
    if dossier.pieces.filter(role=PieceEtude.RolePiece.LIVRABLE).exists():
        return
    doc = dossier.document_courant
    if doc is None:
        return
    versions = list(doc.versions.order_by("numero_version"))
    if not versions:
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.LIVRABLE,
            numero_version=max(1, dossier.numero_version_courante or 1),
            ordre=0,
            document=doc,
        )
        return
    for ver in versions:
        piece = PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.LIVRABLE,
            numero_version=ver.numero_version,
            ordre=0,
            document=doc,
            version_document=ver,
            commentaire=(ver.commentaire or "")[:500],
        )
        if ver.cree_le:
            PieceEtude.objects.filter(pk=piece.pk).update(depose_le=ver.cree_le)


@transaction.atomic
def creer_dossier_etude(
    projet: Projet,
    *,
    titre: str,
    reference: str = "",
    elements_ids=(),
    elements_travaux_verrouilles_ids=(),
    portee_verrou: str = PorteeVerrouEtude.CIBLEE,
    fournie_par_moa: bool = False,
    justificatif_moa_fichier=None,
    justificatifs_moa_fichiers=None,
    justificatif_moa_document_id=None,
    tiers_bet_id=None,
    cout_prestataire_centimes: int | None = None,
    delai_instruction_jours: int = DELAI_INSTRUCTION_DEFAUT_JOURS,
    fichier=None,
    fichiers=None,
    commentaire_depot: str = "",
    date_validation_moa: date | None = None,
    auteur=None,
    request=None,
) -> DossierEtude:
    """Crée un dossier d'étude (dépôt initial multi-fichiers ou statut Fournies MOA)."""
    verifier_statut_projet_pour_ecriture(projet)
    Projet.objects.select_for_update().get(pk=projet.pk)

    elements = _valider_elements_etude(projet, elements_ids)
    elements_travaux = _valider_elements_travaux_verrouilles(
        projet, elements_travaux_verrouilles_ids
    )
    tiers_bet = _valider_tiers_bet(tiers_bet_id)
    delai_propre = max(1, min(365, int(delai_instruction_jours or DELAI_INSTRUCTION_DEFAUT_JOURS)))

    liste_livrables = fusionner_fichiers_etude(
        fichier=fichier,
        fichiers=fichiers,
        champ="fichiers",
    )
    liste_moa = fusionner_fichiers_etude(
        fichier=justificatif_moa_fichier,
        fichiers=justificatifs_moa_fichiers,
        champ="justificatifs_moa_fichiers",
    )

    ref_finale = (reference or "").strip() or generer_reference_etude(projet)

    docs_justif_moa: list[Document] = []
    if fournie_par_moa:
        if (
            projet.nature_projet == NatureProjet.PUBLIC
            and not liste_moa
            and not justificatif_moa_document_id
            and not liste_livrables
        ):
            raise ValidationError(
                {
                    "justificatif_moa": _(
                        "Sur un marché public, une pièce justificative MOA est obligatoire "
                        "pour marquer une étude comme « Fournie par le MOA »."
                    )
                }
            )
        if liste_moa:
            multiple_moa = len(liste_moa) > 1
            for f_moa in liste_moa:
                docs_justif_moa.append(
                    deposer_justificatif_ged(
                        projet=projet,
                        fichier=f_moa,
                        nom=nom_piece_etude_ged(
                            f"{ref_finale} — Justificatif MOA",
                            f_moa,
                            multiple=multiple_moa,
                        ),
                        description=f"Étude fournie et validée par le MOA ({titre}).",
                        auteur=auteur,
                        request=request,
                    )
                )
        elif justificatif_moa_document_id:
            doc_justif_moa = Document.objects.filter(
                pk=justificatif_moa_document_id, projet=projet
            ).first()
            if doc_justif_moa is None:
                raise ValidationError(
                    {
                        "justificatif_moa_document_id": _(
                            "Justificatif MOA introuvable sur ce projet."
                        )
                    }
                )
            docs_justif_moa.append(doc_justif_moa)

    dossier = DossierEtude(
        projet=projet,
        reference=ref_finale,
        titre=titre.strip(),
        portee_verrou=portee_verrou,
        fournie_par_moa=bool(fournie_par_moa),
        justificatif_moa_document=docs_justif_moa[0] if docs_justif_moa else None,
        tiers_bet=tiers_bet,
        cout_prestataire_centimes=cout_prestataire_centimes,
        delai_instruction_jours=delai_propre,
        numero_version_courante=0,
        etape_courante=EtapeEtude.DEPOT_BET,
        statut=StatutDossierEtude.BROUILLON,
        cree_par=auteur,
    )
    try:
        with transaction.atomic():
            dossier.save()
    except IntegrityError:
        raise ErreurConflit(
            _(
                f"Un dossier d'étude portant la référence « {ref_finale} » "
                "existe déjà sur ce projet."
            )
        ) from None

    if elements:
        dossier.elements.set(elements)
    if elements_travaux:
        dossier.elements_travaux_verrouilles.set(elements_travaux)

    for ordre, doc_moa in enumerate(docs_justif_moa):
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.JUSTIFICATIF_MOA,
            numero_version=1,
            ordre=ordre,
            document=doc_moa,
            cree_par=auteur,
        )

    maintenant = timezone.now()
    if liste_livrables:
        multiple_livrables = len(liste_livrables) > 1
        commentaire_propre = commentaire_depot.strip() or "Dépôt initial v1"
        premier_doc = None
        for ordre, f_livrable in enumerate(liste_livrables):
            doc_livrable, ver_livrable = deposer_document(
                projet=projet,
                categorie=CategorieDocument.ETUDES_VISAS,
                nom=nom_piece_etude_ged(
                    f"{ref_finale} — {titre.strip()}",
                    f_livrable,
                    multiple=multiple_livrables,
                ),
                fichier=f_livrable,
                createur=auteur,
                description=f"Dossier d'étude technique {ref_finale}.",
                commentaire=commentaire_propre,
                element_id=elements[0].pk if elements else None,
                request=request,
            )
            doc_livrable.est_automatique = True
            doc_livrable.save(update_fields=["est_automatique", "modifie_le"])
            PieceEtude.objects.create(
                dossier=dossier,
                role=PieceEtude.RolePiece.LIVRABLE,
                numero_version=1,
                ordre=ordre,
                document=doc_livrable,
                version_document=ver_livrable,
                commentaire=commentaire_propre[:500],
                cree_par=auteur,
            )
            if premier_doc is None:
                premier_doc = doc_livrable
        dossier.document_courant = premier_doc
        dossier.numero_version_courante = 1
        dossier.depose_le = maintenant

    if fournie_par_moa:
        date_val = date_validation_moa or timezone.localdate()
        dossier.statut = StatutDossierEtude.FOURNIE_MOA
        dossier.etape_courante = EtapeEtude.VALIDEE
        dossier.date_validation_finale = date_val
        dossier.etape_entree_le = None
        if dossier.numero_version_courante == 0:
            dossier.numero_version_courante = 1
        dossier.save(
            update_fields=[
                "document_courant",
                "numero_version_courante",
                "depose_le",
                "statut",
                "etape_courante",
                "date_validation_finale",
                "etape_entree_le",
                "modifie_le",
            ]
        )
        epingler_plan_bpe_ged(dossier, auteur=auteur, request=request)
        cloturer_elements_etude(dossier, date_cloture=date_val)
        cloturer_derogations_sur_bpe(dossier, auteur=auteur)
        notifier_validation_bpe(dossier, auteur=auteur)
    elif liste_livrables:
        dossier.statut = StatutDossierEtude.EN_COURS_VISAS
        dossier.etape_courante = EtapeEtude.NORMALISATION
        dossier.etape_entree_le = maintenant
        dossier.save(
            update_fields=[
                "document_courant",
                "numero_version_courante",
                "depose_le",
                "statut",
                "etape_courante",
                "etape_entree_le",
                "modifie_le",
            ]
        )
        notifier_nouveau_depot_etude(dossier, auteur=auteur, est_revision=False)

    _tracer(
        ActionAudit.CREATION,
        dossier,
        auteur,
        {
            "titre": dossier.titre,
            "statut": dossier.statut,
            "portee_verrou": dossier.portee_verrou,
            "fournie_par_moa": dossier.fournie_par_moa,
            "delai_instruction_jours": dossier.delai_instruction_jours,
            "nb_fichiers_livrables": len(liste_livrables),
            "nb_justificatifs_moa": len(docs_justif_moa),
        },
    )
    return dossier


@transaction.atomic
def modifier_dossier_etude(
    dossier: DossierEtude,
    *,
    donnees: dict,
    montants_visibles: bool = True,
    auteur=None,
) -> DossierEtude:
    """Met à jour les métadonnées d'un dossier d'étude (séparation Travaux/Études garantie)."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)
    champs = ["modifie_le"]

    if "titre" in donnees:
        dossier.titre = donnees["titre"].strip()
        champs.append("titre")
    if "portee_verrou" in donnees:
        dossier.portee_verrou = donnees["portee_verrou"]
        champs.append("portee_verrou")
    if "tiers_bet_id" in donnees:
        dossier.tiers_bet = _valider_tiers_bet(donnees["tiers_bet_id"])
        champs.append("tiers_bet")
    if "cout_prestataire_centimes" in donnees and montants_visibles:
        dossier.cout_prestataire_centimes = donnees["cout_prestataire_centimes"]
        champs.append("cout_prestataire_centimes")
    if "delai_instruction_jours" in donnees and donnees["delai_instruction_jours"] is not None:
        nouveau_delai = max(1, min(365, int(donnees["delai_instruction_jours"])))
        if nouveau_delai != dossier.delai_instruction_jours:
            dossier.delai_instruction_jours = nouveau_delai
            dossier.alerte_delai_envoyee_le = None
            champs.extend(["delai_instruction_jours", "alerte_delai_envoyee_le"])

    if len(champs) > 1:
        dossier.save(update_fields=list(dict.fromkeys(champs)))

    if "elements_ids" in donnees:
        elements = _valider_elements_etude(
            dossier.projet, donnees["elements_ids"], obligatoire=True
        )
        dossier.elements.set(elements)
        if dossier.statut in (StatutDossierEtude.VALIDEE_BPE, StatutDossierEtude.FOURNIE_MOA):
            cloturer_elements_etude(
                dossier,
                date_cloture=dossier.date_validation_finale or timezone.localdate(),
            )

    if "elements_travaux_verrouilles_ids" in donnees:
        elements_travaux = _valider_elements_travaux_verrouilles(
            dossier.projet, donnees["elements_travaux_verrouilles_ids"]
        )
        dossier.elements_travaux_verrouilles.set(elements_travaux)

    _tracer(
        ActionAudit.MODIFICATION,
        dossier,
        auteur,
        {"champs": [c for c in champs if c != "modifie_le"]},
    )
    return dossier


@transaction.atomic
def supprimer_dossier_etude(dossier: DossierEtude, *, auteur=None) -> None:
    """Suppression logique d'un dossier d'étude (désépingle BPE et clôt dérogations actives)."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)
    _desepingler_bpe_existant(dossier)
    maintenant = timezone.now()
    dossier.derogations.filter(est_active=True).update(
        est_active=False,
        cloturee_le=maintenant,
        cloturee_par=auteur,
        motif_cloture="Clôturée suite à la suppression du dossier d'étude.",
        modifie_le=maintenant,
    )
    dossier.delete(utilisateur=auteur)
    _tracer(ActionAudit.SUPPRESSION, dossier, auteur, {"titre": dossier.titre})


@transaction.atomic
def deposer_version_etude(
    dossier: DossierEtude,
    *,
    fichier=None,
    fichiers=None,
    commentaire: str = "",
    auteur=None,
    request=None,
) -> DossierEtude:
    """Dépose une révision (.pdf/.dwg, 1 à 20 fichiers), reset visas et rouvre si post-BPE."""
    verifier_statut_projet_pour_ecriture(dossier.projet)
    dossier = DossierEtude.objects.select_for_update().select_related("projet").get(pk=dossier.pk)

    if dossier.fournie_par_moa:
        raise ErreurMetier(
            _("Une étude fournie directement par le MOA ne suit pas le dépôt de versions interne.")
        )

    liste_fichiers = fusionner_fichiers_etude(
        fichier=fichier,
        fichiers=fichiers,
        champ="fichiers",
    )
    if not liste_fichiers:
        raise ValidationError({"fichiers": _("Sélectionnez au moins un fichier (.pdf ou .dwg).")})

    etait_validee_bpe = dossier.statut == StatutDossierEtude.VALIDEE_BPE
    _assurer_pieces_historiques_livrable(dossier)

    if dossier.document_courant_id is None and dossier.numero_version_courante == 0:
        nouveau_numero = 1
    else:
        nouveau_numero = dossier.numero_version_courante + 1
        # L'ancienne version BPE n'est plus la référence tant que la nouvelle n'est pas validée.
        _desepingler_bpe_existant(dossier)

    commentaire_final = (commentaire or "").strip() or f"Révision v{nouveau_numero}"
    premier_el = dossier.elements.filter(est_actif=True).first()
    multiple = len(liste_fichiers) > 1
    prefixe_doc = (
        f"{dossier.reference} (v{nouveau_numero}) — {dossier.titre}"
        if nouveau_numero > 1
        else f"{dossier.reference} — {dossier.titre}"
    )

    premier_doc = None
    for ordre, f_ver in enumerate(liste_fichiers):
        doc_ver, ver_ged = deposer_document(
            projet=dossier.projet,
            categorie=CategorieDocument.ETUDES_VISAS,
            nom=nom_piece_etude_ged(prefixe_doc, f_ver, multiple=multiple),
            fichier=f_ver,
            createur=auteur,
            description=f"Dossier d'étude technique {dossier.reference} (v{nouveau_numero}).",
            commentaire=commentaire_final,
            element_id=premier_el.pk if premier_el else None,
            request=request,
        )
        doc_ver.est_automatique = True
        doc_ver.save(update_fields=["est_automatique", "modifie_le"])
        PieceEtude.objects.create(
            dossier=dossier,
            role=PieceEtude.RolePiece.LIVRABLE,
            numero_version=nouveau_numero,
            ordre=ordre,
            document=doc_ver,
            version_document=ver_ged,
            commentaire=commentaire_final[:500],
            cree_par=auteur,
        )
        if premier_doc is None:
            premier_doc = doc_ver

    maintenant = timezone.now()
    dossier.document_courant = premier_doc
    dossier.numero_version_courante = nouveau_numero
    dossier.depose_le = maintenant
    dossier.etape_entree_le = maintenant
    dossier.alerte_delai_envoyee_le = None
    dossier.etape_courante = EtapeEtude.NORMALISATION
    dossier.statut = StatutDossierEtude.EN_COURS_VISAS
    dossier.date_validation_finale = None
    dossier.save(
        update_fields=[
            "document_courant",
            "numero_version_courante",
            "depose_le",
            "etape_entree_le",
            "alerte_delai_envoyee_le",
            "etape_courante",
            "statut",
            "date_validation_finale",
            "modifie_le",
        ]
    )

    if etait_validee_bpe:
        rouvrir_elements_etude(dossier, auteur=auteur)

    notifier_nouveau_depot_etude(
        dossier,
        auteur=auteur,
        est_revision=nouveau_numero > 1,
    )

    _tracer(
        ActionAudit.MODIFICATION,
        dossier,
        auteur,
        {
            "evenement": "nouvelle_version",
            "numero_version": nouveau_numero,
            "nb_fichiers": len(liste_fichiers),
            "commentaire": commentaire_final,
            "post_bpe_reouverture": etait_validee_bpe,
        },
    )
    return dossier
