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


FEED_CSV = [
    "name;price;oldprice;currencyId;url;category_name;picture",
    "Plaquettes de frein Bosch;29,99;49,99;EUR;https://ad.admitad.com/g/frein/;Freinage;https://img.test/frein.jpg",
    "Batterie auto 70Ah;89,00;89,00;EUR;https://ad.admitad.com/g/bat/;Batteries;",
    "Robe été;19,99;39,99;EUR;https://ad.admitad.com/g/robe/;Mode;",
    "Filtre à huile;9,50;15,00;USD;https://ad.admitad.com/g/filtre/;Filtres;",
    "Essuie-glaces Bosch;14,99;;EUR;https://ad.admitad.com/g/essuie/;Essuie-glaces;",
]


def test_feed_streaming_discounted_auto_eur_only():
    offers, rejected, rows, diag = promos.feed_offers_from_lines(iter(FEED_CSV))
    assert rows == 5
    assert len(offers) == 1
    assert offers[0]["name"].startswith("Plaquettes")
    assert offers[0]["discount"] == "-40%"
    assert offers[0]["price_label"] == "29,99 €"
    assert offers[0]["old_price_label"] == "49,99 €"
    assert rejected["non_remise"] == 2
    assert rejected["categorie_non_auto"] == 1
    assert rejected["devise_non_eur"] == 1


def test_feed_discount_field_and_render_price_image():
    lines = [
        "title,price,discount,currency,link,category,image_link",
        '"GPS auto écran",79.99,20,EUR,https://ad.admitad.com/g/gps/,Accessoire auto,https://img.test/gps.jpg',
    ]
    offers, rejected, rows, diag = promos.feed_offers_from_lines(iter(lines))
    assert len(offers) == 1 and offers[0]["discount"] == "-20%"
    block = promos.render_block(offers, "", "25/12/2026")
    assert "79,99 €" in block and "img.test/gps.jpg" in block
    assert 'rel="sponsored nofollow noopener"' in block


def test_feed_max_six_best_discounts():
    lines = ["name;price;oldprice;currencyId;url;category_name"]
    for i in range(10):
        lines.append(f"Filtre à huile {i};{100-i};100;EUR;https://ad.admitad.com/g/{i}/;Filtres")
    offers, rejected, rows, diag = promos.feed_offers_from_lines(iter(lines))
    assert len(offers) == 6
    assert offers[0]["discount"] == "-9%"


def test_feed_empty_fail_closed():
    offers, rejected, rows, diag = promos.feed_offers_from_lines(iter([]))
    assert offers == [] and rows == 0 and rejected == {"flux_vide": 1}

def test_feed_diag_csv_headers():
    offers,rejected,rows,diag=promos.feed_offers_from_lines(iter(FEED_CSV))
    assert diag["format"]=="csv" and "name" in diag["csv_headers"] and diag["rows"]==rows

class _Resp:
    status_code=200; reason="OK"
    def __init__(self,body,ctype): self.body=body; self.headers={"Content-Type":ctype}
    def iter_content(self,chunk_size=65536): yield self.body
class _Sess:
    def __init__(self,r): self.r=r
    def get(self,*a,**k): return self.r

def test_fetch_feed_diag_html_explicit_no_url():
    r=_Resp(b"<html>login</html>","text/html; charset=utf-8")
    offers,rejected,rows,diag=promos.fetch_feed_offers("https://secret.example/x?code=abc",session=_Sess(r))
    assert offers==[] and rejected=={"format_html_non_supporte":1}
    assert diag["http_status"]==200 and diag["content_type"]=="text/html" and "secret" not in str(diag)

def test_fetch_feed_xml_google_discounted():
    xml=b"""<?xml version="1.0"?><rss xmlns:g="http://base.google.com/ns/1.0"><channel><item><title>Filtre huile auto</title><link>https://example.com/p</link><g:price>20 EUR</g:price><g:sale_price>10 EUR</g:sale_price><g:image_link>https://example.com/i.jpg</g:image_link></item></channel></rss>"""
    offers,rejected,rows,diag=promos.fetch_feed_offers("https://x",session=_Sess(_Resp(xml,"application/xml")))
    assert len(offers)==1 and offers[0]["discount"]=="-50%" and diag["format"]=="xml" and rows==1
