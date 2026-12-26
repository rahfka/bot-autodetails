"""Bot promos affiliées AutoDetails (1 run/jour).

Récupère les coupons/promotions officiels Admitad pour l'espace
autodetails.fr (programme Autodoc approuvé) via l'API éditeur
CouponsForWebsite, ne garde que les offres en cours de validité, et
publie le bloc « Promos pièces auto du jour » sur la page d'accueil
WordPress, entre les marqueurs HTML ci-dessous.

Règles (plan 25/12/2026) :
- Aucun scraping : uniquement l'API officielle Admitad.
- Aucun prix/remise inventé : seuls les champs renvoyés par la source
  sont affichés.
- Liens rel="sponsored nofollow noopener", mention d'affiliation.
- Fail-closed : si la source échoue ou renvoie 0 offre valide, le bloc
  existant n'est PAS écrasé ; le run est journalisé avec la raison.
- Journal de run imprimé en JSON (nb d'offres, sources, échecs).

Variables d'environnement :
- ADMITAD_CLIENT_ID / ADMITAD_CLIENT_SECRET : identifiants API éditeur
  Admitad (à créer dans le compte Admitad, section API). Sans eux, le
  bot s'arrête proprement avec un message explicite (code 2).
- ADMITAD_WEBSITE_ID : id de l'espace autodetails.fr (défaut 3040364, espace approuvé Autodoc).
- EBAY_TRACKED_LINK : lien tracké eBay Partner Network pièces auto.
  Optionnel ; sans lui, aucune carte eBay n'est affichée (un lien non
  tracké rapporte 0 commission, on ne l'affiche pas).
- WP_URL / WP_USER / WP_APP_PASSWORD : accès WordPress (déjà utilisés
  par bot.py).
- PROMOS_HOME_PAGE_ID : id de la page d'accueil (défaut 150).
- ADMITAD_FEED_URL : URL d'export CSV du flux produits Admitad France
  (secret GitHub, jamais dans le code). Plan B si 0 coupon FR : produits
  remisés streamés ; si le flux n'a ni oldprice ni discount, fallback
  honnête « Sélection accessoires du jour » (prix du flux, aucune remise
  annoncée), catégories utiles, prix bas, rotation quotidienne.
- PROMOS_DRY_RUN=1 : récupère et affiche le bloc sans publier.
"""

from __future__ import annotations

import csv
import heapq
import html
import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

import requests

ADMITAD_TOKEN_URL = "https://api.admitad.com/token/"
ADMITAD_COUPONS_URL = "https://api.admitad.com/coupons/website/{website_id}/"
MARKER_START = "<!-- autodetails-promos:start -->"
MARKER_END = "<!-- autodetails-promos:end -->"
MAX_OFFERS = 6
# Doc officielle Mitgo/Admitad : l’endpoint coupons/website/{w_id}/ exige
# le scope coupons_for_website (coupons seul renvoie 403).
ADMITAD_SCOPE = "coupons_for_website"
DEFAULT_WEBSITE_ID = "3040364"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _scrub(text: str) -> str:
    """Retire toute valeur ressemblant à un secret d’un corps d’erreur."""
    text = re.sub(
        r'(?i)("?(?:access_token|client_secret|client_id|password|authorization)"?\s*[:=]\s*"?)[^"\s,}]+',
        r"\1[masqué]",
        text,
    )
    return text[:500]


def _raise_with_body(resp, context: str) -> None:
    """raise_for_status enrichi du corps de réponse (tronqué, sans secret)."""
    if resp.status_code < 400:
        return
    body = _scrub((getattr(resp, "text", "") or "").strip())
    raise RuntimeError(
        f"{context}: HTTP {resp.status_code} {getattr(resp, 'reason', '')} — {body}".strip()
    )


def admitad_token(client_id: str, client_secret: str, session=requests) -> str:
    """OAuth2 client_credentials, scope coupons_for_website (doc officielle)."""
    resp = session.post(
        ADMITAD_TOKEN_URL,
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": ADMITAD_SCOPE,
        },
        timeout=(10, 30),
    )
    _raise_with_body(resp, "Admitad token")
    token = resp.json().get("access_token", "")
    if not token:
        raise RuntimeError("Admitad: access_token absent de la réponse")
    return token


