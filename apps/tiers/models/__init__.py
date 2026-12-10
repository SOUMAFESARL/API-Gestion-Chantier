"""Application « tiers »

Référentiel unique des acteurs externes (décision H3 du MCD).

Tables       : d'entreprise (`ModeleEntreprise`)
Module CDC   : 4 · 9 · 10
Entités MCD  : Tiers, RoleTiers, ArticleFournisseur
"""

from .article_fournisseur import ArticleFournisseur
from .tiers import RoleTiers, Tiers

__all__ = ["ArticleFournisseur", "RoleTiers", "Tiers"]
