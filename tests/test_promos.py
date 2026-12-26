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
    "Support téléphone Bosch;29,99;49,99;EUR;https://ad.admitad.com/g/frein/;Support téléphone;https://img.test/frein.jpg",
    "Chargeur auto USB;19,00;19,00;EUR;https://ad.admitad.com/g/bat/;Chargeur;",
    "Robe été;19,99;39,99;EUR;https://ad.admitad.com/g/robe/;Mode;",
    "Filtre à huile;9,50;15,00;USD;https://ad.admitad.com/g/filtre/;Filtres;",
    "Tapis de sol Bosch;14,99;;EUR;https://ad.admitad.com/g/essuie/;Tapis;",
]


def test_feed_streaming_discounted_auto_eur_only():
    offers, rejected, rows, diag = promos.feed_offers_from_lines(iter(FEED_CSV))
    assert rows == 5
    assert len(offers) == 1
    assert offers[0]["name"].startswith("Support")
    assert offers[0]["discount"] == "-40%"
    assert offers[0]["price_label"] == "29,99 €"
    assert offers[0]["old_price_label"] == "49,99 €"
    assert rejected["non_remise"] == 2
    assert rejected["categorie_non_accessoire"] == 1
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
        lines.append(f"Dashcam {i};{100-i};100;EUR;https://ad.admitad.com/g/{i}/;Dashcam")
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
    xml=b"""<?xml version="1.0"?><rss xmlns:g="http://base.google.com/ns/1.0"><channel><item><title>Dashcam auto</title><link>https://example.com/p</link><g:price>20 EUR</g:price><g:sale_price>10 EUR</g:sale_price><g:image_link>https://example.com/i.jpg</g:image_link></item></channel></rss>"""
    offers,rejected,rows,diag=promos.fetch_feed_offers("https://x",session=_Sess(_Resp(xml,"application/xml")))
    assert len(offers)==1 and offers[0]["discount"]=="-50%" and diag["format"]=="xml" and rows==1

def test_feed_selection_fallback_sans_oldprice():
    from datetime import date
    lines=[
      "available;category_name;currencyId;name;picture;price;url;vendor",
      "true;Support téléphone;EUR;Support téléphone A;;39,99;https://ad.test/1;Bosch",
      "true;Support téléphone;EUR;Support téléphone B;;24,99;https://ad.test/2;Bosch",
      "true;Chargeur;EUR;Chargeur auto USB;;19,00;https://ad.test/3;Varta",
      "true;Dashcam;EUR;Dashcam avant;;59,00;https://ad.test/4;Mann",
      "true;Tapis;EUR;Tapis de sol;;14,99;https://ad.test/5;Bosch",
      "true;Freinage;EUR;Plaquettes de frein;;24,99;https://ad.test/6;Bosch",
      "true;Embrayage;EUR;Kit embrayage;;99,00;https://ad.test/7;Valeo",
      "true;Mode;EUR;Robe;;19,99;https://ad.test/8;",
      "true;Dashcam;USD;Dashcam arrière;;49,00;https://ad.test/9;",
      "false;Tapis;EUR;Tapis de coffre;;29,00;https://ad.test/10;",
      "true;GPS;EUR;GPS auto premium;;250,00;https://ad.test/11;",
    ]
    offers,rejected,rows,diag=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    assert diag["mode"]=="selection" and 0 < len(offers) <= 6
    assert all(o["kind"]=="selection" and o["discount"]=="" and o["old_price_label"]=="" for o in offers)
    names=[o["name"] for o in offers]
    assert "Support téléphone B" in names
    assert not any(x in names for x in ("Plaquettes de frein","Kit embrayage","Robe","Dashcam arrière","Tapis de coffre","GPS auto premium"))
    assert rejected.get("piece_mecanique_exclue")==2
    block=promos.render_block(offers,"","25/12/2026")
    assert "Sélection accessoires du jour" in block
    assert "Sélection pièces" not in block and "remise annoncée" in block
    assert "Voir le produit" in block

