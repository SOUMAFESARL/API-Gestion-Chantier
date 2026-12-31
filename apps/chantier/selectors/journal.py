"""Lectures et projections du journal de chantier (arbre, équipes, calendrier ouvré et F3)."""

from collections import OrderedDict, defaultdict
from collections.abc import Iterable
from copy import copy
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q

from apps.accounts.models import Utilisateur
from apps.chantier.models import Blocage, JournalChantier, RelanceJournal
from apps.chantier.services import signatures as circuit_signatures
from apps.chantier.services.equipes_journal import (
    detecter_conflits_equipes,
    effectif_present,
    equipes_du_journal,
    equipes_par_feuille,
)
from apps.chantier.services.fonctions import (
    APPROUVER,
    ARBITRER_CONFLITS,
    REDIGER,
    VALIDER,
    chemins_des_cases,
    projets_ids_avec_permission_chantier,
    tient_fonction,
    titulaire_de,
    titulaires,
)
from apps.chantier.services.journal import (
    aujourdhui,
    cases_du_journal,
    jours_saisissables_projet,
    migrer_saisie_ancienne,
    premier_jour_rapport,
    statut_journal,
)
from apps.chantier.services.postes import (
    equipe_correspond_au_poste,
    fusionner_postes_catalogue,
    infos_poste,
    memes_postes,
    normaliser_code_poste,
    ordre_poste,
    postes_attendus_pour_perimetre,
    postes_du_projet,
    tache_correspond_au_poste,
    tous_postes_du_projet,
)
from apps.core.droits import est_dg
from apps.core.enums import ModeExecution, StatutActivite, StatutBlocage
from apps.core.permissions import filtrer_queryset_par_affectations
from apps.projets.models import ModeMesure, Projet
from apps.projets.selectors.arbre import Arbre, charger_arbre
from apps.projets.services.calendrier_ouvre import Calendrier, calendrier_projet
from apps.projets.services.meteo import meteo_suggeree_journal
from apps.projets.services.referentiels import (
    libelle_mode_execution,
    mode_base,
    table_modes_execution,
)
from apps.projets.services.sante_calculs import (
    calculer_arbre,
    calculer_avancement_physique_feuille,
    calculer_avancement_temporel_element,
    calculer_temporels_arbre,
    resultat_projet,
)

SECTIONS_UNIFIEES = ["AVANCEMENT", "MATERIAUX", "LIVRAISONS", "EQUIPEMENTS"]


def nom(utilisateur) -> str:
    return f"{utilisateur.prenom} {utilisateur.nom}".strip() if utilisateur else ""


def journaux_visibles(request):
    qs = (
        JournalChantier.objects.filter(
            rapport__supprime_le__isnull=True,
            rapport__projet__supprime_le__isnull=True,
        )
        .select_related(
            "rapport",
            "rapport__projet",
            "rapport__projet__chef_projet",
            "rapport__auteur",
            "rapport__valide_par",
            "valide_ct_par",
        )
        .prefetch_related("alertes")
    )
    return filtrer_queryset_par_affectations(
        qs, request.user, champ_projet="rapport__projet_id", request=request
    )


def projets_visibles(request):
    return filtrer_queryset_par_affectations(
        Projet.objects.select_related("chef_projet"), request.user, request=request
    )


def pour_auteur(qs, utilisateur):
    return qs.filter(~Q(rapport__statut="BROUILLON") | Q(rapport__auteur=utilisateur))


def filtre_journaux(qs, filtres, utilisateur):
    for cle, champ in (
        ("projet", "rapport__projet_id"),
        ("date", "rapport__date_rapport"),
        ("poste", "rapport__poste"),
        ("date_debut", "rapport__date_rapport__gte"),
        ("date_fin", "rapport__date_rapport__lte"),
    ):
        if cle in filtres:
            qs = qs.filter(**{champ: filtres[cle]})
    if filtres.get("auteur") == "moi":
        qs = qs.filter(rapport__auteur=utilisateur)
    statut = filtres.get("statut")
    if statut in ("VALIDE", "VALIDE_CT"):
        qs = qs.filter(rapport__statut="SOUMIS", valide_ct_le__isnull=False)
    elif statut == "SOUMIS":
        qs = qs.filter(rapport__statut="SOUMIS", valide_ct_le__isnull=True)
    elif statut:
        qs = qs.filter(
            rapport__statut="APPROUVE" if statut in ("APPROUVE", "APPROUVE_CP") else statut
        )
    return qs.order_by("-rapport__date_rapport", "-modifie_le")


def _calendrier_autour_arbre(arbre: Arbre, jour: date) -> Calendrier:
    annees = {jour.year - 1, jour.year, jour.year + 1}
    for e in arbre.elements:
        for d in (
            e.date_debut_baseline,
            e.date_fin_baseline,
            e.date_debut_prevue,
            e.date_fin_prevue,
        ):
            if d is not None:
                annees.add(d.year)
    return calendrier_projet(arbre.projet, date(min(annees), 1, 1), date(max(annees), 12, 31))


def rapport_precedent_chronologique(
    qs_projet, projet, jour: date, poste: str, *, exclure_brouillons: bool = True
):
    """Trouve le rapport immédiatement antérieur selon l'ordre chronologique des postes.

    - Sur le même jour `jour` : uniquement les postes strictement antérieurs dans l'ordre du
      chantier (ex. Matin avant Après-midi, Après-midi avant Nuit) — jamais un poste ultérieur.
    - Sinon : le dernier poste soumis du jour précédent le plus récent.
    """
    postes_proj = postes_du_projet(projet, jour)
    poste_norm = normaliser_code_poste(poste)
    rang_courant = ordre_poste(projet, poste_norm, jour, postes=postes_proj)

    base = qs_projet.filter(rapport__projet=projet)
    if exclure_brouillons:
        base = base.exclude(rapport__statut="BROUILLON")

    candidats_jour = list(
        base.filter(rapport__date_rapport=jour).select_related("rapport", "rapport__auteur")
    )
    anterieurs_jour = [
        j
        for j in candidats_jour
        if not memes_postes(projet, j.rapport.poste, poste_norm, jour, postes=postes_proj)
        and ordre_poste(projet, j.rapport.poste, jour, postes=postes_proj) < rang_courant
    ]
    if anterieurs_jour:
        anterieurs_jour.sort(
            key=lambda j: (
                ordre_poste(projet, j.rapport.poste, jour, postes=postes_proj),
                j.rapport.soumis_le.isoformat() if j.rapport.soumis_le else "",
                j.modifie_le.isoformat(),
            ),
            reverse=True,
        )
        return anterieurs_jour[0]

    derniere_date = (
        base.filter(rapport__date_rapport__lt=jour)
        .order_by("-rapport__date_rapport")
        .values_list("rapport__date_rapport", flat=True)
        .first()
    )
    if derniere_date is None:
        return None
    postes_veille = postes_du_projet(projet, derniere_date)
    candidats_veille = list(
        base.filter(rapport__date_rapport=derniere_date).select_related(
            "rapport", "rapport__auteur"
        )
    )
    if not candidats_veille:
        return None
    candidats_veille.sort(
        key=lambda j: (
            ordre_poste(projet, j.rapport.poste, derniere_date, postes=postes_veille),
            j.rapport.soumis_le.isoformat() if j.rapport.soumis_le else "",
            j.modifie_le.isoformat(),
        ),
        reverse=True,
    )
    return candidats_veille[0]


