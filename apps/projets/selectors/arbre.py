"""Lecture de l'arbre d'un projet — une requête, puis tout en mémoire.

Un projet compte quelques centaines de cases au plus. Les charger toutes en une requête, puis
répondre en mémoire aux questions de structure (enfants, feuilles, ancêtres, héritage), coûte
moins cher et reste plus simple que d'interroger la base case par case.

**Aucune règle ne lit un libellé de niveau** (décisions v1.2, §1) : ce qui varie dépend de la
position (feuille ou parent) ou d'un réglage explicite (`NiveauProjet.alerter`).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from apps.projets.models import Element, NiveauProjet

__all__ = ["Arbre", "charger_arbre", "objectif_atteint", "precharger_arbres"]


@dataclass
class Arbre:
    projet: object
    elements: list[Element]
    niveaux: list[NiveauProjet]
    par_id: dict = field(default_factory=dict)
    enfants_de: dict = field(default_factory=lambda: defaultdict(list))
    actifs_seulement: bool = True

    def __post_init__(self):
        self.par_id = {e.pk: e for e in self.elements}
        self.enfants_de = defaultdict(list)
        for e in self.elements:
            self.enfants_de[e.parent_id].append(e)
        for liste in self.enfants_de.values():
            liste.sort(key=lambda x: (x.ordre, x.cree_le))
        self._niveaux = {n.pk: n for n in self.niveaux}

    # --- Structure ------------------------------------------------------------------------
    def racines(self) -> list[Element]:
        return self.enfants_de.get(None, [])

    def enfants(self, element) -> list[Element]:
        return self.enfants_de.get(getattr(element, "pk", element), [])

    def enfants_actifs(self, element) -> list[Element]:
        return [e for e in self.enfants(element) if e.est_actif]

    def est_feuille(self, element) -> bool:
        """Une feuille n'a aucun enfant actif : désactiver le dernier en refait une feuille."""
        return not self.enfants_actifs(element)

    def feuilles(self, actives=True) -> list[Element]:
        return [e for e in self.elements if (e.est_actif or not actives) and self.est_feuille(e)]

    def ancetres(self, element) -> list[Element]:
        """Du plus haut au parent direct."""
        return [self.par_id[i] for i in _ids(element.ancetres_ids) if i in self.par_id]

    def descendants(self, element) -> list[Element]:
        return [
            e for e in self.elements if e.pk != element.pk and e.chemin.startswith(element.chemin)
        ]

    def groupe(self, feuille) -> Element:
        """La case qui regroupe une feuille dans le journal : son parent, ou elle-même."""
        return self.par_id.get(feuille.parent_id) or feuille

    def niveau(self, element) -> NiveauProjet | None:
        return self._niveaux.get(element.niveau_id)

    def chemin_libelles(self, element) -> list[str]:
        return [a.libelle for a in self.ancetres(element)] + [element.libelle]

    def numerotation(self) -> dict:
        """1, 1.2, 1.2.3 : un affichage recalculé, jamais un identifiant (A-4)."""
        numeros = {}

        def parcourir(parent, prefixe):
            for rang, enfant in enumerate(self.enfants(parent), start=1):
                numero = f"{prefixe}{rang}"
                numeros[enfant.pk] = numero
                parcourir(enfant, f"{numero}.")

        parcourir(None, "")
        return numeros

    # --- Héritage : le plus proche ancêtre qui le définit l'emporte ------------------------
    def _herite(self, element, champ):
        for case in [element, *reversed(self.ancetres(element))]:
            valeur = getattr(case, champ)
            if valeur:
                return valeur
        return None

    def mode_execution(self, element) -> str:
        return self._herite(element, "mode_execution") or ""

    def type_bordereau(self, element) -> str:
        return self._herite(element, "type_bordereau") or ""

    def titulaire_id(self, element):
        return self._herite(element, "titulaire_id")

    def titulaire(self, element):
        for case in [element, *reversed(self.ancetres(element))]:
            if case.titulaire_id:
                return case.titulaire
        return None

    def regime_rotation_porteur(self, element):
        """La case (ou plus proche ancêtre) qui définit explicitement un régime de rotation."""
        for case in [element, *reversed(self.ancetres(element))]:
            if getattr(case, "regime_rotation", ""):
                return case
        return None

    def regime_rotation_effectif(self, element) -> str:
        """Régime de rotation effectif de `element` (vide = hérite du calendrier du chantier)."""
        porteur = self.regime_rotation_porteur(element)
        return str(porteur.regime_rotation) if porteur is not None else ""

    def postes_travail_effectifs(self, element) -> list[dict]:
        """Postes de travail du régime effectif de `element` (vide = hérite du chantier)."""
        porteur = self.regime_rotation_porteur(element)
        if porteur is None:
            return []
        return porteur.postes_travail_normalises()

    def postes_autorises_porteur(self, element):
        """Case (ou plus proche ancêtre) restreignant les postes avant tout changement de régime."""
        for case in [element, *reversed(self.ancetres(element))]:
            val = getattr(case, "postes_autorises", None) or []
            if isinstance(val, list) and len(val) > 0:
                return case
            if getattr(case, "regime_rotation", ""):
                return None
        return None

    def postes_autorises_effectifs(self, element) -> list[str]:
        """Codes de postes normalisés actifs sur `element` ; vide = hérite de tout le chantier."""
        porteur = self.postes_autorises_porteur(element)
        if porteur is None:
            return []
        resultat: list[str] = []
        vus: set[str] = set()
        for brut in porteur.postes_autorises or []:
            code = str(brut or "").strip().upper()
            if not code:
                continue
            if code == "JOUR":
                code = "JOURNEE"
            if code not in vus:
                vus.add(code)
                resultat.append(code)
        return resultat

    # --- État -----------------------------------------------------------------------------
    def commence(self, element) -> bool:
        """Au moins une feuille en dessous porte une mesure (§1)."""
        cases = [element, *self.descendants(element)]
        return any(_porte_une_mesure(c) for c in cases if self.est_feuille(c))

    def suspendu(self, element) -> bool:
        return element.suspendu or any(a.suspendu for a in self.ancetres(element))

    def niveaux_alerte(self) -> list[Element]:
        """Les cases des niveaux cochés « alerter à ce niveau »."""
        cochés = {n.pk for n in self.niveaux if n.alerter}
        return [e for e in self.elements if e.est_actif and e.niveau_id in cochés]


