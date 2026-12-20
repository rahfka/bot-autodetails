"""Correctif « finitions » du 17/12/2026 : causes lues dans le journal du
run 50123750009 (Groq 404/400, Unsplash 404 brainbot, SureRank non
confirmée, description tronquée, slug journalisé ≠ slug réel)."""

import json

import bot


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, text="", content=b"", headers=None):
        self.status_code = status_code
        self._json = json_data
        self.text = text
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


# --------------------------------------------------------- méta-description

def test_meta_description_retire_prefixe_mot_cle():
    raw = "Xiaomi voiture : Xiaomi élargit sa gamme avec un SUV équipé d'un prolongateur d'autonomie, sortant du tout électrique pour offrir plus de flexibilité aux conducteurs."
    out = bot.format_meta_description(raw, "Xiaomi voiture")
    assert not out.lower().startswith("xiaomi voiture :")
    assert out.startswith("Xiaomi élargit")
    assert len(out) <= bot.MAX_META_LEN


def test_meta_description_pas_de_mot_outil_pendant():
    raw = ("La marque présente un nouveau SUV électrique avec une autonomie "
           "annoncée de 520 kilomètres et une recharge rapide pensée pour "
           "les longs trajets des conducteurs français sur autoroute.")
    out = bot.format_meta_description(raw, "SUV électrique")
    assert len(out) <= bot.MAX_META_LEN
    assert out.endswith("…") or out.endswith(".")
    last_word = out.rstrip("….").split()[-1]
    assert bot.normalize_text(last_word) not in bot._META_DANGLING_WORDS


def test_meta_description_courte_se_termine_par_un_point():
    out = bot.format_meta_description(
        "La Sandero hybride arrive en concession avec une motorisation sobre, "
        "un prix contenu pour les familles et une garantie étendue de série.",
        "Sandero hybride",
    )
    assert out.endswith(".")
    assert len(out) <= bot.MAX_META_LEN


# ------------------------------------------------------------------- Groq

def test_groq_modeles_decouverts_par_la_cle(monkeypatch):
    bot._groq_models_cache = None
    monkeypatch.setattr(
        bot.requests, "get",
        lambda *a, **k: _FakeResponse(200, json_data={"data": [
            {"id": "openai/gpt-oss-20b"}, {"id": "whisper-large-v3"},
        ]}),
    )
    assert bot.groq_models_to_try("k") == ["openai/gpt-oss-20b"]
    bot._groq_models_cache = None


def test_groq_sans_response_format_et_erreur_journalisee(monkeypatch, capsys):
    bot._groq_models_cache = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    monkeypatch.setattr(bot, "request_key_from_orchestrator",
                        lambda provider, fallback="": "groq-key" if provider == "groq" else "")
    payloads = []

    def fake_post(url, **kwargs):
        payloads.append(kwargs.get("json", {}))
        if payloads[-1]["model"] == "openai/gpt-oss-120b":
            return _FakeResponse(400, text='{"error":"bad request"}')
        return _FakeResponse(200, json_data={
            "choices": [{"message": {"content": '{"ok": true}'}}]
        })

    monkeypatch.setattr(bot.requests, "post", fake_post)
    assert bot.call_llm_json("prompt") == '{"ok": true}'
    assert all("response_format" not in pl for pl in payloads)
    out = capsys.readouterr().out
    assert "HTTP 400" in out
    bot._groq_models_cache = None


# ------------------------------------------------------------------ images

def test_licences_wikimedia():
    assert bot._wikimedia_license_ok("CC0")
    assert bot._wikimedia_license_ok("Public domain")
    assert bot._wikimedia_license_ok("CC BY-SA 3.0")
    assert bot._wikimedia_license_ok("CC BY 2.0")
    assert not bot._wikimedia_license_ok("CC BY-NC 4.0")
    assert not bot._wikimedia_license_ok("CC BY-ND 4.0")
    assert not bot._wikimedia_license_ok("")


def test_wikimedia_choisit_paysage_libre(monkeypatch):
    def fake_get(url, **kwargs):
        if "commons.wikimedia.org/w/api.php" in url:
            return _FakeResponse(200, json_data={"query": {"pages": {
                "1": {"title": "File:Portrait.jpg", "imageinfo": [{
                    "thumburl": "https://thumb.wikimedia.org/p.jpg?x=1",
                    "thumbwidth": 800, "thumbheight": 1200,
                    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Portrait.jpg",
                    "extmetadata": {"LicenseShortName": {"value": "CC0"},
                                    "Artist": {"value": "Auteur"}},
                }]},
                "2": {"title": "File:Car.jpg", "imageinfo": [{
                    "thumburl": "https://thumb.wikimedia.org/car.jpg?utm=1",
                    "thumbwidth": 1280, "thumbheight": 720,
                    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Car.jpg",
                    "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                                    "Artist": {"value": "<a href='#'>Jane Doe</a>"}},
                }]},
            }}})
        return _FakeResponse(200, content=b"JPEGDATA", headers={"Content-Type": "image/jpeg"})

    monkeypatch.setattr(bot.requests, "get", fake_get)
    fetched = bot._fetch_wikimedia_photo("electric car")
    assert fetched is not None
    data, content_type, filename, caption = fetched
    assert data == b"JPEGDATA"
    assert filename == "autodetails.jpg"
    assert "Jane Doe" in caption and "CC BY-SA 4.0" in caption