def noms_des_titulaires(projet, permission, chemins=()) -> str:
    """Les personnes qui tiennent la fonction sur la partie du projet, en clair."""
    return ", ".join(
        nom(t.utilisateur) for t in titulaires(projet, permission) if t.concerne(chemins)
    )


def contexte_projet(
    projet,
    jour: date,
    *,
    chemins=(),
    auteur=None,
    previsions_veille_ids: set[str] | None = None,
    conserver_ids: Iterable[str] = (),
    poste: str | None = None,
    rapport_exclu_id=None,
):
    """Ce que le rédacteur saisit, sur sa partie du projet (`chemins` ; vide : tout le projet)."""
    from apps.projets.services.avancement import quantites_synchronisees

    intervenants = {
        "REDACTION": nom(auteur) if auteur else noms_des_titulaires(projet, REDIGER, chemins),
        "VALIDATION": noms_des_titulaires(projet, VALIDER, chemins),
        "APPROBATION": noms_des_titulaires(projet, APPROUVER, chemins),
    }
    table_modes = table_modes_execution()
    cases = cases_du_journal(projet, chemins, jour=jour, conserver_ids=conserver_ids)
    numeros = cases.arbre.numerotation()
    cal = _calendrier_autour_arbre(cases.arbre, jour)
    aff_feuilles = equipes_par_feuille(cases)
    prev_ids = set(previsions_veille_ids or ())
    postes_proj = postes_du_projet(projet, jour)
    rang_courant = ordre_poste(projet, poste, jour, postes=postes_proj) if poste else None

    # Seuls les rapports validés ou approuvés alimentent les cumuls de référence (A5),
    # en incluant les postes strictement antérieurs déjà validés/approuvés le même jour (A6).
    cumuls_q = defaultdict(float)
    cumuls_pct = defaultdict(float)
    bases_q = {}
    precedents_qs = (
        JournalChantier.objects.filter(
            rapport__projet=projet,
            rapport__date_rapport__lte=jour,
            rapport__supprime_le__isnull=True,
        )
        .filter(
            Q(rapport__statut="APPROUVE") | Q(rapport__statut="SOUMIS", valide_ct_le__isnull=False)
        )
        .order_by("rapport__date_rapport", "rapport__soumis_le")
    )
    if rapport_exclu_id:
        precedents_qs = precedents_qs.exclude(rapport_id=rapport_exclu_id)
    for date_r, poste_r, s_prec, photo_prec in precedents_qs.values_list(
        "rapport__date_rapport", "rapport__poste", "saisie", "photographie"
    ):
        if date_r == jour:
            if rang_courant is None:
                continue
            if ordre_poste(projet, poste_r, jour, postes=postes_proj) >= rang_courant:
                continue
        for act_photo in (photo_prec or {}).get("activites", []):
            bases_q.setdefault(str(act_photo["activite_id"]), act_photo.get("cumul_veille") or 0)
        for ligne in (s_prec or {}).get("activites", []) + (s_prec or {}).get("production", []):
            aid = str(ligne.get("activite_id") or "")
            if not aid:
                continue
            cumuls_q[aid] += ligne.get("quantite_jour") or 0
            if ligne.get("pourcentage_jour") is not None:
                cumuls_pct[aid] = max(cumuls_pct[aid], float(ligne["pourcentage_jour"]))

    # Vérifier si des rapports approuvés existent >= ce poste (ne pas imputer le futur à la veille)
    approuves_ulterieurs = set()
    ult_qs = JournalChantier.objects.filter(
        rapport__projet=projet,
        rapport__date_rapport__gte=jour,
        rapport__supprime_le__isnull=True,
        rapport__statut="APPROUVE",
    )
    for date_r, poste_r, s_ult in ult_qs.values_list(
        "rapport__date_rapport", "rapport__poste", "saisie"
    ):
        if (
            date_r == jour
            and rang_courant is not None
            and ordre_poste(projet, poste_r, jour, postes=postes_proj) < rang_courant
        ):
            continue
        for ligne in (s_ult or {}).get("activites", []):
            if ligne.get("activite_id"):
                approuves_ulterieurs.add(str(ligne["activite_id"]))

    synchronisees = quantites_synchronisees(projet)
    aucune_date_arbre = all(f.date_debut_prevue is None for f in cases.feuilles.values())

    charges_lots, charges_activites = [], []
    sections = ["MATERIAUX", "LIVRAISONS", "EQUIPEMENTS"]
    if cases.feuilles:
        sections.insert(0, "AVANCEMENT")

    for id_groupe, groupe in cases.groupes.items():
        mode = cases.mode(groupe)
        base = mode_base(mode, table_modes)
        code_groupe = groupe.code or numeros.get(groupe.pk) or ""
        charges_lots.append(
            {
                "id": id_groupe,
                "code": code_groupe,
                "nom": " / ".join(cases.arbre.chemin_libelles(groupe)),
                "mode_execution": "REGIE_DIRECTE" if base == ModeExecution.REGIE else base,
                "mode_execution_libelle": libelle_mode_execution(mode, table_modes),
                "projet_id": str(projet.id),
                "projet_nom": projet.nom,
                "projet_reference": projet.reference,
                "redacteur_nom": intervenants["REDACTION"],
                "date_debut": (
                    groupe.date_debut_prevue.isoformat()
                    if groupe.date_debut_prevue
                    else None
                ),
                "date_fin": (
                    groupe.date_fin_prevue.isoformat()
                    if groupe.date_fin_prevue
                    else None
                ),
            }
        )
        for activite in cases.feuilles_par_groupe.get(id_groupe, []):
            identifiant = str(activite.id)
            mode_m = activite.mode_mesure or ModeMesure.QUANTITE
            base_repli = max(
                0.0,
                float(
                    (activite.quantite_realisee or Decimal("0"))
                    - synchronisees.get(identifiant, Decimal("0"))
                ),
            )
            pct_base = (
                0.0
                if identifiant in approuves_ulterieurs
                else float(activite.pourcentage_declare or 0)
            )
            pct_veille = round(max(pct_base, cumuls_pct[identifiant]), 2)
            attendue = bool(
                (activite.date_debut_prevue is not None and activite.date_debut_prevue <= jour)
                or cases.arbre.commence(activite)
                or identifiant in prev_ids
                or aucune_date_arbre
            )
            theo = calculer_avancement_temporel_element(activite, jour, cal) or 0.0
            corresp_poste, autorises = tache_correspond_au_poste(
                projet, activite, cases.arbre, poste, jour, postes=postes_proj
            )
            postes_elem = fusionner_postes_catalogue(
                postes_proj,
                tous_postes_du_projet(projet, jour, arbre=cases.arbre),
            )
            libelles_postes = [
                infos_poste(projet, c, jour, postes=postes_elem)["libelle"] for c in autorises
            ]
            charges_activites.append(
                {
                    "activite_id": identifiant,
                    "lot_id": id_groupe,
                    "mode_mesure": mode_m,
                    "code": activite.code or numeros.get(activite.pk) or "",
                    "libelle": activite.libelle,
                    "chemin_libelle": " / ".join(cases.arbre.chemin_libelles(activite)),
                    "unite": activite.unite,
                    "quantite_prevue": float(activite.quantite_prevue or 0),
                    "cumul_veille": round(
                        bases_q.get(identifiant, base_repli) + cumuls_q[identifiant], 3
                    ),
                    "pourcentage_veille": pct_veille,
                    "avancement_theorique": theo,
                    "equipes_affectees": aff_feuilles.get(identifiant, []),
                    "attendue_ce_jour": attendue,
                    "postes_autorises": autorises,
                    "postes_autorises_libelles": libelles_postes,
                    "correspond_au_poste": corresp_poste,
                    "date_debut": (
                        activite.date_debut_prevue.isoformat()
                        if activite.date_debut_prevue
                        else None
                    ),
                    "date_fin": (
                        activite.date_fin_prevue.isoformat()
                        if activite.date_fin_prevue
                        else None
                    ),
                }
            )

    equipes = equipes_du_journal(cases, jour)
    if equipes or cases.feuilles:
        sections.append("EQUIPES")

    from apps.stock.selectors import (
        lister_equipements_pour_journal,
        soldes_articles_projet_et_catalogue,
    )

    stock_journal = soldes_articles_projet_et_catalogue(projet)
    equipements_parc = lister_equipements_pour_journal(projet)

    return {
        "projet": {
            "id": str(projet.id),
            "nom": projet.nom,
            "reference": projet.reference,
            "redacteur_nom": intervenants["REDACTION"],
        },
        "lots": charges_lots,
        "sections": sections,
        "activites": charges_activites,
        "equipes": equipes,
        "materiaux": stock_journal["materiaux"],
        "catalogue_articles": stock_journal["catalogue_articles"],
        "equipements_parc": equipements_parc,
        "localisation": ", ".join(filter(None, [projet.quartier, projet.ville])),
        "validateurs_nom": intervenants["VALIDATION"],
        "approbateurs_nom": intervenants["APPROBATION"],
    }