def fetch_coupons(token: str, website_id: str, session=requests) -> list[dict]:
    resp = session.get(
        ADMITAD_COUPONS_URL.format(website_id=website_id),
        headers={"Authorization": f"Bearer {token}"},
        params={"limit": 100, "region": "FR", "language": "fr"},
        timeout=(10, 30),
    )
    _raise_with_body(resp, "Admitad coupons")
    data = resp.json()
    results = data.get("results")
    if not isinstance(results, list):
        raise RuntimeError("Admitad: champ results absent ou invalide")
    return results


def _parse_date(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _norm(value) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def filter_offers(coupons: list[dict], now: datetime) -> tuple[list[dict], dict[str, int]]:
    """France/français uniquement, dédupliqué, rejets comptés par raison.

    Champs doc officielle Admitad : regions (liste de codes) et language.
    Fail-closed : région/langue absentes ou non FR/fr = rejet journalisé.
    """
    offers, rejected, seen = [], {}, set()
    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1
    for c in coupons:
        regions = c.get("regions") or c.get("region") or []
        if isinstance(regions, str):
            regions = [regions]
        regions = {str(r).strip().upper() for r in regions}
        if "FR" not in regions:
            reject("region_non_fr_ou_absente"); continue
        language = _norm(c.get("language")).replace("_", "-")
        if language not in {"fr", "fr-fr"}:
            reject("langue_non_fr_ou_absente"); continue
        start = _parse_date(c.get("date_start")); end = _parse_date(c.get("date_end"))
        if start and now < start:
            reject("pas_encore_valide"); continue
        if end and now > end:
            reject("expire"); continue
        link = (c.get("goto_link") or "").strip()
        name = (c.get("name") or c.get("description") or "").strip()
        if not link.startswith("https://") or not name:
            reject("lien_ou_nom_absent"); continue
        discount = (c.get("discount") or "").strip()
        promocode = (c.get("promocode") or "").strip()
        key = (_norm(name), _norm(discount), _norm(promocode))
        if key in seen:
            reject("doublon_titre_remise_code"); continue
        seen.add(key)
        offers.append({"name": name, "description": (c.get("description") or "").strip(),
            "discount": discount, "promocode": promocode, "link": link,
            "date_end": end.date().isoformat() if end else "", "source": "admitad"})
    return offers[:MAX_OFFERS], rejected


def valid_offers(coupons: list[dict], now: datetime) -> list[dict]:
    return filter_offers(coupons, now)[0]


FEED_MAX_ROWS = 200_000
FEED_KEEP = 50
# Sélection du jour : accessoires uniquement (décision 26/12/2026).
# Aucune pièce mécanique (freinage, embrayage, direction, refroidissement,
# échappement, moteur, suspension, filtres, batterie de démarrage...).
ACCESSORY_GROUPS = (
    ("Support téléphone", ("support telephone", "support téléphone", "support smartphone", "porte-telephone", "porte-téléphone")),
    ("Chargeur", ("chargeur auto", "chargeur usb", "chargeur allume-cigare", "adaptateur allume-cigare", "cable de charge", "câble de charge")),
    ("Dashcam", ("dashcam", "camera embarquee", "caméra embarquée", "camera de bord", "caméra de bord")),
    ("Housses", ("housse de siege", "housse de siège", "housses de siege", "housses de siège", "couvre-siege", "couvre-siège")),
    ("Tapis", ("tapis de sol", "tapis auto", "tapis de coffre")),
    ("Aspirateur", ("aspirateur auto", "aspirateur voiture", "aspirateur de voiture")),
    ("Organisateur", ("organisateur de coffre", "organisateur coffre", "organisateur de siege", "organisateur de siège", "rangement coffre", "filet de coffre")),
    ("Booster", ("booster de batterie", "booster batterie", "demarreur autonome", "démarreur autonome", "jump starter")),
    ("Gonfleur", ("gonfleur", "compresseur d'air portable", "compresseur portable")),
    ("Autoradio", ("autoradio", "poste radio auto", "ecran tactile auto", "écran tactile auto")),
    ("GPS", ("gps auto", "gps voiture", "navigateur gps")),
    ("Sécurité", ("gilet de securite", "gilet de sécurité", "triangle de signalisation", "kit de securite", "kit de sécurité", "extincteur auto", "antivol auto", "marteau brise-vitre")),
)
# Mots mécaniques : rejet explicite même si un mot accessoire apparaît
# (ex. « booster » ne doit pas laisser passer un kit embrayage).
MECHANICAL_KEYWORDS = (
    "frein", "plaquette", "disque de frein", "embrayage", "volant moteur",
    "direction", "cremaillere", "crémaillère", "radiateur", "thermostat",
    "pompe a eau", "pompe à eau", "echappement", "échappement", "silencieux",
    "catalyseur", "amortisseur", "suspension", "rotule", "triangle de suspension",
    "alternateur", "courroie", "bougie", "filtre a huile", "filtre à huile",
    "filtre a air moteur", "injecteur", "turbo", "cardan", "roulement de roue",
    "batterie de demarrage", "batterie de démarrage",
)
AUTO_KEYWORDS = tuple(k for _, keys in ACCESSORY_GROUPS for k in keys)
SELECTION_GROUPS = ACCESSORY_GROUPS
SELECTION_PRICE_MIN, SELECTION_PRICE_MAX = 8.0, 100.0
# Petites pièces sans intérêt éditorial/commercial en sélection homepage.
SELECTION_TRIVIAL = ("vis", "boulon", "ecrou", "écrou", "rondelle", "cosse",
    "ampoule", "fusible", "collier", "agrafe", "clip", "rivet", "goujon")

def _is_trivial(name):
    tokens = set(re.findall(r"[a-zà-ÿ]+", _norm(name)))
    return bool(tokens & set(SELECTION_TRIVIAL))
SELECTION_KEEP_PER_GROUP = 20

def _selection_group(hay):
    for label, keys in SELECTION_GROUPS:
        if any(k in hay for k in keys):
            return label
    return ""

def _pick_selection(pool, today):
    """Rotation déterministe des catégories selon le jour, prix croissant."""
    labels = [label for label, _ in SELECTION_GROUPS if pool.get(label)]
    if not labels:
        return []
    start = today.toordinal() % len(labels)
    order = labels[start:] + labels[:start]
    picked, used_vendors, used_ids = [], set(), set()
    # 1er passage : une catégorie à la fois, marque pas encore utilisée.
    for allow_repeat_vendor in (False, True):
        idx = 0
        while len(picked) < MAX_OFFERS:
            progressed = False
            for label in order:
                if len(picked) >= MAX_OFFERS:
                    break
                for item in pool[label][idx:idx + 1]:
                    vendor = _norm(item.get("_vendor"))
                    if id(item) in used_ids:
                        continue
                    if vendor and vendor in used_vendors and not allow_repeat_vendor:
                        continue
                    picked.append(item); used_ids.add(id(item))
                    if vendor:
                        used_vendors.add(vendor)
                    progressed = True
            if not progressed:
                break
            idx += 1
    return picked

def _search_keyword(name: str, vendor: str = "") -> str:
    """Mot-clé recherche AutoDoc : marque + référence extraite du nom.

    Ex. « RIDEX 54B0004 Vis, disque de frein » (vendor RIDEX)
    -> « RIDEX 54B0004 ». Sans référence identifiable, repli sur
    marque + premiers mots significatifs du nom.
    """
    tokens = re.findall(r"[A-Za-zÀ-ÿ0-9]+(?:[-/][A-Za-z0-9]+)*", name or "")
    brand = " ".join(str(vendor or "").split())
    if not brand and tokens and tokens[0].isalpha() and len(tokens[0]) >= 3:
        brand = tokens[0]
    reference = ""
    for token in tokens:
        if _norm(token) == _norm(brand):
            continue
        if not any(ch.isdigit() for ch in token):
            continue
        # Référence fabricant : alphanumérique (54B0004, FAA-004JM)
        # ou numéro long (61307). Évite dimensions courtes type 70Ah/600mm
        # seulement si un meilleur candidat suit ; sinon on la garde.
        if any(ch.isalpha() for ch in token) and len(token) >= 4:
            reference = token
            break
        if token.isdigit() and len(token) >= 4:
            reference = token
            break
        if not reference:
            reference = token
    if brand and reference:
        keyword = f"{brand} {reference}"
    elif reference:
        keyword = reference
    else:
        words = [t for t in tokens if _norm(t) != _norm(brand)][:3]
        keyword = " ".join(x for x in [brand, *words] if x)
    return " ".join(keyword.split())[:80].strip()


def _selection_search_link(link: str, name: str, vendor: str = "") -> tuple[str, bool]:
    """Remplace le `ulp` produit (défectueux) par une recherche AutoDoc.

    La base de tracking Admitad (hôte, chemin, f_id et autres paramètres)
    est conservée telle quelle ; seul le paramètre `ulp` devient
    https://www.auto-doc.fr/search?keyword=<marque+référence>.
    Sans `ulp`, il est ajouté au lien tracké. Retourne (lien, réécrit).
    """
    keyword = _search_keyword(name, vendor)
    if not keyword:
        return link, False
    search_url = "https://www.auto-doc.fr/search?keyword=" + quote_plus(keyword)
    parsed = urlparse(link)
    if parsed.scheme != "https" or not parsed.netloc:
        return link, False
    params = parse_qsl(parsed.query, keep_blank_values=True)
    rewritten = False
    new_params = []
    for key, value in params:
        if key == "ulp":
            new_params.append((key, search_url))
            rewritten = True
        else:
            new_params.append((key, value))
    if not rewritten:
        new_params.append(("ulp", search_url))
        rewritten = True
    return urlunparse(parsed._replace(query=urlencode(new_params))), rewritten


def _first(row, *names):
    for n in names:
        v = row.get(n)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""

def _price(value):
    txt = str(value or "").strip().replace("\u00a0", "").replace(" ", "")
    txt = txt.replace("EUR", "").replace("€", "")
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return None

def _fmt_eur(value):
    return f"{value:.2f}".replace(".", ",") + " €"

def feed_offers_from_lines(lines, today=None):
    """Parse CSV Admitad; retourne (offres, rejets, lignes, diagnostic)."""
    iterator = iter(lines)
    first = next(iterator, "")
    if not first:
        return [], {"flux_vide": 1}, 0, {"format":"csv","csv_headers":[],"rows":0}
    delimiter = max([";", ",", "\t", "|"], key=lambda d: first.count(d))
    def chained():
        yield first
        yield from iterator
    reader = csv.DictReader(chained(), delimiter=delimiter)
    if not reader.fieldnames:
        return [], {"entete_absente": 1}, 0, {"format":"csv","csv_headers":[],"rows":0}
    reader.fieldnames = [_norm(f).replace(" ", "_") for f in reader.fieldnames]
    rejected, heap, seen, rows = {}, [], set(), 0
    pool, pool_seen = {}, set()
    def reject(r): rejected[r] = rejected.get(r, 0) + 1
    for raw in reader:
        rows += 1
        if rows > FEED_MAX_ROWS:
            reject("plafond_lignes_atteint"); break
        row = {_norm(k).replace(" ", "_"): v for k, v in raw.items() if k}
        name = _first(row, "name", "title", "product_name", "offer_name")
        link = _first(row, "url", "link", "goto_link", "affiliate_link", "tracking_link")
        category = _first(row, "category_name", "category", "categorie")
        currency = _first(row, "currencyid", "currency_id", "currency", "devise").upper()
        price = _price(_first(row, "price", "prix", "sale_price"))
        old = _price(_first(row, "oldprice", "old_price", "ancien_prix", "price_old", "retail_price"))
        discount_raw = _first(row, "discount", "remise", "discount_percent", "sale")
        discount_val = _price(discount_raw.replace("%", "")) if discount_raw else None
        if not name or not link.startswith("https://"):
            reject("lien_ou_nom_absent"); continue
        if currency and currency not in {"EUR", "EURO", "€"}:
            reject("devise_non_eur"); continue
        if price is None or price <= 0:
            reject("prix_absent"); continue
        available = _norm(_first(row, "available", "availability", "in_stock", "stock"))
        if available in {"0", "false", "no", "non", "out of stock", "rupture"}:
            reject("indisponible"); continue
        hay = _norm(category + " " + name)
        if any(k in hay for k in MECHANICAL_KEYWORDS):
            reject("piece_mecanique_exclue"); continue
        if not any(k in hay for k in AUTO_KEYWORDS):
            reject("categorie_non_accessoire"); continue
        pct = None
        if old and old > price:
            pct = round((1 - price / old) * 100)
        elif discount_val and discount_val > 0:
            pct = round(discount_val)
            old = old if old and old > price else None
        else:
            # Candidat fallback sélection honnête, utilisé seulement si
            # aucun produit remisé n'est trouvé dans tout le flux lu.
            group = _selection_group(hay)
            key = (_norm(name), link)
            if _is_trivial(name):
                reject("selection_piece_triviale")
            elif not group:
                reject("selection_categorie_non_retenue")
            elif not (SELECTION_PRICE_MIN <= price <= SELECTION_PRICE_MAX):
                reject("selection_prix_hors_plage")
            elif key in pool_seen:
                reject("doublon_produit")
            else:
                pool_seen.add(key)
                image = _first(row, "picture", "image", "image_link", "img")
                vendor = _first(row, "vendor", "brand", "marque")
                desc = " · ".join(x for x in (group, vendor) if x)
                # ulp produit du flux défectueux : recherche AutoDoc
                # marque+référence, tracking Admitad conservé.
                search_link, link_rewritten = _selection_search_link(link, name, vendor)
                cand = {"name": name, "description": desc, "discount": "",
                        "promocode": "", "link": search_link, "date_end": "",
                        "source": "admitad-feed-selection", "kind": "selection",
                        # Flux sans sale_price : price peut etre le PVC, pas le prix de vente reel (constate 25/12). Jamais affiche.
                        "price_label": "", "old_price_label": "", "price_verified": False,
                        "image": image if image.startswith("https://") else "",
                        "_price": price, "_group": group, "_vendor": vendor,
                        "_link_rewritten": link_rewritten}
                items = pool.setdefault(group, [])
                items.append(cand)
                items.sort(key=lambda o: (o["_price"], _norm(o["name"])))
                del items[SELECTION_KEEP_PER_GROUP:]
            continue
        key = (_norm(name), link)
        if key in seen:
            reject("doublon_produit"); continue
        seen.add(key)
        image = _first(row, "picture", "image", "image_link", "img")
        offer = {"name": name, "description": category, "discount": f"-{pct}%",
                 "promocode": "", "link": link, "date_end": "",
                 "source": "admitad-feed", "kind": "promo", "price_label": _fmt_eur(price),
                 "old_price_label": _fmt_eur(old) if old else "",
                 "image": image if image.startswith("https://") else ""}
        item = (pct, -price, rows, offer)
        if len(heap) < FEED_KEEP:
            heapq.heappush(heap, item)
        elif item[:2] > heap[0][:2]:
            heapq.heapreplace(heap, item)
    offers = [x[3] for x in sorted(heap, key=lambda x: (-x[0], x[1]))[:MAX_OFFERS]]
    mode = "promos" if offers else "aucune"
    selection_links_rewritten = 0
    if not offers and pool:
        offers = _pick_selection(pool, today or date.today())
        selection_links_rewritten = sum(1 for o in offers if o.get("_link_rewritten"))
        for o in offers:
            o.pop("_price", None); o.pop("_group", None); o.pop("_vendor", None)
            o.pop("_link_rewritten", None)
        if offers:
            mode = "selection"
            # Les candidats non remisés deviennent la sélection : ce ne
            # sont plus des rejets, mais on garde la trace du mode.
            rejected.pop("non_remise", None)
    else:
        # Des promos existent : les non-remisés restent des rejets comptés.
        n_pool = sum(len(v) for v in pool.values())
        if n_pool:
            rejected["non_remise"] = rejected.get("non_remise", 0) + n_pool
    diag={"format":"csv","csv_headers":reader.fieldnames,"rows":rows,"mode":mode,
          "selection_categories":sorted(pool) if mode=="selection" else [],
          "selection_link_mode":"recherche_auto_doc_marque_reference" if mode=="selection" else "",
          "selection_links_rewritten":selection_links_rewritten if mode=="selection" else 0,
          "selection_price_displayed":False if mode=="selection" else None,
          "selection_price_reason":"flux_sans_sale_price_pvc_possible" if mode=="selection" else ""}
    return offers, rejected, rows, diag

def _xml_offers(chunks):
    parser=ET.XMLPullParser(events=("end",)); offers=[]; rejected={}; rows=0
    def reject(r): rejected[r]=rejected.get(r,0)+1
    def local(t): return t.rsplit("}",1)[-1].lower()
    for chunk in chunks:
        if not chunk: continue
        parser.feed(chunk)
        for _,el in parser.read_events():
            if local(el.tag) not in {"offer","item","entry"}: continue
            rows+=1
            row={local(c.tag):(c.text or "").strip() for c in el}
            # Google Merchant: price peut etre prix solde, sale_price explicite prioritaire
            name=_first(row,"name","title","product_name"); link=_first(row,"url","link","goto_link")
            cat=_first(row,"category_name","category","product_type","google_product_category")
            price=_price(_first(row,"sale_price","price","prix")); old=_price(_first(row,"oldprice","old_price","price_old","retail_price"))
            if _first(row,"sale_price") and _first(row,"price"): old=_price(row["price"])
            disc=_price(_first(row,"discount","remise").replace("%",""))
            cur=_first(row,"currencyid","currency_id","currency").upper()
            if not name or not link.startswith("https://"): reject("lien_ou_nom_absent"); el.clear(); continue
            if cur and cur not in {"EUR","EURO"}: reject("devise_non_eur"); el.clear(); continue
            if price is None or price<=0: reject("prix_absent"); el.clear(); continue
            pct=round((1-price/old)*100) if old and old>price else (round(disc) if disc and disc>0 else None)
            if not pct: reject("non_remise"); el.clear(); continue
            hay_xml=_norm(cat+" "+name)
            if any(k in hay_xml for k in MECHANICAL_KEYWORDS): reject("piece_mecanique_exclue"); el.clear(); continue
            if not any(k in hay_xml for k in AUTO_KEYWORDS): reject("categorie_non_accessoire"); el.clear(); continue
            image=_first(row,"picture","image","image_link")
            offers.append({"name":name,"description":cat,"discount":f"-{pct}%","promocode":"","link":link,"date_end":"","source":"admitad-feed","price_label":_fmt_eur(price),"old_price_label":_fmt_eur(old) if old and old>price else "","image":image if image.startswith("https://") else ""})
            el.clear()
            if rows>=FEED_MAX_ROWS: break
    offers=sorted(offers,key=lambda o:-int(o["discount"].strip("-%")))[:MAX_OFFERS]
    return offers,rejected,rows,{"format":"xml","csv_headers":[],"rows":rows}

def fetch_feed_offers(feed_url, session=requests, today=None):
    resp = session.get(feed_url, stream=True, timeout=(10, 60),
                       headers={"User-Agent": "AutoDetails promos bot"})
    ctype=(resp.headers.get("Content-Type","") if getattr(resp,"headers",None) else "").split(";")[0].strip().lower()
    diag={"http_status":getattr(resp,"status_code",None),"content_type":ctype}
    _raise_with_body(resp, "Admitad flux produits")
    chunks=resp.iter_content(chunk_size=65536)
    first=next((c for c in chunks if c),b"")
    if isinstance(first,str): first=first.encode()
    head=first[:512].lstrip().lower()
    def all_chunks():
        yield first
        yield from chunks
    if "html" in ctype or head.startswith((b"<!doctype html",b"<html")):
        return [],{"format_html_non_supporte":1},0,{**diag,"format":"html","csv_headers":[],"rows":0,
          "error":"Flux HTML recu au lieu de CSV/XML: verifier lien export Admitad"}
    if "xml" in ctype or head.startswith(b"<?xml") or head.startswith((b"<yml_catalog",b"<rss",b"<feed")):
        offers,rejected,rows,d=_xml_offers(all_chunks())
    else:
        text=(c.decode("utf-8","replace") if isinstance(c,bytes) else c for c in all_chunks())
        # iter_content peut couper une ligne: bufferiser par lignes
        def lines():
            buf=""
            for part in text:
                buf+=part
                while "\n" in buf:
                    line,buf=buf.split("\n",1); yield line.rstrip("\r")
            if buf: yield buf
        offers,rejected,rows,d=feed_offers_from_lines(lines(), today=today)
    return offers,rejected,rows,{**diag,**d}


PROMOS_CSS = """<style>
.promos-du-jour{box-sizing:border-box;max-width:1200px;margin:24px auto;padding:0 16px}
.promos-du-jour *{box-sizing:border-box}
.promos-grille{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.promo-carte{display:flex;flex-direction:column;gap:8px;min-width:0;padding:16px;border:1px solid #e5e7eb;border-radius:12px;background:#fff;overflow-wrap:anywhere}
.promo-carte h3{margin:0;font-size:1rem;line-height:1.35}
.promo-carte p{margin:0}
.promo-carte img{display:block;width:100%;height:180px;object-fit:contain}
.promo-carte a{margin-top:auto;font-weight:700}
@media (max-width:1024px){.promos-grille{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:640px){.promos-grille{grid-template-columns:minmax(0,1fr)}.promo-carte img{height:160px}}
</style>"""


def render_block(offers: list[dict], ebay_link: str, today_label: str) -> str:
    cards = []
    for o in offers:
        extra = ""
        if o["discount"]:
            extra += f'<p class="promo-remise">{html.escape(o["discount"])}</p>'
        if o["promocode"]:
            extra += f'<p>Code : <strong>{html.escape(o["promocode"])}</strong></p>'
        if o.get("image"):
            extra += f'<img src="{html.escape(o["image"], quote=True)}" alt="{html.escape(o["name"], quote=True)}" loading="lazy">'
        if o.get("price_label") and o.get("kind") != "selection":
            old = f' <s>{html.escape(o["old_price_label"])}</s>' if o.get("old_price_label") else ""
            extra += f'<p class="promo-prix">{html.escape(o["price_label"])}{old}</p>'
        if o["date_end"]:
            extra += f'<p>Valable jusqu\'au {html.escape(o["date_end"])}</p>'
        link_label = "Voir le produit et son prix" if o.get("kind") == "selection" else "Voir l'offre"
        cards.append(
            '<div class="promo-carte">'
            f"<h3>{html.escape(o['name'])}</h3>"
            f"<p>{html.escape(o['description'])}</p>{extra}"
            f'<a href="{html.escape(o["link"], quote=True)}" '
            'rel="sponsored nofollow noopener" target="_blank">'
            f"{link_label}</a></div>"
        )
    if ebay_link.startswith("https://"):
        cards.append(
            '<div class="promo-carte"><h3>Pièces auto sur eBay</h3>'
            "<p>Offres pièces auto du moment sur eBay.</p>"
            f'<a href="{html.escape(ebay_link, quote=True)}" '
            'rel="sponsored nofollow noopener" target="_blank">'
            "Voir les offres</a></div>"
        )
    selection = bool(offers) and all(o.get("kind") == "selection" for o in offers)
    title = "Sélection accessoires du jour" if selection else "Promos accessoires auto du jour"
    intro = ("Sans remise annoncée : le prix de vente réel est affiché chez le marchand, le flux ne le garantissant pas. "
             if selection else "")
    return (
        f"{MARKER_START}\n"
        '<section class="promos-du-jour">'
        f"<h2>{title} — {html.escape(today_label)}</h2>"
        f"<p>{intro}Liens d'affiliation : si vous achetez via ces liens, "
        "AutoDetails peut recevoir une commission, sans surcoût pour vous.</p>"
        + PROMOS_CSS
        + '<div class="promos-grille">'
        + "".join(cards)
        + "</div></section>\n"
        f"{MARKER_END}"
    )


def splice_block(page_html: str, block: str) -> str:
    """Remplace le bloc entre marqueurs ; à défaut, insère avant les actus."""
    start = page_html.find(MARKER_START)
    end = page_html.find(MARKER_END)
    if start != -1 and end != -1 and end > start:
        return page_html[:start] + block + page_html[end + len(MARKER_END):]
    anchor = "Dernières actualités auto"
    idx = page_html.find(anchor)
    if idx == -1:
        raise RuntimeError("Ancre d'insertion introuvable sur l'accueil")
    cut = page_html.rfind("<", 0, idx)
    return page_html[:cut] + block + "\n" + page_html[cut:]


WP_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json",
    "Accept-Language": "fr-FR,fr;q=0.9",
}


