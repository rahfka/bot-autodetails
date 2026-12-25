"""Doublon visuel par titre : incident du 18/12/2026 (médias 34/40/46).

La même photo de 1919 a été téléversée 3 fois sous 3 identifiants média
différents avec le même titre « http://hdl.loc.gov/loc.pnp/ds.08198 » et
des slugs ne différant que par le suffixe -3/-4/-5. Le rattrapage de la
PR #4 comparait les identifiants média et cherchait une année dans le
titre/slug : il ne voyait ni le doublon ni l'époque, donc les runs de
9h et 11h n'ont rien remplacé.
"""
import importlib.util, os, sys, types
os.environ.setdefault("WP_URL", "https://example.invalid")
os.environ.setdefault("WP_USER", "test")
os.environ.setdefault("WP_APP_PASS", "test")
spec = importlib.util.spec_from_file_location("ad_bot_dt", os.path.join(os.path.dirname(__file__), "..", "bot.py"))
bot = importlib.util.module_from_spec(spec)
sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))
spec.loader.exec_module(bot)


LOC_CAPTION = ('<p>Photo : <a href="https://commons.wikimedia.org/wiki/File:'
               'Detroit_Electric_Car_Mt._Rainier.jpg" target="_blank" '
               'rel="noopener">Cress-Dale Photo Co.</a> / Wikimedia Commons '
               '(Public domain)</p>')


def _loc_media(suffix):
    return {
        "title": {"rendered": "http://hdl.loc.gov/loc.pnp/ds.08198"},
        "slug": f"http-hdl-loc-gov-loc-pnp-ds-08198-{suffix}",
        "caption": {"rendered": LOC_CAPTION},
    }


def test_cles_identite_loc_partagees():
    keys3 = bot._media_identity_keys(_loc_media(3))
    keys4 = bot._media_identity_keys(_loc_media(4))
    assert keys3 & keys4
    assert "detroit electric car mt rainier" in keys3


def test_slug_autodetails_generique_pas_un_doublon():
    m6 = {"title": {"rendered": "autodetails 6"}, "slug": "autodetails-6",
          "caption": {"rendered": '<p>Photo : <a href="https://commons.wikimedia.org/wiki/File:Close-up_of_an_electric_car_charging.jpg">Ivan Radic</a></p>'}}
    m8 = {"title": {"rendered": "autodetails 8"}, "slug": "autodetails-8",
          "caption": {"rendered": '<p>Photo : <a href="https://commons.wikimedia.org/wiki/File:Maserati_Alfieri_Concept.jpg">Norbert Aepli</a></p>'}}
    assert not (bot._media_identity_keys(m6) & bot._media_identity_keys(m8))


def test_cle_page_commons_dans_les_cles_media():
    page_key = bot._image_key_tokens("File:Detroit Electric Car Mt. Rainier.jpg")
    assert page_key in bot._media_identity_keys(_loc_media(3))


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self._json = json_data

    def json(self):
        return self._json


def test_rattrapage_remplace_les_trois_doublons_loc(monkeypatch):
    posts = []
    for pid, mid, suffix in ((47, 46, 5), (41, 40, 4), (35, 34, 3)):
        posts.append({
            "id": pid,
            "title": {"rendered": f"Article {pid}"},
            "featured_media": mid,
            "categories": [2],
            "slug": f"article-{pid}",
            "_embedded": {"wp:featuredmedia": [_loc_media(suffix)]},
        })
    posts.append({
        "id": 38,
        "title": {"rendered": "Recharger votre VE"},
        "featured_media": 37,
        "categories": [2],
        "slug": "recharger-ve",
        "_embedded": {"wp:featuredmedia": [{
            "title": {"rendered": "autodetails 6"},
            "slug": "autodetails-6",
            "caption": {"rendered": '<p>Photo : <a href="https://commons.wikimedia.org/wiki/File:Close-up_of_an_electric_car_charging.jpg">Ivan Radic</a></p>'},
        }]},
    })
    monkeypatch.setattr(bot.requests, "get",
                        lambda *a, **k: _FakeResponse(200, json_data=posts))
    next_media = iter([101, 102, 103])
    monkeypatch.setattr(bot, "upload_featured_image",
                        lambda kw, alt: (next(next_media), "u"))
    updates = []

    def fake_post(url, **kwargs):
        updates.append((url, kwargs.get("json", {})))
        return _FakeResponse(200, json_data={"featured_media": kwargs["json"]["featured_media"]})

    monkeypatch.setattr(bot.requests, "post", fake_post)
    assert bot.backfill_missing_featured_images({"actualite": 2}) == 3
    replaced = {url.rsplit("/", 1)[-1] for url, _ in updates}
    assert replaced == {"47", "41", "35"}


def test_rattrapage_remplace_train_et_epave_via_legende(monkeypatch):
    """Articles 16 (train DD51) et 18 (épave) du 17/12 : le titre du média
    est neutre (« autodetails 1 », « olympus digital camera »), seul le
    fichier Commons de la légende prouve le hors sujet. L'article 22
    (GMC Hummer EV SUV) doit être conservé."""
    def post(pid, mid, title, slug, filename):
        return {
            "id": pid,
            "title": {"rendered": f"Article {pid}"},
            "featured_media": mid,
            "categories": [3],
            "slug": f"article-{pid}",
            "_embedded": {"wp:featuredmedia": [{
                "title": {"rendered": title},
                "slug": slug,
                "caption": {"rendered": f'<p>Photo : <a href="https://commons.wikimedia.org/wiki/File:{filename}">Auteur</a></p>'},
            }]},
        }

    posts = [
        post(16, 21, "autodetails 1", "autodetails-1", "DD51_PP_SalonCar_Naniwa_Bantan-Line.jpg"),
        post(18, 20, "olympus digital camera", "olympus-digital-camera", "Abandoned_car_in_Marine_Park_(10852p).jpg"),
        post(14, 22, "autodetails 2", "autodetails-2", "GMC_Hummer_EV_SUV_001.jpg"),
    ]
    captured = {}

    def fake_get(url, **kwargs):
        captured.update(kwargs.get("params") or {})
        return _FakeResponse(200, json_data=posts)

    monkeypatch.setattr(bot.requests, "get", fake_get)
    next_media = iter([201, 202])
    monkeypatch.setattr(bot, "upload_featured_image",
                        lambda kw, alt: (next(next_media), "u"))
    updates = []

    def fake_post(url, **kwargs):
        updates.append(url.rsplit("/", 1)[-1])
        return _FakeResponse(200, json_data={"featured_media": kwargs["json"]["featured_media"]})

    monkeypatch.setattr(bot.requests, "post", fake_post)
    assert bot.backfill_missing_featured_images({"design-2027": 3}) == 2
    assert set(updates) == {"16", "18"}
    # WordPress retire "_embedded" quand "_fields" est présent : la
    # requête de rattrapage ne doit pas l'utiliser (vérifié en direct).
    assert "_fields" not in captured
    assert captured.get("_embed") == "wp:featuredmedia"