#: Marque « non fourni » : `None` voudrait dire « pas de relance aujourd'hui ».
_A_LIRE = object()


def relances_du_jour(projet_ids, debut, fin) -> dict:
    return {
        (
            r.projet_id,
            r.redacteur_id,
            r.date_rapport,
            normaliser_code_poste(r.poste),
        ): r.cree_le.isoformat()
        for r in RelanceJournal.objects.filter(
            projet_id__in=projet_ids, date_rapport__range=[debut, fin], jour=aujourdhui()
        )
    }


def cle_ligne(journal) -> tuple:
    r = journal.rapport
    return (r.projet_id, r.auteur_id, r.date_rapport, normaliser_code_poste(r.poste))


def existant(journal):
    statut = statut_journal(journal)
    saisie = (
        migrer_saisie_ancienne(journal.saisie)
        if statut in ("BROUILLON", "REJETE")
        else journal.saisie
    )
    poste_code = normaliser_code_poste(journal.rapport.poste)
    info = infos_poste(journal.rapport.projet, poste_code, journal.rapport.date_rapport)
    return {
        "id": str(journal.rapport_id),
        "poste": poste_code,
        "poste_libelle": info["libelle"],
        "poste_famille": info["poste_journal"],
        "statut": statut,
        "saisie": saisie,
        "enregistre_le": journal.modifie_le.isoformat(),
        "commentaire_rejet": journal.rapport.commentaire_validation
        if journal.rapport.statut == "REJETE"
        else None,
        "alertes_envoyees": [a.cle for a in journal.alertes.all()],
        "arbitrage_conflit": journal.arbitrage_conflit or {},
    }


def blocages_ouverts_projet(projet) -> list[dict]:
    """Les blocages toujours actifs sur le chantier, rappelés au rédacteur."""
    qs = (
        Blocage.objects.filter(
            projet=projet,
            statut__in=[StatutBlocage.OUVERT, StatutBlocage.PRIS_EN_CHARGE],
            supprime_le__isnull=True,
        )
        .select_related("element")
        .order_by("-ouvert_le")[:25]
    )
    return [
        {
            "id": str(b.id),
            "titre": b.titre,
            "severite": b.severite,
            "statut": b.statut,
            "element_id": str(b.element_id) if b.element_id else None,
            "element_libelle": b.element.libelle if b.element else None,
            "ouvert_le": b.ouvert_le.isoformat(),
        }
        for b in qs
    ]


def _normaliser_contexte_lu(contexte: dict) -> dict:
    """Assure la compatibilité des photographies figées avant la refonte."""
    c = dict(contexte)
    proj = dict(c.get("projet") or {})
    if "redacteur_nom" not in proj:
        proj["redacteur_nom"] = proj.get("chef_chantier_nom") or ""
    c["projet"] = proj
    if "validateurs_nom" not in c:
        c["validateurs_nom"] = c.get("conducteur_travaux_nom") or ""
    if "approbateurs_nom" not in c:
        c["approbateurs_nom"] = c.get("chef_projet_nom") or ""
    lots = []
    for lot in c.get("lots") or []:
        copie_lot = dict(lot)
        if "redacteur_nom" not in copie_lot:
            copie_lot["redacteur_nom"] = copie_lot.get("chef_chantier_nom") or proj["redacteur_nom"]
        lots.append(copie_lot)
    c["lots"] = lots
    acts = []
    for act in c.get("activites") or []:
        copie_act = dict(act)
        copie_act.setdefault("mode_mesure", "QUANTITE")
        copie_act.setdefault("chemin_libelle", copie_act.get("libelle", ""))
        copie_act.setdefault("pourcentage_veille", 0.0)
        copie_act.setdefault("equipes_affectees", [])
        copie_act.setdefault("attendue_ce_jour", True)
        copie_act.setdefault("postes_autorises", [])
        copie_act.setdefault("postes_autorises_libelles", [])
        copie_act.setdefault("correspond_au_poste", True)
        acts.append(copie_act)
    c["activites"] = acts
    return c