def _wp_raise(resp, label: str) -> None:
    if resp.status_code < 400:
        return
    headers = getattr(resp, "headers", {}) or {}
    diag = "; ".join(
        f"{k}={headers[k]}" for k in
        ("content-type", "server", "cf-ray", "x-cache")
        if headers.get(k))
    try:
        _raise_with_body(resp, label)
    except RuntimeError as exc:
        raise RuntimeError(f"{exc} [{diag or 'aucun en-tête diagnostic'}]") from exc


def publish_homepage(block: str, session=requests) -> None:
    wp_url = _env("WP_URL").rstrip("/")
    auth = (_env("WP_USER"), _env("WP_APP_PASSWORD") or _env("WP_APP_PASS"))
    page_id = _env("PROMOS_HOME_PAGE_ID", "150")
    headers = {**WP_HEADERS, "Referer": f"{wp_url}/"}
    resp = session.get(
        f"{wp_url}/wp-json/wp/v2/pages/{page_id}",
        params={"context": "edit"},
        auth=auth,
        headers=headers,
        timeout=(10, 30),
    )
    _wp_raise(resp, "WordPress lecture accueil")
    current = resp.json()["content"]["raw"]
    updated = splice_block(current, block)
    if updated == current:
        return
    resp = session.post(
        f"{wp_url}/wp-json/wp/v2/pages/{page_id}",
        json={"content": updated},
        auth=auth,
        headers={**headers, "Content-Type": "application/json"},
        timeout=(10, 30),
    )
    _wp_raise(resp, "WordPress publication accueil")


