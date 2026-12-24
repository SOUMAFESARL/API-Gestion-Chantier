"""Les lignes que `peupler_donnees_test` ne crée pas, et que des routes désignent.

Sans elles, une route est sautée (« aucune ligne de B ») : elle n'est pas éprouvée. Chaque
ligne porte un libellé ou une référence `ETANCHEITE` qui la rend idempotente.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

MARQUE = "ETANCHEITE"


def completer(slug: str) -> None:
    """Complète l'entreprise `slug` ; rejouable."""
    from apps.core.contexte import contexte_entreprise, portee_plateforme
    from apps.entreprises.models import Entreprise

    with portee_plateforme(motif="suite d'étanchéité : complément du jeu de test"):
        entreprise = Entreprise.objects.get(slug=slug)
        _facturation(entreprise, slug)
        _demande_inscription(entreprise, slug)
    with contexte_entreprise(entreprise):
        _projets(slug)
        _ged(slug)
        _etudes(slug)
        _stock_et_tiers(slug)


def _projets(slug: str) -> None:
    from apps.chantier.models.synthese import SynthesePeriodique
    from apps.projets.models import (
        Avenant,
        Dependance,
        Element,
        ExceptionCalendrier,
        ListeValeursEntreprise,
        ModeleDecoupageEntreprise,
        Projet,
        ValeurListeEntreprise,
    )

    aujourdhui = timezone.localdate()
    projet = Projet.objects.get(reference="TEST-2026-002")

    if not Avenant.objects.filter(numero=MARQUE).exists():
        Avenant.objects.create(
            projet=projet, numero=MARQUE, date_signature=aujourdhui, objet="Avenant de test"
        )
    if not ExceptionCalendrier.objects.filter(motif=MARQUE).exists():
        ExceptionCalendrier.objects.create(
            date=aujourdhui + timedelta(days=400), ouvre=False, motif=MARQUE
        )
    liste = ListeValeursEntreprise.objects.filter(libelle=MARQUE).first()
    if liste is None:
        liste = ListeValeursEntreprise.objects.create(libelle=MARQUE)
    if not ValeurListeEntreprise.objects.filter(libelle=MARQUE).exists():
        ValeurListeEntreprise.objects.create(liste_entreprise=liste, libelle=MARQUE)
    if not ModeleDecoupageEntreprise.objects.filter(nom=MARQUE).exists():
        ModeleDecoupageEntreprise.objects.create(nom=MARQUE)
    if not SynthesePeriodique.objects.filter(projet=projet).exists():
        SynthesePeriodique.objects.create(
            projet=projet,
            type="HEBDOMADAIRE",
            date_debut=aujourdhui - timedelta(days=13),
            date_fin=aujourdhui - timedelta(days=7),
        )
    if not Dependance.objects.filter(projet=projet).exists():
        feuilles = list(
            Element.objects.filter(projet=projet, enfants__isnull=True).order_by("ordre", "pk")[:2]
        )
        Dependance.objects.create(projet=projet, predecesseur=feuilles[0], successeur=feuilles[1])


def _fichier_pdf_vierge(nom_fichier: str):
    """Produit un fichier PDF minimal en mémoire pour les pièces jointes de test."""
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from pypdf import PdfWriter

    tampon = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(tampon)
    return SimpleUploadedFile(nom_fichier, tampon.getvalue(), content_type="application/pdf")


def _ged(slug: str) -> None:
    from apps.accounts.models import Utilisateur
    from apps.core.enums import CategorieDocument
    from apps.ged.models import Document, PartageDocument
    from apps.ged.services.documents import deposer_document
    from apps.ged.services.partages import creer_partage_document
    from apps.projets.models import Projet

    projet = Projet.objects.get(reference="TEST-2026-002")
    fondateur = Utilisateur.objects.filter(is_owner=True).first()
    nom_doc = f"Document {MARQUE}"
    doc = Document.objects.filter(projet=projet, nom=nom_doc).first()
    if doc is None:
        fichier = _fichier_pdf_vierge(f"etancheite_{slug}.pdf")
        doc, _version = deposer_document(
            projet=projet,
            categorie=CategorieDocument.PLANS,
            fichier=fichier,
            nom=nom_doc,
            createur=fondateur,
            notifier=False,
        )
    if not PartageDocument.objects.filter(document=doc).exists():
        creer_partage_document(document=doc, utilisateur=fondateur, destinataire=MARQUE)


