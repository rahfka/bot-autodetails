"""Tests des fenêtres de publication, des quotas par rubrique et du mapping catégories.

Aucun appel réseau réel : requests est remplacé par de faux objets.
"""

from datetime import datetime

import bot


# ---------------------------------------------------------------- créneaux

def test_slot_for_paris_hour_fenetres():
    assert bot.slot_for_paris_hour(6) is None
    assert bot.slot_for_paris_hour(7) == "11h"
    assert bot.slot_for_paris_hour(11) == "11h"
    assert bot.slot_for_paris_hour(13) == "11h"
    assert bot.slot_for_paris_hour(14) == "16h"
    assert bot.slot_for_paris_hour(16) == "16h"
    assert bot.slot_for_paris_hour(21) == "16h"
    assert bot.slot_for_paris_hour(22) is None
    assert bot.slot_for_paris_hour(0) is None


def test_detect_active_slot_run_decale_rattrape():
    # Un run GitHub décalé à 7h13 doit rattraper le 11h.
    now = datetime(2026, 12, 17, 7, 13, tzinfo=bot.PARIS_TZ)
    assert bot.detect_active_slot(now=now) == "11h"
    # Un run décalé à 18h30 rattrape le 16h.
    now = datetime(2026, 12, 17, 18, 30, tzinfo=bot.PARIS_TZ)
    assert bot.detect_active_slot(now=now) == "16h"
    # La nuit, rien.
    now = datetime(2026, 12, 17, 3, 0, tzinfo=bot.PARIS_TZ)
    assert bot.detect_active_slot(now=now) is None


def test_detect_active_slot_forcage(monkeypatch):
    monkeypatch.setattr(bot, "FORCED_SLOT", "16h")
    now = datetime(2026, 12, 17, 9, 0, tzinfo=bot.PARIS_TZ)
    assert bot.detect_active_slot(now=now) == "16h"


# ------------------------------------------------------------------ quotas

def test_paris_day_bounds_hiver_et_ete():
    # Hiver (UTC+1) : minuit Paris = 23h UTC la veille ; 14h Paris = 13h UTC.
    start, afternoon = bot.paris_day_bounds_utc(
        datetime(2026, 12, 17, 18, 0, tzinfo=bot.PARIS_TZ)
    )
    assert start == "2026-12-16T23:00:00+00:00"
    assert afternoon == "2026-12-17T13:00:00+00:00"
    # Été (UTC+2) : minuit Paris = 22h UTC la veille ; 14h Paris = 12h UTC.
    start, afternoon = bot.paris_day_bounds_utc(
        datetime(2026, 7, 15, 18, 0, tzinfo=bot.PARIS_TZ)
    )
    assert start == "2026-07-14T22:00:00+00:00"
    assert afternoon == "2026-07-15T12:00:00+00:00"


def test_daily_quota_remaining_debut_de_journee():
    # Rien publié : Nouveautés 3, Design 1, Technologie 1 (5 max/jour).
    assert bot.daily_quota_remaining({}) == {
        "nouveautes": 3,
        "design": 1,
        "technologie": 1,
    }


def test_daily_quota_remaining_partiel():
    assert bot.daily_quota_remaining({"nouveautes": 2, "design": 1}) == {
        "nouveautes": 1,
        "design": 0,
        "technologie": 1,
    }


def test_daily_quota_remaining_jamais_negatif():
    remaining = bot.daily_quota_remaining({"nouveautes": 9, "design": 3, "technologie": 2})
    assert remaining == {"nouveautes": 0, "design": 0, "technologie": 0}
    assert sum(bot.daily_quota_remaining({}).values()) == 5


def test_quotas_snapshot():
    snap = bot.quotas_snapshot({"nouveautes": 2})
    assert snap["nouveautes"] == {"done": 2, "target": 3}
    assert snap["design"] == {"done": 0, "target": 1}
    assert snap["technologie"] == {"done": 0, "target": 1}


# ------------------------------------------------------- mapping catégories

def test_detect_category_slug_technologie():
    assert bot.detect_category_slug(
        "Nouvelle batterie 800V : la recharge rapide progresse",
        "La batterie promet 400 km d'autonomie et une recharge en 15 minutes.",
    ) == "technologie"


def test_detect_category_slug_design():
    assert bot.detect_category_slug(
        "Un concept car au design radical dévoilé",
        "La carrosserie sculptée et l'habitacle épuré marquent le style du concept.",
    ) == "design"


def test_detect_category_slug_nouveaute_par_defaut():
    assert bot.detect_category_slug(
        "Renault présente la nouvelle Clio",
        "La citadine arrive en concession au printemps.",
    ) == "nouveautes"


def test_get_or_create_category_par_slug(monkeypatch):
    def fake_get(url, **kwargs):
        assert kwargs.get("params", {}).get("slug") == "design"
        return _FakeResponse(200, json_data=[{"id": 7, "slug": "design", "name": "Design"}])

    monkeypatch.setattr(bot.requests, "get", fake_get)
    assert bot.get_or_create_category("design") == 7


def test_get_or_create_category_slug_inconnu():
    assert bot.get_or_create_category("pieces-accessoires") is None


def test_get_or_create_category_creation_refusee(monkeypatch):
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(200, json_data=[]))
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: _FakeResponse(403))
    assert bot.get_or_create_category("technologie") is None


# ----------------------------------------------------------------- SureRank

def test_build_surerank_meta():
    meta = bot.build_surerank_meta("Titre SEO auto", "Description SEO de l'article.")
    assert meta == {
        "page_title": "Titre SEO auto",
        "page_description": "Description SEO de l'article.",
    }


