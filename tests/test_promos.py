from datetime import datetime, timezone

import promos

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)


def coupon(**kw):
    base = {
        "name": "-15% freinage",
        "description": "Sur les plaquettes",
        "discount": "15%",
        "promocode": "FREIN15",
        "goto_link": "https://ad.admitad.com/g/abc/",
        "date_start": "2026-12-20T00:00:00",
        "date_end": "2026-12-31T23:59:59",
        "regions": ["FR"],
        "language": "fr",
    }
    base.update(kw)
    return base


def test_valid_offer_kept():
    offers = promos.valid_offers([coupon()], NOW)
    assert len(offers) == 1 and offers[0]["promocode"] == "FREIN15"


def test_expired_and_future_dropped():
    assert promos.valid_offers([coupon(date_end="2026-12-24T00:00:00")], NOW) == []
    assert promos.valid_offers([coupon(date_start="2026-12-26T00:00:00")], NOW) == []


def test_untracked_or_insecure_link_dropped():
    assert promos.valid_offers([coupon(goto_link="")], NOW) == []
    assert promos.valid_offers([coupon(goto_link="http://x.test/")], NOW) == []


def test_render_escapes_and_marks_sponsored():
    block = promos.render_block(
        promos.valid_offers([coupon(name="<script>x</script>")], NOW), "", "25/12/2026"
    )
    assert "<script>" not in block
    assert 'rel="sponsored nofollow noopener"' in block
    assert "commission" in block


def test_ebay_card_only_with_tracked_link():
    offers = promos.valid_offers([coupon()], NOW)
    assert "eBay" not in promos.render_block(offers, "", "25/12/2026")
    assert "eBay" in promos.render_block(offers, "https://ebay.us/x", "25/12/2026")


def test_splice_replaces_between_markers():
    page = f"A{promos.MARKER_START}OLD{promos.MARKER_END}B"
    out = promos.splice_block(page, "NEWBLOCK")
    assert out == "ANEWBLOCKB"


def test_splice_inserts_before_news():
    page = "<h2>Dernières actualités auto</h2>"
    out = promos.splice_block(page, "NEWBLOCK")
    assert out.index("NEWBLOCK") < out.index("Dernières")


def test_main_without_credentials_fails_closed(monkeypatch, capsys):
    monkeypatch.delenv("ADMITAD_CLIENT_ID", raising=False)
    monkeypatch.delenv("ADMITAD_CLIENT_SECRET", raising=False)
    assert promos.main() == 2
    assert "ADMITAD_CLIENT_ID" in capsys.readouterr().out


class FakeResp:
    def __init__(self, status_code=200, payload=None, text="", reason=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text
        self.reason = reason

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    def post(self, url, data=None, **kw):
        self.calls.append(("post", url, data))
        return self.resp

    def get(self, url, **kw):
        self.calls.append(("get", url, kw))
        return self.resp


def test_token_uses_coupons_for_website_scope():
    sess = FakeSession(FakeResp(200, {"access_token": "tok"}))
    assert promos.admitad_token("id", "secret", session=sess) == "tok"
    assert sess.calls[0][2]["scope"] == "coupons_for_website"


def test_default_website_id_from_user_screenshot():
    assert promos.DEFAULT_WEBSITE_ID == "3040364"


def test_http_error_body_logged_without_secret():
    body = '{"error":"forbidden","access_token":"LEAKME","detail":"scope manquant"}'
    sess = FakeSession(FakeResp(403, text=body, reason="Forbidden"))
    try:
        promos.fetch_coupons("tok", "3040364", session=sess)
        raise AssertionError("aurait dû lever")
    except RuntimeError as exc:
        msg = str(exc)
    assert "403" in msg and "scope manquant" in msg
    assert "LEAKME" not in msg


def test_polish_coupons_rejected_with_reasons():
    polish = coupon(name="zniżka 3% na wszystko (z wykluczeniem opon)", discount="3%",
                    promocode="KODYPL", regions=["PL"], language="pl")
    offers, rejected = promos.filter_offers([polish], NOW)
    assert offers == []
    assert rejected == {"region_non_fr_ou_absente": 1}


def test_missing_region_or_language_fail_closed():
    offers, rejected = promos.filter_offers(
        [coupon(regions=[]), coupon(language="en"), coupon(language="")], NOW)
    assert offers == []
    assert rejected["region_non_fr_ou_absente"] == 1
    assert rejected["langue_non_fr_ou_absente"] == 2


def test_dedupe_title_discount_code():
    offers, rejected = promos.filter_offers([coupon(), coupon(), coupon(promocode="AUTRE")], NOW)
    assert len(offers) == 2
    assert rejected == {"doublon_titre_remise_code": 1}


def test_fetch_requests_france_french():
    sess = FakeSession(FakeResp(200, {"results": []}))
    assert promos.fetch_coupons("tok", "3040364", session=sess) == []
    params = sess.calls[0][2]["params"]
    assert params["region"] == "FR" and params["language"] == "fr"