def test_feed_selection_rotation_deterministe():
    from datetime import date
    lines=["name;price;currencyId;url;category_name"]
    cats=["Support téléphone","Chargeur auto","Dashcam","Housse de siège","Tapis de sol","Aspirateur auto","Gonfleur","GPS auto"]
    for i,c in enumerate(cats):
        lines.append(f"{c};{10+i};EUR;https://ad.test/{i};{c}")
    a,_,_,_=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    b,_,_,_=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    c,_,_,_=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,26))
    assert [o["name"] for o in a]==[o["name"] for o in b]
    assert len(a)==6 and [o["name"] for o in a]!=[o["name"] for o in c]

def test_feed_promos_prioritaires_sur_selection():
    offers,_,_,diag=promos.feed_offers_from_lines(iter(FEED_CSV))
    assert diag["mode"]=="promos" and len(offers)==1 and offers[0]["kind"]=="promo"


def test_render_block_grille_responsive():
    offers = promos.valid_offers([coupon()], NOW)
    block = promos.render_block(offers, "", "25/12/2026")
    assert 'class="promos-grille"' in block
    assert "grid-template-columns:repeat(3,minmax(0,1fr))" in block
    assert "@media (max-width:1024px)" in block
    assert "grid-template-columns:repeat(2,minmax(0,1fr))" in block
    assert "@media (max-width:640px)" in block
    assert "grid-template-columns:minmax(0,1fr)" in block
    assert "object-fit:contain" in block and "height:180px" in block


def test_publish_homepage_headers_navigateur_context_edit(monkeypatch):
    monkeypatch.setenv("WP_URL", "https://www.autodetails.fr")
    monkeypatch.setenv("WP_USER", "u")
    monkeypatch.setenv("WP_APP_PASSWORD", "p")
    calls = []
    class Resp:
        status_code = 200
        headers = {"content-type": "application/json"}
        def json(self):
            return {"content": {"raw": "A" + promos.MARKER_START + "OLD" + promos.MARKER_END + "B"}}
    class Sess:
        def get(self, url, **kw):
            calls.append(("get", url, kw)); return Resp()
        def post(self, url, **kw):
            calls.append(("post", url, kw)); return Resp()
    promos.publish_homepage("NEW", session=Sess())
    assert calls[0][2]["params"] == {"context": "edit"}
    for _, _, kw in calls:
        assert "Mozilla/5.0" in kw["headers"]["User-Agent"]
        assert kw["headers"]["Accept"] == "application/json"
        assert kw["headers"]["Referer"] == "https://www.autodetails.fr/"
    assert calls[1][2]["headers"]["Content-Type"] == "application/json"


def test_feed_selection_qualite_prix_min_et_triviaux():
    from datetime import date
    lines=[
      "available;category_name;currencyId;name;picture;price;url;vendor",
      "true;Support téléphone;EUR;Vis support téléphone;;9,99;https://ad.test/1;Bosch",
      "true;Support téléphone;EUR;Support téléphone;;7,99;https://ad.test/2;Bosch",
      "true;Sécurité;EUR;Ampoule kit de sécurité;;12,00;https://ad.test/3;Osram",
      "true;Chargeur;EUR;Cosse chargeur auto;;15,00;https://ad.test/4;Varta",
      "true;Support téléphone;EUR;Support téléphone magnétique;;24,99;https://ad.test/5;Bosch",
      "true;Booster;EUR;Booster de batterie;;99,00;https://ad.test/6;Valeo",
      "true;Freinage;EUR;Plaquettes de frein;;24,99;https://ad.test/7;Bosch",
    ]
    offers,rejected,rows,diag=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    names=[o["name"] for o in offers]
    assert "Support téléphone magnétique" in names and "Booster de batterie" in names
    assert not any(x in names for x in ("Vis support téléphone","Support téléphone","Ampoule kit de sécurité","Cosse chargeur auto","Plaquettes de frein"))
    assert rejected.get("selection_piece_triviale")==3
    assert rejected.get("selection_prix_hors_plage")==1
    assert rejected.get("piece_mecanique_exclue")==1

def test_feed_selection_diversite_marques():
    from datetime import date
    lines=["available;category_name;currencyId;name;picture;price;url;vendor"]
    data=[("Support téléphone","Support téléphone","Bosch"),("Chargeur","Chargeur auto","Bosch"),
          ("Tapis","Tapis de sol","Bosch"),("Dashcam","Dashcam","Varta"),
          ("GPS","GPS auto","NGK"),("Gonfleur","Gonfleur","Monroe"),
          ("Booster","Booster de batterie","Valeo"),("Autoradio","Autoradio","Valeo")]
    for i,(cat,name,vendor) in enumerate(data):
        lines.append(f"true;{cat};EUR;{name};;{20+i},00;https://ad.test/{i};{vendor}")
    offers,_,_,diag=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    vendors=[o["description"].split(" · ")[-1] for o in offers]
    assert len(offers)==6 and len(set(vendors))>=5