def preparation(
    projet,
    jour: date,
    *,
    journal=None,
    precedent=None,
    utilisateur=None,
    poste: str | None = None,
):
    from apps.projets.models.calendrier import (
        CalendrierProjet,
        CycleRotationEquipe,
    )

    cal_proj = CalendrierProjet.objects.filter(projet=projet, supprime_le__isnull=True).first()
    postes_proj = postes_du_projet(projet, jour, cal_proj=cal_proj)
    regime_rotation = cal_proj.regime_rotation if cal_proj is not None else "STANDARD"
    arbre = charger_arbre(projet)

    if journal:
        chemins = chemins_des_cases(journal.perimetre_ids)
        postes_travail = postes_attendus_pour_perimetre(
            projet, arbre, chemins=chemins, jour=jour, postes=postes_proj
        )
        poste_code = normaliser_code_poste(journal.rapport.poste or poste)
    else:
        redacteur = titulaire_de(projet, utilisateur, REDIGER)
        chemins = redacteur.chemins if redacteur else ()
        postes_travail = postes_attendus_pour_perimetre(
            projet, arbre, chemins=chemins, jour=jour, postes=postes_proj
        )
        poste_code = (
            normaliser_code_poste(poste)
            if poste
            else (postes_travail[0]["code"] if postes_travail else "JOURNEE")
        )

    postes_catalogue = fusionner_postes_catalogue(
        postes_travail,
        tous_postes_du_projet(projet, jour, cal_proj=cal_proj, arbre=arbre),
    )
    info_poste_courant = infos_poste(projet, poste_code, jour, postes=postes_catalogue)
    horaires_defaut = {
        "heure_debut": info_poste_courant["debut"],
        "heure_fin": info_poste_courant["fin"],
        "chevauche_minuit": bool(info_poste_courant["chevauche_minuit"]),
    }

    saisie_precedente = migrer_saisie_ancienne(precedent.saisie) if precedent else {}
    passation_texte = (saisie_precedente.get("passation_sortante") or "").strip()
    if precedent and passation_texte:
        poste_prec = normaliser_code_poste(precedent.rapport.poste)
        info_prec = infos_poste(projet, poste_prec, precedent.rapport.date_rapport)
        passation_entrante = {
            "texte": passation_texte,
            "poste": poste_prec,
            "poste_libelle": info_prec["libelle"],
            "poste_famille": info_prec["poste_journal"],
            "date": precedent.rapport.date_rapport.isoformat(),
            "auteur": nom(precedent.rapport.auteur),
        }
    else:
        passation_entrante = None
    previsions_veille = [
        {
            "activite_id": p.get("activite_id"),
            "equipe_id": p.get("equipe_id"),
            "activite": p.get("activite") or "",
            "equipe": p.get("equipe") or "",
            "objectif": p.get("objectif") or "",
            "prerequis": p.get("prerequis") or "",
        }
        for p in saisie_precedente.get("previsions", [])
    ]
    prev_ids = {str(p["activite_id"]) for p in previsions_veille if p.get("activite_id")}

    conserver_ids = set()
    if journal and journal.saisie:
        s_ex = migrer_saisie_ancienne(journal.saisie)
        for a in s_ex.get("activites", []):
            if a.get("activite_id"):
                conserver_ids.add(str(a["activite_id"]))
        for lot in s_ex.get("lots_travailles", []):
            if lot.get("lot_id"):
                conserver_ids.add(str(lot["lot_id"]))

    contexte = (
        _normaliser_contexte_lu(journal.photographie)
        if journal
        and journal.photographie
        and statut_journal(journal) not in ("BROUILLON", "REJETE")
        else contexte_projet(
            projet,
            jour,
            chemins=chemins,
            auteur=utilisateur,
            previsions_veille_ids=prev_ids,
            conserver_ids=conserver_ids,
            poste=poste_code,
            rapport_exclu_id=journal.rapport_id if journal else None,
        )
    )

    reprises = {
        "equipements": [
            {
                "equipement_id": (
                    str(ligne["equipement_id"]) if ligne.get("equipement_id") else None
                ),
                "hors_parc": bool(ligne.get("hors_parc", False)),
                "designation": ligne.get("designation") or "",
                "reference": ligne.get("reference") or "",
                "propriete": ligne.get("propriete") or "",
                "operateur": ligne.get("operateur") or "",
                "usage": ligne.get("usage") or "",
            }
            for ligne in saisie_precedente.get("equipements", [])
        ],
        "equipes": [
            {
                "equipe_id": str(ligne["equipe_id"]),
                "presents": [str(p) for p in ligne.get("presents", [])],
            }
            for ligne in saisie_precedente.get("equipes", [])
        ],
    }

    equipes_preparees = list(contexte.get("equipes", []))
    equipes_ids = [eq.get("equipe_id") for eq in equipes_preparees if eq.get("equipe_id")]
    rotations_map = {
        str(r.equipe_id): r
        for r in CycleRotationEquipe.objects.filter(
            equipe_id__in=equipes_ids, supprime_le__isnull=True
        )
    } if equipes_ids else {}
    for eq in equipes_preparees:
        rot = rotations_map.get(str(eq.get("equipe_id")))
        if rot and rot.actif:
            poste_rot_brut = str(rot.poste_travail or "").strip()
            eq["en_jour_off"] = not rot.est_en_poste(jour)
            eq["correspond_au_poste"] = equipe_correspond_au_poste(
                rot, poste_code, projet, jour, postes=postes_catalogue
            )
            if poste_rot_brut:
                info_rot = infos_poste(projet, poste_rot_brut, jour, postes=postes_catalogue)
                eq["poste_travail"] = normaliser_code_poste(poste_rot_brut)
                eq["poste_travail_libelle"] = info_rot["libelle"]
            else:
                eq["poste_travail"] = ""
                eq["poste_travail_libelle"] = ""
            eq["heure_debut"] = rot.heure_debut
            eq["heure_fin"] = rot.heure_fin
            eq["chevauche_minuit"] = bool(rot.chevauche_minuit)
        else:
            eq["en_jour_off"] = False
            eq["correspond_au_poste"] = True

    conflits_equipes = (
        detecter_conflits_equipes(
            (journal.saisie or {}).get("equipes", []),
            projet=projet,
            jour=jour,
            poste=poste_code,
            auteur=utilisateur,
            rapport_exclu_id=journal.rapport_id,
            utilisateur_lecteur=utilisateur,
        )
        if journal and (journal.saisie or {}).get("equipes")
        else []
    )
    peut_arbitrer = bool(
        utilisateur
        and (
            getattr(utilisateur, "is_superuser", False)
            or est_dg(utilisateur)
            or tient_fonction(projet, utilisateur, ARBITRER_CONFLITS)
        )
    )

    est_ouvre = calendrier_projet(projet, jour, jour).est_ouvre(jour)

    return {
        "aujourdhui": aujourdhui().isoformat(),
        "poste": poste_code,
        "poste_libelle": info_poste_courant["libelle"],
        "poste_famille": info_poste_courant["poste_journal"],
        "est_jour_ouvre": est_ouvre,
        "horaires_defaut": horaires_defaut,
        "regime_rotation": regime_rotation,
        "postes_travail": postes_travail,
        "jours_saisissables": [
            d.isoformat()
            for d in jours_saisissables_projet(projet, conserver=[jour] if journal else ())
        ],
        # Le premier jour qui attend un rapport : l'écran en tire la raison d'un jour refusé
        # (chantier pas encore commencé ou enregistré) au lieu de la deviner.
        "premier_jour": premier_jour_rapport(projet).isoformat(),
        "meteo_suggeree": meteo_suggeree_journal(projet.ville),
        "passation_entrante": passation_entrante,
        "previsions_veille": previsions_veille,
        "blocages_ouverts": blocages_ouverts_projet(projet),
        **{
            k: contexte[k]
            for k in (
                "projet",
                "lots",
                "sections",
                "activites",
                "materiaux",
                "catalogue_articles",
                "equipements_parc",
            )
        },
        "equipes": equipes_preparees,
        "reprises": reprises,
        "conflits_equipes": conflits_equipes,
        "peut_arbitrer_conflits": peut_arbitrer,
        "verrou_etudes": _evaluer_verrou_etudes_sur(projet),
        "rapport": existant(journal) if journal else None,
    }


def _evaluer_verrou_etudes_sur(projet):
    from apps.etudes.services.verrou import evaluer_verrou_etudes_projet

    return evaluer_verrou_etudes_projet(projet)


def reference(journal):
    r = journal.rapport
    base = f"RJ-{r.projet.reference}-{r.date_rapport:%Y%m%d}"
    poste = getattr(r, "poste", "JOURNEE") or "JOURNEE"
    return f"{base}-{poste}" if poste != "JOURNEE" else base