def test_image_repli_wikimedia_sans_cle_unsplash(monkeypatch):
    monkeypatch.setattr(bot, "request_key_from_orchestrator", lambda *a, **k: "")
    monkeypatch.setattr(bot, "_fetch_wikimedia_photo",
                        lambda kw: (b"IMG", "image/jpeg", "autodetails.jpg", "cap"))
    monkeypatch.setattr(bot, "_upload_image_bytes", lambda *a, **k: (7, "https://example.test/i.jpg"))
    assert bot.upload_featured_image("electric car", "alt") == (7, "https://example.test/i.jpg")


def test_rattrapage_images_articles_sans_image(monkeypatch):
    posts = [
        {"id": 10, "title": {"rendered": "Xiaomi lance un SUV"}, "featured_media": 0,
         "categories": [2], "slug": "xiaomi-suv"},
        {"id": 12, "title": {"rendered": "Article illustré"}, "featured_media": 55,
         "categories": [2], "slug": "illustre"},
    ]
    monkeypatch.setattr(bot.requests, "get",
                        lambda *a, **k: _FakeResponse(200, json_data=posts))
    seen_keywords = []
    monkeypatch.setattr(bot, "upload_featured_image",
                        lambda kw, alt: (seen_keywords.append(kw), (88, "u"))[1])
    updates = []

    def fake_post(url, **kwargs):
        updates.append((url, kwargs.get("json", {})))
        return _FakeResponse(200, json_data={"featured_media": 88})

    monkeypatch.setattr(bot.requests, "post", fake_post)
    assert bot.backfill_missing_featured_images({"nouveautes": 2}) == 1
    assert seen_keywords == ["Xiaomi car"]
    assert updates and updates[0][1] == {"featured_media": 88}


# ------------------------------------------------------- rédaction / slug

def test_reecriture_trop_courte_une_seconde_tentative(monkeypatch):
    short = json.dumps({
        "titre_seo": "Titre court mais valide pour le test",
        "slug_url": "titre-test",
        "meta_description": "Description de test suffisamment longue pour passer le formatage du bot sans suffixe ajouté ici.",
        "mots_cles_seo": ["Voiture test"],
        "contenu_html": "<p>" + " ".join(["mot"] * 120) + "</p>",
        "mot_cle_photo": "car",
    })
    long_body = "<p><strong>Intro.</strong></p>" + "".join(
        f"<h2>Section {i}</h2><p>" + " ".join(["texte"] * 130) + "</p>" for i in range(4)
    )
    long = json.dumps({
        "titre_seo": "Titre court mais valide pour le test",
        "slug_url": "titre-test",
        "meta_description": "Description de test suffisamment longue pour passer le formatage du bot sans suffixe ajouté ici.",
        "mots_cles_seo": ["Voiture test"],
        "contenu_html": long_body,
        "mot_cle_photo": "car",
    })
    calls = []
    monkeypatch.setattr(bot, "call_llm_json",
                        lambda prompt: (calls.append(prompt), short if len(calls) == 1 else long)[1])
    article = bot.rewrite_article_seo("Titre source", "Résumé", "https://example.test", [], "nouveautes")
    # 2 appels de rédaction (courte puis longue) + 1 appel FAQ de secours
    # (la réponse mockée ne contient pas de clé "faq").
    assert len(calls) == 3
    assert "trop courte" in calls[1]
    assert "questions fréquentes" in calls[2]
    assert bot.count_html_words(article["contenu_html"]) >= bot.MIN_ARTICLE_WORDS


def test_slug_reel_wordpress_memorise(monkeypatch):
    bot.PUBLISHED_SLUGS.clear()
    monkeypatch.setattr(bot, "fetch_article_context", lambda link, summary: summary)
    monkeypatch.setattr(bot, "rewrite_article_seo", lambda *a, **k: {
        "titre_seo": "Volkswagen : le SUV électrique cartonne",
        "slug_url": "volkswagen-id-4-succes-defis",
        "nom_categorie": "Nouveautés",
        "slug_categorie": "nouveautes",
        "mots_cles_seo": ["Volkswagen"],
        "focus_keyword": "volkswagen",
        "mot_cle_photo": "car",
        "meta_description": "Description.",
        "contenu_html": '<p>Article.</p>\n<script type="application/ld+json">{}</script>',
    })
    monkeypatch.setattr(bot, "get_or_create_tag", lambda name: None)
    monkeypatch.setattr(bot, "upload_featured_image", lambda *a, **k: (None, ""))
    monkeypatch.setattr(bot, "write_surerank_meta", lambda *a, **k: True)
    monkeypatch.setattr(bot, "notify_indexnow", lambda url: (True, "ok"))
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: _FakeResponse(201, json_data={
        "id": 14,
        "link": "https://example.test/suv-electrique-volkswagen-chine/",
        "slug": "suv-electrique-volkswagen-chine",
    }))
    item = {"title": "Volkswagen cartonne", "summary": "s",
            "link": "https://example.test/src", "score": 5,
            "category_slug": "nouveautes", "source_name": "Motor1"}
    title, _cat, _ok, _status = bot.publish_candidate(item, [], [], {"nouveautes": 2})
    assert title is not None
    assert "suv-electrique-volkswagen-chine" in bot.PUBLISHED_SLUGS


def test_image_archive_loc_est_vintage():
    # Article 10 du 18/12/2026 : titre média = URL d'archive LOC, sans année.
    assert bot._image_is_vintage("http://hdl.loc.gov/loc.pnp/ds.08198")
    assert bot._image_is_vintage("http-hdl-loc-gov-loc-pnp-ds-08198-3")
    assert not bot._image_is_vintage("Xiaomi SU7 electric SUV 2026")
    assert not bot._image_is_vintage("Opel Astra rallye moderne")