def main() -> int:
    journal = {"ts": datetime.now(timezone.utc).isoformat(), "offers": 0,
               "sources": [], "error": ""}
    client_id, client_secret = _env("ADMITAD_CLIENT_ID"), _env("ADMITAD_CLIENT_SECRET")
    if not client_id or not client_secret:
        journal["error"] = (
            "ADMITAD_CLIENT_ID/ADMITAD_CLIENT_SECRET absents : créer les "
            "identifiants API dans le compte Admitad puis les poser en "
            "secrets GitHub. Bloc existant inchangé."
        )
        print(json.dumps(journal, ensure_ascii=False))
        return 2
    try:
        token = admitad_token(client_id, client_secret)
        coupons = fetch_coupons(token, _env("ADMITAD_WEBSITE_ID", DEFAULT_WEBSITE_ID))
        offers, rejected = filter_offers(coupons, datetime.now(timezone.utc))
        journal["rejected"] = rejected
        journal["sources"].append(f"admitad:{len(coupons)} coupons")
        if not offers and _env("ADMITAD_FEED_URL"):
            offers, feed_rejected, feed_rows, feed_diag = fetch_feed_offers(_env("ADMITAD_FEED_URL"))
            journal["feed_diag"] = feed_diag
            journal["rejected_feed"] = feed_rejected
            journal["sources"].append(f"admitad-feed:{feed_rows} lignes")
            journal["mode"] = feed_diag.get("mode", "")
        if not offers:
            journal["error"] = "0 offre valide : bloc existant inchangé"
            print(json.dumps(journal, ensure_ascii=False))
            return 0
        journal["offers"] = len(offers)
        today = datetime.now().strftime("%d/%m/%Y")
        block = render_block(offers, _env("EBAY_TRACKED_LINK"), today)
        if _env("PROMOS_DRY_RUN") == "1":
            print(block)
        else:
            publish_homepage(block)
            journal["published"] = True
    except Exception as exc:  # fail-closed : on ne touche pas à l'accueil
        journal["error"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps(journal, ensure_ascii=False))
        return 1
    print(json.dumps(journal, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