def _etudes(slug: str) -> None:
    """Crée un dossier d'étude et une dérogation liés au document GED témoin pour les routes A2."""
    from apps.accounts.models import Utilisateur
    from apps.core.enums import EtapeEtude, PorteeVerrouEtude, StatutDossierEtude
    from apps.etudes.models import DerogationEtude, DossierEtude
    from apps.ged.models import Document
    from apps.projets.models import Projet

    projet = Projet.objects.get(reference="TEST-2026-002")
    fondateur = Utilisateur.objects.filter(is_owner=True).first()
    doc = Document.objects.filter(projet=projet, nom=f"Document {MARQUE}").first()
    if doc is None or fondateur is None:
        return

    ref = f"ETU-{MARQUE}"
    dossier = DossierEtude.objects.filter(projet=projet, reference=ref).first()
    if dossier is None:
        dossier = DossierEtude.objects.create(
            projet=projet,
            reference=ref,
            titre=f"Dossier d'étude {MARQUE} ({slug})",
            portee_verrou=PorteeVerrouEtude.CIBLEE,
            document_courant=doc,
            numero_version_courante=1,
            depose_le=timezone.now(),
            etape_entree_le=timezone.now(),
            etape_courante=EtapeEtude.NORMALISATION,
            statut=StatutDossierEtude.EN_COURS_VISAS,
            cree_par=fondateur,
        )

    if not DerogationEtude.objects.filter(dossier=dossier).exists():
        DerogationEtude.objects.create(
            dossier=dossier,
            motif=f"Dérogation témoin suite d'étanchéité pour {slug} (au moins 30 caractères).",
            accord_moa_document=doc,
            accorde_par=fondateur,
            est_active=False,
            est_revoquee=True,
            cloturee_le=timezone.now(),
            cloturee_par=fondateur,
            motif_cloture="Clôture témoin étanchéité",
        )