def _signataires(journal, etape, *, ouverte, rejete) -> list[dict]:
    r = journal.rapport
    rejete_par_id = str(r.valide_par_id) if rejete and r.valide_par_id else None
    faites = {s["utilisateur_id"]: s for s in journal.signatures or [] if s["etape"] == etape}
    figes = (journal.signataires_attendus or {}).get(etape, [])
    effectifs = set(circuit_signatures.attendus_effectifs(journal, etape)) if figes else set()
    ids = list(dict.fromkeys([*figes, *faites, *([rejete_par_id] if rejete_par_id else [])]))
    noms = {
        str(u.pk): nom(u)
        for u in Utilisateur.objects.filter(pk__in=ids).only("prenom", "nom", "email")
    }
    lignes = []
    for uid in ids:
        signature = faites.get(uid)
        est_rejeteur = rejete and (rejete_par_id == uid if rejete_par_id else True)
        if signature:
            etat = "SIGNE"
        elif est_rejeteur:
            etat = "REJETE"
        elif uid not in effectifs:
            etat = "RETIRE"
        else:
            etat = "EN_ATTENTE" if ouverte else "A_VENIR"
        lignes.append(
            {
                "utilisateur_id": uid,
                "nom": signature["nom"] if signature else noms.get(uid, ""),
                "etat": etat,
                "signe_le": (
                    signature["signe_le"]
                    if signature
                    else (r.valide_le.isoformat() if est_rejeteur and r.valide_le else None)
                ),
                "commentaire": (
                    signature["commentaire"]
                    if signature
                    else (
                        r.commentaire_validation
                        if est_rejeteur and r.commentaire_validation
                        else None
                    )
                ),
            }
        )
    return lignes


def _etat_etape(lignes, *, close, ouverte, rejete) -> str:
    if close:
        return "SIGNE"
    if rejete:
        return "REJETE"
    return "EN_ATTENTE" if ouverte else "A_VENIR"


def circuit(journal, contexte):
    """Circuit en 3 étapes gouvernées par permission : REDACTION -> VALIDATION -> APPROBATION."""
    r = journal.rapport
    statut = statut_journal(journal)
    redaction_signee = bool(r.soumis_le)
    validation_signee = bool(journal.valide_ct_le)
    approbation_signee = statut == "APPROUVE"
    rejete = statut == "REJETE"
    rejete_validation = rejete and not validation_signee
    rejete_approbation = rejete and validation_signee
    echeance_val = (r.soumis_le + timedelta(hours=24)).isoformat() if r.soumis_le else None
    echeance_app = (
        (journal.valide_ct_le + timedelta(hours=24)).isoformat() if journal.valide_ct_le else None
    )
    validation = _signataires(
        journal,
        circuit_signatures.VALIDATION,
        ouverte=redaction_signee and not validation_signee and not rejete,
        rejete=rejete_validation,
    )
    approbation = _signataires(
        journal,
        circuit_signatures.APPROBATION,
        ouverte=validation_signee and not approbation_signee and not rejete,
        rejete=rejete_approbation,
    )
    return [
        {
            "role": "REDACTION",
            "signataire_nom": nom(r.auteur),
            "etat": "SIGNE" if redaction_signee else "EN_ATTENTE",
            "signe_le": r.soumis_le.isoformat() if r.soumis_le else None,
            "echeance": None,
            "commentaire": None,
            "signataires": [],
        },
        {
            "role": "VALIDATION",
            "signataire_nom": ", ".join(ligne["nom"] for ligne in validation)
            or contexte["validateurs_nom"],
            "etat": _etat_etape(
                validation,
                close=validation_signee,
                ouverte=redaction_signee,
                rejete=rejete_validation,
            ),
            "signe_le": (
                journal.valide_ct_le.isoformat()
                if validation_signee
                else (r.valide_le.isoformat() if rejete_validation and r.valide_le else None)
            ),
            "echeance": echeance_val,
            "commentaire": r.commentaire_validation
            if rejete_validation
            else journal.commentaire_ct,
            "signataires": validation,
            "sans_signataire": redaction_signee and not validation,
        },
        {
            "role": "APPROBATION",
            "signataire_nom": ", ".join(ligne["nom"] for ligne in approbation)
            or contexte["approbateurs_nom"],
            "etat": _etat_etape(
                approbation,
                close=approbation_signee,
                ouverte=validation_signee,
                rejete=rejete_approbation,
            ),
            "signe_le": (
                r.valide_le.isoformat()
                if (approbation_signee or rejete_approbation) and r.valide_le
                else None
            ),
            "echeance": echeance_app,
            "commentaire": r.commentaire_validation
            if approbation_signee or rejete_approbation
            else None,
            "signataires": approbation,
            "sans_signataire": validation_signee and not approbation_signee and not approbation,
        },
    ]


def presences_equipes(saisie, contexte) -> list[dict]:
    """Les présents par équipe, avec les noms figés à la soumission."""
    equipes = {str(e["equipe_id"]): e for e in contexte.get("equipes", [])}
    lignes = []
    for ligne in saisie.get("equipes", []):
        eid = str(ligne["equipe_id"])
        equipe = equipes.get(eid)
        if equipe is None:
            continue
        noms = {str(m["personne_id"]): m["nom"] for m in equipe["membres"]}
        presents_ids = [str(p) for p in ligne.get("presents", [])]
        retards_ids = [str(p) for p in ligne.get("retards", [])]
        presents_set = set(presents_ids)
        lignes.append(
            {
                "equipe_id": eid,
                "nom": equipe["nom"],
                "entreprise": equipe.get("entreprise") or "",
                "presence": "PRESENT"
                if presents_set and len(presents_set) >= len(noms)
                else "PARTIEL"
                if presents_set
                else "ABSENT",
                "membres": len(noms),
                "presents": [noms.get(p, "") for p in presents_ids],
                "absents": [n for p, n in noms.items() if p not in presents_set],
                "retards": [noms.get(p, "") for p in retards_ids],
                "heures": ligne.get("heures"),
                "qualite": ligne.get("qualite") or None,
                "observation": ligne.get("observation") or "",
                "manawas_presents": bool(ligne.get("manawas_presents")),
                "nombre_manawas": ligne.get("nombre_manawas"),
            }
        )
    return lignes


