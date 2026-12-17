"""Publication : attribution de source, arrêt propre si l'API WP est down.

Aucun appel réseau réel : tout est mocké.
"""

import bot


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


# --------------------------------------------------------- attribution source

def test_build_source_attribution_avec_lien():
    html = bot.build_source_attribution("Motor1", "https://fr.motor1.com/news/123/")
    assert 'href="https://fr.motor1.com/news/123/"' in html
    assert "Motor1" in html
    assert "Source :" in html


def test_build_source_attribution_sans_url_valide():
    html = bot.build_source_attribution("Le Blog Auto", "")
    assert "Le Blog Auto" in html
    assert "<a " not in html


def test_publish_candidate_attribue_la_source(monkeypatch):
    """Le contenu publié contient le bloc Source avec le lien d'origine."""
    monkeypatch.setattr(bot, "fetch_article_context", lambda link, summary: summary)
    monkeypatch.setattr(
        bot,
        "rewrite_article_seo",
        lambda *a, **k: {
            "titre_seo": "Dacia Sandero : une version hybride annoncée",
            "slug_url": "dacia-sandero-hybride",
            "nom_categorie": "Nouveautés",
            "slug_categorie": "nouveautes",
            "mots_cles_seo": ["Dacia Sandero"],
            "focus_keyword": "dacia sandero",
            "mot_cle_photo": "dacia car",
            "meta_description": "La Sandero hybride arrive.",
            "contenu_html": '<p>Article.</p>\n<script type="application/ld+json">{}</script>',
        },
    )
    monkeypatch.setattr(bot, "get_or_create_tag", lambda name: None)
    monkeypatch.setattr(bot, "upload_unsplash_image", lambda *a, **k: (None, ""))
    monkeypatch.setattr(bot, "write_surerank_meta", lambda *a, **k: False)
    monkeypatch.setattr(bot, "notify_indexnow", lambda url: (True, "ok"))

    posted = {}

    def fake_post(url, **kwargs):
        # Ne capturer que la création (POST /posts), pas la mise à jour du schéma.
        if url.endswith("/wp-json/wp/v2/posts"):
            posted["url"] = url
            posted["json"] = kwargs.get("json", {})
        return _FakeResponse(
            201, json_data={"id": 99, "link": "https://example.test/dacia-sandero-hybride/"}
        )

    monkeypatch.setattr(bot.requests, "post", fake_post)

    item = {
        "title": "Dacia annonce une Sandero hybride",
        "summary": "s",
        "link": "https://fr.motor1.com/news/456/",
        "score": 6,
        "category_slug": "nouveautes",
        "source_name": "Motor1",
    }
    title, cat, indexed, status = bot.publish_candidate(item, [], [], {"nouveautes": 3})
    assert title == "Dacia Sandero : une version hybride annoncée"
    assert cat == "Nouveautés"
    content = posted["json"]["content"]
    assert "Source :" in content
    assert 'href="https://fr.motor1.com/news/456/"' in content
    assert posted["json"]["categories"] == [3]
    # Meta SureRank présente dès la création (tolérante si refusée).
    assert "_surerank_meta" in posted["json"]["meta"]


# ------------------------------------------------ arrêt propre si WP API down

def test_run_arret_propre_si_api_wp_down(monkeypatch):
    """API WordPress en panne : aucune publication, rapport d'erreur brainbot."""
    reports = []
    monkeypatch.setattr(bot, "poll_orchestrator_commands", lambda: [])
    monkeypatch.setattr(bot, "is_bot_active_in_orchestrator", lambda: True)
    monkeypatch.setattr(bot, "detect_active_slot", lambda force_local=False: "11h")
    monkeypatch.setattr(bot, "check_wp_api_health", lambda: (False, "http_500"))
    monkeypatch.setattr(
        bot,
        "report_to_orchestrator",
        lambda status, message, details=None: reports.append((status, message, details)),
    )

    def _interdit(*a, **k):
        raise AssertionError("aucune publication ne doit être tentée")

    monkeypatch.setattr(bot, "collect_ranked_candidates", _interdit)
    monkeypatch.setattr(bot, "publish_up_to", _interdit)

    bot.run()
    assert len(reports) == 1
    status, message, details = reports[0]
    assert status == "error"
    assert details["wp_api"] == "http_500"
    assert details["published_count"] == 0


def test_run_arret_propre_si_quota_inverifiable(monkeypatch):
    """Quota inconnu (comptage impossible) : pas de publication (fail-closed)."""
    reports = []
    monkeypatch.setattr(bot, "poll_orchestrator_commands", lambda: [])
    monkeypatch.setattr(bot, "is_bot_active_in_orchestrator", lambda: True)
    monkeypatch.setattr(bot, "detect_active_slot", lambda force_local=False: "11h")
    monkeypatch.setattr(bot, "check_wp_api_health", lambda: (True, "ok"))
    monkeypatch.setattr(bot, "get_or_create_category", lambda slug: 3)
    monkeypatch.setattr(bot, "count_posts_since", lambda since, cat=None: None)
    monkeypatch.setattr(
        bot,
        "report_to_orchestrator",
        lambda status, message, details=None: reports.append((status, message, details)),
    )
    monkeypatch.setattr(
        bot, "collect_ranked_candidates",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("collecte interdite")),
    )

    bot.run()
    assert reports and reports[0][0] == "error"
    assert "invérifiable" in reports[0][1]


def test_run_hors_fenetre_ne_publie_pas(monkeypatch):
    reports = []
    monkeypatch.setattr(bot, "poll_orchestrator_commands", lambda: [])
    monkeypatch.setattr(bot, "is_bot_active_in_orchestrator", lambda: True)
    monkeypatch.setattr(bot, "detect_active_slot", lambda force_local=False: None)
    monkeypatch.setattr(
        bot,
        "report_to_orchestrator",
        lambda status, message, details=None: reports.append((status, message, details)),
    )
    monkeypatch.setattr(
        bot, "check_wp_api_health",
        lambda: (_ for _ in ()).throw(AssertionError("pas de contrôle API hors fenêtre")),
    )

    bot.run()
    assert reports and reports[0][0] == "ok"
    assert reports[0][2]["published_count"] == 0
