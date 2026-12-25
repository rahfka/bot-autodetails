"""Anti image répétée : mémoire Unsplash + replis par catégorie.

Le 25/12/2026, 5 articles affichaient la même image de recharge :
per_page=1 renvoyait toujours le premier résultat « electric car »,
téléversé sous « autodetails.jpg », invisible pour l'anti-doublon.
"""

import bot


def _photo(pid):
    return {
        "id": pid,
        "urls": {"regular": f"https://images.unsplash.com/{pid}"},
        "user": {"name": "Photographe", "links": {"html": "https://unsplash.com/@x"}},
        "links": {"html": f"https://unsplash.com/photos/slug-{pid}", "download_location": ""},
    }


class _Resp:
    def __init__(self, payload=None, content=b"img"):
        self._payload = payload or {}
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _mock_unsplash(monkeypatch, results_by_query):
    calls = []

    def fake_get(url, params=None, timeout=None):
        if "api.unsplash.com" in url:
            calls.append(params["query"])
            assert params["per_page"] == 20
            return _Resp({"results": results_by_query.get(params["query"], [])})
        return _Resp(content=b"jpeg-bytes")

    monkeypatch.setattr(bot.requests, "get", fake_get)
    return calls


def test_skip_used_photo_and_register_identity(monkeypatch):
    bot._USED_IMAGE_TITLES_CACHE = set(bot._unsplash_identity_keys(_photo("aaa111")))
    _mock_unsplash(monkeypatch, {"electric car": [_photo("aaa111"), _photo("bbb222")]})
    fetched = bot._fetch_unsplash_photo("electric car", "key", "actualite")
    assert fetched is not None
    _data, _ct, filename, caption = fetched
    assert filename == "unsplash-bbb222.jpg"
    assert "unsplash.com/photos/slug-bbb222" in caption
    # Réservée dans le run : un second appel ne la reprend pas.
    assert bot._unsplash_identity_keys(_photo("bbb222")) <= bot._used_image_titles()


def test_category_fallback_distinct(monkeypatch):
    bot._USED_IMAGE_TITLES_CACHE = set(bot._unsplash_identity_keys(_photo("aaa111")))
    calls = _mock_unsplash(monkeypatch, {
        "electric car": [_photo("aaa111")],
        "futuristic car interior": [_photo("ccc333")],
    })
    fetched = bot._fetch_unsplash_photo("electric car", "key", "design-2027")
    assert fetched is not None and fetched[2] == "unsplash-ccc333.jpg"
    assert calls[1] == "futuristic car interior"


def test_media_identity_from_slug_caption_source():
    media = {
        "title": {"rendered": "unsplash-bbb222"},
        "slug": "unsplash-bbb222-2",
        "caption": {"rendered": '<a href="https://unsplash.com/photos/slug-bbb222">Unsplash</a>'},
        "source_url": "https://www.autodetails.fr/wp-content/uploads/unsplash-bbb222.jpg",
    }
    keys = bot._media_identity_keys(media)
    assert bot._image_key_tokens("unsplash bbb222") in keys
    assert bot._image_key_tokens("unsplash slug-bbb222") in keys


def test_all_used_returns_none(monkeypatch):
    bot._USED_IMAGE_TITLES_CACHE = set(bot._unsplash_identity_keys(_photo("aaa111")))
    _mock_unsplash(monkeypatch, {q: [_photo("aaa111")] for q in
                                 ["electric car", *bot._CATEGORY_IMAGE_FALLBACKS["actualite"]]})
    assert bot._fetch_unsplash_photo("electric car", "key", "actualite") is None


def test_old_generic_slug_is_duplicate_key():
    a = bot._media_identity_keys({"slug": "autodetails-3", "title": {"rendered": "autodetails"}, "caption": {"rendered": ""}})
    b = bot._media_identity_keys({"slug": "autodetails-7", "title": {"rendered": "autodetails"}, "caption": {"rendered": ""}})
    assert a & b == {"autodetails generique"}
