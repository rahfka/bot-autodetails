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
- PROMOS_DRY_RUN=1 : récupère et affiche le bloc sans publier.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import datetime, timezone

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


def render_block(offers: list[dict], ebay_link: str, today_label: str) -> str:
    cards = []
    for o in offers:
        extra = ""
        if o["discount"]:
            extra += f'<p class="promo-remise">{html.escape(o["discount"])}</p>'
        if o["promocode"]:
            extra += f'<p>Code : <strong>{html.escape(o["promocode"])}</strong></p>'
        if o["date_end"]:
            extra += f'<p>Valable jusqu\'au {html.escape(o["date_end"])}</p>'
        cards.append(
            '<div class="promo-carte">'
            f"<h3>{html.escape(o['name'])}</h3>"
            f"<p>{html.escape(o['description'])}</p>{extra}"
            f'<a href="{html.escape(o["link"], quote=True)}" '
            'rel="sponsored nofollow noopener" target="_blank">'
            "Voir l'offre</a></div>"
        )
    if ebay_link.startswith("https://"):
        cards.append(
            '<div class="promo-carte"><h3>Pièces auto sur eBay</h3>'
            "<p>Offres pièces auto du moment sur eBay.</p>"
            f'<a href="{html.escape(ebay_link, quote=True)}" '
            'rel="sponsored nofollow noopener" target="_blank">'
            "Voir les offres</a></div>"
        )
    return (
        f"{MARKER_START}\n"
        '<section class="promos-du-jour">'
        f"<h2>Promos pièces auto du jour — {html.escape(today_label)}</h2>"
        "<p>Liens d'affiliation : si vous achetez via ces liens, "
        "AutoDetails peut recevoir une commission, sans surcoût pour vous.</p>"
        + "".join(cards)
        + "</section>\n"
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


def publish_homepage(block: str, session=requests) -> None:
    wp_url = _env("WP_URL").rstrip("/")
    auth = (_env("WP_USER"), _env("WP_APP_PASSWORD") or _env("WP_APP_PASS"))
    page_id = _env("PROMOS_HOME_PAGE_ID", "150")
    resp = session.get(
        f"{wp_url}/wp-json/wp/v2/pages/{page_id}",
        params={"context": "edit"},
        auth=auth,
        timeout=(10, 30),
    )
    _raise_with_body(resp, "WordPress lecture accueil")
    current = resp.json()["content"]["raw"]
    updated = splice_block(current, block)
    if updated == current:
        return
    resp = session.post(
        f"{wp_url}/wp-json/wp/v2/pages/{page_id}",
        json={"content": updated},
        auth=auth,
        timeout=(10, 30),
    )
    _raise_with_body(resp, "WordPress publication accueil")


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
