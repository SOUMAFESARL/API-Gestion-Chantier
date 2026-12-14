from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate


def lire(rubrique, autorise=True, **params):
    url = f"/api/v1/stocks/{rubrique}/"
    request = APIRequestFactory().get(url, params)
    force_authenticate(request, user=SimpleNamespace(is_authenticated=True, pk=uuid4()))
    with patch("apps.stock.permissions.a_permission", return_value=autorise):
        return resolve(url).func(request)


@pytest.mark.parametrize("rubrique", ["soldes", "ruptures", "journal"])
def test_acces_et_filtres(rubrique):
    with patch("apps.stock.views.consultation.consulter_stock", return_value=[]) as consulter:
        assert lire(rubrique, autorise=False).status_code == 403
        assert lire(rubrique, projet_id="invalide").status_code == 400
        consulter.assert_not_called()
        projet, article = uuid4(), uuid4()
        response = lire(rubrique, projet_id=projet, article_id=article)
        assert response.status_code == 200
        assert response.data["resultats"] == []
        assert consulter.call_args.kwargs == {"projet_id": projet, "article_id": article}


@pytest.mark.parametrize("voir", [True, False])
def test_journal_apres_500(voir):
    mouvement = SimpleNamespace(
        pk=uuid4(),
        projet_id=uuid4(),
        projet=SimpleNamespace(nom="Site"),
        article_id=uuid4(),
        date_mouvement=datetime.now(UTC),
        type_mouvement="SORTIE",
        source="MANUEL",
        quantite_signee=-2,
        reference_piece="S1",
        auteur=None,
        motif="",
        projet_destination_id=None,
        mouvement_parent_id=None,
        cout_unitaire_centimes=500,
    )
    with (
        patch("apps.stock.views.consultation.consulter_stock", return_value=[mouvement] * 501),
        patch("apps.stock.serializers.consultation.peut_voir_montants", return_value=voir),
    ):
        data = lire("journal", page=26).data
        assert data["total"] == 501
        (ligne,) = data["resultats"]
        assert ligne["quantite"] == -2
        assert ("cout_unitaire_centimes" in ligne) is voir


@pytest.mark.parametrize("rubrique", ["soldes", "ruptures"])
def test_chantier_hors_perimetre(rubrique):
    with patch("apps.stock.selectors.etat.projets_autorises_stock") as projets:
        projet = uuid4()
        projets.return_value.filter.return_value.values_list.return_value = []
        assert lire(rubrique, projet_id=projet).data["resultats"] == []
        projets.return_value.filter.assert_called_once_with(pk=projet)