def _arbre_simule_au_soir(
    arbre_source: Arbre, contexte: dict, mesures_saisie: dict[str, dict]
) -> Arbre:
    """Clone les feuilles de `arbre_source` en mémoire avec les cumuls au soir du rapport."""
    activites_ctx = {str(a["activite_id"]): a for a in contexte.get("activites", [])}
    elements_clones = []
    for elem in arbre_source.elements:
        copie_elem = copy(elem)
        aid = str(elem.pk)
        if aid in activites_ctx:
            ctx = activites_ctx[aid]
            m = mesures_saisie.get(aid, {})
            mode_m = ctx.get("mode_mesure") or elem.mode_mesure or ModeMesure.QUANTITE
            copie_elem.mode_mesure = mode_m
            if mode_m == ModeMesure.POURCENTAGE:
                pct_soir = m.get("pourcentage_jour")
                if pct_soir is None:
                    pct_soir = ctx.get("pourcentage_veille") or 0.0
                copie_elem.pourcentage_declare = Decimal(str(pct_soir))
                copie_elem.cloture = float(pct_soir) >= 100.0
            elif mode_m == ModeMesure.JALON:
                atteint = bool(m.get("jalon_atteint")) or bool(elem.cloture)
                copie_elem.cloture = atteint
                if not atteint and copie_elem.statut == StatutActivite.CLOTURE:
                    copie_elem.statut = StatutActivite.EN_COURS
            else:
                q_soir = (ctx.get("cumul_veille") or 0.0) + (m.get("quantite_jour") or 0.0)
                copie_elem.quantite_realisee = Decimal(str(round(q_soir, 3)))
                copie_elem.cloture = False
                if copie_elem.statut == StatutActivite.CLOTURE:
                    copie_elem.statut = StatutActivite.EN_COURS
        elements_clones.append(copie_elem)
    return Arbre(
        projet=arbre_source.projet,
        elements=elements_clones,
        niveaux=arbre_source.niveaux,
        actifs_seulement=arbre_source.actifs_seulement,
    )


def _agreger_materiaux_et_livraisons(saisie: dict) -> list[dict]:
    """Fusionne matériaux consommés et livraisons reçues par `(designation, unite)`."""
    table: OrderedDict[tuple[str, str], dict] = OrderedDict()

    def cle_mat(des: str, uni: str) -> tuple[str, str]:
        return (des.strip().lower(), uni.strip().lower())

    for ligne in saisie.get("materiaux", []):
        des = (ligne.get("designation") or "").strip()
        uni = (ligne.get("unite") or "").strip()
        if not des:
            continue
        entree = table.setdefault(
            cle_mat(des, uni),
            {
                "designation": des,
                "unite": uni,
                "stock_debut": None,
                "livre": 0.0,
                "utilise": 0.0,
                "seuil_alerte": None,
            },
        )
        entree["utilise"] = round(
            entree["utilise"] + float(ligne.get("quantite_consommee") or 0), 3
        )

    for liv in saisie.get("livraisons", []):
        des = (liv.get("designation") or "").strip()
        uni = (liv.get("unite") or "").strip()
        q = liv.get("quantite")
        if not des or not isinstance(q, int | float) or isinstance(q, bool):
            continue
        entree = table.setdefault(
            cle_mat(des, uni),
            {
                "designation": des,
                "unite": uni,
                "stock_debut": None,
                "livre": 0.0,
                "utilise": 0.0,
                "seuil_alerte": None,
            },
        )
        entree["livre"] = round(entree["livre"] + float(q), 3)

    return list(table.values())