def test_selection_search_keyword_marque_reference():
    assert promos._search_keyword("RIDEX 54B0004 Vis, disque de frein", "RIDEX") == "RIDEX 54B0004"
    assert promos._search_keyword("ASHIKA FAA-004JM Filtre d'habitacle", "ASHIKA") == "ASHIKA FAA-004JM"
    assert promos._search_keyword("CARCOMMERCE 61307 Réhausseur", "CARCOMMERCE") == "CARCOMMERCE 61307"
    assert promos._search_keyword("Plaquettes de frein avant", "Bosch") == "Bosch Plaquettes de frein"

def test_selection_search_link_remplace_ulp_garde_tracking():
    from urllib.parse import parse_qs, urlparse
    link = "https://dorinebeaumont.com/g/abc123/?f_id=26907&ulp=https%3A%2F%2Fwww.auto-doc.fr%2Fridex%2F21023929"
    new, rewritten = promos._selection_search_link(link, "RIDEX 54B0004 Vis, disque de frein", "RIDEX")
    parsed = urlparse(new)
    params = parse_qs(parsed.query)
    assert rewritten is True
    assert parsed.netloc == "dorinebeaumont.com" and parsed.path == "/g/abc123/"
    assert params["f_id"] == ["26907"]
    assert params["ulp"] == ["https://www.auto-doc.fr/search?keyword=RIDEX+54B0004"]
    assert "21023929" not in new

def test_feed_selection_liens_recherche_et_journal():
    from datetime import date
    from urllib.parse import parse_qs, urlparse
    lines=[
      "available;category_name;currencyId;name;picture;price;url;vendor",
      "true;Dashcam;EUR;RIDEX 54B0004 Dashcam;;24,99;https://track.test/g/x/?f_id=26907&ulp=https%3A%2F%2Fwww.auto-doc.fr%2Fridex%2F999;RIDEX",
      "true;Support téléphone;EUR;ASHIKA FAA-004JM Support téléphone;;12,50;https://track.test/g/y/?f_id=26907&ulp=https%3A%2F%2Fwww.auto-doc.fr%2Fashika%2F888;ASHIKA",
    ]
    offers,rejected,rows,diag=promos.feed_offers_from_lines(iter(lines),today=date(2026,12,25))
    assert diag["mode"]=="selection"
    assert diag["selection_link_mode"]=="recherche_auto_doc_marque_reference"
    assert diag["selection_links_rewritten"]==len(offers)==2
    ulps=[parse_qs(urlparse(o["link"]).query)["ulp"][0] for o in offers]
    assert all(u.startswith("https://www.auto-doc.fr/search?keyword=") for u in ulps)
    assert any("RIDEX+54B0004" in u for u in ulps)
    assert all("f_id=26907" in o["link"] for o in offers)
    assert all("_link_rewritten" not in o for o in offers)

def test_selection_never_displays_feed_price_pvc():
    rows = "\n".join([
        "name,category_name,price,currencyid,url,picture,available,vendor",
        "Support téléphone FEBEST 0475-V45R,support téléphone,8.06,EUR,https://track.example/x,https://img.example/x.jpg,1,FEBEST",
    ])
    offers, rejected, n, diag = promos.feed_offers_from_lines(iter(rows.splitlines()))
    assert offers and offers[0]["kind"] == "selection"
    assert offers[0]["price_label"] == "" and offers[0]["price_verified"] is False
    assert diag["selection_price_displayed"] is False
    block = promos.render_block(offers, "", "25/12/2026")
    assert "8,06" not in block and "promo-prix" not in block
    assert "prix de vente réel est affiché chez le marchand" in block

def test_render_selection_ignores_stale_price_label():
    offer = {"name":"X","description":"support téléphone","discount":"","promocode":"","link":"https://example.com","date_end":"","kind":"selection","price_label":"8,06 €","old_price_label":"","image":""}
    block = promos.render_block([offer], "", "25/12/2026")
    assert "8,06" not in block
