"""Le contrôle de santé WordPress réessaie avant d'annuler un run.

Cas réel du 20/12/2026 : depuis les serveurs GitHub, la connexion vers
autodetails.fr échoue par intermittence en ConnectTimeout (runs de 07:00,
10:24, 11:54, 11:56 perdus) alors que le site répond en ~1 s depuis
ailleurs. Une seule tentative annulait tout le run.
"""

import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot


def _resp(status_code):
    return MagicMock(status_code=status_code)


def test_succes_immediat_aucune_attente():
    waits = []
    with patch.object(bot.requests, "get", return_value=_resp(200)) as get:
        ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert (ok, detail) == (True, "ok")
    assert get.call_count == 1
    assert waits == []


def test_timeout_puis_succes_a_la_troisieme_tentative():
    waits = []
    effets = [
        bot.requests.ConnectTimeout("connect timeout=15"),
        bot.requests.ConnectTimeout("connect timeout=15"),
        _resp(200),
    ]
    with patch.object(bot.requests, "get", side_effect=effets) as get:
        ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert (ok, detail) == (True, "ok")
    assert get.call_count == 3
    assert waits == [5, 10]


def test_echec_total_apres_toutes_les_tentatives():
    waits = []
    with patch.object(
        bot.requests,
        "get",
        side_effect=bot.requests.ConnectTimeout("connect timeout=15"),
    ) as get:
        ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert ok is False
    assert detail.startswith("erreur_reseau")
    assert get.call_count == bot.WP_HEALTH_ATTEMPTS
    assert waits == [5, 10, 20, 40, 80, 120]


def test_erreur_5xx_reessayee_puis_succes():
    waits = []
    with patch.object(
        bot.requests, "get", side_effect=[_resp(503), _resp(200)]
    ) as get:
        ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert (ok, detail) == (True, "ok")
    assert get.call_count == 2
    assert waits == [5]


def test_erreur_4xx_sans_reessai():
    waits = []
    with patch.object(bot.requests, "get", return_value=_resp(403)) as get:
        ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert (ok, detail) == (False, "http_403")
    assert get.call_count == 1
    assert waits == []


def test_fenetre_longue_par_defaut(monkeypatch):
    """Fenêtre ~6 min : 7 tentatives, attentes 5/10/20/40/80/120."""
    calls = {"n": 0}
    waits = []

    def fake_get(*a, **k):
        calls["n"] += 1
        raise bot.requests.ConnectionError("connect timeout")

    monkeypatch.setattr(bot.requests, "get", fake_get)
    ok, detail = bot.check_wp_api_health(sleep=waits.append)
    assert ok is False
    assert calls["n"] == 7
    assert waits == [5, 10, 20, 40, 80, 120]


def test_succes_apres_longue_indisponibilite(monkeypatch):
    """Le site revient à la 6e tentative : le run continue."""
    calls = {"n": 0}

    class Resp:
        status_code = 200

    def fake_get(*a, **k):
        calls["n"] += 1
        if calls["n"] < 6:
            raise bot.requests.ConnectTimeout("connect timeout")
        return Resp()

    monkeypatch.setattr(bot.requests, "get", fake_get)
    ok, detail = bot.check_wp_api_health(sleep=lambda s: None)
    assert ok is True
    assert calls["n"] == 6