def document(
    journal,
    *,
    contexte=None,
    relance_le=_A_LIRE,
    arbre: Arbre | None = None,
    calendrier: Calendrier | None = None,
):
    """Projection `ChargeRapport` complète, compatible avec les rapports historiques."""
    r = journal.rapport
    brut = journal.saisie or {}
    saisie = migrer_saisie_ancienne(brut)
    effectifs_historiques = brut.get("effectifs") if "effectifs" in brut else None

    if relance_le is _A_LIRE:
        relance_le = relances_du_jour([r.projet_id], r.date_rapport, r.date_rapport).get(
            cle_ligne(journal)
        )
    conserver_ids = set()
    for a in saisie.get("activites", []):
        if a.get("activite_id"):
            conserver_ids.add(str(a["activite_id"]))
    for lot in saisie.get("lots_travailles", []):
        if lot.get("lot_id"):
            conserver_ids.add(str(lot["lot_id"]))
    contexte_brut = (
        contexte
        or journal.photographie
        or contexte_projet(
            r.projet,
            r.date_rapport,
            conserver_ids=conserver_ids,
            poste=r.poste,
            rapport_exclu_id=r.pk,
        )
    )
    contexte = _normaliser_contexte_lu(contexte_brut)

    arbre_base = arbre or charger_arbre(r.projet)
    cal = calendrier or _calendrier_autour_arbre(arbre_base, r.date_rapport)
    libelles_arbre = {str(e.pk): e.libelle for e in arbre_base.elements}
    noms_equipes = {str(e["equipe_id"]): e["nom"] for e in contexte.get("equipes", [])}

    mesures_par_act: dict[str, dict] = {}
    for ligne in saisie.get("activites", []):
        aid = str(ligne["activite_id"])
        mesures_par_act[aid] = ligne

    points = {
        str(ligne["lot_id"]): ligne.get("observation") or ""
        for ligne in saisie.get("lots_travailles", [])
    }
    lots = [
        ligne
        for ligne in contexte["lots"]
        if ligne["id"] in points
        or any(
            a["lot_id"] == ligne["id"] and a["activite_id"] in mesures_par_act
            for a in contexte["activites"]
        )
    ]

    arbre_soir = _arbre_simule_au_soir(arbre_base, contexte, mesures_par_act)
    resultats_f3 = calculer_arbre(arbre_soir)
    temporels_f3 = calculer_temporels_arbre(arbre_soir, resultats_f3, r.date_rapport, cal)
    clones_par_str = {str(e.pk): e for e in arbre_soir.elements}

    travaux = []
    for lot in lots:
        toutes = [a for a in contexte["activites"] if a["lot_id"] == lot["id"]]
        lignes = []
        for a in toutes:
            aid = a["activite_id"]
            if aid not in mesures_par_act:
                continue
            m = mesures_par_act[aid]
            lignes.append(
                {
                    "activite_id": aid,
                    "libelle": a["libelle"],
                    "mode_mesure": a.get("mode_mesure", "QUANTITE"),
                    "unite": a["unite"],
                    "quantite_prevue": a["quantite_prevue"],
                    "cumul_veille": a["cumul_veille"],
                    "quantite_jour": m.get("quantite_jour") or 0,
                    "pourcentage_veille": a.get("pourcentage_veille", 0.0),
                    "pourcentage_jour": m.get("pourcentage_jour"),
                    "jalon_atteint": bool(m.get("jalon_atteint")),
                    "avancement_theorique": a["avancement_theorique"],
                    "equipes_noms": [
                        *(
                            noms_equipes[str(eid)]
                            for eid in m.get("equipe_ids", [])
                            if str(eid) in noms_equipes
                        ),
                        *(["Journaliers"] if m.get("journaliers_affectes") else []),
                    ],
                    "journaliers_affectes": bool(m.get("journaliers_affectes")),
                    "localisation": m.get("localisation") or "",
                    "observation": m.get("observation") or None,
                }
            )

        lot_elem = clones_par_str.get(lot["id"])
        res_lot = resultats_f3.get(lot_elem.pk) if lot_elem else None
        theo_lot = temporels_f3.get(lot_elem.pk) if lot_elem else None

        if res_lot and res_lot.physique is not None:
            av_lot = round(float(res_lot.physique), 2)
        elif toutes:
            # Repli non pondéré uniquement si aucun montant n'est renseigné sur les feuilles
            vals = [
                calculer_avancement_physique_feuille(clones_par_str[a["activite_id"]])
                if a["activite_id"] in clones_par_str
                else 0.0
                for a in toutes
            ]
            av_lot = round(sum(vals) / len(vals), 2)
        else:
            av_lot = 0.0

        if theo_lot is not None:
            av_theo_lot = round(float(theo_lot), 2)
        elif toutes:
            av_theo_lot = round(sum(a["avancement_theorique"] for a in toutes) / len(toutes), 2)
        else:
            av_theo_lot = 0.0

        travaux.append(
            {
                "lot": lot,
                "avancement": av_lot,
                "avancement_theorique": av_theo_lot,
                "observation": points.get(lot["id"]),
                "activites": lignes,
            }
        )

    res_projet = resultat_projet(r.projet, arbre_soir, resultats_f3)
    if saisie["arret"]:
        av_rapport = None
        av_theo_rapport = None
    elif travaux:
        if res_projet.physique is not None and not journal.perimetre_ids:
            av_rapport = round(float(res_projet.physique), 2)
        else:
            av_rapport = round(sum(t["avancement"] for t in travaux) / len(travaux), 2)
        av_theo_rapport = round(sum(t["avancement_theorique"] for t in travaux) / len(travaux), 2)
    else:
        av_rapport = None
        av_theo_rapport = None

    equipes = presences_equipes(saisie, contexte)
    effectifs = effectifs_historiques if effectifs_historiques and not saisie["arret"] else None
    journaliers = saisie.get("journaliers") or {}
    a_journaliers = bool(journaliers.get("actifs")) or journaliers.get("nombre") is not None
    membres_uniques_prevus = {
        str(m["personne_id"])
        for e_ctx in contexte.get("equipes", [])
        if any(
            str(l_eq["equipe_id"]) == str(e_ctx["equipe_id"]) for l_eq in saisie.get("equipes", [])
        )
        for m in e_ctx.get("membres", [])
    }

    eff_present = (
        effectif_present({**saisie, "effectifs": effectifs or []})
        if effectifs is not None or equipes or a_journaliers
        else None
    )
    eff_prevu = (
        sum(item.get("prevus") or 0 for item in effectifs or []) + len(membres_uniques_prevus)
        if effectifs is not None or equipes
        else None
    )

    blocages_proj = [
        {
            **b,
            "numero": f"BLC-{i:02d}",
            "element_libelle": libelles_arbre.get(str(b["element_id"]))
            if b.get("element_id")
            else None,
            "escalade": "APPROBATION"
            if b["niveau"] == "BLOQUANT"
            else "VALIDATION"
            if b["niveau"] == "SIGNIFICATIF"
            else None,
        }
        for i, b in enumerate(saisie.get("blocages", []), start=1)
    ]

    poste_code = normaliser_code_poste(getattr(r, "poste", "JOURNEE"))
    info_poste = infos_poste(r.projet, poste_code, r.date_rapport)

    return {
        "id": str(r.id),
        "reference": reference(journal) if r.soumis_le else None,
        "date": r.date_rapport.isoformat(),
        "poste": poste_code,
        "poste_libelle": info_poste["libelle"],
        "poste_famille": info_poste["poste_journal"],
        "chantier": {
            "projet_id": str(r.projet_id),
            "projet_nom": contexte["projet"]["nom"],
            "projet_reference": contexte["projet"]["reference"],
            "redacteur_nom": nom(r.auteur),
            "redacteur_id": str(r.auteur_id) if r.auteur_id else None,
        },
        "lots": lots,
        "statut": statut_journal(journal),
        "effectif_present": eff_present,
        "effectif_prevu": eff_prevu,
        "avancement": av_rapport,
        "avancement_theorique": av_theo_rapport,
        "nb_incidents": len(saisie["incidents"]),
        "nb_blocages": len(blocages_proj),
        "nb_photos": len(saisie["photos"]),
        "soumis_le": r.soumis_le.isoformat() if r.soumis_le else None,
        "dernier_rapport_le": None,
        "relance_le": relance_le,
        "note_redacteur": saisie["note_redacteur"],
        "circuit": circuit(journal, contexte),
        "localisation": contexte["localisation"],
        "validateurs_nom": contexte["validateurs_nom"],
        "approbateurs_nom": contexte["approbateurs_nom"],
        "heure_debut": saisie["heure_debut"],
        "heure_fin": saisie["heure_fin"],
        "arret": saisie["arret"],
        "meteo": saisie["meteo"],
        "effectifs": effectifs,
        "equipes": equipes,
        "journaliers": journaliers,
        "travaux": travaux,
        "materiaux": _agreger_materiaux_et_livraisons(saisie),
        "livraisons": saisie["livraisons"],
        "besoins": saisie["besoins"],
        "equipements": saisie["equipements"],
        "incidents": [
            {
                **ligne,
                "numero": f"INC-{i:02d}",
                "action": ligne["action_entreprise"],
                "resolu": False,
            }
            for i, ligne in enumerate(saisie["incidents"], 1)
        ],
        "blocages": blocages_proj,
        "photos": [
            {
                **ligne,
                "element_libelle": libelles_arbre.get(str(ligne["element_id"]))
                if ligne.get("element_id")
                else None,
                "url": ligne["fichier"],
                "heure": str(ligne["horodatage_utc"])[11:16],
                "gps_confirme": ligne["latitude"] is not None and ligne["longitude"] is not None,
            }
            for ligne in saisie["photos"]
        ],
        "pieces_jointes": saisie["pieces_jointes"],
        "previsions": saisie["previsions"],
        "passation_sortante": saisie.get("passation_sortante") or "",
        "motif_conflit_equipes": saisie.get("motif_conflit_equipes") or "",
        "arbitrage_conflit": journal.arbitrage_conflit or {},
        "demarre_sous_derogation": bool(
            _evaluer_verrou_etudes_sur(r.projet).get("demarre_sous_derogation")
        ),
        "saisie": saisie,
        "enregistre_le": journal.modifie_le.isoformat(),
    }


ENTREE_CHAMPS = (
    "id",
    "reference",
    "date",
    "poste",
    "poste_libelle",
    "poste_famille",
    "chantier",
    "lots",
    "statut",
    "effectif_present",
    "effectif_prevu",
    "avancement",
    "avancement_theorique",
    "nb_incidents",
    "nb_blocages",
    "nb_photos",
    "soumis_le",
    "dernier_rapport_le",
    "relance_le",
    "note_redacteur",
    "circuit",
)


def entree(journal, *, contexte=None, relance_le=_A_LIRE, arbre=None, calendrier=None):
    charge = document(
        journal,
        contexte=contexte,
        relance_le=relance_le,
        arbre=arbre,
        calendrier=calendrier,
    )
    return {cle: charge[cle] for cle in ENTREE_CHAMPS}


def identifiant_ligne(projet, jour, redacteur=None, poste: str = "JOURNEE") -> str:
    poste_norm = normaliser_code_poste(poste)
    if poste_norm == "JOURNEE":
        base = f"{projet.id}_{jour.isoformat()}"
        return f"{base}_{redacteur.pk}" if redacteur else base
    red_str = str(redacteur.pk) if redacteur else ""
    return f"{projet.id}_{jour.isoformat()}_{red_str}_{poste_norm}"