def _ids(chaine_ids):
    import uuid

    resultat = []
    for i in chaine_ids:
        try:
            resultat.append(uuid.UUID(str(i)))
        except ValueError:
            continue
    return resultat


def _porte_une_mesure(feuille) -> bool:
    return bool(
        feuille.cloture
        or (feuille.quantite_realisee or 0) > 0
        or (feuille.pourcentage_declare or 0) > 0
    )


def objectif_atteint(feuille) -> bool:
    """La mesure a rejoint le prévu : 100 % déclaré, ou quantité réalisée ≥ quantité prévue.

    Un jalon ne passe pas par là : il se clôt quand il est atteint. Sans quantité prévue, rien
    ne dit où est la fin : la feuille ne se clôt pas d'elle-même.
    """
    mode = feuille.mode_mesure
    if mode == "QUANTITE":
        prevue = feuille.quantite_prevue
        return bool(prevue) and (feuille.quantite_realisee or 0) >= prevue
    if mode == "POURCENTAGE":
        return (feuille.pourcentage_declare or 0) >= 100
    return False


def precharger_arbres(projets) -> None:
    """Charge en deux requêtes les arbres de plusieurs projets, pour une vue de **lecture**.

    Chaque instance de projet reçoit ses éléments et ses niveaux ; `charger_arbre` les reprend
    ensuite au lieu de relire la base. Sans cela, la liste des projets relisait chaque arbre
    quatre fois (statistiques, avancement, temporel, santé) : 8 requêtes par projet.

    **Réservé aux lectures.** Le préchargement est figé : un service qui modifie l'arbre et le
    relit dans la même requête doit travailler sur une instance qui n'a pas été préchargée —
    c'est le cas de tous les services d'écriture, qui relisent le projet en base.
    """
    projets = list(projets)
    if not projets:
        return
    elements: dict = defaultdict(list)
    niveaux: dict = defaultdict(list)
    ids = [p.pk for p in projets]
    for element in (
        Element.objects.filter(projet_id__in=ids)
        .select_related("titulaire")
        .order_by("profondeur", "ordre", "cree_le")
    ):
        elements[element.projet_id].append(element)
    for niveau in NiveauProjet.objects.filter(projet_id__in=ids).order_by("ordre"):
        niveaux[niveau.projet_id].append(niveau)
    for projet in projets:
        projet._arbre_precharge = (elements[projet.pk], niveaux[projet.pk])


def charger_arbre(projet, *, actifs_seulement: bool = False) -> Arbre:
    """L'arbre du projet. Par défaut avec les cases désactivées : elles gardent leur place."""
    precharge = getattr(projet, "_arbre_precharge", None)
    if precharge is not None:
        elements, niveaux = precharge
        if actifs_seulement:
            elements = [e for e in elements if e.est_actif]
        return Arbre(
            projet=projet,
            elements=list(elements),
            niveaux=list(niveaux),
            actifs_seulement=actifs_seulement,
        )
    qs = Element.objects.filter(projet=projet).select_related("titulaire")
    if actifs_seulement:
        qs = qs.filter(est_actif=True)
    niveaux = list(NiveauProjet.objects.filter(projet=projet).order_by("ordre"))
    return Arbre(
        projet=projet,
        elements=list(qs.order_by("profondeur", "ordre", "cree_le")),
        niveaux=niveaux,
        actifs_seulement=actifs_seulement,
    )