def _stock_et_tiers(slug: str) -> None:
    """Crée les enregistrements stock, parc et article fournisseur nécessaires aux routes F9."""
    from apps.accounts.models import Utilisateur
    from apps.projets.models import Projet
    from apps.stock.models import (
        AchatDirectTerrain,
        ArticleCatalogue,
        BonCommande,
        DemandeApprovisionnement,
        EquipementParc,
        MobilisationEquipement,
        ReceptionChantier,
        SessionInventaire,
        TransfertStock,
    )
    from apps.tiers.models import ArticleFournisseur, Tiers

    projet = Projet.objects.get(reference="TEST-2026-002")
    projet_dest = Projet.objects.get(reference="TEST-2026-006")
    fondateur = Utilisateur.objects.filter(is_owner=True).first()
    tiers = Tiers.objects.order_by("pk").first()

    article = ArticleCatalogue.objects.filter(code=f"ART-{MARQUE}").first()
    if article is None:
        article = ArticleCatalogue.objects.create(
            code=f"ART-{MARQUE}",
            designation=f"Article {MARQUE}",
        )

    if tiers is not None and not ArticleFournisseur.objects.filter(
        tiers=tiers, article=article
    ).exists():
        ArticleFournisseur.objects.create(
            tiers=tiers,
            article=article,
            reference_fournisseur=MARQUE,
        )

    ref_da = f"DA-{MARQUE}-{slug}"
    da = DemandeApprovisionnement.objects.filter(reference=ref_da).first()
    if da is None:
        da = DemandeApprovisionnement.objects.create(
            reference=ref_da,
            projet=projet,
            emetteur=fondateur,
        )

    ref_bc = f"BC-{MARQUE}-{slug}"
    bc = BonCommande.objects.filter(reference=ref_bc).first()
    if bc is None:
        bc = BonCommande.objects.create(
            reference=ref_bc,
            demande_appro=da,
            projet=projet,
            fournisseur=tiers,
            emetteur=fondateur,
        )

    if not ReceptionChantier.objects.filter(bon_commande=bc).exists():
        ReceptionChantier.objects.create(
            bon_commande=bc,
            magasinier=fondateur,
            numero_brv=f"BRV-{MARQUE}-{slug}",
        )

    ref_ad = f"AD-{MARQUE}-{slug}"
    if not AchatDirectTerrain.objects.filter(reference=ref_ad).exists():
        AchatDirectTerrain.objects.create(
            reference=ref_ad,
            projet=projet,
            article=article,
            fournisseur=tiers,
            quantite=Decimal("1.000"),
            acheteur=fondateur,
            fichier_justificatif=_fichier_pdf_vierge(f"ad_etancheite_{slug}.pdf"),
        )

    ref_tr = f"TR-{MARQUE}-{slug}"
    if not TransfertStock.objects.filter(reference=ref_tr).exists():
        TransfertStock.objects.create(
            reference=ref_tr,
            projet_source=projet,
            projet_destination=projet_dest,
            article=article,
            quantite_expediee=Decimal("1.000"),
            expedie_par=fondateur,
            motif=MARQUE,
        )

    ref_inv = f"INV-{MARQUE}-{slug}"
    if not SessionInventaire.objects.filter(reference=ref_inv).exists():
        SessionInventaire.objects.create(
            reference=ref_inv,
            projet=projet,
            magasinier=fondateur,
        )

    equipement = EquipementParc.objects.filter(code=f"EQ-{MARQUE}").first()
    if equipement is None:
        equipement = EquipementParc.objects.create(
            code=f"EQ-{MARQUE}",
            designation=f"Engin {MARQUE}",
            projet_actuel=projet,
        )

    if not MobilisationEquipement.objects.filter(equipement=equipement, projet=projet).exists():
        MobilisationEquipement.objects.create(
            equipement=equipement,
            projet=projet,
            responsable=fondateur,
        )


def _facturation(entreprise, slug: str) -> None:
    from apps.billing.models import Abonnement, Facture, PaiementAbonnement, Plan

    aujourdhui = timezone.localdate()
    abonnement = Abonnement.objects.filter(entreprise=entreprise).first()
    if abonnement is None:
        abonnement = Abonnement.objects.create(
            entreprise=entreprise,
            plan=Plan.objects.order_by("code").first(),
            statut=Abonnement.Statut.ACTIF,
            date_debut=aujourdhui - timedelta(days=30),
            date_fin=aujourdhui + timedelta(days=335),
        )
    numero = f"FAC-{MARQUE}-{slug}"
    facture = Facture.objects.filter(numero=numero).first()
    if facture is None:
        facture = Facture.objects.create(
            numero=numero,
            abonnement=abonnement,
            entreprise=entreprise,
            periode_debut=abonnement.date_debut,
            periode_fin=abonnement.date_fin,
            montant_ht=10_000,
            montant_tva=1_800,
            montant_ttc=11_800,
            date_echeance=aujourdhui,
        )
    reference = f"CMD-{MARQUE}-{slug}"
    if not PaiementAbonnement.objects.filter(reference_commande=reference).exists():
        PaiementAbonnement.objects.create(
            facture=facture,
            reference_commande=reference,
            reference_transaction=f"TX-{MARQUE}-{slug}",
            montant=11_800,
        )


def _demande_inscription(entreprise, slug: str) -> None:
    from apps.entreprises.models import DemandeInscription

    if DemandeInscription.objects.filter(entreprise=entreprise).exists():
        return
    maintenant = timezone.now()
    DemandeInscription.objects.create(
        raison_sociale=entreprise.raison_sociale,
        pays="CI",
        email=f"inscription@{slug}.ci",
        slug_reserve=slug,
        empreinte=f"{MARQUE}-{slug}",
        expire_le=maintenant + timedelta(days=1),
        cgu_version="1",
        cgu_acceptees_le=maintenant,
        statut=DemandeInscription.Statut.ACTIVEE,
        entreprise=entreprise,
    )