def entree_manquante(
    projet,
    jour,
    contexte,
    *,
    dernier=None,
    relance_le=None,
    redacteur=None,
    poste: str = "JOURNEE",
    poste_libelle: str | None = None,
    poste_famille: str | None = None,
):
    ctx = _normaliser_contexte_lu(contexte)
    poste_norm = normaliser_code_poste(poste)
    if poste_libelle is None or poste_famille is None:
        info = infos_poste(projet, poste_norm, jour)
        poste_libelle = poste_libelle or info["libelle"]
        poste_famille = poste_famille or info["poste_journal"]
    return {
        "id": identifiant_ligne(projet, jour, redacteur, poste_norm),
        "reference": None,
        "date": jour.isoformat(),
        "poste": poste_norm,
        "poste_libelle": poste_libelle,
        "poste_famille": poste_famille,
        "chantier": {
            "projet_id": str(projet.id),
            "projet_nom": projet.nom,
            "projet_reference": projet.reference,
            "redacteur_nom": ctx["projet"]["redacteur_nom"],
            "redacteur_id": str(redacteur.pk) if redacteur else None,
        },
        "lots": ctx["lots"],
        "statut": "NON_SOUMIS",
        "effectif_present": None,
        "effectif_prevu": None,
        "avancement": None,
        "avancement_theorique": None,
        "nb_incidents": None,
        "nb_blocages": None,
        "nb_photos": None,
        "soumis_le": None,
        "dernier_rapport_le": dernier,
        "relance_le": relance_le,
        "note_redacteur": None,
        "circuit": [],
    }


def journal_periode(request, debut, fin, *, projet_id=None, brouillons_visibles=True):
    """Lignes du journal sur `[debut, fin]`, attendus par poste et jours ouvrés du chantier."""
    lecteur = request.user.id if brouillons_visibles else None
    a_lecture_globale = getattr(request.user, "is_superuser", False) or est_dg(request.user)
    projets_lecture = set(
        projets_ids_avec_permission_chantier(request.user, "chantier.lire", request=request)
    )
    projets = list(
        projets_visibles(request).filter(statut__in=["EN_COURS", "EN_RETARD", "CRITIQUE"])
    )
    if projet_id:
        projets = [p for p in projets if str(p.pk) == str(projet_id)]
    qs = journaux_visibles(request).filter(rapport__date_rapport__range=[debut, fin])
    if not a_lecture_globale:
        qs = qs.filter(
            Q(rapport__projet_id__in=projets_lecture) | Q(rapport__auteur=request.user)
        )
    if projet_id:
        qs = qs.filter(rapport__projet_id=projet_id)
    rapports = list(qs)
    par_jour_redacteur: dict[tuple, list] = defaultdict(list)
    for j in rapports:
        r = j.rapport
        par_jour_redacteur[(r.projet_id, r.auteur_id, r.date_rapport)].append(j)
    relances = relances_du_jour(
        {p.id for p in projets} | {j.rapport.projet_id for j in rapports}, debut, fin
    )
    charges = []
    arbres_cache: dict = {}
    postes_par_projet: dict = {}

    for projet in projets:
        arbres_cache[projet.id] = charger_arbre(projet)
        cal_arbre = _calendrier_autour_arbre(arbres_cache[projet.id], fin)
        cal_proj = calendrier_projet(projet, debut, fin)
        postes_proj = postes_du_projet(projet, fin)
        postes_par_projet[projet.id] = postes_proj
        tous_titulaires = titulaires(projet, REDIGER)
        if a_lecture_globale or str(projet.pk) in projets_lecture:
            attendus = [
                (
                    t.utilisateur,
                    t.chemins,
                    contexte_projet(projet, fin, chemins=t.chemins, auteur=t.utilisateur),
                )
                for t in tous_titulaires
            ] or [(None, (), contexte_projet(projet, fin))]
        else:
            attendus = [
                (
                    t.utilisateur,
                    t.chemins,
                    contexte_projet(projet, fin, chemins=t.chemins, auteur=t.utilisateur),
                )
                for t in tous_titulaires
                if t.utilisateur.pk == request.user.pk
            ]
        postes_par_chemins_jour: dict[tuple, list[dict]] = {}
        premier = max(debut, premier_jour_rapport(projet))
        dernier = min(fin, aujourdhui(), projet.date_fin_reelle or fin)
        for offset in range(max(0, (dernier - premier).days + 1)):
            jour = premier + timedelta(days=offset)
            jour_ouvre = cal_proj.est_ouvre(jour)
            for redacteur, chemins, contexte in attendus:
                cle_chemins = (tuple(chemins or ()), jour)
                if cle_chemins not in postes_par_chemins_jour:
                    postes_par_chemins_jour[cle_chemins] = postes_attendus_pour_perimetre(
                        projet,
                        arbres_cache[projet.id],
                        chemins=chemins,
                        jour=jour,
                        postes=postes_proj,
                    )
                postes_attendus = postes_par_chemins_jour[cle_chemins]
                postes_comparaison = fusionner_postes_catalogue(postes_attendus, postes_proj)
                cle_base = (projet.id, redacteur.pk if redacteur else None, jour)
                journaux_jour = par_jour_redacteur.pop(cle_base, [])
                if not jour_ouvre and not journaux_jour:
                    continue
                visibles_jour = [
                    j
                    for j in journaux_jour
                    if j.rapport.statut != "BROUILLON" or j.rapport.auteur_id == lecteur
                ]
                consommes: set = set()
                for p in postes_attendus:
                    code_p = p["code"]
                    correspondants = [
                        j
                        for j in visibles_jour
                        if j.pk not in consommes
                        and memes_postes(
                            projet, j.rapport.poste, code_p, jour, postes=postes_comparaison
                        )
                    ]
                    cle_relance = (projet.id, redacteur.pk if redacteur else None, jour, code_p)
                    if correspondants:
                        for j in correspondants:
                            consommes.add(j.pk)
                            cle_r = cle_ligne(j)
                            charges.append(
                                entree(
                                    j,
                                    contexte=j.photographie or contexte,
                                    relance_le=relances.get(cle_r) or relances.get(cle_relance),
                                    arbre=arbres_cache[projet.id],
                                    calendrier=cal_arbre,
                                )
                            )
                    elif jour_ouvre:
                        charges.append(
                            entree_manquante(
                                projet,
                                jour,
                                contexte,
                                relance_le=relances.get(cle_relance),
                                redacteur=redacteur,
                                poste=code_p,
                                poste_libelle=p["libelle"],
                                poste_famille=p["poste_journal"],
                            )
                        )
                # Rapports visibles saisis sur un poste hors configuration actuelle (ex. ad-hoc)
                for j in visibles_jour:
                    if j.pk in consommes:
                        continue
                    charges.append(
                        entree(
                            j,
                            contexte=j.photographie or contexte,
                            relance_le=relances.get(cle_ligne(j)),
                            arbre=arbres_cache[projet.id],
                            calendrier=cal_arbre,
                        )
                    )

    for journaux_restants in par_jour_redacteur.values():
        for j in journaux_restants:
            if j.rapport.statut != "BROUILLON" or j.rapport.auteur_id == lecteur:
                pid = j.rapport.projet_id
                if pid not in arbres_cache:
                    arbres_cache[pid] = charger_arbre(j.rapport.projet)
                charges.append(
                    entree(
                        j,
                        relance_le=relances.get(cle_ligne(j)),
                        arbre=arbres_cache[pid],
                    )
                )

    return sorted(
        charges, key=lambda c: (c["date"], c["chantier"]["projet_reference"]), reverse=True
    )