def test_build_surerank_meta_tronque_aux_limites():
    meta = bot.build_surerank_meta("T" * 200, "D" * 400)
    assert len(meta["page_title"]) <= bot.MAX_TITLE_LEN
    assert len(meta["page_description"]) <= bot.MAX_META_LEN


def test_write_surerank_meta_route_officielle(monkeypatch):
    """Route SureRank officielle : POST metaData puis relecture GET qui confirme."""
    posted = {}

    def fake_post(url, **kwargs):
        assert url.endswith("/wp-json/surerank/v1/post/seo-settings")
        posted.update(kwargs.get("json", {}))
        return _FakeResponse(200, json_data={"success": True, "message": "Data updated"})

    def fake_get(url, **kwargs):
        assert url.endswith("/wp-json/surerank/v1/post/seo-settings")
        assert kwargs.get("params", {}).get("post_id") == 42
        return _FakeResponse(
            200,
            json_data={
                "success": True,
                "data": {
                    "page_title": "Mon titre",
                    "page_description": "Ma description",
                },
            },
        )

    monkeypatch.setattr(bot.requests, "post", fake_post)
    monkeypatch.setattr(bot.requests, "get", fake_get)
    assert bot.write_surerank_meta(42, "Mon titre", "Ma description", "mot cle") is True
    assert posted["post_id"] == 42
    assert posted["metaData"]["page_title"] == "Mon titre"
    assert posted["metaData"]["page_description"] == "Ma description"
    assert posted["metaData"]["focus_keyword"] == "mot cle"


def test_write_surerank_meta_repli_ancien_chemin_si_route_absente(monkeypatch):
    """Route officielle en 404 (plugin ancien) : repli meta _surerank_meta fusionnée."""
    posted = {}

    def fake_post(url, **kwargs):
        if "surerank/v1" in url:
            return _FakeResponse(404)
        posted.update(kwargs.get("json", {}))
        return _FakeResponse(200, json_data={"meta": posted.get("meta", {})})

    def fake_get(url, **kwargs):
        return _FakeResponse(
            200, json_data={"meta": {"_surerank_meta": {"post_no_index": "no"}}}
        )

    monkeypatch.setattr(bot.requests, "post", fake_post)
    monkeypatch.setattr(bot.requests, "get", fake_get)
    assert bot.write_surerank_meta(42, "Mon titre", "Ma description") is True
    written = posted["meta"]["_surerank_meta"]
    assert written["post_no_index"] == "no"
    assert written["page_title"] == "Mon titre"


def test_write_surerank_meta_refusee_ne_bloque_pas(monkeypatch):
    # Cas SureRank non installé : la meta est refusée, la publication continue.
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(200, json_data={"meta": {}}))
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: _FakeResponse(400))
    assert bot.write_surerank_meta(42, "Mon titre", "Ma description") is False


# ------------------------------------------------------------- API WordPress

class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_check_wp_api_health_ok(monkeypatch):
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(200))
    ok, detail = bot.check_wp_api_health()
    assert ok is True
    assert detail == "ok"


def test_check_wp_api_health_500(monkeypatch):
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(500))
    ok, detail = bot.check_wp_api_health()
    assert ok is False
    assert detail == "http_500"


def test_count_posts_since_ok(monkeypatch):
    monkeypatch.setattr(
        bot.requests, "get", lambda *a, **k: _FakeResponse(200, json_data=[{"id": 1}, {"id": 2}])
    )
    assert bot.count_posts_since("2026-12-17T00:00:00+00:00", category_id=5) == 2


def test_count_posts_since_api_en_panne_renvoie_none(monkeypatch):
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(500))
    assert bot.count_posts_since("2026-12-17T00:00:00+00:00") is None


# ---------------------------------------------------------------- IndexNow

def test_indexnow_sans_cle(monkeypatch):
    monkeypatch.setattr(bot, "INDEXNOW_KEY", "")
    monkeypatch.setattr(bot, "request_key_from_orchestrator", lambda provider, fallback="": "")
    ok, reason = bot.notify_indexnow("https://example.test/article/")
    assert ok is False
    assert reason == "cle_absente"


def test_indexnow_fichier_cle_introuvable(monkeypatch):
    monkeypatch.setattr(bot, "INDEXNOW_KEY", "abc123")
    monkeypatch.setattr(bot, "INDEXNOW_KEY_LOCATION", "")
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(404, text="Not Found"))
    ok, reason = bot.notify_indexnow("https://example.test/article/")
    assert ok is False
    assert reason == "fichier_cle_introuvable"


def test_indexnow_ok(monkeypatch):
    monkeypatch.setattr(bot, "INDEXNOW_KEY", "abc123")
    monkeypatch.setattr(bot, "INDEXNOW_KEY_LOCATION", "")
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(200, text="abc123"))
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: _FakeResponse(202))
    ok, reason = bot.notify_indexnow("https://example.test/article/")
    assert ok is True
    assert reason == "ok"


def test_indexnow_http_403(monkeypatch):
    monkeypatch.setattr(bot, "INDEXNOW_KEY", "abc123")
    monkeypatch.setattr(bot, "INDEXNOW_KEY_LOCATION", "")
    monkeypatch.setattr(bot.requests, "get", lambda *a, **k: _FakeResponse(200, text="abc123"))
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: _FakeResponse(403, text="Forbidden"))
    ok, reason = bot.notify_indexnow("https://example.test/article/")
    assert ok is False
    assert reason == "http_403"
